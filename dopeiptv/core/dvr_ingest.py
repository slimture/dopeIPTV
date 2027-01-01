"""The one provider connection of an application-kept rewind buffer.

It reads the live channel into the store whether anything plays it or not -
which is the point: a pause no longer stops the download, so LIVE never has
to reopen the provider stream. One connection, as the player's own was; a dropped
one is opened again at once, a few times, and then given up, for the app's
own reconnect to take over.

A reconnect goes on in the same run when it can: providers start a new
connection with the last seconds they hold, so the bytes the dropped one
ended on come again, byte for byte. Found there, what came before them is
skipped and the run carries on - the player never sees the drop. Some
panels send those seconds again with each packet's continuity counter
renumbered (it starts anew on every connection): then the dropped run's
last whole packets are looked for without it, null packets left out, and
the packet the drop cut in two is carried on from its copy (``Rejoin``).
Not found (a gap, or a provider that sends no such start), what follows is
a run of its own, which playback does not cross - after a wait of up to
MERGE_SECONDS, and with those seconds played again: on a panel that
renumbers, every reconnect did that before ``Rejoin`` (a stall, then a
jump back of some seconds).

Bytes are moved in large blocks - socket reads and file writes, which leave
the interpreter lock free while they wait - so the window does not feel it.

Only a stream is kept. A connection that brings a few kilobytes and ends (a
web page, an error message) is a failed try, not a run: such an address was
opened again twice a second for ever. And an answer that is plainly no
stream - a web page, JSON, a playlist, a line of text - is given up at
once (``NotAStream``), with no try after it; the window then plays the
address as it did before the buffer (core/dvr_pool.py remembers it). Once
the address has streamed, such an answer on a reconnect is a failed try
instead: a provider's message while it still counts the dropped connection.
"""
from __future__ import annotations

import socket
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from . import agent_fallback, simulate, stream_trouble
from .dvr_store import SegmentStore
from .connections import StreamReader
from .log import log

if TYPE_CHECKING:
    import requests

USER_AGENT = "dopeIPTV/1.0"     # what the player sends; providers may check it


def _hard_close(resp: "requests.Response") -> None:
    """Close the connection at once: a plain close from another thread can
    leave a read blocked on the socket - and the account's only connection
    held - until data or the timeout arrives. shutdown() sends the FIN and
    wakes it."""
    sock = None
    try:
        conn = getattr(resp.raw, "_connection", None)
        sock = getattr(conn, "sock", None)
        if sock is None:
            fp = getattr(resp.raw, "_fp", None)
            sock = getattr(getattr(getattr(fp, "fp", None), "raw", None),
                           "_sock", None)
    except Exception:
        sock = None
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
    try:
        resp.close()
    except Exception:
        pass


class Opening:
    """A request to a provider while it is made (``with opening:`` round it,
    on the thread that asks): until its answer is there nothing else can
    close it, and a provider slow with its headers held the account's one
    connection for as long - the next channel's opened beside it. ``cut``,
    from any thread, ends it at once; one cut before it connected sends
    nothing. A program that opens the stream itself is not reached here."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._socks: list[socket.socket] = []
        self._cut = False
        self._told: Any = None

    def _made(self, sock: socket.socket) -> None:
        # A socket of its own on the same connection: TLS takes the first
        # one over, and shutting this one down ends the connection.
        with self._lock:
            if self._cut:
                raise OSError("given up")
            self._socks.append(sock.dup())

    def __enter__(self) -> "Opening":
        from . import dest_guard
        self._told = dest_guard.each_connection(self._made)
        self._told.__enter__()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._told.__exit__(*exc)
        # The answer has the connection now (``_hard_close``): this hold on
        # it let go, or closing the answer would not close it.
        with self._lock:
            socks, self._socks = self._socks, []
        for s in socks:
            s.close()

    def cut(self) -> None:
        with self._lock:
            self._cut = True
            for s in self._socks:
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass


#: Connections told to stop that are not gone yet, by their provider: the
#: next one to it waits for them (``Ingest._after_leaving``), so an account
#: with one connection never has two.
_LEAVING: dict[str, set[Any]] = {}
_LEAVING_LOCK = threading.Condition()


def _provider_of(url: str) -> str:
    return urlsplit(url).netloc.lower()


class NotAStream(Exception):
    """The provider answered with something that is plainly no stream: what
    it is ("a web page") is the message."""

    def __init__(self, what: str, *, hls: bool = False) -> None:
        super().__init__(what)
        self.hls = hls


TS_PACKET = 188


def ts_synced(head: bytes) -> bool:
    """Whether *head* holds MPEG-TS packets: 0x47 every 188 bytes, from any
    of its first 188 (a relay need not start on a packet)."""
    n = len(head)
    for i in range(min(TS_PACKET, n - TS_PACKET)):
        if (head[i] == 0x47 and head[i + TS_PACKET] == 0x47
                and (i + 2 * TS_PACKET >= n or head[i + 2 * TS_PACKET] == 0x47)):
            return True
    return False


NULL_PID = 0x1FFF


def ts_offset(buf: bytes | bytearray) -> int | None:
    """Where whole packets start in *buf*: the first offset from which every
    188th byte is a sync byte to its end (a packet cut short there counts),
    with at least four of them - or None."""
    n = len(buf)
    for o in range(min(TS_PACKET, n)):
        starts = range(o, n, TS_PACKET)
        if len(starts) >= 4 and all(buf[i] == 0x47 for i in starts):
            return o
    return None


def _pid(buf: bytes | bytearray, at: int) -> int:
    return ((buf[at + 1] & 0x1F) << 8) | buf[at + 2]


def _alike(a: bytes | bytearray, ai: int, b: bytes | bytearray, bi: int, n: int) -> bool:
    """*n* bytes of two packets the same but for the continuity counter
    (the low four bits of byte 3)."""
    if n <= 3:
        return a[ai:ai + n] == b[bi:bi + n]
    return (a[ai:ai + 3] == b[bi:bi + 3]
            and (a[ai + 3] ^ b[bi + 3]) & 0xF0 == 0
            and a[ai + 4:ai + n] == b[bi + 4:bi + n])


class Rejoin:
    """The dropped connection's end, looked for in the next one's start
    without the continuity counters: some panels send the last seconds
    again with each packet's counter renumbered, so the byte-for-byte search
    never found them, and every reconnect stalled for MERGE_SECONDS and then
    played those seconds again as a run of their own.

    *tail* is the run's last bytes. Its last whole packets, null packets left
    out (a panel may pad differently), are what is looked for; the piece of
    the packet the drop cut in two is carried on from that packet's copy, so
    the store holds whole packets across the join. ``find`` searches each
    part of the start once - linear in what it is given."""

    MOST = 10       # packets compared
    LEAST = 4       # fewer than this and nothing is tried

    def __init__(self, tail: bytes) -> None:
        self.packets: list[bytes] = []
        self.partial = b""
        self._from = 0
        o = ts_offset(tail)
        if o is None:
            return
        whole = (len(tail) - o) // TS_PACKET
        self.partial = bytes(tail[o + whole * TS_PACKET:])
        pkts = [bytes(tail[o + k * TS_PACKET:o + (k + 1) * TS_PACKET]) for k in range(whole)]
        pkts = [p for p in pkts if _pid(p, 0) != NULL_PID]
        if len(pkts) >= self.LEAST:
            self.packets = pkts[-self.MOST:]

    @property
    def usable(self) -> bool:
        return bool(self.packets)

    def find(self, head: bytes | bytearray) -> int | None:
        """Where *head* goes on from the dropped run's end - past its last
        packets and the part of the cut one the run already holds - or None
        while that is not (yet) there."""
        if not self.packets:
            return None
        last = self.packets[-1]
        key = last[4:]          # a packet's bytes after its header: as good as unique
        at = head.find(key, self._from)
        while at >= 0:
            ps = at - 4
            if ps >= 0 and _alike(head, ps, last, 0, 4) and self._before(head, ps):
                after = ps + TS_PACKET
                if not self.partial:
                    return after
                nxt = after
                while nxt + 3 <= len(head) and _pid(head, nxt) == NULL_PID:
                    nxt += TS_PACKET
                if nxt + max(3, len(self.partial)) > len(head):
                    self._from = at         # its continuation still on its way
                    return None
                if head[nxt] == 0x47 and _alike(head, nxt, self.partial, 0, len(self.partial)):
                    return nxt + len(self.partial)
                # The cut packet not sent again: go on at the next whole one
                # (that one packet is lost; a demuxer finds its sync again).
                return after
            at = head.find(key, at + 1)
        self._from = max(self._from, len(head) - len(key) + 1)
        return None

    def _before(self, head: bytes | bytearray, ps: int) -> bool:
        """The run's other packets right before *ps*, null packets skipped."""
        q = ps
        for p in reversed(self.packets[:-1]):
            q -= TS_PACKET
            while q >= 0 and head[q] == 0x47 and _pid(head, q) == NULL_PID:
                q -= TS_PACKET
            if q < 0 or not _alike(head, q, p, 0, TS_PACKET):
                return False
        return True


PTS_WRAP = 1 << 33


def pts_of(buf: bytes | bytearray) -> dict[int, tuple[int, int]]:
    """The first and the latest time stamp (90 kHz) of each stream in *buf*."""
    out: dict[int, tuple[int, int]] = {}
    at = ts_offset(buf[:20 * TS_PACKET])
    for i in range(at if at is not None else len(buf), len(buf) - TS_PACKET + 1, TS_PACKET):
        if buf[i] != 0x47 or not buf[i + 1] & 0x40 or not buf[i + 3] & 0x10:
            continue
        p = i + 4 + (1 + buf[i + 4] if buf[i + 3] & 0x20 else 0)
        if p + 14 > i + TS_PACKET or buf[p:p + 3] != b"\0\0\1" or not buf[p + 7] & 0x80:
            continue
        b = buf[p + 9:p + 14]
        t = (b[0] >> 1 & 7) << 30 | b[1] << 22 | b[2] >> 1 << 15 | b[3] << 7 | b[4] >> 1
        pid = _pid(buf, i)
        first, last = out.get(pid, (t, t))
        out[pid] = first, t if (t - last) % PTS_WRAP < PTS_WRAP // 2 else last
    return out


def begins_after(head: bytes | bytearray, ended: dict[int, tuple[int, int]]) -> bool:
    """Whether every stream in *head* begins later than it *ended* (``pts_of``)
    before the drop: nothing is sent again, so nothing is worth looking for."""
    begins = [(first - ended[pid][1]) % PTS_WRAP for pid, (first, _) in pts_of(head).items() if pid in ended]
    return bool(begins) and all(0 < d < 3600 * 90000 for d in begins)


def _set_silence(resp: Any, seconds: float) -> None:
    """How long a read of *resp* may wait for a byte, from now on."""
    if hasattr(type(resp), "set_silence"):
        resp.set_silence(seconds)
        resp = resp.inner
    try:
        sock = getattr(getattr(resp.raw, "_connection", None), "sock", None)
        if sock is None:
            fp = getattr(getattr(resp.raw, "_fp", None), "fp", None)
            sock = getattr(getattr(fp, "raw", None), "_sock", None)
        if sock is not None:
            sock.settimeout(seconds)
    except Exception as e:      # an opener of another kind: as it was
        log.debug("DVR ingest: the silence allowed not changed: %s", e)


def _texty(head: bytes) -> bool:
    """Printable text all through, as a page or a message is - never a
    picture or sound, whose bytes are mostly not."""
    if b"\x00" in head:
        return False
    text = head.decode("utf-8", "replace").lstrip("﻿")
    plain = sum(1 for c in text if c.isprintable() or c in "\r\n\t")
    return plain >= 0.97 * len(text)


def not_a_stream(head: bytes, content_type: str = "") -> str | None:
    """What *head*, the first bytes of a connection, is when it is plainly
    no stream - "a web page", "JSON", "a playlist", "text" - else None. A
    transport stream never is, nor anything binary: an MP3 radio or an FLV
    channel plays through the buffer as well."""
    if not head or ts_synced(head) or not _texty(head):
        return None
    start = head.lstrip(b"\xef\xbb\xbf \t\r\n")[:8]
    kind = (content_type or "").split(";", 1)[0].strip().lower()
    if start.upper().startswith(b"#EXTM3U") or "mpegurl" in kind:
        return "a playlist"
    if start.startswith(b"<") or "html" in kind:
        return "a web page"
    if start[:1] in (b"{", b"[") or "json" in kind:
        return "JSON"
    return "text"


def _needs_hls_hint(head: bytes, content_type: str) -> bool:
    # A relay may put an HLS playlist at a .ts address (#78). Without
    # either hint the player could be left to play its segments as separate
    # files. An ordinary M3U channel list must still open as a list.
    kind = content_type.partition(";")[0].strip().lower()
    if kind in {"application/vnd.apple.mpegurl", "application/x-mpegurl",
                "audio/mpegurl", "audio/x-mpegurl"}:
        return False
    lines = head.removeprefix(b"\xef\xbb\xbf").splitlines()
    return bool(lines and lines[0] == b"#EXTM3U" and any(
        line.startswith((b"#EXT-X-TARGETDURATION:", b"#EXT-X-STREAM-INF:"))
        for line in lines[1:]))


class _WriteFailed(Exception):
    """The local writer failed. Retrying the stream cannot fix it."""


class Leaving:
    """A connection to *url*'s provider that something else is letting go of
    - the player's own, of the film played until now: a new one waits for ``gone``
    as it waits for a stopped Ingest (``_after_leaving``)."""

    def __init__(self, url: str) -> None:
        self._provider = _provider_of(url)
        with _LEAVING_LOCK:
            _LEAVING.setdefault(self._provider, set()).add(self)

    def gone(self) -> None:
        """(any thread) Closed; told again it does nothing."""
        with _LEAVING_LOCK:
            going = _LEAVING.get(self._provider)
            if going is not None:
                going.discard(self)
                if not going:
                    del _LEAVING[self._provider]
            _LEAVING_LOCK.notify_all()


class Ingest:
    CHUNK = 64 * 1024
    MAX_FAILURES = 5            # in a row, without a run that streamed between
    TIMEOUT = (10.0, 20.0)      # connect, and silence while reading
    # A connection that has streamed evenly for STEADY seconds and falls
    # silent is dead (a phone network that changed mast, a train in a
    # tunnel) and says nothing about it: opened anew after three times the
    # longest silence it has had and SILENCE more, never later than TIMEOUT.
    STEADY = 10.0
    SILENCE = 3.0
    # While the way out is gone - no name, no route, no answer to a connect -
    # nothing reaches the provider, so tries are no bother to it: every
    # second for this long after a stream, before they count as failures.
    NO_NETWORK = 90.0
    RECONNECT = 5.0             # the connect limit after a stream
    BACKOFF = 0.5               # doubled per failure, at most 8 s
    # A connection shorter than this that ended is retried after BACKOFF,
    # not at once, so a provider that hangs up straight away is not hammered.
    SHORT_RUN = 2.0
    # A connection streamed when it brought this much, or went on for
    # SHORT_RUN once the provider answered; less is a failed try. A web
    # page or an error message is a few kilobytes and over: counted as
    # streamed, the failures never added up and it was asked again twice
    # a second.
    GOOD_BYTES = 256 * 1024
    # A connection's first bytes, held back until they show they are no
    # page or message (not_a_stream).
    SNIFF = 1024
    # The dropped connection's last bytes, looked for in the next one's start.
    NEEDLE = 10 * 188
    # How long the next connection's start is held back while they are looked
    # for: the repeat comes at the provider's full speed, so it is quick -
    # counted from its first bytes, not from the connect: a provider that
    # took two seconds to answer left a second for 15 MB, and the run broke.
    # A panel resends up to half a minute (14-17 MB measured at 5 Mbit/s).
    MERGE_BYTES = 64 * 1024 * 1024
    MERGE_SECONDS = 3.0
    # Into the store in blocks: a provider may send the stream in pieces of
    # a few packets, and each append takes the store's lock, writes, and
    # wakes the readers - hundreds of times a second, it fell behind.
    BLOCK = 128 * 1024
    BLOCK_SECONDS = 0.1
    # The most a new connection waits for one to the same provider that was
    # told to stop (``_LEAVING``): closed at once, it is gone in
    # milliseconds - only a program that is slow to end takes longer.
    LEAVE_WAIT = 3.0
    # This many connections that streamed and then dropped within the window
    # is a tug of war: the account's one connection is wanted elsewhere too
    # (another device or app), and the provider takes it from one to give it
    # to the other, over and over.
    CONTEST_DROPS = 3
    CONTEST_WINDOW = 60.0

    def __init__(self, url: str, store: SegmentStore,
                 opener: Callable[..., Any] | None = None,
                 reconnects: bool = True,
                 list_opener: Callable[..., Any] | None = None,
                 ) -> None:
        self.url = url
        self.store = store
        self._open = opener or self._default_open
        #: What reads the address once it turned out to be a list (HLS).
        self._list_opener = list_opener
        # The channel's own headers and keys as it was opened (core/
        # stream_extras.py keeps them by address, so two channels of one
        # list at one address with other keys took each other's): told
        # again before each connection of its own.
        self._extras = self._extras_now(url)
        # False: one connection, and the end of it is the end (an archive's
        # stretch, which a new connection would start again from its top).
        self.reconnects = reconnects
        # The last thing that ended a connection (a recording falls back on
        # it: core/recording.Feed).
        self.last_error: BaseException | None = None
        self._trouble = 0           # why nothing comes (stream_trouble), 0 once it does
        self._heard = time.monotonic()
        self._stop = threading.Event()
        self._resp: Any = None
        self._opening = Opening()
        self._given_up = False      # told that nothing answers (give_up)
        self._gone = False          # its thread is through with the provider
        self._provider = _provider_of(url)
        self._lock = threading.Lock()
        self.state = "connecting"   # streaming / reconnecting / failed / stopped
        # What the provider sent instead of a stream, when that was why it
        # failed ("a web page"): nothing is tried after it.
        self.refused: str | None = None
        self.hls_hint = False
        self.connections = 0
        #: When its last connection was asked for, answered and brought its
        #: first bytes (core/start_times.py).
        self.asked_at: float | None = None
        self.answered_at: float | None = None
        self.first_at: float | None = None
        #: Watched privately (DvrSession.mark_private): what ended a
        #: connection is logged without its words, which may name the address.
        self.private = False
        self.merged = 0             # reconnects that went on in the same run
        #: Told, never gone by here (ui/mw_account_use.py): streams that
        #: were cut off, and tries that failed.
        self.cuts = 0
        self.silences = 0           # streams that went quiet: the network, as likely
        self.failed_tries = 0
        self.renumbered = 0         # ... of them found without the counters
        self._tail = b""            # the current run's last bytes
        self._rejoin: Rejoin | None = None
        self._joined_by = ""
        self._drops: list[float] = []
        self._taken: list[float] = []       # ... of them closed by the provider
        self._recent: deque[bytes] = deque(maxlen=12)   # the run's last blocks
        self._thread = StreamReader(target=self._run, name="dvr-ingest", daemon=True)

    @staticmethod
    def _default_open(url: str, **kw: Any) -> Any:
        from . import decrypt_here, nerd
        src = nerd.source()
        if decrypt_here.ready(url):
            # An encrypted channel: the app's own player decrypts it.
            return decrypt_here.open_stream(src, url)
        return open_for(src, url, **kw)

    @staticmethod
    def _open_source(src: dict | None, url: str, **kw: Any) -> Any:
        # A login in the address is answered as the box asks (Tvheadend
        # wants digest, which requests alone never sends); the Nerd page's
        # user agent, headers and proxy apply as they do for the player -
        # the proxy only while "streams through the proxy too" is on.
        # The source's own route (own DNS, IP version, a pinned
        # certificate) as the app's other requests have it.
        from . import nerd, net_route, stream_extras
        from .http_login import get_with_login
        n = nerd.current()
        # What the playlist says the channel's server wants (its headers,
        # user agent, referrer - core/stream_extras.py), Nerd on or off,
        # with the person's own over them.
        extras = stream_extras.of(url, use=True)
        theirs = extras.header_dict() if extras is not None and extras.http else {}
        if n.on or theirs:
            headers = dict(kw.pop("headers", None) or {})
            if theirs:
                headers.update(theirs)
            mine = n.headers(src)
            own_ua = n.own_user_agent(src)
            if own_ua or "User-Agent" not in theirs:
                mine = {"User-Agent": n.user_agent(src, url), **mine}
            kw["headers"] = stream_extras.merged(mine, headers)
            px = n.proxy(src, url) if n.flag("nerd_proxy_player", True) else ""
            if px:
                kw["proxies"] = {"http": px, "https": px}
            route = net_route.route_for(src, n)
            if route.active:
                from .net_adapter import session_for
                return get_with_login(url, session_for(route).get, **kw)
        return get_with_login(url, **kw)

    @staticmethod
    def _extras_now(url: str) -> Any:
        from . import stream_extras
        return stream_extras.of(url)

    def _own_extras(self) -> None:
        """This channel's extras for its address again, should another
        channel at the same address have been opened since."""
        if self._extras is None:
            return
        from . import stream_extras
        if stream_extras.of(self.url) is not self._extras:
            stream_extras.note(self.url, self._extras)

    def start(self) -> None:
        self._thread.start()

    def _append(self, data: bytes) -> None:
        try:
            self.store.append(data)
        except (OSError, ValueError) as e:
            raise _WriteFailed from e
        self._tail = (self._tail + data)[-self.NEEDLE:]
        self._recent.append(data[-self.BLOCK:])
        self._trouble, self._heard = 0, time.monotonic()

    @property
    def trouble(self) -> int:
        """What is wrong with the provider just now (core/stream_trouble.py), 0 while it streams."""
        if self._trouble or self.state not in ("streaming", "connecting"):
            return self._trouble
        return stream_trouble.SILENT if time.monotonic() - self._heard > stream_trouble.QUIET else 0

    def _overlap_end(self, head: bytearray, start: int) -> int | None:
        """Where the dropped connection's bytes end in *head* (searched from
        *start* on), or None while they are not there: byte for byte first,
        else without the packets' continuity counters (``Rejoin``)."""
        needle = self._tail
        if len(needle) < 188:
            return None
        at = head.find(needle, max(0, start - len(needle)))
        if at >= 0:
            self._joined_by = ""
            return at + len(needle)
        rejoin = self._rejoin
        end = rejoin.find(head) if rejoin is not None else None
        if end is not None:
            self.renumbered += 1
            self._joined_by = " (its packets renumbered)"
        return end

    def _end_run(self) -> None:
        self.store.new_run()
        self._tail = b""
        self._recent.clear()

    @staticmethod
    def _content_type(resp: Any) -> str:
        try:
            return str((getattr(resp, "headers", None) or {}).get("Content-Type") or "")
        except Exception:
            return ""

    def _agent_said(self, resp: Any) -> bool:
        """What *resp*'s status says of the user agent it was asked with
        (core/agent_fallback.py): True when a 403 to the app's own puts the
        server on trial as VLC - ask again at once; a 2xx keeps VLC's."""
        code = getattr(resp, "status_code", None)
        if type(code) is not int:
            return False
        try:
            sent = str(resp.request.headers.get("User-Agent") or "")
        except Exception:
            return False
        if code == 403:
            return agent_fallback.refused(self.url, sent)
        if 200 <= code < 300:
            agent_fallback.answered(self.url, sent)
        return False

    def _checked(self, resp: Any) -> Iterator[bytes]:
        """*resp*'s bytes, its first SNIFF held back until they show they
        are no page or message - else NotAStream."""
        chunks = resp.iter_content(self.CHUNK)
        held = bytearray()
        for chunk in chunks:
            if self._stop.is_set():
                return
            held += chunk
            if len(held) >= self.SNIFF:
                break
        head = bytes(held[:4 * self.SNIFF])
        content_type = self._content_type(resp)
        what = not_a_stream(head, content_type)
        if what:
            raise NotAStream(what, hls=what == "a playlist" and _needs_hls_hint(head, content_type))
        if held:
            yield bytes(held)
        yield from chunks

    def _after_leaving(self) -> None:
        """(this connection's own thread) Those to the same provider that
        were told to stop waited for, LEAVE_WAIT at the most."""
        def clear() -> bool:
            return self._stop.is_set() or not (_LEAVING.get(self._provider, set()) - {self})
        with _LEAVING_LOCK:
            if not _LEAVING_LOCK.wait_for(clear, self.LEAVE_WAIT):
                log.info("DVR ingest: the connection before it is slow to close - "
                         "not waited for longer")

    def _left(self) -> None:
        with _LEAVING_LOCK:
            self._gone = True
            going = _LEAVING.get(self._provider)
            if going is not None:
                going.discard(self)
                if not going:
                    del _LEAVING[self._provider]
            _LEAVING_LOCK.notify_all()

    def _run(self) -> None:
        try:
            self._read()
        except _WriteFailed as e:
            self.last_error = e.__cause__ if isinstance(e.__cause__, Exception) else e
            self.state = "stopped" if self._stop.is_set() else "failed"
            if self.state == "failed":
                log.warning("DVR ingest: writing failed (%s)", type(self.last_error).__name__)
        finally:
            self._left()
            if isinstance(self.store, SegmentStore) and not self._stop.is_set():
                self.store.end_input(failed=self.state == "failed")

    def _read(self) -> None:
        failures = 0
        resume = False      # the run before ended; this one may carry it on
        lost = 0.0          # when the last stream ended
        while not self._stop.is_set():
            got = 0
            interrupted = False
            began = time.monotonic()
            # When the provider answered: how long it streamed is counted
            # from there, not from a slow connect (bytes come in CHUNKs, so
            # the first may only arrive when the connection ends).
            answered: float | None = None
            head: bytearray | None = None
            held_since = began
            block = bytearray()
            ended: dict[int, tuple[int, int]] = {}
            steady, longest, allowed = 0.0, 0.0, self.TIMEOUT[1]
            again = False       # a 403 to the app's user agent: asked as VLC at once
            heard = began
            self._after_leaving()
            if self._stop.is_set():
                break
            began = time.monotonic()
            try:
                self.connections += 1
                self.asked_at, self.answered_at, self.first_at = began, None, None
                self._own_extras()
                with self._opening:
                    resp = simulate.through(self._open, self._stop, url=self.url, stream=True,
                                            timeout=(min(self.TIMEOUT[0], self.RECONNECT), self.TIMEOUT[1])
                                            if resume else self.TIMEOUT,
                                            headers={"User-Agent": agent_fallback.agent(self.url,
                                                                                        USER_AGENT)})
                with self._lock:
                    if self._stop.is_set():
                        resp.close()
                        break
                    self._resp = resp
                again = self._agent_said(resp)
                resp.raise_for_status()
                answered = self.answered_at = time.monotonic()
                self.state = "streaming"
                if resume:
                    head = bytearray()
                    self._rejoin = Rejoin(self._tail)
                    ended = pts_of(b"".join(self._recent))
                block = bytearray()
                flushed = time.monotonic()
                for chunk in self._checked(resp):
                    if self._stop.is_set():
                        break
                    if not chunk:
                        continue
                    got += len(chunk)
                    now = time.monotonic()
                    self.first_at = self.first_at or now
                    if steady:
                        longest = max(longest, now - heard)
                    steady, heard = steady or now, now
                    if now - steady >= self.STEADY and got >= self.GOOD_BYTES:
                        want = min(self.TIMEOUT[1], self.SILENCE + 3 * longest)
                        if abs(want - allowed) > 0.5:
                            _set_silence(resp, want)
                            allowed = want
                    if head is None:
                        block += chunk
                        if (len(block) >= self.BLOCK
                                or now - flushed >= self.BLOCK_SECONDS):
                            self._append(bytes(block))
                            block.clear()
                            flushed = now
                        continue
                    start = len(head)
                    if not head:
                        held_since = time.monotonic()
                    head += chunk
                    end = self._overlap_end(head, start)
                    if end is not None:
                        self.merged += 1
                        log.info("DVR ingest: reconnected in %.1f s - %.1f MB "
                                 "sent again skipped%s, the same run",
                                 time.monotonic() - began, end / 1e6, self._joined_by)
                        rest = bytes(head[end:])
                        head = None
                        self._rejoin = None
                        resume = False
                        self._append(rest)
                    elif (len(head) >= self.MERGE_BYTES or begins_after(head[:self.BLOCK * 2], ended)
                          or time.monotonic() - held_since >= self.MERGE_SECONDS):
                        log.info("DVR ingest: reconnected in %.1f s - not "
                                 "where it left off, a new run",
                                 time.monotonic() - began)
                        self._end_run()
                        resume = False
                        rest = bytes(head)
                        head = None
                        self._append(rest)
                if block:
                    self._append(bytes(block))
                    block.clear()
                if not self._stop.is_set():
                    self._trouble = stream_trouble.DOWN
                    log.info("DVR ingest: the provider ended the stream "
                             "after %.0f s and %.1f MB",
                             time.monotonic() - began, got / 1e6)
            except _WriteFailed:
                raise
            except NotAStream as e:
                self._trouble = stream_trouble.FORMAT
                if self._stop.is_set():
                    pass
                elif self._drops:
                    # The address streamed a moment ago: a message now (a
                    # provider still counting the dropped connection against
                    # the account's limit) is a failed try, as before - the
                    # failures add up, the page is not taken for good.
                    log.info("DVR ingest: the provider sent %s (%s) after a "
                             "stream - a failed try", e,
                             self._content_type(resp) or "no type")
                elif str(e) == "a playlist" and self._list_opener is not None:
                    log.info("DVR ingest: the address answers with a list - read as HLS from here")
                    self._open, self._list_opener = self._list_opener, None
                    again, self._trouble = True, 0
                else:
                    self.hls_hint = e.hls
                    self.refused = str(e)
                    log.info("DVR ingest: the provider sent %s (%s), not a "
                             "stream - given up, not asked again", e,
                             self._content_type(resp) or "no type")
            except Exception as e:
                interrupted = True
                self.last_error = e
                self._trouble = stream_trouble.of(e)
                if not self._stop.is_set():
                    detail = "" if self.private else str(e).strip().replace("\n", " ")[:160]
                    log.info("DVR ingest: %s after %.0f s and %.1f MB%s",
                             type(e).__name__, time.monotonic() - began,
                             got / 1e6, f" ({detail})" if detail else "")
            finally:
                with self._lock:
                    if self._resp is not None:
                        try:
                            self._resp.close()
                        except Exception:
                            pass
                        self._resp = None
            if block and not self._stop.is_set():
                self._append(bytes(block))      # what came before the drop
            if self._stop.is_set():
                break
            if again:
                # Refused as dopeIPTV, never as VLC yet: asked once more now,
                # as VLC - no try counted, no wait (core/agent_fallback.py).
                self.state = "reconnecting"
                continue
            if self.refused:
                if resume:
                    self._end_run()
                self.state = "failed"
                return
            if head is not None:
                # Ended while its start was still being looked through.
                self._end_run()
                resume = False
                self._append(bytes(head))
            if not self.reconnects:
                # Preserve bytes already read, but only a clean EOF can
                # complete a recorder successfully. An explicit stop was
                # handled above. A previous agent fallback is irrelevant.
                self.state = "stopped" if got and not interrupted else "failed"
                return
            streamed = got >= self.GOOD_BYTES or (
                got > 0 and answered is not None
                and time.monotonic() - answered >= self.SHORT_RUN)
            if streamed:
                # Gone on from where it was, or begun anew: either way the
                # next connection may carry this run on.
                failures = 0
                resume = True
                lost = time.monotonic()
                self._drops = [*self._drops[-9:], lost]
                if self._trouble not in (stream_trouble.SILENT, stream_trouble.UNREACHABLE):
                    self._taken = [*self._taken[-9:], lost]
                    self.cuts += 1
                else:
                    self.silences += 1
            elif (interrupted and not got and answered is None and lost
                    and time.monotonic() - lost < self.NO_NETWORK
                    and self._trouble in (stream_trouble.SILENT, stream_trouble.UNREACHABLE)):
                # No way out just now: the run stays open for what follows.
                self.state = "reconnecting"
                self._stop.wait(2 * self.BACKOFF)
                continue
            else:
                failures += 1
                self.failed_tries += 1
                if got:
                    log.info("DVR ingest: %.0f KB and over - no stream, try "
                             "%d of %d", got / 1024, failures, self.MAX_FAILURES)
                if got:
                    # The run is over for whoever reads it; what little
                    # came is one of its own, carried on by nothing.
                    self._end_run()
                    resume = False
            if failures >= self.MAX_FAILURES:
                self.state = "failed"
                log.info("DVR ingest: gave up after %d tries", failures)
                return
            self.state = "reconnecting"
            if streamed and time.monotonic() - began >= self.SHORT_RUN:
                continue            # a long run dropped: straight back
            self._stop.wait(min(8.0, self.BACKOFF * (2 ** failures)))
        self.state = "failed" if self._given_up else "stopped"

    def give_up(self) -> None:
        """Failed now rather than after its tries, the thread ended (any
        thread): whoever knows that nothing answers there any more says so -
        a home server whose program is not running (ui/mw_home_watch.py)."""
        self._given_up = True
        self.stop()

    def stop(self, wait: float = 0.0) -> None:
        """Close the provider connection now (another channel may need the
        account's only one), and let the thread end."""
        with _LEAVING_LOCK:
            self._stop.set()
            if self._thread.is_alive() and not self._gone:
                _LEAVING.setdefault(self._provider, set()).add(self)
            _LEAVING_LOCK.notify_all()      # one still waiting its turn goes too
        self._opening.cut()
        with self._lock:
            resp = self._resp
        if resp is not None:
            _hard_close(resp)
        if wait and self._thread.is_alive():
            self._thread.join(wait)

    @property
    def alive(self) -> bool:
        return self._thread.is_alive()

    def join(self, timeout: float | None = None) -> None:
        """Wait - *timeout* seconds at most - for the thread to end."""
        if self._thread.is_alive():
            self._thread.join(timeout)

    @property
    def contested(self) -> bool:
        """The connection keeps being taken away (see CONTEST_DROPS)."""
        now = time.monotonic()
        return sum(1 for t in self._taken
                   if now - t <= self.CONTEST_WINDOW) >= self.CONTEST_DROPS


def open_for(src: dict | None, url: str, **kw: Any) -> Any:
    """The provider stream *url* of source *src* (its options and kind, as
    core/nerd.set_source keeps them), opened as the player opens it - a DVB
    tuner's channel by the system's dvbv5-zap (core/dvb_tuner.py)."""
    from . import dvb_tuner
    if dvb_tuner.is_tuner(url):
        return dvb_tuner.open_stream(url)
    return Ingest._open_source(src, url, **kw)


def opener_for(src: dict | None) -> Callable[..., Any]:
    """An Ingest opener for source *src* - a channel of a source that is
    not the one on screen (server mode) keeps its own options; an encrypted
    one the app decrypts read by its own player (core/decrypt_here.py)."""
    from . import decrypt_here

    def opener(url: str, **kw: Any) -> Any:
        return open_for(src, url, **kw)
    return decrypt_here.opener(src, opener)


def wait_until(predicate: Callable[[], bool], timeout: float,
               step: float = 0.05) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(step)
    return predicate()
