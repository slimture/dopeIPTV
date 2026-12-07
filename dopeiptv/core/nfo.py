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
TVDB number). Kodi's "URL NFO" too: a file of one line, a TMDB or IMDb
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
  ``MAX_ELEMENTS`` elements, only the root's own children read, an
  element's text kept to ``TEXT_KEPT`` characters while it is read;
- numbers through core/num.py and in range (a year ``YEAR_MIN``..
  ``YEAR_MAX``, a season up to ``SEASON_MAX``, an episode up to
  ``EPISODE_MAX``), ids by strict patterns (TMDB's and TVDB's digits, at
  most ten; IMDb's ``tt`` and seven to ten digits);
- every text plain (core/tagless.py), without control characters: a title
  one line of at most ``TITLE_MAX`` characters, a plot of at most
  ``PLOT_MAX``; the window shows them as plain text.

A file that cannot be read, is too large, is no NFO or says nothing usable
gives None (``parse``, ``load``: never an exception) and the file name's
guess stands. What was read is kept between runs (``Cache``: an entry per
NFO file, its fields read back as from outside through the same checks -
``from_dict``, ``parse_cache`` -, at most ``CACHE_MAX`` entries and
``CACHE_FILE_MAX`` bytes). A row's words from it (``fields_for``): a film's
"Title (Year)", an episode's "Show · S1 E2 · Title".
"""

from __future__ import annotations

import json
import os
import re
from collections import OrderedDict
from dataclasses import dataclass, replace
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
#: A title's and a plot's most characters, once plain.
TITLE_MAX = 200
PLOT_MAX = 1500
#: The years, seasons and episodes taken.
YEAR_MIN, YEAR_MAX = 1870, 2100
SEASON_MAX = 999
EPISODE_MAX = 9999
#: The lines a URL NFO is looked through for an address, and the longest.
LINES_MAX = 32
LINE_MAX = 2048

MOVIE, SHOW, EPISODE = "movie", "tvshow", "episode"
KINDS = (MOVIE, SHOW, EPISODE)
_ROOTS = {"movie": MOVIE, "tvshow": SHOW, "episodedetails": EPISODE}

#: The fields an XML NFO's root has that are read; the rest is passed over.
_FIELDS = frozenset({"title", "originaltitle", "showtitle", "year", "premiered",
                     "aired", "plot", "outline", "season", "episode", "uniqueid",
                     "tmdbid", "imdbid", "id"})

_TMDB = re.compile(r"[0-9]{1,10}")
_IMDB = re.compile(r"tt[0-9]{7,10}")
_DATE = re.compile(r"\s*([0-9]{4})-[0-9]{2}-[0-9]{2}")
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
    text = tagless.plain(value[:TEXT_KEPT])
    text = _SPACES.sub(" ", _NOT_TEXT.sub(" ", text)).strip()
    return text[:most].rstrip()


def clean_plot(value: Any) -> str:
    """*value* as plain text of at most ``PLOT_MAX`` characters, its line ends
    kept (at most one blank line in a row)."""
    if not isinstance(value, str) or not value:
        return ""
    text = tagless.plain(value[:TEXT_KEPT]).replace("\r\n", "\n").replace("\r", "\n")
    text = _NOT_PLOT.sub(" ", text.replace(" ", "\n").replace(" ", "\n\n"))
    text = "\n".join(_SPACES.sub(" ", line).strip() for line in text.split("\n"))
    text = _BLANK_LINES.sub("\n\n", text).strip()
    return text[:PLOT_MAX].rstrip()


def _year(value: Any) -> int | None:
    n = num.digits(str(value).strip() if isinstance(value, str) else value, 4)
    return n if n is not None and YEAR_MIN <= n <= YEAR_MAX else None


def _date_year(value: Any) -> int | None:
    if not isinstance(value, str):
        return None
    m = _DATE.match(value[:64])
    return _year(m.group(1)) if m else None


def _count(value: Any, most: int) -> int | None:
    n = num.digits(str(value).strip() if isinstance(value, str) else value, 4)
    return n if n is not None and 0 <= n <= most else None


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

def read(path: str) -> bytes | None:
    """The bytes of the NFO at *path*: a plain file of at most ``NFO_MAX``
    bytes, never through a link; None otherwise."""
    from .picture_files import read_file
    if not isinstance(path, str) or not path or "\x00" in path:
        return None
    return read_file(path, NFO_MAX, follow=False)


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
                got = replace(got, tmdb=url.tmdb, imdb=url.imdb)
        return got if got.says_anything() else None
    url = _parse_urls(data)
    if url is None:
        return None
    return url if url.kind else replace(url, kind=role)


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

    def start(name: str, attrs: dict[str, str]) -> None:
        count[0] += 1
        depth[0] += 1
        if depth[0] > MAX_DEPTH or count[0] > MAX_ELEMENTS:
            raise _Stop("too deep")
        if depth[0] == 1:
            kind = _ROOTS.get(name.lower())
            if kind is None:
                raise _Stop("no NFO")
            root.append(kind)
        elif depth[0] == 2:
            low = name.lower()
            if low in _FIELDS:
                kind_attr = attrs.get("type") if low == "uniqueid" else None
                field[0], field[1], field[2], field[3] = low, kind_attr, [], 0

    def end(_name: str) -> None:
        if depth[0] == 2 and field[0] is not None:
            text = "".join(field[2])
            if field[0] == "uniqueid":
                if isinstance(field[1], str) and len(uniqueids) < 32:
                    uniqueids.append((field[1].strip().lower(), text))
            elif text.strip() and field[0] not in found:
                found[field[0]] = text
            field[0], field[1], field[2], field[3] = None, None, [], 0
        depth[0] -= 1
        if depth[0] == 0:
            end_at[0] = parser.CurrentByteIndex
            raise _Stop("done")

    def text(data_: str) -> None:
        if depth[0] >= 2 and field[0] is not None and field[3] < TEXT_KEPT:
            piece = data_[:TEXT_KEPT - field[3]]
            field[2].append(piece)
            field[3] += len(piece)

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
    return _fields(kind, found, uniqueids), rest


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

def film_name(info: Nfo) -> tuple[str, str, str]:
    """(the name a film's card shows, the title TMDB is asked by, its year)
    from *info*; ("", "", "") when it names no title."""
    title = info.title or info.original_title
    if not title:
        return "", "", ""
    year = str(info.year) if info.year is not None else ""
    return (f"{title} ({year})" if year else title), title, year


def episode_name(info: Nfo, show: str, season: int | None, number: int | None) -> str:
    """"Show · S1 E2 · Title" for an episode: the NFO's show, season, number
    and title over the file name's (*show*, *season*, *number*)."""
    show = info.show or show
    season = info.season if info.season is not None else season
    number = info.episode if info.episode is not None else number
    tag = f"S{season} E{number}" if season is not None and number is not None else ""
    return " · ".join(p for p in (show, tag, info.title) if p)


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
        self._checked: dict[str, float] = {}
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
            self._checked[path] = now

    def put(self, path: str, info: Nfo | None, now: float) -> bool:
        """*info* for *path*, read *now*; True when it is not what was known."""
        if not _key_ok(path):
            return False
        self._checked[path] = now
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


def dumps(entries: list[tuple[str, Nfo | None]]) -> str:
    """*entries* as the cache file keeps them, the newest kept where all
    would not fit ``CACHE_FILE_MAX``."""
    rows: list[str] = []
    size = 0
    for k, info in reversed(entries[-CACHE_MAX:]):
        if not _key_ok(k):
            continue
        row = json.dumps([k, to_dict(info) if info is not None else None],
                         ensure_ascii=False, separators=(",", ":"))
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
    if not isinstance(data, dict) or data.get("v") != CACHE_VERSION:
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
