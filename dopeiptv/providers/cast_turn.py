"""Whose turn it is on the TV (CastHub and its managers share one).

A cast takes seconds: the device is connected to, the converter started, the
TV's verdict waited for. Stop, something played here, or another cast may
come meanwhile. The newest wins: a cast under way is told (``cancel``), looks
between its steps (``check``) and leaves the TV as it was told to - the next
one starts once it has. Handing a stream over and stopping it never overlap
(``hands``), so a Stop is never overtaken by the stream it stops. And a Stop
ends what was there when it was asked for alone: a cast begun after it waits
until it is done (``ending``), or it would be the one stopped.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from ..i18n import LocalizedError


class CastStopped(LocalizedError):
    """The cast was stopped, or a newer one took its place."""

    def __init__(self) -> None:
        super().__init__("cast_stopped")


class CastTurn:
    #: The longest a Stop waits for a stream being handed over just now.
    HANDS_S = 8.0
    #: The longest a cast waits for a Stop asked for before it.
    ENDING_S = 15.0

    def __init__(self) -> None:
        self._count = 0
        self._mine = 0
        self._holder: int | None = None     # the thread whose cast it is
        self._waiting = 0
        self._guard = threading.Condition(threading.Lock())
        self._endings: dict[int, int] = {}  # a thread that stops -> its order
        self._running = threading.Lock()
        self._hands = threading.RLock()
        #: One up each time a TV is given a stream or told to stop by a cast:
        #: the same number after a cast that failed is a TV left as it was.
        self.touched = 0
        #: Whether the cast whose turn it is has given its TV a stream.
        self.handed = False

    def cancel(self) -> None:
        """What is under way is not wanted any more. Never waits."""
        with self._guard:
            self._count += 1
            self._guard.notify_all()

    def busy(self) -> bool:
        """A cast is on its way."""
        return self._waiting > 0

    @contextmanager
    def take(self, interrupt: Callable[[], object] | None = None) -> Iterator[None]:
        """The turn, for one cast. One under way is cancelled and waited for;
        *interrupt* ends what it may be waiting on. Again on the same thread
        (the hub, then its manager) is the same turn."""
        me = threading.get_ident()
        if self._holder == me:
            yield
            return
        with self._guard:
            self._count += 1
            mine = self._count
            self._guard.notify_all()
            self._waiting += 1
            others = self._waiting > 1
        try:
            if others and interrupt is not None:
                interrupt()
            with self._running:
                self._holder, self._mine, self.handed = me, mine, False
                try:
                    self._wait_for_endings(mine)
                    self.check()
                    yield
                finally:
                    self._holder = None
        finally:
            with self._guard:
                self._waiting -= 1

    def _wait_for_endings(self, mine: int) -> None:
        """Until every Stop asked for before order *mine* is done, or a newer
        order has made *mine* unwanted."""
        until = time.monotonic() + self.ENDING_S
        with self._guard:
            while mine == self._count and any(n < mine for n in self._endings.values()):
                left = until - time.monotonic()
                if left <= 0:
                    return
                self._guard.wait(left)

    @contextmanager
    def ending(self) -> Iterator[None]:
        """Around a whole Stop: what is under way is not wanted any more, and
        a cast begun from now on waits until this is done. Again on the same
        thread (the hub, then its managers) is the same Stop."""
        me = threading.get_ident()
        with self._guard:
            again = me in self._endings
            if not again:
                self._count += 1
                self._endings[me] = self._count
                self._guard.notify_all()
        try:
            yield
        finally:
            if not again:
                with self._guard:
                    del self._endings[me]
                    self._guard.notify_all()

    def stopped(self) -> bool:
        """Whether the cast on this thread is not wanted any more."""
        return self._holder == threading.get_ident() and self._mine != self._count

    def check(self) -> None:
        if self.stopped():
            raise CastStopped()

    @contextmanager
    def handing_over(self) -> Iterator[None]:
        """Around the call that gives the TV a stream: not made once the cast
        was stopped, and a Stop meanwhile waits for it."""
        with self._hands:
            self.check()
            self.touched += 1
            self.handed = True
            yield

    @contextmanager
    def stopping(self, wait: float = HANDS_S) -> Iterator[None]:
        """Around telling the TV to stop."""
        got = self._hands.acquire(timeout=wait)
        try:
            yield
        finally:
            if got:
                self._hands.release()
