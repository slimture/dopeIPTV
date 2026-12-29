"""A multiview cell's live channel opened again by itself after its stream
dropped (``CellReconnect``, one per cell; the cell is ui/multiview_cell.py).

The server ending a live stream left the cell on its last picture for good.
Now the cell lets go of what is left of the old stream at once, shows its
spinner and opens the same channel again after a short wait - a second, then
longer each time, half a minute at most - for as long as the person leaves it
there. At most one try is ever waiting. Before each, the window is asked
(``mw_multiview._mv_may_reopen``): Settings' automatic reconnect, offline
mode, and whether the account has room - one connection is the rule, so a
try that would be one too many waits instead.

Only a channel that played here: one that never started says so as before,
and a film, a file or an archive's programme that ends has ended.
"""
from __future__ import annotations

import time
from typing import Any

from PyQt6.QtCore import QTimer

from ..core.log import log

#: How long before each try (s); the last one again and again.
WAITS = (1.0, 2.0, 4.0, 8.0, 15.0, 30.0)
#: Played this long, the stream is well again: the waits start over (s).
WELL_S = 20.0
#: What the player says of the end is not read sooner after a load: it may be the
#: stream's before it (s).
SETTLE_S = 1.0


class CellReconnect:
    def __init__(self, cell: Any) -> None:
        self.cell = cell
        #: The channel in the cell is live, and has played here.
        self.live = False
        self.played = False
        #: Dropped, and to be opened again: the timer runs, or its address
        #: is asked for.
        self.waiting = False
        #: Dropped, and the person pressed pause: nothing until they press
        #: play.
        self.held = False
        self.tries = 0
        #: Ends every answer asked for before (an address on its way).
        self.gen = 0
        self._loaded_at = 0.0
        self._well_since: float | None = None
        self._closed = False
        self._timer = QTimer(cell)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._due)

    # -- what the cell tells -------------------------------------------------------

    def new_stream(self, live: bool) -> None:
        """Another stream was put in the cell, or it was emptied."""
        self.cancel()
        self.live = bool(live)
        self.played = False
        self.tries = 0

    def loading(self) -> None:
        """The player is given a stream now (a try's own too): nothing is waited
        for any more."""
        self.cancel()
        self._loaded_at = time.monotonic()
        self._well_since = None

    def settled(self) -> bool:
        """What the player says is of the stream it was given last."""
        return time.monotonic() - self._loaded_at >= SETTLE_S

    def cancel(self) -> None:
        self.gen += 1
        self._timer.stop()
        self.waiting = self.held = False

    def close(self) -> None:
        """The cell goes, for good."""
        self._closed = True
        self.cancel()

    def look(self, m: Any) -> None:
        """The cell's state poll. The player keeps the last picture of a stream that
        ended (keep-open) and says so here alone, with no end-file."""
        if not self.live or self.waiting or self.held:
            return
        now = time.monotonic()
        if now - self._loaded_at < SETTLE_S:
            return
        try:
            if m.eof_reached is True:
                self.dropped()
                return
            playing = not m.core_idle and m.time_pos is not None
        except Exception:
            return
        if not playing:
            self._well_since = None
            return
        self.played = True
        if self._well_since is None:
            self._well_since = now
        elif now - self._well_since >= WELL_S:
            self.tries = 0

    def wanted(self) -> bool:
        """Whether a channel is to be opened again by itself (Settings)."""
        return bool(self._ask("_mv_auto_reconnect", True))

    def dropped(self) -> bool:
        """The stream ended or failed. True when it is opened again by
        itself: the old one let go of now, a try armed."""
        c = self.cell
        if self._closed or not self.live or not self.played or c.url is None \
                or c._ts_seg_start is not None:
            return False
        if self.waiting or self.held:
            return True
        if not self._ask("_mv_auto_reconnect", True):
            c.say_dropped()
            self.live = False           # ended, and left as it is
            return False
        c.let_go()
        self._arm()
        return True

    # -- the person ------------------------------------------------------------------

    def pause_pressed(self) -> bool:
        """Pause while a try waits: no more tries. Play after that: one now.
        False when neither is the case - the cell pauses as ever."""
        if self.waiting:
            self.cancel()
            self.held = True
            self.cell.show_held()
            return True
        if self.held:
            self.held = False
            self.now()
            return True
        return False

    def now(self) -> None:
        """A try without the wait (LIVE, or play again)."""
        self.cancel()
        self.waiting = True
        self.cell.show_waiting()
        self._timer.start(0)

    # -- the tries --------------------------------------------------------------------

    def _ask(self, name: str, default: Any, *args: Any) -> Any:
        grid = self.cell._grid()
        fn = getattr(getattr(grid, "_owner", None), name, None)
        return fn(*args) if callable(fn) else default

    def _arm(self) -> None:
        wait = WAITS[min(self.tries, len(WAITS) - 1)]
        self.waiting = True
        self.cell.show_waiting()
        self._timer.start(int(wait * 1000))

    def _due(self) -> None:
        c = self.cell
        if self._closed or not self.waiting or c.url is None:
            return
        if not self._ask("_mv_auto_reconnect", True):
            self.cancel()
            self.live = False
            c.say_dropped()
            return
        self.tries += 1
        if not self._ask("_mv_may_reopen", True, c):
            self._arm()                 # no room, or offline: looked at again
            return
        self.gen += 1
        gen = self.gen
        # A portal's link is good once: a new one asked for off the window's
        # thread; every other source's address is the one it had.
        if not self._ask("_mv_fresh_address", False, c, lambda url: self._came(gen, url)):
            self._open(c._live_url)

    def _came(self, gen: int, url: str) -> None:
        if self._closed or gen != self.gen or not self.waiting:
            return
        if not url or not self._ask("_mv_may_reopen", True, self.cell):
            self._arm()
            return
        self._open(url)

    def _open(self, url: str) -> None:
        log.info("multiview: cell %s opens its channel again, try %d",
                 self.cell.number, self.tries)
        if not self.cell.reopen(url):
            self._arm()
