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
    # Any camera's: Orbis says itself when it can't open one.
    ("VID_20260101_120000_00_002.insv", "Insta360 OneR", True),
    ("VID_20260101_120000_00_003.insv", "Insta360 X3", True),
    # Not the original.
    ("LRV_20260101_120000_01_004.lrv", "Insta360 X5", False),
    # A proxy that keeps the .insv extension, as the ONE R's does.
    ("LRV_20260101_120000_11_006.insv", "Insta360 OneR", False),
    # Not a video.
    ("IMG_20260101_120000_00_005.insp", "Insta360 X5", False),
])
def test_it_is_offered_for_any_cameras_original_clip_without_running_orbis(desktop, tmp_path, name, model,
                                                                             offered):
    home, _, _ = desktop
    calls = tmp_path / "calls"
    entry(home, "orbisreframe.desktop", f"{versioned(tmp_path / 'orbis.appimage', '0.12.0', calls)} %f")
    clip = write_file(tmp_path / name, [(METADATA, model_record(model))], leading=b"\x00\x00\x00\x18ftypmp42")

    assert orbis.opens(clip) is offered
    assert not calls.exists()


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


def test_an_orbis_that_doesnt_say_its_version_has_none(desktop, tmp_path):
    home, _, _ = desktop
    silent = program(tmp_path / "orbis.appimage")
    entry(home, "orbisreframe.desktop", f"{silent} %f")

    assert orbis.version() is None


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


def test_a_trim_goes_before_the_file_as_each_kept_edges_frame_time(desktop, tmp_path):
    home, _, _ = desktop
    image = program(tmp_path / "orbis.appimage")
    entry(home, "orbisreframe.desktop", f"{image} %f")

    # Frames 60 to 150 of 900 at 30000/1001: 2.002 s, and 151 / 29.97 = 5.0384 s.
    assert orbis.command("/v/c.insv", (60, 150, 30000 / 1001, 900)) == [
        str(image), "--in", "2.002", "--out", "5.038", "/v/c.insv"]
    # An edge at the clip's own end is left to Orbis, which may count one frame more or fewer.
    assert orbis.command("/v/c.insv", (0, 150, 30.0, 900)) == [str(image), "--out", "5.033", "/v/c.insv"]
    assert orbis.command("/v/c.insv", (60, 899, 30.0, 900)) == [str(image), "--in", "2.000", "/v/c.insv"]
    assert orbis.command("/v/c.insv", None) == [str(image), "/v/c.insv"]


def test_a_trim_goes_with_the_program_on_the_path_too(desktop):
    _, _, programs = desktop
    found = program(programs / "orbis-reframe")

    assert orbis.command("/v/c.insv", (5, 9, 10.0, 20)) == [str(found), "--in", "0.500", "--out", "1.000", "/v/c.insv"]
