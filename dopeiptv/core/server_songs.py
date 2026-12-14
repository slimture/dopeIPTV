"""The paired home server's music as this computer reads it (docs/design/
server-api.md, section 20; the server's side is services/server_music.py) -
no Qt, every call blocking: a worker's.

- ``look``: whether the server shares music with this computer - the exact
  word ``music`` among ``/info``'s capabilities, asked with the device's
  token - and how its scan stands (``State``: still walking, how many
  albums, artists and songs). None where it shares none: a child's device,
  one that may not watch, a server without it.
- ``catalogue``: every album and song it shares, page by page (at most
  ``PAGES_MAX`` pages of ``PAGE``), as ``core.music.Track``s the Music place
  lays out as it does one's own - each under a name of the app's own
  (``name_of``: ``srvmusic:<server>/<album>/<song>.<format>``), which is
  never a path and never fetched. What plays is the relay's address for the
  song's id (core/server_relay.Relay.music_url).
- ``cover``: an album's cover, the server's JPEG for one of its songs, at
  most ``COVER_MAX``; None for none (a miss may be temporary: not kept).
- ``open_file``: a song's file from the pinned server (the relay's way).

Everything the server says is read as from outside: an id only in its own
form, a format only one the app plays as music, words through
``server_link.text``, numbers in range, a row that does not fit left out, a
song named twice once (tests/test_fuzz_server_songs.py). An address the
server names for a cover is never used: the cover's is made here from the
song's id.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from . import music
from . import server_link as sl
from .library import AUDIO_EXTS

#: What a server song's name in the app begins with.
PREFIX = "srvmusic:"
#: The formats a song may have: the app's own music formats.
FORMATS = tuple(e[1:] for e in AUDIO_EXTS)
#: Rows asked for at once, and the most pages of a list (the server shares
#: at most 200 000 songs).
PAGE = 500
PAGES_MAX = 500
#: A cover's largest size.
COVER_MAX = sl.POSTER_MAX
#: A word's most characters.
TEXT_MAX = 300
_TID = re.compile(r"t_[0-9a-f]{20}")
_ALID = re.compile(r"al_[0-9a-f]{20}")
_NAME = re.compile(re.escape(PREFIX) + r"([0-9a-f]{32})/(al_[0-9a-f]{20})/(t_[0-9a-f]{20})"
                   r"\.([a-z0-9]{2,5})")
ROOT = "/api/v1/music"


@dataclass(frozen=True)
class Song:
    """What a server song's name says: the server, its album, its id and
    its format."""
    sid: str
    album: str
    tid: str
    fmt: str


@dataclass(frozen=True)
class State:
    """The server's music scan: still walking, cut short or failed, and how
    much there is to browse already."""
    walking: bool = False
    failed: bool = False
    limited: bool = False
    albums: int = 0
    artists: int = 0
    tracks: int = 0


@dataclass(frozen=True)
class AlbumRow:
    id: str
    artist: str


@dataclass(frozen=True)
class SongRow:
    id: str
    album_id: str
    title: str
    artist: str
    album: str
    disc: int
    track: int
    year: str
    seconds: float | None
    fmt: str


def name_of(sid: str, album: str, tid: str, fmt: str) -> str:
    """A server song's name in the app (the module's docstring)."""
    return f"{PREFIX}{sid}/{album}/{tid}.{fmt}"


def parse(name: Any) -> Song | None:
    """*name* as a server song's, or None for anything else."""
    if not isinstance(name, str) or not name.startswith(PREFIX):
        return None
    m = _NAME.fullmatch(name)
    if m is None or m.group(4) not in FORMATS:
        return None
    return Song(m.group(1), m.group(2), m.group(3), m.group(4))


def is_song(name: Any) -> bool:
    return parse(name) is not None


def read_state(answer: Any) -> State:
    """``GET /status`` (or a page's ``scan``); LinkError(BAD_ANSWER) for no
    object."""
    if not isinstance(answer, dict):
        raise sl.LinkError(sl.BAD_ANSWER)

    def n(key: str) -> int:
        return sl._whole(answer.get(key), 0, 10 ** 7) or 0

    return State(walking=answer.get("walking") is True, failed=answer.get("failed") is True,
                 limited=answer.get("limited") is True, albums=n("albums"),
                 artists=n("artists"), tracks=n("tracks"))


def read_albums(answer: Any) -> tuple[list[AlbumRow], str | None]:
    """A page of ``GET /albums``: each album's id and its album artist."""
    if not isinstance(answer, dict):
        raise sl.LinkError(sl.BAD_ANSWER)
    out = []
    for r in sl._rows(answer.get("items"), PAGE):
        aid = r.get("id")
        if isinstance(aid, str) and _ALID.fullmatch(aid):
            out.append(AlbumRow(aid, sl.text(r.get("artist"), TEXT_MAX)))
    return out, sl._cursor(answer)


def _seconds(value: Any) -> float | None:
    if type(value) not in (int, float) or not 0 < value < 10 ** 6:
        return None                         # nan and inf compare False
    return float(value)


def read_tracks(answer: Any) -> tuple[list[SongRow], str | None]:
    """A page of ``GET /tracks``: the songs that read."""
    if not isinstance(answer, dict):
        raise sl.LinkError(sl.BAD_ANSWER)
    out = []
    for r in sl._rows(answer.get("items"), PAGE):
        tid, aid, fmt = r.get("id"), r.get("album_id"), r.get("format")
        if not (isinstance(tid, str) and _TID.fullmatch(tid) and isinstance(aid, str)
                and _ALID.fullmatch(aid) and isinstance(fmt, str) and fmt in FORMATS):
            continue
        year = sl._whole(r.get("year"), 1000, 9999)
        out.append(SongRow(
            id=tid, album_id=aid, title=sl.text(r.get("title"), TEXT_MAX) or "?",
            artist=sl.text(r.get("artist"), TEXT_MAX), album=sl.text(r.get("album"), TEXT_MAX),
            disc=sl._whole(r.get("disc"), 0, 999) or 0, track=sl._whole(r.get("track"), 0, 9999) or 0,
            year=str(year) if year else "", seconds=_seconds(r.get("duration")), fmt=fmt))
    return out, sl._cursor(answer)


def tracks_of(sid: str, albums: list[AlbumRow], songs: list[SongRow]) -> list[music.Track]:
    """The songs as the Music place's tracks, each album the server's own:
    a song's album is its name's folder, so two albums of one title stay
    apart, and an album artist is said only where the songs' own artists do
    not say it - an album of guests stays its artist's, one the server
    files under several artists stays a compilation."""
    if not isinstance(sid, str) or not sl._SID.fullmatch(sid):
        return []
    said = {a.id: a.artist for a in albums}
    names: dict[str, set[str]] = {}
    for s in songs:
        names.setdefault(s.album_id, set()).add(s.artist)
    out: list[music.Track] = []
    seen: set[str] = set()
    for s in songs:
        if s.id in seen:
            continue
        seen.add(s.id)
        owner = said.get(s.album_id, "")
        own = names[s.album_id] - {""}
        out.append(music.Track(
            path=name_of(sid, s.album_id, s.id, s.fmt), title=s.title, artist=s.artist,
            album=s.album, albumartist=owner if owner and own != {owner} else "",
            track=s.track, disc=s.disc, year=s.year, length=s.seconds))
    return out


def look(paired: sl.Paired) -> State | None:
    """How the server's music stands, or None where it shares none with
    this computer. LinkError when the server cannot be asked."""
    if paired.kids or not paired.may("watch"):
        return None
    info = sl.request(paired, "GET", "/api/v1/info")
    caps = info.get("capabilities") if isinstance(info, dict) else None
    if not isinstance(caps, list) or "music" not in caps[:200]:
        return None
    try:
        return read_state(sl.request(paired, "GET", ROOT + "/status"))
    except sl.LinkError as e:
        if e.status == 404:
            return None
        raise


def catalogue(paired: sl.Paired) -> list[music.Track]:
    """Every song the server shares (the module's docstring). LinkError
    when it cannot be read; NOT_FOUND where it shares none."""
    albums = sl._pages(paired, ROOT + "/albums", read_albums, PAGES_MAX)
    songs = sl._pages(paired, ROOT + "/tracks", read_tracks, PAGES_MAX)
    return tracks_of(paired.sid, albums, songs)


def cover(paired: sl.Paired, tid: str) -> bytes | None:
    """The cover the server has for the song *tid* - its album's -: a JPEG
    of at most COVER_MAX, or None."""
    if not _TID.fullmatch(tid or ""):
        return None
    status, _head, resp, conn = sl._open(paired, f"{ROOT}/tracks/{tid}/cover", "", "GET")
    try:
        if status != 200:
            return None
        data = resp.read(COVER_MAX + 1)
        return data if 0 < len(data) <= COVER_MAX and data[:3] == b"\xff\xd8\xff" else None
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def open_file(paired: sl.Paired, tid: str, range_header: str = "",
              method: str = "GET") -> tuple[int, dict[str, str], Any, Any]:
    """A song's file from the pinned server (the relay's way, as
    ``server_link.open_file``)."""
    if paired.kids or not _TID.fullmatch(tid or "") or method not in ("GET", "HEAD"):
        raise sl.LinkError(sl.NOT_FOUND)
    return sl._open(paired, f"{ROOT}/tracks/{tid}/file", range_header, method)
