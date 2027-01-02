"""The home server's recordings, recording jobs and series rules over its API
(services/server_api.py; docs/design/server-api.md, sections 10.1 to 10.3 -
steps 2 and 3 of its build order). No Qt.

**Who records.** A job made here goes on the household's list of the
server's own recorder - ``dopeiptv --server``'s (services/server_recorder.py),
or the window's when the window hosts the server - and is recorded there
alone: a desktop paired from another computer never holds it. Where a
window and a server share the settings folder (one computer, or two that
share it), core/rec_claims.py's claim per job is what makes one of them
record it, as for every job of that list. A series rule made here is kept
with the household's rules (``series_rules_<source id>``), which that
recorder looks through.

**What a request may do** (section 8.4; the maintainer's decision 3):
``recordings`` - beside ``watch``, or ``record`` and ``admin`` that hold it -
lists the finished recordings and plays them (``Range``), lists the jobs and
the rules; ``record`` makes, changes and cancels jobs and makes and removes
rules; deleting a recording, and hiding one, needs ``admin``. A kids device gets
none of it (``403 kids``): a kids profile plays no recording in the app
(ui/mw_profiles.KIDS_NEVER), so its device does not either.

**What a device sees** (``Seen``): one paired with ``admin`` sees every
job, rule and recording. Any other sees, changes and cancels only the jobs
on a channel of its own lineup (``lineup_for``: server mode's sources and
categories - never a hidden or locked one, nor one for adults unless the
server lets them out) and the rules on one - a rule on any channel is the
admin's alone to see and remove -, and of the recordings only those whose
sidecar names a channel of its lineup, or none at all; one outside it is a
404 as if it were not there.

**Hidden** (``hide``, ``PATCH recordings/<id> {"hidden"}``): a recording the
person hides is listed, played and named to no device but an admin's - nor
the job that made it, in the web player, a virtual channel or a shared
folder -, and one being read ends within ALIVE_S. Kept in its sidecar
(core/recording ``set_hidden``). Every 404 of a recording says GONE
(``recording_gone``), whether it was deleted, hidden or never one the device
saw.

**Recordings** are the recordings folder's video files, finished ones only
(never one being recorded, saved as MP4 or written in the last
``SETTLE_S``: ``finished``), each named by an id that says nothing of its
path - ``r_`` and an HMAC-SHA256 of its path inside the folder under a key
of the server's (``RecIds``: from its TLS key, so the ids stay the same from
run to run, never in a backup) - found again only among those listed: a
client never sends a path, and an id never reaches a file outside the
folder (a link, a file outside it by any spelling, is not listed). ``POST
recordings/<id>/play`` is the library's play (services/server_library.py,
section 19.3) of a recording: as it is, or HLS of what the device plays,
read and ended over the library's own ``library/play`` routes; what a
device may see is asked again for each piece, and no resume point is kept.
A listing says how long each is (``length``) once the player has looked
(``Lengths``, on a thread of its own), null until then or when it does not
know. The
folder is walked off the host's thread, bounded (``WALK_MAX`` files,
``DEPTH_MAX`` folders deep), and kept ``LIST_KEEP_S``. A file is served
with ``Range`` (one range; a 416 for one past its end), opened without
following a link; its frame is services/server_rec_pictures.py's.

**Jobs**: with a programme its padding is Settings > Recording's, else the
times as given; never longer than ``LENGTH_MAX`` nor further ahead than
``AHEAD_MAX``; the channel one of the device's lineup (services/server_api's
``lineup_for``) - and, when the client names it (``channel_name``, a rule's
``channel.name``), known here by that name, else ``409``: one source id on
two computers, a legacy "default", may be two providers -, its address the server's own - a portal's asked as the
recording starts (core/series_plan.links_later), as the window does. Less
than the recordings' floor free: ``507 disk_full``. What plays privately is
named to nobody (a job's ``private``). Rules: ``title`` or ``word``, one
channel of the lineup or any, ``record`` alone (a reminder needs a screen).

Everything a body says is checked (``_text``, core/num); the host's own
objects - the recorder and its settings - are touched only on its thread,
through its ``rec_call`` (a window's bridge, the headless recorder's own).
"""
from __future__ import annotations

import hashlib
import hmac
import mimetypes
import os
import re
import shutil
import stat
import threading
import time
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Protocol

from ..core import num, outside_text
from ..core.file_watch import Played
from ..core.log import log
from ..core.privacy import for_log
from ..core.restream import write_media

#: What info's capabilities gain with this.
CAPABILITIES = ("recordings", "recordings_play", "recordings_thumbnails")
#: And for a device that records: making jobs and rules; for an admin:
#: hiding a recording from the other devices.
RECORD_CAPABILITIES = ("rules",)
ADMIN_CAPABILITIES = ("recordings_hide",)
#: A listing waits this long at most for the lengths of its page; the rest
#: are there the next time it is asked for.
LENGTH_WAIT_S = 1.0
#: A file whose length was not found is looked into again after this long.
LENGTH_AGAIN_S = 600.0
#: A file written within this many seconds is not finished yet.
SETTLE_S = 10.0
#: The folder walked no further than this.
WALK_MAX = 10_000
DEPTH_MAX = 8
LENGTHS_KEPT = 2 * WALK_MAX
#: A listing kept this long (a player asks for a file range after range).
LIST_KEEP_S = 15.0
#: A job: never longer than this, nor starting further ahead.
LENGTH_MAX = 24 * 3600
AHEAD_MAX = 366 * 86400
TITLE_MAX = 200
#: Past this many recordings still to come, or series rules, kept on the
#: host - the window's and the server's together, as the list and the
#: rules' stores hold them - the API makes no more (409).
JOBS_MAX = 500
RULES_MAX = 200
#: What a file is read in.
CHUNK = 256 * 1024
#: How often a file read asks its *alive* whether to go on (seconds).
ALIVE_S = 1.0
_RID = re.compile(r"r_[0-9a-f]{20}")
_JID = re.compile(r"[0-9A-Za-z_-]{1,64}")
_RANGE = re.compile(r"bytes=(\d{0,18})-(\d{0,18})")
#: A video file's type by its extension (the recorder's own extensions).
TYPES = {".mp4": "video/mp4", ".ts": "video/mp2t", ".m2ts": "video/mp2t",
         ".mkv": "video/x-matroska", ".webm": "video/webm", ".avi": "video/x-msvideo",
         ".mov": "video/quicktime"}
STATES = ("scheduled", "held", "recording", "done", "failed", "cancelled")


def _api_error(*a: Any, **kw: Any) -> Exception:
    from .server_api import ApiError
    return ApiError(*a, **kw)


@dataclass
class RecCtx:
    """What a function run on the host's thread is handed: the recorder
    (core/recording.RecordingManager), the host's settings, a source's
    series rules (core/series_rules.SeriesRuleStore - the window's own for
    its active source), and how the rules are looked through soon."""
    rec: Any
    settings: Any
    rules: Callable[[str], Any]
    plan_soon: Callable[[], None] = field(default=lambda: None)
    #: Who records here, for a job's ``by``: "server" or "window".
    who: str = "server"


def _text(value: Any, most: int = TITLE_MAX) -> str:
    """Text from a body as it is kept: control, format and separator
    characters out, runs of space one, at most *most* characters."""
    return outside_text.clean(value, most)


def _time(value: Any, name: str) -> int:
    t = num.whole(value, None, lo=1, hi=10 ** 11) if type(value) in (int, float) else None
    if t is None:
        raise _api_error(422, "invalid", f"{name} is a time in seconds since 1970", field=name)
    return t


# -- the recordings' ids ----------------------------------------------------------------------

class RecIds:
    """A recording's id from its path inside the folder: ``r_`` and 20 hex
    of an HMAC-SHA256 under a key of the server's."""

    def __init__(self, secret: bytes) -> None:
        self._key = hashlib.sha256(b"dopeIPTV server recording ids v1" + secret).digest()

    def of(self, rel: str) -> str:
        mac = hmac.new(self._key, rel.replace(os.sep, "/").encode("utf-8", "surrogateescape"),
                       hashlib.sha256)
        return "r_" + mac.hexdigest()[:20]


def ids_of(api: Any) -> RecIds:
    """The API's ids, made from its TLS key once (read 0600, no link)."""
    have = getattr(api, "_rec_ids", None)
    if isinstance(have, RecIds):
        return have
    from ..core import server_identity
    ident = api.identity
    secret = server_identity.read_private(ident.key_path) if ident is not None else None
    if not secret:
        raise _api_error(503, "starting", "the server is starting")
    ids = RecIds(secret)
    api._rec_ids = ids
    return ids


# -- the finished recordings -------------------------------------------------------------------

def busy_paths(rec: Any) -> set[str]:
    """(the host's thread) The files a recording writes now: being recorded,
    here or by the other recorder, or saved as MP4 now or at the next start."""
    out = {str(j.get("path") or "") for j in list(getattr(rec, "jobs", []))
           if j.get("status") == "recording" or j.get("remux") == "running"
           or (j.get("_elsewhere") and j.get("path"))}
    out |= {str(p) for p in getattr(rec, "_remuxing", set())}
    try:
        from ..core import rec_mp4
        out |= {str(e.get("ts") or "") for e in rec_mp4.Journal(rec.settings).items()}
    except Exception as e:  # noqa: BLE001 - what it cannot read is not listed as busy
        log.debug("server: the remuxes to come not read: %s", e)
    out.discard("")
    return {os.path.normcase(os.path.abspath(p)) for p in out}


def recorder_state(ctx: RecCtx) -> tuple[str, set[str]]:
    return str(ctx.rec.directory()), busy_paths(ctx.rec)


@dataclass(frozen=True)
class Recording:
    rid: str
    path: str
    rel: str
    title: str
    channel: str
    start: int
    size: int
    ext: str
    changed: int = 0
    #: Hidden by the person from every device but an admin's.
    hidden: bool = False

    def view(self, length: float | None = None, admin: bool = False) -> dict[str, Any]:
        """As a client is told it - whether it is hidden an *admin* alone."""
        folder = os.path.dirname(self.rel).replace(os.sep, "/")
        return {**({"hidden": self.hidden} if admin else {}), "id": self.rid, "title": self.title, "channel": self.channel,
                "start": self.start, "length": length, "size": self.size,
                "format": self.ext.lstrip("."), "folder": folder}


def finished(root: str, busy: set[str], ids: RecIds, now: float | None = None,
             most: int = WALK_MAX) -> list[Recording]:
    """The finished recordings under *root*, the newest first: video files,
    no link, inside the folder by every spelling, not a download, not
    *busy*, not written in the last SETTLE_S. Hidden folders left out,
    DEPTH_MAX deep, *most* files at most."""
    from ..core.recording import RecordingManager, _inside, read_info
    now = time.time() if now is None else now
    exts = RecordingManager.VIDEO_EXTS
    try:
        top = os.path.realpath(root)
    except (OSError, ValueError):
        return []
    if not os.path.isdir(top):
        return []
    out: list[Recording] = []
    seen = 0
    for dirpath, dirs, names in os.walk(root, followlinks=False):
        rel_dir = os.path.relpath(dirpath, root)
        depth = 0 if rel_dir == "." else rel_dir.count(os.sep) + 1
        dirs[:] = sorted(d for d in dirs if not d.startswith(".")) if depth < DEPTH_MAX else []
        for n in sorted(names):
            seen += 1
            if seen > most:
                return sorted(out, key=lambda r: r.start, reverse=True)
            ext = os.path.splitext(n)[1].lower()
            if ext not in exts or n.startswith("."):
                continue
            p = os.path.join(dirpath, n)
            if os.path.normcase(os.path.abspath(p)) in busy or os.path.exists(p + ".dl.json"):
                continue
            if not _inside(root, p):
                continue
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if now - st.st_mtime < SETTLE_S:
                continue
            rel = os.path.relpath(p, root)
            info = read_info(p)
            start = int(info.get("start") or st.st_mtime)
            out.append(Recording(ids.of(rel), p, rel,
                                 str(info.get("title") or os.path.splitext(n)[0])[:TITLE_MAX],
                                 str(info.get("channel") or ""), start, int(st.st_size), ext,
                                 int(st.st_mtime), info.get("hidden") is True))
    return sorted(out, key=lambda r: r.start, reverse=True)


class _Listing:
    """The last listing, kept LIST_KEEP_S (a player's ranges ask again)."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.at = -1e18
        self.root = ""
        self.items: list[Recording] = []


def listing(api: Any, fresh: bool = False) -> list[Recording]:
    """The finished recordings of *api*'s host: the folder and what is busy
    asked on the host's thread, the folder walked on this one."""
    keep: _Listing = api.__dict__.setdefault("_rec_listing", _Listing())
    with keep.lock:
        if not fresh and time.monotonic() - keep.at < LIST_KEEP_S:
            return list(keep.items)
    root, busy = call(api, recorder_state)
    items = finished(root, busy, ids_of(api))
    with keep.lock:
        keep.at, keep.root, keep.items = time.monotonic(), root, items
    return list(items)


class Lengths:
    """How long recordings are, in seconds, as the player says it: looked
    into once per path, size and time, one file after another on a thread
    that ends when there are none left - never on the host's."""

    def __init__(self, look: Callable[[str], float | None] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        from ..core import own_convert
        self._look = look or own_convert.duration
        self._clock = clock
        self._changed = threading.Condition()
        self._known: OrderedDict[tuple[str, int, int], tuple[float | None, float]] = OrderedDict()
        self._wanted: OrderedDict[tuple[str, int, int], None] = OrderedDict()
        self._running = False

    @staticmethod
    def _key(r: Recording) -> tuple[str, int, int]:
        return r.path, r.size, r.changed

    def _missing(self, key: tuple[str, int, int]) -> bool:
        got = self._known.get(key)
        return got is None or (got[0] is None and self._clock() - got[1] >= LENGTH_AGAIN_S)

    def of(self, items: list[Recording], wait: float = LENGTH_WAIT_S) -> list[int | None]:
        """The length of each of *items*, None where it is not known yet;
        those looked for now, waited for *wait* seconds at most."""
        keys = [self._key(r) for r in items]
        until = time.monotonic() + wait
        with self._changed:
            missing = [k for k in keys if self._missing(k)]
            for k in reversed(missing):         # the page asked for last goes first
                self._wanted[k] = None
                self._wanted.move_to_end(k, last=False)
            while len(self._wanted) > LENGTHS_KEPT:
                self._wanted.popitem()
            if self._wanted and not self._running:
                self._running = True
                try:
                    threading.Thread(target=self._run, daemon=True, name="rec-lengths").start()
                except RuntimeError:
                    self._running = False       # no thread to be had: asked for again
            while self._running and any(self._missing(k) for k in missing):
                left = until - time.monotonic()
                if left <= 0:
                    break
                self._changed.wait(left)
            found = [self._known.get(k, (None, 0.0))[0] for k in keys]
        return [None if s is None else round(s) for s in found]

    def _run(self) -> None:
        while True:
            with self._changed:
                if not self._wanted:
                    self._running = False
                    self._changed.notify_all()
                    return
                key, _none = self._wanted.popitem(last=False)
            try:
                got = self._look(key[0])
            except Exception as e:  # noqa: BLE001 - a length that is not known
                log.debug("server: a recording's length not found (%s)", type(e).__name__)
                got = None
            with self._changed:
                self._known[key] = (got if got and got > 0 else None, self._clock())
                self._known.move_to_end(key)
                while len(self._known) > LENGTHS_KEPT:
                    self._known.popitem(last=False)
                self._changed.notify_all()


def lengths_of(api: Any) -> Lengths:
    return api.__dict__.setdefault("_rec_lengths", Lengths())


#: The code of a 404 for a recording a device may no longer have: deleted,
#: hidden or never seen by it - the same for each, so that it never says that
#: one is there but hidden.
GONE = "recording_gone"


def gone() -> Exception:
    return _api_error(404, GONE, "no such recording")


def _need_right(dev: Any) -> None:
    """A 403 for a device that may not see the recordings."""
    _no_kids(dev)
    if not dev.may("recordings"):
        raise _api_error(403, "scope", "this device may not see the recordings")


def may_read_on(api: Any, did: str, path: str) -> bool:
    """Whether device *did* may go on reading the recording at *path*: still
    paired, its right not taken away, the recording not hidden from it
    since."""
    from ..core.recording import is_hidden
    now = api.store.get(did)
    return now is not None and not now.kids and bool(now.may("recordings")) \
        and (bool(now.may("admin")) or not is_hidden(path))


def seen_recording(api: Any, dev: Any, rid: str) -> Recording:
    """The finished recording *rid* as *dev* sees it, else a 404 (a 403 for
    a kids device or one without the right)."""
    from ..core.recording import is_hidden
    _need_right(dev)
    item = next((r for r in listing(api) if r.rid == rid), None)
    if item is None:
        item = next((r for r in listing(api, fresh=True) if r.rid == rid), None)
    # The listing is kept a while: hidden since is asked of the file itself.
    if item is None or not Seen(api, dev).recording(item) \
            or not (dev.may("admin") or not is_hidden(item.path)):
        raise gone()
    return item


def forget_listing(api: Any) -> None:
    keep = api.__dict__.get("_rec_listing")
    if isinstance(keep, _Listing):
        with keep.lock:
            keep.at = -1e18


def hidden_changed(api: Any, paths: list[str], hidden: bool) -> None:
    """The recordings at *paths* were hidden or shown again (here, or in the
    host's own window): what is listed is made again, the shared folders'
    too - a hidden one out of theirs at once."""
    forget_listing(api)
    shelf = getattr(api, "library", None)
    if shelf is not None:
        shelf.hide(paths, hidden)


def hide(api: Any, rid: str, hidden: bool, by: Any) -> Recording:
    """Recording *rid* hidden from every device but an admin's, or shown
    again, as the admin *by* chose: the recording now."""
    item = next((r for r in listing(api, fresh=True) if r.rid == rid), None)
    if item is None:
        raise gone()

    def keep(ctx: RecCtx) -> bool:
        return bool(ctx.rec.set_hidden(item.path, hidden))
    if not call(api, keep):
        raise _api_error(409, "conflict", "the recordings folder could not be written")
    hidden_changed(api, [item.path], hidden)
    log.info("server: a recording %s by %s - %s", "hidden" if hidden else "shown again",
             by.name, for_log(item.title))
    return replace(item, hidden=hidden)


def call(api: Any, fn: Callable[[RecCtx], Any]) -> Any:
    """*fn* run on the host's thread with its RecCtx; 503 when the host
    records nothing (the server's claims could not be kept)."""
    host = api.home.host
    run = getattr(host, "rec_call", None)
    if not callable(run):
        raise _api_error(503, "unavailable", "this server records nothing")
    try:
        return run(fn)
    except LookupError as e:
        raise _api_error(503, "unavailable", "this server records nothing") from e


# -- serving a file -------------------------------------------------------------------------

def read_range(header: Any, size: int) -> tuple[int, int] | None | bool:
    """A ``Range`` header for a file of *size* bytes: (first, last), None to
    send it whole (no header, several ranges, or one that does not read),
    False for one past its end (416)."""
    if not isinstance(header, str) or not header.strip():
        return None
    m = _RANGE.fullmatch(header.strip().replace(" ", ""))
    if m is None:
        return None
    a, b = m.group(1), m.group(2)
    if not a and not b:
        return None
    if not a:
        n = int(b)
        if n == 0:
            return False
        return max(0, size - n), size - 1
    first = int(a)
    last = int(b) if b else size - 1
    if first >= size or last < first:
        return False
    return first, min(last, size - 1)


class Servable(Protocol):
    """A file the API hands out whole or in a range: a recording, a file of
    the library (services/server_library.py), a piece of its HLS."""

    @property
    def path(self) -> str: ...

    @property
    def ext(self) -> str: ...


def file_tag(api: Any, path: str) -> Callable[[os.stat_result], str]:
    """The strong ETag of the file at *path* as it is on the disk now: of its
    size and time of change, under the key the ids are made with - it says
    nothing of either."""
    from .server_library import ids_of as library_ids
    ids = library_ids(api)

    def tag(st: os.stat_result) -> str:
        return '"' + ids.of("", f"etag\n{st.st_size}\n{st.st_mtime_ns}\n{path}") + '"'
    return tag


def serve_file(h: Any, item: Servable, head: bool, ctype: str = "",
               mark: str | None = None, alive: Any = None,
               headers: dict[str, str] | None = None,
               check: Callable[[int, os.stat_result], bool] | None = None,
               tag: Callable[[os.stat_result], str] | None = None) -> None:
    """The recording *item* to handler *h*: whole or the range asked; *ctype*
    its type where its extension does not say it (the library's HLS);
    *mark* the server's kind where *h* has no API (the Xtream output's);
    *alive*, asked every ALIVE_S while it is read, saying no ends it;
    *headers* more of them with the file (DLNA's, services/server_dlna.py).
    *check* validates the open descriptor before sending even its length.
    *tag* makes its ETag of the open descriptor: a range asked with an
    ``If-Range`` that is not it gets the whole file."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    if check is not None:
        flags |= getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(item.path, flags)
    except OSError as e:
        raise _api_error(404, "not_found", "no such recording") from e
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or (check is not None and not check(fd, st)):
            raise _api_error(404, "not_found", "no such recording")
        size = int(st.st_size)
        etag = tag(st) if tag is not None else ""
        asked = h.headers.get("If-Range") if etag else None
        # The file changed since (or the client names it by a date, which this
        # one never said): a part of it would not fit what the client has.
        other = asked is not None and asked.strip() != etag
        want = None if other else read_range(h.headers.get("Range"), size)
        from .server_api import SAFE_HEADERS
        base = {**SAFE_HEADERS, "X-dopeIPTV-Server":
                mark if mark is not None else str(h.api.home.mark)}
        if etag:
            base["ETag"] = etag
        if h.close_connection:
            base["Connection"] = "close"
        ctype = (ctype or TYPES.get(item.ext) or mimetypes.types_map.get(item.ext)
                 or "video/mp2t")
        if want is False:
            h.send_response(416)
            for k, v in {**base, "Content-Range": f"bytes */{size}",
                         "Content-Length": "0"}.items():
                h.send_header(k, v)
            h.end_headers()
            return
        first, last = want if isinstance(want, tuple) else (0, size - 1)
        length = max(0, last - first + 1)
        h.send_response(206 if isinstance(want, tuple) else 200)
        extra = {"Content-Type": ctype, "Content-Length": str(length), "Accept-Ranges": "bytes",
                 **(headers or {})}
        if isinstance(want, tuple):
            extra["Content-Range"] = f"bytes {first}-{last}/{size}"
        for k, v in {**base, **extra}.items():
            h.send_header(k, v)
        h.end_headers()
        if head or length == 0:
            return
        os.lseek(fd, first, os.SEEK_SET)
        left = length
        from .server_api import ANSWER_S
        looked = time.monotonic()
        while left > 0:
            if alive is not None and time.monotonic() - looked >= ALIVE_S:
                looked = time.monotonic()
                if not alive():
                    h.close_connection = True
                    break
            chunk = os.read(fd, min(CHUNK, left))
            if not chunk:
                break
            h._idle_limit(ANSWER_S)
            write_media(h, chunk)
            left -= len(chunk)
        if left > 0:
            h.close_connection = True       # the file shrank under it: the length was a lie
    finally:
        os.close(fd)


# -- the jobs ---------------------------------------------------------------------------------

def job_state(j: dict) -> str:
    status = str(j.get("status") or "")
    if status == "scheduled":
        return "held" if j.get("_held") else "scheduled"
    return status if status in STATES else "failed"


def job_view(j: dict, who: str = "server") -> dict[str, Any]:
    """A job as a client is told it - what plays privately named to nobody.
    ``recording`` is filled in where the jobs are listed (``jobs_answer``)."""
    el = j.get("_elsewhere") or {}
    private = bool(el.get("private") or j.get("_private"))
    later = j.get("url_later") or {}
    stream = j.get("stream_key") or (later.get("stream_id") if isinstance(later, dict) else None)
    stop = j.get("stop")
    return {"id": str(j.get("id") or ""),
            "title": "" if private else str(j.get("title") or ""),
            "channel": "" if private else str(j.get("channel") or ""),
            "source": str(j.get("source") or "") or None,
            "stream": None if private or stream in (None, "") else str(stream),
            "start": int(num.number(j.get("start"), 0.0, lo=0, hi=1e11)),
            "stop": int(num.number(stop, 0.0, lo=0, hi=1e11)) if stop else None,
            "state": job_state(j), "by": str(el.get("who") or who),
            "rule": str(j.get("rule") or "") or None, "private": private,
            "error": "" if private else str(j.get("error") or ""), "recording": None}


class Seen:
    """What device *dev* sees of the jobs, rules and recordings: everything
    with ``admin``; else what is on a channel of its own lineup - a
    recording that names no channel too. Made on the API's thread (its
    lineup), asked on any."""

    def __init__(self, api: Any, dev: Any) -> None:
        self.all = bool(dev.may("admin"))
        self.recordings = bool(dev.may("recordings")) and not dev.kids
        chans = [] if self.all else list(api.lineup_for(dev))
        self.keys = {(str(c.source), str(c.stream)) for c in chans}
        self.names = {str(c.name).casefold() for c in chans}

    def job(self, j: dict) -> bool:
        if self.all:
            return True
        later = j.get("url_later")
        later = later if isinstance(later, dict) else {}
        source = j.get("source") or later.get("source")
        stream = j.get("stream_key") or later.get("stream_id")
        return bool(source) and stream not in (None, "") \
            and (str(source), str(stream)) in self.keys

    def rule(self, rule: dict, source: str) -> bool:
        from ..core import series_rules
        if self.all:
            return True
        ch = rule.get("channel") if rule.get("scope") == series_rules.THIS else None
        key = series_rules.stream_key(ch) if isinstance(ch, dict) else None
        return key not in (None, "") and (source, str(key)) in self.keys

    def recording(self, r: "Recording") -> bool:
        from ..core.rec_hide import hiding
        return self.recordings and recording_visible(r.channel, self.all, self.names,
                                                     r.hidden or hiding(r.path))


def recording_visible(channel: str, admin: bool, names: set[str], hidden: bool) -> bool:
    """A virtual channel and a direct play have the same recording
    restrictions (``recordings`` is the caller's to ask)."""
    return admin or (not hidden and (not channel or channel.casefold() in names))


#: A job over, whose file may be among the recordings.
OVER = ("done", "failed", "cancelled")


def _same(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _jobs(ctx: RecCtx, seen: Seen | None = None) -> list[tuple[dict[str, Any], str]]:
    """The jobs *seen* sees, each with the file it left ("" for none)."""
    out = []
    for j in list(ctx.rec.jobs):
        if seen is not None and not seen.job(j):
            continue
        view = job_view(j, ctx.who)
        path = str(j.get("path") or "") if view["state"] in OVER else ""
        out.append((view, path))
    return sorted(out, key=lambda x: (x[0]["start"], x[0]["id"]))


def jobs_answer(api: Any, dev: Any) -> list[dict[str, Any]]:
    """``GET jobs``: each that is over with the id of its recording, once
    that is listed and *dev* sees it. One whose recording is hidden from
    *dev* is not there at all: its title would say what was hidden. Nor is
    one whose file is not where it says - renamed or moved since, in the
    other recorder's process perhaps: whether it is hidden is not known."""
    from ..core.recording import is_hidden
    seen = Seen(api, dev)
    rows = call(api, lambda ctx: _jobs(ctx, seen))
    if not seen.all:
        rows = [(view, path) for view, path in rows if not path or (os.path.isfile(path) and not is_hidden(path))]
    if any(path for _v, path in rows):
        rids = {_same(r.path): r.rid for r in listing(api) if seen.recording(r)}
        for view, path in rows:
            if path and not view["private"]:
                view["recording"] = rids.get(_same(path))
    return [view for view, _path in rows]


def _job_of(ctx: RecCtx, jid: str, seen: Seen | None = None) -> dict:
    j = next((k for k in ctx.rec.jobs if str(k.get("id")) == jid), None)
    if j is None or not (seen is None or seen.job(j)):
        raise _api_error(404, "not_found", "no such job")
    return j


def _fold(name: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", name).casefold().split())


def _channel(api: Any, dev: Any, body: dict, name: Any = None) -> Any:
    """The lineup channel *body* names (``source``, ``stream``) for *dev*;
    with *name* - the channel's name as the client knows it - one known
    here by another name is refused (409): the same id of a source on two
    computers - a legacy "default" - may be two providers."""
    source, stream = body.get("source"), body.get("stream")
    if type(stream) is int:
        stream = str(stream)
    if not isinstance(source, str) or not source or len(source) > 64:
        raise _api_error(422, "invalid", "source is a served source's id", field="source")
    if not isinstance(stream, str) or not stream or len(stream) > 64:
        raise _api_error(422, "invalid", "stream is a channel's id", field="stream")
    if api.home.source(source) is None:
        raise _api_error(404, "not_found", "no such source")
    ch = next((c for c in api.lineup_for(dev) if c.source == source and c.stream == stream), None)
    if ch is None:
        raise _api_error(404, "not_found", "no such channel")
    if name is not None:
        if not isinstance(name, str) or len(name) > TITLE_MAX:
            raise _api_error(422, "invalid", "the channel's name is text", field="channel_name")
        if name.strip() and _fold(name) != _fold(str(ch.name)):
            raise _api_error(409, "conflict", "that channel has another name here",
                             field="channel_name")
    return ch


def _times(body: dict, now: float) -> tuple[int, int, dict | None]:
    """(start, stop, programme or None) of a job's body, checked."""
    prog = body.get("programme")
    if prog is not None:
        if not isinstance(prog, dict):
            raise _api_error(422, "invalid", "programme is {start, stop}", field="programme")
        start, stop = _time(prog.get("start"), "programme.start"), \
            _time(prog.get("stop"), "programme.stop")
    else:
        start, stop = _time(body.get("start"), "start"), _time(body.get("stop"), "stop")
    if stop <= start or stop - start > LENGTH_MAX:
        raise _api_error(422, "invalid", "stop comes after start, within a day", field="stop")
    if stop <= now:
        raise _api_error(422, "invalid", "stop is to come", field="stop")
    if start > now + AHEAD_MAX:
        raise _api_error(422, "invalid", "start is within a year", field="start")
    return start, stop, ({"start": start, "stop": stop} if prog is not None else None)


def _disk_ok(api: Any) -> None:
    from ..core.recording import DISK_FLOOR
    try:
        root = call(api, lambda ctx: str(ctx.rec.directory()))
        if not os.path.isdir(root):
            return                      # made by the recorder as it records
        free = shutil.disk_usage(root).free
    except OSError:
        return
    if free < DISK_FLOOR:
        raise _api_error(507, "disk_full", "less than the recordings' floor is free")


def add_job(api: Any, dev: Any, body: dict, now: float | None = None) -> dict[str, Any]:
    """``POST jobs``: a recording of a channel of *dev*'s lineup, on the
    host's recorder."""
    from ..core import series_plan, series_rules
    from ..core.recording import RecordingManager
    now = time.time() if now is None else now
    ch = _channel(api, dev, body, body.get("channel_name"))
    start, stop, prog = _times(body, now)
    title = _text(body.get("title")) or ch.name
    pl = api.home.source(ch.source) or {}
    later = False
    url = ""
    try:
        client = api.home.share._client(pl)
        later = series_plan.links_later(client)
        if not later:
            url = str(client.live_url(ch.stream, "ts") or "")
    except Exception as e:  # noqa: BLE001 - the source's client: said, never more
        log.info("server: a recording not scheduled - its source cannot be read (%s)",
                 type(e).__name__)
        raise _api_error(503, "unavailable", "the source cannot be read now") from e
    if not url and not later:
        raise _api_error(503, "unavailable", "the channel has no address now")
    _disk_ok(api)
    extra: dict[str, Any] = {"source": ch.source, "source_kind": str(pl.get("kind") or "xtream"),
                             "stream_key": ch.stream}
    if later:
        extra[RecordingManager.LATER] = {"source": ch.source, "stream_id": ch.stream}
    if prog is not None:
        extra.update(prog_start=prog["start"], prog_stop=prog["stop"])

    def make(ctx: RecCtx) -> dict[str, Any]:
        if sum(1 for j in list(ctx.rec.jobs) if j.get("status") == "scheduled") >= JOBS_MAX:
            raise _api_error(409, "conflict", f"{JOBS_MAX} recordings are scheduled already")
        a, b = start, stop
        if prog is not None:
            before, after = series_rules.padding(ctx.settings)
            a, b = (int(x) for x in series_rules.padded(start, stop, before, after, now))
        j = ctx.rec.add_job(url, title, a, b, icon=ch.logo or "", channel=ch.name,
                            extra=dict(extra))
        return job_view(j, ctx.who)
    made = call(api, make)
    log.info("server: a recording scheduled by %s - %s", dev.name, for_log(title))
    return made


def change_job(api: Any, jid: str, body: dict, now: float | None = None,
               seen: Seen | None = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    start, stop, _prog = _times({"start": body.get("start"), "stop": body.get("stop")}, now)

    def change(ctx: RecCtx) -> dict[str, Any]:
        j = _job_of(ctx, jid, seen)
        from ..core import rec_target
        if rec_target.is_archive(j):
            raise _api_error(409, "conflict", "this catch-up slot is reserved for the whole programme")
        if j.get("status") != "scheduled" or j.get("_elsewhere"):
            raise _api_error(409, "conflict", "only a recording still to come changes its times")
        ctx.rec.update_job_times(jid, float(start), float(stop))
        return job_view(_job_of(ctx, jid), ctx.who)
    return call(api, change)


def cancel_job(api: Any, jid: str, dev: Any) -> None:
    seen = Seen(api, dev)

    def cancel(ctx: RecCtx) -> str:
        j = _job_of(ctx, jid, seen)
        title = str(j.get("title") or "")
        if j.get("status") in ("scheduled", "recording"):
            ctx.rec.cancel(jid)
        else:
            ctx.rec.remove_job(jid)
        return title
    title = call(api, cancel)
    log.info("server: a recording cancelled by %s - %s", dev.name, for_log(title))


# -- the rules --------------------------------------------------------------------------------

def rule_view(rule: dict, source: str) -> dict[str, Any]:
    from ..core import series_rules
    ch = rule.get("channel") if rule.get("scope") == series_rules.THIS else None
    return {"id": str(rule.get("id") or ""), "source": source,
            "kind": "word" if rule.get("kind") == series_rules.WORD else "title",
            "text": str(rule.get("text") or ""),
            "channel": ({"stream": series_rules.stream_key(ch),
                         "name": str((ch or {}).get("name") or "")} if ch else None),
            "action": series_rules.action(rule), "new_only": series_rules.new_only(rule),
            **({"try_another": True} if series_rules.try_another(rule) else {})}


def rules(api: Any, source: str | None, seen: Seen | None = None) -> list[dict[str, Any]]:
    from ..core import series_rules
    if source is not None and api.home.source(source) is None:
        raise _api_error(404, "not_found", "no such source")
    pids = [source] if source is not None else [str(p["id"]) for p in api.home.served()]

    def read(ctx: RecCtx) -> list[dict[str, Any]]:
        out = []
        for pid in pids:
            for r in ctx.rules(pid).rules():
                if series_rules.action(r) == series_rules.RECORD \
                        and (seen is None or seen.rule(r, pid)):
                    out.append(rule_view(r, pid))
        return out
    return call(api, read)


def add_rule(api: Any, dev: Any, body: dict) -> dict[str, Any]:
    from ..core import series_rules
    source = body.get("source")
    if not isinstance(source, str) or api.home.source(source) is None:
        raise _api_error(404, "not_found", "no such source")
    kind = {"title": series_rules.EXACT, "word": series_rules.WORD}.get(str(body.get("kind")))
    if kind is None:
        raise _api_error(422, "invalid", "kind is title or word", field="kind")
    text = _text(body.get("text"))
    if not text:
        raise _api_error(422, "invalid", "text is the title or a word in it", field="text")
    if body.get("action", "record") != "record":
        raise _api_error(422, "invalid", "action is record (a reminder needs a screen)",
                         field="action")
    new_only = body.get("new_only", False)
    if not isinstance(new_only, bool):
        raise _api_error(422, "invalid", "new_only is true or false", field="new_only")
    try_another = body.get("try_another", False)
    if type(try_another) is not bool or try_another and not new_only:
        raise _api_error(422, "invalid", "try_another requires new_only and a boolean",
                         field="try_another")
    given = body.get("channel")
    channel = None
    if given is not None:
        if not isinstance(given, dict):
            raise _api_error(422, "invalid", "channel is {stream} or null", field="channel")
        ch = _channel(api, dev, {"source": source, "stream": given.get("stream")},
                      given.get("name"))
        channel = {"stream_id": ch.stream, "name": ch.name, "epg_channel_id": ch.epg_id,
                   "num": ch.number}
    rule = series_rules.make_rule(text, kind, channel, series_rules.RECORD,
                                  new_only=new_only, try_another=try_another)
    if rule is None:
        raise _api_error(422, "invalid", "the rule does not read", field="text")
    pids = {str(p["id"]) for p in api.home.served()} | {source}

    def keep(ctx: RecCtx) -> dict[str, Any]:
        held = sum(len(ctx.rules(pid).rules()) for pid in pids)
        if held >= RULES_MAX:
            raise _api_error(409, "conflict", f"{RULES_MAX} series rules are kept already")
        kept = ctx.rules(source).add(rule, preserve_try_another="try_another" not in body)
        if kept is None:
            raise _api_error(422, "invalid", "the rule does not read", field="text")
        try:
            ctx.plan_soon()
        except Exception as e:  # noqa: BLE001 - the look comes in twenty minutes anyway
            log.debug("server: the rules not looked through at once: %s", e)
        return rule_view(kept, source)
    kept = call(api, keep)
    log.info("server: a series rule made by %s - %s", dev.name, for_log(text))
    return kept


def remove_rule(api: Any, rid: str, dev: Any) -> None:
    from ..core import series_rules
    pids = [str(p["id"]) for p in api.home.served()]
    seen = Seen(api, dev)

    def remove(ctx: RecCtx) -> bool:
        for pid in pids:
            store = ctx.rules(pid)
            r = store.get(rid)
            if r is not None and series_rules.action(r) == series_rules.RECORD \
                    and seen.rule(r, pid):
                return bool(store.remove(rid))
        return False
    if not call(api, remove):
        raise _api_error(404, "not_found", "no such rule")
    log.info("server: a series rule removed by %s", dev.name)


# -- the routes -------------------------------------------------------------------------------

def _no_kids(dev: Any) -> None:
    if dev.kids:
        raise _api_error(403, "kids", "not for a kids device")


def _still_yours(h: Any, dev: Any, path: str) -> Callable[[], bool]:
    """Whether the device reading the recording at *path* may still read it:
    its token not revoked or replaced, its right not taken away, no kids
    device, the recording not hidden from it since - a recording of hours ends with the pairing, as the library's files do."""
    api = h.api
    token, who = str(getattr(h, "_token_now", "") or ""), str(h.client_address[0])

    def alive() -> bool:
        if not api.holds(dev, token, who):
            return False
        return bool(getattr(dev, "local", False)) or may_read_on(api, dev.id, path)
    return alive


def answer(h: Any, route: str, method: str, dev: Any, q: dict[str, str]) -> bool:
    """The routes of recordings, jobs and rules for handler *h*: whether
    *route* was one of them (answered, or an ApiError raised)."""
    from .server_api import paged
    api = h.api
    first, _, rest = route.partition("/")
    if first == "recordings":
        if not rest:
            h._only(method, "GET")
            _need_right(dev)
            seen = Seen(api, dev)
            items = [r for r in listing(api) if seen.recording(r)]
            folder = q.get("folder")
            if folder is not None:
                items = [r for r in items if r.view()["folder"] == folder]
            page = paged(items, [f"{r.rid}\t{r.size}" + ("\th" if r.hidden else "")
                                 for r in items], q)
            part = page["items"]
            page["items"] = [r.view(s, seen.all) for r, s in zip(part, lengths_of(api).of(part),
                                                           strict=True)]
            h._send(200, page)
            return True
        rid, _, what = rest.partition("/")
        words = what == "subtitles" or what.startswith("subtitles/")
        if not _RID.fullmatch(rid) or not (words or what in ("", "file", "play", "thumbnail")):
            raise _api_error(404, "not_found", "no such thing")
        if what == "file":
            h._only(method, "GET", "HEAD")
            item = seen_recording(api, dev, rid)
            with api.home.media_traffic.reading(h, dev, "recording",
                                                Played(item.path, item.title)):
                serve_file(h, item, head=method == "HEAD",
                           alive=_still_yours(h, dev, item.path),
                           tag=file_tag(api, item.path))
            return True
        if words:
            item = seen_recording(api, dev, rid)
            from . import server_library
            server_library.subtitles(h, method, item.path, os.path.dirname(item.path),
                                     f"/api/v1/recordings/{rid}/subtitles", what[len("subtitles/"):])
            return True
        if what == "thumbnail":
            h._only(method, "GET", "HEAD")
            from . import server_rec_pictures
            server_rec_pictures.serve(h, dev, seen_recording(api, dev, rid), method)
            return True
        if what == "play":
            h._only(method, "POST")
            item = seen_recording(api, dev, rid)
            from . import server_library
            out = server_library.start_play(h, dev, item.rid, item.path)
            length = out["duration"] or lengths_of(api).of([item])[0]
            h._send(201, {**out, "length": None if length is None else round(length),
                          "resume": None})
            return True
        h._only(method, "PATCH", "DELETE")
        h._need(dev, "admin")
        _no_kids(dev)
        if method == "PATCH":
            body = h._read_body() or {}
            if set(body) != {"hidden"} or not isinstance(body["hidden"], bool):
                raise _api_error(422, "invalid", "hidden is true or false", field="hidden")
            kept = hide(api, rid, body["hidden"], dev)
            h._send(200, kept.view(lengths_of(api).of([kept])[0], admin=True))
            return True
        target = next((r for r in listing(api, fresh=True) if r.rid == rid), None)
        if target is None:
            raise gone()

        def delete(ctx: RecCtx) -> None:
            if _same(target.path) in busy_paths(ctx.rec):
                raise _api_error(409, "conflict", "it is being written")
            try:
                ctx.rec.delete_recording(target.path)
            except OSError as e:
                raise _api_error(409, "conflict", "it could not be deleted") from e
        call(api, delete)
        forget_listing(api)
        log.info("server: a recording deleted by %s - %s", dev.name, for_log(target.title))
        h._send(204, None)
        return True
    if first == "jobs":
        if not rest:
            h._only(method, "GET", "POST")
            if method == "GET":
                _need_right(dev)
                h._send(200, {"items": jobs_answer(api, dev)})
                return True
            h._need(dev, "record")
            _no_kids(dev)
            body = h._read_body()
            if body is None:
                raise _api_error(400, "bad_request", "the body is a JSON object")
            h._send(201, add_job(api, dev, body))
            return True
        if not _JID.fullmatch(rest):
            raise _api_error(404, "not_found", "no such job")
        h._only(method, "PATCH", "DELETE")
        h._need(dev, "record")
        _no_kids(dev)
        if method == "DELETE":
            cancel_job(api, rest, dev)
            h._send(204, None)
            return True
        body = h._read_body()
        if body is None:
            raise _api_error(400, "bad_request", "the body is a JSON object")
        h._send(200, change_job(api, rest, body, seen=Seen(api, dev)))
        return True
    if first == "rules":
        if not rest:
            h._only(method, "GET", "POST")
            if method == "GET":
                _need_right(dev)
                h._send(200, {"items": rules(api, q.get("source"), Seen(api, dev))})
                return True
            h._need(dev, "record")
            _no_kids(dev)
            body = h._read_body()
            if body is None:
                raise _api_error(400, "bad_request", "the body is a JSON object")
            h._send(201, add_rule(api, dev, body))
            return True
        if not _JID.fullmatch(rest):
            raise _api_error(404, "not_found", "no such rule")
        h._only(method, "DELETE")
        h._need(dev, "record")
        _no_kids(dev)
        remove_rule(api, rest, dev)
        h._send(204, None)
        return True
    return False
