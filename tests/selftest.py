"""Makes a smooth clip and a stuttering copy by code, repairs the copy and compares it with the smooth one.
  python tests/selftest.py [folder to keep the files in]"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import cv2
import numpy as np

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "framebutter.py"
W, H, N = 640, 360, 72


def scene(i):
    rng = np.random.default_rng(3)
    wall = cv2.GaussianBlur(rng.integers(0, 256, (H, W + 400), np.uint8), (0, 0), 5)
    wall = cv2.normalize(wall, None, 60, 200, cv2.NORM_MINMAX)
    x = 3.0 * i
    img = cv2.warpAffine(wall, np.float32([[1, 0, -x], [0, 1, 0]]), (W, H), flags=cv2.INTER_LINEAR)
    img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    cv2.circle(img, (int((60 + 6.0 * i) * 16), 180 * 16), 45 * 16, (40, 120, 230), -1, cv2.LINE_AA, 4)
    return img


def write(path, frames):
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}", "-r", "24",
                          "-i", "-", "-c:v", "libx264", "-crf", "8", "-pix_fmt", "yuv420p", str(path)], stdin=subprocess.PIPE)
    for f in frames:
        p.stdin.write(f.tobytes())
    p.stdin.close()
    assert p.wait() == 0


def read(path):
    c, out = cv2.VideoCapture(str(path)), []
    while True:
        ok, f = c.read()
        if not ok:
            return out
        out.append(f)


def run(clip, out):
    r = subprocess.run([sys.executable, str(SCRIPT), "fix", str(clip), "--out", str(out)], capture_output=True, text=True, encoding="utf-8")
    return json.loads(r.stdout.splitlines()[-1])


def psnr(a, b):
    return 10 * np.log10(255 ** 2 / max(np.mean((a.astype(np.float32) - b) ** 2), 1e-9))


def main(folder):
    good = [scene(i) for i in range(N)]
    held = [i for i in range(4, N - 4, 4)]
    bad = [good[i - 1] if i in held else f for i, f in enumerate(good)]
    write(folder / "smooth.mp4", good)
    write(folder / "stutter.mp4", bad)
    same, fixed = run(folder / "smooth.mp4", folder), run(folder / "stutter.mp4", folder)
    new = read(fixed["output"])
    before = np.mean([psnr(bad[i], good[i]) for i in held])
    after = np.mean([psnr(new[i], good[i]) for i in held])
    checks = {
        "smooth clip left alone": same["result"].startswith("nothing"),
        "stuck frames found": fixed["before"]["hitches"] >= len(held) - 2,
        "stuck frames gone": fixed["after"]["hitches"] == 0,
        "frame count kept": len(new) == N,
        f"rebuilt frames closer to the truth ({before:.1f} -> {after:.1f} dB)": after > before + 3,
    }
    for name, ok in checks.items():
        print("PASS" if ok else "FAIL", name)
    print("RIFE:", fixed["rife"])
    return all(checks.values())


if __name__ == "__main__":
    if len(sys.argv) > 1:
        Path(sys.argv[1]).mkdir(parents=True, exist_ok=True)
        sys.exit(not main(Path(sys.argv[1])))
    with tempfile.TemporaryDirectory() as d:
        sys.exit(not main(Path(d)))
