# Using the CLI

Everything here works on a plain Python install with no dependencies, except `render`, which needs numpy from the optional `render` extra, and also [ffmpeg](https://ffmpeg.org/) for a video, and `open`, which needs the `desktop` extra. You need Python 3.10 or newer and [uv](https://docs.astral.sh/uv/getting-started/installation/):

```sh
uv tool install 'golblick[render]'    # with panorama rendering
uv tool install golblick              # without it, no dependencies
uv tool install 'golblick[desktop]'   # rendering and the viewer window
uv tool upgrade golblick              # later, to update
```

For a video, `render` stitches the whole clip into a 360 MP4, steadied; see [Stitch a video](#stitch-a-video).

## Find clips whose master has gone missing

Insta360 cameras write two files for every clip: a full-quality master and a low-resolution proxy. For example:

```
VID_20260227_142557_00_005.insv    master, two HEVC fisheye streams
LRV_20260227_142557_01_005.lrv     proxy, one low-bitrate H.264 stream
```

The ONE R writes each lens to a master of its own (`VID_…_00_….insv` and `VID_…_10_….insv`) and names its proxy `LRV_…_11_….insv`.

A clip trimmed and saved by the Insta360 app has a number in brackets added to both names, such as `VID_20260227_142557_00_005(1772377200000).insv`. golblick pairs the two and steadies the clip from where the cut starts.

The proxy is the same two fisheye circles at low resolution, so while the master is there it's just taking up space. If the master gets deleted, though, the proxy is all that's left of that clip, and nothing tells you. `triage` finds those clips. It goes by filename, so it's quick on a whole photo library, and it doesn't change or delete anything:

```sh
$ golblick triage ~/Photos/Trips
  13 clip(s), 2 photo(s)
    paired          8
    master only     0
    orphan proxy    5

  ORPHANED PROXIES -- the master is missing, so the low-resolution
  proxy is the only surviving copy of these clips:
       1.8 GiB  Feb 2026/LRV_20260228_112240_01_006.lrv
     956.7 MiB  Feb 2026/LRV_20260228_112240_01_007.lrv
     ...

  3.8 GiB exists only as proxy.
  Whether that was deliberate is not recorded in the files -- check before deleting.

  4.2 GiB of proxies duplicate a master that is still present.
```

`--json` gives the same report as JSON.

## Inspect a file

```sh
$ golblick probe IMG_20260314_090809_00_007.insp
  vendor      insta360
  trailer     version 3, 4.7 MiB at offset 7775494, pad 32
  records     5
    0x0300  imu                   2000 bytes
    0x0101  metadata              2956 bytes
    ...
  metadata
    model       Insta360 X5
    firmware    v1.10.7_build2
    dimensions  5888x2944
  calibration 4 model(s)
    field 5    equidistant   2 lenses x 6 params, reference 10752x5376, scale x0.547619
    field 111  mei-extended  2 lenses x 27 params, reference 10752x5376, scale x0.547619
```

Add `-v` to print the calibration parameters themselves. The full output also includes the camera's serial number, so leave it out of anything you post publicly.

## Report a problem, or a camera golblick hasn't been tested with

There are three kinds of report, and `report` works out which one applies. For the Insta360 OneR, X3 and X5, which golblick has been tested with, it's a problem with a photo or a video: it renders wrongly, or doesn't open or play. On a video, the report describes the opening frame and the motion record that steadying uses, and for a clip saved as two files it's the `_00_` file that carries the camera's data. Any other model is an untested camera, which is worth reporting whether the result looks right or not, because nobody has checked it yet.

`report` prints a summary of the file. It leaves out the file's name (Insta360 names carry the date and time), its folder and the camera's serial number, so you can paste it as it is:

```sh
$ golblick report IMG_20260314_090809_00_007.insp
```
```
golblick 0.4.0, Python 3.13.15
file         .insp, 26.8 MiB
vendor       insta360
model        Insta360 X5
firmware     v1.11.10_build1
tested       yes
...
preview      2560x1280 nv12 equirectangular
source       11904x5952 jpeg dual-fisheye
levelling    gravity, from this file's inertial record
```

After the report it prints a link to the right issue form on GitHub, with the report already filled in, so you only add what you saw. The `tested` line says which kind it is.

If golblick can't read part of the file, that line says what failed and the rest of the report carries on. For a file it doesn't recognise at all, it says what the file looks like instead, for example a plain JPEG with none of the camera's data, or a copy whose end is all zeros.

## Send photos to someone without your location

An original `.insp` holds where the photo was taken (twice: in the EXIF, and again in the camera's own data), when, and the camera's serial number. `share` writes copies without them:

```sh
$ golblick share IMG_20260314_090809_00_007.insp IMG_20260314_091102_00_008.insp
golblick-share/IMG_00000000_000000_00_001.insp  from IMG_20260314_090809_00_007.insp
  cleared: serial number, capture time, location (camera metadata), file name in camera metadata, description, date 0x0132, date 0x9003, date 0x9004, GPS (7 entries)
golblick-share/IMG_00000000_000000_00_002.insp  from IMG_20260314_091102_00_008.insp
  ...
```

Everything else stays exactly as the camera wrote it, so the copies render the same as the originals, in golblick and in Insta360 Studio. Before writing each copy, `share` searches all of it for the serial number, the coordinates and the date, and refuses if any of them is still there. It can't change what's in the picture, so look at the photos before you send them. `-o` picks the folder; it won't overwrite a copy that's already there.

## Get the camera's own preview

Insta360 stills carry the camera's own preview, which is larger and more useful than the 320×160 EXIF thumbnail:

```sh
$ golblick preview IMG_20260314_090809_00_007.insp -o preview.png
  2560x1280  nv12  equirectangular
```

What you get depends on the camera, and the command says which you got:

| Camera | Preview | Viewable as a panorama? |
|---|---|---|
| X5 | 2560×1280, stitched and horizon-levelled on the device | yes |
| X3, OneR | 1920×960, the dual-fisheye pair | no, it still needs stitching |

`golblick thumb` extracts the small EXIF thumbnail, with the same caveat: it is a stitch on an X5 and the fisheye pair everywhere else.

## Render a panorama

`render` projects the lens pair into an equirectangular image and writes the GPano XMP that tells a viewer it is a sphere rather than a wide photograph.

```sh
$ golblick render IMG_20260314_090809_00_007.insp -o pano.jpg -w 4096
  pano.jpg  (1.9 MiB)
    4096x2048  equirectangular  from 6080x3040
    field of view  194 degrees (the camera's measured value)
    lens model     equidistant, measured correction
    levelling      roll -91.11 degrees, from the calibration
                   this corrects the sensor mounting, not how the camera was held
    lens agreement +0.858  (a wrong convention scores about +0.02)
```

It projects from the full-resolution frame, not the embedded preview: on a OneR that is 6080×3040 rather than 1920×960. Output is JPEG unless the filename ends in `.png`.

Given a video and an `-o` ending in `.jpg` or `.png`, `render` renders only the clip's opening frame. On a OneR or X3 the camera stores that frame in the `_00_` file at full size, and decoding it needs ffmpeg. An X5 video stores a stitched panorama of its opening frame instead, so `golblick preview` already gives you one.

Two lines in that output are worth reading:

- **Lens agreement** scores the render against itself, by correlating the two lenses where they overlap. Around +0.7 to +0.9 is a correct projection, and +0.02 means something is wrong. It cannot see everything; [accuracy.md](accuracy.md) says what it misses.
- **Levelling** says which route was used, best first:
  - *Aligned to the camera's own levelled stitch*: the file carries a panorama the camera stitched and levelled itself (on the cameras tested, only the X5 does), and the render is turned to match it. It also faces the same way as the camera's panorama.
  - *From gravity*: the file, or another frame from the same shutter press, carried an inertial record, so pitch and roll are both corrected. On an X5 this is only used if aligning to the stitch fails: some X5 records cover several seconds of the camera being moved, and one of those rendered upside down from gravity alone.
  - *From the calibration* is the fallback: it corrects the sensor's mounting angle, which is 91° on a OneR, but not how the camera was held, so a tilted shot stays tilted.

`--level` forces the choice. `stitch`, `imu` and `calibration` fail rather than quietly falling back, which is what you want when comparing them.

Whichever route levels it, a photo's panorama is turned so that its middle is the middle of Insta360 Studio's export of the same photo. That's a fixed direction relative to the camera, not a choice of the interesting part of the scene. A stitched video is turned the same way, so it starts facing the middle of Studio's export of the clip.

The file does not say what angle the rim of each fisheye circle corresponds to, and on the OneR and X3 it doesn't say how far the lens departs from the equidistant model the calibration describes. Both are measured per camera and applied automatically: 194° for a OneR, 192° for an X3 and 197.5° for an X5, and a radial correction of up to 1.75° on the OneR and X3. An X5 file carries a second calibration that describes its lens shape, and golblick reads the correction from that. A video uses the same angle; it only keeps less of the sensor, which the file records. `--field-of-view` overrides the angle. The [format notes](formats/insta360-agent-notes.md#the-equidistant-model-is-close-but-not-exact) say how they were measured.

Clip-on lens guards narrow that angle by about 2%, and the file does not record whether they were fitted. On an X5, `render` works it out from the picture: it tries both angles and keeps the one at which the two lenses agree clearly better where they overlap, and assumes no guards when neither wins. The output's `lens guards` line says what it decided. `--lens-guards on` or `off` overrides it.

### What the metadata does and does not claim

The geometry fields are written, including the cropped-area fields: a partial panorama without them gets stretched around the whole sphere, which looks plausible rather than broken.

The pose fields are deliberately left out. `PoseHeadingDegrees` would state which compass direction the centre faces, and nothing in the file fixes that. `PosePitchDegrees` and `PoseRollDegrees` would assert the panorama is level, which is only as true as the levelling. A viewer that finds no pose fields assumes an unknown heading and a level horizon, which is the honest claim; a written `0.0` would look exactly like a measured one.

## Look around in a photo or video

`open` shows a photo as a sphere in golblick's own viewer window: drag to look around (let go while moving and it carries on turning), scroll or `+` and `-` to zoom, double-click or `F` for full screen, `Esc` to leave it. A bar of buttons along the bottom does the same by touch or click, and pinching zooms on a touchscreen or touchpad. It needs the `desktop` extra.

```sh
golblick open IMG_20260314_090825_00_008.insp
```

Nothing is rendered first: the graphics card projects the two lenses as it draws, with the same lens model and corrections as `render`, so the photo is on screen in about a second. A few seconds later the view updates with what takes longer to work out: where the seam between the lenses goes, and on an X5 whether lens guards were fitted and how the camera's own stitch levels it.

**Open facing this way**, in the bar's **⋮** menu, makes the current view the one the photo opens with, and **Reset point of view** goes back to the default, the middle of the panorama. The bar and its menu are the same as in the Nextcloud app's sphere view. The views are kept in `~/.local/share/golblick/views.json`, by file name and size, never in the photo. If that file is ever damaged, golblick starts a new one and keeps the old one beside it as `views.json.damaged`.

`open` plays a video the same way, straight from the `.insv` with nothing stitched first, steadied as it plays. It needs ffmpeg. A second bar along the bottom has the same controls as the Nextcloud app's player: play and pause, the time and a seek bar, a button that switches steadying off, one that locks the direction the view faces (on unless you turn it off, like Direction Lock in Insta360 Studio), and the sound's mute and volume, which are remembered. On the keyboard, Space plays and pauses, Shift with the left or right arrow skips 5 seconds, Home goes back to the start, and M turns the sound off and on. A skip or seek takes half a second to a second to show. While it plays, the bars and the pointer fade after 3 seconds. Moving the mouse brings the pointer back. Moving it to the bottom of the window brings the bars back too, and so does a click or tap that doesn't drag; dragging to look around leaves them hidden. On a OneR or X3 either of the clip's two files will do, as long as both are in the same folder. A few seconds after a clip starts, the seam between the lenses moves to where they agree, as it does in a stitched copy, and an X5 clip shot with lens guards is shown at their narrower field of view. Video plays best when the graphics decode it: an NVIDIA card, or AMD graphics through VA-API (Intel's should work the same way, but hasn't been tried yet). VA-API needs ffmpeg built with HEVC and the driver package, `mesa-va-drivers` on Ubuntu; Fedora's own ffmpeg and Mesa leave H.264 and HEVC out, so take both from RPM Fusion. The Radeon 860M built into a Framework Laptop 13 decodes an X5 clip four times as fast as it plays. Elsewhere, or when the card can't decode a clip, ffmpeg decodes it on the processor: OneR and X3 clips keep up there, but X5 clips don't on a typical desktop processor, so the player skips ahead every few seconds to stay in time with the sound, and says so. To decode on the processor anyway, set `GOLBLICK_DECODE=cpu`.

To keep only part of a clip, choose **Trim** in the bar's **⋮** menu. The player's bar then shows the whole clip with two handles: drag them to the start and end of the part to keep, or go to a frame and press I or O (or the buttons either side of the track) to put the start or end there. Playing plays only the part chosen. The button after the track chooses the whole clip again. ✓ or Enter saves the trim, and ✕ or Esc goes back to how it was. Afterwards the seek bar and the time cover only the part kept. The clip itself is never changed: the trim is kept in `views.json` with the clip's opening view, and `render --trimmed` stitches only that part.

If the Nextcloud desktop client syncs your photos and your server has the golblick app, **Link to Nextcloud** in the **⋮** menu (or `golblick link`) keeps opening views and trims of synced files on the server, so a clip trimmed here plays trimmed in Nextcloud and the other way round. Your browser asks you to log in and allow golblick; the server then gives golblick a password of its own, stored in your desktop keyring, which you can revoke in Nextcloud's security settings. The server is the one the desktop client syncs with, so there's nothing to set up. If the client syncs two accounts, link each of them: log in to the other one in your browser and link again from one of its files. Offline, changes are kept on this computer and sent the next time the file is opened; if a file was changed in both places, the newer change wins. A file that's read-only on Nextcloud can't be given a view or a trim here either. **Unlink from Nextcloud** (or `golblick link --forget`) unlinks and revokes the password.

If [Orbis Reframe](https://github.com/Schabo/orbis-reframe) is installed, **Edit in Orbis Reframe** in the **⋮** menu opens the clip in it, to edit and reframe. Orbis 0.13.1 or newer can open the trimmed version of the video, and the trim points can be adjusted in Orbis. Older Orbis versions can only open the entire, untrimmed clip. It's offered for any camera's original clip; if Orbis cannot open the clip, it will say so (e.g. Orbis 0.12.0 or below cannot open OneR clips and will display an error).

To open photos and videos by double-clicking them, run this once:

```sh
golblick desktop install
```

It gives `.insp` and `.insv` files types of their own, as kinds of JPEG and MP4 so your other image viewers and video players still offer to open them, makes `golblick open` the default for both, and installs golblick's icon. Everything goes in your own `~/.local/share`, and `golblick desktop uninstall` removes it. Files are recognised by their extension; `open` checks the content and refuses anything that isn't an Insta360 photo or video. `.lrv` files are left as ordinary MP4s. If you ran `desktop install` before videos were added, or before it had an icon, run it again. From the AppImage, `golblick-<version>-x86_64.AppImage desktop install` registers the AppImage file itself, and an AppImage started without a file offers to do it; **Set up double-click** in the viewer's **⋮** menu asks again.

Thumbnails come from your file manager, not from golblick. Because the files count as JPEGs and MP4s, a photo gets the small panorama the camera stores in it (the fisheye pair on a OneR or X3), and a video gets one lens's fisheye circle. In KDE's Dolphin both appear once previews are on.

## Stitch a video

`render` on a video stitches the whole clip into a 360 MP4 next to it, steadied from the camera's motion sensor, with the sound copied across and the file marked as 360° video so that players and Memories treat it as one. It needs ffmpeg on the PATH as well as the `render` extra. On a OneR or X3, give it the `_00_` file; the `_10_` file holding the other lens has to be in the same folder.

```sh
$ golblick render VID_20260126_115034_00_011.insv
VID_20260126_115034_00_011.360.mp4
  sensor crop    5312 of 5376 per lens, from the file
  lens guards    detected: the lenses agree at 193.2 degrees, not 197.5
  field of view  193.2 degrees (the camera's measured value, less for lens guards)
  seam           aimed and routed
  levelling      from gravity at the opening (inertial record)
  steadying      follows the camera's turns, 337 frames from the motion record
  shutter        rolling shutter undone, 21.2 ms readout
  335 frames at 2880x1440, tables made by 8 processes
  done: 14.8 MiB in 2:41
```

The stitch is the one the [Nextcloud app](../nextcloud-app/README.md#videos) makes: the same lens model, one seam chosen for the whole clip, and the lenses' brightness blended across a wider band than their detail, so a difference between them fades in over a few degrees. The steadying is applied in the same pass, so the picture is resampled only once. The same pass also undoes the rolling shutter, the stretch and squeeze a fast turn leaves in each frame because the sensor reads it a row at a time. `--no-steady` gives the plain stitch, levelled at the start only, and `--lock` keeps the direction the clip opens in instead of following the camera's turns. The default size is 2880 × 1440; `-w` changes it. `--start` and `--end` stitch only part of the clip, given in seconds or as `m:ss`, and `--trimmed` stitches only the trim saved in the player.

It is slow, because every frame gets its own projection. On a desktop with 16 threads, at 2880, each second of video took 8 to 11 seconds on OneR and X3 clips and 19 on an X5 clip. The work is spread over half the machine's threads, fewer if memory is short, and `--jobs` sets the number.

## Steady a video

`stabilise` works out, from the camera's motion sensor, the rotation that steadies each frame of a 360 video, and writes it as JSON next to the clip:

```sh
$ golblick stabilise VID_20260126_115034_00_011.insv
VID_20260126_115034_00_011.stabilise.json  337 frames
```

Each frame gets a rotation (a quaternion, `w, x, y, z`) from the frame as rendered, levelled at the clip's opening, to the steadied view, along with the time it was captured. The steadied view keeps the horizon level and follows the camera's turns, smoothed over a couple of seconds. That differs from Insta360 Studio's FlowState, which follows turns much more slowly. With `--lock` it keeps the direction the clip opens in instead, like Studio's Direction Lock. It needs nothing installed beyond golblick, and takes about 13 seconds for a 30-minute clip. The Nextcloud app uses the same calculation when it plays a video; [accuracy.md](accuracy.md) has how it compares with Studio.

---

🤖 Generated with [Claude Code](https://claude.com/claude-code)
