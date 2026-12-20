# How good are the panoramas?

On the three cameras tested, close to what Insta360 Studio 6.0.6 on Windows 11 produces. Horizons are level to about a degree, the two lenses line up to within a few pixels, and the main visible flaw is where something close to the camera crosses the line between the lenses.

This page says how that was checked, and what the *lens agreement* number that `golblick render` prints does and doesn't tell you.

## Numbers

| Check | Result | Compared against |
|---|---|---|
| Horizon level, OneR | median error 0.4°, 90% within 2.4°, over 372 photos | Insta360 Studio's levelled exports of the same photos |
| Horizon level, X3 | median error 0.9°, 90% within 1.7°, over 38 photos | the same |
| Horizon level, X5 | median 0.4°, 90% within 1.2°, worst 3.0°, over 47 photos | the panorama the X5 stores, which the render is aligned to; the 48th is an all-black exposure and is levelled from the motion sensor instead |
| Photos levelled | 1,432 of 1,438 (the other 6 have no trailer to read) | |
| Steadied video, horizon | median 0.4–2.3° from Studio's, on six clips from all three cameras (unsteadied: 0.7–11.8°) | Insta360 Studio's FlowState exports of the same clips |
| Steadied video, shake left | 0.08–0.9° rms of yaw (unsteadied: 0.14–6.6°) | the same |
| Where each lens's picture lands, OneR | median 3.0 px off at 2048 px wide (9.8 px before the lens correction) | Insta360 Studio's exports, on scenes not used to measure the correction |
| Same, X3 | about 1 px (about 3–4 px before) | the same, but only two scenes |
| Same, X5 | median 2.1 px (11.1 px as a plain equidistant lens), with the lens shape read from the file (see below) | the panorama the X5 stores, 45 photos |

Insta360 Studio exports were made with its stitching optimisation switched off, so they show where the camera's calibration puts things rather than Studio's extra per-photo warping. On X5 photos, Studio's horizon and the horizon of the panorama the camera stores agree to within 0.03°, so for levelling the two references are effectively the same thing.

## What's still visible

- **Near objects at the seam.** The two lenses don't sit at the same point, so they see something a metre away from slightly different angles, and no fixed projection can make both views line up. golblick moves the seam, per photo, to where the two lenses agree best, which can steer it around a nearby subject, but anything close that the seam can't avoid will still show a break. Insta360 Studio's *Optical Flow* stitching handles this somewhat better. For videos, the Nextcloud app chooses how the lenses meet once per clip, and on an X3 or X5 it can line up a subject that stays near the camera for the whole clip. Anything closer than about 12 cm is seen by only one lens at a time, and no stitching can join it.
- **Brightness differences between the lenses.** Each lens exposes slightly differently. In a photo the camera has mostly evened that out, and golblick blends across the seam without correcting the exposure further. In a video the camera hasn't. Stitched copies and the desktop player blend the lenses' brightness across a wider band than their detail, so a difference fades in over a few degrees instead of making a line; where the sun brightens one lens and not the other, a soft arc can still show along the seam.

## The *lens agreement* line

`golblick render` prints a number like `lens agreement +0.858`. Each lens sees a little more than half the sphere, so there is a band both lenses see. The number is how closely the two lenses' pictures of that band match.

Around +0.7 to +0.9 means the projection is right. Around +0.02 means something is badly wrong, usually a camera golblick doesn't understand yet.

It is a quick sanity check and not a quality score. Because it only compares the lenses with each other, it can't tell you whether the panorama is upside down, mirrored, or tilted, and it can't see errors that move both lenses the same way. It also depends on the scene: a photo of a plain wall scores lower than a busy street even when both are stitched equally well. So don't use it to rank photos against each other. If you are checking a new camera, look at the picture too: text in the scene shows a mirror at a glance, and a horizon or a straight edge shows whether the lenses line up across the seam.

On the X5, both references move the lens picture by a different amount in every scene (from 0.1° to 2.9°), so a lens curve fitted to them made other photos no better. X5 files carry a second, richer calibration that describes each camera's lens, and golblick reads the curve from that instead, with nothing fitted to a reference. Measured where each lens appears alone, it brings 43 of 45 photos closer to the camera's own panorama. The other two are photos where golblick misjudges whether lens guards were fitted.

For the method behind each measurement, see the [research notes](formats/insta360-agent-notes.md).

---

🤖 Generated with [Claude Code](https://claude.com/claude-code)
