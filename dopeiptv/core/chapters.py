"""A title's chapters, as the player lists them. No Qt.

Media servers' films and one's own files often carry chapters; the player lists
them (``chapter-list``: each a time and maybe a title) and seeks to one by
its place in that list (the ``chapter`` property). Read as from outside
(``parse``): at most ``CHAPTERS_MAX``, a time that is a finite number,
within the title's length (a few hundredths before 0, as a muxer writes
them, read as 0), a title one line of plain text cut to ``TITLE_MAX`` - none
is "Chapter n" in the person's language (the player's). The chapter on
screen (``current``), the one a key goes to (``target``: the next; back to
the start of the one on screen unless it began less than ``BACK_S`` ago,
then the one before - as a disc player does), and the ticks on the seek
bar (``fractions``).
"""

from __future__ import annotations

import math
from typing import Any, NamedTuple

CHAPTERS_MAX = 500
TITLE_MAX = 120
#: Seconds into a chapter within which "previous" goes to the one before.
BACK_S = 3.0
#: A position this little before a chapter's start counts as in it (s).
SLACK = 0.25


class Chapter(NamedTuple):
    place: int        # its place in the player's list: what the player seeks to
    start: float      # seconds
    title: str        # "" for none


def _title(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    text = "".join(c if c.isprintable() else " " for c in value[:TITLE_MAX * 2])
    return " ".join(text.split())[:TITLE_MAX]


def parse(raw: Any, duration: Any = None) -> list[Chapter]:
    """The player's chapter-list as chapters in the order of their starts; anything
    that is no chapter left out (its place in the player's list kept for the rest)."""
    if not isinstance(raw, list):
        return []
    try:
        end = float(duration) if duration is not None else math.inf
    except (TypeError, ValueError, OverflowError):
        end = math.inf
    if not math.isfinite(end) or end <= 0:
        end = math.inf
    out: list[Chapter] = []
    for i, entry in enumerate(raw[:CHAPTERS_MAX]):
        if not isinstance(entry, dict):
            continue
        t = entry.get("time")
        if t is None or isinstance(t, bool):
            continue
        try:
            start = float(t)
        except (TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(start) or start < -1.0 or start > end:
            continue
        out.append(Chapter(i, max(0.0, start), _title(entry.get("title"))))
    out.sort(key=lambda c: (c.start, c.place))
    return out


def _at(chapters: list[Chapter], pos: float) -> int | None:
    """The place in *chapters* of the one on screen at *pos*."""
    hit = None
    for n, ch in enumerate(chapters):
        if ch.start <= pos + SLACK:
            hit = n
        else:
            break
    return hit


def current(chapters: list[Chapter], pos: Any) -> Chapter | None:
    """The chapter on screen at *pos* (None before the first, or none)."""
    try:
        p = float(pos)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(p):
        return None
    n = _at(chapters, p)
    return chapters[n] if n is not None else None


def target(chapters: list[Chapter], pos: Any, direction: int) -> Chapter | None:
    """Where the next (> 0) or previous (< 0) chapter key goes from *pos*;
    None for nowhere (past the last, or no chapters)."""
    if not chapters or direction == 0:
        return None
    try:
        p = float(pos)
    except (TypeError, ValueError, OverflowError):
        p = 0.0
    if not math.isfinite(p):
        p = 0.0
    n = _at(chapters, p)
    if direction > 0:
        nxt = 0 if n is None else n + 1
        return chapters[nxt] if nxt < len(chapters) else None
    if n is None:
        return chapters[0]
    if p - chapters[n].start > BACK_S or n == 0:
        return chapters[n]
    return chapters[n - 1]


def fractions(chapters: list[Chapter], duration: Any) -> list[float]:
    """Each chapter's start as a fraction of *duration*, for the seek bar's
    ticks (the first, at 0, the bar's own end)."""
    try:
        d = float(duration)
    except (TypeError, ValueError, OverflowError):
        return []
    if not math.isfinite(d) or d <= 1:
        return []
    return [c.start / d for c in chapters if 0.0 < c.start < d]
