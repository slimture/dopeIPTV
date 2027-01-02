"""TMDB metadata lookup: resolves movie/series poster, rating, IMDb id and
cast by title, with a persistent cache so each title is only searched once.

The details' answer also names the title's trailer on YouTube, when TMDB
knows one (``trailer_of``: the videos the same request returns, a key of
YouTube's own form alone); a title cached before that is asked once, when
its trailer is chosen (``PosterResolver.trailer_for``) - never while it
plays privately or offline mode is on. Nothing of the trailer itself is
fetched here: the window plays its page through yt-dlp when it is chosen."""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable

from ..core._lazy_requests import requests
from PyQt6.QtCore import QObject, QSettings, QThreadPool, QTimer


from ..core import nfo, offline, privacy
from ..core.log import log
from ..core.names import film_year
from ..core.workers import _ACTIVE_WORKERS, Worker, _start

_BRACKETED = re.compile(r"[\[({][^\])}]*[\])}]")
_YEARS = re.compile(r"\b(?:19|20)\d{2}\b")
#: A cast member's part, as long as the detail column keeps it.
ROLE_MAX = 80
#: A YouTube video's id as TMDB gives it: YouTube's own form, nothing else.
_YOUTUBE_KEY = re.compile(r"[A-Za-z0-9_-]{6,20}")
#: How many of TMDB's videos are looked at for a trailer.
VIDEOS_MAX = 60
#: Where a trailer's YouTube id plays.
TRAILER_PAGE = "https://www.youtube.com/watch?v="


def trailer_of(videos: object) -> str | None:
    """The YouTube id of a title's trailer in TMDB's videos answer
    (``{"results": [{"site", "type", "key", "official"}...]}``) - an
    official trailer first, then any trailer, then a teaser - or None. Read
    as from outside: a key of YouTube's own form alone."""
    results = videos.get("results") if isinstance(videos, dict) else None
    if not isinstance(results, list):
        return None
    best: tuple[int, str] | None = None
    for v in results[:VIDEOS_MAX]:
        if not isinstance(v, dict) or v.get("site") != "YouTube":
            continue
        key = v.get("key")
        if not isinstance(key, str) or not _YOUTUBE_KEY.fullmatch(key):
            continue
        kind = v.get("type")
        rank = (0 if kind == "Trailer" and v.get("official") is True
                else 1 if kind == "Trailer" else 2 if kind == "Teaser" else None)
        if rank is not None and (best is None or rank < best[0]):
            best = (rank, key)
    return best[1] if best else None


def trailer_url(key: str) -> str | None:
    """The page a trailer's YouTube id plays at, or None for no such id."""
    if isinstance(key, str) and _YOUTUBE_KEY.fullmatch(key):
        return TRAILER_PAGE + key
    return None


def _role(value: object) -> str:
    """The part a cast member plays, as TMDB writes it: text, one line,
    at most ROLE_MAX characters."""
    text = " ".join(value.split()) if isinstance(value, str) else ""
    return text[:ROLE_MAX]


def without_brackets(text: str, repl: str = " ") -> str:
    """Every bracketed part of *text* - "[MULTI]", "(1080p)", "{x}" - put
    as *repl*: re.sub(_BRACKETED, repl, text), in linear time. A bracket
    opened after the last one closed begins no part, so what follows the
    last closing bracket is never searched (a provider's name of many
    opening brackets was scanned to its end from each)."""
    last = max(text.rfind("]"), text.rfind(")"), text.rfind("}"))
    if last < 0:
        return text
    return _BRACKETED.sub(repl, text[:last + 1]) + text[last + 1:]


def _tmdb_dbg(msg: str) -> None:
    # Verbose TMDB title-resolution trace (query, match/no-match/error), shown
    # with DOPEIPTV_LOG=debug so cover problems can be diagnosed from a log.
    log.debug("[tmdb] %s", msg)


def _tmdb_trace(kind: str, q: Any, raw: Any, rest: str = "") -> None:
    """One line of the trace, its title left out while private viewing is on
    or for a title played privately (AGENTS.md rule 4: a title in a log goes
    through privacy.for_log) - and the rest with it, which may quote the
    request (an outside review of 1.7.1)."""
    if privacy.title_private(raw) or privacy.for_log(raw) is not raw:
        _tmdb_dbg(f"{kind} <private>")
    else:
        _tmdb_dbg(f"{kind} q={q!r} raw={raw!r}{rest}")


def bundled_tmdb_key() -> str:
    """The built-in TMDB key that makes posters work out of the box, so a
    user never has to create their own account.

    Read from the DOPEIPTV_TMDB_KEY environment variable (set for local
    dev and baked into release builds from a CI secret) or, failing that,
    an optional git-ignored ``dopeiptv/_tmdb_key.py`` exposing
    ``TMDB_API_KEY``. Deliberately NOT committed to the public repo, so
    the source tree carries no scrapeable secret while released binaries
    still ship a working key. A user's own key (Settings) always wins
    over this."""
    key = (os.environ.get("DOPEIPTV_TMDB_KEY") or "").strip()
    if key:
        return key
    try:
        from .._tmdb_key import TMDB_API_KEY  # type: ignore
        return (TMDB_API_KEY or "").strip()
    except Exception:
        return ""



#: A lookup's answer when its title began to play privately before the
#: request went: nothing was asked.
_PRIVATE: dict = {"private": True}
#: The same for a trailer asked of TMDB.
_PRIVATE_TRAILER = object()


def picture_urls(details: Any) -> list[str]:
    """The pictures TMDB named in a title's *details*: its poster, its
    backdrop, its cast's photos."""
    if not isinstance(details, dict):
        return []
    urls = [details.get("poster_url"), details.get("backdrop_url")]
    cast = details.get("cast")
    if isinstance(cast, list):
        urls += [c.get("profile_url") for c in cast if isinstance(c, dict)]
    return [u for u in urls if isinstance(u, str) and u]

#: The most of a title's record with its credits that is read.
RECORD_MAX = 4 * 1024 * 1024


class TmdbClient:
    """Thin wrapper around the TMDB v3 search/details endpoints."""

    # w500 poster: sharp enough to display at a much larger size than the
    # old w342 without visibly upscaling/blurring in the detail panel.
    IMG_BASE = "https://image.tmdb.org/t/p/w500"
    PROFILE_IMG_BASE = "https://image.tmdb.org/t/p/w185"
    # A series' page lays its backdrop across the pane, an episode's still
    # in a card a few hundred pixels wide.
    BACKDROP_IMG_BASE = "https://image.tmdb.org/t/p/w780"
    STILL_IMG_BASE = "https://image.tmdb.org/t/p/w300"
    BASE = "https://api.themoviedb.org/3"

    def __init__(self, api_key: str, *, poster_timeout: float = 10) -> None:
        self.api_key = api_key
        self.poster_timeout = poster_timeout

    def poster_url(self, title: str, kind: str) -> str | None:
        return (self.fetch_details(title, kind) or {}).get("poster_url")

    def poster_by_search(self, title: str, kind: str, year: int | None = None,
                         strict: bool = False) -> str:
        """The poster of *title*'s best search hit, from the search's own
        answer: a request, or two when the year finds nothing - no details,
        no credits (Local files' cards ask only this, the least TMDB needs).
        *year* chooses among the hits, never part of the words; *strict*
        with a year takes only a hit within a year of it - no poster rather
        than another title's (#67: "Big Shot (2021)", a show, had shown a
        film of a like name; "Ben 10 (2016)" a 2009 film's). "" for none."""
        hit = self.match_by_search(title, kind, year, strict)
        return self._poster_url(hit.get("poster_path"))

    def match_by_search(self, title: str, kind: str, year: int | None = None,
                        strict: bool = False) -> dict:
        """One match for a library poster and its accompanying overview."""
        endpoint = "movie" if kind == "vod" else "tv"
        params: dict[str, Any] = {"api_key": self.api_key, "query": title,
                                  "include_adult": "false"}
        if year is not None:
            params["year" if endpoint == "movie" else "first_air_date_year"] = year
        r = requests.get(f"{self.BASE}/search/{endpoint}", params=params,
                         timeout=self.poster_timeout, allow_redirects=False)
        r.raise_for_status()
        results = r.json().get("results") or []
        if not results and year is not None and not privacy.title_private(title):
            params.pop("year", None)
            params.pop("first_air_date_year", None)
            r = requests.get(f"{self.BASE}/search/{endpoint}", params=params,
                             timeout=self.poster_timeout, allow_redirects=False)
            r.raise_for_status()
            results = r.json().get("results") or []
        results = [x for x in results if isinstance(x, dict)]
        if strict and year is not None:
            near = (year - 1, year, year + 1)
            results = [x for x in results if self._result_year(x) in near]
        return self._pick_result(results, year) or {}

    def poster_by_id(self, tmdb_id: object, kind: str) -> str:
        """The poster of TMDB's title *tmdb_id* - a film for *kind* "vod",
        else a show - from its own record: one request with the key and the
        id alone, nothing of the file, its name or the person (a Local files
        card whose NFO names the id, core/nfo.py). "" for none, a 404 too."""
        return self._poster_url(self.match_by_id(tmdb_id, kind).get("poster_path"))

    def match_by_id(self, tmdb_id: object, kind: str) -> dict:
        tid = nfo.tmdb_id(tmdb_id)
        if tid is None:
            return {}
        endpoint = "movie" if kind == "vod" else "tv"
        r = requests.get(f"{self.BASE}/{endpoint}/{tid}",
                         params={"api_key": self.api_key}, timeout=self.poster_timeout,
                         allow_redirects=False)
        if r.status_code == 404:
            return {}
        r.raise_for_status()
        data = r.json()
        return data if isinstance(data, dict) else {}

    def title_record(self, tmdb_id: object, kind: str) -> dict:
        """TMDB's own record of title *tmdb_id* with its credits, in one
        request with the key and the id alone ({} for none): what a shared
        title's page shows that its files do not say."""
        from ..core import safe_json
        from .epg import read_capped
        tid = nfo.tmdb_id(tmdb_id)
        if tid is None:
            return {}
        endpoint = "movie" if kind == "vod" else "tv"
        with requests.get(f"{self.BASE}/{endpoint}/{tid}",
                          params={"api_key": self.api_key, "append_to_response": "credits"},
                          timeout=self.poster_timeout, allow_redirects=False, stream=True) as r:
            if r.status_code == 404:
                return {}
            r.raise_for_status()
            data = safe_json.loads(read_capped(r, limit=RECORD_MAX))
        return data if isinstance(data, dict) else {}

    def poster_by_imdb(self, imdb_id: object, kind: str) -> str:
        """The poster of the title IMDb's *imdb_id* names, through TMDB's
        /find by that id: the key, the id and which kind of id alone. The
        kind asked (*kind* "vod" a film, else a show) first, the other after
        - one id names one title. "" for none, a 404 too."""
        return self._poster_url(self.match_by_imdb(imdb_id, kind).get("poster_path"))

    def match_by_imdb(self, imdb_id: object, kind: str) -> dict:
        tt = nfo.imdb_id(imdb_id)
        if not tt:
            return {}
        r = requests.get(f"{self.BASE}/find/{tt}",
                         params={"api_key": self.api_key, "external_source": "imdb_id"},
                         timeout=self.poster_timeout, allow_redirects=False)
        if r.status_code == 404:
            return {}
        r.raise_for_status()
        data = r.json()
        if not isinstance(data, dict):
            return {}
        order = ("movie_results", "tv_results") if kind == "vod" \
            else ("tv_results", "movie_results")
        for key in order:
            results = data.get(key)
            for hit in results if isinstance(results, list) else ():
                if isinstance(hit, dict):
                    url = self._poster_url(hit.get("poster_path"))
                    if url:
                        return hit
        return {}

    @classmethod
    def _poster_url(cls, path: object) -> str:
        """TMDB's picture address for a poster path of its own form ("/abc.jpg");
        "" for anything else."""
        if not isinstance(path, str) or not path.startswith("/") or "?" in path \
                or "#" in path or "\\" in path or len(path) > 200 \
                or any(c.isspace() or ord(c) < 0x20 for c in path):
            return ""
        return f"{cls.IMG_BASE}{path}"

    @staticmethod
    def _result_year(r: dict) -> int | None:
        d = r.get("release_date") or r.get("first_air_date") or ""
        try:
            return int(d[:4])
        except (ValueError, TypeError):
            return None

    @classmethod
    def _pick_result(cls, results: list[dict],
                     year: int | None) -> dict | None:
        """Choose the best search hit the way the manual dialog's user
        does - prefer a result that actually HAS a poster (and, when we
        know the year, one that matches it) over a blind results[0].
        A bare results[0] with no poster_path is exactly the case where
        auto-match 'found something' but showed no cover while the user
        could see the right poster one row down in the dialog."""
        if not results:
            return None
        if year is not None:
            same_year = [r for r in results
                         if cls._result_year(r) == year and r.get("poster_path")]
            if same_year:
                return same_year[0]
            near_year = [r for r in results
                         if cls._result_year(r) in (year - 1, year, year + 1)
                         and r.get("poster_path")]
            if near_year:
                return near_year[0]
        with_poster = [r for r in results if r.get("poster_path")]
        if with_poster:
            return with_poster[0]
        return results[0]

    def fetch_details(self, title: str, kind: str, year: int | None = None,
                      go_on: Callable[[], bool] | None = None) -> dict | None:
        """Search by title (optionally narrowed by year), then fetch
        poster/rating/IMDb id/cast in one combined request
        (append_to_response) for the best match. *go_on* is asked before
        each request after the first - a title that began to play
        privately meanwhile: nothing more is asked, ``_PRIVATE`` back."""
        endpoint = "movie" if kind == "vod" else "tv"
        params: dict[str, Any] = {"api_key": self.api_key, "query": title,
                                  "include_adult": "false"}
        if year is not None:
            params["year" if endpoint == "movie"
                   else "first_air_date_year"] = year
        r = requests.get(
            f"{self.BASE}/search/{endpoint}", params=params, timeout=10)
        r.raise_for_status()
        results = r.json().get("results") or []
        # If a year filter returned nothing, retry without it - the
        # provider's year can be wrong/missing and a title-only hit
        # still beats no cover.
        if not results and year is not None:
            if go_on is not None and not go_on():
                return _PRIVATE
            params.pop("year", None)
            params.pop("first_air_date_year", None)
            r = requests.get(
                f"{self.BASE}/search/{endpoint}", params=params, timeout=10)
            r.raise_for_status()
            results = r.json().get("results") or []
        best = self._pick_result(results, year)
        if not best:
            return None
        tid = best.get("id")
        if tid is None:
            return None
        if go_on is not None and not go_on():
            return _PRIVATE
        r2 = requests.get(
            f"{self.BASE}/{endpoint}/{tid}",
            params={"api_key": self.api_key,
                    "append_to_response": "external_ids,credits,videos"},
            timeout=10)
        r2.raise_for_status()
        d = r2.json()
        poster_path = d.get("poster_path") or best.get("poster_path")
        cast = []
        for c in (d.get("credits") or {}).get("cast") or []:
            name = c.get("name")
            if not name:
                continue
            profile_path = c.get("profile_path")
            cast.append({
                "name": name,
                "character": _role(c.get("character")),
                "person_id": c.get("id"),
                "profile_url": (f"{self.PROFILE_IMG_BASE}{profile_path}"
                                if profile_path else None),
            })
            if len(cast) == 8:
                break
        genres = ", ".join(g.get("name", "") for g in d.get("genres") or []
                          if g.get("name"))
        release = (d.get("release_date") or d.get("first_air_date") or "")
        backdrop = d.get("backdrop_path") or best.get("backdrop_path")
        return {
            "tmdb_id": tid,
            "title": d.get("title") or d.get("name") or "",
            "poster_url": f"{self.IMG_BASE}{poster_path}" if poster_path else None,
            "backdrop_url": (f"{self.BACKDROP_IMG_BASE}{backdrop}"
                             if backdrop else None),
            "rating": d.get("vote_average") or None,
            "imdb_id": (d.get("external_ids") or {}).get("imdb_id"),
            "cast": cast,
            "overview": d.get("overview") or "",
            "genres": genres,
            "release_date": release,
            "trailer": trailer_of(d.get("videos")),
        }

    def person_credits(self, person_id: int) -> list[str]:
        """Titles (movies + TV shows) a person has appeared in."""
        r = requests.get(
            f"{self.BASE}/person/{person_id}/combined_credits",
            params={"api_key": self.api_key}, timeout=10)
        r.raise_for_status()
        cast = r.json().get("cast") or []
        titles = [c.get("title") or c.get("name") for c in cast]
        return [t for t in titles if t]

    def search(self, title: str, kind: str,
               year: int | None = None) -> list[dict]:
        """Return up to 12 candidate matches for a title. Used by the manual
        'Match on TMDB...' dialog so the user can pick the correct one when
        auto-match fails (dirty provider titles, ambiguous names, ...)."""
        endpoint = "movie" if kind == "vod" else "tv"
        params: dict[str, Any] = {"api_key": self.api_key, "query": title,
                                  "include_adult": "false"}
        if year is not None:
            params["year" if endpoint == "movie" else "first_air_date_year"] = year
        r = requests.get(f"{self.BASE}/search/{endpoint}", params=params,
                         timeout=10)
        r.raise_for_status()
        results = (r.json().get("results") or [])[:12]
        out: list[dict] = []
        for it in results:
            release = (it.get("release_date") or it.get("first_air_date") or "")
            year_str = release[:4] if release else ""
            poster = it.get("poster_path")
            out.append({
                "tmdb_id": it.get("id"),
                "title": it.get("title") or it.get("name") or "?",
                "year": year_str,
                "overview": it.get("overview") or "",
                "poster_url": (f"{self.IMG_BASE}{poster}"
                               if poster else None),
                "vote": it.get("vote_average") or None,
            })
        return out

    def trending(self, kind: str, pages: int = 4,
                 languages: tuple[str, ...] = ("en-US",)) -> list[dict]:
        """This week's most popular movies (*kind* "vod") or series, most
        popular first: ``{"id", "titles", "year"}`` each. *titles* holds
        the title in every one of *languages* and the original one, as the
        provider may name a title any of those ways. The chart's order is
        the first language's; the others only add titles."""
        endpoint = "movie" if kind == "vod" else "tv"
        rows: dict[int, dict] = {}
        order: list[int] = []
        for lang in languages:
            for page in range(1, pages + 1):
                params: dict[str, Any] = {"api_key": self.api_key,
                                          "page": page, "language": lang}
                r = requests.get(f"{self.BASE}/trending/{endpoint}/week",
                                 params=params, timeout=10)
                r.raise_for_status()
                data = r.json() or {}
                for res in data.get("results") or []:
                    tid = res.get("id")
                    if not isinstance(tid, int):
                        continue
                    row = rows.get(tid)
                    if row is None:
                        if lang != languages[0]:
                            continue
                        row = rows[tid] = {"id": tid, "titles": [],
                                           "year": self._result_year(res)}
                        order.append(tid)
                    for key in ("title", "name", "original_title",
                                "original_name"):
                        title = res.get(key)
                        if title and title not in row["titles"]:
                            row["titles"].append(title)
                if page >= int(data.get("total_pages") or 1):
                    break
        return [rows[i] for i in order]

    def fetch_details_by_id(self, tmdb_id: int, kind: str) -> dict | None:
        """Same shape as fetch_details() but skips the search step - used
        by the manual-match flow after the user has picked an id."""
        endpoint = "movie" if kind == "vod" else "tv"
        r = requests.get(
            f"{self.BASE}/{endpoint}/{tmdb_id}",
            params={"api_key": self.api_key,
                    "append_to_response": "external_ids,credits,videos"},
            timeout=10)
        r.raise_for_status()
        d = r.json()
        poster_path = d.get("poster_path")
        cast = []
        for c in (d.get("credits") or {}).get("cast") or []:
            name = c.get("name")
            if not name:
                continue
            profile_path = c.get("profile_path")
            cast.append({
                "name": name,
                "character": _role(c.get("character")),
                "person_id": c.get("id"),
                "profile_url": (f"{self.PROFILE_IMG_BASE}{profile_path}"
                                if profile_path else None),
            })
            if len(cast) == 8:
                break
        genres = ", ".join(g.get("name", "") for g in d.get("genres") or []
                          if g.get("name"))
        release = (d.get("release_date") or d.get("first_air_date") or "")
        backdrop = d.get("backdrop_path")
        return {
            "tmdb_id": int(tmdb_id),
            "title": d.get("title") or d.get("name") or "",
            "poster_url": f"{self.IMG_BASE}{poster_path}" if poster_path else None,
            "backdrop_url": (f"{self.BACKDROP_IMG_BASE}{backdrop}"
                             if backdrop else None),
            "rating": d.get("vote_average") or None,
            "imdb_id": (d.get("external_ids") or {}).get("imdb_id"),
            "cast": cast,
            "overview": d.get("overview") or "",
            "genres": genres,
            "release_date": release,
            "trailer": trailer_of(d.get("videos")),
        }

    def trailer(self, tmdb_id: int, kind: str) -> str | None:
        """The YouTube id of a title's trailer, asked of TMDB by its id (a
        title cached before the details named it) - None for none."""
        endpoint = "movie" if kind == "vod" else "tv"
        r = requests.get(f"{self.BASE}/{endpoint}/{int(tmdb_id)}/videos",
                         params={"api_key": self.api_key}, timeout=10)
        r.raise_for_status()
        return trailer_of(r.json())

    def season_episodes(self, tmdb_id: int, season: int) -> dict[int, dict]:
        """A season of a show by its TMDB id: episode number -> {"still",
        "overview", "name", "runtime"} - what a series' page shows for an
        episode its source gives no picture of."""
        r = requests.get(
            f"{self.BASE}/tv/{int(tmdb_id)}/season/{int(season)}",
            params={"api_key": self.api_key}, timeout=10)
        r.raise_for_status()
        out: dict[int, dict] = {}
        for ep in (r.json() or {}).get("episodes") or []:
            n = ep.get("episode_number")
            if not isinstance(n, int):
                continue
            still = ep.get("still_path")
            out[n] = {"still": f"{self.STILL_IMG_BASE}{still}" if still else "",
                      "overview": str(ep.get("overview") or ""),
                      "name": str(ep.get("name") or ""),
                      "runtime": ep.get("runtime") if isinstance(ep.get("runtime"), int) else 0}
        return out

    def search_person(self, name: str) -> int | None:
        """Resolve a person's name to their TMDB id (top match)."""
        r = requests.get(
            f"{self.BASE}/search/person",
            params={"api_key": self.api_key, "query": name,
                    "include_adult": "false"},
            timeout=10)
        r.raise_for_status()
        results = r.json().get("results") or []
        return results[0].get("id") if results else None

    def search_people(self, query: str) -> list[dict]:
        """The people TMDB finds for *query*, in its order, for the Search
        page's People (the words typed, nothing else - no adult entries):
        each one's id, name, photo and up to three titles they are known
        for, read from TMDB's answer as from outside (`people_of`)."""
        r = requests.get(
            f"{self.BASE}/search/person",
            params={"api_key": self.api_key, "query": query[:PEOPLE_QUERY_MAX],
                    "include_adult": "false"},
            timeout=10)
        r.raise_for_status()
        return people_of(r.json(), self.PROFILE_IMG_BASE)


#: At most this many of TMDB's people kept from one answer (its first page).
PEOPLE_MAX = 20
#: What of the words typed is sent: never more than this many characters.
PEOPLE_QUERY_MAX = 100
#: A name, a title they are known for: one line of at most this many characters.
PERSON_TEXT_MAX = 120
#: A profile picture's path as TMDB names it: "/abc123.jpg" - nothing that
#: could reach another host or folder.
_PROFILE_PATH = re.compile(r"/[A-Za-z0-9_-]{1,64}\.(?:jpg|jpeg|png|webp)")


def _person_text(value: object) -> str:
    text = " ".join(value.split()) if isinstance(value, str) else ""
    return text[:PERSON_TEXT_MAX]


def people_of(answer: object, profile_base: str = TmdbClient.PROFILE_IMG_BASE) -> list[dict]:
    """TMDB's /search/person answer as the Search page's people: a list of
    {"id", "name", "photo", "known_for"} - an id a whole number in range, a
    name of one plain line, a photo only on TMDB's picture server by a path
    of its own form, at most three titles; anything else left out."""
    if not isinstance(answer, dict):
        return []
    results = answer.get("results")
    if not isinstance(results, list):
        return []
    out: list[dict] = []
    seen: set[int] = set()
    for r in results:
        if len(out) >= PEOPLE_MAX:
            break
        if not isinstance(r, dict) or r.get("adult") is True:
            continue
        pid = r.get("id")
        if isinstance(pid, bool) or not isinstance(pid, int) or not 0 < pid < 10 ** 12 \
                or pid in seen:
            continue
        name = _person_text(r.get("name"))
        if not name:
            continue
        path = r.get("profile_path")
        photo = (f"{profile_base}{path}" if isinstance(path, str)
                 and _PROFILE_PATH.fullmatch(path) else "")
        known: list[str] = []
        titles = r.get("known_for")
        for t in titles if isinstance(titles, list) else ():
            if len(known) >= 3:
                break
            if isinstance(t, dict):
                title = _person_text(t.get("title") or t.get("name"))
                if title and title not in known:
                    known.append(title)
        seen.add(pid)
        out.append({"id": pid, "name": name, "photo": photo, "known_for": known})
    return out


class CacheFiles:
    """Where PosterResolver keeps its caches: a JSON file each, beside the
    settings file it is given (cache.ini -> cache.d/), written on a thread
    of their own. Kept in the settings file, each save had Qt rewrite all
    of it on the GUI thread - 7.7 MB with a full poster cache, 0.25 s - two
    seconds after every batch of lookups: a stall while browsing, video
    included. A cache found in the settings file (where older versions
    kept it) is moved out on first read. Settings that are not an INI
    file keep the caches in them, as before."""

    def __init__(self, settings: QSettings) -> None:
        self.settings = settings
        self.dir: Path | None = None
        name = settings.fileName()
        if settings.format() == QSettings.Format.IniFormat and name:
            f = Path(name)
            self.dir = f.with_name(f.stem + ".d")
        self._lock = threading.Lock()
        self._pending: dict[str, Any] = {}
        self._writer: threading.Thread | None = None
        self._closed = False

    def _file(self, key: str) -> Path | None:
        return None if self.dir is None else self.dir / f"{key}.json"

    def load(self, key: str) -> Any:
        """What was saved under *key*; None when nothing (or damaged)."""
        f = self._file(key)
        data: Any = None
        found = False
        if f is not None:
            try:
                with f.open(encoding="utf-8") as fh:
                    data = json.load(fh)
                found = True
            except FileNotFoundError:
                pass
            except (OSError, ValueError):
                found = True                    # damaged: start over
        legacy = self.settings.contains(key)
        if not found and legacy:
            try:
                raw = self.settings.value(key, "") or ""
                data = json.loads(raw) if raw else None
            except Exception:
                data = None
        if f is not None and legacy:
            self.settings.remove(key)
            if not found and data is not None:
                self.save(key, data)
        return data

    def save(self, key: str, data: Any) -> None:
        if self._closed:
            return
        if self.dir is None:
            self.settings.setValue(key, json.dumps(data))
            return
        with self._lock:
            self._pending[key] = data           # the latest one wins
            if self._writer is None:
                self._writer = threading.Thread(
                    target=self._write_pending, name="tmdb-cache",
                    daemon=True)
                self._writer.start()

    def _write_pending(self) -> None:
        while True:
            with self._lock:
                if not self._pending:
                    self._writer = None
                    return
                key, data = self._pending.popitem()
            self._write(key, data)

    def _write(self, key: str, data: Any) -> None:
        f = self._file(key)
        if f is None:
            return
        tmp = f.with_name(f.name + ".part")
        try:
            f.parent.mkdir(parents=True, exist_ok=True)
            with tmp.open("w", encoding="utf-8") as fh:
                # An entry at a time, not one json.dumps of the whole: that
                # holds the interpreter (and the window) for its whole run.
                if isinstance(data, dict):
                    fh.write("{")
                    for i, (k, v) in enumerate(list(data.items())):
                        fh.write(("," if i else "") + json.dumps(k) + ":"
                                 + json.dumps(v))
                    fh.write("}")
                else:
                    fh.write(json.dumps(data))
            tmp.replace(f)
        except (OSError, TypeError, ValueError, RuntimeError) as e:
            log.warning("tmdb cache: could not write %s: %s", f, e)
            try:
                tmp.unlink()
            except OSError:
                pass

    def flush(self) -> None:
        """Write what is waiting now, on this thread (on quit)."""
        writer = self._writer
        if writer is not None:
            writer.join(timeout=5)
        with self._lock:
            pending, self._pending = self._pending, {}
        for key, data in pending.items():
            self._write(key, data)

    def clear(self) -> None:
        """Forget every saved cache, and save nothing more this session
        (Settings -> Reset all, which then quits)."""
        self._closed = True
        with self._lock:
            self._pending.clear()
        writer = self._writer
        if writer is not None:
            writer.join(timeout=5)
        if self.dir is not None:
            shutil.rmtree(self.dir, ignore_errors=True)


class PosterResolver(QObject):
    """Async, cached title -> TMDB metadata resolver.

    Mirrors LogoLoader's get()/callback pattern: returns the cached value
    (or None) immediately and, if unresolved, kicks off a background
    search that invokes *callback* once done so the caller can repaint.
    """

    CACHE_KEY = "tmdb_poster_cache_v3"
    # Separate cache for direct tmdb-id -> {name, poster} lookups, used
    # to render the Trakt watched history (which only gives us ids).
    BYID_CACHE_KEY = "tmdb_byid_cache_v1"
    CACHE_MATCHER_VER_KEY = "tmdb_matcher_version"
    # Bump when the auto-matcher gets smarter (year filter, best-poster
    # pick, ...) so previously-cached 'no match / no poster' results are
    # dropped once and re-searched with the better logic. Entries that
    # already have a poster, and manual picks, are always kept.
    # 4: a year in a title may be the title's own - only what was looked up
    # by the wrong one goes (_years_misread), poster or not.
    CACHE_MATCHER_VER = 4
    PERSON_CACHE_KEY = "tmdb_person_cache"
    PERSON_ID_CACHE_KEY = "tmdb_person_id_cache"

    # Hard caps so months of browsing can't grow these caches without bound
    # (an ever-larger cache file slows every save and the startup load, which
    # is how an app "starts to lag after a while"). Generous enough to cover a
    # huge library; when full, the oldest entries are dropped and simply
    # re-resolve once if that title is revisited. dicts preserve insertion
    # order, so "oldest" == the front of the dict.
    MAX_POSTER = 12000
    MAX_BYID = 12000
    MAX_PERSON = 3000
    MAX_PERSON_ID = 6000

    #: The lookups a list asked for in passing that may wait for the pool:
    #: older ones beyond are let go, their rows long scrolled past - more
    #: than any page shows at once.
    MAX_QUEUED = 320

    @staticmethod
    def _capped(d: dict, limit: int) -> dict:
        """Trim *d* to its newest *limit* entries (keeping the tail) - never
        a match the person picked by hand, which no search brings back."""
        over = len(d) - limit
        if over <= 0:
            return d
        old = [k for k, v in d.items()
               if not (isinstance(v, dict) and v.get("manual"))][:over]
        gone = set(old)
        return {k: v for k, v in d.items() if k not in gone}

    def __init__(self, pool: QThreadPool, settings: QSettings,
                 client: TmdbClient) -> None:
        super().__init__()
        self.pool = pool
        self.settings = settings
        self.client = client
        self.files = CacheFiles(settings)
        raw = self.files.load(self.CACHE_KEY) or {}
        if not isinstance(raw, dict):
            raw = {}                    # damaged: start over, never crash
        # Migrate the older cache format (plain poster-URL strings) to the
        # richer dict format transparently.
        self._cache: dict[str, dict] = {
            k: (v if isinstance(v, dict) else {"poster_url": v or None})
            for k, v in raw.items()
        }
        # One-time prune after a matcher upgrade: drop entries that
        # resolved without a poster so the improved matcher re-runs for
        # them. Titles that already have a poster (and manual overrides)
        # are untouched, so this costs re-searches only for the previous
        # failures, once.
        try:
            stored_ver = int(
                settings.value(self.CACHE_MATCHER_VER_KEY, 0) or 0)
        except (ValueError, TypeError):
            stored_ver = 0
        if stored_ver < self.CACHE_MATCHER_VER:
            before = len(self._cache)
            self._cache = {
                k: v for k, v in self._cache.items()
                if v.get("manual") or (
                    (stored_ver >= 3 or v.get("poster_url"))
                    and not self._years_misread(k.partition(":")[2]))}
            settings.setValue(self.CACHE_MATCHER_VER_KEY,
                              self.CACHE_MATCHER_VER)
            self.files.save(self.CACHE_KEY, self._cache)
            _tmdb_dbg(f"cache prune: dropped {before - len(self._cache)} "
                      f"entries for re-match")
        self._pending: set[str] = set()
        # Lookups that errored (timeout, 5xx, offline) this session. Kept out
        # of _cache, which is persisted: a network hiccup stored as "no
        # match" left that title without a poster for good.
        self._failed: set[str] = set()
        self._waiting: dict[str, list[Callable]] = {}
        # Lookups on the pool not begun yet, the oldest first (_bump,
        # _trim_queue); one takes itself out as it begins, on the pool's
        # thread - hence the lock.
        self._queued: OrderedDict[str, Worker] = OrderedDict()
        self._queue_lock = threading.Lock()
        self._seq = 0
        # Those more than a list's row waits for (the column under the
        # video, a series' page): never let go.
        self._held: set[str] = set()
        # Titles whose backdrop was asked for this session (fill_backdrop).
        self._backdrop_asked: set[str] = set()
        self._dirty = False
        # tmdb-id lookup cache ("vod:123"/"series:456" -> {name, poster}).
        self._byid_cache: dict[str, dict] = (
            self.files.load(self.BYID_CACHE_KEY) or {})
        if not isinstance(self._byid_cache, dict):
            self._byid_cache = {}
        self._byid_pending: set[str] = set()
        self._byid_waiting: dict[str, list[Callable]] = {}
        self._byid_dirty = False
        self._person_cache: dict[str, list[str]] = (
            self.files.load(self.PERSON_CACHE_KEY) or {})
        if not isinstance(self._person_cache, dict):
            self._person_cache = {}
        self._person_pending: set[str] = set()
        self._person_waiting: dict[str, list[Callable]] = {}
        self._person_id_cache: dict[str, int | None] = (
            self.files.load(self.PERSON_ID_CACHE_KEY) or {})
        if not isinstance(self._person_id_cache, dict):
            self._person_id_cache = {}
        # Enforce the caps on already-persisted caches too, so an existing
        # oversized cache file shrinks on the next launch instead of lingering.
        self._cache = self._capped(self._cache, self.MAX_POSTER)
        self._byid_cache = self._capped(self._byid_cache, self.MAX_BYID)
        self._person_cache = self._capped(self._person_cache, self.MAX_PERSON)
        self._person_id_cache = self._capped(
            self._person_id_cache, self.MAX_PERSON_ID)
        self._person_id_pending: set[str] = set()
        self._person_id_waiting: dict[str, list[Callable]] = {}
        # A resolved entry writes the whole (growing) cache back to
        # QSettings on the main thread. Doing that synchronously on every
        # single completion - which can arrive in bursts when switching
        # categories triggers many lookups at once - is what made the UI
        # stall, so batch writes onto a debounce timer instead.
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.timeout.connect(self._flush_save)

    def _save(self) -> None:
        self._dirty = True
        self._save_timer.start(2000)

    def _flush_save(self) -> None:
        if self._dirty:
            self._dirty = False
            self._cache = self._capped(self._cache, self.MAX_POSTER)
            self.files.save(self.CACHE_KEY, self._cache)
        if self._byid_dirty:
            self._byid_dirty = False
            self._byid_cache = self._capped(self._byid_cache, self.MAX_BYID)
            self.files.save(self.BYID_CACHE_KEY, self._byid_cache)

    def _save_byid(self) -> None:
        self._byid_dirty = True
        self._save_timer.start(2000)

    def flush(self) -> None:
        """Force any pending cache write out immediately (e.g. on quit)."""
        self._save_timer.stop()
        self._flush_save()
        self.files.flush()

    # -- what is on screen first ----------------------------------------------

    def _next_priority(self) -> int:
        """A priority above every ask before it: the newest first."""
        self._seq = (self._seq + 1) & 0x3FFFFFFF
        return self._seq

    def _ask(self, fetch: Callable, done: Callable, fail: Callable) -> None:
        """*fetch* on the pool ahead of what waits there: what the person
        asked for last is what they look at."""
        _start(self.pool, Worker(fetch), done, fail, self._next_priority())

    def _answered(self, key: str) -> None:
        self._pending.discard(key)
        self._held.discard(key)

    def _bump(self, key: str) -> None:
        """*key*'s lookup, still waiting for the pool, asked for again (its
        row painted): it goes next."""
        with self._queue_lock:
            w = self._queued.get(key)
            if w is None or not self.pool.tryTake(w):
                return
            self._queued.move_to_end(key)
        self.pool.start(w, self._next_priority())

    def _trim_queue(self) -> None:
        """The oldest lookups a list asked for in passing let go once more
        than MAX_QUEUED wait. Whoever waited is told of no answer, nothing
        kept: a row still on screen asks again as it is drawn."""
        gone: list[tuple[str, Worker]] = []
        with self._queue_lock:
            over = len(self._queued) - self.MAX_QUEUED
            if over > 0:
                for key in [k for k in self._queued if k not in self._held][:over]:
                    if self.pool.tryTake(self._queued[key]):
                        gone.append((key, self._queued.pop(key)))
        for key, w in gone:
            _ACTIVE_WORKERS.discard(w)
            self._answered(key)
            for cb in self._waiting.pop(key, []):
                try:
                    cb({})
                except RuntimeError:
                    pass

    @staticmethod
    def _byid_key(tmdb_id: int, kind: str) -> str:
        return f"{kind}:{int(tmdb_id)}"

    def resolve_by_id(self, tmdb_id: int, kind: str,
                      callback: Callable[[dict], None]) -> dict | None:
        """Resolve a bare TMDB id to {name, poster_url} for the Trakt
        watched list. Returns the cached value immediately (or None) and,
        if unresolved, kicks off a background details fetch that invokes
        *callback* once done. kind is 'vod' (movie) or 'series' (tv)."""
        try:
            tid = int(tmdb_id)
        except (TypeError, ValueError):
            return None
        key = self._byid_key(tid, kind)
        cached = self._byid_cache.get(key)
        if cached is not None:
            return cached or None
        self._byid_waiting.setdefault(key, []).append(callback)
        if key in self._byid_pending:
            return None
        self._byid_pending.add(key)

        def fetch(tid=tid, k=kind):
            return self.client.fetch_details_by_id(tid, k)

        def done(details, key=key):
            meta = {}
            if details:
                meta = {"name": details.get("title") or "",
                        "poster_url": details.get("poster_url")}
            self._byid_cache[key] = meta
            self._save_byid()
            self._byid_pending.discard(key)
            for cb in self._byid_waiting.pop(key, []):
                try:
                    cb(meta)
                except RuntimeError:
                    pass

        def fail(_msg, key=key):
            # Leave uncached so a later visit retries; just drop the
            # pending flag and notify so the row stops waiting.
            self._byid_pending.discard(key)
            for cb in self._byid_waiting.pop(key, []):
                try:
                    cb({})
                except RuntimeError:
                    pass

        self._ask(fetch, done, fail)
        return None

    @staticmethod
    def _key(title: str, kind: str) -> str:
        return f"{kind}:{title.strip().lower()}"

    def trailer_for(self, title: str, kind: str,
                    callback: Callable[[str | None], None]) -> bool:
        """*title*'s trailer (its YouTube id, or None) handed to *callback*:
        at once when TMDB's details named it, else asked of TMDB once, by
        its id, on the pool - and kept. False, and nothing asked, for a
        title TMDB has no answer for, one that plays privately, or while
        offline mode is on."""
        if not title or privacy.title_private(title) or offline.on():
            return False
        key = self._key(title, kind)
        details = self._cache.get(key)
        if not isinstance(details, dict):
            return False
        tid = details.get("tmdb_id")
        if not isinstance(tid, int) or isinstance(tid, bool):
            return False
        tmdb_id: int = tid
        if "trailer" in details:
            got = details.get("trailer")
            callback(got if isinstance(got, str) and trailer_url(got) else None)
            return True

        def fetch(t: int = tmdb_id, k: str = kind) -> object:
            # Asked again just before the request: it began to play
            # privately meanwhile, nothing is sent.
            if privacy.title_private(title) or offline.on():
                return _PRIVATE_TRAILER
            return self.client.trailer(t, k)

        def done(got: Any) -> None:
            if got is _PRIVATE_TRAILER:
                callback(None)
                return
            kept = self._cache.get(key)
            if isinstance(kept, dict):
                kept["trailer"] = got if isinstance(got, str) else None
                self._save()
            callback(got if isinstance(got, str) else None)

        def fail(_msg: Any) -> None:
            callback(None)

        self._ask(fetch, done, fail)
        return True

    @staticmethod
    def clean_title(raw: str) -> tuple[str, int | None]:
        """Strip the noise providers wrap around real movie titles so
        the initial TMDB search stands a chance of matching. Handles
        leading language tags (EN|, SV -), quality/codec/audio tags
        (1080p, x265, WEB-DL, MULTI), and the bracketed suffixes
        Xtream operators add for indexing purposes ([IMDB], [MULTI],
        [SUB], plus empty [] or (something) that follow). Returns
        the cleaned title and the year if one appears in the raw
        string, so callers can pre-fill both a search box and a year
        filter. Shared between the auto-matcher (so covers show up
        for provider titles that TMDB would otherwise reject) and
        the manual-match dialog (so the search box lands on a sane
        starting query)."""
        # Leading 'EN|', 'SV - ', 'FR:' language tag
        t = re.sub(r"^\s*[A-Za-z]{2,3}\s*[|\-:]\s*", "", raw or "")
        # The film's year next, so a bracketed one isn't collateral damage
        # of the bracket-suffix strip a couple of lines down - and taken
        # out, "2010-2015" whole: any other year left is the title's own
        # ("Blade Runner 2049 (2017)", "1917 (2019)", "2001 A Space
        # Odyssey"), but one the brackets below take.
        year: int | None = None
        year_m = film_year(t)
        if year_m:
            year = int(year_m.group(1))
            first = len(t) - len(t.lstrip(" ._-"))
            t = re.sub(rf"\b{year}\b(?:\s{{0,3}}[-–]\s{{0,3}}(?:19|20)\d{{2}}\b)?",
                       lambda m: m.group() if m.start() == first != year_m.start() else " ", t)
        # Remove EVERY bracketed segment anywhere in the title, not just
        # a single trailing one: '[AR-ENG]', '[MULTI]', '(1080p)',
        # '{x}'. Provider libraries often stack several, sometimes with
        # a dangling unclosed bracket ('... [AR-ENG] [').
        t = without_brackets(t)
        # Drop any leftover stray/unclosed bracket characters so a title
        # ending '... [' doesn't defeat the TMDB search.
        t = re.sub(r"[\[\](){}]", " ", t)
        # Codec / audio / language noise tail
        t = re.sub(
            r"\b(1080p|720p|2160p|4K|UHD|HDR|WEB[-.]?DL|WEB[-.]?RIP|"
            r"BR[-.]?RIP|BluRay|BDR[iI][pP]|x265|x264|HEVC|H\.?264|"
            r"H\.?265|AAC|DTS|AC3|MULTI|VOSTFR|VOST|VF|SUB|DUAL|"
            r"REMUX|EXTENDED|UNRATED|DIRECTORS?[ .]CUT)\b.*$", "",
            t, flags=re.IGNORECASE)
        # Trim leftover punctuation / whitespace
        t = t.strip(" -_.|:;/[](){}\t\n")
        t = re.sub(r"\s+", " ", t)
        return t, year

    @classmethod
    def _years_misread(cls, title: str) -> bool:
        """Whether *title* was looked up by the first number like a year in
        it, and without any other, though they are the title's own."""
        years = _YEARS.findall(title)
        if not years:
            return False
        cleaned, year = cls.clean_title(title)
        return year != int(years[0]) or _YEARS.search(cleaned) is not None

    def _ensure_fetch(self, title: str, kind: str, key: str) -> None:
        if key in self._pending:
            self._bump(key)
            return
        self._pending.add(key)
        # Provider titles carry marketing noise (language prefix,
        # quality tags, '[IMDB]' / '[MULTI]' bracket suffixes, year
        # in parens) that TMDB's search endpoint scores against the
        # real title and rejects. Clean before searching so the
        # auto-match hits the same titles the manual dialog already
        # succeeds on.
        cleaned, year = self.clean_title(title)
        search_query = cleaned or title

        def fetch(t=search_query, k=kind, y=year, raw=title):
            with self._queue_lock:
                self._queued.pop(key, None)     # begun: neither moved up nor let go
            # Asked again on the worker, just before the request - and
            # before each one after it: a title that began to play
            # privately while this one waited in the pool, or while its
            # first answer came, is not sent (privacy.title_private).
            def go_on() -> bool:
                return not (privacy.title_private(raw) or offline.on())
            if not go_on():
                return _PRIVATE
            return self.client.fetch_details(t, k, y, go_on=go_on)

        def done(details, key=key, raw=title, q=search_query):
            if details is _PRIVATE:
                # Not asked, and nothing kept: the title is looked up as
                # ever once it no longer plays privately.
                self._answered(key)
                for cb in self._waiting.pop(key, []):
                    try:
                        cb({})
                    except RuntimeError:
                        pass
                return
            # Never overwrite a manual pick with an auto-search result. This
            # can happen if the cache entry gets evicted and re-fetched.
            existing = self._cache.get(key) or {}
            if existing.get("manual"):
                self._answered(key)
                self._on_resolved(key, raw)
                return
            if details:
                _tmdb_trace("MATCH ", q, raw,
                            f" poster={bool(details.get('poster_url'))}")
            else:
                _tmdb_trace("NOMATCH", q, raw)
            self._cache[key] = details or {}
            self._failed.discard(key)
            self._save()
            self._answered(key)
            self._on_resolved(key, raw)

        def fail(msg, key=key, raw=title, q=search_query):
            # A TMDB request that timed out / hit a 5xx counts as
            # resolved-with-no-match: the delegate can safely fall
            # back to the provider cover from now on and stop
            # painting the placeholder letter. Notify waiting
            # callbacks the same way done() does so the row actually
            # gets a repaint instead of freezing on the placeholder.
            _tmdb_trace("ERROR ", q, raw, f" {str(msg)[:80]}")
            self._failed.add(key)
            self._answered(key)
            self._on_resolved(key)

        w = Worker(fetch)
        with self._queue_lock:
            self._queued[key] = w
        _start(self.pool, w, done, fail, self._next_priority())
        self._trim_queue()

    def set_manual_match(self, title: str, kind: str, tmdb_id: int,
                         callback: Callable[[dict], None],
                         preview: dict | None = None) -> None:
        """User picked a specific TMDB entry for this title. Cache the
        pick immediately with whatever fields the caller already had
        from search (poster_url, title, year, overview) so the list
        poster + detail panel update on the next paint even if the
        follow-up fetch_details_by_id call fails; then fire that fetch
        in the background to merge in the richer fields (rating,
        cast, imdb id) and re-notify. The manual=True flag survives
        future auto-searches either way."""
        key = self._key(title, kind)

        seed = {"manual": True, "tmdb_id": tmdb_id}
        if preview:
            for k in ("poster_url", "title", "year",
                      "overview", "release_date"):
                v = preview.get(k)
                if v is not None:
                    seed[k] = v
        self._cache[key] = seed
        self._save()
        # Notify the delegate / detail panel right away so the cover
        # can appear before the details-endpoint round-trip returns.
        for cb in self._waiting.pop(key, []):
            try:
                cb(seed)
            except RuntimeError:
                pass
        try:
            callback(seed)
        except RuntimeError:
            pass

        def fetch(tid=tmdb_id, k=kind):
            return self.client.fetch_details_by_id(tid, k)

        def done(details, key=key):
            # Merge the richer TMDB fields on top of the seed. Keep
            # any seed field the details endpoint didn't return
            # (poster_url in particular - the search result's poster
            # is authoritative for the user's pick).
            d = dict(self._cache.get(key) or {})
            if not d.get("manual") or d.get("tmdb_id") != tmdb_id:
                return              # another picked, or the pick taken back, meanwhile
            for k, v in (details or {}).items():
                if v is None and d.get(k) is not None:
                    continue
                d[k] = v
            d["manual"] = True
            d["tmdb_id"] = tmdb_id
            self._cache[key] = d
            self._save()
            try:
                callback(d)
            except RuntimeError:
                pass

        def fail(_msg, key=key):
            # Seed is already in the cache; keep the poster visible
            # and don't retry. The delegate + detail panel already
            # got their notification above.
            pass

        self._ask(fetch, done, fail)

    def fill_backdrop(self, title: str, kind: str,
                      callback: Callable[[dict], None]) -> bool:
        """A title matched before backdrops were kept (its entry has no
        "backdrop_url"): its details asked for again by its TMDB id, once a
        session, on the pool - only the backdrop (None: there is none) put
        beside what the entry had, and *callback* given the entry. False
        when there is nothing to ask for."""
        key = self._key(title, kind)
        entry = self._cache.get(key)
        tid = entry.get("tmdb_id") if isinstance(entry, dict) else None
        if (not isinstance(entry, dict) or not isinstance(tid, int)
                or "backdrop_url" in entry or key in self._backdrop_asked
                or privacy.title_private(title) or offline.on()):
            return False
        self._backdrop_asked.add(key)
        # Bound after the test: a default is typed where it is written.
        ident: int = tid

        def fetch(t: int = ident, k: str = kind) -> dict | None:
            return self.client.fetch_details_by_id(t, k)

        def done(details: Any, key: str = key, t: int = ident) -> None:
            d = self._cache.get(key)
            if not isinstance(d, dict) or d.get("tmdb_id") != t:
                return              # matched anew meanwhile
            d = dict(d)
            d["backdrop_url"] = (details or {}).get("backdrop_url")
            self._cache[key] = d
            self._save()
            if privacy.title_private(title):
                privacy.hold_pictures(d["backdrop_url"])
            try:
                callback(d)
            except RuntimeError:
                pass

        self._ask(fetch, done, lambda _msg: None)
        return True

    def clear_manual_match(self, title: str, kind: str) -> None:
        """Drop a previously-set manual pick so the next lookup goes back
        through the automatic search. Removes the whole cache entry rather
        than just the flag so a fresh auto-search runs."""
        key = self._key(title, kind)
        if key in self._cache:
            del self._cache[key]
            self._save()

    def _on_resolved(self, key: str, title: str = "") -> None:
        if title and privacy.title_private(title):
            # An answer asked for before the title began to play privately:
            # what it names is shown from a copy kept here alone.
            privacy.hold_pictures(*picture_urls(self._cache.get(key)))
        for cb in self._waiting.pop(key, []):
            try:
                cb(self._cache.get(key) or {})
            except RuntimeError:
                pass

    def get(self, title: str, kind: str,
            callback: Callable[[str | None], None]) -> str | None:
        """Poster URL only - used by the list/grid delegate."""
        details = self.get_full(title, kind, lambda d: callback(d.get("poster_url")),
                                passing=True)
        return details.get("poster_url") if details else None

    def tmdb_id_for(self, title: str, kind: str) -> int | None:
        """Synchronous TMDB-id lookup used by watched-history badges: only
        returns a value when we already have this title resolved (no
        network side effect), otherwise None. The list delegate calls
        this every paint, so a fetch here would swamp the pool."""
        if not title:
            return None
        cached = self._cache.get(self._key(title, kind))
        if not cached:
            return None
        tid = cached.get("tmdb_id")
        return int(tid) if isinstance(tid, int) else None

    def is_resolved(self, title: str, kind: str) -> bool:
        """True if the TMDB fetch for this title has completed (with or
        without a match); False while the request is still in flight or
        hasn't been kicked yet. Used by the list delegate to decide
        whether to show a provider fallback cover while TMDB fetches,
        or wait for TMDB to answer - the fallback loads a wrong URL
        that immediately gets replaced when TMDB resolves, and that
        flicker reads as a 'double load' during the first pass."""
        if not title:
            return True
        key = self._key(title, kind)
        return (key in self._cache or key in self._failed
                or privacy.title_private(title) or offline.on())

    def get_full(self, title: str, kind: str,
                 callback: Callable[[dict], None], passing: bool = False) -> dict | None:
        """Full metadata dict (poster_url/rating/imdb_id/cast), or None
        while the lookup is still pending. *passing*: a list's row, whose
        lookup may be let go once it is scrolled past (_trim_queue)."""
        if not title:
            return None
        key = self._key(title, kind)
        if key in self._cache:
            details = self._cache[key]
            if privacy.title_private(title):
                # Shown from what is kept here, its pictures from the
                # disk's copy alone: none fetched while it plays privately.
                privacy.hold_pictures(*picture_urls(details))
            return details
        if key in self._failed:
            return {}
        if privacy.title_private(title) or offline.on():
            # What plays privately: TMDB is not asked about it (what it
            # answered before is above). No match, for now. Nor anything
            # while offline mode is on (core/offline.py).
            return {}
        self._waiting.setdefault(key, []).append(callback)
        if not passing:
            self._held.add(key)
        self._ensure_fetch(title, kind, key)
        return None

    def get_person_credits(
            self, person_id, callback: Callable[[list[str]], None]
    ) -> list[str] | None:
        """Titles a person has appeared in (movies + TV), cached by id.
        None while they are asked for - only then is *callback* called."""
        if not person_id:
            return []
        key = str(person_id)
        if key in self._person_cache:
            return self._person_cache[key]
        if offline.on():
            return []
        self._person_waiting.setdefault(key, []).append(callback)
        if key in self._person_pending:
            return None
        self._person_pending.add(key)

        def fetch(pid=person_id):
            return self.client.person_credits(pid)

        def done(titles, key=key):
            self._person_cache[key] = titles or []
            self._person_cache = self._capped(
                self._person_cache, self.MAX_PERSON)
            self.files.save(self.PERSON_CACHE_KEY, self._person_cache)
            self._person_pending.discard(key)
            for cb in self._person_waiting.pop(key, []):
                try:
                    cb(self._person_cache[key])
                except RuntimeError:
                    pass

        def fail(_msg, key=key):
            # Not cached: a transient error must not read as "no credits"
            # for good. The waiting panel still gets its (empty) answer.
            self._person_pending.discard(key)
            for cb in self._person_waiting.pop(key, []):
                try:
                    cb([])
                except RuntimeError:
                    pass

        self._ask(fetch, done, fail)
        return None

    def resolve_person_id(
            self, name: str, callback: Callable[[int | None], None]
    ) -> int | str | None:
        """Resolve a person's name to a TMDB id (cached), for cast names
        that came from the provider's plain-text list rather than TMDB. 0
        for one TMDB is known not to have; None while it is asked - only
        then is *callback* called."""
        if not name:
            return 0
        key = f"name:{name.strip().lower()}"
        if key in self._person_id_cache:
            return self._person_id_cache[key] or 0
        self._person_id_waiting.setdefault(key, []).append(callback)
        if key in self._person_id_pending:
            return None
        self._person_id_pending.add(key)

        def fetch(n=name):
            return self.client.search_person(n)

        def done(pid, key=key):
            self._person_id_cache[key] = pid
            self._person_id_cache = self._capped(
                self._person_id_cache, self.MAX_PERSON_ID)
            self.files.save(self.PERSON_ID_CACHE_KEY, self._person_id_cache)
            self._person_id_pending.discard(key)
            for cb in self._person_id_waiting.pop(key, []):
                try:
                    cb(pid)
                except RuntimeError:
                    pass

        def fail(_msg, key=key):
            self._person_id_pending.discard(key)
            for cb in self._person_id_waiting.pop(key, []):
                try:
                    cb(None)
                except RuntimeError:
                    pass

        self._ask(fetch, done, fail)
        return None

    def find_people(self, query: str, callback: Callable[[list[dict] | None], None]) -> bool:
        """The Search page's People: TMDB asked for *query* on the pool, its
        people (``people_of``) handed to *callback* on the window's thread -
        None when it could not be asked. Nothing is kept: neither the words
        nor the answer, on disk or here. False, and nothing asked, while
        offline mode is on or with no words."""
        query = " ".join(str(query or "").split())[:PEOPLE_QUERY_MAX]
        if not query or offline.on():
            return False

        def fetch(q=query):
            return self.client.search_people(q)

        def done(people):
            try:
                callback(list(people or []))
            except RuntimeError:
                pass

        def fail(_msg):
            try:
                callback(None)
            except RuntimeError:
                pass

        self._ask(fetch, done, fail)
        return True
