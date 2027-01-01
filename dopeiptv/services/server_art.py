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
from typing import Any

from ..core import nfo, offline, privacy, safe_json
from ..core.log import log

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


def _poster(url: Any) -> str:
    from ..providers.metadata import TmdbClient
    if isinstance(url, str) and url.startswith(TmdbClient.IMG_BASE) and re.fullmatch(
            r"/[a-zA-Z0-9_-]{1,160}\.(?:jpg|jpeg|png|webp)", url[len(TmdbClient.IMG_BASE):]):
        return url
    return ""


@dataclass(frozen=True)
class Source:
    key: str = field(default="", repr=False)
    cache: dict = field(default_factory=dict, repr=False)

    def offers(self, kind: str, name: str, year: str = "", has_nfo: bool = False) -> bool:
        known = self.cache.get(f"{kind}:{name}|{year}")
        return bool(_poster(known) or (has_nfo and (self.key or self.cache))
                    or (self.key and not _missed(known)))


@dataclass(frozen=True)
class Match:
    url: str = ""
    plot: str = ""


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
            return Source(key, self._local)
        except Exception as e:  # noqa: BLE001 - settings unavailable
            log.debug("server: artwork settings unavailable (%s)", type(e).__name__)
            return Source()

    def resolve(self, src: Source, kind: str, name: str, year: str, info: nfo.Nfo | None,
                path: str, side: int = 0) -> tuple[str, bytes | None]:
        """Get the plot, or the picture at *side*. The NFO's id wins over a
        guessed title. A show is never looked up as a film, nor an episode
        by its own name. NotNow for a picture that may be had in a moment."""
        if not (src.key or src.cache) or (info and info.kind == nfo.EPISODE):
            return "", None
        title = (info.title or info.original_title if info else "") or name
        if info and info.year:
            year = str(info.year)
        if info and info.tmdb:
            key = f"tmdb={kind}:{info.tmdb}"
        elif info and info.imdb:
            key = f"imdb={kind}:{info.imdb}"
        elif re.search(r"[^\W\d_]", title) and not re.search(r"[/\\]|://", title):
            key = f"{kind}:{title}|{year}"
        else:
            return "", None
        deadline = time.monotonic() + 4
        while True:
            with self._lock:
                pending = self._busy.get(key)
                if pending is None and len(self._busy) < 6:
                    self._busy[key] = threading.Event()
                    break
                if pending is None:
                    pending = next(iter(self._busy.values()))
            if not pending.wait(max(0, deadline - time.monotonic())):
                if side:
                    raise NotNow
                return "", None
        try:
            def open_() -> bool:
                return bool(not offline.on() and not privacy.private_key(path)
                            and not privacy.title_private(name) and not privacy.title_private(title))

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
                                nfo.clean_plot(result.get("overview")))
                    with self._lock:
                        self._matches[key] = (time.monotonic() + (3600 if hit.url else 300), hit)
                        self._matches.move_to_end(key)
                        if len(self._matches) > MATCHES:
                            self._matches.popitem(last=False)
            url = url or hit.url
            if not side or not url:
                return hit.plot, None
            with self._lock:
                if url in self._pictures:
                    self._pictures.move_to_end(url)
                    return hit.plot, self._pictures[url]
            # Its address is known: no key is needed for the picture itself.
            try:
                image = _jpeg(url, side, open_())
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
                return hit.plot, None
            if image:
                with self._lock:
                    self._passing.pop(url, None)
                    self._pictures[url] = image
                    if len(self._pictures) > PICTURES:
                        self._pictures.popitem(last=False)
            return hit.plot, image
        except NotNow:
            raise
        except Exception as e:  # noqa: BLE001 - never include the query or the key
            log.debug("server: library artwork unavailable (%s)", type(e).__name__)
            return "", None
        finally:
            with self._lock:
                self._busy.pop(key).set()
