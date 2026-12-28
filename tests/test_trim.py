"""Trimming a clip: the part kept, as stored, as the player plays it, and as `golblick render` stitches it.

Nothing is written next to a clip: the trim lives in views.json, under a
temporary XDG data directory here.
"""

import argparse
import queue
import shutil
import subprocess
import types
from fractions import Fraction

import pytest

from golblick import cli, views


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    return tmp_path


def _clip(folder, name="VID_20260101_120000_00_001.insv", size=10):
    path = folder / name
    path.write_bytes(b"x" * size)
    return path


# -- The store ------------------------------------------------------------------------


def test_a_trim_is_kept_by_name_and_size_beside_the_view_and_each_clears_alone(data):
    clip = _clip(data)
    assert views.load_trim(clip) is None

    views.save_trim(clip, (12.0004, 40.5))
    views.save_view(clip, {"longitude": 10, "latitude": 0, "fov": 75})
    (data / "elsewhere").mkdir()
    moved = _clip(data / "elsewhere")
    assert views.load_trim(moved) == (12.0, 40.5)
    assert views.load_view(moved) == {"longitude": 10.0, "latitude": 0.0, "fov": 75.0}

    views.save_view(clip, None)
    assert views.load_trim(clip) == (12.0, 40.5)
    views.save_view(clip, {"longitude": 10, "latitude": 0, "fov": 75})
    views.save_trim(clip, None)
    assert views.load_trim(clip) is None
    assert views.load_view(clip) is not None

    views.save_view(clip, None)
    assert views.views_path().read_text(encoding="utf-8").strip() == "{}"


def test_a_view_kept_before_trims_existed_still_opens(data):
    clip = _clip(data)
    views.views_path().parent.mkdir(parents=True)
    views.views_path().write_text('{"%s": {"longitude": 5, "latitude": 1, "fov": 60}}' % views.view_key(clip))

    assert views.load_view(clip) == {"longitude": 5, "latitude": 1, "fov": 60}
    assert views.load_trim(clip) is None


def test_a_trim_that_ends_before_it_starts_is_refused_and_a_damaged_one_ignored(data):
    clip = _clip(data)
    with pytest.raises(ValueError):
        views.save_trim(clip, (5.0, 5.0))
    views.views_path().parent.mkdir(parents=True)
    views.views_path().write_text('{"%s": {"trim": {"start": 9, "end": 2}}}' % views.view_key(clip))
    assert views.load_trim(clip) is None


def test_a_trim_in_seconds_and_in_frames_go_back_and_forth_exactly():
    rate = 30000 / 1001
    for first, last in ((0, 0), (1, 1), (719, 1500), (12345, 17999)):
        trim = (first / rate, (last + 1) / rate)
        stored = (round(trim[0], 3), round(trim[1], 3))   # as views.json keeps it
        assert views.trim_frames(stored, rate, 18000) == (first, last)
    assert views.trim_frames(None, rate, 100) == (0, 99)
    assert views.trim_frames((2.0, 999.0), 10.0, 50) == (20, 49)      # an end past the clip is its end
    assert views.trim_frames((2.0, float("inf")), 10.0, 50) == (20, 49)


# -- golblick render --start / --end / --trimmed ---------------------------------------


@pytest.mark.parametrize("text, seconds", [("90", 90.0), ("1:30.5", 90.5), ("0:01:30", 90.0), ("2.25", 2.25)])
def test_a_time_is_seconds_or_minutes_and_seconds(text, seconds):
    assert cli._seconds(text) == seconds


@pytest.mark.parametrize("text", ["", "a", "1:x", "-3", "inf", "nan"])
def test_a_time_that_isnt_one_is_refused(text):
    with pytest.raises(argparse.ArgumentTypeError):
        cli._seconds(text)


def _render(data, monkeypatch, *flags):
    """Run `golblick render <clip> <flags>` up to video.stitch: its exit status and the trim stitch was handed."""
    from golblick import video

    clip = _clip(data)
    asked = {}

    def stitch(vendor, path, output, **options):
        asked.update(options)
        output.write_bytes(b"mp4")

    monkeypatch.setattr(video, "stitch", stitch)
    monkeypatch.setattr(cli, "_require_render_extra", lambda: None)
    monkeypatch.setattr(cli, "_require_vendor", lambda path: types.SimpleNamespace(extract_source=None))
    monkeypatch.setattr(cli, "_is_mp4", lambda path: True)
    status = cli.main(["render", str(clip), "-o", str(data / "out.360.mp4"), *flags])
    return status, asked.get("trim", "not stitched")


def test_render_stitches_the_whole_clip_unless_told(data, monkeypatch):
    views.save_trim(_clip(data), (3.0, 8.0))
    assert _render(data, monkeypatch) == (0, None)


def test_render_start_and_end_choose_the_part(data, monkeypatch):
    assert _render(data, monkeypatch, "--start", "1:02.5", "--end", "70") == (0, (62.5, 70.0))
    assert _render(data, monkeypatch, "--start", "5") == (0, (5.0, float("inf")))


def test_render_trimmed_takes_the_kept_trim_and_start_or_end_override_one_end(data, monkeypatch):
    views.save_trim(_clip(data), (3.0, 8.0))
    assert _render(data, monkeypatch, "--trimmed") == (0, (3.0, 8.0))
    assert _render(data, monkeypatch, "--trimmed", "--end", "9.5") == (0, (3.0, 9.5))


def test_render_trimmed_without_a_trim_says_so_and_stitches_it_all(data, monkeypatch, capsys):
    assert _render(data, monkeypatch, "--trimmed") == (0, None)
    assert "no trim saved" in capsys.readouterr().out


def test_render_refuses_an_end_before_the_start_and_a_trim_of_a_photo(data, monkeypatch, capsys):
    assert _render(data, monkeypatch, "--start", "9", "--end", "4") == (1, "not stitched")
    assert "has to come before" in capsys.readouterr().err

    monkeypatch.setattr(cli, "_is_mp4", lambda path: False)
    photo = _clip(data, "IMG_20260101_120000_00_002.insp")
    assert cli.main(["render", str(photo), "--start", "1"]) != 0
    assert "for stitching a video" in capsys.readouterr().err


# -- The stitch -----------------------------------------------------------------------


def _numbered(k: int) -> bytes:
    return k.to_bytes(4, "little")   # stands in for video._tables in the worker processes, so not a lambda


def test_a_trimmed_stitch_is_fed_the_tables_of_the_clips_own_frame_numbers(monkeypatch):
    """Steadying turns are indexed by the clip's frame, so frame 30 of the clip gets turn 30, not turn 0."""
    pytest.importorskip("numpy")
    from golblick import video

    monkeypatch.setattr(video, "_tables", _numbered)
    written = []
    encoder = types.SimpleNamespace(stdin=types.SimpleNamespace(write=written.append))
    steadied = types.SimpleNamespace(turns=[(1, 0, 0, 0)], shutter=None)

    video._feed(encoder, steadied, range(30, 42), jobs=2)

    assert [int.from_bytes(chunk, "little") for chunk in written] == list(range(30, 42))


@pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="needs ffmpeg")
def test_a_trimmed_stitch_holds_exactly_the_frames_kept(tmp_path):
    """Each lens frame's grey is five times its number, and a keyframe every 7 frames puts the in point
    between two, so a copy that starts a frame early or late, or runs on, shows in the greys.  The copy
    comes out stretched from video range (16 to 235) to full range, as a whole stitch does."""
    pytest.importorskip("numpy")
    pytest.importorskip("PIL")
    from test_video import x5_trailer

    from golblick import video
    from golblick.vendors import detect

    size, rate, frames = 128, Fraction(30000, 1001), 45
    lens = (f"color=c=black:s={size}x{size}:r={rate}:d={float(frames / rate) + 0.01:.6f},"
            "geq=lum='5*N':cb=128:cr=128")
    clip = tmp_path / "VID_20260101_120000_00_001.insv"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", lens, "-f", "lavfi", "-i", lens,
                    "-map", "0:v", "-map", "1:v", "-frames:v", str(frames), "-c:v", "libx264", "-crf", "1",
                    "-g", "7", "-pix_fmt", "yuv420p", "-f", "mp4", str(clip)], check=True)
    with clip.open("ab") as handle:
        handle.write(x5_trailer(size))

    first, last = 15, 29
    output = tmp_path / "trimmed.360.mp4"
    video.stitch(detect(str(clip)), str(clip), output, width=2 * size, steady=False, say=lambda _line: None,
                 trim=(round(first / rate, 3), round((last + 1) / rate, 3)))

    grey = subprocess.run(["ffmpeg", "-v", "error", "-i", str(output), "-vf", "crop=64:32", "-f", "rawvideo",
                           "-pix_fmt", "gray", "-"], capture_output=True, check=True).stdout
    per_frame = 64 * 32
    means = [sum(grey[k:k + per_frame]) / per_frame for k in range(0, len(grey), per_frame)]
    assert len(means) == last + 1 - first
    numbers = [round((mean * 219 / 255 + 16) / 5) for mean in means]
    assert numbers == list(range(first, last + 1)), [round(m, 1) for m in means]


# -- The player -----------------------------------------------------------------------


class _Decoder:
    """Hands over frames from ``start`` to the clip's end, as playback.Decoder does, without ffmpeg.

    ``breaks`` is a frame it can't get past, with an error, and ``ends`` one it stops at
    without; while ``slow``, nothing is ready.
    """

    made: list = []
    breaks: int | None = None
    ends: int | None = None
    slow = False

    def __init__(self, clip, size, start=0, method=None):
        self.clip, self.next_index, self.over = clip, start, False
        self.error, self.fell_back, self.method, self.closed = None, False, method, False
        _Decoder.made.append(self)

    def next(self, timeout=None):
        if self.over or self.slow:
            raise queue.Empty
        if self.breaks is not None and self.next_index >= self.breaks:
            self.error, self.over = "Invalid data found", True
            return None
        if self.next_index >= (self.ends or self.clip.frames):
            self.over = True
            return None
        frame = types.SimpleNamespace(index=self.next_index)
        self.next_index += 1
        return frame

    def close(self):
        self.closed = True


@pytest.fixture
def player(monkeypatch):
    """A VideoView on a 50-frame clip at 10 fps, its decoder stood in for and its clock driven by hand."""
    pytest.importorskip("PySide6")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("QT_QPA_PLATFORMTHEME", "")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    from PySide6.QtWidgets import QApplication

    from golblick import playback, viewer

    QApplication.instance() or QApplication([])
    settings = {}
    monkeypatch.setattr(viewer, "_settings", lambda: types.SimpleNamespace(
        value=lambda key, default=None: settings.get(key, default), setValue=settings.__setitem__))
    monkeypatch.setattr(playback, "Decoder", _Decoder)
    monkeypatch.setattr(playback, "keyframe_spacing", lambda clip: None)
    monkeypatch.setattr(_Decoder, "made", [])
    monkeypatch.setattr(_Decoder, "breaks", None)
    monkeypatch.setattr(_Decoder, "ends", None)
    monkeypatch.setattr(_Decoder, "slow", False)

    def make(trim=None, audio=False, frames=50):
        view = viewer.VideoView()
        view._least_hold = lambda: 0.0
        clock = types.SimpleNamespace(now=0.0)
        view._now = lambda: clock.now if view.playing and not view._waiting else None
        clip = types.SimpleNamespace(frames=frames, rate=Fraction(10), audio=audio, colour_range="pc",
                                     colour_space="bt709", codec="h264")
        view.show_video(types.SimpleNamespace(clip=clip, size=64, scene=None, turns=None), trim)
        return view, clock

    return make


def _play_out(view, clock, shown):
    view.position.connect(shown.append)
    for _ in range(200):
        view._advance()
        if not view.playing:
            break
        clock.now += 0.1
    return shown


def test_a_trimmed_clip_plays_from_its_start_and_stops_at_its_end(player):
    view, clock = player((1.0, 2.0))
    assert (view.first, view.last) == (10, 19)
    clock.now = 1.0

    shown = _play_out(view, clock, [])

    assert shown[0] == 10 and shown[-1] == 19 and max(shown) == 19
    assert not view.playing
    assert _Decoder.made[-1].closed   # not left decoding past the end

    view.play()   # at the end: it starts again from the start of the part kept
    assert view.target == 10


def _run(view, clock, ticks):
    for _ in range(ticks):
        view._advance()
        if view.playing:
            clock.now += 0.1


def test_skipping_frames_to_keep_up_leaves_the_sound_playing(player, monkeypatch):
    from golblick import viewer

    class Speaker:
        made: list = []
        starting = False

        def __init__(self, clip, start, volume):
            self.begun = self.closed = False
            self.made.append(self)

        def begin(self):
            self.begun = True

        def close(self):
            self.closed = True

        def feed(self):
            pass

    monkeypatch.setattr(viewer, "_Speaker", Speaker)
    view, clock = player(audio=True, frames=100)
    _run(view, clock, 5)
    _Decoder.slow = True
    _run(view, clock, 12)
    assert len(_Decoder.made) == 2   # it started again further on
    _Decoder.slow = False
    _run(view, clock, 20)

    assert view.playing and view.target > 20
    assert [s.closed for s in Speaker.made] == [False] and view._speaker is Speaker.made[0]


def test_a_seek_that_gives_no_frame_does_not_stop_the_next_one(player):
    view, clock = player()
    ended = []
    view.ended.connect(ended.append)
    _run(view, clock, 5)
    _Decoder.breaks = 40
    view.seek(45)
    _run(view, clock, 3)
    assert ended == ["Invalid data found"] and not view.playing

    view.seek(10)
    _run(view, clock, 3)
    assert view._shown == 10 and _Decoder.made[-1].closed is False


def test_a_seek_asked_for_while_one_fails_is_still_made(player):
    view, clock = player()
    _run(view, clock, 5)
    _Decoder.breaks = 40
    view.seek(45)
    view.seek(10)
    _run(view, clock, 3)
    assert view.playing and 10 <= view._shown < 40


def test_play_after_a_clip_broke_off_tries_again_from_there(player):
    view, clock = player()
    _Decoder.breaks = 20
    _play_out(view, clock, [])
    assert not view.playing and view.target == 19
    _Decoder.breaks = None

    view.play()
    clock.now = 1.9
    shown = _play_out(view, clock, [])
    assert shown == list(range(19, 50))   # none skipped to catch up


def test_play_at_the_end_of_a_clip_shorter_than_it_says_starts_it_again(player):
    view, clock = player()
    _Decoder.ends = 48
    _play_out(view, clock, [])
    assert view.target == 47

    view.play()
    assert view.target == 0


def test_seeking_a_trimmed_clip_stays_inside_it(player):
    view, _ = player((1.0, 2.0))
    view.seek(0)
    assert view.target == 10
    view.seek(45)
    assert view.target == 19


def _key(view, key):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent

    view.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier))


def test_i_and_o_do_nothing_until_trimming_starts(player):
    from PySide6.QtCore import Qt

    view, _ = player()
    view.seek(12)
    _key(view, Qt.Key.Key_I)
    view.seek(30)
    _key(view, Qt.Key.Key_O)
    assert not view.trimmed and view.trim is None


def test_trimming_chooses_at_the_frame_on_screen_and_keeps_only_on_done(player):
    from PySide6.QtCore import Qt

    view, _ = player()
    kept = []
    view.trim_kept.connect(lambda: kept.append(view.trim))
    view.start_trimming()
    assert view.trimming and not view.playing

    view.seek(12)
    _key(view, Qt.Key.Key_I)
    view.seek(30)
    _key(view, Qt.Key.Key_O)
    assert view.selection == (12, 30)
    assert not view.trimmed and kept == []   # nothing kept yet

    view.seek(20)
    view.set_out()   # earlier: the part chosen shrinks
    assert view.selection == (12, 20)
    view.set_in()    # at its end: one frame
    assert view.selection == (20, 20)
    view.seek(40)
    view.set_in()    # past its end: from here to the clip's end
    assert view.selection == (40, 49)

    _key(view, Qt.Key.Key_Return)
    assert not view.trimming
    assert (view.first, view.last) == (40, 49) and view.trim == (4.0, 5.0)
    assert kept == [(4.0, 5.0)]


def test_cancel_goes_back_to_the_part_kept_before(player):
    from PySide6.QtCore import Qt

    view, _ = player((1.0, 2.0))
    kept = []
    view.trim_kept.connect(lambda: kept.append(view.trim))
    view.start_trimming()
    view.choose_whole()
    assert view.selection == (0, 49)
    _key(view, Qt.Key.Key_Escape)
    assert not view.trimming and (view.first, view.last) == (10, 19) and kept == []


def test_while_trimming_the_whole_clip_can_be_reached_but_only_the_part_chosen_plays(player):
    view, clock = player((1.0, 2.0))
    view.start_trimming()
    view.seek(45)
    assert view.target == 45   # outside the part kept, to widen it
    view.choose(30, 35)
    view._advance()   # the opening seek's frame arrives, and the seek to 45 waiting behind it starts
    view._advance()
    assert view._shown == 45   # paused, a frame past the part chosen is still shown

    view.play()   # outside the part chosen: from its start
    clock.now = 3.0
    shown = _play_out(view, clock, [])
    assert shown[0] == 30 and max(shown) == 35 and not view.playing


def test_widening_the_part_kept_needs_no_clearing_first(player):
    view, _ = player((1.0, 2.0))
    view.start_trimming()
    view.seek(5)
    view.set_in()
    view.seek(30)
    view.set_out()
    view.finish_trimming(keep=True)
    assert (view.first, view.last) == (5, 30)


def test_the_bar_covers_only_the_part_kept_and_trims_only_in_its_own_mode(player):
    from PySide6.QtWidgets import QLabel, QSlider, QToolButton

    from golblick import viewer

    view, _ = player((1.0, 2.0))
    bar = viewer._video_controls(view)
    seek = next(s for s in bar.findChildren(QSlider) if s.accessibleName() == "Position")
    time = next(label for label in bar.findChildren(QLabel) if "/" in label.text())
    assert (seek.minimum(), seek.maximum()) == (10, 19)
    assert time.text().endswith("/ 0:01")

    def visible(name):
        button = next(b for b in bar.findChildren(QToolButton) if b.accessibleName() == name)
        return button.isVisibleTo(bar), button

    assert not visible("Start the trim here (I)")[0]
    view.start_trimming()
    shown, done = visible("Save trimmed clip (Enter)")
    assert shown and not seek.isVisibleTo(bar)
    view.choose_whole()
    done.click()
    assert not view.trimming and seek.isVisibleTo(bar)
    assert (seek.minimum(), seek.maximum()) == (0, 49)
    assert time.text().endswith("/ 0:05")


def test_dragging_a_handle_moves_that_end_and_shows_its_frame(player):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    from golblick import viewer

    view, _ = player((1.0, 2.0))
    view.start_trimming()
    track = viewer._TrimTrack(view, None)
    track.resize(500, 36)
    middle = 18

    QTest.mousePress(track, Qt.MouseButton.LeftButton, pos=QPoint(round(track.x_of(10)), middle))
    QTest.mouseMove(track, QPoint(round(track.x_of(4)), middle))
    QTest.mouseRelease(track, Qt.MouseButton.LeftButton, pos=QPoint(round(track.x_of(4)), middle))
    assert view.selection == (4, 19) and view.target == 4

    QTest.mousePress(track, Qt.MouseButton.LeftButton, pos=QPoint(round(track.x_of(19)), middle))
    QTest.mouseMove(track, QPoint(round(track.x_of(2)), middle))   # can't pass the other end
    QTest.mouseRelease(track, Qt.MouseButton.LeftButton, pos=QPoint(round(track.x_of(2)), middle))
    assert view.selection == (4, 4)

    QTest.mouseClick(track, Qt.MouseButton.LeftButton, pos=QPoint(round(track.x_of(40)), middle))
    assert view.selection == (4, 4) and view.target == 40   # away from the handles: only goes there


def test_a_trim_from_the_server_while_choosing_one_is_kept_on_cancel(player):
    view, _ = player((1.0, 2.0))
    view.start_trimming()
    view.choose(3, 30)
    view.set_trim((2.5, 4.0))
    assert view.selection == (3, 30)   # what's being chosen stays

    view.finish_trimming(keep=False)
    assert view.trim == (2.5, 4.0) and view.target == 25


def test_a_view_that_cannot_be_saved_says_so(player, data):
    from PySide6.QtWidgets import QMenu

    from golblick import viewer

    clip, said = _clip(data), []
    views.save_view(clip, {"longitude": 10.0, "latitude": 0.0, "fov": 75.0})
    view, _ = player()
    view.look(30.0, 5.0, 60.0)
    menu = viewer._controls(view, clip, lambda text, *a: said.append(text)).findChild(QMenu)
    items = {a.text(): a for a in menu.actions()}
    clip.rename(data / "renamed.insv")

    items["Open facing this way"].trigger()
    items["Reset point of view"].trigger()
    assert len(said) == 2 and all(text.startswith("Couldn't save the view: ") for text in said)
    assert (view.longitude, view.latitude, view.fov) == (30.0, 5.0, 60.0)
    menu.aboutToShow.emit()
    assert not items["Reset point of view"].isEnabled()


def test_trim_is_in_the_menu_once_the_clip_has_loaded(player, tmp_path):
    from golblick import viewer

    view = viewer.VideoView()
    clip = tmp_path / "VID_20260101_120000_00_001.insv"
    clip.write_bytes(b"x")
    bar = viewer._controls(view, clip, lambda *a, **k: None)
    from PySide6.QtWidgets import QMenu

    trim = next(a for a in bar.findChild(QMenu).actions() if a.text() == "Trim")
    assert not trim.isEnabled()
    loaded, _ = player()
    assert loaded is not view   # a second view, loaded
    view.show_video(loaded.video)
    assert trim.isEnabled()
    trim.trigger()
    assert view.trimming and not trim.isEnabled()


def test_a_file_read_only_on_nextcloud_offers_no_view_or_trim(player, tmp_path):
    from PySide6.QtWidgets import QMenu

    from golblick import viewer

    class Link:
        locked, where = True, None

        def read_only(self):
            return self.locked

    clip = tmp_path / "VID_20260101_120000_00_001.insv"
    clip.write_bytes(b"x")
    views.save_view(clip, {"longitude": 10.0, "latitude": 0.0, "fov": 75.0})
    view, link = viewer.VideoView(), Link()
    loaded, _ = player()
    view.show_video(loaded.video)
    menu = viewer._controls(view, clip, lambda *a, **k: None, link).findChild(QMenu)
    items = {a.text(): a for a in menu.actions() if a.text() in ("Open facing this way", "Reset point of view", "Trim")}

    assert len(items) == 3 and not any(a.isEnabled() for a in items.values())
    assert items["Trim"].toolTip() == "This file is read-only on Nextcloud."
    view.trim_changed.emit()   # a change elsewhere doesn't bring Trim back
    assert not items["Trim"].isEnabled()
    link.locked = False
    menu.aboutToShow.emit()
    assert all(a.isEnabled() for a in items.values())


def test_orbis_is_in_the_menu_only_when_it_is_installed_and_opens_the_clip(player, data, monkeypatch):
    from PySide6.QtWidgets import QMenu

    from golblick import orbis, viewer

    clip = _clip(data)
    said, started = [], []
    monkeypatch.setattr(orbis, "launch", started.append)
    monkeypatch.setattr(orbis, "opens", lambda path: path == clip)
    monkeypatch.setattr(orbis, "version", lambda: (0, 13, 1))
    view, _ = player()

    def item(installed):
        monkeypatch.setattr(orbis, "command", lambda path, trim=None: (
            ["orbis-reframe", *([repr(trim)] if trim else []), str(path)] if installed else None))
        bar = viewer._controls(view, clip, lambda text, *a: said.append(text))
        return next((a for a in bar.findChild(QMenu).actions() if a.text() == "Edit in Orbis Reframe"), None)

    assert item(installed=False) is None
    monkeypatch.setattr(orbis, "opens", lambda path: False)
    assert item(installed=True) is None
    monkeypatch.setattr(orbis, "opens", lambda path: path == clip)

    edit = item(installed=True)
    edit.trigger()
    assert started[-1] == ["orbis-reframe", str(clip)] and said[-1] == "Opening in Orbis Reframe."


def test_orbis_gets_the_trim_kept_only_from_the_version_that_takes_one(player, data, monkeypatch):
    from PySide6.QtWidgets import QMenu

    from golblick import orbis, viewer

    clip = _clip(data)
    said, started, version = [], [], [(0, 12, 0)]
    monkeypatch.setattr(orbis, "launch", started.append)
    monkeypatch.setattr(orbis, "opens", lambda path: True)
    monkeypatch.setattr(orbis, "version", lambda: version[0])
    monkeypatch.setattr(orbis, "command", lambda path, trim=None: ["orbis-reframe", *([repr(trim)] if trim else []),
                                                                   str(path)])
    view, _ = player()   # 50 frames at 10 fps
    view.set_trim((1.2, 3.5))
    edit = next(a for a in viewer._controls(view, clip, lambda text, *a: said.append(text)).findChild(QMenu).actions()
                if a.text() == "Edit in Orbis Reframe")

    edit.trigger()
    assert started[-1] == ["orbis-reframe", str(clip)]
    assert said[-1] == "Opening the full video in Orbis Reframe. Version 0.13.1 or newer can open a trimmed version of the video."
    version[0] = None   # it didn't say
    edit.trigger()
    assert started[-1] == ["orbis-reframe", str(clip)]

    version[0] = (0, 13, 0)
    edit.trigger()
    assert started[-1] == ["orbis-reframe", repr((12, 34, 10.0, 50)), str(clip)]
    assert said[-1] == "Opening the trimmed video in Orbis Reframe."
    # One being chosen isn't kept yet, so the kept one goes.
    view.start_trimming()
    view.choose(0, 49)
    edit.trigger()
    assert started[-1][1] == repr((12, 34, 10.0, 50))


# -- The controls fading ----------------------------------------------------------------


def test_a_tap_anywhere_on_a_touchscreen_brings_the_controls_back_and_another_hides_them(player):
    from PySide6.QtCore import QPoint
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QWidget

    from golblick import viewer

    view, _ = player()
    view.paintGL = lambda: None   # the stand-in clip has nothing to draw
    view.resize(400, 300)
    view.show()   # touches reach only a window that's showing
    view.play()
    fading = viewer._AutoHide(view, [QWidget(view)])
    device = QTest.createTouchDevice()

    def tap(y):
        QTest.qWait(QApplication.doubleClickInterval() + 50)   # two quick taps are a double tap
        QTest.touchEvent(view, device).press(0, QPoint(200, y))
        QTest.touchEvent(view, device).release(0, QPoint(200, y))
        QApplication.processEvents()

    # Low in the picture too, where a mouse moving brings them back: Qt sends a
    # tap as a move there first, which mustn't count as one.
    for y in (50, 250):
        fading.hide()
        tap(y)
        assert fading.shown, y
        tap(y)
        assert not fading.shown, y


def test_a_still_pointer_fades_with_the_controls_and_any_move_brings_it_back(player):
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QWidget

    from golblick import viewer

    view, _ = player()
    view.resize(400, 300)
    view.play()
    fading = viewer._AutoHide(view, [QWidget(view)])
    fading.hide()
    assert fading._blank.isActive()
    fading._blank_pointer()   # its timer, run now
    assert view.cursor().shape() == Qt.CursorShape.BlankCursor

    top = QPointF(200, 20)   # away from the controls
    fading.eventFilter(view, QMouseEvent(QEvent.Type.MouseMove, top, top, Qt.MouseButton.NoButton,
                                         Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
    assert view.cursor().shape() == Qt.CursorShape.OpenHandCursor
    assert not fading.shown   # the controls stay faded
    assert fading._blank.isActive()   # and the pointer goes again once still
