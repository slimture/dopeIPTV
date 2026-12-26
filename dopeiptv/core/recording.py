"""Recording manager: the app's own player copies streams to files (own_recorder.py)."""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import os
import shutil
import stat
import subprocess
import threading
import time
import uuid
from collections.abc import Set as AbstractSet
from datetime import datetime
from typing import Any, Callable, cast
from urllib.parse import urlsplit

from PyQt6.QtCore import QObject, QSettings, Qt, QTimer, pyqtSignal

from . import agent_fallback, rec_mp4, rec_target
from .connections import StreamReader
from .disk_look import DiskLook
from .log import log
from .num import number
from .player_exec import (FFMPEG_PROTOCOLS, NO_WINDOW, address_scheme, bundled_or_system,
                          carries_login, concat_list, drop_file, fetchable, ffmpeg_protocols,
                          find_player_executable, handed_privately, private_file, without_mpv)
from .privacy import for_log

#: What the player sends, so a panel that plays a channel also records it.
RECORD_UA = "dopeIPTV/1.0"


def is_tuner(url: Any) -> bool:
    """A DVB tuner's channel (core/dvb_tuner.py) - its module loaded the
    first time a recording asks, never at the window's start."""
    from .dvb_tuner import is_tuner as tuner
    return tuner(url)


def piped(url: str) -> bool:
    """Whether a recording of *url* over its own connection is read by the
    app and handed to the recorder on its standard input (``Feed``): an
    http(s) address that names no HLS playlist. Its address - an Xtream
    login in its path, a portal's token in its query - then never stands in
    the recorder's command line, which every account on a Linux computer
    can read (/proc/<pid>/cmdline), and the connection is the app's own,
    under core/dest_guard.py and the source's route like the rewind
    buffer's. An HLS playlist the recorder must fetch itself, segment by
    segment, is read through the app's bridge under an alias that names
    nothing of it (core/net_bridge.py, ``Bridge.alias``)."""
    if is_tuner(url):
        return True     # a DVB tuner's channel: the app reads dvbv5-zap
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return (parts.scheme.lower() in ("http", "https") and bool(parts.hostname)
            and not parts.path.lower().endswith((".m3u8", ".m3u")))


def connections_network(url: str) -> bool:
    """A recording of *url* holds a connection to a provider (core/connections)."""
    from .connections import is_network
    return is_network(url)


def live_address(url: str) -> bool:
    """A live channel's address, which reconnects carry on - never an
    archive's stretch, which a new connection starts again from its top."""
    path = url.split("?", 1)[0].lower()
    return not ("/timeshift/" in path or "timeshift.php" in path)


class _Pipe:
    """A Feed's store (core/dvr_ingest.Ingest writes to one): the
    recorder's standard input."""

    def __init__(self, feed: "Feed") -> None:
        self.feed = feed

    def append(self, data: bytes) -> None:
        self.feed.write(data)

    def new_run(self) -> None:
        """A reconnect that did not carry on where the last one ended: the
        recorder reads on across the seam, as it did across its own."""


class Feed:
    """A recording's own connection made by the app (core/dvr_ingest.Ingest:
    the source's route, user agent and login as the player has them,
    reconnects that carry on where they left off, a page or a message told
    from a stream) and handed to the recorder on its standard input.

    ``classic`` says why the recorder is to be started again reading the
    address itself - through the bridge, under an alias (core/net_bridge.py):
    the address is an HLS playlist after all, or its certificate is one the
    app cannot check while the player would play it unchecked (a server at
    home, or a source the person let play unchecked; the bridge then does
    not check it either) - never for a stream whose certificate the player
    checks (core/nerd.checks_certificate, *strict*)."""

    def __init__(self, proc: subprocess.Popen, url: str, src: dict | None,
                 live: bool = True, opener: Callable[..., Any] | None = None,
                 strict: bool = False) -> None:
        from .dvr_ingest import Ingest, opener_for
        self.proc = proc
        self.written = 0
        self.classic = ""
        self._strict = strict
        self.ingest = Ingest(url, _Pipe(self), opener=opener or opener_for(src),  # type: ignore[arg-type]
                             reconnects=live)
        self._thread = StreamReader(target=self._run, name="rec-feed", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def write(self, data: bytes) -> None:
        stdin = getattr(self.proc, "stdin", None)
        try:
            if stdin is None:
                raise BrokenPipeError
            stdin.write(data)
            self.written += len(data)
        except (OSError, ValueError):
            # The recorder ended (its time was up, it was stopped): so does
            # the connection - never read on into nothing.
            self.ingest.stop()
            raise

    def _tls_refused(self) -> bool:
        # Nothing went wrong yet: nothing to look at. Imported all the same,
        # requests was loaded here and on the connection's own thread at
        # once when a recording was the first to use it, and Python gave the
        # connection's up as a deadlock.
        if self._strict or self.written or self.ingest.last_error is None:
            return False
        try:
            from requests.exceptions import SSLError
        except ImportError:
            return False
        return isinstance(self.ingest.last_error, SSLError)

    def _run(self) -> None:
        self.ingest.start()
        while self.ingest.alive and not self._tls_refused():
            self.ingest.join(0.25)
        if self._tls_refused():
            self.classic = "a certificate the app cannot check"
            self.ingest.stop()
        elif not self.written and self.ingest.refused == "a playlist":
            self.classic = "an HLS playlist"
        stdin = getattr(self.proc, "stdin", None)
        if stdin is not None:
            try:
                stdin.close()           # the recorder ends its file
            except OSError:
                pass

    def stop(self) -> None:
        self.ingest.stop()

    @property
    def alive(self) -> bool:
        return self._thread.is_alive()


#: Why a recording was not started for an address that is no stream's
#: (player_exec.fetchable): the recorder is never handed one.
NOT_A_STREAM = "its address is not a stream's"
#: Why one was not started when the app's bridge, which hands the recorder
#: an alias of its address (core/net_bridge.py), could not start: never the
#: address itself in its command line instead.
NO_BRIDGE = "the app could not hand the recorder its address privately"
#: Why one was not started behind a proxy no stream can go through: never past it instead.
NO_PROXY = "the proxy is not an http one"
#: Why one was not started whose address (not http) holds a login and no
#: private file to hand it over in could be made.
NO_PRIVATE_FILE = "its address may hold a login and no private file for it could be made"
#: Why one stopped while less than DISK_FLOOR was left where it is written:
#: a stream with no end and no size cap never fills the disk.
DISK_FULL = "the disk the recordings are saved on is nearly full"
#: Why one that came due was not started while offline mode is on
#: (core/offline.py): its source is on the internet.
NO_NETWORK = "no network (offline mode)"
#: Why one was not started whose stream only a DRM the app cannot use opens
#: (Widevine, PlayReady...: core/playlist_extras.py).
PROTECTED = "its stream is protected by a DRM no open player can use"
#: Why one was not started whose ClearKey stream's keys are not at hand
#: (a key server the app has not asked since the channel last played).
NO_KEY = "its stream is encrypted and its key is not at hand"
#: Why one was not started whose keys only ffmpeg 5 or later takes - in a
#: private list, never in its command line.
KEYS_NEED_FFMPEG = "its stream's keys need ffmpeg 5 or later"
#: Why none is while the app's own player is not there to record.
NO_RECORDER = "dopeplayer is not there to record it"
#: Before a DOPE_REASON's number: why the app's own player ended one.
PLAYER_SAID = "the player ended it, reason "
DISK_FLOOR = 1024 ** 3
_LIST_PREFIX = "dopeiptv-rec-"
#: The recordings' folder while none is set in the settings - the Docker
#: image names its volume, /recordings (packaging/docker/Dockerfile).
FOLDER_ENV = "DOPEIPTV_RECORDINGS"


def env_folder(environ: Any = None) -> str:
    """FOLDER_ENV's folder: an absolute path as it is written, else ""."""
    d = str((os.environ if environ is None else environ).get(FOLDER_ENV) or "")
    return d if os.path.isabs(d) and "\0" not in d else ""


_ffmpeg_majors: dict[str, int | None] = {}


def ffmpeg_major(exe: str) -> int | None:
    """*exe*'s major version ("ffmpeg version 6.1.1-3ubuntu5": 6), asked
    once; None for a build that does not say (a git build: new)."""
    if exe in _ffmpeg_majors:
        return _ffmpeg_majors[exe]
    major: int | None = None
    try:
        out = subprocess.run([exe, "-hide_banner", "-version"], capture_output=True, text=True,
                             timeout=10, creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
        word = (out.stdout.split() + ["", "", ""])[2].lstrip("nN")
        head = word.split(".", 1)[0]
        major = int(head) if head.isdecimal() else None
    except (OSError, ValueError, subprocess.SubprocessError):
        major = None
    _ffmpeg_majors[exe] = major
    return major


def free_path(path: str, current: str | None = None) -> str:
    """*path*, or "name (2).ext", "name (3).ext"... when a different file is
    already there. A rename or a move onto an existing name replaced that
    recording without a word - os.rename overwrites on Linux and macOS."""
    if current is not None and os.path.abspath(path) == os.path.abspath(
            current):
        return path
    stem, ext = os.path.splitext(path)
    n = 2
    while os.path.exists(path):
        path = f"{stem} ({n}){ext}"
        n += 1
    return path


def safe_filename(name: str | None) -> str:
    """Strip characters that are unsafe in filenames; at most 120
    characters and 200 bytes, so the date, a " (2)" and the extension added
    to it stay under a file system's 255 bytes a name (120 characters of
    Japanese alone were 360)."""
    # Control characters and half a surrogate pair too: a title is a
    # provider's, and a NUL in one raised out of every later look at the
    # path (the recorder's tick, every five seconds).
    cleaned = "".join(c for c in (name or "recording")
                      if c not in '/\\:*?"<>|' and ord(c) >= 32 and ord(c) != 127
                      and not 0xD800 <= ord(c) <= 0xDFFF).strip()[:120]
    cleaned = cleaned.encode("utf-8", "ignore")[:200].decode("utf-8", "ignore").strip()
    from .rec_extras import not_a_device
    return not_a_device(cleaned) if cleaned else "recording"


def format_size(nbytes: float) -> str:
    """Human-readable file size."""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if nbytes < 1024 or unit == "TB":
            return (f"{nbytes:.1f} {unit}" if unit not in ("B", "KB")
                    else f"{int(nbytes)} {unit}")
        nbytes /= 1024
    return f"{nbytes:.1f} TB"


#: A recording's sidecar (``<file>.info.json``) is read no further than
#: this, and what it holds no longer than these: it lies in the recordings
#: folder - a share, a NAS, a copy from another computer - and is read as
#: from outside (rule 5).
INFO_MAX = 64 * 1024
INFO_TITLE_MAX, INFO_DESC_MAX, INFO_CHANNEL_MAX, INFO_ICON_MAX = 500, 8000, 200, 4096
_INFO_START_MAX = 1e11
#: A recording's episode as the guide said it (core/series_rules.episode_key:
#: "2:5", ":12", "2:5:1"), kept with the programme's title in its sidecar -
#: what a series rule's "only new episodes" looks for on the disk.
_EPISODE = re.compile(r"[0-9]{0,4}:[0-9]{1,4}(?::[0-9]{1,4})?")
#: The most recordings ``episodes_on_disk`` reads the sidecars of.
EPISODES_SCAN_MAX = 5000
#: A series rule's id as a recording's sidecar keeps it (the rule that
#: scheduled it: what its retention deletes, core/rec_retention.py).
_RULE_ID = re.compile(r"[0-9A-Za-z_-]{1,64}")
#: A recording written to this lately is left alone by a series rule's
#: retention: someone may be recording it - a recording that began after
#: the look at the jobs, the other recorder's, another computer's.
RETAIN_FRESH_S = 300.0


def kept_icon(icon: object) -> str:
    """*icon* - a channel's logo - as a recording's sidecar keeps it: a
    picture the app draws (``drawn:``), one of this computer's (Nerd's
    picons: the loader reads a file only from the app's own folders,
    core/picture_files), or an http(s) address with no login in it; ""
    for anything else. A media server's picture carries the account's
    token (Plex's X-Plex-Token), an M3U logo may carry user:password@, and
    the sidecar lies beside the recording at the folder's modes, often on
    a share, and travels with it when it is copied."""
    from .drawn_art import is_drawn
    from .site_out import address_holds_login
    from .picture_files import local_path
    text = icon.strip() if isinstance(icon, str) else ""
    if not text or len(text) > INFO_ICON_MAX or any(c < " " or c == "\x7f" for c in text):
        return ""
    if is_drawn(text):
        return text
    if text.lower().startswith(("http://", "https://")):
        try:
            host = urlsplit(text).hostname
        except ValueError:
            return ""
        if not host or carries_login(text) or address_holds_login(text):
            return ""
        return text
    return text if local_path(text) is not None else ""


def _info_text(value: object, most: int, lines: bool = False) -> str:
    """A sidecar's words: text only, at most *most* characters, control
    characters as spaces (a description keeps its line breaks)."""
    if not isinstance(value, str):
        return ""
    keep = "\n\t" if lines else ""
    return "".join(c if (c >= " " and c != "\x7f") or c in keep else " "
                   for c in value[:most]).strip()


def _read_info_file(path: str) -> tuple[dict, bool]:
    """A recording's sidecar at *path* as the app reads it - only title,
    description, channel (bounded text), start (a time, core/num.py) and
    icon (``kept_icon``), each of its type - and whether its icon held what
    ``kept_icon`` leaves out (the file is to be written again without it).
    ``{}`` for a file that is not one: missing, a link, larger than
    INFO_MAX, not UTF-8 JSON, nested past safe_json's depth. Also the
    series rule that scheduled it (``rule``, an id of its form), the
    person's Keep (``keep``: true alone) and the airing it is of or a part
    of (``airing``: its programme's start)."""
    from . import safe_json
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return {}, False
    try:
        with os.fdopen(fd, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                return {}, False
            raw = fh.read(INFO_MAX + 1)
    except OSError:
        return {}, False
    if len(raw) > INFO_MAX:
        return {}, False
    try:
        data = safe_json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return {}, False
    if not isinstance(data, dict):
        return {}, False
    out: dict[str, Any] = {}
    for key, most, lines in (("title", INFO_TITLE_MAX, False),
                             ("description", INFO_DESC_MAX, True),
                             ("channel", INFO_CHANNEL_MAX, False)):
        text = _info_text(data.get(key), most, lines)
        if text:
            out[key] = text
    start = int(number(data.get("start"), 0.0, lo=0, hi=_INFO_START_MAX))
    if start > 0:
        out["start"] = start
    raw_icon = data.get("icon")
    icon = kept_icon(raw_icon)
    if icon:
        out["icon"] = icon
    episode = data.get("episode")
    programme = _info_text(data.get("programme"), INFO_TITLE_MAX)
    if isinstance(episode, str) and _EPISODE.fullmatch(episode) and programme:
        out["episode"], out["programme"] = episode, programme
    rule = data.get("rule")
    if isinstance(rule, str) and _RULE_ID.fullmatch(rule):
        out["rule"] = rule
    if data.get("keep") is True:
        out["keep"] = True
    airing = int(number(data.get("airing"), 0.0, lo=0, hi=_INFO_START_MAX))
    if airing > 0:
        out["airing"] = airing
    return out, bool(isinstance(raw_icon, str) and raw_icon.strip() and not icon)


def episodes_on_disk(root: str, most: int = EPISODES_SCAN_MAX) -> set[tuple[str, str]]:
    """(off the window's thread) The episodes recordings under *root* are
    of, as their sidecars say - (the programme's title as series_rules.norm
    has it, the episode's key) - at most *most* recordings looked at, no
    link followed."""
    from .series_rules import norm
    out: set[tuple[str, str]] = set()
    if not root or not os.path.isdir(root):
        return out
    seen = 0
    for dirpath, _dirs, names in os.walk(root):
        for n in names:
            if not n.endswith(".info.json"):
                continue
            seen += 1
            if seen > most:
                return out
            info = _read_info_file(os.path.join(dirpath, n))[0]
            if not info.get("episode"):
                continue
            # The sidecar is written at start. An empty or removed file
            # must not suppress a later airing of the episode.
            video = os.path.join(dirpath, n.removesuffix(".info.json"))
            try:
                details = os.lstat(video)
            except OSError:
                continue
            if stat.S_ISREG(details.st_mode) and details.st_size > 0:
                out.add((norm(info["programme"]), info["episode"]))
    return out


def _inside(root: str, path: str) -> bool:
    """*path* a file of the recordings folder *root* on disk too: no link
    in its place, and where it resolves to inside *root*."""
    try:
        if os.path.islink(path) or not stat.S_ISREG(os.lstat(path).st_mode):
            return False
        top = os.path.realpath(root)
        return os.path.commonpath([top, os.path.realpath(path)]) == top
    except (OSError, ValueError):
        return False


def _same_file(path: str) -> str:
    """*path* as two spellings of one file compare."""
    return os.path.normcase(os.path.abspath(path))


def rule_recordings(root: str, rule_id: str, watched: AbstractSet[str] = frozenset(),
                    leave: AbstractSet[str] = frozenset(),
                    most: int = EPISODES_SCAN_MAX, newest: str = "",
                    fresh: float = RETAIN_FRESH_S, now: float | None = None) -> list:
    """(off the window's thread) Series rule *rule_id*'s recordings under
    *root*, as its retention sees them (core/rec_retention.Rec): those whose
    sidecar names the rule - no other file -, a recording's own file
    (RecordingManager.VIDEO_EXTS, no download, inside *root*, no link
    followed), when it began (its sidecar's, else the file's time), whether
    it is in *watched*, whether the person marked it Keep; *leave* (being
    recorded, saved as MP4 or playing), however their paths are spelt, and
    every file but *newest* (the one just done) written to in the last
    *fresh* seconds - it may be being recorded by someone *leave* does not
    know of - marked busy (``Rec.busy``): neither counted nor deleted, nor
    the other parts of their airing. At most *most* sidecars read."""
    from .rec_retention import Rec
    out: list = []
    if not rule_id or not root or not os.path.isdir(root):
        return out
    seen = 0
    left = {_same_file(p) for p in leave if p}
    last = _same_file(newest) if newest else ""
    now = time.time() if now is None else now
    for dirpath, _dirs, names in os.walk(root):
        for n in names:
            if not n.endswith(".info.json"):
                continue
            seen += 1
            if seen > most:
                return out
            video = os.path.join(dirpath, n[:-len(".info.json")])
            same = _same_file(video)
            if (os.path.splitext(video)[1].lower()
                    not in RecordingManager.VIDEO_EXTS or os.path.exists(video + ".dl.json")
                    or not _inside(root, video)):
                continue
            info = _read_info_file(os.path.join(dirpath, n))[0]
            if info.get("rule") != rule_id:
                continue
            try:
                written = os.path.getmtime(video)
            except OSError:
                continue
            # Busy: in *leave*, or being written for all this one knows.
            busy = same in left or (same != last and abs(now - written) < fresh)
            start = float(info.get("start") or 0)
            if start <= 0:
                start = written
            out.append(Rec(video, start, video in watched, info.get("keep") is True,
                           float(info.get("airing") or 0), busy))
    return out


def read_info(video_path: str) -> dict:
    """What recording *video_path*'s sidecar says (``_read_info_file``)."""
    return _read_info_file(RecordingManager.info_path(video_path))[0]


#: Why a recording from a box failed when what came is encrypted: the box
#: has no card, CI module or rights for the channel (ui/mw_box.py).
SCRAMBLED = "the box cannot decrypt this channel"


#: What a job keeps only while this process runs - never in the settings.
_TRANSIENT = ("proc", "recorder", "_asking", "_ask_target", "_held", "_go_ahead", "_feed", "_classic", "_other",
              "_alias", "_listed", "_reader", "_elsewhere", "_claim_state", "_claim_info", "_opening",
              "_since", "_own", "_from_claim", "_after_ran", "_was_elsewhere", "_carry_noted",
              "_stopping", "_validating", "_ending",
              "_carrying", "_held_why", "_private", "_yielding", "_giving", "_gave_to",
              "_hsw_wait", "_hsw_idle_since", "_win_shared_at", "_win_unknown",
              "_retry_at", "_retry_why", "_tries", "_began", "_buffer_over")
#: What a later edit of a scheduled job changes (``edited`` says when).
_EDITABLE = ("start", "stop", "title", "folder", "prog_start", "prog_stop", "url",
             "edited", "priority", "sport_original_stop", "stream_key", "url_later",
             "channel", "stream_icon", "source", "source_kind", "auto_target")


#: No job starts or stops past this (the year 5138, as a claim's times).
_TIME_MOST = 1e11


def _a_time(value: object) -> bool:
    """Whether *value* is a time a job may start or stop at: a number a
    clock has (JSON's Infinity, 1e999 or 1e300 - from a backup put back, a
    hand edit - raised in the tick and where the time is shown)."""
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and 0 <= value < _TIME_MOST)


def _stamp_of(j: dict) -> float:
    return number(j.get("edited"), 0.0, lo=0, hi=_TIME_MOST)


def _clock(ts: float) -> str:
    """*ts* as this computer's time of day ("21:13")."""
    try:
        return datetime.fromtimestamp(ts).strftime("%H:%M")
    except (OverflowError, OSError, ValueError):
        return "?"


class RecordingManager(QObject):
    """Records live streams to local files.

    The app's own player records (stream copy, no re-encode); ffmpeg, or
    mpv's --stream-record, only where asked for (player_exec.without_mpv).  Scheduled-but-not-yet-started jobs survive
    an app restart (persisted via QSettings).

    With *claims* (core/rec_claims.py) it shares the scheduled jobs with
    the other recorder of this household - the window and ``dopeiptv
    --server`` (services/server_recorder.py) may both run: the list of jobs
    is read again when the other wrote it and merged as it is written
    (``_merge``), a job is recorded by whoever claims it as it comes due
    (``_claim``), a job the other records shows here as recording - by it
    (``_elsewhere``) - and a stop asked here reaches it (``cancel``).

    A scheduled recording the window records as it closes goes on in a
    `dopeiptv --server` that runs (``shutdown``'s *carry*, chosen by
    core/rec_close.py): its connection here ends, the job goes back on the
    list with what it was (``CARRY``: where it left off, its first part's
    file), and once nothing of the window's reads the stream any more its
    claim is let go (``let_go_carried``) - the server records the rest into
    a recording of its own, both parts saying so in their info.
    """

    jobs_changed = pyqtSignal()
    recording_stopped = pyqtSignal(str, str)
    #: (old path, new path) A recording saved as MP4: what is kept under its
    #: path goes with it.
    file_moved = pyqtSignal(str, str)
    #: Recordings a series rule's retention deleted (their paths).
    files_removed = pyqtSignal(list)
    # (from the retention's thread) the rule, the files it deleted.
    _retained = pyqtSignal(str, list)
    # (from the wake's thread) how it was set, when ("" and 0: taken away),
    # why not ("" once done).
    _woke = pyqtSignal(str, float, str)
    #: The wake moved or failed (the Settings row says it again).
    wake_changed = pyqtSignal()
    # (from the thread that asked) job id, its address ("" for none), why not.
    _address_in = pyqtSignal(str, str, str)
    # (from a remux's thread) the .ts, the file it is now, why not an MP4
    # ("" when it is one).
    _remuxed = pyqtSignal(str, str, str)

    #: How long after the start the remuxes left from the last run begin:
    #: well clear of the start's own work.
    REMUX_RESUME_MS = 20_000

    #: A job that asks for its address when it starts keeps what that takes
    #: here - {"source": playlist id, "stream_id": ...} - and no address: a
    #: portal's link (create_link) lasts seconds, not until the recording.
    LATER = "url_later"
    #: How long asking for that address may take before the recording is
    #: given up.
    ADDRESS_TIMEOUT_S = 30.0
    NO_ADDRESS = "could not get the stream address"

    #: What the window says of a recording due now (may_open): OPEN its
    #: own connection; RIDE - it made it a recording of what the player
    #: plays already (ride_player), no connection of its own; HOLD - one
    #: more connection would go over the account's limit, or one not known
    #: while the app holds one to it: it waits, nothing opened, until there
    #: is room or the person says go ahead.
    OPEN, RIDE, HOLD = "open", "ride", "hold"
    NO_ROOM = "no free connection to the account"
    #: A recording the person let go to keep watching what played (the
    #: window's question as it came due on a full account, skip()).
    SKIPPED = "skipped: kept watching"

    VIDEO_EXTS: set[str] = {".ts", ".mp4", ".mkv", ".avi", ".mov",
                             ".webm", ".m2ts"}

    #: How often the claims' folder is tidied (rec_claims.Claims.sweep).
    SWEEP_S = 3600.0
    #: A recording carried on by the server (shutdown's *carry*) keeps this
    #: on the list: {"at": when the window let go, "part": its first part's
    #: file name} - read as from outside (carried_from).
    CARRY = "carry"
    #: A recording cut off by its recorder's end is gone on with at the next
    #: start only when this much of it is still to come (_take_over_dead).
    TAKE_OVER_LEAST_S = 60.0

    def __init__(self, settings: QSettings, parent: QObject | None = None,
                 claims: Any = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.jobs: list[dict] = []
        #: core/rec_claims.Claims: who records each scheduled job, the window
        #: or the server; None - this recorder alone, as before.
        self.claims = claims
        self.who = str(getattr(claims, "who", "") or "")
        #: (the server) True while a window runs: it takes no new job then.
        self.defer: Callable[[], bool] | None = None
        #: (the server) Whether it takes job *j* at all (one of the
        #: household's sources); None: every one.
        self.takes: Callable[[dict], bool] | None = None
        #: (the server) Given a job due now with its address, a recording of
        #: it read from a rewind buffer session - (its file, its recorder) -
        #: or None for the recorder's own connection as before.
        self.open_shared: Callable[[dict], tuple[str, Any] | None] | None = None
        #: The ids the list of jobs held when it was last read or written.
        self._stored: set[str] = set()
        self._stamp = ""
        self._swept = 0.0
        #: The server records nothing without its claims; the window as before.
        self._no_claims = ""
        #: A save that waited for the other recorder's lock: done at the
        #: next tick (_save).
        self._save_due = False
        self._disk = DiskLook(self._listing, ([], []), "recordings folder")
        self._load()
        self._timer = QTimer(self)
        self._timer.setInterval(5000)
        self._timer.timeout.connect(self.tick)
        self._timer.start()
        self.session_cap: int | None = None
        self.stop_inplayer_cb: Callable | None = None
        self._ended_on_quit: list[dict] = []
        # (window's thread) Given a job that asks for its address at start:
        # a function that gets it, run off the window's thread - or None
        # when there is no way to (its source is gone). Set by the window.
        self.address_for: Callable[[dict], Callable[[], str] | None] | None = None
        # (window's thread) Told just before a recording opens a connection
        # of its own: server mode lets go of a channel it streams to other
        # devices when the account has no room for both. Set by the window
        # while server mode runs.
        self.before_spawn: Callable[[dict], None] | None = None
        # (window's thread) Asked as a recording comes due, before it opens
        # a connection of its own - OPEN, RIDE or HOLD. None: it opens, as
        # before (no window to count the account's connections).
        self.may_open: Callable[[dict], str] | None = None
        #: (the window's) The files of this computer that play now - the
        #: docked player's, a multiview cell's, a cast's: a series rule's
        #: retention leaves them, and their parts, alone. None: no player.
        self.playing: Callable[[], Any] | None = None
        self._address_in.connect(self._address_came,  # type: ignore[call-arg]
                                 Qt.ConnectionType.QueuedConnection)
        # Recordings saved as MP4 (rec_mp4): the .ts files being copied now,
        # and whether the app is closing (a remux due then waits for the
        # next start).
        self._remuxing: set[str] = set()
        self._closing = False
        # The adverts looked for (core/comskip.py): recordings to look
        # through once saved as MP4, and the runner - made at the first.
        self._analyse_later: set[str] = set()
        self._comskip: Any = None
        #: Shut down (shutdown()): nothing starts any more.
        self._shut = False
        #: The carried jobs whose claims wait for let_go_carried().
        self._carried: list[str] = []
        self._remuxed.connect(self._remux_done, Qt.ConnectionType.QueuedConnection)  # type: ignore[call-arg]
        self._retained.connect(self._retained_in, Qt.ConnectionType.QueuedConnection)  # type: ignore[call-arg]
        # The wake before the next recording (core/rec_wake.py), moved a
        # moment after the jobs change - never a timer while nothing does.
        self._wake_timer: QTimer | None = None
        self._wake_busy = False
        self._wake_again = False
        self._wake_last_why = ""
        self._woke.connect(self._wake_done, Qt.ConnectionType.QueuedConnection)  # type: ignore[call-arg]
        self.jobs_changed.connect(self._wake_soon)
        if claims is not None:
            self._share_start()
        if rec_mp4.Journal(settings).items():
            QTimer.singleShot(self.REMUX_RESUME_MS, self._resume_remuxes)
        if str(settings.value("rec_wake", "false")).lower() in ("true", "1"):
            self._wake_soon()           # what the last run set, as the jobs say now

    # -- storage location ---------------------------------------------------

    def directory(self) -> str:
        """Where recordings go: the folder chosen in Settings, else the one
        DOPEIPTV_RECORDINGS names (a container's volume), else ~/Videos/dopeIPTV."""
        d = self.settings.value("recordings_dir", "")
        if not d:
            from .app_folders import recordings
            d = recordings()
        return d

    def set_directory(self, d: str) -> None:
        self.settings.setValue("recordings_dir", d)

    def folders(self, root: str | None = None) -> list[str]:
        """All subfolders (relative paths) below the recordings directory
        (*root*). Reads the disk: the window asks ``listing``."""
        root = root or self.directory()
        found: list[str] = []
        if os.path.isdir(root):
            for base, dirs, _files in os.walk(root):
                dirs.sort()
                for d in dirs:
                    found.append(os.path.relpath(os.path.join(base, d), root))
        return found

    def files(self, folder: str | None = None, root: str | None = None) -> list[dict]:
        """Recording files as list items. Reads the disk: the window asks
        ``listing``."""
        root = root or self.directory()
        base = os.path.join(root, folder) if folder else root
        out: list[dict] = []
        if not os.path.isdir(base):
            return out
        walker = (os.walk(base) if folder is None or folder == ""
                  else [(base, [], os.listdir(base))])
        for dirpath, _dirs, names in walker:
            for n in names:
                p = os.path.join(dirpath, n)
                # A download in a folder under the recordings' is no
                # recording (core/downloads.py's sidecar says it).
                if (os.path.splitext(n)[1].lower() in self.VIDEO_EXTS
                        and not n.startswith(rec_mp4.HIDDEN) and os.path.isfile(p) and not os.path.exists(p + ".dl.json")):
                    try:
                        st = os.stat(p)
                    except OSError:
                        continue
                    info = self._scrubbed_info(p)
                    out.append({
                        "name": info.get("title") or os.path.splitext(n)[0],
                        "_path": p, "_key": p, "_kind": "recording",
                        "_size": st.st_size, "added": str(int(st.st_mtime)),
                        "_desc": info.get("description", ""),
                        "stream_icon": info.get("icon", ""),
                        "_channel": info.get("channel", ""),
                        "_start": info.get("start") or 0,
                        # The person's Keep: a series rule never deletes it.
                        "_keep": info.get("keep") is True,
                        "_filename": os.path.splitext(n)[0]})
        out.sort(key=lambda f: f["added"], reverse=True)
        return out

    def _listing(self, root: str) -> tuple[list[dict], list[str]]:
        return self.files(None, root), self.folders(root)

    def listing_waits(self) -> bool:
        """Whether the disk has yet to answer the last ``listing``."""
        return self._disk.waiting

    def listing(self, folder: str | None = None, late: Callable[[], Any] | None = None,
                known: bool = False) -> tuple[list[dict], list[str]]:
        """(window's thread) ``files(folder)`` and ``folders()`` without
        waiting for a sleeping disk or a share that is gone
        (core/disk_look.py): what was found last then, and *late* called
        once the disk has answered. *known*: what was
        found last, nothing asked."""
        root = self.directory()
        rows, folders = (self._disk.known() if known
                         else self._disk.look(late, key=root))
        if folder:
            base = os.path.normpath(os.path.join(root, folder))
            rows = [r for r in rows if os.path.normpath(os.path.dirname(r["_path"])) == base]
        return [dict(r) for r in rows], list(folders)

    def saving(self) -> int:
        """How many finished recordings are being saved as MP4 now (the
        power off when done waits for them, core/power_off.py)."""
        return len(self._remuxing)

    def after_running(self, most_s: float = 30 * 60.0) -> int:
        """How many commands after a recording (Nerd's) still run, each
        counted for *most_s* at most (the power off when done waits for
        them: one may be moving or converting the file)."""
        now = time.monotonic()
        kept = []
        for started, proc in list(getattr(self, "_post_procs", [])):
            try:
                alive = proc.poll() is None
            except Exception:
                alive = False
            if alive and now - started < most_s:
                kept.append((started, proc))
        self._post_procs = kept
        return len(kept)

    # -- editable info (title / description) sidecar --------------------------

    @staticmethod
    def info_path(video_path: str) -> str:
        return video_path + ".info.json"

    def read_info(self, video_path: str) -> dict:
        """What the sidecar says, as read from outside (``read_info``)."""
        return read_info(video_path)

    def _scrubbed_info(self, video_path: str) -> dict:
        """The sidecar as ``read_info``, written again first when its icon
        held what ``kept_icon`` leaves out - a token, a login (a sidecar an
        older release wrote): gone from the file, not only from the list."""
        info, scrub = _read_info_file(self.info_path(video_path))
        if scrub:
            self.write_info(video_path, info.get("title", ""), info.get("description", ""),
                            icon="", channel=info.get("channel", ""),
                            start=float(info.get("start") or 0))
            log.info("record: a recording's sidecar held a logo address with a login: "
                     "written again without it")
        return info

    def write_info(self, video_path: str, title: str, description: str,
                   icon: str | None = None, channel: str | None = None,
                   start: float | None = None,
                   episode: tuple[str, str] | None = None,
                   rule: str | None = None, keep: bool | None = None,
                   airing: float | None = None) -> None:
        """Save a title/description/icon sidecar next to the recording.

        *icon* is the channel logo URL, kept so the Recordings list can show
        the same badge as live TV even after a restart (the running job's
        in-memory icon is gone by then). Passing ``icon=None`` leaves any
        existing icon untouched (so editing the title doesn't wipe the logo);
        pass ``icon=""`` to clear it. *channel* (its name) and *start* (when
        it began) likewise: None keeps what is there - the Recordings place
        says them. *episode*: (the programme's title, its episode's key) as
        the guide said them, for a series rule's "only new episodes"; None
        keeps what is there too. *rule*: the series rule that scheduled it,
        *keep*: the person's Keep, and *airing*: the start of the programme
        it is of - the same for every part of a recording that was carried
        on or gave way, which a rule's retention counts as one
        (core/rec_retention.py) - None keeps what is there. When title, description, icon, channel, rule and Keep
        are all empty the sidecar is removed so the filename is used again."""
        sidecar = self.info_path(video_path)
        old = (self.read_info(video_path)
               if None in (icon, channel, start, episode, rule, keep, airing) else {})
        if airing is None:
            airing = float(old.get("airing") or 0)
        if rule is None:
            rule = str(old.get("rule") or "")
        if keep is None:
            keep = old.get("keep") is True
        if icon is None:
            icon = old.get("icon", "")
        if channel is None:
            channel = old.get("channel", "")
        if start is None:
            start = float(old.get("start") or 0)
        if episode is None:
            episode = (old.get("programme", ""), old.get("episode", ""))
        programme = _info_text(episode[0], INFO_TITLE_MAX)
        code = episode[1] if isinstance(episode[1], str) and _EPISODE.fullmatch(episode[1]) else ""
        title = _info_text(title, INFO_TITLE_MAX)
        description = _info_text(description, INFO_DESC_MAX, lines=True)
        channel = _info_text(channel, INFO_CHANNEL_MAX)
        # Never an address with a login or a token in it (kept_icon).
        icon = kept_icon(icon)
        rule = rule if isinstance(rule, str) and _RULE_ID.fullmatch(rule) else ""
        if not (title or description or icon or channel or code or rule or keep):
            try:
                os.remove(sidecar)
            except OSError:
                pass
            return
        data: dict[str, Any] = {"title": title, "description": description, "icon": icon}
        if channel:
            data["channel"] = channel
        if rule:
            data["rule"] = rule
        if keep:
            data["keep"] = True
        if rule and isinstance(airing, (int, float)) and 1 <= airing <= _INFO_START_MAX:
            data["airing"] = int(airing)
        if programme and code:
            data["programme"], data["episode"] = programme, code
        if 1 <= start <= _INFO_START_MAX:
            data["start"] = int(start)
        try:
            # A link planted in its place is not written through.
            fd = os.open(sidecar, os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                         | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o666)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
        except (OSError, ValueError):
            pass

    def _info_at_start(self, path: str, j: dict, start: float) -> None:
        """A job's sidecar as its recording starts: its channel's logo and
        name, when it began, the episode a series rule found it as and the
        rule (its retention, core/rec_retention.py)."""
        episode = (str(j.get("title") or ""), str(j.get("episode") or ""))
        rule = str(j.get("rule") or "")
        if j.get("stream_icon") or j.get("channel") or episode[1] or rule:
            self.write_info(path, "", "", icon=j.get("stream_icon") or "",
                            channel=j.get("channel") or "", start=start,
                            episode=episode if episode[1] else None, rule=rule,
                            airing=self._airing_of(j) if rule else 0.0)

    @staticmethod
    def _airing_of(j: dict) -> float:
        """The airing job *j* records: its programme's start, else its own -
        the same in every part of it."""
        for key in ("prog_start", "start"):
            at = number(j.get(key), None, lo=1, hi=_INFO_START_MAX)
            if at is not None:
                return float(at)
        return 0.0

    def drop_info(self, video_path: str) -> None:
        """The sidecar of a recording that was deleted, gone with it - and
        the adverts found in it."""
        try:
            os.remove(self.info_path(video_path))
        except OSError:
            pass
        from . import comskip
        comskip.drop(self.comskip_folder(), video_path)

    def move_info(self, old_video: str, new_video: str) -> None:
        """Keep the sidecar attached when a recording is renamed or moved -
        and the adverts found in it."""
        src = self.info_path(old_video)
        if os.path.exists(src):
            try:
                shutil.move(src, self.info_path(new_video))
            except OSError:
                pass
        from . import comskip
        comskip.move(self.comskip_folder(), old_video, new_video)

    # -- recorder backend ---------------------------------------------------

    @staticmethod
    def ffmpeg() -> str | None:
        """The app's ffmpeg: the one a packaged build bundles (the Mac app's
        in Contents/Frameworks), else the system's on the PATH - and on a
        Mac Homebrew's or MacPorts' where the PATH has none, only one no
        account but this user, root or the admin group may have put there
        (player_exec.bundled_or_system: the same for whatever converts).
        None in a copy that does without it (player_exec.without_mpv)."""
        return None if without_mpv() else bundled_or_system("ffmpeg")

    @staticmethod
    def recorder() -> tuple[str | None, str | None]:
        """(kind, executable) of the available recorder, or (None, None):
        the app's own player first, and what records where it does not."""
        from .player_exec import own_records
        if own_records():
            return "dopeplayer", "dopeplayer"
        return RecordingManager.other_recorder()

    @staticmethod
    def other_recorder() -> tuple[str | None, str | None]:
        ff = RecordingManager.ffmpeg()
        if ff:
            return "ffmpeg", ff
        mpv = find_player_executable("mpv")
        if mpv:
            return "mpv", mpv
        return None, None

    # -- jobs ---------------------------------------------------------------

    def _stored_jobs(self) -> list[dict]:
        """The scheduled jobs the settings hold, each with what the
        scheduler reads - a hand-edited or damaged entry would raise in
        tick() every five seconds for the rest of the session. None without
        a stop: _to_list."""
        try:
            data = json.loads(
                self.settings.value("recording_jobs", "") or "[]")
        except Exception:
            data = []
        now = time.time()
        out = []
        for j in data if isinstance(data, list) else []:
            if (not isinstance(j, dict)
                    or not (j.get("url") or self.address_later(j))
                    or not _a_time(j.get("start"))
                    or not _a_time(j.get("stop"))):
                continue
            if j.get("status") == "scheduled" and j["stop"] > now:
                if not j.get("id"):
                    # The same every time it is read: the other recorder's
                    # merge must know it again.
                    j["id"] = hashlib.sha256(json.dumps(
                        j, sort_keys=True, default=str).encode()).hexdigest()[:10]
                for key, default in (("title", ""), ("folder", ""),
                                     ("path", ""), ("error", ""),
                                     ("stream_icon", "")):
                    j.setdefault(key, default)
                j["id"] = str(j["id"])
                for key in _TRANSIENT:
                    j.pop(key, None)
                if rec_target.guarded(j):
                    j["url"] = ""   # rebuild only with this source's current login
                j["proc"] = None
                out.append(j)
        return out

    def _load(self) -> None:
        self.jobs.extend(self._stored_jobs())
        self._stored = {j["id"] for j in self.jobs}

    @staticmethod
    def _to_list(j: dict) -> bool:
        """Whether job *j*, waiting, belongs on the list the next start and
        the other recorder read. One recorded until stopped does not: it was
        asked for now, by hand, and waits for room or its stream only while
        this recorder runs. Later - at the next start, days on, or in a
        `dopeiptv --server` - it would begin unasked, and nothing end it."""
        return j.get("status") == "scheduled" and j.get("stop") is not None

    @staticmethod
    def _saved(j: dict) -> dict:
        out = {k: v for k, v in j.items() if k not in _TRANSIENT}
        if rec_target.guarded(j):
            out["url"] = ""   # also after yielding or handing over to another recorder
        return out

    def _save(self, final: bool = False) -> None:
        """The jobs into the settings - with the claims, merged with the
        other recorder's list under its lock. While the other keeps that
        lock (core/rec_claims.jobs_lock: a moment at most on the window's
        thread), the write waits for the next tick (_save_due): the jobs
        here are ahead of the list meanwhile, and the merge then takes both
        in - nothing lost, nothing written twice. *final*: the app closes,
        no tick comes - waited for as long as the other may keep it."""
        if self.claims is not None and not self._no_claims:
            try:
                from . import rec_claims
                closed = final or getattr(self, "_shut", False)
                wait = rec_claims.JOBS_PATIENCE_S if closed else None
                with self.claims.jobs_lock(wait) as go:
                    if go:
                        self._merge(write=True)
                    self._save_due = not go
                return
            except Exception as e:      # never in a recording's way: written as before
                log.warning("record: the jobs not merged with the other recorder's: %s", e)
        self._save_due = False
        keep = [self._saved(j) for j in self.jobs
                if self._to_list(j) and not j.get("_elsewhere")]
        self.settings.setValue("recording_jobs", json.dumps(keep))

    # -- the jobs shared with the other recorder (core/rec_claims.py) --------------------------

    def _merge(self, write: bool) -> bool:
        """This recorder's jobs and the list the other wrote, as one: a job
        new there taken in here; a later edit of one taken in; one taken out
        of the list there - cancelled, or started by the other - known as
        that here (_gone_elsewhere). With *write*, the list as it is now
        stored, and the other told (the stamp). Whether the jobs here
        changed."""
        try:
            self.settings.sync()
        except Exception as e:
            log.debug("record: the settings not read again: %s", e)
        theirs = self._stored_jobs()
        t_ids = {s["id"] for s in theirs}
        ours = {str(j["id"]): j for j in self.jobs}
        out: list[dict] = []
        changed = False
        for s in theirs:
            j = ours.get(s["id"])
            if j is None:
                if s["id"] in self._stored:
                    continue                # taken out of the list here
                self.jobs.append(s)
                ours[s["id"]] = s
                out.append(self._saved(s))
                changed = True
            elif j.get("_elsewhere"):
                # The other's to say - but a later edit here of one it holds.
                newer = j.get("status") == "scheduled" and _stamp_of(j) > _stamp_of(s)
                self._carried_in(j, s)
                out.append(self._saved(j if newer else s))
            elif j.get("status") == "scheduled":
                if _stamp_of(s) > _stamp_of(j):
                    for k in _EDITABLE:
                        if k in s:
                            j[k] = s[k]
                    j.pop("_held", None)
                    changed = True
                changed = self._carried_in(j, s) or changed
                out.append(self._saved(j))
            # Started, finished or cancelled here: out of the list.
        for j in list(self.jobs):
            if (not self._to_list(j) or j.get("_elsewhere")
                    or str(j["id"]) in t_ids):
                continue
            if str(j["id"]) in self._stored:
                self._gone_elsewhere(j)
                changed = True
            else:
                out.append(self._saved(j))  # new here
        if write:
            self.settings.setValue("recording_jobs", json.dumps(out))
            try:
                self.settings.sync()
                self._stamp = self.claims.touch_jobs()
            except Exception as e:
                log.debug("record: the other recorder not told of the jobs: %s", e)
            self._stored = {str(s["id"]) for s in out}
        else:
            self._stored = t_ids
        return changed

    def _carried_in(self, j: dict, s: dict) -> bool:
        """A recording the other recorder carries on to this one (its window
        closed while it recorded it): what it was, from the list - where it
        left off, its first part, and the address a job known only from its
        claim lacks. Whether *j* changed."""
        carry = s.get(self.CARRY)
        if not isinstance(carry, dict) or j.get(self.CARRY) == carry:
            return False
        j[self.CARRY] = carry
        if rec_target.guarded(s):
            # A job known only from a claim has neither the channel nor
            # its login binding. Take both from the same saved booking.
            for key in ("source", "source_kind", "stream_key", self.LATER, "auto_target",
                        "prog_start", "prog_stop"):
                j[key] = s.get(key)
            j["url"] = ""
            return True
        if not j.get("url") and s.get("url"):
            j["url"] = s["url"]
        if self.LATER not in j and isinstance(s.get(self.LATER), dict):
            j[self.LATER] = s[self.LATER]
        return True

    def _gone_elsewhere(self, j: dict) -> None:
        """Scheduled job *j* left the list the other wrote: it started
        there (its claim held), it ended there, or it was cancelled there."""
        from . import rec_claims
        try:
            mine = self.claims.mine(j["id"])
            c = None if mine else self.claims.read(j["id"])
        except Exception as e:
            log.debug("record: a claim not read: %s", e)
            return                      # not known: never taken for a cancel
        if c is not None and c.live:
            self._mark_elsewhere(j, c)
            return
        if c is not None and c.final:
            self._ended_elsewhere(j, c)
            return
        stop = j.get("stop")
        if isinstance(stop, (int, float)) and stop <= time.time():
            return                      # over: its tick says so
        j["status"] = "cancelled"
        if mine:
            try:
                self.claims.finish(j["id"], rec_claims.CANCELLED, self._claim_info(j))
            except Exception as e:
                log.debug("record: a claim not finished: %s", e)
        log.info("record: %s cancelled by the other recorder", for_log(j.get("title")))

    def _mark_elsewhere(self, j: dict, c: Any) -> None:
        """*j* is the other recorder's now: recording, or waiting there."""
        from . import rec_claims
        was = j.get("_elsewhere")
        # A recorder waking after an edit and the start can miss the new
        # booking entirely. Count the claimed account and discard any old
        # live address, including a move to this same channel's archive.
        source = c.info.get("source")
        if ((source and source != j.get("source"))
                or (c.info.get("stream_key") == "" and j.get("stream_key")
                    and (not rec_target.guarded(j) or j.get("start") != c.info.get("start")
                         or j.get("stop") != c.info.get("stop")))):
            for key in ("source_kind", "stream_key", self.LATER, "auto_target",
                        "prog_start", "prog_stop"):
                j.pop(key, None)
            j.update(self._from_claim(c))
        j["_was_elsewhere"] = True          # its ending is the other's to tell
        j["_elsewhere"] = {"who": c.who, "state": c.state,
                           "own": bool(c.info.get("own", True)),
                           "private": bool(c.info.get("private", False))}
        if c.state == rec_claims.RECORDING:
            j["status"] = "recording"
            j.pop("_held", None)
            if c.info.get("path"):
                j["path"] = c.info["path"]
            if c.info.get("since"):
                j["_since"] = c.info["since"]
        else:
            j["status"] = "scheduled"
            j["_held"] = True
        if was is None:
            log.info("record: %s - %s by the %s", for_log(j.get("title")),
                     "recorded" if c.state == rec_claims.RECORDING else "held",
                     c.who or "other recorder")

    def _ended_elsewhere(self, j: dict, c: Any) -> None:
        j.pop("_elsewhere", None)
        j.pop("_held", None)
        j["status"] = c.state
        j["error"] = str(c.info.get("error") or "")
        if c.info.get("path"):
            j["path"] = c.info["path"]

    def _from_claim(self, c: Any) -> dict:
        """A job known only from the other recorder's claim (it started
        before this one ran): shown, and - should its recorder stop
        running - taken over by its channel."""
        info = c.info
        j: dict[str, Any] = {
            "id": c.job, "url": "", "title": str(info.get("title") or ""),
            "start": float(info.get("start") or time.time()), "stop": info.get("stop"),
            "folder": str(info.get("folder") or ""), "status": "scheduled", "path": str(info.get("path") or ""),
            "error": "", "proc": None, "stream_icon": str(info.get("stream_icon") or ""),
            "channel": str(info.get("channel") or ""), "_from_claim": True}
        source, sid = str(info.get("source") or ""), str(info.get("stream_key") or "")
        if info.get("rule"):
            j["rule"] = str(info["rule"])
        if source:
            j["source"] = source
        if sid:
            j["stream_key"] = sid
            if source:
                j[self.LATER] = {"source": source, "stream_id": sid}
        return j

    def _claim_info(self, j: dict) -> dict:
        """What a claim says of *j* for the other recorder (no address)."""
        from . import privacy
        from .log import for_people
        info: dict[str, Any] = {k: j.get(k) for k in ("title", "channel", "source", "path")}
        # A logo with a login in it stays in the settings; an error says no
        # address but its server's name (core/log.for_people).
        icon = str(j.get("stream_icon") or "")
        info["stream_icon"] = "" if carries_login(icon) or "@" in icon.split("?")[0] else icon
        info["error"] = for_people(str(j.get("error") or ""))
        info["start"], info["stop"] = j.get("start"), j.get("stop")
        info["stream_key"] = str(j.get("stream_key")
                                 or (j.get(self.LATER) or {}).get("stream_id") or "")
        if rec_target.guarded(j):
            # A claim alone cannot restore an archive window or verify
            # the target login. Never turn it back into a live recording.
            info["stream_key"] = ""
        info["own"] = bool(j.get("_own"))
        info["since"] = j.get("_since")
        # Where the rest goes should another recorder take it over, and the
        # series rule it is of - a folder's name inside the recordings
        # folder, never a path.
        info["folder"] = self._folder_name(j.get("folder"))
        info["rule"] = str(j.get("rule") or "")[:64]
        # What the player plays privately is no other's to name.
        info["private"] = bool(j.get("inplayer")) and privacy.playing_private()
        return info

    def _folder_name(self, folder: Any) -> str:
        """Job folder *folder* as its name inside the recordings folder -
        "" for the recordings folder itself or one that leads out of it
        (subfolder's rule, without its warning: asked every tick)."""
        if not folder or not isinstance(folder, str):
            return ""
        try:
            root = os.path.abspath(self.directory())
            target = os.path.abspath(os.path.normpath(os.path.join(root, folder)))
            if os.path.commonpath([root, target]) != root:
                return ""
            rel = os.path.relpath(target, root)
        except ValueError:                  # another drive, a NUL
            return ""
        return "" if rel == os.curdir else rel[:255]

    def _claims_off(self, e: BaseException) -> None:
        """The claims cannot be had: said once. The window records as it
        always did; the server records nothing (it cannot know what the
        window records)."""
        if self._no_claims:
            return
        self._no_claims = str(e) or type(e).__name__
        if self.who == "server":
            log.warning("record: the recordings' claims cannot be kept (%s) - the server "
                        "records nothing", self._no_claims)
        else:
            log.warning("record: the recordings' claims cannot be kept (%s) - recording as "
                        "before; a `dopeiptv --server` records nothing meanwhile",
                        self._no_claims)

    def _share_start(self) -> None:
        try:
            self.claims.ensure()
            # Each says it runs: the server leaves what comes due to a window
            # that does, and a window closing carries its recordings on to a
            # server that does (core/rec_close.py).
            self.claims.hold_presence()
            self.claims.sweep()
            self._swept = time.monotonic()
            self._stamp = self.claims.jobs_stamp()
            self._share_look()
        except Exception as e:
            self._claims_off(e)
            return
        try:
            self._take_over_dead()
        except Exception:               # never in the start's way
            log.warning("record: what a recorder that ended left not looked at", exc_info=True)

    def _take_over_dead(self) -> int:
        """(the start) Recordings a recorder of this computer was making
        when it ended without finishing them - a crash, a power cut: each
        whose stop is still ahead goes back on the list, due now, with where
        it left off (CARRY: its claim's last beat, its part's file) - so
        whoever claims it first as it comes due records the rest into a
        recording of its own, said in its info as a carried one's is. Its
        address is asked as it starts (its claim holds none). Never one a
        live recorder holds (rec_claims.dead_recordings), none already known
        here, none that ended, none of what played privately (its claim's
        ``private``: it stays unnamed). How many."""
        now = time.time()
        known = {str(j["id"]) for j in self.jobs}
        taken = 0
        for c in self.claims.dead_recordings():
            if c.job.startswith("mp4:") or c.job in known:
                continue
            if c.info.get("private"):
                # It rode what played privately: named to nobody then, and
                # not now - on the list it would be, by its title (as a
                # closing window never carries one on: rec_close.carriable).
                continue
            stop, start = c.info.get("stop"), c.info.get("start")
            if not (_a_time(stop) and _a_time(start)) or stop - now < self.TAKE_OVER_LEAST_S:
                continue                # over, nearly over, or until stopped by hand
            j = self._from_claim(c)
            j.pop("_from_claim", None)
            if not self.address_later(j):
                log.info("record: %s was cut off as its recorder ended - not gone on with: "
                         "its claim names no channel to ask its address of",
                         for_log(j.get("title")))
                continue
            at = min(max(float(c.beat), float(start)), float(stop))
            # "cut": not handed over by a window that closed - its recorder
            # ended unexpectedly (the part's description says which).
            j[self.CARRY] = {"at": at, "cut": True,
                             "part": os.path.basename(str(c.info.get("path") or ""))[:255]}
            j["path"], j["edited"] = "", now
            self.jobs.append(j)
            known.add(c.job)
            taken += 1
            log.info("record: %s was cut off as its recorder (the %s, process %d) ended - "
                     "the rest is recorded from now, into a recording of its own",
                     for_log(j.get("title")), c.who or "other recorder", c.pid)
        return taken

    def _share_tick(self) -> bool:
        """(each tick) The claims held touched, the list read again when
        the other wrote it, a stop the other asked of a recording here, and
        what the other records. Whether the jobs changed."""
        if self.claims is None or self._no_claims:
            if self._save_due:
                self._save()            # the claims went off meanwhile: as before
            return False
        changed = False
        try:
            self.claims.beat()
            if self._save_due:
                self._save()            # it waited for the other's lock
            stamp = self.claims.jobs_stamp()
            if stamp != self._stamp:
                with self.claims.jobs_lock() as go:
                    if go:
                        changed = self._merge(write=False)
                        self._stamp = stamp
                    # else read at the next tick: the stamp still differs
            changed = self.check_stops() or changed
            changed = self._share_look() or changed
            if time.monotonic() - self._swept > self.SWEEP_S:
                self._swept = time.monotonic()
                self.claims.sweep()
        except OSError as e:
            log.debug("record: the claims not looked at: %s", e)
        except Exception:               # never out of the tick
            log.warning("record: the claims not looked at", exc_info=True)
        return changed

    def check_stops(self) -> bool:
        """A stop the other recorder asked of a recording here (its Stop
        recording): stopped. Whether one was."""
        if self.claims is None or self._no_claims:
            return False
        stopped = False
        for j in list(self.jobs):
            try:
                pending = "_claim_state" in j and j.get("status") == "scheduled"
                asked = ((pending or j.get("status") == "recording") and not j.get("_elsewhere")
                         and self.claims.mine(j["id"]) and self.claims.stop_asked(j["id"]))
            except OSError:
                asked = False
            if asked:
                log.info("record: %s - the other recorder asked to stop it",
                         for_log(j.get("title")))
                self.cancel(j["id"])
                stopped = True
        return stopped

    def _share_look(self) -> bool:
        """What the other recorder records or holds, as its claims say:
        each job of it marked so (or ended, or free again - its recorder
        gone: then this one takes it), one known only from its claim added.
        Whether the jobs changed."""
        from . import rec_claims
        # A recording's, not an MP4 being saved (_remux_ours).
        others = {c.job: c for c in self.claims.others() if not c.job.startswith("mp4:")}
        changed = False
        for j in list(self.jobs):
            el = j.get("_elsewhere")
            if el is None:
                continue
            c = others.get(str(j["id"]))
            if c is None:
                c = self.claims.read(j["id"])
            if c is not None and c.live and not self.claims.mine(j["id"]):
                if c.state != el.get("state") or (c.info.get("path") and
                                                  c.info["path"] != j.get("path")):
                    self._mark_elsewhere(j, c)
                    changed = True
            elif c is not None and c.final:
                self._ended_elsewhere(j, c)
                changed = True
            else:
                # Let go there, or its recorder is gone: this one's to take
                # as it comes due (the rest of it, from its channel).
                j.pop("_elsewhere", None)
                j.pop("_was_elsewhere", None)
                j.pop("_held", None)
                j["status"] = "scheduled"
                if j.get("stop") is None or not (j.get("url") or self.address_later(j)):
                    # Until stopped, it ends with its recorder (_to_list).
                    j["status"], j["error"] = "failed", "recorder stopped unexpectedly"
                log.info("record: %s - %s", for_log(j.get("title")),
                         f"the {el.get('who') or 'other recorder'} let it go" if c is None
                         else f"the {el.get('who') or 'other recorder'} that recorded it no "
                              "longer runs")
                changed = True
        known = {str(j["id"]) for j in self.jobs}
        for job, c in others.items():
            if job not in known and c.state in rec_claims.LIVE:
                j = self._from_claim(c)
                self.jobs.append(j)
                self._mark_elsewhere(j, c)
                changed = True
        return changed

    def _claim(self, j: dict) -> bool:
        """Due job *j* claimed for this recorder: True when it may go on -
        False when the other records it, holds it, or it ended."""
        if self.claims is None:
            return True
        from . import rec_claims
        if self._no_claims:
            return self.who != "server"
        try:
            if self.claims.mine(j["id"]):
                return True
            got, c = self.claims.take(j["id"], self._claim_info(j), rec_claims.HELD)
        except Exception as e:          # the window records as before; the server not
            self._claims_off(e)
            return self.who != "server"
        if got == rec_claims.TAKEN:
            j["_claim_state"] = rec_claims.HELD
            return True
        if got == rec_claims.OTHER and c is not None:
            self._mark_elsewhere(j, c)
        elif c is not None:
            self._ended_elsewhere(j, c)
            self._save()
        return False

    def _claims_settle(self) -> None:
        """Each claim of this recorder's says what its job does now: held,
        recording, or - ended - finished (and let go). A job the server
        holds for a free connection is let go meanwhile: the window, when it
        runs, may record it from its player."""
        if self.claims is None or self._no_claims:
            return
        from . import rec_claims
        for j in self.jobs:
            if j.get("_elsewhere") or "_claim_state" not in j:
                continue
            status = str(j.get("status") or "")
            if status == "recording" or (j.get("_validating") and not self._shut):
                j.setdefault("_since", time.time())
                want = rec_claims.RECORDING
            elif status == "scheduled":
                want = rec_claims.HELD
            elif status in rec_claims.FINAL:
                want = status
            else:
                continue
            info = self._claim_info(j)
            if want == j["_claim_state"] and info == j.get("_claim_info"):
                continue
            try:
                if want == rec_claims.HELD and self.who == "server" and j.get("_held"):
                    self.claims.free(j["id"])
                    j.pop("_claim_state", None)
                    j.pop("_claim_info", None)
                    continue
                if want in rec_claims.FINAL:
                    self.claims.finish(j["id"], want, info)
                else:
                    self.claims.write(j["id"], want, info)
                j["_claim_state"], j["_claim_info"] = want, info
            except Exception as e:      # never out of the tick
                log.debug("record: a claim not written: %s", e)

    def refresh_shared(self) -> bool:
        """The list of jobs read again now, the other recorder's changes
        taken in (before a look through the guide schedules more)."""
        if self.claims is None or self._no_claims:
            return False
        try:
            changed = False
            with self.claims.jobs_lock() as go:
                if go:
                    changed = self._merge(write=False)
            if go:
                self._stamp = self.claims.jobs_stamp()
            changed = self._share_look() or changed
        except Exception as e:
            log.debug("record: the jobs not read again: %s", e)
            return False
        if changed:
            self.jobs_changed.emit()
        return changed

    def add_job(self, url: str, title: str, start_ts: float,
                stop_ts: float | None, folder: str = "",
                icon: str | None = None, channel: str = "",
                extra: dict | None = None) -> dict:
        """A recording from *start_ts* to *stop_ts*. *extra*: what else
        the job keeps (a programme's own times, the series rule that made
        it), saved with it; never one of the keys above."""
        job: dict[str, Any] = {
            "id": uuid.uuid4().hex[:10], "url": url, "title": title,
            "start": start_ts, "stop": stop_ts, "folder": folder or "",
            "status": "scheduled", "path": "", "error": "", "proc": None,
            "stream_icon": icon or "", "channel": channel or "", "edited": time.time()}
        for k, v in (extra or {}).items():
            job.setdefault(k, v)
        self.jobs.append(job)
        self._save()
        self.tick()
        self.jobs_changed.emit()
        return job

    def update_job_times(self, job_id: str, start_ts: float,
                         stop_ts: float | None,
                         extra: dict | None = None) -> None:
        """Adjust a not-yet-started scheduled job's start/stop time (and
        what add_job's *extra* gave it)."""
        for j in self.jobs:
            if j["id"] == job_id and j["status"] == "scheduled":
                j["start"] = start_ts
                j["stop"] = stop_ts
                j["edited"] = time.time()   # the newer edit wins (_merge)
                j.pop("_held", None)        # looked at again when it is due
                j.pop("_held_why", None)
                for k, v in (extra or {}).items():
                    if k not in ("id", "url", "start", "stop", "status",
                                 "path", "proc", "recorder"):
                        j[k] = v
                self._save()
                self.jobs_changed.emit()
                return

    def extend_sport(self, job: dict, new_prog_stop: float) -> bool:
        """Extend an opted-in booking before it starts, retaining all padding.

        The planner checks identity and available capacity first. Cap the total
        change across guide revisions and never reopen a running recorder.
        """
        if (job.get("status") != "scheduled" or not job.get("sport_id")
                or job.get("sport_extend") is not True
                or not any(item is job for item in self.jobs)):
            return False
        start, stop = cast(float, job.get("start")), cast(float, job.get("stop"))
        old = cast(float, job.get("prog_stop"))
        original = cast(float, job.get("sport_original_stop", old))
        if not all(_a_time(t) for t in (start, stop, old, original, new_prog_stop)):
            return False
        if not (time.time() < start < original <= old < new_prog_stop <= original + 7200
                and old <= stop):
            return False
        end = stop + (new_prog_stop - old)
        if not _a_time(end):
            return False
        self.update_job_times(job["id"], start, end,
                              {"prog_stop": new_prog_stop, "sport_original_stop": original})
        return True

    def move_showing(self, job: dict, *, source: str, stream_id: int | str,
                     start: float, stop: float, prog_start: float, prog_stop: float,
                     channel: str, icon: str = "", target: str = "",
                     auto_target: str = "") -> bool:
        """Move one future booking in place, keeping its priority, rule and folder.

        Resolve a different channel's link only at start, like a portal's
        link. Previewing a move never needs a login or a connection.
        """
        if (job.get("status") != "scheduled" or job.get("_elsewhere")
                or job.get("_asking") is not None or job.get("sport_id")
                or not source or job.get("source") != source
                or job.get("_claim_state") or job.get("_carrying") or job.get(self.CARRY)
                or job.get("_opening") or job.get("_held") or job.get("_go_ahead")
                or (target or auto_target) and (not auto_target or job.get("source_kind") != "xtream")
                or type(stream_id) not in (str, int) or not str(stream_id).strip()
                or not job.get("id") or not any(item is job for item in self.jobs)
                or any(item is not job and item.get("id") == job["id"] for item in self.jobs)
                or not all(_a_time(t) for t in (start, stop, prog_start, prog_stop, job.get("start")))
                or not time.time() < min(start, job["start"])
                or not start <= prog_start < prog_stop <= stop):
            return False
        # Identical stream numbers identify unrelated channels across sources.
        # Keep the new owner, link and start together in the shared jobs list.
        if auto_target or str(stream_id) != job.get("stream_key"):
            job["url"] = ""
            job[self.LATER] = {"source": target or source, "stream_id": stream_id}
        if auto_target:
            job.update(source=target or source, source_kind="xtream", auto_target=auto_target)
        self.update_job_times(job["id"], start, stop, {
            "prog_start": prog_start, "prog_stop": prog_stop, "channel": channel,
            "stream_icon": icon, "stream_key": str(stream_id)})
        return True

    def set_priority(self, job_id: str, level: int) -> bool:
        """A scheduled job's priority (core/rec_priority.py: which records
        when the account holds one of two). Whether it changed."""
        from . import rec_priority
        j = next((k for k in self.jobs if k["id"] == job_id), None)
        if j is None or j["status"] != "scheduled" or j.get("_elsewhere"):
            return False
        level = rec_priority.of({rec_priority.KEY: level})
        if rec_priority.of(j) == level:
            return False
        # NORMAL kept as 0 here: the other recorder's merge takes a later
        # edit's keys, and one taken away would leave its own in place.
        j[rec_priority.KEY] = level
        j["edited"] = time.time()
        self._save()
        self.jobs_changed.emit()
        return True

    def add_inplayer_job(self, title: str, path: str,
                         stop_ts: float | None, url: str = "",
                         icon: str | None = None,
                         recorder: Any = None, channel: str = "",
                         extra: dict | None = None) -> dict:
        """Register a recording that rides the embedded player's stream -
        or, with *recorder*, reads the player's own rewind buffer (a
        BufferRecorder): no connection of its own, whole through a pause,
        and able to go on in the background (keep_in_background). *extra*:
        what else it keeps (its source, which a recording continued over a
        connection of its own takes), never one of the keys above."""
        from . import privacy
        job: dict[str, Any] = {
            "id": uuid.uuid4().hex[:10], "url": url, "title": title,
            "start": time.time(), "stop": stop_ts, "folder": "",
            "status": "recording", "path": path, "error": "",
            "proc": None, "inplayer": True, "stream_icon": icon or "",
            "recorder": recorder, "channel": channel or ""}
        if privacy.playing_private():
            job["_private"] = True      # of what plays privately: to its end
        for k, v in (extra or {}).items():
            job.setdefault(k, v)
        self.jobs.append(job)
        if path and (icon or channel):
            self.write_info(path, "", "", icon=icon or "", channel=channel or "",
                            start=job["start"])
        self.jobs_changed.emit()
        return job

    def ride_player(self, j: dict, path: str, recorder: Any = None,
                    url: str = "", player: bool = True) -> None:
        """Scheduled recording *j*, due now, made from what the player plays
        already - its rewind buffer through *recorder* (a BufferRecorder),
        else its own stream: from now on one in the player, as
        add_inplayer_job's, with no connection of its own. *url*: the
        address it keeps where it had none (a portal's, asked at the start).
        *player* False: the buffer is no player's (the server's restream of
        the channel) - the recording goes on as one in the background.
        The tick that asked (may_open) says the jobs changed."""
        j.pop("_held", None)
        j.pop("_held_why", None)
        j.pop("_go_ahead", None)
        j.update(status="recording", inplayer=player, path=path, recorder=recorder,
                 proc=None, error="", _own=False)
        from . import privacy
        if player and privacy.playing_private():
            j["_private"] = True        # of what plays privately: to its end
        if not player:
            j["background"] = True
        if url and not j.get("url"):
            j["url"] = url
        if path:
            self._info_at_start(path, j, time.time())
        log.info("record: %s from what the %s (%s) - no connection of its own",
                 for_log(j.get("title")), "player plays" if player else "server streams",
                 "its rewind buffer" if recorder is not None else "its stream")

    def finish_inplayer(self, job_id: str, reason: str = "") -> None:
        for j in self.jobs:
            if (j["id"] != job_id or not j.get("inplayer")
                    or j["status"] != "recording"):
                continue
            if j.get("recorder") is not None:
                j["recorder"].stop()
            elif self.stop_inplayer_cb:
                try:
                    self.stop_inplayer_cb()
                except Exception:
                    pass
            self._finish_player_file(j, reason or "stopped")
            self.jobs_changed.emit()
            return

    def keep_in_background(self, job_id: str) -> bool:
        """A recording from the rewind buffer goes on while the player
        changes channel: it is no longer the player's, it ends at its stop
        time or when stopped. False for a recording that cannot."""
        for j in self.jobs:
            if (j["id"] == job_id and j.get("inplayer")
                    and j["status"] == "recording"
                    and j.get("recorder") is not None):
                j["inplayer"] = False
                j["background"] = True
                self.jobs_changed.emit()
                return True
        return False

    def buffer_recording(self, job: dict) -> bool:
        return job.get("recorder") is not None

    def _finish_buffer(self, j: dict, reason: str) -> None:
        j["recorder"].stop()
        self._finish_player_file(j, reason)

    def _finish_player_file(self, j: dict, reason: str) -> None:
        """A writer can fail even after it has left a nonempty file. Keep
        the partial recording, but never let it trigger retention."""
        recorder = j.get("recorder")
        error = getattr(recorder, "error", "")
        j["status"] = "failed" if error else "done"
        if error:
            j["error"] = error
        if recorder is not None and not error and not self._shut:
            j["_validating"] = True
        j["_ending"] = True             # closed before validate: after_shutdown's
        self.recording_stopped.emit(j["title"], error or reason)

        def validate() -> None:
            if getattr(recorder, "alive", False) is True:
                if not self._shut:
                    QTimer.singleShot(500, validate)
                return
            j.pop("_validating", None)
            if j.pop("_ending", None) is None:
                return                  # after_shutdown saw to it
            error = getattr(recorder, "error", "")
            if not error and self._has_data(j.get("path") or ""):
                self._after(j)
            else:
                self._drop_empty(j.get("path"))
                j["status"] = "failed"
                j["error"] = error or "no data captured"
                self.jobs_changed.emit()
            self._claims_settle()

        QTimer.singleShot(1500, validate)

    def finish_all_inplayer(self, reason: str = "") -> None:
        """The recordings of what the player plays end - one read from its
        rewind buffer, when the picture ended with an error, goes on by
        itself where it can (_try_again): the error is the picture's."""
        for j in list(self.jobs):
            if j.get("inplayer") and j["status"] == "recording":
                rec = j.get("recorder")
                if (reason == "stream error" and rec is not None
                        and self._try_again(j, getattr(rec, "error", "") or self.BUFFER_ENDED)):
                    self._claims_settle()
                    self._save()
                    self.jobs_changed.emit()
                    continue
                self.finish_inplayer(j["id"], reason)

    def cancel(self, job_id: str) -> None:
        for j in self.jobs:
            if j["id"] != job_id:
                continue
            if j.get("_elsewhere"):
                self._stop_elsewhere(j)
                return
            if j.get("inplayer") and j["status"] == "recording":
                self.finish_inplayer(job_id)
            elif j["status"] == "recording" and j.get("recorder") is not None:
                self._finish_buffer(j, "stopped")
            elif j["status"] == "recording":
                self._stop_soon(j)
            elif j["status"] == "scheduled":
                j["status"] = "cancelled"
                self._cancel_claim(j)
            self._claims_settle()
            self._save()
            self.jobs_changed.emit()
            return

    def skip(self, job_id: str, why: str = SKIPPED) -> bool:
        """A scheduled recording not made, as the person chose (cancel()'s
        way: never planned again, its claim finished) - its row says *why*.
        False when it is not one waiting to start here."""
        j = next((k for k in self.jobs if k["id"] == job_id), None)
        if j is None or j["status"] != "scheduled" or j.get("_elsewhere"):
            return False
        j["error"] = why
        j.pop("_held", None)
        log.info("record: %s not made - %s", for_log(j.get("title")), why)
        self.cancel(job_id)
        return True

    def _stop_elsewhere(self, j: dict) -> None:
        """A recording the other recorder makes, or holds: asked to stop
        there (its claim tells when it did)."""
        try:
            self.claims.ask_stop(j["id"])
            log.info("record: %s - the %s asked to stop it", for_log(j.get("title")),
                     (j.get("_elsewhere") or {}).get("who") or "other recorder")
        except Exception as e:
            log.warning("record: the other recorder could not be asked to stop %s: %s",
                        for_log(j.get("title")), e)

    def _cancel_claim(self, j: dict) -> None:
        """A scheduled job cancelled here: finished in its claim too, so the
        other recorder never takes it - or, should it have taken it a moment
        ago, asked to stop it."""
        if self.claims is None or self._no_claims or "_claim_state" in j:
            return                      # ours: _claims_settle finishes it
        from . import rec_claims
        try:
            got = self.claims.finish(j["id"], rec_claims.CANCELLED, self._claim_info(j))
            if got == rec_claims.OTHER:
                self._stop_elsewhere(j)
        except Exception as e:
            log.debug("record: a cancel not kept in its claim: %s", e)

    def remove_job(self, job_id: str) -> None:
        self.jobs = [j for j in self.jobs
                     if j["id"] != job_id
                     or j["status"] in ("recording", "scheduled")]
        self._save()
        self.jobs_changed.emit()

    def clear_finished(self) -> None:
        """Remove all done/failed/cancelled jobs from the list."""
        self.jobs = [j for j in self.jobs
                     if j["status"] in ("recording", "scheduled")]
        self._save()
        self.jobs_changed.emit()

    def prune_path(self, path: str) -> None:
        """Remove finished jobs whose file matches *path*."""
        self.jobs = [j for j in self.jobs
                     if j.get("path") != path
                     or j["status"] in ("recording", "scheduled")]
        self._save()
        self.jobs_changed.emit()

    def active_count(self) -> int:
        return sum(1 for j in self.jobs if j["status"] == "recording")

    def subfolder(self, folder: str | None) -> str:
        """The recordings folder's own subfolder *folder* - or the
        recordings folder itself for a name that leads out of it ("..",
        another drive, a path from the root): a job kept in the settings,
        or brought by a backup, never writes anywhere else."""
        root = self.directory()
        if not folder:
            return root
        target = os.path.normpath(os.path.join(root, folder))
        try:
            top = os.path.abspath(root)
            inside = os.path.commonpath([top, os.path.abspath(target)]) == top
        except ValueError:                  # another drive (Windows), a NUL
            inside = False
        if not inside:
            log.warning("record: the folder %r is not in the recordings folder - "
                        "recorded there instead", folder)
            return root
        return target

    @staticmethod
    def _stays_inside(root: str, folder: str) -> bool:
        """Whether *folder* (made already) is the recordings folder *root*
        or one inside it on disk too: no link on the way from *root* down
        that leads elsewhere, and where it resolves to still inside *root* -
        a folder another account can change cannot send a recording out."""
        try:
            top = os.path.realpath(root)
            rel = os.path.relpath(os.path.abspath(folder), os.path.abspath(root))
        except ValueError:
            return False
        if rel == os.curdir:
            return True
        if rel.startswith(os.pardir):
            return False
        here = os.path.abspath(root)
        for part in rel.split(os.sep):
            here = os.path.join(here, part)
            try:
                if os.path.islink(here):
                    return False
            except OSError:
                return False
        try:
            return os.path.commonpath([top, os.path.realpath(folder)]) == top
        except ValueError:
            return False

    @staticmethod
    def _shared_folder(folder: str) -> bool:
        """POSIX: *folder* is another account's, or others may write in it
        without the sticky bit - a link put there could redirect a file."""
        if os.name != "posix":
            return False
        try:
            st = os.stat(folder)
        except OSError:
            return False
        others_write = bool(st.st_mode & 0o002) and not (st.st_mode & 0o1000)
        return others_write or (st.st_uid != os.getuid() and bool(st.st_mode & 0o022))

    def build_path(self, title: str, folder: str = "", channel: str = "") -> str:
        """A unique target file for a new recording: "Title 2026-11-14
        21.00.ts", or as the Nerd page's template names it (folders
        included, never outside the recording folder)."""
        from . import nerd
        from .rec_extras import render_name
        n_ = nerd.current()
        template = n_.get("nerd_rec_template").strip() if n_.on else ""
        base = self.subfolder(folder)
        if template:
            stem = os.path.join(base, render_name(template, title, channel))
        else:
            stamp = datetime.fromtimestamp(time.time()).strftime("%Y-%m-%d %H.%M")
            stem = os.path.join(base, f"{safe_filename(title)} {stamp}")
        os.makedirs(os.path.dirname(stem), exist_ok=True)
        root = self.directory()
        if not self._stays_inside(root, os.path.dirname(stem)):
            log.warning("record: a folder on the way to the recording leads out of the "
                        "recordings folder (a link) - recorded in the recordings folder instead")
            stamp = datetime.fromtimestamp(time.time()).strftime("%Y-%m-%d %H.%M")
            stem = os.path.join(root, f"{safe_filename(title)} {stamp}")
        if self._shared_folder(os.path.dirname(stem)):
            log.warning("record: other accounts on this computer can change the recordings "
                        "folder - a recording there is only as safe as they are")
        path = stem + ".ts"
        n = 1
        # lexists: a link left where the file goes is a name taken too.
        while (os.path.lexists(path) or os.path.lexists(self.info_path(path))
               or os.path.lexists(path + ".dl.json")):
            path = f"{stem} ({n}).ts"
            n += 1
        return path

    def reserve_path(self, title: str, folder: str = "", channel: str = "") -> str:
        """Claim a filename before handing it to a writer. Concurrent
        recordings (including the other recorder) can share a title."""
        while True:
            path = self.build_path(title, folder, channel)
            try:
                with open(path, "xb"):
                    return path
            except FileExistsError:
                continue

    def _after(self, j: dict) -> None:
        """A recording is done and has data - once: saved as MP4 when
        Settings > Recording says so, then the Nerd page's command for it
        (if there is one) with the file it is in the end."""
        recorder = j.get("recorder")
        if (j.get("_after_ran") or getattr(recorder, "error", "")
                or getattr(recorder, "alive", False) is True):
            return
        j["_after_ran"] = True
        path = j.get("path") or ""
        if not self._has_data(path):
            return
        if j.get("rule"):
            try:
                self._retain(j)
            except Exception:           # never in a recording's way
                log.warning("record: a series rule's retention not looked at", exc_info=True)
        analyse = self._analyse_wanted(j)
        if rec_mp4.enabled(self.settings) and rec_mp4.wanted(path):
            if analyse:
                self._analyse_later.add(path)   # once it is an MP4 (_remux_done)
            self._remux(path, j.get("title") or "", j.get("channel") or "", j)
            return
        self._post(path, j.get("title") or "", j.get("channel") or "")
        if analyse:
            self._analyse(path)

    @staticmethod
    def _drop_empty(path: object) -> None:
        """The file a recorder that read nothing left, empty."""
        try:
            if path and os.path.isfile(str(path)) and os.path.getsize(str(path)) == 0:
                os.remove(str(path))
        except OSError:
            pass

    @staticmethod
    def _has_data(path: str) -> bool:
        try:
            return bool(path) and os.path.getsize(path) > 0
        except OSError:
            return False

    def _post(self, path: str, title: str, channel: str) -> None:
        """The Nerd page's command after a recording, for *path*."""
        from . import nerd
        from .rec_extras import run_post
        n_ = nerd.current()
        cmd = n_.get("nerd_rec_post").strip() if n_.on else ""
        if cmd and self._has_data(path):
            proc = run_post(cmd, path, title, channel)
            if proc is not None:
                # Counted while it runs: the power off when done waits for it.
                self._post_procs = [*getattr(self, "_post_procs", []), (time.monotonic(), proc)]

    # -- waking the computer before a recording (core/rec_wake.py) -----------------------------

    #: How long after the jobs changed the wake is looked at again.
    WAKE_SETTLE_MS = 3000

    def _wake_soon(self) -> None:
        if self._shut:
            return
        t = self._wake_timer
        if t is None:
            t = self._wake_timer = QTimer(self)
            t.setSingleShot(True)
            t.setInterval(self.WAKE_SETTLE_MS)
            t.timeout.connect(self.wake_settle)
        t.start()

    def _wake_allowed(self, j: dict) -> bool:
        """Whether recording *j* may wake the computer: always - but while
        offline mode is on, only one of a source at home (its address said
        so; one asked for as it starts is not known: none)."""
        from . import offline
        if not offline.on():
            return True
        url = str(j.get("url") or "")
        return bool(url) and not offline.stream_refusal(url)

    def wake_next(self) -> Any:
        """When the computer is to wake now (core/rec_wake.Wake), None for
        not at all: the setting off, nowhere to, nothing to come."""
        from . import rec_wake
        if not rec_wake.enabled(self.settings) or rec_wake.available():
            return None
        return rec_wake.next_wake(self.jobs, time.time(), allowed=self._wake_allowed)

    def wake_kept(self) -> tuple[str, float] | None:
        from . import rec_wake
        return rec_wake.kept(self.settings.value(rec_wake.KEPT_KEY, ""))

    def wake_error(self) -> str:
        """Why the last wake could not be set ("" - it was, or none tried)."""
        return self._wake_last_why

    def wake_settle(self) -> None:
        """(window's thread) The wake set as the jobs say now: set for the
        next recording, moved, or taken away - off this thread, one change
        at a time, only when it moved (rec_wake.moved). The server leaves
        it to a window that runs."""
        from . import rec_wake
        if self._shut or self._deferring():
            return
        if self._wake_busy:
            self._wake_again = True
            return
        try:
            self.settings.sync()        # what the other recorder set meanwhile
        except Exception as e:
            log.debug("record: the settings not read again: %s", e)
        want = self.wake_next()
        have = self.wake_kept()
        at = want.at if want is not None else None
        if not rec_wake.moved(have[1] if have else None, at):
            return
        self._wake_busy = True
        threading.Thread(target=self._wake_work, args=(at, have), name="rec-wake",
                         daemon=True).start()

    def _wake_work(self, at: float | None, have: tuple[str, float] | None) -> None:
        """(a thread of its own) The system told; handed back."""
        from . import wake_timer
        how, why = "", ""
        try:
            if at is None:
                why = wake_timer.clear(have[0], have[1]) if have else ""
                at = 0.0
            else:
                how = self.wake_check().how
                if not how:
                    why = "this computer does not let dopeIPTV set a wake-up"
                else:
                    if have and have[0] != how:
                        wake_timer.clear(have[0], have[1])
                    why = wake_timer.set_wake(how, at)
        except Exception as e:          # never out of the thread
            why = f"{type(e).__name__}: {e}"
        try:
            self._woke.emit(how, float(at or 0.0), why)
        except RuntimeError:            # the app closed meanwhile
            pass

    #: How long the closing waits for the system to take the wake away.
    WAKE_CLOSE_S = 8.0

    def _wake_other_runs(self) -> bool:
        """Whether the other recorder runs and records what comes due: for
        the window a `dopeiptv --server` (standby too), for the server the
        window - their presence among the claims, the look the closing
        window carries its recordings on by."""
        from . import rec_claims
        if self.claims is None or self._no_claims:
            return False
        other = rec_claims.WINDOW if self.claims.who == rec_claims.SERVER else rec_claims.SERVER
        try:
            return bool(self.claims.present(other))
        except Exception as e:
            log.debug("record: whether the other recorder runs not known: %s", e)
            return False

    def _wake_at_close(self) -> None:
        """(shutdown) The wake this computer set taken away - nothing would
        record what it wakes for - unless the other recorder runs on: then
        it stays, that one's to move. The system's tool is given
        WAKE_CLOSE_S; one that takes longer ends by itself, and the next
        start looks at what is kept. Never raises."""
        from . import rec_wake, wake_timer
        try:
            have = self.wake_kept()
            if have is None or rec_wake.available():
                return
            if self._wake_other_runs():
                log.info("record: the wake before the next recording stays - the other "
                         "recorder runs on")
                return
            said: list[str] = []

            def work() -> None:
                try:
                    said.append(wake_timer.clear(have[0], have[1]))
                except Exception as e:
                    said.append(f"{type(e).__name__}: {e}")

            t = threading.Thread(target=work, name="rec-wake-close")
            t.start()
            t.join(self.WAKE_CLOSE_S)
            if said == [""]:
                self.settings.remove(rec_wake.KEPT_KEY)
                log.info("record: the wake before the next recording taken away - dopeIPTV "
                         "closes, and nothing would record it")
            else:
                log.warning("record: the wake before the next recording not taken away as "
                            "dopeIPTV closes - %s", said[0] if said else "no answer in time")
        except Exception:
            log.warning("record: the wake not looked at as dopeIPTV closes", exc_info=True)

    #: How long what the computer allows is taken as known.
    WAKE_CHECK_S = 600.0

    def wake_check(self) -> Any:
        """(off the window's thread: it may run programs) What this computer
        allows (core/wake_timer.check), looked at again after WAKE_CHECK_S."""
        from . import wake_timer
        got = getattr(self, "_wake_checked", None)
        if got is not None and time.monotonic() - got[0] < self.WAKE_CHECK_S:
            return got[1]
        c = wake_timer.check()
        self._wake_checked = (time.monotonic(), c)
        return c

    def _wake_done(self, how: str, at: float, why: str) -> None:
        """(window's thread) What the system said, kept and logged."""
        from . import rec_wake, wake_timer
        self._wake_busy = False
        again, self._wake_last_why = why and why == self._wake_last_why, why
        if why:
            (log.debug if again else log.warning)(
                "record: the wake before the next recording not %s - %s",
                "taken away" if not at else "set", why)
        elif at:
            self.settings.setValue(rec_wake.KEPT_KEY, wake_timer.kept_value(how, at))
            log.info("record: the computer wakes at %s for the next recording (%s)",
                     _clock(at), how)
        else:
            self.settings.remove(rec_wake.KEPT_KEY)
            log.info("record: the wake before a recording taken away - none to come")
        self.wake_changed.emit()
        if self._wake_again:
            self._wake_again = False
            self.wake_settle()

    # -- the adverts in a recording (core/comskip.py) -------------------------------------------

    @staticmethod
    def comskip_folder() -> str:
        """Where the adverts found are kept: the app's cache's own folder."""
        from . import app_folders, comskip
        cache = app_folders.cache()
        return os.path.join(cache or os.path.join(os.path.expanduser("~"), ".cache", "dopeiptv"),
                            comskip.FOLDER)

    def _analyse_wanted(self, j: dict) -> bool:
        """Whether recording *j*, done, is looked through for adverts:
        Settings > Recording says so, and it is not of what played
        privately - never, whatever private viewing says now."""
        from . import comskip, privacy
        if not comskip.enabled(self.settings) or j.get("_private"):
            return False
        return not (j.get("inplayer") and privacy.playing_private())

    def _analyse(self, path: str) -> None:
        if self._closing or self._shut or not self._has_data(path):
            return
        from . import comskip
        if self._comskip is None:
            self._comskip = comskip.Runner(self.comskip_folder())
        self._comskip.add(path)

    def analysing(self) -> int:
        """Recordings comskip looks through now or waits to (the power off
        when done waits for them, core/power_off.py)."""
        return self._comskip.busy() if self._comskip is not None else 0

    def hold_analysis(self, on: bool) -> None:
        """Nothing new looked through while the computer is about to power off."""
        if self._comskip is not None:
            self._comskip.hold(on)

    def ad_marks(self, path: str) -> list:
        """(off the window's thread) Recording *path*'s advert breaks as the
        player takes them ([] for none known)."""
        from . import comskip
        try:
            return comskip.marks_for(self.comskip_folder(), path)
        except Exception as e:
            log.debug("comskip: a recording's marks not read: %s", e)
            return []

    # -- deleting a recording, and a series rule's retention ---------------------------------

    def remove_files(self, path: str) -> None:
        """Recording *path* off the disk with what goes with it: its sidecar
        and the MP4 a remux left half-made (not one being made now). OSError
        when the recording itself cannot be removed - then nothing else goes."""
        os.remove(path)
        extras = [self.info_path(path)]
        if path not in self._remuxing:
            extras.append(rec_mp4.part_path(path))
        for extra in extras:
            try:
                os.remove(extra)
            except OSError:
                pass
        from . import comskip
        comskip.drop(self.comskip_folder(), path)

    def delete_recording(self, path: str) -> None:
        """(window's thread) Recording *path* deleted - the window's Delete
        and a series rule's retention alike: its files (remove_files), its
        MP4 still to be made forgotten, its finished jobs off the list. The
        watched marks are the caller's (a profile's own, or every
        profile's). OSError as remove_files."""
        self.remove_files(path)
        self._forget_file(path)

    def _forget_file(self, path: str) -> None:
        journal = rec_mp4.Journal(self.settings)
        if journal.get(path):
            journal.done(path)
        self.prune_path(path)

    def set_keep(self, path: str, keep: bool) -> None:
        """The person's Keep on recording *path*: a series rule's retention
        never deletes it (its sidecar's ``keep``)."""
        info = self.read_info(path)
        self.write_info(path, str(info.get("title") or ""), str(info.get("description") or ""),
                        keep=bool(keep))

    def is_kept(self, path: str) -> bool:
        return self.read_info(path).get("keep") is True

    def job_writing(self, path: str) -> dict | None:
        """The job that writes *path* now - here or, as its claim says, at
        the other recorder - or None. Such a file is neither deleted nor
        given another name: its recorder goes on writing to a file nobody
        finds, or its job no longer knows where it is."""
        for j in self.jobs:
            if (j.get("status") == "recording" and j.get("path")
                    and _same_file(str(j["path"])) == _same_file(path)):
                return j
        return None

    def _busy_paths(self) -> set[str]:
        """The files a retention leaves alone: being recorded, being saved
        as MP4 now or at the next start, playing now (``playing``; raises
        when that cannot be said - nothing is deleted then)."""
        out = {str(j.get("path") or "") for j in self.jobs
               if j.get("status") == "recording" or j.get("remux") == "running"}
        out |= self._remuxing
        try:
            out |= {str(e.get("ts") or "") for e in rec_mp4.Journal(self.settings).items()}
        except Exception:
            pass
        if self.playing is not None:
            try:
                out |= {str(p) for p in (self.playing() or ()) if isinstance(p, str)}
            except Exception as e:
                # Not known what plays: nothing of the rule's deleted now.
                log.debug("record: what plays not known: %s", e)
                raise
        out.discard("")
        return out

    def _retain(self, j: dict) -> None:
        """(window's thread) A recording of job *j*, of a series rule, is
        done: what the rule no longer keeps (core/rec_retention.py) deleted
        off this thread, the one just done never. Nothing as the app
        closes - the next recording of the rule does it."""
        from . import rec_retention, rec_view, series_rules
        if self._closing or self._shut:
            return
        rule_id, source = str(j.get("rule") or ""), str(j.get("source") or "")
        try:
            self.settings.sync()        # a rule edited by the other recorder's window
        except Exception as e:
            log.debug("record: the settings not read again: %s", e)
        rule = series_rules.SeriesRuleStore(self.settings, source or None).get(rule_id)
        limit = rec_retention.limit_of(rule)
        if limit is None:
            return
        claims = self.claims if self.claims is not None and not self._no_claims else None
        if self.claims is not None and claims is None:
            return                      # the claims are off: the other may delete too
        args = (rule_id, limit, self.directory(), rec_view.watched_anywhere(self.settings),
                self._busy_paths(), str(j.get("path") or ""), claims)
        threading.Thread(target=self._retain_work, args=args, name="rec-retention",
                         daemon=True).start()

    def _retain_work(self, rule_id: str, limit: tuple[str, int], root: str, watched: set[str],
                     busy: set[str], newest: str, claims: Any) -> None:
        """(a thread of its own) The deleting, one recorder at a time (the
        claims' tidy_lock - none had, none deleted); handed back."""
        from . import rec_retention
        removed: list[str] = []
        try:
            lock = claims.tidy_lock() if claims is not None else contextlib.nullcontext(True)
            with lock as go:
                if not go:
                    log.info("record: series rule %s - the other recorder deletes what the "
                             "rules no longer keep now; left to it", rule_id)
                else:
                    # The one just done counted, never deleted (plan's newest).
                    recs = rule_recordings(root, rule_id, watched, busy - {newest},
                                           newest=newest)
                    held = {_same_file(p) for p in busy | {newest} if p}
                    for path in rec_retention.plan(recs, limit, time.time(), newest):
                        if _same_file(path) in held or not _inside(root, path):
                            continue
                        try:
                            self.remove_files(path)
                        except OSError as e:
                            log.warning("record: series rule %s - a recording it no longer "
                                        "keeps not deleted: %s", rule_id, e.strerror or e)
                            continue
                        removed.append(path)
        except Exception:
            log.warning("record: series rule %s - what it no longer keeps not looked at",
                        rule_id, exc_info=True)
        if removed:
            try:
                self._retained.emit(rule_id, removed)
            except RuntimeError:        # the app closed meanwhile
                pass

    def _retained_in(self, rule_id: str, removed: list) -> None:
        """(window's thread) What the retention deleted, forgotten here: its
        MP4 still to be made, its jobs, every profile's watched mark."""
        from . import rec_view
        for path in removed:
            self._forget_file(str(path))
        try:
            rec_view.unmark_everywhere(self.settings, [str(p) for p in removed])
        except Exception as e:
            log.debug("record: the watched marks not taken off: %s", e)
        log.info("record: series rule %s keeps fewer - %d older recording(s) deleted: %s",
                 rule_id, len(removed),
                 ", ".join(for_log(os.path.basename(str(p))) for p in removed))
        self.files_removed.emit(list(removed))

    # -- saved as MP4 (rec_mp4) ------------------------------------------------

    def _remux(self, path: str, title: str, channel: str,
               j: dict | None = None) -> None:
        """Copy the finished *path* into an MP4 off this thread; the command
        after it follows with the file it ends up as. Kept in the journal
        until done, so a closing app does it at the next start."""
        rec_mp4.Journal(self.settings).add(path, title, channel)
        if self._closing or path in self._remuxing:
            return
        if not self._remux_ours(path):
            return
        from .player_exec import own_records
        ff = self.ffmpeg() or ""
        if not ff and not own_records():
            self._remux_let_go(path)
            rec_mp4.Journal(self.settings).done(path)
            log.info("recording: kept as .ts - no player to save it as MP4")
            if j is not None:
                j["remux"], j["remux_error"] = "failed", "no player"
                self.jobs_changed.emit()
            self._post(path, title, channel)
            return
        self._remuxing.add(path)
        if j is not None:
            j["remux"] = "running"
            self.jobs_changed.emit()
        recorder = j.get("recorder") if j is not None else None
        keep = rec_mp4.keep_subs(self.settings)
        threading.Thread(target=self._remux_work, args=(path, ff, recorder, keep),
                         name="rec-mp4", daemon=True).start()

    _WRITER_NOT_DONE = "recording did not finish writing"

    def _remux_work(self, path: str, ff: str, recorder: Any = None,
                    keep_subtitles: bool = False) -> None:
        """(a thread of its own) The remux, its outcome handed back. A
        recording from the rewind buffer has written its last bytes first."""
        try:
            if recorder is not None:
                recorder.join(30.0)
            if getattr(recorder, "alive", False) or getattr(recorder, "error", ""):
                res = rec_mp4.Result(False, path, self._WRITER_NOT_DONE)
            else:
                res = rec_mp4.remux(path, ff, keep_subtitles=keep_subtitles)
        except Exception as e:          # never lose the .ts over a bug here
            res = rec_mp4.Result(False, path, f"{type(e).__name__}: {e}")
        try:
            self._remuxed.emit(path, res.path, res.why)
        except RuntimeError:            # the app closed meanwhile
            pass

    def _remux_ours(self, path: str) -> bool:
        """Whether this recorder saves *path* as MP4: the other recorder may
        do it already (a remux the last run left, which each one does at its
        start)."""
        if self.claims is None:
            return True
        if self._no_claims:
            return False
        from . import rec_claims
        try:
            got, _c = self.claims.take("mp4:" + path, {"path": path}, rec_claims.HELD)
        except Exception as e:
            log.debug("record: the MP4's claim not taken: %s", e)
            return False
        if got != rec_claims.TAKEN:
            log.info("recording: the other recorder saves it as MP4")
            return False
        return True

    def _remux_let_go(self, path: str) -> None:
        if self.claims is not None and not self._no_claims:
            try:
                self.claims.free("mp4:" + path)
            except Exception as e:
                log.debug("record: the MP4's claim not let go: %s", e)

    def _remux_done(self, src: str, final: str, why: str) -> None:
        self._remuxing.discard(src)
        self._remux_let_go(src)
        if self._closing:
            return                      # cut short: done at the next start
        journal = rec_mp4.Journal(self.settings)
        entry = journal.get(src) or {}
        journal.done(src)
        if why == rec_mp4.SUBS_KEPT:
            log.info("recording kept as .ts: %s", why)
        elif why:
            log.warning("recording kept as .ts, not saved as MP4: %s", why)
        else:
            log.info("recording saved as MP4: %s", for_log(os.path.basename(final)))
        for j in self.jobs:
            if j.get("path") == src and j.get("remux") == "running":
                j["remux"] = ("subs" if why == rec_mp4.SUBS_KEPT
                              else "failed" if why else "done")
                if why:
                    j["remux_error"] = why
                else:
                    j["path"] = final
        if not why:
            self.file_moved.emit(src, final)
        self.jobs_changed.emit()
        if why == self._WRITER_NOT_DONE:
            self._analyse_later.discard(src)
            return
        self._post(final, str(entry.get("title") or ""),
                   str(entry.get("channel") or ""))
        if src in self._analyse_later:
            self._analyse_later.discard(src)
            self._analyse(final)

    def _resume_remuxes(self) -> None:
        """The remuxes the last run left: each whose .ts is still there done
        now (remux removes the part after taking the claim), the rest forgotten."""
        journal = rec_mp4.Journal(self.settings)
        for e in journal.items():
            ts = e["ts"]
            if not os.path.isfile(ts):
                journal.done(ts)
                continue
            self._remux(ts, str(e.get("title") or ""), str(e.get("channel") or ""))

    def _way_in(self, j: dict) -> str:
        """How recording *j*, due now, starts (may_open): OPEN, RIDE or
        HOLD. Without a window to ask, OPEN. If counting failed, wait
        until the next tick to try again."""
        if self.may_open is None:
            return self.HOLD if rec_target.guarded(j) else self.OPEN
        try:
            way = self.may_open(j)
        except Exception as e:
            log.debug("record: the account's connections not asked: %s", e)
            return self.HOLD
        if way == self.RIDE and j.get("status") != "recording":
            return self.HOLD                # said so, but not made one: never a second
        return way if way in (self.RIDE, self.OPEN) else self.HOLD

    @classmethod
    def address_later(cls, j: dict) -> bool:
        """Whether *j* asks for its address when it starts."""
        later = j.get(cls.LATER)
        return isinstance(later, dict) and (later.get("stream_id") is not None or "archive" in later)

    @classmethod
    def _address_target(cls, j: dict) -> tuple:
        return (j.get("source"), j.get("stream_key"), j.get(cls.LATER), j.get("auto_target"),
                j.get("start"), j.get("stop"), j.get("prog_start"), j.get("prog_stop"))

    def _ask_address(self, j: dict) -> None:
        """(window's thread) A recording that asks for its address now it
        starts: asked off this thread, started when it is in
        (_address_came), given up after ADDRESS_TIMEOUT_S (tick)."""
        from . import offline
        if offline.on():
            # Its address is the source's to give: not asked while offline
            # mode is on (a box at home's is asked once offline mode ends).
            self._offline_failed(j)
            return
        later = j.get(self.LATER)
        if (isinstance(later, dict) and later.get("source") and j.get("source")
                and later["source"] != j["source"]):
            self._no_address(j, "the source changed")
            return
        fetch = None
        try:
            fetch = self.address_for(dict(j)) if self.address_for else None
        except Exception as e:
            log.info("record: no way to ask for the address of %s: %s",
                     for_log(j.get("title")), e)
        if fetch is None:
            self._no_address(j, "its source is not there")
            return
        j["_asking"] = time.monotonic()
        if rec_target.guarded(j):
            j["_ask_target"] = self._address_target(j)
        threading.Thread(target=self._fetch_address, args=(j["id"], fetch),
                         name="rec-address", daemon=True).start()

    def _fetch_address(self, job_id: str, fetch: Callable[[], str]) -> None:
        """(a thread of its own) The address, handed to the window's thread."""
        url, why = "", ""
        try:
            url = str(fetch() or "")
        except Exception as e:
            why = f"{type(e).__name__}: {e}"
        try:
            self._address_in.emit(job_id, url, why)
        except RuntimeError:            # the app closed meanwhile
            pass

    def _address_came(self, job_id: str, url: str, why: str) -> None:
        j = next((j for j in self.jobs if j["id"] == job_id), None)
        if not self._shut and j is not None and j.get("_ask_target"):
            self.refresh_shared()
            self.check_stops()
        if (self._shut or j is None or j["status"] != "scheduled"
                or j.pop("_asking", None) is None):
            return                      # cancelled, given up or closed meanwhile
        requested = j.pop("_ask_target", None)
        if ((requested or rec_target.guarded(j))
                and (j.get("_elsewhere") or requested != self._address_target(j))):
            j.pop("_opening", None)
            return                      # the new target gets its own check next tick
        if rec_target.is_archive(j) and (rec_target.archive_unavailable(j, time.time()) or live_address(url)):
            self._no_address(j, rec_target.ARCHIVE_UNAVAILABLE)
        elif not url:
            self._no_address(j, why or "the source gave none")
        elif j.get("stop") is not None and j["stop"] <= time.time():
            j["status"] = "failed"
            j["error"] = "stop time passed before the app could start it"
        elif j["start"] > time.time():
            return                      # moved later meanwhile: asked again then
        elif requested and self._way_in(j) != self.OPEN:
            # While its address was being built, playback or another
            # recorder could have taken the last connection.
            j.pop("_opening", None)
            if j["status"] == "scheduled":
                j["_held"] = True
        else:
            j["url"] = url
            self._spawn(j)
        self._claims_settle()
        self._save()
        self.jobs_changed.emit()

    def _no_address(self, j: dict, why: str) -> None:
        j.pop("_asking", None)
        j.pop("_ask_target", None)
        if why not in ("the source changed", "its source is not there") and self._try_again(j, self.NO_ADDRESS):
            return
        j["status"] = "failed"
        j["error"] = rec_target.ARCHIVE_UNAVAILABLE if rec_target.is_archive(j) else self.NO_ADDRESS
        log.info("record: %s not started - %s (%s)", for_log(j.get("title")),
                 self.NO_ADDRESS, why)

    def _offline_failed(self, j: dict) -> None:
        j.pop("_asking", None)
        j["status"] = "failed"
        j["error"] = NO_NETWORK
        log.info("record: %s not started - %s", for_log(j.get("title")), NO_NETWORK)

    def _spawn(self, j: dict) -> None:
        from . import nerd, offline
        if offline.stream_refusal(str(j.get("url") or "")):
            # Offline mode (core/offline.py): no connection to the internet
            # - a recording of a source there fails, saying why.
            self._offline_failed(j)
            return
        if nerd.blocks_stream(str(j.get("url") or ""), j.get("source_kind")):
            # Nerd's VPN guard: no VPN up, nothing streams - recordings too.
            j["status"] = "failed"
            j["error"] = "no VPN up (Nerd's VPN guard)"
            log.info("record: %s not started - no VPN up", for_log(j.get("title")))
            return
        if not (fetchable(str(j.get("url") or "")) or is_tuner(str(j.get("url") or ""))):
            # A playlist's "address" that is no stream's (concat:, subfile:,
            # gopher:...): the recorder would read this computer's files with
            # it, or send what it says to a port. Never handed to one.
            j["status"] = "failed"
            j["error"] = NOT_A_STREAM
            log.warning("record: %s not started - %s (%s:)", for_log(j.get("title")),
                        NOT_A_STREAM, address_scheme(str(j.get("url") or ""))[:20])
            return
        if self.open_shared is not None and not j.get("_classic") and not rec_target.is_archive(j):
            # The server: read from a buffer session of the channel, whose
            # one connection every device watching it shares.
            try:
                shared = self.open_shared(j)
            except Exception as e:
                log.info("record: %s not from a buffer (%s)", for_log(j.get("title")), e)
                shared = None
            if shared is not None:
                path, recorder = shared
                j.update(status="recording", path=path, recorder=recorder, proc=None,
                         error="", background=True, _own=True)
                self._info_at_start(path, j, time.time())
                return
        kind, exe = self.recorder()
        url = str(j["url"])
        src = self._source_of(j)
        if kind == "dopeplayer":
            from . import own_recorder
            if not j.get("_other") and own_recorder.takes(url):
                self._spawn_own(j, url, src)
                return
            # ffmpeg or mpv, where they were asked for by name (player_exec.without_mpv).
            kind, exe = self.other_recorder()
            if not exe:
                self._not_started(j, f"{PLAYER_SAID}{own_recorder.DENIED}")
                return
            log.info("record: %s - %s records it, not dopeplayer (%s)", for_log(j.get("title")), kind,
                     "it could not" if j.get("_other") else address_scheme(url)[:20])
        if not kind or not exe:
            self._not_started(j, NO_RECORDER)
            return
        # What the playlist says of the channel (core/stream_extras.py): a
        # DRM nothing here opens, a ClearKey stream's keys - decrypted by
        # the app's own ffmpeg, 5 or later (core/decrypt_here.py) -, the
        # headers its server wants.
        from . import decrypt_here, stream_extras
        extras = stream_extras.of(url, use=True)
        keys = stream_extras.keys_for(url, extras)
        decrypts = bool(keys) and decrypt_here.ready(url)
        old = kind == "ffmpeg" and keys and (ffmpeg_major(exe) or 99) < 5   # None: a git build
        why = (PROTECTED if extras is not None and extras.protected else
               NO_KEY if extras is not None and extras.clearkey and not keys else
               KEYS_NEED_FFMPEG if keys and not decrypts and (kind != "ffmpeg" or old) else "")
        if why:
            j["status"] = "failed"
            j["error"] = why
            log.info("record: %s not started - %s", for_log(j.get("title")), why)
            return
        # How the recorder gets the address, which never stands in its
        # command line (every account on a Linux computer reads that):
        # - read by the app and handed over on its input (Feed);
        # - an HLS playlist, and once more an address the app could not
        #   read, through the app's bridge under an alias that names nothing
        #   of it (core/net_bridge.py), the bridge in its environment - the
        #   bridge also keeps its segments, keys and redirects off this
        #   computer and the home network for a source on the internet;
        # - every other network address but a multicast group's, and one
        #   with a login in it (rtsp://user:pw@...), in a private file:
        #   ffmpeg's concat list, mpv's playlist (_goes_privately);
        # - a SAT>IP tuning, udp, a file - and an address an ffmpeg older
        #   than 5 would lose its options for - as before.
        # A DASH stream is never read by the app: the recorder reads its
        # manifest and segments itself, through the bridge. An encrypted one
        # the app decrypts comes over the feed - the app's own ffmpeg's
        # MPEG-TS (core/decrypt_here.py) - but an HLS one, which the
        # recorder reads itself through the same private list.
        feed = piped(url) and not j.get("_classic") and not stream_extras.skips_buffer(url)
        web = address_scheme(url) in ("http", "https")
        read, listed = url, ""
        env: dict[str, str] | None = None
        reader = None
        if web and not feed and keys:
            # The keys in a private list with the alias it reads - options
            # of the stream's own reader, never arguments -, one picture
            # quality picked from the manifest (core/decrypt_here.reader).
            if kind != "ffmpeg" or old:
                self._not_started(j, KEYS_NEED_FFMPEG)
                return
            reader = decrypt_here.reader(src, url, exe)
            if reader is None:
                self._not_started(j, NO_PRIVATE_FILE)
                return
            j["_reader"] = reader
            env = reader.env
        elif web and not feed:
            from . import manifest_pick, net_bridge
            # The channel's own headers the bridge adds to what the recorder
            # asks (never in its arguments), the person's own over them.
            theirs = extras.header_dict() if extras is not None and extras.http else None
            if theirs:
                n = nerd.current()
                theirs = stream_extras.merged(n.headers(src), theirs)
                if n.own_user_agent(src):
                    theirs["User-Agent"] = n.own_user_agent(src)
            # ffmpeg checks no certificate of what it reaches itself through
            # the bridge: a tunnel to a host that is to be checked refused
            # (sealed); mpv checks it, as told (_certificate_options).
            bridge = net_bridge.guard_for(src, url, proxy=self._proxy_for(src, url),
                                          headers=theirs, sealed=kind == "ffmpeg")
            try:
                # One picture quality of an adaptive channel, the best (as
                # ffmpeg picks one): the recorder fetched the others too.
                read = (bridge.alias(url, src, pick=manifest_pick.picker())
                        if bridge is not None else "")
            except ValueError:
                read = ""
            if bridge is None or not read:
                self._not_started(j, NO_PROXY if net_bridge.cannot_take(self._proxy_for(src, url)) else NO_BRIDGE)
                return
            j["_alias"] = (bridge, read)
            env = {**os.environ, **net_bridge.child_env(bridge)}
        elif not web and not feed and self._goes_privately(kind, exe, url, j):
            listed = self._private_list(kind, exe, url, j)
            if not listed:
                self._not_started(j, NO_PRIVATE_FILE)
                return
            j["_listed"] = listed
        if self.before_spawn is not None:
            try:
                self.before_spawn(j)
            except Exception as e:
                log.debug("record: before the connection: %s", e)
        try:
            path = self.reserve_path(str(j.get("title") or ""), str(j.get("folder") or ""),
                                     str(j.get("channel") or ""))
        except (OSError, ValueError) as e:
            # ValueError: a name no file system takes (a NUL in the folder a
            # damaged job names) - failed here, not raised out of the tick.
            self._let_go(j)
            j["status"] = "failed"
            j["error"] = str(e)
            return
        secs = (max(1, int(j["stop"] - time.time()))
                if j.get("stop") else None)
        through = [] if feed else self._certificate_options(kind, url, src, bridged=read != url)
        if not feed and not (listed and kind == "ffmpeg"):
            # The RTSP transport a SAT>IP source asks for (ffmpeg's goes in
            # its list with an address read from one).
            through = [*self._rtsp_options(j, kind), *through]
        if kind == "ffmpeg":
            if feed:
                # Its input only: no network protocol at all for ffmpeg.
                way_in = ["-protocol_whitelist", "pipe", "-i", "pipe:0"]
            elif reader is not None:
                # An encrypted stream's list: the alias it names through the
                # bridge, with the keys as its options.
                way_in = list(reader.args)
            elif listed:
                # The list on this computer, what it names a stream's.
                way_in = ["-f", "concat", "-safe", "0", "-protocol_whitelist",
                          "file," + FFMPEG_PROTOCOLS, "-i", listed]
            else:
                # ffmpeg_protocols: what the address leads to (a redirect, a
                # playlist's segments) stays a stream's too - through the
                # bridge only what it needs.
                way_in = [*self._input_options(url), *ffmpeg_protocols(read, bridged=read != url),
                          *through, "-i", read]
            cmd = [exe, "-y", "-loglevel", "error", *way_in, "-c", "copy"]
            if secs:
                cmd += ["-t", str(secs)]
            cmd.append(path)
        else:
            # --demuxer=lavf: never mpv's own playlist reader - a stream that
            # answers with a playlist would have it open its entries itself,
            # over rtsp, rtmp, mmsh... past the bridge; FFmpeg's HLS reader
            # takes only http(s) segments, through it. The app's own private
            # list (--playlist=) is read all the same.
            cmd = [exe, f"--stream-record={path}", "--vo=null",
                   "--ao=null", "--no-terminal", "--ytdl=no", "--demuxer=lavf",
                   f"--user-agent={agent_fallback.agent(url, RECORD_UA)}"]
            cmd += through
            if secs:
                cmd.append(f"--length={secs}")
            # The address last, after "--": a playlist's line that starts
            # with a dash is a file that does not open, never an option of
            # mpv's (media/players.player_command). "-": its input.
            cmd += [f"--playlist={listed}"] if listed else ["--", "-" if feed else read]
        try:
            j["proc"] = subprocess.Popen(
                cmd, stdin=subprocess.PIPE if feed else subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, creationflags=NO_WINDOW,
                bufsize=0, env=env)
            if feed:
                from .nerd import checks_certificate
                j["_feed"] = Feed(j["proc"], url, src, live=live_address(url),
                                  strict=checks_certificate(src, url))
                j["_feed"].start()
                log.info("record: %s - read by the app, handed to %s on its input",
                         for_log(j.get("title")), kind)
            elif reader is not None:
                log.info("record: %s - ffmpeg reads it through the app's bridge, its keys in "
                         "a private list", for_log(j.get("title")))
            elif read != url:
                log.info("record: %s - %s reads it through the app's bridge, under an alias",
                         for_log(j.get("title")), kind)
            j["path"] = path
            j["status"] = "recording"
            j["_own"] = connections_network(url)
            self._info_at_start(path, j, time.time())
        except Exception as e:
            self._stop_proc(j)
            self._drop_empty(path)
            j["status"] = "failed"
            j["error"] = str(e)

    def _spawn_own(self, j: dict, url: str, src: dict | None) -> None:
        """Recording *j* by the app's own player (own_recorder.py),
        which reaches the stream as it does when it plays it."""
        from .own_recorder import OwnRecorder
        from . import stream_extras
        extras = stream_extras.of(url, use=True)
        keys = stream_extras.keys_for(url, extras)
        why = (PROTECTED if extras is not None and extras.protected else
               NO_KEY if extras is not None and extras.clearkey and not keys else "")
        if why:
            self._not_started(j, why)
            return
        if self.before_spawn is not None:
            try:
                self.before_spawn(j)
            except Exception as e:
                log.debug("record: before the connection: %s", e)
        path = ""
        try:
            path = self.reserve_path(str(j.get("title") or ""), str(j.get("folder") or ""),
                                     str(j.get("channel") or ""))
            j["proc"] = OwnRecorder(url, path, src, max(1.0, j["stop"] - time.time()) if j.get("stop") else None,
                                    keys, agent_fallback.agent(url, RECORD_UA))
            if j["proc"].stdin is not None:         # a DVB tuner's channel: the app reads it
                j["_feed"] = Feed(j["proc"], url, src, live=live_address(url), strict=True)
                j["_feed"].start()
        except Exception as e:
            j["proc"] = None
            if path:
                self._drop_empty(path)
            if path and self.other_recorder()[1]:
                log.warning("record: dopeplayer did not begin (%s)", for_log(e))
                j["_other"] = True
                self._spawn(j)
                return
            log.warning("record: dopeplayer did not begin (%s)", for_log(e))
            said = int(getattr(e, "reason", 0) or 0)
            j["status"] = "failed"
            j["error"] = f"{PLAYER_SAID}{said}" if said else str(e)
            return
        log.info("record: %s - recorded by dopeplayer, over a connection of its own", for_log(j.get("title")))
        j.update(path=path, status="recording", error="", _own=connections_network(url))
        self._info_at_start(path, j, time.time())

    def _own_gave_up(self, j: dict, rc: int) -> bool:
        """Recording *j*, which the app's own player ended with *rc* and
        nothing written: started again by the recorder from before."""
        from .own_recorder import OwnRecorder
        proc = j.get("proc")
        if not isinstance(proc, OwnRecorder) or rc == 0 or self._has_data(j.get("path") or "") \
                or not self.other_recorder()[1]:
            return False
        log.warning("record: %s - dopeplayer got nothing (%s)", for_log(j.get("title")), for_log(proc.error))
        self._drop_empty(j.get("path"))
        j.update(_other=True, proc=None)
        self._spawn(j)
        return True

    @staticmethod
    def _proxy_for(src: dict | None, url: str) -> str:
        """Nerd's proxy for a stream the recorder reads through the bridge,
        as the player and a recording's own connection take it (while
        "streams through the proxy too" is on). The bridge goes through an
        http proxy only: with another (socks) nothing is recorded, never past
        it. With none of Nerd's, the environment's
        http_proxy, which the recorder once read itself (net_bridge
        .system_proxy) - its http_proxy is the bridge now."""
        from . import nerd, net_bridge
        n = nerd.current()
        proxy = n.proxy(src, url) if n.on and n.flag("nerd_proxy_player", True) else ""
        return net_bridge.effective_proxy(proxy, url)

    @staticmethod
    def _not_started(j: dict, why: str) -> None:
        j["status"] = "failed"
        j["error"] = why
        log.warning("record: %s not started - %s", for_log(j.get("title")), why)

    @staticmethod
    def _let_go(j: dict) -> None:
        """What a recording held to hand its recorder the address: the
        bridge's alias forgotten, the private list deleted."""
        held = j.pop("_alias", None)
        if held is not None:
            held[0].forget(held[1])
        reader = j.pop("_reader", None)
        if reader is not None:
            reader.close()
        listed = j.pop("_listed", None)
        if listed:
            drop_file(listed)

    def _goes_privately(self, kind: str, exe: str, url: str, j: dict) -> bool:
        """Whether the recorder reads *url* (no http(s) one) from a private
        file: an address with a login the app sees always, and every other
        network address but a multicast group's (player_exec
        .handed_privately) - a token may stand where carries_login cannot
        see it. Two stay an argument, as before: a SAT>IP tuning address,
        which holds the tuning and nothing else, and one an ffmpeg older
        than 5 would read from a list without its own options."""
        if carries_login(url):
            return True
        if not handed_privately(url):
            return False
        from . import rtsp
        if j.get("source_kind") in rtsp.KINDS:
            return False
        if kind != "ffmpeg" or not [*self._input_options(url), *self._rtsp_options(j, kind)]:
            return True
        major = ffmpeg_major(exe)
        return major is None or major >= 5

    def _private_list(self, kind: str, exe: str, url: str, j: dict) -> str:
        """A private file the recorder reads *url* from (player_exec
        .private_file): ffmpeg's concat list with the input's own options -
        an ffmpeg older than 5 knows no options there, and then reads it with
        its own defaults (said in the log) - or mpv's one-entry playlist. ""
        when none can be made."""
        if any(c in url for c in "\r\n"):
            return ""
        if kind != "ffmpeg":
            return private_file(f"#EXTM3U\n{url}\n", _LIST_PREFIX, ".m3u")
        options = [*self._input_options(url), *self._rtsp_options(j, kind)]
        major = ffmpeg_major(exe)
        if options and major is not None and major < 5:
            log.info("record: ffmpeg %d reads a list without its own options - %s left to "
                     "its defaults", major, " ".join(options[0::2]))
            options = []
        return private_file(concat_list(url, options), _LIST_PREFIX, ".ffconcat")

    def _certificate_options(self, kind: str, url: str, src: dict | None,
                             bridged: bool) -> list[str]:
        """The recorder's arguments for *url*'s certificate, as the player
        checks it (core/nerd.strict_tls_recorder). Through the bridge
        (*bridged*) ffmpeg reads the alias over plain http to the bridge,
        which makes the TLS connection itself with the stream's own check
        (core/net_bridge.Alias.trust: by the pin on that very connection
        where the source pins the host) - and refuses a TLS option it has no
        use for - so it takes none; mpv's apply to what else it opens (an
        HLS segment on another https host, through a tunnel): checked as the
        player checks it, and always on a stream to a pinned host
        (net_bridge.checks_pin), whose other hosts nothing else checks."""
        from . import net_bridge
        from .nerd import strict_tls_recorder
        if bridged and kind == "ffmpeg":
            return []
        return strict_tls_recorder(kind, url, src,
                                   pinned=bridged and net_bridge.checks_pin(src, url))

    def _source_of(self, j: dict) -> dict | None:
        """The source a recording was made from, as core/nerd.set_source
        keeps one (its options and kind) with its server (``_server``,
        make_client's form - where it is: core/net_bridge.policy_for), read
        again as it is now; the one playing when the job names none or it
        is gone."""
        from . import nerd
        pid = str(j.get("source") or "")
        if pid:
            try:
                from .stores import PlaylistStore
                pl = PlaylistStore(self.settings).get(pid)
            except Exception as e:
                log.debug("record: no source %s: %s", pid, e)
                pl = None
            if pl:
                return dict(pl.get("options") or {}, _kind=pl.get("kind") or "xtream",
                            _server=str(pl.get("server") or ""))
        return nerd.source()

    def _rtsp_options(self, j: dict, kind: str) -> list[str]:
        """The RTSP transport a SAT>IP source asks for, for a recording of
        one of its RTSP addresses (core/rtsp.py) - the source it was made
        from read again, as it is now; none for anything else."""
        from . import rtsp
        url = str(j.get("url") or "")
        if j.get("source_kind") not in rtsp.KINDS or not rtsp.is_rtsp(url):
            return []
        src: dict = {"_kind": j.get("source_kind")}
        pid = str(j.get("source") or "")
        if pid:
            try:
                from .stores import PlaylistStore
                pl = PlaylistStore(self.settings).get(pid)
            except Exception as e:
                log.debug("record: no source %s for its transport: %s", pid, e)
                pl = None
            if pl:
                src = dict(pl.get("options") or {}, _kind=pl.get("kind") or "xtream")
        return rtsp.ffmpeg_options(src, url) if kind == "ffmpeg" else rtsp.mpv_args(src, url)

    @staticmethod
    def _input_options(url: str) -> list[str]:
        """ffmpeg's HTTP input options for *url*.

        The same User-Agent the player sends: panels that accept the player
        refuse ffmpeg's own "Lavf", and a recording that started fine failed
        at once. Reconnects keep a live recording going over the dropped
        connections these panels hand out; not for an archive window, where
        a reconnect restarts the stretch from its beginning. Only options
        every ffmpeg in use knows - an unknown one fails the whole command.
        A local file takes none of them. No reconnect for an HLS playlist
        where this ffmpeg asks for a finished one for ever (ffmpeg_eof)."""
        from . import ffmpeg_eof             # only where ffmpeg is asked for
        if "://" not in url:
            return []
        opts = ["-user_agent", agent_fallback.agent(url, RECORD_UA)]
        path = url.split("?", 1)[0].lower()
        if url.lower().startswith("http") and not (
                "/timeshift/" in path or "timeshift.php" in path) and (
                ffmpeg_eof.program_reconnects(url, RecordingManager.ffmpeg())):
            opts += ["-reconnect", "1", "-reconnect_streamed", "1",
                     "-reconnect_delay_max", "5"]
        return opts

    @staticmethod
    def _stop_proc(j: dict) -> None:
        feed = j.pop("_feed", None)
        if feed is not None:
            feed.stop()             # the provider's connection first
        p = j.get("proc")
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()
        RecordingManager._let_go(j)

    #: How long the window's thread waits for a recorder told to stop: most
    #: end at once; one on a slow or sleeping disk ends by itself later.
    STOP_WAIT_S = 0.25

    def _stop_soon(self, j: dict) -> None:
        """Recording *j* stopped by the person: over at once when its
        recorder ends within STOP_WAIT_S, else as soon as it does - still
        recording until then, its provider connection closed already."""
        if j.get("_stopping"):
            return
        if self._ended_soon(j):
            self._stopped(j)
        else:
            self._stop_at_limit(j, "stopped", by_hand=True)

    def _stopped(self, j: dict) -> None:
        """Recording *j*, stopped by the person, has ended: what follows a
        recording that reached its time follows it too - its MP4, the
        command after it, its rule's retention, the adverts looked for."""
        j["status"], j["error"] = "done", ""
        if self._has_data(j.get("path") or ""):
            self._after(j)
        else:
            self._drop_empty(j.get("path"))
            j["status"], j["error"] = "failed", "no data captured"
        self.recording_stopped.emit(str(j.get("title") or ""), j["error"] or "stopped")

    def _ended_soon(self, j: dict) -> bool:
        """*j*'s connection closed and its recorder told to stop: whether it
        ended within STOP_WAIT_S - else _stop_at_limit sees it out."""
        feed, proc = j.get("_feed"), j.get("proc")
        if feed is not None:
            feed.stop()                 # the provider's connection first
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(self.STOP_WAIT_S)
            except subprocess.TimeoutExpired:
                return False
        self._stop_proc(j)              # it ended: nothing left to wait for
        return True

    def _stop_at_limit(self, j: dict, reason: str, by_hand: bool = False) -> None:
        """End the job without waiting for a slow writer on the Qt thread.
        Keep it claimed until the process has actually exited. *by_hand*:
        done then, as _stop_soon has it."""
        proc = j["proc"]
        feed = j.get("_feed")
        if feed is not None:
            feed.stop()
        proc.terminate()
        deadline = time.monotonic() + 5.0
        j["_stopping"] = True

        def check() -> None:
            if self._shut or j.get("status") != "recording" or j.get("proc") is not proc:
                return
            try:
                proc.wait(0)
            except subprocess.TimeoutExpired:
                if time.monotonic() >= deadline and not j.get("error"):
                    proc.kill()
                    j["error"] = "the recorder did not stop in time"
                QTimer.singleShot(100, check)
                return
            j.pop("_stopping", None)
            j.pop("_feed", None)
            self._let_go(j)
            if by_hand:
                self._stopped(j)
                self._claims_settle()
                self._save()
                self.jobs_changed.emit()
                return
            if getattr(getattr(feed, "ingest", None), "state", "") == "failed":
                j["error"] = self.STREAM_ENDED
            if not self._has_data(j.get("path") or ""):
                j["error"] = j.get("error") or "no data captured"
                self._drop_empty(j.get("path"))
            j["status"] = "failed" if j.get("error") else "done"
            if not j.get("error"):
                self._after(j)
            self.recording_stopped.emit(j["title"], j.get("error") or reason)
            self._claims_settle()
            self.jobs_changed.emit()

        check()

    def _max_bytes(self) -> int:
        """Size cap for recordings (0 = no cap). Session override wins."""
        if self.session_cap is not None:
            return self.session_cap
        val = number(self.settings.value("rec_max_value", 0), 0.0, lo=0, hi=1e9)
        mult = {"MB": 10**6, "GB": 10**9, "TB": 10**12}.get(
            str(self.settings.value("rec_max_unit", "GB")), 10**9)
        return int(val * mult) if val > 0 else 0

    def total_cap_bytes(self) -> int:
        """User's total size limit for the whole recordings folder
        (0 = unlimited)."""
        val = number(self.settings.value("rec_total_value", 0), 0.0, lo=0, hi=1e9)
        mult = {"MB": 10**6, "GB": 10**9, "TB": 10**12}.get(
            str(self.settings.value("rec_total_unit", "GB")), 10**9)
        return int(val * mult) if val > 0 else 0

    def folder_used_bytes(self) -> int:
        """Bytes currently occupied by recordings in the folder."""
        return sum(int(f.get("_size") or 0) for f in self.listing()[0])

    def total_cap_exceeded(self) -> bool:
        """True when a total cap is set and the folder already meets/exceeds
        it - a new recording should be refused."""
        cap = self.total_cap_bytes()
        return cap > 0 and self.folder_used_bytes() >= cap

    def _over_size_cap(self, j: dict, cap: int) -> bool:
        try:
            return (cap > 0 and bool(j.get("path"))
                    and os.path.exists(j["path"])
                    and os.path.getsize(j["path"]) >= cap)
        except OSError:
            return False

    @staticmethod
    def _disk_low(j: dict) -> bool:
        """Less than DISK_FLOOR left on the disk *j* is written to."""
        path = j.get("path")
        if not path:
            return False
        try:
            return shutil.disk_usage(os.path.dirname(path) or ".").free < DISK_FLOOR
        except OSError:
            return False

    def _limit_of(self, j: dict, cap: int) -> str:
        """Why a running recording must stop now: its size cap or a disk
        nearly full ("" for neither)."""
        if self._over_size_cap(j, cap):
            return "size limit reached"
        return DISK_FULL if self._disk_low(j) else ""

    def _deferring(self) -> bool:
        """(the server) A window runs, which records what comes due."""
        if self.defer is None:
            return False
        try:
            return bool(self.defer())
        except Exception as e:
            log.debug("record: whether a window runs not known: %s", e)
            return True                 # not known: the window's, as it would be

    def _takes(self, j: dict) -> bool:
        if self.takes is None:
            return True
        try:
            return bool(self.takes(j))
        except Exception as e:
            log.debug("record: whether to take a job not known: %s", e)
            return False

    def tick(self) -> None:
        if self._shut:
            return                      # closed: nothing starts any more
        now = time.time()
        cap = self._max_bytes()
        changed = self._share_tick()
        deferring = self._deferring()
        for j in self._in_turn(now):
            if j.get("_elsewhere"):
                continue                # the other recorder's (_share_look)
            if j["status"] == "recording":
                j.setdefault("_began", now)
            if j["status"] == "scheduled" and j.get("_asking") is not None:
                # Its address is being asked for.
                if time.monotonic() - j["_asking"] > self.ADDRESS_TIMEOUT_S:
                    self._no_address(j, "no answer in time")
                    self._claims_settle()
                    self._save()
                    changed = True
            elif j["status"] == "scheduled" and j["start"] <= now:
                if "_claim_state" not in j and (deferring or not self._takes(j)):
                    continue            # a window runs: it records what comes due
                if not self._claim(j):
                    changed = True      # the other recorder's, or over
                    continue
                if j.get("_retry_at") is not None and not j.get("_go_ahead"):
                    if (j["_retry_at"] > time.monotonic()
                            and (j.get("stop") is None or j["stop"] > now)):
                        continue        # its stream ended: tried again a moment later
                    j["_retry_at"] = None
                    j.pop("_held", None)    # held for room now, it is said as any is
                    j.pop("_held_why", None)
                if j.get("stop") is not None and j["stop"] <= now:
                    j["status"] = "failed"
                    if j.get("_retry_why"):
                        j.pop("_held", None)
                        j["error"] = j["_retry_why"]
                        log.info("record: %s - over, its stream never came back",
                                 for_log(j.get("title")))
                    elif j.pop("_held", None):
                        j["error"] = self.NO_ROOM
                        log.info("record: %s not started - %s", for_log(j.get("title")),
                                 self.NO_ROOM)
                    else:
                        j["error"] = "stop time passed before the app could start it"
                elif rec_target.archive_unavailable(j, now):
                    self._no_address(j, rec_target.ARCHIVE_UNAVAILABLE)
                elif self._gives_still(j):
                    continue            # the one it gave way to starts first
                else:
                    # One of a lower priority recording over a connection of
                    # its own may give it (core/rec_priority.py): no "waits
                    # for a connection" said meanwhile.
                    victim = self._victim_for(j)
                    was_held = bool(j.get("_held"))
                    if victim is not None:
                        j["_held"] = j["_yielding"] = True
                    way = self._way_in(j)
                    j.pop("_yielding", None)
                    if way == self.HOLD and victim is not None:
                        # Only when its going makes the room: the player, a
                        # device or a box's own recording may hold it too.
                        without = self._way_without(victim, j)
                        if without != self.OPEN:
                            victim = None
                            if without == self.RIDE:
                                way = without       # made one of what plays meanwhile
                            else:
                                if not was_held:
                                    j.pop("_held", None)
                                way = self._way_in(j)   # held as any other: said, asked
                    if way == self.HOLD and victim is not None:
                        self._yield(victim, j)
                    elif way == self.HOLD:
                        why = self._held_why(j)
                        if was_held:
                            if why != (j.get("_held_why") or ""):
                                self._set_held_why(j, why)
                                changed = True
                            continue        # still waiting: nothing new
                        j["_held"] = True
                        self._set_held_why(j, why)
                        log.info("record: %s waits for a free connection to the account%s",
                                 for_log(j.get("title")),
                                 " - a higher-priority recording uses it" if why else "")
                    elif way == self.RIDE:
                        j.pop("_held_why", None)    # the window made it one in the player
                    elif self.address_later(j):
                        j.pop("_held", None)
                        j.pop("_held_why", None)
                        self._ask_address(j)
                    else:
                        j.pop("_held", None)
                        j.pop("_held_why", None)
                        self._spawn(j)
                self._claims_settle()
                self._save()
                changed = True
            elif j["status"] == "recording" and j.get("inplayer"):
                why = self._limit_of(j, cap)
                rec = j.get("recorder")
                if getattr(rec, "error", "") or (
                        getattr(rec, "alive", None) is False
                        and getattr(rec, "stopping", None) is False
                        and (j.get("stop") is None or j["stop"] > now)):
                    if self._try_again(j, getattr(rec, "error", "") or self.BUFFER_ENDED):
                        changed = True
                    else:
                        self.finish_inplayer(j["id"], "the buffer ended")
                elif j.get("stop") is not None and j["stop"] <= now:
                    self.finish_inplayer(j["id"], "finished")
                elif why:
                    self.finish_inplayer(j["id"], why)
            elif j["status"] == "recording" and j.get("recorder") is not None:
                # From the rewind buffer, in the background.
                rec = j["recorder"]
                why = self._limit_of(j, cap)
                if j.get("stop") is not None and j["stop"] <= now:
                    self._finish_buffer(j, "finished")
                    changed = True
                elif why:
                    self._finish_buffer(j, why)
                    changed = True
                elif not rec.alive and bool(getattr(rec, "classic", "")) and not j.get("_classic"):
                    # What the server's buffer could not read (an HLS
                    # playlist after all): the recorder reads it itself,
                    # through the app's bridge under an alias.
                    log.info("record: %s - %s; the recorder reads it itself, through the "
                             "app's bridge", for_log(j.get("title")), rec.classic)
                    self._drop_empty(j.get("path"))
                    j.update(_classic=True, recorder=None)
                    j.pop("background", None)
                    self._spawn(j)
                    changed = True
                elif not rec.alive:
                    # Its buffer went (the app's buffer turned off, ...).
                    if not self._try_again(j, getattr(rec, "error", "") or self.BUFFER_ENDED):
                        self._finish_buffer(j, "the buffer ended")
                    changed = True
            elif j["status"] == "recording":
                if j.get("_stopping"):
                    continue
                rc = j["proc"].poll() if j.get("proc") else 0
                why = self._limit_of(j, cap)
                ended = j.get("stop") is not None and j["stop"] <= now
                if rc is None and (ended or why):
                    self._stop_at_limit(j, why or "finished")
                elif rc is not None:
                    feed = j.get("_feed")
                    if feed is not None and feed.alive:
                        feed.stop()
                        continue        # its last word is still on its way
                    j.pop("_feed", None)
                    self._let_go(j)
                    if not ended and not why and self._own_gave_up(j, rc):
                        changed = True
                        continue
                    if (not ended and not why and feed is not None and feed.classic
                            and not j.get("_classic")):
                        # An HLS playlist after all, or a certificate the
                        # app cannot check: the recorder reads it itself,
                        # through the bridge under an alias.
                        log.info("record: %s - %s; the recorder reads it itself, through "
                                 "the app's bridge", for_log(j.get("title")), feed.classic)
                        self._drop_empty(j.get("path"))
                        j["_classic"] = True
                        self._spawn(j)
                        changed = True
                        continue
                    failed = getattr(getattr(feed, "ingest", None), "state", "") == "failed"
                    said = int(getattr(j.get("proc"), "reason", 0) or 0)
                    code = f"{PLAYER_SAID}{said}" if said else f"recorder exited early (code {rc})"
                    if ((failed or rc != 0 and feed is None) and not ended and not why
                            and self._try_again(j, self.STREAM_ENDED if failed else code)):
                        changed = True
                        continue
                    ok = rc == 0 and not failed and self._has_data(j.get("path") or "")
                    j["status"] = "done" if ok else "failed"
                    if ok:
                        self._after(j)
                    else:
                        self._drop_empty(j.get("path"))
                        j["error"] = self.STREAM_ENDED if failed else code
                    self.recording_stopped.emit(
                        j["title"], "finished" if ok
                        else "recorder stopped unexpectedly")
                    changed = True
        self._claims_settle()
        self._note_carried()
        if changed:
            self.jobs_changed.emit()

    # -- priority (core/rec_priority.py) ----------------------------------------------------

    def _in_turn(self, now: float) -> list[dict]:
        """The jobs as a tick takes them: those due to start, the higher
        priority first; equal ones, and every other job, as listed."""
        from . import rec_priority
        return rec_priority.in_turn(self.jobs, lambda j: (
            j.get("status") == "scheduled" and not j.get("_elsewhere")
            and j.get("_asking") is None and _a_time(j.get("start")) and j["start"] <= now))

    def _victim_for(self, j: dict) -> dict | None:
        from . import rec_priority
        if rec_target.guarded(j):
            return None
        return rec_priority.victim([v for v in self.jobs if not v.get("_stopping")
                                    and not rec_target.is_archive(v)], j)

    def _held_why(self, j: dict) -> str:
        """Why held job *j* waits, beside room: a higher-priority recording
        of its source records now (rec_priority.HELD), else ""."""
        from . import rec_priority
        return rec_priority.HELD if rec_priority.outranked(self.jobs, j) else ""

    @staticmethod
    def _set_held_why(j: dict, why: str) -> None:
        if why:
            j["_held_why"] = why
        else:
            j.pop("_held_why", None)

    #: How long a recording that gave way lets the higher one start first.
    GIVE_S = 60.0

    def _gives_still(self, j: dict) -> bool:
        """Whether *j*, which gave its connection to one of a higher
        priority (_yield), still waits for that one to start: while it is
        due and has not begun, for GIVE_S at most - else *j* would take the
        room back first (the server: by riding the buffer its own connection
        still fills for a moment)."""
        given = j.get("_gave_to")
        if not isinstance(given, tuple):
            return False
        by = next((k for k in self.jobs if k.get("id") == given[0]), None)
        if (by is not None and by.get("status") == "scheduled" and not by.get("_elsewhere")
                and 0 <= time.monotonic() - given[1] < self.GIVE_S):
            return True
        j.pop("_gave_to", None)
        return False

    def _way_without(self, v: dict, j: dict) -> str:
        """How *j*, due and held, would start were recording *v* not there
        (may_open asked with *v* marked ``_giving``, which those who count
        leave out, and *j* ``_yielding``: nothing said, nothing stopped):
        OPEN - *v*'s going makes the room -, RIDE - made one of what plays
        meanwhile -, else HOLD: *v* is not stopped for nothing. HOLD too
        when nobody can say."""
        if self.may_open is None:
            return self.HOLD
        v["_giving"] = j["_yielding"] = True
        try:
            way = self.may_open(j)
        except Exception as e:
            log.debug("record: the room without a lower-priority recording not counted: %s", e)
            way = self.HOLD
        finally:
            v.pop("_giving", None)
            j.pop("_yielding", None)
            j.pop("_opening", None)     # asked, not opened: the next tick counts it
        if way == self.RIDE:
            return self.RIDE if j.get("status") == "recording" else self.HOLD
        return self.OPEN if way == self.OPEN else self.HOLD

    #: Why a recording stopped to give its connection to one of a higher
    #: priority (recording_stopped's reason).
    YIELDED = "a higher-priority recording took the connection"

    def _yield(self, v: dict, by: dict) -> None:
        """Recording *v* gives its connection to *by*, of a higher priority,
        due and held: its connection here ends now and what it recorded
        stays a recording of its own (done, its MP4 and the rest as any);
        *v* goes back on the list held, with where it left off (CARRY), and
        records the rest into a recording of its own once there is room -
        before its stop, or not at all. Never raises."""
        from . import rec_priority
        try:
            at = time.time()
            path = str(v.get("path") or "")
            part = dict(v)
            part["id"] = uuid.uuid4().hex[:10]
            for key in ("_claim_state", "_claim_info", self.CARRY, "_carry_noted"):
                part.pop(key, None)
            self.jobs.append(part)
            if part.get("recorder") is not None:
                self._finish_buffer(part, self.YIELDED)     # stopped; its _after follows
            elif self._ended_soon(part):
                part["status"] = "done"
                self.recording_stopped.emit(str(part.get("title") or ""), self.YIELDED)
                self._after(part)
            else:
                self._stop_at_limit(part, self.YIELDED)     # done once its recorder ended
            if path:
                self._note(path, self._words("rec_priority_note", time=_clock(at)))
            for key in ("proc", "recorder", "inplayer", "background", "_feed", "_own",
                        "_since", "_alias", "_listed", "_reader", "_classic", "_go_ahead",
                        "_after_ran", "_carry_noted", "_opening"):
                # _opening: the server counts a scheduled job that has it
                # as a connection being opened - this one's just ended.
                v.pop(key, None)
            v.update(status="scheduled", path="", error="", proc=None, _held=True,
                     _held_why=rec_priority.HELD, edited=at)
            v[self.CARRY] = {"at": at, "part": os.path.basename(path)[:255], "priority": True}
            v["_gave_to"] = (by.get("id"), time.monotonic())
            log.info("record: %s stopped for %s, of a higher priority - what it recorded is "
                     "kept; the rest waits for a free connection", for_log(v.get("title")),
                     for_log(by.get("title")))
        except Exception:               # never out of the tick
            log.warning("record: a recording did not give way to one of a higher priority",
                        exc_info=True)
            return
        # Its connection lets go a moment later: then the higher one asks again.
        QTimer.singleShot(1000, self.tick)

    #: Why a recording ended before its time, its provider's doing: the
    #: stream (its connection given up on after its tries), the buffer it
    #: read, and - held meanwhile - what its row says (recording_stopped's
    #: reason the first time too).
    STREAM_ENDED = "the stream ended unexpectedly"
    BUFFER_ENDED = "the buffer ended unexpectedly"
    RETRYING = "retry"
    #: Seconds until a recording whose stream ended is tried again, longer
    #: each time in a row; one that then recorded for RETRY_GOOD_S begins
    #: anew. Never within RETRY_LEAST_S of its stop.
    RETRY_S = (5.0, 15.0, 30.0, 60.0, 120.0)
    RETRY_GOOD_S = 60.0
    RETRY_LEAST_S = 20.0

    def _try_again(self, j: dict, why: str) -> bool:
        """Recording *j* lost its stream (*why*) with time left to its stop:
        its provider is busy, restarting or dropped it. What it recorded
        stays a recording of its own (as _yield's part), and it goes back on
        the list to be tried again a moment later (RETRY_S) until its stop -
        each time through may_open as any that comes due, so never over the
        one connection. One without a stop goes on once after the rewind
        buffer it read ended, over a connection of its own. False where it
        ends as it did: an archive's, one of what plays privately, a file
        that could not be written, no time left. Never raises."""
        try:
            now = time.time()
            stop = j.get("stop")
            rec = j.get("recorder")
            if (self._shut or rec_target.is_archive(j) or j.get("_private")
                    or not (j.get("url") or self.address_later(j))
                    or (stop is None and rec is None)
                    or (stop is not None and stop - now < self.RETRY_LEAST_S)):
                return False
            if rec is not None and why not in (self.BUFFER_ENDED, "no data captured") \
                    and not why.startswith("the provider sent "):
                return False            # its file could not be written: a try changes nothing
            path = str(j.get("path") or "")
            tries = int(j.get("_tries") or 0)
            if now - float(j.get("_began") or now) >= self.RETRY_GOOD_S:
                tries = 0
            feed = j.pop("_feed", None)
            if feed is not None:
                feed.stop()
            # A buffer's writer still at its last bytes: its own ending
            # (_finish_buffer) waits for them.
            writing = rec is not None and getattr(rec, "alive", False) is True
            self._let_go(j)
            kept = writing or self._has_data(path)
            if kept:
                part = dict(j)
                part["id"] = uuid.uuid4().hex[:10]
                for key in ("_claim_state", "_claim_info", self.CARRY, "_carry_noted",
                            "inplayer", "_retry_at", "_retry_why", "_tries"):
                    part.pop(key, None)
                part.update(status="done", error="", proc=None,
                            recorder=rec if writing else None)
                self.jobs.append(part)
                if writing:
                    self._finish_buffer(part, self.RETRYING)
                else:
                    self._after(part)
            else:
                self._drop_empty(path)
            for key in ("proc", "recorder", "inplayer", "background", "_own", "_since",
                        "_alias", "_listed", "_reader", "_classic", "_go_ahead", "_after_ran",
                        "_carry_noted", "_opening", "_win_now", "_began"):
                j.pop(key, None)
            if "_way_made" not in j:
                j.pop("_wins_at", None) # an old deadline stops nothing: asked anew
            wait = self.RETRY_S[min(tries, len(self.RETRY_S) - 1)]
            j.update(status="scheduled", path="", error="", proc=None, _held=True,
                     _held_why=self.RETRYING, edited=now, _tries=tries + 1, _retry_why=why,
                     _retry_at=time.monotonic() + wait)
            if kept:
                j[self.CARRY] = {"at": now, "part": os.path.basename(path)[:255], "drop": True}
            log.info("record: %s - %s; tried again in %.0f s%s", for_log(j.get("title")), why,
                     wait, " - what it recorded is kept" if kept else "")
            if tries == 0 and not writing:
                self.recording_stopped.emit(str(j.get("title") or ""), self.RETRYING)
            QTimer.singleShot(int(wait * 1000) + 100, self.tick)
            return True
        except Exception:               # never out of the tick
            log.warning("record: a recording that lost its stream not tried again", exc_info=True)
            return False

    def shutdown(self, carry: Any = ()) -> None:
        """The app closes: every recording ends. The command after a
        recording runs for them in after_shutdown(), once the player has
        let go of its file - their usual check, 1.5 s later, never comes.

        *carry*: the ids of scheduled recordings recording here that a
        `dopeiptv --server` running now carries on (core/rec_close.py chose
        them): each one's connection here ends now, what it recorded stays
        a recording of its own, and the job goes back on the list with where
        it left off (CARRY) - its claim held until let_go_carried(), once
        nothing of the window's reads the stream. One that cannot be carried
        ends as before."""
        self._shut = True
        self._timer.stop()
        if self._wake_timer is not None:
            self._wake_timer.stop()
        self._wake_at_close()
        self._ended_on_quit = [j for j in self.jobs
                               if j["status"] == "recording" or j.get("_ending")]
        # MP4s being written are ended: each keeps its .ts and is done at
        # the next start (rec_mp4's journal), as is any due from now on.
        self._closing = True
        if self._comskip is not None:
            self._comskip.stop()        # what it looks through now is left without marks
        stopped = rec_mp4.stop_all()
        if stopped:
            log.info("recording: %d MP4(s) left for the next start", stopped)
        self._carry_on({str(c) for c in (carry or ())})
        self.finish_all_inplayer("app closed")
        for j in self.jobs:
            if j.get("_elsewhere"):
                continue                # the other recorder's: it goes on
            if j["status"] == "scheduled" and not self._to_list(j):
                j["status"], j["error"] = "cancelled", "app closed"
            if j["status"] == "recording" and j.get("recorder") is not None:
                j["recorder"].stop()
                j["status"] = "done"
            elif j["status"] == "recording" and not j.get("inplayer"):
                self._stop_proc(j)
                j["status"] = "done"
        self._claims_settle()
        self._save(final=True)          # no tick comes after it
        self._share_end()

    def _share_end(self) -> None:
        """Closing: a job still waiting here let go for the other recorder
        (a `dopeiptv --server` records it as it comes due), every lock let
        go - this recorder no longer runs - but a carried one's, held until
        let_go_carried()."""
        if self.claims is None:
            return
        for j in self.jobs:
            if j.get("status") == "scheduled" and "_claim_state" in j \
                    and not j.get("_carrying"):
                try:
                    self.claims.free(j["id"])
                except Exception as e:
                    log.debug("record: a claim not let go: %s", e)
                j.pop("_claim_state", None)
        try:
            self.claims.let_go_all(keep=self._carried)
        except Exception as e:
            log.debug("record: the claims not let go: %s", e)

    # -- carried on by the server (core/rec_close.py) -----------------------------------

    def _carry_on(self, ids: set[str]) -> None:
        """(shutdown) Each recording of *ids* ended here for the server to
        carry on: its connection - its recorder, the player's stream it
        rides, its own ffmpeg or mpv - ends now; what it recorded is a
        recording of its own, done, its info saying where the rest is; the
        job scheduled again with CARRY, its claim held. One that cannot be
        ended so is left to end as before."""
        if not ids or self.claims is None or self._no_claims:
            return
        for j in list(self.jobs):
            if (str(j.get("id")) not in ids or j.get("status") != "recording"
                    or j.get("_elsewhere") or "_claim_state" not in j or rec_target.is_archive(j)):
                continue
            try:
                part = self._hand_over(j)
            except Exception as e:      # ended as before, then
                log.warning("record: %s not carried on by the server (%s) - it stops "
                            "as the window closes", for_log(j.get("title")), e)
                continue
            self._ended_on_quit = [part if k is j else k for k in self._ended_on_quit]
            self._carried.append(str(j["id"]))

    def _hand_over(self, j: dict) -> dict:
        """Job *j*'s connection here ended, its part kept: the part, done,
        for after_shutdown(); *j* scheduled again with CARRY."""
        rec = j.get("recorder")
        if rec is not None:
            rec.stop()                  # from the rewind buffer
        elif j.get("inplayer"):
            if self.stop_inplayer_cb is not None:
                self.stop_inplayer_cb()     # the player's own stream, recorded
        else:
            self._stop_proc(j)          # its own connection, closed now
        at = time.time()
        path = str(j.get("path") or "")
        part = {**j, "status": "done"}
        if path:
            self._note(path, self._words("rec_carried_note", time=_clock(at)))
        for key in ("proc", "recorder", "inplayer", "background", "_feed", "_own", "_since",
                    "_alias", "_listed", "_reader", "_classic", "_go_ahead", "_held",
                    "_after_ran"):
            j.pop(key, None)
        j.update(status="scheduled", path="", error="", proc=None, _carrying=True, edited=at)
        j[self.CARRY] = {"at": at, "part": os.path.basename(path)[:255]}
        log.info("record: %s - carried on by the server (dopeiptv --server) as the window "
                 "closes: its connection here ended, the rest goes into a recording of its "
                 "own", for_log(j.get("title")))
        return part

    def let_go_carried(self) -> None:
        """(the window's closing, last) What the server carries on let go:
        each carried recording's claim given up - the server takes it at its
        next look and opens its own connection, the window's ended by now -
        and every lock left held for them. Never raises."""
        ids, self._carried = self._carried, []
        if self.claims is None:
            return
        for jid in ids:
            try:
                self.claims.free(jid)
            except Exception as e:
                log.warning("record: a carried recording's claim not let go (%s) - the "
                            "server takes it once this process has ended", e)
        try:
            self.claims.let_go_all()
        except Exception as e:
            log.debug("record: the claims not let go: %s", e)

    @classmethod
    def carried_from(cls, j: dict) -> float | None:
        """When the recorder before stopped, for a job carried on to this
        one (CARRY) - within the job's own times - else None."""
        carry = j.get(cls.CARRY)
        if not isinstance(carry, dict):
            return None
        at = number(carry.get("at"))
        start, stop = number(j.get("start")), number(j.get("stop"))
        if at is None or start is None or at < start or (stop is not None and at > stop):
            return None
        return float(at)

    def resumes_at(self, j: dict) -> float | None:
        """Where a recording of *j*, due now, begins in a rewind buffer that
        holds the past: where the window left off for one carried on, else
        its start (None: none known)."""
        at = self.carried_from(j)
        if at is not None:
            return at
        start = number(j.get("start"))
        return float(start) if start else None

    def _note_carried(self) -> None:
        """(each tick) A carried job recording here now: its info says it
        goes on from where the window left off - once."""
        for j in self.jobs:
            if (j.get("status") != "recording" or j.get("_elsewhere")
                    or j.get("_carry_noted") or not j.get("path")):
                continue
            at = self.carried_from(j)
            if at is None:
                continue
            j["_carry_noted"] = True
            part = str((j.get(self.CARRY) or {}).get("part") or "")
            part = "".join(c for c in os.path.basename(part.replace("\\", "/"))
                           if c >= " ")[:255]
            cut = (j.get(self.CARRY) or {}).get("cut") is True
            yielded = (j.get(self.CARRY) or {}).get("priority") is True
            dropped = (j.get(self.CARRY) or {}).get("drop") is True
            key = ("rec_drop_note" if dropped else "rec_crash_note" if cut else "rec_priority_rest_note" if yielded
                   else "rec_carry_note")
            self._note(str(j["path"]), self._words(key, time=_clock(at), part=part or "?"))

    def _note(self, path: str, text: str) -> None:
        """*text* added to recording *path*'s description (its sidecar)."""
        try:
            info = self.read_info(path)
            desc = str(info.get("description") or "").strip()
            self.write_info(path, str(info.get("title") or ""),
                            f"{desc}\n\n{text}" if desc else text)
        except Exception as e:          # never in a recording's way
            log.debug("record: a recording's info not written: %s", e)

    @staticmethod
    def _words(key: str, **kw: Any) -> str:
        """The app's words for *key* (the window's language; a server's its
        settings' - headless.py sets it)."""
        try:
            from ..i18n import tr
            return tr(key, **kw)
        except Exception:
            return key

    #: How long the app's closing waits, in all, for the rewind buffer's
    #: recordings to write their last bytes before their command runs.
    QUIT_WAIT = 1.0

    def after_shutdown(self) -> None:
        """The command after a recording, for each one the closing ended
        and that holds data (started on its own, as always: the app does
        not wait for it). A buffer's recording still writing after
        QUIT_WAIT is left without it rather than hold the closing up."""
        ended, self._ended_on_quit = self._ended_on_quit, []
        deadline = time.monotonic() + self.QUIT_WAIT
        for j in ended:
            j.pop("_ending", None)
            rec = j.get("recorder")
            if rec is not None:
                rec.join(max(0.0, deadline - time.monotonic()))
                if rec.alive:
                    continue
            try:
                self._after(j)
            except Exception as e:      # never in the way of closing
                log.warning("recording: the command after it failed: %s", e)
