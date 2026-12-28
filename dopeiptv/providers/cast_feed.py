"""One stream for a cast out of many pieces.

The provider's archive is asked for stretch by stretch - each stretch ends
where the panel had written up to - and the app's own rewind buffer
(core/dvr_*) is a run of segments until a reconnect starts the next. Handed
to a TV piece by piece, each end was the end of the title: the TV stopped,
the app asked for the next stretch and the converter started again.

A Feed reads the pieces here, one after the other, and hands them on as the
input of ONE run of the converter (providers/cast_bridge.py for a
Chromecast, providers/airplay_bridge.py for an Apple TV), so the TV is
handed one growing playlist and plays on - and can go back within what is
written:

    piece 1 --Body--> MPEG-TS --.
    piece 2 --Body--> MPEG-TS --+--> Pipe --> the converter --> HLS --> TV
    ...

Each piece goes through a run of its own (cast_player.Conversion) that
copies it from its first keyframe, says how many seconds it gave, and can
find nothing in it without ending the cast. The converter puts the pieces'
clocks together. Whatever a piece's address is - the provider's, or the
rewind buffer's loopback server - it is only read here, and only as an alias
through the app's bridge (core/net_bridge.hand_over). The TV only ever sees
the converter's playlist on the LAN.
"""
from __future__ import annotations

import http.client
import socket
import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

from ..core import net_bridge
from ..core.log import log
from ..core.privacy import url_for_log
from . import cast_player

RETRIES = 3             # a piece that gives nothing, far from live
NEAR_LIVE_WAIT_S = 15.0
NEXT_WAIT_S = 5.0       # the buffer's next run not begun yet
NEXT_LIVE_WAIT_S = 0.5  # ... for a TV at live, which has only its reserve
#: How long a connection may give nothing before the piece is over.
READ_TIMEOUT_S = 30.0
#: How much the pieces may lie ahead of the converter.
PIPE_BYTES = 8_000_000

#: (address, seconds into it to start, the wall-clock moment it starts at)
Piece = tuple[str, float, float]
UrlAt = Callable[[float], "Piece | None"]


def is_loopback(url: str) -> bool:
    """An address on this computer: the rewind buffer's own server, a
    local proxy. No TV can ever reach one."""
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    return host in ("localhost", "::1", "0.0.0.0") or host.startswith("127.")


class Skip:
    """Drops the first *seconds* of a transport stream, by its own clock
    (the PCR): a panel gives an archive from the whole minute, and what it
    sends cannot be sought in. Anything else is handed on as it is."""

    _WRAP = 1 << 33

    def __init__(self, seconds: float) -> None:
        self._left = int(max(0.0, seconds) * 90_000)
        self._sync: int | None = None
        self._last: int | None = None
        self._pid = -1
        self._rest = b""

    def __call__(self, data: bytes) -> bytes:
        if self._left <= 0:
            return data
        data, at = self._rest + data, 0
        if self._sync is None:
            at = next((i for i in range(188) if data[i:i + 1] == b"\x47" == data[i + 188:i + 189]), -1)
            if at < 0:
                if len(data) >= 4096:
                    self._left, self._rest = 0, b""     # no transport stream
                    return data
                self._rest = data
                return b""
            self._sync = at
        while at + 188 <= len(data):
            if data[at] != 0x47:                        # lost: the next one found
                found = data.find(b"\x47", at)
                at = found if found >= 0 else len(data)
                continue
            if self._passed(data[at:at + 12]):
                self._left, self._rest = 0, b""
                return data[at:]
            at += 188
        self._rest = data[at:]
        return b""

    def _passed(self, packet: bytes) -> bool:
        pid = (packet[1] & 0x1F) << 8 | packet[2]
        if not packet[3] & 0x20 or packet[4] < 7 or not packet[5] & 0x10 or self._pid not in (-1, pid):
            return False
        clock = int.from_bytes(packet[6:11], "big") >> 7
        if self._last is not None:
            step = (clock - self._last) % self._WRAP
            if step < 10 * 90_000:              # a jump of the clock is no time passed
                self._left -= step
        self._last, self._pid = clock, pid
        return self._left <= 0


class Body:
    """What one http address gives, once: read from its start to where the
    server ends it and never asked for again. A panel closes an archive at
    its write head - the END of the stretch; asked again, one that ignores
    Range starts the same stretch over."""

    def __init__(self, way: net_bridge.Handoff, agent: str = "", skip: float = 0.0) -> None:
        self._skip = Skip(skip)
        self._lock = threading.Lock()
        self._gone = False
        self._sock: socket.socket | None = None
        self._over = b""                        # skipped to, and more than was asked for
        self._answer = self._open(way, agent)

    def _open(self, way: net_bridge.Handoff, agent: str) -> http.client.HTTPResponse:
        if way.bridge is None:
            raise OSError("no way to the stream")
        door = urlsplit(way.bridge.address)
        url = way.address
        for _hop in range(8):
            link = http.client.HTTPConnection(door.hostname or "", door.port, timeout=READ_TIMEOUT_S)
            link.connect()
            with self._lock:
                self._sock = link.sock
                if self._gone:
                    link.close()
                    raise OSError("let go")
            headers = {"Host": urlsplit(url).netloc, "User-Agent": agent, "Accept": "*/*", "Connection": "close",
                       **_key(door.username, door.password)}
            link.request("GET", url, headers={k: v for k, v in headers.items() if v})
            answer = link.getresponse()
            if answer.status in (301, 302, 303, 307, 308) and answer.getheader("Location"):
                url = urljoin(url, answer.getheader("Location") or "")
                link.close()
                continue
            if answer.status not in (200, 206):
                link.close()
                raise OSError(f"the server answered {answer.status}")
            return answer
        raise OSError("too many redirects")

    def read(self, size: int) -> bytes:
        """The next bytes, b"" at the end - also one the network made."""
        while not self._gone and not self._over:
            try:
                data = self._answer.read1(size)
            except (OSError, ValueError, AttributeError, http.client.HTTPException) as e:
                if not self._gone:
                    log.info("cast: the stream stopped (%s)", type(e).__name__)
                return b""
            if not data:
                return b""
            self._over = self._skip(data)
        data, self._over = self._over[:size], self._over[size:]
        return data

    def let_go(self) -> None:
        """End the connection, whoever is waiting for it."""
        with self._lock:
            self._gone = True
            sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def close(self) -> None:
        self.let_go()
        answer = getattr(self, "_answer", None)
        if answer is not None:
            answer.close()


def _key(user: str | None, password: str | None) -> dict[str, str]:
    """The bridge's own key, as a proxy is told one."""
    if not user:
        return {}
    import base64
    raw = f"{unquote(user)}:{unquote(password or '')}".encode()
    return {"Proxy-Authorization": "Basic " + base64.b64encode(raw).decode("ascii")}


class Pipe:
    """Bytes from the pieces to the converter: ``write`` waits while
    PIPE_BYTES lie unread, ``read`` while there are none."""

    def __init__(self) -> None:
        self._parts: list[bytes] = []
        self._size = 0
        self._ended = self._gone = False
        self._changed = threading.Condition()

    def write(self, data: bytes, stop: threading.Event) -> bool:
        """False when nobody reads any more."""
        with self._changed:
            while self._size >= PIPE_BYTES and not self._gone and not stop.is_set():
                self._changed.wait(0.2)
            if self._gone or stop.is_set():
                return False
            self._parts.append(data)
            self._size += len(data)
            self._changed.notify_all()
        return True

    def read(self, size: int) -> bytes:
        with self._changed:
            while not self._parts and not self._ended and not self._gone:
                self._changed.wait(0.5)
            if self._gone or not self._parts:
                return b""
            first = self._parts[0]
            if len(first) > size:
                self._parts[0], first = first[size:], first[:size]
            else:
                self._parts.pop(0)
            self._size -= len(first)
            self._changed.notify_all()
            return first

    def end(self) -> None:
        """No more is coming; what is there is still read."""
        with self._changed:
            self._ended = True
            self._changed.notify_all()

    def let_go(self) -> None:
        """Nobody reads any more."""
        with self._changed:
            self._gone = True
            self._parts.clear()
            self._size = 0
            self._changed.notify_all()

    @property
    def gone(self) -> bool:
        return self._gone


class Feed:
    """The pieces of one broadcast from *start* (wall-clock seconds) on,
    as one transport stream for one converter run at a time.

    *url_at(moment)* gives the piece that holds *moment*: its address,
    where in it to start, and the moment that start is. *lag*: how far
    behind now a piece may be asked from (the archive cannot serve the
    minute it is still writing; the buffer follows live, 0). *on_close*:
    called once by close() - the rewind buffer's hold let go.

    A bridge attaches the feed to its converter and detaches it when it
    stops; attached again (a second try), it starts over from
    *start*. Only the window closes it, when the cast is done with it.
    """

    def __init__(self, url_at: UrlAt, start: float, lag: float = 0.0,
                 kind: str = "archive",
                 on_close: Callable[[], None] | None = None,
                 clock: Callable[[], float] = time.time,
                 again: "Callable[[], Piece | None] | None" = None) -> None:
        #: A channel at live, begun a little behind it so the TV has a
        #: reserve (*again* set): a rolling playlist, and attached anew it
        #: begins where *again* says, not where it once did.
        self.live, self._again, self._attached = again is not None, again, False
        self.url_at, self.start, self.lag, self.kind = url_at, start, lag, kind
        self._on_close = on_close
        self._clock = clock
        self.first: Piece | None = url_at(start)
        #: The moment the playlist's zero is: where the first piece starts.
        self.first_wall = self.first[2] if self.first else float(start)
        #: How far the pieces read so far reach, wall clock.
        self.reached = self.first_wall
        self.pieces = 0
        #: The source's own headers for the provider's pieces (Nerd's, as
        #: AirPlay reads them): the bridge adds them (attach).
        self.headers: dict[str, str] = {}
        self.closed = False
        #: What the pieces come from, for whoever asks again from another
        #: moment (the rewind buffer's session).
        self.source: Any = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._reader: cast_player.Conversion | None = None
        self._pipe: Pipe | None = None
        self._lock = threading.Lock()

    @property
    def first_url(self) -> str:
        return self.first[0] if self.first else ""

    def attach(self, agent: str = "", headers: dict[str, str] | None = None) -> Pipe:
        """Begin reading the pieces, on a thread of its own, into the pipe
        that is returned; it ends when they run out. *headers*: the source's
        own, for the provider's pieces - added by the app's bridge."""
        self.detach()
        self.headers = dict(headers or {})
        if self.closed:
            raise RuntimeError("the feed was closed")
        if self._attached and self._again is not None:
            self.first = self._again()
            self.first_wall = self.first[2] if self.first else self._clock()
        self._attached = True
        stop, pipe = threading.Event(), Pipe()
        self._stop, self._pipe = stop, pipe
        self.reached, self.pieces = self.first_wall, 0
        t = threading.Thread(target=self._run, args=(pipe, agent, stop), name="cast-feed", daemon=True)
        self._thread = t
        t.start()
        return pipe

    def running(self) -> bool:
        t = self._thread
        return t is not None and t.is_alive()

    def detach(self) -> None:
        """Stop reading; the converter is the bridge's to stop."""
        self._stop.set()
        with self._lock:
            reader = self._reader
        if self._pipe is not None:
            self._pipe.let_go()
        if reader is not None:
            reader.terminate()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(3.0)
        self._thread = None

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.detach()
        cb, self._on_close = self._on_close, None
        if cb is not None:
            try:
                cb()
            except Exception as e:
                log.debug("cast feed: letting go: %s", e)

    # -- the pump ----------------------------------------------------------------

    def _run(self, pipe: Pipe, agent: str, stop: threading.Event) -> None:
        piece, fails = self.first, 0
        try:
            while not stop.is_set():
                if piece is None:
                    piece = self._next(stop)
                    if piece is None:
                        break
                url, at, wall = piece
                got = self._read(pipe, url, at, agent, stop)
                if got is None or stop.is_set():
                    break                       # the converter went away
                piece = None
                if got < 0.5:
                    # Asked again from the same moment: near live the panel
                    # has simply not written it yet; further back, a few
                    # tries and the stream ends (the TV plays what it has).
                    if wall >= self._clock() - 2 * self.lag - 60:
                        stop.wait(NEAR_LIVE_WAIT_S)
                        continue
                    fails += 1
                    if fails > RETRIES:
                        log.info("cast feed: the %s gave nothing %d times - "
                                 "the stream ends here", self.kind, fails)
                        break
                    stop.wait(2.0 * fails)
                    continue
                fails = 0
                self.pieces += 1
                self.reached = wall + got
                log.info("cast feed: %s piece %d ended %.0f s in (%.0f s "
                         "behind live) - the next goes on the same playlist",
                         self.kind, self.pieces, got,
                         max(0.0, self._clock() - self.reached))
        except Exception as e:
            log.info("cast feed: stopped (%s)", type(e).__name__)
        finally:
            pipe.end()

    def _next(self, stop: threading.Event) -> Piece | None:
        """The piece after what has been read, once there is one."""
        while not stop.is_set():
            wait = self.reached + self.lag - self._clock()
            if wait > 0:
                stop.wait(min(wait, NEXT_WAIT_S))
                continue
            try:
                piece = self.url_at(self.reached)
            except Exception as e:
                log.info("cast feed: no next piece (%s)", type(e).__name__)
                return None
            if piece is not None:
                return piece
            stop.wait(NEXT_LIVE_WAIT_S if self.live else NEXT_WAIT_S)
        return None

    def _read(self, pipe: Pipe, url: str, at: float, agent: str, stop: threading.Event) -> float | None:
        """Copy one piece into *pipe*: how many seconds it gave, or None
        when nobody reads *pipe* - or the piece cannot be read privately,
        which ends the stream (nothing is read otherwise)."""
        way = _hand_over(url, self.headers)
        if way is None:
            log.warning("cast feed: the %s cannot be read privately - the stream ends here", self.kind)
            return None
        log.info("cast feed: reading the %s from %s", self.kind, url_for_log(url))
        body: Body | None = None
        try:
            source: Any = url
            if way.bridge is not None and not urlsplit(url).path.lower().endswith(".m3u8"):
                body = Body(way, agent, at)
                source = body.read
            run = cast_player.Conversion(
                source, lambda _name, data, _stopping: data is None or pipe.write(data, stop), "ts",
                start=0.0 if body is not None else at, agent=agent, way=way,
                let_go=body.let_go if body is not None else None)
        except Exception as e:      # noqa: BLE001 - this piece gave nothing
            log.info("cast feed: the piece could not be read (%s)", e)
            if body is not None:
                body.close()
            way.close()
            return 0.0
        with self._lock:
            self._reader = run
        try:
            if stop.is_set():
                run.terminate()
            run.wait()
            if run.error and run.seconds < 0.5:
                log.info("cast feed: the player: %s", run.error)
            return None if pipe.gone else run.seconds
        finally:
            with self._lock:
                self._reader = None
            if body is not None:
                body.close()
            way.close()


def _hand_over(url: str, headers: dict[str, str]) -> net_bridge.Handoff | None:
    """How the piece at *url* is read (core/net_bridge.hand_over): the
    provider's as the cast's source's (core/nerd.cast_source), its headers
    added by the bridge; the rewind buffer's own server on this computer as
    no source's."""
    from ..core import nerd
    if is_loopback(url):
        return net_bridge.hand_over(None, url)
    return net_bridge.hand_over(nerd.cast_source(), url, headers)
