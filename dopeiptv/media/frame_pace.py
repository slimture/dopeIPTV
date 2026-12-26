"""Uneven frames, said in the log with where their time went.

The render thread (media/video_thread.py) tells each step of a frame; a new
frame shown much later after the one before than the stream's own pace is
late. At most one line every SAY_S, and only when some were late: how many,
the longest gap, and its time split into waiting for the window's thread
(the context's gate), drawing, handing over to the screen, and the rest -
the thread not woken, or waiting for its turn in Python. It only measures:
nothing is drawn, held or dropped because of it.
"""
from __future__ import annotations

import time
from collections import Counter, deque
from collections.abc import Callable

from ..core.log import log
from .play_log import window_does

SAY_S = 2.0
#: Late: this much over the usual time between two frames, and at least this
#: many seconds of it (a 25 fps film on a 60 Hz screen is never quite even).
LATE_TIMES, LATE_S = 1.5, 0.012
#: A gap longer than this is a pause, a jump or another channel.
STOP_S = 2.0
USUAL_OF = 48
#: A step this long was a wait: what the window's thread is in is looked at.
WAITED_S = 0.010


class FramePace:
    def __init__(self, name: str, clock: Callable[[], float] = time.monotonic,
                 busy: Callable[[], str] = window_does) -> None:
        self._name, self._clock, self._ask = name, clock, busy
        self._usual = 0.0
        self._busy = ""
        self._gaps: deque[float] = deque(maxlen=USUAL_OF)
        self._last = self._woke = self._begun = self._drawn = 0.0
        self._size: tuple[int, int] | None = None
        self._since = 0.0
        self._clear()

    def _clear(self) -> None:
        self._count = self._late = self._sizes = self._again = 0
        self._worst: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
        self._in: Counter[str] = Counter()

    def _look(self) -> None:
        # Python's lock just came back from the thread that had it: the
        # window's is still in what it did, or just past it.
        if not self._busy:
            self._busy = self._ask()

    def woken(self) -> None:
        self._woke = self._clock()
        if self._usual and self._last and self._usual * LATE_TIMES < self._woke - self._last < STOP_S:
            self._look()

    def begun(self) -> None:
        self._begun = self._clock()
        if self._begun - self._woke > WAITED_S:
            self._look()

    def drawn(self) -> None:
        self._drawn = self._clock()
        if self._drawn - self._begun > WAITED_S:
            self._look()

    def rest(self) -> None:
        """Nothing to draw into: the next frame is no late one."""
        self._last = 0.0

    def shown(self, new: bool, size: tuple[int, int]) -> None:
        now = self._clock()
        if now - self._drawn > WAITED_S:
            self._look()
        if size != self._size:
            self._sizes += self._size is not None
            self._size = size
        if not new:                     # the same frame again: a new size, an overlay
            self._again += 1
            return
        busy, self._busy = self._busy, ""
        last, self._last = self._last, now
        if not last or now - last > STOP_S:
            return
        gap = now - last
        usual = sorted(self._gaps)[len(self._gaps) // 2] if len(self._gaps) >= USUAL_OF // 4 else 0.0
        self._gaps.append(gap)
        self._usual = usual
        self._count += 1
        if usual and gap > max(usual * LATE_TIMES, usual + LATE_S):
            self._late += 1
            if busy:
                self._in[busy] += 1
            if gap > self._worst[0]:
                self._worst = (gap, self._begun - self._woke, self._drawn - self._begun, now - self._drawn)
        if now - self._since < SAY_S:
            return
        if self._late:
            whole, gate, draw, flush = (1000 * each for each in self._worst)
            log.info("video: uneven - %d of %d frames late, the longest gap %.0f ms (usually %.0f): "
                     "window %.0f, drawing %.0f, screen %.0f, not woken %.0f; %d sizes, %d drawn again (%s)",
                     self._late, self._count, whole, usual * 1000, gate, draw, flush,
                     max(0.0, whole - gate - draw - flush), self._sizes, self._again, self._name)
            for what, times in self._in.most_common(3):
                log.info("video: uneven - %d with the window in %s", times, what)
        self._since = now
        self._clear()
