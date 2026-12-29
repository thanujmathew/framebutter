---
name: framebutter
description: "FrameButter: repairs stutter in AI-generated video clips, locally and free. Measures how far the picture moves on every frame, finds stuck frames and uneven fast/slow rhythm, and rebuilds only those frames, with RIFE (optional) on the spots where one thing passes in front of another. Same length, frame rate and audio; the original is untouched. Use when the user says \"framebutter\", or that a clip stutters, is choppy, jittery, jerky, laggy or not smooth, asks to smooth an AI clip, or wants a folder of AI clips checked for stutter. Not for slow motion, speed ramps, camera shake, or converting 24 to 60 fps."
---

# FrameButter

Everything is done by `scripts/framebutter.py` in this skill's folder. It needs ffmpeg and ffprobe on PATH, and Python
with numpy and opencv-python (`pip install -r requirements.txt`). RIFE is optional; the README says where to get it.

## Steps

1. **Check first.** This writes only a small chart picture.
   `python <skill folder>/scripts/framebutter.py check "<clip or folder>" --out "<folder>"`
2. **Fix** the clips that need it.
   `python <skill folder>/scripts/framebutter.py fix "<clip>" --out "<folder>" --compare`
   This writes `<name>_framebutter.mp4`, `<name>_motion.png` (movement per frame, before and after) and, with
   `--compare`, a before/after video.
3. **Look before saying it is good.** Pull several rebuilt frames (the dots on the chart) at full size. Check hands,
   faces, thin lines and things crossing each other: rebuilt frames go wrong there first and the numbers cannot see it.
4. **Report** in plain words: frames rebuilt, stuck frames before and after, what was left alone and why. The final
   call is the user's eye at normal speed.

One JSON line is printed per clip. Allow one to two minutes per 10 seconds of 1080p; run long jobs in the background.

## Options

| Option | Use it when |
|---|---|
| `--codec prores` | the clip is going to be graded or edited |
| `--strength strong` | many frames were left alone (`too_fast`, `kept_to_avoid_ghosting`) and stutter is still visible. More risk of smearing |
| `--force` | a shot was skipped as "animation held on 2s" but it is live-action style footage |
| `--no-rife` | speed matters more than clean edges |

## Reading the result

- `beat: 4` = the movement repeats a fast/slow pattern every 4 frames, common in AI video.
- `hitches` = stuck frames. `unevenness` = average % that movement jumps around. Real action never reaches 0, so
  compare before with after.
- `rife` = how many rebuilt frames had a hard spot and how much of the picture RIFE filled. `problem` means RIFE was
  missing or stopped, so look harder at crossings.
- "nothing to fix" is a valid answer. Do not force a repair on a clip that is already even.

## Good to know

- Run it on the raw AI clip, before cutting, grading, captions or upscaling.
- It cannot fix warped hands, flicker, bad physics or a clip that barely moves.
- Cuts and deliberate freeze frames are detected and left alone.

To change how it works, read `references/how-it-works.md`.
