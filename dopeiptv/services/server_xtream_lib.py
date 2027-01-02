"""The Xtream output's own files (docs/design/server-api.md 12.2 and 19):
the folders the person shares with Settings > Home server > Share my files
(services/server_library.py), listed to a third-party player logged in with
an Xtream login beside the sources' films and series - the same folders a
paired device sees, a kids login only those marked for kids. No Qt.

**What a player is told.** Each shared folder its categories, its name
after the words "My files" (``LABEL``): its films, its other videos
(``VIDEOS``) as a category of their own, and its series under Series - in
the walk's order, before the sources' categories. A title as the library names it (its file name, or its
NFO for a film's details), its year, its picture, its seasons and
episodes - never a path, nor anything else of this computer.

**Numbers** come from the very lists server_xtream_vod numbers the
sources' titles with (``number_rows``: every shared title of a kind, kids
or not, so the numbers are the same for every login), under a source id no
source has (``LIB``); a series' episodes packed as a source's are.

**Playing** (``play``): ``/movie/…`` and ``/series/…`` hand on the file
itself from its shared folder - whole or the byte range asked, only inside
that folder by every spelling, never through a link
(services/server_library ``serve``'s check, server_rec.serve_file) - and
stop once the login is revoked, the output turned off or the folder no
longer shared for it. No provider is asked and no connection of the
account taken. **Pictures** (``picture``): the one beside the file, made a
JPEG by the library (server_library.poster_bytes).

What may be asked is read by server_xtream_vod (``read_play``,
``read_image``); a number not of a shared title the login may see is
answered as the sources' are - nothing, or a 404.
"""
from __future__ import annotations

import re
import threading
from collections import OrderedDict
from typing import Any

from ..core.log import log
from . import server_library as lib
from . import server_xtream_vod as xv

#: The source id the shared folders are numbered under: never a source's
#: (they are 8 hex digits, "default" or a backup's - never with "~"), and a
#: source that had it is left out of the sources' lists (server_xtream_vod).
LIB = "~library"
#: A folder's other videos: their category's id is the folder's and this.
VIDEOS = ":videos"
#: Rows made for the numbers kept per library snapshot and kind.
_ROWS_KEPT = 4
_rows: OrderedDict[tuple[str, str], dict[str, dict[str, str]]] = OrderedDict()
_rows_lock = threading.Lock()
#: An extension a title's address takes (server_xtream_vod.PLAY).
_EXT = re.compile(r"[A-Za-z0-9]{1,5}")


def _shelf(server: Any) -> Any:
    """The server's library while something is shared, else None."""
    api = getattr(server, "api", None)
    return lib.shelf_of(api) if api is not None else None


def number_rows(server: Any, kind: str) -> tuple[str, dict[str, dict[str, str]]] | None:
    """(the library's version, title id -> its category) of *kind* (films
    and other videos, or series) over every shared folder - what
    server_xtream_vod numbers beside the sources' titles; None while
    nothing is shared."""
    shelf = _shelf(server)
    if shelf is None:
        return None
    snap = shelf.snapshot()
    key = (snap.version, kind)
    with _rows_lock:
        have = _rows.get(key)
        if have is not None:
            _rows.move_to_end(key)
            return snap.version, have
    rows: dict[str, dict[str, str]] = {}
    if kind == xv.sv.FILM:
        for it in snap.films:
            rows[it.iid] = {"category_id": it.fid}
        for it in snap.videos:
            rows[it.iid] = {"category_id": it.fid + VIDEOS}
    else:
        for s in snap.series.values():
            rows[s.sid] = {"category_id": s.fid}
    with _rows_lock:
        _rows[key] = rows
        while len(_rows) > _ROWS_KEPT:
            _rows.popitem(last=False)
    return snap.version, rows


def _seen(server: Any, login: Any) -> tuple[Any, Any, set[str]] | None:
    """(the library, its snapshot, the folders *login* may see) - a kids
    login only the folders for kids, and none once its kids profile is
    gone; None while nothing is shared."""
    shelf = _shelf(server)
    if shelf is None:
        return None
    snap = shelf.snapshot()
    dev = login.dev
    if getattr(dev, "kids", False):
        from .server_api import kids_profiles
        profile = str(getattr(dev, "profile", "") or "")
        if not profile or not any(p.id == profile for p in kids_profiles(server.api.store)):
            return shelf, snap, set()
    return shelf, snap, lib._visible(snap, dev)


def _ext(it: Any) -> str:
    """A file's extension as a player puts it in the title's address: its
    own where the address takes it, else "mp4" (only the number counts)."""
    ext = it.ext.lstrip(".")
    return ext if _EXT.fullmatch(ext) else "mp4"


def _name(value: Any) -> str:
    return xv.sv.text(value, xv.sv.NAME_MAX)


def categories(server: Any, login: Any, kind: str, cats: dict[str, int]) -> list[dict[str, Any]]:
    """The shared folders' categories of *kind* that hold a title the login
    may see: "My files · <folder>", and its other videos' of their own -
    listed before the sources' (server_xtream_vod.categories)."""
    got = _seen(server, login)
    if got is None:
        return []
    _shelf_, snap, seen = got
    from ..i18n import tr
    label = tr("xt_lib_label")
    out: list[dict[str, Any]] = []
    for f in snap.folders:
        if f.fid not in seen:
            continue
        folder = _name(f.name) or "-"
        parts: list[tuple[str, str]] = []
        if kind == xv.sv.FILM:
            if any(it.fid == f.fid for it in snap.films):
                parts.append((f.fid, f"{label} · {folder}"))
            if any(it.fid == f.fid for it in snap.videos):
                parts.append((f.fid + VIDEOS, f"{label} · {folder} · {tr('hs_lib_videos')}"))
        elif any(s.fid == f.fid for s in snap.series.values()):
            parts.append((f.fid, f"{label} · {folder}"))
        for cid, words in parts:
            n = cats.get(f"{kind}\x1f{LIB}\x1f{cid}")
            if n is not None:
                out.append({"category_id": str(n), "category_name": words, "parent_id": 0})
    return out


def streams(server: Any, login: Any, kind: str, base: str, want: str | None,
            nums: dict[str, int], cats: dict[str, int], first: int) -> list[dict[str, Any]]:
    """``get_vod_streams`` / ``get_series``' shared titles the login may
    see, of category *want* alone when it is given; numbered on from
    *first*."""
    got = _seen(server, login)
    if got is None:
        return []
    _shelf_, snap, seen = got
    out: list[dict[str, Any]] = []
    if kind == xv.sv.FILM:
        items = [(it, it.fid) for it in snap.films] \
            + [(it, it.fid + VIDEOS) for it in snap.videos]
        for it, cid in items:
            if it.fid not in seen:
                continue
            n = nums.get(f"{LIB}\x1f{it.iid}")
            c = cats.get(f"{kind}\x1f{LIB}\x1f{cid}")
            if n is None or c is None or (want and want != str(c)):
                continue
            name = _name(it.title) or "-"
            out.append({"num": first + len(out), "name": name, "title": name,
                        "year": it.year or "", "rating": "", "rating_5based": 0,
                        "category_id": str(c), "category_ids": [c],
                        "stream_type": "movie", "stream_id": n,
                        "stream_icon": xv._img(base, login, "f", n) if it.picture else "",
                        "added": str(it.added or 0), "is_adult": 0,
                        "container_extension": _ext(it),
                        "custom_sid": "", "direct_source": ""})
        return out
    for s in snap.series.values():
        if s.fid not in seen:
            continue
        n = nums.get(f"{LIB}\x1f{s.sid}")
        c = cats.get(f"{kind}\x1f{LIB}\x1f{s.fid}")
        if n is None or c is None or (want and want != str(c)):
            continue
        name = _name(s.title) or "-"
        out.append({"num": first + len(out), "name": name, "title": name, "year": "",
                    "rating": "", "rating_5based": 0, "category_id": str(c),
                    "category_ids": [c], "series_id": n, "stream_type": "series",
                    "cover": xv._img(base, login, "s", n) if s.picture else "",
                    "plot": "", "cast": "", "director": "", "genre": "", "releaseDate": "",
                    "last_modified": str(s.added or 0), "backdrop_path": [],
                    "youtube_trailer": "", "episode_run_time": ""})
    return out


def owns(server: Any, out: Any, kind: str, n: int | None) -> bool:
    """Whether title number *n* of *kind* is a shared one (whoever may see it)."""
    if n is None:
        return False
    _nums, by_n, _cats = xv.titles_of(out).of(server, kind)
    got = by_n.get(n)
    return got is not None and got[0] == LIB


def owns_episode(server: Any, out: Any, n: int) -> bool:
    """Whether episode number *n* is a shared series' (whoever may see it)."""
    shape = xv.unpack(n)
    if shape is None:
        loose = xv.titles_of(out).loose.get(n)
        return loose is not None and loose[0] == LIB
    return owns(server, out, xv.sv.SERIES, shape[0])


def _title(server: Any, out: Any, login: Any, kind: str, n: int | None
           ) -> tuple[Any, Any, Any, int] | None:
    """(the library, the item or series, its folder, its category's number)
    of shared title number *n* as the login may see it, else None."""
    if n is None:
        return None
    _nums, by_n, cats = xv.titles_of(out).of(server, kind)
    got = by_n.get(n)
    seen = _seen(server, login) if got is not None and got[0] == LIB else None
    if got is None or seen is None:
        return None
    shelf, snap, visible = seen
    thing: Any
    if kind == xv.sv.FILM:
        thing = snap.items.get(got[1])
        if thing is None or thing.kind == lib.EPISODE or thing.fid not in visible:
            return None
        cid = thing.fid + (VIDEOS if thing.kind == lib.VIDEO else "")
    else:
        thing = snap.series.get(got[1])
        if thing is None or thing.fid not in visible:
            return None
        cid = thing.fid
    c = cats.get(f"{kind}\x1f{LIB}\x1f{cid}")
    folder = snap.folder(thing.fid)
    return (shelf, thing, folder, c) if c is not None and folder is not None else None


def film_info(server: Any, out: Any, login: Any, base: str, n: int | None
              ) -> dict[str, Any]:
    """``get_vod_info`` of a shared film or video (``owns``): its NFO's
    title, year and plot where it has one; {} for one the login may not
    see."""
    got = _title(server, out, login, xv.sv.FILM, n)
    if got is None or n is None:
        return {}
    from ..core import nfo
    shelf, it, _folder, c = got
    title, year, plot = lib._nfo_words(shelf, it.nfo, nfo.MOVIE)
    name = _name(title or it.title) or "-"
    year = it.year or year
    plot = xv.sv.text(plot)
    poster = xv._img(base, login, "f", n) if it.picture else ""
    return {"info": {"name": name, "o_name": name, "movie_image": poster, "cover_big": poster,
                     "backdrop_path": [], "plot": plot, "description": plot, "genre": "",
                     "director": "", "cast": "", "actors": "", "releasedate": year,
                     "year": year, "duration_secs": 0, "duration": "", "rating": "",
                     "rating_5based": 0, "youtube_trailer": ""},
            "movie_data": {"stream_id": n, "name": name, "added": str(it.added or 0),
                           "category_id": str(c), "category_ids": [c],
                           "container_extension": _ext(it),
                           "custom_sid": "", "direct_source": ""}}


def _seasons(s: Any) -> list[tuple[int, list[Any]]]:
    """A shared series' seasons in order, each its episodes in the
    library's order, at most server_library.EPISODES_MAX in all."""
    seasons: dict[int, list[Any]] = {}
    for e in s.episodes[:lib.EPISODES_MAX]:
        seasons.setdefault(int(e.season), []).append(e)
    return sorted(seasons.items())


def series_info(server: Any, out: Any, login: Any, base: str, n: int | None
                ) -> dict[str, Any]:
    """``get_series_info`` of a shared series (``owns``): its seasons and
    episodes; {} for one the login may not see."""
    got = _title(server, out, login, xv.sv.SERIES, n)
    if got is None or n is None:
        return {}
    from ..core import nfo
    shelf, s, _folder, c = got
    title, year, plot = lib._nfo_words(shelf, s.nfo, nfo.SHOW)
    name = _name(title or s.title) or "-"
    plot = xv.sv.text(plot)
    cover = xv._img(base, login, "s", n) if s.picture else ""
    titles = xv.titles_of(out)
    seasons: list[dict[str, Any]] = []
    episodes: dict[str, list[dict[str, Any]]] = {}
    for number, eps in _seasons(s):
        told = []
        for place, e in enumerate(eps):
            en = xv.episode_number(titles, LIB, s.sid, n, number, place, e.iid)
            told.append({"id": str(en), "episode_num": e.episode or place + 1,
                         "title": _name(e.title) or name, "container_extension": _ext(e),
                         "info": {"plot": "", "duration_secs": 0, "duration": "",
                                  "movie_image": xv._img(base, login, "e", en)
                                  if e.picture else "", "rating": ""},
                         "season": number, "custom_sid": "", "added": str(e.added or 0),
                         "direct_source": ""})
        episodes[str(number)] = told
        seasons.append({"season_number": number, "name": f"Season {number}",
                        "episode_count": len(told), "cover": cover, "air_date": ""})
    return {"seasons": seasons,
            "info": {"name": name, "title": name, "cover": cover, "plot": plot, "cast": "",
                     "director": "", "genre": "", "releaseDate": year, "year": year,
                     "last_modified": str(s.added or 0), "rating": "", "rating_5based": 0,
                     "backdrop_path": [], "youtube_trailer": "", "episode_run_time": "",
                     "category_id": str(c), "category_ids": [c]},
            "episodes": episodes}


def episode(server: Any, out: Any, login: Any, n: int) -> tuple[Any, Any, Any] | None:
    """(the library, the episode, its folder) of episode number *n* of a
    shared series (``owns_episode``) as the login may see it, else None."""
    shape = xv.unpack(n)
    if shape is None:
        loose = xv.titles_of(out).loose.get(n)
        seen = _seen(server, login) if loose is not None and loose[0] == LIB else None
        if loose is None or seen is None:
            return None
        shelf, snap, visible = seen
        s = snap.series.get(loose[1])
        folder = snap.folder(s.fid) if s is not None and s.fid in visible else None
        e = next((e for e in s.episodes if e.iid == loose[2]), None) \
            if s is not None and folder is not None else None
        return (shelf, e, folder) if e is not None else None
    series_n, slot, place = shape
    found = _title(server, out, login, xv.sv.SERIES, series_n)
    if found is None:
        return None
    shelf, s, folder, _c = found
    for number, eps in _seasons(s):
        if xv.season_slot(number) == slot:
            return (shelf, eps[place], folder) if place < len(eps) else None
    return None


def play(handler: Any, server: Any, out: Any, login: Any, path_kind: str, n: int,
         method: str) -> bool:
    """``/movie/…`` or ``/series/…`` of a shared title: the file from its
    folder, whole or the range asked - True once answered; False for a
    number that is not a shared title (the sources' to play)."""
    from ..core.recording import _inside
    from . import server_rec
    from .server_api import ApiError
    from .server_xtream import Refused
    if path_kind == "movie":
        if not owns(server, out, xv.sv.FILM, n):
            return False
        got = _title(server, out, login, xv.sv.FILM, n)
        it, folder = (got[1], got[2]) if got is not None else (None, None)
    else:
        if not owns_episode(server, out, n):
            return False
        ep = episode(server, out, login, n)
        it, folder = (ep[1], ep[2]) if ep is not None else (None, None)
    api, dev = server.api, login.dev
    if it is None or folder is None or not _inside(folder.path, it.path) \
            or not lib.may_read(api, dev, it):
        raise Refused(404, "no such title")

    def alive() -> bool:
        """The output still on, the login neither revoked nor changed, the
        file still shared for it."""
        if server.api is not api or not getattr(server.config, "xtream", False):
            return False
        now = api.store.get(dev.id)
        if now is None or now.token_sha256 != dev.token_sha256:
            return False
        seen = _seen(server, login)
        return seen is not None and it.fid in seen[2] and lib.may_read(api, dev, it)
    handler._idle_limit(30.0)
    if method != "HEAD":
        log.info("server: an Xtream login plays a shared file")
    try:
        with server.media_traffic.reading(handler, dev, "library", lib.played(api, it)):
            server_rec.serve_file(handler, it, method == "HEAD", mark=str(server.mark),
                                  alive=alive)
    except ApiError:
        raise Refused(404, "no such title") from None
    return True


def picture(handler: Any, server: Any, out: Any, login: Any, which: str, n: int,
            method: str) -> bool:
    """``/images/…`` of a shared title: its picture as the library makes it
    - True once answered; False for a number that is not a shared title's."""
    from .server_xtream import Refused
    got: tuple[Any, Any, Any] | None
    if which in ("f", "fb", "s", "sb"):
        kind = xv.sv.FILM if which in ("f", "fb") else xv.sv.SERIES
        if not owns(server, out, kind, n):
            return False
        if which in ("fb", "sb"):
            raise Refused(404, "no such picture")
        title = _title(server, out, login, kind, n)
        got = (title[0], title[1], title[2]) if title is not None else None
    else:
        if not owns_episode(server, out, n):
            return False
        got = episode(server, out, login, n)
    data = lib.poster_bytes(got[0], got[2], got[1].picture) \
        if got is not None and got[1].picture else None
    if data is None:
        raise Refused(404, "no such picture")
    xv.send_picture(handler, server, data, method)
    return True
