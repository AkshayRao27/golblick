"""What the viewer remembers about each photo or clip: where it opens, and a clip's trim.

Kept in ``$XDG_DATA_HOME/golblick/views.json``, one record per file, keyed by
name and size so it follows the file when it's moved or synced elsewhere.
Nothing is written next to the file itself.  Standard library only, so the CLI
can read a trim without the desktop extra.
"""

import contextlib
import json
import math
import os
import threading
import time
from pathlib import Path

try:
    import fcntl
except ImportError:   # Windows: only one golblick at a time is safe there
    fcntl = None

_VIEW = ("longitude", "latitude", "fov")


def views_path() -> Path:
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return data / "golblick" / "views.json"


def view_key(path: str | Path) -> str:
    """A file's key: its name and size, so its record follows it when it's moved or synced elsewhere."""
    path = Path(path)
    return f"{path.name}:{path.stat().st_size}"


def _records() -> dict | None:
    """Every record, or None from a damaged file; raises OSError for one that's there but can't be read."""
    try:
        records = json.loads(views_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError:
        return None
    return records if isinstance(records, dict) else None


def _record(path: str | Path) -> dict:
    key = view_key(path)
    try:
        record = (_records() or {}).get(key)
    except OSError:
        return {}
    return record if isinstance(record, dict) else {}


_WRITING = threading.Lock()


@contextlib.contextmanager
def _alone():
    """One writer at a time: golblick.nextcloud writes from a thread of the player's own, and two players can be open."""
    folder = views_path().parent
    folder.mkdir(parents=True, exist_ok=True)
    with _WRITING, open(folder / "views.lock", "w", encoding="utf-8") as lock:
        if fcntl is not None:
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _update(path: str | Path, change) -> bool:
    """Apply ``change`` to ``path``'s record and write the file; a record left empty is dropped.

    A ``change`` that returns False leaves the file as it is: whether it was written.
    """
    with _alone():
        return _write(path, change)


def _write(path: str | Path, change) -> bool:
    stored = _records()
    records = stored or {}
    key = view_key(path)
    record = records.get(key)
    record = dict(record) if isinstance(record, dict) else {}
    if change(record) is False:
        return False
    # Times alone say nothing, unless the file is on a linked server, where a clear still has to go.
    if set(record) - {"at", "synced"}:
        records[key] = record
    else:
        records.pop(key, None)
    target = views_path()
    partial = target.with_suffix(".part")
    partial.write_text(json.dumps(records, indent=1, sort_keys=True), encoding="utf-8")
    if stored is None:
        _set_aside(target)
    partial.replace(target)
    return True


def _set_aside(target: Path) -> None:
    """Keep a damaged file, and any kept before it, for what can still be read out of it by hand."""
    aside, n = target.with_name(f"{target.name}.damaged"), 1
    while aside.exists():
        n += 1
        aside = target.with_name(f"{target.name}.damaged-{n}")
    target.replace(aside)


def load_view(path: str | Path) -> dict | None:
    """Where ``path`` opens (longitude, latitude, fov), or None for the default.

    ``fov`` is None where a view came from a Nextcloud server that left it to the viewer.
    """
    record = _record(path)
    if not all(isinstance(record.get(k), (int, float)) for k in _VIEW[:2]):
        return None
    fov = record.get("fov")
    return {"longitude": record["longitude"], "latitude": record["latitude"],
            "fov": fov if isinstance(fov, (int, float)) else None}


def _stamp(record: dict, kind: str, at: float | None, synced: bool) -> None:
    """Note when ``kind`` (view or trim) last changed, and whether that's what a linked server has."""
    at = time.time() if at is None else at
    record.setdefault("at", {})[kind] = at
    if synced:
        record.setdefault("synced", {})[kind] = at


def _changed_since(record: dict, kind: str, at: float | None) -> bool:
    """Whether ``kind`` has changed since its time was read as ``at``; None doesn't ask."""
    times = record.get("at")
    return at is not None and float((times.get(kind) if isinstance(times, dict) else None) or 0.0) != at


def save_view(path: str | Path, view: dict | None, at: float | None = None, synced: bool = False,
              expected: float | None = None) -> bool:
    """Make ``view`` (longitude, latitude, fov) where ``path`` opens, or forget it with None.

    ``at`` is when it was chosen, now if None; ``synced`` says a linked
    Nextcloud server already has it (golblick.nextcloud).  With ``expected``,
    the time last read for it (0 for none), a view changed since is kept
    instead: whether ``view`` was saved.
    """
    def change(record: dict) -> bool:
        if _changed_since(record, "view", expected):
            return False
        for k in _VIEW:
            record.pop(k, None)
        if view is not None:
            record.update({k: round(float(view[k]), 2) for k in _VIEW[:2]})
            if view.get("fov") is not None:
                record["fov"] = round(float(view["fov"]), 2)
        _stamp(record, "view", at, synced)
        return True

    return _update(path, change)


def load_trim(path: str | Path) -> tuple[float, float] | None:
    """The part of a clip kept, ``(start, end)`` in seconds of the clip, or None for all of it."""
    trim = _record(path).get("trim")
    if not isinstance(trim, dict):
        return None
    start, end = trim.get("start"), trim.get("end")
    if not isinstance(start, (int, float)) or not isinstance(end, (int, float)) or not 0 <= start < end:
        return None
    return float(start), float(end)


def save_trim(path: str | Path, trim: tuple[float, float] | None, at: float | None = None,
              synced: bool = False, expected: float | None = None) -> bool:
    """Keep only ``(start, end)`` of a clip, in seconds; None brings the whole clip back.

    The clip itself isn't touched: a trim is where the player and ``golblick
    render --trimmed`` start and stop.  ``at``, ``synced`` and ``expected`` as for :func:`save_view`.
    """
    if trim is not None and not 0 <= trim[0] < trim[1]:
        raise ValueError(f"a trim has to start before it ends: {trim}")

    def change(record: dict) -> bool:
        if _changed_since(record, "trim", expected):
            return False
        record.pop("trim", None)
        if trim is not None:
            record["trim"] = {"start": round(float(trim[0]), 3), "end": round(float(trim[1]), 3)}
        _stamp(record, "trim", at, synced)
        return True

    return _update(path, change)


def sync_state(path: str | Path) -> dict:
    """What golblick.nextcloud keeps in a record: when each kind changed (``at``), when it was
    last the same as the server's (``synced``), and the file on the server (``nextcloud``)."""
    record = _record(path)
    return {k: dict(record[k]) if isinstance(record.get(k), dict) else {} for k in ("at", "synced", "nextcloud")}


def remember_file(path: str | Path, server: str, file_id: int | None, remote: str | None = None) -> None:
    """Keep which file ``path`` is on a Nextcloud server, and at what path there, so it isn't looked up each time.

    None forgets it.
    """
    def change(record: dict) -> None:
        record.pop("nextcloud", None)
        if file_id is not None:
            record["nextcloud"] = {"server": server, "file": file_id, "remote": remote}

    _update(path, change)


def remember_read_only(path: str | Path, read_only: bool) -> None:
    """Keep whether the server refuses changes to ``path``'s file, so the viewer offers none."""
    def change(record: dict) -> None:
        if isinstance(record.get("nextcloud"), dict):
            record["nextcloud"]["readOnly"] = read_only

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
