# How it works

AI video often has the right pictures at the wrong moments: movement per frame goes 0.4, 1.0, 1.6, 1.0 and repeats.
Adding frames everywhere does not help. Each frame has to be placed at the moment it really shows, and an even clock is
then read back from that.

1. **Measure** (`analyse`): optical flow between neighbours at 480 px wide. A step is the average movement of the
   fastest quarter of the picture, so a locked camera with one moving person still registers.
2. **Split** (`find_shots`): at cuts, and around 4+ repeats of the same frame (a deliberate freeze).
3. **Find the rhythm** (`rhythm`): divide each step by the local average speed, so a real speed-up is not seen as
   stutter. Test repeats of 2 to 6 frames, then look for single stuck frames and the jump next to them.
4. **True times** (`true_times`): add up the step durations to place each source frame on an even clock. Slow drift is
   removed so audio stays in sync.
5. **Plan** (`make_plan`): slide the shot by under half a frame to keep the most real frames, use a source frame that is
   within 0.2 of its slot, otherwise build one from its two neighbours at the right in-between point.
6. **Rebuild** (`Mixer`): OpenCV DIS optical flow both ways at up to 1280 px, warp both neighbours to the middle, trust
   each side where going there and back agrees. If both disagree over too much of the picture, keep a real frame.
7. **Hard spots** (`Rife`): where the two warps differ by more than 10 grey levels, that area (grown a little, soft edge)
   is taken from RIFE instead. Only used when over 0.1% of the picture is hard.

## Two traps

- Tag raw frames with `setparams` before encoding. Tagging with output options makes ffmpeg convert from "unknown" and
  shifts the colours slightly.
- RIFE reads and writes 8-bit RGB. The script converts both ways itself; in 10-bit clips only the patched spots are 8-bit.

## Testing a change

Run `python tests/selftest.py`. For picture quality, take a smooth clip, remove every second frame, rebuild it with
`Mixer` at t = 0.5 and compare with the real frame. On five such pieces of AI video (14 frames each) RIFE on the hard
spots gave the same or better PSNR than optical flow alone, up to +2.2 dB.
