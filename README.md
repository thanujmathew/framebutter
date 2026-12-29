# FrameButter

**Makes choppy AI video smooth.** A skill for Claude Code that also works on its own from the command line.

AI video tools often make clips where one frame barely moves and the next jumps too far. You see it as a small, constant
stutter. FrameButter finds those frames and rebuilds only them. Length, frame rate and audio stay the same, and your
original file is never changed. Everything runs on your own computer.

## Before and after

Before is on the left, FrameButter on the right. Each clip plays at normal speed, then slowed down 3x.
Click a normal-speed preview to download the full video.

**Talking to camera**: 93 stuck frames down to 6 over the full 30-second clip

[![Talking to camera, before and after](docs/examples/talking.webp)](docs/examples/talking.mp4?raw=true)

Slowed down 3x:

![Talking to camera, slowed down 3x](docs/examples/talking-slow.webp)

**Fast action**: 30 stuck frames down to 6. Some very fast frames were left alone on purpose

[![Fast action, before and after](docs/examples/biker.webp)](docs/examples/biker.mp4?raw=true)

Slowed down 3x:

![Fast action, slowed down 3x](docs/examples/biker-slow.webp)

**Fine lines**: uneven movement down from 22% to 13%

[![Fine lines, before and after](docs/examples/waves.webp)](docs/examples/waves.mp4?raw=true)

Slowed down 3x:

![Fine lines, slowed down 3x](docs/examples/waves-slow.webp)

**Close-up**: uneven movement down from 27% to 18%

[![Close-up, before and after](docs/examples/house.webp)](docs/examples/house.mp4?raw=true)

Slowed down 3x:

![Close-up, slowed down 3x](docs/examples/house-slow.webp)

These numbers come from FrameButter's own movement measurement, with RIFE installed.

### What it measures

![Movement per frame before and after](docs/before-after-chart.png)

*A test clip made by code, with every fourth frame stuck. A jagged line is stutter, a flat line is smooth motion. Dots mark rebuilt frames.*

## Install

With [Node.js](https://nodejs.org) installed, run:

```
npx skills add thanujmathew/framebutter -g
```

FrameButter also needs [FFmpeg](https://ffmpeg.org/download.html), [Python 3](https://www.python.org/downloads/) and two
Python packages:

```
pip install numpy opencv-python
```

**Without Node.js:** download this page as a ZIP and put the folder in your Claude skills folder, named `framebutter`:

- Windows: `C:\Users\<you>\.claude\skills\framebutter`
- macOS and Linux: `~/.claude/skills/framebutter`

### RIFE (optional, recommended)

RIFE gives cleaner edges where one thing passes in front of another. Without it FrameButter still works.

1. Download a build with the 4.25 models from [TNTwise/rife-ncnn-vulkan](https://github.com/TNTwise/rife-ncnn-vulkan/releases).
2. Unzip it into `.framebutter/rife` in your home folder, so the program and the `rife-v4...` folders sit directly
   inside. Or put it anywhere and set `FRAMEBUTTER_RIFE` to that folder.

## Use

In Claude Code, say: **"framebutter this clip"** and give it a file or a folder.

Or run it yourself:

```
python scripts/framebutter.py check "clip.mp4"
python scripts/framebutter.py fix "clip.mp4" --compare
```

`check` only makes a chart. `fix` writes `clip_framebutter.mp4`. Add `--codec prores` if you will grade the clip.

Use the raw AI clip, before editing, grading, captions or upscaling.

## What it can't do

- Fix bad hands, flicker, strange physics or a clip that hardly moves
- Make slow motion or turn 24 fps into 60 fps
- Promise a perfect frame every time. Very fast movement can look a little soft, so watch the result
- Stay perfect where a stutter suddenly stops: one small jump can remain at that point, as at the end of the chart above

Tested on Windows 11 with an NVIDIA card. macOS and Linux should work but have not been tested.

## Credits

- **[Smoothr](https://promptr-studios.com/smoothr/) by PROMPTR Studios** is where the idea was born. The overall approach
  was learned by studying how Smoothr works. FrameButter's code was written separately, and the project is not connected
  to or endorsed by PROMPTR Studios.
- **RIFE** by [hzwer and contributors](https://github.com/hzwer/Practical-RIFE), run through
  [rife-ncnn-vulkan](https://github.com/nihui/rife-ncnn-vulkan) by nihui and the TNTwise builds. Not included here.
- Built with FFmpeg, OpenCV and NumPy.

## Licence

The code is MIT. See [LICENSE](LICENSE). The example videos in `docs/examples` are only there to show the result. They are
not covered by the MIT licence, so please do not reuse them.
