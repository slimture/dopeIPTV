"""Settings sync for ``dopeiptv --server`` (headless.py) - a computer of the
household alone, without a window: a NAS, a container - and the first round
``dopeiptv --pair`` runs (dopeiptv/terminal.py).

What it syncs is the sources and the household's settings (``CATS``) - of
them only what the person chose, where a choice is stored (``cats_of``: the
window's chips are this computer's choice, window or not) -, never
a profile's own nor a ``downloads_`` key (core/sync.Context.household,
SETTINGS_DENY_PREFIX): the server serves the household's sources, and
nobody watches as a profile there. What a round brings is put in place as
the window puts it (core/sync.apply) - and a playlist's connection settings
the copy has otherwise than here (its proxy, headers, address rewrite, a
trusted certificate...) stay as they are here, as they do in the window
(core/sync.hold_back): a server cannot ask, so they wait, logged by which
settings they are, never by their values, and counted for its page
(``ServerSync.waiting``) until ``dopeiptv --sync-review`` on its terminal
looks at them (dopeiptv/terminal.py).

``ServerSync`` runs the rounds: at the start, every half hour (``PERIOD``),
soon again after a round that left something to do, later again after one
that failed (``_BACKOFF``) - each on a thread of its own, the event loop
never waiting; the settings read and written under the host's lock (the
server's threads share them). It reads the settings again at every look
(headless.py: every ``LOOK_S``), so a sync code a ``dopeiptv --pair`` in
another process stored is taken up within that, no restart. It does nothing
while offline mode is on, while the app's window runs on this computer (the
window syncs - its presence among the recordings' claims), nor in a
``--standby`` run (the window's stand-in for recordings alone). A copy last
saved more than core/sync.STALE_DAYS ago, handed to a server that joins
again after a restore, is not taken - a server cannot ask whether to - and
waits until another computer of the household has synced since; a modified
build asks nothing of dopeiptv.org at all (core/build_check.allowed).

A paired admin may hand a running server the code over its API
(services/server_settings.py, ``POST /api/v1/sync/join``): that join's round
and the server's own never run at once in this process (``ROUND``) - a
round due meanwhile is tried again soon, a join is told busy.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..core import offline, sync, sync_devices
from ..core.log import log

#: What a computer of the household alone syncs, at most (cats_of()).
CATS = ("settings", "sources")
#: Seconds between two rounds, as the window's.
PERIOD = 30 * 60
#: How often headless.py asks whether a round is due (seconds).
LOOK_S = 30.0
#: After a round that left something to do (a playlist kept its own, a
#: change that came while it ran): the next this soon.
SOON_S = 5.0
_BACKOFF = (60, 120, 300, 900, 1800)
#: A miss that trying again soon will not mend.
_STUCK = ("refused", "newer", "read", "big", "full", "modified", "stale", "none")
#: One round at a time in this process: the server's own, or the join a
#: paired admin asked for over the API (services/server_settings.py) - the
#: other waits (a round: soon again) or is told busy (a join).
ROUND = threading.Lock()


def context(settings: Any, state: sync.State) -> sync.Context:
    """What syncs on a computer of the household alone: its settings as
    they are stored, its sources, what waits for a person (*state*'s)."""
    from ..core.stores import PlaylistStore
    return sync.Context(settings, None, PlaylistStore(settings), held=state.held,
                        household=True)


def cats_of(settings: Any) -> tuple[str, ...]:
    """What a round syncs here: of CATS what was chosen in the window, all of
    it on a computer where nobody ever chose (``--pair`` alone)."""
    if settings.value(sync.K_CATS) is None:
        return CATS
    chosen = sync.chosen(settings)
    return tuple(c for c in CATS if c in chosen)


def forget_unchosen(state: sync.State, cats: tuple[str, ...]) -> bool:
    """What of CATS is not synced out of *state* - forgotten, not removed: the
    copy on the site keeps it, and chosen again it starts from what is there.
    What only the window syncs stays as the window left it."""
    return state.limit_to({*sync.CATEGORIES, sync.FOLLOWS} - (set(CATS) - set(cats)))


def held_note(changes: list[sync.HeldChange]) -> str:
    """The log's line for connection settings that wait: how many sources,
    and which settings - never a value."""
    names = sorted({s for c in changes for s in c.settings})
    return (f"sync: connection settings the synced copy has for {len(changes)} source(s) "
            f"wait - {', '.join(names)}: a server takes none of them unasked")


def run_round(settings: Any, lock: Any, state: sync.State, raw: bytes,
              endpoint: str | None = None, stale_ok: bool = False,
              join: bool = False) -> tuple[sync.RoundResult, sync.Applied]:
    """One round for the code *raw*, blocking - a worker's, or the
    terminal's: the copy fetched, what is here merged in and put back, what
    came put in place, *state* written. Raises core/sync.SyncError. A copy
    last saved long ago is not taken by a computer new to it (*state*
    fresh) unless *stale_ok* - SyncError "stale". *join*: ``dopeiptv
    --pair``'s first round - the sync code is stored only with what came,
    once it came, and only after the state, so a running server that sees
    the code finds the round already done."""
    _slot, key = sync.derive(raw)
    with lock:
        settings.sync()
        cats = cats_of(settings)
        forget_unchosen(state, cats)
        snap = sync.collect(context(settings, state), cats)
        state.adopt(snap)
        if state.name_device() and not join:
            # Before the site has it: known again after a stop in between.
            sync.write_private(state.path, state.dump())
        mine = sync_devices.Mine(state.device, sync_devices.value_here(
            settings, sync.system_of(), sync_devices.server_kind(state.devices(), state.device)))
    now = int(time.time())
    try:
        result = sync.round_trip(sync.Remote.of(raw, endpoint), key, state.doc, snap, cats, now=now,
                                 fresh=state.fresh, joining=state.joining,
                                 seen=frozenset(state.seen), bind=not state.bound,
                                 stale_ok=stale_ok or not state.fresh, had=state.had,
                                 mine=mine)
    except sync.SyncError as e:
        state.missed(snap, cats, now, e.sent)
        raise
    with lock:
        settings.sync()
        # One turned off while the round ran is not put in place either.
        now_cats = cats_of(settings)
        cats = tuple(c for c in cats if c in now_cats)
        ctx = context(settings, state)
        applied, keep = sync.apply(ctx, result, snap, sync.collect(ctx, cats), cats)
        state.doc, state.version = keep, result.version
        state.device = result.device
        state.took(snap, sync.collect(ctx, cats), applied)
        state.fresh = state.joining = False
        if result.uploaded:
            state.bound = True          # written with the credential: bound there
        state.seen |= sync.seen_after(cats, applied)
        forget_unchosen(state, cats)
        sync.write_private(state.path, state.dump())
        if join:
            settings.setValue(sync.K_CODE, sync.format_code(raw))
            if settings.value(sync.K_CATS) is None:
                # As the window's join sets them - with the playlists,
                # which are what this computer joined for.
                sync.set_chosen(settings, (*sync.DEFAULT_CATS, "sources"))
        settings.setValue(sync.K_LAST, int(time.time()))
        settings.sync()
    log.info("sync: done - version %d, %d bytes%s%s", result.version, result.size,
             ", sent" if result.uploaded else "", ", changed here" if applied.any() else "")
    return result, applied


class ServerSync:
    """The running server's rounds (headless.py makes one beside its
    HomeServer). ``look`` on the main thread, the round on a thread of its
    own; *lock* the host's, round the settings."""

    def __init__(self, settings: Any, lock: Any,
                 window_runs: Callable[[], bool] | None = None,
                 endpoint: str | None = None, path: Path | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.settings = settings
        self.lock = lock
        self.endpoint = endpoint
        self._window_runs = window_runs or (lambda: False)
        self._path = path
        self._clock = clock
        self._next = clock()
        self._slot = ""
        self._state: sync.State | None = None
        #: The state file as last read: another process - ``dopeiptv
        #: --sync-review``, ``--pair`` - may write it meanwhile.
        self._stamp: tuple[int, int] | None = None
        self._waiting = 0
        self._thread: threading.Thread | None = None
        self._fails = 0
        self._said: set[str] = set()

    def path(self) -> Path:
        return self._path if self._path is not None else sync.state_path()

    def busy(self) -> bool:
        t = self._thread
        return t is not None and t.is_alive()

    def look(self) -> bool:
        """(the main thread, every LOOK_S) Whether a round is due - the
        settings read again first, for a code another process stored - and
        if so started. True when one started."""
        if self.busy():
            return False
        try:
            with self.lock:
                self.settings.sync()
                raw = sync.code_of(self.settings)
                cats = cats_of(self.settings)
        except Exception as e:
            log.debug("sync: the settings not read: %s", e)
            return False
        if raw is None:
            self._slot, self._state, self._waiting = "", None, 0
            return False
        slot = sync.derive(raw)[0]
        now = self._clock()
        if slot != self._slot or self._state is None:
            self._slot = slot
            self._read_state()
            self._next, self._fails = now, 0
            log.info("sync: on - the household's sources and settings kept in step")
            if self._state is not None and self._state.held:
                self._say_held(list(self._state.held))
        elif self._file_stamp() != self._stamp:
            self._read_state()      # written by another process: what it said counts
        if now < self._next or offline.on():
            return False
        if not cats:
            return False                # nothing a server syncs is chosen
        try:
            if self._window_runs():
                return False            # the window syncs: never two rounds at once
        except Exception as e:
            log.debug("sync: whether a window runs not known: %s", e)
        state = self._state
        self._thread = threading.Thread(target=self._run, args=(raw, state),
                                        name="server-sync", daemon=True)
        self._thread.start()
        return True

    def _file_stamp(self) -> tuple[int, int] | None:
        try:
            st = self.path().stat()
        except OSError:
            return None
        return st.st_mtime_ns, st.st_size

    def _read_state(self) -> None:
        """The state as its file has it now, and what waits counted."""
        self._stamp = self._file_stamp()
        self._state = sync.State.load(self.path(), self._slot)
        self._count()

    def _count(self) -> None:
        from ..core.stores import PlaylistStore
        state = self._state
        try:
            with self.lock:
                changes = sync.held_changes(PlaylistStore(self.settings),
                                            state.held) if state is not None else []
        except Exception as e:
            log.debug("sync: what waits not counted: %s", e)
            return
        self._waiting = sum(len(c.rows) for c in changes)

    def waiting(self) -> int:
        """(any thread: the page's) How many connection settings from sync
        wait for a person, as last counted - 0 while sync is off."""
        return self._waiting if self._slot else 0

    def _run(self, raw: bytes, state: sync.State) -> None:
        if not ROUND.acquire(blocking=False):
            # A join a paired admin asked for runs: this round waits for it.
            self._next = self._clock() + SOON_S
            return
        try:
            _result, applied = run_round(self.settings, self.lock, state, raw, self.endpoint)
        except sync.SyncError as e:
            self._failed(e)
            return
        except Exception:
            log.warning("sync: round failed", exc_info=True)
            self._failed(sync.SyncError("fail"))
            return
        finally:
            ROUND.release()
        self._fails = 0
        self._said.discard("stale")
        again = applied.skipped or applied.again
        self._next = self._clock() + (SOON_S if again else PERIOD)
        if applied.sources:
            from ..core.stores import PlaylistStore
            with self.lock:
                n = len(PlaylistStore(self.settings).playlists())
            log.info("sync: the sources changed - %d now", n)
        if applied.held:
            self._say_held(sorted(applied.held))
        self._stamp = self._file_stamp()    # its own write: nothing to read again
        self._count()

    def _say_held(self, pids: list[str]) -> None:
        from ..core.stores import PlaylistStore
        try:
            with self.lock:
                changes = [c for c in sync.held_changes(PlaylistStore(self.settings),
                                                        self._state.held if self._state else {})
                           if c.pid in pids]
        except Exception as e:
            log.debug("sync: what waits not read: %s", e)
            return
        if changes:
            log.info("%s", held_note(changes))

    def _failed(self, e: sync.SyncError) -> None:
        kind = e.kind
        if kind == "stale":
            if "stale" not in self._said:
                self._said.add("stale")
                log.warning("sync: the synced copy was last saved %d days ago - a server cannot "
                            "ask whether to take it, so it waits: it is taken once another "
                            "computer of the household has synced since", sync.age_days(e.saved))
        elif kind == "modified":
            if "modified" not in self._said:
                self._said.add("modified")
                log.warning("sync: this is not an official build of dopeIPTV - it asks nothing "
                            "of dopeiptv.org, sync included")
        else:
            log.info("sync: not done (%s)", kind)
        self._fails += 1
        wait = PERIOD if kind in _STUCK else _BACKOFF[min(self._fails, len(_BACKOFF)) - 1]
        self._next = self._clock() + wait

    def wait(self, timeout: float = 30.0) -> bool:
        """Until a round that runs has ended (the tests'; the close's).
        True when none runs any more."""
        t = self._thread
        if t is not None:
            t.join(timeout)
        return not self.busy()

    def close(self) -> None:
        """The server stops: a round that runs is given a moment to end -
        whole, its state written - and then left (its thread is a daemon)."""
        self.wait(5.0)
