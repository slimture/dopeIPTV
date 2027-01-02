"""Films and series through the home server's API (docs/design/server-api.md
section 9.5): what a paired device may list, read about and see the
pictures of - a served source's films and series as its lists show them -
which services/server_sessions.py's file sessions then play. No Qt but
QtGui's QImage where a poster is made (services/server_lineup.to_picture).

Routes, scope ``watch``:

- ``GET films/categories?source=``, ``GET series/categories?source=``: the
  categories with something in them, in the source's order.
- ``GET films?source=&category=&q=&sort=&limit=&cursor=`` and ``GET
  series?…``: a page of them - in the source's order, the newest added
  first (``sort=added``) or by name (``sort=name``); ``q`` the words of a
  search, folded as the command palette folds them (core/palette_match).
- ``GET films/<source>/<id>``: a film with its details (its vod_info: the
  plot, genre, director, cast, length, rating, backdrop); the row alone
  when the source does not answer.
- ``GET series/<source>/<id>``: a series with its seasons and episodes (its
  series_info) - ``502`` when the source does not answer.
- ``GET posters/<source>/film/<id>[/backdrop]``, ``GET posters/<source>/
  series/<id>[/backdrop]``, ``GET posters/<source>/series/<id>/<episode>``
  (``HEAD`` too): the picture as a JPEG from the server's own copy - a
  device never contacts a picture's host. Fetched as a channel's logo is
  (services/server_lineup.fetch: the source's route, the guarded request
  path, no login in its address, never this computer or - for a source on
  the internet - the home network, each redirect judged), at most
  ``POSTER_FETCH_MAX`` bytes, made at most ``POSTER_SIDE`` a side, kept
  ``server_lineup.FRESH_S`` in the server's cache (``server-posters``), at
  most ``POSTER_KEEP`` pictures, the oldest let go first.

What may be listed: only a source the server serves - never a Stalker /
Ministra portal, whose catalogue is read a page at a time (vod_serve.paged:
nothing listed), nor a kind its page turns off (core/source_load.py) - and
only what its lists show: never a title of a hidden or locked category
(Uncategorized too, when it is hidden), one hidden by hand, or one for
adults unless server mode's "channels for adults" lets them out
(services/share.kept_out, the host's ``catalogue_filters``; a host that
cannot say lists nothing). A kids device: never one for adults whatever
that setting, never one of no category or of a category the source does
not list, and its kids profile's "Only what a grown-up allows" on top -
nothing at all once that profile is gone (server_api.device_lineup's rule
for channels). A title whose id is not one of a provider's
(``vod_serve._ID``) is never listed: it could not be named again.

The provider's lists are read once for a while (vod_serve.Catalogue,
``LIST_TTL``); a film's or a series' details kept ``INFO_TTL``, at most
``INFO_MAX``; the lists as each kind of device sees them kept for the list
they were made of, at most ``SHOWN_MAX``. Every word from the provider is
plain text to the device: no tags (core/tagless), no control characters,
cut to its most. Nothing of a provider's address reaches a device.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from ..core.log import log
from . import server_lineup

#: A film's or a series' details kept this long, and so many at most.
INFO_TTL = 600.0
INFO_MAX = 256
#: Lists as a kind of device sees them, kept at most.
SHOWN_MAX = 8
#: Words from a provider at most: a name, a plot, a cast.
NAME_MAX = 300
TEXT_MAX = 4000
CAST_MAX = 1000
#: A series' seasons and episodes told at most.
SEASONS_MAX = 200
EPISODES_MAX = 5000
#: A poster: fetched at most, made at most a side, kept at most (made).
POSTER_FETCH_MAX = 8 * 1024 * 1024
POSTER_SIDE = 1280
POSTER_MAX = 4 * 1024 * 1024
#: Posters kept in the cache at most; it is swept at most this often.
POSTER_KEEP = 5000
SWEEP_S = 3600.0
FILM, SERIES = "film", "series"
#: The catalogue's word for each kind (vod_serve.Catalogue, the profiles).
MODE = {FILM: "vod", SERIES: "series"}
SORTS = ("", "added", "name")
_ID = re.compile(r"[0-9A-Za-z_-]{1,40}")
_POSTER = re.compile(r"[0-9a-f]{20}\.jpg")


def _api_error(status: int, code: str, message: str, **more: Any) -> Exception:
    from .server_api import ApiError
    return ApiError(status, code, message, **more)


def text(value: Any, most: int = TEXT_MAX) -> str:
    """Words from a provider as a device is told them: plain text - no
    tags, no control characters, runs of space one - at most *most*; ""
    for none."""
    from ..core.tagless import plain as untagged
    from .server_sessions import plain
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, (int, float)):
        value = str(value)
    if not isinstance(value, str):
        return ""
    return plain(untagged(value[:most * 4]), most)


def picture_ok(url: Any) -> bool:
    """Whether *url* is a picture the server may fetch for a device: a web
    address with no login in it (server_lineup.fetch judges the rest)."""
    if not isinstance(url, str):
        return False
    url = url.strip()
    return url.lower().startswith(("http://", "https://")) and len(url) <= 2048 \
        and not server_lineup.holds_login(url)


# -- what a device may see ---------------------------------------------------------------

@dataclass
class Shown:
    """A source's films or series as one kind of device sees them: (id,
    row) in the source's order, by id, the categories' names, a version."""
    rows: list[tuple[str, dict]]
    by_id: dict[str, dict]
    names: dict[str, str]
    version: str
    folded: list[str] | None = None
    made_of: Any = field(default=None, repr=False)


class Catalogues:
    """The films and series of an ApiServer *api* as each device may see
    them, and their details."""

    def __init__(self, api: Any, clock: Any = time.monotonic) -> None:
        self.api = api
        self._clock = clock
        self._lock = threading.Lock()
        self._shown: dict[tuple, Shown] = {}
        self._info: dict[tuple[str, str, str], tuple[float, dict]] = {}
        self._asking: dict[tuple[str, str, str], threading.Lock] = {}

    def _kids_allowed(self, dev: Any, pid: str, mode: str) -> tuple[bool, frozenset | None]:
        """(whether *dev* sees anything of *pid*'s *mode*, the categories
        its kids profile allows - None for all) - (True, None) for a
        grown-up's device."""
        if not dev.kids:
            return True, None
        from .server_api import kids_profiles
        profile = next((p for p in kids_profiles(self.api.store) if p.id == dev.profile), None) \
            if dev.profile else None
        if profile is None:
            return False, None
        return True, profile.allowed_for(pid, mode)

    def shown(self, dev: Any, pid: str, kind: str) -> Shown:
        """Source *pid*'s films or series (*kind*) as *dev* may see them.
        The provider's list read as vod_serve.Catalogue reads it (an error
        raised as it raises one)."""
        from ..core import source_load
        from .server_api import version_of
        from .share import kept_out
        mode = MODE[kind]
        cat = self.api.home.vod
        rows, names = cat.rows(pid, mode)
        filters = cat.filters_of(pid, mode)
        sees, allowed = self._kids_allowed(dev, pid, mode)
        if filters is None or not sees:
            return Shown([], {}, dict(names), version_of(["none"]))
        excluded, hidden = filters
        adult = bool(cat.adult()) and not dev.kids
        key = (pid, mode, frozenset(excluded), frozenset(hidden), adult, bool(dev.kids),
               allowed)
        with self._lock:
            have = self._shown.get(key)
            if have is not None and have.made_of is rows:
                return have
        none_hidden = source_load.NO_CATEGORY in excluded
        out: list[tuple[str, dict]] = []
        for ident, row in rows.items():
            if not _ID.fullmatch(ident) or ident in hidden:
                continue
            if source_load.no_category(row):
                if none_hidden or dev.kids:
                    continue
            if kept_out(row, names, excluded, set(), adult=adult):
                continue
            if dev.kids:
                cid = str(row.get("category_id"))
                if cid not in names or (allowed is not None and cid not in allowed):
                    continue
            out.append((ident, row))
        version = version_of([f"{i}\t{r.get('name')}\t{r.get('category_id')}" for i, r in out])
        made = Shown(out, dict(out), dict(names), version, made_of=rows)
        with self._lock:
            self._shown[key] = made
            while len(self._shown) > SHOWN_MAX:
                del self._shown[next(iter(self._shown))]
        return made

    def row(self, dev: Any, pid: str, kind: str, ident: str) -> dict | None:
        """Film or series *ident* of *pid* as *dev* may see it, or None."""
        if not _ID.fullmatch(ident or ""):
            return None
        return self.shown(dev, pid, kind).by_id.get(ident)

    def info(self, pid: str, kind: str, ident: str) -> dict:
        """The source's vod_info or series_info of *ident*, kept INFO_TTL:
        {} for a source without; an error raised as the client raises it.
        One ask at a time of a title, those asking meanwhile taking its
        answer."""
        key = (pid, kind, ident)
        with self._lock:
            have = self._info.get(key)
            if have is not None and self._clock() - have[0] < INFO_TTL:
                return have[1]
            one = self._asking.setdefault(key, threading.Lock())
        with one:
            with self._lock:
                have = self._info.get(key)
                if have is not None and self._clock() - have[0] < INFO_TTL:
                    return have[1]
            try:
                client = self.api.home._client_of(pid)
                ask = getattr(client, "vod_info" if kind == FILM else "series_info", None)
                got = ask(ident) if callable(ask) else {}
                info = got if isinstance(got, dict) else {}
                with self._lock:
                    self._info[key] = (self._clock(), info)
                    while len(self._info) > INFO_MAX:
                        del self._info[next(iter(self._info))]
                return info
            finally:
                with self._lock:
                    if self._asking.get(key) is one:
                        del self._asking[key]


def catalogues_of(api: Any) -> Catalogues:
    have = getattr(api, "_catalogues", None)
    if isinstance(have, Catalogues):
        return have
    made = Catalogues(api)
    api._catalogues = made
    return made


def served_source(api: Any, pid: Any) -> dict:
    """Source *pid* as served now, else ApiError 404."""
    home = api.home
    pl = home.source(pid) if isinstance(pid, str) and pid else None
    if pl is None or not any(str(p.get("id")) == pid for p in home.served()):
        raise _api_error(404, "not_found", "no such source")
    return pl


def offers(pl: Any, kind: str) -> bool:
    """Whether source *pl*'s films or series (*kind*) are listed through
    the server: not a portal's, nor a kind its page turns off."""
    from ..core import source_load
    from .vod_serve import paged
    return not paged(pl) and MODE[kind] not in source_load.of_playlist(pl)


def _read(fn: Any, *args: Any) -> Any:
    """*fn*(*args*), a provider's failure a ``502``."""
    try:
        return fn(*args)
    except Exception as e:  # noqa: BLE001 - the provider's to answer
        if getattr(e, "status", None):
            raise
        log.info("server: a source's films or series not read (%s)", type(e).__name__)
        raise _api_error(502, "source", "the source's list could not be read") from e


def _shown_for(api: Any, dev: Any, pid: str, kind: str) -> Shown:
    pl = served_source(api, pid)
    if not offers(pl, kind):
        from .server_api import version_of
        return Shown([], {}, {}, version_of(["none"]))
    return _read(catalogues_of(api).shown, dev, pid, kind)


# -- what is told of a title -------------------------------------------------------------

def poster_path(pid: str, kind: str, ident: str, which: str = "") -> str:
    tail = f"/{quote(which, safe='')}" if which else ""
    return f"/api/v1/posters/{quote(pid, safe='')}/{kind}/{quote(ident, safe='')}{tail}"


def _poster_of(row: dict, kind: str) -> str:
    keys = ("stream_icon", "cover", "movie_image") if kind == FILM else \
        ("cover", "stream_icon", "cover_big")
    for k in keys:
        url = row.get(k)
        if picture_ok(url):
            return str(url).strip()
    return ""


def item(pid: str, kind: str, ident: str, row: dict) -> dict[str, Any]:
    """A film or a series as a list tells it."""
    from ..core import film_view
    from ..core.num import whole
    added = whole(row.get("added") if kind == FILM else
                  (row.get("last_modified") or row.get("added")), 0, lo=0, hi=10 ** 11)
    cid = row.get("category_id")
    out = {"source": pid, kind: ident, "name": text(row.get("name"), NAME_MAX),
           "year": film_view.year_of(row) or None,
           "category": None if cid in (None, "") else str(cid),
           "poster": poster_path(pid, kind, ident) if _poster_of(row, kind) else None,
           "rating": film_view.rating_of(row) or None, "added": added or None}
    if kind == FILM:
        out["format"] = format_of(row)
    return out


def format_of(row: dict) -> str | None:
    """A film's or an episode's format as its source names it ("mkv"), None
    where it names none."""
    got = str(row.get("container_extension") or "").strip().lower()
    return got if _EXT.fullmatch(got) else None


def _details(info: dict) -> dict:
    got = info.get("info")
    return got if isinstance(got, dict) else {}


def _backdrop_of(*values: Any) -> str:
    from ..core import series_view
    url = series_view.backdrop_of(*values)
    return url if picture_ok(url) else ""


def film(api: Any, dev: Any, pid: str, ident: str) -> dict[str, Any]:
    """``GET films/<source>/<id>``."""
    sh = _shown_for(api, dev, pid, FILM)
    row = sh.by_id.get(ident) if _ID.fullmatch(ident or "") else None
    if row is None:
        raise _api_error(404, "not_found", "no such film")
    try:
        details = _details(catalogues_of(api).info(pid, FILM, ident))
    except Exception as e:  # noqa: BLE001 - the row alone, then
        log.debug("server: a film's details not read (%s)", type(e).__name__)
        details = {}
    from . import server_continue
    key = series_view_key(row) or ident
    points = server_continue.points(api, dev, pid, [("vod", key)])
    return film_answer(pid, ident, row, details, points.get(("vod", key)))


def series_view_key(row: dict) -> str:
    """The key a title's resume point is kept under, as the window keys
    what it plays (core/series_view.episode_key: a film's stream id, an
    episode's id)."""
    from ..core import series_view
    return series_view.episode_key(row)


def film_answer(pid: str, ident: str, row: dict, details: dict,
                resume: dict | None = None) -> dict[str, Any]:
    """A film's details as told: its row and its vod_info's "info";
    *resume* where the profile the device watches as got to in it."""
    from ..core import film_view
    out = item(pid, FILM, ident, row)
    out.update(year=film_view.year_of(row, details) or None,
               rating=film_view.rating_of(row, details) or None,
               plot=text(film_view.plot_of(details, row)) or None,
               genre=text(details.get("genre"), NAME_MAX) or None,
               director=text(details.get("director"), NAME_MAX) or None,
               cast=text(details.get("cast") or details.get("actors"), CAST_MAX) or None,
               minutes=film_view.minutes_of(row, details) or None,
               backdrop=poster_path(pid, FILM, ident, "backdrop")
               if _backdrop_of(details.get("backdrop_path")) else None)
    if out["poster"] is None and picture_ok(details.get("movie_image")):
        out["poster"] = poster_path(pid, FILM, ident)
    out["resume"] = resume
    return out


def _episodes(info: dict, series_name: str) -> list[tuple[Any, list[dict]]]:
    """(the season, its episodes as told) in order, within the bounds."""
    from ..core import series_view
    out: list[tuple[Any, list[dict]]] = []
    told = 0
    for season in series_view.seasons(info.get("episodes"))[:SEASONS_MAX]:
        eps = []
        for ep in season.episodes:
            if told >= EPISODES_MAX:
                break
            eid = ep.get("id")
            eid = "" if eid is None or isinstance(eid, bool) else str(eid)
            if not _ID.fullmatch(eid):
                continue
            eps.append(ep)
            told += 1
        if eps:
            out.append((season, eps))
    return out


def find_episode(info: dict, eid: str) -> tuple[Any, dict] | None:
    """(its season, episode *eid*) of a series_info, or None."""
    for season, eps in _episodes(info, ""):
        for ep in eps:
            if str(ep.get("id")) == eid:
                return season, ep
    return None


def series(api: Any, dev: Any, pid: str, ident: str) -> dict[str, Any]:
    """``GET series/<source>/<id>``."""
    sh = _shown_for(api, dev, pid, SERIES)
    row = sh.by_id.get(ident) if _ID.fullmatch(ident or "") else None
    if row is None:
        raise _api_error(404, "not_found", "no such series")
    info = _read(catalogues_of(api).info, pid, SERIES, ident)
    from . import server_continue
    keys = [("episode", series_view_key(ep)) for _s, eps in _episodes(info, "") for ep in eps]
    points = server_continue.points(api, dev, pid, [k for k in keys if k[1]])
    return series_answer(pid, ident, row, info,
                         {k[1]: v for k, v in points.items() if v is not None})


def series_answer(pid: str, ident: str, row: dict, info: dict,
                  points: dict[str, dict] | None = None) -> dict[str, Any]:
    """A series as told: its row and its series_info, seasons and all;
    *points* where the profile the device watches as got to in each
    episode, by its key (``series_view_key``)."""
    from ..core import film_view, series_view
    details = _details(info)
    out = item(pid, SERIES, ident, row)
    name = str(row.get("name") or "")
    out.update(year=film_view.year_of(row, details) or None,
               rating=film_view.rating_of(row, details) or None,
               plot=text(film_view.plot_of(details, row)) or None,
               genre=text(details.get("genre") or row.get("genre"), NAME_MAX) or None,
               director=text(details.get("director") or row.get("director"), NAME_MAX) or None,
               cast=text(details.get("cast") or row.get("cast"), CAST_MAX) or None,
               backdrop=poster_path(pid, SERIES, ident, "backdrop")
               if _backdrop_of(details.get("backdrop_path"), row.get("backdrop_path"))
               else None)
    seasons = []
    for season, eps in _episodes(info, name):
        seasons.append({
            "number": season.number, "specials": season.specials,
            "episodes": [{"episode": str(ep.get("id")),
                          "number": series_view.episode_number(ep),
                          "title": text(series_view.episode_title(ep, name), NAME_MAX) or None,
                          "plot": text(series_view.plot_of(ep)) or None,
                          "minutes": series_view.minutes_of(ep) or None,
                          "format": format_of(ep),
                          "still": poster_path(pid, SERIES, ident, str(ep.get("id")))
                          if picture_ok(series_view.still_of(ep)) else None,
                          "resume": (points or {}).get(series_view.episode_key(ep))}
                         for ep in eps]})
    out["seasons"] = seasons
    return out


@dataclass(frozen=True)
class Title:
    """A film or an episode a file session plays: its source, kind
    ("film", "episode"), its id at the source, its series' (an episode's),
    the file's extension, and its words for the device."""
    source: str
    kind: str
    ident: str
    series: str = ""
    ext: str = ""
    name: str = ""
    season: int | None = None
    number: int | None = None
    episode_title: str = ""
    #: The key its resume point is kept under (``series_view_key``), and
    #: what the desktop's Continue watching keeps of it to show it and
    #: play it again: the film's or the episode's row, the series' row.
    key: str = ""
    item: dict | None = field(default=None, compare=False, hash=False, repr=False)
    ctx: dict | None = field(default=None, compare=False, hash=False, repr=False)
    seasons: list = field(default_factory=list, compare=False, hash=False, repr=False)


_EXT = re.compile(r"[A-Za-z0-9]{1,5}")


def _ext(value: Any) -> str:
    return format_of({"container_extension": value}) or "mp4"


def ext_of(row: dict) -> str:
    """A film's or an episode's file extension as its source names it, else
    "mp4" (the Xtream output's ``container_extension``)."""
    return _ext(row.get("container_extension"))


#: What the Xtream output reads of a title (services/server_xtream_vod.py).
details_of = _details
episodes_of = _episodes


def playable(api: Any, dev: Any, pid: str, film_id: str = "", series_id: str = "",
             episode_id: str = "", *, with_queue: bool = False) -> Title:
    """The film or the episode a file session would play, as *dev* may
    see it - else ApiError 404 (``502`` when the source's list or the
    series' episodes could not be read)."""
    from ..core import series_view
    pl = served_source(api, pid)
    kind = FILM if film_id else SERIES
    if not offers(pl, kind):
        raise _api_error(404, "not_found", "no such film" if film_id else "no such episode")
    cats = catalogues_of(api)
    if film_id:
        row = _read(cats.row, dev, pid, FILM, film_id)
        if row is None:
            raise _api_error(404, "not_found", "no such film")
        return Title(pid, "film", film_id, ext=_ext(row.get("container_extension")),
                     name=text(row.get("name"), NAME_MAX),
                     key=series_view_key(row) or film_id, item=row)
    row = _read(cats.row, dev, pid, SERIES, series_id)
    if row is None:
        raise _api_error(404, "not_found", "no such series")
    info = _read(cats.info, pid, SERIES, series_id)
    found = find_episode(info, episode_id)
    if found is None:
        raise _api_error(404, "not_found", "no such episode")
    season, ep = found
    name = str(row.get("name") or "")
    return Title(pid, "episode", episode_id, series=series_id,
                 ext=_ext(ep.get("container_extension")), name=text(name, NAME_MAX),
                 season=season.number, number=series_view.episode_number(ep),
                 episode_title=text(series_view.episode_title(ep, name), NAME_MAX),
                 key=series_view_key(ep) or episode_id,
                 item={"season": season.number, **ep}, ctx=row,
                 seasons=series_view.seasons(info.get("episodes")) if with_queue else [])


# -- lists ---------------------------------------------------------------------------------

def categories(api: Any, dev: Any, kind: str, q: dict[str, str]) -> dict[str, Any]:
    """``GET films/categories`` / ``series/categories``."""
    pid = q.get("source")
    if not pid:
        raise _api_error(422, "invalid", "source is needed", field="source")
    sh = _shown_for(api, dev, pid, kind)
    present = {str(r.get("category_id")) for _i, r in sh.rows}
    return {"items": [{"id": cid, "name": text(name, NAME_MAX)}
                      for cid, name in sh.names.items() if cid in present]}


def listing(api: Any, dev: Any, kind: str, q: dict[str, str]) -> dict[str, Any]:
    """``GET films`` / ``GET series``: a page."""
    from ..core import palette_match
    from ..core.num import whole
    from .server_api import make_cursor, page_limit, read_cursor, version_of
    pid = q.get("source")
    if not pid:
        raise _api_error(422, "invalid", "source is needed", field="source")
    sort = q.get("sort", "")
    if sort not in SORTS:
        raise _api_error(422, "invalid", "sort is added or name", field="sort")
    limit = page_limit(q)
    sh = _shown_for(api, dev, pid, kind)
    rows = sh.rows
    category = q.get("category")
    if category is not None:
        rows = [(i, r) for i, r in rows if str(r.get("category_id")) == category]
    words = palette_match.words(q.get("q") or "")
    if words:
        if sh.folded is None or len(sh.folded) != len(sh.rows):
            sh.folded = [palette_match.fold(str(r.get("name") or "")) for _i, r in sh.rows]
        folded = dict(zip((i for i, _r in sh.rows), sh.folded, strict=True))
        scored = [(palette_match.score(words, folded.get(i, "")), n, (i, r))
                  for n, (i, r) in enumerate(rows)]
        rows = [e for s, _n, e in sorted((x for x in scored if x[0] > 0),
                                         key=lambda x: (-x[0], x[1]))]
    if sort == "added":
        field_ = "added" if kind == FILM else "last_modified"
        rows = sorted(rows, key=lambda e: -whole(e[1].get(field_), 0, lo=0, hi=10 ** 11))
    elif sort == "name":
        rows = sorted(rows, key=lambda e: palette_match.fold(str(e[1].get("name") or "")))
    version = version_of([sh.version, category or "", sort, " ".join(words)])
    start = read_cursor(q.get("cursor"), version)
    part = rows[start:start + limit]
    end = start + len(part)
    return {"items": [item(pid, kind, i, r) for i, r in part],
            "next": make_cursor(version, end) if end < len(rows) else None,
            "total": len(rows)}


# -- pictures ------------------------------------------------------------------------------

@dataclass(frozen=True)
class _Picture:
    """What server_lineup.Logos fetches: a source and a picture's address."""
    source: str
    logo: str


class Posters(server_lineup.Logos):
    """Films' and series' pictures as the API serves them: JPEG, from a
    cache of their own (``server-posters``), swept to POSTER_KEEP."""

    SUBFOLDER = "server-posters"
    SUFFIX = ".jpg"
    FORMAT = "JPEG"
    MOST = POSTER_MAX
    LABEL = b"dopeIPTV server poster ids v1"

    def __init__(self, api: Any, secret: bytes, folder: str | None = None) -> None:
        super().__init__(api, secret, folder)
        self._swept = 0.0

    @staticmethod
    def fetch(pl: dict, url: str) -> bytes | None:
        return server_lineup.fetch(pl, url, most=POSTER_FETCH_MAX, tell=True)

    @staticmethod
    def convert(raw: bytes) -> bytes | None:
        return server_lineup.to_picture(raw, POSTER_SIDE, "JPEG")

    def picture(self, pid: str, url: str) -> bytes | None:
        """*pid*'s picture at *url* as JPEG, or None; LogoBusy as png()."""
        lid = hmac.new(self._key, f"{pid}\x1f{url}".encode("utf-8", "surrogateescape"),
                       hashlib.sha256).hexdigest()[:20]
        self._sweep_soon()
        return self.png(_Picture(pid, url), lid)

    def _sweep_soon(self) -> None:
        with self._lock:
            if self._pruning or time.monotonic() - self._swept < SWEEP_S:
                return
            self._swept = time.monotonic()
            self._pruning = True
        threading.Thread(target=self._sweep, name="server-posters-sweep", daemon=True).start()

    def _sweep(self) -> int:
        """The cache kept to POSTER_KEEP pictures, the oldest let go first,
        one older than FRESH_S always, and what a write cut short left. How
        many went; never raises."""
        gone = 0
        try:
            folder = self._dir()
            now = time.time()
            kept: list[tuple[float, str]] = []
            with os.scandir(folder) as it:
                for n, entry in enumerate(it):
                    if n >= server_lineup.PRUNE_MAX:
                        break
                    name = entry.name
                    part = name.endswith(".part")
                    if not (_POSTER.fullmatch(name) or
                            (part and _POSTER.fullmatch(name.split(".", 1)[0] + ".jpg"))):
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    try:
                        age = now - entry.stat(follow_symlinks=False).st_mtime
                    except OSError:
                        continue
                    if (part and age >= server_lineup.PART_AGE_S) or \
                            (not part and age >= server_lineup.FRESH_S):
                        try:
                            os.unlink(entry.path)
                            gone += 1
                        except OSError:
                            pass
                    elif not part:
                        kept.append((age, entry.path))
            kept.sort()
            for _age, path in kept[POSTER_KEEP:]:
                try:
                    os.unlink(path)
                    gone += 1
                except OSError:
                    pass
        except FileNotFoundError:
            pass
        except Exception as e:  # noqa: BLE001 - housekeeping, never a failure
            log.debug("server: the posters' cache not swept (%s)", type(e).__name__)
        finally:
            with self._lock:
                self._pruning = False
        return gone


def posters_of(api: Any) -> Posters:
    """The API's posters, their key drawn from its TLS key once."""
    have = getattr(api, "_posters", None)
    if isinstance(have, Posters):
        return have
    from ..core import server_identity
    ident = api.identity
    secret = server_identity.read_private(ident.key_path) if ident is not None else None
    if not secret:
        raise _api_error(503, "starting", "the server is starting")
    folder = getattr(api, "poster_folder", None)
    made = Posters(api, secret, folder)
    api._posters = made
    return made


def picture_url(api: Any, dev: Any, pid: str, kind: str, ident: str, which: str) -> str:
    """The provider's address of the picture a poster's route names, as
    *dev* may see that title - "" for none."""
    from ..core import series_view
    sh = _shown_for(api, dev, pid, kind)
    row = sh.by_id.get(ident) if _ID.fullmatch(ident or "") else None
    if row is None:
        return ""
    if not which:
        url = _poster_of(row, kind)
        if url or kind != FILM:
            return url
        which = "image"             # a film's details may name its picture
    cats = catalogues_of(api)
    try:
        info = cats.info(pid, kind, ident)
    except Exception as e:  # noqa: BLE001 - no picture, never an error
        log.debug("server: a title's details not read for its picture (%s)", type(e).__name__)
        return ""
    details = _details(info)
    if which == "image":
        image = details.get("movie_image")
        return str(image).strip() if picture_ok(image) else ""
    if which == "backdrop":
        return _backdrop_of(details.get("backdrop_path"), row.get("backdrop_path"))
    if kind != SERIES or not _ID.fullmatch(which):
        return ""
    found = find_episode(info, which)
    still = series_view.still_of(found[1]) if found is not None else ""
    return still if picture_ok(still) else ""


def poster(h: Any, route: str, method: str, dev: Any) -> None:
    """``GET posters/<source>/<film|series>/<id>[/<backdrop|episode>]``."""
    bits = route.split("/")
    if len(bits) not in (4, 5) or bits[2] not in (FILM, SERIES):
        raise _api_error(404, "not_found", "no such picture")
    pid, kind, ident = bits[1], bits[2], bits[3]
    which = bits[4] if len(bits) == 5 else ""
    if which == "image" or (which and which != "backdrop" and kind == FILM):
        raise _api_error(404, "not_found", "no such picture")
    url = picture_url(h.api, dev, pid, kind, ident, which)
    if not url:
        raise _api_error(404, "not_found", "no such picture")
    try:
        data = posters_of(h.api).picture(pid, url)
    except server_lineup.LogoBusy:
        raise _api_error(503, "busy", "pictures are being fetched - ask again in a moment",
                         headers={"Retry-After": "10"}) from None
    if data is None:
        raise _api_error(404, "not_found", "no such picture")
    server_lineup.serve_png(h, data, method, "image/jpeg")


def answer(h: Any, route: str, method: str, dev: Any, q: dict[str, str]) -> bool:
    """The routes of films, series and their pictures for handler *h*."""
    first, _, rest = route.partition("/")
    if first not in ("films", "series", "posters"):
        return False
    h._need(dev, "watch")
    api = h.api
    if first == "posters":
        h._only(method, "GET", "HEAD")
        poster(h, route, method, dev)
        return True
    h._only(method, "GET")
    kind = FILM if first == "films" else SERIES
    if not rest:
        h._send(200, listing(api, dev, kind, q), compress=True)
    elif rest == "categories":
        h._send(200, categories(api, dev, kind, q), compress=True)
    else:
        pid, _, ident = rest.partition("/")
        if not ident or "/" in ident:
            raise _api_error(404, "not_found", "no such thing")
        h._send(200, film(api, dev, pid, ident) if kind == FILM else series(api, dev, pid, ident))
    return True
