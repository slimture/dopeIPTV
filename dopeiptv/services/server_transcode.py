"""A file of the home server's library played on a device (services/
server_library.py; docs/design/server-api.md, section 19.3): as it is when
the device plays it so, else made into HLS here by the app's own player
(core/own_convert.py) - its picture copied, its sound copied where the
device plays it and else made AAC (``REMUX``). No Qt.

**What the device plays.** It says so in words of its own (``can``: the
containers, picture and sound formats it plays - ``WORDS``; anything else
ignored, at most ``CAN_MAX``); none said, it plays anything, and the
file goes as it is, nothing asked of it. Otherwise the player is asked once
what the file holds (``media_of``; kept by path, size and time,
``PROBES_KEPT``), and ``plan`` decides.

**A picture the device does not play** is made H.264 by the same player
(``CONVERT``), at most ``MOST_LINES`` lines and ``MOST_RATE`` frames: a
format it has no decoder for, half pictures where it says it shows whole
ones alone (``progressive`` among its words), or one larger or heavier than
it asked for (``Wish``: ``height``, ``bitrate``; ``burn`` a subtitle that is
itself a picture, drawn in). A sound it cannot play is made E-AC-3 or AC-3
with its channels kept where it plays that, else AAC. A player from before
its encoder cannot: a 501 ``no_converter`` (``_able``).

A picture made here costs much of the computer. As many at once as its cores
bear (``conversions_here``; the person's own number in the settings), a 503
``busy`` with the ``limit`` beyond; the player's own encoder goes after all
else the computer does. One of a file here is made no further than
``AHEAD`` segments past what its device has asked for, and one nobody
watches ends sooner when live (``LIVE_IDLE_S``).

**A play.** One per device - a new one ends the one before -, named by an id
of 80 bits and opened by a key of 128 bits (both from ``secrets``; the key
kept only as its SHA-256, compared in constant time, in the path - an HLS
player resolves its segments against the playlist's address and drops a
query -, never logged), good for that play alone while its device is paired
and the file still shared with it. It ends ``IDLE_S`` after its last read
(a device that pauses renews it), when the device ends it, or with the
server.

**Making HLS.** The player reads the file alone and hands over fMP4 segments
of ``SEGMENT_S`` seconds and an EVENT playlist, which ``_Hls`` writes into a
folder of the play's own - 0700 in the app's cache, ``FOLDER``, swept of what
a crash left at start -, removed with the play. No other program is started.
The playlist is waited for up to ``FIRST_WAIT_S`` while it starts, and past
that - still at work - its device is told to ask again (``STARTS``: a 503
``starting`` with Retry-After ``STARTING_RETRY_S``), so a slow computer is
not taken for a missing file; a segment not made yet is not waited for. The
server limits simultaneous conversions and remuxes separately (a 503 with
Retry-After beyond). One stopped when the disk there has less than
``DISK_FLOOR`` free. ``start`` begins it that many seconds in (a resume
point, a seek past what is made); a device seeks within what is made.
``master.m3u8`` names the codecs, and each sound where there are several
(``audio1.m3u8``...).

**Subtitles** (services/server_subtitles.py): the play's text subtitles -
the files beside it, and in HLS the tracks inside it, which come out of the
same copy (``Play.inside``) -, and where a copied picture really begins
(``begins``: the key frame at or before ``start``, found before the play
starts; the copy starts there, so its sound does too).

**Fed plays** (``begin_fed``; the web player's, services/web_play.py): HLS
made of a stream handed over in pieces (``Pipe``) - a live channel's MPEG-TS
read from a session of services/server_sessions.py, the one connection to
the provider, or a provider's film read the same way -, never by an address.
A live one is a sliding playlist of ``LIVE_LIST`` segments of
``LIVE_SEGMENT_S``. ``begin_held`` is a play without HLS: what it reads is
held elsewhere (a provider's film a browser plays as it is), ended with it.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import shutil
import stat
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field, replace
from typing import Any, Callable

from ..core import h264_head, own_convert, run_folder
from ..core.log import log

CONTAINERS = ("mp4", "mov", "mkv", "webm", "ts", "avi")
VIDEO = ("h264", "hevc", "vp9", "av1", "mpeg2", "mpeg4", "vc1")
AUDIO = ("aac", "ac3", "eac3", "mp3", "opus", "flac", "alac", "dts", "truehd", "vorbis", "pcm")
#: A device that says so shows whole frames alone: H.264 in half pictures is
#: made over for it.
PROGRESSIVE = "progressive"
WORDS = frozenset((*CONTAINERS, *VIDEO, *AUDIO, PROGRESSIVE))
CAN_MAX = 40
#: What fMP4 HLS carries as it is: the rest is converted.
HLS_VIDEO = ("h264", "hevc")
HLS_AUDIO = ("aac", "ac3", "eac3")

FILE, REMUX, CONVERT = "file", "remux", "convert"
PROBES_KEPT = 500
SEGMENT_S = 6
IDLE_S = 120.0
FIRST_WAIT_S = 5.0
#: What a device is told to ask for again while a play starts, and in how long.
STARTS = ("index.m3u8", "init.mp4")
STARTING_RETRY_S = 2
K_CONVERT = "nerd_server_library_convert"
K_REMUX = "nerd_server_library_remux"
#: Cores a picture made here is reckoned to need: a 1080p50 one takes about
#: four, and the computer has more to do.
CORES_EACH, MOST_CONVERSIONS = 6, 4
MAX_JOBS = 16
#: What a picture made here is at most, and what a device may ask for.
MOST_LINES, MOST_RATE = 1080, 60
LINES, BITS = (144, 2160), (200_000, 100_000_000)
#: The lines a picture gets for the bits it may take, when only those are said.
FOR_BITS = ((1_200_000, 480), (3_500_000, 720))
#: Of the bits a device asks for, the sound's.
SOUND_BITS = 192_000
#: Segments made ahead of the last one asked for (a file's own picture made
#: over); each time the playlist is asked for, one more.
AHEAD = 15
DISK_FLOOR = 2 * 1024 ** 3
LOOK_S = 2.0
#: A live picture made here that nobody asked for in so long is over.
LIVE_IDLE_S = 75.0
START_MAX = 48 * 3600.0
FOLDER = "server-library-hls"
#: The files of a play's HLS a device may ask for: the picture's (or the only
#: sound's) playlist, its segments and what a decoder must know first - again
#: when the stream changes its form -, and each sound's own where there are
#: several.
NAMES = re.compile(r"index\.m3u8|master\.m3u8|audio\d{1,2}\.m3u8|(?:audio\d{1,2}-)?init\d{0,4}\.mp4"
                   r"|seg\d{5,8}\.m4s|audio\d{1,2}-seg\d{5,8}\.m4s")
#: A live fed play's segments and how many its playlist keeps.
LIVE_SEGMENT_S = 4
LIVE_LIST = 6
SEGMENT_TYPE = "video/iso.segment"
#: What waits between a stream's reader and the copy made of it, in bytes.
PIPE_MAX = 4 * 1024 * 1024
_ID = re.compile(r"p_[0-9a-f]{20}")
_KEY = re.compile(r"[A-Za-z0-9_-]{22}")
_HEAD = re.compile(r"head-[0-9a-f]{16}")

#: The player's names (dopeplayer.h) as the devices' words.
_VIDEO_NAMES = {"H264": "h264", "Hevc": "hevc", "Vp9": "vp9", "Av1": "av1", "Mpeg2Video": "mpeg2",
                "Mpeg4": "mpeg4", "Vc1": "vc1"}
_AUDIO_NAMES = {"AAC": "aac", "AC-3": "ac3", "E-AC-3": "eac3", "Opus": "opus", "Flac": "flac",
                "Alac": "alac", "Dts": "dts", "TrueHd": "truehd", "Vorbis": "vorbis", "PCM": "pcm"}
_CONTAINER_NAMES = {"MP4": ("mp4", "mov"), "Matroska": ("mkv",), "MPEG-TS": ("ts",), "AVI": ("avi",)}


def cores() -> float:
    """The processors this app may use: a container's share where it has one."""
    try:
        n = float(len(os.sched_getaffinity(0)))
    except (AttributeError, OSError):
        n = float(os.cpu_count() or 1)
    try:
        with open("/sys/fs/cgroup/cpu.max", encoding="ascii") as f:
            most, _, each = f.read(64).partition(" ")
        if most != "max" and int(each) > 0:
            n = min(n, int(most) / int(each))
    except (OSError, ValueError):
        pass
    return n


def conversions_here() -> int:
    """How many pictures are made over at once unless the person says."""
    return max(1, min(MOST_CONVERSIONS, int(cores() // CORES_EACH)))


DEFAULTS = {K_CONVERT: conversions_here(), K_REMUX: 2}


def type_of(name: str) -> str:
    """What a file of a play's HLS is served as."""
    return {".m3u8": "application/vnd.apple.mpegurl", ".mp4": "video/mp4"}.get(
        os.path.splitext(name)[1], SEGMENT_TYPE)


def _api_error(status: int, code: str, message: str, **more: Any) -> Exception:
    from .server_api import ApiError
    return ApiError(status, code, message, **more)


# -- what a file holds, what a device plays -------------------------------------------------

@dataclass(frozen=True)
class Media:
    """What the player said a file holds: its container's words, its first
    picture's and sound's format (a word of VIDEO / AUDIO, or ``other:`` and
    the player's name), the sound's channels, its length, its picture's
    size and rate, every sound's format, the subtitles that are pictures
    (server_subtitles.Inside, ``index`` among all of them), and whether the
    picture is in half pictures (``Plays`` finds out where it matters)."""
    containers: frozenset[str] = frozenset()
    video: str = ""
    audio: str = ""
    channels: int = 0
    duration: float | None = None
    width: int = 0
    height: int = 0
    subtitles: tuple[Any, ...] = ()
    sounds: tuple[str, ...] = ()
    drawn: tuple[Any, ...] = ()
    interlaced: bool = False

    @property
    def all_sounds(self) -> tuple[str, ...]:
        return self.sounds or ((self.audio,) if self.audio else ())


def media_from(found: tuple[Any, list[Any]] | None) -> Media:
    """What own_convert.look found, as a Media; None an empty one."""
    if found is None:
        return Media()

    def words(raw: bytes) -> str:
        return raw.decode("utf-8", "replace")
    head, tracks = found
    container = words(head.container)
    pictures = [t for t in tracks if t.kind == 0]
    heard = [t for t in tracks if t.kind == 1]

    def sound(t: Any) -> str:
        name = words(t.codec)
        if name == "MPEG":              # MP2 or MP3, which the player does not tell apart
            return "other:mp2" if container in ("MPEG-TS", "MPEG-PS") else "mp3"
        return _AUDIO_NAMES.get(name, "other:" + name.lower())
    sounds = tuple(sound(t) for t in heard)
    video, width, height = "", 0, 0
    if pictures:
        name = words(pictures[0].codec)
        video = _VIDEO_NAMES.get(name, "other:" + name.lower())
        width, height = int(pictures[0].width), int(pictures[0].height)
    containers = set(_CONTAINER_NAMES.get(container, ()))
    if container == "Matroska" and video in ("", "vp9", "av1", "other:vp8") \
            and set(sounds) <= {"opus", "vorbis"}:
        containers.add("webm")
    from . import server_subtitles
    return Media(frozenset(containers), video, sounds[0] if sounds else "",
                 max((int(t.channels) for t in heard), default=0),
                 float(head.seconds) if head.seconds > 0 else None, width, height,
                 server_subtitles.inside_of(tracks), sounds, server_subtitles.drawn_of(tracks))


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
    the picture ("copy", "h264", or "" for none) and the sound ("copy" - what
    HLS does not hold made AAC all the same -, "aac", "ac3", "eac3", or "");
    for a picture made here its lines and bits at most (0: not said) and the
    subtitle drawn into it."""
    how: str
    video: str = ""
    audio: str = ""
    height: int = 0
    bitrate: int = 0
    burn: int | None = None


@dataclass(frozen=True)
class Wish:
    """What a device asks of the picture beyond its format: at most
    *height* lines, at most *bitrate* bits a second for all of it, subtitle
    number *burn* drawn in."""
    height: int = 0
    bitrate: int = 0
    burn: int | None = None

    def __bool__(self) -> bool:
        return bool(self.height or self.bitrate or self.burn is not None)


def wish_of(body: dict[str, Any]) -> Wish:
    """A device's ``max_height``, ``max_bitrate`` and ``burn``, read as from
    outside: whole numbers within reason, else a 422 that names the field."""
    def whole(name: str, lo: int, hi: int) -> int | None:
        value = body.get(name)
        if value is None:
            return None
        if not isinstance(value, int) or isinstance(value, bool) or not lo <= value <= hi:
            raise _api_error(422, "invalid", f"{name} is a whole number from {lo} to {hi}", field=name)
        return value
    return Wish(whole("max_height", *LINES) or 0, whole("max_bitrate", *BITS) or 0, whole("burn", 0, 255))


class CannotPlay(Exception):
    """Nothing the device plays can be made of the file."""


def sound_plan(sounds: tuple[str, ...], can: frozenset[str], channels: int = 0) -> str:
    """How *sounds* go in HLS to a device that plays *can*: copied when it
    plays each that HLS holds; one of more than two *channels* made E-AC-3
    or AC-3 where it plays that, any other AAC; "" for none."""
    if not sounds:
        return ""
    held = [a for a in sounds if a in HLS_AUDIO]
    if held and all(a in can for a in held) and (len(held) == len(sounds) or "aac" in can):
        return "copy"
    for coded in ("eac3", "ac3") if channels > 2 else ():
        if coded in can:
            return coded
    if "aac" in can:
        return "aac"
    raise CannotPlay("no sound format the device plays")


def _too_much(media: Media, wish: Wish, bits: float) -> bool:
    """The picture as it is, is more than was asked for: too many lines, too
    many bits (*bits* a second in all, 0 when not known: made over then), or
    without the subtitle that is to be in it."""
    return (bool(wish.height) and (not media.height or media.height > wish.height)
            or bool(wish.bitrate) and not 0 < bits <= wish.bitrate
            or wish.burn is not None)


def plan(media: Media, can: frozenset[str], wish: Wish | None = None, bits: float = 0.0) -> Plan:
    """How *media* (*bits* a second in all) goes to a device that plays
    *can* and asks for *wish*: as it is when it plays its container, picture
    and sound; else HLS with what it plays copied and the rest converted;
    CannotPlay when even that has nothing it plays."""
    wish = wish or Wish()
    if not can:
        if not wish:
            return Plan(FILE)
        can = frozenset({"h264", "aac"})
    if not media.video and not media.audio:
        raise CannotPlay("neither picture nor sound")
    if wish.burn is not None and all(t.index != wish.burn for t in media.drawn):
        raise CannotPlay("no such subtitle to draw into the picture")
    over = bool(media.video) and (_too_much(media, wish, bits)
                                  or media.interlaced and media.video == "h264" and PROGRESSIVE in can)
    picture_ok = not media.video or media.video in can and not over
    sound_ok = not media.audio or media.audio in can
    if media.containers & can and picture_ok and sound_ok:
        return Plan(FILE)
    if not media.video:
        video = ""
    elif picture_ok and media.video in HLS_VIDEO:
        video = "copy"
    elif "h264" in can:
        video = "h264"
    else:
        raise CannotPlay("no picture format the device plays")
    audio = sound_plan(media.all_sounds, can, media.channels)
    if video != "h264":
        return Plan(REMUX, video, audio)
    return Plan(CONVERT, video, audio, *asked_size(wish), wish.burn)


def asked_size(wish: Wish) -> tuple[int, int]:
    """The lines and the picture's own bits a *wish* comes to (0: not said)."""
    height = wish.height
    if wish.bitrate and not height:
        height = next((lines for most, lines in FOR_BITS if wish.bitrate <= most), 0)
    return height, max(BITS[0] // 2, wish.bitrate - SOUND_BITS) if wish.bitrate else 0


def _able(p: Plan) -> None:
    """Refused, in words a person understands, what the player cannot make."""
    if not own_convert.available():
        raise _api_error(501, "no_converter", "this server's player is not there to make it with")
    if p.video == "h264" and not own_convert.makes_pictures():
        raise _api_error(501, "no_converter",
                         "this server's player is too old to make this kind of picture playable here")


def options_of(p: Plan, live: bool = False) -> dict[str, Any]:
    """The player's settings for HLS made as *p* says."""
    out: dict[str, Any] = {"record-audio": p.audio if p.audio in ("aac", "ac3", "eac3") else "fit",
                           "record-segment": LIVE_SEGMENT_S if live else SEGMENT_S,
                           "record-window": LIVE_LIST if live else 0}
    if p.video == "h264":
        out.update(own_convert.picture_options(
            own_convert.PICTURE_CODER[1], min(p.height or MOST_LINES, MOST_LINES), MOST_RATE,
            p.bitrate, p.burn, live=live))
    return out


def local_video_duration(path: str) -> float | None:
    """The length of an already checked local channel item, bounded; None
    for a file without a picture."""
    return own_convert.duration(path, picture=True)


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
    job: Any = None
    #: Its HLS as the player hands it over (``_Hls``).
    hls: Any = field(default=None, repr=False)
    failed: str = ""
    ended: bool = False
    #: Where its timeline's 0 is in the file (services/server_subtitles.py).
    begins: float = 0.0
    subs: list[Any] = field(default_factory=list, repr=False)
    #: The cues of the tracks inside it so far, by their place in the file
    #: (server_subtitles.Growing), in the play's time.
    inside: dict[int, Any] = field(default_factory=dict, repr=False)
    rate: int = 0
    #: Whether its device is to read the master playlist: there are
    #: subtitles, or several sounds.
    master: bool = False
    #: A fed or held play's (``begin_fed``, ``begin_held``): what feeds it or
    #: what it reads, closed as it ends; whether it is a live channel.
    feed: Any = field(default=None, repr=False)
    live: bool = False
    #: The app's words' key for why it failed (core/own_convert.why_key), or "".
    why: str = ""
    #: The subtitles that can be drawn into its picture (``Media.drawn``) and
    #: the one that is; the lines its picture was asked to have at most.
    drawn: tuple[Any, ...] = field(default=(), repr=False)
    burn: int | None = None
    height: int = 0
    #: Its picture is made here.
    coded: bool = False
    #: Its device's token as it began, hashed.
    token: str = field(default="", repr=False)

    @property
    def making(self) -> bool:
        """Its HLS is still being made."""
        return self.job is not None and self.job.poll() is None

    @property
    def done(self) -> bool:
        """Its HLS is whole."""
        return self.job is not None and self.job.poll() == 0

    def settle(self) -> None:
        """``failed`` and ``why`` said as soon as what makes it gave up."""
        code = None if self.job is None else self.job.poll()
        if self.failed or self.ended or not (code or getattr(self.hls, "lost", False)):
            return
        reason = int(getattr(self.job, "reason", 0))
        self.why = own_convert.why_key(reason)
        self.failed = "disk_full" if reason == own_convert.DISK_FULL else "convert_failed"
        log.warning("server: a play's HLS ended early (%s)", self.job.error or "no reason said")


_LEAF = re.compile(r"(main|audio\d{1,3}|text\d{1,3})(?:-init(\d{0,6})\.mp4|-(\d{5,8})\.(?:m4s|vtt)|\.m3u8)")


class _Hls:
    """The player's HLS put into a play's folder, on the player's thread:
    the first playlist's files by this server's own names (``index.m3u8``,
    ``init.mp4``, ``seg00000.m4s``), each whole before it is there, 0600; the
    text of a track inside the file never written, its cues kept
    (*inside*). With *ahead*, the player waits once that many segments lie
    past the last one ``asked`` for. ``lost``: the *picture* there was to be
    is not in it - one the player could not read -, and it ended there.
    Nothing more once ``close`` came back."""

    def __init__(self, folder: str, inside: dict[int, Any], ahead: int = 0, picture: bool = False) -> None:
        self.lost, self._picture = False, picture
        self.folder, self.inside = folder, inside
        self._ahead, self._most = ahead, ahead
        self._lock = threading.Condition()
        self._closed = False
        self._first = ""

    def __call__(self, name: str | None, data: bytes | None) -> bool:
        m = _LEAF.fullmatch(name or "")
        with self._lock:
            if self._closed:
                return False
            if m is None:
                if name == "master.m3u8" and data is not None:
                    if self._picture and b"main.m3u8" not in data:
                        self.lost = True        # sound alone, without a word of why
                        return False
                    self._put(name, self._renamed(data))
                return True
            of, again, number = m.groups()
            if of.startswith("text"):
                kept = self.inside.get(int(of[4:]) - 1)
                if kept is not None and number and data:
                    kept.add(data.decode("utf-8", "replace"))
                return True
            self._first = self._first or of
            own = "" if of == self._first else of + "-"
            if number:
                name = f"{own}seg{number}.m4s"
            elif again is not None:
                name = f"{own}init{again}.mp4"
            else:
                name = f"{of}.m3u8" if own else "index.m3u8"
                data = self._renamed(data or b"")
            self._put(name, data)
            if number and not own:
                while self._ahead and int(number) >= self._most and not self._closed:
                    self._lock.wait()
            return not self._closed

    def asked(self, name: str) -> None:
        """Its device asked for *name*: a segment, or how far it has come -
        one waiting for a moment further on gets there in time."""
        m = re.fullmatch(r"seg(\d{5,8})\.m4s", name)
        with self._lock:
            if m is not None:
                self._most = max(self._most, int(m.group(1)) + self._ahead)
            elif name == "index.m3u8":
                self._most += 1
            self._lock.notify_all()

    def _renamed(self, data: bytes) -> bytes:
        """A playlist with the names its files have here."""
        def swap(m: re.Match[str]) -> str:
            of, again, number = m.groups()
            if of.startswith("text"):
                return m.group(0)
            own = "" if of == self._first else of + "-"
            if number:
                return f"{own}seg{number}.m4s"
            if again is not None:
                return f"{own}init{again}.mp4"
            return m.group(0) if own else "index.m3u8"
        return _LEAF.sub(swap, data.decode("utf-8", "replace")).encode("utf-8")

    def _put(self, name: str, data: bytes | None) -> None:
        path = os.path.join(self.folder, name)
        if data is None:
            try:
                os.unlink(path)
            except OSError:
                pass
            return
        part = path + ".part"
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(part, path)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._lock.notify_all()


class Pipe:
    """A stream on its way from its reader to the player: ``write`` waits
    while ``PIPE_MAX`` bytes wait, ``read`` until there is something. After
    ``close`` what is there is still read, then its end (b"")."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._held: deque[bytes] = deque()
        self._size = 0
        self._closed = False

    def write(self, data: bytes) -> None:
        with self._cond:
            while self._size >= PIPE_MAX and not self._closed:
                self._cond.wait()
            if self._closed:
                raise OSError("closed")
            if data:
                self._held.append(bytes(data))
                self._size += len(data)
                self._cond.notify_all()

    def read(self, size: int) -> bytes:
        with self._cond:
            while not self._held and not self._closed:
                self._cond.wait()
            if not self._held:
                return b""
            data = self._held.popleft()
            if len(data) > size:
                self._held.appendleft(data[size:])
                data = data[:size]
            self._size -= len(data)
            self._cond.notify_all()
            return data

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()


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
                 look: Callable[[str], Any] = own_convert.look,
                 convert: Callable[..., Any] = own_convert.Conversion,
                 keyframe: Callable[[str, float], float] = own_convert.keyframe_at) -> None:
        self.api = api
        self._base = base
        self._clock = clock
        self._look = look
        self._convert = convert
        self._keyframe = keyframe
        self._lock = threading.Lock()
        self._launch = threading.Lock()
        self._by_id: dict[str, Play] = {}
        self._interlaced: OrderedDict[tuple[str, int, int], bool] = OrderedDict()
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
        name that no running copy of the app holds (core/run_folder.py),
        nothing else there touched."""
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
            path = os.path.join(base, name)
            if _ID.fullmatch(name):
                if run_folder.leftover(path):
                    shutil.rmtree(path, ignore_errors=True)
            elif _HEAD.fullmatch(name):
                try:
                    if time.time() - os.lstat(path).st_mtime > run_folder.YOUNG_S:
                        os.unlink(path)
                except OSError:
                    pass

    # -- a play ----------------------------------------------------------------------------
    def media_of(self, path: str) -> Media:
        """What the file at *path* holds, asked of the player once per
        path, size and time."""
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
        found = self._look(path)
        if found is None and not own_convert.available():
            raise _api_error(501, "no_converter", "this server's player is not there to ask")
        media = media_from(found)
        if found is None:
            return media            # too busy, or a slow disk: asked again next time
        with self._lock:
            self._probes[key] = media
            while len(self._probes) > PROBES_KEPT:
                self._probes.popitem(last=False)
        return media

    def _whole(self, path: str, media: Media) -> Media:
        """*media* with whether its H.264 is in half pictures, found out
        once per path, size and time: the player does not say."""
        try:
            st = os.stat(path)
        except OSError:
            return media
        key = (path, int(st.st_size), int(st.st_mtime))
        with self._lock:
            half = self._interlaced.get(key)
        if half is None:
            head = h264_head.of_mp4(own_convert.opening(path))
            half = bool(head and head.interlaced)
            with self._lock:
                self._interlaced[key] = half
                while len(self._interlaced) > PROBES_KEPT:
                    self._interlaced.popitem(last=False)
        return replace(media, interlaced=half)

    def begin(self, dev: Any, iid: str, path: str, can: frozenset[str],
              start: float = 0.0, *, audio_only: bool = False,
              duration: float | None = None, wish: Wish | None = None) -> tuple[Play, str]:
        """A play of *path* for *dev*: (it, its key). The device's play
        before ended; a 503 when as many as may run are making HLS."""
        media = self.media_of(path) if can or wish else Media(duration=duration)
        if media.video == "h264" and PROGRESSIVE in can and not audio_only:
            media = self._whole(path, media)
        try:
            if audio_only and can:
                if not media.audio:
                    raise CannotPlay("no audio")
                p = Plan(CONVERT, "", "aac")
            else:
                p = plan(media, can, wish, _bits(path, media))
        except CannotPlay as e:
            raise _api_error(415, "cannot_play",
                             "nothing this device plays can be made of the file") from e
        if p.how != FILE:
            _able(p)
        key = secrets.token_urlsafe(16)
        play = Play("p_" + secrets.token_hex(10), key_digest(key), dev.id, iid, path, p.how,
                    self._clock(), start=start if p.how != FILE else 0.0,
                    duration=media.duration, drawn=media.drawn, burn=p.burn, height=p.height,
                    token=str(getattr(dev, "token_sha256", "")))
        play.begins = play.start
        if not audio_only:
            self._subtitles(play, p, media)
        play.master = p.how != FILE and (bool(play.subs) or len(media.all_sounds) > 1)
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
                self._make(play, p, path, play.begins)
                with self._lock:
                    self._by_id[play.id] = play
        self._watch()
        return play, key

    def _make(self, play: Play, p: Plan, source: Any, start: float = 0.0) -> None:
        """*play*'s HLS begun from *source* (a file, or a ``Pipe``'s
        read)."""
        folder = self._room(play, p)
        play.coded = p.video == "h264"
        play.hls = _Hls(folder, play.inside, AHEAD if play.coded and play.path else 0, play.coded)
        try:
            play.job = self._convert(source, play.hls, "hls", options_of(p, play.live), start=start)
        except own_convert.Failed as e:
            run_folder.remove(folder)
            log.warning("server: HLS could not be begun (%s)", e)
            raise _api_error(501, "no_converter", "the server could not begin to make it") from e
        log.info("server: %s made into HLS (%s, %s picture, %s sound)",
                 "a file" if play.path else "a live stream" if play.live else "a film's stream",
                 p.how, p.video or "no", p.audio or "no")

    def _room(self, play: Play, p: Plan) -> str:
        """*play*'s folder made, as many plays of its kind as may run
        counted (503), the folder there (503) and room on the disk (507)."""
        coded = p.video == "h264"          # a sound made over costs as little as a copy
        key = K_CONVERT if coded else K_REMUX
        store = getattr(self.api, "store", None)
        limit = DEFAULTS[key]
        if store is not None and hasattr(store, "lock"):
            with store.lock:
                limit = job_limit(store.settings, key)
        with self._lock:
            busy = sum(1 for x in self._by_id.values() if x.how != FILE and x.coded == coded and x.making)
        if busy >= limit:
            raise _api_error(503, "busy", "the server is converting as much as it can",
                             headers={"Retry-After": "30"}, limit=limit)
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
        run_folder.hold(folder)
        play.folder = folder
        return folder

    def begin_fed(self, dev: Any, iid: str, p: Plan, feed: Callable[[Any], Any], *,
                  live: bool, duration: float | None = None,
                  drawn: tuple[Any, ...] = ()) -> tuple[Play, str]:
        """A fed play for *dev* (the module's "Fed plays"): (it, its key).
        *feed(pipe)* starts handing the stream to the Pipe and gives what
        ``close()`` stops it with; the device's play before ended."""
        if p.how == FILE or not (p.video or p.audio):
            raise _api_error(415, "cannot_play", "nothing to make HLS of")
        _able(p)
        key = secrets.token_urlsafe(16)
        play = Play("p_" + secrets.token_hex(10), key_digest(key), dev.id, iid, "", p.how,
                    self._clock(), duration=duration, live=live, drawn=drawn, burn=p.burn,
                    height=p.height)
        with self._lock:
            old = [x for x in self._by_id.values() if x.device_id == dev.id]
        for x in old:
            self.end(x)
        pipe = Pipe()
        with self._launch:
            self._make(play, p, pipe.read)
            with self._lock:
                self._by_id[play.id] = play
        # Until its feed is there, the pipe itself is what ends it.
        play.feed = pipe
        try:
            fed = feed(pipe)
        except Exception:
            self.end(play)
            raise
        play.feed = _Both(fed, pipe)
        if play.ended:                  # ended while its feed began
            play.feed.close()
        self._watch()
        return play, key

    def probe_head(self, data: bytes) -> Media:
        """What a stream holds, by its first bytes *data* (a film read from
        a provider): written to a file of its own, 0600 in this server's
        folder, looked into, removed. An MPEG-TS says no length: the file's
        end is not the film's."""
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
            media = media_from(self._look(path))
            if media.video == "h264":
                head = h264_head.of_mp4(own_convert.opening(path))
                media = replace(media, interlaced=bool(head and head.interlaced))
            return replace(media, duration=None) if "ts" in media.containers else media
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
        play.inside = {t.index: server_subtitles.Growing() for t in play.subs
                       if t.source == server_subtitles.INSIDE}
        if p.video and play.start > 0:
            play.begins = self._keyframe(play.path, play.start)
        try:
            size = os.stat(play.path).st_size
        except OSError:
            size = 0
        play.rate = p.bitrate + SOUND_BITS if p.bitrate else server_subtitles.bandwidth(p.how, size, media.duration)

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
        """*play* over: what makes it stopped - at once, the player's own
        end not waited for -, its folder gone."""
        with self._lock:
            play.ended = True
            self._by_id.pop(play.id, None)
        traffic = getattr(getattr(self.api, "home", None), "media_traffic", None)
        if traffic is not None:
            traffic.files.left(play.device_id, play.path)
        if play.job is not None:
            play.job.kill()
        feed, play.feed = play.feed, None
        if feed is not None:
            try:
                feed.close()
            except Exception:  # noqa: BLE001 - the play ends whatever its feed does
                log.debug("server: a play's feed did not close", exc_info=True)
        if play.hls is not None:
            play.hls.close()
        if play.folder:
            run_folder.remove(play.folder)

    def all(self) -> list[Play]:
        with self._lock:
            return list(self._by_id.values())

    # -- its thread ------------------------------------------------------------------------
    def _watch(self) -> None:
        """The plays' thread, running while there is a play. It ends itself
        under the lock, where a play is added: one that came just as it gave
        up found it alive still and was never looked at - idle for ever, its
        conversion with it."""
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
        one that could not be made said so; one making HLS stopped when the disk
        is too full."""
        now = self._clock()
        store = getattr(self.api, "store", None)
        for play in self.all():
            idle = LIVE_IDLE_S if play.live and play.coded else IDLE_S
            if now - play.seen > idle or (store is not None and store.get(play.device_id) is None):
                self.end(play)          # idle, or its device no longer paired
                continue
            job = play.job
            if job is None:
                continue
            play.settle()
            if job.poll() is None and play.folder:
                try:
                    if shutil.disk_usage(play.folder).free < DISK_FLOOR:
                        play.failed, play.why = "disk_full", own_convert.why_key(own_convert.DISK_FULL)
                        job.kill()
                        if play.hls is not None:
                            play.hls.close()        # it may wait to be asked for more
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


class _Both:
    """What a fed play lets go of: its stream, and the pipe it comes by."""

    def __init__(self, fed: Any, pipe: Pipe) -> None:
        self._fed, self._pipe = fed, pipe

    def close(self) -> None:
        self._pipe.close()
        self._fed.close()


def _bits(path: str, media: Media) -> float:
    """The bits a second of the file at *path* in all, 0 when not known."""
    try:
        return os.stat(path).st_size * 8 / media.duration if media.duration else 0.0
    except OSError:
        return 0.0


def view(play: Play) -> dict[str, Any]:
    """A play as its device is told it (never its key, never a path):
    ``start`` where its HLS really begins, ``subtitles`` its tracks,
    ``drawable`` those that are pictures - shown only drawn into the video
    (``burn``) -, ``why`` it failed as the app's own words' key."""
    from . import server_subtitles
    play.settle()
    out: dict[str, Any] = {"play": play.id, "how": "file" if play.how == FILE else "hls",
                           "duration": play.duration, "expires_idle": int(IDLE_S),
                           "subtitles": [server_subtitles.view(t) for t in play.subs]}
    if play.how != FILE:
        out.update(work=play.how, start=play.begins, making=play.making, done=play.done,
                   failed=play.failed or None, why=play.why or None,
                   max_height=play.height or None)
    if play.drawn and own_convert.makes_pictures():
        out.update(drawable=[{"burn": t.index, "lang": t.lang or None, "forced": t.forced,
                              "name": t.title or server_subtitles.name_of(t.lang) or "Subtitles"}
                             for t in play.drawn], burn=play.burn)
    return out


def wait_for(play: Play, name: str, clock: Callable[[], float] = time.monotonic,
             wait: float | None = None) -> str | None:
    """The path of *name* in *play*'s folder once it is made - the
    playlist waited for up to *wait* (FIRST_WAIT_S) while the play starts -,
    or None."""
    path = os.path.join(play.folder, name)
    if play.hls is not None:
        play.hls.asked(name)
    play.settle()
    wait = FIRST_WAIT_S if wait is None else wait
    # The master playlist comes last of a play's first files, a moment after.
    deadline = clock() + (wait if name in ("index.m3u8", "master.m3u8") else 0.0)
    while True:
        if os.path.isfile(path) and not os.path.islink(path):
            return path
        if play.ended or play.failed or not play.making or clock() >= deadline:
            play.settle()
            return path if os.path.isfile(path) and not os.path.islink(path) else None
        time.sleep(0.2)
