"""An application-kept rewind buffer for one live channel: the provider
connection, the store and the local server.

Watched, it has all three. Left for another channel it is frozen: the
provider connection closes at once - another channel may need the
account's only one - and the history stays on disk, without a server,
until the channel is watched again (resume: a new connection, a new run
after a gap) or the pool lets it go. A recording made from it keeps its
connection open while it runs, watched or not.

Steps one and two of the design agreed in the issue that followed pull
request #22. Opt-in; with it off, live channels play exactly as before.
"""
from __future__ import annotations

import secrets
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path

from .dvr_ingest import Ingest
from .dvr_record import BufferRecorder
from .dvr_server import LIVE_LEAD, LocalServer
from .dvr_store import Kept, Segment, SegmentStore, mark_private, session_dir
from .log import log

IngestFactory = Callable[[str, SegmentStore], Ingest]


class DvrSession:
    KEY_LEAD = 3.0      # seconds a recording reaches back for a key frame
    def __init__(self, url: str, base: Path, keep_seconds: float,
                 max_bytes: int, ingest: Ingest | None = None,
                 key: str | None = None,
                 ingest_factory: IngestFactory | None = None,
                 source: str = "", min_free: int | None = None,
                 memory: bool = False, kept: Kept | None = None) -> None:
        self.url = url
        self.key = key or url
        #: The source (id) whose account its connection is on - what the
        #: app's count says of a buffer a recording or a cast keeps after
        #: the player moved on; "" when not known (it counts on every one).
        self.source = source
        #: *kept*: the history another process of the app handed over - its
        #: folder is this one's already, and the session starts frozen.
        self.token = kept.token if kept else secrets.token_hex(8)
        # *memory*: its folder checked to be in memory before anything
        # starts - dvr_store.NotInMemory, and no connection was opened.
        self.store = SegmentStore(session_dir(base, self.token),
                                  keep_seconds, max_bytes, min_free=min_free,
                                  memory=memory)
        #: In memory (dvr_store.memory_base) with this cap: a private
        #: session from its start. None: on disk.
        self.memory_cap: int | None = None
        # Session time 0, kept across freezes: positions in the row stay put.
        self.origin = kept.origin if kept else time.time()
        self.last_used = time.time()
        self._factory = ingest_factory or Ingest
        self.server: LocalServer | None = None
        if kept is not None:
            self.store.take_in(kept.segments)
            self.store.pause_input()
        else:
            self.server = LocalServer(self.store, self._gave_up)
        # A frozen one asks for its connection when it is watched again.
        self.ingest = ingest or (Ingest if kept else self._factory)(url, self.store)
        self.recorders: list[BufferRecorder] = []
        self.on_recording_done: Callable[["DvrSession"], None] | None = None
        self._closed = False
        self._frozen = kept is not None
        self._freezing: threading.Thread | None = None
        self._draining: Ingest | None = None
        self._lock = threading.Lock()
        self.connections = 0
        # Who else reads it while it is not watched here: a cast fed from
        # the buffer (providers/cast_feed.py), or a live cast that may go
        # back in it, keeps it streaming, as a recording does.
        self._holds: set[str] = set()
        #: Watched in private viewing (core/privacy.py): its history is not
        #: kept once the channel is left (the pool), nor past the app.
        self.private = False
        #: A device at home watched it privately through the home server
        #: (core/restream.py): never kept once let go, nor past the app -
        #: never this computer's own private viewing (the player's), which
        #: ``private`` alone says.
        self.device_private = False
        self._closing: threading.Thread | None = None
        if kept is None:
            self.ingest.start()

    def mark_private(self) -> None:
        """What it holds was watched privately - from now to its end."""
        if not self.private:
            self.private = True
            mark_private(self.store.root)
        if hasattr(self.ingest, "private"):
            self.ingest.private = True

    def mark_device_private(self) -> None:
        """A device at home watches it privately: let go of, it is dropped,
        and its folder never outlives the app - this computer's player is
        told nothing of it (``private`` is its own viewing's)."""
        if not self.device_private:
            self.device_private = True
            mark_private(self.store.root)
        if hasattr(self.ingest, "private"):
            self.ingest.private = True

    @property
    def any_private(self) -> bool:
        """Watched privately here or by a device at home."""
        return self.private or self.device_private

    # -- where to play from --------------------------------------------------

    def _server(self) -> LocalServer:
        if self.server is None:
            raise RuntimeError("DVR session has no server (frozen)")
        return self.server

    def url_for(self, seg: Segment) -> str:
        return self._server().url(seg.seq)

    def live_url(self) -> str:
        """Live, from a few seconds back: the server picks the segment when
        the player asks - and waits for the provider's first bytes if need be."""
        return self._server().live_url()

    def live_segment(self) -> Segment | None:
        return self.store.live_segment(LIVE_LEAD)

    def segment_at(self, t: float) -> Segment | None:
        return self.store.segment_at(t)

    def segment_after(self, t: float) -> Segment | None:
        return self.store.segment_after(t)

    def next_run_after(self, t: float, seq: int | None = None
                       ) -> Segment | None:
        return self.store.next_run_after(t, seq)

    def run_of(self, seq: int | None) -> int | None:
        """The run segment *seq* is in, while it is held."""
        if seq is None:
            return None
        seg = self.store.first_from(seq)
        return seg.run if seg is not None and seg.seq == seq else None

    def span(self) -> tuple[float, float] | None:
        return self.store.span()

    def runs(self) -> list[tuple[int, float, float]]:
        return self.store.runs()

    @property
    def contested(self) -> bool:
        """The provider keeps taking the connection away - another device
        or app on the same account, most likely."""
        return not self._closed and bool(
            getattr(self.ingest, "contested", False))

    @property
    def interruptions(self) -> tuple[int, int, int, int]:
        """(its connection's own number, how often its stream was cut off,
        how many tries failed, how often it went quiet instead): only to be
        read."""
        i = self.ingest
        return id(i), int(getattr(i, "cuts", 0)), int(getattr(i, "failed_tries", 0)), int(
            getattr(i, "silences", 0))

    @property
    def trouble(self) -> int:
        """Why its provider sends nothing just now (core/stream_trouble.py), 0 when it does."""
        return int(getattr(self.ingest, "trouble", 0)) if self.streaming else 0

    @property
    def state(self) -> str:
        if self._closed:
            return "stopped"
        if self._frozen:
            return "frozen"
        return self.ingest.state

    def _gave_up(self) -> bool:
        ingest = getattr(self, "ingest", None)
        return ingest is not None and ingest.state == "failed"

    @property
    def refused(self) -> str | None:
        """What its provider sent instead of a stream ("a web page"), when
        that ended its connection (core/dvr_ingest.py's NotAStream)."""
        return getattr(self.ingest, "refused", None)

    @property
    def frozen(self) -> bool:
        return self._frozen

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def trimmed(self) -> bool:
        return self.store.trimmed

    @property
    def streaming(self) -> bool:
        """It has a provider connection (or is opening one)."""
        return not (self._closed or self._frozen)

    # -- recording -----------------------------------------------------------

    def record(self, path: str | Path, from_time: float | None = None
               ) -> BufferRecorder:
        """Record into *path* from wall-clock *from_time* (None: live) on."""
        if not self.streaming:
            raise RuntimeError("DVR session is not streaming")
        # A little before the picture asked for: the recording begins on
        # the key frame at or before it (KeyframeStart), not after it.
        first = (self.store.segment_at(from_time - self.KEY_LEAD)
                 if from_time is not None else None) \
            or self.live_segment() or self.store.newest()
        if first is None:
            raise RuntimeError("DVR buffer holds nothing yet")
        rec = BufferRecorder(self.store, path, first,
                             on_done=self._recording_ended)
        with self._lock:
            self.recorders.append(rec)
        rec.start()
        log.info("DVR: recording from the buffer, %.0f s back",
                 max(0.0, time.time() - first.t0))
        return rec

    @property
    def recording(self) -> bool:
        with self._lock:
            return any(r.alive and not r.stopping for r in self.recorders)

    def hold(self, who: str) -> None:
        """*who* reads the buffer from elsewhere (a cast): left by the
        player, it goes on streaming until let go."""
        with self._lock:
            self._holds.add(who)

    def let_go(self, who: str) -> None:
        with self._lock:
            if who not in self._holds:
                return
            self._holds.discard(who)
        cb = self.on_recording_done
        if cb is not None:
            cb(self)

    @property
    def held(self) -> bool:
        with self._lock:
            return bool(self._holds)

    def held_by(self, who: str) -> bool:
        with self._lock:
            return who in self._holds

    def only_held_by(self, who: str) -> bool:
        """*who*'s hold and no other's - whoever records from it."""
        with self._lock:
            return self._holds == {who}

    def held_only_by(self, who: str) -> bool:
        """*who* alone keeps it streaming: no other hold, no recording (the
        server mode's restream, which the app's own count leaves out)."""
        with self._lock:
            return self._holds == {who} and not any(
                r.alive and not r.stopping for r in self.recorders)

    def _recording_ended(self, rec: BufferRecorder) -> None:
        with self._lock:
            if rec in self.recorders:
                self.recorders.remove(rec)
        cb = self.on_recording_done
        if cb is not None:
            cb(self)

    # -- freeze and resume ---------------------------------------------------

    def freeze(self) -> None:
        """Nobody watches it: the provider connection now, the server behind
        it; the history stays. What follows a resume is a run of its own."""
        if self._closed or self._frozen:
            return
        with self._lock:
            self._frozen = True
            ingest, server = self.ingest, self.server
            self.server = None
            self.connections += ingest.connections
            self.store.pause_input()
            if server is not None:
                server.stopping = True
        ingest.stop()
        if getattr(ingest, "alive", False):
            self._draining = ingest

        def finish() -> None:
            # At most one connection is draining. Another quick return
            # replaces the pending reader, never opening an extra one.
            while not self._closed and getattr(ingest, "alive", False):
                ingest.join(0.25)
            with self._lock:
                if self._draining is ingest:
                    self._draining = None
                    if not self._closed and not self._frozen:
                        self.store.resume_input()
                        self.ingest.start()
            if server is not None:
                server.close()

        t = threading.Thread(target=finish, name="dvr-freeze", daemon=True)
        self._freezing = t
        t.start()
        log.info("DVR: %s left - history kept, provider connection closed",
                 self._label())

    def resume(self, url: str | None = None,
               ingest_factory: IngestFactory | None = None) -> None:
        """Watched again: a new provider connection, after a gap."""
        if self._closed or not self._frozen:
            return
        self.url = url or self.url
        if ingest_factory is not None:
            self._factory = ingest_factory
        self.server = LocalServer(self.store, self._gave_up)
        self.ingest = self._factory(self.url, self.store)
        if self.any_private and hasattr(self.ingest, "private"):
            self.ingest.private = True
        with self._lock:
            self._frozen = False
            if self._draining is None:
                self.store.resume_input()
                self.ingest.start()
        log.info("DVR: %s again - its history kept", self._label())

    @property
    def let_go_of(self) -> bool:
        """Frozen, and its provider connection really closed."""
        with self._lock:
            return self._frozen and self._draining is None and not getattr(self.ingest, "alive", False)

    def expire(self) -> None:
        self.store.expire()

    def _label(self) -> str:
        span = self.store.span()
        held = 0.0 if span is None else span[1] - span[0]
        return f"channel ({held / 60:.1f} min held)"

    # -- end -----------------------------------------------------------------

    def close(self) -> None:
        """The provider connection now; the rest (recordings, server, files)
        behind it, off the caller's thread."""
        if self._closed:
            return
        self._closed = True
        with self._lock:
            recs = list(self.recorders)
        for r in recs:
            r.stop()
        self.ingest.stop()
        self._closing = threading.Thread(target=self._finish, args=(recs,),
                                         name="dvr-close", daemon=True)
        self._closing.start()

    def purge(self) -> None:
        """Closed, and nothing reads it: its files off the disk now, on the
        caller's thread - the app is ending, and the thread that would
        delete them may not get to. What a reader still has open (Windows)
        is left to that thread."""
        if not self._closed:
            return
        with self._lock:
            if self.recorders:
                return          # they write what they hold first (_finish)
        self.store.close()
        shutil.rmtree(self.store.root, ignore_errors=True)

    def join(self, timeout: float) -> None:
        """Wait for a closed session's files to be gone, at most *timeout*."""
        t = self._closing
        if t is not None:
            t.join(max(0.0, timeout))

    def _finish(self, recs: list[BufferRecorder]) -> None:
        for r in recs:
            r.join(5.0)         # what they hold is written first
        if self._freezing is not None:
            self._freezing.join(6.0)
        self.store.close()
        if self.server is not None:
            self.server.close()
        self.ingest.stop(wait=5.0)
        self.store.wipe()
        log.info("DVR: session closed, %d provider connection(s) in all",
                 self.connections + self.ingest.connections)
