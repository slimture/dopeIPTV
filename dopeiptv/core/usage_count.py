"""How many copies of dopeIPTV are in use, counted without an id.

The update check (core/updates.py) asks dopeiptv.org's ``releases.json``
once a day - more often for test builds. With it the app says, in one
header (HEADER), which periods this is its first check of: ``first`` (its
first ever), ``year``, ``month``, ``week`` (ISO) and ``day``, each in UTC,
and the month it was first started (``since=2026-06``). Every copy in the
same situation sends the very same words, so the site can count - copies
in use today, this week, this month, this year, all copies ever, and how
many of a month's new ones are still in use months on - without anything
that tells one copy from another: no id, and no address used for it.

What the copy keeps for it is one line of its own (KEY, the household's,
never a profile's): the month it was first started and the last day it was
counted - ``2026-06 2026-11-30``. It stays on this computer: sync never
carries it and a backup leaves it out (``update_`` keys, core/sync.py and
core/backup.py), and Settings -> Reset all puts it back after the rest is
wiped, so a reset is not a new copy. It moves on only once the site
answered (Count.answered), so a check that never reached it counts the
next time. No Qt, no network: core/updates.py sends, ui/mw_updates.py
keeps.
"""
from __future__ import annotations

import re
import time
from datetime import date, datetime, timezone
from typing import Any

#: The setting that holds "<since YYYY-MM> <last counted day YYYY-MM-DD>".
KEY = "update_counted"
#: The header the words go in, on releases.json alone.
HEADER = "X-dopeIPTV-Count"
#: When this copy was first started (core/donate_rhythm.py keeps it).
FIRST_RUN_KEY = "donate_first_seen"
#: The periods, largest first, as the header names them.
PERIODS = ("year", "month", "week", "day")
#: A last counted day further ahead than this is a clock that was wrong.
AHEAD_DAYS = 2

_MARKER = re.compile(r"(\d{4}-\d{2}) (\d{4}-\d{2}-\d{2})")
_VALUE = re.compile(r"(?:first,)?(?:year,)?(?:month,)?(?:week,)?day;since=\d{4}-\d{2}")


def _utc_day(t: float) -> date:
    return datetime.fromtimestamp(t, tz=timezone.utc).date()


def _month(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def _week(d: date) -> tuple[int, int]:
    iso = d.isocalendar()
    return iso[0], iso[1]


def parse(marker: Any) -> tuple[str, date] | None:
    """(since, last counted day) from KEY's value, or None for nothing or
    anything else - a copy with no line of its own counts as new."""
    m = _MARKER.fullmatch(str(marker or "").strip())
    if not m:
        return None
    try:
        last = date.fromisoformat(m.group(2))
        year, month = int(m.group(1)[:4]), int(m.group(1)[5:])
    except ValueError:
        return None
    if not (2000 <= year <= 9999 and 1 <= month <= 12):
        return None
    return m.group(1), last


def since_of(first_run: Any, today: date) -> str:
    """The month this copy was first started (FIRST_RUN_KEY, seconds), else
    *today*'s - never one after it."""
    try:
        t = float(first_run or 0)
    except (TypeError, ValueError):
        t = 0.0
    if not (946684800 <= t <= time.time() + 86400):    # 2000 .. now
        return _month(today)
    return min(_month(_utc_day(t)), _month(today))


class Count:
    """What one update check says (*words*, *since*) and the line KEY holds
    once the site answered (*after*). *answered* is set by core/updates.py
    the moment dopeiptv.org sent an answer of any kind - it has seen the
    request - and read by the window once the check is over."""

    def __init__(self, words: tuple[str, ...], since: str, after: str) -> None:
        self.words = words
        self.since = since
        self.after = after
        self.answered = False

    @property
    def header(self) -> str:
        """The header's value, "" when this check is not the first of any
        period (nothing is sent then)."""
        if not self.words:
            return ""
        return ",".join(self.words) + f";since={self.since}"


def due(marker: Any, now: float | None = None, first_run: Any = 0) -> Count:
    """The words for an update check at *now* (seconds, UTC) by a copy whose
    KEY holds *marker*: every period whose first check this is."""
    t = time.time() if now is None else float(now)
    today = _utc_day(t)
    kept = parse(marker)
    if kept is None:
        since = since_of(first_run, today)
        return Count(("first", *PERIODS), since, f"{since} {today.isoformat()}")
    since, last = kept
    after = f"{since} {today.isoformat()}"
    if last > today:
        # The clock was ahead when it was last counted: start again from
        # today without counting it twice - or, a little ahead, wait.
        if (last - today).days > AHEAD_DAYS:
            return Count((), since, after)
        return Count((), since, marker)
    words = []
    if last.year != today.year:
        words.append("year")
    if _month(last) != _month(today):
        words.append("month")
    if _week(last) != _week(today):
        words.append("week")
    if last != today:
        words.append("day")
    return Count(tuple(words), since, after)


def valid_header(value: str) -> bool:
    """Whether *value* is a header this module makes - the shape the site
    reads (the site's own check is its own)."""
    return bool(_VALUE.fullmatch(value or ""))


def check_due(last_check: float, now: float, every: float) -> bool:
    """Whether the update check is due: *every* seconds since the last one,
    or a new day in UTC - so a copy used every day is counted every day,
    whenever it was started the day before."""
    if now - last_check >= every:
        return True
    return _utc_day(now) != _utc_day(max(0.0, last_check))
