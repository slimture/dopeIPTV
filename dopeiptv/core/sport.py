"""What sport is on now and later across a source's channels - the Guide
page's Sport view (ui/epg_grid.py, ui/sport_list.py) and TV mode's Home
(ui/tv_mode.py). No Qt.

Built from the guide's categories (core/genres.py) and, for display only,
clear fixtures in its titles. The caller hands in airings from a guide
already in memory (providers/epg.XmltvGuide.airings_where).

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

import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterable

from . import num
from .genres import fold

#: How far ahead the view reaches: the rest of today and tomorrow's
#: daytime, whatever the hour.
AHEAD_S = 24 * 3600
#: The most events kept, and the most channels one event names.
MOST = 300
CHANNELS_MOST = 12
#: Oversized titles are never grouped based on a shared prefix.
TITLE_MAX = 200

NOW, TODAY, TOMORROW = "now", "today", "tomorrow"
#: The sections, in the order they are shown.
SECTIONS = (NOW, TODAY, TOMORROW)

# A dash or "versus" alone also matches film titles, dates and ordinary
# subtitles. Require a named competition or sport, or club marks on both
# sides. Use whole words and keep the two guide fields separate.
_PAIR = re.compile(r"[–—]|\s(?:-|vs?\.?|mot|gegen|contra|@)\s", re.IGNORECASE)
_CONTEXT = re.compile(
    r"\b(?:allsvenskan|damallsvenskan|superettan|svenska cupen|shl|sdhl|hockeyallsvenskan|"
    r"premier league|champions league|europa league|bundesliga|la liga|serie a|ligue 1|"
    r"nhl|nba|nfl|mlb|uefa|fifa|fotboll|football|soccer|fussball|futbol|"
    r"ishockey|hockey|handboll|handball|innebandy|basketball|rugby|tennis|cricket)\b")
_CLUB = re.compile(r"\b(?:aik|ifk|mff|ff|fk|fc|bk|psg|hc)\b")
_REPORT = re.compile(
    r"\b(?:nyheter|sportnytt|news|studio|highlights|hojdpunkter|sammandrag|magasin|magazine|"
    r"preview|review|recap|infor|analys|analysis|dokumentar|documentary|film|movie|trailer|"
    r"episode|avsnitt|eftersnack|uppsnack|sportnyheter|resultat|reportage|presskonferens)\b")
_LABEL = re.compile(r"\b(?:live|direkt|hd|uhd|final|semifinal|kvartsfinal)\b|\b\d{1,2}\s*[-–:]\s*\d{1,2}\b")
_NAME = re.compile(r"[^\W\d_]{2,}")


def fixture(title: str, subtitle: str = "") -> bool:
    """Conservative title fallback for display, never for automatic bookings."""
    if (not isinstance(title, str) or not title or len(title) > TITLE_MAX
            or not isinstance(subtitle, str) or len(subtitle) > TITLE_MAX
            or not (_PAIR.search(title) or _PAIR.search(subtitle) or "-" in title or "-" in subtitle)):
        return False
    fields = (fold(title), fold(subtitle))
    if any(_REPORT.search(s) for s in fields):
        return False
    context = any(_CONTEXT.search(s) for s in fields)
    if not context and not any(_CLUB.search(s) for s in fields):
        return False
    for text in fields:
        names = _LABEL.sub("", _CONTEXT.sub("", text)).strip(" :|–—-")
        sides = _PAIR.split(names, maxsplit=2)
        if context and len(sides) == 2 and all(_NAME.search(s) for s in sides):
            return True
        # Also allow "AIK-Malmö FF", without taking a hyphenated word
        # such as "pre-game" for a pair of teams.
        if len(sides) == 1:
            sides = names.split("-", 2)
        if len(sides) == 2 and all(_CLUB.search(s) for s in sides):
            return True
    return False


@dataclass(frozen=True)
class Event:
    """One sport programme: its title, when it airs (the guide's times plus
    its offset, seconds since the epoch), the channels it is on (the lists'
    rows, the first to play) and the first one's guide entry in clock time."""
    title: str
    start: float
    stop: float
    channels: tuple[dict, ...] = field(default_factory=tuple)
    entry: dict = field(default_factory=dict, hash=False)
    entries: tuple[dict, ...] = field(default_factory=tuple, hash=False)
    truncated: bool = False

    @property
    def label(self) -> str:
        sub = str(self.entry.get("subtitle") or "").strip()
        return f"{self.title} · {sub}" if sub and sub != self.title else self.title

    def for_channel(self, index: int) -> Event:
        """A single simulcast with that channel's own times and programme facts."""
        entry = self.entries[index] if self.entries else self.entry
        return Event(str(entry.get("title") or self.title), self.start,
                     entry.get("stop_timestamp", self.stop), (self.channels[index],),
                     entry, (entry,))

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


def identity(entry: dict) -> tuple:
    """Compare matches on the same clock, including simultaneous league games."""
    title = str(entry.get("title") or "").strip()
    sub = str(entry.get("subtitle") or "").strip()
    return (fold(title) if len(title) <= TITLE_MAX else title, entry["start_timestamp"],
            fold(sub), str(entry.get("description") or "") if not sub else "",
            *(str(entry.get(k) or "") for k in ("season", "episode", "part", "programme_id")))


def events(airings: Iterable[tuple[dict, dict]], now: float | None = None,
           delay_s: int = 0, ahead_s: int = AHEAD_S, most: int = MOST) -> list[Event]:
    """The sport *airings* (channel row, guide entry - in the lists' order)
    as events: matching programmes at one start, those over by *now* or beginning
    past *ahead_s* left out; on now first by when they began, then the rest
    by when they begin; at most *most*."""
    now = time.time() if now is None else now
    found: dict[tuple, list[tuple[dict, dict]]] = {}
    truncated = set()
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
        entry = dict(p, start_timestamp=start, stop_timestamp=stop)
        key = identity(entry)
        group = found.setdefault(key, [])
        if any(c is ch for c, _entry in group):
            continue
        if len(group) >= CHANNELS_MOST:
            truncated.add(key)
            continue
        group.append((ch, entry))
    out = []
    for key, group in found.items():
        first = group[0][1]
        out.append(Event(str(first["title"]).strip(), first["start_timestamp"],
                         first["stop_timestamp"], tuple(c for c, _p in group),
                         first, tuple(p for _c, p in group), key in truncated))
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
