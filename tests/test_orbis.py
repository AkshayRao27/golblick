"""Opening a clip in Orbis Reframe: finding it as the desktop does, and which clips it is offered for.

Every desktop entry is written under a temporary XDG data directory and every
program is a stub, so nothing here sees or starts the real one.
"""

import os
import subprocess

import pytest
from conftest import write_file

from golblick import orbis
from golblick.vendors.insta360 import METADATA


def model_record(name):
    text = name.encode()
    return b"\x12" + bytes([len(text)]) + text


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    home, system, programs = tmp_path / "home", tmp_path / "system", tmp_path / "bin"
    for directory in (home / "applications", system / "applications", programs):
        directory.mkdir(parents=True)
    monkeypatch.setenv("XDG_DATA_HOME", str(home))
    monkeypatch.setenv("XDG_DATA_DIRS", str(system))
    monkeypatch.setenv("PATH", f"{programs}{os.pathsep}/usr/bin{os.pathsep}/bin")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    return home / "applications", system / "applications", programs


def program(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    return path


def entry(directory, name, exec_line, extra=""):
    (directory / name).write_text(
        "[Desktop Entry]\nType=Application\nName=orbis-reframe\n"
        f"Exec={exec_line}\nStartupWMClass=orbis-reframe\n{extra}")


def test_the_entry_gear_lever_writes_for_the_appimage_is_found_and_run_as_written(desktop, tmp_path):
    home, _, _ = desktop
    image = program(tmp_path / "AppImages/orbisreframe.appimage")
    entry(home, "orbisreframe.desktop", f"env DESKTOPINTEGRATION=1 {image} %f", f"TryExec={image}\n")

    assert orbis.command("/videos/VID_00_001.insv") == ["env", "DESKTOPINTEGRATION=1", str(image),
                                                       "/videos/VID_00_001.insv"]


def test_the_entry_orbis_ships_finds_the_program_on_the_path(desktop):
    _, system, programs = desktop
    program(programs / "orbis-reframe")
    entry(system, "orbis-reframe.desktop", "orbis-reframe %f")

    assert orbis.command("/v/a b.insv") == ["orbis-reframe", "/v/a b.insv"]


def test_a_quoted_and_escaped_exec_line_keeps_a_path_with_spaces_in_one_argument(desktop, tmp_path):
    home, _, _ = desktop
    image = program(tmp_path / "my apps/orbis")
    # The string value's own escape (\s) and the Exec key's quoting, both.
    entry(home, "orbis.desktop", f'"{tmp_path}/my\\sapps/orbis" --x="50%%" %U')

    assert orbis.command("/v/c.insv") == [str(image), "--x=50%", "/v/c.insv"]


def test_nothing_is_offered_without_orbis(desktop):
    home, _, _ = desktop
    # golblick's own entry claims .insv too: the file type alone doesn't make it Orbis.
    (home / "golblick-open.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=golblick\nExec=env %f\n"
        "MimeType=video/x-insta360-insv;\n")

    assert orbis.command("/v/a.insv") is None


def test_an_entry_whose_program_is_gone_is_passed_over(desktop, tmp_path):
    home, _, programs = desktop
    gone = tmp_path / "AppImages/orbisreframe.appimage"
    entry(home, "orbisreframe.desktop", f"env DESKTOPINTEGRATION=1 {gone} %f", f"TryExec={gone}\n")
    entry(home, "elsewhere.desktop", f"{tmp_path}/missing/orbis-reframe %f")
    assert orbis.command("/v/a.insv") is None

    program(programs / "orbis-reframe")
    assert orbis.command("/v/a.insv") == [str(programs / "orbis-reframe"), "/v/a.insv"]


def test_the_users_hidden_entry_hides_the_systems(desktop, tmp_path):
    home, system, _ = desktop
    installed = program(tmp_path / "opt/orbis")
    entry(system, "orbis-reframe.desktop", f"{installed} %f")
    assert orbis.command("/v/a.insv") == [str(installed), "/v/a.insv"]

    entry(home, "orbis-reframe.desktop", f"{installed} %f", "Hidden=true\n")
    assert orbis.command("/v/a.insv") is None


def test_an_entry_that_takes_no_file_is_not_used(desktop):
    _, system, programs = desktop
    program(programs / "orbis-reframe")
    entry(system, "orbis-reframe.desktop", "orbis-reframe")

    # The launcher on the PATH still is.
    assert orbis.command("/v/a.insv") == [str(programs / "orbis-reframe"), "/v/a.insv"]


def versioned(path, version, calls):
    """A stand-in Orbis that answers --version, and notes each time it's run."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\necho "$@" >> "{calls}"\necho "orbis-reframe {version}"\n')
    path.chmod(0o755)
    return path


@pytest.mark.parametrize("name, model, offered", [
    ("VID_20260101_120000_00_001.insv", "Insta360 X5", True),
    # One lens stream in the file: Orbis up to 0.12.0 refused it, and here there's no Orbis to ask.
    ("VID_20260101_120000_00_002.insv", "Insta360 OneR", False),
    ("VID_20260101_120000_00_003.insv", "Insta360 X3", False),
    # Not the original.
    ("LRV_20260101_120000_01_004.lrv", "Insta360 X5", False),
    # A proxy that keeps the .insv extension, as the ONE R's does.
    ("LRV_20260101_120000_11_006.insv", "Insta360 X5", False),
    # Not a video.
    ("IMG_20260101_120000_00_005.insp", "Insta360 X5", False),
])
def test_it_is_offered_for_the_originals_of_the_cameras_orbis_opens(desktop, tmp_path, name, model, offered):
    clip = write_file(tmp_path / name, [(METADATA, model_record(model))], leading=b"\x00\x00\x00\x18ftypmp42")

    assert orbis.opens(clip) is offered


@pytest.mark.parametrize("version, offered", [("0.11.0", False), ("0.12.0", False), ("0.12.1", True),
                                              ("0.13.0", True), ("1.0.0", True)])
def test_a_one_r_clip_is_offered_once_orbis_is_newer_than_0_12_0(desktop, tmp_path, version, offered):
    home, _, _ = desktop
    calls = tmp_path / "calls"
    appimage = versioned(tmp_path / "AppImages" / "orbis.appimage", version, calls)
    entry(home, "orbisreframe.desktop", f"env DESKTOPINTEGRATION=1 {appimage} %f")
    one_r = write_file(tmp_path / "VID_20260101_120000_00_002.insv", [(METADATA, model_record("Insta360 OneR"))],
                       leading=b"\x00\x00\x00\x18ftypmp42")
    x5 = write_file(tmp_path / "VID_20260101_120000_00_001.insv", [(METADATA, model_record("Insta360 X5"))],
                    leading=b"\x00\x00\x00\x18ftypmp42")

    assert orbis.opens(x5) is True
    assert not calls.exists()   # every Orbis opens the X5's: no need to ask which it is
    assert orbis.opens(one_r) is offered
    assert calls.read_text() == "--version\n"


def test_the_version_is_asked_once_until_orbis_is_updated(desktop, tmp_path):
    home, _, _ = desktop
    calls = tmp_path / "calls"
    appimage = versioned(tmp_path / "orbis.appimage", "0.12.0", calls)
    entry(home, "orbisreframe.desktop", f"{appimage} %f")

    assert orbis.version() == (0, 12, 0)
    assert orbis.version() == (0, 12, 0)
    assert calls.read_text().count("--version") == 1

    # An update replaces the file, so its time changes, and it's asked again.
    versioned(appimage, "0.13.0", calls)
    assert orbis.version() == (0, 13, 0)
    assert calls.read_text().count("--version") == 2


def test_an_orbis_that_doesnt_say_its_version_counts_as_one_that_opens_only_the_x5(desktop, tmp_path):
    home, _, _ = desktop
    silent = program(tmp_path / "orbis.appimage")
    entry(home, "orbisreframe.desktop", f"{silent} %f")
    one_r = write_file(tmp_path / "VID_20260101_120000_00_002.insv", [(METADATA, model_record("Insta360 OneR"))],
                       leading=b"\x00\x00\x00\x18ftypmp42")

    assert orbis.version() is None
    assert orbis.opens(one_r) is False


def test_a_file_without_a_trailer_is_not_offered(tmp_path):
    clip = tmp_path / "VID_20260101_120000_00_001.insv"
    clip.write_bytes(b"\x00\x00\x00\x18ftypmp42")

    assert orbis.opens(clip) is False


def test_orbis_starts_on_its_own_without_this_appimages_variables(monkeypatch):
    for key in ("APPIMAGE", "APPDIR", "ARGV0", "OWD"):
        monkeypatch.setenv(key, "/tmp/.mount_golblick")
    monkeypatch.setenv("HOME", "/home/someone")
    started = []
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **options: started.append((argv, options)))

    orbis.launch(["orbis-reframe", "/v/a.insv"])

    (argv, options), = started
    assert argv == ["orbis-reframe", "/v/a.insv"]
    assert options["start_new_session"] is True
    assert not {"APPIMAGE", "APPDIR", "ARGV0", "OWD"} & set(options["env"])
    assert options["env"]["HOME"] == "/home/someone"
