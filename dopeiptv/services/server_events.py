"""The home server's event stream: ``GET /api/v1/events`` on its API port,
Server-Sent Events for a paired device with the ``record`` scope
(docs/design/server-api.md, section 11.2; step 6 of its section 17).

**What is told** (``EVENTS``): a channel the server streams opened or let
go, a viewer joined or left, the tuners in use (core/restream.py tells them
as they happen, ``from_restream``); a recording started, ended or failed and
a job added, changed or removed - what the server's own recorder holds
(services/server_recorder.py), looked at every WATCH_S while a stream is
open and LINGER_S after (``JobWatch``: nothing is looked at while nobody
follows); the recordings' disk running low (``DiskWatch``); a device paired
or revoked; the server's settings changed.

**Who is told what** (``view``; the maintainer's decision 4): an ``admin``
device is told which channel opened and who joined it; any other device
only that a connection was taken or freed on a source, and nothing of
viewers; a device paired or revoked to ``admin`` alone. A playback that is
private - the person's own viewing of that channel in the window - is
named to nobody, ``admin`` too: what happened, never what. A recording of
what played privately has neither title nor channel (as the server's page
has it).

**Bounded:** at most STREAMS_MAX streams at once and PER_DEVICE per device
(``Full``: the API answers 429); each stream's events wait in a queue of
QUEUE_MAX - one that cannot keep up is ended, never buffered on (its client
reconnects with ``Last-Event-ID``); a write that takes longer than WRITE_S
ends it too; a comment every KEEPALIVE_S keeps a quiet connection alive.
A stream ends at once when its device is revoked or its token replaced
(``end_device``), and in any case within LOOK_S: each stream looks whether
its token still opens what it opened (*still*).

**Ids** are ``<run>-<n>``: the run eight hex digits from ``secrets`` made
with the hub, *n* growing from 1 through it - so an id from an earlier run,
whatever the clock did meanwhile, is never this run's. A reconnect with
``Last-Event-ID`` gets what it missed of the last RING events - as its
device may see them - when that is at most QUEUE_MAX of them, else
``event: reset``; so does an id this run did not give (``last_id``).

Nothing is kept but those RING events in memory; nothing is logged of an
event. No Qt.
"""
from __future__ import annotations

import json
import re
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

from ..core import num
from ..core.log import log

EVENTS = ("channel.started", "channel.stopped", "viewer.joined", "viewer.left",
          "tuners.changed", "recording.started", "recording.ended", "recording.failed",
          "job.added", "job.changed", "job.removed", "disk.low", "device.paired",
          "device.revoked", "settings.changed", "host.changed")
#: What a device that may only watch hears (services/server_host.py): what
#: the server's window plays, as that device may see it.
WATCH_EVENTS = ("host.changed",)
#: Told to an ``admin`` device alone.
ADMIN_ONLY = ("viewer.joined", "viewer.left", "device.paired", "device.revoked")
#: What another device is told of a channel: that a connection was taken or freed.
_CONNECTION = ("channel.started", "channel.stopped")
RING = 256
STREAMS_MAX = 32
PER_DEVICE = 4
QUEUE_MAX = 128
KEEPALIVE_S = 15.0
#: How often a stream looks whether its device still holds its token.
LOOK_S = 5.0
WRITE_S = 30.0
#: The recorder's jobs and the disk: looked at this often while a stream is
#: open, and for LINGER_S after the last one ended (a reconnect finds what
#: happened meanwhile in the ring).
WATCH_S = 5.0
LINGER_S = 120.0
#: A job's fields as told, at most this many jobs looked at.
JOBS_MAX = 2000
TEXT_MAX = 200
#: ``Last-Event-ID`` as read: ``<run>-<n>``, at most this long.
LAST_ID_MAX = 40
_LAST_ID = re.compile(r"([0-9a-f]{8})-([0-9]{1,18})")
#: An id no run gives (``last_id`` of one that does not read).
NO_RUN = ""
#: The job states that are an end.
FINAL = ("done", "failed", "cancelled")


class Full(Exception):
    """No more streams: the server's, or this device's, are all taken."""


@dataclass(frozen=True)
class Event:
    id: int
    kind: str
    data: dict[str, Any]


@dataclass(eq=False)
class Subscriber:
    """One open stream: its device, whether that device may see what others
    watch, the events waiting for it, why it ended ("" while it runs)."""
    did: str
    admin: bool
    queue: deque[Event] = field(default_factory=deque)
    ended: str = ""
    #: Whether its device may record - else it hears WATCH_EVENTS alone -,
    #: and the last ``host.changed`` it was told (one telling it nothing
    #: new is not sent).
    record: bool = True
    told_host: Any = None


def _text(value: Any) -> str:
    return str(value or "")[:TEXT_MAX]


def view(ev: Event, admin: bool) -> dict[str, Any] | None:
    """What a device is told of *ev*: None for nothing (``ADMIN_ONLY`` to
    another device). A private playback with no stream or name, for every
    device; another than ``admin`` told of a channel only the source and
    the connections in use; a private recording with no title or channel."""
    if ev.kind in ADMIN_ONLY and not admin:
        return None
    d = dict(ev.data)
    if ev.kind in _CONNECTION or ev.kind in ("viewer.joined", "viewer.left"):
        bare: dict[str, Any] = {k: d[k] for k in ("source", "in_use", "at") if k in d}
        if not admin:
            return bare
        if d.get("private"):
            return {**bare, "private": True}
        d["private"] = False
        return d
    if ev.kind.startswith(("recording.", "job.")) and d.get("private"):
        d["title"] = d["channel"] = ""
    return d


def frame(ev: Event, data: dict[str, Any], run: str) -> bytes:
    """*ev* of run *run* as the stream writes it: its id, its kind, its data
    in one line of JSON (a line's end inside it is escaped by JSON itself)."""
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"id: {run}-{ev.id}\nevent: {ev.kind}\ndata: {body}\n\n".encode("utf-8")


def last_id(text: Any) -> tuple[str, int] | None:
    """``Last-Event-ID`` as read: (run, n) of ``<run>-<n>``; None for none
    (no header, or blank); (NO_RUN, 0) for one that does not read - an id
    this run never gave, so a reset."""
    if not isinstance(text, str) or not text.strip():
        return None
    text = text.strip()
    m = _LAST_ID.fullmatch(text) if len(text) <= LAST_ID_MAX and text.isascii() else None
    if m is None:
        return NO_RUN, 0
    return m.group(1), int(m.group(2))


# -- the recorder's jobs and the disk, as they change ---------------------------------------

def job_state(j: dict[str, Any]) -> str:
    """A job's state as told: scheduled, held, recording, done, failed,
    cancelled - "" for none of them."""
    status = str(j.get("status") or "")
    if status == "scheduled":
        return "held" if j.get("_held") else "scheduled"
    return status if status in ("recording", *FINAL) else ""


def _time(value: Any) -> int | None:
    return num.whole(value, None, lo=0, hi=10 ** 11)


def job_facts(j: dict[str, Any]) -> tuple[Any, ...] | None:
    """(id, state, start, stop, title, channel, source, private, by) of a
    job of the recorder's - None for one with no id or state."""
    jid = str(j.get("id") or "")[:32]
    state = job_state(j)
    if not jid or not state:
        return None
    got = j.get("_elsewhere")
    el: dict[str, Any] = got if isinstance(got, dict) else {}
    private = bool(j.get("_private")) or bool(el.get("private"))
    return (jid, state, _time(j.get("start")), _time(j.get("stop")), _text(j.get("title")),
            _text(j.get("channel")), _text(j.get("source"))[:64], private,
            _text(el.get("who") or "server")[:16])


class JobWatch:
    """The recorder's jobs as they change, between two looks: the first
    look only learns them (nothing told of what was there before)."""

    def __init__(self) -> None:
        self._seen: dict[str, tuple[Any, ...]] | None = None

    def forget(self) -> None:
        self._seen = None

    def look(self, jobs: list[Any], at: int) -> list[tuple[str, dict[str, Any]]]:
        cur: dict[str, tuple[Any, ...]] = {}
        for j in jobs[:JOBS_MAX]:
            facts = job_facts(j) if isinstance(j, dict) else None
            if facts is not None:
                cur[facts[0]] = facts
        seen, self._seen = self._seen, cur
        if seen is None:
            return []
        out: list[tuple[str, dict[str, Any]]] = []

        def told(kind: str, f: tuple[Any, ...]) -> None:
            out.append((kind, {"job": f[0], "state": f[1], "start": f[2], "stop": f[3],
                               "title": f[4], "channel": f[5], "source": f[6],
                               "private": f[7], "by": f[8], "at": at}))
        for jid, f in cur.items():
            was = seen.get(jid)
            if was is None:
                told("job.added", f)
                if f[1] == "recording":
                    told("recording.started", f)
                continue
            if was[1] != f[1]:
                if f[1] == "recording":
                    told("recording.started", f)
                elif f[1] == "done":
                    told("recording.ended", f)
                elif f[1] == "failed":
                    told("recording.failed", f)
                elif f[1] == "cancelled":
                    told("job.removed", f)
                else:
                    told("job.changed", f)
            elif was[2:6] != f[2:6]:
                told("job.changed", f)
        for jid, was in seen.items():
            if jid not in cur and was[1] not in FINAL:
                told("job.removed", was)
        return out


class DiskWatch:
    """The recordings' disk running low: told once as its free space falls
    under *low* bytes, again only after it was above."""

    def __init__(self) -> None:
        self._low = False

    def look(self, disk: dict[str, int] | None, at: int) -> list[tuple[str, dict[str, Any]]]:
        if not disk:
            return []
        floor = int(disk.get("floor") or 0)
        free = int(disk.get("free") or 0)
        low = free < 2 * floor
        was, self._low = self._low, low
        if low and not was:
            return [("disk.low", {"free": free, "floor": floor, "at": at})]
        return []


# -- the hub ---------------------------------------------------------------------------------

class EventHub:
    """The server's events: the last RING in memory and the streams open.
    *look* (optional) gives what the recorder holds and the disk -
    ``(jobs, disk)`` -, asked by a watcher of its own while a stream is
    open (WATCH_S, LINGER_S after); *clock* the time told with each event."""

    def __init__(self, look: Callable[[], tuple[list[Any], dict[str, int] | None]] | None = None,
                 clock: Callable[[], float] = time.time,
                 watch_s: float = WATCH_S, linger_s: float = LINGER_S) -> None:
        self._look = look
        self._clock = clock
        self.watch_s, self.linger_s = watch_s, linger_s
        self._cond = threading.Condition()
        self._ring: deque[Event] = deque(maxlen=RING)
        #: This run's part of every id (``frame``): ids of another run are
        #: never taken for this one's.
        self.run = secrets.token_hex(4)
        self._next = 1
        self._subs: list[Subscriber] = []
        self._closed = False
        self._watcher: threading.Thread | None = None
        self._stop = threading.Event()
        self._last_sub = 0.0
        self.jobs = JobWatch()
        self.disk = DiskWatch()

    # -- what is told ------------------------------------------------------------------------
    def publish(self, kind: str, data: dict[str, Any] | None = None) -> None:
        """*kind* happened: kept in the ring, handed to every open stream -
        one whose queue is full is ended (too slow). Never blocks for long,
        never raises."""
        what = dict(data or {})
        what.setdefault("at", int(self._clock()))
        with self._cond:
            if self._closed:
                return
            ev = Event(self._next, kind, what)
            self._next += 1
            self._ring.append(ev)
            for sub in self._subs:
                if sub.ended:
                    continue
                if len(sub.queue) >= QUEUE_MAX:
                    sub.ended = "too slow"
                    sub.queue.clear()
                else:
                    sub.queue.append(ev)
            self._cond.notify_all()

    def from_restream(self, kind: str, what: dict[str, Any]) -> None:
        """What core/restream.py tells (its ``on_event``): handed on as is -
        ``view`` decides who sees what of it."""
        keep = ("source", "stream", "name", "viewers", "private", "in_use", "total")
        self.publish(kind, {k: what[k] for k in keep if k in what})

    # -- streams -------------------------------------------------------------------------------
    def subscribe(self, did: str, admin: bool,
                  last: tuple[str, int] | None = None, record: bool = True) -> Subscriber:
        """A stream for device *did*: the events since *last* (``Last-Event-ID``,
        ``last_id``'s) waiting in it when it is this run's, the ring still
        holds them all and they are at most QUEUE_MAX - a stream is never
        handed more than it may hold -, else a reset. Full when the server or
        the device has all its streams."""
        with self._cond:
            if self._closed:
                raise Full("the server is stopping")
            live = [s for s in self._subs if not s.ended]
            if len(live) >= STREAMS_MAX:
                raise Full(f"at most {STREAMS_MAX} event streams at once")
            if sum(1 for s in live if s.did == did) >= PER_DEVICE:
                raise Full(f"at most {PER_DEVICE} event streams per device")
            sub = Subscriber(did, admin, record=record)
            if last is not None:
                run, n = last
                newest = self._next - 1
                oldest = self._ring[0].id if self._ring else self._next
                missed = [e for e in self._ring if e.id > n] \
                    if run == self.run and oldest - 1 <= n <= newest else None
                if missed is not None and len(missed) <= QUEUE_MAX:
                    sub.queue.extend(missed)
                else:
                    sub.queue.append(Event(newest, "reset", {}))
            self._subs.append(sub)
            self._start_watch()
        return sub

    def take(self, sub: Subscriber, timeout: float) -> list[Event]:
        """What waits for *sub*, waiting up to *timeout* for something; []
        when nothing came or it ended (``sub.ended``)."""
        with self._cond:
            if not sub.queue and not sub.ended and not self._closed:
                self._cond.wait(timeout)
            if self._closed and not sub.ended:
                sub.ended = "the server stopped"
            got = list(sub.queue)
            sub.queue.clear()
            return [] if sub.ended else got

    def unsubscribe(self, sub: Subscriber) -> None:
        with self._cond:
            if sub in self._subs:
                self._subs.remove(sub)
            sub.ended = sub.ended or "closed"
            sub.queue.clear()
            self._last_sub = time.monotonic()

    def end_device(self, did: str, why: str = "its token no longer opens it") -> int:
        """Every stream of device *did* ended at once (revoked, or its token
        replaced). How many."""
        n = 0
        with self._cond:
            for sub in self._subs:
                if sub.did == did and not sub.ended:
                    sub.ended = why
                    sub.queue.clear()
                    n += 1
            self._cond.notify_all()
        return n

    def streams(self) -> int:
        with self._cond:
            return sum(1 for s in self._subs if not s.ended)

    def close(self) -> None:
        """The server stops: every stream ends, nothing more is told."""
        with self._cond:
            self._closed = True
            for sub in self._subs:
                sub.ended = sub.ended or "the server stopped"
                sub.queue.clear()
            self._cond.notify_all()
        self._stop.set()

    # -- the watcher ---------------------------------------------------------------------------
    def _start_watch(self) -> None:
        """(under the lock) The watcher of the jobs and the disk, while a
        stream is open: one at a time - it says itself, under the lock,
        when it goes (``_watching``), so a stream opened then starts the
        next."""
        if self._look is None or self._watcher is not None:
            return
        self._watcher = threading.Thread(target=self._watch, name="server-events", daemon=True)
        self._watcher.start()

    def _watching(self) -> bool:
        """Whether to look again: a stream open, or one ended within
        LINGER_S. Not: the watcher is gone from here on (and what it knew
        of the jobs with it)."""
        with self._cond:
            go = not self._closed and (any(not s.ended for s in self._subs)
                                       or time.monotonic() - self._last_sub < self.linger_s)
            if not go:
                self._watcher = None
                self.jobs.forget()
            return go

    def _watch(self) -> None:
        look = self._look
        if look is None:
            return
        while self._watching():
            try:
                jobs, disk = look()
                at = int(self._clock())
                for kind, data in self.jobs.look(jobs, at) + self.disk.look(disk, at):
                    self.publish(kind, data)
            except Exception as e:  # noqa: BLE001 - never in a stream's way
                log.debug("server: the events' look failed: %s", type(e).__name__)
            if self._stop.wait(self.watch_s):
                with self._cond:
                    self._watcher = None
                return


# -- the stream, on the API's connection -----------------------------------------------------

def serve(handler: Any, sub: Subscriber, hub: EventHub, still: Callable[[], bool],
          mark: str, headers: dict[str, str],
          personal: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None) -> None:
    """``GET /api/v1/events`` once its gate passed and *sub* is open: the
    answer's head, then each event as *sub*'s device may see it, a comment
    every KEEPALIVE_S, until the device's token no longer opens it
    (*still*), the stream ended (revoked, too slow, the server stopping) or
    the client went away. The connection is closed after. *personal* says
    what this device is told of a ``host.changed`` (its own lineup's:
    services/server_host.event_view) - without it none is told."""
    handler.close_connection = True
    try:
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
        for k, v in {**headers, "X-dopeIPTV-Server": mark}.items():
            handler.send_header(k, v)
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.connection.settimeout(WRITE_S)
        handler.wfile.write(b": dopeIPTV events\n\n")
        replay_version = None
        if sub.told_host is not None:
            # A channel can start between GET /host and the subscription.
            # Give a new stream the filtered snapshot without advancing the
            # replay cursor. On reconnect the snapshot was never sent. Do
            # not count its channel as already delivered and swallow the
            # only replay of it. Hidden channels stay indistinguishable.
            if handler.headers.get("Last-Event-ID") and sub.told_host.get("playing"):
                replay_version = sub.told_host["version"]
            elif sub.told_host.get("playing"):
                body = json.dumps(sub.told_host, ensure_ascii=False, separators=(",", ":"))
                handler.wfile.write(f"event: host.changed\ndata: {body}\n\n".encode())
            sub.told_host.pop("version", None)
        handler.wfile.flush()
        quiet = time.monotonic()
        while True:
            got = hub.take(sub, LOOK_S)
            if sub.ended or not still():
                return
            out = []
            for ev in got:
                if ev.kind == "reset":
                    data: dict[str, Any] | None = {}
                elif not sub.record and ev.kind not in WATCH_EVENTS:
                    data = None
                elif ev.kind == "host.changed":
                    data = personal(ev.data) if personal is not None else None
                    seen = None if data is None else {k: v for k, v in data.items()
                                                      if k != "version"}
                    if data is not None and replay_version is not None and data.get("version") == replay_version:
                        replay_version = None   # the missed channel, with its event id
                        sub.told_host = seen
                    elif data is not None and seen == sub.told_host:
                        data = None             # nothing new for this device
                    elif data is not None:
                        sub.told_host = seen
                else:
                    data = view(ev, sub.admin)
                if data is not None:
                    out.append(frame(ev, data, hub.run))
            if out:
                handler.wfile.write(b"".join(out))
                handler.wfile.flush()
                quiet = time.monotonic()
            elif time.monotonic() - quiet >= KEEPALIVE_S:
                handler.wfile.write(b": keep-alive\n\n")
                handler.wfile.flush()
                quiet = time.monotonic()
    except (OSError, TimeoutError, ValueError):
        pass                            # the client went away, or did not read
    finally:
        hub.unsubscribe(sub)
