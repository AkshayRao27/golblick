"""Orbis Reframe, a 360° video editor: whether it is installed, which version, and opening a clip in it.

Found the way the desktop finds it, by its desktop entry, so an AppImage
integrated by Gear Lever or AppImageLauncher counts as installed, as does the
.deb; failing that, ``orbis-reframe`` on the PATH (the tarball's launcher).
"""

import json
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

from . import vendors
from .triage import MASTER

#: How both Orbis's own desktop entry and Gear Lever's copy of it name the window.
_WINDOW_CLASS = "orbis-reframe"

#: What the AppImage runtime exports to everything it starts; another AppImage reads them as its own.
_APPIMAGE_VARIABLES = ("APPIMAGE", "APPDIR", "ARGV0", "OWD")

_ESCAPES = {"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}

#: The first Orbis Reframe that opens a clip trimmed, from ``--in`` and ``--out``.
TRIMS = (0, 13, 0)


def command(path: str | Path, trim: tuple[int, int, float, int] | None = None) -> list[str] | None:
    """The command that opens ``path`` in Orbis Reframe, or None if it isn't installed.

    With ``trim``, ``(first, last, rate, frames)``: the frames kept, both
    included, of a clip of ``frames`` at ``rate``; only for an Orbis from :data:`TRIMS`.
    """
    words = [*_trim_options(trim), str(path)]
    seen = set()
    for directory in _application_dirs():
        for entry in sorted(directory.glob("*.desktop")) if directory.is_dir() else ():
            if entry.name in seen:
                continue
            seen.add(entry.name)
            fields = _entry(entry)
            if fields.get("StartupWMClass") != _WINDOW_CLASS or fields.get("Hidden") == "true":
                continue
            if fields.get("TryExec") and not shutil.which(fields["TryExec"]):
                continue
            argv = _exec(fields.get("Exec", ""), words)
            if argv and shutil.which(argv[0]):
                return argv
    found = shutil.which("orbis-reframe")
    return [found, *words] if found else None


def _trim_options(trim: tuple[int, int, float, int] | None) -> list[str]:
    """``--in`` and ``--out`` for the frames kept, each left out at the clip's own end.

    Orbis shows the frame nearest a time, so each is a frame's own start: the
    first kept, and the first after the last kept.  An edge at the clip's end
    is left to Orbis, which may count the clip a frame longer or shorter.
    """
    if trim is None:
        return []
    first, last, rate, frames = trim
    options = ["--in", f"{first / rate:.3f}"] if first > 0 else []
    return options + (["--out", f"{(last + 1) / rate:.3f}"] if last < frames - 1 else [])


def opens(path: str | Path) -> bool:
    """True if ``path`` is a camera's original clip, to offer to Orbis Reframe.

    Any camera's: the cameras Orbis opens grow with each release, and it says
    itself when it can't open one.  A proxy isn't offered; the original is
    the one to edit.
    """
    vendor = vendors.detect(path)
    if vendor is None:
        return False
    asset = vendor.classify(Path(path))
    return asset is not None and asset.role == MASTER


def version() -> tuple[int, int, int] | None:
    """The installed Orbis Reframe's version, from its ``--version``; None if it isn't installed or doesn't say.

    An AppImage takes a moment to start, so the answer is kept in the cache
    until the program's size or time changes, as it does when it's updated.
    """
    argv = command("--version")
    if argv is None:
        return None
    key = json.dumps([[word, *_stamp(word)] for word in argv])
    cache = _cache_path()
    try:
        kept = json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        kept = {}
    if isinstance(kept, dict) and key in kept:
        return tuple(kept[key]) if kept[key] else None
    try:
        run = subprocess.run(argv, env=_environment(), stdin=subprocess.DEVNULL, capture_output=True, text=True,
                             timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None   # not kept: it may start next time
    found = re.search(r"orbis-reframe (\d+)\.(\d+)\.(\d+)", run.stdout)
    answer = [int(part) for part in found.groups()] if found else None
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({key: answer}), encoding="utf-8")
    except OSError:
        pass
    return tuple(answer) if answer else None


def launch(argv: list[str]) -> None:
    """Start Orbis Reframe on its own, so it outlives this window."""
    subprocess.Popen(argv, env=_environment(), start_new_session=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _environment() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if key not in _APPIMAGE_VARIABLES}


def _stamp(word: str) -> list[int]:
    """A file's size and time, so an updated program is asked again; nothing for a word that isn't one."""
    try:
        status = os.stat(word) if os.path.isabs(word) else None
    except OSError:
        return []
    return [status.st_size, status.st_mtime_ns] if status else []


def _cache_path() -> Path:
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return cache / "golblick" / "orbis-version.json"


def _application_dirs() -> list[Path]:
    # The XDG Base Directory order: the user's own entries hide the system's.
    home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    shared = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    return [Path(base) / "applications" for base in [home, *shared.split(":")] if base]


def _entry(path: Path) -> dict[str, str]:
    """The ``[Desktop Entry]`` group's keys, unlocalised."""
    fields: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return fields
    group = None
    for line in lines:
        line = line.strip()
        if line.startswith("["):
            group = line
        elif group == "[Desktop Entry]" and "=" in line and not line.startswith("#"):
            key, value = line.split("=", 1)
            fields.setdefault(key.strip(), value.strip())
    return fields


def _exec(value: str, given: list[str]) -> list[str] | None:
    """The Exec key as a command for ``given``, the options and the file; None if it takes no file.

    Unescaped as a string value first, then split as the Desktop Entry spec
    quotes arguments, which is a subset of the shell's double quotes.
    """
    value = re.sub(r"\\(.)", lambda m: _ESCAPES.get(m[1], m[0]), value)
    try:
        words = shlex.split(value)
    except ValueError:
        return None
    argv, took = [], False
    for word in words:
        if word in ("%f", "%F", "%u", "%U"):
            argv.extend(given)
            took = True
        elif word in ("%i", "%c", "%k", "%d", "%D", "%n", "%N", "%v", "%m"):
            continue
        else:
            argv.append(word.replace("%%", "%"))
    return argv if took else None
