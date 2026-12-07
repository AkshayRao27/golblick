"""What the viewer remembers about each photo or clip: where it opens, and a clip's trim.

Kept in ``$XDG_DATA_HOME/golblick/views.json``, one record per file, keyed by
name and size so it follows the file when it's moved or synced elsewhere.
Nothing is written next to the file itself.  Standard library only, so the CLI
can read a trim without the desktop extra.
"""

import json
import math
import os
from pathlib import Path

_VIEW = ("longitude", "latitude", "fov")


def views_path() -> Path:
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return data / "golblick" / "views.json"


def view_key(path: str | Path) -> str:
    """A file's key: its name and size, so its record follows it when it's moved or synced elsewhere."""
    path = Path(path)
    return f"{path.name}:{path.stat().st_size}"


def _records() -> dict:
    try:
        records = json.loads(views_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return records if isinstance(records, dict) else {}


def _record(path: str | Path) -> dict:
    record = _records().get(view_key(path))
    return record if isinstance(record, dict) else {}


def _update(path: str | Path, change) -> None:
    """Apply ``change`` to ``path``'s record and write the file; a record left empty is dropped."""
    records = _records()
    key = view_key(path)
    record = records.get(key)
    record = dict(record) if isinstance(record, dict) else {}
    change(record)
    if record:
        records[key] = record
    else:
        records.pop(key, None)
    target = views_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".part")
    partial.write_text(json.dumps(records, indent=1, sort_keys=True), encoding="utf-8")
    partial.replace(target)


def load_view(path: str | Path) -> dict | None:
    """Where ``path`` opens (longitude, latitude, fov), or None for the default."""
    record = _record(path)
    if not all(isinstance(record.get(k), (int, float)) for k in _VIEW):
        return None
    return {k: record[k] for k in _VIEW}


def save_view(path: str | Path, view: dict | None) -> None:
    """Make ``view`` (longitude, latitude, fov) where ``path`` opens, or forget it with None."""
    def change(record: dict) -> None:
        for k in _VIEW:
            record.pop(k, None)
        if view is not None:
            record.update({k: round(float(view[k]), 2) for k in _VIEW})

    _update(path, change)


def load_trim(path: str | Path) -> tuple[float, float] | None:
    """The part of a clip kept, ``(start, end)`` in seconds of the clip, or None for all of it."""
    trim = _record(path).get("trim")
    if not isinstance(trim, dict):
        return None
    start, end = trim.get("start"), trim.get("end")
    if not isinstance(start, (int, float)) or not isinstance(end, (int, float)) or not 0 <= start < end:
        return None
    return float(start), float(end)


def save_trim(path: str | Path, trim: tuple[float, float] | None) -> None:
    """Keep only ``(start, end)`` of a clip, in seconds; None brings the whole clip back.

    The clip itself isn't touched: a trim is where the player and ``golblick
    render --trimmed`` start and stop.
    """
    if trim is not None and not 0 <= trim[0] < trim[1]:
        raise ValueError(f"a trim has to start before it ends: {trim}")

    def change(record: dict) -> None:
        record.pop("trim", None)
        if trim is not None:
            record["trim"] = {"start": round(float(trim[0]), 3), "end": round(float(trim[1]), 3)}

    _update(path, change)


def trim_frames(trim: tuple[float, float] | None, rate: float, frames: int) -> tuple[int, int]:
    """A trim in seconds as frames: the first kept and the last kept, both included, within ``frames``.

    The start is the first frame's time and the end the time just after the
    last, so ``(first / rate, (last + 1) / rate)`` comes back unchanged.
    """
    if trim is None or frames < 1:
        return 0, max(0, frames - 1)
    first = min(frames - 1, max(0, round(trim[0] * rate)))
    end = trim[1] * rate
    last = min(frames - 1, max(first, round(end) - 1)) if math.isfinite(end) else frames - 1
    return first, last
