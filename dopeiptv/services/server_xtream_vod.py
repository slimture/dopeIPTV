"""The Xtream output's films and series (docs/design/server-api.md 12.2): a
third-party player logged in with its Xtream login lists a served source's
films and series, reads a title's details and plays it - through the very
lists, rules and file sessions the API's devices use (services/server_vod.py,
services/server_sessions.py). No Qt.

**What it answers** (``answer``, from server_xtream's ``player_api.php``):
``get_vod_categories``, ``get_vod_streams`` (``category_id``),
``get_vod_info`` (``vod_id``), ``get_series_categories``, ``get_series``
(``category_id``), ``get_series_info`` (``series_id``). Only what the
login's device may see (``server_vod.Catalogues.shown``: never a title of a
hidden or locked category, one hidden by hand, or one for adults unless the
server lets them out; a kids login its kids profile's rules) - nothing of a
Stalker portal or a kind its page turns off. Every word plain text, cut to
its most.

**Numbers**: Xtream players read every id as a 32-bit number, so a film is
a number of the server's own (server_xtream.numbered over every served
source's films, the same while the lists are), a series one of at most
SERIES_MAX (``numbered_in``), and an episode its series' number, its season
(0 to 30, 31 for one without) and its place in that season packed into one
(``pack``) - so an episode a player kept plays after the server starts
again, nothing kept. An episode beyond that shape (a season past 30, or past
its 256th episode) gets a number kept in memory while it was listed
(``Loose``, at most LOOSE_MAX): after a restart its series is opened again.

**Playing** (``play``): ``/movie/<user>/<password>/<id>.<ext>`` and
``/series/<user>/<password>/<id>.<ext>`` open a file session for the
login's device - one counted connection to the account, 503 when it is
full - and hand on the provider's file as asked (``serve_file``: a byte
range, one read at a time). A login holds one title at a time: the next
takes the connection of the one before (``replaces``). ``HEAD`` asks the
provider nothing and holds nothing.

**Pictures** (``picture``): ``/images/<user>/<password>/<f|fb|s|sb|e>/<id>.jpg``
- a film's poster or backdrop, a series' cover or backdrop, an episode's
still - from the server's own copy (server_vod.Posters: fetched as a logo
is, never a login in its address, never this computer); a player never
contacts a picture's host. On a budget of their own (server_xtream
``Output.pictures``): a grid of posters comes at once.
"""
from __future__ import annotations

import hashlib
import re
import threading
from collections import OrderedDict
from typing import Any
from urllib.parse import quote

from ..core import num
from ..core.log import log
from . import server_vod as sv

#: A series' number at most (``numbered_in``): 17 bits.
SERIES_BITS = 17
SERIES_MAX = (1 << SERIES_BITS) - 1
#: An episode packed (``pack``): the mark, its series, its season, its place.
EPISODE_MARK = 1 << 30
SEASON_BITS, PLACE_BITS = 5, 8
SEASON_NONE = (1 << SEASON_BITS) - 1      # 31: a season without a number
SEASON_TOP = SEASON_NONE - 1              # 30
PLACE_MAX = (1 << PLACE_BITS) - 1         # 255
#: Episodes outside the shape kept in memory at most, by number.
LOOSE_MAX = 50_000
LOOSE_TOP = EPISODE_MARK - 1

PLAY = re.compile(r"/(movie|series)/([A-Za-z0-9-]{1,64})/([A-Za-z0-9-]{1,64})/"
                  r"([0-9]{1,10})\.([A-Za-z0-9]{1,5})")
IMAGES_PREFIX = "/images/"
IMAGE = re.compile(r"/images/([A-Za-z0-9-]{1,64})/([A-Za-z0-9-]{1,64})/(f|fb|s|sb|e)/"
                   r"([0-9]{1,10})\.jpg")
ACTIONS = ("get_vod_categories", "get_vod_streams", "get_vod_info",
           "get_series_categories", "get_series", "get_series_info")
KINDS = {"get_vod_categories": sv.FILM, "get_vod_streams": sv.FILM, "get_vod_info": sv.FILM,
         "get_series_categories": sv.SERIES, "get_series": sv.SERIES,
         "get_series_info": sv.SERIES}


def numbered_in(keys: list[str], most: int) -> dict[str, int]:
    """Each of *keys* a number from 1 to *most*, the same every time while
    the keys are (one taken going to the next free one, the keys in order);
    past *most* keys the rest get none."""
    out: dict[str, int] = {}
    taken: set[int] = set()
    for key in sorted(set(keys)):
        if len(taken) >= most:
            break
        n = int.from_bytes(hashlib.sha256(key.encode("utf-8", "replace")).digest()[:4],
                           "big") % most + 1
        while n in taken:
            n = n % most + 1
        taken.add(n)
        out[key] = n
    return out


def season_slot(number: int | None) -> int | None:
    """A season's place in an episode's number: its own number from 0 to
    SEASON_TOP, SEASON_NONE for one without - None past that."""
    if number is None:
        return SEASON_NONE
    return number if 0 <= number <= SEASON_TOP else None


def pack(series: int, season: int, place: int) -> int:
    """An episode's number: its series' number, its season's slot and its
    place (from 0) in that season."""
    return EPISODE_MARK | (series << (SEASON_BITS + PLACE_BITS)) | (season << PLACE_BITS) | place


def unpack(n: int) -> tuple[int, int, int] | None:
    """(series number, season slot, place) of an episode's packed number;
    None for one not packed."""
    if not EPISODE_MARK <= n <= 2 ** 31 - 1:
        return None
    rest = n & (EPISODE_MARK - 1)
    series = rest >> (SEASON_BITS + PLACE_BITS)
    if series < 1:
        return None
    return series, (rest >> PLACE_BITS) & SEASON_NONE, rest & PLACE_MAX


class Loose:
    """Episodes outside the packed shape: number -> (source, series, episode),
    the newest kept, at most LOOSE_MAX; a number from the episode's key
    (from 1 to LOOSE_TOP, the next free one when taken)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_n: OrderedDict[int, tuple[str, str, str]] = OrderedDict()
        self._by_key: dict[tuple[str, str, str], int] = {}

    def number(self, key: tuple[str, str, str]) -> int:
        with self._lock:
            have = self._by_key.get(key)
            if have is not None:
                self._by_n.move_to_end(have)
                return have
            n = int.from_bytes(hashlib.sha256("\x1f".join(key).encode(
                "utf-8", "replace")).digest()[:4], "big") % LOOSE_TOP + 1
            while n in self._by_n:
                n = n % LOOSE_TOP + 1
            self._by_n[n] = key
            self._by_key[key] = n
            while len(self._by_n) > LOOSE_MAX:
                _old, gone = self._by_n.popitem(last=False)
                self._by_key.pop(gone, None)
            return n

    def get(self, n: int) -> tuple[str, str, str] | None:
        with self._lock:
            return self._by_n.get(n)


class Titles:
    """Every served source's films and series by the numbers players are
    given - made again only when a source's list is read again."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._made: dict[str, tuple[tuple, dict[str, int], dict[int, tuple[str, str]],
                                    dict[str, int]]] = {}
        self.loose = Loose()

    def of(self, server: Any, kind: str) -> tuple[dict[str, int], dict[int, tuple[str, str]],
                                                  dict[str, int]]:
        """(title key -> number, number -> (source, id), category key ->
        number) of *kind*, over every served source's whole list - the same
        numbers for every device; a list that cannot be read now numbered
        without."""
        from . import server_xtream_lib as xl
        mode = sv.MODE[kind]
        lists: list[tuple[str, dict[str, dict]]] = []
        for pl in server.served():
            pid = str(pl.get("id") or "")
            if not pid or pid == xl.LIB or not sv.offers(pl, kind):
                continue
            try:
                rows, _names = server.vod.rows(pid, mode)
            except Exception as e:  # noqa: BLE001 - that source's titles left out now
                log.debug("server: an Xtream list not read (%s)", type(e).__name__)
                continue
            lists.append((pid, rows))
        made_of: tuple = tuple((pid, id(rows)) for pid, rows in lists)
        shared = xl.number_rows(server, kind)
        if shared is not None:
            lists.append((xl.LIB, shared[1]))
            made_of += ((xl.LIB, shared[0]),)
        with self._lock:
            have = self._made.get(kind)
            if have is not None and have[0] == made_of:
                return have[1], have[2], have[3]
        keys = [f"{pid}\x1f{ident}" for pid, rows in lists for ident in rows]
        nums = numbered_in(keys, SERIES_MAX) if kind == sv.SERIES else _numbered(keys)
        by_n = {n: tuple(k.split("\x1f", 1)) for k, n in nums.items()}
        cats = _numbered([f"{kind}\x1f{pid}\x1f{_cid(r)}"
                          for pid, rows in lists for r in rows.values()])
        with self._lock:
            self._made[kind] = (made_of, nums, by_n, cats)  # type: ignore[assignment]
        return nums, by_n, cats  # type: ignore[return-value]


def _numbered(keys: list[str]) -> dict[str, int]:
    from .server_xtream import numbered
    return numbered(keys)


def titles_of(out: Any) -> Titles:
    """The numbers of an Xtream Output, made the first time they are asked."""
    with _TITLES_LOCK:
        got = getattr(out, "titles", None)
        if not isinstance(got, Titles):
            got = Titles()
            out.titles = got
        return got


_TITLES_LOCK = threading.Lock()


# -- what a login may see ------------------------------------------------------------------

def _seen(server: Any, dev: Any, kind: str) -> list[tuple[str, str, sv.Shown]]:
    """(source, its name for a category's prefix, what *dev* may see of its
    *kind*) for each served source offering it, in the served order."""
    from ..core import server_devices as sd
    cats = sv.catalogues_of(server.api)
    out = []
    for pl in server.served():
        pid = str(pl.get("id") or "")
        if not pid or pid == "~library" or not sv.offers(pl, kind):
            continue
        try:
            shown = cats.shown(dev, pid, kind)
        except Exception as e:  # noqa: BLE001 - that source's titles left out now
            log.debug("server: an Xtream list not shown (%s)", type(e).__name__)
            continue
        out.append((pid, sd.clean_name(pl.get("name"), str(pl.get("kind") or "")), shown))
    return out


def _cid(row: dict) -> str:
    """*row*'s category as the lists name it (source_load.NO_CATEGORY for
    none: a category of its own for a player, Uncategorized)."""
    from ..core import source_load
    return source_load.category_of(row)


def _img(base: str, login: Any, kind: str, n: int) -> str:
    return f"{base}{IMAGES_PREFIX}{quote(login.user)}/{quote(login.password)}/{kind}/{n}.jpg"


def _rating(value: float | None) -> tuple[str, float]:
    if not value:
        return "", 0
    return f"{value:.1f}", round(value / 2, 1)


def _duration(minutes: int) -> tuple[int, str]:
    secs = max(0, int(minutes or 0)) * 60
    return secs, f"{secs // 3600:02d}:{secs % 3600 // 60:02d}:00"


def categories(server: Any, out: Any, login: Any, kind: str) -> list[dict[str, Any]]:
    """``get_vod_categories`` / ``get_series_categories``: the shared
    folders' own first (services/server_xtream_lib.py) - a player that
    keeps the order shows the person's files at the top, not under hundreds
    of a provider's -, then the categories with a title the login may see,
    a source's name before each when more than one source has them."""
    _nums, _by_n, cats = titles_of(out).of(server, kind)
    seen = _seen(server, login.dev, kind)
    many = sum(1 for _p, _n, sh in seen if sh.rows) > 1
    rows: list[dict[str, Any]] = []
    from ..core import source_load
    from ..i18n import tr
    for pid, label, sh in seen:
        present = {_cid(r) for _i, r in sh.rows}
        for cid, name in list(sh.names.items()) + [(source_load.NO_CATEGORY,
                                                    tr("cat_uncategorized"))]:
            if cid not in present:
                continue
            present.discard(cid)
            n = cats.get(f"{kind}\x1f{pid}\x1f{cid}")
            if n is None:
                continue
            words = sv.text(name, sv.NAME_MAX) or "-"
            rows.append({"category_id": str(n),
                         "category_name": f"{label} · {words}" if many and label else words,
                         "parent_id": 0})
    from . import server_xtream_lib as xl
    return xl.categories(server, login, kind, cats) + rows


def streams(server: Any, out: Any, login: Any, kind: str, base: str,
            want: str | None) -> list[dict[str, Any]]:
    """``get_vod_streams`` / ``get_series``: what the login may see, in
    each source's order - of category *want* alone when it is given."""
    from ..core import film_view
    nums, _by_n, cats = titles_of(out).of(server, kind)
    rows: list[dict[str, Any]] = []
    for pid, _label, sh in _seen(server, login.dev, kind):
        for ident, row in sh.rows:
            n = nums.get(f"{pid}\x1f{ident}")
            c = cats.get(f"{kind}\x1f{pid}\x1f{_cid(row)}")
            if n is None or c is None or (want and want != str(c)):
                continue
            told = sv.item(pid, kind, ident, row)
            rating, five = _rating(told["rating"])
            name = told["name"] or "-"
            common = {"num": len(rows) + 1, "name": name, "title": name,
                      "year": told["year"] or "", "rating": rating, "rating_5based": five,
                      "category_id": str(c), "category_ids": [c]}
            if kind == sv.FILM:
                rows.append({**common, "stream_type": "movie", "stream_id": n,
                             "stream_icon": _img(base, login, "f", n) if told["poster"] else "",
                             "added": str(told["added"] or 0), "is_adult": 0,
                             "container_extension": sv.ext_of(row),
                             "custom_sid": "", "direct_source": ""})
            else:
                rows.append({**common, "series_id": n, "stream_type": "series",
                             "cover": _img(base, login, "s", n) if told["poster"] else "",
                             "plot": sv.text(film_view.plot_of(row)),
                             "cast": sv.text(row.get("cast"), sv.CAST_MAX),
                             "director": sv.text(row.get("director"), sv.NAME_MAX),
                             "genre": sv.text(row.get("genre"), sv.NAME_MAX),
                             "releaseDate": told["year"] or "",
                             "last_modified": str(told["added"] or 0),
                             "backdrop_path": [], "youtube_trailer": "",
                             "episode_run_time": ""})
    from . import server_xtream_lib as xl
    return rows + xl.streams(server, login, kind, base, want, nums, cats, len(rows) + 1)


def _title(server: Any, out: Any, login: Any, kind: str, n: int | None
           ) -> tuple[str, str, dict, int] | None:
    """(source, id, row, category number) of title number *n* as the login
    may see it, or None."""
    if n is None:
        return None
    _nums, by_n, cats = titles_of(out).of(server, kind)
    got = by_n.get(n)
    if got is None:
        return None
    pid, ident = got
    try:
        row = sv.catalogues_of(server.api).row(login.dev, pid, kind, ident)
    except Exception as e:  # noqa: BLE001 - not seen now
        log.debug("server: an Xtream title not read (%s)", type(e).__name__)
        return None
    if row is None or not any(str(p.get("id")) == pid and sv.offers(p, kind)
                              for p in server.served()):
        return None
    c = cats.get(f"{kind}\x1f{pid}\x1f{_cid(row)}")
    return (pid, ident, row, c) if c is not None else None


def film_info(server: Any, out: Any, login: Any, base: str, n: int | None) -> dict[str, Any]:
    """``get_vod_info``: the film with its details (its vod_info: the plot,
    genre, director, cast, length, backdrop) - its row alone when the source
    does not answer; {} for a film the login may not see - a shared file's
    as services/server_xtream_lib.py tells it."""
    from . import server_xtream_lib as xl
    if xl.owns(server, out, sv.FILM, n):
        return xl.film_info(server, out, login, base, n)
    got = _title(server, out, login, sv.FILM, n)
    if got is None or n is None:
        return {}
    pid, ident, row, c = got
    try:
        details = sv.details_of(sv.catalogues_of(server.api).info(pid, sv.FILM, ident))
    except Exception as e:  # noqa: BLE001 - the row alone, then
        log.debug("server: an Xtream film's details not read (%s)", type(e).__name__)
        details = {}
    told = sv.film_answer(pid, ident, row, details)
    rating, five = _rating(told["rating"])
    secs, length = _duration(told["minutes"] or 0)
    poster = _img(base, login, "f", n) if told["poster"] else ""
    name = told["name"] or "-"
    return {"info": {"name": name, "o_name": name, "movie_image": poster, "cover_big": poster,
                     "backdrop_path": [_img(base, login, "fb", n)] if told["backdrop"] else [],
                     "plot": told["plot"] or "", "description": told["plot"] or "",
                     "genre": told["genre"] or "", "director": told["director"] or "",
                     "cast": told["cast"] or "", "actors": told["cast"] or "",
                     "releasedate": told["year"] or "", "year": told["year"] or "",
                     "duration_secs": secs, "duration": length if secs else "",
                     "rating": rating, "rating_5based": five, "youtube_trailer": ""},
            "movie_data": {"stream_id": n, "name": name, "added": str(told["added"] or 0),
                           "category_id": str(c), "category_ids": [c],
                           "container_extension": sv.ext_of(row),
                           "custom_sid": "", "direct_source": ""}}


def episode_number(titles: Titles, pid: str, series_id: str, series_n: int,
                   season: int | None, place: int, eid: str) -> int:
    """An episode's number: packed while its season and place fit, else one
    kept in memory (``Loose``)."""
    slot = season_slot(season)
    if slot is not None and place <= PLACE_MAX:
        return pack(series_n, slot, place)
    return titles.loose.number((pid, series_id, eid))


def series_info(server: Any, out: Any, login: Any, base: str, n: int | None) -> dict[str, Any]:
    """``get_series_info``: the series with its seasons and episodes (its
    series_info); its row and no episodes when the source does not answer;
    {} for a series the login may not see - a shared folder's as
    services/server_xtream_lib.py tells it."""
    from ..core import series_view
    from . import server_xtream_lib as xl
    if xl.owns(server, out, sv.SERIES, n):
        return xl.series_info(server, out, login, base, n)
    got = _title(server, out, login, sv.SERIES, n)
    if got is None or n is None:
        return {}
    pid, ident, row, c = got
    try:
        info = sv.catalogues_of(server.api).info(pid, sv.SERIES, ident)
    except Exception as e:  # noqa: BLE001 - no episodes, then
        log.debug("server: an Xtream series' episodes not read (%s)", type(e).__name__)
        info = {}
    told = sv.series_answer(pid, ident, row, info)
    rating, five = _rating(told["rating"])
    cover = _img(base, login, "s", n) if told["poster"] else ""
    name = told["name"] or "-"
    titles = titles_of(out)
    seasons: list[dict[str, Any]] = []
    episodes: dict[str, list[dict[str, Any]]] = {}
    for season, eps in sv.episodes_of(info, str(row.get("name") or "")):
        key = season.number if season.number is not None else len(seasons) + 1
        while str(key) in episodes:
            key += 1
        told_eps = []
        for place, ep in enumerate(eps):
            eid = str(ep.get("id"))
            en = episode_number(titles, pid, ident, n, season.number, place, eid)
            secs, length = _duration(series_view.minutes_of(ep))
            still = sv.picture_ok(series_view.still_of(ep))
            told_eps.append({
                "id": str(en), "episode_num": series_view.episode_number(ep) or place + 1,
                "title": sv.text(series_view.episode_title(ep, name), sv.NAME_MAX) or name,
                "container_extension": sv.ext_of(ep),
                "info": {"plot": sv.text(series_view.plot_of(ep)), "duration_secs": secs,
                         "duration": length if secs else "",
                         "movie_image": _img(base, login, "e", en) if still else "",
                         "rating": ""},
                "season": key, "custom_sid": "", "added": "", "direct_source": ""})
        episodes[str(key)] = told_eps
        seasons.append({"season_number": key, "name": f"Season {key}",
                        "episode_count": len(told_eps), "cover": cover, "air_date": ""})
    return {"seasons": seasons,
            "info": {"name": name, "title": name, "cover": cover,
                     "plot": told["plot"] or "", "cast": told["cast"] or "",
                     "director": told["director"] or "", "genre": told["genre"] or "",
                     "releaseDate": told["year"] or "", "year": told["year"] or "",
                     "last_modified": str(told["added"] or 0), "rating": rating,
                     "rating_5based": five,
                     "backdrop_path": [_img(base, login, "sb", n)] if told["backdrop"] else [],
                     "youtube_trailer": "", "episode_run_time": "",
                     "category_id": str(c), "category_ids": [c]},
            "episodes": episodes}


def answer(server: Any, out: Any, login: Any, base: str, action: str,
           q: dict[str, str]) -> Any:
    """What ``player_api.php`` answers *action* of the films and series."""
    kind = KINDS[action]
    if action in ("get_vod_categories", "get_series_categories"):
        return categories(server, out, login, kind)
    if action in ("get_vod_streams", "get_series"):
        return streams(server, out, login, kind, base, q.get("category_id") or None)
    ask = q.get("vod_id" if kind == sv.FILM else "series_id", "")
    n = num.digits(ask, 10)
    if kind == sv.FILM:
        return film_info(server, out, login, base, n)
    return series_info(server, out, login, base, n)


# -- an episode named by its number --------------------------------------------------------

def episode_of(server: Any, out: Any, login: Any, n: int
               ) -> tuple[str, str, str] | None:
    """(source, series, episode) of episode number *n* as the login may see
    it - its series' episodes asked of the source when the server holds
    none (kept ten minutes) - or None."""
    titles = titles_of(out)
    shape = unpack(n)
    if shape is None:
        got = titles.loose.get(n)
        if got is None:
            return None
        pid, series_id, eid = got
        try:
            row = sv.catalogues_of(server.api).row(login.dev, pid, sv.SERIES, series_id)
        except Exception:  # noqa: BLE001 - not seen now
            return None
        return got if row is not None else None
    series_n, slot, place = shape
    found = _title(server, out, login, sv.SERIES, series_n)
    if found is None:
        return None
    pid, series_id, row, _c = found
    info = sv.catalogues_of(server.api).info(pid, sv.SERIES, series_id)
    for season, eps in sv.episodes_of(info, str(row.get("name") or "")):
        if season_slot(season.number) == slot:
            if place < len(eps):
                return pid, series_id, str(eps[place].get("id"))
            return None
    return None


# -- playing, and the pictures -------------------------------------------------------------

def _refused(e: Any) -> Exception:
    """The API's error for a player: a full account or a login holding as
    many as the server has tuners 503, the rest as it is."""
    from .server_xtream import Refused
    status = int(getattr(e, "status", 502) or 502)
    code = str(getattr(e, "code", "") or "")
    extra = dict(getattr(e, "headers", None) or {})
    if code in ("connection_limit", "too_many_sessions"):
        status = 503
        extra.setdefault("Retry-After", "30")
    return Refused(status, str(getattr(e, "message", "") or "not now"), extra)


def _named(server: Any, out: Any, login: Any, path_kind: str, n: int) -> dict[str, str]:
    """A session's body for film or episode number *n* as the login may see
    it; Refused 404 for none."""
    from .server_xtream import Refused
    if path_kind == "movie":
        got = _title(server, out, login, sv.FILM, n)
        if got is None:
            raise Refused(404, "no such film")
        return {"source": got[0], "film": got[1]}
    try:
        ep = episode_of(server, out, login, n)
    except Exception as e:  # noqa: BLE001 - the source's to answer
        log.info("server: an Xtream episode's series not read (%s)", type(e).__name__)
        raise Refused(502, "the source's episodes could not be read") from e
    if ep is None:
        raise Refused(404, "no such episode")
    return {"source": ep[0], "series": ep[1], "episode": ep[2]}


def play(handler: Any, server: Any, out: Any, login: Any, path_kind: str, n: int,
         method: str, who: str) -> None:
    """``/movie/…`` and ``/series/…``: the title through a file session of
    the login's device (``HEAD`` holds nothing and asks the provider
    nothing) - a shared file from its folder (services/server_xtream_lib.py)."""
    from . import server_sessions as ss
    from . import server_xtream_lib as xl
    from . import vod_serve
    from .server_api import ApiError
    if xl.play(handler, server, out, login, path_kind, n, method):
        return
    api, dev = server.api, login.dev
    body = _named(server, out, login, path_kind, n)
    try:
        if method == "HEAD":
            title = sv.playable(api, dev, body["source"], body.get("film", ""),
                                body.get("series", ""), body.get("episode", ""))
            handler._idle_limit(30.0)
            handler.close_connection = True
            handler.send_response(200)
            handler.send_header("Content-Type",
                                vod_serve._BY_EXT.get(title.ext, "application/octet-stream"))
            handler.send_header("Accept-Ranges", "bytes")
            handler.send_header("Cache-Control", "no-store")
            handler.send_header("X-dopeIPTV-Server", server.mark)
            handler.send_header("Connection", "close")
            handler.end_headers()
            return
        sessions = ss.sessions_of(api)
        # One title at a time per login: the next takes the connection of
        # the one before - and the same title its very session (a seek).
        mine = [s for s in sessions.of_device(dev.id) if s.file is not None and not s.ended]
        if mine:
            body["replaces"] = mine[-1].id
        _status, view = sessions.open(dev, body, who, "")
        s = sessions.find(dev, str(view.get("session") or ""))

        def alive() -> bool:
            """The output still on, its API the same, the login neither
            revoked nor replaced."""
            if server.api is not api or not getattr(server.config, "xtream", False):
                return False
            now = api.store.get(dev.id)
            return now is not None and now.token_sha256 == dev.token_sha256
        ss.serve_file(sessions, handler, s, method, alive)
    except ApiError as e:
        raise _refused(e) from None


def picture(handler: Any, server: Any, out: Any, login: Any, which: str, n: int,
            method: str) -> None:
    """``/images/…``: a film's poster (``f``) or backdrop (``fb``), a
    series' cover (``s``) or backdrop (``sb``), an episode's still (``e``),
    as the login may see that title - from the server's own copy; a shared
    file's from beside it (services/server_xtream_lib.py)."""
    from . import server_lineup
    from . import server_xtream_lib as xl
    from .server_api import ApiError
    from .server_xtream import Refused
    if xl.picture(handler, server, out, login, which, n, method):
        return
    api = server.api
    if which in ("f", "fb", "s", "sb"):
        kind = sv.FILM if which in ("f", "fb") else sv.SERIES
        got = _title(server, out, login, kind, n)
        if got is None:
            raise Refused(404, "no such picture")
        pid, ident, what = got[0], got[1], "backdrop" if which in ("fb", "sb") else ""
    else:
        try:
            ep = episode_of(server, out, login, n)
        except Exception:  # noqa: BLE001 - no picture, never an error
            ep = None
        if ep is None:
            raise Refused(404, "no such picture")
        pid, kind, ident, what = ep[0], sv.SERIES, ep[1], ep[2]
    try:
        url = sv.picture_url(api, login.dev, pid, kind, ident, what)
        data = sv.posters_of(api).picture(pid, url) if url else None
    except server_lineup.LogoBusy:
        raise Refused(503, "pictures are being fetched - ask again in a moment",
                      {"Retry-After": "10"}) from None
    except ApiError as e:
        raise _refused(e) from None
    if data is None:
        raise Refused(404, "no such picture")
    send_picture(handler, server, data, method)


def send_picture(handler: Any, server: Any, data: bytes, method: str,
                 extra: dict[str, str] | None = None) -> None:
    """A JPEG to a player, kept a day, with its strong ETag (``304`` and no
    body when asked again with it); *extra* headers beside (a DLNA TV's)."""
    from .server_api import SAFE_HEADERS, etag_of, tag_asked
    handler._idle_limit(30.0)
    tag = etag_of(data)
    same = tag_asked(handler.headers, tag)
    handler.send_response(304 if same else 200)
    if not same:
        handler.send_header("Content-Type", "image/jpeg")
        handler.send_header("Content-Length", str(len(data)))
    for k, v in {**SAFE_HEADERS, "Cache-Control": "private, max-age=86400", "ETag": tag,
                 "X-dopeIPTV-Server": server.mark, **(extra or {})}.items():
        handler.send_header(k, v)
    handler.end_headers()
    if method != "HEAD" and not same:
        handler.wfile.write(data)


def read_play(path: str) -> tuple[str, str, str, int] | None:
    """(movie or series, user name, password, number) of a title's address;
    None for anything else."""
    m = PLAY.fullmatch(path) if len(path) <= 200 else None
    if m is None:
        return None
    n = num.digits(m.group(4), 10)
    if n is None or not 1 <= n <= 2 ** 31 - 1:
        return None
    return m.group(1), m.group(2), m.group(3), n


def read_image(path: str) -> tuple[str, str, str, int] | None:
    """(user name, password, which picture, number) of a picture's address;
    None for anything else."""
    m = IMAGE.fullmatch(path) if len(path) <= 200 else None
    if m is None:
        return None
    n = num.digits(m.group(4), 10)
    if n is None or not 1 <= n <= 2 ** 31 - 1:
        return None
    return m.group(1), m.group(2), m.group(3), n
