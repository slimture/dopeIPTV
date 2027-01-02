"""Opt-in Music on the paired server (server-api.md §20).

Use the shared folder walk, scoped ids and existing file/HLS delivery.
No player control, IPTV session or viewing history.
"""
from __future__ import annotations

import json
import mimetypes
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Any

from ..core import app_folders, audiotags, music, music_lists, palette_match, profiles, whole_listing
from ..core.recording import _inside
from . import server_library as sl
from .server_api import ApiError, make_cursor, page_limit, read_cursor, version_of

SORTS = {"artists": ("name", "name_desc"), "playlists": ("name", "name_desc"),
         "albums": ("artist", "name", "name_desc", "newest", "oldest"),
         "tracks": ("artist", "name", "name_desc", "newest", "oldest", "album", "longest", "track")}
Row = dict[str, Any]
#: The tags a share's reading has come to are kept this often.
KEEP_S = 60.0


def enabled(api: Any) -> bool:
    with api.store.lock:
        return str(api.store.settings.value(sl.K_MUSIC, "false")) == "true"


def mime(ext: str) -> str:
    types = {".flac": "audio/flac", ".mp3": "audio/mpeg", ".m4a": "audio/mp4",
             ".aac": "audio/aac", ".aiff": "audio/aiff", ".wav": "audio/wav",
             ".opus": "audio/ogg", ".ogg": "audio/ogg"}
    return types.get(ext) or mimetypes.types_map.get(ext) or "application/octet-stream"


def scan(shelf: sl.Shelf, folder: sl.Folder, state: Row,
         before: whole_listing.Place | None = None) -> list[tuple[music.Track, sl.Item]] | None:
    """The songs the walk *state* of *folder* found, their tags read where the
    files are others; None where it was given up - the server stops, music or
    the folder no longer shared. *before*: where the folder was as the walk
    began (core/whole_listing.py)."""
    # A separate tag index per share. Only today's walk can supply paths,
    # artwork, or authority to serve a file. Never publish from the cache.
    base = app_folders.cache()
    cache = os.path.join(base, "meta", f"music_{folder.fid}.json") if base else ""
    previous = music.load(cache, limit=sl.MAX_LIMITS[sl.K_TRACK_LIMIT])[0] if cache else []
    known = {t.path: t for t in previous}
    found: list[tuple[music.Track, sl.Item]] = []
    total = len(state["audio_paths"])
    kept_at = time.monotonic()

    def read_one(path: str) -> music.Track | None:
        if not _inside(folder.path, path):
            return None
        try:
            st = os.stat(path, follow_symlinks=False)
        except OSError as e:
            shelf.lost(folder, path, e)
            return None
        song = known.get(path)
        if song is not None and song.size == st.st_size and song.mtime == st.st_mtime_ns:
            return song
        data = audiotags.probe(path)
        tags = dict(data.tags)
        # A disc folder at the root of a share must not disclose its parent.
        if not tags.get("album") and os.path.normcase(music.album_folder(path)) == os.path.normcase(
                os.path.dirname(folder.path)):
            tags["album"] = folder.name
        return music.track_of(path, tags, data.length, st.st_size, st.st_mtime_ns)

    def given_up() -> bool:
        return shelf._stop.is_set() or shelf.api is not None and (
            shelf.dropped(folder) or shelf._wake.is_set() and not enabled(shelf.api))

    # A few at once: on a share nearly all the time is spent waiting for each.
    readers = ThreadPoolExecutor(music.READERS, "server music")
    paths = state["audio_paths"]
    for read, (path, song) in enumerate(zip(paths, readers.map(read_one, paths), strict=True), 1):
        shelf.music_step(read, total)
        if cache and time.monotonic() - kept_at > KEEP_S:
            # What a large share's first reading has come to, for the next
            # start: tags alone, checked against the files again there.
            read_now = {song.path for song, _ in found}
            music.save(cache, [song for song, _ in found]
                       + [t for t in previous if t.path not in read_now])
            kept_at = time.monotonic()
        if given_up():
            readers.shutdown(wait=False, cancel_futures=True)
            return None
        if song is None:
            continue
        picture = state.get("dircover", {}).get(os.path.dirname(path), "")
        iid = shelf.ids.of("t_", sl.path_key(path))
        found.append((song, sl.Item(iid, path, folder.fid, "song", sl._words(song.title),
                                    picture=picture)))
    readers.shutdown(wait=False)
    shelf.music_step(total, total)
    if before is not None:
        shelf.whole(folder, before, set(paths))
    if cache and not shelf._stop.is_set():
        tracks = [t for t, _ in found]
        if shelf._unseen.get(folder.fid):
            # Songs in a folder that did not answer keep their tags.
            read_now = {t.path for t in tracks}
            tracks += [t for t in previous if t.path not in read_now
                       and shelf._unseen_in(folder.fid, t.path)]
        if tracks != previous:
            music.save(cache, tracks)
    return found


def kept(shelf: sl.Shelf, folder: sl.Folder, rows: list[Any]) -> list[tuple[music.Track, sl.Item]]:
    """The songs the last run found in *folder* (core/library_kept.py), with
    the tags kept of them: given until this one has read it. The disk is not
    asked; a song is opened only after ``_item``'s own check."""
    base = app_folders.cache()
    tags = music.load(os.path.join(base, "meta", f"music_{folder.fid}.json"),
                      limit=sl.MAX_LIMITS[sl.K_TRACK_LIMIT])[0] if base else []
    known = {t.path: t for t in tags}
    out: list[tuple[music.Track, sl.Item]] = []
    for row in rows:
        if not isinstance(row, list) or len(row) != 2:
            continue
        path = sl._kept_path(folder, row[0])
        song = known.get(path) if path else None
        if song is not None:
            out.append((song, sl.Item(shelf.ids.of("t_", sl.path_key(path)), path, folder.fid, "song",
                                      sl._words(song.title), picture=sl._kept_path(folder, row[1]))))
    return out


def _cover(iid: str) -> str:
    return f"/api/v1/music/tracks/{iid}/cover"


class Index:
    """One immutable catalogue per library snapshot. No file names in ids."""

    def __init__(self, ids: sl.LibIds, songs: list[tuple[music.Track, sl.Item]]) -> None:
        self.files = {it.iid: it for _, it in songs}
        self.by_local = {music_lists.song_id(it.path): it.iid for it in self.files.values()}
        self.rows: dict[str, dict[str, Row]] = {k: {} for k in SORTS}
        #: What services/server_subsonic.py tells beside the rows: an album's
        #: newest file's time (s), a song's size, the Various artists' id.
        self.added: dict[str, int] = {}
        self.sizes: dict[str, int] = {}
        self.various = ""
        tracks = {it.iid: t for t, it in songs}
        library = music.Library(tracks.values())
        for person in library.artists:
            artist = ids.of("ar_", person.key)
            name = "" if person.name == music.VARIOUS else sl._words(person.name)
            if person.name == music.VARIOUS:
                self.various = artist
            cover = ""
            for album in person.albums:
                aid = ids.of("al_", album.key)
                album_cover = ""
                for t in album.tracks:
                    iid = self.by_local[music_lists.song_id(t.path)]
                    it = self.files[iid]
                    album_cover = album_cover or _cover(iid)
                    self.sizes[iid] = int(t.size or 0)
                    self.added[aid] = max(self.added.get(aid, 0), int(t.mtime or 0) // 10 ** 9)
                    self.rows["tracks"][iid] = {
                        "id": iid, "title": it.title, "artist": sl._words(t.artist) or name,
                        "artist_id": artist, "album": sl._words(album.title), "album_id": aid,
                        "disc": t.disc or 1, "track": t.track, "year": int(t.year or 0),
                        "duration": t.length or 0, "size": self.sizes[iid],
                        "format": it.ext[1:], "cover": _cover(iid)}
                cover = cover or album_cover
                sizes = [int(t.size or 0) for t in album.tracks]
                self.rows["albums"][aid] = {
                    "id": aid, "title": sl._words(album.title), "artist": name, "artist_id": artist,
                    "tracks": len(album.tracks), "year": int(album.year or 0),
                    "duration": album.length,
                    # Never one that is too small: an app asks before it keeps it.
                    "size": sum(sizes) if all(sizes) else 0, "cover": album_cover}
            self.rows["artists"][artist] = {
                "id": artist, "name": name, "albums": len(person.albums), "tracks": person.tracks, "cover": cover}


def _need(api: Any, dev: Any) -> tuple[sl.Shelf, sl.Snapshot]:
    if not dev or dev.kids or not dev.may("watch") or not enabled(api):
        raise ApiError(404, "not_found", "music is not shared")
    shelf, snap, _ = sl._need(api, dev)
    if snap.music is None:
        # The settings switch is already visible to /info. The worker may
        # still be finishing a video scan before it sees the new setting.
        snap = replace(snap, walking=True, music=Index(shelf.ids, []))
    return shelf, snap


def item(api: Any, dev: Any, iid: str) -> sl.Item:
    _, snap = _need(api, dev)
    return _item(snap, iid)


def _item(snap: sl.Snapshot, iid: str) -> sl.Item:
    it = snap.music.files.get(iid)
    folder = snap.folder(it.fid) if it else None
    if not it or not folder or not _inside(folder.path, it.path):
        raise ApiError(404, "not_found", "no such song")
    return it


def _still_yours(h: Any, dev: Any, iid: str) -> Any:
    """Whether the device reading song *iid* may still read it: its token
    not revoked or replaced, music still shared and the song still one it
    sees - as a library file's read (server_library.still_yours)."""
    api = h.api
    token, who = str(getattr(h, "_token_now", "") or ""), str(h.client_address[0])

    def alive() -> bool:
        if not api.holds(dev, token, who):
            return False
        now = dev if getattr(dev, "local", False) else api.store.get(dev.id)
        if now is None:
            return False
        try:
            item(api, now, iid)
        except Exception:  # noqa: BLE001 - not its to read any more
            return False
        return True
    return alive


def _lists(ids: sl.LibIds, index: Index, pid: str,
           data: dict[str, list[str]]) -> tuple[dict[str, Row], dict[str, list[str]]]:
    rows: dict[str, Row] = {}
    tracks: dict[str, list[str]] = {}
    for name, keys in data.items():
        if not all(key in index.by_local for key in keys):
            continue
        lid = ids.of("ml_", pid + "\0" + name)
        songs = [index.by_local[k] for k in keys]
        rows[lid] = {"id": lid, "name": name, "tracks": len(keys), "revision": version_of([lid, *songs]),
                     "cover": _cover(songs[0]) if songs else None}
        tracks[lid] = songs
    return rows, tracks


def playlists(shelf: sl.Shelf, index: Index, dev: Any, method: str = "GET",
              lid: str = "", body: Any = None) -> Any:
    from .server_continue import _must_viewer
    api = shelf.api
    profile = _must_viewer(api, dev)
    key = profiles.stored_key(music_lists.LISTS, profile.id)
    stars_key = profiles.stored_key(music_lists.STARS, profile.id)
    legacy = music_lists.LEGACY_STARS
    with api.store.lock, music_lists.LOCK:
        settings = profiles.raw(api.store.settings)
        data = music_lists.read(settings.value(key, "{}"))
        stars = music_lists.favorites(settings.value(stars_key, "[]"), data)
        # Older phones use Star as their favorites endpoint. Give them the
        # same visible songs and revision, without rewriting anything on GET.
        visible = dict(data)
        if legacy in data:
            visible[legacy] = [t for t in stars if t in index.by_local]
        rows, songs = _lists(shelf.ids, index, profile.id, visible)
        if method == "GET":
            return rows, songs
        if not isinstance(body, dict):
            raise ApiError(422, "invalid", "a playlist is a JSON object")
        old = ""
        if lid:
            if lid not in rows:
                raise ApiError(404, "not_found", "no such playlist")
            if body.get("revision") != rows[lid]["revision"]:
                raise ApiError(409, "changed", "read the playlist again")
            old = rows[lid]["name"]
            del data[old]
        result: Row = {"deleted": lid}
        # Deleting or renaming an old playlist leaves its favorites intact,
        # including songs on disks that are no longer shared.
        next_stars = stars if old == legacy else None
        if method != "DELETE":
            name = sl._words(body.get("name"), 101)
            tracks = body.get("tracks")
            if (not name or len(name) > 100 or not isinstance(tracks, list)
                    or len(tracks) > 2000 or not all(isinstance(t, str) for t in tracks)
                    or len(set(tracks)) != len(tracks)):
                raise ApiError(422, "invalid", "a name and up to 2000 distinct tracks")
            if not all(t in index.files for t in tracks):
                raise ApiError(404, "not_found", "no such song")
            if any(k.casefold() == name.casefold() for k in data):
                raise ApiError(409, "exists", "choose another name")
            data[name] = [music_lists.song_id(index.files[t].path) for t in tracks]
            if name == legacy:
                # Only a revision-checked replacement may remove a star.
                # Never remove a song outside this phone's current library.
                keep = [t for t in stars if old != legacy or t not in index.by_local]
                next_stars = list(dict.fromkeys(data[name] + keep))
                data[name] = [t for t in next_stars if t in index.by_local]
            new, _ = _lists(shelf.ids, index, profile.id, {name: data[name]})
            result = next(iter(new.values()))
        if next_stars is not None and len(next_stars) > music_lists.STARS_MAX:
            raise ApiError(413, "too_large", "too many favorites")
        raw = json.dumps(data, ensure_ascii=False)
        if method != "DELETE" and (len(data) > 500 or len(raw.encode()) > 4 << 20):
            raise ApiError(413, "too_large", "too many playlists")
        settings.setValue(key, raw)
        if next_stars is not None:
            settings.setValue(stars_key, json.dumps(next_stars))
        settings.sync()
        return result


def listing(shelf: sl.Shelf, snap: sl.Snapshot, dev: Any, kind: str, q: dict[str, str]) -> Row:
    index: Index = snap.music
    allowed = {"artist"} if kind == "albums" else (
        {"artist", "album", "playlist"} if kind == "tracks" else set())
    filters = set(q) - {"q", "sort", "limit", "cursor"}
    if not filters <= allowed or len(filters) > 1:
        raise ApiError(422, "invalid", "choose one filter")
    mode = next(iter(filters), "")
    wanted = q.get(mode, "")
    order = q.get("sort", "" if mode == "playlist" else (
        "track" if mode == "album" else SORTS[kind][0]))
    rows = list(index.rows[kind].values())
    revision = ""
    if kind == "playlists" or mode == "playlist":
        lists, songs = playlists(shelf, index, dev)
        if mode:
            if wanted not in songs:
                raise ApiError(404, "not_found", "no such playlist")
            rows = [index.rows[kind][iid] for iid in songs[wanted]]
            revision = lists[wanted]["revision"]
        else:
            rows = list(lists.values())
            revision = version_of([r["revision"] for r in rows])
    elif mode:
        if wanted not in index.rows[mode + "s"]:
            raise ApiError(404, "not_found", "no such album or artist")
        rows = [r for r in rows if r[mode + "_id"] == wanted]
    words = palette_match.words(q.get("q", ""))
    if words:
        def matches(row: Row) -> bool:
            text = palette_match.fold(" ".join(row.get(k, "") for k in
                                                ("title", "name", "artist", "album")))
            return all(w in text for w in words)
        rows = [r for r in rows if matches(r)]
    elif music.signs(q.get("q", "")):
        # Nothing but signs: "¥$" is an artist.
        words = [music.signs(q.get("q", ""))]
        rows = [r for r in rows if any(words[0] in music.signs(r.get(k, "")) for k in
                                       ("title", "name", "artist", "album"))]
    if order not in SORTS[kind] and not (mode == "playlist" and not order):
        raise ApiError(422, "invalid", "unknown music order")
    if order in ("name", "name_desc"):
        rows.sort(key=lambda r: music.sort_key(str(r.get("name", r.get("title", "")))),
                  reverse=order == "name_desc")
    elif order in ("newest", "oldest"):
        rows.sort(key=lambda r: (not r["year"], -r["year"] if order == "newest" else r["year"]))
    elif order == "artist" and kind == "tracks":
        rows.sort(key=lambda r: music.Library.artist_sort(r["artist"]))
    elif order == "album":
        rows.sort(key=lambda r: music.sort_key(r["album"]))
    elif order == "longest":
        rows.sort(key=lambda r: -r["duration"])
    elif order == "track":
        rows.sort(key=lambda r: (r["disc"], r["track"] or 99999))
    version = version_of([snap.version, revision, kind, mode, wanted, order, *words])
    start = read_cursor(q.get("cursor"), version)
    end = start + page_limit(q)
    scan_state = shelf.music_status(snap)
    return {"items": rows[start:end], "total": len(rows), "walking": scan_state["walking"],
            "scan": scan_state,
            "next": make_cursor(version, end) if end < len(rows) else None}


def favorites(shelf: sl.Shelf, snap: sl.Snapshot, dev: Any, method: str, iid: str) -> Row:
    from .server_continue import _must_viewer
    api = shelf.api
    viewer = _must_viewer(api, dev)
    key = profiles.stored_key(music_lists.STARS, viewer.id)
    lists_key = profiles.stored_key(music_lists.LISTS, viewer.id)
    song = music_lists.song_id(_item(snap, iid).path) if iid else ""
    with api.store.lock, music_lists.LOCK:
        settings = profiles.raw(api.store.settings)
        if method == "GET":
            ids = music_lists.favorites(settings.value(key, "[]"),
                                        music_lists.read(settings.value(lists_key, "{}")))
            tracks = snap.music.by_local
            return {"tracks": [tracks[k] for k in ids if k in tracks]}
        if not music_lists.set_star(settings, key, song, method == "PUT", lists_key):
            raise ApiError(413, "too_large", "too many favorites")
        return {"id": iid, "favorite": method == "PUT"}


def cover_bytes(api: Any, shelf: sl.Shelf, snap: sl.Snapshot, it: sl.Item,
                online: bool = True) -> bytes | None:
    """A song's cover as a JPEG of at most POSTER_SIDE: the picture in its
    shared folder, else its own embedded one, else - where the person lets
    it and *online* - the album's looked up online (services/server_art.py);
    None."""
    from . import server_lineup
    data = sl.poster_bytes(shelf, snap.folder(it.fid), it.picture) if it.picture else None
    if data is None:
        tags, raw = audiotags.read_tags(it.path, want_cover=True)
        data = server_lineup.to_picture(raw, sl.POSTER_SIDE, "JPEG") if raw else None
        if not data and online:
            data = shelf.art.album(api, it.path, tags, sl.POSTER_SIDE)
    return data or None


def _play(h: Any, dev: Any, it: sl.Item, index: Index) -> None:
    from ..core.num import number
    from . import server_transcode as st
    from .server_api import PREFIX
    body = h._read_body()
    can = body.get("can") if isinstance(body, dict) else None
    if not isinstance(can, list) or len(can) > st.CAN_MAX or not all(isinstance(x, str) for x in can):
        raise ApiError(422, "invalid", "can is a list of supported extensions")
    start = number(body.get("start"), 0.0, lo=0.0, hi=st.START_MAX)
    direct = it.ext[1:] in can
    play, key = st.plays_of(h.api).begin(
        dev, it.iid, it.path, frozenset() if direct else frozenset({"aac"}),
        float(start or 0), audio_only=True, duration=index.rows["tracks"][it.iid]["duration"])
    out = st.view(play)
    tail = "file" if direct else "index.m3u8"
    out["url"] = f"{PREFIX}library/play/{play.id}/{key}/{tail}"
    h._send(201, out)


def answer(h: Any, rest: str, method: str, dev: Any, q: dict[str, str]) -> bool:
    h._need(dev, "watch")
    shelf, snap = _need(h.api, dev)
    bits = rest.split("/")
    if rest == "status":
        h._only(method, "GET")
        h._send(200, shelf.music_status(snap))
    elif rest == "favorites" or (len(bits) == 2 and bits[0] == "favorites" and bits[1]):
        if len(bits) == 1:
            h._only(method, "GET")
        else:
            h._only(method, "PUT", "DELETE")
        h._send(200, favorites(shelf, snap, dev, method, bits[1] if len(bits) == 2 else ""))
    elif rest in SORTS and method == "GET":
        h._send(200, listing(shelf, snap, dev, rest, q))
    elif bits[0] == "playlists" and len(bits) in (1, 2) and bits[-1]:
        if len(bits) == 1:
            h._only(method, "POST")
        else:
            h._only(method, "PUT", "DELETE")
        out = playlists(shelf, snap.music, dev, method, bits[-1] if len(bits) == 2 else "",
                        q if method == "DELETE" else h._read_body())
        h._send(201 if method == "POST" else 200, out)
    elif len(bits) == 3 and bits[0] == "tracks":
        it = _item(snap, bits[1])
        if bits[2] == "play":
            h._only(method, "POST")
            _play(h, dev, it, snap.music)
        elif bits[2] == "file":
            h._only(method, "GET", "HEAD")
            with h.api.home.media_traffic.reading(
                    h, dev, "library",
                    sl.played(h.api, it, snap.music.rows["tracks"][it.iid]["duration"] or 0.0)):
                sl.serve(h, it, method == "HEAD", alive=_still_yours(h, dev, it.iid), tagged=True)
        elif bits[2] == "cover":
            from . import server_lineup
            h._only(method, "GET", "HEAD")
            data = cover_bytes(h.api, shelf, snap, it)
            if not data:
                raise ApiError(404, "not_found", "no cover")
            server_lineup.serve_png(h, data, method, "image/jpeg")
        else:
            return False
    else:
        return False
    return True
