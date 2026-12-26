"""Hold a viewer's alignment between independent players, without an absolute clock.

Samples in one group are taken together. Compare elapsed media time from
each playhead's own starting point. For live streams only, the viewer can
first choose to equalise the amounts buffered ahead of each playhead.
This measures player delay. Broadcasters can capture frames at different times.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Position:
    at: float
    back: int
    forward: int
    paused: bool
    edge: float | None = None

    def allows(self, seconds: float) -> bool:
        return -self.back <= seconds <= self.forward


class Alignment:
    """One enabled group. All times except media positions use a monotonic clock."""

    def __init__(self, states: tuple[Position, ...], now: float, live: bool) -> None:
        self.live = live
        self._initial = states if live else ()
        self._since = self._last = now
        self._anchors = self._positions = tuple(p.at for p in states)
        self._drifting = 0
        self._corrected: float | None = None

    def due(self, now: float) -> bool:
        # A seek needs a little time to settle before it can be judged.
        delay = 2 if self._last == self._corrected else .9
        return now - self._last >= delay

    def update(self, states: tuple[Position, ...], now: float) -> tuple[float | None, ...] | None:
        """Absolute targets for faster players, () to wait or None to stop.

        Never chase a stalled decoder, jump across a gap, or repeatedly
        seek a player that did not respond to the previous correction.
        """
        dt = now - self._last
        # Decoding up to the exact place takes a busy computer a moment, in
        # which a corrected player stands still: late then, not unwell.
        late = 2.0 if self._last == self._corrected else .5
        if (len(states) != len(self._anchors) or len(states) < 2 or not 0 < dt <= 4
                or any(p.paused or not -late <= (p.at - prev) - dt <= .5
                       for p, prev in zip(states, self._positions, strict=True))):
            return None
        self._last = now
        self._positions = tuple(p.at for p in states)
        initial = self._initial
        if initial:
            elapsed = now - self._since
            if elapsed < 3:
                return ()
            # A static cache end or a burst from a file cannot serve as
            # an advancing live edge. Each edge has its own PTS origin.
            delays = []
            for p, old in zip(states, initial, strict=True):
                if (p.edge is None or old.edge is None
                        or abs((p.edge - old.edge) - elapsed) > 1):
                    return None
                delays.append(p.edge - p.at)
            longest = max(delays)
            adjustments = [longest - delay for delay in delays]
            self._initial = ()
        else:
            progress = [p.at - anchor for p, anchor in zip(states, self._anchors, strict=True)]
            slowest = min(progress)
            adjustments = [t - slowest for t in progress]
            drift = max(adjustments)
            if drift < .65:
                self._drifting = 0
                return ()
            if drift > 3:
                return None
            if self._corrected is not None and now - self._corrected < 20:
                return ()           # what the last correction left: not chased, looked at again later
            self._drifting += 1
            if self._drifting < 3:
                return ()

        # Rewind only, within the current contiguous cache of *every*
        # affected player. Do not silently clamp an unsafe group action.
        if any(not p.allows(-d) for p, d in zip(states, adjustments, strict=True) if d >= .35):
            return None
        targets = tuple(p.at - d if d >= .35 else None
                        for p, d in zip(states, adjustments, strict=True))
        self._drifting = 0
        self._positions = tuple(
            p.at if target is None else target for p, target in zip(states, targets, strict=True))
        if initial:
            self._anchors = self._positions
        if any(t is not None for t in targets):
            self._corrected = now
            return targets
        return ()
