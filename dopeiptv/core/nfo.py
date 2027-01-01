"""Kodi's NFO files beside a person's own videos, read for real, pure (no Qt).

The media managers - Kodi, Sonarr, Radarr, Jellyfin, tinyMediaManager -
write what they know of a film, a show or an episode beside it, in Kodi's
form: ``movie.nfo`` or ``<video file>.nfo`` holding ``<movie>``,
``tvshow.nfo`` holding ``<tvshow>``, ``<video file>.nfo`` of an episode
holding ``<episodedetails>``. What is taken from one (``Nfo``): its title,
original title, an episode's show, the year (``<year>``, else the year of
``<premiered>`` or ``<aired>``), the plot (``<plot>``, else ``<outline>``),
an episode's season and number, and the ids - ``<uniqueid type="tmdb|imdb|
tvdb">``, ``<tmdbid>``, ``<imdbid>``, ``<id>`` (an IMDb id, or a show's
TVDB number). For a title's page (the home server's answers) what a card does
not show too: genres, directors, the first ``CAST_MAX`` of the cast, a rating
out of ten and the length (``genre``, ``director``, ``cast``, ``rating``,
``minutes``) - not kept between runs, nor a reason to draw a row again.
Kodi's "URL NFO" too: a file of one line, a TMDB or IMDb
address (``https://www.themoviedb.org/movie/603``,
``https://www.imdb.com/title/tt0133093/``) - after an XML one's end as well
- whose id is taken by a strict pattern; nothing in it is ever fetched, nor
the ``<thumb>`` or ``<fanart>`` addresses an XML one names (the pictures
beside the files come from core/local_art.py).

Which file a video has is found by name in its folder's listing
(core/local_art.py ``Names.nfo_for``, ``Names.folder_nfo``); the window reads
it on the pool (``load``). An NFO is somebody else's file (AGENTS.md rule 5):

- read no further than ``NFO_MAX`` bytes, a plain file alone, never through
  a link (``read``: core/picture_files.read_file without following one);
- XML through expat with no DTD of its own and its declared encoding judged
  first (core/safe_xml.refuse_dtd), at most ``MAX_DEPTH`` levels and
  ``MAX_ELEMENTS`` elements, only the root's own children read (and the
  names, ratings and length of ``_DEEPER``), an element's text kept to ``TEXT_KEPT`` characters while it is read;
- numbers through core/num.py and in range (a year ``YEAR_MIN``..
  ``YEAR_MAX``, a season up to ``SEASON_MAX``, an episode up to
  ``EPISODE_MAX``), ids by strict patterns (TMDB's and TVDB's digits, at
  most ten; IMDb's ``tt`` and seven to ten digits);
- every text plain (core/tagless.py), without control characters nor the
  marks that turn text right to left or back (``_INVISIBLE``): a title one
  line of at most ``TITLE_MAX`` characters, a plot of at most ``PLOT_MAX``;
  the window shows them as plain text.

A URL NFO's TMDB address says whether it names a film or a show: an id
whose kind is not the file's - a film's NFO naming a show, ``tvshow.nfo``
naming a film, an episode's naming either - is left out.

A file that cannot be read, is too large, is no NFO or says nothing usable
gives None (``parse``, ``load``: never an exception) and the file name's
guess stands. Why a file gave nothing is told apart (``look``): one gone
from a folder that is there, a link, a file too large or of another kind is
nothing any more; one a share that does not answer holds keeps what it said.
What was read is kept between runs (``Cache``: an entry per NFO file, its
fields read back as from outside through the same checks - ``from_dict``,
``parse_cache`` -, at most ``CACHE_MAX`` entries and ``CACHE_FILE_MAX``
bytes, a file name that is not UTF-8 kept as it is).
A row's words from it: a film's "Title (Year)", an episode's "Show · S1 E2 ·
Title".
"""

from __future__ import annotations

import errno
import json
import os
import re
import stat
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Any
from xml.parsers import expat

from . import num, safe_json, safe_xml, tagless

#: The most of an NFO that is read.
NFO_MAX = 256 * 1024
#: The most levels and elements an XML one may have.
MAX_DEPTH = 16
MAX_ELEMENTS = 5000
#: The most of an element's text kept while it is read.
TEXT_KEPT = 8192
#: A title's and a plot's most characters, once plain: a plot as long as a
#: synopsis is, so twenty thousand of them stay a cache file read quickly.
TITLE_MAX = 200
PLOT_MAX = 600
#: The years, seasons and episodes taken.
YEAR_MIN, YEAR_MAX = 1870, 2100
SEASON_MAX = 999
EPISODE_MAX = 9999
#: The lines a URL NFO is looked through for an address, and the longest.
LINES_MAX = 32
LINE_MAX = 2048

#: The genres, directors and people of the cast taken, a name's most
#: characters, and the longest a title may last.
GENRES_MAX, DIRECTORS_MAX, CAST_MAX = 8, 5, 12
NAME_MAX = 80
MINUTES_MAX = 1440

MOVIE, SHOW, EPISODE = "movie", "tvshow", "episode"
KINDS = (MOVIE, SHOW, EPISODE)
_ROOTS = {"movie": MOVIE, "tvshow": SHOW, "episodedetails": EPISODE}

#: The fields an XML NFO's root has that are read; the rest is passed over.
_FIELDS = frozenset({"title", "originaltitle", "showtitle", "year", "premiered",
                     "aired", "plot", "outline", "season", "episode", "uniqueid",
                     "tmdbid", "imdbid", "id", "rating", "runtime"})
#: The fields there may be several of, and how many are read.
_SEVERAL = {"genre": GENRES_MAX, "director": DIRECTORS_MAX}
#: What is read below the root's own children, by its way there.
_ACTOR = ("actor", "name")
_RATING = ("ratings", "rating", "value")
_SECONDS = ("fileinfo", "streamdetails", "video", "durationinseconds")
_DEEPER = {_ACTOR: CAST_MAX, _RATING: 8, _SECONDS: 1}

_TMDB = re.compile(r"[0-9]{1,10}")
_IMDB = re.compile(r"tt[0-9]{7,10}")
_RUNTIME = re.compile(r"\s*([0-9]{1,4})(?:\s*min\.?)?\s*", re.IGNORECASE)
_DATE = re.compile(r"\s*([0-9]{4})-([0-9]{2})-([0-9]{2})")
#: Kodi's URL NFO: one address alone on its line, nothing to run away on.
_TMDB_URL = re.compile(
    r"https?://(?:www\.)?themoviedb\.org/(movie|tv)/([0-9]{1,10})"
    r"(?:-[A-Za-z0-9%._~-]*)?/?(?:[?#][!-~]*)?")
_IMDB_URL = re.compile(
    r"https?://(?:(?:www|m)\.)?imdb\.com/title/(tt[0-9]{7,10})/?(?:[?#][!-~]*)?")
#: What is no part of a line of text: control characters, the line and
#: paragraph separators.
_NOT_TEXT = re.compile(r"[\x00-\x1f\x7f-\x9f  ]+")
#: What is no part of a plot: control characters but its line ends.
_NOT_PLOT = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]+")
#: What is dropped from either, unseen: the marks that turn text right to
#: left and back (U+061C, U+200E/F, U+202A-202E, U+2066-2069) - an NFO's
#: title would run the row's words around it backwards -, the BOM, and a
#: lone surrogate (no character at all).
_INVISIBLE = re.compile("[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff\ud800-\udfff]+")
_SPACES = re.compile(r"[ \t ]+")
_BLANK_LINES = re.compile(r"\n{3,}")


@dataclass(frozen=True)
class Nfo:
    """What an NFO says (see the module); "" and None for what it does not."""
    kind: str = ""                  # MOVIE, SHOW, EPISODE, or "" (an address alone)
    title: str = ""
    original_title: str = ""
    show: str = ""                  # an episode's show
    year: int | None = None
    plot: str = ""
    season: int | None = None
    episode: int | None = None
    tmdb: int | None = None         # the title's own: an episode's is the episode's
    imdb: str = ""
    tvdb: int | None = None
    # For a title's page alone: not in the cache, nor part of what differs.
    genre: str = field(default="", compare=False)
    director: str = field(default="", compare=False)
    cast: str = field(default="", compare=False)
    rating: float | None = field(default=None, compare=False)
    minutes: int | None = field(default=None, compare=False)

    def says_anything(self) -> bool:
        return bool(self.title or self.original_title or self.show or self.plot
                    or self.year is not None or self.season is not None
                    or self.episode is not None or self.tmdb or self.imdb or self.tvdb)


# -- the words, the numbers, the ids ------------------------------------------------

def clean_line(value: Any, most: int = TITLE_MAX) -> str:
    """*value* as one line of plain text of at most *most* characters ("" for
    anything that is no text)."""
    if not isinstance(value, str) or not value:
        return ""
    text = _INVISIBLE.sub("", tagless.plain(value[:TEXT_KEPT]))
    text = _SPACES.sub(" ", _NOT_TEXT.sub(" ", text)).strip()
    return text[:most].rstrip()


def clean_plot(value: Any) -> str:
    """*value* as plain text of at most ``PLOT_MAX`` characters, its line ends
    kept (at most one blank line in a row)."""
    if not isinstance(value, str) or not value:
        return ""
    text = _INVISIBLE.sub("", tagless.plain(value[:TEXT_KEPT]))
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _NOT_PLOT.sub(" ", text.replace(" ", "\n").replace(" ", "\n\n"))
    text = "\n".join(_SPACES.sub(" ", line).strip() for line in text.split("\n"))
    text = _BLANK_LINES.sub("\n\n", text).strip()
    return text[:PLOT_MAX].rstrip()


def _year(value: Any) -> int | None:
    n = num.digits(str(value).strip() if isinstance(value, str) else value, 4)
    return n if n is not None and YEAR_MIN <= n <= YEAR_MAX else None


def _date_year(value: Any) -> int | None:
    """The year of a date "YYYY-MM-DD", one whose month and day can be."""
    if not isinstance(value, str):
        return None
    m = _DATE.match(value[:64])
    if m is None or not (1 <= int(m.group(2)) <= 12 and 1 <= int(m.group(3)) <= 31):
        return None
    return _year(m.group(1))


def _count(value: Any, most: int) -> int | None:
    n = num.digits(str(value).strip() if isinstance(value, str) else value, 4)
    return n if n is not None and 0 <= n <= most else None


def names_line(values: Iterable[Any], most: int) -> str:
    """The first *most* names of *values* as one line, ", " between them:
    each a plain line of at most ``NAME_MAX``, one named twice once."""
    out: list[str] = []
    for value in values:
        name = clean_line(value, NAME_MAX).strip(" ,")
        if name and name not in out:
            out.append(name)
            if len(out) >= most:
                break
    return ", ".join(out)


def rating_of(value: Any, best: Any = None) -> float | None:
    """A rating out of ten with one decimal, of one out of *best* (10 when
    it does not say); None for none - 0 is nobody's vote yet."""
    if isinstance(value, str):
        value = value.strip().replace(",", ".")
    top = num.number(best.strip() if isinstance(best, str) else best, 10.0, lo=1, hi=1000) or 10.0
    n = num.number(value, lo=0, hi=top)
    return round(n * 10 / top, 1) or None if n else None


def minutes_of(value: Any) -> int | None:
    """A length in whole minutes ("136", "136 min"), 1 to ``MINUTES_MAX``."""
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    m = _RUNTIME.fullmatch(str(value)[:32]) if isinstance(value, str) else None
    n = int(m.group(1)) if m else value if isinstance(value, int) else 0
    return n if 0 < n <= MINUTES_MAX else None


def tmdb_id(value: Any) -> int | None:
    """A TMDB (or TVDB) id: one to ten ASCII digits, more than 0."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value if 0 < value < 10 ** 10 else None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not _TMDB.fullmatch(text):
        return None
    n = int(text)
    return n if n > 0 else None


def imdb_id(value: Any) -> str:
    """An IMDb id: "tt" and seven to ten ASCII digits ("" for anything else)."""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    return text if _IMDB.fullmatch(text) else ""


# -- the file -----------------------------------------------------------------------

#: What looking at an NFO found (``look``): its bytes; nothing to read
#: there any more; a place that cannot be reached now.
READ, NOTHING, AWAY = "read", "nothing", "away"
#: Why opening one failed that says the file is there and not ours to read,
#: or not a file: nothing, as a link is.
_REFUSED = frozenset({errno.ELOOP, errno.ENOTDIR, errno.EISDIR, errno.EACCES,
                      errno.EPERM, errno.ENXIO, errno.ENAMETOOLONG})


def look(path: str) -> tuple[str, bytes | None]:
    """(READ, the bytes) of the NFO at *path*: a plain file of at most
    ``NFO_MAX`` bytes, never through a link nor waited on (a pipe, a
    device). (NOTHING, None) for one that is no NFO to read any more: gone
    from a folder that is there, a link, a folder, too large, not ours to
    read. (AWAY, None) when it cannot be reached: a share that does not
    answer or errs, its folder gone with its mount - what it said before
    is kept then."""
    if not isinstance(path, str) or not path or "\x00" in path:
        return NOTHING, None
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        try:
            there = os.path.isdir(os.path.dirname(path))
        except (OSError, ValueError):
            there = False
        return (NOTHING if there else AWAY), None
    except OSError as e:
        return (NOTHING if e.errno in _REFUSED else AWAY), None
    except ValueError:
        return NOTHING, None
    if not stat.S_ISREG(st.st_mode) or st.st_size > NFO_MAX:
        return NOTHING, None
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0) \
        | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return NOTHING, None                # gone between the two looks
    except OSError as e:
        return (NOTHING if e.errno in _REFUSED else AWAY), None
    try:
        with os.fdopen(fd, "rb") as fh:
            st = os.fstat(fh.fileno())      # what was opened, swapped in or not
            if not stat.S_ISREG(st.st_mode) or st.st_size > NFO_MAX:
                return NOTHING, None
            data = fh.read(NFO_MAX + 1)
    except OSError:
        return AWAY, None
    if len(data) > NFO_MAX:
        return NOTHING, None
    return READ, data


def read(path: str) -> bytes | None:
    """The bytes of the NFO at *path* (``look``); None when there are none
    to be had."""
    return look(path)[1]


def load(path: str, role: str = "") -> Nfo | None:
    """What the NFO at *path* says (``parse``); None for none. Never raises."""
    try:
        data = read(path)
        return parse(data, role) if data else None
    except Exception:                       # noqa: BLE001 - somebody else's file
        return None


class _Stop(Exception):
    """The root element ended, or the document went past what is read."""


def parse(data: bytes | None, role: str = "") -> Nfo | None:
    """What *data* (an NFO's bytes) says, or None: too large, no NFO, nothing
    usable. *role* is what the file is by its name (MOVIE for ``movie.nfo``
    or a film's, SHOW for ``tvshow.nfo``, EPISODE for an episode's): the
    kind of an address alone that names none."""
    if not isinstance(data, (bytes, bytearray)) or not data or len(data) > NFO_MAX:
        return None
    data = bytes(data)
    role = role if role in KINDS else ""
    if _looks_xml(data):
        got, rest = _parse_xml(data)
        if got is None:
            return None
        if not (got.tmdb or got.imdb) and rest:
            url = _parse_urls(rest)
            if url is not None:
                got = replace(got, tmdb=url.tmdb if _fits(got.kind, url.kind) else None,
                              imdb=url.imdb)
        return got if got.says_anything() else None
    url = _parse_urls(data)
    if url is None:
        return None
    if url.tmdb is not None and not _fits(role, url.kind):
        url = replace(url, tmdb=None)
    url = replace(url, kind=role or url.kind)
    return url if url.says_anything() else None


def _fits(kind: str, url_kind: str) -> bool:
    """Whether a TMDB address of *url_kind* (a film's, a show's) names what
    a file of *kind* is: the same kind, or a file that says none. An
    episode's never: its address would be its show's."""
    return not kind or kind == url_kind


def _looks_xml(data: bytes) -> bool:
    """Whether *data* begins as an XML document does: "<" after a BOM and
    white space, or UTF-16 / UTF-32 by its BOM or its first character."""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff") or data[:4] == b"\x00\x00\xfe\xff":
        return True
    if data[:2] in (b"<\x00", b"\x00<"):
        return True
    return data.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"<")


def _parse_xml(data: bytes) -> tuple[Nfo | None, bytes]:
    """The root's fields, and what follows its end (a URL NFO's address may)."""
    try:
        safe_xml.refuse_dtd(data, "an NFO")
    except Exception:                       # noqa: BLE001 - a DTD, an encoding no reader has
        return None, b""
    parser = expat.ParserCreate()
    depth = [0]
    count = [0]
    root: list[str] = []
    end_at = [-1]
    field: list[Any] = [None, None, [], 0]  # its name, its uniqueid type, its text, its length
    found: dict[str, str] = {}
    uniqueids: list[tuple[str, str]] = []
    several: dict[str, list[str]] = {}
    way: list[str] = []                     # the names below the root, down to here
    deep: list[Any] = [None, [], 0]         # the way read below a field, its text, its length
    votes: list[dict[str, str]] = []        # the attributes of the <ratings> seen
    deeper: dict[tuple[str, ...], list[Any]] = {}

    def start(name: str, attrs: dict[str, str]) -> None:
        count[0] += 1
        depth[0] += 1
        if depth[0] > MAX_DEPTH or count[0] > MAX_ELEMENTS:
            raise _Stop("too deep")
        if depth[0] > 1:
            way.append(name.lower())
            here = tuple(way)
            if here == _RATING[:2]:
                votes[:] = [attrs]
            elif here in _DEEPER and deep[0] is None:
                deep[0], deep[1], deep[2] = here, [], 0
        if depth[0] == 1:
            kind = _ROOTS.get(name.lower())
            if kind is None:
                raise _Stop("no NFO")
            root.append(kind)
        elif depth[0] == 2:
            low = name.lower()
            if low in _FIELDS or low in _SEVERAL:
                kind_attr = attrs.get("type") if low == "uniqueid" else None
                field[0], field[1], field[2], field[3] = low, kind_attr, [], 0

    def end(_name: str) -> None:
        if deep[0] is not None and tuple(way) == deep[0]:
            kept = deeper.setdefault(deep[0], [])
            if len(kept) < _DEEPER[deep[0]]:
                kept.append(("".join(deep[1]), votes[0] if votes else {}))
            deep[0] = None
        if depth[0] == 2 and field[0] is not None:
            text = "".join(field[2])
            if field[0] == "uniqueid":
                if isinstance(field[1], str) and len(uniqueids) < 32:
                    uniqueids.append((field[1].strip().lower(), text))
            elif field[0] in _SEVERAL:
                if len(several.setdefault(field[0], [])) < _SEVERAL[field[0]]:
                    several[field[0]].append(text)
            elif text.strip() and field[0] not in found:
                found[field[0]] = text
            field[0], field[1], field[2], field[3] = None, None, [], 0
        depth[0] -= 1
        if way:
            way.pop()
        if depth[0] == 0:
            end_at[0] = parser.CurrentByteIndex
            raise _Stop("done")

    def text(data_: str) -> None:
        if depth[0] >= 2 and field[0] is not None and field[3] < TEXT_KEPT:
            piece = data_[:TEXT_KEPT - field[3]]
            field[2].append(piece)
            field[3] += len(piece)
        elif deep[0] is not None and deep[2] < TEXT_KEPT:
            piece = data_[:TEXT_KEPT - deep[2]]
            deep[1].append(piece)
            deep[2] += len(piece)

    parser.buffer_text = True
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = text
    try:
        parser.Parse(data, True)
    except _Stop:
        pass
    except (expat.ExpatError, ValueError, LookupError, UnicodeError, RecursionError):
        return None, b""
    if not root or end_at[0] < 0:
        return None, b""
    kind = root[0]
    rest = data[end_at[0]:]
    close = rest.find(b">")
    rest = rest[close + 1:] if close >= 0 else b""
    return replace(_fields(kind, found, uniqueids), **_more(found, several, deeper)), rest


def _more(found: dict[str, str], several: dict[str, list[str]],
          deeper: dict[tuple[str, ...], list[Any]]) -> dict[str, Any]:
    """What a title's page shows beside its plot."""
    ratings = [(rating_of(text, attrs.get("max")), attrs.get("default", "").lower() == "true")
               for text, attrs in deeper.get(_RATING, ())]
    rating = next((n for n, first in ratings if n and first), None) \
        or next((n for n, _first in ratings if n), None) or rating_of(found.get("rating"))
    seconds = next((num.digits(t.strip(), 6) for t, _a in deeper.get(_SECONDS, ())), None)
    return {"genre": names_line((g for text in several.get("genre", ())
                                 for g in text[:TEXT_KEPT].split(" / ")), GENRES_MAX),
            "director": names_line(several.get("director", ()), DIRECTORS_MAX),
            "cast": names_line((t for t, _a in deeper.get(_ACTOR, ())), CAST_MAX),
            "rating": rating,
            "minutes": minutes_of(found.get("runtime"))
            or (minutes_of(max(1, round(seconds / 60))) if seconds else None)}


def _fields(kind: str, found: dict[str, str], uniqueids: list[tuple[str, str]]) -> Nfo:
    tmdb: int | None = None
    imdb = ""
    tvdb: int | None = None
    for typ, value in uniqueids:
        if typ == "tmdb" and tmdb is None:
            tmdb = tmdb_id(value)
        elif typ == "imdb" and not imdb:
            imdb = imdb_id(value)
        elif typ == "tvdb" and tvdb is None:
            tvdb = tmdb_id(value)
    if tmdb is None:
        tmdb = tmdb_id(found.get("tmdbid"))
    if not imdb:
        imdb = imdb_id(found.get("imdbid"))
    old_id = found.get("id")
    if old_id is not None:
        if not imdb:
            imdb = imdb_id(old_id)
        if tvdb is None and kind == SHOW and not imdb_id(old_id):
            tvdb = tmdb_id(old_id)          # Kodi's TVDB scraper's own number
    year = _year(found.get("year"))
    if year is None:
        year = _date_year(found.get("premiered")) or _date_year(found.get("aired"))
    plot = clean_plot(found.get("plot")) or clean_plot(found.get("outline"))
    episode = kind == EPISODE
    return Nfo(kind=kind, title=clean_line(found.get("title")),
               original_title=clean_line(found.get("originaltitle")),
               show=clean_line(found.get("showtitle")) if episode else "",
               year=year, plot=plot,
               season=_count(found.get("season"), SEASON_MAX) if episode else None,
               episode=_count(found.get("episode"), EPISODE_MAX) if episode else None,
               tmdb=tmdb, imdb=imdb, tvdb=tvdb)


def _parse_urls(data: bytes) -> Nfo | None:
    """A URL NFO's ids: each line looked at whole, the first TMDB and the
    first IMDb address taken; None when there is neither."""
    text = data[:LINES_MAX * (LINE_MAX + 2)].decode("utf-8", "replace")
    kind = ""
    tmdb: int | None = None
    imdb = ""
    for line in text.splitlines()[:LINES_MAX]:
        line = line.strip().lstrip("﻿")
        if not line or len(line) > LINE_MAX:
            continue
        m = _TMDB_URL.fullmatch(line)
        if m is not None and tmdb is None:
            tmdb = tmdb_id(m.group(2))
            if tmdb is not None:
                kind = MOVIE if m.group(1) == "movie" else SHOW
            continue
        m = _IMDB_URL.fullmatch(line)
        if m is not None and not imdb:
            imdb = imdb_id(m.group(1))
    if tmdb is None and not imdb:
        return None
    return Nfo(kind=kind, tmdb=tmdb, imdb=imdb)


# -- a row's words ------------------------------------------------------------------

def episode_name(info: Nfo, show: str, season: int | None, number: int | None,
                 title: str = "") -> str:
    """"Show · S1 E2 · Title" for an episode: the NFO's show, season, number
    and title over the file name's (*show*, *season*, *number*, *title*) -
    one the NFO does not name kept as the file name has it."""
    show = info.show or show
    season = info.season if info.season is not None else season
    number = info.episode if info.episode is not None else number
    tag = f"S{season} E{number}" if season is not None and number is not None else ""
    return " · ".join(p for p in (show, tag, info.title or title) if p)


# -- kept between runs --------------------------------------------------------------

#: The cache file's form; another is not read.
CACHE_VERSION = 1
#: The NFO files kept, those used last.
CACHE_MAX = 20_000
#: The most of the cache file that is written or read.
CACHE_FILE_MAX = 16 * 1024 * 1024
#: How long what was read this run is taken as it is.
FRESH_S = 600.0
#: The longest path a key may be.
PATH_MAX = 4096
#: The files remembered as looked at this run (those that could not be
#: read too), the newest.
CHECKED_MAX = 2 * CACHE_MAX

_SHORT = (("k", "kind"), ("t", "title"), ("o", "original_title"), ("s", "show"),
          ("y", "year"), ("p", "plot"), ("se", "season"), ("ep", "episode"),
          ("tm", "tmdb"), ("im", "imdb"), ("tv", "tvdb"))


def to_dict(info: Nfo) -> dict[str, Any]:
    """*info* as the cache keeps it: its fields under short names, the empty
    ones left out."""
    out: dict[str, Any] = {}
    for short, name in _SHORT:
        value = getattr(info, name)
        if value not in ("", None):
            out[short] = value
    return out


def from_dict(value: Any) -> Nfo | None:
    """What ``to_dict`` gave, read back as from outside: every field through
    the checks an NFO's own went through; None for what is no such map or
    says nothing."""
    if not isinstance(value, dict):
        return None
    kind = value.get("k")
    kind = kind if kind in KINDS else ""
    episode = kind == EPISODE

    def whole(name: str, most: int) -> int | None:
        v = value.get(name)
        if not isinstance(v, int) or isinstance(v, bool):
            return None
        return v if 0 <= v <= most else None

    year = value.get("y")
    year = year if isinstance(year, int) and not isinstance(year, bool) \
        and YEAR_MIN <= year <= YEAR_MAX else None

    def an_id(name: str) -> int | None:
        v = value.get(name)             # kept as a number, never as text
        return tmdb_id(v) if isinstance(v, int) else None
    got = Nfo(kind=kind, title=clean_line(value.get("t")),
              original_title=clean_line(value.get("o")),
              show=clean_line(value.get("s")) if episode else "",
              year=year, plot=clean_plot(value.get("p")),
              season=whole("se", SEASON_MAX) if episode else None,
              episode=whole("ep", EPISODE_MAX) if episode else None,
              tmdb=an_id("tm"), imdb=imdb_id(value.get("im")), tvdb=an_id("tv"))
    return got if got.says_anything() else None


def _key_ok(k: Any) -> bool:
    return isinstance(k, str) and 0 < len(k) <= PATH_MAX and "\x00" not in k \
        and k.lower().endswith(".nfo")


_UNKNOWN = object()


class Cache:
    """What each NFO file said (or None: none to be had), by its path, in
    memory as used and kept to be written."""

    def __init__(self) -> None:
        self._got: OrderedDict[str, Nfo | None] = OrderedDict()
        self._checked: OrderedDict[str, float] = OrderedDict()
        self._stamps: dict[str, int] = {}
        self._count = 0
        self.dirty = False

    def _new_stamp(self, path: str) -> None:
        self._count += 1
        self._stamps[path] = self._count

    def stamp(self, path: str) -> int:
        """A number that changes each time what *path* says changes (0: not
        known): a row that carries it has it on already."""
        return self._stamps.get(path, 0)

    def __len__(self) -> int:
        return len(self._got)

    def knows(self, path: str) -> bool:
        return path in self._got

    def get(self, path: str) -> Nfo | None:
        """What *path* said (None: nothing, or not known - ``knows`` tells)."""
        got = self._got.get(path, _UNKNOWN)
        if got is _UNKNOWN:
            return None
        self._got.move_to_end(path)
        return got                          # type: ignore[return-value]

    def due(self, path: str, now: float) -> bool:
        """Whether *path* is to be read (again): never this run, or
        ``FRESH_S`` ago."""
        at = self._checked.get(path)
        return at is None or now - at >= FRESH_S

    def checked(self, path: str, now: float) -> None:
        """*path* looked at *now* though it could not be read: not due again
        before ``FRESH_S``, what it said before kept."""
        if _key_ok(path):
            self._check(path, now)

    def _check(self, path: str, now: float) -> None:
        self._checked[path] = now
        self._checked.move_to_end(path)
        while len(self._checked) > CHECKED_MAX:
            self._checked.popitem(last=False)

    def put(self, path: str, info: Nfo | None, now: float) -> bool:
        """*info* for *path*, read *now*; True when it is not what was known."""
        if not _key_ok(path):
            return False
        self._check(path, now)
        old = self._got.get(path, _UNKNOWN)
        self._got[path] = info
        self._got.move_to_end(path)
        changed = old is _UNKNOWN or old != info
        if changed:
            self.dirty = True
            self._new_stamp(path)
        while len(self._got) > CACHE_MAX:
            gone, _i = self._got.popitem(last=False)
            self._checked.pop(gone, None)
            self._stamps.pop(gone, None)
            self.dirty = True
        return changed

    def recheck_under(self, folder: str) -> None:
        """What is in *folder* due to be read again: Rescan."""
        seps = os.sep + (os.altsep or "")
        root = folder.rstrip(seps)
        head = tuple(root + c for c in seps)
        for k in list(self._checked):
            if k.startswith(head):
                del self._checked[k]

    def clear(self) -> None:
        self._got.clear()
        self._checked.clear()
        self._stamps.clear()
        self.dirty = True

    def snapshot(self) -> list[tuple[str, Nfo | None]]:
        return list(self._got.items())

    def fresh(self) -> bool:
        """Whether nothing was put in or looked at yet: what is read from the
        file may take its place whole."""
        return not self._got and not self._checked

    def absorb(self, older: Cache) -> None:
        """What *older* (read from the file meanwhile) knows and this does
        not taken in under what this knows."""
        for k, info in reversed(older.snapshot()):
            if k not in self._got:
                self._got[k] = info
                self._got.move_to_end(k, last=False)
                self._new_stamp(k)
        while len(self._got) > CACHE_MAX:
            gone, _i = self._got.popitem(last=False)
            self._stamps.pop(gone, None)

    def load(self, text: str | bytes) -> None:
        """What a file holds taken in under what is known already."""
        for k, info in reversed(list(parse_cache(text).items())):
            if k not in self._got:
                self._got[k] = info
                self._got.move_to_end(k, last=False)
                self._new_stamp(k)
        while len(self._got) > CACHE_MAX:
            gone, _i = self._got.popitem(last=False)
            self._stamps.pop(gone, None)


#: A lone surrogate: a file name that is not UTF-8 ("Am\\udce9lie.nfo", an
#: old share's), which UTF-8 cannot write.
_SURROGATE = re.compile("[\ud800-\udfff]")


def _json_text(text: str) -> str:
    """JSON *text* (json.dumps's, ensure_ascii off) with each lone surrogate
    written as its escape: UTF-8 can write it, and it reads back as it was."""
    return _SURROGATE.sub(lambda m: "\\u%04x" % ord(m.group()), text)


def dumps(entries: list[tuple[str, Nfo | None]]) -> str:
    """*entries* as the cache file keeps them, the newest kept where all
    would not fit ``CACHE_FILE_MAX``; a path that is not UTF-8 kept as it
    is (``_json_text``)."""
    rows: list[str] = []
    size = 0
    for k, info in reversed(entries[-CACHE_MAX:]):
        if not _key_ok(k):
            continue
        row = _json_text(json.dumps([k, to_dict(info) if info is not None else None],
                                    ensure_ascii=False, separators=(",", ":")))
        size += len(row.encode("utf-8")) + 1
        if size > CACHE_FILE_MAX - 64:
            break
        rows.append(row)
    rows.reverse()
    return '{"v":%d,"nfo":[%s]}' % (CACHE_VERSION, ",".join(rows))


def parse_cache(text: str | bytes) -> dict[str, Nfo | None]:
    """A cache file's entries, each checked; nothing for a file of another
    form, too large, or not JSON."""
    if isinstance(text, (bytes, bytearray)):
        if len(text) > CACHE_FILE_MAX:
            return {}
        try:
            text = bytes(text).decode("utf-8")
        except UnicodeDecodeError:
            return {}
    if not isinstance(text, str) or len(text) > CACHE_FILE_MAX:
        return {}
    try:
        data = safe_json.loads(text)
    except ValueError:
        return {}
    if not isinstance(data, dict) or type(data.get("v")) is not int \
            or data.get("v") != CACHE_VERSION:
        return {}
    rows = data.get("nfo")
    if not isinstance(rows, list):
        return {}
    out: dict[str, Nfo | None] = {}
    for row in rows[-CACHE_MAX:]:
        if not isinstance(row, list) or len(row) != 2 or not _key_ok(row[0]):
            continue
        if row[1] is None:
            out[row[0]] = None
            continue
        info = from_dict(row[1])
        if info is not None:
            out[row[0]] = info
    return out
