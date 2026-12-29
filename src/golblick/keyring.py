"""The desktop keyring, through the freedesktop Secret Service, with the standard library only.

golblick keeps one secret there: the app password a Nextcloud server gives it
when the desktop is linked to that server.  The Secret Service is a D-Bus API,
and PySide6's QtDBus can't send its arguments (in 6.12 a Python ``str``
appended to a ``QDBusArgument`` goes out as a byte), so this module speaks
D-Bus itself: a unix socket, the EXTERNAL login, and the few types the
service uses.  That also keeps linking open to the CLI, without the desktop
extra.
"""

from __future__ import annotations

import functools
import os
import socket
import struct
import time

from .errors import GolblickError


class KeyringError(GolblickError):
    """No keyring to keep the secret in, or it refused."""


_SERVICE = "org.freedesktop.secrets"
_ROOT = "/org/freedesktop/secrets"
_ALIGN = {"y": 1, "b": 4, "n": 2, "q": 2, "i": 4, "u": 4, "x": 8, "t": 8, "d": 8,
          "s": 4, "o": 4, "g": 1, "a": 4, "(": 8, "{": 8, "v": 1, "h": 4}
_FIXED = {"y": "B", "b": "I", "n": "h", "q": "H", "i": "i", "u": "I", "x": "q", "t": "Q", "d": "d", "h": "I"}


def _one(signature: str, at: int = 0) -> int:
    """Where the single complete type starting at ``signature[at]`` ends."""
    code = signature[at]
    if code == "a":
        return _one(signature, at + 1)
    if code in "({":
        close = ")" if code == "(" else "}"
        at += 1
        while signature[at] != close:
            at = _one(signature, at)
        return at + 1
    return at + 1


def _split(signature: str) -> list[str]:
    types, at = [], 0
    while at < len(signature):
        end = _one(signature, at)
        types.append(signature[at:end])
        at = end
    return types


class _Writer:
    def __init__(self) -> None:
        self.data = bytearray()

    def pad(self, alignment: int) -> None:
        self.data += b"\0" * (-len(self.data) % alignment)

    def put(self, signature: str, value) -> None:
        code = signature[0]
        self.pad(_ALIGN[code])
        if code in _FIXED:
            self.data += struct.pack("<" + _FIXED[code], value)
        elif code in "so":
            raw = value.encode()
            self.data += struct.pack("<I", len(raw)) + raw + b"\0"
        elif code == "g":
            raw = value.encode()
            self.data += bytes([len(raw)]) + raw + b"\0"
        elif code == "v":
            inner, item = value
            self.put("g", inner)
            self.put(inner, item)
        elif code == "(":
            for part, item in zip(_split(signature[1:-1]), value, strict=True):
                self.put(part, item)
        elif code == "a":
            element = signature[1:]
            self.data += b"\0\0\0\0"
            length_at = len(self.data) - 4
            self.pad(_ALIGN[element[0]])
            start = len(self.data)
            if element == "y":
                self.data += bytes(value)
            elif element[0] == "{":
                key, item = _split(element[1:-1])
                for k, v in value.items():
                    self.pad(8)
                    self.put(key, k)
                    self.put(item, v)
            else:
                for item in value:
                    self.put(element, item)
            struct.pack_into("<I", self.data, length_at, len(self.data) - start)
        else:
            raise ValueError(f"can't send D-Bus type {signature!r}")


class _Reader:
    def __init__(self, data: bytes, at: int = 0) -> None:
        self.data, self.at = data, at

    def pad(self, alignment: int) -> None:
        self.at += -self.at % alignment

    def get(self, signature: str):
        code = signature[0]
        self.pad(_ALIGN[code])
        if code in _FIXED:
            fmt = "<" + _FIXED[code]
            (value,) = struct.unpack_from(fmt, self.data, self.at)
            self.at += struct.calcsize(fmt)
            return bool(value) if code == "b" else value
        if code in "so":
            (length,) = struct.unpack_from("<I", self.data, self.at)
            value = self.data[self.at + 4:self.at + 4 + length].decode()
            self.at += 4 + length + 1
            return value
        if code == "g":
            length = self.data[self.at]
            value = self.data[self.at + 1:self.at + 1 + length].decode()
            self.at += 1 + length + 1
            return value
        if code == "v":
            inner = self.get("g")
            return inner, self.get(inner)
        if code == "(":
            return tuple(self.get(part) for part in _split(signature[1:-1]))
        if code == "a":
            (length,) = struct.unpack_from("<I", self.data, self.at)
            self.at += 4
            element = signature[1:]
            self.pad(_ALIGN[element[0]])
            end = self.at + length
            if element == "y":
                self.at = end
                return bytes(self.data[end - length:end])
            if element[0] == "{":
                key, item = _split(element[1:-1])
                entries = {}
                while self.at < end:
                    self.pad(8)
                    k = self.get(key)
                    entries[k] = self.get(item)
                return entries
            items = []
            while self.at < end:
                items.append(self.get(element))
            return items
        raise ValueError(f"can't read D-Bus type {signature!r}")


_CALL, _RETURN, _ERROR, _SIGNAL = 1, 2, 3, 4
_FIELDS = {1: "o", 2: "s", 3: "s", 4: "s", 5: "u", 6: "s", 7: "s", 8: "g"}


def _session_socket(address: str | None) -> socket.socket:
    if not address:
        raise KeyringError("no D-Bus session bus here, so no keyring to store a password in")
    for entry in address.split(";"):
        kind, _, params = entry.partition(":")
        if kind != "unix":
            continue
        options = dict(p.split("=", 1) for p in params.split(",") if "=" in p)
        if "path" in options:
            target = options["path"]
        elif "abstract" in options:
            target = "\0" + options["abstract"]
        else:
            continue
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.settimeout(30)
        try:
            connection.connect(target)
        except OSError:
            connection.close()
            continue
        return connection
    raise KeyringError(f"couldn't reach the D-Bus session bus at {address}")


class _Bus:
    """One connection to the session bus: method calls, and waiting for a signal."""

    def __init__(self, address: str | None = None) -> None:
        self.socket = _session_socket(address if address is not None else os.environ.get("DBUS_SESSION_BUS_ADDRESS"))
        self.buffer = b""
        self.serial = 0
        self.signals: list[dict] = []
        self.socket.sendall(b"\0AUTH EXTERNAL " + str(os.getuid()).encode().hex().encode() + b"\r\n")
        if not self._line().startswith(b"OK "):
            raise KeyringError("the D-Bus session bus refused golblick")
        self.socket.sendall(b"BEGIN\r\n")
        self.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "Hello")

    def close(self) -> None:
        self.socket.close()

    def __enter__(self) -> _Bus:
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def _recv(self, count: int) -> None:
        while len(self.buffer) < count:
            chunk = self.socket.recv(65536)
            if not chunk:
                raise KeyringError("the D-Bus session bus closed the connection")
            self.buffer += chunk

    def _line(self) -> bytes:
        while b"\r\n" not in self.buffer:
            self._recv(len(self.buffer) + 1)
        line, _, self.buffer = self.buffer.partition(b"\r\n")
        return line

    def _message(self) -> dict:
        self._recv(16)
        if self.buffer[0:1] != b"l":
            raise KeyringError("the D-Bus session bus answered big-endian, which golblick doesn't read")
        body_length, _, fields_length = struct.unpack_from("<III", self.buffer, 4)
        header_end = 16 + fields_length + (-(16 + fields_length) % 8)
        self._recv(header_end + body_length)
        raw, self.buffer = self.buffer[:header_end + body_length], self.buffer[header_end + body_length:]
        reader = _Reader(raw, 12)
        fields = {code: value for code, (_, value) in reader.get("a(yv)")}
        body = _Reader(raw, header_end).get(f"({fields[8]})") if fields.get(8) else ()
        return {"type": raw[1], "fields": fields, "body": body}

    def call(self, destination: str, path: str, interface: str, member: str,
             signature: str = "", *args) -> tuple:
        self.serial += 1
        body = _Writer()
        for part, value in zip(_split(signature), args, strict=True):
            body.put(part, value)
        fields = [(1, ("o", path)), (2, ("s", interface)), (3, ("s", member)), (6, ("s", destination))]
        if signature:
            fields.append((8, ("g", signature)))
        header = _Writer()
        header.data += b"l" + bytes([_CALL, 0, 1]) + struct.pack("<II", len(body.data), self.serial)
        header.put("a(yv)", fields)
        header.pad(8)
        self.socket.sendall(bytes(header.data) + bytes(body.data))
        while True:
            message = self._message()
            if message["type"] == _SIGNAL:
                self.signals.append(message)
                continue
            if message["fields"].get(5) != self.serial:
                continue
            if message["type"] == _ERROR:
                detail = message["body"][0] if message["body"] else ""
                error = f"{message['fields'].get(4)}: {detail}".rstrip(": ")
                if message["fields"].get(4) == "org.freedesktop.DBus.Error.ServiceUnknown" and destination == _SERVICE:
                    raise KeyringError(f"this computer has no keyring to store the password in ({error})")
                raise KeyringError(error)
            return message["body"]

    def signal(self, path: str, interface: str, member: str, timeout: float) -> tuple:
        """The body of the next ``member`` signal from ``path``, waiting up to ``timeout`` seconds."""
        deadline = time.monotonic() + timeout
        while True:
            for message in self.signals:
                fields = message["fields"]
                if fields.get(1) == path and fields.get(2) == interface and fields.get(3) == member:
                    self.signals.remove(message)
                    return message["body"]
            left = deadline - time.monotonic()
            if left <= 0:
                raise KeyringError("the keyring didn't answer in time")
            self.socket.settimeout(left)
            try:
                message = self._message()
            except TimeoutError:
                continue
            finally:
                self.socket.settimeout(30)
            if message["type"] == _SIGNAL:
                self.signals.append(message)


class _Keyring:
    def __init__(self, bus: _Bus) -> None:
        self.bus = bus
        _, self.session = self._service("OpenSession", "sv", "plain", ("s", ""))

    def _service(self, member: str, signature: str = "", *args) -> tuple:
        return self.bus.call(_SERVICE, _ROOT, "org.freedesktop.Secret.Service", member, signature, *args)

    def _prompt(self, prompt: str, timeout: float) -> tuple | None:
        """Show the keyring's own prompt, if it needs one; its result, or None if it was dismissed."""
        if prompt == "/":
            return ("v", None)
        self.bus.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "AddMatch", "s",
                      f"type='signal',interface='org.freedesktop.Secret.Prompt',member='Completed',path='{prompt}'")
        self.bus.call(_SERVICE, prompt, "org.freedesktop.Secret.Prompt", "Prompt", "s", "")
        dismissed, result = self.bus.signal(prompt, "org.freedesktop.Secret.Prompt", "Completed", timeout)
        return None if dismissed else result

    def find(self, attributes: dict[str, str], prompt: bool) -> list[str]:
        unlocked, locked = self._service("SearchItems", "a{ss}", attributes)
        if locked and prompt:
            opened, waiting = self._service("Unlock", "ao", locked)
            unlocked += opened
            if waiting != "/":
                result = self._prompt(waiting, 300)
                if result is not None and result[1]:
                    unlocked += list(result[1])
            if not unlocked:
                raise KeyringError("the keyring stayed locked")
        return unlocked

    def secret(self, item: str) -> bytes:
        (_, _, value, _), = self.bus.call(_SERVICE, item, "org.freedesktop.Secret.Item", "GetSecret", "o",
                                          self.session)
        return value

    def _default(self) -> str:
        """The default collection, unlocked; made if the keyring has none yet."""
        (collection,) = self._service("ReadAlias", "s", "default")
        if collection == "/":
            collection, waiting = self._service("CreateCollection", "a{sv}s",
                                                {"org.freedesktop.Secret.Collection.Label": ("s", "Login")},
                                                "default")
            if collection == "/":
                result = self._prompt(waiting, 300)
                if result is None:
                    raise KeyringError("the keyring wasn't set up, so the password wasn't stored")
                collection = result[1]
        opened, waiting = self._service("Unlock", "ao", [collection])
        if collection not in opened and (waiting == "/" or self._prompt(waiting, 300) is None):
            raise KeyringError("the keyring stayed locked, so the password wasn't stored")
        return collection

    def store(self, label: str, attributes: dict[str, str], value: bytes) -> None:
        properties = {"org.freedesktop.Secret.Item.Label": ("s", label),
                      "org.freedesktop.Secret.Item.Attributes": ("a{ss}", attributes)}
        _, waiting = self.bus.call(_SERVICE, self._default(), "org.freedesktop.Secret.Collection", "CreateItem",
                                   "a{sv}(oayays)b", properties, (self.session, b"", value, "text/plain"), True)
        if waiting != "/" and self._prompt(waiting, 300) is None:
            raise KeyringError("the keyring stayed locked, so the password wasn't stored")

    def attributes(self, item: str) -> dict[str, str]:
        (kept,) = self.bus.call(_SERVICE, item, "org.freedesktop.DBus.Properties", "Get", "ss",
                                "org.freedesktop.Secret.Item", "Attributes")
        return dict(kept[1])

    def delete(self, item: str) -> None:
        (waiting,) = self.bus.call(_SERVICE, item, "org.freedesktop.Secret.Item", "Delete")
        if waiting != "/":
            self._prompt(waiting, 300)


def _bus_errors(function):
    """A bus that hangs or closes is a KeyringError too, so no caller takes it for something else."""
    @functools.wraps(function)
    def call(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except OSError as exc:
            raise KeyringError(f"the keyring didn't answer: {exc}") from exc
    return call


@_bus_errors
def store(label: str, attributes: dict[str, str], secret: str) -> None:
    """Keep ``secret`` in the keyring under ``attributes``, replacing one kept under the same ones."""
    with _Bus() as bus:
        _Keyring(bus).store(label, attributes, secret.encode())


@_bus_errors
def ready() -> None:
    """Unlock the keyring, asking the user if it's locked, so a password can be stored in it now."""
    with _Bus() as bus:
        _Keyring(bus)._default()


def lookup(attributes: dict[str, str], prompt: bool = False) -> tuple[str, dict[str, str]] | None:
    """The secret kept under ``attributes``, with all the attributes it was kept under; or None.

    A locked keyring counts as none unless ``prompt`` is set, in which case the
    keyring asks the user to unlock it.
    """
    return next(iter(lookup_all(attributes, prompt)), None)


@_bus_errors
def lookup_all(attributes: dict[str, str], prompt: bool = False) -> list[tuple[str, dict[str, str]]]:
    """Every secret kept under ``attributes``, as :func:`lookup` gives one; in no order that lasts."""
    found = []
    with _Bus() as bus:
        keyring = _Keyring(bus)
        for item in keyring.find(attributes, prompt):
            found.append((keyring.secret(item).decode(), keyring.attributes(item)))
    return found


@_bus_errors
def delete(attributes: dict[str, str], exactly: bool = False) -> int:
    """Forget every secret kept under ``attributes``, or with ``exactly`` only under no others; how many there were."""
    with _Bus() as bus:
        keyring = _Keyring(bus)
        items = keyring.find(attributes, prompt=True)
        if exactly:
            items = [item for item in items if keyring.attributes(item) == attributes]
        for item in items:
            keyring.delete(item)
    return len(items)
