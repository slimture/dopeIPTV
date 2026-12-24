"""Missing Music covers from Apple's search. ``lookup`` asks by a track's
own tags alone, never by file names; ``search`` - Local files' shelves -
by an artist and an album both, from a track's tags or a folder named
"Artist - Album" (ui/mw_local_library.py). Either way: never while offline
mode is on or a playback is private (``allowed``), the album whose artist
and title are those very words, its picture on Apple's own host."""
from __future__ import annotations

import re
import threading
import time
import unicodedata
from collections import OrderedDict, deque
from typing import Any

from ..core import offline, privacy, safe_json
from ..core._lazy_requests import requests
from .epg import read_capped

_lock = threading.Lock()
_cache: OrderedDict[tuple[str, str], tuple[float, str]] = OrderedDict()
_pending: dict[tuple[str, str], threading.Event] = {}
_asked: deque[float] = deque()
_ART = re.compile(r"https://is[0-9]{1,2}(?:-ssl)?\.mzstatic\.com/image/thumb/"
                  r"[a-zA-Z0-9._~%/-]{1,768}/100x100bb\.jpg")
#: The cover as the app asks for it (the same picture at 600 pixels).
_BIG = re.compile(r"https://is[0-9]{1,2}(?:-ssl)?\.mzstatic\.com/image/thumb/"
                  r"[a-zA-Z0-9._~%/-]{1,768}/600x600bb\.jpg")


def allowed(path: str) -> bool:
    return not (offline.on() or privacy.playing_private() or privacy.private_key(path))


def _name(value: Any) -> str:
    if not isinstance(value, str) or len(value) > 160 or re.search(r"[/\\:@\x00-\x1f]", value):
        return ""
    return " ".join(unicodedata.normalize("NFC", value).split())


def names(artist: Any, album: Any) -> tuple[str, str]:
    """(*artist*, *album*) as the search may send them: one line of a name
    each, "" for anything else."""
    return _name(artist), _name(album)


def cover_ok(url: Any) -> bool:
    """Whether *url* is a cover the search gave: Apple's own picture host,
    at the size the app asks for - a remembered one too."""
    return isinstance(url, str) and bool(_BIG.fullmatch(url)) and "/../" not in url


def search(artist: str, album: str, timeout: float = 3) -> str:
    """The cover of the album *artist* and *album* name, both - nothing is
    asked for one alone: the album whose artist and title are those very
    words, its picture on Apple's own host, the answer read no further
    than 128 KiB and no redirect followed. "" for none; a network error
    raises. The caller has asked ``allowed`` first."""
    artist, album = names(artist, album)
    if not artist or not album:
        return ""
    return _search(artist, album, timeout)


def _search(artist: str, album: str, timeout: float = 3) -> str:
    query: dict[str, str | int] = {"term": artist + " " + album, "entity": "album", "limit": 5}
    with requests.get("https://itunes.apple.com/search", params=query, timeout=timeout,
                      stream=True, allow_redirects=False) as response:
        if response.status_code != 200:
            return ""
        result = safe_json.loads(read_capped(response, limit=128 * 1024))
    rows = result.get("results") if isinstance(result, dict) else None
    for row in (rows if isinstance(rows, list) else [])[:5]:
        if (isinstance(row, dict) and _name(row.get("artistName")).casefold() == artist.casefold()
                and _name(row.get("collectionName")).casefold() == album.casefold()):
            url = row.get("artworkUrl100")
            if isinstance(url, str) and _ART.fullmatch(url) and "/../" not in url:
                return url.removesuffix("100x100bb.jpg") + "600x600bb.jpg"
    return ""


def lookup(path: str, tags: dict) -> str:
    """Run on a worker. Concurrent cards, playback and server clients share a
    result. Bound both the number of requests and the time a listener waits."""
    artist = _name(tags.get("albumartist") or tags.get("artist"))
    album = _name(tags.get("album"))
    if not artist or not album or not allowed(path) or privacy.title_private(album):
        return ""
    key = artist.casefold(), album.casefold()
    now = time.monotonic()
    with _lock:
        expires, url = _cache.get(key, (0.0, ""))
        if now < expires:
            _cache.move_to_end(key)
            return url
        pending = _pending.get(key)
        if pending is None:
            while _asked and _asked[0] <= now - 60:
                _asked.popleft()
            if len(_asked) >= 20 or len(_pending) >= 4:
                return ""
            _asked.append(now)
            _pending[key] = threading.Event()
    if pending is not None:
        if not pending.wait(3) or not allowed(path):
            return ""
        with _lock:
            return _cache.get(key, (0.0, ""))[1]
    url = ""
    try:
        url = _search(artist, album)
    except Exception:  # Network, size or format error. Never log the query.
        pass
    finally:
        with _lock:
            _cache[key] = time.monotonic() + (3600 if url else 60), url
            _cache.move_to_end(key)
            if len(_cache) > 1000:
                _cache.popitem(last=False)
            _pending.pop(key).set()
    return url if allowed(path) else ""
