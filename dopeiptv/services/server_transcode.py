"""A file of the home server's library played on a device (services/
server_library.py; docs/design/server-api.md, section 19.3): as it is when
the device plays it so, else made into HLS here - its picture and sound
copied into it where the device plays them (``REMUX``), else converted to
H.264 and AAC, AC-3 or E-AC-3 (``CONVERT``). No Qt.

**What the device plays.** It says so in words of its own (``can``: the
containers, picture and sound formats it plays - ``WORDS``; anything else
ignored, at most ``CAN_MAX``); none said, it plays anything (mpv), and the
file goes as it is, nothing asked of it. Otherwise ffmpeg - the app's own,
core/recording.RecordingManager.ffmpeg - is asked once what the file holds
(``probe``: its stderr read no further than ``PROBE_MAX``, within
``PROBE_TIMEOUT_S``; kept by path, size and time, ``PROBES_KEPT``), and
``plan`` decides.

**A play.** One per device - a new one ends the one before -, named by an id
of 80 bits and opened by a key of 128 bits (both from ``secrets``; the key
kept only as its SHA-256, compared in constant time, in the path - an HLS
player resolves its segments against the playlist's address and drops a
query -, never logged), good for that play alone while its device is paired
and the file still shared with it. It ends ``IDLE_S`` after its last read
(a device that pauses renews it), when the device ends it, or with the
server.

**Making HLS.** ffmpeg started with an argument list, never a shell; it
reads the file alone (``-protocol_whitelist file``, ``file:`` before the
path, so no name reads as an option) and writes fMP4 segments of
``SEGMENT_S`` seconds and an EVENT playlist into a folder of the play's own
- 0700 in the app's cache, ``FOLDER``, swept of what a crash left at start -,
removed with the play. The playlist is waited for up to ``FIRST_WAIT_S``
while ffmpeg starts, and past that - ffmpeg still at work - its device is
told to ask again (``STARTS``: a 503 ``starting`` with Retry-After
``STARTING_RETRY_S``), so a slow computer is not taken for a missing file;
a segment not made yet is not waited for. The server limits simultaneous
conversions and remuxes separately (a 503 with Retry-After beyond). One stopped
when the disk there has less than ``DISK_FLOOR`` free. ``start`` begins it
that many seconds in (a resume point, a seek past what is made); a device
seeks within what is made.

**Subtitles** (services/server_subtitles.py): the play's text subtitles -
the files beside it, and in HLS the tracks inside it, read by an ffmpeg of
their own beside the one making HLS (``_extract``) -, and where a copied
picture really begins (``begins``: the key frame at or before ``start``,
found with the same seek before the play starts, ``_keyframe``).

**Fed plays** (``begin_fed``; the web player's, services/web_play.py): HLS
made of a stream handed to ffmpeg on its input - a live channel's MPEG-TS
read from a session of services/server_sessions.py, the one connection to
the provider, or a provider's film read the same way -, never an address
in its arguments: ``fed_args`` reads ``pipe:0`` alone (``-protocol_whitelist
pipe``). A live one is a sliding playlist of ``LIVE_LIST`` segments of
``LIVE_SEGMENT_S``; every fed one also writes ``master.m3u8``, which names
the codecs a browser's Media Source Extensions ask about. Its picture is
copied when it is H.264 and converted to H.264 otherwise, its sound always
AAC (what every browser plays). ``begin_held`` is a play without HLS: what
it reads is held elsewhere (a provider's film a browser plays as it is),
ended with it.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import shutil
import stat
import subprocess
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable

from ..core.log import log

CONTAINERS = ("mp4", "mov", "mkv", "webm", "ts", "avi")
VIDEO = ("h264", "hevc", "vp9", "av1", "mpeg2", "mpeg4", "vc1")
AUDIO = ("aac", "ac3", "eac3", "mp3", "opus", "flac", "alac", "dts", "truehd", "vorbis", "pcm")
WORDS = frozenset(CONTAINERS + VIDEO + AUDIO)
CAN_MAX = 40
#: What fMP4 HLS carries as it is: the rest is converted.
HLS_VIDEO = ("h264", "hevc")
HLS_AUDIO = ("aac", "ac3", "eac3")

FILE, REMUX, CONVERT = "file", "remux", "convert"
PROBE_TIMEOUT_S = 20.0
PROBE_MAX = 256 * 1024
PROBES_KEPT = 500
SEGMENT_S = 6
IDLE_S = 120.0
FIRST_WAIT_S = 5.0
#: What a device is told to ask for again while ffmpeg starts, and in how long.
STARTS = ("index.m3u8", "init.mp4")
STARTING_RETRY_S = 2
K_CONVERT = "nerd_server_library_convert"
K_REMUX = "nerd_server_library_remux"
DEFAULTS = {K_CONVERT: 1, K_REMUX: 2}
MAX_JOBS = 16
DISK_FLOOR = 2 * 1024 ** 3
LOOK_S = 2.0
START_MAX = 48 * 3600.0
FOLDER = "server-library-hls"
#: The files of a play's HLS a device may ask for.
NAMES = re.compile(r"index\.m3u8|master\.m3u8|init\.mp4|seg\d{5}\.m4s")
TYPES = {"index.m3u8": "application/vnd.apple.mpegurl",
         "master.m3u8": "application/vnd.apple.mpegurl", "init.mp4": "video/mp4"}
#: A live fed play's segments and how many its playlist keeps.
LIVE_SEGMENT_S = 4
LIVE_LIST = 6
SEGMENT_TYPE = "video/iso.segment"
_ID = re.compile(r"p_[0-9a-f]{20}")
_KEY = re.compile(r"[A-Za-z0-9_-]{22}")
_HEAD = re.compile(r"head-[0-9a-f]{16}")

_VIDEO_NAMES = {"h264": "h264", "hevc": "hevc", "h265": "hevc", "vp9": "vp9", "av1": "av1",
                "mpeg2video": "mpeg2", "mpeg1video": "mpeg2", "mpeg4": "mpeg4",
                "msmpeg4v3": "mpeg4", "msmpeg4v2": "mpeg4", "vc1": "vc1", "wmv3": "vc1"}
_AUDIO_NAMES = {"aac": "aac", "ac3": "ac3", "eac3": "eac3", "mp3": "mp3", "opus": "opus",
                "flac": "flac", "alac": "alac", "dts": "dts", "truehd": "truehd",
                "vorbis": "vorbis"}
_INPUT = re.compile(r"^Input #0, ([\w,]{1,200}), from", re.M)
_DURATION = re.compile(r"Duration: (\d{1,3}):(\d\d):(\d\d(?:\.\d{1,6})?)")
_STREAM = re.compile(r"^[ \t]*Stream #0:\d{1,3}\S{0,40}: (Video|Audio): ([0-9a-z_]{1,40})([^\n]{0,400})$",
                     re.M)
_SIZE = re.compile(r"\b(\d{2,5})x(\d{2,5})\b")
_CHANNELS = re.compile(r"\b(mono|stereo|5\.1|7\.1|(\d{1,2}) channels)\b")


def _api_error(status: int, code: str, message: str, **more: Any) -> Exception:
    from .server_api import ApiError
    return ApiError(status, code, message, **more)


# -- what a file holds, what a device plays -------------------------------------------------

@dataclass(frozen=True)
class Media:
    """What ffmpeg said a file holds: its container's words, its first
    picture's and sound's format (a word of VIDEO / AUDIO, or ``other:`` and
    ffmpeg's name), the sound's channels, its length, its picture's size."""
    containers: frozenset[str] = frozenset()
    video: str = ""
    audio: str = ""
    channels: int = 0
    duration: float | None = None
    width: int = 0
    height: int = 0
    subtitles: tuple[Any, ...] = ()


def _channels(text: str) -> int:
    m = _CHANNELS.search(text)
    if m is None:
        return 0
    word = m.group(1)
    return {"mono": 1, "stereo": 2, "5.1": 6, "7.1": 8}.get(word) or int(m.group(2) or 0)


def parse_probe(text: str) -> Media:
    """ffmpeg's words of a file (``ffmpeg -i``'s stderr) as a Media; an
    attached picture (a poster in the file) is no picture."""
    text = (text or "")[:PROBE_MAX]
    m = _INPUT.search(text)
    names = set((m.group(1) if m else "").split(","))
    video = audio = ""
    channels = width = height = 0
    for kind, codec, rest in _STREAM.findall(text):
        if kind == "Video" and not video and "attached pic" not in rest:
            video = _VIDEO_NAMES.get(codec, "other:" + codec)
            size = _SIZE.search(rest)
            if size:
                width, height = int(size.group(1)), int(size.group(2))
        elif kind == "Audio" and not audio:
            audio = ("pcm" if codec.startswith("pcm_")
                     else _AUDIO_NAMES.get(codec, "other:" + codec))
            channels = _channels(rest)
    containers: set[str] = set()
    if names & {"mp4", "mov"}:
        containers |= {"mp4", "mov"}
    if "matroska" in names:
        containers.add("mkv")
        if "webm" in names and video in ("", "vp9", "av1") and audio in ("", "opus", "vorbis"):
            containers.add("webm")
    if "mpegts" in names:
        containers.add("ts")
    if "avi" in names:
        containers.add("avi")
    d = _DURATION.search(text)
    duration = (int(d.group(1)) * 3600 + int(d.group(2)) * 60 + float(d.group(3))) if d else None
    from . import server_subtitles
    return Media(frozenset(containers), video, audio, channels, duration, width, height,
                 server_subtitles.inside_of(text))


def can_of(value: Any) -> frozenset[str]:
    """What a device says it plays, read as from outside: a list of words,
    each of WORDS (others left out), at most CAN_MAX."""
    if not isinstance(value, list) or len(value) > CAN_MAX:
        return frozenset()
    return frozenset(w.lower() for w in value
                     if isinstance(w, str) and len(w) <= 12 and w.lower() in WORDS)


@dataclass(frozen=True)
class Plan:
    """How a file goes to a device: ``how`` (FILE, REMUX, CONVERT); for HLS
    the picture ("copy", "h264", or "" for none) and the sound ("copy",
    "aac", "ac3", "eac3", or "")."""
    how: str
    video: str = ""
    audio: str = ""


class CannotPlay(Exception):
    """Nothing the device plays can be made of the file."""


def plan(media: Media, can: frozenset[str]) -> Plan:
    """How *media* goes to a device that plays *can*: as it is when it plays
    its container, picture and sound; else HLS with what it plays copied and
    the rest converted; CannotPlay when even that has nothing it plays."""
    if not can:
        return Plan(FILE)
    if not media.video and not media.audio:
        raise CannotPlay("neither picture nor sound")
    picture_ok = not media.video or media.video in can
    sound_ok = not media.audio or media.audio in can
    if media.containers & can and picture_ok and sound_ok:
        return Plan(FILE)
    if not media.video:
        video = ""
    elif media.video in can and media.video in HLS_VIDEO:
        video = "copy"
    elif "h264" in can:
        video = "h264"
    else:
        raise CannotPlay("no picture format the device plays")
    if not media.audio:
        audio = ""
    elif media.audio in can and media.audio in HLS_AUDIO:
        audio = "copy"
    elif media.channels > 2 and "eac3" in can:
        audio = "eac3"
    elif media.channels > 2 and "ac3" in can:
        audio = "ac3"
    elif "aac" in can:
        audio = "aac"
    elif "eac3" in can:
        audio = "eac3"
    elif "ac3" in can:
        audio = "ac3"
    else:
        raise CannotPlay("no sound format the device plays")
    return Plan(CONVERT if video == "h264" else REMUX, video, audio)


def hls_args(ffmpeg: str, path: str, folder: str, p: Plan, media: Media, start: float = 0.0,
             encoder: str = "libx264") -> list[str]:
    """ffmpeg's command making HLS of *path* into *folder* as *p* says, from
    *start* seconds in: the file alone read (``file:`` before its path, no
    other protocol), the first picture that is no attached picture and the
    first sound, fMP4 segments of SEGMENT_S, an EVENT playlist."""
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
           "-protocol_whitelist", "file"]
    if start > 0:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", "file:" + path]
    if p.video:
        cmd += ["-map", "0:V:0"]
    if p.audio:
        cmd += ["-map", "0:a:0"]
    cmd += ["-sn", "-dn"]
    if p.video == "copy":
        cmd += ["-c:v", "copy"]
        if media.video == "hevc":
            cmd += ["-tag:v", "hvc1"]       # the tag Apple's players need
    elif p.video == "h264":
        if encoder == "h264_videotoolbox":
            cmd += ["-c:v", encoder, "-b:v", "8M", "-maxrate", "10M"]
        else:
            cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-profile:v", "high"]
        cmd += ["-pix_fmt", "yuv420p", "-vf", "scale='min(1920,iw)':-2",
                "-force_key_frames", f"expr:gte(t,n_forced*{SEGMENT_S})"]
    if p.audio == "copy":
        cmd += ["-c:a", "copy"]
    elif p.audio == "aac":
        cmd += ["-c:a", "aac", "-ac", "2", "-b:a", "192k"]
    elif p.audio in ("ac3", "eac3"):
        cmd += ["-c:a", p.audio, "-b:a", "640k"]
        if media.channels > 6:
            cmd += ["-ac", "6"]
    cmd += ["-max_muxing_queue_size", "9999", "-f", "hls", "-hls_time", str(SEGMENT_S),
            "-hls_list_size", "0", "-hls_playlist_type", "event",
            "-hls_segment_type", "fmp4", "-hls_fmp4_init_filename", "init.mp4",
            "-hls_flags", "independent_segments+temp_file",
            "-hls_segment_filename", os.path.join(folder, "seg%05d.m4s"),
            os.path.join(folder, "index.m3u8")]
    return cmd


def fed_args(ffmpeg: str, folder: str, p: Plan, live: bool,
             encoder: str = "libx264", fmt: str = "mpegts") -> list[str]:
    """ffmpeg's command making HLS of the stream on its input into *folder*
    as *p* says (the module's "Fed plays"): MPEG-TS from ``pipe:0`` and no
    other protocol; the picture copied or made H.264, the sound AAC in
    stereo; fMP4 segments, ``master.m3u8`` beside the playlist; *live* a
    sliding playlist, else an EVENT one from the start. *fmt* the input's
    format, "" for ffmpeg to tell it (a film's own container)."""
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-protocol_whitelist", "pipe"]
    if fmt:
        cmd += ["-f", fmt]
    cmd += ["-i", "pipe:0"]
    if p.video:
        cmd += ["-map", "0:V:0"]
    if p.audio:
        cmd += ["-map", "0:a:0"]
    cmd += ["-sn", "-dn"]
    seg = LIVE_SEGMENT_S if live else SEGMENT_S
    if p.video == "copy":
        cmd += ["-c:v", "copy"]
    elif p.video == "h264":
        if encoder == "h264_videotoolbox":
            cmd += ["-c:v", encoder, "-b:v", "6M", "-maxrate", "8M"]
        else:
            cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-profile:v", "high"]
        cmd += ["-pix_fmt", "yuv420p", "-vf", "scale='min(1920,iw)':-2",
                "-force_key_frames", f"expr:gte(t,n_forced*{seg})"]
    if p.audio:
        cmd += ["-c:a", "aac", "-ac", "2", "-b:a", "160k"]
    cmd += ["-max_muxing_queue_size", "9999", "-f", "hls", "-hls_time", str(seg)]
    if live:
        cmd += ["-hls_list_size", str(LIVE_LIST),
                "-hls_flags", "delete_segments+independent_segments+temp_file"]
    else:
        cmd += ["-hls_list_size", "0", "-hls_playlist_type", "event",
                "-hls_flags", "independent_segments+temp_file"]
    cmd += ["-hls_segment_type", "fmp4", "-hls_fmp4_init_filename", "init.mp4",
            "-master_pl_name", "master.m3u8",
            "-hls_segment_filename", os.path.join(folder, "seg%05d.m4s"),
            os.path.join(folder, "index.m3u8")]
    return cmd


def _ffmpeg() -> str | None:
    from ..core.recording import RecordingManager
    return RecordingManager.ffmpeg()


def _encoder() -> str:
    try:
        from ..providers.cast_bridge import video_encoder
        return video_encoder()
    except Exception:  # noqa: BLE001 - the software one always
        return "libx264"


def _keyframe_run(ffmpeg: str, path: str, start: float) -> float:
    """Where a play of *path* seeking to *start* with its picture copied
    begins (server_subtitles.keyframe_args); *start* when ffmpeg does not
    say."""
    from ..core.player_exec import NO_WINDOW
    from . import server_subtitles
    try:
        out = subprocess.run(server_subtitles.keyframe_args(ffmpeg, path, start),
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=PROBE_TIMEOUT_S,
                             creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return start
    return server_subtitles.parse_keyframe(out.stdout[:65536].decode("ascii", "replace"), start)


def _probe_run(ffmpeg: str, path: str) -> str:
    """``ffmpeg -i`` on *path*, its stderr read no further than PROBE_MAX."""
    from ..core.player_exec import NO_WINDOW
    try:
        proc = subprocess.Popen([ffmpeg, "-hide_banner", "-nostdin", "-protocol_whitelist", "file",
                                 "-i", "file:" + path],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, creationflags=NO_WINDOW)
    except OSError:
        return ""
    timer = threading.Timer(PROBE_TIMEOUT_S, proc.kill)
    timer.start()
    try:
        assert proc.stderr is not None
        text = proc.stderr.read(PROBE_MAX)
        proc.kill()
        proc.wait(5)
    except (OSError, subprocess.SubprocessError):
        text = b""
    finally:
        timer.cancel()
    return (text or b"").decode("utf-8", "replace")


def local_video_duration(path: str) -> float | None:
    """Bounded file-only probe for an already checked local channel item."""
    ffmpeg = _ffmpeg()
    if not ffmpeg:
        return None
    media = parse_probe(_probe_run(ffmpeg, path))
    return media.duration if media.containers and media.video else None


# -- the plays ------------------------------------------------------------------------------

def key_digest(key: str) -> bytes:
    return hashlib.sha256(key.encode("ascii", "replace")).digest()


@dataclass(eq=False)
class Play:
    id: str
    key: bytes
    device_id: str
    iid: str
    path: str
    how: str
    seen: float
    start: float = 0.0
    duration: float | None = None
    folder: str = ""
    proc: Any = None
    failed: str = ""
    ended: bool = False
    log_path: str = field(default="", repr=False)
    #: Where its timeline's 0 is in the file (services/server_subtitles.py).
    begins: float = 0.0
    subs: list[Any] = field(default_factory=list, repr=False)
    subs_proc: Any = None
    rate: int = 0
    #: A fed or held play's (``begin_fed``, ``begin_held``): what feeds it or
    #: what it reads, closed as it ends; whether it is a live channel.
    feed: Any = field(default=None, repr=False)
    live: bool = False

    @property
    def making(self) -> bool:
        """Its ffmpeg still runs."""
        return self.proc is not None and self.proc.poll() is None

    @property
    def done(self) -> bool:
        """Its HLS is whole: ffmpeg ended well."""
        return self.proc is not None and self.proc.poll() == 0


def _own_folder(path: str) -> bool:
    """*path* a folder of this user's alone, no link: made so where it can
    be, else refused."""
    try:
        os.makedirs(path, mode=0o700, exist_ok=True)
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        return False
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        return False
    if os.name != "nt":
        try:
            os.chmod(path, 0o700)
        except OSError:
            return False
    return True


def job_limit(settings: Any, key: str) -> int:
    """Local to this machine. A missing or corrupt value never raises the limit."""
    try:
        n = int(str(settings.value(key, DEFAULTS[key])))
    except (AttributeError, ValueError, TypeError, RuntimeError):
        return DEFAULTS[key]
    return n if 1 <= n <= MAX_JOBS else DEFAULTS[key]


class Plays:
    """Every device's play of a file of the library (the module's
    docstring): made, found by its key, watched on a thread of its own,
    ended."""

    def __init__(self, api: Any, base: str | None = None, clock: Callable[[], float] = time.monotonic,
                 ffmpeg: Callable[[], str | None] = _ffmpeg,
                 probe: Callable[[str, str], str] = _probe_run,
                 encoder: Callable[[], str] = _encoder,
                 keyframe: Callable[[str, str, float], float] = _keyframe_run) -> None:
        self.api = api
        self._base = base
        self._clock = clock
        self._ffmpeg = ffmpeg
        self._probe = probe
        self._encoder = encoder
        self._keyframe = keyframe
        self._lock = threading.Lock()
        self._launch = threading.Lock()
        self._by_id: dict[str, Play] = {}
        self._probes: OrderedDict[tuple[str, int, int], Media] = OrderedDict()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._swept = False

    # -- where the HLS goes ----------------------------------------------------------------
    def base(self) -> str:
        if self._base is None:
            from ..core import app_folders
            cache = app_folders.cache()
            self._base = os.path.join(cache, FOLDER) if cache else ""
        return self._base

    def _sweep(self) -> None:
        """What a crash left of plays before - only folders of a play's own
        name, nothing else there touched."""
        if self._swept:
            return
        self._swept = True
        base = self.base()
        if not base or not os.path.isdir(base) or os.path.islink(base):
            return
        try:
            names = os.listdir(base)
        except OSError:
            return
        for name in names:
            if _ID.fullmatch(name):
                shutil.rmtree(os.path.join(base, name), ignore_errors=True)
            elif _HEAD.fullmatch(name):
                try:
                    os.unlink(os.path.join(base, name))
                except OSError:
                    pass

    # -- a play ----------------------------------------------------------------------------
    def media_of(self, path: str) -> Media:
        """What the file at *path* holds, asked of ffmpeg once per path,
        size and time."""
        try:
            st = os.stat(path)
        except OSError as e:
            raise _api_error(404, "not_found", "no such file") from e
        key = (path, int(st.st_size), int(st.st_mtime))
        with self._lock:
            got = self._probes.get(key)
            if got is not None:
                self._probes.move_to_end(key)
                return got
        ffmpeg = self._ffmpeg()
        if not ffmpeg:
            raise _api_error(501, "no_converter", "this server has no ffmpeg to convert with")
        media = parse_probe(self._probe(ffmpeg, path))
        with self._lock:
            self._probes[key] = media
            while len(self._probes) > PROBES_KEPT:
                self._probes.popitem(last=False)
        return media

    def begin(self, dev: Any, iid: str, path: str, can: frozenset[str],
              start: float = 0.0, *, audio_only: bool = False,
              duration: float | None = None) -> tuple[Play, str]:
        """A play of *path* for *dev*: (it, its key). The device's play
        before ended; a 503 when as many as may run are making HLS."""
        media = self.media_of(path) if can else Media(duration=duration)
        try:
            if audio_only and can:
                if not media.audio:
                    raise CannotPlay("no audio")
                p = Plan(CONVERT, "", "aac")
            else:
                p = plan(media, can)
        except CannotPlay as e:
            raise _api_error(415, "cannot_play",
                             "nothing this device plays can be made of the file") from e
        key = secrets.token_urlsafe(16)
        play = Play("p_" + secrets.token_hex(10), key_digest(key), dev.id, iid, path, p.how,
                    self._clock(), start=start if p.how != FILE else 0.0,
                    duration=media.duration)
        play.begins = play.start
        if not audio_only:
            self._subtitles(play, p, media)
        with self._lock:
            old = [x for x in self._by_id.values() if x.device_id == dev.id]
        for x in old:
            self.end(x)
        if p.how == FILE:
            with self._lock:
                self._by_id[play.id] = play
        else:
            # Two simultaneous requests cannot both take the last place.
            # No socket, file read or existing play waits on this lock.
            with self._launch:
                self._make(play, p, media)
                self._extract(play, media)
                with self._lock:
                    self._by_id[play.id] = play
        self._watch()
        return play, key

    def _make(self, play: Play, p: Plan, media: Media) -> None:
        ffmpeg = self._ffmpeg()
        if not ffmpeg:
            raise _api_error(501, "no_converter", "this server has no ffmpeg to convert with")
        folder = self._room(play, p)
        argv = hls_args(ffmpeg, play.path, folder, p, media, play.start,
                        self._encoder() if p.video == "h264" else "libx264")
        self._spawn(play, argv, subprocess.DEVNULL)
        log.info("server: the library makes HLS (%s, %s picture, %s sound)",
                 p.how, p.video or "no", p.audio or "no")

    def _room(self, play: Play, p: Plan) -> str:
        """*play*'s folder made, as many plays of its kind as may run
        counted (503), the folder there (503) and room on the disk (507)."""
        key = K_CONVERT if p.how == CONVERT else K_REMUX
        store = getattr(self.api, "store", None)
        limit = DEFAULTS[key]
        if store is not None and hasattr(store, "lock"):
            with store.lock:
                limit = job_limit(store.settings, key)
        with self._lock:
            busy = sum(1 for x in self._by_id.values() if x.how == p.how and x.making)
        if busy >= limit:
            raise _api_error(503, "busy", "the server is converting as much as it can",
                             headers={"Retry-After": "30"})
        self._sweep()
        base = self.base()
        if not base or not _own_folder(base):
            raise _api_error(503, "no_room", "the server has no folder to convert into")
        try:
            if shutil.disk_usage(base).free < DISK_FLOOR:
                raise _api_error(507, "disk_full", "the server's disk is too full to convert")
        except OSError:
            pass
        folder = os.path.join(base, play.id)
        try:
            os.mkdir(folder, 0o700)
        except OSError as e:
            raise _api_error(503, "no_room", "the server has no folder to convert into") from e
        play.folder = folder
        play.log_path = os.path.join(folder, "ffmpeg.log")
        return folder

    def _spawn(self, play: Play, argv: list[str], stdin: Any) -> None:
        from ..core.player_exec import NO_WINDOW
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(play.log_path, flags, 0o600)
        except OSError:
            fd = None
        try:
            play.proc = subprocess.Popen(argv, stdin=stdin, stdout=subprocess.DEVNULL,
                                         stderr=fd if fd is not None else subprocess.DEVNULL,
                                         creationflags=NO_WINDOW)
        except OSError as e:
            shutil.rmtree(play.folder, ignore_errors=True)
            raise _api_error(501, "no_converter", "ffmpeg could not be started") from e
        finally:
            if fd is not None:
                os.close(fd)

    def begin_fed(self, dev: Any, iid: str, p: Plan, feed: Callable[[Any], Any], *,
                  live: bool, duration: float | None = None,
                  fmt: str = "mpegts") -> tuple[Play, str]:
        """A fed play for *dev* (the module's "Fed plays"): (it, its key).
        *feed(stdin)* starts handing the stream to ffmpeg's input and gives
        what ``close()`` stops it with; the device's play before ended."""
        if p.how == FILE or not (p.video or p.audio):
            raise _api_error(415, "cannot_play", "nothing to make HLS of")
        key = secrets.token_urlsafe(16)
        play = Play("p_" + secrets.token_hex(10), key_digest(key), dev.id, iid, "", p.how,
                    self._clock(), duration=duration, live=live)
        with self._lock:
            old = [x for x in self._by_id.values() if x.device_id == dev.id]
        for x in old:
            self.end(x)
        ffmpeg = self._ffmpeg()
        if not ffmpeg:
            raise _api_error(501, "no_converter", "this server has no ffmpeg to convert with")
        with self._launch:
            folder = self._room(play, p)
            argv = fed_args(ffmpeg, folder, p, live,
                            self._encoder() if p.video == "h264" else "libx264", fmt)
            self._spawn(play, argv, subprocess.PIPE)
            with self._lock:
                self._by_id[play.id] = play
        try:
            play.feed = feed(play.proc.stdin)
        except Exception:
            self.end(play)
            raise
        log.info("server: a %s stream made into HLS (%s picture, %s sound)",
                 "live" if live else "film's", p.video or "no", p.audio or "no")
        self._watch()
        return play, key

    def probe_head(self, data: bytes) -> Media:
        """What a stream holds, asked of ffmpeg from its first bytes *data*
        (a film read from a provider): written to a file of its own, 0600 in
        this server's folder, probed, removed."""
        ffmpeg = self._ffmpeg()
        if not ffmpeg:
            raise _api_error(501, "no_converter", "this server has no ffmpeg to convert with")
        base = self.base()
        if not base or not _own_folder(base):
            raise _api_error(503, "no_room", "the server has no folder to convert into")
        path = os.path.join(base, "head-" + secrets.token_hex(8))
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(path, flags, 0o600)
            try:
                os.write(fd, data)
            finally:
                os.close(fd)
            return parse_probe(self._probe(ffmpeg, path))
        except OSError as e:
            raise _api_error(503, "no_room", "the server could not look into the stream") from e
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    def begin_held(self, dev: Any, iid: str, held: Any,
                   duration: float | None = None) -> tuple[Play, str]:
        """A play read as it is from what *held* holds (its ``close()`` ends
        it with the play): (it, its key); the device's play before ended."""
        key = secrets.token_urlsafe(16)
        play = Play("p_" + secrets.token_hex(10), key_digest(key), dev.id, iid, "", FILE,
                    self._clock(), duration=duration, feed=held)
        with self._lock:
            old = [x for x in self._by_id.values() if x.device_id == dev.id]
        for x in old:
            self.end(x)
        with self._lock:
            self._by_id[play.id] = play
        self._watch()
        return play, key

    def _subtitles(self, play: Play, p: Plan, media: Media) -> None:
        """*play*'s subtitle tracks - the tracks inside the file for HLS
        alone -, where its copied picture really begins, and its rate.
        Nothing of it ever stops the play."""
        from . import server_subtitles
        try:
            play.subs = server_subtitles.tracks_for(
                play.path, media.subtitles if p.how != FILE else ())
        except Exception as e:  # noqa: BLE001 - a play without subtitles
            log.warning("server: the library's subtitles were not looked for (%s)",
                        type(e).__name__)
            play.subs = []
        if p.how == FILE:
            return
        if p.video == "copy" and play.start > 0:
            ffmpeg = self._ffmpeg()
            if ffmpeg:
                play.begins = self._keyframe(ffmpeg, play.path, play.start)
        try:
            size = os.stat(play.path).st_size
        except OSError:
            size = 0
        play.rate = server_subtitles.bandwidth(p.how, size, media.duration)

    def _extract(self, play: Play, media: Media) -> None:
        """The tracks inside *play*'s file read by an ffmpeg of their own
        into its folder (server_subtitles.extract_args), beside the one
        making HLS; none to start, the play goes on without them."""
        from . import server_subtitles
        inside = [t for t in play.subs if t.source == server_subtitles.INSIDE]
        ffmpeg = self._ffmpeg()
        if not inside or not ffmpeg or not play.folder:
            return
        argv = server_subtitles.extract_args(ffmpeg, play.path, play.folder, play.start, inside,
                                             bool(media.video))
        from ..core.player_exec import NO_WINDOW
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd: int | None = os.open(os.path.join(play.folder, "subs.log"), flags, 0o600)
        except OSError:
            fd = None
        try:
            play.subs_proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL,
                                              stdout=subprocess.DEVNULL,
                                              stderr=fd if fd is not None else subprocess.DEVNULL,
                                              creationflags=NO_WINDOW)
        except OSError:
            play.subs_proc = None
        finally:
            if fd is not None:
                os.close(fd)
        if play.subs_proc is not None:
            log.info("server: the library reads %d subtitle track(s) inside a file", len(inside))

    def by_key(self, pid: str, key: str) -> Play | None:
        """The play *pid* opened by its own *key*, its device still paired."""
        if not _ID.fullmatch(pid or "") or not _KEY.fullmatch(key or ""):
            return None
        with self._lock:
            play = self._by_id.get(pid)
        if play is None or play.ended or not hmac.compare_digest(play.key, key_digest(key)):
            return None
        store = getattr(self.api, "store", None)
        if store is not None and store.get(play.device_id) is None:
            return None
        return play

    def get(self, pid: str) -> Play | None:
        if not _ID.fullmatch(pid or ""):
            return None
        with self._lock:
            play = self._by_id.get(pid)
        return None if play is None or play.ended else play

    def live(self, pid: str) -> bool:
        return self.get(pid) is not None

    def touch(self, play: Play) -> None:
        play.seen = self._clock()

    def end(self, play: Play) -> None:
        """*play* over: its ffmpeg ended, its folder gone."""
        with self._lock:
            play.ended = True
            self._by_id.pop(play.id, None)
        feed, play.feed = play.feed, None
        if feed is not None:
            try:
                feed.close()
            except Exception:  # noqa: BLE001 - the play ends whatever its feed does
                log.debug("server: a play's feed did not close", exc_info=True)
        for proc in (play.proc, play.subs_proc):
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                    proc.wait(5)
                except (OSError, subprocess.SubprocessError):
                    pass
        if play.folder:
            shutil.rmtree(play.folder, ignore_errors=True)

    def all(self) -> list[Play]:
        with self._lock:
            return list(self._by_id.values())

    # -- its thread ------------------------------------------------------------------------
    def _watch(self) -> None:
        """The plays' thread, running while there is a play. It ends itself
        under the lock, where a play is added: one that came just as it gave
        up found it alive still and was never looked at - idle for ever, its
        ffmpeg with it."""
        with self._lock:
            if self._thread is not None:
                return
            self._stop = stop = threading.Event()
            thread = threading.Thread(
                target=self._run, args=(stop,), name="server library plays", daemon=True)
            thread.start()
            self._thread = thread       # one that could not be had is asked for again

    def _run(self, stop: threading.Event) -> None:
        me = threading.current_thread()
        while not stop.wait(LOOK_S):
            try:
                self.look()
            except Exception as e:  # noqa: BLE001 - never takes the server down
                log.warning("server: the library's plays were not looked at (%s)",
                            type(e).__name__)
            if not self.all():
                with self._lock:
                    if self._by_id:
                        continue        # one came meanwhile
                    if self._thread is me:
                        self._thread = None
                    return
        with self._lock:
            if self._thread is me:
                self._thread = None

    def look(self) -> None:
        """Each play once: one idle or of a device no longer paired ended;
        one whose ffmpeg failed said so; one making HLS stopped when the disk
        is too full."""
        now = self._clock()
        store = getattr(self.api, "store", None)
        for play in self.all():
            if now - play.seen > IDLE_S or (store is not None and store.get(play.device_id) is None):
                self.end(play)          # idle, or its device no longer paired
                continue
            proc = play.proc
            if proc is None:
                continue
            code = proc.poll()
            if code is not None and code != 0 and not play.failed:
                play.failed = "convert_failed"
                log.warning("server: the library's ffmpeg ended with %s", code)
            elif code is None and play.folder:
                try:
                    if shutil.disk_usage(play.folder).free < DISK_FLOOR:
                        play.failed = "disk_full"
                        proc.kill()
                        log.warning("server: the library's conversion stopped - the disk is full")
                except OSError:
                    pass

    def stop(self) -> None:
        with self._lock:
            self._stop.set()
            self._thread = None         # a play after this gets a thread of its own
        for play in self.all():
            self.end(play)


_plays_lock = threading.Lock()


def plays_of(api: Any) -> Plays:
    """The API's plays, made the first time they are needed."""
    with _plays_lock:
        plays = getattr(api, "library_plays", None)
        if not isinstance(plays, Plays):
            plays = Plays(api)
            api.library_plays = plays
        return plays


def view(play: Play) -> dict[str, Any]:
    """A play as its device is told it (never its key, never a path):
    ``start`` where its HLS really begins, ``subtitles`` its tracks."""
    from . import server_subtitles
    out: dict[str, Any] = {"play": play.id, "how": "file" if play.how == FILE else "hls",
                           "duration": play.duration, "expires_idle": int(IDLE_S),
                           "subtitles": [server_subtitles.view(t) for t in play.subs]}
    if play.how != FILE:
        out.update(work=play.how, start=play.begins, making=play.making, done=play.done,
                   failed=play.failed or None)
    return out


def wait_for(play: Play, name: str, clock: Callable[[], float] = time.monotonic,
             wait: float | None = None) -> str | None:
    """The path of *name* in *play*'s folder once ffmpeg wrote it - the
    playlist waited for up to *wait* (FIRST_WAIT_S) while ffmpeg starts -,
    or None."""
    path = os.path.join(play.folder, name)
    wait = FIRST_WAIT_S if wait is None else wait
    deadline = clock() + (wait if name == "index.m3u8" else 0.0)
    while True:
        if os.path.isfile(path) and not os.path.islink(path):
            return path
        if play.ended or play.failed or not play.making or clock() >= deadline:
            return path if os.path.isfile(path) and not os.path.islink(path) else None
        time.sleep(0.2)
