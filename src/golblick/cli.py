"""Command line interface."""

from __future__ import annotations

import argparse
import io
import json
import math
import sys
from pathlib import Path

from . import imaging, triage
from .errors import FormatError, GolblickError, MissingDependency, ThumbnailError, UnsupportedFile
from .vendors import VENDORS, detect, lead_file


def _seconds(text: str) -> float:
    """A time in a clip, for argparse: seconds (``90.5``) or minutes and seconds (``1:30.5``, ``0:01:30``)."""
    try:
        value = 0.0
        for part in text.split(":"):
            value = value * 60 + float(part)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a time: {text!r} (seconds, or m:ss)") from None
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError(f"not a time: {text!r} (seconds, or m:ss)")
    return value


def _human(size: float) -> str:
    if abs(size) < 1024:
        return f"{int(size)} B"
    for unit in ("KiB", "MiB", "GiB", "TiB"):
        size /= 1024
        if abs(size) < 1024 or unit == "TiB":
            return f"{size:.1f} {unit}"
    return f"{size:.1f} TiB"


def _require_vendor(path: str):
    vendor = detect(path)
    if vendor is None:
        if str(path).endswith(".nextcloud"):
            # What the Nextcloud desktop client leaves for a file it hasn't downloaded, with virtual files on.
            raise UnsupportedFile(f"{path}: not downloaded from Nextcloud yet. In the file manager, choose Make always available locally for it, then try again")
        raise UnsupportedFile(f"{path}: golblick doesn't know how to read this file")
    return vendor


def _output_path(args: argparse.Namespace, default_suffix: str) -> Path:
    """Where to write, refusing the one path that would destroy the original.

    Every command that writes leaves the source alone, and the docs promise
    it; a slip in ``-o`` is the only way to break that, so check for it.
    """
    output = Path(args.output) if args.output else Path(args.file).with_suffix(default_suffix)
    if output.resolve() == Path(args.file).resolve():
        raise GolblickError(f"{output}: refusing to write over the file being read")
    return output


def cmd_probe(args: argparse.Namespace) -> int:
    vendor = _require_vendor(args.file)
    info = vendor.describe(args.file)
    trailer = info["trailer"]

    print(f"{args.file}")
    print(f"  vendor      {vendor.NAME}")
    print(f"  trailer     version {trailer.version}, {_human(trailer.size)} at offset {trailer.offset}, pad {trailer.pad}")
    print(f"  records     {len(trailer.records)}")
    for record in trailer.records:
        mark = "  (unrecognised)" if record.name.startswith("unknown_") else ""
        print(f"    0x{record.id:04x}  {record.name:<16} {record.size:>9} bytes{mark}")

    if any(info[key] for key in ("serial", "model", "firmware", "dimensions")):
        print("  metadata")
        for key in ("model", "firmware", "serial"):
            print(f"    {key:<11} {info[key] or '-'}")
        if info["dimensions"]:
            width, height = info["dimensions"]
            print(f"    {'dimensions':<11} {width}x{height}")

    calibrations = info["calibrations"]
    if not calibrations:
        return 0

    print(f"  calibration {len(calibrations)} model(s)")
    for field_number in sorted(calibrations):
        model = calibrations[field_number]
        scale = ""
        if info["dimensions"]:
            scale = f", scale x{model.scale_for(info['dimensions'][0]):.6f}"
        reference = model.reference_frame
        print(f"    field {field_number:<4} {model.kind:<13} {model.lens_count} lenses x {len(model.lenses[0])} params, reference {reference[0]}x{reference[1]}{scale}")
        if args.verbose:
            for index, lens in enumerate(model.lenses):
                print(f"        lens {index}: {' '.join(f'{value:g}' for value in lens)}")
    return 0


def cmd_triage(args: argparse.Namespace) -> int:
    report = triage.scan(args.directory)

    if args.json:
        print(json.dumps({
            "clips": [
                {
                    "directory": str(clip.directory),
                    "group": clip.group,
                    "vendor": clip.vendor,
                    "status": clip.status,
                    "masters": [str(asset.path) for asset in clip.masters],
                    "proxies": [str(asset.path) for asset in clip.proxies],
                    "bytes": clip.size,
                }
                for clip in report.clips
            ],
            "photos": [str(asset.path) for asset in report.photos],
            "unmatched": [str(path) for path in report.unmatched],
            "redundant_bytes": report.redundant_bytes,
            "at_risk_bytes": report.at_risk_bytes,
        }, indent=2))
        return 0

    orphans = report.of_status(triage.ORPHAN_PROXY)
    paired = report.of_status(triage.PAIRED)
    master_only = report.of_status(triage.MASTER_ONLY)

    print(f"{args.directory}")
    print(f"  {len(report.clips)} clip(s), {len(report.photos)} photo(s)")
    print(f"    paired        {len(paired):>3}")
    print(f"    master only   {len(master_only):>3}")
    print(f"    orphan proxy  {len(orphans):>3}")

    if orphans:
        print()
        print("  ORPHANED PROXIES -- the master is missing, so the low-resolution")
        print("  proxy is the only surviving copy of these clips:")
        for clip in sorted(orphans, key=lambda c: -c.at_risk_bytes):
            for asset in clip.proxies:
                try:
                    shown = asset.path.relative_to(args.directory)
                except ValueError:
                    shown = asset.path
                print(f"    {_human(asset.size):>10}  {shown}")
        print()
        print(f"  {_human(report.at_risk_bytes)} exists only as proxy.")
        print("  Whether that was deliberate is not recorded in the files -- check before deleting.")

    if paired:
        print()
        print(f"  {_human(report.redundant_bytes)} of proxies duplicate a master that is still present.")

    if report.unmatched:
        print()
        print(f"  {len(report.unmatched)} file(s) with a known extension but an unexpected name:")
        for path in report.unmatched[:10]:
            print(f"    {path}")

    return 0


def cmd_thumb(args: argparse.Namespace) -> int:
    vendor = _require_vendor(args.file)
    data = vendor.extract_thumbnail(args.file)
    output = _output_path(args, ".thumb.jpg")
    output.write_bytes(data)
    print(f"{output}  ({_human(len(data))})")
    return 0


def cmd_preview(args: argparse.Namespace) -> int:
    vendor = _require_vendor(args.file)
    if not hasattr(vendor, "extract_preview"):
        raise UnsupportedFile(f"{vendor.NAME} exposes no full-size preview")

    preview = vendor.extract_preview(args.file)
    default_suffix = ".preview.jpg" if preview.encoding == "jpeg" else ".preview.png"
    output = _output_path(args, default_suffix)

    if preview.encoding == "jpeg":
        # Already a JPEG, so copy it out rather than decoding and re-encoding it.
        data = preview.data
    else:
        data = imaging.write_png(
            imaging.nv12_to_rgb(preview.data, preview.width, preview.height),
            preview.width,
            preview.height,
        )
    output.write_bytes(data)

    print(f"{output}  ({_human(len(data))})")
    print(f"  {preview.width}x{preview.height}  {preview.encoding}  {preview.layout}")
    if not preview.is_stitched:
        print("  This camera stores the lens pair, not a stitch -- it is not viewable as a panorama.")
    return 0


def cmd_render(args: argparse.Namespace) -> int:
    """Project a file's lens pair into a viewable equirectangular panorama."""
    # Imported here, not at module scope: rendering needs the `render` extra
    # and the rest of the CLI must keep working without it.
    from . import gpano, render

    _require_render_extra()
    vendor = _require_vendor(args.file)
    if not hasattr(vendor, "extract_source"):
        raise UnsupportedFile(f"{vendor.NAME} exposes no full-resolution frame to project")
    # A video stitches whole unless an image is asked for, which renders its opening frame.
    image_output = args.output and Path(args.output).suffix.lower() in (".jpg", ".jpeg", ".png")
    is_video = _is_mp4(Path(args.file))
    if (args.start is not None or args.end is not None or args.trimmed) and (image_output or not is_video):
        raise GolblickError("--start, --end and --trimmed are for stitching a video")
    if is_video and not image_output:
        return _render_video(args, vendor)

    info = vendor.describe(args.file)
    calibrations = info["calibrations"]
    model = calibrations.get(5)
    if model is None:
        raise UnsupportedFile(
            f"{args.file}: no equidistant calibration, so the lens geometry is unknown"
        )

    image, frame, video = _source_frame(vendor, args.file)
    if video:
        from .video import video_calibration

        model, cropped = video_calibration(model, info.get("sensor_crop"))
        frame += "; " + " ".join(cropped.split())
    reader = getattr(vendor, "lens_profile", None)
    profile = reader(args.file) if reader is not None else None
    radial = profile.radial if profile is not None else ()
    lenses = render.lenses_from_calibration(model, image.shape[1], radial)
    field_of_view, guards = _field_of_view(render, args, profile, image, lenses)

    width = args.width or 4096
    height = width // 2
    orientation, levelling = _levelling(render, vendor, args.file, model,
                                        "auto" if args.level == "stitch" else args.level)
    # Face the middle of the vendor's own exports.
    if video:
        reader = getattr(vendor, "video_forward", None)
        forward = reader(args.file) if reader is not None else None
    else:
        forward = getattr(vendor, "PHOTO_FORWARD", None)
    if orientation is not None and forward is not None:
        orientation = render.face(orientation, forward)
    if args.level in ("auto", "stitch"):
        try:
            orientation, levelling = _level_to_stitch(
                render, vendor, args.file, image, lenses, field_of_view, orientation)
        except (GolblickError, ValueError) as exc:
            if args.level == "stitch":
                raise GolblickError(f"cannot level against the camera's stitch: {exc}") from exc
            levelling += f" (the camera's own stitch was not usable: {exc})" \
                if not isinstance(exc, _NoStitch) else ""

    pixels, hemispheres = render.equirectangular(
        image, lenses, (width, height), field_of_view, orientation=orientation
    )
    score = render.overlap_agreement(hemispheres)

    xmp = gpano.packet(width, height, software=f"golblick {_version()}")
    output = _output_path(args, ".pano.jpg")
    _write_image(output, pixels, xmp, args.quality)

    print(f"{output}  ({_human(output.stat().st_size)})")
    print(f"  {width}x{height}  equirectangular  from {frame}")
    print(f"  field of view  {round(field_of_view, 1):g} degrees"
          + ("" if args.field_of_view else " (the camera's measured value)"))
    if guards is not None:
        print(f"  lens guards    {guards}")
    shape = "the file's own lens curve" if profile is not None and profile.radial_from_file else "measured correction"
    print(f"  lens model     {f'equidistant, {shape}' if radial else 'equidistant'}")
    print(f"  levelling      {levelling}")
    if score is not None:
        print(f"  lens agreement {score:+.3f}  (a wrong convention scores about +0.02)")
    return 0


def _render_video(args: argparse.Namespace, vendor) -> int:
    """Stitch a clip into a 360 MP4, steadied unless asked not to (golblick.video); all of it unless trimmed."""
    import time

    from . import video, views

    trim = None
    if args.trimmed:
        trim = views.load_trim(args.file)
        if trim is None:
            print("  no trim saved for this video: stitching the whole video")
    if args.start is not None or args.end is not None:
        start = args.start if args.start is not None else (trim[0] if trim else 0.0)
        end = args.end if args.end is not None else (trim[1] if trim else math.inf)
        if start >= end:
            raise GolblickError(f"--start ({start:g} s) has to come before --end ({end:g} s)")
        trim = (start, end)
    output = _output_path(args, ".360.mp4")
    width = args.width or 2880
    print(f"{output}")
    if trim is not None:
        print(f"  from {trim[0]:g} s" + (f" to {trim[1]:g} s" if math.isfinite(trim[1]) else " to the end"))
    started = time.monotonic()
    video.stitch(vendor, args.file, output, width=width, steady=not args.no_steady, lock=args.lock,
                 field_of_view=args.field_of_view, guards=args.lens_guards, jobs=args.jobs, trim=trim)
    taken = int(time.monotonic() - started)
    print(f"  done: {_human(output.stat().st_size)} in {taken // 60}:{taken % 60:02d}")
    return 0


def _field_of_view(render, args, profile, image, lenses):
    """The angle to render with, and a line about lens guards (None if not modelled).

    A clip-on guard narrows what the lens sees, and the file does not say
    whether one was fitted, so ``auto`` asks the picture: the right angle is
    the one at which the two lenses agree where they overlap.  Undecided means
    no guards, i.e. the camera's bare state.
    """
    if args.field_of_view:
        return args.field_of_view, None
    if profile is None:
        return 194.0, None
    bare = profile.field_of_view_for()
    if not profile.guard_factor:
        return bare, None
    guarded = profile.field_of_view_for(guards=True)
    if args.lens_guards == "on":
        return guarded, "on (--lens-guards on)"
    if args.lens_guards == "off":
        return bare, "off (--lens-guards off)"
    picked = render.pick_field_of_view([image], lenses, (guarded, bare))
    if picked == guarded:
        return guarded, f"detected: the lenses agree at {guarded:.1f} degrees, not {bare:g}"
    if picked == bare:
        return bare, "none detected"
    return bare, "cannot be determined from this picture, so assumed none (--lens-guards on to override)"


def _levelling(render, vendor, path: str, calibration, mode: str):
    """Pick a levelling route and say which one was used.

    Two non-equivalent routes: the inertial one knows how the
    camera was actually held, so it fixes pitch as well as roll -- but most
    files carry no inertial record, and the axis mapping is only measured for
    some cameras.  The calibration one corrects the sensor's mounting angle
    only, and works on every file.  Preferring the better route and falling
    back is the whole point of ``auto``.
    """
    if mode == "none":
        return None, "none (--level none)"

    # Prefer the sibling-aware route -- most stills carry no record of their
    # own and take one from another frame of the same shutter press -- but both
    # are optional in the vendor contract, so fall back to the file-only one
    # rather than skipping levelling for a vendor that implements just that.
    reader = getattr(vendor, "gravity_up_nearby", None) or getattr(vendor, "gravity_up", None)

    if mode in ("auto", "imu") and reader is not None:
        try:
            up = reader(path)
        except GolblickError:
            if mode == "imu":
                raise
            note = "no usable inertial record"
        else:
            return render.level(up), "from gravity (inertial record): pitch and roll"
    elif mode == "imu":
        raise UnsupportedFile(f"{vendor.NAME} exposes no inertial record")
    else:
        note = "no inertial record"

    if mode == "calibration":
        note = "asked for"
    return (
        render.body_orientation(calibration),
        f"roll {calibration.body_roll:+.2f} degrees from the calibration -- the sensor mounting, not how the camera was held ({note})",
    )


def cmd_report(args: argparse.Namespace) -> int:
    """A summary of a file that is safe to paste into a public issue.

    Three kinds of issue use it, and the report picks the form: a problem with
    a photo or with a video from a camera golblick has been tested with, or a
    camera it has not been tested with, which is worth reporting whether it
    works or not.  "Tested" means the camera has a measured lens profile.

    It leaves out what could identify a person: the file's name (Insta360
    names carry the date and time), the folder (people name folders after
    places and trips) and the camera's serial number.  What is left is the
    structure of the file and what golblick made of it.

    Every step reports its own failure and the report carries on, because the
    files people report are the ones that fail somewhere, and where it stops
    is the useful part.
    """
    path = Path(args.file)
    # Longest first, so a full path is replaced whole before its folder is.
    hide = sorted(
        {(str(path), "<file>"), (str(path.resolve()), "<file>"), (path.name, "<file>"),
         (str(path.resolve().parent), "<folder>")} - {("", "<file>"), (".", "<folder>")},
        key=lambda pair: len(pair[0]), reverse=True,
    )

    def clean(exc: BaseException) -> str:
        text = str(exc)
        for value, replacement in hide:
            text = text.replace(value, replacement)
        return text

    info: dict | None = None
    recognised = False
    tested: bool | None = None
    is_video = _is_mp4(path)
    lines = [f"golblick {_version()}, Python {sys.version.split()[0]}"]
    add = lines.append

    def step(label: str, read):
        try:
            return read()
        except Exception as exc:  # noqa: BLE001 -- every failure is part of the report
            add(f"{label:<12} failed: {type(exc).__name__}: {clean(exc)}")
            return None

    size = step("file", lambda: path.stat().st_size)
    if size is None:
        return _print_report(lines, info, recognised, tested, path, is_video)
    add(f"{'file':<12} {path.suffix.lower() or '(no extension)'}, {_human(size)}")

    vendor = detect(path)
    if vendor is None:
        add(f"{'vendor':<12} none recognises this file")
        add(f"{'content':<12} {step('content', lambda: _sniff(path)) or '-'}")
        return _print_report(lines, info, recognised, tested, path, is_video)
    add(f"{'vendor':<12} {vendor.NAME}")
    recognised = True

    info = step("metadata", lambda: vendor.describe(path))
    if info is None:
        return _print_report(lines, info, recognised, tested, path, is_video)
    for key in ("model", "firmware"):
        add(f"{key:<12} {info.get(key) or '-'}")
    if info.get("dimensions"):
        add(f"{'dimensions':<12} {info['dimensions'][0]}x{info['dimensions'][1]}")

    profile, profile_error = None, None
    reader = getattr(vendor, "lens_profile", None)
    if reader is not None:
        try:
            profile = reader(path)
        except Exception as exc:  # noqa: BLE001
            profile_error = exc
    tested = profile is not None
    add(f"{'tested':<12} {'yes' if tested else 'no: golblick has not been tested with this camera'}")

    trailer = info.get("trailer")
    if trailer is not None:
        add(f"{'trailer':<12} version {trailer.version}, {_human(trailer.size)}, pad {trailer.pad}")
        # By id, not file order, so this and the Nextcloud app's report line up.
        for index, record in enumerate(sorted(trailer.records, key=lambda record: record.id)):
            label = "records" if index == 0 else ""
            add(f"{label:<12} 0x{record.id:04x} {record.name:<16} {record.size:>9} bytes")

    calibrations = info.get("calibrations") or {}
    if not calibrations:
        add(f"{'calibration':<12} none")
    for index, number in enumerate(sorted(calibrations)):
        model = calibrations[number]
        reference = model.reference_frame
        label = "calibration" if index == 0 else ""
        add(f"{label:<12} field {number} {model.kind}, {model.lens_count} lenses x {len(model.lenses[0])} params, reference {reference[0]}x{reference[1]}")

    if profile_error is not None:
        add(f"{'lens':<12} failed: {type(profile_error).__name__}: {clean(profile_error)}")
    elif profile is None:
        add(f"{'lens':<12} not measured for this camera")
    else:
        correction = (", radial correction from the file's own lens curve" if profile.radial_from_file and profile.radial
                      else f", radial correction ({len(profile.radial)} terms)" if profile.radial else "")
        guards = (f", divided by {profile.guard_factor:g} with lens guards"
                  if profile.guard_factor else "")
        add(f"{'lens':<12} measured: field of view {profile.field_of_view:g} degrees{guards}{correction}")

    if is_video:
        _report_video(vendor, path, add, step)
    else:
        for label, name in (("preview", "extract_preview"), ("source", "extract_source")):
            extract = getattr(vendor, name, None)
            if extract is not None:
                image = step(label, lambda extract=extract: extract(path))
                if image is not None:
                    add(f"{label:<12} {image.width}x{image.height} {image.encoding} {image.layout}")

    # The same order the renderer tries, so the report says what a render
    # would actually do.
    routes = (
        (getattr(vendor, "gravity_up", None), "gravity, from this file's inertial record"),
        (getattr(vendor, "gravity_up_nearby", None),
         "gravity, from another frame of the same shutter press"),
    )
    levelling = None
    reason = "no inertial reader for this vendor"
    for reader, description in routes:
        if reader is None:
            continue
        try:
            reader(path)
        except Exception as exc:  # noqa: BLE001
            reason = clean(exc)
        else:
            levelling = description
            break
    add(f"{'levelling':<12} {levelling or 'calibration only: ' + reason}")
    return _print_report(lines, info, recognised, tested, path, is_video)


def _is_mp4(path: Path) -> bool:
    """By content, as everywhere else: an MP4 has ``ftyp`` at byte 4."""
    try:
        with path.open("rb") as handle:
            return handle.read(8)[4:8] == b"ftyp"
    except OSError:
        return False


def _mp4_complete(path: Path) -> bool:
    """Whether the file's top-level MP4 boxes, index included, end exactly where the file does."""
    if not _is_mp4(path):
        return False
    size = path.stat().st_size
    offset, seen = 0, set()
    with path.open("rb") as handle:
        while offset < size:
            handle.seek(offset)
            header = handle.read(16)
            if len(header) < 8:
                return False
            length, kind = int.from_bytes(header[:4], "big"), header[4:8]
            if length == 1 and len(header) == 16:
                length = int.from_bytes(header[8:16], "big")
            elif length == 0:
                length = size - offset
            if length < 8 or not kind.isalnum():
                return False
            seen.add(kind)
            offset += length
    return offset == size and b"moov" in seen


def _report_video(vendor, path: Path, add, step) -> None:
    """The lines that matter for a video, in place of a photo's preview and source.

    A photo's two images would both read as failures on a video, which is not
    what anyone reporting one needs to see.  What a video's stitch and its
    steadying depend on is the opening frame and the motion record.
    """
    keyframes = getattr(vendor, "extract_keyframes", None)
    frame = None
    if keyframes is not None:
        try:
            frame = keyframes(path)
        except Exception:  # noqa: BLE001 -- an X5 stores a stitched picture here instead
            frame = None
    if frame is not None:
        add(f"{'opening':<12} {frame.codec} keyframe, {frame.layout}")
    elif getattr(vendor, "extract_preview", None) is not None:
        image = step("opening", lambda: vendor.extract_preview(path))
        if image is not None:
            add(f"{'opening':<12} {image.width}x{image.height} {image.encoding} {image.layout}")

    read = getattr(vendor, "motion", None)
    if read is None:
        add(f"{'motion':<12} no motion reader for this vendor")
        return
    motion = step("motion", lambda: read(path))
    if motion is None:
        return
    samples, frames = motion.sample_times, motion.frame_times
    span = samples[-1] - samples[0] if len(samples) > 1 else 0.0
    frame_span = frames[-1] - frames[0] if len(frames) > 1 else 0.0
    rate = f" ({(len(samples) - 1) / span:.0f} per second)" if span > 0 else ""
    fps = f" ({(len(frames) - 1) / frame_span:.2f} per second)" if frame_span > 0 else ""
    add(f"{'motion':<12} {len(samples)} samples over {span:.1f} s{rate}, {len(frames)} frames{fps}")


def _sniff(path: Path) -> str:
    """What an unrecognised file looks like, from its first and last bytes.

    Two kinds of file turned up in practice: a plain JPEG with none of the
    camera's data (an export, or an edit saved over the original), and a copy
    whose end is zeros, which is damage rather than a format.  A third looks
    like the second and is neither: the other half of a clip recorded as two
    files (an Insta360 ``_10_``) is a complete MP4 that ends in a padding box
    of zeros.  All 88 in one library walked to the exact end of the file.
    """
    if _mp4_complete(path):
        return "a complete MP4 with no camera data after it; a clip recorded as two files keeps it in the other one"
    with path.open("rb") as handle:
        head = handle.read(3)
        handle.seek(0, 2)
        size = handle.tell()
        handle.seek(max(0, size - 65536))
        tail = handle.read()
    zeros = len(tail) - len(tail.rstrip(b"\0"))
    if zeros >= 1024:
        amount = f"at least {_human(zeros)}" if zeros == len(tail) else _human(zeros)
        return f"the last {amount} are zeros: damaged or incompletely copied"
    if head == b"\xff\xd8\xff":
        if tail.endswith(b"\xff\xd9"):
            return "a complete JPEG with no camera data after it"
        return "begins like a JPEG, but does not end like one"
    return f"begins with {head.hex()}, not a JPEG"


#: The new-issue page; each issue form takes a query parameter per field id.
_ISSUE_FORM = "https://github.com/AkshayRao27/golblick/issues/new"


def _print_report(lines: list[str], info: dict | None, recognised: bool, tested: bool | None,
                  path: Path, video: bool = False) -> int:
    """The report on stdout, and on stderr a link that opens the right issue form filled in.

    A camera golblick has been tested with gets the photo-problem or the
    video-problem form; any other camera gets the untested-camera form.  A file no vendor reads is a
    problem if it has one of a vendor's own extensions (a damaged .insp, say)
    and possibly a new camera otherwise.  The titles have one fixed shape each,
    shared with the Nextcloud app, so issues can be sorted at a glance.
    """
    from urllib.parse import urlencode

    from .vendors import owned_extensions

    report = "\n".join(lines)
    print("```")
    print(report)
    print("```")
    if recognised:
        problem = tested is not False
    else:
        problem = path.suffix.lower().lstrip(".") in owned_extensions()
    camera = ", ".join(value for value in (
        (info or {}).get("model") or "unrecognised file", (info or {}).get("firmware")) if value)
    kind = "video" if video else "photo"
    template, prefix = ((f"{kind}-problem.yml", f"{kind.capitalize()} problem") if problem
                        else ("untested-camera.yml", "Untested camera"))
    query = urlencode({
        "template": template,
        "title": f"{prefix}: {camera} (command line)",
        "camera": camera,
        "report": report,
        "where": "Command-line tool",
    })
    if problem:
        intro = f"If something is wrong with this {kind}, open this link to report it. It fills in a GitHub issue with the report; you add what's wrong."
    else:
        intro = "golblick hasn't been tested with this camera. A report helps whether the result looks right or not: open this link, which fills in a GitHub issue with the report, and add how it looks."
    print(f"\n{intro}\n{_ISSUE_FORM}?{query}", file=sys.stderr)
    return 0


class _NoStitch(GolblickError):
    """The file carries no stitched panorama to level against; not worth a remark."""


def _level_to_stitch(render, vendor, path: str, image, lenses, field_of_view, start):
    """Level against the panorama the camera stitched and levelled itself, where there is one.

    Preferred over the inertial record whenever it exists, because it is
    ground truth and a long record's median can be badly wrong.  It also makes
    the result face the way the camera's own panorama does.  On the cameras
    measured so far only the X5 embeds a stitch.
    """
    extract = getattr(vendor, "extract_preview", None)
    if extract is None:
        raise _NoStitch("no preview reader")
    try:
        preview = extract(path)
    except ThumbnailError as exc:
        # No preview record, or a OneR or X3 video's keyframe where a still keeps one.
        raise _NoStitch(str(exc)) from exc
    if preview.layout != "equirectangular":
        raise _NoStitch("the preview is not a stitched panorama")

    from PIL import Image

    if preview.encoding == "nv12":
        frame = Image.frombytes("RGB", (preview.width, preview.height),
                                imaging.nv12_to_rgb(preview.data, preview.width, preview.height))
    else:
        frame = Image.open(io.BytesIO(preview.data)).convert("RGB")
    import numpy

    reference = numpy.asarray(frame.resize((512, 256), Image.LANCZOS), numpy.float32)
    orientation, score = render.orientation_from_reference(
        image, lenses, field_of_view, reference, start=start)
    return orientation, f"aligned to the camera's own levelled stitch (agreement {score:.2f})"


def _require_render_extra() -> None:
    """Fail with an instruction, not an ImportError from three frames down."""
    missing = []
    for module, name in (("numpy", "numpy"), ("PIL", "pillow")):
        try:
            __import__(module)
        except ImportError:
            missing.append(name)
    if missing:
        raise MissingDependency(
            f"rendering needs {' and '.join(missing)}, which the 'render' extra installs: pip install 'golblick[render]'"
        )


def _version() -> str:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("golblick")
    except PackageNotFoundError:  # pragma: no cover - running from a source tree
        return "dev"


def _source_frame(vendor, path: str):
    """The lens pair to project, decoded, a line saying what it was, and whether it is video.

    A still wraps a JPEG.  A video has no single frame, but a OneR or X3
    stores its opening frame in the trailer as one compressed keyframe per
    lens, so a video renders as that frame -- decoded by ffmpeg, because the
    library carries no video decoder.
    """
    try:
        source = vendor.extract_source(path)
    except FormatError as still:
        reader = getattr(vendor, "extract_keyframes", None)
        if reader is None:
            raise
        try:
            keyframes = reader(path)
        except FormatError as video:
            raise UnsupportedFile(
                f"{path}: no frame to project ({still}; and as a video: {video})") from video
        image = _decode_keyframes(keyframes)
        size = f"{image.shape[1]}x{image.shape[0]}"
        return image, f"the video's opening frame, {size} ({keyframes.codec} keyframes)", True
    return _decode_jpeg(source.data), f"{source.width}x{source.height}", False


def _decode_keyframes(keyframes):
    """Decode each stream with ffmpeg and put the lenses side by side, as in a still."""
    import shutil
    import subprocess
    from io import BytesIO

    import numpy
    from PIL import Image

    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise UnsupportedFile("rendering a video's opening frame needs ffmpeg on the PATH")
    frames = []
    for stream in keyframes.streams:
        result = subprocess.run(
            [ffmpeg, "-v", "error", "-f", keyframes.codec, "-i", "pipe:0", "-frames:v", "1",
             "-f", "image2pipe", "-c:v", "png", "pipe:1"],
            input=stream, capture_output=True, check=False,
        )
        if result.returncode != 0 or not result.stdout:
            reason = result.stderr.decode(errors="replace").strip()
            raise FormatError(f"ffmpeg could not decode the keyframe: {reason}")
        frames.append(numpy.asarray(Image.open(BytesIO(result.stdout)).convert("RGB")))
    return frames[0] if len(frames) == 1 else numpy.hstack(frames)


def _decode_jpeg(data: bytes):
    from io import BytesIO

    import numpy
    from PIL import Image

    # The frame is tens of megapixels, which trips Pillow's decompression-bomb
    # guard.  It is our own camera's file and we have already proved the
    # container parses, so raise the ceiling rather than refuse it.
    Image.MAX_IMAGE_PIXELS = None
    return numpy.asarray(Image.open(BytesIO(data)).convert("RGB"))


def _write_image(output: Path, pixels, xmp: bytes, quality: int) -> None:
    from io import BytesIO

    import numpy
    from PIL import Image

    from . import gpano, imaging

    frame = numpy.clip(pixels, 0, 255).astype(numpy.uint8)
    height, width = frame.shape[:2]

    if output.suffix.lower() == ".png":
        # Our own writer, so the XMP goes in exactly the chunk we intend.
        output.write_bytes(imaging.write_png(frame.tobytes(), width, height, xmp=xmp))
        return

    buffer = BytesIO()
    Image.fromarray(frame).save(buffer, format="JPEG", quality=quality, subsampling=0)
    # Pillow encodes the pixels; we write the metadata, so the packet is the
    # one gpano built and not whatever Pillow's XMP support does this release.
    output.write_bytes(gpano.embed_jpeg(buffer.getvalue(), xmp))


def cmd_share(args: argparse.Namespace) -> int:
    """Write copies that are safe to send: no location, dates or serial number."""
    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=True)
    sources = [Path(name) for name in args.files]
    for index, source in enumerate(sources, 1):
        vendor = _require_vendor(str(source))
        clean = getattr(vendor, "shareable", None)
        if clean is None:
            raise UnsupportedFile(f"{source}: {vendor.NAME} cannot make a shareable copy yet")
        data, cleared = clean(source)
        # Insta360's own naming, with the date zeroed: the name carries the
        # date and time otherwise.
        target = out / f"IMG_00000000_000000_00_{index:03d}{source.suffix.lower()}"
        if target.exists():
            raise GolblickError(f"{target}: already exists; choose another folder with -o")
        target.write_bytes(data)
        print(f"{target}  from {source.name}")
        print(f"  cleared: {', '.join(dict.fromkeys(cleared)) or 'nothing to clear'}")
    print("\nThe pictures themselves are unchanged: check that nothing in them is private.",
          file=sys.stderr)
    return 0


def cmd_stabilise(args: argparse.Namespace) -> int:
    """Write the rotation that steadies each frame of a video, as JSON."""
    from . import stabilise

    vendor = _require_vendor(args.file)
    reader = getattr(vendor, "motion", None)
    gravity = getattr(vendor, "gravity_up", None)
    if reader is None or gravity is None:
        raise UnsupportedFile(f"{args.file}: {vendor.NAME} exposes no inertial record to stabilise with")
    motion = reader(args.file)
    reference = stabilise.level(gravity(args.file))
    try:
        rotations = stabilise.track(motion, reference, lock=args.lock)
    except ValueError as exc:
        raise GolblickError(f"{args.file}: {exc}") from exc

    output = _output_path(args, ".stabilise.json")
    output.write_text(json.dumps({
        "about": "Per video frame, the rotation (w, x, y, z) from the frame as rendered at `reference` (the opening's level) to the steadied view. Column convention, in golblick's render frame: y up, z forward.",
        "direction": "locked" if args.lock else "follows the camera's turns",
        "reference": [list(row) for row in reference],
        "frame_times": [round(t, 6) for t in motion.frame_times],
        "rotations": [[round(c, 6) for c in q] for q in rotations],
    }) + "\n")
    print(f"{output}  {len(rotations)} frames")
    return 0


def cmd_open(args: argparse.Namespace) -> int:
    """Show a photo or play a clip as a sphere in golblick's viewer window.

    What a double-click on a .insp or .insv runs once ``golblick desktop install`` has
    made it the default (:mod:`golblick.desktop`).  Started from the desktop
    it has no terminal, so a failure is also shown as a notification.

    Without a file, as from a menu, it asks for one.  An AppImage started that
    way first offers to set up double-click, which integrators such as Gear
    Lever don't do: they add the menu entry but not the file types it lists.
    """
    try:
        return _open(args)
    except GolblickError as exc:
        _notify(f"golblick couldn't open {Path(args.file).name}" if args.file else "golblick couldn't start", str(exc))
        raise


def _open(args: argparse.Namespace) -> int:
    from . import desktop

    _require_render_extra()
    if args.file is None:
        try:
            from . import viewer
        except ImportError as exc:
            raise _viewer_unavailable(exc) from exc
        image = desktop.appimage()
        if image and not desktop.is_installed(image) and viewer.asks_about_double_click():
            viewer.offer_double_click(image)
        chosen = viewer.choose_file()
        if chosen is None:
            return 0
        args.file = str(chosen)
    path = Path(args.file)
    if not path.is_file():
        raise UnsupportedFile(f"{path}: no such file")
    if detect(path) is None:
        path = lead_file(path) or path
    _require_vendor(str(path))
    try:
        from . import viewer
    except ImportError as exc:
        raise _viewer_unavailable(exc) from exc
    return viewer.run(path)


def _viewer_unavailable(exc: ImportError) -> MissingDependency:
    """Say why the viewer can't load: PySide6 absent, or present without what it needs.

    An installed PySide6 also fails to import when the system lacks a library
    Qt links (libGL, libglib), and advising an install of PySide6 then
    sends people the wrong way.
    """
    if isinstance(exc, ModuleNotFoundError) and exc.name == "PySide6":
        return MissingDependency(
            "the viewer window needs PySide6, which the 'desktop' extra installs: pip install 'golblick[desktop]'")
    hint = ""
    if "shared object" in str(exc):
        hint = "; a system library Qt needs is missing, so install it with your distribution's package manager"
    return MissingDependency(f"the viewer window couldn't load Qt: {exc}{hint}")


def _notify(summary: str, body: str) -> None:
    """A desktop notification, when nothing is watching the terminal."""
    import shutil
    import subprocess

    if sys.stderr.isatty() or shutil.which("notify-send") is None:
        return
    try:
        subprocess.run(["notify-send", "--app-name=golblick", summary, body], timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        pass


def cmd_desktop(args: argparse.Namespace) -> int:
    """Make a double-click on a .insp or .insv open it as a sphere, or undo that."""
    from . import desktop

    if args.action == "install":
        executable = args.executable or desktop.this_command()
        if not executable:
            raise GolblickError("can't tell where the golblick command is; pass --executable")
        for line in desktop.install(executable):
            print(line)
        print(f"Double-clicking a .insp or .insv now opens it with: {executable} open")
    else:
        for line in desktop.uninstall():
            print(line)
    return 0


def cmd_link(args: argparse.Namespace) -> int:
    """Link to a Nextcloud server, so synced files open and trim the same here and there; or unlink."""
    import webbrowser

    from . import nextcloud

    servers = sorted({place.server for _, place in nextcloud.sync_folders()})
    server = args.server or (servers[0] if len(servers) == 1 else None)
    if server is None:
        raise GolblickError("name the server: " + (", ".join(servers) if servers
                            else "the Nextcloud desktop client doesn't sync any folder here"))
    server = nextcloud.server_url(server)
    if args.forget:
        revoked = nextcloud.unlink(server)
        if revoked is None:
            print(f"{server} isn't linked.")
            return 1
        if revoked:
            print(f"Unlinked from {server}; its password for golblick was revoked there.")
        else:
            print(f"Unlinked from {server}, but it didn't confirm that golblick's password was revoked: check for it in Nextcloud's security settings.")
        return 0

    def show(page: str) -> None:
        print(f"Log in and allow golblick access at:\n  {page}", flush=True)
        webbrowser.open(page)

    user = nextcloud.link(server, show)
    print(f"Linked to {server} as {user}.")
    if server not in servers:
        print("The Nextcloud desktop client doesn't sync a folder from it, so no file here will use it yet.")
    accounts = sorted({place.user for _, place in nextcloud.sync_folders() if place.server == server})
    for account in accounts:
        if nextcloud.connect(server, account) is None:
            print(f"Files synced as {account} aren't linked. To link that account too, log out of {server} in the browser, then run this again.")
    return 0


def cmd_vendors(args: argparse.Namespace) -> int:
    for vendor in VENDORS:
        extensions = " ".join(sorted(f".{e}" for e in vendor.EXTENSIONS))
        print(f"{vendor.NAME:<12} {vendor.DESCRIPTION}")
        print(f"{'':<12} {extensions}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="golblick",
        description="Read, inspect and triage 360 camera files on Linux.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    probe = sub.add_parser("probe", help="dump container records, metadata and calibration")
    probe.add_argument("file")
    probe.add_argument("-v", "--verbose", action="store_true", help="print calibration parameters")
    probe.set_defaults(func=cmd_probe)

    scan = sub.add_parser("triage", help="pair masters with proxies and report orphans")
    scan.add_argument("directory", type=Path)
    scan.add_argument("--json", action="store_true", help="machine-readable output")
    scan.set_defaults(func=cmd_triage)

    thumb = sub.add_parser("thumb", help="extract the 320x160 EXIF thumbnail")
    thumb.add_argument("file")
    thumb.add_argument("-o", "--output")
    thumb.set_defaults(func=cmd_thumb)

    full = sub.add_parser("preview", help="extract the camera's own full-size preview")
    full.add_argument("file")
    full.add_argument("-o", "--output")
    full.set_defaults(func=cmd_preview)

    pano = sub.add_parser(
        "render",
        help="project the lens pair into a viewable equirectangular panorama, or stitch a whole video",
        description="Needs the 'render' extra: pip install golblick[render]. A video is stitched whole into a 360 MP4, steadied, which also needs ffmpeg; give -o a .jpg or .png to render only its opening frame.",
    )
    pano.add_argument("file")
    pano.add_argument("-o", "--output", help="output path; .png writes PNG, anything else JPEG")
    pano.add_argument("-w", "--width", type=int, default=None,
                      help="output width in pixels; height is half (default: 4096 for a photo, 2880 for a video)")
    pano.add_argument("-q", "--quality", type=int, default=92,
                      help="JPEG quality (default: %(default)s)")
    pano.add_argument("-f", "--field-of-view", type=float, default=None,
                      help="full angle each lens sees, in degrees. Not carried in the file; defaults to the camera's measured value (194 on a OneR, 192 on an X3, 197.5 on an X5, less with lens guards), or 194 for a camera nobody has measured")
    pano.add_argument("--lens-guards", choices=("auto", "on", "off"), default="auto",
                      help="whether clip-on lens guards were fitted, which narrows the field of view (X5 only so far). auto decides from how well the two lenses agree, and assumes none when it cannot tell (default: %(default)s)")
    pano.add_argument("--level", choices=("auto", "stitch", "imu", "calibration", "none"),
                      default="auto",
                      help="auto aligns to the camera's own levelled stitch where the file has one (X5), else uses the inertial record, else the calibration; stitch, imu and calibration force one and fail rather than fall back (default: %(default)s)")
    pano.add_argument("--no-steady", action="store_true",
                      help="video: stitch without steadying, levelled at the start only")
    pano.add_argument("--lock", action="store_true",
                      help="video: keep the direction the clip opens in instead of following the camera's turns, like Insta360 Studio's Direction Lock")
    pano.add_argument("--jobs", type=int, default=None,
                      help="video: processes making the per-frame tables (default: every core but one, fewer if memory is short)")
    pano.add_argument("--start", type=_seconds, default=None, metavar="TIME",
                      help="video: start the stitch at this time, in seconds or m:ss (default: the start)")
    pano.add_argument("--end", type=_seconds, default=None, metavar="TIME",
                      help="video: end the stitch at this time, in seconds or m:ss (default: the end)")
    pano.add_argument("--trimmed", action="store_true",
                      help="video: stitch only the trim saved in 'golblick open'; --start and --end override its start and end")
    pano.set_defaults(func=cmd_render)

    report = sub.add_parser(
        "report",
        help="summarise a file for a GitHub issue (a problem with a photo, or an untested camera), without its name, folder or serial number",
    )
    report.add_argument("file")
    report.set_defaults(func=cmd_report)

    share = sub.add_parser(
        "share",
        help="copy files for sending to someone else, without location, dates or serial number",
    )
    share.add_argument("files", nargs="+")
    share.add_argument("-o", "--output", default="golblick-share",
                       help="folder for the copies (default: %(default)s)")
    share.set_defaults(func=cmd_share)

    steady = sub.add_parser(
        "stabilise",
        help="write the rotation that steadies each frame of a 360 video, from its gyroscope",
    )
    steady.add_argument("file")
    steady.add_argument("-o", "--output", help="where to write (default: next to the file, .stabilise.json)")
    steady.add_argument("--lock", action="store_true",
                        help="keep the direction the clip opens in, instead of following the camera's turns")
    steady.set_defaults(func=cmd_stabilise)

    view = sub.add_parser(
        "open",
        help="show a photo or play a video as a sphere in a viewer window",
        description="Shows the photo or plays the video as a sphere to look around in, projected by the GPU as it's drawn. A video also needs ffmpeg; on a OneR or X3 either of the clip's two files will do. Needs the 'desktop' extra.",
    )
    view.add_argument("file", nargs="?", help="the photo or video; without one, golblick asks which")
    view.set_defaults(func=cmd_open)

    integrate = sub.add_parser(
        "desktop",
        help="make double-clicking a .insp or .insv open it as a sphere",
        description="Registers .insp and .insv as file types of their own (kinds of JPEG and MP4, so other image viewers and video players still open them) and makes 'golblick open' their default application, for this user only. 'uninstall' undoes it.",
    )
    integrate.add_argument("action", choices=("install", "uninstall"))
    integrate.add_argument("--executable", help="the golblick command to run (default: this one)")
    integrate.set_defaults(func=cmd_desktop)

    linking = sub.add_parser(
        "link",
        help="keep views and trims of synced files on your Nextcloud server",
        description="Links golblick to the Nextcloud server the Nextcloud desktop client syncs with: your browser asks you to log in and allow it, and the server gives golblick a password of its own, stored in the desktop keyring. From then on, where a synced photo or clip opens and a clip's trim are the same in golblick and in the server's golblick app. Needs the golblick app on the server.",
    )
    linking.add_argument("server", nargs="?", help="the server's address (default: the one the desktop client syncs with)")
    linking.add_argument("--forget", action="store_true", help="unlink, and revoke golblick's password on the server")
    linking.set_defaults(func=cmd_link)

    listing = sub.add_parser("vendors", help="list supported formats")
    listing.set_defaults(func=cmd_vendors)

    return parser


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv and not sys.stderr.isatty():
        from . import desktop

        # The AppImage file itself double-clicked: do what its menu entry does.
        if desktop.appimage():
            argv = ["open"]
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except GolblickError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
