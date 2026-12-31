"""Linking the desktop to Nextcloud: the sync client's folders, the keyring, and keeping views and trims the same.

No real server or keyring: a fake server stands in for the golblick app, a
local HTTP server for the login and WebDAV, and the keyring test runs its own
throwaway keyring on a private session bus, with HOME pointing elsewhere.
"""

import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import textwrap
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from golblick import keyring, nextcloud, views


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    return tmp_path


# -- The sync client's folders ---------------------------------------------------------


def _config(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text), encoding="utf-8")
    return path


def test_the_sync_clients_folders_are_read_with_their_server_and_user(tmp_path):
    config = _config(tmp_path / "nextcloud.cfg", r"""
        [General]
        clientVersion=3.16.0

        [Accounts]
        0\url=https://cloud.example/
        0\dav_user=alex
        0\Folders\1\localPath=/home/alex/Nextcloud/
        0\Folders\1\targetPath=/
        0\FoldersWithPlaceholders\2\localPath="/home/alex/Caf\x00e9 photos/"
        0\FoldersWithPlaceholders\2\targetPath=/Photos/Caf\x00e9
        1\url=https://other.example/index.php
        1\user=sam
        1\Folders\1\localPath=/srv/sam
        1\Folders\1\targetPath=/Shared/
        2\url=https://nobody.example
        2\Folders\1\localPath=/srv/nobody
        2\Folders\1\targetPath=/
        """)
    folders = nextcloud.sync_folders([config, tmp_path / "missing.cfg"])

    assert folders == [
        (Path("/home/alex/Nextcloud/"), nextcloud.Place("https://cloud.example", "alex", "/")),
        (Path("/home/alex/Café photos/"), nextcloud.Place("https://cloud.example", "alex", "/Photos/Café")),
        (Path("/srv/sam"), nextcloud.Place("https://other.example", "sam", "/Shared")),
    ]


def test_a_file_is_placed_on_the_server_only_inside_a_synced_folder(tmp_path):
    synced = tmp_path / "Nextcloud"
    (synced / "Trips 2026").mkdir(parents=True)
    clip = synced / "Trips 2026" / "VID_1.insv"
    clip.write_bytes(b"x")
    outside = tmp_path / "VID_2.insv"
    outside.write_bytes(b"x")
    folders = [(synced, nextcloud.Place("https://cloud.example", "alex", "/Photos"))]

    assert nextcloud.place(clip, folders) == nextcloud.Place("https://cloud.example", "alex",
                                                             "/Photos/Trips 2026/VID_1.insv")
    assert nextcloud.place(outside, folders) is None


# -- The store's side ------------------------------------------------------------------


def _clip(folder: Path, name="VID_20260101_120000_00_001.insv") -> Path:
    path = folder / name
    path.write_bytes(b"x" * 10)
    return path


def test_the_store_notes_when_each_part_changed_and_keeps_a_view_without_a_field_of_view(data):
    clip = _clip(data)
    before = time.time()
    views.save_view(clip, {"longitude": 30, "latitude": 5, "fov": None})
    views.save_trim(clip, (1.0, 2.0), at=123.0, synced=True)
    views.remember_file(clip, "https://cloud.example", 42, "/Trip/" + clip.name)

    assert views.load_view(clip) == {"longitude": 30, "latitude": 5, "fov": None}
    state = views.sync_state(clip)
    assert state["at"]["view"] >= before and "view" not in state["synced"]
    assert state["at"]["trim"] == state["synced"]["trim"] == 123.0
    assert state["nextcloud"] == {"server": "https://cloud.example", "file": 42, "remote": "/Trip/" + clip.name}

    # Cleared, the record stays while the file is known on a server, so the clear can still go there.
    views.save_view(clip, None)
    views.save_trim(clip, None)
    assert views.sync_state(clip)["nextcloud"]["file"] == 42
    views.remember_file(clip, "https://cloud.example", None)
    assert views.views_path().read_text(encoding="utf-8").strip() == "{}"


def test_two_golblicks_writing_at_once_lose_nothing(data):
    script = textwrap.dedent("""
        import sys
        from golblick import views
        for clip in sys.argv[1:]:
            views.save_trim(clip, (1.0, 2.0))
        """)
    clips = [_clip(data, f"VID_20260101_120000_00_{n:03}.insv") for n in range(120)]
    runs = [subprocess.Popen([sys.executable, "-c", script, *map(str, clips[n::3])], stderr=subprocess.PIPE, text=True)
            for n in range(3)]
    assert [run.communicate(timeout=60)[1] for run in runs] == ["", "", ""]
    assert [clip.name for clip in clips if views.load_trim(clip) is None] == []


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root can read any file")
def test_a_store_that_cant_be_read_is_left_alone(data):
    first, second = _clip(data), _clip(data, "VID_20260101_120000_00_002.insv")
    views.save_trim(first, (1.0, 2.0))
    views.views_path().chmod(0)
    assert views.load_trim(first) is None

    with pytest.raises(PermissionError):
        views.save_trim(second, (3.0, 4.0))

    views.views_path().chmod(0o600)
    assert views.load_trim(first) == (1.0, 2.0)


@pytest.mark.parametrize("damage", [
    lambda text: text[:len(text) // 2],
    lambda text: b"",
    lambda text: b"\xff" + text,
    lambda text: b"[" + text + b"]",
], ids=["cut short", "empty", "not text", "not records"])
def test_a_damaged_store_is_set_aside_before_a_new_one_is_written(data, damage):
    clip = _clip(data)
    kept = []
    for _ in range(2):
        views.save_trim(clip, (1.0, 2.0))
        kept.append(damage(views.views_path().read_bytes()))
        views.views_path().write_bytes(kept[-1])
        assert views.load_trim(clip) is None
        views.save_view(clip, {"longitude": 30, "latitude": 5, "fov": None})
        assert views.load_view(clip) == {"longitude": 30, "latitude": 5, "fov": None}

    folder = views.views_path().parent
    assert [(folder / name).read_bytes() for name in ("views.json.damaged", "views.json.damaged-2")] == kept


# -- Keeping the two sides the same ----------------------------------------------------


class FakeServer:
    """The golblick app's API as nextcloud.sync uses it, for one file."""

    def __init__(self, view=None, trim=None, view_at=None, trim_at=None, can_set=True, video=True, times=True):
        self.view, self.trim, self.view_at, self.trim_at = view, trim, view_at, trim_at
        self.can_set, self.video, self.times = can_set, video, times
        self.sent = []
        self.lookups = 0
        self.offset = 0.0   # the server's clock less this computer's

    def file_id(self, where):
        self.lookups += 1
        return 7

    def info(self, file_id):
        answer = {"sphere": True, "video": self.video, "canSetView": self.can_set,
                  "view": ({**self.view, "chosen": True} if self.view
                           else {"longitude": -90.0, "latitude": 0.0, "fov": None, "chosen": False})}
        if self.times:
            answer["viewAt"] = self.view_at
        if self.video:
            answer["trim"] = None if self.trim is None else {"start": self.trim[0], "end": self.trim[1]}
            if self.times:
                answer["trimAt"] = self.trim_at
        return answer

    def set_view(self, file_id, view):
        self.sent.append(("view", view))
        self.view, self.view_at = view, time.time() + self.offset
        return {}

    def set_trim(self, file_id, trim):
        self.sent.append(("trim", trim))
        self.trim, self.trim_at = trim, time.time() + self.offset
        return {}


@pytest.fixture
def synced(data):
    folder = data / "Nextcloud"
    folder.mkdir()
    return _clip(folder), [(folder, nextcloud.Place("https://cloud.example", "alex", "/"))]


def test_a_view_chosen_here_goes_to_the_server_turned_into_the_copys_frame(synced):
    clip, folders = synced
    server = FakeServer()
    views.save_view(clip, {"longitude": 30.0, "latitude": 10.0, "fov": 60.0})

    assert nextcloud.sync(clip, heading=178.0, folders=folders, server=server) == set()
    # The desktop faces the camera's forward; the server's copy isn't turned, so its longitude is ours less the turn.
    assert server.sent == [("view", {"longitude": -148.0, "latitude": 10.0, "fov": 60.0})]
    # Once sent, nothing more goes, and the file id isn't looked up again.
    assert nextcloud.sync(clip, heading=178.0, folders=folders, server=server) == set()
    assert len(server.sent) == 1 and server.lookups == 1


def test_a_newer_change_on_the_server_comes_here_and_an_older_one_doesnt(synced):
    clip, folders = synced
    views.save_trim(clip, (3.0, 7.0), at=1000.0)
    newer = FakeServer(view={"longitude": 0.0, "latitude": -5.0, "fov": None}, view_at=2000.0,
                       trim=(1.0, 5.0), trim_at=2000.0)

    assert nextcloud.sync(clip, heading=178.0, folders=folders, server=newer) == {"view", "trim"}
    assert views.load_view(clip) == {"longitude": 178.0, "latitude": -5.0, "fov": None}
    assert views.load_trim(clip) == (1.0, 5.0)
    assert newer.sent == []

    # Changed here at 2500; the server's trim, from 2000, is older and is replaced.
    views.save_trim(clip, (2.0, 6.0), at=2500.0)
    assert nextcloud.sync(clip, heading=178.0, folders=folders, server=newer) == set()
    assert newer.sent == [("trim", (2.0, 6.0))]


def test_a_clear_here_clears_the_server_and_a_read_only_file_keeps_its_change_here(synced):
    clip, folders = synced
    server = FakeServer(view={"longitude": 10.0, "latitude": 0.0, "fov": 70.0}, view_at=100.0)
    nextcloud.sync(clip, folders=folders, server=server)
    views.save_view(clip, None)
    nextcloud.sync(clip, folders=folders, server=server)
    assert server.sent == [("view", None)]

    shared = FakeServer(view={"longitude": 10.0, "latitude": 0.0, "fov": 70.0}, view_at=100.0, can_set=False)
    views.save_view(clip, {"longitude": 45.0, "latitude": 0.0, "fov": 75.0})
    assert nextcloud.sync(clip, folders=folders, server=shared) == set()
    assert shared.sent == [] and views.load_view(clip)["longitude"] == 45.0
    # Kept, so the viewer can grey out what the server would refuse; and forgotten once it accepts again.
    assert views.sync_state(clip)["nextcloud"]["readOnly"] is True
    nextcloud.sync(clip, folders=folders, server=server)
    assert views.sync_state(clip)["nextcloud"]["readOnly"] is False


def test_an_older_server_without_times_or_trims_takes_changes_from_here_and_keeps_trims_here(synced):
    clip, folders = synced
    server = FakeServer(view={"longitude": 10.0, "latitude": 0.0, "fov": None}, times=False)
    server.video = False   # an app from before trims: no trim in its answer at all
    views.save_view(clip, {"longitude": 20.0, "latitude": 0.0, "fov": 75.0})
    views.save_trim(clip, (1.0, 2.0))

    nextcloud.sync(clip, folders=folders, server=server)
    assert server.sent == [("view", {"longitude": 20.0, "latitude": 0.0, "fov": 75.0})]
    assert views.load_trim(clip) == (1.0, 2.0)


def test_a_clock_off_by_an_hour_here_doesnt_decide_which_change_is_newer(synced):
    clip, folders = synced
    now = time.time()
    # This computer an hour slow: the web's change, from a minute ago, is kept by this computer's clock,
    # so a change made here after it is still sent.
    slow = FakeServer(trim=(1.0, 5.0), trim_at=now + 3600 - 60)
    slow.offset = 3600.0
    assert nextcloud.sync(clip, folders=folders, server=slow) == {"trim"}
    views.save_trim(clip, (2.0, 6.0))
    nextcloud.sync(clip, folders=folders, server=slow)
    assert slow.sent == [("trim", (2.0, 6.0))]

    # An hour fast: a change made here offline ten minutes ago loses to the web's from a minute ago.
    views.save_trim(clip, (3.0, 7.0), at=now + 3600 - 600)
    fast = FakeServer(trim=(4.0, 8.0), trim_at=now - 60)
    fast.offset = -3600.0
    assert nextcloud.sync(clip, folders=folders, server=fast) == {"trim"}
    assert fast.sent == [] and views.load_trim(clip) == (4.0, 8.0)


class Files(FakeServer):
    """Several files by path; an id no file has any more is answered as the app answers any file that isn't a sphere."""

    def __init__(self, ids: dict[str, int], **kwargs):
        super().__init__(**kwargs)
        self.ids, self.views = ids, {}

    def file_id(self, where):
        self.lookups += 1
        return self.ids[where.remote]

    def info(self, file_id):
        if file_id not in self.ids.values():
            return {"sphere": False, "etag": None}
        self.view = self.views.get(file_id)
        return super().info(file_id)

    def set_view(self, file_id, view):
        self.views[file_id] = view
        return super().set_view(file_id, ("file", file_id, view))


def test_two_copies_alike_in_name_and_size_each_go_to_their_own_file(data):
    # Kept here as one record (a moved file keeps its view), but on the server they are two files.
    one, other = data / "Synced" / "Trip", data / "Synced" / "Best of"
    for folder in (one, other):
        folder.mkdir(parents=True)
    first, second = _clip(one), _clip(other)
    folders = [(data / "Synced", nextcloud.Place("https://cloud.example", "alex", "/"))]
    server = Files({"/Trip/" + first.name: 7, "/Best of/" + second.name: 8})

    nextcloud.sync(first, folders=folders, server=server)
    views.save_view(second, {"longitude": 30.0, "latitude": 0.0, "fov": 75.0})
    nextcloud.sync(second, folders=folders, server=server)

    assert [file for _, (_, file, _) in server.sent] == [8]


def test_a_file_replaced_on_the_server_is_found_again_by_its_path(synced):
    clip, folders = synced
    server = Files({"/" + clip.name: 7})
    nextcloud.sync(clip, folders=folders, server=server)
    server.ids["/" + clip.name] = 9   # deleted and uploaded again: a new id; the old one answers "not a sphere"

    views.save_view(clip, {"longitude": 30.0, "latitude": 0.0, "fov": 75.0})
    nextcloud.sync(clip, folders=folders, server=server)

    assert [file for _, (_, file, _) in server.sent] == [9]
    assert views.sync_state(clip)["nextcloud"]["file"] == 9


def test_a_file_that_isnt_synced_or_a_server_that_isnt_linked_is_left_alone(synced, data, monkeypatch):
    clip, folders = synced
    elsewhere = _clip(data, "VID_20260101_120000_00_002.insv")
    assert nextcloud.sync(elsewhere, folders=folders, server=FakeServer()) == set()
    monkeypatch.setattr(nextcloud, "connect", lambda server, user=None: None)
    views.save_view(clip, {"longitude": 20.0, "latitude": 0.0, "fov": 75.0})
    assert nextcloud.sync(clip, folders=folders) == set()


def test_a_replaced_file_the_server_knows_nothing_about_gets_the_view_and_trim_kept_here(synced):
    clip, folders = synced
    old = FakeServer()
    views.save_view(clip, {"longitude": 30.0, "latitude": 0.0, "fov": 75.0})
    views.save_trim(clip, (1.0, 2.0))
    nextcloud.sync(clip, folders=folders, server=old)

    # Deleted and uploaded again: under its new id nothing was ever set, which isn't the same as cleared.
    fresh = FakeServer()
    assert nextcloud.sync(clip, folders=folders, server=fresh) == set()
    assert fresh.sent == [("view", {"longitude": 30.0, "latitude": 0.0, "fov": 75.0}), ("trim", (1.0, 2.0))]
    assert views.load_trim(clip) == (1.0, 2.0)

    # Cleared there, it is cleared here.
    cleared = FakeServer(view_at=time.time() + 60, trim_at=time.time() + 60)
    assert nextcloud.sync(clip, folders=folders, server=cleared) == {"view", "trim"}
    assert views.load_view(clip) is None and views.load_trim(clip) is None


def test_a_change_made_after_this_computers_clock_was_set_back_is_still_sent(synced):
    clip, folders = synced
    now = time.time()
    # Synced while the clock here was a day fast; it has been put right since.
    views.save_trim(clip, (1.0, 5.0), at=now + 86400, synced=True)
    server = FakeServer(trim=(1.0, 5.0), trim_at=now - 60)

    views.save_trim(clip, (2.0, 6.0))
    assert nextcloud.sync(clip, folders=folders, server=server) == set()
    assert server.sent == [("trim", (2.0, 6.0))] and views.load_trim(clip) == (2.0, 6.0)


@pytest.mark.parametrize("during", ["info", "set_trim"])
@pytest.mark.parametrize("before", [True, False])
def test_a_change_made_while_the_server_answers_isnt_undone_by_the_answer(synced, during, before):
    clip, folders = synced
    server = FakeServer(trim=(1.0, 5.0), trim_at=time.time() - 60)
    if during == "set_trim":
        views.save_trim(clip, (2.0, 6.0))
    answer = getattr(server, during)

    def edited_meanwhile(*args):
        setattr(server, during, answer)
        if before:
            views.save_trim(clip, (3.0, 7.0))
        result = answer(*args)
        if not before:
            views.save_trim(clip, (3.0, 7.0))
        return result

    setattr(server, during, edited_meanwhile)
    nextcloud.sync(clip, folders=folders, server=server)
    assert views.load_trim(clip) == (3.0, 7.0)
    nextcloud.sync(clip, folders=folders, server=server)
    assert server.trim == (3.0, 7.0) and views.load_trim(clip) == (3.0, 7.0)


# -- The server, over HTTP --------------------------------------------------------------


class _Handler(BaseHTTPRequestHandler):
    seen: list = []
    polls = 0
    account: str | None = None

    def log_message(self, *_):
        pass

    def _answer(self, status, body, kind="application/json"):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _body(self):
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def do_POST(self):
        body = self._body()
        type(self).seen.append(("POST", self.path, self.headers, body))
        base = f"http://{self.headers['Host']}"
        if self.path == "/index.php/login/v2":
            self._answer(200, {"poll": {"token": "t0k", "endpoint": f"{base}/login/v2/poll"},
                               "login": f"{base}/login/v2/flow/abc"})
        elif self.path == "/login/v2/poll":
            type(self).polls += 1
            if type(self).polls < 2 or body != b"token=t0k":
                self._answer(404, [])
            else:
                self._answer(200, {"server": base, "loginName": "alex", "appPassword": "app-pw"})

    def do_GET(self):
        type(self).seen.append(("GET", self.path, self.headers, b""))
        known = self.path == "/ocs/v2.php/cloud/user?format=json" and type(self).account
        self._answer(200 if known else 404, {"ocs": {"data": {"id": type(self).account}}} if known else {})

    def do_PROPFIND(self):
        body = self._body()
        type(self).seen.append(("PROPFIND", self.path, self.headers, body))
        if self.headers.get("Authorization") != "Basic YWxleDphcHAtcHc=":
            self._answer(401, b"")
            return
        self._answer(207, b'<?xml version="1.0"?><d:multistatus xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
                          b"<d:response><d:propstat><d:prop><oc:fileid>1634</oc:fileid></d:prop></d:propstat>"
                          b"</d:response></d:multistatus>", "application/xml")

    def do_PUT(self):
        type(self).seen.append(("PUT", self.path, self.headers, self._body()))
        self._answer(200, {"view": {}})

    def do_DELETE(self):
        type(self).seen.append(("DELETE", self.path, self.headers, self._body()))
        self._answer(200, {"ocs": {"meta": {"status": "ok"}, "data": []}})

    def date_time_string(self, timestamp=None):
        return super().date_time_string(time.time() + type(self).ahead)


@pytest.fixture(autouse=True)
def no_real_keyring(monkeypatch):
    """A keyring call a test forgot to replace fails, instead of reaching the keyring of whoever runs the tests."""
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)


@pytest.fixture
def http_server():
    _Handler.seen, _Handler.polls, _Handler.ahead, _Handler.account = [], 0, 0.0, None
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def _basic(login, password):
    return "Basic " + base64.b64encode(f"{login}:{password}".encode()).decode()


def test_linking_waits_for_the_browser_and_keeps_the_app_password_in_the_keyring(http_server, monkeypatch):
    kept = {}
    monkeypatch.setattr(keyring, "ready", lambda: None)
    monkeypatch.setattr(keyring, "lookup_all", lambda attributes, prompt=False: [])
    monkeypatch.setattr(keyring, "store", lambda label, attributes, secret: kept.update(
        label=label, attributes=attributes, secret=secret))
    shown = []

    assert nextcloud.link(http_server + "/", shown.append, every=0.01) == "alex"
    assert shown == [http_server + "/login/v2/flow/abc"]
    assert kept["secret"] == "app-pw"
    assert kept["attributes"] == {"application": "golblick", "kind": "nextcloud", "server": http_server,
                                  "user": "alex"}
    assert not [r for r in _Handler.seen if r[0] == "DELETE"]


def test_linking_again_revokes_the_password_it_replaces(http_server, monkeypatch):
    Ring(monkeypatch, http_server, ("alex", "old-pw"))

    nextcloud.link(http_server, lambda page: None, every=0.01)
    deletes = [r for r in _Handler.seen if r[0] == "DELETE"]
    assert [(r[1], r[2]["Authorization"]) for r in deletes] == [("/ocs/v2.php/core/apppassword",
                                                                 _basic("alex", "old-pw"))]


def test_a_password_the_keyring_wont_keep_is_revoked_and_a_locked_keyring_stops_before_the_login(
        http_server, monkeypatch):
    monkeypatch.setattr(keyring, "ready", lambda: None)
    monkeypatch.setattr(keyring, "lookup_all", lambda attributes, prompt=False: [])

    def refuse(label, attributes, secret):
        raise keyring.KeyringError("the keyring stayed locked, so the password wasn't stored")

    monkeypatch.setattr(keyring, "store", refuse)
    with pytest.raises(keyring.KeyringError):
        nextcloud.link(http_server, lambda page: None, every=0.01)
    deletes = [r for r in _Handler.seen if r[0] == "DELETE"]
    assert [r[2]["Authorization"] for r in deletes] == [_basic("alex", "app-pw")]

    _Handler.seen = []

    def locked():
        raise keyring.KeyringError("the keyring stayed locked, so the password wasn't stored")

    monkeypatch.setattr(keyring, "ready", locked)
    with pytest.raises(keyring.KeyringError):
        nextcloud.link(http_server, lambda page: None, every=0.01)
    assert _Handler.seen == []   # no login started, so no password made


def test_linking_outlasts_a_poll_that_fails(http_server, monkeypatch):
    kept = []
    monkeypatch.setattr(keyring, "ready", lambda: None)
    monkeypatch.setattr(keyring, "lookup_all", lambda attributes, prompt=False: [])
    monkeypatch.setattr(keyring, "store", lambda label, attributes, secret: kept.append(attributes["user"]))
    real, failed = nextcloud._request, []

    def flaky(url, *args, **kwargs):
        if url.endswith("/poll") and not failed:
            failed.append(url)
            raise nextcloud.NextcloudError(f"couldn't reach {url}: timed out")
        return real(url, *args, **kwargs)

    monkeypatch.setattr(nextcloud, "_request", flaky)
    assert nextcloud.link(http_server, lambda page: None, every=0.01) == "alex"
    assert failed and kept == ["alex"]


class Ring(list):
    """The keyring as the Secret Service keeps it: an item is replaced only by one with all the same attributes."""

    def __init__(self, monkeypatch, server, *kept):
        super().__init__(({**nextcloud._keyring_attributes(server), "user": user}, password) for user, password in kept)
        monkeypatch.setattr(keyring, "ready", lambda: None)
        for name in ("lookup_all", "lookup", "store", "delete"):
            monkeypatch.setattr(keyring, name, getattr(self, name))

    def lookup_all(self, attributes, prompt=False):
        return [(password, dict(kept)) for kept, password in self if attributes.items() <= kept.items()]

    def lookup(self, attributes, prompt=False):
        return next(iter(self.lookup_all(attributes)), None)

    def store(self, label, attributes, password):
        self[:] = [item for item in self if item[0] != attributes] + [(dict(attributes), password)]

    def delete(self, attributes, exactly=False):
        self[:] = [item for item in self if not (attributes == item[0] if exactly else attributes.items() <= item[0].items())]


@pytest.mark.parametrize("before", [[("sam", "old-pw")], [("sam", "old-pw"), ("alex", "older-pw")],
                                    [("alex", "older-pw"), ("sam", "old-pw")]])
def test_linking_leaves_only_the_new_password_in_the_keyring_and_valid(http_server, monkeypatch, before):
    ring = Ring(monkeypatch, http_server, *before)

    assert nextcloud.link(http_server, lambda page: None, every=0.01) == "alex"
    assert [(kept["user"], password) for kept, password in ring] == [("alex", "app-pw")]
    assert nextcloud.connect(http_server).headers["Authorization"] == _basic("alex", "app-pw")
    revoked = {r[2]["Authorization"] for r in _Handler.seen if r[0] == "DELETE"}
    assert revoked == {_basic(*each) for each in before}


def test_unlinking_revokes_every_password_kept_for_the_server(http_server, monkeypatch):
    # Before 2027.1, linking as someone else kept both.
    ring = Ring(monkeypatch, http_server, ("sam", "old-pw"), ("alex", "app-pw"))

    assert nextcloud.unlink(http_server) is True and not ring
    assert [r[2]["Authorization"] for r in _Handler.seen if r[0] == "DELETE"] == [_basic("sam", "old-pw"),
                                                                                  _basic("alex", "app-pw")]


def _two_accounts(monkeypatch, server):
    """The desktop client syncs a folder for alex and one for sam, from the same server."""
    places = [nextcloud.Place(server, user, "/") for user in ("sam", "alex")]
    monkeypatch.setattr(nextcloud, "sync_folders", lambda configs=None: [(Path("/home/x") / p.user, p) for p in places])


def _login(linked):
    return None if linked is None else linked.headers["Authorization"]


def test_a_second_account_on_the_server_is_linked_beside_the_first(http_server, monkeypatch):
    _two_accounts(monkeypatch, http_server)
    # Kept by 2026.12, which didn't say whose account it is.
    ring = Ring(monkeypatch, http_server, ("sam", "sam-pw"))
    assert nextcloud.connect(http_server, "alex") is None
    # And one for a user nothing here is synced as.
    ring.store("", {**ring[0][0], "user": "eve"}, "eve-pw")

    nextcloud.link(http_server, lambda page: None, every=0.01)
    assert _login(nextcloud.connect(http_server, "alex")) == _basic("alex", "app-pw")
    assert _login(nextcloud.connect(http_server, "sam")) == _basic("sam", "sam-pw")
    assert [r[2]["Authorization"] for r in _Handler.seen if r[0] == "DELETE"] == [_basic("eve", "eve-pw")]

    assert nextcloud.unlink(http_server, "alex") is True
    assert [kept["user"] for kept, _ in ring] == ["sam"]
    assert nextcloud.connect(http_server, "alex") is None
    assert nextcloud.unlink(http_server, "alex") is None


def test_a_password_goes_with_the_account_it_is_for_not_the_name_logged_in_with(http_server, monkeypatch):
    _two_accounts(monkeypatch, http_server)
    ring = Ring(monkeypatch, http_server, ("alex", "old-pw"))
    _Handler.account = "sam"   # logged in as "alex", say an alias, to sam's account
    nextcloud.link(http_server, lambda page: None, every=0.01)
    assert [kept.get("account") for kept, _ in ring] == [None, "sam"]
    assert _login(nextcloud.connect(http_server, "sam")) == _basic("alex", "app-pw")
    assert _login(nextcloud.connect(http_server, "alex")) == _basic("alex", "old-pw")

    # Linked again: the old one is replaced, though it was kept without saying whose account it is.
    _Handler.account, _Handler.polls = "alex", 0
    nextcloud.link(http_server, lambda page: None, every=0.01)
    assert sorted((kept["account"], password) for kept, password in ring) == [("alex", "app-pw"), ("sam", "app-pw")]


def test_a_file_is_synced_with_its_own_accounts_password(synced, monkeypatch):
    clip, folders = synced
    asked = []
    monkeypatch.setattr(nextcloud, "connect", lambda server, user=None: asked.append((server, user)))
    nextcloud.sync(clip, folders=folders)
    where = nextcloud.place(clip, folders)
    assert asked == [(where.server, where.user)]


def test_the_player_says_when_the_file_belongs_to_another_account_than_the_one_linked(http_server, monkeypatch):
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QObject, Qt

    from golblick import viewer

    _two_accounts(monkeypatch, http_server)
    Ring(monkeypatch, http_server)
    # Only the viewer's threads run at once: the server here needs its own.
    now = SimpleNamespace(Thread=lambda target, daemon: SimpleNamespace(start=target), Lock=threading.Lock)
    monkeypatch.setattr(viewer, "threading", now)
    monkeypatch.setattr(viewer._Link, "sync", lambda self: None)
    monkeypatch.setattr(viewer._Link, "browse", type("Quiet", (), {"emit": lambda *_: None, "connect": lambda *_: None})())
    said = []
    for user in ("alex", "sam"):   # the browser is logged in as alex both times
        _Handler.polls = 1
        monkeypatch.setattr(nextcloud, "place", lambda path, user=user: nextcloud.Place(http_server, user, "/a.insp"))
        link = viewer._Link(QObject(), "a.insp", lambda text, seconds: None)
        link.told.connect(said.append, Qt.ConnectionType.DirectConnection)
        link.link()
    assert ["this file is synced as sam" in text for text in said if text.startswith("Linked")] == [False, True]


def test_an_answer_cut_short_is_said_as_the_server_being_unreachable():
    with socket.create_server(("127.0.0.1", 0)) as listener:
        def answer():
            connection, _ = listener.accept()
            with connection:
                connection.recv(65536)
                connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 500\r\n\r\n{")

        threading.Thread(target=answer, daemon=True).start()
        server = nextcloud.Server(f"http://127.0.0.1:{listener.getsockname()[1]}", "alex", "app-pw")
        with pytest.raises(nextcloud.NextcloudError, match="couldn't reach"):
            server.info(7)


def test_a_redirect_to_another_host_doesnt_take_the_password_along(http_server):
    class Login(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", self.server.to + self.path)
            self.send_header("Content-Length", "0")
            self.end_headers()

    seen = []

    class Elsewhere(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            seen.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

    front, other = (ThreadingHTTPServer(("127.0.0.1", 0), kind) for kind in (Login, Elsewhere))
    for server in (front, other):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        # As a single sign-on proxy in front of Nextcloud answers a request without its own cookie.
        front.to = f"http://127.0.0.1:{other.server_address[1]}"
        nextcloud.Server(f"http://127.0.0.1:{front.server_address[1]}", "alex", "app-pw").info(7)
    finally:
        front.shutdown()
        other.shutdown()
    assert seen == [None]


@pytest.fixture
def redirecting():
    """A server that answers every request with an empty 308, as Caddy does for http on a site that has https."""
    class Moved(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def answer(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(308)
            self.send_header("Location", "https://cloud.example" + self.path)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_PUT = do_DELETE = do_PROPFIND = answer

    server = ThreadingHTTPServer(("127.0.0.1", 0), Moved)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_a_view_the_server_only_redirected_isnt_taken_for_sent(redirecting):
    server = nextcloud.Server(redirecting, "alex", "app-pw")
    for write in (lambda: server.set_view(7, {"longitude": 1.0, "latitude": 2.0, "fov": None}),
                  lambda: server.set_trim(7, None),
                  lambda: server.file_id(nextcloud.Place(redirecting, "alex", "/a.insp"))):
        with pytest.raises(nextcloud.NextcloudError, match="another address") as refused:
            write()
        assert refused.value.status == 308


def test_the_servers_clock_is_read_from_its_answers(http_server):
    _Handler.ahead = 3600.0
    server = nextcloud.Server(http_server, "alex", "app-pw")
    assert server.offset is None
    server.set_view(1634, {"longitude": 1.0, "latitude": 2.0, "fov": None})
    assert abs(server.offset - 3600.0) < 1.5


def test_the_server_is_asked_with_golblicks_password_and_as_an_api_client(http_server):
    server = nextcloud.Server(http_server, "alex", "app-pw")
    where = nextcloud.Place(http_server, "alex", "/Video test/VID_1.insv")

    assert server.file_id(where) == 1634
    server.set_view(1634, {"longitude": 1.0, "latitude": 2.0, "fov": None})
    propfind, put = _Handler.seen
    assert propfind[1] == "/remote.php/dav/files/alex/Video%20test/VID_1.insv"
    assert propfind[2]["Depth"] == "0"
    # Without OCS-APIRequest, Nextcloud refuses a write that has no browser session's CSRF token.
    assert put[2]["OCS-APIRequest"] == "true" and put[2]["Authorization"].startswith("Basic ")
    assert json.loads(put[3]) == {"longitude": 1.0, "latitude": 2.0, "fov": None}

    revoked = nextcloud.Server(http_server, "alex", "old")
    with pytest.raises(nextcloud.NextcloudError) as refused:
        revoked.file_id(where)
    assert refused.value.status == 401


# -- The keyring -----------------------------------------------------------------------


@pytest.mark.parametrize("answers", [b"", b"OK 0123\r\n"])
def test_a_bus_that_hangs_up_is_a_keyring_error_so_the_new_password_is_revoked(answers, tmp_path, monkeypatch):
    path = tmp_path / "bus"
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(path))
        listener.listen()

        def serve():
            connection, _ = listener.accept()
            connection.recv(4096)
            connection.sendall(answers)
            waiting.wait(5)
            connection.close()

        waiting = threading.Event()
        real = socket.socket.settimeout
        monkeypatch.setattr(keyring.socket.socket, "settimeout", lambda self, _: real(self, 0.2))
        monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", f"unix:path={path}")
        threading.Thread(target=serve, daemon=True).start()
        try:
            with pytest.raises(keyring.KeyringError):
                keyring.lookup({"application": "golblick"})
        finally:
            waiting.set()


def test_unlinking_with_a_locked_keyring_doesnt_say_it_wasnt_linked(monkeypatch):
    class Locked:
        """A Secret Service whose user dismisses the prompt to unlock it."""

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def call(self, destination, path, interface, member, signature="", *args):
            return {"OpenSession": (("s", ""), "/session"), "SearchItems": ([], ["/item"]),
                    "Unlock": ([], "/prompt")}.get(member, ())

        def signal(self, *_):
            return True, ("s", "")

    monkeypatch.setattr(keyring, "_Bus", Locked)
    assert nextcloud.connect("https://cloud.example") is None   # not asked to unlock: as if not linked
    with pytest.raises(keyring.KeyringError, match="stayed locked"):
        nextcloud.unlink("https://cloud.example")


def test_d_bus_values_go_out_and_come_back_the_same():
    signature = "a{sv}(oayays)ba{ss}"
    values = [{"Label": ("s", "golblick"), "Attributes": ("a{ss}", {"server": "https://x"})},
              ("/session/1", b"", b"secret \xc3\xa9", "text/plain"), True, {"a": "b", "c": "é"}]
    out = keyring._Writer()
    for part, value in zip(keyring._split(signature), values, strict=True):
        out.put(part, value)
    back = keyring._Reader(bytes(out.data))
    assert [back.get(part) for part in keyring._split(signature)] == values
    assert back.at == len(out.data)


@pytest.mark.skipif(not (shutil.which("dbus-run-session") and shutil.which("gnome-keyring-daemon")),
                    reason="needs dbus-run-session and gnome-keyring-daemon")
def test_a_secret_is_kept_replaced_found_and_forgotten_in_a_throwaway_keyring(tmp_path):
    for name in ("data", "run", "config"):
        (tmp_path / name).mkdir(mode=0o700)
    # Its own HOME and runtime directory, so the daemon can't open the user's own keyring files or socket.
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "XDG_DATA_HOME": str(tmp_path / "data"),
           "XDG_RUNTIME_DIR": str(tmp_path / "run"), "XDG_CONFIG_HOME": str(tmp_path / "config"),
           "PYTHONPATH": os.pathsep.join(sys.path)}
    script = textwrap.dedent("""
        from golblick import keyring
        a = {"application": "golblick", "server": "https://x.test"}
        print(keyring.lookup(a))
        keyring.store("golblick: x.test", {**a, "user": "alex"}, "first")
        keyring.store("golblick: x.test", {**a, "user": "alex"}, "second")
        secret, kept = keyring.lookup(a)
        print(secret, kept["user"], keyring.lookup({**a, "server": "https://y.test"}))
        print(keyring.delete(a), keyring.lookup(a))
        keyring.store("golblick: x.test", {**a, "user": "alex"}, "old")
        keyring.store("golblick: x.test", {**a, "user": "alex", "account": "id"}, "new")
        (_, old), = [each for each in keyring.lookup_all(a) if each[0] == "old"]
        print(keyring.delete(old, exactly=True), [secret for secret, _ in keyring.lookup_all(a)])
        """)
    run = subprocess.run(
        ["dbus-run-session", "--", "sh", "-c",
         'echo -n test | gnome-keyring-daemon --unlock --components=secrets >/dev/null 2>&1; "$0" -c "$1"',
         sys.executable, script], env=env, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    assert run.stdout.split("\n")[:3] == ["None", "second alex None", "1 None"], run.stderr
    assert run.stdout.split("\n")[3] == "1 ['new']", run.stderr


@pytest.mark.skipif(not shutil.which("dbus-run-session"), reason="needs dbus-run-session")
def test_a_bus_without_a_keyring_is_said_plainly(tmp_path):
    # No service directories, so nothing can start on this bus: no keyring, and no portal either.
    config = tmp_path / "bus.conf"
    config.write_text(textwrap.dedent(f"""\
        <!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
         "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
        <busconfig>
          <type>session</type>
          <listen>unix:dir={tmp_path}</listen>
          <auth>EXTERNAL</auth>
          <policy context="default"><allow send_destination="*" eavesdrop="true"/><allow eavesdrop="true"/><allow own="*"/></policy>
        </busconfig>
        """))
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "PYTHONPATH": os.pathsep.join(sys.path)}
    script = textwrap.dedent("""
        from golblick import keyring
        try:
            keyring.ready()
        except keyring.KeyringError as exc:
            print(exc)
        """)
    run = subprocess.run(["dbus-run-session", f"--config-file={config}", "--", sys.executable, "-c", script],
                         env=env, capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
    expected = "this computer has no keyring to store the password in (org.freedesktop.DBus.Error.ServiceUnknown: "
    assert run.stdout.startswith(expected), run.stdout + run.stderr


def test_unlinking_says_whether_the_server_revoked_the_password(monkeypatch):
    forgotten = []
    monkeypatch.setattr(nextcloud.keyring, "lookup_all", lambda attributes, prompt=False: [("pw", {"user": "alex"})])
    monkeypatch.setattr(nextcloud.keyring, "delete", lambda attributes: forgotten.append(attributes) or 1)
    ocs = b'{"ocs":{"meta":{"status":"%s"},"data":[]}}'
    page = b"<html>Log in</html>"
    for status, body, revoked in ((200, ocs % b"ok", True), (401, ocs % b"failure", True), (403, ocs % b"failure", False),
                                  # A sign-on page in front of Nextcloud answered, so Nextcloud was never asked.
                                  (302, b"", False), (308, b"", False), (200, page, False), (401, page, False)):
        monkeypatch.setattr(nextcloud, "_request", lambda *a, answer=(status, body), **k: answer)
        assert nextcloud.unlink("https://cloud.example") is revoked, (status, body)
    forgotten.clear()

    def offline(*a, **k):
        raise nextcloud.NextcloudError("couldn't reach https://cloud.example")

    monkeypatch.setattr(nextcloud, "_request", offline)
    # Forgotten here all the same; the password is left for the user to revoke on the server.
    assert nextcloud.unlink("https://cloud.example") is False and len(forgotten) == 1
    monkeypatch.setattr(nextcloud.keyring, "lookup_all", lambda attributes, prompt=False: [])
    assert nextcloud.unlink("https://cloud.example") is None


def test_the_player_says_when_the_server_didnt_confirm_the_password_was_revoked(monkeypatch):
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QObject, Qt

    from golblick import viewer

    monkeypatch.setattr(nextcloud, "place", lambda path: nextcloud.Place("https://cloud.example", "alex", "/a.insp"))
    parent, said = QObject(), []
    link = viewer._Link(parent, "a.insp", lambda text, seconds: None)
    link.told.connect(said.append, Qt.ConnectionType.DirectConnection)
    monkeypatch.setattr(viewer.threading, "Thread", lambda target, daemon: type("Now", (), {"start": lambda _: target()})())
    for revoked in (True, False):
        monkeypatch.setattr(nextcloud, "unlink", lambda server, user, answer=revoked: answer)
        link.unlink()
    assert ["didn't confirm" in text for text in said] == [False, True]
