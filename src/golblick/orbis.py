"""Orbis Reframe, a 360° video editor: whether it is installed, which clips it opens, and opening one.

Found the way the desktop finds it, by its desktop entry, so an AppImage
integrated by Gear Lever or AppImageLauncher counts as installed, as does the
.deb; failing that, ``orbis-reframe`` on the PATH (the tarball's launcher).
"""

import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

from . import vendors
from .errors import GolblickError
from .triage import MASTER

#: The cameras whose originals Orbis Reframe 0.11.0 opened.  It refused the OneR and
#: the X3 ("expected 2 fisheye video streams, found 1"); its own docs call the OneR
#: not planned and the X3 not yet supported.
MODELS = frozenset({"Insta360 X5"})

#: How both Orbis's own desktop entry and Gear Lever's copy of it name the window.
_WINDOW_CLASS = "orbis-reframe"

#: What the AppImage runtime exports to everything it starts; another AppImage reads them as its own.
_APPIMAGE_VARIABLES = ("APPIMAGE", "APPDIR", "ARGV0", "OWD")

_ESCAPES = {"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}


def command(path: str | Path) -> list[str] | None:
    """The command that opens ``path`` in Orbis Reframe, or None if it isn't installed."""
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
            argv = _exec(fields.get("Exec", ""), str(path))
            if argv and shutil.which(argv[0]):
                return argv
    found = shutil.which("orbis-reframe")
    return [found, str(path)] if found else None


def opens(path: str | Path) -> bool:
    """True if ``path`` is the original of a clip from a camera Orbis Reframe opens."""
    vendor = vendors.detect(path)
    if vendor is None:
        return False
    asset = vendor.classify(Path(path))
    if asset is None or asset.role != MASTER:
        return False
    try:
        return vendor.describe(path)["model"] in MODELS
    except (GolblickError, OSError):
        return False


def launch(argv: list[str]) -> None:
    """Start Orbis Reframe on its own, so it outlives this window."""
    environment = {key: value for key, value in os.environ.items() if key not in _APPIMAGE_VARIABLES}
    subprocess.Popen(argv, env=environment, start_new_session=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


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


def _exec(value: str, path: str) -> list[str] | None:
    """The Exec key as a command for ``path``; None if it takes no file.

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
            argv.append(path)
            took = True
        elif word in ("%i", "%c", "%k", "%d", "%D", "%n", "%N", "%v", "%m"):
            continue
        else:
            argv.append(word.replace("%%", "%"))
    return argv if took else None
