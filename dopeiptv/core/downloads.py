"""Downloads: films and episodes kept on this computer, to watch without the
network. No Qt.

**The queue.** One job at a time - one connection to the provider, as the
account allows, in the order they were added - or the person's own: a job
that waits, is paused or failed moves one place up or down, or next, right
after the one running (``move``, ``moves``); the one running never moves.
A job is a film or an episode of a source, kept by the
source's id, the title's stream id and its kind - never by its address: an
Xtream address holds the login, and nothing with a login is written to disk
outside the settings files. The address is asked of the source's client as
the job starts (``Downloads.resolve``, the window's: a recording asks for
its address so too), off the window's thread.

**The bytes.** Fetched through the app's own request path with its guards -
core/dvr_ingest.open_for: the source's route, user agent, headers and
proxy as the player has them, a login in the address answered as the
server asks, every connection and redirect judged by core/dest_guard.py,
nothing sent to dopeiptv.org that holds a login (core/site_out.py). HTTP
Range carries on a download that was cut; a server that ignores it is read
from the start again (``MAX_RESTARTS`` times at most, then it is said). The
bytes go to ``<name>.part``, renamed only once whole (Content-Length matched
where it was given). An answer that is no video - a web page, a few
kilobytes of an error - is refused as the rewind buffer refuses one
(dvr_ingest.not_a_stream). An HLS film (an .m3u8) is read by the app's
own player through the app's bridge (core/own_recorder.py), no faster than
the pace below lets it, and saved as MP4 the way a recording is
(core/rec_mp4.remux); it cannot be carried on where it was cut - a pause
starts it again.

**The files.** In the downloads folder (``DIR_KEY``; by default a folder in
the person's own videos folder, ``default_folder``): films under Movies,
episodes under Series/<the series>, each name made from the title through
recording's safe_filename, every folder on the way checked as recording's
_stays_inside does (no link that leads out of the downloads folder). Beside
each file a sidecar (``<file>.dl.json``) with what offline mode needs and
nothing else: the kind, the source's id and the name the person gave it
(never one that holds a login: ``clean_meta``), the stream id and the
playback key, the title, year, plot, length and category, the poster as a
file of its own beside it (its name, never its address), and for an
episode its series (id, title, plot, category, its poster's file), season,
number and title. No address, no login, no account (``SIDECAR_FIELDS``).
What is downloaded is read back from the sidecars (``scan``): the disk is
the index - read as from outside, its numbers in range or none.

**Space.** The downloads together stay within the person's limit
(``CAP_KEY``, 50 GB by default, 0 for none), and never leave less than
recording's DISK_FLOOR free on their disk: a job past either stops and
says so (its .part kept, Try again carries it on once there is room).

**The pace.** A download reads about as fast as a person watching it a few
times over would, not as fast as the line allows: ``PACE_TIMES`` its own
bit rate (its size over its length), within ``PACE_MIN`` and ``PACE_MAX``,
``PACE_UNKNOWN`` when its length is not known (``pace_rate``, ``Pace``) -
a provider sees a viewer, never a burst no player makes. After one is done
the next waits ``REST_S`` (a series' episodes are not fetched back to
back). Settings > Recording > Downloads' "Download at full speed"
(``FULL_KEY``, off by default) takes both away. The speed over the last
seconds and the rest still to go are the window's to show (``speed``,
``rest_left``).

**Privacy and the account.** No job starts, and none runs on, while private
viewing is on (it waits, and carries on after). The window says per job
whether it may run now (``holds``): a download gives way to everything else
of the app's on its account - a known limit with no room, or none known
while something else of the app's uses it - and goes on once there is room
(core/connections.py counts the rest). Titles go to the log through
privacy.for_log. The queue and the folder are this computer's: never
synced (core/sync.py), never in a backup (core/backup.py).

**The home server's library.** A paired dopeIPTV home server's own file
is a job of its own source (``server_source``: the server's id, never a
provider's), kept by its library id; as it starts its bytes - the original
file, never converted - are asked of the server link over the pinned key
(``Server``, core/server_download.py: the token in its header alone, never
an address written down), Range carrying on a cut, the sidecar's words and
posters asked there too. The server's word that it may not be had
(``Refused``: unpaired, no right to watch, no longer shared) ends it at
once. One at a time with the rest; no pace and no rest after it - the
person's own server, no provider to be calm with.

``Downloads`` is the state; its worker thread moves the bytes, the window's
thread reads ``jobs``/``items``, writes the settings (``save``) and decides
the holds. ``as_row`` and ``series_row`` give a downloaded title as the
lists' row of it - what offline mode will show.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from typing import Any, Protocol
from urllib.parse import urlsplit

from . import agent_fallback, privacy
from .log import log
from .num import number
from .privacy import for_log
from . import safe_json

KINDS = ("movie", "episode")

#: The settings - the household's, this computer's own (core/sync.py and
#: core/backup.py leave every "downloads_" key out).
QUEUE_KEY = "downloads_queue"
DIR_KEY = "downloads_dir"
CAP_KEY = "downloads_cap_gb"
DEFAULT_CAP_GB = 50
GB = 10 ** 9
#: The most jobs the queue keeps (a whole series is a few hundred).
QUEUE_MAX = 2000

SIDECAR = ".dl.json"
SIDECAR_MAX = 64 * 1024
FORMAT = 1
PART = ".part"
POSTER = ".poster"
SERIES_POSTER = "series.poster"
MOVIES_DIR, SERIES_DIR = "Movies", "Series"
VIDEO_EXTS = frozenset({"mp4", "mkv", "m4v", "avi", "mov", "webm", "ts", "m2ts", "mpg",
                        "mpeg", "wmv", "flv", "ogv", "3gp"})
PICTURE_EXTS = ("jpg", "png", "webp", "gif")

#: A job's states. Waiting (its hold - the window's word - says why it does
#: not run now, if it does not), running, paused by the person, failed (its
#: why says why, its .part kept for Try again).
WAITING, RUNNING, PAUSED, FAILED = "waiting", "running", "paused", "failed"
STATES = (WAITING, RUNNING, PAUSED, FAILED)

#: How the person moves a job in the queue (``Downloads.move``): one place
#: up or down, or next - first of those that do not run.
UP, DOWN, NEXT = "up", "down", "next"
MOVES = (UP, DOWN, NEXT)

#: Why a job failed - the window says each in the person's words.
WHY_SOURCE = "source"           # its source is not there any more
WHY_ADDRESS = "address"         # the source gave no address for it
WHY_SCHEME = "scheme"           # an address the app does not download
WHY_NOT_VIDEO = "not_video"     # a page or a message (detail: what), no video
WHY_STATUS = "status"           # the server said no (detail: its code)
WHY_DROPS = "drops"             # the connection kept dropping
WHY_RESUME = "resume"           # cut too often, and the server cannot carry on
WHY_CAP = "cap"                 # past the downloads' space limit
WHY_DISK = "disk"               # the disk is nearly full
WHY_FOLDER = "folder"           # the folder cannot be made, or leads elsewhere
WHY_PLAYER = "player"           # the player could not read the HLS film (detail: its DOPE_REASON)
WHY_CERT = "certificate"        # its certificate does not check out
WHY_REFUSED = "refused"         # it led where the app does not fetch from
WHY_SERVER = "server"           # the paired home server no longer lets this computer have it
WHY_OTHER = "other"
#: In plain English, for the log (the window has its own words).
WHY_WORDS = {
    WHY_SOURCE: "its source is not there", WHY_ADDRESS: "the source gave no address",
    WHY_SCHEME: "an address the app does not download", WHY_NOT_VIDEO: "no video",
    WHY_STATUS: "the server said no", WHY_DROPS: "the connection kept dropping",
    WHY_RESUME: "the server cannot carry on a download that was cut",
    WHY_CAP: "past the downloads' space limit", WHY_DISK: "the disk is nearly full",
    WHY_FOLDER: "the downloads folder cannot be written", WHY_PLAYER: "the player could not read it",
    WHY_CERT: "its certificate does not check out",
    WHY_REFUSED: "it led where the app does not fetch from",
    WHY_SERVER: "the home server no longer shares it with this computer",
    WHY_OTHER: "it failed"}

#: A file of the paired home server's library is a job of this source (its
#: server's id after it; ``server_source``), its stream id the file's
#: library id: asked of the server link as it starts (core/server_download.py),
#: never an address, and its poster's address the words "items" or "series".
SERVER_PREFIX = "home-server:"

USER_AGENT = "dopeIPTV/1.0"     # what the player and the rewind buffer send
CHUNK = 256 * 1024
#: Connect, and silence while reading.
TIMEOUT = (15.0, 60.0)
#: Tries in a row that brought nothing before a job is given up.
MAX_TRIES = 6
BACKOFF = 1.0
#: Said to a download that carries on, these pass: many providers count the
#: connection that was cut against the account for a few seconds more.
PASSING = frozenset({403, 408, 425, 429, 458, 500, 502, 503, 504})
#: Connections one job may open in all before it is given up (each cut
#: that brought bytes is carried on at once).
MAX_CONNECTIONS = 500
#: A server that ignores Range is read from the start again this often.
MAX_RESTARTS = 3
#: How often (bytes) the space left is looked at while a job writes.
SPACE_EVERY = 16 * 1024 * 1024
#: A connection's first bytes, looked at before they are kept.
SNIFF = 1024
#: The folder is read this deep and this far at most.
SCAN_DEPTH = 4
SCAN_MAX = 50_000
#: "Download at full speed" (Settings > Recording > Downloads): no pace and
#: no rest between downloads. Off by default.
FULL_KEY = "downloads_full_speed"
#: How many times its own bit rate a download reads at by default, and the
#: least and most that comes to (bytes a second) - PACE_UNKNOWN when its
#: length is not known.
PACE_TIMES = 5
PACE_MIN = 8_000_000 // 8
PACE_MAX = 50_000_000 // 8
PACE_UNKNOWN = 20_000_000 // 8
#: What a paced download may read at once - its start, or catching up
#: after a slow stretch - in seconds of its pace.
PACE_BURST_S = 2.0
#: The longest one pause of the pace (a stop is heard between them).
PACE_STEP_S = 0.25
#: The wait before the next download, once one is done.
REST_S = 180.0
#: The speed is the bytes of the last this many seconds.
SPEED_WINDOW_S = 8.0

#: What a sidecar keeps beside the fields every one has, and of what type.
_TEXT = 4000
SIDECAR_FIELDS: dict[str, type | tuple[type, ...]] = {
    "year": str, "plot": str, "length": (int, float), "category_id": str, "rating": (int, float),
    "genre": str, "series_id": str, "series_title": str, "series_plot": str,
    "series_category_id": str, "series_year": str, "season": (int, str),
    "episode": (int, str), "episode_title": str, "source_name": str,
    # The category's name as the provider gives it: a kids profile's lists
    # judge it offline (core/profiles.adult_category); without it, a title
    # is of no category a kids profile may see (providers/downloaded.py).
    "category_name": str, "series_category_name": str,
}
#: The numbers every sidecar has, each from 0 to its most: when it was
#: downloaded (a Unix time), its size, its format.
_NUMBER_MAX: dict[str, float] = {"added": 1e12, "size": 1e15, "format": 1e6}


#: A folder that was not there is looked for this often.
AWAY_LOOK_S = 10.0


class Settings(Protocol):
    def value(self, key: str, default: Any = None) -> Any: ...

    def setValue(self, key: str, value: Any) -> None: ...  # noqa: N802 - Qt's name


class Unavailable(Exception):
    """resolve's word that the job's source is not there."""


class Refused(Exception):
    """The home server's word that a job of its library may not be had
    (*why*: WHY_SERVER, WHY_CERT): the job fails at once, never tried again."""

    def __init__(self, why: str) -> None:
        super().__init__(why)
        self.why = why


class Server(Protocol):
    """The paired home server's library (core/server_download.Library)."""

    def open(self, job: Job, range_header: str) -> Any: ...

    def about(self, job: Job) -> dict: ...

    def picture(self, job: Job, which: str) -> bytes | None: ...


def server_source(sid: Any) -> str:
    """The source a job of the paired server *sid*'s library is of."""
    return SERVER_PREFIX + str(sid or "")


def server_of(source: Any) -> str:
    """The home server's id a job's source names; "" for a provider's."""
    s = str(source or "")
    return s[len(SERVER_PREFIX):] if s.startswith(SERVER_PREFIX) else ""


# -- the folder ------------------------------------------------------------------------

def _xdg_videos(home: str) -> str:
    """Linux: the person's own videos folder as their desktop names it
    (user-dirs.dirs' XDG_VIDEOS_DIR), "" when none is named."""
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
    try:
        with open(os.path.join(base, "user-dirs.dirs"), encoding="utf-8") as fh:
            text = fh.read(16 * 1024)
    except OSError:
        return ""
    m = re.search(r'^\s*XDG_VIDEOS_DIR\s*=\s*"([^"\n]*)"', text, re.M)
    if not m:
        return ""
    path = m.group(1).replace("$HOME", home)
    if not os.path.isabs(path) or os.path.normpath(path) == os.path.normpath(home):
        return ""
    return path


def default_folder(platform: str = sys.platform) -> str:
    """Where downloads go unless the person chose a folder: one of the
    app's own in the platform's usual videos folder - ~/Movies on a Mac,
    the desktop's videos folder on Linux, ~/Videos elsewhere. Beside the
    recordings' folder (~/Videos/dopeIPTV), never inside it. In the Snap
    the person's own home, never the snap's (core/snap.py)."""
    from . import snap
    home = snap.real_home()
    if platform == "darwin":
        base = os.path.join(home, "Movies")
    elif platform.startswith("linux"):
        base = _xdg_videos(home) or os.path.join(home, "Videos")
    else:
        base = os.path.join(home, "Videos")
    return os.path.join(base, "dopeIPTV Downloads")


def folder_of(settings: Settings | None) -> str:
    d = str(settings.value(DIR_KEY, "") or "") if settings is not None else ""
    return d or default_folder()


def cap_gb(settings: Settings | None) -> float:
    """The downloads' space limit in GB (0: none)."""
    v = settings.value(CAP_KEY, DEFAULT_CAP_GB) if settings is not None else DEFAULT_CAP_GB
    n = number(v, None, lo=0)
    return n if n is not None and n < 1e9 else float(DEFAULT_CAP_GB)


def full_speed(settings: Settings | None) -> bool:
    """Whether downloads go at full speed (no pace, no rest)."""
    v = settings.value(FULL_KEY, False) if settings is not None else False
    return v is True or str(v).strip().lower() in ("true", "1", "yes")


def pace_rate(total: Any, length: Any) -> float:
    """The bytes a second a download reads at by default: PACE_TIMES its own
    bit rate - *total* bytes over *length* seconds - within PACE_MIN and
    PACE_MAX, PACE_UNKNOWN without both."""
    size = number(total, None, lo=1, hi=10 ** 15)
    secs = number(length, None, lo=60, hi=7 * 24 * 3600)
    if size is None or secs is None:
        return float(PACE_UNKNOWN)
    return float(min(PACE_MAX, max(PACE_MIN, PACE_TIMES * size / secs)))


class Pace:
    """A steady rate for one connection's bytes: how long to wait after
    each piece so they come at about *rate* a second. Its first
    PACE_BURST_S of bytes come at once, and a slow stretch earns no more
    than that to catch up with - never a burst past it."""

    def __init__(self, rate: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.rate = max(1.0, float(rate))
        self._clock = clock
        self._due = clock() - PACE_BURST_S

    def wait_after(self, n: int) -> float:
        """*n* more bytes read: the seconds to wait now (0 when on time)."""
        now = self._clock()
        self._due = max(self._due, now - PACE_BURST_S) + max(0, int(n)) / self.rate
        return max(0.0, self._due - now)


def _floor() -> int:
    from .recording import DISK_FLOOR
    return int(DISK_FLOOR)


def _safe_name(name: str) -> str:
    from .recording import safe_filename
    return safe_filename(name)


def _stays_inside(root: str, folder: str) -> bool:
    from .recording import RecordingManager
    return bool(RecordingManager._stays_inside(root, folder))


def _inside(root: str, path: str) -> bool:
    try:
        top = os.path.realpath(root)
        return os.path.commonpath([top, os.path.realpath(path)]) == top
    except (ValueError, OSError):
        return False


def _nofollow() -> int:
    return getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)


def _json_bytes(obj: Any) -> bytes:
    """*obj* as the UTF-8 JSON a sidecar or a series' episodes are kept in:
    a lone surrogate from outside (JSON's "\\ud800" in a provider's title)
    written as "?" - UTF-8 has no way to say it, and encoding raised."""
    return json.dumps(obj, ensure_ascii=False).encode("utf-8", "replace")


def _write_file(path: str, data: bytes) -> None:
    """*data* into *path*, never through a link put there."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | _nofollow(), 0o644)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)


def _size(path: str) -> int:
    try:
        st = os.lstat(path)
    except OSError:
        return 0
    import stat
    return st.st_size if stat.S_ISREG(st.st_mode) else 0


def _drop(path: str) -> None:
    if not path:
        return
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError as e:
        log.warning("downloads: could not remove %s: %s", for_log(os.path.basename(path)), e)


# -- what a sidecar keeps ----------------------------------------------------------------

def _clean_text(value: Any, limit: int = _TEXT) -> str:
    """*value* as plain words, an address among them left out whole (a run
    of non-spaces that holds "://"), at most *limit* characters. Linear: a
    long run with no space took time with its square (``\\S+://`` tried
    from every place in it)."""
    if value is None:
        return ""
    words = [w for w in str(value).split() if "://" not in w]
    return " ".join(words)[:limit]


def _name_holds_login(name: str) -> bool:
    """A source's name that carries a login - one an older release made of
    its address (user:password@host, a query's password: core/names), or one
    of the person's logins as the site check knows them (core/site_out)."""
    from . import site_out
    from .names import holds_login
    return holds_login(name) or site_out.holds_login(name)


def clean_meta(meta: dict | None) -> dict:
    """The fields of *meta* a sidecar may keep (``SIDECAR_FIELDS``), each of
    its type and bounded - an address in a text left out of it, a source's
    name that holds a login left out whole. Nothing else: no address, no
    login, no account."""
    out: dict[str, Any] = {}
    for k, v in (meta or {}).items():
        want = SIDECAR_FIELDS.get(str(k))
        if want is None or v is None or isinstance(v, bool):
            continue
        types = want if isinstance(want, tuple) else (want,)
        number = int in types or float in types
        if isinstance(v, (int, float)):
            if number:
                if v == v and abs(v) < 1e12:
                    out[str(k)] = v
            elif str in types:
                out[str(k)] = str(v)
            continue
        if not isinstance(v, str):
            continue
        if str in types:
            text = _clean_text(v)
            if text and not (str(k) == "source_name" and _name_holds_login(text)):
                out[str(k)] = text
        elif number:
            # A number the provider wrote as text ("5400", "7.4").
            try:
                n = float(v.strip())
            except ValueError:
                continue
            if n == n and abs(n) < 1e12:
                out[str(k)] = int(n) if n.is_integer() else n
    return out


def _file_name(name: Any) -> str:
    """A file's own name as a sidecar may give it: a name alone, beside the
    sidecar - never a path, a hidden file or one going up."""
    text = str(name or "")
    if (not text or text != os.path.basename(text) or "/" in text or "\\" in text
            or text.startswith(".") or "\x00" in text or len(text) > 255):
        return ""
    return text


def _picture_ext(data: bytes) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    return ""


def _video_ext(head: bytes, given: str, url: str) -> str:
    """The extension a finished file gets: what its first bytes are, else
    the source's word for it, else its address's, else mkv."""
    if head[4:8] == b"ftyp":
        return "mp4"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "webm" if b"webm" in head[:64] else "mkv"
    if head[:1] == b"\x47" and len(head) > 188 and head[188:189] == b"\x47":
        return "ts"
    if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return "avi"
    if head[:3] == b"FLV":
        return "flv"
    ext = str(given or "").lower().lstrip(".")
    if ext in VIDEO_EXTS:
        return ext
    try:
        tail = os.path.splitext(urlsplit(url).path)[1].lower().lstrip(".")
    except ValueError:
        tail = ""
    return tail if tail in VIDEO_EXTS else "mkv"


# -- a job, a downloaded file -------------------------------------------------------------

def _whole(value: Any) -> int | None:
    """A season's or an episode's number as a whole number, None for none."""
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return n if 0 <= n < 100000 else None


def _ident(source: Any, kind: Any, stream_id: Any) -> tuple[str, str, str]:
    return (str(source or ""), str(kind or ""), str(stream_id if stream_id is not None else ""))


def _moved_to(at: int, count: int, how: str) -> int | None:
    """Where the job at *at* of *count* goes for *how* (``MOVES``); None
    when it would stay where it is."""
    if not 0 <= at < count:
        return None
    if how == UP:
        return at - 1 if at > 0 else None
    if how == NEXT:
        return 0 if at > 0 else None
    if how == DOWN:
        return at + 1 if at < count - 1 else None
    return None


@dataclass
class Job:
    """One film or episode to download: kept by its source, kind and stream
    id (never its address); *key* its playback key (resume points, marks);
    *meta* what its sidecar will keep (clean_meta); *poster* and
    *series_poster* their pictures' addresses, kept in the settings only."""
    id: str
    kind: str
    source: str
    stream_id: str
    key: str
    title: str
    ext: str = ""
    meta: dict = field(default_factory=dict)
    poster: str = ""
    series_poster: str = ""
    state: str = WAITING
    why: str = ""
    detail: str = ""
    done: int = 0
    total: int = 0
    part: str = ""
    #: An HLS film read to its end, being saved as MP4: its .ts, then the
    #: file it is. Never fetched again while it is there.
    whole: str = ""
    added: float = 0.0
    #: This session only: the person said it may run beside what else of
    #: the app's uses the account (one more connection, asked first).
    go_ahead: bool = field(default=False, compare=False)
    # A provider tag is opaque. Persist its fingerprint only, never replay a
    # header from disk, including on a queue restored from another session.
    etag: str = field(default="", compare=False, repr=False)
    #: Pieces of an HLS film its server did not have (this session only).
    missing: int = field(default=0, compare=False)
    tag_id: str = ""

    @property
    def ident(self) -> tuple[str, str, str]:
        return _ident(self.source, self.kind, self.stream_id)

    @property
    def progress(self) -> float | None:
        if self.total <= 0:
            return None
        return max(0.0, min(1.0, self.done / self.total))

    def to_dict(self) -> dict:
        return {"id": self.id, "kind": self.kind, "source": self.source,
                "stream_id": self.stream_id, "key": self.key, "title": self.title,
                "ext": self.ext, "meta": dict(self.meta), "poster": self.poster,
                "series_poster": self.series_poster, "state": self.state, "why": self.why,
                "detail": self.detail, "done": int(self.done), "total": int(self.total),
                "part": self.part, "whole": self.whole, "added": float(self.added), "tag_id": self.tag_id}

    @classmethod
    def from_dict(cls, d: Any) -> Job | None:
        """A job as the settings kept it; None for one that is not one."""
        if not isinstance(d, dict) or d.get("kind") not in KINDS:
            return None
        src, sid = d.get("source"), d.get("stream_id")
        if not isinstance(src, str) or not src or not isinstance(sid, str) or not sid:
            return None
        state = str(d.get("state")) if d.get("state") in STATES else WAITING
        if state == RUNNING:
            state = WAITING             # cut by the app's end: carried on

        def num(k: str) -> int:
            v = d.get(k)
            return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) \
                and 0 <= v < 1e15 else 0

        def text(k: str, limit: int = 2048) -> str:
            v = d.get(k)
            return v[:limit] if isinstance(v, str) else ""

        # A hand-edited queue's 1e999, NaN or 400 digits: no time (num.py),
        # never an error that stops the downloads - and the window - opening.
        added = number(d.get("added"), 0.0, lo=0, hi=_NUMBER_MAX["added"])
        return cls(id=text("id", 40) or uuid.uuid4().hex[:12], kind=d["kind"], source=src[:200],
                   stream_id=sid[:200], key=text("key", 200) or sid[:200],
                   title=text("title", 500), ext=text("ext", 10),
                   meta=clean_meta(d.get("meta") if isinstance(d.get("meta"), dict) else {}),
                   poster=text("poster", 4096), series_poster=text("series_poster", 4096),
                   state=state, why=text("why", 40), detail=text("detail", 200),
                   done=num("done"), total=num("total"), part=text("part", 4096),
                   whole=text("whole", 4096), added=added,
                   tag_id=text("tag_id", 64))


@dataclass(frozen=True)
class Item:
    """A downloaded title: its file, its size and its sidecar (*info*)."""
    path: str
    size: int
    info: dict = field(compare=False)

    @property
    def ident(self) -> tuple[str, str, str]:
        return _ident(self.info.get("source"), self.info.get("kind"), self.info.get("stream_id"))

    @property
    def kind(self) -> str:
        return str(self.info.get("kind") or "")

    @property
    def source(self) -> str:
        return str(self.info.get("source") or "")

    @property
    def stream_id(self) -> str:
        return str(self.info.get("stream_id") or "")

    @property
    def key(self) -> str:
        return str(self.info.get("key") or self.stream_id)

    @property
    def title(self) -> str:
        return str(self.info.get("title") or os.path.splitext(os.path.basename(self.path))[0])

    @property
    def added(self) -> float:
        """When it was downloaded (a Unix time), 0 for not known - never an
        error, whatever its *info* holds."""
        return number(self.info.get("added"), 0.0, lo=0, hi=_NUMBER_MAX["added"])

    def _beside(self, key: str) -> str:
        name = _file_name(self.info.get(key))
        return os.path.join(os.path.dirname(self.path), name) if name else ""

    @property
    def poster(self) -> str:
        """Its poster's file, "" for none."""
        return self._beside("poster")

    @property
    def series_poster(self) -> str:
        return self._beside("series_poster")

    @property
    def series_id(self) -> str:
        return str(self.info.get("series_id") or "")


def picture_address(path: str) -> str:
    """A poster file as a row's picture address (core/picture_files reads a
    file's path, or a file: address on a system whose paths start with a
    drive)."""
    if not path:
        return ""
    return path if path.startswith("/") else "file://" + path


def as_row(item: Item) -> dict:
    """A downloaded title as the lists' row of it - its film's or its
    episode's, with its file (``_dl_path``) and its poster's file as its
    picture: what Movies, a series' page and Mine show of it with no
    network."""
    info = item.info
    pic = picture_address(item.poster) or picture_address(item.series_poster)
    if item.kind == "movie":
        row: dict[str, Any] = {"name": item.title, "stream_id": item.stream_id,
                               "stream_icon": pic, "cover": pic, "_kind": "vod"}
        for k in ("year", "plot", "rating", "genre"):
            if info.get(k) not in (None, ""):
                row[k] = info[k]
    else:
        row = {"id": item.stream_id, "title": str(info.get("episode_title") or item.title),
               "name": item.title, "season": info.get("season"),
               "episode_num": info.get("episode"), "stream_icon": pic, "_kind": "episode",
               "info": {k2: v for k2, v in (("plot", info.get("plot")),
                                             ("duration_secs", info.get("length")))
                        if v not in (None, "")},
               "_series_ctx": series_row(item)}
    if info.get("category_id") not in (None, ""):
        row["category_id"] = info["category_id"]
    if isinstance(info.get("length"), (int, float)) and info["length"]:
        row["_dl_length"] = info["length"]
    row["_dl_path"] = item.path
    row["_dl_size"] = item.size
    row["_dl_source"] = item.source
    return row


def series_row(item: Item) -> dict:
    """An episode's series as the lists' row of it (a series' context)."""
    info = item.info
    pic = picture_address(item.series_poster) or picture_address(item.poster)
    row: dict[str, Any] = {"series_id": item.series_id,
                           "name": str(info.get("series_title") or ""),
                           "cover": pic, "stream_icon": pic}
    if info.get("series_plot"):
        row["plot"] = info["series_plot"]
    if info.get("series_category_id") not in (None, ""):
        row["category_id"] = info["series_category_id"]
    return row


def read_sidecar(path: str) -> dict | None:
    """A sidecar's fields, None for a file that is not one (too large, not
    JSON, of no kind or source this app writes)."""
    data = _sidecar_data(path)
    return None if data is None else _sidecar_info(data)


def _sidecar_data(path: str) -> dict | None:
    """A sidecar's JSON as it is in the file, None for one that is not one."""
    try:
        fd = os.open(path, os.O_RDONLY | _nofollow())
    except OSError:
        return None
    try:
        with os.fdopen(fd, "rb") as fh:
            raw = fh.read(SIDECAR_MAX + 1)
    except OSError:
        return None
    if len(raw) > SIDECAR_MAX:
        return None
    try:
        data = safe_json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None
    if not isinstance(data, dict) or data.get("kind") not in KINDS:
        return None
    for k in ("source", "stream_id"):
        if not isinstance(data.get(k), str) or not data[k]:
            return None
    return data


def _sidecar_info(data: dict) -> dict:
    """What the app reads of a sidecar's JSON *data* (read_sidecar)."""
    info = clean_meta(data)
    for k in ("kind", "source", "stream_id", "key", "title", "file", "poster", "series_poster"):
        if isinstance(data.get(k), str):
            info[k] = data[k][:500]
    for k, most in _NUMBER_MAX.items():
        # A damaged or edited sidecar's 1e999, NaN or 400 digits (JSON
        # allows each) is no number: left out, never an error where the
        # downloads are listed, sorted or grouped (rule 5).
        n = number(data.get(k), None, lo=0, hi=most)
        if n is not None:
            info[k] = int(n) if n.is_integer() else n
    return info


# -- a series' episodes, known without asking -----------------------------------------

#: The most one series' list keeps, and the most its file may be.
EPISODES_MAX = 3000
EPISODES_FILE_MAX = 512 * 1024


def episodes_file(folder: str, source: Any, series_id: Any) -> str:
    """Where the episodes of a series are kept in *folder* (the app's cache):
    named by a hash of its source and id, never by either as it came."""
    import hashlib
    key = f"{source}\x1f{series_id}".encode("utf-8", "replace")
    return os.path.join(folder, hashlib.sha256(key).hexdigest()[:32] + ".json")


def _episode_row(row: Any) -> dict | None:
    if not isinstance(row, dict):
        return None
    eid = row.get("id")
    if eid in (None, "") or isinstance(eid, bool) or not isinstance(eid, (int, str)):
        return None
    eid = str(eid).strip()[:200]
    if not eid:
        return None
    out: dict[str, Any] = {"id": eid}
    season = _whole(row.get("season"))
    number = _whole(row.get("episode_num") if "episode_num" in row else row.get("episode"))
    if season is not None:
        out["season"] = season
    if number is not None:
        out["episode"] = number
    title = _clean_text(row.get("title"), 300) if isinstance(row.get("title"), str) else ""
    if title:
        out["title"] = title
    return out


def keep_episodes(folder: str, source: Any, series_id: Any, rows: Iterable[Any]) -> bool:
    """The episodes of a series (the lists' rows of them: id, season,
    number, title - nothing else) kept in *folder*, for a series' page
    offline to show those not downloaded. Never while viewing privately.
    True once written."""
    if privacy.private() or not str(source or "") or series_id in (None, ""):
        return False
    kept: list[dict] = []
    for row in rows:
        clean = _episode_row(row)
        if clean is not None:
            kept.append(clean)
        if len(kept) >= EPISODES_MAX:
            break
    if not kept:
        return False
    data = _json_bytes({"format": FORMAT, "source": str(source)[:200],
                        "series_id": str(series_id)[:200], "episodes": kept})
    if len(data) > EPISODES_FILE_MAX:
        return False
    path = episodes_file(folder, source, series_id)
    try:
        os.makedirs(folder, exist_ok=True)
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.part"
        _write_file(tmp, data)
        os.replace(tmp, path)
    except OSError as e:
        log.debug("downloads: a series' episodes not kept: %s", e)
        return False
    return True


def known_episodes(folder: str, source: Any, series_id: Any) -> list[dict]:
    """The episodes kept of a series (``keep_episodes``) - [] for none, or
    for a file that is not one this app wrote (too large, not JSON, of
    another series). Bounded, no link followed."""
    path = episodes_file(folder, source, series_id)
    try:
        fd = os.open(path, os.O_RDONLY | _nofollow())
    except OSError:
        return []
    try:
        with os.fdopen(fd, "rb") as fh:
            raw = fh.read(EPISODES_FILE_MAX + 1)
    except OSError:
        return []
    if len(raw) > EPISODES_FILE_MAX:
        return []
    try:
        data = safe_json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return []
    if not isinstance(data, dict) or data.get("source") != str(source)[:200] \
            or data.get("series_id") != str(series_id)[:200]:
        return []
    eps = data.get("episodes")
    out = []
    for row in eps[:EPISODES_MAX] if isinstance(eps, list) else []:
        clean = _episode_row(row)
        if clean is not None:
            out.append(clean)
    return out


# -- the manager ------------------------------------------------------------------------

class _Stopped(Exception):
    """A running job stopped on purpose: "pause", "cancel", "hold", "private"
    or "close"."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _Refused(ConnectionError):
    """A passing refusal: *status*, told where it never passed."""

    def __init__(self, status: int) -> None:
        super().__init__(f"refused for now ({status})")
        self.status = status


def _gave_up(e: BaseException) -> _Failed:
    """The tries over: a refusal by its number, else the drops."""
    if isinstance(e, _Refused):
        return _Failed(WHY_STATUS, str(e.status))
    return _Failed(WHY_DROPS, type(e).__name__)


@contextlib.contextmanager
def _writing(fd: int, mode: str) -> Iterator[Any]:
    """*fd* as a file: its last bytes written or their fault told, and a
    close that fails never told in place of what went wrong before it."""
    fh = os.fdopen(fd, mode)
    try:
        yield fh
        try:
            fh.flush()
        except OSError as e:
            raise _no_room(e) from e
    finally:
        with contextlib.suppress(OSError):
            fh.close()


def _no_room(e: Exception) -> _Failed:
    """A write that failed: the disk full or past its quota, or a file that
    cannot be written there (too big for its file system)."""
    full = isinstance(e, OSError) and e.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", None))
    return _Failed(WHY_DISK if full else WHY_FOLDER, type(e).__name__)


class _Failed(Exception):
    def __init__(self, why: str, detail: str = "") -> None:
        super().__init__(why)
        self.why = why
        self.detail = detail


class _Playlist(Exception):
    """The address answered with an HLS playlist: read it as one."""


#: (job) -> (its address, its source as core/nerd.set_source keeps one).
Resolver = Callable[[Job], tuple[str, dict | None]]
#: (a picture's address) -> its bytes, checked as a picture, or None.
Picture = Callable[[str], bytes | None]


def _open_source(src: dict | None, url: str, **kw: Any) -> Any:
    from .dvr_ingest import open_for
    return open_for(src, url, **kw)


def _own_recorder() -> bool:
    from .player_exec import own_records
    return own_records()


def _content_range(value: Any) -> tuple[int | None, int | None]:
    """(where it starts, the whole length) of a Content-Range header
    ("bytes 100-199/1000", "bytes */1000"); None for what it does not say."""
    m = re.match(r"\s*bytes\s+(?:(\d{1,15})-\d{1,15}|\*)\s*/\s*(\d{1,15}|\*)\s*$",
                 str(value or ""))
    if not m:
        return None, None
    start = int(m.group(1)) if m.group(1) else None
    total = int(m.group(2)) if m.group(2) != "*" else None
    return start, total


def _definitive(e: BaseException) -> tuple[str, str] | None:
    """Why an error ends a job at once - a certificate, where it led, an
    answer past its ceiling - or None for one worth trying again (a dropped
    connection)."""
    if isinstance(e, Refused):
        return e.why, ""
    name = type(e).__name__
    if name in ("DestinationRefused", "RedirectRefused", "LoginHeld", "LoginRefused",
                "InvalidURL", "InvalidSchema", "MissingSchema", "TooManyRedirects"):
        return WHY_REFUSED, ""
    if name == "SSLError" or "CERTIFICATE_VERIFY_FAILED" in str(e):
        return WHY_CERT, ""
    return None


class Downloads:
    """The queue and what is downloaded. The window's thread makes it, adds,
    pauses, resumes, cancels and deletes, decides the holds and saves; the
    worker (``start``) does the rest."""

    def __init__(self, settings: Settings, resolve: Resolver | None = None,
                 picture: Picture | None = None,
                 opener: Callable[..., Any] | None = None,
                 free: Callable[[str], int] | None = None, gated: bool = True,
                 rest_s: float = REST_S, server: Server | None = None) -> None:
        self.settings = settings
        self.server = server
        #: A job runs only once the window said it may (``holds``); without
        #: a window to ask (*gated* False) unless a hold says otherwise.
        self.gated = gated
        self.resolve = resolve
        self.picture = picture
        self._open = opener or _open_source
        #: The app's own player is there to read the HLS films.
        self._own_reads = _own_recorder()
        self._free = free or (lambda p: shutil.disk_usage(p).free)
        #: The least free space a job leaves where it writes.
        self.floor = _floor()
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._halted = threading.Event()
        self._halt = ""
        self._resp: Any = None
        self._ask: Any = None       # the request on its way now (dvr_ingest.Opening)
        self._current: Job | None = None
        self._jobs: list[Job] = self._load()
        self._items: dict[tuple[str, str, str], Item] = {}
        self._scanned = False
        self._rescan = True
        self._away = False
        self._looked = 0.0
        self._folder = folder_of(settings)
        self._cap = int(cap_gb(settings) * GB)
        #: Job id -> why it may not run now ("" or missing: it may) - the
        #: window's word, given on its thread. A job not in it waits.
        self.holds: dict[str, str] = {}
        #: Moves on with every change the window shows.
        self.version = 0
        self.dirty = False
        self._events: list[tuple[str, Job, Item | None]] = []
        self._thread: threading.Thread | None = None
        self._closed = False
        #: The running job's connections so far, and the bytes its answer
        #: now brought (the worker's own).
        self._tries = 0
        self._got = 0
        #: Full speed (no pace, no rest), the wait after a download, when
        #: the next may start, and the running job's (time, bytes) of late.
        self._full = full_speed(settings)
        self.rest_s = float(rest_s)
        self._rest_until = 0.0
        self._samples: deque[tuple[float, int]] = deque(maxlen=64)

    # -- the settings (the window's thread) ------------------------------------------

    def _load(self) -> list[Job]:
        try:
            raw = safe_json.loads(str(self.settings.value(QUEUE_KEY, "") or "[]"))
        except (ValueError, TypeError, RecursionError):
            raw = []
        jobs: list[Job] = []
        seen: set[tuple[str, str, str]] = set()
        for d in raw if isinstance(raw, list) else []:
            try:
                job = Job.from_dict(d)
            except Exception as e:      # one damaged entry never stops the window
                log.warning("downloads: a queued download not read (%s)", type(e).__name__)
                continue
            if job is not None and job.ident not in seen:
                seen.add(job.ident)
                jobs.append(job)
        return jobs[:QUEUE_MAX]

    def save(self) -> None:
        """The queue into the settings (the window's thread)."""
        with self._lock:
            data = [j.to_dict() for j in self._jobs]
            self.dirty = False
        self.settings.setValue(QUEUE_KEY, json.dumps(data))

    def folder(self) -> str:
        return self._folder

    def set_folder(self, path: str) -> None:
        """Downloads go to *path* from now on; what is downloaded is read from
        there (a download already there stays where it is)."""
        path = str(path or "")
        self.settings.setValue(DIR_KEY, path)
        with self._lock:
            self._folder = path or default_folder()
            self._rescan = True
        self._wake.set()

    def set_cap_gb(self, gb: float) -> None:
        self.settings.setValue(CAP_KEY, f"{max(0.0, float(gb)):g}")
        self._cap = int(cap_gb(self.settings) * GB)

    def full_speed(self) -> bool:
        return self._full

    def set_full_speed(self, on: bool) -> None:
        """Full speed on or off from now on - the running download too; on
        ends a rest at once."""
        on = bool(on)
        self.settings.setValue(FULL_KEY, on)
        with self._lock:
            self._full = on
            if on:
                self._rest_until = 0.0
            self._bump()
        self._wake.set()

    # -- what there is (any thread) ---------------------------------------------------

    def _bump(self) -> None:
        self.version += 1

    def jobs(self) -> list[Job]:
        """The queue, in order (copies)."""
        with self._lock:
            return [replace(j, meta=dict(j.meta)) for j in self._jobs]

    def job(self, job_id: str) -> Job | None:
        with self._lock:
            j = next((j for j in self._jobs if j.id == job_id), None)
            return replace(j, meta=dict(j.meta)) if j is not None else None

    def job_of(self, source: Any, kind: str, stream_id: Any) -> Job | None:
        ident = _ident(source, kind, stream_id)
        with self._lock:
            j = next((j for j in self._jobs if j.ident == ident), None)
            return replace(j, meta=dict(j.meta)) if j is not None else None

    def speed(self) -> float | None:
        """The running download's bytes a second over the last seconds; None
        before there is enough to tell, or with none running."""
        now = time.monotonic()
        with self._lock:
            if self._current is None or len(self._samples) < 2:
                return None
            (t0, b0), (t1, b1) = self._samples[0], self._samples[-1]
        # A download that stalled slows down to now, one stalled long says
        # nothing.
        end = t1 if now - t1 < 1.0 else now
        if now - t1 > SPEED_WINDOW_S or end - t0 < 1.0 or b1 <= b0:
            return None
        return (b1 - b0) / (end - t0)

    def rest_left(self) -> float:
        """Seconds until the next download may start after the last one
        (0: none waits, or no rest)."""
        with self._lock:
            if self._full or self._current is not None \
                    or not any(j.state == WAITING for j in self._jobs):
                return 0.0
            return max(0.0, self._rest_until - time.monotonic())

    def skip_rest(self) -> None:
        """The next download starts now, not after its rest (the person's
        Start now)."""
        with self._lock:
            self._rest_until = 0.0
            self._bump()
        self._wake.set()

    def current(self) -> Job | None:
        with self._lock:
            return replace(self._current) if self._current is not None else None

    def items(self) -> list[Item]:
        with self._lock:
            return list(self._items.values())

    def find(self, source: Any, kind: str, stream_id: Any) -> Item | None:
        """The downloaded file of a title, as the folder's last read found
        it (no look at the disk: any thread may ask, the window's too)."""
        with self._lock:
            return self._items.get(_ident(source, kind, stream_id))

    def forget(self, source: Any, kind: str, stream_id: Any) -> None:
        """A downloaded title whose file was not there as it was to play:
        no longer listed. Its sidecar and poster are left as they are - a
        share may only be away -, so the folder's next read finds it again."""
        with self._lock:
            if self._items.pop(_ident(source, kind, stream_id), None) is not None:
                self._bump()

    @property
    def scanned(self) -> bool:
        return self._scanned

    def used_bytes(self) -> int:
        """What the downloads take on the disk, and the one being written."""
        with self._lock:
            total = sum(i.size for i in self._items.values())
            cur = self._current
        if cur is not None and cur.part:
            total += _size(cur.part)
        return total

    def take_events(self) -> list[tuple[str, Job, Item | None]]:
        """("done", job, item) and ("failed", job, None) since asked last."""
        with self._lock:
            out, self._events = self._events, []
        return out

    # -- the person's own (the window's thread) ------------------------------------

    def add(self, kind: str, source: Any, stream_id: Any, key: Any = None, title: str = "",
            ext: str = "", meta: dict | None = None, poster: str = "",
            series_poster: str = "") -> Job | None:
        """A title into the queue (at its end): the job, or the one there is
        already for it (started again when paused or failed); None for one
        downloaded already, one that is no film or episode - or while viewing
        privately (nothing downloads then)."""
        if privacy.private():
            log.info("downloads: nothing is added while viewing privately")
            return None
        if kind not in KINDS or not str(source or "") or stream_id in (None, ""):
            return None
        ident = _ident(source, kind, stream_id)
        with self._lock:
            if ident in self._items:
                return None
            old = next((j for j in self._jobs if j.ident == ident), None)
            if old is not None:
                if old.state in (PAUSED, FAILED):
                    old.state, old.why, old.detail = WAITING, "", ""
                    self.dirty = True
                    self._bump()
                self._wake.set()
                return replace(old)
            if len(self._jobs) >= QUEUE_MAX:
                return None
            job = Job(id=uuid.uuid4().hex[:12], kind=kind, source=ident[0],
                      stream_id=ident[2], key=str(key if key is not None else ident[2])[:200],
                      title=str(title or "")[:500], ext=str(ext or "")[:10],
                      meta=clean_meta(meta), poster=str(poster or "")[:4096],
                      series_poster=str(series_poster or "")[:4096], added=time.time())
            self._jobs.append(job)
            self.dirty = True
            self._bump()
        log.info("downloads: %s queued", for_log(job.title))
        self._wake.set()
        return replace(job)

    def pause(self, job_id: str) -> None:
        """Paused by the person: it stays until resumed (its .part kept)."""
        with self._lock:
            j = next((j for j in self._jobs if j.id == job_id), None)
            if j is None:
                return
            if j is self._current:
                self._stop_current("pause")
            elif j.state == WAITING:
                j.state = PAUSED
                self.dirty = True
                self._bump()

    def resume(self, job_id: str, go_ahead: bool = False) -> None:
        """A paused or failed job waits to run again (*go_ahead*: beside
        what else of the app's uses the account)."""
        if privacy.private():
            return
        with self._lock:
            j = next((j for j in self._jobs if j.id == job_id), None)
            if j is None:
                return
            if go_ahead:
                j.go_ahead = True
            if j.state in (PAUSED, FAILED):
                j.state, j.why, j.detail = WAITING, "", ""
                self.dirty = True
                self._bump()
        self._wake.set()

    def allow(self, job_id: str) -> None:
        """The person said it may run beside the rest (this session)."""
        with self._lock:
            j = next((j for j in self._jobs if j.id == job_id), None)
            if j is not None:
                j.go_ahead = True
        self._wake.set()

    def cancel(self, job_id: str) -> None:
        """Out of the queue, its .part removed."""
        with self._lock:
            j = next((j for j in self._jobs if j.id == job_id), None)
            if j is None:
                return
            if j is self._current:
                self._stop_current("cancel")
                return
            self._jobs.remove(j)
            part = j.part
            self.dirty = True
            self._bump()
        self._drop_part(part)
        self._drop_whole(j)
        log.info("downloads: %s cancelled", for_log(j.title))

    def _order(self) -> tuple[list[Job], list[Job]]:
        # (under the lock) The queue as it goes: the one running - never
        # moved - and those that wait, are paused or failed, in their order.
        run: list[Job] = []
        rest: list[Job] = []
        for j in self._jobs:
            (run if j is self._current or j.state == RUNNING else rest).append(j)
        return run, rest

    def moves(self, job_id: str) -> frozenset[str]:
        """The moves (``MOVES``) that would change where *job_id* stands
        among the jobs that do not run: none for the one running, one that is
        done (no longer queued) or one not known."""
        with self._lock:
            _run, rest = self._order()
            at = next((n for n, j in enumerate(rest) if j.id == job_id), -1)
            if at < 0:
                return frozenset()
            return frozenset(how for how in MOVES if _moved_to(at, len(rest), how) is not None)

    def move(self, job_id: str, how: str) -> bool:
        """*job_id* one place up or down, or next (``UP``, ``DOWN``,
        ``NEXT``) among the jobs that do not run, which keep their order
        otherwise; the one running is never stopped nor moved behind them.
        The next to start once it is done - after its rest, as ever - is the
        first of them that may. True when the order changed: kept as every
        change to the queue is (``dirty``, the window's ``save``)."""
        with self._lock:
            run, rest = self._order()
            at = next((n for n, j in enumerate(rest) if j.id == job_id), -1)
            to = _moved_to(at, len(rest), how) if at >= 0 else None
            if to is None:
                return False
            job = rest.pop(at)
            rest.insert(to, job)
            self._jobs[:] = run + rest
            self.dirty = True
            self._bump()
        log.info("downloads: %s moved %s", for_log(job.title), how)
        return True

    def move_up(self, job_id: str) -> bool:
        return self.move(job_id, UP)

    def move_down(self, job_id: str) -> bool:
        return self.move(job_id, DOWN)

    def move_next(self, job_id: str) -> bool:
        """Download next: first after the one running."""
        return self.move(job_id, NEXT)

    def hold_now(self, job_id: str, why: str = "connection") -> None:
        """The window needs the connection the running job holds: it stops
        now and waits (its .part kept) - before the next connection opens."""
        with self._lock:
            self.holds[job_id] = why
            if self._current is not None and self._current.id == job_id:
                self._stop_current("hold")

    def set_holds(self, holds: dict[str, str]) -> None:
        """The window's word on every job: why each may not run now ("" for
        none). The running one stops when it gets one."""
        with self._lock:
            self.holds = dict(holds)
            cur = self._current
            if cur is not None and self.holds.get(cur.id):
                self._stop_current("hold")
        self._wake.set()

    def private_on(self) -> None:
        """Private viewing began: the running job stops at once and waits."""
        with self._lock:
            if self._current is not None:
                self._stop_current("private")

    def delete(self, source: Any, kind: str, stream_id: Any) -> bool:
        """A downloaded title's file, sidecar and poster gone (its series'
        poster too once no episode beside it names it). False when there is
        none."""
        ident = _ident(source, kind, stream_id)
        with self._lock:
            item = self._items.pop(ident, None)
            root = self._folder
            others = [i for i in self._items.values()
                      if os.path.dirname(i.path) == os.path.dirname(item.path)] if item else []
            self._bump()
        if item is None:
            return False
        if not _inside(root, item.path):
            log.warning("downloads: %s is not in the downloads folder - left as it is",
                        for_log(item.title))
            return False
        for p in (item.path, item.path + SIDECAR, item.poster):
            _drop(p)
        sp = item.series_poster
        if sp and not any(o.series_poster == sp for o in others):
            _drop(sp)
        folder = os.path.dirname(item.path)
        if item.kind == "episode" and folder != os.path.normpath(root) and not others:
            try:
                os.rmdir(folder)
            except OSError:
                pass
        log.info("downloads: %s deleted", for_log(item.title))
        return True

    # -- the worker ---------------------------------------------------------------

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="downloads", daemon=True)
            self._thread.start()

    def close(self, wait: float = 2.0) -> None:
        """The app closes: the running job stops (it carries on at the next
        start, a film being saved as MP4 with that) and the worker ends."""
        end = time.monotonic() + wait
        self._closed = True
        with self._lock:
            if self._current is not None:
                self._stop_current("close")
        self._wake.set()
        t = self._thread
        if t is not None and t.is_alive() and wait:
            from . import rec_mp4
            rec_mp4.stop_all(wait)
            t.join(max(0.1, end - time.monotonic()))

    def wake(self) -> None:
        self._wake.set()

    def _stop_current(self, reason: str) -> None:
        # (under the lock) The running job told to stop; its connection
        # closed at once - a read blocked on it never holds the account's
        # one connection until the timeout.
        if self._halt == "cancel" or (self._halt == "pause" and reason != "cancel"):
            return
        self._halt = reason
        self._halted.set()
        if self._ask is not None:
            self._ask.cut()         # one the provider has not answered yet
        resp = self._resp
        if resp is not None:
            from .dvr_ingest import _hard_close
            try:
                _hard_close(resp)
            except Exception:
                pass

    def _run(self) -> None:
        while not self._closed:
            if self._rescan or self._came_back():
                self._rescan = False
                try:
                    self.scan()
                except Exception:
                    log.exception("downloads: the folder was not read")
            job = self._next()
            if job is None:
                self._wake.wait(1.0)
                self._wake.clear()
                continue
            self._work(job)

    def _next(self) -> Job | None:
        if privacy.private():
            return None
        with self._lock:
            if not self._full and time.monotonic() < self._rest_until:
                return None
            for j in self._jobs:
                said = j.id in self.holds or not self.gated
                if j.state == WAITING and said and not self.holds.get(j.id):
                    j.state = RUNNING
                    self._current = j
                    self._halt = ""
                    self._halted.clear()
                    self._samples.clear()
                    self._bump()
                    return j
        return None

    def _check(self) -> None:
        """A stop asked for, or private viewing begun: the job stops here."""
        if self._halt:
            raise _Stopped(self._halt)
        if privacy.private():
            raise _Stopped("private")

    def _work(self, job: Job) -> None:
        log.info("downloads: %s - starting", for_log(job.title))
        try:
            whole = self._whole_of(job)
            if whole:
                url = ""
                self._check()
                log.info("downloads: %s is here already - not fetched again", for_log(job.title))
                path = self._saved(job, whole)
            elif server_of(job.source):
                url = ""
                self._check()
                path = self._fetch_server(job)
            else:
                url, src = self._address(job)
                self._check()
                path = self._fetch(job, url, src)
            item = self._settle(job, path, url)
            with self._lock:
                if job in self._jobs:
                    self._jobs.remove(job)
                self._items[item.ident] = item
                self._events.append(("done", replace(job), item))
                self.dirty = True
                if not self._full and self.rest_s > 0 and not server_of(job.source):
                    self._rest_until = time.monotonic() + self.rest_s
            log.info("downloads: %s - done (%d MB)", for_log(job.title), item.size // 10**6)
        except _Stopped as s:
            part, cancelled = "", False
            with self._lock:
                if self._halt == "cancel" or s.reason == "cancel":
                    if job in self._jobs:
                        self._jobs.remove(job)
                    part, cancelled = job.part, True
                elif s.reason == "pause":
                    job.state = PAUSED
                else:
                    job.state = WAITING
                self.dirty = True
            if part:
                self._drop_part(part)
            if cancelled:
                self._drop_whole(job)
            log.info("downloads: %s - %s", for_log(job.title),
                     {"cancel": "cancelled", "pause": "paused", "close": "the app closes",
                      "private": "waits while viewing privately"}.get(
                          s.reason, "waits for a free connection"))
        except _Failed as f:
            with self._lock:
                job.state, job.why, job.detail = FAILED, f.why, f.detail[:200]
                self._events.append(("failed", replace(job), None))
                self.dirty = True
            log.info("downloads: %s failed - %s%s", for_log(job.title),
                     WHY_WORDS.get(f.why, f.why), f" ({f.detail})" if f.detail else "")
        except Exception as e:          # never out of the worker
            with self._lock:
                job.state, job.why, job.detail = FAILED, WHY_OTHER, type(e).__name__
                self._events.append(("failed", replace(job), None))
                self.dirty = True
            log.exception("downloads: %s failed", for_log(job.title))
        finally:
            with self._lock:
                self._current = None
                self._resp = None
                self._halt = ""
                self._halted.clear()
                self._bump()

    def _address(self, job: Job) -> tuple[str, dict | None]:
        if self.resolve is None:
            raise _Failed(WHY_SOURCE)
        try:
            url, src = self.resolve(job)
        except Unavailable as e:
            raise _Failed(WHY_SOURCE) from e
        except Exception as e:
            log.info("downloads: no address for %s: %s", for_log(job.title), type(e).__name__)
            raise _Failed(WHY_ADDRESS) from e
        url = str(url or "")
        if not url:
            raise _Failed(WHY_ADDRESS)
        from .net_route import url_host
        from .player_exec import fetchable
        if url_host(url) is None or not fetchable(url):
            raise _Failed(WHY_SCHEME)
        return url, src

    # -- where it goes ------------------------------------------------------------

    def _target_dir(self, job: Job) -> str:
        root = self._folder
        if job.kind == "movie":
            rel = MOVIES_DIR
        else:
            series = str(job.meta.get("series_title") or "") or job.title
            rel = os.path.join(SERIES_DIR, _safe_name(series))
        folder = os.path.join(root, rel)
        try:
            os.makedirs(folder, exist_ok=True)
        except (OSError, ValueError) as e:
            raise _Failed(WHY_FOLDER, type(e).__name__) from e
        if not _stays_inside(root, folder):
            log.warning("downloads: a folder on the way leads out of the downloads folder "
                        "(a link) - not written")
            raise _Failed(WHY_FOLDER, "outside")
        return folder

    def _stem(self, job: Job) -> str:
        m = job.meta
        if job.kind == "movie":
            year = str(m.get("year") or "")
            name = job.title if (not year or year in job.title) else f"{job.title} ({year})"
            return _safe_name(name)
        series = str(m.get("series_title") or "")
        season, number = _whole(m.get("season")), _whole(m.get("episode"))
        se = f"S{season:02d}E{number:02d}" if season is not None and number is not None else ""
        ep = str(m.get("episode_title") or "")
        name = " ".join(x for x in (series, se) if x)
        if ep and ep not in name:
            name = f"{name} - {ep}" if name else ep
        return _safe_name(name or job.title)

    def _part_for(self, job: Job) -> str:
        """The job's .part: the one it began, while that is still in the
        downloads folder; else a new one, under a name nothing has."""
        root = self._folder
        old = job.part
        if old and old.endswith(PART) and os.path.isdir(os.path.dirname(old)) \
                and _stays_inside(root, os.path.dirname(old)) and not os.path.islink(old) \
                and not self._part_taken(old, job):
            return old
        if old and old.endswith(PART) and _size(old) and not _inside(root, old):
            self._drop_part(old)            # the folder was changed meanwhile
        folder = self._target_dir(job)
        stem = os.path.join(folder, self._stem(job))
        path, n = stem + PART, 2
        while os.path.lexists(path) or self._part_taken(path, job):
            path = f"{stem} ({n}){PART}"
            n += 1
        with self._lock:
            job.part = path
            job.done = 0
            self.dirty = True
        return path

    def _part_taken(self, path: str, job: Job) -> bool:
        with self._lock:
            return any(j is not job and j.part == path for j in self._jobs)

    def _drop_part(self, part: str) -> None:
        if part and part.endswith(PART) and _inside(self._folder, part):
            _drop(part)

    def _whole_of(self, job: Job) -> str:
        """The file of a film read to its end whose saving as MP4 was cut
        short, "" for none: a film of the downloads folder with no sidecar
        but the job's own - never another download's, whatever the settings
        say."""
        path = job.whole
        if not path or not path.endswith((".ts", ".mp4")) or not _size(path) \
                or not _stays_inside(self._folder, os.path.dirname(path)) or not _inside(self._folder, path):
            return ""
        if os.path.lexists(path + SIDECAR):
            info = read_sidecar(path + SIDECAR) or {}
            if _ident(info.get("source"), info.get("kind"), info.get("stream_id")) != job.ident:
                return ""
        return path

    def _drop_whole(self, job: Job) -> None:
        path = self._whole_of(job)
        if path and not os.path.lexists(path + SIDECAR):
            from . import rec_mp4
            rec_mp4.drop_halves(path)
            _drop(path)

    def _keep_whole(self, job: Job, path: str) -> None:
        with self._lock:
            job.whole = path
            self.dirty = True

    # -- space ----------------------------------------------------------------------

    def _room(self, needed: int, folder: str) -> None:
        """Room for *needed* more bytes: within the downloads' limit and with
        the disk's floor left - else the job stops and says which."""
        try:
            free = int(self._free(folder))
        except OSError:
            free = None
        if free is not None and free - max(0, needed) < self.floor:
            raise _Failed(WHY_DISK)
        cap = self._cap
        if cap and self.used_bytes() + max(0, needed) > cap:
            raise _Failed(WHY_CAP)

    # -- the bytes ------------------------------------------------------------------

    def _fetch(self, job: Job, url: str, src: dict | None) -> str:
        path = urlsplit(url).path.lower()
        if path.endswith((".m3u8", ".m3u")):
            return self._fetch_hls(job, url, src)
        try:
            return self._fetch_http(job, url, src)
        except _Playlist:
            log.info("downloads: %s is an HLS playlist", for_log(job.title))
            return self._fetch_hls(job, url, src)

    def _took(self, done: int) -> None:
        # (under the lock) The running job has *done* bytes: kept for the speed.
        now = time.monotonic()
        samples = self._samples
        if samples and done < samples[-1][1]:
            samples.clear()
        if samples and now - samples[-1][0] < 0.5:
            return
        samples.append((now, done))
        while len(samples) > 2 and now - samples[1][0] > SPEED_WINDOW_S:
            samples.popleft()

    def _pace_for(self, job: Job, total: int | None) -> Pace | None:
        if server_of(job.source):
            return None     # the person's own server: no provider to be calm with
        return Pace(pace_rate(total, job.meta.get("length") if isinstance(job.meta, dict)
                              else None))

    def _paced(self, pace: Pace | None, n: int, over: threading.Event | None = None) -> None:
        """After *n* bytes: a pause, if the download runs ahead of its pace -
        in short steps, so a stop (or *over*) is heard at once. None at full speed."""
        if self._full or pace is None:
            return
        wait = pace.wait_after(n)
        while wait > 0 and not self._full and not (over is not None and over.is_set()):
            step = min(PACE_STEP_S, wait)
            self._halted.wait(step)
            self._check()
            wait -= step

    def _try_again(self, e: BaseException, fails: int, wrote: bool = False) -> int:
        """A try that failed: given up at once for a certificate or where it
        led, after MAX_TRIES in a row that brought nothing for a dropped
        connection; one that brought bytes is carried on at once, else after
        a pause that grows."""
        self._check()
        why = _definitive(e)
        if why is not None:
            raise _Failed(*why)
        self._tries += 1
        if self._tries > MAX_CONNECTIONS:
            raise _gave_up(e)
        if wrote:
            return 0
        fails += 1
        if fails > MAX_TRIES:
            raise _gave_up(e)
        log.info("downloads: the connection dropped - try %d of %d (%s)", fails, MAX_TRIES,
                 type(e).__name__)
        self._halted.wait(min(16.0, BACKOFF * (2 ** (fails - 1))))
        self._check()
        return fails

    def _fetch_server(self, job: Job) -> str:
        """A file of the paired home server's library: its words asked once,
        then its bytes as any answer is read - Range to carry on a cut."""
        server = self.server
        if server is None:
            raise _Failed(WHY_SOURCE)
        if not job.meta.get("plot"):
            try:
                got = clean_meta(server.about(job))
            except Refused as e:
                raise _Failed(e.why) from e
            except Exception as e:
                log.debug("downloads: no words from the server: %s", type(e).__name__)
                got = {}
            with self._lock:
                job.meta = {**job.meta, **{k: v for k, v in got.items() if not job.meta.get(k)}}
            self._check()

        def opener(_src: Any, _url: str, headers: dict | None = None, **_kw: Any) -> Any:
            return server.open(job, str((headers or {}).get("Range") or ""))
        try:
            return self._fetch_http(job, "", None, opener)
        except _Playlist as e:
            raise _Failed(WHY_NOT_VIDEO, "a playlist") from e

    def _fetch_http(self, job: Job, url: str, src: dict | None,
                    opener: Callable[..., Any] | None = None) -> str:
        from .dvr_ingest import Opening
        open_ = opener or self._open
        part = self._part_for(job)
        folder = os.path.dirname(part)
        restarts = [0]
        fails = 0
        self._tries = 0
        while True:
            self._check()
            have = _size(part)
            headers = {"User-Agent": agent_fallback.agent(url, USER_AGENT)}
            if have:
                headers["Range"] = f"bytes={have}-"
                if job.etag:
                    headers["If-Range"] = job.etag
            self._got = 0
            with self._lock:
                ask = self._ask = Opening()
                if self._halt:
                    ask.cut()
            try:
                with ask:
                    resp = open_(src, url, stream=True, timeout=TIMEOUT, headers=headers)
            except _Stopped:
                raise
            except Exception as e:
                fails = self._try_again(e, fails)
                continue
            with self._lock:
                self._resp = resp
                halted = bool(self._halt)
            if halted:
                self._close(resp)
                self._check()
            try:
                done = self._read_answer(job, resp, part, folder, have, restarts)
            except (_Stopped, _Failed, _Playlist):
                self._close(resp)
                raise
            except _Again:
                self._close(resp)
                continue
            except Exception as e:
                self._close(resp)
                fails = self._try_again(e, fails, wrote=self._got > 0)
                continue
            self._close(resp)
            if done:
                return part
            # Cut before its end: carried on where it stopped.
            log.info("downloads: %s was cut at %d MB - carried on", for_log(job.title),
                     _size(part) // 10**6)
            fails = self._try_again(ConnectionError("cut"), fails, wrote=self._got > 0)

    def _close(self, resp: Any) -> None:
        with self._lock:
            if self._resp is resp:
                self._resp = None
        try:
            resp.close()
        except Exception:
            pass

    def _read_answer(self, job: Job, resp: Any, part: str, folder: str, have: int,
                     restarts: list[int]) -> bool:
        """One answer into *part* (from *have* on). True once the file is
        whole; False when it was cut (to be carried on); _Again to ask anew.
        *restarts*: how often it was read from the start again."""
        status = int(getattr(resp, "status_code", 0) or 0)
        hdrs = getattr(resp, "headers", None) or {}
        ctype = str(hdrs.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        try:
            length: int | None = int(str(hdrs.get("Content-Length") or "").strip())
            if length is not None and length < 0:
                length = None
        except ValueError:
            length = None
        tag = str(hdrs.get("ETag") or "").strip()
        if not re.fullmatch(r'"[!#-~]{0,512}"', tag):
            tag = ""
        tag_id = hashlib.sha256(tag.encode("ascii")).hexdigest() if tag else ""
        if have and status in (206, 416):
            _, whole = _content_range(hdrs.get("Content-Range"))
            if ((whole is not None and job.total and whole != job.total)
                    or (job.tag_id and job.tag_id != tag_id)):
                restarts[0] += 1
                if restarts[0] > MAX_RESTARTS:
                    raise _Failed(WHY_RESUME)
                self._truncate(part)
                raise _Again()
        if status == 416 and have:
            _start, whole = _content_range(hdrs.get("Content-Range"))
            if whole is not None and whole == have:
                with self._lock:
                    job.done = job.total = have
                return True
            log.info("downloads: %s - the server has another file now: from the start",
                     for_log(job.title))
            restarts[0] += 1
            if restarts[0] > MAX_RESTARTS:
                raise _Failed(WHY_RESUME)
            self._truncate(part)
            raise _Again()
        if have and status in PASSING:
            raise _Refused(status)
        if status >= 400 or status not in (200, 206):
            raise _Failed(WHY_STATUS, str(status))
        total: int | None
        if status == 206:
            start, total = _content_range(hdrs.get("Content-Range"))
            if start is None:
                raise _Failed(WHY_RESUME)
            if start != have:
                if start != 0:
                    raise _Failed(WHY_RESUME)
                have = 0
                self._truncate(part)
            if total is None and length is not None:
                total = have + length
        else:
            if have:
                # A server that ignores Range sends the whole file again:
                # read from its start, a few times at most.
                restarts[0] += 1
                if restarts[0] > MAX_RESTARTS:
                    raise _Failed(WHY_RESUME)
                log.info("downloads: the server does not carry on a cut download - "
                         "%s from the start again", for_log(job.title))
                have = 0
                self._truncate(part)
            total = length
        if not have:
            job.etag, job.tag_id = tag, tag_id
        return self._write(job, resp, part, folder, have, total, ctype)

    def _truncate(self, part: str) -> None:
        try:
            fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | _nofollow(), 0o644)
            os.close(fd)
        except OSError as e:
            raise _Failed(WHY_FOLDER, type(e).__name__) from e

    def _write(self, job: Job, resp: Any, part: str, folder: str, have: int,
               total: int | None, ctype: str) -> bool:
        if "html" in ctype:
            raise _Failed(WHY_NOT_VIDEO, "a web page")
        with self._lock:
            job.done = have
            job.total = int(total or 0)
            self._bump()
        self._room((total - have) if total else 0, folder)
        chunks = resp.iter_content(CHUNK)
        if not have:
            from .dvr_ingest import not_a_stream
            head = bytearray()
            for chunk in chunks:
                self._check()
                head += chunk
                if len(head) >= SNIFF:
                    break
            what = not_a_stream(bytes(head[:4 * SNIFF]), ctype)
            if what == "a playlist":
                raise _Playlist()
            if what:
                raise _Failed(WHY_NOT_VIDEO, what)
            if not head:
                if total == 0:
                    raise _Failed(WHY_NOT_VIDEO, "nothing")
                return False
            first: list[bytes] = [bytes(head)]
        else:
            first = []
        flags = os.O_WRONLY | os.O_CREAT | _nofollow() | (os.O_APPEND if have else os.O_TRUNC)
        try:
            fd = os.open(part, flags, 0o644)
        except OSError as e:
            raise _Failed(WHY_FOLDER, type(e).__name__) from e
        done = have
        since = 0
        pace = self._pace_for(job, total)
        with _writing(fd, "ab" if have else "wb") as fh:
            for chunk in _chain(first, chunks):
                self._check()
                if not chunk:
                    continue
                try:
                    fh.write(chunk)
                except OSError as e:        # the disk's fault, never the provider's
                    raise _no_room(e) from e
                done += len(chunk)
                since += len(chunk)
                self._got += len(chunk)
                with self._lock:
                    job.done = done
                    self._took(done)
                    self.version += 1
                self._paced(pace, len(chunk))
                if since >= SPACE_EVERY:
                    since = 0
                    try:
                        fh.flush()
                    except OSError as e:
                        raise _no_room(e) from e
                    self._room(0, folder)
                if total is not None and done > total:
                    raise _Failed(WHY_NOT_VIDEO, "longer than it said")
        self._room(0, folder)
        if total is not None:
            return done >= total
        return True

    def _fetch_hls(self, job: Job, url: str, src: dict | None) -> str:
        why = ""
        if self._own_reads:
            whole, why = self._fetch_hls_own(job, url, src)
            if whole:
                return whole
        raise _Failed(WHY_PLAYER, why)

    def _fetch_hls_own(self, job: Job, url: str, src: dict | None) -> tuple[str, str]:
        """The HLS film read by the app's own player (own_recorder.py), as
        fast as the pace lets it: (its file, ""), or ("", the DOPE_REASON it
        ended with) where it could not."""
        from . import own_recorder
        from . import stream_extras
        part = self._part_for(job)
        folder = os.path.dirname(part)
        self._room(0, folder)
        pace = self._pace_for(job, None)
        over = threading.Event()
        trouble: list[_Failed] = []

        with self._lock:
            job.done, job.total = 0, 0
        try:
            fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | _nofollow(), 0o644)
        except OSError as e:
            raise _Failed(WHY_FOLDER, type(e).__name__) from e
        fh = os.fdopen(fd, "wb")

        def take(data: bytes) -> bool:
            """On the player's thread, which reads on once this is back."""
            if over.is_set():
                return False
            try:
                fh.write(data)
                with self._lock:
                    job.done += len(data)
                    self._took(job.done)
                    self.version += 1
                self._paced(pace, len(data), over)
            except _Stopped:
                return False
            except (OSError, ValueError) as e:
                trouble.append(_no_room(e))
                return False
            return not over.is_set()

        recorder = None
        try:
            try:
                recorder = own_recorder.OwnRecorder(url, take, src, None, stream_extras.keys_for(url))
            except Exception as e:
                log.info("downloads: dopeplayer did not begin (%s)", type(e).__name__)
                _drop(part)
                return "", ""
            log.info("downloads: %s read by dopeplayer", for_log(job.title))
            while recorder.poll() is None:
                self._check()
                self._room(0, folder)
                self._halted.wait(0.2)
            self._check()
            if trouble:
                raise trouble[0]
        except (_Stopped, _Failed):
            _drop(part)              # an HLS film starts again: nothing to carry on
            with self._lock:
                job.done = 0
            raise
        finally:
            over.set()
            if recorder is not None and recorder.poll() is None:
                recorder.terminate()
                try:
                    recorder.wait(5)
                except subprocess.TimeoutExpired:
                    pass
            try:
                fh.close()
            except OSError as e:
                trouble.append(_no_room(e))
        if trouble:
            _drop(part)
            raise trouble[0]
        if recorder.returncode or not _size(part):
            log.info("downloads: dopeplayer could not (%s)", for_log(recorder.error))
            _drop(part)
            return "", str(recorder.reason or "")
        job.missing = recorder.missing
        if recorder.missing:
            log.warning("downloads: %s lacks %d piece(s) its server did not have", for_log(job.title), recorder.missing)
        return self._as_mp4(job, part), ""

    def _as_mp4(self, job: Job, part: str) -> str:
        """The film whole in *part*, as a file of its own: MP4, or the .ts
        where it could not be made one."""
        stem = part[:-len(PART)]
        ts, n = stem + ".ts", 2
        while os.path.lexists(ts):
            ts = f"{stem} ({n}).ts"
            n += 1
        os.replace(part, ts)
        self._keep_whole(job, ts)
        return self._saved(job, ts)

    def _saved(self, job: Job, whole: str) -> str:
        """The film *whole* made an MP4, where it is not one yet. The app
        closing meanwhile leaves the job with its .ts for the next start."""
        folder = os.path.dirname(whole)
        from . import rec_mp4
        result = rec_mp4.remux(whole) if whole.endswith(".ts") else rec_mp4.Result(True, whole)
        if not result.ok and result.why == rec_mp4.STOPPED:
            raise _Stopped("close")
        self._keep_whole(job, result.path)
        # Cancelled, paused or private viewing begun while it was made an
        # MP4: not one of the downloads, and no poster asked for. Nothing
        # more is read of the film, so a connection given up does not stop it.
        if self._halt in ("cancel", "pause", "private"):
            raise _Stopped(self._halt)
        if privacy.private():
            raise _Stopped("private")
        if not result.ok:
            log.info("downloads: %s kept as .ts (%s)", for_log(job.title), result.why)
        try:
            self._room(0, folder)
            if self._cap and self.used_bytes() + _size(result.path) > self._cap:
                raise _Failed(WHY_CAP)
        except _Failed:
            _drop(result.path)
            self._keep_whole(job, "")
            raise
        return result.path

    # -- once whole ------------------------------------------------------------------

    def _settle(self, job: Job, path: str, url: str) -> Item:
        """The file named, its sidecar and poster beside it."""
        folder = os.path.dirname(path)
        if path.endswith(PART):
            try:
                with open(path, "rb") as fh:
                    head = fh.read(512)
            except OSError:
                head = b""
            stem = path[:-len(PART)]
            ext = _video_ext(head, job.ext, url)
            final, n = f"{stem}.{ext}", 2
            while os.path.lexists(final):
                final = f"{stem} ({n}).{ext}"
                n += 1
            os.replace(path, final)
        else:
            final = path
        size = _size(final)
        info: dict[str, Any] = {"format": FORMAT, "kind": job.kind, "source": job.source,
                                "stream_id": job.stream_id, "key": job.key,
                                "title": job.title or os.path.basename(final),
                                "file": os.path.basename(final), "size": size,
                                "added": int(time.time())}
        info.update(clean_meta(job.meta))
        poster = self._poster(job.poster, final + POSTER, job)
        if poster:
            info["poster"] = poster
        if job.kind == "episode":
            sp = self._series_poster(job.series_poster or job.poster, folder, job)
            if sp:
                info["series_poster"] = sp
        try:
            _write_file(final + SIDECAR, _json_bytes(info))
        except OSError as e:
            log.warning("downloads: %s has no sidecar (%s)", for_log(job.title), e)
        return Item(final, size, read_sidecar(final + SIDECAR) or info)

    def _picture(self, address: str, job: Job | None = None) -> bytes | None:
        if not address:
            return None
        try:
            if job is not None and server_of(job.source):
                data = self.server.picture(job, address) if self.server else None
            else:
                data = self.picture(address) if self.picture else None
        except Exception as e:
            log.debug("downloads: no poster: %s", type(e).__name__)
            return None
        return data if data and _picture_ext(data) else None

    def _poster(self, address: str, stem: str, job: Job | None = None) -> str:
        """A poster saved as *stem*.<its type>: its file's name, "" for none."""
        data = self._picture(address, job)
        if data is None:
            return ""
        path = f"{stem}.{_picture_ext(data)}"
        try:
            _write_file(path, data)
        except OSError as e:
            log.debug("downloads: poster not saved: %s", e)
            return ""
        return os.path.basename(path)

    def _series_poster(self, address: str, folder: str, job: Job | None = None) -> str:
        for ext in PICTURE_EXTS:
            name = f"{SERIES_POSTER}.{ext}"
            if os.path.isfile(os.path.join(folder, name)):
                return name
        name = self._poster(address, os.path.join(folder, SERIES_POSTER), job)
        return name

    # -- what is there ----------------------------------------------------------------

    def _came_back(self) -> bool:
        """Whether the folder, not there as it was read last - a drive not
        connected yet -, is there now."""
        if not self._away or time.monotonic() - self._looked < AWAY_LOOK_S:
            return False
        self._looked = time.monotonic()
        return os.path.isdir(self._folder)

    def scan(self) -> None:
        """What is downloaded, read from the sidecars in the folder."""
        root = self._folder
        self._away = not os.path.isdir(root)
        found: dict[tuple[str, str, str], Item] = {}
        for item in scan_folder(root):
            old = found.get(item.ident)
            if old is None or item.added > old.added:
                found[item.ident] = item
        with self._lock:
            if root == self._folder:
                self._items = found
                self._scanned = True
                self._bump()

    @staticmethod
    def _item_of(sidecar: str) -> Item | None:
        data = _sidecar_data(sidecar)
        if data is None:
            return None
        info = _sidecar_info(data)
        if data.get("source_name") and "source_name" not in info:
            # Written before a source's name with a login in it was left out
            # (a test build's): written again without it.
            try:
                _write_file(sidecar, _json_bytes(info))
                log.info("downloads: a sidecar's source name held a login - written again "
                         "without it")
            except OSError as e:
                log.debug("downloads: a sidecar not written again: %s", e)
        video = sidecar[:-len(SIDECAR)]
        if os.path.islink(video):
            return None
        size = _size(video)
        if size <= 0:
            return None
        return Item(video, size, info)


def scan_folder(root: str) -> Iterable[Item]:
    """Each downloaded title under *root*, by its sidecar (no link followed,
    bounded in depth and number)."""
    seen = 0
    stack = [(root, 0)]
    while stack and seen <= SCAN_MAX:
        d, depth = stack.pop()
        try:
            entries = list(os.scandir(d))
        except OSError:
            continue
        for e in entries:
            seen += 1
            if seen > SCAN_MAX:
                log.info("downloads: the folder holds more than %d entries - read so far",
                         SCAN_MAX)
                break
            try:
                if e.is_dir(follow_symlinks=False):
                    if depth < SCAN_DEPTH:
                        stack.append((e.path, depth + 1))
                    continue
                if not e.name.endswith(SIDECAR) or not e.is_file(follow_symlinks=False):
                    continue
            except OSError:
                continue
            item = Downloads._item_of(e.path)
            if item is not None:
                yield item


class _Again(Exception):
    """Ask the server anew."""


def _chain(first: Iterable[bytes], rest: Iterable[bytes]) -> Iterable[bytes]:
    yield from first
    yield from rest
