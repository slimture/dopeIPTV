"""Server mode's restream (services/home_server.py serves it): a live channel
fetched once from the provider and handed to every device on the home
network that watches it - VLC, Kodi, a TV's IPTV app, Plex or Jellyfin
through the HDHomeRun tuner the server plays.

Built on the app-kept rewind buffer's pieces: a channel is a DvrSession -
one provider connection (core/dvr_ingest.py) into a store of short
segments (core/dvr_store.py) - in a DvrPool, and each viewer is a reader of
that store of its own. A viewer joins a few seconds behind live and follows
it; one that falls more than LAG_MAX behind (a slow network, a client that
stopped reading) is dropped: it never holds the others up, and what it may
lag behind is bounded. When the last viewer leaves, the connection stays
GRACE seconds (a client that reconnects, Plex's tuner check) and is let go
then - at once when another channel needs the tuner.

Run inside the window, the pool is the player's own: the app's player and
the restream share a channel's one connection, whichever opened it first
(``app_session``, DvrPool.adopt).

Tuners. A source allows ``limit(source)`` channels at once - the account's
limit when the provider says it, else one, or what the person set - and
the server ``total()`` in all. Everything else that holds a connection to
the source (``others``: the app's own player, recordings, multiview cells,
casts; another device on the account) counts first, and the app's own use
wins: ``make_room`` lets go of the server's channels the app needs, and a
request that would need one more connection than allowed is refused
(Busy) - never opened beyond the limit.

A film or an episode a device plays through server mode (a media server's
.strm file: services/vod_serve.py) holds a connection of its own, counted
here with the channels (``hold``, ``Held``): in ``in_use``, the tuners, the
room a new channel needs and ``make_room`` - one a device watches, never
let go for a scheduled recording (*idle_only*), but for the app's own
viewing as a channel would be.

What happens is told to *on_event* when one is set (the API's event
stream, services/server_events.py): a channel opened or let go, a viewer
joined or left, the tuners in use (``tuners.changed`` with how many there
are) - each with whether the person's own viewing of that channel is
private (``_tell``: a hook that must not block and never raises here; told
under the lock, so in the order it happened).

A paired device's session (the API's, services/server_sessions.py) is a
*kept* viewer: joined between its reads - a read that ends, or falls too
far behind, leaves it where it is - until the session ends. One started in
private viewing (*private*) makes its channel private to its end
(``Channel.private``, set before anything is told of it and held until the
channel is let go): named nowhere - status, events, the log (no address
either) -, its buffer in memory (DvrPool.acquire's *private*; none -
``PrivateUnavailable`` - and no connection is opened). A private viewer
that joins a channel streaming on the disk for others shares it (written
for them anyway; the session is marked private, never kept once let go);
once it alone is left there, the channel moves into memory
(``_settle_private``) - its reads follow (``Channel.moved``) - or ends.
A private viewer is never left alone on a channel written to the disk -
joining one nobody else watches moves it into memory at once, and the
housekeeping looks again every second. The app's own session (its player,
a recording) is never marked private for a device: ``Channel.private``
alone keeps it unnamed, and it is marked only once the app no longer reads
it (``_mark_private``).
A device that changes channel names the viewer it leaves (*replacing*):
room is worked out before anything changes, the new channel opened before
the old one is let go where there is room, and where the old one's
connection must go first it is opened again should the new one fail -
only where there is still room then (``take_back``: another device may
have joined the channel asked for, or the app taken the connection, in
the meanwhile), else that viewer ends; its read waits meanwhile
(``stream``), so the session it names plays on.
What a device plays without the server (a film, catch-up - the desktop
says so: ``hold_direct``) is counted as a connection a device watches:
never let go by ``make_room`` - the device holds it, not the server.

It counts, decides and moves bytes; the HTTP side only asks.

What is only shown - the window's count and its In use now, once a second -
is read without the lock (*wait* False: ``in_use``, ``status``): from who
was there when the lock was last let go (``_Lock``). A device tuning in
holds the lock while its channel is opened and another is closed, which a
busy disk can make seconds of. What decides whether a connection may open
always waits for it.
"""
from __future__ import annotations

import itertools
import secrets
import threading
import time
import traceback
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, TypeGuard

from . import privacy
from .dvr_ingest import NotAStream
from .dvr_pool import DvrPool, NoPrivateBuffer
from .dvr_session import DvrSession, IngestFactory
from .dvr_store import Segment
from .file_watch import FileWatch, Played
from .log import log
from .num import digits

#: The hold the restream puts on a session it reads.
SERVER = "server"
#: Why a request is refused (Busy.reason).
TUNERS, BOX, VPN, NO_DATA = "tuners", "box", "vpn", "no_data"
#: The server is stopping: nothing opens now (the API's 503, never a full account).
STOPPING = "stopping"


class Busy(Exception):
    """No tuner for this request: *reason* one of TUNERS, BOX, VPN,
    NO_DATA, STOPPING; *detail* a short sentence for the log and the
    client. *account*: every connection the account and the server's
    tuners allow is held (the API's ``409 connection_limit``); *whole*:
    it is the server's tuners in all that are full, not the source's
    limit - its holders are every source's."""

    def __init__(self, reason: str, detail: str = "", account: bool = False,
                 whole: bool = False) -> None:
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail or reason
        self.account = account
        self.whole = whole


#: Why a private viewer is refused: no memory out of a disk's reach.
PRIVATE = "private"
#: A viewer's *why* when a channel left to private viewers found no memory.
NO_PRIVATE_MEMORY = "no memory for a private stream"


class _Lock:
    """The restream's lock, reentrant; *done* is called as it is let go of
    for good, still under it."""

    def __init__(self, done: Callable[[], None]) -> None:
        self._lock = threading.RLock()
        self._depth = 0
        self._done = done

    def __enter__(self) -> "_Lock":
        self._lock.acquire()
        self._depth += 1
        return self

    def __exit__(self, *_exc: object) -> None:
        try:
            if self._depth == 1:
                self._done()
        finally:
            self._depth -= 1
            self._lock.release()


class _WouldOpen:
    """``Restreamer._join``'s answer where a connection of its own would be
    opened that the box and the guards were not asked about."""


WOULD_OPEN = _WouldOpen()


class PrivateUnavailable(Busy):
    """A private session's buffer would not be in memory (no memory out of a
    disk's reach on the server): no connection was opened."""

    def __init__(self, detail: str = "no memory out of a disk's reach for a private stream"
                 ) -> None:
        super().__init__(PRIVATE, detail)


@dataclass(eq=False)
class Viewer:
    """One device watching one channel."""

    id: int
    client: str
    channel: "Channel"
    since: float
    sent: int = 0
    gone: bool = False
    why: str = ""
    #: Started in private viewing: its channel private to its end.
    private: bool = False
    #: A session's: joined between its reads, until the session ends.
    kept: bool = False
    #: Who watches - a paired device's name and id - for the full account's
    #: answer; "" for a tuner client.
    device: str = ""
    device_id: str = ""
    # A public, temporary id for this run of channels, never a credential.
    # Only viewers that explicitly joined it give way when it changes.
    broadcast: str = ""
    follow: str = ""
    kind: str = ""


@dataclass(eq=False)
class Resume:
    """Where a session's read goes on (``Restreamer.resume_at``): a segment
    its channel's store keeps for it (``SegmentStore.hold``) and the byte in
    it. ``release`` lets the segment go - once, whoever asks first."""
    store: Any
    seg: Segment
    offset: int
    released: bool = False

    def release(self) -> None:
        if not self.released:
            self.released = True
            self.store.let_go(self.seg)


@dataclass(eq=False)
class Channel:
    key: str
    source: str
    stream: str
    name: str
    url: str
    session: DvrSession
    pool: DvrPool
    opened: float
    viewers: list[Viewer] = field(default_factory=list)
    idle_since: float | None = None
    closed: bool = False
    #: The app's own session was there first (its player watched it).
    joined_app: bool = False
    #: A private viewer joined it: private to its end (named nowhere).
    private: bool = False
    #: Where its viewers went: moved into memory, or opened again.
    moved: "Channel | None" = None
    waiting: list[Viewer] = field(default_factory=list, repr=False)


@dataclass(eq=False)
class Held:
    """A connection a device holds of its own - a film or an episode read
    through server mode (services/vod_serve.py). *close* ends its read from
    any thread (the app's own viewing needs the connection)."""

    id: int
    source: str
    name: str
    client: str
    opened: float
    close: Callable[[], None]
    sent: int = 0
    gone: bool = False
    why: str = ""
    #: Played without the server by a paired device (``hold_direct``): the
    #: device holds the connection - never let go here.
    direct: bool = False
    device: str = ""
    device_id: str = ""
    private: bool = False
    kind: str = ""


class MediaTraffic:
    """Media payload sent to clients since this server started. A single
    counter, with no address, title or device history. Never hold a lock
    across a socket write, or take the pool lock on the streaming path."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sent = 0
        self._active: dict[int, dict[str, Any]] = {}
        #: Which file each device plays, for the server's own window alone.
        self.files = FileWatch()

    def add(self, handler: Any, n: int) -> None:
        with self._lock:
            self._sent += n
            row = self._active.get(id(handler))
            if row is not None:
                row["bytes"] += n

    def sent(self) -> int:
        with self._lock:
            return self._sent

    @contextmanager
    def reading(self, handler: Any, dev: Any, kind: str,
                what: Played | None = None) -> Iterator[None]:
        """File responses outside the tuner pool. No title, path or credentials
        in what ``readers`` tells; *what*, the file, goes to ``files`` alone."""
        key = id(handler)
        row = {"type": kind, "client": str(handler.client_address[0]),
               "device": dev.name, "kind": dev.kind, "bytes": 0, "start": time.monotonic()}
        with self._lock:
            self._active[key] = row
        played = (self.files.begin(dev, row["client"], what)
                  if what is not None and getattr(handler, "command", "GET") == "GET" else None)
        try:
            yield
        finally:
            if played is not None:
                self.files.end(played)
            with self._lock:
                self._active.pop(key, None)

    def readers(self) -> list[dict[str, Any]]:
        with self._lock:
            result = [dict(row) for row in self._active.values()]
        now = time.monotonic()
        for row in result:
            row["since"] = round(now - row.pop("start"))
        return result


def write_media(handler: Any, data: bytes) -> None:
    """Both the paired API and the tuner write complete chunks or raise."""
    handler.wfile.write(data)
    counter = getattr(handler, "media_traffic", None)
    if counter is not None:
        counter.add(handler, len(data))


def channel_key(source: str, stream: str) -> str:
    return f"{source}\x1f{stream}"


def _private(stream: str) -> bool:
    """Whether the person's own viewing of channel *stream* is private
    (core/privacy.py): private viewing on, or a playback that began in it -
    the window keys it by the row's stream id, a number or its text."""
    keys: list[object] = [stream]
    n = digits(stream)
    if n is not None:
        keys.append(n)
    return any(privacy.playback_private("live", k) for k in keys)


def _named(stream: str, name: str) -> str:
    """A channel as a log line may name it (rule 4): "<private>" while the
    person's own viewing of it is private, or anything plays privately
    (privacy.for_log)."""
    return "<private>" if _private(stream) else str(privacy.for_log(name or "a channel"))


def channel_for_log(stream: str, name: str) -> str:
    """A channel as another part of the server names it in the log - the
    rule ``_named`` keeps (the home server's tuner, services/home_server.py)."""
    return _named(stream, name)


def _not_opened(what: str, e: BaseException, private: bool) -> None:
    """A channel's session not had for *e*, said in the log. A disk's or a
    folder's (OSError) by its kind; anything else is a fault to be found -
    its traceback too, and for a private channel its frames alone, never
    the exception's words, which may name its address (rule 4)."""
    if isinstance(e, OSError):
        log.warning("restream: %s (%s)", what, type(e).__name__)
    elif private:
        frames = "".join(traceback.format_tb(e.__traceback__)).rstrip()
        log.warning("restream: %s (%s)\n%s", what, type(e).__name__, frames)
    else:
        log.warning("restream: %s (%s)", what, type(e).__name__, exc_info=e)


def _ended(ch: "Channel") -> bool:
    """*ch*'s connection is gone or given up: closed, frozen, stopped, or
    its provider's connection failed - registered still until let go, but
    nothing for a viewer to join."""
    return ch.closed or not ch.session.streaming or ch.session.state in ("failed", "stopped")


def _alive(session: DvrSession | None) -> TypeGuard[DvrSession]:
    """*session* (the app's own: its player's, a recording's) streams with
    its provider's connection - not closed, frozen, failed nor stopped."""
    return session is not None and session.streaming and \
        session.state not in ("failed", "stopped")


def _label(ch: "Channel") -> str:
    """*ch* as a log line may name it: "<private>" once a device watched it
    privately, else as ``_named``."""
    return "<private>" if ch.private else _named(ch.stream, ch.name)


# -- an adaptive (HLS) channel: copied into MPEG-TS by the app's own player ------------------

def is_hls(url: str) -> bool:
    """An HLS playlist rather than a TS stream (an M3U source's .m3u8, a
    media server's master.m3u8): what a tuner client cannot play as it is."""
    from urllib.parse import urlsplit
    try:
        path = urlsplit(url).path.lower()
    except ValueError:
        return False
    return path.endswith((".m3u8", ".m3u"))


#: Why a channel is not copied: its address could not be handed over other
#: than as it is (NotAStream's words - not asked again).
NO_PRIVATE_WAY = "an address the app could not hand over privately"


def own_opener(src: dict | None) -> Callable[..., Any]:
    """An Ingest opener that has the app's own player read an HLS channel
    and copy its picture and sound, unchanged, into MPEG-TS
    (core/own_stream.py) - with the source's user agent, headers and proxy
    as the player has them (Nerd), through the app's bridge: what the list
    names never lands on this computer or - for a source on the internet -
    the home network. One picture quality, the best."""
    from . import decrypt_here, manifest_pick, own_convert, own_stream, stream_extras

    def opener(url: str, **_kw: Any) -> Any:
        if decrypt_here.ready(url):
            return decrypt_here.open_stream(src, url)
        headers, agent = decrypt_here.headers_of(src, url, stream_extras.of(url))
        try:
            return own_stream.open_copy(src, url, headers, agent, manifest_pick.picker())
        except own_stream.NoWay as e:
            raise NotAStream(NO_PRIVATE_WAY) from e
        except own_convert.Failed as e:
            raise OSError("the app's own player could not begin") from e
    return opener


class Restreamer:
    #: Seconds behind live a viewer may fall before it is dropped.
    LAG_MAX = 20.0
    #: Seconds a channel nobody watches keeps its connection.
    GRACE = 10.0
    #: How long a new viewer waits for the provider's first bytes.
    FIRST_DATA = 25.0
    #: Where a viewer joins: this far behind the newest byte.
    JOIN_LEAD = 3.0
    #: After a reconnect, how long a viewer waits for the next run.
    RUN_WAIT = 15.0
    #: How long a device's join waits for the app's own session of the very
    #: channel the app is opening (``app_coming``): a moment after its
    #: player tunes to it, its buffer is not there yet - asked then, the
    #: device was refused, or given a second connection, for want of it.
    APP_WAIT = 5.0
    APP_POLL = 0.1
    #: Bytes handed to the HTTP side at a time.
    CHUNK = 188 * 1024
    TICK = 1.0

    def __init__(self, pool: Callable[[], DvrPool],
                 limit: Callable[[str], int],
                 total: Callable[[], int],
                 others: Callable[[str], int] | None = None,
                 app_session: Callable[[str, str], DvrSession | None] | None = None,
                 app_coming: Callable[[str, str], bool] | None = None,
                 ingest_for: Callable[[str], IngestFactory | None] | None = None,
                 check: Callable[[str, str, str, list[str]], Busy | None] | None = None,
                 grace: float | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 account_sources: Callable[[str], set[str]] | None = None,
                 before_open: Callable[[str], None] | None = None) -> None:
        # *account_sources*, *limit* and *total* run under the lock: no network or GUI waits.
        # *others*, *app_session*, *app_coming* and *check* may (the
        # window's thread, a box asked over the network) and are asked
        # outside it. *app_coming*: whether the app is opening that channel
        # on a session of its own a device may join (its player tuned to it
        # a moment ago) - a join waits for it, APP_WAIT at the most.
        self._pool = pool
        self._limit = limit
        self._account_sources = account_sources or (lambda source: {source})
        self._total = total
        self._others = others or (lambda _s: 0)
        self._app_session = app_session or (lambda _s, _i: None)
        self._app_coming = app_coming or (lambda _s, _i: False)
        self._ingest_for = ingest_for or (lambda _s: None)
        self._check = check
        #: Told, outside the lock, of a source a connection of the server's
        #: own is about to be opened to (a channel no one streams yet, a
        #: file a device reads): the host lets what gives way go first (a
        #: download). Never in the way: what it raises is passed over.
        self._before_open = before_open
        self.grace = self.GRACE if grace is None else grace
        self._clock = clock
        self._lock = _Lock(self._picture)
        self._channels: dict[str, Channel] = {}
        self._held: dict[int, Held] = {}
        #: Each channel with who watches it, and what devices hold, as the
        #: lock was last let go: replaced whole, never changed.
        self._seen: tuple[tuple[tuple[Channel, tuple[Viewer, ...]], ...], tuple[Held, ...]] = ((), ())
        self._pools: set[Any] = set()
        self._ids = itertools.count(1)
        self._epoch = 0
        self._closed = False
        self._stop = threading.Event()
        #: Told what happens (``_tell``): (kind, what) - None, nothing told.
        self.on_event: Callable[[str, dict[str, Any]], None] | None = None
        #: Told that who watches may have changed, under the lock: it only
        #: notes it, and asks ``status`` later (ui/mw_serving.py).
        self.on_watch: Callable[[], None] | None = None
        self._thread = threading.Thread(target=self._tick, name="restream", daemon=True)
        self._thread.start()

    def _picture(self) -> None:
        """(under the lock) What the next readers without it see."""
        self._seen = (tuple((ch, tuple(ch.viewers)) for ch in self._channels.values()),
                      tuple(self._held.values()))

    def _tell(self, kind: str, ch: Channel | None = None, hidden: bool | None = None,
              **more: Any) -> None:
        """(under the lock) *kind* told to ``on_event``: the channel, whether
        the person's own viewing of it is private (named to nobody then),
        its viewers and the connections in use - the tuners in all only with
        ``tuners.changed`` (``total`` is the host's to work out: not asked
        on every join and leave). Never raises."""
        watch = self.on_watch
        if watch is not None:
            try:
                watch()
            except Exception as e:  # noqa: BLE001 - never in a stream's way
                log.debug("restream: a change not told: %s", e)
        hook = self.on_event
        if hook is None:
            return
        what: dict[str, Any] = {"in_use": self._count()}
        if kind == "tuners.changed":
            what["total"] = self._total()
        if ch is not None:
            private = self._hidden(ch) if hidden is None else hidden
            what.update(source=ch.source, viewers=len(ch.viewers), private=private)
            if not private:
                # A private channel's stream and name are not even handed on.
                what.update(stream=ch.stream, name=ch.name)
        what.update(more)
        try:
            hook(kind, what)
        except Exception as e:  # noqa: BLE001 - never in a stream's way
            log.debug("restream: an event not told: %s", e)

    # -- what holds a connection -------------------------------------------------

    def _app_uses(self, ch: Channel) -> bool:
        """The app itself reads *ch*'s session (its player, a recording, a
        cast): the connection is the app's, counted in *others*."""
        s = ch.session
        return s is ch.pool.active or not s.held_only_by(SERVER)

    def _hidden(self, ch: Channel) -> bool:
        """Whether *ch* is named to nobody: a device watched it privately, or
        the person's own viewing of it here is private."""
        return ch.private or (self._app_uses(ch) and _private(ch.stream))

    def _own(self, source: str | None = None) -> list[Channel]:
        """The server's channels with a connection of their own on
        *source*'s account, or all accounts."""
        group = self._account_sources(source) if source is not None else None
        return [ch for ch in self._channels.values()
                if not ch.closed and ch.session.streaming
                and (group is None or ch.source in group) and not self._app_uses(ch)]

    def _helds(self, source: str | None = None) -> list[Held]:
        """The connections devices hold on *source*'s account, or all accounts."""
        group = self._account_sources(source) if source is not None else None
        return [h for h in self._held.values()
                if not h.gone and (group is None or h.source in group)]

    def _count(self, source: str | None = None) -> int:
        """The server's own connections: its channels and what devices hold."""
        return len(self._own(source)) + len(self._helds(source))

    def in_use(self, source: str | None = None, wait: bool = True) -> int:
        """The server's own connections (to *source*, else to every one).
        *wait* False: to show, never to decide by - the lock not waited for."""
        # The window adds the sources on an account itself.
        if not wait:
            channels, helds = self._seen
            return (sum((source is None or ch.source == source) and not ch.closed
                        and ch.session.streaming and not self._app_uses(ch) for ch, _v in channels)
                    + sum((source is None or h.source == source) and not h.gone for h in helds))
        with self._lock:
            if source is None:
                return self._count()
            return (sum(ch.source == source for ch in self._own())
                    + sum(h.source == source for h in self._helds()))

    def recording_turn(self, sources: set[str]) -> bool:
        """Invalidate admissions that counted the app before a recorder claimed
        its slot. Subsequent admissions see the recorder through _others."""
        with self._lock:
            if not sources or self._closed or any(self._count(pid) for pid in sources):
                return False
            self._epoch += 1
            return True

    def account_in_use(self, source: str) -> int:
        """All the server's connections sharing this source's allowance."""
        with self._lock:
            return self._count(source)

    def urls(self, source: str) -> list[str]:
        """The provider addresses the server's own connections to *source*
        read (a box's tuners are asked about them)."""
        with self._lock:
            return [ch.url for ch in self._own(source)]

    def session_of(self, source: str, stream: str) -> DvrSession | None:
        """The session the server streams *stream* of *source* from, while
        it streams: the person tuning to it takes no connection of its own."""
        with self._lock:
            ch = self._channels.get(channel_key(source, stream))
            if ch is None or _ended(ch):
                return None             # never one whose provider's connection gave up
            return ch.session

    # -- a viewer ------------------------------------------------------------------

    def watch(self, source: str, stream: str, url: str, client: str,
              name: str = "", private: bool = False, kept: bool = False,
              device: str = "", device_id: str = "",
              replacing: Viewer | None = None, follow: str = "") -> Viewer:
        """A viewer for channel *stream* of *source* (provider address
        *url*): on its channel's connection when it has one, else on a new
        one - Busy when that would be one too many (``account``), and
        PrivateUnavailable for a *private* one with no memory for it.
        *kept*: a session's (stays joined between reads); *device*,
        *device_id*: who. *replacing*: the viewer of the same device it
        takes the place of - left by the caller once this one is there;
        where its connection had to go first it is off its channel already,
        or - the new one refused - on its channel again. With *follow*,
        join only what is already streaming, never open a connection."""
        key = channel_key(source, stream)
        # Offline mode: a channel on the internet is not opened at all - no
        # connection tried and retried for every device that asks.
        from . import offline
        if offline.stream_refusal(url):
            raise Busy(NO_DATA, "offline mode is on")
        for _attempt in range(3):
            with self._lock:
                if self._closed:
                    raise Busy(STOPPING, "the server is stopping")
                epoch = self._epoch
                ch = self._channels.get(key)
                # One whose provider's connection gave up is no channel to
                # join: the box and the app's own session asked as for none.
                need_new = ch is None or _ended(ch)
                own = self._own(source) if need_new and self._check else []
                urls = [c.url for c in own]
                spare = self._spare(replacing) if own else None
                idle = [c for c in own if not c.viewers]
            others = self._others(source)
            app = self._app_session(source, stream) if need_new else None
            alive = _alive(app)
            if need_new and not alive:
                app, alive = self._await_app(source, stream, app)
            if need_new and not alive and not follow:
                self._opening(source)
            checked = release = False
            refused = None
            if need_new and not alive and not follow and self._check is not None:
                refused = self._check(source, stream, url, urls)
                if (refused is not None and refused.reason == BOX
                        and (spare in own or idle)):
                    # Only a switch that actually releases these tuners may
                    # use this verdict. Recheck ownership after the network wait.
                    remaining = [c.url for c in own if c is not spare and c not in idle]
                    refused = self._check(source, stream, url, remaining)
                    release = True
                checked = True
            with self._lock:
                if self._closed:
                    raise Busy(STOPPING, "the server is stopping")
                if self._epoch != epoch:
                    continue            # the app took a connection meanwhile: counted again
                if checked:
                    own = self._own(source)
                    if urls != [c.url for c in own]:
                        continue
                    if release and (self._spare(replacing) is not spare
                                    or any(c not in own or c.viewers for c in idle)):
                        continue
                    if refused is not None:
                        raise refused
                v = self._join(key, source, stream, url, client, name, others, app,
                               private, kept, device, device_id, replacing,
                               checked=checked or self._check is None, follow=follow,
                               tuner_release=idle if release else None)
                if isinstance(v, _WouldOpen):
                    # What it was to join went between the locks (its device
                    # let go at once, its grace ran out, a change took its
                    # connection, it failed; the app's session ended): a new
                    # connection is asked of the box and the guards first.
                    continue
                if v is None:
                    whole = self._count() + 1 > max(0, self._total())
                    break
                return v
        else:
            # Three tries, none counted: never said as a full account.
            raise Busy(TUNERS, "its connections could not be counted")
        raise Busy(TUNERS, "all tuners in use", account=True, whole=whole)

    def watched_by(self, client: str) -> bool:
        """Whether something at address *client* watches a channel now."""
        with self._lock:
            return any(v.client == client for ch in self._channels.values() for v in ch.viewers)

    def _opening(self, source: str) -> None:
        """(outside the lock) ``before_open`` told of *source*; never raises."""
        hook = self._before_open
        if hook is None:
            return
        try:
            hook(source)
        except Exception as e:  # noqa: BLE001 - never in a stream's way
            log.debug("restream: the host not told of a connection to come (%s)",
                      type(e).__name__)

    def _await_app(self, source: str, stream: str, app: DvrSession | None
                   ) -> tuple[DvrSession | None, bool]:
        """(outside the lock) The app's own session of *stream* of *source*
        when the app is opening it (``app_coming``): waited for, APP_WAIT at
        the most - so a device asking for the channel the window just tuned
        to joins its connection, never refused or given one of its own for
        the moment between. *app* as it was else. (the session, whether it
        streams)."""
        try:
            if not self._app_coming(source, stream):
                return app, False
        except Exception as e:  # noqa: BLE001 - not known: asked as before
            log.debug("restream: whether the app opens the channel not known: %s", e)
            return app, False
        until = time.monotonic() + self.APP_WAIT
        while time.monotonic() < until and not self._closed:
            time.sleep(self.APP_POLL)
            try:
                app = self._app_session(source, stream)
                if _alive(app):
                    log.info("restream: a device waited for the app's own connection of the "
                             "channel it opens, and joins it")
                    return app, True
                if not self._app_coming(source, stream):
                    break
            except Exception as e:  # noqa: BLE001 - asked as before
                log.debug("restream: the app's own session not known: %s", e)
                break
        return app, False

    def _join(self, key: str, source: str, stream: str, url: str, client: str,
              name: str, others: int, app: DvrSession | None, private: bool = False,
              kept: bool = False, device: str = "", device_id: str = "",
              replacing: Viewer | None = None, checked: bool = True, follow: str = "",
              tuner_release: list[Channel] | None = None
              ) -> Viewer | _WouldOpen | None:
        """(under the lock) A viewer of *key*. *checked*: the box and the
        guards were asked - else a connection of its own is not opened here
        (``WOULD_OPEN``: the caller asks them, then comes back)."""
        ch = self._channels.get(key)
        if ch is not None and _ended(ch):
            self._drop(ch, "its connection ended")
            ch = None
        if follow:
            # Recheck under the same lock as the join. A channel can end
            # between the status request and the click, even with room left.
            if follow == "host":
                available = (self._app_uses(ch) if ch is not None
                             else _alive(app) and not _private(stream))
            else:
                available = ch is not None and any(
                    v is not replacing and (follow == "live" or v.broadcast == follow)
                    for v in ch.viewers)
            if not available or (ch is not None and self._hidden(ch)):
                raise Busy(NO_DATA, "that broadcast has ended")
        if ch is None and _alive(app):
            ch = self._app_channel(key, source, stream, name, url, app, private)
        if ch is None:
            if follow:
                raise Busy(NO_DATA, "that broadcast has ended")
            if not checked:
                return WOULD_OPEN
            pool = self._pool()
            said = pool.refusing("srv:" + key)
            if said is not None:
                # Its provider sent a page or a message a moment ago: asked
                # again for nobody - nor the channel this device leaves let
                # go of for it, only to be opened again.
                raise Busy(NO_DATA, f"the provider sent {said}, not a stream")
            spare = self._spare(replacing)
            if tuner_release:
                for idle in tuner_release:
                    self._drop(idle, "another channel took its tuner")
            if ((spare is not None and (len(spare.viewers) > 1 or tuner_release is not None))
                    or not self._room_for(source, others)):
                if spare is None:
                    return None
                # The connection the device leaves goes first: the only way
                # there is room. Opened again should the new one fail.
                assert replacing is not None
                spare.viewers.remove(replacing)
                spare.waiting, spare.viewers = spare.viewers, []
                self._drop(spare, "its device changed channel")
                if not self._room_for(source, others):
                    self._reopen(spare, replacing)
                    return None
            else:
                spare = None
            pool.shared = True
            self._pools.add(pool)
            try:
                session = pool.acquire(url, "srv:" + key, SERVER, self._ingest_for(source),
                                       source=source, private=private)
            except NoPrivateBuffer as e:
                if spare is not None and replacing is not None:
                    self._reopen(spare, replacing)
                raise PrivateUnavailable() from e
            except NotAStream as e:
                if spare is not None and replacing is not None:
                    self._reopen(spare, replacing)
                raise Busy(NO_DATA, f"the provider sent {e}, not a stream") from None
            except Exception as e:  # noqa: BLE001 - a disk, a folder: no channel
                _not_opened("a channel not opened", e, private)
                if spare is not None and replacing is not None:
                    self._reopen(spare, replacing)
                raise Busy(NO_DATA, "the channel could not be opened on the server") from None
            ch = Channel(key, source, stream, name, url, session, pool, self._clock(),
                         private=private)
            self._channels[key] = ch
            log.info("restream: %s opened%s - %d of %d tuner(s) in use", _label(ch),
                     "" if private else f" ({privacy.url_for_log(url)})", self._count(),
                     self._total())
            self._tell("channel.started", ch)
            self._tell("tuners.changed")
        elif private and not ch.private:
            # Private to its end - set before anything more is told of it.
            ch.private = True
            self._mark_private(ch)
        v = Viewer(next(self._ids), client, ch, self._clock(), private=private, kept=kept,
                   device=device, device_id=device_id, follow=follow)
        if kept and device_id and not follow and not private:
            v.broadcast = (replacing.broadcast if replacing is not None and not replacing.gone
                           and replacing.channel.source == source else "") or secrets.token_hex(12)
        ch.viewers.append(v)
        ch.idle_since = None
        self._tell("viewer.joined", ch)
        if private:
            # Alone on a channel written to the disk (one in its grace): into
            # memory at once, or not at all - a want of memory said as such,
            # anything else (a provider's page, a disk) as the channel's own.
            self._settle_private(ch)
            if v.gone:
                if v.why == NO_PRIVATE_MEMORY:
                    raise PrivateUnavailable()
                raise Busy(NO_DATA, v.why or "the channel could not be opened on the server")
        return v

    def _app_channel(self, key: str, source: str, stream: str, name: str, url: str,
                     app: DvrSession, private: bool) -> Channel:
        """(under the lock) A channel on the app's own session *app* - its
        player's, a recording's: no connection of the server's."""
        self._make_way(key)
        app.hold(SERVER)
        # Never marked private: the app reads it too (its player, a
        # recording) - Channel.private alone keeps it unnamed.
        ch = Channel(key, source, stream, name, url, app, self._pool(), self._clock(),
                     joined_app=True, private=private)
        self._channels[key] = ch
        log.info("restream: %s joins the app's own connection", _label(ch))
        self._tell("channel.started", ch)
        return ch

    def _put_back_on(self, old: Channel, ch: Channel, v: Viewer) -> None:
        """(under the lock) *v*, off *old* for a refused change, on *ch* -
        the same channel, live again meanwhile (another device joined it,
        or the app plays it): no connection more."""
        old.viewers.clear()
        v.channel = ch
        ch.viewers.append(v)
        ch.idle_since = None
        old.moved = ch
        self._restore_followers(old, ch)
        if v.private and not ch.private:
            # Private to its end - set before anything more is said of it.
            ch.private = True
            self._mark_private(ch)
        log.info("restream: %s back on its channel - the one asked for instead was refused",
                 _label(ch))
        self._tell("viewer.joined", ch)
        if v.private:
            self._settle_private(ch)

    def _mark_private(self, ch: Channel) -> None:
        """(under the lock) *ch*'s session marked private - never kept once
        let go - unless the app reads it too: its player's or a recording's
        history is the app's own (Channel.private keeps it unnamed)."""
        s = ch.session
        if ch.private and not ch.closed and not s.device_private and not self._app_uses(ch):
            s.mark_device_private()

    def _spare(self, replacing: Viewer | None) -> Channel | None:
        """A replaceable connection. An independent viewer never gives way."""
        if replacing is None or replacing.gone:
            return None
        ch = replacing.channel
        if ch.closed or replacing not in ch.viewers or self._app_uses(ch) \
                or ch not in self._own():
            return None
        if any(v is not replacing and (not replacing.broadcast or v.follow != replacing.broadcast)
               for v in ch.viewers):
            return None
        return ch

    @staticmethod
    def _restore_followers(old: Channel, ch: Channel) -> None:
        # Refused zap. Resume only on the original channel. On success
        # followers must resolve and approve the new row on their own device.
        for follower in old.waiting:
            if not follower.gone:
                follower.channel = ch
                ch.viewers.append(follower)
        old.waiting.clear()

    def _reopen(self, old: Channel, v: Viewer) -> None:
        """(under the lock) *old*, let go so another channel could be
        opened, opened again with viewer *v* on it - the other could not
        be. Its connection is the one just freed; a provider that will not
        send now ends *v*."""
        # One of its key whose connection failed meanwhile goes first - its
        # session is the one the pool would hand back.
        self._make_way(old.key)
        try:
            session = old.pool.acquire(old.url, "srv:" + old.key, SERVER,
                                       self._ingest_for(old.source), source=old.source,
                                       private=old.private)
        except Exception as e:  # noqa: BLE001 - NotAStream, NoPrivateBuffer, a disk's error
            if not isinstance(e, (NotAStream, NoPrivateBuffer)):
                _not_opened("a channel not opened again", e, old.private)
            v.gone = True
            v.why = v.why or "its channel could not be opened again"
            return
        ch = Channel(old.key, old.source, old.stream, old.name, old.url, session, old.pool,
                     self._clock(), private=old.private)
        self._channels[old.key] = ch
        ch.viewers.append(v)
        v.channel = ch
        old.moved = ch
        self._restore_followers(old, ch)
        log.info("restream: %s opened again - the channel asked for instead was refused",
                 _label(ch))
        self._tell("channel.started", ch)
        self._tell("tuners.changed")

    def viewer_gone(self, v: Viewer) -> bool:
        """Whether *v* has ended (read under the lock: a channel change
        moves a viewer from one channel to another)."""
        with self._lock:
            return v.gone

    def hidden(self, v: Viewer) -> bool:
        """Whether *v*'s channel is named to nobody now (``_hidden``): a
        device watches it privately, or the person's own viewing of it here
        is private - nothing is then said of who else reads it."""
        with self._lock:
            return self._hidden(v.channel)

    def first_data(self, v: Viewer, timeout: float | None = None) -> bool:
        """Whether *v*'s channel sends its first bytes within *timeout*
        (FIRST_DATA): False as soon as its provider sent something else (a
        page, a message), its connection ended or *v* left - *v.why* then
        says why. Asked before a session's device is told the channel
        plays, so a refused change of channel leaves it on the old one."""
        deadline = time.monotonic() + (self.FIRST_DATA if timeout is None else timeout)
        while True:
            with self._lock:
                ch = v.channel
                ended = v.gone or ch.closed
            if ended:
                v.why = v.why or "its channel ended"
                return False
            session = ch.session
            left = deadline - time.monotonic()
            if session.store.wait_for_data(max(0.0, min(0.25, left))):
                return True
            refused = session.refused
            if refused:
                v.why = f"the provider sent {refused}, not a stream"
                return False
            if not session.streaming:
                v.why = v.why or "its connection ended"
                return False
            if left <= 0:
                v.why = v.why or "no picture from the provider"
                return False

    def take_back(self, v: Viewer) -> bool:
        """*v*, the viewer a refused change of channel was to replace, back
        on its own channel: where its connection went first to make room it
        is opened again - only where there is room for it now. The wait for
        the refused one's first bytes held no lock: another device may have
        joined that channel, or the app taken the connection it freed, and
        the old one is then not opened beside them - *v* ends, and says why.
        Whether *v* plays on. A channel of the same key live again meanwhile
        - another device tuned to it, the app plays it - takes *v* back with
        no connection more; a new one asks the box's tuners again first
        (``_check``); counting that cannot be done is no room."""
        why = "its connections could not be counted"   # three tries, none counted
        for _attempt in range(3):
            with self._lock:
                if v.gone:
                    return False
                ch = v.channel
                if not ch.closed and v in ch.viewers:
                    return True
                if not ch.closed or ch.moved is not None:
                    return not v.gone
                epoch = self._epoch
                live = self._live_channel(ch)
                urls = [c.url for c in self._own(ch.source)]
            app = None
            others = 0
            # Counted for a connection of its own: what else holds one on its
            # source and the box's tuners. Not while it is to join a channel
            # live again or the app's own session - none more is opened then.
            counted = False
            if live is None:
                try:
                    app = self._app_session(ch.source, ch.stream)
                    if not _alive(app):
                        app = None
                    if app is None:
                        others = self._others(ch.source)
                        if self._check is not None \
                                and self._check(ch.source, ch.stream, ch.url, urls) is not None:
                            why = "the box has no tuner free for it"
                            break
                        counted = True
                except Exception as e:  # noqa: BLE001 - not counted: no room
                    log.info("restream: the channel to go back to not counted (%s)",
                             type(e).__name__)
                    why = "its connections could not be counted"
                    break
            with self._lock:
                if self._epoch != epoch:
                    continue            # the app took a connection meanwhile: counted again
                if counted and self._check and urls != [c.url for c in self._own(ch.source)]:
                    continue
                if v.gone or v.channel is not ch or ch.moved is not None:
                    return not v.gone
                if self._closed:
                    break
                live = self._live_channel(ch)
                if live is not None:
                    self._put_back_on(ch, live, v)
                    return not v.gone
                if _alive(app):
                    joined = self._app_channel(ch.key, ch.source, ch.stream, ch.name, ch.url,
                                               app, ch.private)
                    self._put_back_on(ch, joined, v)
                    return not v.gone
                if not counted:
                    # What it was to join is gone between the locks: counted
                    # afresh (the box asked too) before a connection is opened.
                    continue
                # One of its key whose provider's connection failed meanwhile
                # (another device opened it in the gap) holds no connection:
                # let go before the room is counted, never counted as a tuner.
                self._make_way(ch.key)
                if not self._room_for(ch.source, others):
                    why = "no room left to open its channel again"
                    break
                ch.viewers.clear()
                self._reopen(ch, v)
                return not v.gone
        with self._lock:
            if not v.gone:
                v.gone = True
                v.why = v.why or why
            return False

    def _live_channel(self, ch: Channel) -> Channel | None:
        """(under the lock) The channel of *ch*'s key that streams now, when
        it is not *ch* itself."""
        live = self._channels.get(ch.key)
        if live is None or live is ch or _ended(live):
            return None
        return live

    def _make_way(self, key: str) -> None:
        """(under the lock) A channel of *key* still registered - its
        connection failed, not let go yet - dropped before another of the
        key takes its place: never overwritten while it holds a connection
        and viewers."""
        stale = self._channels.get(key)
        if stale is not None and not stale.closed:
            self._drop(stale, "its connection ended")

    def _settle_private(self, ch: Channel) -> None:
        """(under the lock) A channel a private viewer joined while it
        streamed on the disk for others, now watched by private viewers
        alone: what follows would be written to the disk for them alone -
        so it moves into memory (its viewers with it), or ends."""
        if (ch.closed or not ch.private or not ch.viewers or ch.session.memory_cap
                or self._app_uses(ch) or not all(v.private for v in ch.viewers)):
            return
        self._mark_private(ch)          # its disk part never kept once let go
        viewers = list(ch.viewers)
        ch.viewers.clear()
        self._drop(ch, "only private viewers left - moved into memory")
        try:
            session = ch.pool.acquire(ch.url, "srv:" + ch.key, SERVER,
                                      self._ingest_for(ch.source), source=ch.source,
                                      private=True)
        except Exception as e:  # noqa: BLE001 - NoPrivateBuffer, NotAStream, a disk's error
            if isinstance(e, NoPrivateBuffer):
                why = NO_PRIVATE_MEMORY
                log.info("restream: <private> ended - no memory out of a disk's reach for it")
            elif isinstance(e, NotAStream):
                why = f"the provider sent {e}, not a stream"
                log.info("restream: <private> ended - its provider sent no stream")
            else:
                why = "it could not be moved into memory"
                _not_opened("<private> not moved into memory - ended", e, True)
            for v in viewers:
                v.gone = True
                v.why = v.why or why
            return
        new = Channel(ch.key, ch.source, ch.stream, ch.name, ch.url, session, ch.pool,
                      self._clock(), private=True)
        self._channels[ch.key] = new
        for v in viewers:
            v.channel = new
            new.viewers.append(v)
        ch.moved = new
        log.info("restream: <private> moved into memory")
        self._tell("channel.started", new)
        self._tell("tuners.changed")

    def _room_for(self, source: str, others: int, replacing: Held | None = None) -> bool:
        """Room for one more connection to *source*: within its limit next
        to everything else on it, and within the server's tuners. Channels
        nobody watches give way first. *replacing*: a hold the new one
        takes the place of - its connection is the new one's, not one more."""
        mine = int(replacing is not None and self._held.get(replacing.id) is replacing)
        same = mine if replacing is not None and replacing.source in self._account_sources(source) else 0

        def fits() -> bool:
            return (others + self._count(source) + 1 - same <= max(0, self._limit(source))
                    and self._count() + 1 - mine <= max(0, self._total()))
        if fits():
            return True
        idle = sorted((ch for ch in self._own() if not ch.viewers),
                      key=lambda c: c.idle_since or 0.0)
        for ch in idle:
            self._drop(ch, "another channel took its tuner")
            if fits():
                return True
        return False

    # -- a connection a device holds of its own (a film, an episode) ---------------------

    def hold(self, source: str, name: str, client: str,
             close: Callable[[], None], device: str = "", device_id: str = "",
             private: bool = False, replacing: Held | None = None) -> Held:
        """One more connection to *source* for a device (a film or an
        episode it reads through server mode: a .strm file's read, an API
        session's file - services/server_sessions.py) - counted as a channel
        is: Busy when it would be one too many (as a full account, *whole*
        when the server's tuners in all are; never counted, not one).
        *close* ends its read; the app's own viewing may let it go
        (``make_room``). *device*, *device_id*: whose; *private*: named to
        nobody (no name kept). *replacing*: the device's own hold this one
        takes the place of - its connection is the new one's, not one
        more."""
        whole = False
        if replacing is None:
            self._opening(source)
        for _attempt in range(3):
            with self._lock:
                if self._closed:
                    raise Busy(STOPPING, "the server is stopping")
                epoch = self._epoch
            others = self._others(source)
            with self._lock:
                if self._closed:
                    raise Busy(STOPPING, "the server is stopping")
                if self._epoch != epoch:
                    continue            # the app took a connection meanwhile
                if not self._room_for(source, others, replacing):
                    whole = self._count() + 1 > max(0, self._total())
                    break
                self._epoch += 1
                h = Held(next(self._ids), source, "" if private else name, client,
                         self._clock(), close, device=device, device_id=device_id,
                         private=private)
                self._held[h.id] = h
                log.info("restream: a device reads %s - %d of %d tuner(s) in use",
                         "<private>" if private else privacy.for_log(name or "a title"),
                         self._count(), self._total())
                self._tell("tuners.changed")
                return h
        else:
            # Three tries, none counted: never said as a full account.
            raise Busy(TUNERS, "its connections could not be counted")
        raise Busy(TUNERS, "all tuners in use", account=True, whole=whole)

    def hold_direct(self, source: str, client: str, device: str, device_id: str,
                    private: bool = False, if_room: bool = False,
                    replacing: Held | None = None) -> Held:
        """A paired device plays something of *source* without the server
        (a film, catch-up, an external player - section 9.3): counted as a
        connection a device watches and never let go here. Channels nobody
        watches give way to it, as to any. Without *if_room* never refused -
        it plays anyway, the device asked its person first; with it, held
        only if there is room, decided under the one lock that counts every
        connection (``Busy`` as a full account otherwise: nothing held), so
        no device's open between a count and a hold goes unseen. *replacing*:
        the device's own hold this one takes the place of."""
        for _attempt in range(3):
            with self._lock:
                if self._closed:
                    raise Busy(STOPPING, "the server is stopping")
                epoch = self._epoch
            others = self._others(source)
            with self._lock:
                if self._closed:
                    raise Busy(STOPPING, "the server is stopping")
                if if_room and self._epoch != epoch:
                    continue            # a connection was taken meanwhile: counted again
                room = self._room_for(source, others, replacing)
                if if_room and not room:
                    whole = self._count() + 1 > max(0, self._total())
                    raise Busy(TUNERS, "all tuners in use", account=True, whole=whole)
                self._epoch += 1
                h = Held(next(self._ids), source, "", client, self._clock(), lambda: None,
                         direct=True, device=device, device_id=device_id, private=private)
                self._held[h.id] = h
                log.info("restream: a device plays something without the server - %d of %d "
                         "tuner(s) in use", self._count(), self._total())
                self._tell("tuners.changed")
                return h
        # Three tries, none counted: never said as a full account.
        raise Busy(TUNERS, "its connections could not be counted")

    def let_go_of(self, h: Held) -> None:
        """*h* read to its end, or its device gone."""
        with self._lock:
            h.gone = True
            if self._held.pop(h.id, None) is not None:
                if h.direct:
                    log.info("restream: a device stopped playing without the server after "
                             "%.0f s", self._clock() - h.opened)
                else:
                    log.info("restream: a device stopped reading %s after %.0f s, %.1f MB%s",
                             privacy.for_log(h.name or "a title"), self._clock() - h.opened,
                             h.sent / 1e6, f" ({h.why})" if h.why else "")
                self._tell("tuners.changed")

    def _end_held(self, h: Held, why: str) -> None:
        """(under the lock) *h* ended for *why*: its read closed."""
        h.gone = True
        h.why = h.why or why
        if self._held.pop(h.id, None) is not None:
            self._tell("tuners.changed")
        try:
            h.close()
        except Exception as e:
            log.debug("restream: a held read not closed: %s", e)

    def leave(self, v: Viewer, at_once: bool = False) -> None:
        """*v* is done. *at_once*: its channel, nobody else watching it, let
        go now rather than after the grace (its device changed channel, or
        hands the stream to a connection of its own)."""
        with self._lock:
            v.gone = True
            ch = v.channel
            if ch.closed and v.broadcast:
                for follower in ch.waiting:
                    follower.gone = True
                ch.waiting.clear()
            if v in ch.viewers:
                ch.viewers.remove(v)
                log.info("restream: a viewer left %s after %.0f s, %.1f MB%s",
                         _label(ch), self._clock() - v.since, v.sent / 1e6,
                         f" ({v.why})" if v.why else "")
                self._tell("viewer.left", ch)
            if not ch.viewers and not ch.closed and at_once and not self._app_uses(ch):
                self._drop(ch, "its device let go of it")
                return
            if not ch.viewers and ch.idle_since is None:
                ch.idle_since = self._clock()
            self._settle_private(ch)

    def resume_at(self, v: Viewer, store: Any, seq: int, offset: int) -> Resume | None:
        """Byte *offset* of segment *seq* in *store* kept for viewer *v* to
        go on from (``stream``'s *at*): only while it is its channel's store
        still, the segment held there, the byte in it and not too far behind
        live to be read (``LAG_MAX``) - else None, and the read starts at
        live."""
        ch = v.channel
        if v.gone or ch is None or ch.closed or ch.session.store is not store:
            return None
        seg = store.hold(seq)
        if seg is None:
            return None
        newest = store.newest()
        if not 0 <= offset <= seg.size \
                or (newest is not None and newest.t1 - seg.t0 > self.LAG_MAX):
            store.let_go(seg)
            return None
        return Resume(store, seg, offset)

    def stream(self, v: Viewer, stop: Callable[[], bool] | None = None,
               at: Resume | None = None,
               on_segment: Callable[[Any, Segment, int], None] | None = None
               ) -> Iterator[bytes]:
        """*v*'s bytes, from a few seconds behind live on - or from *at*
        (``resume_at``) -, until it leaves, falls too far behind, its
        channel ends or *stop* says so. *on_segment* hears of each segment
        as reading moves onto it - its store, the segment and the byte it
        starts from. A viewer that is not *kept* leaves when the generator
        is done (or closed); a kept one stays where it is. A channel that
        moved (into memory, or opened again) is followed, from live."""
        try:
            first = at
            while True:
                ch = v.channel
                yield from self._read(v, ch, stop, first, on_segment)
                first = None
                if v.kept:
                    self._await_back(v, ch, stop)
                if v.gone or (stop is not None and stop()) or v.channel is ch \
                        or not ch.closed:
                    return
        finally:
            if at is not None:
                at.release()
            if not v.kept:
                self.leave(v)

    def _await_back(self, v: Viewer, ch: Channel, stop: Callable[[], bool] | None) -> None:
        """A kept viewer off its channel without having left it - its
        connection went first for a change of channel, or it moves into
        memory: its read waits until it is somewhere again (``take_back``,
        ``_settle_private``) or has ended, so the session a refused change
        names really plays on."""
        deadline = time.monotonic() + self.FIRST_DATA + self.RUN_WAIT
        while time.monotonic() < deadline and not (stop is not None and stop()):
            with self._lock:
                if self._closed or v.gone or v.channel is not ch or not ch.closed \
                        or ch.moved is not None or v in ch.viewers:
                    return
            self._stop.wait(0.2)

    def _read(self, v: Viewer, ch: Channel, stop: Callable[[], bool] | None,
              resume: Resume | None = None,
              tell: Callable[[Any, Segment, int], None] | None = None) -> Iterator[bytes]:
        store = ch.session.store

        def ended() -> bool:
            return v.gone or ch.closed or (stop is not None and stop())
        offset, start = 0, None
        if resume is not None and resume.store is store and not resume.released:
            seg: Segment | None = resume.seg
            offset, start = resume.offset, resume.seg
        else:
            # Looked up from now and then: a channel let go while its reader
            # waits (its device changed channel again) ends the read at once
            # - its buffer, kept for the app, says nothing of it.
            until = time.monotonic() + self.FIRST_DATA
            while not store.wait_for_data(min(0.25, max(0.0, until - time.monotonic()))):
                if ended():
                    return
                if store.closed or store.ended or time.monotonic() >= until:
                    v.why = v.why or "no picture from the provider"
                    return
            seg = store.live_segment(self.JOIN_LEAD)
        while seg is not None and not ended():
            at = [seg]
            skip = [offset]

            def moved(s: Segment, at: list[Segment] = at, skip: list[int] = skip) -> None:
                at[0] = s
                if resume is not None and s is not resume.seg:
                    resume.release()        # read_from holds what it reads now
                if tell is not None:
                    tell(store, s, skip[0])
                skip[0] = 0

            for data in store.read_from(seg.seq, chunk=self.CHUNK, wait=0.5,
                                        stop=ended, on_segment=moved,
                                        offset=offset, start=start):
                newest = store.newest()
                if newest is not None and newest.t1 - at[0].t0 > self.LAG_MAX:
                    v.why = "too far behind live"
                    return
                v.sent += len(data)
                yield data
                if ended():
                    return
            offset, start = 0, None
            seg = self._next_run(ch, v, at[0])

    def _next_run(self, ch: Channel, v: Viewer, last: Segment) -> Segment | None:
        """Where a viewer goes on once what it read ended: the next run
        after a reconnect, or - read faster than it could follow, or let go
        behind it - the same run further on."""
        store = ch.session.store
        deadline = time.monotonic() + self.RUN_WAIT
        while not (v.gone or ch.closed) and time.monotonic() < deadline:
            nxt = store.next_run_after(last.t1, last.seq)
            if nxt is not None:
                return nxt
            ahead = store.first_from(last.seq + 1)
            if ahead is not None and ahead.run == last.run:
                return ahead
            if ch.session.state in ("failed", "stopped"):
                v.why = "the provider stopped sending"
                return None
            self._stop.wait(0.2)
        return None

    # -- the app's own use wins ------------------------------------------------------

    def make_room(self, source: str, own: int, keep: str | None = None,
                  idle_only: bool = False) -> int:
        """The app is about to hold *own* connections to *source* (the new
        one counted): let go of as many of the server's channels on it as
        that needs - those nobody watches first, then the fewest viewers,
        then the newest. *keep*: a stream id not to let go. *idle_only*:
        only channels nobody watches (a scheduled recording of the server's
        own never cuts a device off). How many went."""
        with self._lock:
            self._epoch += 1
            mine = self._own(source)
            # What a device plays without the server is counted, never let
            # go: the device holds that connection, not the server.
            held = [] if idle_only else [h for h in self._helds(source) if not h.direct]
            over = own + len(mine) + len(self._helds(source)) - max(0, self._limit(source))
            if over <= 0:
                return 0
            keep_key = channel_key(source, keep) if keep is not None else None
            # A file a device reads counts as a channel one device watches.
            order: list[Any] = sorted(
                [*(ch for ch in mine if ch.key != keep_key and not (idle_only and ch.viewers)),
                 *held],
                key=lambda c: ((len(c.viewers), -c.opened) if isinstance(c, Channel)
                               else (1, -c.opened)))
            gone = 0
            for c in order[:over]:
                if isinstance(c, Channel):
                    self._drop(c, "the app's own viewing needs the connection")
                else:
                    self._end_held(c, "the app's own viewing needs the connection")
                gone += 1
            return gone

    # -- housekeeping ----------------------------------------------------------------

    def _drop(self, ch: Channel, why: str) -> None:
        """Let go of *ch* (under the lock): its viewers end, its connection
        closes unless the app reads it too."""
        if ch.closed:
            return
        # A device watched it privately: never kept once let go - marked
        # again now should the app have read it meanwhile (adopt took the
        # mark away) and let go of it since, with no tick in between.
        self._mark_private(ch)
        ch.closed = True
        for v in ch.viewers:
            v.gone = True
            v.why = v.why or why
        ch.viewers.clear()
        if self._channels.get(ch.key) is ch:
            del self._channels[ch.key]
        hidden = self._hidden(ch)      # as it was, before the app's share changes
        try:
            ch.pool.let_go(ch.session, SERVER)
        except Exception as e:
            log.debug("restream: letting go failed: %s", e)
        log.info("restream: %s let go (%s)", _label(ch), why)
        self._tell("channel.stopped", ch, hidden=hidden)
        self._tell("tuners.changed")

    def _tick(self) -> None:
        while not self._stop.wait(self.TICK):
            try:
                self.housekeep()
            except Exception as e:
                log.debug("restream: %s", e)

    def housekeep(self) -> None:
        now = self._clock()
        with self._lock:
            for ch in list(self._channels.values()):
                state = ch.session.state
                if state in ("failed", "stopped", "frozen") and not ch.closed:
                    self._drop(ch, "its connection ended")
                elif (not ch.viewers and ch.idle_since is not None
                      and now - ch.idle_since >= self.grace):
                    self._drop(ch, "nobody watches it")
                elif ch.private and not ch.closed:
                    # In memory on the server or not at all: the app let go
                    # of a channel a device watches privately, its other
                    # viewers left.
                    self._mark_private(ch)
                    self._settle_private(ch)

    def close(self) -> None:
        """Every viewer ends and every channel is let go."""
        self._stop.set()
        with self._lock:
            self._closed = True
            for ch in list(self._channels.values()):
                self._drop(ch, "the server stopped")
            for h in list(self._held.values()):
                self._end_held(h, "the server stopped")
            for pool in self._pools:
                pool.shared = False
            self._pools.clear()

    # -- what is said ----------------------------------------------------------------

    def status(self, wait: bool = True) -> dict[str, Any]:
        """Who watches what now. *wait* False: to show, the lock not waited for."""
        if not wait:
            return self._status(*self._seen, self.in_use(wait=False))
        with self._lock:
            self._picture()
            return self._status(*self._seen, self._count())

    def _status(self, channels: tuple[tuple[Channel, tuple[Viewer, ...]], ...],
                helds: tuple[Held, ...], in_use: int) -> dict[str, Any]:
        now = self._clock()
        chans = []
        for ch, viewers in channels:
            if ch.closed:
                continue
            s = ch.session
            shared = self._app_uses(ch)
            # The channel the person watches privately is not named:
            # the page, In use now and the Nerd line read this - nor
            # one a device watches privately, to anyone.
            hidden = self._hidden(ch)
            leader = next((v.broadcast for v in viewers if v.broadcast), "")
            chans.append({
                **({"broadcast": leader} if leader and not hidden else {}),
                "source": ch.source, "stream": "" if hidden else ch.stream,
                "name": "" if hidden else ch.name, "private": hidden,
                "state": s.state, "connections": s.connections + getattr(s.ingest, "connections", 0),
                "shared": shared, "since": round(now - ch.opened),
                "idle": not viewers and not shared,
                "viewers": [{"client": v.client, "since": round(now - v.since),
                             "mb": round(v.sent / 1e6, 1), "bytes": v.sent,
                             "kind": v.kind if not hidden else "",
                             **({"device": v.device} if v.device and not hidden else {})}
                            for v in viewers]})
        for h in helds:
            if h.gone:
                continue
            chans.append({
                "source": h.source, "stream": "", "name": "" if h.private else h.name,
                "private": h.private, "state": "direct" if h.direct else "file",
                "connections": 1, "shared": False, "idle": False,
                "since": round(now - h.opened),
                "viewers": [{"client": h.client, "since": round(now - h.opened),
                             "mb": round(h.sent / 1e6, 1), "bytes": h.sent,
                             "kind": h.kind if not h.private else "",
                             **({"device": h.device} if h.device and not h.private else {})}]})
        return {"in_use": in_use, "tuners": self._total(), "channels": chans}

    def holders(self, source: str | None) -> list[dict[str, Any]]:
        """Who holds the server's own connections to *source* (None: to
        every source) now - the channels devices watch and what they hold
        (a channel nobody watches gives way, so is none): ``kind``
        ("channel", "direct", "file"), its ``source``, whether it is
        private, and for a channel its stream, name and each viewer's
        (device, device id, private). The API says of it what each device
        may know (services/server_sessions.py)."""
        with self._lock:
            out: list[dict[str, Any]] = []
            for ch in self._own(source):
                if not ch.viewers:
                    continue
                hidden = self._hidden(ch)
                out.append({"kind": "channel", "source": ch.source, "private": hidden,
                            "stream": "" if hidden else ch.stream,
                            "name": "" if hidden else ch.name,
                            "viewers": [(v.device, v.device_id, v.private or hidden)
                                        for v in ch.viewers]})
            for h in self._helds(source):
                out.append({"kind": "direct" if h.direct else "file", "source": h.source,
                            "private": h.private,
                            "stream": "", "name": "", "id": h.id,
                            "viewers": [(h.device, h.device_id, h.private)]})
            return out
