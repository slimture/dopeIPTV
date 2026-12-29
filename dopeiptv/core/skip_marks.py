"""Where a title's intro, recap and credits are, so the player can offer to
skip them. No Qt.

Two kinds of source say it. A media server: Plex's ``Marker`` elements
(``from_plex``: "intro" and "credits", milliseconds), Jellyfin's media
segments (``from_jellyfin_segments``: 10.10 and later, Intro, Recap and
Outro) and its chapters - its own and the ones the Intro Skipper plugin adds
(``from_jellyfin``: ticks of 100 ns). And any file
may carry chapters whose titles say so (``from_chapters``: core/chapters.py's
list, the player's): "Intro", "Opening", "Recap", "Previously on", "Credits",
"End credits", "Outro" - the whole title, so "The Opening Night" is no
intro. A stretch runs from its chapter's start to the next chapter's.

A recording's advert breaks are marks too (``AD``: core/comskip.py finds
them, at most ``ADS_MAX`` beside the rest).

Everything is read as from outside (``clean``): at most ``MARKS_MAX``,
finite times, a stretch of ``LEAST_S`` to ``MOST_S`` seconds within the
title's length. ``at`` names the stretch the picture is in - none in its
last ``END_SLACK_S``, so the offer never flashes up as it ends - and
``merged`` puts a server's marks first and a chapter's only where the
server has none of that kind there. Nothing is ever skipped by itself: the
player only offers (media/skip_intro.py).
"""
from __future__ import annotations

import math
import re
from typing import Any, NamedTuple

from . import chapters as _chapters

INTRO = "intro"
RECAP = "recap"
CREDITS = "credits"
#: An advert break comskip found in a recording (core/comskip.py).
AD = "ad"
KINDS = (INTRO, RECAP, CREDITS, AD)
#: The most marks a title is read with - and, beside them, advert breaks.
MARKS_MAX = 16
ADS_MAX = 64
#: A stretch shorter than this is not worth a button (s).
LEAST_S = 5.0
#: Nor one longer: a chapter named "Opening" that is half the film (s).
MOST_S = 20 * 60.0
#: The offer comes off this close to the stretch's end (s).
END_SLACK_S = 1.5
#: And comes up this little before its start (s): a seek lands a hair early.
LEAD_S = 0.5
#: Jellyfin's ticks a second.
TICKS = 10_000_000
#: A server's list read no further than this.
RAW_MAX = 500

#: Chapter titles that mark a stretch, as ``_words`` folds them.
_TITLES: dict[str, frozenset[str]] = {
    INTRO: frozenset({"intro", "introduction", "opening", "opening credits", "opening titles",
                      "opening theme", "opening sequence", "op", "theme song", "main title",
                      "main titles", "title sequence"}),
    RECAP: frozenset({"recap", "previously", "previously on", "last time", "story so far"}),
    CREDITS: frozenset({"credits", "credit", "end credits", "ending credits", "closing credits",
                        "end titles", "closing titles", "outro", "ed"}),
}
_WORD = re.compile(r"[^\W_]+")
_PLEX_KINDS = {"intro": INTRO, "credits": CREDITS}
_SEGMENT_KINDS = {"intro": INTRO, "recap": RECAP, "outro": CREDITS}


class Mark(NamedTuple):
    kind: str         # INTRO, RECAP or CREDITS
    start: float      # seconds
    end: float


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return n if math.isfinite(n) else None


def _words(title: Any) -> str:
    """A chapter's title folded: its words in lower case, a number after
    them ("Intro 2", "OP1") left out."""
    if not isinstance(title, str):
        return ""
    words = _WORD.findall(title[:200].casefold())
    while words and words[-1].isdigit():
        words.pop()
    if words and len(words[-1]) > 2 and words[-1][:2] in ("op", "ed") and words[-1][2:].isdigit():
        words[-1] = words[-1][:2]
    return " ".join(words)


def kind_of(title: Any) -> str | None:
    """The stretch a chapter's whole title names, or None."""
    folded = _words(title)
    if not folded:
        return None
    for kind, titles in _TITLES.items():
        if folded in titles:
            return kind
    return None


def clean(raw: Any, duration: Any = None) -> list[Mark]:
    """Marks as from outside - (kind, start, end) each, a list of them -
    kept when they hold: a kind of ours, finite times, ``LEAST_S`` to
    ``MOST_S`` long, within *duration* when it is known. In the order of
    their starts, at most ``MARKS_MAX`` - and ``ADS_MAX`` advert breaks."""
    if not isinstance(raw, (list, tuple)):
        return []
    end_of = _number(duration)
    if end_of is not None and end_of <= 0:
        end_of = None
    out: list[Mark] = []
    ads = 0
    for entry in raw[:RAW_MAX]:
        if not isinstance(entry, (list, tuple)) or len(entry) != 3:
            continue
        kind, a, b = entry
        if kind not in KINDS or (kind == AD and ads >= ADS_MAX):
            continue
        if kind != AD and len(out) - ads >= MARKS_MAX:
            continue
        start, end = _number(a), _number(b)
        if start is None or end is None:
            continue
        start = max(0.0, start)
        if end_of is not None:
            end = min(end, end_of)
        if not LEAST_S <= end - start <= MOST_S:
            continue
        out.append(Mark(str(kind), start, end))
        ads += kind == AD
    out.sort(key=lambda m: (m.start, m.end))
    return out


def from_chapters(chs: Any, duration: Any = None) -> list[Mark]:
    """The stretches chapters' titles name (core/chapters.Chapter, in the
    order of their starts): each to the next chapter's start, the last to
    *duration* - none for the last when the length is not known."""
    if not isinstance(chs, list):
        return []
    end_of = _number(duration)
    raw: list[tuple[str, float, float]] = []
    for i, ch in enumerate(chs[:_chapters.CHAPTERS_MAX]):
        if not isinstance(ch, _chapters.Chapter):
            continue
        kind = kind_of(ch.title)
        if kind is None:
            continue
        nxt = chs[i + 1] if i + 1 < len(chs) else None
        end = nxt.start if isinstance(nxt, _chapters.Chapter) else end_of
        if end is not None:
            raw.append((kind, ch.start, end))
    return clean(raw, duration)


def from_jellyfin(raw: Any, duration: Any = None) -> list[Mark]:
    """A Jellyfin item's ``Chapters`` (each a ``StartPositionTicks`` and a
    ``Name``) as stretches - the Intro Skipper plugin writes its own
    there."""
    if not isinstance(raw, list):
        return []
    listed = []
    for entry in raw[:RAW_MAX]:
        if not isinstance(entry, dict):
            continue
        ticks = _number(entry.get("StartPositionTicks"))
        if ticks is None:
            continue
        listed.append({"time": ticks / TICKS, "title": entry.get("Name")})
    return from_chapters(_chapters.parse(listed, duration), duration)


def from_jellyfin_segments(raw: Any, duration: Any = None) -> list[Mark]:
    """Jellyfin's media segments (``/MediaSegments/<item>``' ``Items``: a
    ``Type`` and ``StartTicks`` / ``EndTicks``) as stretches - Intro, Recap
    and Outro; Preview, Commercial and the rest left out."""
    if not isinstance(raw, list):
        return []
    out: list[tuple[str, float, float]] = []
    for entry in raw[:RAW_MAX]:
        if not isinstance(entry, dict):
            continue
        kind = _SEGMENT_KINDS.get(str(entry.get("Type") or "").casefold())
        a, b = _number(entry.get("StartTicks")), _number(entry.get("EndTicks"))
        if kind is None or a is None or b is None:
            continue
        out.append((kind, a / TICKS, b / TICKS))
    return clean(out, duration)


def from_plex(raw: Any, duration: Any = None) -> list[Mark]:
    """A Plex item's ``Marker`` elements (``type`` intro or credits, the
    offsets in milliseconds) as stretches; any other type left out."""
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    out: list[tuple[str, float, float]] = []
    for entry in raw[:RAW_MAX]:
        if not isinstance(entry, dict):
            continue
        kind = _PLEX_KINDS.get(str(entry.get("type") or "").casefold())
        a, b = _number(entry.get("startTimeOffset")), _number(entry.get("endTimeOffset"))
        if kind is None or a is None or b is None:
            continue
        out.append((kind, a / 1000.0, b / 1000.0))
    return clean(out, duration)


def rows(marks: list[Mark]) -> list[list[Any]]:
    """Marks as a row keeps them (plain lists; ``clean`` reads them back)."""
    return [[m.kind, round(m.start, 3), round(m.end, 3)] for m in marks]


def merged(first: list[Mark], more: list[Mark]) -> list[Mark]:
    """*first* (a server's) and of *more* (a file's chapters) those of a kind
    *first* has nothing of where they lie."""
    out = list(first)
    for m in more:
        if not any(f.kind == m.kind and f.start < m.end and m.start < f.end for f in first):
            out.append(m)
    out.sort(key=lambda m: (m.start, m.end))
    return out[:MARKS_MAX + ADS_MAX]


def at(marks: list[Mark], pos: Any) -> Mark | None:
    """The stretch the picture at *pos* is in - from just before its start
    to ``END_SLACK_S`` before its end - or None."""
    p = _number(pos)
    if p is None:
        return None
    for m in marks:
        if m.start - LEAD_S <= p < m.end - END_SLACK_S:
            return m
    return None
