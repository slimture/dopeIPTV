"""The home server's music for music apps: the Subsonic API under
``/rest/`` (docs/design/server-api.md, section 21), what any OpenSubsonic
client - on a phone, a computer - browses and plays. On server mode's own
port, plain http, beside the Xtream output: the home network and
WireGuard's door alone, never the internet. No Qt.

**What it shares:** the music the server already shares with its paired
devices (services/server_music.py: Settings > Home server > Your files with
its songs shared) - nothing else, and nothing while that is off (404). Ids
are the music catalogue's own (``ar_``, ``al_``, ``t_``): a file is found
by its id among the songs shared now, only inside its shared folder and
never through a link (server_music ``_item``, services/server_rec.serve_file)
- never a path from a request, and no path in an answer. Words from tags
are told as plain text: JSON as JSON writes them, XML escaped, a character
XML cannot hold left out (``_xml``).

**The key** - OpenSubsonic's apiKeyAuthentication: one per music app,
made on the server's page (or by an ``admin`` device) and shown once
(core/server_devices ``add_key``: 28 of the pairing alphabet from
``secrets``, about 138 bits), kept only as its SHA-256 and found in
constant time (``DeviceStore.by_key``), revoked alone. ``apiKey`` in the
query or a form body, without ``u``; the old Subsonic login - a password
(``p``) or a token and its salt (``t``, ``s``) - is never taken (error 42;
43 beside a key or a ``u``), a wrong key is 44 and counts towards the
address's lock-out (server mode's ``RateLimiter``) after a quarter of a
second. ``getOpenSubsonicExtensions`` alone needs none, as the spec has it.

**The gate** (core/home_gate), in the Xtream output's order: home addresses
only and a shut-out address refused (services/home_server.py), then no web
page and a Host of the home, then a budget per address and for every
address together - the covers one of their own (``Output``). What a request
may be is bounded and read as from outside (``read_params``). Nothing of a
request is logged but a song's start, without its title, and refusals.

What it answers: ``ping``, ``getLicense``, ``getOpenSubsonicExtensions``,
``getMusicFolders`` (one), ``getIndexes`` / ``getArtists``, ``getArtist``,
``getMusicDirectory``, ``getAlbum``, ``getAlbumList2``, ``getRandomSongs``,
``getSong``, ``search3``, ``getScanStatus``, ``getUser``, ``stream`` and
``download`` (the original file, whole or one range - no conversion),
``getCoverArt`` (server_music's cover, made smaller as asked), ``scrobble``
(ok, nothing kept); ``getPlaylists``, ``getStarred2`` and ``getGenres`` an
empty list - a key has none. Anything else: error 0.
"""
from __future__ import annotations

import json
import random
import re
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import parse_qsl

from .. import __version__
from ..core import home_gate, music, num, palette_match
from ..core.log import log
from . import server_library as sl
from . import server_music

PREFIX = "/rest/"
#: The Subsonic REST version answered, and the OpenSubsonic extensions.
VERSION = "1.16.1"
EXTENSIONS = (("apiKeyAuthentication", 1), ("formPost", 1))
_NAME = re.compile(r"([A-Za-z0-9]{1,40})(?:\.view)?")
#: What a request may be: the query and a form body together.
QUERY_MAX = 4096
FIELDS = 32
VALUE_MAX = 256
#: Each address's requests (a second, and at once), and every address's;
#: the covers' own - a grid of albums comes at once.
RATE, BURST, TOTAL_RATE, TOTAL_BURST = 10.0, 60.0, 60.0, 360.0
COVER_RATE, COVER_BURST, COVER_TOTAL_RATE, COVER_TOTAL_BURST = 40.0, 400.0, 120.0, 1200.0
#: Rows a list answers at most, and by default.
COUNT_MAX = 500
OFFSET_MAX = 1_000_000
#: The sides a cover is made at (a size asked goes up to the next) and how
#: many made smaller are kept.
SIDES = (64, 128, 256, 400, sl.POSTER_SIDE)
COVERS_KEPT = 200
#: Subsonic's error codes (OpenSubsonic's 42 to 44 with API keys).
GENERIC, MISSING, MECHANISM, CONFLICT, BAD_KEY, NOT_FOUND = 0, 10, 42, 43, 44, 70
#: The one music folder.
FOLDER_ID = 1

Row = dict[str, Any]


class Refused(Exception):
    """A request not taken before Subsonic's own answer: status and words."""

    def __init__(self, status: int, words: str, extra: dict[str, str] | None = None) -> None:
        super().__init__(words)
        self.status, self.words, self.extra = status, words, extra or {}


class Failed(Exception):
    """A Subsonic error: its code and message, in Subsonic's envelope."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def is_subsonic(path: str) -> bool:
    return path.startswith(PREFIX)


def read_params(text: str) -> dict[str, str]:
    """A query (and a form body after it) as read here: at most FIELDS
    fields, each name once - the first -, a name cut to 32 characters and
    a value to VALUE_MAX. Refused 414 or 400 for one that does not read."""
    if len(text) > QUERY_MAX:
        raise Refused(414, "the address is too long")
    try:
        pairs = parse_qsl(text, keep_blank_values=True, max_num_fields=FIELDS, errors="strict")
    except (ValueError, UnicodeDecodeError) as e:
        raise Refused(400, "the query does not read") from e
    out: dict[str, str] = {}
    for k, v in pairs:
        out.setdefault(k[:32], v[:VALUE_MAX])
    return out


def method_of(path: str) -> str | None:
    """The method a ``/rest/<name>[.view]`` names; None for anything else."""
    m = _NAME.fullmatch(path[len(PREFIX):]) if path.startswith(PREFIX) else None
    return m.group(1) if m else None


def count(q: dict[str, str], name: str, default: int, most: int = COUNT_MAX) -> int:
    """A count or offset asked: a whole number from 0, at most *most*."""
    return min(num.whole(q.get(name), default, lo=0, hi=10 ** 12), most)


# -- the answer, as JSON or XML ------------------------------------------------------------

#: What XML 1.0 cannot hold at all.
_NOT_XML = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
_ESCAPES = {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&apos;",
            "\t": "&#9;", "\n": "&#10;", "\r": "&#13;"}


def _xml(value: Any) -> str:
    """*value* as XML's text or an attribute's value: true/false, a number,
    or words escaped with what XML cannot hold left out."""
    if isinstance(value, bool):
        return "true" if value else "false"
    text = _NOT_XML.sub("", str(value))
    return "".join(_ESCAPES.get(ch, ch) for ch in text)


def _element(out: list[str], name: str, node: Row, extra: str = "") -> None:
    """*node* as element *name*: its words and numbers attributes, a dict a
    child, a list one child each (a number or words its text)."""
    attrs, kids = [], []
    for k, v in node.items():
        if isinstance(v, dict):
            kids.append((k, v))
        elif isinstance(v, list):
            kids.extend((k, x) for x in v)
        elif v is not None:
            attrs.append(f' {k}="{_xml(v)}"')
    out.append(f"<{name}{extra}{''.join(attrs)}")
    if not kids:
        out.append("/>")
        return
    out.append(">")
    for k, v in kids:
        if isinstance(v, dict):
            _element(out, k, v)
        else:
            out.append(f"<{k}>{_xml(v)}</{k}>")
    out.append(f"</{name}>")


def envelope(payload: Row, error: tuple[int, str] | None = None) -> Row:
    """The ``subsonic-response`` around *payload* (or an error)."""
    root: Row = {"status": "failed" if error else "ok", "version": VERSION,
                 "type": "dopeIPTV", "serverVersion": __version__, "openSubsonic": True}
    if error:
        root["error"] = {"code": error[0], "message": error[1]}
    root.update(payload)
    return root


def render(root: Row, form: str) -> tuple[bytes, str]:
    """(the body, its type) as ``f`` asks: ``json``, else XML."""
    if form == "json":
        body = json.dumps({"subsonic-response": _no_none(root)}, ensure_ascii=False)
        return body.encode("utf-8", "replace"), "application/json; charset=utf-8"
    out = ['<?xml version="1.0" encoding="UTF-8"?>']
    _element(out, "subsonic-response", root, ' xmlns="http://subsonic.org/restapi"')
    return "".join(out).encode("utf-8", "replace"), "text/xml; charset=utf-8"


def _no_none(node: Any) -> Any:
    """*node* without the values it has none of (XML leaves them out too)."""
    if isinstance(node, dict):
        return {k: _no_none(v) for k, v in node.items() if v is not None}
    if isinstance(node, list):
        return [_no_none(v) for v in node]
    return node


# -- the catalogue, as Subsonic names it -----------------------------------------------------

class Catalog:
    """One music catalogue (server_music.Index) as Subsonic lists it: an
    album's songs and an artist's albums in the catalogue's own order."""

    def __init__(self, index: Any) -> None:
        self.index = index
        self.songs_of: dict[str, list[str]] = {}
        self.albums_of: dict[str, list[str]] = {}
        for t in index.rows["tracks"].values():
            self.songs_of.setdefault(t["album_id"], []).append(t["id"])
        for a in index.rows["albums"].values():
            self.albums_of.setdefault(a["artist_id"], []).append(a["id"])

    def artist_name(self, aid: str) -> str:
        from ..i18n import tr
        row = self.index.rows["artists"].get(aid) or {}
        if row.get("name"):
            return str(row["name"])
        return tr("music_various") if aid == self.index.various else tr("music_unknown_artist")

    def artist(self, row: Row) -> Row:
        albums = self.albums_of.get(row["id"], [])
        return {"id": row["id"], "name": self.artist_name(row["id"]),
                "albumCount": len(albums), "coverArt": albums[0] if albums else None}

    def album(self, row: Row) -> Row:
        added = self.index.added.get(row["id"], 0)
        return {"id": row["id"], "name": row["title"], "artist": self.artist_name(row["artist_id"]),
                "artistId": row["artist_id"], "coverArt": row["id"],
                "songCount": row["tracks"], "duration": int(row["duration"] or 0),
                "year": row["year"] or None, "created": _when(added) if added else None}

    def song(self, row: Row) -> Row:
        fmt = str(row["format"])
        return {"id": row["id"], "parent": row["album_id"], "isDir": False,
                "title": row["title"], "album": row["album"],
                "artist": row["artist"] or self.artist_name(row["artist_id"]),
                "track": row["track"] or None, "discNumber": row["disc"],
                "year": row["year"] or None, "coverArt": row["album_id"],
                "size": self.index.sizes.get(row["id"]) or None,
                "contentType": server_music.mime("." + fmt), "suffix": fmt,
                "duration": int(row["duration"] or 0), "albumId": row["album_id"],
                "artistId": row["artist_id"], "type": "music", "mediaType": "song",
                "isVideo": False}

    def songs(self, ids: list[str]) -> list[Row]:
        rows = self.index.rows["tracks"]
        return [self.song(rows[i]) for i in ids if i in rows]

    def cover_song(self, ident: str) -> str | None:
        """The song whose cover stands for *ident* (a song, an album, an artist)."""
        if ident in self.index.files:
            return ident
        for aid in [ident, *self.albums_of.get(ident, [])]:
            if self.songs_of.get(aid):
                return self.songs_of[aid][0]
        return None


def _when(t: int) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _matches(words: list[str], sign: str, *texts: str) -> bool:
    if not words:
        return any(sign in music.signs(t) for t in texts)
    hay = palette_match.fold(" ".join(texts))
    return all(w in hay for w in words)


def _letter(name: str) -> str:
    key = music.sort_key(name)[:1].upper()
    return key if key.isalpha() else "#"


# -- the output --------------------------------------------------------------------------------

class Output:
    """The Subsonic output of one HomeServer: its budgets, its catalogue as
    Subsonic lists it, the covers made smaller."""

    def __init__(self) -> None:
        self.rate = home_gate.RateLimiter(rate=RATE, burst=BURST, total_rate=TOTAL_RATE,
                                          total_burst=TOTAL_BURST, spare=home_gate.this_computer)
        self.covers = home_gate.RateLimiter(rate=COVER_RATE, burst=COVER_BURST,
                                            total_rate=COVER_TOTAL_RATE,
                                            total_burst=COVER_TOTAL_BURST,
                                            spare=home_gate.this_computer)
        self._lock = threading.Lock()
        self._catalog: Catalog | None = None
        self._kept: OrderedDict[tuple[str, int], bytes] = OrderedDict()

    def catalog(self, index: Any) -> Catalog:
        with self._lock:
            if self._catalog is None or self._catalog.index is not index:
                self._catalog = Catalog(index)
            return self._catalog

    def cover(self, key: tuple[str, int], make: Callable[[], bytes | None]) -> bytes | None:
        with self._lock:
            if key in self._kept:
                self._kept.move_to_end(key)
                return self._kept[key]
        data = make()
        if data:
            with self._lock:
                self._kept[key] = data
                while len(self._kept) > COVERS_KEPT:
                    self._kept.popitem(last=False)
        return data


_OUTPUTS_LOCK = threading.Lock()


def output_of(server: Any) -> Output:
    with _OUTPUTS_LOCK:
        got = getattr(server, "_subsonic", None)
        if not isinstance(got, Output):
            got = server._subsonic = Output()
        return got


def shared(api: Any) -> bool:
    """Whether the server shares music now: its library on, songs shared."""
    return api is not None and sl.shelf_of(api) is not None and server_music.enabled(api)


class _Ask:
    """One request's parts, for the methods below."""

    def __init__(self, handler: Any, server: Any, q: dict[str, str], method: str,
                 dev: Any = None) -> None:
        self.handler, self.server, self.api, self.q, self.method = (
            handler, server, server.api, q, method)
        self.dev = dev
        shelf = sl.shelf_of(self.api)
        if shelf is None:
            raise Failed(NOT_FOUND, "no music is shared")
        self.shelf, self.snap = shelf, shelf.snapshot()
        index = self.snap.music or server_music.Index(shelf.ids, [])
        self.cat = output_of(server).catalog(index)
        self.rows = index.rows

    def need(self, name: str) -> str:
        value = self.q.get(name, "")
        if not value:
            raise Failed(MISSING, f"required parameter {name} is missing")
        return value

    def row(self, kind: str) -> Row:
        got = self.rows[kind].get(self.need("id"))
        if got is None:
            raise Failed(NOT_FOUND, "not found")
        return got

    def folder_ok(self) -> bool:
        """``musicFolderId`` names the one folder there is, or none."""
        given = self.q.get("musicFolderId")
        return not given or given == str(FOLDER_ID)


def _artists(a: _Ask, brief: bool) -> list[Row]:
    groups: dict[str, list[Row]] = {}
    for row in a.rows["artists"].values() if a.folder_ok() else ():
        out = a.cat.artist(row)
        if brief:
            out = {"id": out["id"], "name": out["name"]}
        groups.setdefault(_letter(out["name"]), []).append(out)
    return [{"name": k, "artist": groups[k]} for k in sorted(groups, key=lambda x: (x == "#", x))]


def _album_list(a: _Ask) -> list[Row]:
    kind = a.need("type")
    rows = list(a.rows["albums"].values()) if a.folder_ok() else []
    if kind == "alphabeticalByName":
        rows.sort(key=lambda r: music.sort_key(r["title"]))
    elif kind == "newest":
        rows.sort(key=lambda r: -a.cat.index.added.get(r["id"], 0))
    elif kind == "random":
        random.shuffle(rows)
    elif kind == "byYear":
        lo = num.whole(a.q.get("fromYear"), 0, lo=0, hi=9999)
        hi = num.whole(a.q.get("toYear"), 9999, lo=0, hi=9999)
        rows = [r for r in rows if min(lo, hi) <= (r["year"] or -1) <= max(lo, hi)]
        rows.sort(key=lambda r: r["year"], reverse=lo > hi)
    elif kind in ("frequent", "recent", "starred", "highest", "byGenre"):
        rows = []                       # a key plays, rates and stars nothing here
    elif kind != "alphabeticalByArtist":
        raise Failed(GENERIC, "unknown type of album list")
    start = count(a.q, "offset", 0, OFFSET_MAX)
    return [a.cat.album(r) for r in rows[start:start + count(a.q, "size", 10)]]


def _search(a: _Ask) -> Row:
    words = palette_match.words(a.q.get("query", ""))
    # An app asks for everything with nothing, or with a pair of quotes; signs
    # alone are a name ("¥$").
    sign = music.signs(a.q.get("query", "").strip('" '))
    ok = a.folder_ok()

    def page(kind: str, rows: list[Row], texts: Callable[[Row], tuple[str, ...]]) -> list[Row]:
        hits = [r for r in rows if ok and _matches(words, sign, *texts(r))]
        start = count(a.q, kind + "Offset", 0, OFFSET_MAX)
        return hits[start:start + count(a.q, kind + "Count", 20)]

    artists = page("artist", list(a.rows["artists"].values()),
                   lambda r: (a.cat.artist_name(r["id"]),))
    albums = page("album", list(a.rows["albums"].values()), lambda r: (r["title"], r["artist"]))
    songs = page("song", list(a.rows["tracks"].values()),
                 lambda r: (r["title"], r["artist"], r["album"]))
    return {"artist": [a.cat.artist(r) for r in artists],
            "album": [a.cat.album(r) for r in albums],
            "song": [a.cat.song(r) for r in songs]}


def _directory(a: _Ask) -> Row:
    ident = a.need("id")
    if ident in a.rows["albums"]:
        album = a.rows["albums"][ident]
        return {"id": ident, "parent": album["artist_id"], "name": album["title"],
                "child": a.cat.songs(a.cat.songs_of.get(ident, []))}
    if ident not in a.rows["artists"]:
        raise Failed(NOT_FOUND, "not found")
    kids = []
    for aid in a.cat.albums_of.get(ident, []):
        r = a.rows["albums"][aid]
        kids.append({"id": aid, "parent": ident, "isDir": True, "title": r["title"],
                     "album": r["title"], "artist": a.cat.artist_name(ident),
                     "year": r["year"] or None, "coverArt": aid})
    return {"id": ident, "name": a.cat.artist_name(ident), "child": kids}


def _payload(a: _Ask, name: str) -> Row:
    """What method *name* answers (its payload), or Failed."""
    q, cat, rows = a.q, a.cat, a.rows
    if name in ("ping", "scrobble"):
        return {}
    if name == "getLicense":
        return {"license": {"valid": True}}
    if name == "getMusicFolders":
        return {"musicFolders": {"musicFolder": [{"id": FOLDER_ID, "name": "Music"}]}}
    if name == "getArtists":
        return {"artists": {"ignoredArticles": "The", "index": _artists(a, False)}}
    if name == "getIndexes":
        return {"indexes": {"lastModified": 0, "ignoredArticles": "The",
                            "index": _artists(a, True)}}
    if name == "getArtist":
        row = a.row("artists")
        return {"artist": {**cat.artist(row), "album": [
            cat.album(rows["albums"][i]) for i in cat.albums_of.get(row["id"], [])]}}
    if name == "getAlbum":
        row = a.row("albums")
        return {"album": {**cat.album(row), "song": cat.songs(cat.songs_of.get(row["id"], []))}}
    if name == "getSong":
        return {"song": cat.song(a.row("tracks"))}
    if name == "getMusicDirectory":
        return {"directory": _directory(a)}
    if name == "getAlbumList2":
        return {"albumList2": {"album": _album_list(a)}}
    if name == "getRandomSongs":
        ids = list(rows["tracks"]) if a.folder_ok() else []
        picked = random.sample(ids, min(len(ids), count(q, "size", 10)))
        return {"randomSongs": {"song": cat.songs(picked)}}
    if name == "search3":
        return {"searchResult3": _search(a)}
    if name == "getScanStatus":
        walking = bool(a.shelf.music_status(a.snap)["walking"])
        return {"scanStatus": {"scanning": walking, "count": len(rows["tracks"])}}
    if name == "getUser":
        roles = dict.fromkeys(("adminRole", "settingsRole", "uploadRole", "playlistRole",
                               "coverArtRole", "commentRole", "podcastRole", "jukeboxRole",
                               "shareRole", "videoConversionRole", "scrobblingEnabled"), False)
        return {"user": {"username": a.dev.name, **roles, "streamRole": True,
                         "downloadRole": True, "folder": [FOLDER_ID]}}
    if name in ("getPlaylists", "getStarred2", "getGenres"):
        key = {"getPlaylists": "playlists", "getStarred2": "starred2", "getGenres": "genres"}
        return {key[name]: {}}
    raise Failed(GENERIC, "not supported by this server")


# -- a request ---------------------------------------------------------------------------------

def _key(handler: Any, server: Any, q: dict[str, str], who: str) -> Any:
    """The music app whose key the request brings - or Failed: the old
    login never taken (42; 43 beside a key or ``u``), a wrong key counted
    towards the lock-out (44)."""
    if any(k in q for k in ("p", "t", "s")):
        raise Failed(CONFLICT if "apiKey" in q else MECHANISM,
                     "sign in with an API key made on the server's page")
    if "apiKey" not in q:
        raise Failed(MISSING, "required parameter apiKey is missing")
    if "u" in q:
        raise Failed(CONFLICT, "an API key is sent without u")
    dev = server.api.store.by_key(q["apiKey"])
    if dev is None:
        home_gate.wrong_token(server.limiter, who, handler.headers,
                              here=home_gate.this_computer(who),
                              said="server: an address on the network kept guessing a music "
                                   "app's key")
        time.sleep(0.25)
        raise Failed(BAD_KEY, "the API key is not this server's")
    server.api.store.saw(dev.id)
    return dev


def _file(a: _Ask) -> None:
    """``stream`` / ``download``: the song's own file, whole or one range,
    ended once its key is revoked or its music no longer shared."""
    from . import server_rec
    from .server_api import ApiError
    row = a.row("tracks")
    try:
        it = server_music._item(a.snap, row["id"])      # inside its folder, never a link
    except ApiError:
        raise Failed(NOT_FOUND, "not found") from None
    server, api, dev, fid = a.server, a.api, a.dev, it.fid

    def alive() -> bool:
        if server.api is not api or not shared(api):
            return False
        now = api.store.get(dev.id)
        shelf = sl.shelf_of(api)
        return (now is not None and now.token_sha256 == dev.token_sha256 and shelf is not None
                and shelf.snapshot().folder(fid) is not None)
    if a.method != "HEAD":
        log.info("server: a music app plays a song")
    a.handler._idle_limit(30.0)
    try:
        with server.media_traffic.reading(a.handler, dev, "library"):
            server_rec.serve_file(a.handler, it, a.method == "HEAD",
                                  ctype=server_music.mime(it.ext), mark=str(server.mark),
                                  alive=alive)
    except ApiError:
        raise Failed(NOT_FOUND, "not found") from None


def _cover(a: _Ask) -> None:
    """``getCoverArt``: a song's, an album's or an artist's cover as a JPEG,
    at the next of SIDES to the ``size`` asked."""
    from . import server_lineup
    from .server_api import ApiError
    from .server_xtream_vod import send_picture
    iid = a.cat.cover_song(a.need("id"))
    asked = num.whole(a.q.get("size"), sl.POSTER_SIDE, lo=1, hi=100_000)
    side = next((s for s in SIDES if s >= asked), sl.POSTER_SIDE)
    data = None
    if iid is not None:
        try:
            it = server_music._item(a.snap, iid)
        except ApiError:
            it = None

        def make() -> bytes | None:
            got = server_music.cover_bytes(a.api, a.shelf, a.snap, it) if it else None
            if got and side < sl.POSTER_SIDE:
                got = server_lineup.to_picture(got, side, "JPEG")
            return got
        data = output_of(a.server).cover((iid, side), make) if it is not None else None
    if not data:
        raise Failed(NOT_FOUND, "no cover")
    send_picture(a.handler, a.server, data, a.method)


def _form_body(handler: Any) -> str:
    """A form body (OpenSubsonic's formPost): urlencoded, at most QUERY_MAX."""
    kind = (handler.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    length = num.digits(handler.headers.get("Content-Length") or "0", 9)
    if kind != "application/x-www-form-urlencoded":
        raise Refused(415, "a form body (application/x-www-form-urlencoded)")
    if length is None or length > QUERY_MAX:
        raise Refused(413, "the body is too long")
    handler._idle_limit(30.0)
    try:
        return handler.rfile.read(length).decode("utf-8") if length else ""
    except UnicodeDecodeError as e:
        raise Refused(400, "the body does not read") from e


def serve(handler: Any, server: Any, path: str, method: str, raw_query: str, who: str) -> None:
    """One request of the Subsonic output, from services/home_server.py's
    handler (home addresses only, a shut-out address refused, before)."""
    form = "xml"
    try:
        if server.api is None:
            raise Refused(503, "the server's API is off - its keys with it", {"Retry-After": "60"})
        if not shared(server.api):
            raise Refused(404, "not found")
        if method not in ("GET", "HEAD", "POST"):
            raise Refused(405, "use GET or POST", {"Allow": "GET, HEAD, POST"})
        if home_gate.cross_site(handler.headers):
            raise Refused(403, "not for a web page")
        if not home_gate.host_ok(handler.headers.get("Host")):
            server.refused_name(handler.headers.get("Host"))
            raise Refused(403, "ask the server by this computer's address")
        name = method_of(path)
        out = output_of(server)
        budget = out.covers if name == "getCoverArt" else out.rate
        if not budget.allow(who):
            raise Refused(429, "asked too often - try again in a moment", {"Retry-After": "5"})
        if name is None:
            raise Refused(404, "not found")
        text = raw_query
        if method == "POST":
            text = "&".join(t for t in (raw_query, _form_body(handler)) if t)
        q = read_params(text)
        form = "json" if q.get("f") == "json" else "xml"
        if name == "getOpenSubsonicExtensions":
            payload: Row = {"openSubsonicExtensions": [
                {"name": n, "versions": [v]} for n, v in EXTENSIONS]}
        else:
            ask = _Ask(handler, server, q, method, _key(handler, server, q, who))
            if name in ("stream", "download"):
                _file(ask)
                return
            if name == "getCoverArt":
                _cover(ask)
                return
            payload = _payload(ask, name)
        body, ctype = render(envelope(payload), form)
    except Refused as r:
        handler._text(r.status, r.words, r.extra)
        return
    except Failed as f:
        body, ctype = render(envelope({}, (f.code, f.message)), form)
    handler._send(200, body, ctype)
