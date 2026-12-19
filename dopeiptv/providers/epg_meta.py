"""What an XMLTV programme says of itself beyond its title and words: its
categories (``<category>``), its episode title (``<sub-title>``) and number (``<episode-num>`` in the
``xmltv_ns`` and ``onscreen`` systems) and whether it is new, a premiere or
shown before (``<new/>``, ``<premiere/>``, ``<previously-shown/>``) - read
from a guide as from outside and kept compactly.

A programme's facts are one short text (``pack``): the guide keeps one per
programme beside its titles and descriptions, the same text object for
every programme alike (a news bulletin's "News", nothing else, every hour),
and the index on disk keeps each once (providers/epg.py). ``unpack`` reads
one back as a ``Meta``, remembered for the texts read most - and a text
that is no packed one, whatever its bytes, reads as nothing.

Bounded as it is read: at most ``CATEGORIES_MAX`` categories of at most
``CATEGORY_MAX`` characters each, plain text with no control character;
an episode's numbers ASCII digits of at most four, and its text looked at
no further than ``EPISODE_TEXT_MAX``. Every pattern is anchored and runs in
time linear in its (capped) text. No Qt, nothing fetched.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from typing import Iterable, NamedTuple

from ..core import tagless

#: At most this many categories a programme, each at most this long.
CATEGORIES_MAX = 4
CATEGORY_MAX = 40
SUBTITLE_MAX = 120
#: An episode-num's text is looked at no further than this.
EPISODE_TEXT_MAX = 64
#: The highest season, episode or part a guide may say (four digits).
NUMBER_MAX = 9999

#: Between the categories, and between the packed text's four parts.
_CAT_SEP = "\x1e"
_PART_SEP = "\x1f"
#: The marks, as the packed text keeps them.
_NEW, _REPEAT, _PREMIERE = "n", "r", "p"

_ONSCREEN = (
    # S02E05, S2 E5, S02.E05, Season 2 Episode 5, S2 Ep. 5
    re.compile(r"\s{0,4}s(?:eason)?\s{0,4}([0-9]{1,4})\s{0,4}[-.,:/]?\s{0,4}"
               r"e(?:p(?:isode)?)?\.?\s{0,4}([0-9]{1,4})(?![0-9])", re.IGNORECASE),
    # 2x05
    re.compile(r"\s{0,4}([0-9]{1,4})\s{0,2}x\s{0,2}([0-9]{1,4})(?![0-9])", re.IGNORECASE),
)
# E05, Ep. 5, Episode 5 (no season)
_ONSCREEN_EP = re.compile(r"\s{0,4}e(?:p(?:isode)?)?\.?\s{0,4}([0-9]{1,4})(?![0-9])",
                          re.IGNORECASE)
_DIGITS = re.compile(r"[0-9]{1,6}")


class Meta(NamedTuple):
    """A programme's facts; nothing known is () / None / False."""
    categories: tuple[str, ...] = ()
    season: int | None = None
    episode: int | None = None
    part: int | None = None
    parts: int | None = None
    new: bool = False
    repeat: bool = False
    premiere: bool = False
    subtitle: str = ""

    def code(self) -> str:
        """The episode as a key to compare ("2:5", "2:5:1" for its first
        part of more, ":12" without a season); "" without an episode."""
        if self.episode is None:
            return ""
        out = f"{'' if self.season is None else self.season}:{self.episode}"
        if self.part is not None and (self.parts or 0) > 1:
            out += f":{self.part}"
        return out


EMPTY = Meta()


def _number(text: str, most: int = NUMBER_MAX) -> int | None:
    """A guide's number: ASCII digits alone, at most *most*."""
    text = text.strip()
    if not _DIGITS.fullmatch(text):
        return None
    n = int(text)
    return n if n <= most else None


def episode_ns(text: str | None) -> tuple[int | None, int | None, int | None, int | None]:
    """xmltv_ns ("season/seasons.episode/episodes.part/parts", each counted
    from 0, any part left out) as (season, episode, part, parts) counted
    from 1 - Nones for what it does not say, all of them for a text with a
    part that is no number."""
    none = (None, None, None, None)
    if not text:
        return none
    text = str(text)[:EPISODE_TEXT_MAX]
    bits = text.split(".")
    if len(bits) > 3:
        return none
    bits += [""] * (3 - len(bits))
    out: list[int | None] = []
    total = None
    for i, bit in enumerate(bits):
        head, _slash, tail = bit.partition("/")
        n = _number(head) if head.strip() else None
        if n is None and head.strip():
            return none             # a part that says something else: none of it read
        out.append(None if n is None else n + 1)
        if i == 2:
            total = _number(tail) if tail.strip() else None
    season, episode, part = out
    if part is not None and total is not None and part > total:
        part = total = None
    return season, episode, part, total


def episode_onscreen(text: str | None) -> tuple[int | None, int | None]:
    """An onscreen episode ("S02E05", "2x05", "Season 2 Episode 5", "E05")
    as (season, episode) - Nones for one not read."""
    if not text:
        return None, None
    text = str(text)[:EPISODE_TEXT_MAX]
    for pat in _ONSCREEN:
        m = pat.match(text)
        if m:
            s, e = _number(m.group(1)), _number(m.group(2))
            if e is not None:
                return s, e
    m = _ONSCREEN_EP.match(text)
    if m:
        return None, _number(m.group(1))
    return None, None


def _line(text: str | None, limit: int) -> str:
    """One bounded line, without markup, controls or packed field separators."""
    if not text:
        return ""
    text = tagless.plain(str(text)[:limit * 4])
    text = "".join(c for c in text if unicodedata.category(c)[0] != "C" or c in "\r\t\n")
    text = " ".join(text.split())
    return text[:limit].strip()


def clean_category(text: str | None) -> str:
    return _line(text, CATEGORY_MAX)


def clean_subtitle(text: str | None, title: str = "") -> str:
    """Leave out the episode title when the programme title already says it."""
    name = _line(text, SUBTITLE_MAX)
    if name and title and "".join(name.casefold().split()) in "".join(title.casefold().split()):
        return ""
    return name


def categories(texts: Iterable[str | None]) -> tuple[str, ...]:
    """The categories kept of *texts*: cleaned, each once (whatever its
    case), at most CATEGORIES_MAX."""
    out: list[str] = []
    seen: set[str] = set()
    for t in texts:
        c = clean_category(t)
        if c and c.casefold() not in seen:
            seen.add(c.casefold())
            out.append(c)
            if len(out) >= CATEGORIES_MAX:
                break
    return tuple(out)


def pack(cats: Iterable[str] = (), season: int | None = None, episode: int | None = None,
         part: int | None = None, parts: int | None = None, new: bool = False,
         repeat: bool = False, premiere: bool = False, subtitle: str = "", *, title: str = "") -> str:
    """A programme's facts as the one short text the guide keeps ("" for
    none). The categories as given (``categories`` cleans them)."""
    cats = tuple(c for c in cats if c)
    nums = (season, episode, part, parts)
    marks = (_NEW if new else "") + (_REPEAT if repeat and not new else "") + \
        (_PREMIERE if premiere else "")
    subtitle = clean_subtitle(subtitle, title)
    if not cats and all(n is None for n in nums) and not marks and not subtitle:
        return ""
    ep = ":".join("" if n is None else str(n) for n in nums)
    return f"{_CAT_SEP.join(cats)}{_PART_SEP}{ep}{_PART_SEP}{marks}{_PART_SEP}{subtitle}"


@lru_cache(maxsize=8192)
def unpack(text: str) -> Meta:
    """The facts packed in *text* (``pack``) - EMPTY for "" or for any text
    that is not one, whatever it holds."""
    if not text or not isinstance(text, str) or len(text) > 1024:
        return EMPTY
    parts = text.split(_PART_SEP)
    if len(parts) == 3:  # Older facts have no episode title.
        parts.append("")
    if len(parts) != 4:
        return EMPTY
    cats_text, ep, marks, subtitle = parts
    cats = categories(cats_text.split(_CAT_SEP)) if cats_text else ()
    nums: list[int | None] = []
    bits = ep.split(":")
    if len(bits) != 4:
        bits = ["", "", "", ""]
    for b in bits:
        nums.append(_number(b) if b else None)
    season, episode, part, total = nums
    if episode is None:
        season = part = total = None
    new = _NEW in marks
    return Meta(cats, season, episode, part, total, new,
                _REPEAT in marks and not new, _PREMIERE in marks, clean_subtitle(subtitle))


def from_element(el, title: str | None = None) -> str:
    """The packed facts of an XMLTV ``<programme>`` element (ElementTree):
    its categories, its episode - xmltv_ns before onscreen -, and its marks."""
    cats: list[str] = []
    ns = onscreen = subtitle = None
    new = repeat = premiere = False
    for child in el:
        tag = child.tag
        if tag == "category":
            if len(cats) < CATEGORIES_MAX * 2:
                cats.append(child.text or "")
        elif tag == "sub-title" and subtitle is None:
            subtitle = (child.text or "")[:SUBTITLE_MAX * 4]
        elif tag == "episode-num":
            system = (child.get("system") or "").strip().lower()
            if system == "xmltv_ns" and ns is None:
                ns = child.text or ""
            elif system == "onscreen" and onscreen is None:
                onscreen = child.text or ""
        elif tag == "new":
            new = True
        elif tag == "previously-shown":
            repeat = True
        elif tag == "premiere":
            premiere = True
    if subtitle and title is None:
        title = tagless.plain(el.findtext("title") or "")
    return facts(cats, ns, onscreen, new, repeat, premiere, subtitle or "", title=title or "")


def facts(cats: Iterable[str | None], ns: str | None, onscreen: str | None,
          new: bool = False, repeat: bool = False, premiere: bool = False,
          subtitle: str = "", *, title: str = "") -> str:
    """The packed facts of what a programme's elements said."""
    season, episode, part, parts = episode_ns(ns)
    if episode is None:
        season, episode = episode_onscreen(onscreen)
        part = parts = None
    if episode is None:
        season = part = parts = None
    return pack(categories(cats), season, episode, part, parts, new, repeat, premiere,
                subtitle, title=title)


def entry_fields(text: str) -> dict:
    """What a guide entry carries of *text*'s facts - only what is known
    (a programme with none gets no key at all)."""
    m = unpack(text)
    if m is EMPTY:
        return {}
    out: dict = {}
    if m.categories:
        out["categories"] = m.categories
    if m.episode is not None:
        out["episode"] = m.episode
        if m.season is not None:
            out["season"] = m.season
        if m.part is not None and (m.parts or 0) > 1:
            out["part"], out["parts"] = m.part, m.parts
    if m.subtitle:
        out["subtitle"] = m.subtitle
    if m.new:
        out["new"] = True
    if m.repeat:
        out["repeat"] = True
    if m.premiere:
        out["premiere"] = True
    return out
