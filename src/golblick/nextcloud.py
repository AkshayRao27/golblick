"""Linking the desktop to a Nextcloud server, so a synced clip opens and trims the same in both.

For a photo or clip in a folder the Nextcloud desktop client syncs, where
it opens and a clip's trim are kept on the server by the golblick app, keyed
by the server's file id, as the sphere player there keeps them.  The desktop
keeps its own copy in :mod:`golblick.views`, so it works offline, and sends a
change when it can; when both sides changed, the newer change wins.

The server is found from the sync client's own settings, which name each
synced folder and where it is on the server, and hold no password.  Linking
uses Nextcloud's Login Flow v2: the browser asks the user to approve, and the
server gives golblick an app password of its own, which the user can revoke
in Nextcloud's security settings.  It is stored in the desktop keyring
(:mod:`golblick.keyring`).  Standard library only, like :mod:`golblick.views`.
"""

from __future__ import annotations

import base64
import configparser
import email.utils
import functools
import http.client
import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ElementTree
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import __version__, keyring, views
from .errors import GolblickError


class NextcloudError(GolblickError):
    """The server couldn't be reached, or answered with an error."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


_AGENT = f"golblick/{__version__}"
_KEYRING = {"application": "golblick", "kind": "nextcloud"}


def server_url(url: str) -> str:
    """``url`` as golblick keys a server: no trailing slash or ``index.php``."""
    url = url.strip().rstrip("/")
    return url[:-len("/index.php")] if url.endswith("/index.php") else url


@dataclass(frozen=True)
class Place:
    """Where a local file is on a Nextcloud server."""

    server: str    # as server_url() gives it
    user: str      # the account's user id, for its WebDAV path
    remote: str    # the file's path in that user's files, from "/"


def _client_configs() -> list[Path]:
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return [config / "Nextcloud" / "nextcloud.cfg",
            Path.home() / ".var/app/com.nextcloud.desktopclient.nextcloud/config/Nextcloud/nextcloud.cfg"]


def _qt_value(raw: str) -> str:
    """A value from a Qt settings file: quotes dropped, escapes read."""
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        raw = raw[1:-1]
    simple = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"'}
    return re.sub(r"\\(x[0-9a-fA-F]{1,4}|.)",
                  lambda m: chr(int(m[1][1:], 16)) if m[1][0] == "x" else simple.get(m[1], m[1]), raw)


def sync_folders(configs: list[Path] | None = None) -> list[tuple[Path, Place]]:
    """Each folder the Nextcloud desktop client syncs: its local path, and where it is on the server."""
    folders = []
    for config in configs if configs is not None else _client_configs():
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        parser.optionxform = str
        try:
            parser.read(config, encoding="utf-8")
        except (OSError, configparser.Error):
            continue
        if not parser.has_section("Accounts"):
            continue
        accounts: dict[str, dict] = {}
        for key, raw in parser.items("Accounts"):
            parts = key.split("\\")
            account = accounts.setdefault(parts[0], {"folders": {}})
            if len(parts) == 2:
                account[parts[1]] = _qt_value(raw)
            elif len(parts) == 4 and parts[1] in ("Folders", "FoldersWithPlaceholders", "Multifolders"):
                account["folders"].setdefault((parts[1], parts[2]), {})[parts[3]] = _qt_value(raw)
        for account in accounts.values():
            url, user = account.get("url"), account.get("dav_user") or account.get("user")
            if not url or not user:
                continue
            for folder in account["folders"].values():
                local, target = folder.get("localPath"), folder.get("targetPath")
                if local and target is not None:
                    remote = "/" + target.strip("/")
                    folders.append((Path(local), Place(server_url(url), user, remote)))
    return folders


def place(path: str | Path, folders: list[tuple[Path, Place]] | None = None) -> Place | None:
    """Where ``path`` is on a Nextcloud server, if the desktop client syncs it; else None."""
    path = Path(os.path.realpath(path))
    for local, folder in folders if folders is not None else sync_folders():
        try:
            inside = path.relative_to(os.path.realpath(local))
        except ValueError:
            continue
        remote = folder.remote.rstrip("/") + "/" + inside.as_posix()
        return Place(folder.server, folder.user, remote)
    return None


def _keeps_password(old: str, new: str) -> bool:
    """Whether a redirect from ``old`` to ``new`` stays on the server, or only moves it from http to https."""
    before, after = urllib.parse.urlsplit(old), urllib.parse.urlsplit(new)
    ports = {"http": 80, "https": 443}
    here, there = ((u.scheme, u.port or ports.get(u.scheme)) for u in (before, after))
    return before.hostname == after.hostname and (here == there or (here, there) == (("http", 80), ("https", 443)))


class _Redirects(urllib.request.HTTPRedirectHandler):
    """Follows a redirect without golblick's password when it leaves the server; urllib would send it along."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        request = super().redirect_request(req, fp, code, msg, headers, newurl)
        if request is not None and not _keeps_password(req.full_url, newurl):
            request.remove_header("Authorization")
        return request


@functools.cache
def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_Redirects)


def _request(url: str, method: str = "GET", body: bytes | None = None, headers: dict | None = None,
             timeout: float = 10.0, date: list | None = None) -> tuple[int, bytes]:
    """The server's status and body; ``date``, if given, gets the answer's Date header."""
    request = urllib.request.Request(url, data=body, method=method,
                                     headers={"User-Agent": _AGENT, **(headers or {})})
    try:
        try:
            answer = _opener().open(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            answer = exc
        with answer:
            if date is not None and answer.headers is not None:
                date.append(answer.headers.get("Date"))
            return answer.status, answer.read()
    except (OSError, http.client.HTTPException) as exc:
        raise NextcloudError(f"couldn't reach {url.split('/index.php')[0]}: {getattr(exc, 'reason', exc)}") from exc


class Server:
    """A linked server, as golblick's own app password reaches it."""

    def __init__(self, url: str, login: str, password: str, timeout: float = 10.0) -> None:
        self.url, self.timeout = server_url(url), timeout
        token = base64.b64encode(f"{login}:{password}".encode()).decode()
        # OCS-APIRequest tells Nextcloud this isn't a browser page, so a write needs no CSRF token.
        self.headers = {"Authorization": f"Basic {token}", "OCS-APIRequest": "true", "Accept": "application/json"}
        # The server's clock less this computer's, in seconds, from its last answer; None before one.
        self.offset: float | None = None

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        headers = dict(self.headers)
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        date: list = []
        sent = time.time()
        status, raw = _request(f"{self.url}/index.php/apps/golblick{path}", method, data, headers, self.timeout,
                               date)
        self._clock(date[0] if date else None, sent, time.time())
        if status == 401:
            raise NextcloudError(f"{self.url} no longer accepts golblick's password; link it again", status)
        self._refuse_redirect(status)
        if status >= 400:
            try:
                detail = json.loads(raw).get("error") or json.loads(raw).get("message")
            except (ValueError, AttributeError):
                detail = None
            raise NextcloudError(detail or f"{self.url} answered {status}", status)
        try:
            return json.loads(raw or b"{}")
        except ValueError as exc:
            raise NextcloudError(f"{self.url} didn't answer as the golblick app does; is it installed?",
                                 status) from exc

    def _refuse_redirect(self, status: int) -> None:
        """urllib follows a redirect only for a GET: any other request that got one hasn't been carried out."""
        if 300 <= status < 400:
            raise NextcloudError(f"{self.url} redirected golblick to another address ({status})", status)

    def _clock(self, date: str | None, sent: float, received: float) -> None:
        try:
            at = email.utils.parsedate_to_datetime(date).timestamp()
        except (TypeError, ValueError):
            return
        # Date counts whole seconds: the middle of its second, against the middle of the request.
        self.offset = at + 0.5 - (sent + received) / 2

    def file_id(self, where: Place) -> int:
        """The server's id for the file at ``where``."""
        quoted = "/".join(urllib.parse.quote(part) for part in where.remote.split("/"))
        url = f"{self.url}/remote.php/dav/files/{urllib.parse.quote(where.user)}{quoted}"
        body = (b'<?xml version="1.0"?><d:propfind xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
                b"<d:prop><oc:fileid/></d:prop></d:propfind>")
        status, raw = _request(url, "PROPFIND", body, {**self.headers, "Depth": "0",
                                                         "Content-Type": "application/xml"}, self.timeout)
        if status == 401:
            raise NextcloudError(f"{self.url} no longer accepts golblick's password; link it again", status)
        self._refuse_redirect(status)
        if status != 207:
            raise NextcloudError(f"{where.remote} isn't on {self.url} ({status})", status)
        found = ElementTree.fromstring(raw).find(".//{http://owncloud.org/ns}fileid")
        if found is None or not (found.text or "").strip().isdigit():
            raise NextcloudError(f"{self.url} didn't say which file {where.remote} is")
        return int(found.text)

    def info(self, file_id: int) -> dict:
        return self._call("GET", f"/sphere/{file_id}/info")

    def set_view(self, file_id: int, view: dict | None) -> dict:
        if view is None:
            return self._call("DELETE", f"/sphere/{file_id}/view")
        return self._call("PUT", f"/sphere/{file_id}/view", view)

    def set_trim(self, file_id: int, trim: tuple[float, float] | None) -> dict:
        if trim is None:
            return self._call("DELETE", f"/sphere/{file_id}/trim")
        return self._call("PUT", f"/sphere/{file_id}/trim", {"start": trim[0], "end": trim[1]})


def _keyring_attributes(server: str) -> dict[str, str]:
    return {**_KEYRING, "server": server_url(server)}


def _accounts(server: str) -> set[str]:
    """The user ids the desktop client syncs folders for from ``server``."""
    return {place.user for _, place in sync_folders() if place.server == server_url(server)}


def _account(kept: dict[str, str], synced: set[str]) -> str | None:
    """The user id a password kept under ``kept`` is for; None if that can't be told.

    2026.12 kept only the name logged in with, which can be an email address instead of the user id.
    """
    login = kept.get("user")
    return kept.get("account") or (login if login in synced else None)


def _user_id(linked: Server) -> str | None:
    """The user id of ``linked``'s account, as the desktop client's settings and WebDAV paths have it."""
    try:
        status, raw = _request(f"{linked.url}/ocs/v2.php/cloud/user?format=json", "GET", None, linked.headers,
                               linked.timeout)
        found = json.loads(raw)["ocs"]["data"]["id"] if status == 200 else None
    except (NextcloudError, ValueError, KeyError, TypeError):
        return None
    return found if isinstance(found, str) and found else None


def link(server: str, show: Callable[[str], object], cancelled: Callable[[], bool] = lambda: False,
         wait: float = 1200.0, every: float = 2.0) -> str:
    """Link to ``server`` with Nextcloud's Login Flow v2; the user name it was approved for.

    ``show`` is given the page where the user logs in and approves (open it in
    their browser); this waits up to ``wait`` seconds for that, then stores the
    app password in the keyring.
    """
    server = server_url(server)
    attributes = _keyring_attributes(server)
    # Opened before the login, so a password the server makes always has somewhere to go.
    keyring.ready()
    previous = keyring.lookup_all(attributes, prompt=True)
    status, raw = _request(f"{server}/index.php/login/v2", "POST", b"")
    try:
        start = json.loads(raw) if status == 200 else None
        token, endpoint, login_page = start["poll"]["token"], start["poll"]["endpoint"], start["login"]
    except (ValueError, KeyError, TypeError) as exc:
        raise NextcloudError(f"{server} didn't offer a login ({status}); is it really a Nextcloud server?", status) from exc
    show(login_page)
    body = urllib.parse.urlencode({"token": token}).encode()
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if cancelled():
            raise NextcloudError("linking was cancelled")
        try:
            status, raw = _request(endpoint, "POST", body, {"Content-Type": "application/x-www-form-urlencoded"})
        except NextcloudError:
            # The user may be approving it right now: a password made and never fetched would stay valid, unseen.
            status = None
        if status == 200:
            got = json.loads(raw)
            linked = Server(server, got["loginName"], got["appPassword"])
            new = {**attributes, "user": got["loginName"]}
            account = _user_id(linked)
            if account is not None:
                new["account"] = account
            try:
                keyring.store(f"golblick: Nextcloud at {urllib.parse.urlsplit(server).netloc}", new,
                              got["appPassword"])
            except keyring.KeyringError:
                _revoke(linked)
                raise
            synced = _accounts(server)
            for password, kept in previous:
                other = _account(kept, synced)
                if other in synced and other != (account or got["loginName"]):
                    continue   # another account the desktop client syncs, linked beside this one
                # The password this one replaces in the keyring would otherwise stay valid, unseen, on the server.
                if password != got["appPassword"]:
                    _revoke(Server(server, kept.get("user", ""), password))
                # Kept under other attributes it isn't replaced, and could be the one found from now on.
                if not new.items() <= kept.items():
                    keyring.delete(kept, exactly=True)
            return got["loginName"]
        time.sleep(every)
    raise NextcloudError("the login wasn't approved in time")


def _revoke(linked: Server) -> bool:
    """Ask the server to revoke ``linked``'s app password: whether it's gone (401: it already was)."""
    try:
        status, raw = _request(f"{linked.url}/ocs/v2.php/core/apppassword", "DELETE", None, linked.headers,
                               linked.timeout)
    except NextcloudError:
        return False
    # A sign-on page in front of the server can answer instead, with a redirect, 200 or 401: only Nextcloud's own counts.
    return status in (200, 401) and b'"ocs"' in raw


def unlink(server: str, user: str | None = None) -> bool | None:
    """Forget the link to ``server`` and ask the server to revoke its password: whether it did; None if it wasn't linked.

    Every account's there, or only the one with the user id ``user``.
    Offline, the password stays listed in Nextcloud's security settings, to revoke there.
    Raises KeyringError when the keyring stays locked.
    """
    found = keyring.lookup_all(_keyring_attributes(server), prompt=True)
    if user is not None:
        synced = _accounts(server)
        found = [each for each in found if _account(each[1], synced) in (user, None)]
    if not found:
        return None
    revoked = all([_revoke(Server(server, kept.get("user", ""), password)) for password, kept in found])
    if user is None:
        keyring.delete(_keyring_attributes(server))
    else:
        for _, kept in found:
            keyring.delete(kept, exactly=True)
    return revoked


def connect(server: str, user: str | None = None) -> Server | None:
    """The linked ``server``, for the account with the user id ``user`` if given; None if it isn't linked or the keyring is locked."""
    try:
        found = [each for each in keyring.lookup_all(_keyring_attributes(server)) if each[1].get("user")]
    except keyring.KeyringError:
        return None
    if user is not None and found:
        synced = _accounts(server)
        # One that doesn't say whose it is comes last: it may be this account's.
        of = {account: each for each in found if (account := _account(each[1], synced)) in (user, None)}
        found = [of[account] for account in (user, None) if account in of]
    return Server(server, found[0][1]["user"], found[0][0]) if found else None


def _wrap(degrees: float) -> float:
    return (degrees + 180.0) % 360.0 - 180.0


def _same_view(a: dict | None, b: dict | None) -> bool:
    if a is None or b is None:
        return a is b
    close = math.isclose
    return (abs(_wrap(a["longitude"] - b["longitude"])) <= 0.02
            and close(a["latitude"], b["latitude"], abs_tol=0.02)
            and (a.get("fov") is None) == (b.get("fov") is None)
            and (a.get("fov") is None or close(a["fov"], b["fov"], abs_tol=0.1)))


def _same_trim(a, b) -> bool:
    if a is None or b is None:
        return a is b
    return math.isclose(a[0], b[0], abs_tol=0.001) and math.isclose(a[1], b[1], abs_tol=0.001)


def sync(path: str | Path, heading: float = 0.0, folders: list[tuple[Path, Place]] | None = None,
         server: Server | None = None) -> set[str]:
    """Make ``path``'s view and trim the same here and on its server; which of them changed here.

    ``heading`` is how far the desktop turned a clip, degrees, to face its
    camera's forward (``scene.VideoScene.heading``): the server keeps a clip's
    longitude in its stitched copy, which isn't turned.  0 for a photo.  Does
    nothing, quietly, for a file that isn't synced or a server that isn't
    linked; raises NextcloudError when the server can't be reached.
    """
    where = place(path, folders)
    if where is None:
        return set()
    server = server or connect(where.server, where.user)
    if server is None:
        return set()
    known = views.sync_state(path)["nextcloud"]
    # Records are kept by name and size, so a copy elsewhere shares one: the id is only for the path it was found at.
    cached = known.get("file") if (known.get("server"), known.get("remote")) == (where.server, where.remote) else None

    def look_up() -> int:
        found = server.file_id(where)
        views.remember_file(path, where.server, found, where.remote)
        return found

    file_id = cached if cached is not None else look_up()
    try:
        info = server.info(file_id)
    except NextcloudError as exc:
        if exc.status != 404 or cached is None:
            raise
        info = {}
    if cached is not None and not info.get("sphere"):
        # A file replaced on the server has a new id, and the app answers for the old one as for
        # any file that isn't a sphere; the path says which file it is now.
        fresh = look_up()
        if fresh != file_id:
            file_id = fresh
            info = server.info(file_id)
    if not info.get("sphere"):
        return set()

    changed = set()
    can_set = bool(info.get("canSetView"))
    views.remember_read_only(path, not can_set)
    # The server's times are by its clock: counted on this computer's, so a clock that's off here
    # doesn't decide which change is newer.
    offset = getattr(server, "offset", None) or 0.0

    def settle(kind: str, load: Callable, remote, send: Callable, save: Callable, same) -> None:
        remote_at = float(info.get(f"{kind}At") or 0.0)
        remote_at = remote_at - offset if remote_at else 0.0
        # A server that keeps times and has none here was never told: a file uploaded again, say. Not a clear.
        never = remote is None and f"{kind}At" in info and not remote_at
        while True:
            state = views.sync_state(path)
            local, local_at = load(path), float(state["at"].get(kind) or 0.0)
            # Any difference, not only a later time: the clock here may have been set back in between.
            pending = local_at != float(state["synced"].get(kind) or 0.0) or (never and local is not None)
            if not pending or (can_set and local_at < remote_at):
                break
            if not can_set:
                return   # Read-only on the server: the change stays on this computer.
            send(local)
            # A change made here while the server answered goes too.
            if save(path, local, at=local_at, synced=True, expected=local_at):
                return
        # Within 2 s is the same time: the offset is measured to about a second, afresh each time.
        differs = not same(local, remote)
        if differs or abs(local_at - remote_at) > 2.0:
            kept = save(path, remote, at=remote_at, synced=True, expected=local_at)
            if kept and differs:
                changed.add(kind)

    view = info.get("view") or {}
    remote_view = None
    if view.get("chosen"):
        remote_view = {"longitude": _wrap(view["longitude"] + heading), "latitude": view["latitude"],
                       "fov": view.get("fov")}

    def send_view(local: dict | None) -> None:
        if local is None:
            server.set_view(file_id, None)
            return
        fov = local.get("fov")
        server.set_view(file_id, {"longitude": round(_wrap(local["longitude"] - heading), 2),
                                  "latitude": round(max(-90.0, min(90.0, local["latitude"])), 2),
                                  "fov": None if fov is None else round(max(10.0, min(120.0, fov)), 1)})

    settle("view", views.load_view, remote_view, send_view, views.save_view, _same_view)

    if info.get("video") and "trim" in info:
        trim = info.get("trim")
        remote_trim = None if not trim else (float(trim["start"]), float(trim["end"]))
        settle("trim", views.load_trim, remote_trim, lambda local: server.set_trim(file_id, local),
               views.save_trim, _same_trim)
    return changed
