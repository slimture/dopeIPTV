"""What TVmaze knows of a series, asked where TMDB has nothing: no key.

Its data is CC BY-SA 4.0, for any use as long as TVmaze is named and linked
to (``Show.link``): whoever shows what ``find`` gave shows that credit.
``find`` asks by the IMDb or TVDB id an NFO names, else by the title alone -
then only a show of that very name, and begun within a year of *year* where
one is known: nothing rather than another show's. Then the show once more by
its id, with its cast, pictures and episodes in the one answer.

Read as from outside: only api.tvmaze.com is asked, a redirect is never
followed (a lookup's own, to ``/shows/<id>``, is read for its number), at most
``ANSWER_MAX`` bytes, words plain and cut (core/nfo.py's own cleaners), a
picture's address only on TVmaze's picture host (``picture_ok``). The caller
has asked about privacy, offline mode and the switch first, and *go_on* is
asked again before each request after the first."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..core import nfo, num, safe_json
from ..core._lazy_requests import requests
from .epg import read_capped

BASE = "https://api.tvmaze.com"
SITE = "https://www.tvmaze.com"
#: The setting: "true" by default, and nothing is asked where the artwork
#: source is off (services/coverart.py).
K_ON = "tvmaze_series"
ANSWER_MAX = 8 * 1024 * 1024
#: The search hits looked through, and the episodes read.
HITS_MAX = 10
EPISODES_MAX = 5000
TITLE_MAX = 160

_PICTURE = re.compile(r"https://static\.tvmaze\.com/uploads/images/"
                      r"[a-z_]{1,40}/[0-9]{1,8}/[0-9]{1,12}\.(?:jpg|jpeg|png|webp)")
_SHOW = re.compile(r"(?:https://api\.tvmaze\.com)?/shows/([0-9]{1,10})")
_YEAR_AFTER = re.compile(r"(.*\S)\s*\(([0-9]{4})\)")


@dataclass(frozen=True)
class Episode:
    plot: str = ""
    minutes: int | None = None


@dataclass(frozen=True)
class Show:
    """A series as TVmaze tells of it; *poster* and *wide* addresses of its
    pictures, *episodes* by (season, number)."""
    ident: int = 0
    plot: str = ""
    genre: str = ""
    cast: str = ""
    rating: float | None = None
    minutes: int | None = None
    poster: str = ""
    wide: str = ""
    episodes: dict[tuple[int, int], Episode] = field(default_factory=dict, repr=False)

    @property
    def link(self) -> str:
        """Its page at TVmaze: what the credit links to."""
        return f"{SITE}/shows/{self.ident}" if self.ident else ""


def picture_ok(url: Any) -> bool:
    return isinstance(url, str) and bool(_PICTURE.fullmatch(url))


def _folded(name: Any) -> str:
    """A title as two spellings of it compare."""
    if not isinstance(name, str):
        return ""
    text = unicodedata.normalize("NFKD", name[:TITLE_MAX]).casefold().replace("&", " and ")
    return "".join(c for c in text if c.isalnum())


def _ask(path: str, params: dict[str, Any], timeout: float) -> tuple[Any, str]:
    """(the answer, where a redirect pointed) - (None, "") for a 404."""
    with requests.get(BASE + path, params=params, timeout=timeout, stream=True,
                      allow_redirects=False) as r:
        if r.status_code in (301, 302):
            return None, str(r.headers.get("location") or r.headers.get("Location") or "")[:200]
        if r.status_code == 404:
            return None, ""
        r.raise_for_status()
        return safe_json.loads(read_capped(r, limit=ANSWER_MAX)), ""


def _by_id(name: str, value: str, timeout: float) -> int | None:
    _got, where = _ask("/lookup/shows", {name: value}, timeout)
    m = _SHOW.fullmatch(where)
    return nfo.tmdb_id(m.group(1)) if m else None


def _by_title(title: str, year: int | None, timeout: float) -> int | None:
    m = _YEAR_AFTER.fullmatch(title)
    if m:
        title, year = m.group(1), year or int(m.group(2))
    wanted = _folded(title)
    if not wanted:
        return None
    hits, _ = _ask("/search/shows", {"q": title[:TITLE_MAX]}, timeout)
    for hit in hits[:HITS_MAX] if isinstance(hits, list) else ():
        show = hit.get("show") if isinstance(hit, dict) else None
        if not isinstance(show, dict) or _folded(show.get("name")) != wanted:
            continue
        begun = num.digits(str(show.get("premiered") or "")[:4], 4)
        if year and (begun is None or abs(begun - year) > 1):
            continue
        return nfo.tmdb_id(show.get("id"))
    return None


def find(title: str, year: int | None = None, imdb: str = "", tvdb: int | None = None,
         timeout: float = 3, go_on: Callable[[], bool] | None = None) -> Show:
    """The series *title* (see the module); an empty ``Show`` for none. A
    network error raises."""
    def on() -> bool:
        return go_on is None or go_on()
    ident = None
    if nfo.imdb_id(imdb):
        ident = _by_id("imdb", imdb, timeout)
    elif nfo.tmdb_id(tvdb):
        ident = _by_id("thetvdb", str(tvdb), timeout)
    if ident is None and on():
        ident = _by_title(title, year, timeout)
    if ident is None or not on():
        return Show()
    data, _ = _ask(f"/shows/{ident}", {"embed[]": ["cast", "images", "episodes"]}, timeout)
    return show_of(data)


def _dicts(value: Any, most: int) -> list[dict]:
    return [x for x in value[:most] if isinstance(x, dict)] if isinstance(value, list) else []


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def show_of(data: Any) -> Show:
    """TVmaze's record of a show, with what came embedded."""
    data = _dict(data)
    ident = nfo.tmdb_id(data.get("id"))
    if ident is None:
        return Show()
    more = _dict(data.get("_embedded"))
    genres = data.get("genres")
    image = _dict(data.get("image"))
    poster = next((str(u) for u in (image.get("original"), image.get("medium")) if picture_ok(u)), "")
    wide = ""
    for pic in _dicts(more.get("images"), 200):
        if pic.get("type") != "background":
            continue
        url = _dict(_dict(pic.get("resolutions")).get("original")).get("url")
        if picture_ok(url):
            wide = str(url)
            break
    episodes: dict[tuple[int, int], Episode] = {}
    for e in _dicts(more.get("episodes"), EPISODES_MAX):
        season, number = e.get("season"), e.get("number")
        if type(season) is int and type(number) is int and 0 <= season <= 9999 \
                and 0 <= number <= nfo.EPISODE_MAX:
            got = Episode(nfo.clean_plot(e.get("summary")), nfo.minutes_of(e.get("runtime")))
            if got.plot or got.minutes:
                episodes[season, number] = got
    return Show(
        ident, nfo.clean_plot(data.get("summary")),
        nfo.names_line(genres if isinstance(genres, list) else (), nfo.GENRES_MAX),
        nfo.names_line((_dict(c.get("person")).get("name") for c in _dicts(more.get("cast"), 200)),
                       nfo.CAST_MAX),
        nfo.rating_of(_dict(data.get("rating")).get("average")),
        nfo.minutes_of(data.get("averageRuntime")) or nfo.minutes_of(data.get("runtime")),
        poster, wide, episodes)
