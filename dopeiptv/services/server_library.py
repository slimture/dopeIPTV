"""The home server's library (docs/design/server-api.md, section 19): the
folders of this computer the person shares - Settings > Home server > Share
my files -, sorted as Local files sorts them (core/library.py), for the
devices paired with the server, over its API with their token and its
pinned TLS. No Qt but QtGui's QImage where a poster is made
(services/server_lineup.to_picture).

**What is shared.** Nothing until the person turns it on (``K_ON``, this
computer's alone - never synced, never in a backup: its own folders),
and then only the folders they chose (``K_FOLDERS``: at most
``FOLDERS_MAX``, each an absolute path of a folder here - never a disk's or
the system's root -, each with "also for kids", off), or for one run the
folders ``dopeiptv --server --library DIR`` names. Only videos, their
pictures and NFO files, plus music if the owner enables sharing songs.

**The walk.** Each folder walked on a thread of its own (``Shelf``) - never
the host's or a request's -, a slice at a time (core/library.walk_slice):
hidden folders and a NAS's housekeeping left out, links never followed, at
most core/library.DIRS_MAX folders and separate video and song limits per root. Walked
again every ``REWALK_S``, when the folders chosen change, or on an admin's
rescan. While it walks, what it has found is listed (``walking``). What was
found is kept for the next start (core/library_kept.py) and given at once
then, read anew behind it; a folder's films never wait for its songs.

**Ids.** A file, a series and a folder each named by an id that says
nothing of its path - ``l_``, ``s_``, ``f_`` and an HMAC-SHA256 of it under
a key of the server's (from its TLS key, so ids stay the same from run to
run; never in a backup). A client never sends a path; an id is found only
among those listed, and a file is opened only inside its shared folder by
every spelling, never through a link (core/recording._inside, O_NOFOLLOW).

**Who sees what.** A device that may watch sees every shared folder; a kids
device only those marked for kids - anything else is a 404, as if it were
not there.

**What a device is told.** A title as its file name (or the NFO beside it -
core/nfo.py, bounded) gives it, its year, a series' seasons and episodes,
a file's size and format and whether it has a picture, the shared folder's
own last name - never a path, nor anything else of this computer. Every
word read from a file name or an NFO is plain text, cut to its most.

Routes, scope ``watch`` (a kids device as above):

- ``GET library``: whether it is on, the folders (id, name, how many films,
  series and videos), whether a walk is going on.
- ``GET library/films``, ``GET library/series``, ``GET library/videos``
  ``?folder=&q=&sort=&limit=&cursor=``: a page - in the walk's order, by
  name (``sort=name``) or the newest file first (``sort=added``); ``q`` the
  words of a search, folded as the command palette folds them.
- ``GET library/series/<id>``: a series with its seasons and episodes.
- ``GET library/items/<id>``: a film, an episode or a video with its
  details (the NFO's plot where there is one).
- ``GET library/items/<id>/file`` (``HEAD`` too): the file itself, whole
  or the one ``Range`` asked (services/server_rec.serve_file's way).
- ``GET library/items/<id>/backdrop``, ``GET library/series/<id>/backdrop``:
  the wide picture behind a title's page;
- ``GET library/items/<id>/poster``, ``GET library/series/<id>/poster``
  (``HEAD`` too): the picture beside it as a JPEG, at most ``POSTER_SIDE``
  a side, made from at most ``POSTER_READ_MAX`` bytes, kept in memory
  (``POSTERS_KEPT``).
- ``POST library/rescan`` (scope ``admin``): the folders walked again now.
- ``POST library/items/<id>/play`` ``{"can", "start"}``: a play - the file
  as it is, or HLS made of it, as the device plays (services/
  server_transcode.py); ``GET`` / ``DELETE library/play/<play>`` renews or
  ends the device's own; ``library/play/<play>/<key>/<name>`` its file or
  its HLS, by the key in its path alone (``by_key``, before the token).
  A recording's play (services/server_rec.py) is read and ended the same way.

**Where a file got to** (section 19.5). The profile a device watches as
(services/server_continue.viewer) has a resume point for each file, the
very one the app's Local files keeps for it - services/resume.ResumeStore's
``local`` group under the file's path, in the store of the source the app
uses now (``local_source``: Local files files its points there) -, so a
film paused on the TV goes on from there in the app on this computer, and
the other way round. A file's details, a series' episodes and a new play
say where each got to (``resume``); ``PUT library/play/<play>/position``
``{"position", "length"}`` keeps it as the app keeps one - after the first
minute and short of 95 %, never while this computer views privately
(ResumeStore's own check) - and renews the play; ``GET library/continue``
lists the files under way that the device sees, newest first, and
``DELETE library/continue/<id>`` takes one off, here and in the app. A
device is told a file by its id alone, never the path the point is kept
under. ``info`` names ``library_resume`` while the library is on and the
host keeps resume points.

**Subtitles** (section 19.6, services/server_subtitles.py). A play's text
subtitles by its key too: for a file as it is, each file beside it whole as
WebVTT (``sN.vtt``, its address in the play's answer); for HLS a master
playlist (``master.m3u8`` - the answer's ``url`` when there are any) naming
each track's playlist (``sN.m3u8``: one WebVTT segment, ``sN-NNNNN.vtt``,
for each of the picture's); a track inside the file comes with the picture
(``_inside_cues``). The master playlist is the ``url`` too where the file has
several sounds.
A file beside it opened only inside its shared folder, never through a
link. ``info`` names ``library_subtitles`` while the library is on.
"""
from __future__ import annotations

import errno
import hashlib
import hmac
import os
import re
import stat
import threading
import time
from collections import Counter, OrderedDict
from collections.abc import Collection
from dataclasses import asdict, dataclass, field, fields, replace
from typing import Any, Callable

from ..core import library, library_kept, local_art, nfo, num, whole_listing
from ..core.file_watch import Played
from ..core.log import log
from . import server_art

#: A folder that could not be opened is tried again in the same reading after
#: so many seconds each (a network drive under load, too many files open);
#: one of ``whole_listing.LEFT_OUT`` once.
_AGAIN_S = (1.0, 3.0, 10.0)
#: A share not read to its end is read again after so long, not at REWALK_S.
_SOON_S = (120.0, 300.0, 900.0)
#: So many folders with files that could not be read, and the share is taken
#: as not read at all.
_LOST_MAX = 100
#: How long what is shared is taken as known without asking the settings
#: again; ``look`` and ``rescan`` have them asked at once.
SHARED_S = 1.0

K_ON = "nerd_server_library"
K_FOLDERS = "nerd_server_library_folders"
K_MUSIC = "nerd_server_library_music"
K_TRACK_LIMIT = "nerd_server_library_track_limit"
K_VIDEO_LIMIT = "nerd_server_library_video_limit"
DEFAULT_LIMITS = {K_TRACK_LIMIT: 100_000, K_VIDEO_LIMIT: 20_000}
MAX_LIMITS = {K_TRACK_LIMIT: 200_000, K_VIDEO_LIMIT: 100_000}
#: Every key of it: this computer's alone - never synced (core/sync.py),
#: never in a backup (core/backup.py).
KEYS = (K_ON, K_FOLDERS, K_MUSIC, K_TRACK_LIMIT, K_VIDEO_LIMIT,
        "nerd_server_library_downloads", "nerd_server_library_downloads_kids")
CAPABILITY = "library"
#: ``info`` says resume points of files are kept (section 19.5).
CAPABILITY_RESUME = "library_resume"
#: ``PUT library/items/<id>/position``: what was watched without the server.
CAPABILITY_POSITION = "library_position"
#: ``info`` says a play carries its text subtitles (section 19.6).
CAPABILITY_SUBTITLES = "library_subtitles"
#: The group the app files a file's resume point under (Local files').
POINTS_GROUP = "local"
FOLDERS_MAX = 32
PATH_MAX = 1024
FOLDERS_TEXT_MAX = 64 * 1024
#: A folder's walk this old is walked again; the folders chosen looked at.
REWALK_S = 1800.0
LOOK_S = 10.0
#: Words told at most.
TITLE_MAX = 300
PLOT_MAX = 4000
#: A series' episodes told at most.
EPISODES_MAX = 5000
#: Posters: read at most, made at most a side, kept at most in memory.
POSTER_READ_MAX = 16 * 1024 * 1024
POSTER_SIDE = 600
POSTERS_KEPT = 200
#: A wide picture behind a title's page: made at most a side, kept in memory,
#: and how long the one beside a title is taken as it was found.
WIDE_SIDE = 1280
WIDES_KEPT = 40
WIDE_S = 300.0
#: How long a series' answer reads its episodes' NFO files: what is left is
#: read for the next one.
EPISODE_NFO_S = 1.5
#: How long the player is given to say how long a video is.
LENGTH_S = 2.0
#: NFO files' words kept in memory at most.
NFO_KEPT = 2000
SORTS = ("", "name", "added")
KINDS = ("films", "series", "videos")
FILM, EPISODE, VIDEO = "film", "episode", "video"
_PICTURE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tbn")


def file_limit(settings: Any, key: str) -> int:
    """Local per-root scan limit. Never let a malformed setting unbound the walk."""
    try:
        n = int(str(settings.value(key, "")))
    except (ValueError, TypeError):
        return DEFAULT_LIMITS[key]
    return n if 1 <= n <= MAX_LIMITS[key] else DEFAULT_LIMITS[key]


def _api_error(status: int, code: str, message: str, **more: Any) -> Exception:
    from .server_api import ApiError
    return ApiError(status, code, message, **more)


# -- what is shared -------------------------------------------------------------------------

@dataclass(frozen=True)
class Shared:
    """A folder the person shares: its path and whether a kids device sees it."""
    path: str
    kids: bool = False
    #: "downloads" for the app's own downloads (services/server_downloads.py).
    kind: str = ""


def is_on(settings: Any) -> bool:
    try:
        return str(settings.value(K_ON, "false") or "").lower() == "true"
    except Exception:  # noqa: BLE001 - settings that fail share nothing
        return False


def is_root(path: str) -> bool:
    """A disk's or the system's root: never shared whole."""
    p = os.path.normpath(path)
    drive, rest = os.path.splitdrive(p)
    return rest in ("", os.sep, "/", "\\") or os.path.dirname(p) == p


def clean_path(value: Any) -> str | None:
    """*value* as a folder's path a person may share, read as from outside:
    absolute, at most PATH_MAX, no control character, never a root - None
    otherwise."""
    if not isinstance(value, str) or not value or len(value) > PATH_MAX:
        return None
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        return None
    if not os.path.isabs(value):
        return None
    p = os.path.normpath(value)
    return None if is_root(p) else p


def shared_of(settings: Any) -> list[Shared]:
    """The folders kept in *settings* (``K_FOLDERS``), read as from outside:
    a JSON list of ``{"path", "kids"}``, at most FOLDERS_MAX, each once."""
    from ..core import safe_json
    try:
        raw = settings.value(K_FOLDERS, "")
    except Exception:  # noqa: BLE001
        return []
    if not isinstance(raw, str) or not raw or len(raw) > FOLDERS_TEXT_MAX:
        return []
    try:
        data = safe_json.loads(raw)
    except ValueError:
        return []
    if not isinstance(data, list):
        return []
    out: list[Shared] = []
    seen: set[str] = set()
    for entry in data:
        if not isinstance(entry, dict):
            continue
        p = clean_path(entry.get("path"))
        if p is None or os.path.normcase(p) in seen:
            continue
        seen.add(os.path.normcase(p))
        out.append(Shared(p, entry.get("kids") is True))
        if len(out) >= FOLDERS_MAX:
            break
    return out


def run_folders(paths: list[str]) -> list[Shared]:
    """The folders ``--library`` names for the run: each a folder here, never
    a root - one that is not said in the log and left out."""
    out: list[Shared] = []
    for raw in paths[:FOLDERS_MAX]:
        p = clean_path(os.path.abspath(os.path.expanduser(raw))) if isinstance(raw, str) else None
        if p is None or not os.path.isdir(p):
            log.warning("server: --library %s is no folder this server may share - left out",
                        "a root" if p is None and isinstance(raw, str) and raw else "that")
            continue
        out.append(Shared(p, False))
    return out


def folders_text(folders: list[Shared]) -> str:
    """What ``K_FOLDERS`` keeps for *folders*."""
    import json
    return json.dumps([{"path": f.path, "kids": bool(f.kids)} for f in folders[:FOLDERS_MAX]],
                      ensure_ascii=False)


# -- ids ------------------------------------------------------------------------------------

class LibIds:
    """An id from what it names: a prefix and 20 hex of an HMAC-SHA256
    under a key of the server's."""

    def __init__(self, secret: bytes) -> None:
        self._key = hashlib.sha256(b"dopeIPTV server library ids v1" + secret).digest()

    def of(self, prefix: str, text: str) -> str:
        mac = hmac.new(self._key, text.encode("utf-8", "surrogateescape"), hashlib.sha256)
        return prefix + mac.hexdigest()[:20]


def ids_of(api: Any) -> LibIds:
    """The API's library ids, made from its TLS key once."""
    have = getattr(api, "_lib_ids", None)
    if isinstance(have, LibIds):
        return have
    from ..core import server_identity
    ident = getattr(api, "identity", None)
    secret = server_identity.read_private(ident.key_path) if ident is not None else None
    if not secret:
        raise _api_error(503, "starting", "the server is starting")
    ids = LibIds(secret)
    api._lib_ids = ids
    return ids


# -- what was found -------------------------------------------------------------------------

def _words(value: Any, most: int = TITLE_MAX) -> str:
    """Words from a file name or an NFO as a device is told them: one line,
    no control or invisible characters, cut to *most*."""
    from ..core import nfo
    return nfo.clean_line(value, most) if isinstance(value, str) else ""


@dataclass
class Item:
    """A video file of a shared folder."""
    iid: str
    path: str
    fid: str
    kind: str
    title: str
    year: str = ""
    sid: str = ""
    season: int = 0
    episode: int = 0
    picture: str = ""
    nfo: str = ""
    collection: str = ""
    size: int = 0
    added: int = 0
    plot: str = ""

    @property
    def ext(self) -> str:
        return os.path.splitext(self.path)[1].lower()


@dataclass
class Series:
    """A show of a shared folder: its episodes in season and number order."""
    sid: str
    fid: str
    title: str
    picture: str = ""
    nfo: str = ""
    plot: str = ""
    year: str = ""
    episodes: list[Item] = field(default_factory=list)

    @property
    def added(self) -> int:
        return max((e.added for e in self.episodes), default=0)


@dataclass
class Folder:
    """A shared folder as listed."""
    fid: str
    path: str
    name: str
    kids: bool
    films: int = 0
    series: int = 0
    videos: int = 0
    walked: float = 0.0
    kind: str = ""


@dataclass
class Snapshot:
    """What the library holds at one moment: replaced whole, never changed
    in place, so a request reads one without a lock."""
    folders: list[Folder] = field(default_factory=list)
    items: dict[str, Item] = field(default_factory=dict)
    series: dict[str, Series] = field(default_factory=dict)
    films: list[Item] = field(default_factory=list)
    videos: list[Item] = field(default_factory=list)
    walking: bool = False
    version: str = ""
    folded: dict[str, str] = field(default_factory=dict)
    music: Any = None
    #: Every file by its path as compared (``path_key``): a resume point's key.
    by_path: dict[str, Item] = field(default_factory=dict)

    def folder(self, fid: str) -> Folder | None:
        return next((f for f in self.folders if f.fid == fid), None)


def path_key(path: str) -> str:
    """A file's path as two spellings of it compare: the key a resume point
    kept by the app is looked up under."""
    return os.path.normcase(os.path.normpath(path))


def _without(snap: Snapshot, keys: Collection[str]) -> Snapshot:
    """*snap* without the files at *keys* (``path_key``): *snap* itself where
    it has none of them. The disk is not asked."""
    hit = {k for k in keys if k in snap.by_path}
    if not hit:
        return snap
    # A file in two shared folders, one in the other, is there twice.
    gone = {i for i, it in snap.items.items() if path_key(it.path) in hit}

    def left(items: list[Item]) -> list[Item]:
        return [it for it in items if it.iid not in gone]
    from .server_api import version_of
    series = {s.sid: s if not any(e.iid in gone for e in s.episodes)
              else replace(s, episodes=left(s.episodes)) for s in snap.series.values()}
    out = replace(snap, films=left(snap.films), videos=left(snap.videos),
                  items={i: it for i, it in snap.items.items() if i not in gone},
                  by_path={k: it for k, it in snap.by_path.items() if k not in hit},
                  series={i: s for i, s in series.items() if s.episodes},
                  version=version_of([snap.version, *sorted(gone)]))
    films, videos = Counter(it.fid for it in out.films), Counter(it.fid for it in out.videos)
    shows = Counter(s.fid for s in out.series.values())
    out.folders = [replace(f, films=films[f.fid], series=shows[f.fid], videos=videos[f.fid])
                   for f in snap.folders]
    return out


def _year(text: str) -> str:
    return text if len(text) == 4 and text.isdigit() else ""


def found_in(folder: Folder, state: dict[str, Any], ids: LibIds) -> tuple[
        list[Item], list[Series], list[Item]]:
    """A finished walk's films, series and videos of *folder* (core/library's
    state: its music left out)."""
    root = folder.path
    fileart: dict[str, str] = state.get("fileart") or {}
    filenfo: dict[str, str] = state.get("filenfo") or {}
    showart: dict[str, str] = state.get("showart") or {}
    shownfo: dict[str, str] = state.get("shownfo") or {}

    def rel(p: str) -> str:
        return os.path.relpath(p, root).replace(os.sep, "/")

    films: list[Item] = []
    videos: list[Item] = []
    for row in state.get("movies") or []:
        p = str(row.get("_path") or "")
        if not p.lower().endswith(library.VIDEO_EXTS):
            continue
        title = _words(row.get("_clean_title") or row.get("name") or os.path.basename(p))
        kind = VIDEO if row.get("_home") else FILM
        it = Item(ids.of("l_", folder.fid + "\0" + rel(p)), p, folder.fid, kind, title,
                  _year(str(row.get("_year") or "")), picture=str(row.get("stream_icon") or ""),
                  nfo=str(row.get("_nfo") or ""))
        (videos if kind == VIDEO else films).append(it)
    # A show's extras stay among the videos, under its top folder: an app's
    # page of a show knows episodes with a number alone.
    grouped = {k: list(v) for k, v in (state.get("collections") or {}).items()}
    for paths in (state.get("extras") or {}).values():
        for p in paths:
            grouped.setdefault(library.top_folder(p, os.path.normpath(root)) or "", []).append(p)
    for name, paths in grouped.items():
        for p in paths:
            stem = os.path.splitext(os.path.basename(p))[0]
            videos.append(Item(ids.of("l_", folder.fid + "\0" + rel(p)), p, folder.fid, VIDEO,
                               _words(library.clean_title(stem)[0]),
                               picture=fileart.get(p, ""), nfo=filenfo.get(p, ""),
                               collection=_words(name)))
    shows: list[Series] = []
    for name, eps in (state.get("series") or {}).items():
        sid = ids.of("s_", folder.fid + "\0" + name)
        s = Series(sid, folder.fid, _words(name), picture=showart.get(name, ""),
                   nfo=shownfo.get(name, ""))
        for season, number, p, stem in sorted(eps, key=lambda e: (e[0], e[1], e[3])):
            title = _words(library.episode_title(stem)) or f"S{season} E{number}"
            s.episodes.append(Item(ids.of("l_", folder.fid + "\0" + rel(p)), p, folder.fid,
                                   EPISODE, title, sid=sid, season=int(season),
                                   episode=int(number), picture=fileart.get(p, ""),
                                   nfo=filenfo.get(p, "")))
        if s.episodes:
            shows.append(s)
    return films, shows, videos


def _plain(items: list[Item],
           lost: Callable[[str, OSError], None] = lambda _path, _e: None) -> list[Item]:
    """The plain files of *items* with their size and time - off every
    request's thread; a link, a file gone or not a plain one, a recording
    hidden from the devices left out (and
    never served: _inside). *lost* is told of each that could not be asked."""
    out: list[Item] = []
    for it in items:
        try:
            st = os.lstat(it.path)
        except OSError as e:
            lost(it.path, e)
            continue
        if stat.S_ISREG(st.st_mode) and not _hidden(it.path):
            it.size, it.added = int(st.st_size), int(st.st_mtime)
            out.append(it)
    return out


# -- the walk, on a thread of its own ------------------------------------------------------

class Shelf:
    """The library kept: its folders walked on a thread of its own and the
    newest Snapshot handed to every request (the module's docstring)."""

    def __init__(self, api: Any, ids: LibIds, extra: list[Shared] | None = None,
                 clock: Any = time.monotonic) -> None:
        self.api = api
        self.ids = ids
        self.extra = list(extra or [])
        self._clock = clock
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._snap = Snapshot()
        self._want: list[Shared] = []
        self._rescan = False
        self._walked: dict[str, tuple[float, list[Item], list[Series], list[Item]]] = {}
        self._songs: dict[str, list[Any]] = {}
        #: One more each time a folder's songs are others, and the count and
        #: folders the newest music index was made of.
        self._songs_read = 0
        self._index_of: tuple[int, tuple[str, ...]] | None = None
        self._kept_for: set[str] | None = None
        #: The folders whose kept list was looked for, and whether with its
        #: songs (``_take_kept``).
        self._tried: set[tuple[str, bool]] = set()
        self._share_music = False
        # A scan can spend minutes inside one folder. Readers get counters
        # without touching the disk or waiting on the indexing thread.
        self._music_step = (0, 0, 0, 0)
        self._state: dict[str, Any] | None = None
        self._unreadable: set[str] = set()
        #: The shared folders that were not there when they were to be read:
        #: looked for at every LOOK_S.
        self._gone: set[str] = set()
        #: Where each shared folder was mounted when it was last seen whole.
        self._mounts: dict[str, str] = {}
        #: The folders inside each shared one that could not be opened.
        self._left_out: dict[str, list[str]] = {}
        #: The folders this reading has not seen though they may be there:
        #: what was found in them before stays listed (``_with_old``).
        self._unseen: dict[str, list[str]] = {}
        #: How many times in a row a share was not read to its end.
        self._short: dict[str, int] = {}
        #: The downloads' folder while it is shared, what it was when it was
        #: read, and the sources its titles are from.
        self._dl_root = ""
        self._dl_was: tuple[Any, ...] = ()
        self._dl_sources: set[str] = set()
        #: Each source's locked categories as its titles were read.
        self._dl_held: dict[str, Any] = {}
        self._limited: set[str] = set()
        self._video_limited: set[str] = set()
        self._limits = (DEFAULT_LIMITS[K_VIDEO_LIMIT], DEFAULT_LIMITS[K_TRACK_LIMIT])
        self._walk_failed = False
        #: The files hidden (``path_key``) since a walk of every folder was
        #: begun: out of every Snapshot until one has left them out itself.
        self._hid: dict[str, object] = {}
        self._snap_lock = threading.Lock()
        self._on = False
        #: What is shared now ((when it was asked, each folder's id and
        #: whether it is for kids), ``_shared_now``), how many times it was
        #: to be asked anew, and the newest Snapshot without what is not.
        self._now: tuple[float, dict[str, bool]] | None = None
        self._asks = 0
        self._narrow: tuple[Snapshot, dict[str, bool], Snapshot] | None = None
        self._narrow_lock = threading.Lock()
        self.posters: OrderedDict[str, bytes] = OrderedDict()
        self.nfos: OrderedDict[str, nfo.Nfo] = OrderedDict()
        self.wides: OrderedDict[str, bytes] = OrderedDict()
        self.wide_at: OrderedDict[str, tuple[float, str]] = OrderedDict()
        self.lengths: OrderedDict[str, int] = OrderedDict()
        self.art = server_art.Artwork()
        self.lock = threading.Lock()

    # -- the host's side -------------------------------------------------------------------
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="server library", daemon=True)
        self._thread.start()

    def stop(self, wait: float = 2.0) -> None:
        self._stop.set()
        self._wake.set()
        t = self._thread
        if t is not None and wait > 0:
            t.join(wait)

    def alive(self) -> bool:
        t = self._thread
        return t is not None and t.is_alive()

    @property
    def on(self) -> bool:
        """Whether any folder is shared, off as soon as sharing is turned off."""
        return self._on and bool(self._shared_now())

    def snapshot(self) -> Snapshot:
        """What is listed now: the newest walk's, without a folder no longer
        shared - a walk under way may take minutes to say so."""
        snap, now = self._snap, self._shared_now()
        if all(now.get(f.fid) == f.kids for f in snap.folders):
            return snap
        with self._narrow_lock:
            had = self._narrow
            if had is None or had[0] is not snap or had[1] != now:
                had = self._narrow = (snap, now, self._narrowed(snap, now))
            return had[2]

    def _shared_now(self) -> dict[str, bool]:
        got, asks = self._now, self._asks
        if got is not None and time.monotonic() - got[0] < SHARED_S:
            return got[1]
        now: dict[str, bool] = {}
        for sh in self.wanted():
            fid = self._fid_of(sh)
            now[fid] = sh.kids and now.get(fid, True)
        if asks == self._asks:
            self._now = (time.monotonic(), now)
        return now

    def _ask_again(self) -> None:
        self._asks += 1
        self._now = None
        self._wake.set()

    def _narrowed(self, snap: Snapshot, now: dict[str, bool]) -> Snapshot:
        from .server_api import version_of
        out = Snapshot(
            folders=[replace(f, kids=now[f.fid]) for f in snap.folders if f.fid in now],
            items={k: it for k, it in snap.items.items() if it.fid in now},
            series={k: s for k, s in snap.series.items() if s.fid in now},
            films=[it for it in snap.films if it.fid in now],
            videos=[it for it in snap.videos if it.fid in now],
            walking=snap.walking,
            version=version_of([snap.version, *(f"{k}:{int(v)}" for k, v in sorted(now.items()))]),
            by_path={k: it for k, it in snap.by_path.items() if it.fid in now}, music=snap.music)
        if snap.music is not None and len(out.folders) < len(snap.folders):
            from . import server_music
            out.music = server_music.Index(self.ids, [
                row for f in out.folders for row in self._songs.get(f.fid, [])])
        return out

    def dropped(self, folder: Folder) -> bool:
        """Whether *folder* is shared no more: its walk ends."""
        return folder.fid not in self._shared_now()

    def rescan(self) -> None:
        self._rescan = True
        self._ask_again()

    def hide(self, paths: Collection[str], hidden: bool) -> None:
        """The recordings at *paths* hidden from the devices, or shown again:
        hidden ones out of the lists at once, shown ones in them again once
        the walk asked for here has found them."""
        keys = [path_key(p) for p in paths]
        with self._snap_lock:
            for k in keys:
                if hidden:
                    self._hid[k] = object()
                else:
                    self._hid.pop(k, None)
            self._snap = _without(self._snap, self._hid)
        self.rescan()

    def look(self) -> None:
        """Look at the folders chosen now, not at the next LOOK_S: Settings
        changed them."""
        self._ask_again()

    def summary(self) -> dict[str, Any]:
        """What Settings says of it: whether anything is shared, whether a
        walk goes on, how many folders, films, series and other videos."""
        snap = self._snap
        result: dict[str, Any] = {
            "on": self.on, "walking": snap.walking and not self._walk_failed,
            "folders": len(snap.folders), "films": len(snap.films),
            "series": len(snap.series), "videos": len(snap.videos)}
        if self._share_music:
            result["music"] = self.music_status(snap)
        if self._video_limited:
            result["video_limited"] = True
        return result

    def music_status(self, snap: Snapshot) -> dict[str, Any]:
        """Only numbers from the index. No paths or metadata on the admin page."""
        folder, folders, read, total = self._music_step
        reading = (snap.walking or snap.music is None) and not self._walk_failed
        # Every folder's songs are listed, from this run or the last: what
        # is read now is read behind a whole list.
        whole = snap.music is not None and all(f.fid in self._songs for f in snap.folders)
        walking = reading and not whole
        limited = bool(self._limited)
        failed = self._walk_failed or bool(self._unreadable) or limited
        rows = snap.music.rows if snap.music is not None else {}
        if any(self._left_out.values()) and not rows.get("tracks"):
            failed = True                   # the music may be in what was left out
        return {"walking": walking, "ready": not walking and not failed, "failed": failed,
                "limited": limited, "refreshing": reading and whole,
                "left_out": sum(len(x) for x in self._left_out.values()),
                "folder": folder, "folders": folders, "read": read, "total": total,
                "tracks": len(rows.get("tracks", ())), "artists": len(rows.get("artists", ())),
                "albums": len(rows.get("albums", ()))}

    def walk_step(self) -> tuple[int, int]:
        """How far the walk under way has come: the folders looked in and
        the songs found (Settings, while a large share is read)."""
        state = self._state
        return (0, 0) if state is None else (int(state["dirs"]), len(state.get("audio_paths", ())))

    def left_out(self) -> list[str]:
        """The folders that could not be opened, for the person's own window
        alone: never told to a device or on the server's page."""
        return [d for found in list(self._left_out.values()) for d in found]

    def music_step(self, read: int, total: int) -> None:
        folder, folders, _, _ = self._music_step
        self._music_step = (folder, folders, read, total)

    # -- its thread ------------------------------------------------------------------------
    def wanted(self) -> list[Shared]:
        """The folders shared now: the settings' while the switch is on, and
        the run's own (``--library``) whatever it says."""
        store = getattr(self.api, "store", None)
        out: list[Shared] = []
        if store is not None:
            with store.lock:
                try:
                    store.settings.sync()
                except Exception:  # noqa: BLE001 - a test's store has none
                    pass
                if is_on(store.settings):
                    from . import server_downloads
                    out = shared_of(store.settings)
                    mine = server_downloads.shared(store.settings)
                    if mine is not None:
                        # First: read in a moment, and never twice.
                        out = [mine] + [f for f in out if path_key(f.path) != path_key(mine.path)]
        seen = {os.path.normcase(f.path) for f in out}
        for f in self.extra:
            if os.path.normcase(f.path) not in seen:
                out.append(f)
                seen.add(os.path.normcase(f.path))
        return out[:FOLDERS_MAX]

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception as e:  # noqa: BLE001 - never takes the server down
                self._walk_failed = True
                self._rescan = True
                log.warning("server: the library's walk stopped (%s)", type(e).__name__)
            self._wake.wait(LOOK_S)
            self._wake.clear()

    def _fid_of(self, sh: Shared) -> str:
        return self.ids.of("f_", (sh.kind + "\0" if sh.kind else "") + os.path.normcase(sh.path))

    def _folder_of(self, sh: Shared) -> Folder:
        if sh.kind:
            from ..i18n import tr
            return Folder(self._fid_of(sh), sh.path, tr("nav_downloads"), sh.kids, kind=sh.kind)
        name = _words(os.path.basename(sh.path.rstrip("/\\")) or sh.path)
        return Folder(self._fid_of(sh), sh.path, name, sh.kids)

    def _tick(self) -> None:
        from . import server_music
        want = self.wanted()
        self._on = bool(want)
        rescan, self._rescan = self._rescan, False
        with self._snap_lock:
            hid = dict(self._hid)
        share_music = self._on and server_music.enabled(self.api)
        if self._on:
            with self.api.store.lock:
                settings = self.api.store.settings
                limits = file_limit(settings, K_VIDEO_LIMIT), file_limit(settings, K_TRACK_LIMIT)
            if limits != self._limits:
                self._limits = limits
                rescan = True
        if share_music != self._share_music:
            self._share_music = share_music
            self._songs.clear()
            self._songs_read += 1
            self._unreadable.clear()
            self._limited.clear()
            rescan = True
        folders = [self._folder_of(sh) for sh in want]
        keep = {f.fid for f in folders}
        self._unreadable.intersection_update(keep)
        self._limited.intersection_update(keep)
        self._video_limited.intersection_update(keep)
        for by_folder in (self._left_out, self._unseen, self._short, self._mounts):
            for fid in [k for k in by_folder if k not in keep]:
                del by_folder[fid]  # type: ignore[attr-defined]
        for fid in [k for k in self._walked if k not in keep]:
            del self._walked[fid]
            self._songs.pop(fid, None)
            self._songs_read += 1
        if keep != self._kept_for:
            self._kept_for = keep
            self._tried = {t for t in self._tried if t[0] in keep}
            library_kept.tidy(keep)
        self._gone.intersection_update(keep)
        root = next((f.path for f in folders if f.kind), "")
        if root != self._dl_root:
            self._dl_root = root
            rescan = True               # a folder around it lists them, or no longer
        for f in folders:
            if f.fid in self._gone and self._back(f):
                # A network drive connected again: its list back at once, and
                # read anew now rather than at the next round.
                self._gone.discard(f.fid)
                if any(self._walked.get(f.fid, ())[1:]):
                    self._due(f)
                else:
                    self._walked.pop(f.fid, None)
                self._tried -= {(f.fid, True), (f.fid, False)}
            if not f.kind:
                self._take_kept(f)
        now = self._clock()
        due = [f for f in folders
               if rescan or f.fid not in self._walked or f.kind and self._dl_now(f) != self._dl_was
               or now - self._walked[f.fid][0] > self._again_after(f.fid)]
        self._walk_failed = False
        self._music_step = (1 if due else 0, len(due), 0, 0)
        # Also announce a refresh of unchanged folders (e.g. enabling Music
        # on an existing share) before the first potentially slow disk read.
        self._publish(folders, walking=bool(due))
        for i, f in enumerate(due, 1):
            self._music_step = (i, len(due), 0, 0)
            if self._stop.is_set():
                return
            if self.dropped(f):
                continue
            got = self._walk(f, folders)
            if got is not None:
                self._walked[f.fid] = (self._clock(), *got)
            else:
                rescan = False          # not every folder read: what is hidden is kept out
            self._publish(folders, walking=f is not due[-1])
        self._music_step = (0, 0, 0, 0)
        self._state = None
        if rescan:
            with self._snap_lock:
                for k, mark in hid.items():
                    if self._hid.get(k) is mark:    # not hidden anew meanwhile
                        del self._hid[k]
        if due:
            log.info("server: the library walked - %d folder(s), %d film(s), %d series, "
                     "%d video(s)", len(folders), len(self._snap.films),
                     len(self._snap.series), len(self._snap.videos))

    def _due(self, folder: Folder) -> None:
        """*folder* read anew at the next look, what is listed of it kept."""
        was = self._walked.get(folder.fid)
        if was is not None:
            self._walked[folder.fid] = (self._clock() - REWALK_S - 1.0, *was[1:])

    def _take_kept(self, folder: Folder) -> None:
        """What the last run found in *folder*, given until this one has read
        it: looked for once, and its songs once they are shared."""
        if (folder.fid, self._share_music) in self._tried:
            return
        self._tried.add((folder.fid, self._share_music))
        data = library_kept.load(folder.fid)
        got = found_kept(folder, data) if data is not None else None
        if data is None or got is None:
            return
        mount = data.get("mount")
        if folder.fid not in self._mounts and isinstance(mount, str) and len(mount) <= 4096:
            self._mounts[folder.fid] = mount
        if folder.fid not in self._walked:
            self._walked[folder.fid] = (self._clock() - REWALK_S - 1.0, *got)   # due at once
        if self._share_music and folder.fid not in self._songs and isinstance(data.get("songs"), list):
            from . import server_music
            self._set_songs(folder, server_music.kept(self, folder, data["songs"]))
            if data.get("limited") is True:
                self._limited.add(folder.fid)

    def _set_songs(self, folder: Folder, songs: list[Any] | None) -> None:
        if songs is None:
            self._songs.pop(folder.fid, None)
        else:
            self._songs[folder.fid] = songs
        self._songs_read += 1

    def _again_after(self, fid: str) -> float:
        n = self._short.get(fid, 0)
        return _SOON_S[min(n, len(_SOON_S)) - 1] if n else REWALK_S

    def _walker(self, folder: Folder) -> Any:
        """os.walk of *folder*, what could not be opened tried again at its
        end and only then told (``_not_opened``)."""
        failed: list[OSError] = []
        yield from os.walk(folder.path, onerror=failed.append)
        for n, wait in enumerate(_AGAIN_S):
            again = [e for e in failed if e.filename and (n == 0 or e.errno not in whole_listing.LEFT_OUT)]
            if not again:
                break
            if self._stop.wait(wait):
                return
            failed = [e for e in failed if e not in again]
            for e in again:
                yield from os.walk(e.filename, onerror=failed.append)
        for e in failed:
            self._not_opened(folder, e)

    def _less_downloads(self, items: list[Item]) -> list[Item]:
        """Shared as the downloads they are: not by their file names too,
        nor those kept back there by the way of a folder around them."""
        inside = path_key(self._dl_root).rstrip(os.sep) + os.sep
        return [it for it in items if not path_key(it.path).startswith(inside)]

    def _unseen_in(self, fid: str, path: str) -> bool:
        key = path_key(path)
        return any(key == d or key.startswith(d.rstrip(os.sep) + os.sep)
                   for d in self._unseen.get(fid, ()))

    def _with_old(self, folder: Folder, got: _Found) -> _Found:
        """*got* and what was known before in the folders that could not be
        opened now: a drive that did not answer for a moment takes nothing
        off a device's list. A file is still opened only if it is there."""
        was = self._walked.get(folder.fid)
        if was is None or not self._unseen.get(folder.fid):
            return got
        films, shows, videos = got

        def more(old: list[Item], new: list[Item]) -> list[Item]:
            have = {it.iid for it in new}
            kept = [it for it in old if it.iid not in have and self._unseen_in(folder.fid, it.path)
                    and path_key(it.path) not in self._hid and not _hidden(it.path)]
            return self._less_downloads(kept) if self._dl_root and not folder.kind else kept
        films = films + more(was[1], films)
        videos = videos + more(was[3], videos)
        by_sid = {s.sid: s for s in shows}
        for s in was[2]:
            now = by_sid.get(s.sid)
            kept = more(s.episodes, now.episodes if now is not None else [])
            if kept and now is None:
                shows = [*shows, replace(s, episodes=kept)]
            elif kept and now is not None:
                now.episodes = sorted(now.episodes + kept, key=lambda e: (e.season, e.episode, e.path))
        return films, shows, videos

    def _songs_with_old(self, folder: Folder, songs: list[Any]) -> list[Any]:
        if not self._unseen.get(folder.fid):
            return songs
        have = {it.iid for _t, it in songs}
        return songs + [row for row in self._songs.get(folder.fid, [])
                        if row[1].iid not in have and self._unseen_in(folder.fid, row[1].path)]

    def _keep(self, folder: Folder, got: _Found) -> None:
        """What was found in *folder*, for the next start."""
        songs = self._songs.get(folder.fid)
        if self._stop.is_set():
            return
        films, shows, videos = got
        library_kept.save(folder.fid, {
            "root": folder.path, "mount": self._mounts.get(folder.fid, ""),
            "limited": folder.fid in self._limited,
            "films": [asdict(x) for x in films],
            "series": [asdict(x) for x in shows], "videos": [asdict(x) for x in videos],
            **({"songs": [[it.path, it.picture] for _t, it in songs]} if songs is not None else {})})

    def _not_opened(self, folder: Folder, e: OSError) -> None:
        """A folder the walk could not open: one of many is left out and
        told, and only the share itself gone makes its list unfinished."""
        where = str(e.filename or "")
        root = not where or path_key(where) == path_key(folder.path)
        if e.errno not in (errno.ENOENT, errno.ENOTDIR):
            self._unseen.setdefault(folder.fid, []).append(path_key(where or folder.path))
        if root or e.errno not in whole_listing.LEFT_OUT:
            if folder.fid not in self._unreadable:
                log.warning("server: a shared folder was not read to its end (%s)",
                            errno.errorcode.get(e.errno or 0, type(e).__name__))
            self._unreadable.add(folder.fid)
            return
        found = self._left_out.setdefault(folder.fid, [])
        if len(found) < library.DIRS_MAX:
            found.append(where)
        if len(found) == 1:
            log.info("server: a folder inside a shared one could not be opened (%s), and is left out",
                     errno.errorcode.get(e.errno or 0, "?"))

    # -- whether a folder was seen whole (core/whole_listing.py) ------------------------------
    def lost(self, folder: Folder, path: str, e: OSError) -> None:
        """A file the walk saw could not be read after it: gone, or its
        share with it."""
        seen = self._unseen.setdefault(folder.fid, [])
        root = path_key(folder.path)
        if root in seen:
            return
        if not os.path.isdir(folder.path):
            self._away(folder)
        elif e.errno not in whole_listing.LEFT_OUT:
            where = path_key(os.path.dirname(path))
            if where not in seen:
                seen.append(root if len(seen) >= _LOST_MAX else where)
            self._unreadable.add(folder.fid)

    def _away(self, folder: Folder) -> None:
        """*folder* was not seen whole, its file system away: what was known
        of it stays, nothing is kept over it, and it is looked for at every
        LOOK_S."""
        if folder.fid not in self._gone:
            log.warning("server: a shared folder went away - what was known of it stays listed")
        self._unseen.setdefault(folder.fid, []).append(path_key(folder.path))
        self._unreadable.add(folder.fid)
        self._gone.add(folder.fid)

    def _back(self, folder: Folder) -> bool:
        now, last = whole_listing.place(folder.path), self._mounts.get(folder.fid, "")
        return now is not None and (not last or now.mount == last)

    def _known(self, folder: Folder) -> set[str]:
        """Every file listed of *folder* now."""
        was = self._walked.get(folder.fid)
        rows = [] if was is None else [*was[1], *was[3], *(e for s in was[2] for e in s.episodes)]
        return {it.path for it in rows} | {it.path for _t, it in self._songs.get(folder.fid, [])}

    def whole(self, folder: Folder, before: whole_listing.Place | None, found: set[str]) -> bool:
        """Whether *folder*, at *before* as its walk began, was seen whole:
        ``_away`` where it was not."""
        after = whole_listing.place(folder.path)
        if before is None and after is None and os.path.isdir(folder.path):
            return False                # there, and not ours to list: _not_opened said so
        last = self._mounts.get(folder.fid, "")
        known = self._known(folder) if after is not None and last not in ("", after.mount) else ()
        if whole_listing.same(before, after, last, known, found):
            if folder.fid not in self._unreadable and after is not None:
                self._mounts[folder.fid] = after.mount
            return True
        self._away(folder)
        return False

    def _not_there(self, folder: Folder) -> _Found:
        """*folder* is not there. Taken away by somebody, it has nothing now
        (its kept list stays, should it come back); its drive away, what was
        known of it stays."""
        if whole_listing.moved_away(folder.path, self._mounts.get(folder.fid, "")):
            self._unreadable.add(folder.fid)
            self._gone.add(folder.fid)
            self._set_songs(folder, None)
            return [], [], []
        self._away(folder)
        return self._with_old(folder, ([], [], []))

    def _forget_read(self, folder: Folder, got: _Found) -> None:
        """What was read of *folder*'s files, as its walk ends: an NFO edited,
        a picture replaced or a file written again is read anew."""
        films, shows, videos = got
        was = self._walked.get(folder.fid)
        now = {it.iid: (it.size, it.added)
               for it in [*films, *videos, *(e for s in shows for e in s.episodes)]}
        old = [] if was is None else [*was[1], *was[3], *(e for s in was[2] for e in s.episodes)]
        root = path_key(folder.path).rstrip(os.sep) + os.sep
        with self.lock:
            for kept in (self.nfos, self.posters, self.wides):
                for path in [p for p in kept if path_key(p).startswith(root)]:
                    del kept[path]
            for it in old:
                if now.get(it.iid) != (it.size, it.added):
                    self.lengths.pop(it.iid, None)

    def _dl_locks(self, source: str) -> dict[str, Any]:
        from . import server_downloads
        with self.api.store.lock:
            return server_downloads.locked(self.api.store.settings, source)

    def _dl_now(self, folder: Folder) -> tuple[Any, ...]:
        from . import server_downloads
        return server_downloads.signature(
            folder.path, [self._dl_locks(s) for s in sorted(self._dl_sources)])

    def _downloaded(self, folder: Folder) -> _Found:
        from . import server_downloads
        # As it is before it is read: a download done meanwhile, or a lock
        # changed, is a change since.
        times = server_downloads.signature(folder.path, [])
        locks: dict[str, Any] = {}

        def locks_of(source: str) -> dict[str, Any]:
            if source not in locks:
                locks[source] = self._dl_locks(source)
            return locks[source]
        for marked in (self._unreadable, self._gone):
            marked.discard(folder.fid)
        self._unseen.pop(folder.fid, None)
        before = whole_listing.place(folder.path)
        films, shows, videos, sources = server_downloads.found(folder, locks_of, self.ids)
        got: _Found = films, shows, videos
        found = {it.path for it in [*films, *videos, *(e for s in shows for e in s.episodes)]}
        if not (before is None and whole_listing.moved_away(folder.path, self._mounts.get(folder.fid, ""))
                or self.whole(folder, before, found)) \
                and all(locks_of(s) == held for s, held in self._dl_held.items()):
            # Away, with no category locked since: what was listed stays.
            sources |= set(self._dl_held)
            got = self._with_old(folder, got)
        self._dl_sources = sources
        self._dl_held = {s: locks_of(s) for s in sorted(sources)}
        self._dl_was = (*times, *self._dl_held.values())
        self._set_songs(folder, [])
        return got

    def _walk(self, folder: Folder, folders: list[Folder]) -> _Found | None:
        if folder.kind:
            return self._downloaded(folder)
        self._unreadable.discard(folder.fid)
        self._limited.discard(folder.fid)
        self._video_limited.discard(folder.fid)
        self._left_out.pop(folder.fid, None)
        self._unseen.pop(folder.fid, None)
        before = whole_listing.place(folder.path)
        if before is None and not os.path.isdir(folder.path):
            return self._not_there(folder)
        self._gone.discard(folder.fid)
        state = self._state = library.new_walk(folder.path)
        if self._share_music:
            state["audio_paths"] = []
        state["walker"] = self._walker(folder)
        audio = library.AUDIO_EXTS if self._share_music else ()
        while not (self._stop.is_set() or self.dropped(folder)):
            finished, cut = library.walk_slice(state, seconds=1.0,
                                               media_exts=library.VIDEO_EXTS + audio,
                                               server_limits=self._limits)
            if finished:
                if (cut or state.get("music_limited")) and self._share_music:
                    self._limited.add(folder.fid)
                if cut or state.get("video_limited"):
                    self._video_limited.add(folder.fid)
                break
        if self._stop.is_set() or self.dropped(folder):
            self._due(folder)
            return None
        films, shows, videos = found_in(folder, state, self.ids)

        def lost(path: str, e: OSError) -> None:
            self.lost(folder, path, e)
        films, videos = _plain(films, lost), _plain(videos, lost)
        for show in shows:
            show.episodes = _plain(show.episodes, lost)
        there = self.whole(folder, before, {
            *(it.path for it in [*films, *videos, *(e for s in shows for e in s.episodes)]),
            *state.get("audio_paths", ())})
        if self._dl_root:
            films, videos = self._less_downloads(films), self._less_downloads(videos)
            for show in shows:
                show.episodes = self._less_downloads(show.episodes)
        got = self._with_old(folder, (films, [x for x in shows if x.episodes], videos))
        if there:
            self._forget_read(folder, got)
        if self._share_music and there:
            # The songs may take minutes more: the films do not wait for them.
            self._walked[folder.fid] = (self._clock(), *got)
            self._publish(folders, walking=True)
            from . import server_music
            songs = server_music.scan(self, folder, state, before)
            if songs is None:
                self._due(folder)
                return None
            self._set_songs(folder, self._songs_with_old(folder, songs))
        if folder.fid in self._unreadable:
            self._short[folder.fid] = self._short.get(folder.fid, 0) + 1
        else:
            self._short.pop(folder.fid, None)
        if folder.fid not in self._gone:
            self._keep(folder, got)
        return got

    def _publish(self, folders: list[Folder], walking: bool) -> None:
        from .server_api import version_of
        snap = Snapshot(walking=walking)
        for f in folders:
            got = self._walked.get(f.fid)
            if got is not None:
                _at, films, shows, videos = got
                f.films, f.series, f.videos, f.walked = len(films), len(shows), len(videos), _at
                snap.films.extend(films)
                snap.videos.extend(videos)
                for it in films + videos:
                    snap.items[it.iid] = it
                    snap.by_path.setdefault(path_key(it.path), it)
                for s in shows:
                    snap.series[s.sid] = s
                    for e in s.episodes:
                        snap.items[e.iid] = e
                        snap.by_path.setdefault(path_key(e.path), e)
            snap.folders.append(f)
        snap.version = version_of([f"{f.fid}:{f.walked}:{int(f.kids)}" for f in folders]
                                  + [str(self._songs_read)])
        if self._share_music:
            from . import server_music
            of = (self._songs_read, tuple(f.fid for f in folders))
            snap.music = (self._snap.music if self._index_of == of
                          and self._snap.music is not None else server_music.Index(
                              self.ids, [t for f in folders for t in self._songs.get(f.fid, [])]))
            self._index_of = of
        with self._snap_lock:
            self._snap = _without(snap, self._hid)


# -- what a device sees -------------------------------------------------------------------

def shelf_of(api: Any) -> Shelf | None:
    """The API's library, None while nothing is shared."""
    shelf = getattr(api, "library", None)
    return shelf if isinstance(shelf, Shelf) and shelf.on else None


def _visible(snap: Snapshot, dev: Any) -> set[str]:
    """The folders *dev* sees: every one, a kids device's those for kids."""
    kids = bool(getattr(dev, "kids", False))
    return {f.fid for f in snap.folders if f.kids or not kids}


def _need(api: Any, dev: Any) -> tuple[Shelf, Snapshot, set[str]]:
    shelf = shelf_of(api)
    if shelf is None:
        raise _api_error(404, "not_found", "nothing is shared")
    snap = shelf.snapshot()
    return shelf, snap, _visible(snap, dev)


def backdrop_path(kind: str, ident: str) -> str:
    return f"/api/v1/library/{kind}/{ident}/backdrop"


def poster_path(kind: str, ident: str) -> str:
    return f"/api/v1/library/{kind}/{ident}/poster"


def item_view(it: Item, art: server_art.Source | None = None,
              series_poster: str | None = None) -> dict[str, Any]:
    picture = it.picture or (it.kind == FILM and art and art.offers(
        "vod", it.title, it.year, bool(it.nfo)))
    out: dict[str, Any] = {
        "id": it.iid, "kind": it.kind, "name": it.title, "year": it.year or None,
        "folder": it.fid, "size": it.size or None, "added": it.added or None,
        "format": it.ext.lstrip(".") or None,
        "poster": poster_path("items", it.iid) if picture else series_poster}
    if it.kind == EPISODE:
        out.update({"series": it.sid, "season": it.season, "episode": it.episode})
    if it.collection:
        out["collection"] = it.collection
    return out


def series_view(s: Series, art: server_art.Source | None = None) -> dict[str, Any]:
    seasons = sorted({e.season for e in s.episodes})
    picture = s.picture or (art and art.offers("tv", s.title, has_nfo=bool(s.nfo)))
    return {"id": s.sid, "kind": "series", "name": s.title, "folder": s.fid,
            "seasons": len(seasons), "episodes": len(s.episodes), "added": s.added or None,
            "poster": poster_path("series", s.sid) if picture else None}


def overview(api: Any, dev: Any) -> dict[str, Any]:
    """``GET library``."""
    shelf = shelf_of(api)
    if shelf is None:
        return {"on": False, "walking": False, "folders": []}
    snap = shelf.snapshot()
    seen = _visible(snap, dev)
    return {"on": True, "walking": snap.walking,
            "folders": [{"id": f.fid, "name": f.name, "films": f.films, "series": f.series,
                         "videos": f.videos, **({"kind": f.kind} if f.kind else {})}
                        for f in snap.folders if f.fid in seen]}


def _fold(snap: Snapshot, key: str, name: str) -> str:
    from ..core import palette_match
    got = snap.folded.get(key)
    if got is None:
        got = palette_match.fold(name)
        snap.folded[key] = got
    return got


def listing(api: Any, dev: Any, kind: str, q: dict[str, str]) -> dict[str, Any]:
    """``GET library/films|series|videos``: a page."""
    from ..core import palette_match
    from .server_api import make_cursor, page_limit, read_cursor, version_of
    _shelf, snap, seen = _need(api, dev)
    sort = q.get("sort", "")
    if sort not in SORTS:
        raise _api_error(422, "invalid", "sort is added or name", field="sort")
    limit = page_limit(q)
    folder = q.get("folder")
    if folder is not None and folder not in seen:
        raise _api_error(404, "not_found", "no such folder")
    rows: list[Any]
    if kind == "series":
        rows = [s for s in snap.series.values() if s.fid in seen]
    else:
        rows = [it for it in (snap.films if kind == "films" else snap.videos) if it.fid in seen]
    if folder is not None:
        rows = [r for r in rows if r.fid == folder]
    ident = (lambda r: r.sid) if kind == "series" else (lambda r: r.iid)
    words = palette_match.words(q.get("q") or "")
    if words:
        scored = [(palette_match.score(words, _fold(snap, ident(r), r.title)), n, r)
                  for n, r in enumerate(rows)]
        rows = [r for s, _n, r in sorted((x for x in scored if x[0] > 0),
                                         key=lambda x: (-x[0], x[1]))]
    if sort == "name":
        rows = sorted(rows, key=lambda r: _fold(snap, ident(r), r.title))
    elif sort == "added":
        rows = sorted(rows, key=lambda r: -r.added)
    version = version_of([snap.version, kind, folder or "", sort, " ".join(words),
                          "kids" if getattr(dev, "kids", False) else ""])
    start = read_cursor(q.get("cursor"), version)
    part = rows[start:start + limit]
    end = start + len(part)
    art = _shelf.art.source(api) if kind != "videos" else None
    return {"items": [series_view(r, art) if kind == "series" else item_view(r, art)
                      for r in part],
            "next": make_cursor(version, end) if end < len(rows) else None,
            "total": len(rows), "walking": snap.walking}


# -- kept for the next start (core/library_kept.py) ----------------------------------------

_KEPT_ID = re.compile(r"[ls]_[0-9a-f]{20}")
_Found = tuple[list[Item], list[Series], list[Item]]


def _kept_path(folder: Folder, value: Any) -> str:
    """A kept path where it is spelled inside *folder*, else "" - the disk is
    not asked; a file is opened only after ``_inside``."""
    if not isinstance(value, str) or "\0" in value:
        return ""
    root = os.path.normcase(os.path.normpath(folder.path)).rstrip(os.sep) + os.sep
    return value if os.path.normcase(os.path.normpath(value)).startswith(root) else ""


def _kept_row(folder: Folder, row: Any, cls: Any, skip: str = "") -> Any:
    """An Item or a Series of *folder* as kept in *row*: each field of its
    own type, its words cleaned again, its paths inside the folder."""
    if not isinstance(row, dict):
        return None
    got: dict[str, Any] = {"fid": folder.fid}
    for f in fields(cls):
        value = row.get(f.name)
        if f.name in ("fid", skip) or value is None:
            continue
        if f.type == "int":
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < 1 << 62:
                return None
        elif not isinstance(value, str):
            return None
        elif f.name in ("path", "picture", "nfo"):
            value = _kept_path(folder, value)
        elif f.name in ("iid", "sid"):
            if value and not _KEPT_ID.fullmatch(value):
                return None
        else:
            value = _words(value)
        got[f.name] = value
    try:
        return cls(**got)
    except TypeError:
        return None


def _kept_item(folder: Folder, row: Any, kinds: tuple[str, ...]) -> Item | None:
    it: Item | None = _kept_row(folder, row, Item)
    return it if it is not None and it.iid and it.path and it.kind in kinds \
        and it.ext in library.VIDEO_EXTS else None


def found_kept(folder: Folder, data: dict[str, Any]) -> _Found | None:
    """The films, series and videos of *folder* as kept, None where the list
    is another folder's or does not read."""
    if data.get("root") != folder.path:
        return None
    rows = {k: data.get(k) for k in ("films", "series", "videos")}
    if not all(isinstance(v, list) for v in rows.values()):
        return None
    films = [it for r in rows["films"] or () if (it := _kept_item(folder, r, (FILM,)))]
    videos = [it for r in rows["videos"] or () if (it := _kept_item(folder, r, (VIDEO,)))]
    shows = []
    for r in rows["series"] or ():
        s: Series | None = _kept_row(folder, r, Series, skip="episodes")
        eps = r.get("episodes") if s is not None else None
        if s is None or not s.sid or not isinstance(eps, list):
            continue
        s.episodes = [it for e in eps if (it := _kept_item(folder, e, (EPISODE,))) and it.sid == s.sid]
        if s.episodes:
            shows.append(s)
    return films, shows, videos


def _hidden(path: str) -> bool:
    """A recording hidden from the devices (services/server_rec.py) is no
    file of a shared folder either, where the recordings lie in one."""
    from ..core.recording import is_hidden
    return is_hidden(path)


def may_read(api: Any, dev: Any, it: Item) -> bool:
    """Whether the shared file *it* may be read, and read on, by *dev* (None:
    a device that has no pairing, DLNA's): its folder still shared and one it
    sees, the file not hidden. Asked every second while it is read: what is
    known already and the file's own sidecar, never a walk."""
    shelf = shelf_of(api)
    return shelf is not None and it.fid in _visible(shelf.snapshot(), dev) and not _hidden(it.path)


def _item(api: Any, dev: Any, iid: str) -> tuple[Shelf, Item]:
    shelf, snap, seen = _need(api, dev)
    it = snap.items.get(iid) if iid.startswith("l_") else None
    if it is None or it.fid not in seen or _hidden(it.path):
        raise _api_error(404, "not_found", "no such file")
    return shelf, it


def played(api: Any, it: Item, lasts: float = 0.0) -> Played:
    """The file *it* as the server's own window names it while a device plays
    it: an episode with its show."""
    shelf = shelf_of(api)
    show = shelf.snapshot().series.get(it.sid) if shelf is not None and it.sid else None
    title = it.title
    if show is not None:
        title = f"{show.title} S{it.season:02d}E{it.episode:02d}"
    return Played(it.path, title, lasts)


def _series(api: Any, dev: Any, sid: str) -> tuple[Shelf, Series]:
    shelf, snap, seen = _need(api, dev)
    s = snap.series.get(sid) if sid.startswith("s_") else None
    if s is None or s.fid not in seen:
        raise _api_error(404, "not_found", "no such series")
    return shelf, s


def _nfo(shelf: Shelf, path: str, role: str, until: float = 0.0) -> nfo.Nfo:
    """What the NFO at *path* says; past *until* only one read already."""
    from ..core.recording import _inside
    if not path or not any(_inside(f.path, path) for f in shelf.snapshot().folders):
        return nfo.Nfo()
    with shelf.lock:
        got = shelf.nfos.get(path)
        if got is not None:
            shelf.nfos.move_to_end(path)
            return got
    if until and time.monotonic() >= until:
        return nfo.Nfo()
    try:
        how, data = nfo.look(path)
        out = (nfo.parse(data, role) if data else None) or nfo.Nfo()
    except Exception:  # noqa: BLE001 - somebody else's file
        how, out = nfo.NOTHING, nfo.Nfo()
    if how == nfo.AWAY:
        return out                      # a share asleep: asked again next time
    with shelf.lock:
        shelf.nfos[path] = out
        while len(shelf.nfos) > NFO_KEPT:
            shelf.nfos.popitem(last=False)
    return out


def _nfo_words(shelf: Shelf, path: str, role: str) -> tuple[str, str, str]:
    info = _nfo(shelf, path, role)
    return _words(info.title), str(info.year or ""), nfo.clean_plot(info.plot)[:PLOT_MAX]


def _artwork(shelf: Shelf, src: server_art.Source, entry: Item | Series,
             side: int = 0) -> tuple[str, bytes | None]:
    if isinstance(entry, Series):
        info = _nfo(shelf, entry.nfo, nfo.SHOW)
        try:
            plot, picture = shelf.art.resolve(src, "tv", entry.title, "", info, entry.sid, side)
        except server_art.NotNow:
            picture = shelf.art.poster(src, entry.title, info, entry.sid, side)
            if picture is None:
                raise
            return "", picture
        if side and picture is None:
            picture = shelf.art.poster(src, entry.title, info, entry.sid, side)
        return plot, picture
    if entry.kind == FILM:
        return shelf.art.resolve(src, "vod", entry.title, entry.year,
                                 _nfo(shelf, entry.nfo, nfo.MOVIE), entry.path, side)
    return "", None


def _about(shelf: Shelf, src: server_art.Source, entry: Item | Series,
           ask: bool = True, episodes: bool = False) -> server_art.About:
    """What TMDB, and for a show TVmaze, says of a film or a show; nothing of
    any other file."""
    if isinstance(entry, Series):
        return shelf.art.about(src, "tv", entry.title, "", _nfo(shelf, entry.nfo, nfo.SHOW),
                               entry.sid, ask, episodes)
    if entry.kind == FILM:
        return shelf.art.about(src, "vod", entry.title, entry.year,
                               _nfo(shelf, entry.nfo, nfo.MOVIE), entry.path, ask)
    return server_art.About()


def _wide_file(shelf: Shelf, entry: Item | Series) -> str:
    """The wide picture beside a film or in a show's folder ("" for none),
    its folder listed once in ``WIDE_S``."""
    folder = shelf.snapshot().folder(entry.fid)
    if isinstance(entry, Series):
        ident, name = entry.sid, ""
        where = os.path.dirname(entry.nfo) if entry.nfo else \
            local_art.show_folder(entry.episodes[0].path) if entry.episodes else ""
        if folder is not None and not entry.nfo and path_key(where) == path_key(folder.path):
            return ""                   # loose episodes: the shared folder's own picture
    else:
        ident, name, where = entry.iid, os.path.basename(entry.path), os.path.dirname(entry.path)
        if entry.kind != FILM:
            return ""
    if folder is None or not where:
        return ""
    now = time.monotonic()
    with shelf.lock:
        at, got = shelf.wide_at.get(ident, (0.0, ""))
        if at and now - at < WIDE_S:
            return got
    try:
        hit = local_art.Names(os.listdir(where)).wide(name, library.VIDEO_EXTS)
    except OSError:
        return ""
    got = os.path.join(where, hit) if hit else ""
    if got and not _picture_ok(folder, got):
        got = ""
    with shelf.lock:
        shelf.wide_at[ident] = (now, got)
        shelf.wide_at.move_to_end(ident)
        while len(shelf.wide_at) > NFO_KEPT:
            shelf.wide_at.popitem(last=False)
    return got


def _length(api: Any, shelf: Shelf, it: Item) -> int | None:
    """A video's length in whole minutes as its file says, asked of the
    player once; None when it does not say within ``LENGTH_S``."""
    with shelf.lock:
        got = shelf.lengths.get(it.iid)
    if got is not None:
        return got or None
    folder = shelf.snapshot().folder(it.fid)
    try:
        from ..core import own_convert
        from ..core.recording import _inside
        if folder is None or not _inside(folder.path, it.path) or not own_convert.available():
            return None
        found = own_convert.look(it.path, LENGTH_S)
    except Exception as e:  # noqa: BLE001 - the answer without it
        log.debug("server: a file's length not read (%s)", type(e).__name__)
        return None
    if found is None:
        return None                     # a slow disk, or too much at once: asked again
    seconds = num.number(found[0].seconds, 0.0, lo=0, hi=1e6)
    minutes = max(1, round(seconds / 60)) if seconds else 0
    with shelf.lock:
        shelf.lengths[it.iid] = minutes
        while len(shelf.lengths) > NFO_KEPT:
            shelf.lengths.popitem(last=False)
    return minutes or None


def _tell(shelf: Shelf, art: server_art.Source, entry: Item | Series, info: nfo.Nfo,
          out: dict[str, Any], plot: str, episodes: bool = False) -> None:
    """A title's page put in *out*: the NFO's words, TMDB's for what it
    leaves out - asked only when the plot, or both the genre and the cast,
    are missing, or the plots of a show's *episodes*."""
    need = not plot or not (info.genre or info.cast)
    more = _about(shelf, art, entry, need or episodes, episodes)
    out["plot"] = plot or more.plot[:PLOT_MAX] or None
    if not out["plot"]:
        out["plot"] = _artwork(shelf, art, entry)[0][:PLOT_MAX] or None
    out["genre"] = info.genre or more.genre or None
    out["director"] = info.director or more.director or None
    out["cast"] = info.cast or more.cast or None
    out["rating"] = info.rating or more.rating
    out["minutes"] = info.minutes or more.minutes
    out["credit"] = {"name": "TVmaze", "url": more.credit} if more.credit else None
    series = isinstance(entry, Series)
    ident = entry.sid if isinstance(entry, Series) else entry.iid
    out["backdrop"] = backdrop_path("series" if series else "items", ident) \
        if _wide_file(shelf, entry) or more.wide else None


def _episode_poster(snap: Snapshot, it: Item, art: server_art.Source) -> str | None:
    show = snap.series.get(it.sid)
    if show and show.fid == it.fid and not it.picture:
        return series_view(show, art)["poster"]
    return None


def details(api: Any, dev: Any, iid: str) -> dict[str, Any]:
    """``GET library/items/<id>``."""
    shelf, it = _item(api, dev, iid)
    art = shelf.art.source(api)
    out = item_view(it, art, _episode_poster(shelf.snapshot(), it, art))
    role = nfo.EPISODE if it.kind == EPISODE else nfo.MOVIE
    title, year, plot = _nfo_words(shelf, it.nfo, role)
    if title and it.kind != EPISODE:
        out["name"] = title
    if year and not out.get("year"):
        out["year"] = year
    _tell(shelf, art, it, _nfo(shelf, it.nfo, role), out, it.plot or plot)
    if it.kind == EPISODE:
        show = shelf.snapshot().series.get(it.sid)
        there = shelf.art.show(art, show.title, "", _nfo(shelf, show.nfo, nfo.SHOW), show.sid,
                               ask=False) if show and show.fid == it.fid else None
        more = there.episodes.get((it.season, it.episode)) if there else None
        if there and more and not (out["plot"] and out["minutes"]):
            out["plot"] = out["plot"] or more.plot or None
            out["minutes"] = out["minutes"] or more.minutes
            out["credit"] = {"name": "TVmaze", "url": there.link}
        if show and show.fid == it.fid and (
                _wide_file(shelf, show) or _about(shelf, art, show, ask=False).wide):
            out["backdrop"] = backdrop_path("series", show.sid)
    if not out["minutes"]:
        out["minutes"] = _length(api, shelf, it)
    out["resume"] = file_points(api, dev, [it]).get(it.iid)
    return out


def series_answer(api: Any, dev: Any, sid: str) -> dict[str, Any]:
    """``GET library/series/<id>``: the series and its seasons' episodes."""
    shelf, s = _series(api, dev, sid)
    art = shelf.art.source(api)
    out = series_view(s, art)
    title, year, plot = _nfo_words(shelf, s.nfo, nfo.SHOW)
    if title:
        out["name"] = title
    out["year"] = s.year or year or None
    shown = s.episodes[:EPISODES_MAX]
    until = time.monotonic() + EPISODE_NFO_S
    told = [(e, _nfo(shelf, e.nfo, nfo.EPISODE, until) if e.nfo else nfo.Nfo()) for e in shown]
    info = _nfo(shelf, s.nfo, nfo.SHOW)
    _tell(shelf, art, s, info, out, s.plot or plot,
          episodes=any(not (e.plot or i.plot) for e, i in told))
    there = shelf.art.show(art, s.title, "", info, s.sid, ask=False)
    seasons: dict[int, list[dict[str, Any]]] = {}
    where = file_points(api, dev, shown)
    for e, i in told:
        view = item_view(e, series_poster=out["poster"])
        more = there.episodes.get((e.season, e.episode)) if there else None
        view["plot"] = e.plot or i.plot[:PLOT_MAX] or (more.plot if more else "") or None
        view["minutes"] = i.minutes or (more.minutes if more else None)
        view["resume"] = where.get(e.iid)
        seasons.setdefault(e.season, []).append(view)
    out["seasons_list"] = [{"season": n, "episodes": eps} for n, eps in sorted(seasons.items())]
    return out


# -- the file and its picture ----------------------------------------------------------------

def serve(h: Any, it: Item, head: bool,
          alive: Callable[[], bool] | None = None, tagged: bool = False) -> None:
    """The file *it* to handler *h*: only inside its shared folder by every
    spelling, never through a link, whole or one range; *alive* asked as it
    is read, a no ending it; *tagged* with its ETag."""
    from ..core.recording import _inside
    from . import server_rec
    snap = shelf_of(h.api)
    folder = snap.snapshot().folder(it.fid) if snap is not None else None
    if folder is None or not _inside(folder.path, it.path):
        raise _api_error(404, "not_found", "no such file")
    tag = server_rec.file_tag(h.api, it.path) if tagged else None
    if it.kind == "song":
        from .server_music import mime
        server_rec.serve_file(h, it, head, ctype=mime(it.ext), alive=alive, tag=tag)
    else:
        server_rec.serve_file(h, it, head, alive=alive, tag=tag)


def still_yours(h: Any, dev: Any, iid: str) -> Callable[[], bool]:
    """Whether the device that asked for file *iid* may still read it - its
    token not revoked or replaced, the file still shared and still one it
    sees (a device made a kids one since sees less): a download of hours
    ends with the pairing, not at its end."""
    api = h.api
    token, who = h._token_now, str(h.client_address[0])

    def alive() -> bool:
        if not api.holds(dev, token, who):
            return False
        now = dev if getattr(dev, "local", False) else api.store.get(dev.id)
        if now is None:
            return False
        try:
            _item(api, now, iid)
        except Exception:
            return False
        return True
    return alive


def _picture_ok(folder: Folder | None, path: str) -> bool:
    """A picture's path inside its shared folder, by every spelling, a
    plain file of a picture's kind."""
    if folder is None or not path or not path.lower().endswith(_PICTURE_EXTS):
        return False
    from ..core.recording import _inside
    return _inside(folder.path, path)


def poster_bytes(shelf: Shelf, folder: Folder | None, path: str,
                 wide: bool = False) -> bytes | None:
    """The picture at *path* as a JPEG at most POSTER_SIDE, kept POSTERS_KEPT;
    a *wide* one at most WIDE_SIDE, kept WIDES_KEPT."""
    kept, most, side = (shelf.wides, WIDES_KEPT, WIDE_SIDE) if wide \
        else (shelf.posters, POSTERS_KEPT, POSTER_SIDE)
    with shelf.lock:
        if path in kept:
            kept.move_to_end(path)
            return kept[path]
    data: bytes | None = None
    if _picture_ok(folder, path):
        from ..core import picture_files
        from . import server_lineup
        raw = picture_files.read_file(path, POSTER_READ_MAX, follow=False)
        data = server_lineup.to_picture(raw, side, "JPEG") if raw else None
    if data is None:
        return None                     # a folder asleep has it again in a moment
    with shelf.lock:
        kept[path] = data
        while len(kept) > most:
            kept.popitem(last=False)
    return data


def _picture_busy() -> Exception:
    return _api_error(503, "busy", "the picture cannot be had now - ask again in a moment",
                      headers={"Retry-After": "10"})


def poster(h: Any, kind: str, ident: str, method: str, dev: Any) -> None:
    from . import server_lineup
    entry: Item | Series
    if kind == "items":
        shelf, entry = _item(h.api, dev, ident)
    else:
        shelf, entry = _series(h.api, dev, ident)
    folder = shelf.snapshot().folder(entry.fid)
    if isinstance(entry, Item) and entry.kind == EPISODE and not entry.picture:
        show = shelf.snapshot().series.get(entry.sid)
        if show and show.fid == entry.fid:
            entry = show
    data = poster_bytes(shelf, folder, entry.picture) if entry.picture else None
    if data is None and folder is not None:
        try:
            _, data = _artwork(shelf, shelf.art.source(h.api), entry, POSTER_SIDE)
        except server_art.NotNow:
            raise _picture_busy() from None
    if data is None and entry.picture and folder is not None and not os.path.isdir(folder.path):
        raise _picture_busy()           # its folder does not answer now
    if data is None:
        raise _api_error(404, "not_found", "no such picture")
    server_lineup.serve_png(h, data, method, "image/jpeg")


def backdrop(h: Any, kind: str, ident: str, method: str, dev: Any) -> None:
    """``GET library/<items|series>/<id>/backdrop``: the wide picture beside
    a film or in a show's folder, else TMDB's; an episode's is its show's."""
    from . import server_lineup
    entry: Item | Series
    if kind == "items":
        shelf, entry = _item(h.api, dev, ident)
        if entry.kind == EPISODE:
            show = shelf.snapshot().series.get(entry.sid)
            if show and show.fid == entry.fid:
                entry = show
    else:
        shelf, entry = _series(h.api, dev, ident)
    folder = shelf.snapshot().folder(entry.fid)
    path = _wide_file(shelf, entry)
    data = poster_bytes(shelf, folder, path, wide=True) if path else None
    if data is None and folder is not None:
        url = _about(shelf, shelf.art.source(h.api), entry).wide
        where = entry.sid if isinstance(entry, Series) else entry.path
        try:
            data = shelf.art.wide(url, where, entry.title, WIDE_SIDE) if url else None
        except server_art.NotNow:
            raise _picture_busy() from None
    if data is None and path and folder is not None and not os.path.isdir(folder.path):
        raise _picture_busy()
    if data is None:
        raise _api_error(404, "not_found", "no such picture")
    server_lineup.serve_png(h, data, method, "image/jpeg")


# -- a play (services/server_transcode.py) ----------------------------------------------------

def begin_play(h: Any, dev: Any, iid: str) -> None:
    """``POST library/items/<id>/play`` ``{"can": [...], "start": s,
    "max_height", "max_bitrate", "burn"}``: the file as it is or HLS made of
    it, as the device plays and asks (201)."""
    _shelf, it = _item(h.api, dev, iid)
    out = start_play(h, dev, it.iid, it.path)
    out["resume"] = file_points(h.api, dev, [it]).get(it.iid)
    h._send(201, out)


def start_play(h: Any, dev: Any, iid: str, path: str) -> dict[str, Any]:
    """The play the body of *h* asks for of the file at *path*, which *dev*
    was seen to be allowed, begun: the answer, with its address. A
    recording's (services/server_rec.py) too."""
    from ..core.num import number
    from . import server_transcode as st
    body = h._read_body()
    if body is None:
        body = {}
    if not isinstance(body, dict):
        raise _api_error(400, "bad_request", "the body is a JSON object")
    raw_can = body.get("can")
    if raw_can is not None and (not isinstance(raw_can, list) or len(raw_can) > st.CAN_MAX):
        raise _api_error(422, "invalid", "can is a list of formats", field="can")
    start = number(body.get("start"), 0.0, lo=0.0, hi=st.START_MAX)
    if start is None:
        start = 0.0
    plays = st.plays_of(h.api)
    play, key = plays.begin(dev, iid, path, st.can_of(raw_can or []), float(start), wish=st.wish_of(body))
    from . import server_subtitles as ss
    from .server_api import PREFIX
    out = st.view(play)
    here = f"{PREFIX}library/play/{play.id}/{key}/"
    if play.how == st.FILE:
        tail = "file"
        out["subtitles"] = [ss.view(t, f"{here}{t.id}.vtt") for t in play.subs]
    else:
        tail = ss.MASTER if play.master else "index.m3u8"
    out["url"] = here + tail
    return out


def _is_recording(play: Any) -> bool:
    return str(play.iid).startswith("r_")


def _played_as(api: Any, play: Any, it: Any) -> Played:
    """What *play* plays, as the server's own window names it."""
    if _is_recording(play):
        return Played(it.path, it.title)
    return played(api, it, play.duration or 0.0 if play.iid.startswith("t_") else 0.0)


def _read_on(h: Any, plays: Any, play: Any) -> Callable[[], bool]:
    """Whether a recording's play may still be read: not ended, its device
    paired and allowed it (server_rec.may_read_on); the play renewed as it is read."""
    from . import server_rec
    api = h.api

    def alive() -> bool:
        if play.ended or not server_rec.may_read_on(api, play.device_id, play.path):
            return False
        plays.touch(play)
        return True
    return alive


def _play_on(h: Any, plays: Any, play: Any) -> Callable[[], bool]:
    """Whether a file's or a song's play may still be read, as ``still_yours``
    says of a download: its device paired with the token it began it with, the
    file still shared with it. One that idled out while its player was paused
    reads on."""
    from . import server_music
    api = h.api

    def alive() -> bool:
        now = api.store.get(play.device_id)
        if now is None or now.token_sha256 != play.token:
            return False
        try:
            if play.iid.startswith("t_"):
                server_music.item(api, now, play.iid)
            else:
                _item(api, now, play.iid)
        except Exception:  # noqa: BLE001 - not its to read any more
            return False
        plays.touch(play)
        return True
    return alive


def play_route(h: Any, dev: Any, method: str, pid: str) -> None:
    """``GET library/play/<id>`` (renews it while paused) and ``DELETE``
    (ends it): the device's own play alone."""
    from . import server_transcode as st
    plays = st.plays_of(h.api)
    play = plays.get(pid)
    if play is None or play.device_id != dev.id:
        raise _api_error(404, "not_found", "no such play")
    h._only(method, "GET", "DELETE")
    if method == "DELETE":
        plays.end(play)
        h._send(200, {"ended": play.id})
        return
    plays.touch(play)
    h._send(200, st.view(play))


def by_key(h: Any, route: str, method: str) -> bool:
    """``GET library/play/<id>/<key>/<name>`` (``HEAD`` too): a play's file
    or HLS opened by its own key alone, as a session's stream is
    (server_sessions.by_key): a wrong key for a play there is is a 401
    counted as a wrong token; a play that is gone a 404, never counted; its
    playlist or init segment while it still starts a 503 ``starting``
    with Retry-After (server_transcode.STARTS)."""
    if not route.startswith("library/play/"):
        return False
    bits = route[len("library/play/"):].split("/")
    if len(bits) != 3:
        return False
    from ..core import home_gate
    from . import server_transcode as st
    h._only(method, "GET", "HEAD")
    api = h.api
    pid, key, name = bits
    plays = st.plays_of(api)
    play = plays.by_key(pid, key)
    if play is None and not plays.live(pid):
        raise _api_error(404, "not_found", "no such play")
    if play is None:
        who = str(h.client_address[0])
        outside = bool(getattr(h, "_outside", False))
        limiter = h._limiter() if hasattr(h, "_limiter") else api.limiter
        home_gate.wrong_token(limiter, who, h.headers,
                              here=home_gate.this_computer(who) and not outside,
                              said="server API: an address on the network kept guessing a "
                                   "play's key")
        time.sleep(0.25)
        raise _api_error(401, "unauthorized", "this key opens nothing")
    owner = api.store.get(play.device_id)
    it: Any
    try:
        if play.iid.startswith("t_"):
            from . import server_music
            it = server_music.item(api, owner, play.iid)
        elif _is_recording(play):
            from . import server_rec
            it = server_rec.seen_recording(api, owner, play.iid)
        else:
            _shelf, it = _item(api, owner, play.iid)
    except Exception:
        plays.end(play)                 # no longer shared with it
        raise
    plays.touch(play)
    head = method == "HEAD"
    if play.how == st.FILE:
        if name == "file" and _is_recording(play):
            from . import server_rec
            with api.home.media_traffic.reading(h, owner, "recording", Played(it.path, it.title)):
                server_rec.serve_file(h, it, head, alive=_read_on(h, plays, play))
        elif name == "file":
            with api.home.media_traffic.reading(h, owner, "library", _played_as(api, play, it)):
                serve(h, it, head, alive=_play_on(h, plays, play))
        else:
            _file_subtitles(h, play, name, head)
        return True
    if _hls_subtitles(h, play, name, head):
        return True
    if not st.NAMES.fullmatch(name):
        raise _api_error(404, "not_found", "no such thing")
    path = st.wait_for(play, name)
    if path is None:
        if play.failed:
            raise _api_error(502, play.failed, "the server could not convert the file")
        if name in st.STARTS and play.making:
            raise _api_error(503, "starting", "the server is still starting this play",
                             headers={"Retry-After": str(st.STARTING_RETRY_S)})
        raise _api_error(404, "not_found", "not made yet")
    from . import server_rec
    with api.home.media_traffic.reading(h, owner,
                                        "recording" if _is_recording(play) else "library",
                                        _played_as(api, play, it)):
        server_rec.serve_file(h, _HlsFile(path), head,
                              ctype=st.type_of(name))
    return True


def serve_text(h: Any, text: str, head: bool, ctype: str) -> None:
    """Words the server made for a play (a playlist, WebVTT) to *h*, never
    kept by the device: a playlist grows, a segment of a track still read
    may be whole later."""
    from .server_api import SAFE_HEADERS
    data = text.encode("utf-8")
    h.send_response(200)
    h.send_header("Content-Type", ctype)
    h.send_header("Content-Length", str(len(data)))
    for k, v in {**SAFE_HEADERS, "Cache-Control": "no-store",
                 "X-dopeIPTV-Server": h.api.home.mark}.items():
        h.send_header(k, v)
    if h.close_connection:
        h.send_header("Connection", "close")
    h.end_headers()
    if not head:
        h.wfile.write(data)


def _beside_cues(api: Any, play: Any, t: Any) -> tuple[Any, ...]:
    """The cues of the file beside a play's file, read once: inside its
    shared folder - a recording's in the recording's own - by every
    spelling, never through a link."""
    if t.cues is not None:
        return t.cues
    if _is_recording(play):
        root = os.path.dirname(play.path)
    else:
        shelf = shelf_of(api)
        owner = api.store.get(play.device_id)
        _s, it = _item(api, owner, play.iid)
        folder = shelf.snapshot().folder(it.fid) if shelf is not None else None
        root = folder.path if folder is not None else ""
    t.cues = _cues_of(root, t)
    return t.cues


def _cues_of(root: str, t: Any) -> tuple[Any, ...]:
    """The cues of the subtitle file *t*, inside *root* by every spelling."""
    from ..core.recording import _inside
    from . import server_subtitles as ss
    data = ss.read_file(t.path) if root and _inside(root, t.path) else None
    if data is None:
        raise _api_error(404, "not_found", "no such subtitles")
    return ss.parse(ss.decode(data), t.kind)


def subtitles(h: Any, method: str, path: str, root: str, here: str, name: str) -> None:
    """The subtitle files beside the file at *path* without a play, for a
    device that keeps it: their list (*name* ""), or one of them whole as
    WebVTT; *here* the address of the list, *root* the folder they must be in."""
    from . import server_subtitles as ss
    h._only(method, "GET", "HEAD") if name else h._only(method, "GET")
    tracks = ss.tracks_for(path)
    if not name:
        h._send(200, {"items": [ss.view(t, f"{here}/{t.id}.vtt") for t in tracks]})
        return
    m = ss.FILE_NAME.fullmatch(name)
    t = ss.track_by(tracks, m.group(1)) if m else None
    if t is None:
        raise _api_error(404, "not_found", "no such subtitles")
    serve_text(h, ss.whole(_cues_of(root, t)), method == "HEAD", ss.VTT_TYPE)


def _inside_cues(play: Any, t: Any) -> tuple[Any, ...]:
    """The cues so far of a track inside a play's file, in the file's own
    time. They come with the picture: what its playlist names, the cues of
    are here."""
    from . import server_subtitles as ss
    kept = play.inside.get(t.index)
    if kept is None:
        return ()
    return tuple(ss.Cue(c.start + play.begins, c.end + play.begins, c.text) for c in kept.cues())


def _file_subtitles(h: Any, play: Any, name: str, head: bool) -> None:
    """``sN.vtt`` of a play of a file as it is: the file beside it whole."""
    from . import server_subtitles as ss
    m = ss.FILE_NAME.fullmatch(name)
    t = ss.track_by(play.subs, m.group(1)) if m else None
    if t is None or t.source != ss.BESIDE:
        raise _api_error(404, "not_found", "no such thing")
    serve_text(h, ss.whole(_beside_cues(h.api, play, t)), head, ss.VTT_TYPE)


def _picture_segments(play: Any) -> Any:
    """The picture's playlist as the subtitles follow it, waited for as
    the picture's is; a 503 while the play starts."""
    from . import server_subtitles as ss
    from . import server_transcode as st
    path = st.wait_for(play, "index.m3u8")
    if path is None:
        if play.failed:
            raise _api_error(502, play.failed, "the server could not convert the file")
        if play.making:
            raise _api_error(503, "starting", "the server is still starting this play",
                             headers={"Retry-After": str(st.STARTING_RETRY_S)})
        raise _api_error(404, "not_found", "not made yet")
    data = ss.read_file(path, 16 * 1024 * 1024)
    return ss.segments_of((data or b"").decode("utf-8", "replace"))


def _hls_subtitles(h: Any, play: Any, name: str, head: bool) -> bool:
    """A play's master playlist, a track's playlist or one of its
    segments; False for any other name."""
    from . import server_subtitles as ss
    from . import server_transcode as st
    if name == ss.MASTER:
        _picture_segments(play)         # its 503 while the play starts, as index.m3u8's
        own = st.wait_for(play, ss.MASTER)
        data = ss.read_file(own, 1024 * 1024) if own else None
        if not data:
            raise _api_error(404, "not_found", "not made yet")
        serve_text(h, ss.master(data.decode("utf-8", "replace"), play.subs, play.rate), head,
                   ss.PLAYLIST_TYPE)
        return True
    m = ss.TRACK_NAME.fullmatch(name)
    if m is not None:
        t = ss.track_by(play.subs, m.group(1))
        if t is None:
            raise _api_error(404, "not_found", "no such thing")
        serve_text(h, ss.track_playlist(t, _picture_segments(play)), head, ss.PLAYLIST_TYPE)
        return True
    m = ss.SEGMENT_NAME.fullmatch(name)
    if m is None:
        return False
    t = ss.track_by(play.subs, m.group(1))
    window = _picture_segments(play).window(int(m.group(2))) if t is not None else None
    if t is None or window is None:
        raise _api_error(404, "not_found", "no such thing")
    t0, t1 = window
    cues = (_beside_cues(h.api, play, t) if t.source == ss.BESIDE
            else _inside_cues(play, t))
    serve_text(h, ss.segment(cues, play.begins, t0, t1), head, ss.VTT_TYPE)
    return True


@dataclass(frozen=True)
class _HlsFile:
    path: str

    @property
    def ext(self) -> str:
        return os.path.splitext(self.path)[1].lower()


# -- where a file got to (section 19.5) -------------------------------------------------------

def local_source(api: Any) -> str:
    """The source whose resume points hold the files': the one the app uses
    now - Local files keeps a file's point in its store ("" for none).
    LookupError where the host keeps no resume points."""
    host = getattr(getattr(api, "home", None), "host", None)
    ask = getattr(host, "local_source", None)
    if not callable(ask) or not callable(getattr(host, "resume_call", None)):
        raise LookupError("this server keeps no resume points")
    got = ask()
    return got if isinstance(got, str) else ""


def keeps_points(api: Any) -> bool:
    """Whether ``info`` names CAPABILITY_RESUME: the library is on and the
    host keeps resume points."""
    host = getattr(getattr(api, "home", None), "host", None)
    return (shelf_of(api) is not None and callable(getattr(host, "local_source", None))
            and callable(getattr(host, "resume_call", None)))


def _kept_points(store: Any) -> dict[str, tuple[float, float, int]]:
    """Every file's point *store* keeps, by ``path_key``: (where, length, when)."""
    out: dict[str, tuple[float, float, int]] = {}
    for key, pos, dur, at in store.positions(POINTS_GROUP):
        if isinstance(key, str) and key:
            out[path_key(key)] = (pos, dur, at)
    return out


def file_points(api: Any, dev: Any, items: list[Item]) -> dict[str, dict | None]:
    """Where the profile *dev* watches as got to in each of *items*, by id:
    {} without a profile, or when the host could not tell (never in the way
    of what asks)."""
    from . import server_continue as sc
    if not items:
        return {}
    p = sc.viewer(api, dev)
    if p is None:
        return {}
    try:
        kept = sc.call(api, p.id, local_source(api), _kept_points)
    except Exception as e:  # noqa: BLE001 - the answer without them
        log.debug("server: files' resume points not read (%s)", type(e).__name__)
        return {}
    if not isinstance(kept, dict):
        return {}
    out: dict[str, dict | None] = {}
    for it in items:
        got = kept.get(path_key(it.path))
        out[it.iid] = sc.point(*got) if got is not None else None
    return out


def _unavailable(e: Exception) -> Exception:
    if isinstance(e, LookupError):
        return _api_error(501, "unavailable", "this server keeps no resume points")
    log.info("server: a file's resume point not kept (%s)", type(e).__name__)
    return _api_error(503, "unavailable", "the resume point was not kept",
                      headers={"Retry-After": "5"})


def report_position(h: Any, dev: Any, pid: str) -> None:
    """``PUT library/play/<play>/position`` ``{"position", "length"}``:
    where the device's own play is, kept for the profile it watches as
    under its file; the play renewed. ``kept``: whether a point stands now
    (none in the first minute and from 95 % on)."""
    from . import server_continue as sc
    from . import server_transcode as st
    plays = st.plays_of(h.api)
    play = plays.get(pid)
    if play is None or play.device_id != dev.id:
        raise _api_error(404, "not_found", "no such play")
    pos, length = sc.position_of(h._read_body())
    if _is_recording(play):             # none is kept here for a recording
        plays.touch(play)
        h._send(200, {"kept": False})
        return
    _shelf, it = _item(h.api, dev, play.iid)
    p = sc._must_viewer(h.api, dev)
    plays.touch(play)
    path = it.path

    def keep(store: Any) -> bool:
        store.record(POINTS_GROUP, path, pos, length)
        return path_key(path) in _kept_points(store)
    try:
        kept = bool(sc.call(h.api, p.id, local_source(h.api), keep))
    except Exception as e:  # noqa: BLE001 - said as unavailable
        raise _unavailable(e) from e
    h._send(200, {"kept": kept})


def report_left(h: Any, dev: Any, iid: str) -> None:
    """``PUT library/items/<id>/position`` ``{"position", "length", "at"}``:
    where a file the device kept was left while the server was out of reach,
    *at* (Unix time; one ahead of this clock is now). The later of it and
    what the profile has stands - a file finished or taken off the list since
    has none: ``resume`` is that, ``kept`` whether there is one - a play's rule (``report_position``)."""
    from . import server_continue as sc
    body = h._read_body()
    if not isinstance(body, dict) or set(body) != {"position", "length", "at"}:
        raise _api_error(422, "invalid", "position, length and at, in seconds")
    at = body.pop("at")
    if isinstance(at, bool) or not isinstance(at, (int, float)) or not 0 < at < 10 ** 11:
        raise _api_error(422, "invalid", "at is a Unix time in seconds", field="at")
    pos, length = sc.position_of(body)
    _shelf, it = _item(h.api, dev, iid)
    p = sc._must_viewer(h.api, dev)
    path, left = it.path, min(int(at), int(time.time()))

    def keep(store: Any) -> tuple[float, float, int] | None:
        have = _kept_points(store).get(path_key(path))
        # Whole seconds are kept: of two in one, a finished one stands.
        if have[2] <= left if have is not None else store.ended_at(POINTS_GROUP, path) < left:
            store.record(POINTS_GROUP, path, pos, length, at=left)
        return _kept_points(store).get(path_key(path))
    try:
        got = sc.call(h.api, p.id, local_source(h.api), keep)
    except Exception as e:  # noqa: BLE001 - said as unavailable
        raise _unavailable(e) from e
    stands = sc.point(*got) if got is not None else None
    h._send(200, {"kept": stands is not None, "resume": stands})


def continue_answer(api: Any, dev: Any) -> dict[str, Any]:
    """``GET library/continue``: the files under way that *dev* sees, newest
    first, at most server_continue.CONTINUE_MAX - each as listed, with its
    ``resume`` and ``"library": true`` (an episode its series' name too)."""
    from . import server_continue as sc
    _shelf, snap, seen = _need(api, dev)
    art = _shelf.art.source(api)
    p = sc._must_viewer(api, dev)
    try:
        rows = sc.call(api, p.id, local_source(api),
                       lambda store: list(store.positions(POINTS_GROUP)))
    except LookupError:
        rows = []
    out: list[dict[str, Any]] = []
    done: set[str] = set()
    ordered = sorted((r for r in rows if isinstance(r, tuple) and len(r) == 4),
                     key=lambda r: -(r[3] if isinstance(r[3], int) else 0))
    for key, pos, dur, at in ordered:
        if len(out) >= sc.CONTINUE_MAX:
            break
        it = snap.by_path.get(path_key(key)) if isinstance(key, str) else None
        if it is None or it.fid not in seen or it.iid in done:
            continue
        where = sc.point(pos, dur, at)
        if where is None or where["position"] >= where["length"]:
            continue
        done.add(it.iid)
        entry = item_view(it, art, _episode_poster(snap, it, art))
        entry.update(resume=where, library=True)
        if it.kind == EPISODE:
            show = snap.series.get(it.sid)
            entry["series_name"] = show.title if show is not None else None
        out.append(entry)
    return {"items": out}


def drop_point(api: Any, dev: Any, iid: str) -> None:
    """``DELETE library/continue/<id>``: a file off the profile's Continue
    watching, here and in the app."""
    from . import server_continue as sc
    _shelf, it = _item(api, dev, iid)
    p = sc._must_viewer(api, dev)
    path = it.path

    def clear(store: Any) -> None:
        for key, _pos, _dur, _at in list(store.positions(POINTS_GROUP)):
            if isinstance(key, str) and path_key(key) == path_key(path):
                store.clear(POINTS_GROUP, key)
    try:
        sc.call(api, p.id, local_source(api), clear)
    except Exception as e:  # noqa: BLE001 - said as unavailable
        raise _unavailable(e) from e


# -- the routes ------------------------------------------------------------------------------

def answer(h: Any, route: str, method: str, dev: Any, q: dict[str, str]) -> bool:
    """The library's routes for handler *h*."""
    first, _, rest = route.partition("/")
    if first == "music":
        from . import server_music
        return server_music.answer(h, rest, method, dev, q)
    if first != "library":
        return False
    api = h.api
    if by_key(h, route, method):
        return True                     # a device that sent its token beside the key
    if rest == "rescan":
        h._only(method, "POST")
        h._need(dev, "admin")
        shelf = shelf_of(api)
        if shelf is None:
            raise _api_error(404, "not_found", "nothing is shared")
        shelf.rescan()
        h._send(202, {"walking": True})
        return True
    h._need(dev, "watch")
    bits = rest.split("/") if rest else []
    if not bits:
        h._only(method, "GET")
        h._send(200, overview(api, dev))
    elif len(bits) == 1 and bits[0] in KINDS:
        h._only(method, "GET")
        h._send(200, listing(api, dev, bits[0], q), compress=True)
    elif len(bits) == 2 and bits[0] == "series":
        h._only(method, "GET")
        h._send(200, series_answer(api, dev, bits[1]), compress=True)
    elif len(bits) == 2 and bits[0] == "items":
        h._only(method, "GET")
        h._send(200, details(api, dev, bits[1]))
    elif len(bits) == 3 and bits[0] == "items" and bits[2] == "file":
        h._only(method, "GET", "HEAD")
        _shelf, it = _item(api, dev, bits[1])
        with api.home.media_traffic.reading(h, dev, "library", played(api, it)):
            serve(h, it, method == "HEAD", alive=still_yours(h, dev, it.iid), tagged=True)
    elif len(bits) in (3, 4) and bits[0] == "items" and bits[2] == "subtitles":
        shelf, it = _item(api, dev, bits[1])
        folder = shelf.snapshot().folder(it.fid)
        subtitles(h, method, it.path, folder.path if folder is not None else "",
                  f"/api/v1/library/items/{it.iid}/subtitles", bits[3] if len(bits) == 4 else "")
    elif len(bits) == 3 and bits[0] in ("items", "series") and bits[2] == "backdrop":
        h._only(method, "GET", "HEAD")
        backdrop(h, bits[0], bits[1], method, dev)
    elif len(bits) == 3 and bits[0] in ("items", "series") and bits[2] == "poster":
        h._only(method, "GET", "HEAD")
        poster(h, bits[0], bits[1], method, dev)
    elif len(bits) == 3 and bits[0] == "items" and bits[2] == "position":
        h._only(method, "PUT")
        report_left(h, dev, bits[1])
    elif len(bits) == 3 and bits[0] == "items" and bits[2] == "play":
        h._only(method, "POST")
        begin_play(h, dev, bits[1])
    elif len(bits) == 2 and bits[0] == "play":
        play_route(h, dev, method, bits[1])
    elif len(bits) == 3 and bits[0] == "play" and bits[2] == "position":
        h._only(method, "PUT")
        report_position(h, dev, bits[1])
    elif bits == ["continue"]:
        h._only(method, "GET")
        h._send(200, continue_answer(api, dev))
    elif len(bits) == 2 and bits[0] == "continue":
        h._only(method, "DELETE")
        drop_point(api, dev, bits[1])
        h._send(204, None)
    else:
        raise _api_error(404, "not_found", "no such thing")
    return True
