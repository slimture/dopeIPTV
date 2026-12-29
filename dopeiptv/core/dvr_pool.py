"""The application-kept rewind buffers of the channels watched this session.

The channel on screen has its session streaming. Another one chosen
freezes the one left (its provider connection closes first, its history
stays); coming back resumes it, with a gap between what was kept and
what follows. A recording made from a buffer keeps that session
streaming while it runs, whichever channel is on screen.

One budget for all of them, as agreed in the issue that followed pull
request #22: history older than the rewind setting goes, and over the
space cap - or with the disk running low - the channels left longest ago
give way first, then the one watched. At most MAX_FROZEN channels are
kept. Everything is wiped when the app ends (and swept at the next start
after a crash): history is for this session only.

A channel watched in private viewing (core/privacy.py; its session marked
``private``) keeps its history only while it is the channel in the player
or the one just left - so a reconnect and Stop, then Play find it again -
and loses it when another channel is watched, when private viewing ends,
and as the app closes, before the pool returns. One private from its start
is kept in memory (``memory``: core/dvr_store.memory_base) where there is
room and swap cannot carry it to a disk (core/memory_safe) - else it has no
buffer at all (NoPrivateBuffer: the player opens the provider's address as
it did before the buffer), never one on the disk. A buffer of the channel
kept on the disk from before is dropped as it is watched privately - unless
a recording or a cast reads it, whose connection the player then shares
(one connection: what they write is written for them anyway). A private
session that a recording, a cast or the home server's restream held, let
go while the player does not have it, is dropped - never frozen and kept
(``_recording_done``). A device's private viewing (``device_private``) is
kept apart from this computer's own: it drops the session once let go, but
never tells the player to open its channel again, and the player taking
the session over makes it the app's own history.

The channel on screen whose provider's connection gave up under the player
(auto-reconnect off, or the window hidden: the last picture stays) is never
opened again under it - the player would play on by itself. A device that
asks for it then gets a session of its own under the channel's key; the
player's dead one is set apart (``_apart``), untouched under the player and
holding no connection, until the player and whatever reads it let go - its
history then goes, the device's session being the channel's from then on;
a device's session that goes first (no stream came) gives the channel back
to the dead one.
"""
from __future__ import annotations

import shutil
import threading
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import NamedTuple

from .dvr_ingest import Ingest, NotAStream
from .dvr_session import DvrSession, IngestFactory
from .dvr_store import (
    MEMORY_MIN_FREE, Kept, LowDisk, NotInMemory, SegmentStore, held_by_others, memory_budget)
from .log import log
from .privacy import url_for_log


class NoPrivateBuffer(RuntimeError):
    """A channel watched privately gets no rewind buffer: none in memory
    out of a disk's reach (core/memory_safe), and never one on a disk."""


_Slot = str | tuple[str, str]


def _slot(key: str, source: str) -> _Slot:
    # Desktop stream ids are local to a catalogue. Server keys already
    # include their source, and are also looked up without one.
    return (source, key) if source and key.startswith("live:") else key


class Refusal(NamedTuple):
    what: str
    when: float
    hls_for: int | None = None
    address: int | None = None

    def error(self, url: str, source: str) -> NotAStream:
        return NotAStream(self.what, hls=self.hls_for == hash((source, url)))


class DvrPool:
    MAX_FROZEN = 8
    TICK = 5.0              # seconds between checks of time and space
    # How long a channel whose provider sent a page or a message instead of
    # a stream plays without the buffer (the player opens it, as before the buffer).
    REFUSED_FOR = 600.0

    def __init__(self, base: Path, keep_seconds: float, max_bytes: int,
                 ingest_factory: IngestFactory | None = None,
                 clock: Callable[[], float] = time.time,
                 min_free: int | None = None, memory: Path | None = None) -> None:
        self.base = base
        #: Where a private session's buffer goes in memory; None: none.
        self.memory = memory
        self.keep_seconds = keep_seconds
        self.max_bytes = max_bytes
        self.min_free = SegmentStore.MIN_FREE_BYTES if min_free is None \
            else min_free
        self._factory = ingest_factory
        self._clock = clock
        self._sessions: dict[_Slot, DvrSession] = {}
        # Channels whose provider sent no stream (NotAStream): what it was,
        # and when.
        self._refused: dict[_Slot, Refusal] = {}
        self.active: DvrSession | None = None
        # The channel on screen whose connection gave up, set apart from its
        # key for a device's session of its own (acquire): closed once the
        # player and whatever reads it let go.
        self._apart: set[DvrSession] = set()
        #: Server mode reads its channels from this pool too (core/restream.py):
        #: the player must not close it when its own buffer is turned off.
        self.shared = False
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        #: Called, on whatever thread let go, when the channel on screen is
        #: watched privately with its buffer on the disk and the recording
        #: or cast that kept it there is done (on_disk_private): the player
        #: opens it again, in memory or with none.
        self.on_private_disk: Callable[[DvrSession], None] | None = None
        self._told_disk: DvrSession | None = None     # told once a session
        # What the app's other processes - its windows - keep in this folder:
        # (how many, bytes), looked at each tick.
        self._others = (0, 0)

    # -- the channel on screen -----------------------------------------------

    def open(self, url: str, key: str | None = None,
             source: str = "", private: bool = False,
             ingest_factory: IngestFactory | None = None,
             reconnects: bool | None = None) -> DvrSession:
        """The session for a channel about to be watched: its own again if
        it was watched before (or is being recorded), else a new one - the
        connection of source *source* (its id) from now. NotAStream for one
        whose provider sent a page or a message instead of a stream: this
        session it plays as it did before the buffer (the player opens the address
        and says what it found). *private*: watched privately from its
        start - a new session's buffer in memory where there is room.
        *ingest_factory*: a new session's connection, in place of the
        pool's (the home server's stream through the app's relay:
        ui/mw_home_watch.py) - also used when resuming a frozen session.
        *reconnects* controls only the desktop player's own connection."""
        key = key or url
        with self._lock:
            if reconnects is not None and ingest_factory is None and self._factory is None:
                ingest_factory = Ingest if self.shared or reconnects else partial(Ingest, reconnects=False)
            slot = _slot(key, source)
            s = self._sessions.get(slot)
            if s is not None and s.closed:
                s = None
            if private and s is not None and not s.memory_cap \
                    and not s.recording and not s.held:
                # Its history of before is on the disk: what follows would
                # be written there too. Let go - in memory anew, or none.
                self._drop(s, "watched privately - not kept on the disk")
                s = None
            said = self._refused.get(slot)
            if said is not None and time.monotonic() - said.when > self.REFUSED_FOR:
                del self._refused[slot]  # maybe an outage's page: tried again
            elif s is not None:
                self._note_refused(s)
            said = self._refused.get(slot)
            if said is None and isinstance(slot, tuple):
                # The exact same refused address may occur on a second
                # account. Skip a redundant open, without copying its HLS hint.
                said = next((r for k, r in self._refused.items()
                             if isinstance(k, tuple) and k[1] == key
                             and r.address == hash(url)
                             and time.monotonic() - r.when <= self.REFUSED_FOR), None)
            if said is not None:
                # Its history (if it streamed before) stays, as any
                # channel left's, until time or space lets it go.
                raise said.error(url, source)
            if (s is None or s.frozen) and not (private and self.memory is not None):
                self._room()
            if s is None:
                s = self._new_session(url, key, private, ingest_factory)
                s.on_recording_done = self._recording_done
                self._sessions[slot] = s
            elif s.frozen:
                s.resume(url, ingest_factory)
            if source:
                s.source = source
            s.store.keep_seconds = self.keep_seconds
            s.last_used = self._clock()
            self.active = s
            self._forget_private(s)
            self._enforce()
            self._start_ticking()
            log.info("DVR pool: watching %s (%d channel(s) kept)",
                     url_for_log(url), len(self._sessions))
            return s

    def _new_session(self, url: str, key: str, private: bool,
                     factory: IngestFactory | None = None) -> DvrSession:
        factory = factory or self._factory
        if not private:
            return DvrSession(url, self.base, self.keep_seconds, self.max_bytes, key=key,
                              ingest_factory=factory)
        memory = self.memory
        budget = memory_budget(memory, self.max_bytes) if memory is not None else 0
        if memory is None or not budget:
            # No memory out of a disk's reach (or too little of it): no
            # buffer - never one on the disk. No connection was opened.
            raise NoPrivateBuffer("no memory out of a disk's reach for a private buffer")
        try:
            s = DvrSession(url, memory, self.keep_seconds, budget, key=key,
                           ingest_factory=factory, min_free=MEMORY_MIN_FREE,
                           memory=True)
        except NotInMemory as e:
            # Its own folder was not in memory after all (a link, a disk
            # mounted there): checked before a connection opened - none.
            log.warning("DVR pool: a private channel's buffer could not be kept in memory - "
                        "it plays with no rewind buffer")
            raise NoPrivateBuffer(str(e)) from e
        s.memory_cap = budget
        s.mark_private()
        log.info("DVR pool: a private channel's buffer kept in memory (%d MB)", budget >> 20)
        return s

    def reads_by(self, factory: IngestFactory | None) -> None:
        """Every connection from now on made by *factory* (None: as usual)."""
        self._factory = factory

    def bring(self, url: str, key: str, source: str, kept: Kept,
              private: bool = False) -> DvrSession | None:
        """A channel's history from another process of the app, in place as if
        the channel had been watched here and left: open() goes on in it. A
        *private* one only in memory, where it was - None, and its folder
        gone, when it may not be there."""
        with self._lock:
            slot = _slot(key, source)
            base = self.memory if private else self.base
            budget = memory_budget(base, self.max_bytes) if private and base is not None else 0
            if (slot in self._sessions or base is None or kept.root.parent != base
                    or (private and not budget)):
                shutil.rmtree(kept.root, ignore_errors=True)
                return None
            s = DvrSession(url, base, self.keep_seconds, budget or self.max_bytes, key=key,
                           ingest_factory=self._factory, source=source,
                           min_free=MEMORY_MIN_FREE if private else None, memory=private, kept=kept)
            if private:
                s.memory_cap = budget
                s.mark_private()
            s.on_recording_done = self._recording_done
            self._sessions[slot] = s
            return s

    def drop(self, s: DvrSession) -> None:
        """A channel's history let go at once: another process has it now."""
        with self._lock:
            if s is not self.active and not s.recording and not s.held:
                self._drop(s, "handed to a window of its own")

    def on_disk_private(self) -> bool:
        """Whether the channel on screen is watched privately with a buffer
        on the disk - private viewing turned on while it played - that the
        player should leave for one in memory, or none (nothing else reads
        it: a recording's or a cast's would be written for them anyway)."""
        with self._lock:
            s = self.active
            return bool(s is not None and not s.closed and s.private and not s.memory_cap
                        and not s.recording and not s.held)

    def kept_on_disk_private(self) -> DvrSession | None:
        """The channel on screen when it is watched privately with its
        buffer on the disk kept there by a recording or a cast reading it -
        what private viewing then asks about (ui/mw_privacy.py): None
        otherwise."""
        with self._lock:
            s = self.active
            if (s is not None and not s.closed and s.private and not s.memory_cap
                    and (s.recording or s.held)):
                return s
            return None

    def release(self, s: DvrSession, *, stopped: bool = False) -> None:
        """The player is done with *s*: frozen - unless a recording still
        reads it, which keeps its connection until it ends."""
        with self._lock:
            if self.active is s:
                self.active = None
            s.last_used = self._clock()
            self._note_refused(s)
            if s.closed:
                return
            if s.recording or s.held:
                log.info("DVR pool: %s keeps the channel left streaming",
                         "a recording" if s.recording else "a cast")
            elif stopped:
                self._drop(s, "playback stopped")
            else:
                s.freeze()
            self._enforce()

    def refusing(self, key: str, source: str = "") -> str | None:
        """What the provider of channel *key* sent in place of a stream a
        moment ago - acquire would raise NotAStream for it -, else None
        (the restream asks before it lets anything go for the channel)."""
        with self._lock:
            slot = _slot(key, source)
            s = self._sessions.get(slot)
            if s is not None and not s.closed:
                self._note_refused(s)
            said = self._refused.get(slot)
            if said is None and not source and key.startswith("live:"):
                said = next((r for k, r in self._refused.items()
                             if isinstance(k, tuple) and k[1] == key
                             and time.monotonic() - r.when <= self.REFUSED_FOR), None)
            if said is not None and time.monotonic() - said.when <= self.REFUSED_FOR:
                return said.what
            return None

    def _note_refused(self, s: DvrSession) -> None:
        """Remember a channel whose provider sent no stream - before its
        session, holding nothing, is let go."""
        why = s.refused
        slot = _slot(s.key, s.source)
        if not why or slot in self._refused:
            return
        # A channel key may be just a stream id shared by two sources.
        # Scope the format hint without keeping another copy of a login.
        hls_for = hash((s.source, s.url)) if getattr(s.ingest, "hls_hint", False) else None
        self._refused[slot] = Refusal(why, time.monotonic(), hls_for, hash(s.url))
        # A private session's address is named nowhere - whatever this
        # computer's own private viewing is (a device's, on the server).
        log.info("DVR pool: %s sent %s - played without the buffer for "
                 "%.0f min", "<private>" if s.any_private else url_for_log(s.url), why,
                 self.REFUSED_FOR / 60)

    # -- read from elsewhere (server mode, core/restream.py) ------------------

    def acquire(self, url: str, key: str, who: str,
                ingest_factory: IngestFactory | None = None,
                source: str = "", private: bool = False) -> DvrSession:
        """The session for a channel *who* reads without watching it here:
        its own again (resumed when frozen) or a new one - never the one on
        screen - of source *source*. Held for *who* until let_go. NotAStream,
        as for open(), for one whose provider sent a page or a message a
        moment ago: not asked again for each device that tries (a TV's app
        retries by itself). *private*: a device watches it privately (the
        home server's session, services/server_sessions.py) - a new session
        in memory, as open()'s private one, else NoPrivateBuffer and no
        connection opened; one of before on the disk that nothing else
        reads let go first. One that something else reads is shared - what
        it writes is written for them anyway - and marked a device's
        private (``device_private``), so it is never kept once let go;
        never the one on screen or one a recording reads, which are the
        app's own history. One whose connection gave up opened again for
        the holders it has - never the one on screen: that one is set apart
        under the player, untouched, and *who* gets a session of its own
        (one connection: the dead one holds none)."""
        with self._lock:
            slot = _slot(key, source)
            s = self._sessions.get(slot)
            if s is not None and s.closed:
                s = None
            if s is not None:
                # What its provider sent in place of a stream, noted first -
                # a session refused so is never opened again for the next
                # device that asks (it would only be refused again).
                self._note_refused(s)
            said = self._refused.get(slot)
            if said is not None:
                if time.monotonic() - said.when <= self.REFUSED_FOR:
                    raise said.error(url, source)
                del self._refused[slot]
            if private and s is not None and not s.memory_cap \
                    and not s.recording and not s.held and s is not self.active:
                self._drop(s, "watched privately - not kept on the disk")
                s = None
            dead: DvrSession | None = None
            if s is not None and s is self.active and not s.frozen \
                    and s.state in ("failed", "stopped"):
                # The player's, which gave up on it (auto-reconnect off, or
                # the window hidden): never opened again under it - it would
                # play on by itself. Set apart, untouched, once *who* has a
                # session of its own: one that cannot be had (no memory for a
                # private one, a disk) leaves it where it was, the channel's.
                dead, s = s, None
            if s is None:
                if private:
                    s = self._new_session(url, key, True, ingest_factory)
                else:
                    s = DvrSession(url, self.base, self.keep_seconds,
                                   self.max_bytes, key=key,
                                   ingest_factory=ingest_factory or self._factory)
                if dead is not None:
                    self._apart.add(dead)
                    log.info("DVR pool: the channel on screen gave up - another reader "
                             "gets a session of its own")
                s.on_recording_done = self._recording_done
                self._sessions[slot] = s
            elif s.frozen:
                s.resume(url)
            elif s.state in ("failed", "stopped"):
                # Its provider's connection gave up while something else (a
                # recording of the server's) still holds it: never handed to
                # a new holder so - its connection opened again, its history
                # kept, for every holder (the dead one was the only one).
                log.info("DVR pool: a channel whose connection gave up opened again "
                         "for another reader")
                s.freeze()
                s.resume(url)
            if private and s is not self.active and not s.recording:
                s.mark_device_private()
            if source:
                s.source = source
            s.hold(who)
            s.last_used = self._clock()
            self._enforce()
            self._start_ticking()
            return s

    def adopt(self, s: DvrSession) -> DvrSession:
        """The player watches *s*, which another reader opened (the
        restream's channel the person tunes to): no second connection - and
        its history the app's own from now (a device's private mark goes:
        the restream marks it again once the app no longer reads it)."""
        with self._lock:
            s.device_private = False
            if s.frozen:
                s.resume()
            s.last_used = self._clock()
            self.active = s
            if _slot(s.key, s.source) not in self._sessions:
                self._sessions[_slot(s.key, s.source)] = s
            self._forget_private(s)
            self._enforce()
            self._start_ticking()
            return s

    def let_go(self, s: DvrSession, who: str) -> None:
        """*who* is done with *s*: frozen once nothing else reads it."""
        with self._lock:
            self._note_refused(s)
        s.let_go(who)
        self._recording_done(s)

    # -- private viewing -------------------------------------------------------

    def forget_private(self) -> None:
        """Private viewing ended: the history of every channel watched in
        it and left goes. The one still in the player keeps its buffer
        until it is left."""
        with self._lock:
            self._forget_private(self.active)

    def _forget_private(self, keep: DvrSession | None) -> None:
        for s in list(self._sessions.values()):
            if s.any_private and s is not keep and s is not self.active \
                    and not s.recording and not s.held:
                self._drop(s, "watched privately")

    def _recording_done(self, s: DvrSession) -> None:
        """A recording or another reader (a cast, the restream) let go of
        *s*: frozen once nothing reads it - and a private one, not the
        player's, dropped instead: never kept once let go."""
        with self._lock:
            if s in self._apart:
                self._settle_apart()
            elif s is not self.active and not s.recording and not s.held:
                if s.any_private and not s.closed:
                    self._drop(s, "watched privately - not kept once let go")
                elif s.streaming:
                    s.freeze()
            self._enforce()
            left = s is self.active and s is not self._told_disk and self.on_disk_private()
            hook = self.on_private_disk
            if left:
                # The pool's let_go and the session's own end both come here.
                self._told_disk = s
        if left and hook is not None:
            # Nothing else reads it now: what follows would be written to
            # the disk for a private playback alone.
            log.info("DVR pool: a private channel's buffer on the disk is read by nothing "
                     "else now - opened again")
            try:
                hook(s)
            except Exception:
                log.warning("DVR pool: the player not told of a private buffer on the disk",
                            exc_info=True)

    def configure(self, keep_seconds: float, max_bytes: int) -> None:
        """The rewind settings, which may change between channels."""
        with self._lock:
            self.keep_seconds = keep_seconds
            self.max_bytes = max_bytes
            for s in self._sessions.values():
                s.store.keep_seconds = keep_seconds

    # -- what it holds -------------------------------------------------------

    @property
    def sessions(self) -> list[DvrSession]:
        """Every session it keeps - the channel on screen set apart too."""
        with self._lock:
            return list(self._sessions.values()) + [
                s for s in self._apart if s not in self._sessions.values()]

    def total_bytes(self) -> int:
        return sum(s.store.total_bytes() for s in self.sessions)

    # -- the budget ----------------------------------------------------------

    def enforce(self) -> None:
        with self._lock:
            self._enforce()

    def _settle_apart(self) -> None:
        """The channel on screen set apart closed once the player and
        whatever reads it let go: the device's session of the channel is
        its history from then on."""
        for s in list(self._apart):
            cur = self._sessions.get(_slot(s.key, s.source))
            if s.closed:
                self._apart.discard(s)
            elif cur is None or cur.closed:
                # The device's session went (no stream came, L2): the
                # channel's history is the one set apart again.
                self._apart.discard(s)
                self._sessions[_slot(s.key, s.source)] = s
                log.info("DVR pool: the channel on screen is the channel's again")
            elif s is not self.active and not s.recording and not s.held:
                self._apart.discard(s)
                s.close()
                log.info("DVR pool: a channel's history let go (set apart, and left)")

    def _cap(self) -> int:
        """What this process may keep: the setting's space is for them all,
        so what the others keep is taken off - but each always has its even
        share, which the others give way to."""
        others, taken = self._others
        if not others:
            return self.max_bytes
        return max(self.max_bytes // (others + 1), self.max_bytes - taken)

    def _enforce(self) -> None:
        self._settle_apart()
        cap = self._cap()
        for s in list(self._sessions.values()):
            if s.closed:
                self._sessions.pop(_slot(s.key, s.source), None)
            elif s.frozen:
                s.expire()
                if s.span() is None:
                    self._drop(s, "nothing left in time")
        frozen = sorted((s for s in self._sessions.values() if s.frozen),
                        key=lambda s: s.last_used)
        while len(frozen) > self.MAX_FROZEN:
            self._drop(frozen.pop(0), "too many channels kept")
        if frozen and self._low_disk():
            for s in frozen:
                self._drop(s, "the disk is running low")
            frozen = []
        # The streaming ones share the cap; what they hold is theirs to
        # trim. The frozen ones give way to them, oldest-watched first.
        live = [s for s in self._sessions.values() if s.streaming]
        for s in live:
            share = cap // max(1, len(live))
            s.store.max_bytes = min(share, s.memory_cap) if s.memory_cap else share
        total = sum(s.store.total_bytes() for s in self._sessions.values())
        for s in frozen:
            if total <= cap:
                break
            total -= s.store.trim(total - cap)
            if s.span() is None:
                self._drop(s, "space for the channel watched")

    def _drop(self, s: DvrSession, why: str) -> None:
        if self._sessions.get(_slot(s.key, s.source)) is s:
            del self._sessions[_slot(s.key, s.source)]
        s.close()
        log.info("DVR pool: a channel's history let go (%s)", why)

    def _room(self) -> None:
        """LowDisk when so little is free that no buffer may be written: the
        channels left are let go first, their space may be all it takes."""
        def full() -> bool:
            try:
                return shutil.disk_usage(self.base).free < self.min_free // 16
            except OSError:
                return False
        if full():
            for s in [s for s in self._sessions.values() if s.frozen and not s.memory_cap]:
                self._drop(s, "the disk is full")
            if full():
                raise LowDisk("too little free where the buffer is kept")

    def _low_disk(self) -> bool:
        try:
            return shutil.disk_usage(self.base).free < self.min_free
        except OSError:
            return False

    # -- housekeeping --------------------------------------------------------

    def _start_ticking(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._tick, name="dvr-pool",
                                        daemon=True)
        self._thread.start()

    def _tick(self) -> None:
        while not self._stop.wait(self.TICK):
            try:
                self._others = held_by_others(self.base)
                self.enforce()
            except Exception as e:
                log.debug("DVR pool: %s", e)

    def close_all(self, wait: float = 0.0) -> None:
        """Every buffer gone - the app ends, or the option was turned off.
        Recordings write what they hold first."""
        self._stop.set()
        with self._lock:
            sessions = list(self._sessions.values()) + [
                s for s in self._apart if s not in self._sessions.values()]
            self._sessions.clear()
            self._apart.clear()
            self.active = None
        # Taken before the close: a recorder leaves its session's list as it
        # ends, a moment before its thread does - one looked for after the
        # close could be gone from the list and still running.
        recorders = [r for s in sessions for r in list(s.recorders)]
        for s in sessions:
            s.close()
        # What was watched privately is off the disk before this returns
        # (the app may end before the closing threads get to it).
        private = [s for s in sessions if s.any_private]
        for s in private:
            s.purge()
        if wait:
            deadline = time.monotonic() + wait
            for r in recorders:
                r.join(max(0.0, deadline - time.monotonic()))
            for s in private:
                s.join(deadline - time.monotonic())
