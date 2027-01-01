"""When a channel started through the home server reached its device, step
by step: what is slow - the provider, this computer, the network or the
device itself - read out of one line in the log."""
from __future__ import annotations

import time
from typing import Any

from .dvr_record import KeyframeStart


class StartTimes:
    """One stream's first seconds, counted from *asked*, when the device
    asked for the channel. ``sent`` after each piece handed to the network,
    ``line`` the words once ``WATCH`` seconds of sending have gone (or the
    stream ended before). No channel, no address."""

    WATCH = 3.0
    MARKS = (1.0, 3.0)
    #: A picture to start from is looked for this far in.
    LOOK = 8 * 1024 * 1024

    def __init__(self, asked: float, session: Any, clock: Any = time.monotonic) -> None:
        self._clock = clock
        self._asked = asked
        self._session = session
        self._read = clock()
        self._first: float | None = None
        self._bytes = 0
        self._at: list[tuple[float, int, int]] = []
        self._scan: KeyframeStart | None = KeyframeStart()
        self._key: tuple[float, int] | None = None

    def sent(self, data: bytes) -> bool:
        """*data* went to the device; True once the line can be written."""
        now = self._clock()
        if self._first is None:
            self._first = now
        self._bytes += len(data)
        if self._scan is not None:
            self._scan.feed(data)
            if self._scan.found:
                self._key = (now, self._scan.skipped)
            if self._scan.done or self._bytes >= self.LOOK:
                self._scan = None
        while len(self._at) < len(self.MARKS) and now - self._first >= self.MARKS[len(self._at)]:
            came = int(getattr(self._session.store, "run_bytes", 0))
            self._at.append((self.MARKS[len(self._at)], came, self._bytes))
        return now - self._first >= self.WATCH

    def _ms(self, at: float | None) -> str:
        return "-" if at is None or at < self._asked else f"{1000 * (at - self._asked):.0f} ms"

    def line(self) -> str:
        ingest = self._session.ingest
        parts = [f"provider asked {self._ms(getattr(ingest, 'asked_at', None))}",
                 f"answered {self._ms(getattr(ingest, 'answered_at', None))}",
                 f"first bytes {self._ms(getattr(ingest, 'first_at', None))}",
                 f"the device read {self._ms(self._read)}",
                 f"first sent {self._ms(self._first)}"]
        parts.append("no picture to start from seen" if self._key is None else
                     f"a picture to start from {self._ms(self._key[0])}, {self._key[1] / 1e6:.1f} MB in")
        parts += [f"after {s:.0f} s {came / 1e6:.1f} MB had come and {out / 1e6:.1f} MB was sent"
                  for s, came, out in self._at]
        return "; ".join(parts)
