"""Insta360's file naming convention, and what each role means.

The camera writes a full-quality master and a low-resolution proxy for every
video clip::

    VID_20260227_142557_00_005.insv    master, two HEVC fisheye streams
    LRV_20260227_142557_01_005.lrv     proxy, one low-bitrate H.264 stream
    IMG_20260314_090809_00_007.insp    still

The ONE R writes each lens to a file of its own, and its proxy keeps the
``.insv`` extension::

    VID_20200809_163437_00_026.insv    master, lens 0
    VID_20200809_163437_10_026.insv    master, lens 1
    LRV_20200809_163437_11_026.insv    proxy

so the prefix, not the extension, says which file is the proxy.

A clip the Insta360 app cut and saved adds a number in brackets, the same on
its master and its proxy::

    VID_20260227_142557_00_005(1772377200000).insv
    LRV_20260227_142557_01_005(1772377200000).lrv

so the number is part of the clip's group: a cut doesn't pair with the
original's proxy, which runs the whole length.

Sequence numbers restart, so the timestamp and sequence together identify a clip
only *within a directory*.
"""

from __future__ import annotations

import re
from pathlib import Path

from ...triage import MASTER, PHOTO, PROXY, AssetInfo

_NAME = re.compile(
    r"^(?P<prefix>VID|LRV|IMG)"
    r"_(?P<stamp>\d{8}_\d{6})"
    r"_(?P<marker>\d{2})"
    r"_(?P<sequence>\d+)"
    r"(?P<cut>\(\d+\))?"
    r"\.(?P<extension>insv|lrv|insp)$",
    re.IGNORECASE,
)

_ROLES = {"insv": MASTER, "lrv": PROXY, "insp": PHOTO}

#: Extensions this vendor owns, used to flag files whose names do not parse
#: rather than silently ignoring them.
EXTENSIONS = frozenset(_ROLES)


def burst(path: Path) -> str | None:
    """The capture instant ``path`` belongs to, or None if the name is foreign.

    A burst or HDR bracket writes several stills with the **same timestamp** and
    consecutive sequence numbers.  They are one press of the shutter: the frames
    differ in exposure and are taken within about a second of each other.

    Only meaningful within a directory, for the same reason the module
    docstring gives about sequence numbers; callers should not widen it.
    """
    match = _NAME.match(path.name)
    return match["stamp"] if match else None


def classify(path: Path) -> AssetInfo | None:
    """Describe ``path`` if it follows the convention, else None."""
    match = _NAME.match(path.name)
    if match is None:
        return None
    extension = match["extension"].lower()
    role = PROXY if match["prefix"].upper() == "LRV" else _ROLES[extension]
    return AssetInfo(
        role=role,
        group=f"{match['stamp']}_{match['sequence']}{match['cut'] or ''}",
        vendor="insta360",
        extension=extension,
    )
