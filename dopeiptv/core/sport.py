"""What sport is on now and later across a source's channels - the Guide
page's Sport view (ui/epg_grid.py, ui/sport_list.py) and TV mode's Home
(ui/tv_mode.py). No Qt.

Built from what the guide says of each programme (core/genres.py: its
categories), only from a guide already in memory: the caller hands in the
airings it found there (providers/epg.XmltvGuide.airings_where) - nothing is
loaded or downloaded for this view.

The channels the airings come from are the ones the lists show: hidden and
locked categories, rows hidden by hand and a kids profile's limits are the
caller's, as everywhere else. The guide offset (Settings > Guide, a source's
own with Nerd) is *delay_s*: a programme the guide lists at 18:00 airs at
18:00 plus the offset, which is the time shown and the time "on now" is
judged by - as the channel card has it.

An event on several channels at once (a match on a channel's HD and SD
copies) is one event with every channel (``Event.channels``), the first in
the lists' order; at most ``MOST`` events, those on now first, then the
soonest.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterable

from . import num
from .genres import fold

#: How far ahead the view reaches: the rest of today and tomorrow's
#: daytime, whatever the hour.
AHEAD_S = 24 * 3600
#: The most events kept, and the most channels one event names.
MOST = 300
CHANNELS_MOST = 12
#: A title is compared folded and cut to this many characters.
TITLE_MAX = 200

NOW, TODAY, TOMORROW = "now", "today", "tomorrow"
#: The sections, in the order they are shown.
SECTIONS = (NOW, TODAY, TOMORROW)


@dataclass(frozen=True)
class Event:
    """One sport programme: its title, when it airs (the guide's times plus
    its offset, seconds since the epoch), the channels it is on (the lists'
    rows, the first to play) and the first one's guide entry in clock time."""
    title: str
    start: float
    stop: float
    channels: tuple[dict, ...] = field(default_factory=tuple)
    entry: dict = field(default_factory=dict, compare=False, hash=False)

    @property
    def channel(self) -> dict:
        return self.channels[0] if self.channels else {}

    def on_now(self, now: float) -> bool:
        return self.start <= now < self.stop

    def progress(self, now: float) -> float | None:
        """How far into it *now* is, 0..1 - None before it begins."""
        if now < self.start or self.stop <= self.start:
            return None
        return max(0.0, min(1.0, (now - self.start) / (self.stop - self.start)))


def window(now: float | None = None, delay_s: int = 0,
           ahead_s: int = AHEAD_S) -> tuple[float, float]:
    """The span of the guide's own times to look through: from *now* in the
    guide's time (the time less its offset) to *ahead_s* after it."""
    now = time.time() if now is None else now
    start = now - delay_s
    return start, start + ahead_s


def events(airings: Iterable[tuple[dict, dict]], now: float | None = None,
           delay_s: int = 0, ahead_s: int = AHEAD_S, most: int = MOST) -> list[Event]:
    """The sport *airings* (channel row, guide entry - in the lists' order)
    as events: one per title and start, those over by *now* or beginning
    past *ahead_s* left out; on now first by when they began, then the rest
    by when they begin; at most *most*."""
    now = time.time() if now is None else now
    found: dict[tuple[str, float], list[Any]] = {}
    order: list[tuple[str, float]] = []
    for ch, p in airings:
        if not isinstance(ch, dict) or not isinstance(p, dict):
            continue
        title = str(p.get("title") or "").strip()
        a = num.number(p.get("start_timestamp"))
        b = num.number(p.get("stop_timestamp"))
        if a is None or b is None:
            continue
        start, stop = a + delay_s, b + delay_s
        if not title or stop <= now or stop <= start or start > now + ahead_s:
            continue
        key = (fold(title[:TITLE_MAX]), start)
        got = found.get(key)
        if got is None:
            found[key] = [title, start, stop, [ch], p]
            order.append(key)
        elif len(got[3]) < CHANNELS_MOST and not any(c is ch for c in got[3]):
            got[3].append(ch)
    # The menu acts on the first channel. Its own end (a simulcast may
    # run longer) and the guide offset must agree with the times shown.
    out = [Event(t, s, e, tuple(chs), dict(p, start_timestamp=s, stop_timestamp=e))
           for t, s, e, chs, p in
           (found[k] for k in order)]
    out.sort(key=lambda ev: (not ev.on_now(now), ev.start, fold(ev.title)))
    return out[:max(0, most)]


def section_of(event: Event, now: float) -> str:
    """Which section *event* is shown under: on now, later today or
    tomorrow (by the local calendar; nothing reaches past it, AHEAD_S)."""
    if event.on_now(now):
        return NOW
    today = datetime.fromtimestamp(now).date()
    return TODAY if datetime.fromtimestamp(event.start).date() <= today else TOMORROW


def sections(evs: Iterable[Event], now: float | None = None) -> list[tuple[str, list[Event]]]:
    """*evs* under their sections, in ``SECTIONS``' order, an empty section
    left out."""
    now = time.time() if now is None else now
    by: dict[str, list[Event]] = {s: [] for s in SECTIONS}
    for ev in evs:
        by[section_of(ev, now)].append(ev)
    return [(s, by[s]) for s in SECTIONS if by[s]]


def changed(old: list[Event], new: list[Event]) -> bool:
    """Include the channel rows in order: a filter can leave the identical
    schedule on another channel or source, which Enter must then tune."""
    return old != new
