"""CASTV2, the protocol a Chromecast is steered by - the sender's side of it,
written from the protocol itself with the standard library alone.

- **The wire**: TLS to port 8009 (a group of speakers on a port of its own),
  each message a length of four bytes and one small protobuf message
  (``encode``, ``Frames``): who it is from and to, a namespace, and a text
  that is JSON in every namespace used here.
- **The certificate is the device's own**: made by itself, renewed by itself
  and naming nobody, so there is no chain to check it by. What tells a device
  from another is its id and its address (providers/casting.py's ``ident``).
- **The channels** (``Device``): *connection* opens and closes a way to the
  device itself and to the app running on it, *heartbeat* asks and answers
  whether the other end is there, *receiver* starts the app that plays and
  holds the volume, *media* (``Media``) is that app's player.

One thread per device does everything on its socket: it connects, reads,
writes, keeps the heartbeat and connects again when the connection is lost.
A call from any other thread leaves its message in a queue and waits for the
answer; the listeners are called on the device's own thread, which therefore
may ask for nothing itself (``CastError``, at once, rather than a wait for an
answer only it can read). Nothing here is for the window's thread but the
state that is already known (``status``).

Everything a device says is somebody else's data: a frame's size, the JSON's
depth and every number are checked before they are used.
"""
from __future__ import annotations

import json
import math
import selectors
import socket
import ssl
import struct
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from typing import Any
from uuid import UUID

from ..core import home_net
from ..core.log import log
from . import mdns

PORT = 8009
SERVICE = "_googlecast._tcp.local"
#: Google's Default Media Receiver: the app on the device that plays an address.
DEFAULT_APP = "CC1AD845"

NS_CONNECTION = "urn:x-cast:com.google.cast.tp.connection"
NS_HEARTBEAT = "urn:x-cast:com.google.cast.tp.heartbeat"
NS_RECEIVER = "urn:x-cast:com.google.cast.receiver"
NS_MEDIA = "urn:x-cast:com.google.cast.media"

SENDER, RECEIVER, EVERYONE = "sender-0", "receiver-0", "*"

#: The protocol's own limit is 64 KiB; room above it for a device that does
#: not keep it, and never so much that a length made up fills the memory.
MAX_FRAME = 1 << 20
#: What waits to be written to a device that does not read.
MAX_WAITING = 4 << 20

CONNECT_S = 8.0
#: The device is asked whether it is there this often, and is not when
#: nothing at all has come from it for DEAD_S.
PING_S = 5.0
DEAD_S = 20.0
#: Between two tries to connect.
RETRY_S = 5.0
#: So many tries in a row that fail before the device is looked for anew: the
#: router may have given it another address.
LOOK_AGAIN = 3
ANSWER_S = 10.0
#: A Chromecast from 2013 takes well over ten seconds to start its player.
LAUNCH_S = 20.0


class CastError(Exception):
    """What a device was asked and did not do, in a few words."""


# -- the wire ------------------------------------------------------------------------

@dataclass(frozen=True)
class Message:
    source: str
    destination: str
    namespace: str
    text: str = ""
    binary: bytes = b""


def _varint(n: int) -> bytes:
    out = bytearray()
    while n > 0x7F:
        out.append(n & 0x7F | 0x80)
        n >>= 7
    out.append(n)
    return bytes(out)


def _read_varint(data: bytes, at: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        if at >= len(data) or shift > 63:
            raise ValueError("a damaged number")
        byte = data[at]
        at += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, at
        shift += 7


def encode(msg: Message) -> bytes:
    """*msg* as it goes on the wire, its length first. The fields: 1 the
    protocol's version (0), 2 source, 3 destination, 4 namespace, 5 the kind
    of payload (0 text, 1 bytes), 6 the text, 7 the bytes."""
    def text(number: int, value: bytes) -> bytes:
        return bytes([number << 3 | 2]) + _varint(len(value)) + value

    body = (b"\x08\x00" + text(2, msg.source.encode()) + text(3, msg.destination.encode())
            + text(4, msg.namespace.encode()))
    if msg.binary:
        body += b"\x28\x01" + text(7, msg.binary)
    else:
        body += b"\x28\x00" + text(6, msg.text.encode())
    return struct.pack("!I", len(body)) + body


def decode(body: bytes) -> Message:
    """The message in one frame, without its length. ValueError for bytes
    that are no such message; a field not known is passed over."""
    texts: dict[int, bytes] = {}
    at = 0
    while at < len(body):
        tag, at = _read_varint(body, at)
        kind = tag & 7
        if kind == 0:
            _value, at = _read_varint(body, at)
        elif kind == 2:
            size, at = _read_varint(body, at)
            if size > len(body) - at:
                raise ValueError("a field past the end")
            texts[tag >> 3] = body[at:at + size]
            at += size
        elif kind in (1, 5):
            at += 8 if kind == 1 else 4
            if at > len(body):
                raise ValueError("a field past the end")
        else:
            raise ValueError("an unknown kind of field")
    if not {2, 3, 4} <= texts.keys():
        raise ValueError("not a cast message")
    # UnicodeDecodeError is a ValueError.
    return Message(texts[2].decode(), texts[3].decode(), texts[4].decode(),
                   texts.get(6, b"").decode(), texts.get(7, b""))


class Frames:
    """The messages in a stream of bytes, however it was cut up on its way."""

    def __init__(self) -> None:
        self._left = bytearray()

    def feed(self, data: bytes) -> Iterator[Message]:
        self._left += data
        while len(self._left) >= 4:
            size = struct.unpack("!I", self._left[:4])[0]
            if size > MAX_FRAME:
                raise ValueError(f"a message of {size} bytes")
            if len(self._left) < 4 + size:
                return
            body = bytes(self._left[4:4 + size])
            del self._left[:4 + size]
            yield decode(body)


# -- what a device says --------------------------------------------------------------

def _num(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    try:
        got = float(value)
    except OverflowError:
        return default
    return got if math.isfinite(got) else default


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


@dataclass(frozen=True)
class ReceiverStatus:
    """The device itself: its volume, and the app on it now."""

    volume_level: float = 0.0
    volume_muted: bool = False
    app_id: str = ""
    session_id: str = ""
    transport_id: str = ""
    media: bool = False             # the app has a player that can be steered


@dataclass(frozen=True)
class MediaStatus:
    """What plays, as the app on the device last told."""

    player_state: str = "UNKNOWN"
    idle_reason: str | None = None
    current_time: float = 0.0
    media_session_id: int | None = None
    supported_media_commands: int | None = None
    duration: float | None = None
    stream_type: str = "?"
    media_metadata: dict = field(default_factory=dict)
    subtitle_tracks: list = field(default_factory=list)
    current_subtitle_tracks: list = field(default_factory=list)


@dataclass(frozen=True)
class ConnectionStatus:
    status: str                     # CONNECTING, CONNECTED, FAILED, LOST, DISCONNECTED


@dataclass(frozen=True)
class CastInfo:
    host: str
    port: int
    model_name: str
    #: It says itself that it has no screen: a speaker.
    sound_only: bool = False


def _media_status(old: MediaStatus, got: dict) -> MediaStatus:
    """*old* with what *got* says. A status leaves out what has not changed -
    the title and its tracks most often - and that is kept, but only within
    the same media session: another one's tracks are not this one's."""
    session = _int(got.get("mediaSessionId"))
    if session != old.media_session_id:
        old = MediaStatus(media_session_id=session)
    more: dict[str, Any] = {
        "player_state": str(got.get("playerState") or old.player_state),
        "idle_reason": str(got["idleReason"]) if got.get("idleReason") else None}
    if "currentTime" in got:
        more["current_time"] = _num(got["currentTime"])
    if "supportedMediaCommands" in got:
        more["supported_media_commands"] = _int(got["supportedMediaCommands"])
    if "activeTrackIds" in got:
        more["current_subtitle_tracks"] = [t for t in _list(got["activeTrackIds"])
                                           if _int(t) is not None]
    media = got.get("media")
    if isinstance(media, dict):
        length = _num(media.get("duration"), -1.0)
        more["duration"] = length if length >= 0 else None
        more["stream_type"] = str(media.get("streamType") or "?")
        more["media_metadata"] = _dict(media.get("metadata"))
        more["subtitle_tracks"] = [t for t in _list(media.get("tracks")) if isinstance(t, dict)]
    return replace(old, **more)


class _Waiting:
    """A question on its way, and the thread that waits for its answer."""

    def __init__(self) -> None:
        self.done = threading.Event()
        self.answer: dict = {}
        self.error = ""


def _context() -> ssl.SSLContext:
    """TLS to a device whose certificate no authority signed and which names
    nobody (this module's docstring)."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


# -- one device ----------------------------------------------------------------------

class Device:
    """One device to cast to. Making it connects to nothing: ``wait`` does.

    *tries*: how many times in a row it is tried before it is given up;
    None goes on until ``disconnect``."""

    def __init__(self, name: str, host: str, port: int = PORT, uuid: UUID | None = None,
                 model: str = "", tries: int | None = None, timeout: float = CONNECT_S) -> None:
        self.name = name
        self.uuid = uuid
        self.cast_info = CastInfo(host, port, model)
        self.tries, self.timeout = tries, timeout
        self.status: ReceiverStatus | None = None
        self.media_controller = Media(self)
        self._listeners: list[Any] = []
        # Everything below is shared between the device's thread and those
        # that ask it things: under the lock, and told of by _changed.
        self._changed = threading.Condition()
        self._thread: threading.Thread | None = None
        self._closing = threading.Event()
        self._out = bytearray()
        self._online = False
        self._wake: socket.socket | None = None
        self._asked: dict[int, _Waiting] = {}
        self._number = 0
        #: Whether the device has said how it is since this connection began.
        self._told = False
        #: The app's transport this connection has a way open to, and the one
        #: what is known of the player came from (kept when the connection is
        #: lost: what plays goes on, and is asked about once it is back).
        self._transport = self._played_by = ""

    # -- for the threads that ask ------------------------------------------------

    @property
    def connected(self) -> bool:
        """There, and it has said how it is since this connection began."""
        return self._online and self._told

    def register_connection_listener(self, listener: Any) -> None:
        self._listeners.append(listener)

    def wait(self, timeout: float = ANSWER_S) -> None:
        """Connected, and the device has said how it is - connecting now if
        it is not. CastError when that takes longer than *timeout*, or when
        it is given up."""
        with self._changed:
            if self._thread is None or not self._thread.is_alive() or self._closing.is_set():
                self._closing = threading.Event()
                self._thread = threading.Thread(target=self._run, args=(self._closing,),
                                                name="cast-device", daemon=True)
                self._thread.start()
            thread = self._thread
            self._changed.wait_for(lambda: self._ready() or self._thread is not thread, timeout)
            if not self._ready():
                raise CastError("no answer")

    def disconnect(self, timeout: float = 2.0) -> None:
        """Let go of the device. What plays there goes on."""
        with self._changed:
            thread = self._thread
            self._closing.set()
            self._poke()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)

    def set_volume(self, level: float) -> None:
        self.ask(NS_RECEIVER, {"type": "SET_VOLUME", "volume": {"level": float(level)}})

    def set_volume_muted(self, muted: bool) -> None:
        self.ask(NS_RECEIVER, {"type": "SET_VOLUME", "volume": {"muted": bool(muted)}})

    def launch(self, app: str = DEFAULT_APP, timeout: float = LAUNCH_S) -> str:
        """*app* running on the device - started unless it runs already - and
        a way open to it: its transport."""
        def there() -> bool:
            st = self.status
            return (self._online and st is not None and st.app_id == app and st.media
                    and bool(st.transport_id) and st.transport_id == self._transport)

        until = time.monotonic() + timeout
        with self._changed:
            if there():
                return self._transport
        self.ask(NS_RECEIVER, {"type": "LAUNCH", "appId": app}, timeout=timeout)
        with self._changed:
            # The answer may come before the app is there to be talked to.
            self._changed.wait_for(lambda: there() or not self._online,
                                   max(0.0, until - time.monotonic()))
            if not there():
                raise CastError("its player did not start")
            return self._transport

    def quit_app(self, timeout: float = ANSWER_S) -> None:
        """End the app on the device (the receiver's own STOP)."""
        st = self.status
        if st is not None and st.session_id:
            self.ask(NS_RECEIVER, {"type": "STOP", "sessionId": st.session_id}, timeout=timeout)

    def ask(self, namespace: str, data: dict, to: str = RECEIVER,
            timeout: float = ANSWER_S) -> dict:
        """Send *data* and wait for its answer. CastError when it is refused,
        does not come, or the connection goes meanwhile."""
        if threading.current_thread() is self._thread:
            raise CastError("asked on the thread that reads the answers")
        number, waiting = self._send_numbered(namespace, data, to)
        try:
            if not waiting.done.wait(timeout):
                raise CastError("no answer")
        finally:
            with self._changed:
                self._asked.pop(number, None)
        if waiting.error:
            raise CastError(waiting.error)
        return waiting.answer

    def tell(self, namespace: str, data: dict, to: str) -> int:
        """Send *data* without waiting: the number its answer will carry."""
        with self._changed:
            self._number += 1
            number = self._number
            self._put(namespace, dict(data, requestId=number), to)
            return number

    # -- inside --------------------------------------------------------------------

    def _ready(self) -> bool:
        return self._online and self._told

    def _send_numbered(self, namespace: str, data: dict, to: str) -> tuple[int, _Waiting]:
        with self._changed:
            number = self.tell(namespace, data, to)
            waiting = self._asked[number] = _Waiting()
            return number, waiting

    def _put(self, namespace: str, data: dict, to: str) -> None:
        """Queue a message for the device's thread to write (lock held)."""
        if not self._online:
            raise CastError("not connected")
        if len(self._out) > MAX_WAITING:
            raise CastError("the device does not read")
        self._out += encode(Message(SENDER, to, namespace, json.dumps(data)))
        self._poke()

    def _poke(self) -> None:
        if self._wake is not None:
            try:
                self._wake.send(b"!")
            except OSError:
                pass                # full: it is awake already

    def _call(self, listener: Any, method: str, *args: Any) -> None:
        fn = getattr(listener, method, None)
        if not callable(fn):
            return
        try:
            fn(*args)
        except Exception as e:  # noqa: BLE001 - a listener never ends the connection
            log.warning("cast %s: a listener failed (%s: %s)", self.name, type(e).__name__, e)

    def _tell_connection(self, status: str) -> None:
        for listener in list(self._listeners):
            self._call(listener, "new_connection_status", ConnectionStatus(status))

    # -- the device's own thread -----------------------------------------------------

    def _run(self, closing: threading.Event) -> None:
        failed, found = 0, False
        try:
            while not closing.is_set():
                self._tell_connection("CONNECTING")
                began = time.monotonic()
                try:
                    sock = self._open()
                except (OSError, ValueError) as e:
                    failed += 1
                    log.info("cast %s: could not connect (%s)", self.name, e)
                    self._tell_connection("FAILED")
                    if not found and self.tries is not None and failed >= self.tries:
                        return
                    if failed % LOOK_AGAIN == 0:
                        self._look_again()
                    closing.wait(RETRY_S)
                    continue
                if closing.is_set():
                    sock.close()
                    return
                failed, found = 0, True         # there: what is lost now is a break in the network
                try:
                    self._serve(sock, closing)
                except (OSError, ValueError, CastError) as e:
                    log.info("cast %s: the connection is lost (%s)", self.name, e)
                finally:
                    self._gone()
                    sock.close()
                if not closing.is_set():
                    self._tell_connection("LOST")
                    if time.monotonic() - began < RETRY_S:
                        closing.wait(RETRY_S)       # not again and again at once
        finally:
            with self._changed:
                if self._thread is threading.current_thread():
                    self._thread = None
                self._changed.notify_all()
            self._tell_connection("DISCONNECTED")

    def _look_again(self) -> None:
        """Where the device is now, by its own id - one with none stays
        where it was."""
        if self.uuid is None:
            return
        try:
            there = next((d for d in discover(2.0) if d.uuid == self.uuid), None)
        except Exception as e:  # noqa: BLE001 - tried on where it was
            log.info("cast %s: could not be looked for (%s)", self.name, type(e).__name__)
            return
        if there is None:
            return
        old, new = self.cast_info, there.cast_info
        if (new.host, new.port) != (old.host, old.port):
            log.info("cast %s: it has another address now", self.name)
            self.cast_info = new

    def _open(self) -> ssl.SSLSocket:
        plain = socket.create_connection((self.cast_info.host, self.cast_info.port), self.timeout)
        try:
            plain.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            tls = _context().wrap_socket(plain)
        except BaseException:
            plain.close()
            raise
        tls.setblocking(False)
        return tls

    def _gone(self) -> None:
        """The connection ended: whoever waits is told."""
        with self._changed:
            self._online = self._told = False
            self._out.clear()
            self._transport = ""
            asked, self._asked = self._asked, {}
            for waiting in asked.values():
                waiting.error = "the connection was lost"
                waiting.done.set()
            wake, self._wake = self._wake, None
            if wake is not None:
                wake.close()
            self._changed.notify_all()

    def _serve(self, sock: ssl.SSLSocket, closing: threading.Event) -> None:
        frames = Frames()
        inner, outer = socket.socketpair()
        inner.setblocking(False)
        outer.setblocking(False)
        with inner, selectors.DefaultSelector() as sel:
            sel.register(inner, selectors.EVENT_READ)
            sel.register(sock, selectors.EVENT_READ)
            with self._changed:
                self._out.clear()
                self._wake, self._online = outer, True
                self._put(NS_CONNECTION, {"type": "CONNECT", "origin": {}}, RECEIVER)
            self.tell(NS_RECEIVER, {"type": "GET_STATUS"}, RECEIVER)
            self._tell_connection("CONNECTED")
            heard = pinged = time.monotonic()
            goodbye = 0.0
            reading_writes = False      # TLS has something of its own to write
            while True:
                now = time.monotonic()
                if closing.is_set() and not goodbye:
                    goodbye = now + 1.0
                    with self._changed:
                        for to in filter(None, (self._transport, RECEIVER)):
                            self._put(NS_CONNECTION, {"type": "CLOSE"}, to)
                if goodbye and (now > goodbye or not self._out):
                    return
                if now - heard > DEAD_S:
                    raise CastError(f"nothing heard for {DEAD_S:.0f} s")
                if now - pinged >= PING_S:
                    pinged = now
                    with self._changed:
                        self._put(NS_HEARTBEAT, {"type": "PING"}, RECEIVER)
                writes = selectors.EVENT_WRITE if self._out or reading_writes else 0
                sel.modify(sock, selectors.EVENT_READ | writes)
                if not sock.pending():
                    sel.select(0.1 if goodbye else min(1.0, PING_S))
                try:
                    while inner.recv(4096):
                        pass
                except BlockingIOError:
                    pass
                reading_writes = False
                try:
                    data = sock.recv(65536)
                    if not data:
                        raise CastError("the device closed it")
                    heard = time.monotonic()
                    for msg in frames.feed(data):
                        self._take(msg)
                except ssl.SSLWantReadError:
                    pass
                except ssl.SSLWantWriteError:
                    reading_writes = True
                self._write(sock)

    def _write(self, sock: ssl.SSLSocket) -> None:
        while True:
            with self._changed:
                some = bytes(self._out[:16384])
            if not some:
                return
            try:
                sent = sock.send(some)
            except (ssl.SSLWantWriteError, ssl.SSLWantReadError):
                return
            with self._changed:
                del self._out[:sent]

    def _take(self, msg: Message) -> None:
        """One message from the device."""
        if msg.destination not in (SENDER, EVERYONE) or not msg.text:
            return
        try:
            data = json.loads(msg.text)
        except (ValueError, RecursionError):
            log.info("cast %s: a message that is not JSON was left", self.name)
            return
        if not isinstance(data, dict):
            return
        kind = str(data.get("type") or data.get("responseType") or "")
        if msg.namespace == NS_HEARTBEAT:
            if kind == "PING":
                with self._changed:
                    self._put(NS_HEARTBEAT, {"type": "PONG"}, msg.source)
        elif msg.namespace == NS_CONNECTION:
            if kind == "CLOSE":
                self._closed(msg.source)
        elif msg.namespace == NS_RECEIVER:
            if kind == "RECEIVER_STATUS":
                self._new_status(_dict(data.get("status")))
            self._answered(data, kind, kind == "RECEIVER_STATUS")
        elif msg.namespace == NS_MEDIA and msg.source == self._transport:
            self.media_controller._take(data, kind)
            self._answered(data, kind, kind == "MEDIA_STATUS")

    def _answered(self, data: dict, kind: str, ok: bool) -> None:
        number = _int(data.get("requestId"))
        if not number or kind == "LAUNCH_STATUS":
            return                  # LAUNCH_STATUS: the TV asks its owner first
        with self._changed:
            waiting = self._asked.pop(number, None)
        if waiting is not None:
            waiting.answer = data
            if not ok:
                waiting.error = " ".join(str(w)[:80] for w in (kind, data.get("reason")) if w)
            waiting.done.set()

    def _closed(self, source: str) -> None:
        if source == RECEIVER:
            raise CastError("the device closed it")
        if source == self._transport:
            # The app ended, or another took its place: the device's own
            # status says which one there is now.
            with self._changed:
                self._transport = self._played_by = ""
            self.media_controller._forget()
            self.tell(NS_RECEIVER, {"type": "GET_STATUS"}, RECEIVER)

    def _new_status(self, got: dict) -> None:
        old = self.status or ReceiverStatus()
        volume = _dict(got.get("volume"))
        app = next((a for a in _list(got.get("applications")) if isinstance(a, dict)), {})
        names = [_dict(n).get("name") for n in _list(app.get("namespaces"))]
        muted = volume.get("muted")
        new = ReceiverStatus(
            volume_level=min(1.0, max(0.0, _num(volume.get("level"), old.volume_level))),
            volume_muted=muted if isinstance(muted, bool) else old.volume_muted,
            app_id=str(app.get("appId") or ""), session_id=str(app.get("sessionId") or ""),
            transport_id=str(app.get("transportId") or ""), media=NS_MEDIA in names)
        way = new.transport_id if new.media else ""
        with self._changed:
            if way != self._transport:
                if self._transport:
                    self._put(NS_CONNECTION, {"type": "CLOSE"}, self._transport)
                self._transport = way
                if way:
                    self._put(NS_CONNECTION, {"type": "CONNECT", "origin": {}}, way)
                    self.tell(NS_MEDIA, {"type": "GET_STATUS"}, way)
            self.status, self._told = new, True
            other = self._played_by not in ("", way)
            self._played_by = way
            self._changed.notify_all()
        if other:
            self.media_controller._forget()


# -- the player on it ------------------------------------------------------------------

class Media:
    """The player of the app on a device (``Device.media_controller``)."""

    def __init__(self, device: Device) -> None:
        self.device = device
        self.status = MediaStatus()
        self._listeners: list[Any] = []
        self._began = threading.Event()
        self._load = 0              # the last LOAD's number
        self._pending = False       # nothing said about it yet
        self._before: int | None = None

    def register_status_listener(self, listener: Any) -> None:
        self._listeners.append(listener)

    def play_media(self, url: str, content_type: str, title: str | None = None,
                   current_time: float | None = None, stream_type: str = "LIVE",
                   media_info: dict | None = None, active: list[int] | None = None) -> None:
        """Start the player on the device, unless it runs, and hand it *url*,
        the tracks *active* turned on.
        How that went is in the status, and told to the listeners."""
        to = self.device.launch()
        metadata = {"metadataType": 0, "title": title} if title else {}
        load: dict[str, Any] = {
            "type": "LOAD", "autoplay": True,
            "media": {"contentId": url, "contentType": content_type, "streamType": stream_type,
                      "metadata": metadata, **(media_info or {})}}
        session = self.device.status
        if session is not None:
            load["sessionId"] = session.session_id
        if current_time is not None:
            load["currentTime"] = float(current_time)
        if active is not None:
            load["activeTrackIds"] = active
        with self.device._changed:      # before its answer can be read
            self._began.clear()
            self._before = self.status.media_session_id
            self._load = self.device.tell(NS_MEDIA, load, to)
            self._pending = True

    def block_until_active(self, timeout: float = ANSWER_S) -> None:
        """Until the device talks of what it was just handed, or refused it."""
        self._began.wait(timeout)

    def update_status(self) -> None:
        self._ask({"type": "GET_STATUS"}, session=False)

    def play(self) -> None:
        self._ask({"type": "PLAY"})

    def pause(self) -> None:
        self._ask({"type": "PAUSE"})

    def seek(self, seconds: float) -> None:
        self._ask({"type": "SEEK", "currentTime": float(seconds), "resumeState": "PLAYBACK_START"})

    def stop(self) -> None:
        if self._pending:
            # Handed over and not begun: there is nothing of it to stop yet
            # but the app that is about to play it.
            self.device.quit_app()
            return
        self._ask({"type": "STOP"})

    def enable_subtitle(self, track_id: int) -> None:
        self.show_tracks([track_id])

    def show_tracks(self, ids: list[int]) -> None:
        self._ask({"type": "EDIT_TRACKS_INFO", "activeTrackIds": ids})

    def _ask(self, data: dict, session: bool = True) -> None:
        to, number = self.device._transport, self.status.media_session_id
        if not to or (session and number is None):
            raise CastError("nothing is playing")
        self.device.ask(NS_MEDIA, dict(data, mediaSessionId=number) if session else data, to)

    # -- on the device's thread ------------------------------------------------------

    def _tell(self, method: str, *args: Any) -> None:
        for listener in list(self._listeners):
            self.device._call(listener, method, *args)

    def _set(self, status: MediaStatus) -> None:
        self.status = status
        self._tell("new_media_status", status)

    def _forget(self) -> None:
        """The app is gone, and what it played with it."""
        self._load, self._pending = 0, False
        self._began.set()
        self._set(MediaStatus())

    def _take(self, data: dict, kind: str) -> None:
        number = _int(data.get("requestId")) or 0
        with self.device._changed:      # play_media sets it under the lock
            ours = bool(number) and number == self._load
        if kind == "MEDIA_STATUS":
            told = [s for s in _list(data.get("status")) if isinstance(s, dict)]
            if told:
                self._set(_media_status(self.status, told[0]))
            elif self.status.media_session_id is not None:
                # Asked, and nothing is loaded: it ended while nobody heard.
                self._set(MediaStatus(player_state="IDLE"))
            if ours or (told and self.status.media_session_id not in (None, self._before)):
                self._pending = False
                self._began.set()
        elif kind == "ERROR":
            log.info("cast %s: the receiver's error %s", self.device.name, _int(data.get("detailedErrorCode")) or "without a number")
        elif kind in ("LOAD_FAILED", "LOAD_CANCELLED") or (ours and kind.startswith("INVALID_")):
            if not self._load or (number and not ours):
                return              # an earlier one's, or another sender's
            self._pending = False
            if kind == "LOAD_CANCELLED":
                # Another stream was handed over in its place - from here or
                # from another sender - and its own status says how it goes.
                log.info("cast %s: another stream took this one's place", self.device.name)
            else:
                code = data.get("detailedErrorCode") or data.get("reason") or kind
                self._tell("load_media_failed", data.get("itemId"), str(code)[:80])
                self._set(MediaStatus(player_state="IDLE", idle_reason="ERROR"))
            self._began.set()


# -- finding them -------------------------------------------------------------------------

#: The networks asked at once, at most.
MAX_INTERFACES = 16


def _own_addresses() -> list[str]:
    """This computer's own addresses at home, one per network card and VLAN;
    never a tunnel's (a VPN)."""
    out = [str(a.address.ip) for a in home_net.own_addresses()
           if a.address.version == 4 and not a.address.ip.is_loopback
           and home_net.trusted(a.address.network)]
    return list(dict.fromkeys(out))[:MAX_INTERFACES]


def _clean(text: str) -> str:
    return "".join(c for c in text if c.isprintable()).strip()[:80]


def from_instance(inst: mdns.Instance, tries: int | None = None) -> Device | None:
    """The device an mDNS answer describes: its name, model and id from the
    TXT record (fn, md, id), its port from the SRV - a group's is its own."""
    if not 0 < inst.port < 65536 or not home_net.is_home_client(inst.host):
        return None
    try:
        own: UUID | None = UUID(inst.txt.get("id", "").replace("-", ""))
    except ValueError:
        own = None
    can = inst.txt.get("ca", "")        # what it can do, in bits: the first is a picture
    out = Device(_clean(inst.txt.get("fn", "")) or _clean(inst.name) or inst.host,
                 inst.host, inst.port, own, _clean(inst.txt.get("md", "")), tries)
    if can.isascii() and can.isdigit() and len(can) < 10 and not int(can) & 1:
        out.cast_info = replace(out.cast_info, sound_only=True)
    return out


def discover(timeout: float = 4.0, addr: tuple[str, int] | None = None,
             addresses: Callable[[], list[str]] = _own_addresses) -> list[Device]:
    """The devices that answer on this computer's own networks, each once
    however many of them it is heard on. Connects to none of them."""
    out: dict[Any, Device] = {}
    for inst in mdns.browse(SERVICE, timeout, addr=addr or mdns.MDNS_ADDR, ifaces=addresses(), txt=True, listen=True):
        dev = from_instance(inst)
        if dev is not None:
            out.setdefault(dev.uuid or (dev.cast_info.host, dev.cast_info.port), dev)
    return list(out.values())
