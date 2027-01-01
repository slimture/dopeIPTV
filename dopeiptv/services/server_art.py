"""Artwork for a paired device's library. Only an authorised film, show or song
can lead here. Never use a client's search words, file name or URL. The
desktop cache is read only, and only a re-encoded picture leaves the server.
"""
from __future__ import annotations

import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ..core import nfo, offline, privacy, safe_json
from ..core.log import log

if TYPE_CHECKING:
    from ..providers import tvmaze

LOCAL_POSTERS = "local_tmdb_posters_v3"
POSTER_MAX = 4 * 1024 * 1024
MATCHES = 1000
PICTURES = 100
#: A picture whose host did not answer is said to be on its way this many
#: times in PASSING_S, then not to be had.
PASSING_TRIES = 3
PASSING_S = 300.0


class NotNow(Exception):
    """A picture there is, not had for a reason that may pass: its host did
    not answer, or as many others were being fetched as may be."""


def _missed(known: Any) -> bool:
    """Whether the cache says that none was found, within a month."""
    return type(known) is int and 0 <= int(time.time() // 86400) - known < 30


def _poster(url: Any, wide: bool = False) -> str:
    from ..providers.metadata import TmdbClient
    base = TmdbClient.BACKDROP_IMG_BASE if wide else TmdbClient.IMG_BASE
    if isinstance(url, str) and url.startswith(base) and re.fullmatch(
            r"/[a-zA-Z0-9_-]{1,160}\.(?:jpg|jpeg|png|webp)", url[len(base):]):
        return url
    return ""


@dataclass(frozen=True)
class Source:
    key: str = field(default="", repr=False)
    cache: dict = field(default_factory=dict, repr=False)
    #: TVmaze may be asked about a series (providers/tvmaze.py), and the
    #: titles it had no poster of this run.
    tvmaze: bool = False
    nothing: set = field(default_factory=set, repr=False, compare=False)

    def offers(self, kind: str, name: str, year: str = "", has_nfo: bool = False) -> bool:
        known = self.cache.get(f"{kind}:{name}|{year}")
        if kind == "tv" and self.tvmaze and f"{kind}:{name}|{year}" not in self.nothing:
            return True
        return bool(_poster(known) or (has_nfo and (self.key or self.cache))
                    or (self.key and not _missed(known)))


@dataclass(frozen=True)
class Match:
    url: str = ""
    plot: str = ""
    tmdb: int | None = None


@dataclass(frozen=True)
class About:
    """What TMDB says of a title, as its page shows it; *wide* the address
    of its wide picture."""
    plot: str = ""
    genre: str = ""
    director: str = ""
    cast: str = ""
    rating: float | None = None
    minutes: int | None = None
    wide: str = ""
    #: TVmaze's page of the title, where some of it is TVmaze's: the credit
    #: its licence asks for.
    credit: str = ""


def _rows(value: Any) -> list[dict]:
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []


def about_of(data: dict) -> About:
    """TMDB's record of a title with its credits, read as from outside."""
    from ..providers.metadata import TmdbClient
    people = data.get("credits")
    people = people if isinstance(people, dict) else {}
    lasts = data.get("runtime") or data.get("episode_run_time")
    if isinstance(lasts, list):
        lasts = lasts[0] if lasts else None
    return About(
        nfo.clean_plot(data.get("overview")),
        nfo.names_line((g.get("name") for g in _rows(data.get("genres"))), nfo.GENRES_MAX),
        nfo.names_line((c.get("name") for c in _rows(people.get("crew"))
                        if c.get("job") == "Director"), nfo.DIRECTORS_MAX),
        nfo.names_line((c.get("name") for c in _rows(people.get("cast"))), nfo.CAST_MAX),
        nfo.rating_of(data.get("vote_average")), nfo.minutes_of(lasts),
        _poster(f"{TmdbClient.BACKDROP_IMG_BASE}{data.get('backdrop_path')}", wide=True))


def _id_of(hit: dict, kind: str) -> int | None:
    """A match's own id; none where /find gave a title of the other kind."""
    says = hit.get("media_type")
    if says in ("movie", "tv") and says != ("movie" if kind == "vod" else "tv"):
        return None
    return nfo.tmdb_id(hit.get("id"))


def _search_key(kind: str, name: str, year: str, info: nfo.Nfo | None) -> tuple[str, str, str]:
    """(what a lookup is known by, the title, the year): the NFO's id wins
    over its title, its title over the file's; "" for what is not asked."""
    title = (info.title or info.original_title if info else "") or name
    if info and info.year:
        year = str(info.year)
    if info and info.tmdb:
        return f"tmdb={kind}:{info.tmdb}", title, year
    if info and info.imdb:
        return f"imdb={kind}:{info.imdb}", title, year
    if re.search(r"[^\W\d_]", title) and not re.search(r"[/\\]|://", title):
        return f"{kind}:{title}|{year}", title, year
    return "", title, year


def _may_ask(path: str, *titles: str) -> bool:
    return not offline.on() and not privacy.private_key(path) \
        and not any(privacy.title_private(t) for t in titles)


def _jpeg(url: str, side: int, online: bool) -> bytes | None:
    from ..core import cache_file, workers
    from ..core._lazy_requests import requests
    from ..core.recording import _inside
    from ..providers.epg import read_capped
    from .server_lineup import to_picture

    folder = workers.default_image_cache_dir()
    path = str(workers.image_cache_path(folder, url))
    if _inside(str(folder), path):
        data = cache_file.read(path, POSTER_MAX)
        image = to_picture(data, side, "JPEG") if data else None
        if image:
            return image
    if not online or offline.on() or privacy.picture_held(url) or privacy.private():
        return None
    try:
        with requests.get(url, stream=True, timeout=3, allow_redirects=False) as response:
            if response.status_code != 200:
                if response.status_code in (408, 429) or response.status_code >= 500:
                    raise NotNow
                return None
            data = read_capped(response, limit=POSTER_MAX)
    except OSError as e:                # requests' own are
        raise NotNow from e
    return to_picture(data, side, "JPEG")


class Artwork:
    """Bounded, per-server caches. A list never waits for a lookup. Concurrent
    requests for the same match share the work on API threads, separately
    from the scan, the settings lock and the player."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._local: dict = {}
        self._read_after = 0.0
        self._matches: OrderedDict[str, tuple[float, Match]] = OrderedDict()
        self._abouts: OrderedDict[str, tuple[float, About]] = OrderedDict()
        self._shows: OrderedDict[str, tuple[float, tvmaze.Show]] = OrderedDict()
        self._no_poster: set[str] = set()
        self._pictures: OrderedDict[str, bytes] = OrderedDict()
        self._busy: dict[str, threading.Event] = {}
        self._passing: dict[str, tuple[int, float]] = {}

    def album(self, api: Any, path: str, tags: dict, side: int) -> bytes | None:
        from ..providers import album_art

        def enabled() -> bool:
            with api.store.lock:
                return api.store.settings.value("music_art_online", "true") == "true"

        if not enabled():
            return None
        url = album_art.lookup(path, tags)
        if not url or not enabled() or not album_art.allowed(path):
            return None
        with self._lock:
            if url in self._pictures:
                self._pictures.move_to_end(url)
                return self._pictures[url]
        try:
            image = _jpeg(url, side, True)
        except Exception as e:
            log.debug("server: album picture unavailable (%s)", type(e).__name__)
            return None
        if image and enabled() and album_art.allowed(path):
            with self._lock:
                self._pictures[url] = image
                if len(self._pictures) > PICTURES:
                    self._pictures.popitem(last=False)
            return image
        return None

    def source(self, api: Any) -> Source:
        from .coverart import OFF, tmdb_choice
        store = getattr(api, "store", None)
        if store is None:
            return Source()
        try:
            now = time.monotonic()
            with store.lock:
                source, key = tmdb_choice(store.settings)
                if source == OFF:
                    return Source()
                asks = str(store.settings.value("tvmaze_series", "true")) == "true"
                raw = (store.settings.value(LOCAL_POSTERS, "") if now >= self._read_after
                       else None)
            if raw is not None:
                cache: Any = {}
                if isinstance(raw, str) and 0 < len(raw) <= 8 * 1024 * 1024:
                    try:
                        cache = safe_json.loads(raw)
                    except ValueError:
                        pass
                self._local = cache if isinstance(cache, dict) else {}
                self._read_after = now + 10
            return Source(key, self._local, asks, self._no_poster)
        except Exception as e:  # noqa: BLE001 - settings unavailable
            log.debug("server: artwork settings unavailable (%s)", type(e).__name__)
            return Source()

    def _begin(self, key: str) -> bool:
        """A place for the work named *key*, one at a time and six in all;
        False when none came free in time. ``_end`` gives it back."""
        deadline = time.monotonic() + 4
        while True:
            with self._lock:
                pending = self._busy.get(key)
                if pending is None and len(self._busy) < 6:
                    self._busy[key] = threading.Event()
                    return True
                if pending is None:
                    pending = next(iter(self._busy.values()))
            if not pending.wait(max(0, deadline - time.monotonic())):
                return False

    def _end(self, key: str) -> None:
        with self._lock:
            self._busy.pop(key).set()

    def show(self, src: Source, name: str, year: str, info: nfo.Nfo | None, path: str,
             ask: bool = True) -> tvmaze.Show | None:
        """What TVmaze says of a series; None for what was not asked (or not
        known already, without *ask*). Kept as ``about`` is."""
        key, title, year = _search_key("tv", name, year, info)
        if not key or not src.tvmaze or not _may_ask(path, name, title):
            return None

        def known() -> tvmaze.Show | None:
            with self._lock:
                until, got = self._shows.get(key, (0.0, None))
            return got if until > time.monotonic() else None
        got = known()
        if got is not None or not ask:
            return got
        work = "show " + key
        if not self._begin(work):
            return None
        try:
            got = known()
            if got is not None:
                return got
            from ..providers import tvmaze
            keep = 3600
            try:
                got = tvmaze.find(title, int(year) if year.isdigit() else None,
                                  info.imdb if info else "", info.tvdb if info else None,
                                  go_on=lambda: _may_ask(path, name, title))
                if not got.poster:
                    if len(self._no_poster) > MATCHES:
                        self._no_poster.clear()
                    self._no_poster.add(f"tv:{name}|")
            except Exception as e:  # noqa: BLE001 - never include the title
                log.debug("server: TVmaze unavailable (%s)", type(e).__name__)
                got, keep = tvmaze.Show(), 60
            if not _may_ask(path, name, title):
                return None
            with self._lock:
                self._shows[key] = (time.monotonic() + keep, got)
                self._shows.move_to_end(key)
                if len(self._shows) > MATCHES:
                    self._shows.popitem(last=False)
            return got
        finally:
            self._end(work)

    def about(self, src: Source, kind: str, name: str, year: str, info: nfo.Nfo | None,
              path: str, ask: bool = True, episodes: bool = False) -> About:
        """What TMDB says of a title, and for a series TVmaze for what TMDB
        leaves out: the plot, or both the genre and the cast - or the words
        of its *episodes*, which TMDB is not asked for."""
        got = self._tmdb_about(src, kind, name, year, info, path, ask)
        if kind != "tv":
            return got
        lacks = episodes or not got.plot or not (got.genre or got.cast)
        show = self.show(src, name, year, info, path, ask and lacks)
        if show is None or not show.ident:
            return got
        return About(got.plot or show.plot, got.genre or show.genre, got.director,
                     got.cast or show.cast, got.rating or show.rating,
                     got.minutes or show.minutes, got.wide or show.wide, show.link)

    def _tmdb_about(self, src: Source, kind: str, name: str, year: str, info: nfo.Nfo | None,
              path: str, ask: bool = True) -> About:
        """What TMDB says of a title beside its poster, by the id its NFO or
        the lookup of its poster gave; what is known already without *ask*.
        An hour kept, a minute where TMDB did not answer."""
        key, title, year = _search_key(kind, name, year, info)
        if not key or not src.key or (info and info.kind == nfo.EPISODE) \
                or _missed(src.cache.get(key)) or not _may_ask(path, name, title):
            return About()

        def known() -> About | None:
            with self._lock:
                until, got = self._abouts.get(key, (0.0, About()))
            return got if until > time.monotonic() else None
        got = known()
        if got is not None or not ask:
            return got or About()
        plot = ""
        tid = info.tmdb if info else None
        if not tid:
            plot, _ = self.resolve(src, kind, name, year, info, path)
            with self._lock:
                tid = self._matches.get(key, (0.0, Match()))[1].tmdb
        if not tid:
            return About(plot)
        work = "about " + key
        if not self._begin(work):
            return About(plot)
        try:
            got = known()
            if got is not None:
                return got
            if not _may_ask(path, name, title):
                return About()
            keep = 3600
            try:
                from ..providers.metadata import TmdbClient
                got = about_of(TmdbClient(src.key, poster_timeout=2).title_record(tid, kind))
            except Exception as e:  # noqa: BLE001 - never include the query or the key
                log.debug("server: a title's details unavailable (%s)", type(e).__name__)
                got, keep = About(plot), 60
            if not _may_ask(path, name, title):
                return About()
            with self._lock:
                self._abouts[key] = (time.monotonic() + keep, got)
                self._abouts.move_to_end(key)
                if len(self._abouts) > MATCHES:
                    self._abouts.popitem(last=False)
            return got
        finally:
            self._end(work)

    def wide(self, url: str, path: str, title: str, side: int) -> bytes | None:
        """The wide picture at TMDB's *url* (``about``). NotNow as ``resolve``."""
        from ..providers import tvmaze
        if not _poster(url, wide=True) and not tvmaze.picture_ok(url):
            return None
        work = "wide " + url
        if not self._begin(work):
            raise NotNow
        try:
            return self._picture(url, side, _may_ask(path, title))
        except NotNow:
            raise
        except Exception as e:  # noqa: BLE001
            log.debug("server: a wide picture unavailable (%s)", type(e).__name__)
            return None
        finally:
            self._end(work)

    def _picture(self, url: str, side: int, online: bool) -> bytes | None:
        """The picture at *url*, kept; None for none, or for one whose host
        has not answered ``PASSING_TRIES`` times - before that NotNow."""
        with self._lock:
            if url in self._pictures:
                self._pictures.move_to_end(url)
                return self._pictures[url]
        # Its address is known: no key is needed for the picture itself.
        try:
            image = _jpeg(url, side, online)
        except NotNow:
            with self._lock:
                now = time.monotonic()
                times, since = self._passing.get(url, (0, now))
                if now - since >= PASSING_S:
                    times, since = 0, now
                if len(self._passing) > MATCHES:
                    self._passing.clear()
                self._passing[url] = (times + 1, since)
            if times + 1 < PASSING_TRIES:
                raise
            return None
        if image:
            with self._lock:
                self._passing.pop(url, None)
                self._pictures[url] = image
                if len(self._pictures) > PICTURES:
                    self._pictures.popitem(last=False)
        return image

    def poster(self, src: Source, name: str, info: nfo.Nfo | None, path: str,
               side: int) -> bytes | None:
        """A series' poster at TVmaze, where TMDB gave none."""
        show = self.show(src, name, "", info, path)
        if show is None or not show.poster:
            return None
        return self.wide(show.poster, path, name, side)

    def resolve(self, src: Source, kind: str, name: str, year: str, info: nfo.Nfo | None,
                path: str, side: int = 0) -> tuple[str, bytes | None]:
        """Get the plot, or the picture at *side*. The NFO's id wins over a
        guessed title. A show is never looked up as a film, nor an episode
        by its own name. NotNow for a picture that may be had in a moment."""
        if not (src.key or src.cache) or (info and info.kind == nfo.EPISODE):
            return "", None
        key, title, year = _search_key(kind, name, year, info)
        if not key:
            return "", None
        if not self._begin(key):
            if side:
                raise NotNow
            return "", None
        try:
            def open_() -> bool:
                return _may_ask(path, name, title)

            def allowed() -> bool:
                return bool(src.key) and open_()

            known = src.cache.get(key)
            url = _poster(known)
            with self._lock:
                until, hit = self._matches.get(key, (0.0, Match()))
            if until <= time.monotonic():
                hit = Match()
                if not _missed(known) and not (side and url) and allowed():
                    from ..providers.metadata import TmdbClient
                    client = TmdbClient(src.key, poster_timeout=2)
                    if info and info.tmdb:
                        result = client.match_by_id(info.tmdb, kind)
                    elif info and info.imdb:
                        result = client.match_by_imdb(info.imdb, kind)
                    else:
                        result = client.match_by_search(title, kind, int(year) if year else None,
                                                        strict=bool(year))
                    if not allowed():
                        return "", None
                    hit = Match(_poster(client._poster_url(result.get("poster_path"))),
                                nfo.clean_plot(result.get("overview")),
                                _id_of(result, kind))
                    with self._lock:
                        self._matches[key] = (time.monotonic() + (3600 if hit.url else 300), hit)
                        self._matches.move_to_end(key)
                        if len(self._matches) > MATCHES:
                            self._matches.popitem(last=False)
            url = url or hit.url
            if not side or not url:
                return hit.plot, None
            return hit.plot, self._picture(url, side, open_())
        except NotNow:
            raise
        except Exception as e:  # noqa: BLE001 - never include the query or the key
            log.debug("server: library artwork unavailable (%s)", type(e).__name__)
            return "", None
        finally:
            self._end(key)
