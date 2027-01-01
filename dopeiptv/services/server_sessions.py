"""Watching through the home server: the API's sessions (docs/design/
server-api.md section 9; step 4 of its build order). No Qt.

``POST /api/v1/sessions`` ``{"source", "stream", "private"}`` puts a paired
device on a channel of the lineup it may see (a kids device its own):
a *kept* viewer of the restream's channel (core/restream.py), so devices
on one channel share its one connection - the desktop as well as the TVs.
``replaces`` names the device's own session it changes channel from: room
is worked out before anything changes - the new channel opened first where
there is room, else the old one's connection goes first and the old
channel is opened again should the new one be refused (the session it
names is then kept, unchanged - where there is room for it still: should
another device have joined the refused channel, or the server's own use
taken the connection, meanwhile, that session ends too, and the refusal
says so (``ended``: its id).

``GET sessions/<id>/stream.ts`` is plain ``video/mp2t`` over the API's TLS,
read with the device's ``Authorization`` header or with the session's own
``?key=`` - 128 bits from ``secrets``, kept only as its SHA-256, compared
in constant time, good for that session alone, its device still paired; it
is never logged, so it is not handed to the log's mask either (which would
grow with every session a device opens). Every read says where in the
session's own stream it begins (``X-Stream-Offset``: a byte position); a
device that lost its connection - another network, say - asks to go on
from the byte it has (``?from=``) and the read continues from that very
byte of the rewind buffer, mid packet too, so what it had and what comes
join with no gap and nothing twice (``X-Stream-Resumed: exact``) - or,
that byte no longer in the buffer, from live (``live``, the new position
in ``X-Stream-Offset``): the session keeps which buffer segment and byte
each part of its stream came from (``Session.marks``, ``_locate``;
core/restream's ``resume_at``). A new read of a session ends the one
before it once it has sent for ``OVERLAP_S`` (a player that reconnects
while its old connection still trickles), or at once for a read older
than the one before; both are one viewer and one connection. A session ends with
``DELETE``, when its stream has had no reader for ``SESSION_IDLE_S``, when
its channel ends, and when its device is revoked or its token replaced -
during its own ``POST`` too (looked at again once it is there). A device
holds at most the server's tuners in sessions, the server SESSIONS_MAX:
each slot taken under the lock before the channel is asked for.

``"cast": "<address>"`` with a channel's or a title's session hands it to a
TV, a Kodi, a Chromecast or an Apple TV on the home network: the same
session - a kept viewer of the channel, one connection whoever else
watches - read over plain http on the tuner's port at ``cast_url``
(``/cast/<token>.<ext>``, home_server.py), since no TV checks the API's
pinned certificate. Its token is 256 bits from ``secrets``, kept only as
its SHA-256 and compared in constant time; it opens that one session
alone, for the receiver's address and the asking device's own (its
converter reads it there) - never another address, nor once the session
has ended or its device was revoked. The receiver is an address of the
home network (``home_net.is_home_client``), never this computer's
loopback. Unread for ``CAST_IDLE_S`` (a TV paused) it ends; its device
ends it as it stops casting (``DELETE``), or changes the channel on the TV
with ``replaces``. A cast's address that ended is answered 404 for a while
(``ENDED_KEPT``) - a TV that tries again is no guess at a token.

``{"direct": true}`` (with an optional ``title``, plain text of at most
``TITLE_MAX``, kept for an ``admin`` device to read and never for a kids
device) is a hold without a stream: the device plays something of a served
source without the server (a film, catch-up, an external player) and says
so, so the count is right and other devices are told the connection is
taken. Never refused for the account - it plays anyway, its person asked
first - unless it asks ``"if_room": true``: then held only with room, the
count and the hold under the restream's one lock (``Restreamer.hold_direct``;
409 connection_limit with the holders otherwise, nothing held) -, one per
device and kind - and for the desktop app per source too
(a new one replaces the older, so it is no new hold for the caps; one ask
of a kind at a time, those asked meanwhile waiting for it and the same ask
taking its answer): the device's own player's, and with ``"external":
true`` - a device paired as the desktop app alone, the one that starts
other players - an external player's beside it (each counted as the
connection it is; two players on two accounts two holds); the desktop's
never more on one source than its account allows; held only on a source
served to the device (a kids device: one its lineup has a channel of; the
desktop app any of the server's, as `/api/v1/sources` lists them), and
a renewal once it is not ends it; a device's holds and sessions together
at most its tuners and ``HOLD_KINDS`` more, the server's all SESSIONS_MAX;
ended unless renewed (``GET sessions/<id>``) within ``DIRECT_IDLE_S``;
never let go by the server (core/restream.py's ``make_room``).

A private session (``"private": true``, the client's private viewing) is
private to its end: in memory on the server or not at all (``409
private_unavailable`` - no connection opened), and named nowhere - in the
conflict answer, the status, the events and the log it is "private": who,
never what.

The full account (``409 connection_limit``, section 9.2) says who holds the
connections, by scope (decision 4): a device without ``record`` hears of the
server's own connections only ``{"device": "the server"}`` - never a
recording's title, nor the word; a device without ``admin`` hears of each
connection a device holds ``{"taken": true}``; ``admin`` also hears which
channel (its source and stream, so it can offer to join), the sessions on
it (so it can stop one, asked first), and a direct hold's title. A private
one is ``{"device": "…", "private": true}`` to ``admin`` and ``{"taken":
true}`` to the rest. A channel nobody watches gives way at once and is no
holder. An unknown limit is one connection (home_server.limit). Where the
server's tuners in all are full rather than the source's account, the
holders are those of every source. A device without ``admin`` hears no
private viewer in a session's ``viewers`` and ``shared`` either. A box's
busy tuner is said without a word of recording to a device without
``record``; a server that is stopping answers ``503 unavailable``.
"""
from __future__ import annotations

import bisect
import hashlib
import hmac
import ipaddress
import re
import secrets
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from ..core import hdhr, home_gate, home_net, multicast, outside_text
from ..core import server_devices as sd
from ..core.log import log
from ..core.remote_api import lan_addresses
from ..core.restream import BOX, NO_DATA, STOPPING, VPN, Busy, PrivateUnavailable, write_media

#: Seconds a session's stream may go unread before the session ends.
SESSION_IDLE_S = 30.0
#: Seconds a cast session's stream may go unread (a TV paused) before it ends.
CAST_IDLE_S = 120.0
#: Cast addresses that ended, remembered (answered 404, not counted as a guess).
ENDED_KEPT = 256
#: ``cast``'s word for the asking device's own converter.
HERE = "here"
#: Seconds a direct hold lasts unless its device renews it.
DIRECT_IDLE_S = 120.0
#: Seconds a file session (a film, an episode) lasts after its last read
#: unless its device renews it - a paused player renews it.
FILE_IDLE_S = 120.0
#: Seconds a write of a file to its reader may wait (a paused player stops
#: reading for a while; its read then ends, and the session waits).
FILE_WRITE_S = 60.0
#: A file's bytes handed on at a time.
FILE_CHUNK = 256 * 1024
#: A read waiting this long or more for the provider - or for the read
#: before it - is said in the log (a seek that stalls, told apart).
SLOW_S = 3.0
#: A direct hold's title, at most.
TITLE_MAX = 120
#: How often the sessions are looked at.
TICK_S = 1.0
#: A read's stream looks again this often whether its token still opens it.
ALIVE_S = 5.0
#: Seconds a write to a reader may wait.
WRITE_S = 30.0
#: Seconds a newer read of a session sends before the one before it ends.
OVERLAP_S = 5.0
#: How long a device's unread session is left alone where its account has
#: more connections than one: the player that opened it is about to read it.
UNREAD_LEAST_S = 3.0
#: How many of a device's sessions and asks on an account of one connection
#: count as the one channel it plays there.
SAME_MOST = 8
#: The most a change of channel waits for the change before it, given up.
SUPERSEDE_S = 5.0
#: Where a session's stream came from in the buffer, kept for this many
#: segments at most (two seconds each: over two hours).
MARKS_MAX = 4096
#: The largest byte position a read may ask to go on from.
FROM_MAX = 1 << 53
_FROM = re.compile(r"[0-9]{1,16}")
#: Sessions on the server at most, whatever the tuners.
SESSIONS_MAX = 256
#: Direct holds a device may have beside its sessions: its player's and an
#: external player's.
HOLD_KINDS = 2
#: The kind of device that may hold for an external player: the desktop app
#: (core/server_link.pair), the one that starts other players.
EXTERNAL_KIND = "desktop"
_ID = re.compile(r"s_[0-9a-f]{20}")
_STREAM = re.compile(r"[0-9A-Za-z._:-]{1,64}")
_KEY = re.compile(r"[A-Za-z0-9_-]{22}")
#: A cast address's token (``secrets.token_urlsafe(32)``).
_CAST = re.compile(r"[A-Za-z0-9_-]{43}")
#: A cast's address ends in its container's extension (a TV goes by it).
_CAST_EXTS = frozenset({"ts", "mp4", "m4v", "mkv", "avi", "mov", "webm", "mpg", "mpeg"})
#: A film's, a series' or an episode's id (services/vod_serve._ID).
_TITLE = re.compile(r"[0-9A-Za-z_-]{1,40}")
#: What the server's own connections are called to a device.
THE_SERVER = "the server"


def _api_error(status: int, code: str, message: str, **more: Any) -> Exception:
    from .server_api import ApiError
    return ApiError(status, code, message, **more)


def plain(value: Any, most: int = TITLE_MAX) -> str:
    """Words from a device as kept: no control, format or separator
    characters, runs of space one, at most *most*; "" for no text."""
    return outside_text.clean(value, most)


def key_digest(key: str) -> bytes:
    return hashlib.sha256(key.encode("ascii", "replace")).digest()


@dataclass(eq=False)
class Session:
    id: str
    device_id: str
    device_name: str
    source: str
    stream: str = ""
    private: bool = False
    direct: bool = False
    title: str = ""
    external: bool = False      # a direct hold of an external player, beside the device's own
    key: bytes = field(default=b"", repr=False)
    viewer: Any = None
    join_attempt: tuple = field(default=(), repr=False)
    held: Any = None
    created: float = 0.0
    seen: float = 0.0
    reading: int = 0
    gen: int = 0
    ended: str = ""
    #: Where its stream's bytes came from (``tell``): [(position, segment's
    #: seq, byte in it)] in order, all in *mark_store*; *end* the position
    #: reached; which read sends now and since when (``OVERLAP_S``).
    marks: list[tuple[int, int, int]] = field(default_factory=list, repr=False)
    mark_store: Any = field(default=None, repr=False)
    end: int = 0
    flow_gen: int = 0
    flowing: float = 0.0
    #: When its device asked for it, on the clock that never turns back -
    #: until its first read has told how the start went (core/start_times.py).
    asked_at: float | None = None
    #: A file session's title (services/server_vod.Title): a film or an
    #: episode read from the provider, one read at a time (``file_gen``
    #: the newest read asked for, ``file_live`` the one that may stream -
    #: the one before streams on until the newer opens in its place -, the
    #: provider's answer it reads now ``file_resp``).
    file: Any = None
    file_gen: int = 0
    file_live: int = 0
    file_starting: bool = False
    file_resp: Any = field(default=None, repr=False)
    #: The request to the provider on its way now (dvr_ingest.Opening).
    file_ask: Any = field(default=None, repr=False)
    #: Held while a read opens the provider's answer: the next waits for
    #: it - and closes it - before it opens its own.
    file_opening: threading.Lock = field(default_factory=threading.Lock, repr=False)
    #: A cast's (``"cast"``): its token's SHA-256, the receiver's address
    #: and every address that may read it.
    cast_key: bytes = field(default=b"", repr=False)
    cast_receiver: str = ""
    cast_to: frozenset = frozenset()
    #: A multicast group's channel (core/multicast.py): read on the home
    #: network alone - never by a device away (``serve``).
    home_only: bool = False


@dataclass(eq=False)
class _HoldAsked:
    """A direct hold of one device, kind and source on its way: one at a
    time - those asked meanwhile wait for it, and the same ask (source,
    privacy and title alike) takes its answer. Any device but the desktop
    has one kind for every source, so its source is compared too."""
    private: bool
    title: str
    source: str = ""
    answer: tuple[int, dict[str, Any]] | None = None


@dataclass(frozen=True)
class Asked:
    """``POST /api/v1/sessions``' body, read as from outside."""
    source: str
    stream: str = ""
    private: bool = False
    direct: bool = False
    title: str = ""
    replaces: str = ""
    external: bool = False
    if_room: bool = False
    film: str = ""
    series: str = ""
    episode: str = ""
    cast: str = ""


@dataclass
class _Zap:
    """A channel a device asks for, until it is answered: a newer channel
    asked for in its place takes its place (``Sessions._supersede``)."""
    asked: Asked
    viewer: Any = None
    superseded: bool = False
    session: Any = None
    done: threading.Event = field(default_factory=threading.Event)


def read_ask(body: Any) -> Asked:
    """*body* as a session asked for; an ApiError 422 naming the field
    that does not read."""
    if not isinstance(body, dict):
        raise _api_error(400, "bad_request", "the body is a JSON object")
    source = body.get("source")
    if not isinstance(source, str) or not _STREAM.fullmatch(source):
        raise _api_error(422, "invalid", "source is a served source's id", field="source")
    private, direct = body.get("private", False), body.get("direct", False)
    if not isinstance(private, bool):
        raise _api_error(422, "invalid", "private is true or false", field="private")
    if not isinstance(direct, bool):
        raise _api_error(422, "invalid", "direct is true or false", field="direct")
    replaces = body.get("replaces")
    if replaces is not None and (not isinstance(replaces, str) or not _ID.fullmatch(replaces)):
        raise _api_error(422, "invalid", "replaces is one of this device's sessions",
                         field="replaces")
    title = body.get("title")
    if title is not None and not isinstance(title, str):
        raise _api_error(422, "invalid", "title is text", field="title")
    external = body.get("external", False)
    if not isinstance(external, bool):
        raise _api_error(422, "invalid", "external is true or false", field="external")
    if_room = body.get("if_room", False)
    if not isinstance(if_room, bool):
        raise _api_error(422, "invalid", "if_room is true or false", field="if_room")
    cast = receiver_of(body["cast"]) if "cast" in body else ""
    if direct:
        if cast:
            raise _api_error(422, "invalid", "a direct hold is cast by nobody", field="cast")
        if replaces is not None:
            raise _api_error(422, "invalid", "a direct hold replaces the device's own by itself",
                             field="replaces")
        return Asked(source, private=private, direct=True, title=plain(title),
                     external=external, if_room=if_room)
    if external:
        raise _api_error(422, "invalid", "external goes with a direct hold alone",
                         field="external")
    if if_room:
        # A session on a channel is held only with room already (409).
        raise _api_error(422, "invalid", "if_room goes with a direct hold alone",
                         field="if_room")
    if title is not None:
        raise _api_error(422, "invalid", "a title goes with a direct hold alone", field="title")
    titles = [k for k in ("film", "series", "episode") if k in body]
    if titles:
        if "stream" in body:
            raise _api_error(422, "invalid", "a session plays a channel or a title, not both",
                             field="stream")
        got = {}
        for k in titles:
            v = body.get(k)
            if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 10 ** 12:
                v = str(v)
            if not isinstance(v, str) or not _TITLE.fullmatch(v):
                raise _api_error(422, "invalid", f"{k} is a {k}'s id", field=k)
            got[k] = v
        if "film" in got and len(got) != 1:
            raise _api_error(422, "invalid", "a film alone, or a series with its episode",
                             field="series" if "series" in got else "episode")
        if "film" not in got and set(got) != {"series", "episode"}:
            missing = "episode" if "series" in got else "series"
            raise _api_error(422, "invalid", "an episode is named with its series",
                             field=missing)
        return Asked(source, "", private, False, "", replaces or "", film=got.get("film", ""),
                     series=got.get("series", ""), episode=got.get("episode", ""), cast=cast)
    stream = body.get("stream")
    if isinstance(stream, int) and not isinstance(stream, bool) and 0 <= stream < 10 ** 12:
        stream = str(stream)
    if not isinstance(stream, str) or not _STREAM.fullmatch(stream):
        raise _api_error(422, "invalid", "stream is a channel's id", field="stream")
    return Asked(source, stream, private, False, "", replaces or "", cast=cast)


def receiver_of(value: Any) -> str:
    """``cast``: the receiver's address, read as from outside - an address
    of the home network written as one (no name, no zone), never loopback,
    a multicast group or none at all - or ``"here"``: the asking device's
    own converter reads it (a Chromecast's, an Apple TV's); 422 for
    anything else."""
    bad = _api_error(422, "invalid", "cast is a receiver's address on the home network",
                     field="cast")
    if value == HERE:
        return HERE
    if not isinstance(value, str) or not 2 <= len(value) <= 45 or "%" in value:
        raise bad
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        raise bad from None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback or ip.is_unspecified or ip.is_multicast \
            or not home_net.is_home_client(str(ip)):
        raise bad
    return str(ip)


def cast_address(home: Any, receiver: str, token: str, ext: str) -> str:
    """Where *receiver* reads a cast's stream: this computer's address on
    the way to it, the tuner's port, the token in the path."""
    ip = ipaddress.ip_address(receiver)
    if ip.version == 4:
        host = hdhr.address_towards(receiver)
    else:
        host = f"[{_towards6(receiver)}]"
    return f"http://{host}:{int(home.port)}/cast/{token}.{ext}"


def _towards6(ip: str) -> str:
    """This computer's IPv6 address on the way to *ip* (nothing is sent)."""
    sock = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
    try:
        sock.connect((ip, 9))
        return str(sock.getsockname()[0]).split("%", 1)[0]
    except OSError:
        return "::1"
    finally:
        sock.close()


class Sessions:
    """The sessions of an ApiServer *api* (its ``home`` the HomeServer)."""

    def __init__(self, api: Any, clock: Any = time.monotonic) -> None:
        self.api = api
        self._clock = clock
        self._lock = threading.Lock()
        self._by_id: dict[str, Session] = {}
        #: Slots taken by a POST still asking for its channel, per device.
        self._asking: dict[str, int] = {}
        self._joining: set[tuple[str, str]] = set()
        self._opening_live: dict[tuple[str, Asked], threading.Event] = {}
        #: The channels each device asks for now (``_supersede``).
        self._zaps: dict[str, list[_Zap]] = {}
        #: Of those, the direct hold asked of each device, kind and source -
        #: one at a time (``_hold_done`` tells those waiting it is through).
        self._asking_hold: dict[tuple[str, bool, str], _HoldAsked] = {}
        self._hold_done = threading.Condition(self._lock)
        #: The cast addresses that ended (their tokens' digests), newest last.
        self._casts_ended: dict[bytes, None] = {}
        self.host_changed = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -- on and off --------------------------------------------------------------------------
    def _started(self) -> None:
        with self._lock:
            if not self._stop.is_set() and (self._thread is None or not self._thread.is_alive()):
                self._thread = threading.Thread(target=self._tick, name="server-sessions",
                                                daemon=True)
                self._thread.start()

    def close(self) -> None:
        with self._lock:
            self._stop.set()
            sessions = list(self._by_id.values())
        for s in sessions:
            self.end(s, "the server stopped", at_once=True)

    def _publish(self, s: Session, dev: sd.Device, asked: Asked) -> None:
        """Register before the last host check so a later change sees us."""
        with self._lock:
            stopped = self._stop.is_set()
            if not stopped:
                self._by_id[s.id] = s
        try:
            if stopped:
                raise _api_error(503, "unavailable", "the server is stopping")
            try:
                self._check_host(dev, asked)
            except TimeoutError:
                # The window was busy for a moment. It was asked before the
                # channel was opened, and is asked again off this request
                # (``_check_viewers``): the channel that plays is not thrown
                # away for it.
                self.host_changed.set()
            if s.ended or self._stop.is_set():
                raise _api_error(503, "unavailable", "the session ended while opening")
        except Exception:
            self.end(s, "its opening was cancelled", at_once=True)
            raise

    def _tick(self) -> None:
        while not self._stop.wait(TICK_S):
            try:
                self.look()
            except Exception as e:  # noqa: BLE001 - never the thread
                log.debug("server sessions: %s", e)

    # -- what there is -----------------------------------------------------------------------
    def all(self) -> list[Session]:
        with self._lock:
            return list(self._by_id.values())

    def of_device(self, did: str) -> list[Session]:
        return [s for s in self.all() if s.device_id == did]

    def _restream(self) -> Any:
        return self.api.home.restream

    def look(self) -> None:
        """Each session looked at: a stream unread for SESSION_IDLE_S, a
        direct hold not renewed within DIRECT_IDLE_S, a channel that ended
        - the session ends. Whether a viewer is gone is read under the
        restream's lock (a channel change moves it)."""
        now = self._clock()
        r = self._restream()
        changed = self.host_changed.is_set()
        if changed:
            self.host_changed.clear()
        sessions = self.all()
        if changed and sessions:
            self._check_viewers(sessions)
        for s in sessions:
            if s.ended:
                continue
            if s.direct:
                if now - s.seen > DIRECT_IDLE_S:
                    self.end(s, "not renewed")
            elif s.file is not None:
                if s.held is not None and s.held.gone:
                    self.end(s, s.held.why or "its connection was let go")
                elif s.reading <= 0 and now - s.seen > FILE_IDLE_S:
                    self.end(s, "neither read nor renewed")
            elif s.viewer is not None and r.viewer_gone(s.viewer):
                self.end(s, s.viewer.why or "its channel ended")
            elif s.reading <= 0 and now - s.seen > (CAST_IDLE_S if s.cast_key
                                                    else SESSION_IDLE_S):
                self.end(s, "nobody read its stream")

    def end(self, s: Session, why: str, at_once: bool = False) -> None:
        with self._lock:
            if s.ended:
                return
            s.ended = why
            starting = s.file_starting
            self._by_id.pop(s.id, None)
            if s.cast_key:
                self._casts_ended[s.cast_key] = None
                while len(self._casts_ended) > ENDED_KEPT:
                    del self._casts_ended[next(iter(self._casts_ended))]
        r = self._restream()
        if s.file is not None:
            self._close_read(s)
        # A provider still sending its headers has no answer to close yet.
        # Its opener releases the slot as soon as it has closed the answer.
        if s.held is not None and not starting:
            r.let_go_of(s.held)
        if s.viewer is not None:
            if not s.viewer.why:
                s.viewer.why = why
            r.leave(s.viewer, at_once=at_once)
        log.info("server: a session of %s ended (%s)", s.device_name, why)

    def end_device(self, did: str, why: str) -> None:
        """Every session of device *did* ends: revoked, its token replaced."""
        for s in self.of_device(did):
            self.end(s, why)

    def find(self, dev: sd.Device, sid: str) -> Session:
        """Session *sid* as *dev* may reach it: its own, or any for
        ``admin``; 404 for none - another device's is none to it."""
        with self._lock:
            s = self._by_id.get(sid) if _ID.fullmatch(sid or "") else None
        if s is None or (s.device_id != dev.id and not dev.may("admin")):
            raise _api_error(404, "not_found", "no such session")
        return s

    # -- a session ---------------------------------------------------------------------------
    def _check_viewers(self, sessions: list[Session]) -> None:
        """The window started after a viewer. Recheck on the maintenance
        thread, never from the GUI or while holding the session lock."""
        from .server_host import read_window
        state = None
        for s in sessions:
            if s.ended or s.direct or getattr(s.viewer, "follow", "") == "host":
                continue  # joined players change with their host
            dev = self.api.store.get(s.device_id)
            if dev is None or dev.may(sd.CONTROL):
                continue
            if state is None:
                try:
                    state = read_window(self.api.home)
                except TimeoutError:
                    self.host_changed.set()
                    return
            if self._competes(Asked(s.source, s.stream, s.private), state["playing"]):
                self.end(s, "the server player took this account", at_once=True)

    def _check_host(self, dev: sd.Device, asked: Asked) -> None:
        """A viewer may share the window, never start a competing stream
        on its account. No title, IDs or private state in the refusal."""
        if dev.may(sd.CONTROL) and not dev.local:
            return
        from .server_host import read_window
        if self._competes(asked, read_window(self.api.home)["playing"]):
            raise _api_error(409, "host_playing", "join the server player on this account")

    def _competes(self, asked: Asked, playing: Any) -> bool:
        from ..core.connections import account_of
        home = self.api.home
        if not playing or not playing.get("source"):
            return False
        source = playing["source"]
        if source != asked.source:
            account = account_of(home.source(source))
            if not account or account != account_of(home.source(asked.source)):
                return False
        return not (playing["kind"] == "live" and not playing["private"] and playing["shared"]
                    and not asked.private and asked.source == source and asked.stream == playing["stream"])

    def open(self, dev: sd.Device, body: Any, who: str, host: str,
             alive: Any = None, join: bool = False, away: bool = False) -> tuple[int, dict[str, Any]]:
        """A session asked for by *dev*. *alive*: whether its token still
        opens it - looked at again once the session is there, so a device
        revoked (or its token replaced) during its own POST keeps none.
        *away*: asked by a device away (core/home_gate.from_away) - no
        multicast channel for it."""
        asked = read_ask(body)
        if asked.cast and not home_net.is_home_client(who):
            # Read by the receiver or by the asking device's own converter:
            # both on the home network.
            raise _api_error(403, "outside", "a cast is started on the home network")
        follow = ""
        if join:
            follow = body.get("follow")
            if (not asked.stream or not isinstance(follow, str)
                    or not re.fullmatch(r"host|live|[0-9a-f]{24}", follow)):
                raise _api_error(422, "invalid", "a live broadcast is needed", field="follow")
            if dev.kids:
                raise _api_error(403, "kids", "a child's device cannot follow a broadcast")
            if follow == "host":
                from .server_host import read_window
                p = read_window(self.api.home)["playing"]
                if (not p or p["private"] or not p["shared"] or p["kind"] != "live"
                        or (p["source"], p["stream"]) != (asked.source, asked.stream)):
                    raise _api_error(409, "conflict", "the window is not sharing that channel")
        home = self.api.home
        if home.source(asked.source) is None or not any(
                str(p.get("id")) == asked.source for p in home.served()):
            raise _api_error(404, "not_found", "no such source")
        if asked.direct:
            self._check_host(dev, asked)
            return self._kept_alive(self._direct(dev, asked, who), alive)
        playing_file = bool(asked.film or asked.series)
        ch: Any = None
        title: Any = None
        if playing_file:
            from . import server_vod
            title = server_vod.playable(self.api, dev, asked.source, asked.film, asked.series,
                                        asked.episode)
        else:
            from .server_api import device_channel
            ch = device_channel(home, self.api.store, dev, asked.source, asked.stream)
            if ch is None:
                raise _api_error(404, "not_found", "no such channel")
            if away and multicast.group_of(home.stream_url(ch)) is not None:
                raise _api_error(403, "outside", "a multicast channel is watched on the home network")
        attempt = body.get("attempt") if join else None
        if attempt is None:
            return self._admit(dev, asked, ch, title, who, host, alive, follow)
        if not isinstance(attempt, str) or not re.fullmatch(r"[a-f0-9]{32}", attempt):
            raise _api_error(422, "invalid", "invalid join attempt", field="attempt")
        # A reply can be lost after the old session has been retired. Check
        # the same device's exact attempt before looking up that old ID.
        key = (dev.id, attempt)
        match = (attempt, asked, follow)
        with self._lock:
            if key in self._joining:
                raise _api_error(409, "conflict", "this join is still in progress")
            previous = next((s for s in self._by_id.values() if s.device_id == dev.id
                             and s.join_attempt and s.join_attempt[0] == attempt), None)
            self._joining.add(key)
        try:
            if previous is None:
                return self._admit(dev, asked, ch, title, who, host, alive, follow, match)
            if (previous.join_attempt != match or previous.ended
                    or self._restream().viewer_gone(previous.viewer)):
                raise _api_error(409, "conflict", "the broadcast has changed")
            out = self._view(previous, dev, key=None)
            if asked.replaces:
                out["replaced"] = asked.replaces
            return self._kept_alive((200, out), alive)
        finally:
            with self._lock:
                self._joining.discard(key)

    def _previous_host(self, dev: sd.Device, asked: Asked) -> Session | None:
        """A single-tuner client can ask for the window's next channel before
        closing its previous stream. Check both ends of that handover."""
        from .server_host import read_window
        previous = next((s for s in self.of_device(dev.id)
                         if s.viewer is not None and not s.private and s.source == asked.source
                         and not s.viewer.channel.private and self._with_player(s.viewer)), None)
        if previous is None:
            return None
        p = read_window(self.api.home)["playing"]
        if (p and p["shared"] and not p["private"] and p["kind"] == "live"
                and (p["source"], p["stream"]) == (asked.source, asked.stream)
                and not self._restream().viewer_gone(previous.viewer)
                and not previous.viewer.channel.private):
            return previous
        return None

    @staticmethod
    def _with_player(viewer: Any) -> bool:
        # Either end can start the broadcast. The window can adopt a
        # device's buffer after the restream created the channel.
        ch = viewer.channel
        return bool(ch.joined_app or ch.pool.active is ch.session)

    def _unread_own(self, dev: sd.Device, sources: Any = None,
                    but: Session | None = None) -> Session | None:
        """*dev*'s own channel session nobody reads now - the one read least
        lately - that a new session of it may take the place of when it
        holds as many as it may: an app swiped away or crashed cannot say
        goodbye, and would wait SESSION_IDLE_S out. Never a cast (a TV
        paused), a direct hold, a film's or an episode's (a player reads a
        file in parts, so no read now says nothing), nor one that shares
        the hosting window's read of its channel (9.4's handover). With
        *sources*, one of theirs alone; never *but*."""
        r = self._restream()
        with self._lock:
            mine = [s for s in self._by_id.values()
                    if s.device_id == dev.id and not s.ended and not s.direct
                    and s.file is None and s.viewer is not None and not s.cast_key
                    and s.reading <= 0 and s is not but
                    and (sources is None or s.source in sources)]
        mine = [s for s in mine if getattr(s.viewer, "follow", "") != "host"
                and not self._with_player(s.viewer) and not r.viewer_gone(s.viewer)]
        return min(mine, key=lambda s: s.seen, default=None)

    def _single(self, asked: Asked) -> set[str]:
        """The sources on the account of *asked*'s channel when that account
        has one connection and the server more tuners than that (other
        sources): there one device plays one channel. Else none - on one
        tuner in all ``too_many_sessions`` keeps the same rule."""
        home = self.api.home
        if asked.cast or max(1, int(home.total())) == 1 or int(home.limit(asked.source)) != 1:
            return set()
        return set(home.account_sources(asked.source))

    def _clear_way(self, dev: sd.Device, asked: Asked, taken: Session | None) -> Session | None:
        """The session *asked* takes the place of besides the one it names:
        *taken*, else - on an account of one connection - the device's own
        that nobody reads. Any more of those (a channel tapped twice, an
        answer lost) are ended: each kept the one connection."""
        account = self._single(asked)
        if not account:
            return taken
        with self._lock:
            named = self._by_id.get(asked.replaces or "")
        if named is not None and (named.ended or named.device_id != dev.id):
            named = None
        keep = named or taken or self._unread_own(dev, account)
        while keep is not None:
            more = self._unread_own(dev, account, keep)
            if more is None:
                break
            self.end(more, "its device changed channel", at_once=True)
        return keep if named is None and (taken is not None or not asked.replaces) else None

    def _in_its_own_way(self, dev: sd.Device, asked: Asked, b: Busy) -> Session | None:
        """*dev*'s own session that keeps the account full for the channel
        it asks for now, though nobody reads it: the answer that named it
        was lost (a phone going from 5G to Wi-Fi), or its app is gone.
        Where the account has more connections than one, a session only just
        opened is left alone - another picture of that device's, about to
        be read."""
        if not b.account:
            return None
        home = self.api.home
        gone = self._unread_own(dev, None if b.whole else home.account_sources(asked.source))
        if (gone is not None and int(home.limit(asked.source)) != 1
                and self._clock() - gone.seen < UNREAD_LEAST_S):
            return None
        return gone

    def _admit(self, dev: sd.Device, asked: Asked, ch: Any, title: Any, who: str, host: str,
               alive: Any, follow: str, attempt: tuple = (),
               unread: Session | None = None) -> tuple[int, dict[str, Any]]:
        """*unread*: the device's own session nobody reads, which this one
        takes the place of as ``replaces`` would (``_unread_own``) - always
        a new session, with its own key: the device that left it knows
        neither its id nor its key."""
        playing_file = bool(asked.film or asked.series)
        zap = None
        if not playing_file and not follow and not attempt and unread is None:
            zap, unread = self._supersede(dev, asked)
        try:
            if zap is not None:
                unread = self._clear_way(dev, asked, unread)
            return self._admitted(dev, asked, ch, title, who, host, alive, follow, attempt,
                                  unread, zap)
        finally:
            if zap is not None:
                with self._lock:
                    mine = self._zaps[dev.id]
                    mine.remove(zap)
                    if not mine:
                        del self._zaps[dev.id]
                zap.done.set()

    def _supersede(self, dev: sd.Device, asked: Asked) -> tuple[_Zap, Session | None]:
        """A device changes channel again before the server has answered its
        change before: that one, asked for in the same place, is given up -
        its connection closed now - and waited for, so the newest channel
        asked for is the one that opens, on the one connection. (this ask;
        the session the one before opened after all, to take the place of.)"""
        most = max(1, int(self.api.home.total()))
        # One connection for the source's account: a device can play one
        # channel of it, so its newest change wins whatever it replaces.
        account = self._single(asked)
        zap = _Zap(asked)

        def earlier() -> list[_Zap]:
            # The same channel asked for twice is one change, not two; with
            # none to replace, only where there is no room beside it.
            return [z for z in self._zaps.get(dev.id, ())
                    if (z.asked.source, z.asked.stream) != (asked.source, asked.stream)
                    and bool(z.asked.cast) == bool(asked.cast)
                    and ((z.asked.replaces == asked.replaces and (asked.replaces or most == 1))
                         or z.asked.source in account)]
        with self._lock:
            some = bool(earlier())
        if some:
            # One the server's own player leaves no room for gives up nothing.
            self._check_host(dev, asked)
        with self._lock:
            before = earlier()
            mine = self._zaps.setdefault(dev.id, [])
            for z in before:
                z.superseded = True
            mine.append(zap)
        r = self._restream()
        for z in before:
            if z.viewer is not None:
                r.leave(z.viewer, at_once=True)
        until = time.monotonic() + SUPERSEDE_S
        for z in before:
            z.done.wait(max(0.0, until - time.monotonic()))
        opened = [z.session for z in before if z.session is not None and not z.session.ended]
        if before:
            log.info("server: %s changed channel again - the change before given up", dev.name)
        return zap, opened[-1] if opened else None

    def _admitted(self, dev: sd.Device, asked: Asked, ch: Any, title: Any, who: str, host: str,
                  alive: Any, follow: str, attempt: tuple, unread: Session | None,
                  zap: _Zap | None) -> tuple[int, dict[str, Any]]:
        playing_file = bool(asked.film or asked.series)
        old: Session | None = unread
        if asked.replaces and unread is None:
            old = self.find(dev, asked.replaces)
            # A session of the same kind alone: a channel's, or a file's.
            if old.device_id != dev.id or old.direct or (old.file is not None) != playing_file:
                raise _api_error(404, "not_found", "no such session", field="replaces")
        if old is not None and not follow and unread is None and old.private == asked.private \
                and old.cast_receiver == asked.cast and (
                old.file == title if playing_file
                else old.stream == asked.stream and old.source == asked.source):
            self._check_host(dev, asked)
            # Its connection may have gone for a change given up since.
            if old.viewer is None or self._restream().take_back(old.viewer):
                return 200, self._view(old, dev, key=None)
            self.end(old, "its channel could not be opened again", at_once=True)
            old = None
        most = max(1, int(self.api.home.total()))
        if old is None and not playing_file:
            # A zap can retire this viewer before the periodic sweep sees it.
            for s in self.of_device(dev.id):
                if s.viewer is not None and self._restream().viewer_gone(s.viewer):
                    self.end(s, s.viewer.why or "its channel ended")
        recover = (most == 1 and old is None and not playing_file and not follow
                   and not asked.private and not dev.kids)
        key = (dev.id, asked)
        account = self._single(asked) if zap is not None else set()
        with self._lock:
            mine = [s for s in self._by_id.values()
                    if s.device_id == dev.id and not s.direct and s is not old]
            asking = self._asking.get(dev.id, 0)
            # One channel tapped several times on an account of one
            # connection is no tuner more: this change is its only one.
            twice = [s for s in mine if s.source in account and not s.cast_key]
            tapped = sum(z is not zap and z.asked.source in account
                         for z in self._zaps.get(dev.id, ()))
            if len(twice) + tapped < SAME_MOST:
                mine = [s for s in mine if s not in twice]
                asking = max(0, asking - tapped)
            # A cast of the channel one of its sessions watches is on that
            # session's connection: no tuner more (the device hands it over).
            sharing = bool(asked.cast) and not playing_file and any(
                s.file is None and (s.source, s.stream) == (asked.source, asked.stream)
                for s in mine)
            full = ((not sharing and len(mine) + asking >= most)
                    or len(self._by_id) + sum(self._asking.values()) >= SESSIONS_MAX)
            opening = self._opening_live.get(key) if recover else None
            if not full:
                self._asking[dev.id] = self._asking.get(dev.id, 0) + 1
                if recover:
                    self._opening_live[key] = threading.Event()
        if full:
            if recover:
                # The same public request can arrive twice before the first
                # bytes. Wait outside the lock. Never start a second open.
                if opening is not None and not opening.wait(5.0):
                    raise _api_error(503, "unavailable", "the channel is still opening",
                                     headers={"Retry-After": "1"})
                previous = self._previous_host(dev, asked)
                if previous is not None and not previous.ended:
                    if previous.stream == asked.stream:
                        with self._lock:
                            previous.seen = self._clock()
                        out = self._view(previous, dev, key=None)
                        if "host" in out:
                            out["host"] = True  # verified public player above, either opener
                        return self._kept_alive((200, out), alive)
                    # The Apple client releases its own previous session and
                    # retries on connection_limit. Never evict a live reader.
                    raise _api_error(409, "connection_limit", "the previous session is still in use",
                                     holders=[{"device": THE_SERVER, "source": ch.source,
                                               "stream": ch.stream, "channel": ch.name}])
            if old is None and not playing_file and not follow and not attempt:
                gone = self._unread_own(dev)
                if gone is not None:
                    log.info("server: a session of %s nobody read gives way to its new one",
                             dev.name)
                    return self._admitted(dev, asked, ch, title, who, host, alive, follow,
                                          attempt, gone, zap)
            raise _api_error(409, "too_many_sessions",
                             "this device holds as many sessions as the server has tuners")
        try:
            # Preserve the phone's retry protocol above. Admission is
            # checked outside the session lock, before any provider open.
            self._check_host(dev, asked)
            if playing_file:
                return self._kept_alive(self._open_file(dev, title, asked, old, who, host), alive)
            return self._kept_alive(self._open_channel(dev, ch, asked, old, who, host, follow, attempt,
                                                       zap), alive)
        finally:
            with self._lock:
                if recover:
                    self._opening_live.pop(key).set()
                n = self._asking.get(dev.id, 0) - 1
                if n > 0:
                    self._asking[dev.id] = n
                else:
                    self._asking.pop(dev.id, None)

    def _kept_alive(self, got: tuple[int, dict[str, Any]], alive: Any
                    ) -> tuple[int, dict[str, Any]]:
        """*got*'s session ended again when its device no longer holds its
        token (revoked, or the token replaced, while it was asked for)."""
        if alive is None:
            return got
        try:
            ok = bool(alive())
        except Exception:  # noqa: BLE001 - not known: not kept
            ok = False
        if ok:
            return got
        with self._lock:
            s = self._by_id.get(str(got[1].get("session") or ""))
        if s is not None:
            self.end(s, "its device was revoked", at_once=True)
        raise _api_error(401, "unauthorized", "this token opens nothing")

    def _open_channel(self, dev: sd.Device, ch: Any, asked: Asked, old: Session | None,
                      who: str, host: str, follow: str = "", attempt: tuple = (),
                      zap: _Zap | None = None) -> tuple[int, dict[str, Any]]:
        home = self.api.home
        asked_at = time.monotonic()
        url = home.stream_url(ch)
        if not url:
            raise _api_error(502, "no_address", "the source gave no address for this channel")
        group = multicast.group_of(url) is not None
        r = self._restream()
        try:
            v = r.watch(ch.source, ch.stream, url, who, ch.name, private=asked.private,
                        kept=True, device=dev.name, device_id=dev.id,
                        replacing=old.viewer if old is not None else None, follow=follow)
            v.kind = dev.kind
        except PrivateUnavailable as e:
            err = _api_error(409, "private_unavailable",
                             "the server has no memory out of a disk's reach for a private "
                             "stream")
            self._old_ended(r, old, err)
            raise err from e
        except Busy as b:
            gone = self._in_its_own_way(dev, asked, b) if old is None and not (
                follow or attempt) else None
            if gone is not None:
                log.info("server: a session of %s nobody read gives way to its new one", dev.name)
                return self._open_channel(dev, ch, asked, gone, who, host, zap=zap)
            err = self._refusal(dev, ch.source, b)
            self._old_ended(r, old, err)
            raise err from b
        if zap is not None:
            with self._lock:
                zap.viewer = v
        plays = not (zap is not None and zap.superseded) and r.first_data(v)
        if zap is not None and zap.superseded:
            # The channel before stays as it is: the newer change takes its
            # place, or gives it back.
            r.leave(v, at_once=True)
            raise _api_error(409, "superseded", "a newer change of channel took its place")
        if not plays:
            # Refused (a page, a message) or silent: the device is told so
            # and the session it would leave plays on - opened again where
            # its connection had to go first.
            why = v.why or "no picture from the provider"
            r.leave(v, at_once=True)
            more: dict[str, Any] = {}
            if old is not None and old.viewer is not None:
                if r.take_back(old.viewer):
                    with self._lock:
                        old.seen = self._clock()    # its read waited meanwhile
                else:
                    self.end(old, "its channel could not be opened again", at_once=True)
                    more["ended"] = old.id
                    why += "; the channel it was to replace could not be opened again"
            raise _api_error(503, "no_data", why, headers={"Retry-After": "10"}, **more)
        # Never logged, so never handed to the log's mask (which would grow
        # with every session a device opens).
        key = secrets.token_urlsafe(16)
        now = self._clock()
        s = Session("s_" + secrets.token_hex(10), dev.id, dev.name, ch.source, ch.stream,
                    asked.private, key=key_digest(key), viewer=v, created=now, seen=now,
                    join_attempt=attempt, home_only=group, asked_at=asked_at)
        cast = self._cast_on(s, asked, who, "ts")
        try:
            self._publish(s, dev, asked)
        except Exception as err:
            if old is not None and old.viewer is not None and old.viewer.channel.closed:
                # The host now needs the account. Do not reopen a displaced
                # channel or leave its followers waiting for it.
                self.end(old, "its channel was released", at_once=True)
                self._old_ended(r, old, err)
            raise
        if old is not None:
            self.end(old, "its device changed channel", at_once=True)
        if zap is not None:
            zap.session = s
        self._started()
        log.info("server: %s watches %s through a session", dev.name,
                 "<private>" if asked.private or v.channel.private else "a channel")
        out = self._view(s, dev, key=key)
        out["stream_url"] = f"https://{host}/api/v1/sessions/{s.id}/stream.ts" if host else \
            f"/api/v1/sessions/{s.id}/stream.ts"
        if cast:
            out["cast_url"] = cast
            log.info("server: %s casts it to a receiver on the home network", dev.name)
        if old is not None:
            out["replaced"] = old.id
        return 201, out

    def _cast_on(self, s: Session, asked: Asked, who: str, ext: str) -> str:
        """(before *s* is listed) A cast session's address for its receiver
        - its token's digest and who may read it kept on *s* - or "" for a
        session nobody casts. The receiver reads it, and the asking device
        too (a converter on it reads it for a Chromecast): from this
        computer, by the address the stream is on."""
        if not asked.cast:
            return ""
        token = secrets.token_urlsafe(32)
        towards = who if asked.cast == HERE and not home_gate.this_computer(who) else asked.cast
        if towards == HERE:
            towards = (lan_addresses() or ["127.0.0.1"])[0]
        url = cast_address(self.api.home, towards, token, ext)
        readers = {asked.cast} - {HERE}
        if home_gate.this_computer(who):
            host = urlsplit(url).hostname or ""
            if host:
                readers.add(host)
        elif home_net.is_home_client(who):
            readers.add(who)
        s.cast_key, s.cast_receiver, s.cast_to = key_digest(token), asked.cast, frozenset(readers)
        return url

    def _old_ended(self, r: Any, old: Session | None, err: Exception) -> None:
        """A refused change whose old channel's connection went first and
        could not be opened again: *old* ended, and *err* says so."""
        if old is None or old.viewer is None or not r.viewer_gone(old.viewer):
            return
        self.end(old, "its channel could not be opened again", at_once=True)
        extra = getattr(err, "more", None)
        if isinstance(extra, dict):
            extra["ended"] = old.id

    def _open_file(self, dev: sd.Device, title: Any, asked: Asked, old: Session | None,
                   who: str, host: str) -> tuple[int, dict[str, Any]]:
        """A file session: one connection to the account held for *title*
        (core/restream.Restreamer.hold - counted as a channel one device
        watches, let go should the server's own viewing need it), read
        from the provider only as the device asks for its bytes. *old*:
        the device's own file session it takes the place of (the next
        episode) - its connection is the new one's, not one more."""
        if old is not None and not old.file_opening.acquire(timeout=5.0):
            raise _api_error(503, "unavailable", "the previous title is still opening",
                             headers={"Retry-After": "1"})
        try:
            return self._reserve_file(dev, title, asked, old, who, host)
        finally:
            if old is not None:
                old.file_opening.release()

    def _reserve_file(self, dev: sd.Device, title: Any, asked: Asked, old: Session | None,
                      who: str, host: str) -> tuple[int, dict[str, Any]]:
        r = self._restream()
        s = Session("s_" + secrets.token_hex(10), dev.id, dev.name, title.source,
                    private=asked.private, file=title)
        try:
            held = r.hold(title.source, title.name, who, lambda: self._close_read(s),
                          device=dev.name, device_id=dev.id, private=asked.private,
                          replacing=old.held if old is not None else None)
            held.kind = dev.kind
        except Busy as b:
            raise self._refusal(dev, title.source, b) from b
        key = secrets.token_urlsafe(16)
        now = self._clock()
        s.key, s.held, s.created, s.seen = key_digest(key), held, now, now
        cast = self._cast_on(s, asked, who, title.ext if title.ext in _CAST_EXTS else "mp4")
        # A concurrent listing can name this session before its POST
        # returns. Do not serve its first read until the old one has closed.
        with s.file_opening:
            self._publish(s, dev, asked)
            if old is not None:
                self.end(old, "its device played the next title", at_once=True)
        self._started()
        log.info("server: %s plays %s through a session", dev.name,
                 "<private>" if asked.private else
                 "a film" if title.kind == "film" else "an episode")
        out = self._view(s, dev, key=key)
        out["file_url"] = f"https://{host}/api/v1/sessions/{s.id}/file" if host else \
            f"/api/v1/sessions/{s.id}/file"
        if cast:
            out["cast_url"] = cast
        if old is not None:
            out["replaced"] = old.id
        # Where the profile the device watches as got to in it - none for a
        # private session, which neither keeps nor reads one.
        from . import server_continue
        group = "vod" if title.kind == "film" else "episode"
        key_of = title.key or title.ident
        out["resume"] = None if asked.private else server_continue.points(
            self.api, dev, title.source, [(group, key_of)]).get((group, key_of))
        return 201, out

    def _close_read(self, s: Session) -> None:
        """*s*'s read from the provider, if one is open, closed now - from
        any thread (the session ends, its connection is let go, a newer
        read takes its place)."""
        from ..core.dvr_ingest import _hard_close
        with self._lock:
            resp, s.file_resp = s.file_resp, None
            ask = s.file_ask
        if ask is not None:
            ask.cut()
        if resp is not None:
            _hard_close(resp)

    def _direct(self, dev: sd.Device, asked: Asked, who: str) -> tuple[int, dict[str, Any]]:
        if asked.external and dev.kind != EXTERNAL_KIND:
            # Only the desktop app starts other players: from anything else
            # a second connection counted with nothing read.
            raise _api_error(422, "invalid", "an external player's hold is the desktop app's",
                             field="external")
        if not self._serves(dev, asked.source):
            raise _api_error(404, "not_found", "no such source")
        r = self._restream()
        home = self.api.home
        most = max(1, int(home.total())) + HOLD_KINDS
        # The desktop's holds are one per kind and source, any other
        # device's one in all, whatever its source (9.3).
        kind = (dev.id, asked.external, asked.source if dev.kind == EXTERNAL_KIND else "")
        limit = max(1, int(home.limit(asked.source)))
        title = "" if (dev.kids or asked.private) else asked.title
        with self._lock:
            while (busy := self._asking_hold.get(kind)) is not None:
                # One ask of a kind at a time: the same ask takes its answer.
                def through(b: _HoldAsked | None = busy) -> bool:
                    return self._asking_hold.get(kind) is not b
                if not self._hold_done.wait_for(through, WRITE_S):
                    raise _api_error(503, "unavailable", "the server is busy",
                                     headers={"Retry-After": "10"})
                if busy.answer is not None and (busy.private, busy.title, busy.source) == (
                        asked.private, title, asked.source):
                    return busy.answer[0], dict(busy.answer[1])
            # Its own older hold of the kind is replaced: no new hold, so
            # not counted.
            same = sum(1 for x in self._by_id.values() if self._same_hold(x, kind))
            mine = sum(1 for x in self._by_id.values() if x.device_id == dev.id) - same
            asking = self._asking.get(dev.id, 0)
            if mine + asking >= most or len(self._by_id) - same + sum(
                    self._asking.values()) >= SESSIONS_MAX:
                raise _api_error(409, "too_many_sessions",
                                 "this device holds as many sessions as it may")
            on_source = sum(1 for x in self._by_id.values()
                            if x.direct and x.device_id == dev.id and x.source == asked.source
                            and not self._same_hold(x, kind)) + \
                sum(1 for k in self._asking_hold if k[0] == dev.id and k[2] == asked.source)
            if on_source >= limit:
                raise _api_error(409, "too_many_sessions",
                                 "this device holds as many connections to this source as "
                                 "its account allows")
            self._asking[dev.id] = asking + 1
            ask = self._asking_hold[kind] = _HoldAsked(asked.private, title, asked.source)
            # Its own hold of the kind, replaced by this one: with if_room
            # its connection is the new one's, not one more.
            prev = [x.held for x in self._by_id.values()
                    if self._same_hold(x, kind) and x.held is not None]
        try:
            try:
                h = r.hold_direct(asked.source, who, dev.name, dev.id, asked.private,
                                  if_room=asked.if_room, replacing=prev[-1] if prev else None)
                h.kind = dev.kind
            except Busy as b:
                if asked.if_room and b.account:
                    raise self._refusal(dev, asked.source, b) from b
                raise _api_error(503, "unavailable", b.detail,
                                 headers={"Retry-After": "10"} if asked.if_room else None) from b
            now = self._clock()
            s = Session("s_" + secrets.token_hex(10), dev.id, dev.name, asked.source,
                        private=asked.private, direct=True, title=title,
                        external=asked.external, held=h, created=now, seen=now)
            with self._lock:
                # One hold per device and kind (the desktop's per source):
                # its player's, and an external player's beside it - each
                # replaces every older one of its own kind under the one
                # lock. An external player on another account is held
                # beside it.
                stopped = self._stop.is_set()
                if not stopped:
                    self._by_id[s.id] = s
                before = [x for x in self._by_id.values()
                          if x is not s and self._same_hold(x, kind)]
            if stopped:
                self.end(s, "the server stopped")
                raise _api_error(503, "unavailable", "the server is stopping")
            for old in before:
                self.end(old, "replaced by its device")
            self._started()
            out = self._view(s, dev, key=None)
            if before:
                out["replaced"] = before[-1].id
            ask.answer = (201, out)
        finally:
            with self._lock:
                n = self._asking.get(dev.id, 0) - 1
                if n > 0:
                    self._asking[dev.id] = n
                else:
                    self._asking.pop(dev.id, None)
                if self._asking_hold.get(kind) is ask:
                    del self._asking_hold[kind]
                self._hold_done.notify_all()
        return 201, dict(out)

    @staticmethod
    def _same_hold(x: Session, kind: tuple[str, bool, str]) -> bool:
        """Whether *x* is a direct hold of device, kind and source *kind* -
        "" for its source: of any source."""
        return x.direct and (x.device_id, x.external) == kind[:2] and kind[2] in ("", x.source)

    def _serves(self, dev: sd.Device, source: str) -> bool:
        """Whether *source* is served to *dev*: one of the server's, and for
        a kids device one its lineup has a channel of - but for the desktop
        app any of the server's, as `/api/v1/sources` lists them: its hold
        only tells what it plays from its own login, and one refused there
        would leave that connection uncounted while the server opens the
        source for another device."""
        home = self.api.home
        if home.source(source) is None:
            return False
        if not dev.kids or dev.kind == EXTERNAL_KIND:
            return True
        from .server_api import device_lineup
        return any(c.source == source for c in device_lineup(home, self.api.store, dev))

    def renew(self, dev: sd.Device, sid: str) -> dict[str, Any]:
        s = self.find(dev, sid)
        if (s.direct or s.file is not None) and s.device_id == dev.id:
            served = self._serves(dev, s.source) if s.direct else self._still_served(s)
            if not served:
                self.end(s, "its source is no longer served")
                raise _api_error(404, "not_found", "no such session")
            s.seen = self._clock()
        return self._view(s, dev, key=None)

    def _still_served(self, s: Session) -> bool:
        """Whether a file session's source is served still. What it plays
        was checked as it opened (asked of the lists again, a seek would
        wait for the provider's whole list)."""
        home = self.api.home
        return home.source(s.source) is not None and any(
            str(p.get("id")) == s.source for p in home.served())

    def delete(self, dev: sd.Device, sid: str, at_once: bool = False) -> None:
        """*sid* ended. *at_once* (``?at_once=1``, a device's own session):
        its channel's connection let go now rather than after the grace when
        nobody else watches it - the device hands its stream to a connection
        of its own (a cast, another player)."""
        s = self.find(dev, sid)
        if s.device_id != dev.id:
            log.info("server: %s stopped a session of %s", dev.name, s.device_name)
        self.end(s, "stopped" if s.device_id != dev.id else "ended by its device",
                 at_once=at_once and s.device_id == dev.id)

    def listing(self, dev: sd.Device) -> list[dict[str, Any]]:
        admin = dev.may("admin")
        return [self._view(s, dev, key=None) for s in self.all()
                if s.device_id == dev.id or admin]

    def _view(self, s: Session, dev: sd.Device, key: str | None) -> dict[str, Any]:
        own = s.device_id == dev.id
        out: dict[str, Any] = {"session": s.id, "direct": s.direct, "private": s.private,
                               "expires_idle": int(DIRECT_IDLE_S if s.direct
                                                   else CAST_IDLE_S if s.cast_key
                                                   else SESSION_IDLE_S)}
        if s.cast_key:
            out["cast"] = True
        if s.external:
            out["external"] = True
        if not own:
            out["device"] = s.device_name
        if s.private and not own:
            return out
        out["source"] = s.source
        if s.direct:
            if s.title and dev.may("admin"):
                out["title"] = s.title
            return out
        if s.file is not None:
            t = s.file
            out["expires_idle"] = int(FILE_IDLE_S)
            out["kind"] = t.kind
            if t.kind == "film":
                out["film"] = t.ident
            else:
                out.update(series=t.series, episode=t.ident, season=t.season,
                           number=t.number, episode_title=t.episode_title or None)
            out.update(name=t.name, reading=s.reading > 0)
            if key is not None:
                out["stream_key"] = key
            return out
        v = s.viewer
        # A device without admin hears no private viewer by inference: its
        # own counted, another's private one not.
        admin = dev.may("admin")
        viewers = sum(1 for x in v.channel.viewers if admin or x is v or not x.private) \
            if v is not None else 0
        out.update(stream=s.stream, viewers=viewers, shared=viewers > 1,
                   reading=s.reading > 0)
        if v is not None and not s.private and not v.channel.private:
            # The server's own computer reads it too - its window plays it, or
            # it records it - on the one connection (the app's own session).
            # Never while this computer's own viewing of it is private: that
            # it reads the channel at all is then said to nobody.
            out["host"] = bool(getattr(v.channel, "joined_app", False)) \
                and not self._restream().hidden(v)
            out.update(self._playing(s, dev))
        if key is not None:
            out["stream_key"] = key
        return out

    def _playing(self, s: Session, dev: sd.Device) -> dict[str, Any]:
        """What session *s* plays, as its device's lineup names it: the
        channel (name, number, logo) and what is on now and next from the
        guide's copy on disk (never a download) - nothing for a channel not
        in that device's lineup."""
        from .server_api import device_channel
        api = self.api
        try:
            ch = device_channel(api.home, api.store, dev, s.source, s.stream)
        except Exception:  # noqa: BLE001 - the session stands without its name
            return {}
        return channel_view(api, ch) if ch is not None else {}

    # -- the full account --------------------------------------------------------------------
    def _refusal(self, dev: sd.Device, source: str, b: Busy) -> Exception:
        if b.reason == NO_DATA:
            return _api_error(503, "no_data", b.detail)
        if b.reason == STOPPING:
            return _api_error(503, "unavailable", "the server is stopping",
                              headers={"Retry-After": "10"})
        if b.reason == VPN:
            return _api_error(503, "unavailable", "no VPN up (the server's VPN guard)")
        if b.reason == BOX:
            # A device that may not record hears no word of recording.
            return _api_error(409, "busy_tuner",
                              "it would cut off a recording or what the box's TV shows"
                              if dev.may("record") else "the box has no tuner free for it")
        if not b.account:
            # Nothing counted (N2): the device asks again, never told it is full.
            return _api_error(503, "unavailable", b.detail, headers={"Retry-After": "10"})
        if b.whole:
            return _api_error(409, "connection_limit", "Every tuner of the server is in use.",
                              holders=self.holders(dev, None))
        return _api_error(409, "connection_limit", "Every connection of this account is in use.",
                          holders=self.holders(dev, source))

    def holders(self, dev: sd.Device, source: str | None) -> list[dict[str, Any]]:
        """Who holds the connections to *source*, as *dev* may know it -
        with None, the server's tuners in all (every source's channels and
        holds; its own other connections are no tuner of its)."""
        r = self._restream()
        admin, record = dev.may("admin"), dev.may("record")
        live = [s for s in self.all() if not s.ended]
        by_held = {s.held.id: s for s in live if s.held is not None}
        out: list[dict[str, Any]] = []
        named = self._lineup_names(dev)
        if source is not None:
            playing = [p for p in self.api.home.app_playing(source) if not p["private"]]
            for i in range(max(0, int(self.api.home._others(source)))):
                entry: dict[str, Any] = {"device": THE_SERVER}
                ch = named(source, playing[i]["stream"]) if i < len(playing) else None
                if ch is not None:
                    entry.update(channel=ch.name, source=source, stream=ch.stream)
                out.append(entry)
            if record:
                self._recordings_named(source, out)
        for h in r.holders(source):
            if not admin:
                entry = {"taken": True}
                # The channel - never the device - where it is in this
                # device's own lineup and not private: so a phone can offer
                # to watch that one instead (a kids device hears only of its
                # own lineup's).
                src = h.get("source") or source
                ch = named(src, h.get("stream")) \
                    if h["kind"] == "channel" and not h["private"] and src else None
                if ch is not None:
                    entry.update(channel=ch.name, source=src, stream=ch.stream)
                out.append(entry)
                continue
            names = sorted({n for n, _d, _p in h["viewers"] if n}) or ["a device"]
            who = ", ".join(names)[:200]
            if h["private"]:
                out.append({"device": who, "private": True})
                continue
            if h["kind"] == "channel":
                src = h.get("source") or source
                sessions = [s.id for s in live if s.viewer is not None
                            and s.source == src and s.stream == h["stream"]]
                out.append({"device": who, "channel": h["name"], "source": src,
                            "stream": h["stream"], "sessions": sorted(sessions)})
            elif h["kind"] == "direct":
                hold: dict[str, Any] = {"device": who, "direct": True}
                held = by_held.get(h.get("id"))
                if held is not None:
                    hold["session"] = held.id
                    if held.title:
                        hold["title"] = held.title
                out.append(hold)
            else:
                # A file: a session's film or episode (its name and the
                # session, to stop it), or a media server's .strm read.
                entry = {"device": who}
                held = by_held.get(h.get("id"))
                if held is not None and held.file is not None:
                    entry.update(session=held.id, title=held.file.name)
                out.append(entry)
        return out

    def _lineup_names(self, dev: sd.Device) -> Any:
        """(source, stream) -> *dev*'s own lineup channel, or None - the
        lineup read once, on the first question."""
        from .server_api import device_lineup
        got: dict[tuple[str, str], Any] = {}
        read = [False]

        def named(source: str, stream: Any) -> Any:
            if not read[0]:
                read[0] = True
                try:
                    got.update({(c.source, c.stream): c for c in
                                device_lineup(self.api.home, self.api.store, dev)})
                except Exception:  # noqa: BLE001 - no name, never a failure
                    pass
            return got.get((str(source), str(stream)))
        return named

    def _recordings_named(self, source: str, out: list[dict[str, Any]]) -> None:
        """(a device with ``record``) The server's own entries named by the
        recordings it makes of *source* now, where they can be told."""
        rec = getattr(self.api.home.host, "recordings", None)
        pl = self.api.home.source(source) or {}
        if not callable(rec):
            return
        try:
            got = rec()
        except Exception:  # noqa: BLE001 - never in the way of the answer
            return
        name = sd.clean_name(pl.get("name"), str(pl.get("kind") or "xtream"))
        rows = [r for r in (got.get("now") or []) if isinstance(r, dict)
                and r.get("state") == "recording" and r.get("source_name") == name] \
            if isinstance(got, dict) else []
        # The entries not named by the channel the window plays.
        servers = [e for e in out if e == {"device": THE_SERVER}]
        for entry, row in zip(servers, rows, strict=False):
            if row.get("private"):
                entry.update(recording="", private=True)
            else:
                entry["recording"] = plain(row.get("title"), 200)

    # -- the stream --------------------------------------------------------------------------
    def live(self, sid: str) -> bool:
        """Whether *sid* names a session with a stream now - one that ended
        is gone, and a read of it with its key is no guess."""
        if not _ID.fullmatch(sid or ""):
            return False
        with self._lock:
            s = self._by_id.get(sid)
        return s is not None and not s.direct and not s.ended

    def by_key(self, sid: str, key: str) -> Session | None:
        """The session *sid* opened by its own *key*, or None."""
        if not _ID.fullmatch(sid or "") or not _KEY.fullmatch(key or ""):
            return None
        with self._lock:
            s = self._by_id.get(sid)
        if s is None or s.direct or not hmac.compare_digest(s.key, key_digest(key)):
            return None
        if self.api.store.get(s.device_id) is None:
            return None                 # its device revoked meanwhile
        return s

    def by_cast(self, token: str) -> tuple[Session | None, bool]:
        """(the session cast address *token* opens or None, whether it is
        one that ended) - every session's digest compared in constant time,
        its device still paired."""
        if not _CAST.fullmatch(token or ""):
            return None, False
        digest = key_digest(token)
        found = None
        with self._lock:
            for s in self._by_id.values():
                if s.cast_key and hmac.compare_digest(s.cast_key, digest):
                    found = s
            ended = digest in self._casts_ended
        if found is not None and self.api.store.get(found.device_id) is None:
            return None, True           # its device revoked meanwhile
        return found, ended

    def _locate(self, s: Session, pos: int) -> tuple[Any, int, int] | None:
        """(the lock held) Where byte *pos* of *s*'s stream came from in the
        buffer - (its store, the segment's seq, the byte in it) - or None
        for a position it never reached or no longer knows."""
        if not s.marks or s.mark_store is None or not s.marks[0][0] <= pos <= s.end:
            return None
        i = bisect.bisect_right(s.marks, pos, key=lambda m: m[0]) - 1
        at, seq, off = s.marks[i]
        return s.mark_store, seq, off + (pos - at)

    def serve(self, h: Any, s: Session, method: str, alive: Any,
              start_at: int | None = None) -> None:
        """Session *s*'s stream to handler *h* - plain MPEG-TS - until the
        session ends, a newer read has sent for ``OVERLAP_S`` (at once for
        one older than the read before), *alive* says no (its token no
        longer opens it), or the reader goes. *start_at*: the byte of the
        session's stream to go on from (``?from=``) - from live where the
        buffer no longer has it."""
        from ..core.start_times import StartTimes
        from .server_api import SAFE_HEADERS
        if s.direct or s.viewer is None or s.ended:
            raise _api_error(404, "not_found", "no such session")
        if s.home_only and home_gate.from_away(h):
            raise _api_error(403, "outside", "a multicast channel is watched on the home network")
        h._body_done = True
        headers = {"Content-Type": "video/mp2t", "Cache-Control": "no-store",
                   "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
                   "X-dopeIPTV-Server": self.api.home.mark}
        if method == "HEAD":
            h._idle_limit(WRITE_S)
            h.send_response(200)
            for k, v in headers.items():
                h.send_header(k, v)
            h.send_header("Content-Length", "0")
            h.end_headers()
            return
        r = self._restream()
        with self._lock:
            s.gen += 1
            gen = s.gen
            s.reading += 1
            loc = self._locate(s, start_at) if start_at is not None else None
        resume = r.resume_at(s.viewer, *loc) if loc is not None else None
        with self._lock:
            if resume is not None and start_at is not None:
                pos0 = start_at
                if s.gen == gen:
                    # Where its bytes come from from here on is this read's
                    # to say (``tell``): it follows the same buffer.
                    while s.marks and s.marks[-1][0] >= pos0:
                        s.marks.pop()
                    s.end = pos0
            else:
                pos0 = s.end
        sent = [pos0]
        looked = [time.monotonic()]

        def tell(store: Any, seg: Any, off: int) -> None:
            with self._lock:
                if s.gen != gen:
                    return                  # a newer read says it now
                if store is not s.mark_store:
                    s.marks, s.mark_store = [], store
                while s.marks and s.marks[-1][0] >= sent[0]:
                    s.marks.pop()
                s.marks.append((sent[0], int(seg.seq), int(off)))
                if len(s.marks) > MARKS_MAX:
                    del s.marks[:len(s.marks) - MARKS_MAX]

        def stop() -> bool:
            if s.ended or not self.api.running:
                return True
            if s.gen != gen and (gen < s.gen - 1 or (
                    s.flow_gen == s.gen and time.monotonic() - s.flowing >= OVERLAP_S)):
                return True
            if time.monotonic() - looked[0] >= ALIVE_S:
                looked[0] = time.monotonic()
                return not alive()
            return False
        chunks = r.stream(s.viewer, stop=stop, at=resume, on_segment=tell)
        with self._lock:
            asked, s.asked_at = s.asked_at, None
        start = None if asked is None or s.private or s.viewer.channel.private else StartTimes(asked, s.viewer.channel.session)
        try:
            h._idle_limit(WRITE_S)
            h.close_connection = True
            h.send_response(200)
            for k, v in {**{k: v for k, v in SAFE_HEADERS.items()
                            if k != "Content-Security-Policy"}, **headers}.items():
                h.send_header(k, v)
            h.send_header("X-Stream-Offset", str(pos0))
            if start_at is not None:
                h.send_header("X-Stream-Resumed", "exact" if resume is not None else "live")
            h.send_header("Connection", "close")
            h.end_headers()
            for chunk in chunks:
                if chunk:
                    sent[0] += len(chunk)
                    with self._lock:
                        if s.gen == gen:
                            s.end = sent[0]
                            if s.flow_gen != gen:
                                s.flow_gen, s.flowing = gen, time.monotonic()
                    write_media(h, chunk)
                    if start is not None and start.sent(chunk):
                        log.info("server: a channel's start: %s", start.line())
                        start = None
        except (OSError, TimeoutError):
            pass                        # the reader went away
        finally:
            chunks.close()
            if start is not None:
                log.info("server: a channel's start, left early: %s", start.line())
            if resume is not None:
                resume.release()        # a stream never begun keeps nothing
            with self._lock:
                s.reading -= 1
                s.seen = self._clock()


def serve_file(sessions: Sessions, h: Any, s: Session, method: str, alive: Any) -> None:
    """File session *s*'s film or episode to handler *h*, read from the
    provider as asked - a byte range passed on as one range of plain
    numbers, its answer's size, range and type handed on - one read at a
    time: a newer read of the session closes the provider's answer to the
    one before it first, so the account sees one connection. Until the
    file's end, the session ends, a newer read, *alive* says no, or the
    reader goes. ``HEAD`` asks the provider nothing."""
    from ..core import nerd, offline
    from ..core.dvr_ingest import USER_AGENT, Opening, _hard_close, open_for
    from ..core.num import digits
    from . import vod_serve
    from .server_api import SAFE_HEADERS
    t = s.file
    if t is None or s.ended:
        raise _api_error(404, "not_found", "no such session")
    # A reservation can predate a change in the window. Check both the
    # initial read and seeks, including reads using a stream key.
    device = sessions.api.store.get(s.device_id)
    if device is None:
        raise _api_error(404, "not_found", "no such session")
    sessions._check_host(device, Asked(s.source))
    own = {**{k: v for k, v in SAFE_HEADERS.items() if k != "Content-Security-Policy"},
           "Cache-Control": "no-store", "X-dopeIPTV-Server": sessions.api.home.mark}
    if method == "HEAD":
        h._idle_limit(WRITE_S)
        h.close_connection = True
        h.send_response(200)
        for k, v in {**own, "Content-Type": vod_serve._BY_EXT.get(
                t.ext, "application/octet-stream"), "Accept-Ranges": "bytes"}.items():
            h.send_header(k, v)
        h.send_header("Connection", "close")
        h.end_headers()
        with sessions._lock:
            s.seen = sessions._clock()
        return
    if not sessions._still_served(s):
        sessions.end(s, "its source is no longer served")
        raise _api_error(404, "not_found", "no such session")
    held = s.held
    if held is None or held.gone:
        sessions.end(s, (held.why if held is not None else "") or "its connection was let go")
        raise _api_error(409, "taken", "the server's own computer took the connection")
    pl = sessions.api.home.source(t.source) or {}
    client = sessions.api.home._client_of(t.source)
    url = vod_serve.address_of(client, "m" if t.kind == "film" else "e", t.ident, t.ext) \
        if client is not None else ""
    if not url.lower().startswith(("http://", "https://")):
        raise _api_error(502, "no_address", "the source gave no address for this title")
    if offline.stream_refusal(url):
        raise _api_error(503, "unavailable", "offline mode is on")
    if nerd.blocks_stream(url, pl.get("kind")):
        raise _api_error(503, "unavailable", "no VPN up (the server's VPN guard)")
    with sessions._lock:
        if s.ended:
            raise _api_error(404, "not_found", "no such session")
        s.file_gen += 1
        gen = s.file_gen
        s.reading += 1
    resp: Any = None
    ask: Any = None
    try:
        src = dict(pl.get("options") or {}, _kind=pl.get("kind") or "xtream",
                   _server=str(pl.get("server") or ""))
        # The provider sees the player it would see playing directly: its
        # user agent (the person's own, or the playlist's, over it - as
        # the player has them: dvr_ingest._open_source), never a library's.
        headers = {"Accept-Encoding": "identity", "User-Agent": USER_AGENT}
        rng = vod_serve.asked_range(h.headers.get("Range"))
        if rng:
            headers["Range"] = rng
        # One connection to the provider at a time: a read still opening is
        # waited for (it sees it is no longer the newest and closes what it
        # opened), the one that reads now closed, then this one opened. The
        # one before streams on until then - a read that gives up first
        # (a newer one came, the provider is slow) cuts nothing.
        asked = time.monotonic()
        if not s.file_opening.acquire(timeout=40.0):
            raise _api_error(503, "unavailable", "the provider is slow to answer",
                             headers={"Retry-After": "5"})
        try:
            waited = time.monotonic() - asked
            if waited >= SLOW_S:
                log.info("server: a title's read waited %.1f s for the one before it", waited)
            with sessions._lock:
                newest = s.file_gen == gen and not s.ended and not held.gone
                if newest:
                    s.file_live = gen
                    s.file_starting = True
                    ask = s.file_ask = Opening()
                before, s.file_resp = (s.file_resp, None) if newest else (None, s.file_resp)
            if before is not None:
                _hard_close(before)
            if not newest:
                raise _api_error(409, "superseded",
                                 "a newer read of this session took its place")
            began = time.monotonic()
            try:
                with ask:
                    resp = open_for(src, url, stream=True, timeout=(10, 30), headers=headers)
            except Exception as e:  # noqa: BLE001 - the provider's to answer
                log.info("server: a title not opened (%s, after %.1f s)", type(e).__name__,
                         time.monotonic() - began)
                raise _api_error(502, "source", "the provider did not answer") from e
            took = time.monotonic() - began
            if took >= SLOW_S:
                log.info("server: the provider took %.1f s to answer a title's read", took)
            with sessions._lock:
                newest = s.file_gen == gen and not s.ended and not held.gone
                if newest:
                    s.file_resp = resp
                    s.file_starting = False
            if not newest:
                _hard_close(resp)
                resp = None
        finally:
            with sessions._lock:
                release = s.file_starting and bool(s.ended)
                s.file_starting = False
                s.file_ask = None
            if release:
                sessions._restream().let_go_of(held)
            s.file_opening.release()
        if not newest:
            raise _api_error(409, "superseded", "a newer read of this session took its place")
        status = resp.status_code
        span = str(resp.headers.get("Content-Range") or "").strip()
        if status == 416:
            h._idle_limit(WRITE_S)
            h.send_response(416)
            for k, v in own.items():
                h.send_header(k, v)
            if vod_serve._CONTENT_RANGE.fullmatch(span) or re.fullmatch(
                    r"bytes \*/[0-9]{1,15}", span):
                h.send_header("Content-Range", span)
            h.send_header("Content-Length", "0")
            h.end_headers()
            return
        ctype = vod_serve.content_type(resp.headers.get("Content-Type"), t.ext)
        packed = str(resp.headers.get("Content-Encoding") or "").strip().lower() \
            not in ("", "identity")
        if status not in (200, 206) or ctype is None or (packed and status == 206):
            log.info("server: the provider answered a title with %s %s", status,
                     (resp.headers.get("Content-Type") or "")[:40])
            raise _api_error(502, "no_video", "the provider sent no video")
        h._idle_limit(FILE_WRITE_S)
        h.close_connection = True
        h.send_response(status)
        h.send_header("Content-Type", ctype)
        if not packed:
            # Unpacked as it is read, a packed answer's size is not the
            # size sent, nor are its ranges the title's.
            h.send_header("Accept-Ranges", "bytes")
            size = digits(str(resp.headers.get("Content-Length") or "").strip())
            if size is not None:
                h.send_header("Content-Length", str(size))
        if status == 206 and vod_serve._CONTENT_RANGE.fullmatch(span):
            h.send_header("Content-Range", span)
        for k, v in own.items():
            h.send_header(k, v)
        h.send_header("Connection", "close")
        h.end_headers()
        looked = time.monotonic()
        try:
            for chunk in resp.iter_content(FILE_CHUNK):
                if s.ended or held.gone or s.file_live != gen or not sessions.api.running:
                    break
                if time.monotonic() - looked >= ALIVE_S:
                    looked = time.monotonic()
                    if not alive():
                        break
                if chunk:
                    write_media(h, chunk)
                    held.sent += len(chunk)
        except (OSError, TimeoutError):
            pass                        # the reader, or the provider, went away
        except Exception as e:  # noqa: BLE001 - a newer read closed it
            log.debug("server: a title's read ended (%s)", type(e).__name__)
    except (OSError, TimeoutError):
        pass                            # the reader went away
    finally:
        if resp is not None:
            _hard_close(resp)
        with sessions._lock:
            if s.file_resp is resp:
                s.file_resp = None
            s.reading -= 1
            s.seen = sessions._clock()


def serve_cast(api: Any, h: Any, token: str, who: str, method: str,
               limiter: Any) -> tuple[int, str] | None:
    """``/cast/<token>.<ext>`` on the tuner's port (home_server.py): the
    cast session *token* opens, to handler *h* at *who* - its channel's
    stream, or its film's bytes as asked. None once served; else what to
    answer: 401 for a token that opens nothing (a guess, counted and
    slowed - never this computer's), 404 for a cast that ended (not
    counted: a TV trying again), 403 for an address it is not for."""
    sessions = sessions_of(api)
    s, ended = sessions.by_cast(token)
    if s is None and ended:
        return 404, "this cast has ended"
    if s is None:
        home_gate.wrong_token(limiter, who, h.headers, here=home_gate.this_computer(who),
                              said="server: an address on the network kept guessing a "
                                   "cast's address")
        time.sleep(0.25)
        return 401, "this address opens nothing"
    if who not in s.cast_to:
        log.info("server: a cast's address was asked by another address than its receiver's "
                 "- refused")
        return 403, "this address is for another device"

    def alive() -> bool:
        return not s.ended and api.store.get(s.device_id) is not None
    from .server_api import ApiError
    try:
        if s.file is not None:
            serve_file(sessions, h, s, method, alive)
        else:
            sessions.serve(h, s, method, alive)
    except ApiError as e:
        return e.status, e.message
    return None


_creation = threading.Lock()


def sessions_of(api: Any) -> Sessions:
    with _creation:
        have = getattr(api, "sessions", None)
        if isinstance(have, Sessions):
            return have
        made = Sessions(api)
        api.sessions = made
        return made


def channel_view(api: Any, ch: Any) -> dict[str, Any]:
    """Lineup channel *ch* as a device is told of it: ``channel`` (name,
    number, logo - the API's own logo address, or None) and ``now`` and
    ``next`` (start, stop, title) from the guide's copy on disk, never a
    download - each left out while the guide has none. A session's answer
    and the server's window's (services/server_host.py) alike."""
    from .server_lineup import holds_login, logos_of
    from .server_xtream import Programmes
    # Already a device-visible channel. Computing its own opaque logo ID
    # avoids building the reverse map of every logo on every source. The
    # actual logo GET still checks the current lineup before serving it.
    logo = (f"/api/v1/logos/{logos_of(api).id_of(ch)}"
            if ch.logo and not holds_login(str(ch.logo)) else None)
    out: dict[str, Any] = {"channel": {"name": ch.name, "number": ch.number, "logo": logo}}
    progs = Programmes.shared(api.home, getattr(api.home, "_guide_path", None))
    now = time.time()                   # the guide's clock, not the sessions'
    try:
        _state, rows = progs.read(ch.source, ch, now, 2)
    except Exception:  # noqa: BLE001
        rows = []
    on = [r for r in rows if r[0] <= now][:1]
    later = [r for r in rows if r[0] > now][:1]
    for name, got in (("now", on), ("next", later)):
        if got:
            a, b, title, _desc = got[0]
            out[name] = {"start": a, "stop": b, "title": title}
    return out


def answer(h: Any, route: str, method: str, dev: sd.Device, q: dict[str, str]) -> bool:
    """The routes of sessions for handler *h*: whether *route* was one of
    them (answered, or an ApiError raised)."""
    first, _, rest = route.partition("/")
    if first != "sessions":
        return False
    api = h.api
    sessions = sessions_of(api)
    h._need(dev, "watch")
    if not rest or rest == "join":
        # A separate route makes an older server refuse a join instead of
        # ignoring a new field and opening a fresh provider connection.
        if rest:
            h._only(method, "POST")
        else:
            h._only(method, "GET", "POST")
        if method == "GET":
            h._send(200, {"items": sessions.listing(dev)})
            return True
        if dev.local:
            raise _api_error(403, "scope", "dopeiptvctl watches nothing")
        body = h._read_body()
        if isinstance(body, dict) and "cast" in body and getattr(h, "_outside", False):
            # A TV, a Kodi, a Chromecast is cast to from the home network.
            raise _api_error(403, "outside", "a cast is started on the home network")
        token, who = h._token_now, str(h.client_address[0])
        status, out = sessions.open(dev, body, who, str(h.headers.get("Host") or ""),
                                    alive=lambda: api.holds(dev, token, who), join=bool(rest),
                                    away=home_gate.from_away(h))
        h._send(status, out)
        return True
    sid, _, what = rest.partition("/")
    if what == "file":
        h._only(method, "GET", "HEAD")
        s = sessions.find(dev, sid)
        if s.device_id != dev.id or s.file is None:
            raise _api_error(404, "not_found", "no such session")
        token = h._token_now
        who = str(h.client_address[0])
        serve_file(sessions, h, s, method, lambda: api.holds(dev, token, who))
        return True
    if what == "position":
        # Where a film or an episode is (services/server_continue.py).
        h._only(method, "PUT")
        s = sessions.find(dev, sid)
        if s.device_id != dev.id or s.file is None:
            raise _api_error(404, "not_found", "no such session")
        from . import server_continue
        got = server_continue.report(api, dev, s, h._read_body())
        with sessions._lock:
            s.seen = sessions._clock()      # a paused player's report renews it
        h._send(200, got)
        return True
    if what == "stream.ts":
        h._only(method, "GET", "HEAD")
        start_at = from_of(q)
        s = sessions.find(dev, sid)
        if s.device_id != dev.id:
            raise _api_error(404, "not_found", "no such session")
        token = h._token_now
        who = str(h.client_address[0])
        sessions.serve(h, s, method, lambda: api.holds(dev, token, who), start_at)
        return True
    if what:
        raise _api_error(404, "not_found", "no such thing")
    h._only(method, "GET", "DELETE")
    if method == "GET":
        h._send(200, sessions.renew(dev, sid))
        return True
    sessions.delete(dev, sid, at_once=q.get("at_once") == "1")
    h._send(204, None)
    return True


def from_of(q: dict[str, str]) -> int | None:
    """``?from=``, the byte to go on from, read as from outside: a whole
    number of at most FROM_MAX; None without one; 422 for anything else."""
    if "from" not in q:
        return None
    raw = q.get("from") or ""
    if not _FROM.fullmatch(raw) or int(raw) > FROM_MAX:
        raise _api_error(422, "invalid", "from is a byte position", field="from")
    return int(raw)


def by_key(h: Any, route: str, method: str, q: dict[str, str]) -> bool:
    """``GET sessions/<id>/stream.ts?key=`` (``…/file?key=`` for a film's or
    an episode's): a session's stream opened by its own key alone (a player
    that cannot send a header). Whether it was
    answered; a wrong key for a session there is is a 401 counted as a wrong
    token; a session that is gone - ended, idle, its channel ended, its
    device revoked - a 404, never counted: guessing a key needs a session
    there (its id 80 bits from ``secrets``), and a device that reconnects
    to one that ended must not read it as its token refused."""
    tail = "/file" if route.endswith("/file") else "/stream.ts"
    if not route.startswith("sessions/") or not route.endswith(tail) or "key" not in q:
        return False
    h._only(method, "GET", "HEAD")
    start_at = from_of(q) if tail == "/stream.ts" else None
    api = h.api
    sid = route[len("sessions/"):-len(tail)]
    s = sessions_of(api).by_key(sid, q.get("key") or "")
    if s is None and not sessions_of(api).live(sid):
        raise _api_error(404, "not_found", "no such session")
    if s is None:
        who = str(h.client_address[0])
        outside = bool(getattr(h, "_outside", False))
        limiter = h._limiter() if hasattr(h, "_limiter") else api.limiter
        home_gate.wrong_token(limiter, who, h.headers,
                              here=home_gate.this_computer(who) and not outside,
                              said="server API: an address on the network kept guessing a "
                                   "session's key")
        time.sleep(0.25)
        raise _api_error(401, "unauthorized", "this key opens nothing")

    def alive() -> bool:
        return not s.ended and api.store.get(s.device_id) is not None
    if tail == "/file":
        if s.file is None:
            raise _api_error(404, "not_found", "no such session")
        serve_file(sessions_of(api), h, s, method, alive)
    else:
        sessions_of(api).serve(h, s, method, alive, start_at)
    return True
