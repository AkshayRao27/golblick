# Changelog

The Nextcloud app's changes. Versions before 0.8.1 are in the [releases on GitHub](https://github.com/AkshayRao27/golblick/releases), which also cover the command-line tool and the desktop viewer. From 2026.12.0 a version is the year, the month and a count of that month's releases.

## Unreleased

### Fixed

- With Nextcloud's Imaginary preview provider switched on, `.insp` thumbnails showed the two fisheye circles instead of the panorama. Nextcloud tries the providers of a type in order of the length of their patterns, and Imaginary's is longer than golblick's was.

## 2027.1.0 - 2027-01-02

### Fixed

- On Nextcloud AIO, each Nextcloud update deletes `config/mimetypemapping.json`, and with it the `.insp` and `.insv` registration. A `.insp` photo added after that got no panorama and didn't appear in Memories, and a `.insv` video got no thumbnail. golblick now registers both again during the update, if they were registered before.
- A photo or video with a damaged metadata record could make golblick read it in circles until PHP ran out of memory. With such a clip in the library, stitching stopped there every time, and older clips were never stitched. The file is now refused, as the command-line tool does.
- After a server restart, golblick could take an unrelated process for the stitch it had been running: it waited an hour or more for it, then tried to stop that process. It now checks that the process is its own ffmpeg.
- A trimmed clip's copy could play from the wrong place, with the wrong steadying, while the clip waited to be stitched again: after changing the video size, after an upgrade that stitches clips again, or after clearing the trim of a clip whose full copy was gone.
- One stitched copy that couldn't be saved next to its clip, in a read-only folder for example, kept every other copy from being saved, and a trimmed clip there was cut again and again. golblick now moves on to the others and tries that one again after an hour.
- A cut to a trim that a server restart interrupted is started again, and a trim changed while **Save each stitched copy next to its clip** was off is cut once it's back on. Both used to leave the copy as it was.
- A clip whose storage was offline when it was first played stayed unsteadied after the storage was back, and a clip whose steadying data had been lost from the app's data couldn't be stitched. Both are now worked out again.
- An opening view or trim set while golblick was still working out where the clip faces could be lost.
- A clip that couldn't be stitched could leave tens of MB of work files in the app's data.
- The thumbnails of the stitched copies were deleted, to be made again, every time the app was enabled or `occ maintenance:repair` ran, which on Nextcloud AIO is every update. That happens once now.
- Opening **Trim** on a clip whose copy had been cut to its trim, and saving without changing anything, cleared the trim. It now sends nothing. To clear the trim there, choose **Play entire video** and save.
- Choosing **Trim** before the video had loaded offered a single frame to keep, and saving that cleared the clip's trim or cut it to one frame. Now it says that the video has to load first.
- A trim that couldn't be saved was still used by the open player until the page was reloaded. The player now goes back to the trim that's saved.
- A video that broke off while playing, because the connection was lost for example, showed nothing or "Buffering…" for good. It now says that it can't be played any further.
- Pausing a video just as it opened, before it had started, made it play anyway, muted.
- A clip opened before it was stitched kept showing its first frame after the stitch was done, until the page was reloaded.
- While trimming, pressing Enter with **Cancel** in focus saved the trim.
- The setup check and the README said that `--path` and `--user` limit `occ memories:index --force` to some folders. They don't: `--force` makes Memories index the whole library again. Both now suggest **Refresh metadata** in Memories first, which indexes only the photos you select.

## 2026.12.2 - 2026-12-23

### Fixed

- OneR and X3 photos and videos are levelled closer to Insta360 Studio: a photo's horizon is now a median 0.4° from Studio's on the OneR, where it was 1.8°, and 0.3° on the X3, where it was 0.9°. Each camera's motion sensor sits slightly turned from its lenses, and golblick now allows for it. After the upgrade, OneR and X3 previews are made again and their clips are stitched again, each playing its old copy until the new one is ready. X5 previews and copies are kept.
- A video that needs to buffer now says "Buffering…" in the middle of the picture. It used to just stop, with the controls still showing it playing, and look stuck. A stitched copy is about 20 Mbit/s, more than many connections from outside the server's network carry, so there it can stop now and then to catch up.
- A clip that couldn't be stitched because a file golblick keeps for it couldn't be read was listed in the admin settings with no reason. It now names the error and where it came from, and the server log has the full trace.

## 2026.12.1 - 2026-12-14

### Changed

- When Nextcloud has no preview of a photo or video, the sphere view now says so, instead of only that it could not be shown, and points an administrator to golblick's admin settings, which check that Nextcloud treats `.insp` files as images.
- **Report to golblick** shows the file type Nextcloud stored for the file, and says when it isn't the one golblick needs.

### Fixed

- On a phone or tablet, a playing video's controls didn't come back once they had faded, so there was no way to pause it or go back. A tap on the picture brought them back, and the finger lifting faded them again at once. A tap now shows them, and another hides them.
- A OneR or X3 clip was a frame longer in the sphere player than in the desktop viewer (0:29.6 against 0:29.5, say), so a trim to the end made in the desktop viewer ended a frame early in Nextcloud. Both now count only the frames both lenses recorded.

## 2026.12.0 - 2026-12-11

### Added

- A clip can be trimmed in the sphere player: **Trim** in the **⋮** menu chooses the part that plays, with the same controls as the desktop player. The clip itself isn't changed. See [Trimming](README.md#trimming).
- With **Save each stitched copy next to its clip** on, a trimmed clip's copy there is cut to its trim, so Memories plays only that part. The full copy stays in the app's data, so the trim can still be changed or cleared, unless **Retain trimmed video segments** is unticked for that clip. With it unticked, a clip that has to be stitched again is stitched only from the part kept.
- The desktop viewer can be linked to the server (**Link to Nextcloud** in its **⋮** menu, or `golblick link`). Synced photos and clips then open the same way, and clips play the same trim, in both. The app now records when each opening view and trim was last changed, so the newer of two changes wins.

### Changed

- The sphere view closes with a back arrow at the top left, where Memories' viewer has its own, instead of an X at the top right.

### Fixed

- A clip that the Insta360 app trimmed and saved as a new file, named like `VID_…_00_005(1).insv`, wasn't stitched. It is now, levelled and steadied from the motion at its own first frame rather than the original's. An X5 cut gets no golblick preview, since it carries no stitched picture of the camera's own.
- While a video played, the pointer disappeared with the controls and came back only near them. It now comes back whenever the mouse moves, and moving to the back arrow's corner brings the controls back too.
- A public link to a single 360° video could play it flat in the viewer, or offer an `.insv` clip only as a download, when the page opened the file before golblick's script had loaded, as it often did over a slower connection. It now opens as the person who shared it chose on their personal settings page, the choice that already applied to links made in Memories. By default a video opens as a sphere.
- In a sphere opened from Files, keys went on to Files underneath: Delete asked to delete the file, and Enter closed a video's player and opened the video again from the start.

## 0.9.3 - 2026-12-07

### Added

- The Videos settings show when the stitching job last ran and what it decided on its recent runs: which clip it started, that it was outside the stitching hours, or that nothing was left. A clip that no user's folder can open is named there and in the server log, where before it was skipped without a trace.

### Fixed

- A 360° MP4 that couldn't be read for a moment, for example on an external storage that was offline during a scan, lost its **Play as sphere** action until the next scan. The app now keeps what it knew about the file until it can read it again.

## 0.9.2 - 2026-11-17

### Added

- Files offers **Play as sphere** on any 360° MP4, such as an export from Insta360 Studio, not only on golblick's own copies, and clicking one plays it as a sphere. New uploads are picked up in the background; for videos already on the server, run `occ files:scan --all --generate-metadata=golblick-sphere` once. See [360° videos from other software](README.md#360-videos-from-other-software).

### Changed

- The settings section is now called **Golblick (360° Photos & Videos)**. The personal page groups its choices under two headings, one for opening files in Memories and one for links you share from Memories, and the section headings on both settings pages are now smaller than the page title instead of larger.

### Fixed

- On Nextcloud 33 and 34 the sphere view never worked on a public share link: every request it made failed with a server error, because the app called a method that only exists from Nextcloud 35.
- Links shared from Memories (`/apps/memories/s/…`) now get the sphere button in Memories' viewer, for visitors and signed-in users alike, under the same **Public share links** switch as Files' links. Before, golblick wasn't loaded on those pages at all. A 360° video there opens straight into the sphere by default; the person who shares the link can change that, and the same for photos, on their personal settings page. Memories' album links still get nothing.
- A 360° MP4 on a public share link, such as an export from Insta360 Studio, now plays in the sphere. It used to open as a still picture from its thumbnail.

## 0.9.1 - 2026-11-13

### Added

- The setup check counts the `.insp` photos that Memories hasn't marked as panoramas. Memories 10 and later mark a photo when they index it and don't go back over photos indexed before the upgrade, so those have no "View panorama" until they're re-indexed, and in Memories' Android app that button is the only way to see them as a sphere. The check says which command fixes it.

### Changed

- The personal settings page says its choices apply in a browser. Memories' Android app, from version 1.17, doesn't run golblick's script: photos open as a sphere from Memories' own "View panorama", and videos play flat. See [In the Memories Android app](README.md#in-the-memories-android-app).

## 0.9.0 - 2026-11-01

### Fixed

- X5 videos were stitched with the two lenses' calibrations crossed. An X5 records lens 1 in its first video track, and its files say so; the app now reads that, so each lens's calibration is applied to its own picture. The difference is small, a degree or two in how the copy is levelled. Every clip is stitched once more after the upgrade, newest first, which puts X5 clips near the front; copies from other cameras come out the same. Until an X5 clip's new copy is done, its old copy opens facing backwards and the player steadies it wrongly, and a view you chose on an X5 clip is half a turn out once it's remade.
- After an upgrade that re-stitches clips, the previous copy now keeps playing until the new one is done. Since 0.8 it didn't, unless a copy was saved next to the clip.

### Changed

- Copies stitched on the server's CPU now play without the wobble that fast movement leaves within each frame: the player takes it out as it plays, as the GPU worker does when it stitches. It applies to copies made from this version on, which after the upgrade is every clip as it's stitched again.
- The GPU worker is version 4, which reads which track holds which lens. It restarts on the new version by itself after the upgrade; until it has, X5 clips are stitched on the server's CPU.

## 0.8.1 - 2026-10-26

### Changed

- Works alongside [360 Raw Viewer](https://apps.nextcloud.com/apps/files_360viewer), which registers `.insv` videos as `video/x-insv`. golblick now makes thumbnails for and stitches clips registered that way too, and its setup check no longer offers to replace that registration. With both apps installed, a click on a clip in Files opens 360 Raw Viewer, and golblick's **Play as sphere** is in the clip's actions menu.
- The app's licence is now named `AGPL-3.0-or-later` in its metadata, as the app store requires. The licence itself hasn't changed.
