"""FrameButter: find and repair uneven motion (stutter) in AI-generated video clips.

  python framebutter.py check  <clip or folder> [...]
  python framebutter.py fix    <clip or folder> [...] [--out DIR] [--codec h264|h265|prores]
                                 [--strength normal|strong] [--compare] [--force] [--no-rife]

Needs ffmpeg + ffprobe on PATH, and python packages numpy + opencv-python.
RIFE (optional, see README) repairs the spots where one thing passes in front of another.
Originals are never changed. Frame count, length, frame rate and audio stay the same.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import cv2
import numpy as np

cv2.setNumThreads(3)
if os.name == "nt":  # stay out of the way of whatever else is running
    import ctypes
    k32 = ctypes.windll.kernel32
    k32.GetCurrentProcess.restype = ctypes.c_void_p
    k32.SetPriorityClass(ctypes.c_void_p(k32.GetCurrentProcess()), 0x4000)

VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".webm"}
AW = 480             # analysis width
MIN_TEMPO = 0.12     # px per frame at AW; slower than this counts as a still shot
SNAP = 0.2           # a source frame this close to its slot is used as it is
MAX_MOTION = {"normal": 40.0, "strong": 70.0}    # px at AW between the two source frames
MAX_GHOST = {"normal": 0.05, "strong": 0.10}     # share of picture where both warps disagree
RIFE_EXE = "rife-ncnn-vulkan" + (".exe" if os.name == "nt" else "")
RIFE_MODELS = ("rife-v4.25-heavy", "rife-v4.25", "rife-v4.26-large", "rife-v4.26", "rife-v4.6")   # best first
HARD = 10            # grey levels the two warps may differ before RIFE takes that spot
MIN_HARD = 0.001     # share of the picture that must be hard before RIFE is worth starting


# ------------------------------------------------------------------ reading
def probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)],
                       capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        raise RuntimeError(r.stderr.strip() or "ffprobe could not read the file")
    streams = json.loads(r.stdout)["streams"]
    v = next((s for s in streams if s["codec_type"] == "video"
              and not s.get("disposition", {}).get("attached_pic")), None)
    if v is None:
        raise RuntimeError("no video in this file")
    w, h = v["width"], v["height"]
    rot = next((int(d["rotation"]) for d in v.get("side_data_list", []) if "rotation" in d), 0)
    if abs(rot) % 180 == 90:
        w, h = h, w

    def rate(s):
        a, b = s.split("/")
        return float(a) / float(b) if float(b) else 0.0
    pf = v.get("pix_fmt", "yuv420p")
    ten = any(t in pf for t in ("10", "12", "16"))
    sub = "444" if ("444" in pf or "gbr" in pf or "rgb" in pf) else "422" if "422" in pf else "420"
    avg = v.get("avg_frame_rate", "0/0")
    fps = avg if rate(avg) else v["r_frame_rate"]
    return dict(w=w, h=h, fps=fps, fpsf=rate(fps), ten=ten, sub=sub,
                vfr=abs(rate(v["r_frame_rate"]) - rate(fps)) > 0.02 * max(rate(fps), 1),
                full=v.get("color_range") == "pc",
                color={k: v.get(k) for k in ("color_primaries", "color_transfer", "color_space")},
                audio=any(s["codec_type"] == "audio" for s in streams))


class Frames:
    """Decoded frames as lists of planes, streamed in order."""

    def __init__(self, path, info):
        w, h, sub = info["w"], info["h"], info["sub"]
        cw = w if sub == "444" else (w + 1) // 2
        ch = (h + 1) // 2 if sub == "420" else h
        self.shapes = [(h, w), (ch, cw), (ch, cw)]
        self.dt = np.dtype("<u2" if info["ten"] else "u1")
        self.pix = f"yuv{sub}p" + ("10le" if info["ten"] else "")
        self.size = sum(a * b for a, b in self.shapes) * self.dt.itemsize
        rng = "pc" if info["full"] else "tv"
        self.p = subprocess.Popen(
            ["ffmpeg", "-v", "error", "-threads", "3", "-i", str(path), "-map", "0:v:0",
             "-vf", f"scale=in_range={rng}:out_range={rng}", "-fps_mode", "passthrough",
             "-f", "rawvideo", "-pix_fmt", self.pix, "-"], stdout=subprocess.PIPE)

    def __iter__(self):
        while True:
            b = self.p.stdout.read(self.size)
            if len(b) < self.size:
                break
            out, o = [], 0
            for s in self.shapes:
                n = s[0] * s[1]
                out.append(np.frombuffer(b, self.dt, n, o).reshape(s))
                o += n * self.dt.itemsize
            yield out
        self.p.stdout.close()
        self.p.wait()


# ------------------------------------------------------------------ measuring
def make_dis(preset=cv2.DISOPTICAL_FLOW_PRESET_MEDIUM):
    return cv2.DISOpticalFlow_create(preset)


def warp(img, flow, scale=1.0):
    h, w = flow.shape[:2]
    gx, gy = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
    return cv2.remap(img, gx + flow[..., 0] * scale, gy + flow[..., 1] * scale,
                     cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def small(planes, ten):
    y, u, v = planes
    size = (AW, max(16, round(y.shape[0] * AW / y.shape[1])))
    f = 0.25 if ten else 1.0
    g = cv2.resize(y, size, interpolation=cv2.INTER_AREA).astype(np.float32) * f
    hist = np.concatenate([np.histogram(p[::4, ::4] * f, 16, (0, 256))[0] for p in (y, u, v)]).astype(float)
    return np.clip(g + 0.5, 0, 255).astype(np.uint8), hist / hist.sum()


def analyse(path, info):
    """step[i] = how far the moving part of the picture travels from frame i-1 to i."""
    dis = make_dis()
    step, p95, diff, hd, resid = [0.0], [0.0], [0.0], [0.0], [0.0]
    pg = ph = None
    for planes in Frames(path, info):
        g, h = small(planes, info["ten"])
        if pg is not None:
            fl = dis.calc(pg, g, None)
            m = np.sort(np.hypot(fl[..., 0], fl[..., 1]).ravel())
            step.append(float(m[int(m.size * 0.75):].mean()))   # works for a locked camera too
            p95.append(float(m[int(m.size * 0.95)]))
            diff.append(float(cv2.absdiff(pg, g).mean()))
            hd.append(float(np.abs(h - ph).sum() / 2))
            resid.append(float(cv2.absdiff(warp(g, fl), pg).mean()))
        pg, ph = g, h
    return {k: np.array(v) for k, v in dict(step=step, p95=p95, diff=diff, hist=hd, resid=resid).items()}


def moving_avg(x, n):
    """Centred average; an even length uses half-weight ends, so a beat of n cancels exactly."""
    k = np.ones(n) / n if n % 2 else np.r_[0.5, np.ones(n - 1), 0.5] / n
    r = len(k) // 2
    return np.convolve(np.pad(x, r, mode="reflect"), k, "valid") if len(x) > r else np.full_like(x, x.mean())


def moving_med(x, n):
    r = n // 2
    p = np.pad(x, r, mode="reflect") if len(x) > r else np.pad(x, r, mode="edge")
    return np.median(np.lib.stride_tricks.sliding_window_view(p, 2 * r + 1), axis=1)


def find_shots(m):
    """Split at cuts, and set aside deliberate freeze frames."""
    n = len(m["step"])
    cuts = []
    for i in range(1, n):
        near = [j for j in range(max(1, i - 4), min(n, i + 5)) if j != i]
        base = np.median(m["resid"][near]) if near else 0
        if m["resid"][i] > max(7.0, 3.5 * base) and (m["hist"][i] > 0.12 or m["resid"][i] > 18):
            cuts.append(i)
    held = m["diff"] < 0.35
    held[0] = False
    marks, freezes, i = {0, n, *cuts}, [], 1
    while i < n:
        j = i
        while j < n and held[j]:
            j += 1
        if j - i >= 4:
            marks |= {i - 1, j}
            freezes.append((i - 1, j))
        i = max(j, i + 1)
    b = sorted(marks)
    return [(s, e, (s, e) in freezes) for s, e in zip(b, b[1:]) if e > s], cuts


# ------------------------------------------------------------------ rhythm
def find_beat(x):
    """Look for a repeating fast/slow beat 2..6 frames long. Returns (length, how much it explains)."""
    best = (0, 0.0)
    for p in range(2, 7):
        if len(x) < 4 * p:
            break
        rel = x / np.maximum(moving_avg(x, p), 1e-6)
        prof = np.array([np.median(rel[k::p]) for k in range(p)])
        prof /= max(prof.mean(), 1e-6)
        dev = np.abs(rel - 1).mean()
        if np.abs(prof - 1).max() < 0.25 or dev < 0.08:
            continue
        gain = 1 - np.abs(rel - prof[np.arange(len(x)) % p]).mean() / dev - 0.03 * p
        if gain > max(best[1], 0.3):
            best = (p, gain)
    return best


def rhythm(x):
    """x = steps inside one shot. Returns duration of each step (1 = even) and a description."""
    n = len(x)
    d = np.ones(n)
    info = dict(beat=0, hitches=[], unevenness=0.0, still=False)
    if n < 8 or np.median(x[x > 0.03] if (x > 0.03).any() else x) < MIN_TEMPO:
        info["still"] = True
        return d, info
    tempo = np.maximum(moving_med(x, 9), 1e-6)
    rel = np.minimum(x / tempo, 3.0)
    moving = tempo > MIN_TEMPO
    info["unevenness"] = float(np.abs(x / np.maximum(moving_avg(x, 4), 1e-6) - 1)[moving].mean()) if moving.any() else 0.0
    beat, _ = find_beat(x)
    if beat:
        info["beat"] = beat
        r2 = x / np.maximum(moving_avg(x, beat), 1e-6)
        idx = np.arange(n)
        for i in range(n):                       # measured locally, so the beat may drift
            lo, hi = max(0, i - 3 * beat), min(n, i + 3 * beat + 1)
            prof = np.array([np.median(r2[lo:hi][idx[lo:hi] % beat == k]) for k in range(beat)])
            prof /= max(prof.mean(), 1e-6)
            if np.abs(prof - 1).max() >= 0.2:
                d[i] = prof[i % beat]
    for i in range(n):                           # one-off holds, and the jump beside them
        if moving[i] and rel[i] < 0.25 and d[i] > 0.5:
            info["hitches"].append(i)
            d[i] = rel[i]
            for j in (i + 1, i - 1):
                if 0 <= j < n and rel[j] > 1.5:
                    d[j] = min(rel[j], 2.0)
                    break
    if beat:
        info["hitches"] += [i for i in range(n) if d[i] < 0.25 and i not in info["hitches"]]
    return d, info


def true_times(d):
    """Where each source frame really belongs on an even clock, without drifting away from the audio."""
    off = np.r_[0, np.cumsum(d - 1)]
    ramp = np.hanning(11)[1:-1]
    base = moving_med(off, 13)
    r = len(ramp) // 2
    base = np.convolve(np.pad(base, r, mode="edge"), ramp / ramp.sum(), "valid")
    t = np.maximum.accumulate(np.arange(len(off)) + off - base)
    t[0], t[-1] = min(t[0], 0), max(t[-1], len(off) - 1)
    return t


def make_plan(m, strength, force):
    n = len(m["step"])
    plan = [("copy", i) for i in range(n)]
    shots, cuts = find_shots(m)
    report, kept = [], 0
    for s, e, freeze in shots:
        x = m["step"][s + 1:e]
        row = dict(start=s, end=e, note="")
        report.append(row)
        if freeze:
            row["note"] = "freeze frame, left alone"
            continue
        d, inf = rhythm(x)
        row.update(inf)
        row["hitches"] = [s + 1 + i for i in inf["hitches"]]
        if inf["still"]:
            row["note"] = "almost no movement, left alone"
            continue
        held = float((m["diff"][s + 1:e] < 0.35).mean())
        if held > 0.4 and not force:
            row["note"] = "looks like animation held on 2s, left alone (use --force to smooth it)"
            continue
        if np.abs(d - 1).max() < 0.2:
            row["note"] = "already even"
            continue
        t = true_times(d)
        # slide the whole shot by under half a frame to wherever the most real frames can be kept
        fits = [(int((np.abs(t + c - np.round(t + c)) <= SNAP).sum()), -abs(c), c) for c in np.arange(-0.45, 0.46, 0.05)]
        t = t + max(fits)[2]
        t[0], t[-1] = min(t[0], 0), max(t[-1], e - s - 1)
        for j in range(e - s):
            k = int(np.abs(t - j).argmin())
            if abs(t[k] - j) <= SNAP:
                plan[s + j] = ("copy", s + k)
                continue
            b = int(np.searchsorted(t, j, side="right"))
            a = b - 1
            if a < 0 or b >= e - s:
                plan[s + j] = ("copy", s + min(max(a, 0), e - s - 1))
                continue
            if m["p95"][s + a + 1:s + b + 1].sum() > MAX_MOTION[strength]:
                kept += 1                         # too fast to rebuild cleanly
                continue
            plan[s + j] = ("mix", s + a, s + b, float((j - t[a]) / (t[b] - t[a])))
    return plan, report, cuts, kept


# ------------------------------------------------------------------ rebuilding frames
def find_rife():
    """(folder, model) of a rife-ncnn-vulkan install, or (None, None). FRAMEBUTTER_RIFE names the folder."""
    named, on_path = os.environ.get("FRAMEBUTTER_RIFE"), shutil.which("rife-ncnn-vulkan")
    places = [Path(named)] if named else [Path.home() / ".framebutter" / "rife"]
    if on_path and not named:
        places.append(Path(on_path).resolve().parent)
    for d in places:
        if (d / RIFE_EXE).exists():
            for m in RIFE_MODELS:
                if (d / m).is_dir():
                    return d, m
    return None, None


class Rife:
    """One in-between frame at a time from rife-ncnn-vulkan. Works in 8-bit RGB, so only patches are taken from it."""

    def __init__(self, info):
        self.home, self.model = find_rife()
        self.ok = self.home is not None
        self.error = None if self.ok else "RIFE not found"
        self.peak = 1023.0 if info["ten"] else 255.0
        space = str(info["color"]["color_space"])
        kr, kb = (0.2627, 0.0593) if "2020" in space else (0.299, 0.114) if space in ("smpte170m", "bt470bg") else (0.2126, 0.0722)
        kg = 1 - kr - kb
        self.fwd = np.float32([[kr, kg, kb], [-kr / (2 - 2 * kb), -kg / (2 - 2 * kb), 0.5],
                               [0.5, -kg / (2 - 2 * kr), -kb / (2 - 2 * kr)]])
        self.inv = np.linalg.inv(self.fwd).astype(np.float32)
        k = 4 if info["ten"] else 1
        self.off = np.float32([0 if info["full"] else 16 * k, 128 * k, 128 * k])
        self.mul = np.float32([self.peak] * 3 if info["full"] else [219 * k, 224 * k, 224 * k])
        self.gpu, self.key, self.dir = None, None, None

    def __enter__(self):
        if self.ok:
            self.dir = tempfile.TemporaryDirectory(prefix="framebutter_", ignore_cleanup_errors=True)
        return self

    def __exit__(self, *_):
        if self.dir:
            self.dir.cleanup()

    def save(self, planes, name):
        h, w = planes[0].shape
        yuv = cv2.merge([p.astype(np.float32) if p.shape == (h, w) else
                         cv2.resize(p.astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR) for p in planes])
        rgb = cv2.transform((yuv - self.off) / self.mul, self.inv)
        bgr = np.clip(rgb[..., ::-1] * 255 + 0.5, 0, 255).astype(np.uint8)
        cv2.imwrite(os.path.join(self.dir.name, name), bgr, [cv2.IMWRITE_PNG_COMPRESSION, 1])

    def call(self, *args):
        return subprocess.run([str(self.home / RIFE_EXE), *args], cwd=self.home, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=120)

    def __call__(self, key, A, B, t):
        """The frame as float planes, or None after a failure (then the rest of the clip goes on without RIFE)."""
        if not self.ok:
            return None
        try:
            if self.gpu is None:                     # prefer the real graphics card over the built-in one
                seen = [x for x in self.call("-l").stderr.splitlines() if x.startswith("[")]
                self.gpu = next((x[1:].split()[0] for x in seen if "NVIDIA" in x), "auto")
            d = self.dir.name
            if key != self.key:
                self.save(A, "a.png")
                self.save(B, "b.png")
                self.key = key
            out = os.path.join(d, "out.png")
            if os.path.exists(out):
                os.remove(out)
            r = self.call("-0", os.path.join(d, "a.png"), "-1", os.path.join(d, "b.png"), "-o", out, "-s", f"{t:.4f}",
                          "-m", self.model, *(["-g", self.gpu] if self.gpu != "auto" else []))
            img = cv2.imread(out) if os.path.exists(out) else None
            if img is None or img.shape[:2] != A[0].shape:
                raise RuntimeError((r.stderr.strip().splitlines() or ["no picture came back"])[-1])
        except (OSError, RuntimeError, subprocess.SubprocessError) as e:
            self.ok, self.error = False, f"RIFE stopped working: {e}"
            return None
        yuv = cv2.transform(img[..., ::-1].astype(np.float32) / 255, self.fwd) * self.mul + self.off
        return [p if p.shape == q.shape else cv2.resize(p, q.shape[::-1], interpolation=cv2.INTER_AREA)
                for p, q in zip(cv2.split(yuv), A)]


class Mixer:
    def __init__(self, info, strength, rife=None):
        self.rife, self.patched, self.hard = rife, [], 0.0
        self.ten, self.limit = info["ten"], MAX_GHOST[strength]
        self.scale = min(1.0, 1280 / max(info["w"], info["h"]))   # flow is smooth, 1280 is plenty
        self.dis = make_dis()
        self.key = self.val = None

    def flows(self, key, A, B):
        if key != self.key:
            ga, gb = [cv2.resize((p[0] >> 2).astype(np.uint8) if self.ten else p[0], None,
                                 fx=self.scale, fy=self.scale, interpolation=cv2.INTER_AREA) for p in (A, B)]
            f = self.dis.calc(ga, gb, None)
            r = self.dis.calc(gb, ga, None)
            self.key, self.val = key, (f, r, ga, gb)
        return self.val

    def __call__(self, key, A, B, t):
        """Returns the in-between frame, or None when it would look ghosted."""
        f, r, ga, gb = self.flows(key, A, B)
        # flow seen from the in-between moment, blended from both directions
        t0 = -(1 - t) * t * f + t * t * r
        t1 = (1 - t) ** 2 * f - t * (1 - t) * r
        fa, ra = warp(f, t0), warp(r, t1)
        # a point is trusted when going there and back returns to the same place
        ea = np.linalg.norm(fa + warp(r, t0 + fa), axis=2)
        eb = np.linalg.norm(ra + warp(f, t1 + ra), axis=2)
        wa = (1 - t) * np.exp(-ea / 2.0) + 1e-4
        wb = t * np.exp(-eb / 2.0) + 1e-4
        wa = cv2.GaussianBlur(wa / (wa + wb), (0, 0), 1.5)
        err = cv2.blur(np.abs(warp(ga, t0).astype(np.float32) - warp(gb, t1)), (9, 9))
        if float((err > 22).mean()) > self.limit:
            return None
        self.hard = float((err > HARD).mean())
        help_, mask = None, None
        if self.rife and self.hard > MIN_HARD:
            help_ = self.rife(key, A, B, t)
        if help_:
            s = err.shape[1] / 1280
            k = int(25 * s) | 1
            mask = cv2.GaussianBlur(cv2.dilate((err > HARD).astype(np.float32), np.ones((k, k), np.uint8)), (0, 0), max(8 * s, 1))
            self.patched.append(float(mask.mean()))
        out = []
        for n, (a, b) in enumerate(zip(A, B)):
            h, w = a.shape
            sx, sy = w / f.shape[1], h / f.shape[0]
            T0, T1 = [cv2.resize(q, (w, h), interpolation=cv2.INTER_LINEAR) * np.float32([sx, sy]) for q in (t0, t1)]
            W = cv2.resize(wa, (w, h), interpolation=cv2.INTER_LINEAR)
            gx, gy = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
            pa, pb = [cv2.remap(p.astype(np.float32), gx + q[..., 0], gy + q[..., 1], cv2.INTER_CUBIC,
                                borderMode=cv2.BORDER_REPLICATE) for p, q in ((a, T0), (b, T1))]
            mix = pa * W + pb * (1 - W)
            if help_:
                M = cv2.resize(mask, (w, h), interpolation=cv2.INTER_LINEAR)
                mix = mix * (1 - M) + help_[n] * M
            out.append(np.clip(mix + 0.5, 0, 1023 if self.ten else 255).astype(a.dtype))
        return out


def colour_tags(info):
    """Label the raw frames with the source's colours. Setting these as output options instead makes ffmpeg
    convert from "unknown" and shifts the picture slightly."""
    tags = ["range=" + ("pc" if info["full"] else "tv")]
    for name, key in (("colorspace", "color_space"), ("color_primaries", "color_primaries"),
                      ("color_trc", "color_transfer")):
        if info["color"][key] and info["color"][key] not in ("unknown", "reserved", "gbr"):
            tags.append(f"{name}={info['color'][key]}")
    return ["-vf", "setparams=" + ":".join(tags)]


def encoder_args(info, codec, pix):
    if codec == "prores":
        return ["-c:v", "prores_ks", "-profile:v", "3", "-pix_fmt", "yuv422p10le"]
    if codec == "h265" or info["ten"]:
        return ["-c:v", "libx265", "-crf", "8", "-preset", "medium", "-tag:v", "hvc1",
                "-x265-params", "pools=4:log-level=error", "-pix_fmt", pix]
    return ["-c:v", "libx264", "-crf", "10", "-preset", "medium", "-threads", "4", "-pix_fmt", pix]


def render(path, out, info, plan, strength, codec, rife=None):
    src = Frames(path, info)
    tmp = out.with_name(out.stem + ".part" + out.suffix)
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", src.pix, "-s", f"{info['w']}x{info['h']}",
           "-r", info["fps"], "-i", "-",
           "-i", str(path), "-map", "0:v:0", "-map", "1:a?", "-c:a", "copy",
           *colour_tags(info), *encoder_args(info, codec, src.pix), "-movflags", "+faststart", str(tmp)]
    enc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    need = [p[1:2] if p[0] == "copy" else p[1:3] for p in plan]
    oldest = np.minimum.accumulate([min(q) for q in need][::-1])[::-1]
    it, buf, nxt = iter(src), {}, 0
    mixer, made, kept, done = Mixer(info, strength, rife), 0, 0, []
    try:
        for j, p in enumerate(plan):
            while nxt <= max(max(need[j]), j):
                buf[nxt] = next(it)
                nxt += 1
            if p[0] == "copy":
                f = buf[p[1]]
            else:
                f = mixer(p[1:3], buf[p[1]], buf[p[2]], p[3])
                if f is None:
                    f = buf[p[1] if p[3] < 0.5 else p[2]]
                    kept += 1
                else:
                    made += 1
                    done.append(j)
            for q in f:
                enc.stdin.write(q.tobytes())
            for k in [k for k in buf if k < min(oldest[j], j)]:
                del buf[k]
    finally:
        enc.stdin.close()
        code = enc.wait()
        for _ in it:
            pass
    if code:
        tmp.unlink(missing_ok=True)
        raise RuntimeError("ffmpeg could not write the file")
    os.replace(tmp, out)
    return made, kept, done, mixer.patched


# ------------------------------------------------------------------ reporting
def chart(path, before, after, info, cuts, made):
    """Picture of movement per frame: even motion is a smooth line, stutter is a saw."""
    W, H, L = 1600, 330, 60
    rows = [("BEFORE", before, (80, 90, 235))] + ([("AFTER", after, (110, 190, 70))] if after is not None else [])
    img = np.full((H * len(rows) + 20, W, 3), 250, np.uint8)
    top = max(np.percentile(before[1:], 98) * 1.25, 0.1)
    X = lambda i: int(L + (W - L - 30) * i / max(len(before) - 1, 1))
    for r, (name, s, col) in enumerate(rows):
        y0 = H * r + H - 30
        Y = lambda v: int(y0 - (H - 90) * min(v / top, 1.05))
        cv2.putText(img, f"{name}: movement per frame", (L, H * r + 36), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (50, 50, 50), 2, cv2.LINE_AA)
        cv2.line(img, (L, y0), (W - 30, y0), (190, 190, 190), 1)
        for c in cuts:
            cv2.line(img, (X(c), H * r + 50), (X(c), y0), (200, 200, 200), 1)
        pts = np.array([[X(i), Y(s[i])] for i in range(1, len(s))], np.int32)
        cv2.polylines(img, [pts], False, col, 2, cv2.LINE_AA)
        if name == "AFTER":
            for j in made:
                cv2.circle(img, (X(j), y0), 3, (60, 60, 60), -1, cv2.LINE_AA)
        for sec in range(int(len(s) / max(info["fpsf"], 1)) + 1):
            i = sec * info["fpsf"]
            if i < len(s):
                cv2.putText(img, f"{sec}s", (X(i) - 8, y0 + 20), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (120, 120, 120), 1, cv2.LINE_AA)
    cv2.imencode(".png", img)[1].tofile(str(path))


def compare(a, b, out, info):
    stack = "hstack" if info["h"] >= info["w"] else "vstack"
    size = "scale=-2:960" if stack == "hstack" else "scale=1280:-2"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(a), "-i", str(b), "-filter_complex",
                    f"[0:v]{size},setsar=1[a];[1:v]{size},setsar=1[b];[a][b]{stack}=inputs=2[v]", "-map", "[v]",
                    "-an", "-c:v", "libx264", "-crf", "16", "-threads", "4", "-pix_fmt", "yuv420p", str(out)], check=True)


def totals(rep):
    live = [r for r in rep if "unevenness" in r and not r["still"]]
    n = sum(r["end"] - r["start"] for r in live)
    return dict(unevenness=round(100 * sum(r["unevenness"] * (r["end"] - r["start"]) for r in live) / n, 1) if n else 0.0,
                hitches=sum(len(r["hitches"]) for r in live))


def run(path, args):
    info = probe(path)
    m = analyse(path, info)
    n = len(m["step"])
    plan, rep, cuts, kept = make_plan(m, args.strength, args.force)
    todo = sum(p[0] == "mix" for p in plan)
    moved = sum(p[0] == "copy" and p[1] != j for j, p in enumerate(plan))
    res = dict(file=str(path), size=f"{info['w']}x{info['h']}", fps=round(info["fpsf"], 3), frames=n,
               before=totals(rep), frames_to_rebuild=todo, frames_to_shift=moved, too_fast=kept,
               shots=[{k: v for k, v in r.items() if k != "still"} for r in rep])
    if info["vfr"]:
        res["warning"] = "frame rate varies inside this file; convert it to a constant rate first"
    out_dir = Path(args.out) if args.out else path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    after, done = None, []
    if args.mode == "fix":
        if info["vfr"] and not args.force:
            res["result"] = "skipped"
        elif not (todo or moved):
            res["result"] = "nothing to fix, no file written"
        else:
            ext = ".mov" if args.codec == "prores" else ".mp4" if path.suffix.lower() == ".webm" else path.suffix
            out = out_dir / f"{path.stem}_framebutter{ext}"
            with Rife(info) as rife:
                made, ghost, done, patched = render(path, out, info, plan, args.strength, args.codec,
                                                    None if args.no_rife else rife)
            res["rife"] = "off" if args.no_rife else dict(
                frames=len(patched), share_of_picture=f"{100 * float(np.mean(patched)) if patched else 0:.1f}%",
                **({"problem": rife.error} if rife.error else {}))
            m2 = analyse(out, probe(out))
            after = m2["step"]
            # same shot borders as before, so the two numbers compare like with like
            rep2 = [dict(r, **rhythm(after[r["start"] + 1:r["end"]])[1]) if "unevenness" in r else r for r in rep]
            res.update(result="fixed", output=str(out), rebuilt=made, kept_to_avoid_ghosting=ghost,
                       after=totals(rep2), frames_after=len(after))
            if len(after) != n:
                res["warning"] = f"frame count changed from {n} to {len(after)}"
            if args.compare:
                c = out_dir / f"{path.stem}_compare.mp4"
                compare(path, out, c, info)
                res["compare"] = str(c)
    png = out_dir / f"{path.stem}_motion.png"
    chart(png, m["step"], after, info, cuts, done)
    res["chart"] = str(png)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["check", "fix"])
    ap.add_argument("inputs", nargs="+")
    ap.add_argument("--out")
    ap.add_argument("--codec", default="h264", choices=["h264", "h265", "prores"])
    ap.add_argument("--strength", default="normal", choices=["normal", "strong"])
    ap.add_argument("--compare", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--no-rife", action="store_true")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    files = []
    for i in map(Path, args.inputs):
        files += sorted(f for f in i.iterdir() if f.suffix.lower() in VIDEO_EXT
                        and not f.stem.endswith(("_framebutter", "_compare"))) if i.is_dir() else [i]
    bad = 0
    for f in files:
        try:
            r = run(f, args)
        except Exception as e:  # one broken clip should not stop a folder
            bad += 1
            r = dict(file=str(f), error=f"{type(e).__name__}: {e}")
        print(json.dumps(r, ensure_ascii=False), flush=True)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
