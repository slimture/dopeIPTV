"""The app's own player (dopeplayer) behind the names the app uses for a
player core: ``MPV`` with its properties, commands and events, and
``MpvRenderContext``. mpv itself is not used, loaded or needed.

What dopeplayer cannot do yet is said once in the log and refused where the
app asks whether it worked - never pretended (_NOT_YET). A stream's network options
(the bridge, headers, certificates) are the exception: a stream whose
options do not take is not opened at all.

Two threads per core: one waits for pictures, one runs what the app asks
for in order and tells it what happened. ``play`` and the setters come back
at once.
"""
from __future__ import annotations

import concurrent.futures
import ctypes
import math
import os
import queue
import re
import sys
import threading
import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import dopeplayer

from ..core import commands, key_check, net_bridge, privacy, simulate
from ..core.log import log
from ..core.platform_macos import thread_first
from ..core.own_convert import why_key
from ..i18n import tr
from .channel_memory import ChannelMemory
from .own_player import OwnPlayer
from .play_log import PlayLog, clean

_FORMAT = 6         # DOPE_REASON_FORMAT: what came cannot be played, however often it is asked for
#: DOPE_REASON_KEY: what is encrypted, and its key missing or not the one.
_KEY = 13
#: The DRMs only a licensed player opens, by their DOPE_SYSTEM bit.
_DRMS = ((2, "Widevine"), (4, "PlayReady"), (8, "FairPlay"))
#: python-mpv's numbers for what the app listens to.
_EVENTS = {"start-file": 6, "end-file": 7, "file-loaded": 8, "log-message": 2, "seek": 20, "playback-restart": 21}
_TICK = 0.05

MPV_VERSION = (2, 5)
backend = None


class MpvEventEndFile:
    EOF, RESTARTED, ABORTED, QUIT, ERROR, REDIRECT = range(6)


class ErrorCode:
    @staticmethod
    def human_readable(error: Any) -> str:
        return str(error or "playback failed")


def MpvGlGetProcAddressFn(function: Callable) -> Callable:
    return function


#: Options the app reads before it has set them.
_DEFAULTS: dict[str, Any] = {
    "aid": "auto", "sid": "auto", "secondary-sid": "no", "vid": "auto", "volume": 100.0, "mute": False,
    "start": "none", "keep-open": "no", "loop-file": "no", "sub-visibility": True, "secondary-sub-visibility": True,
    "ao": [], "audio-device": "auto", "hwdec": "no", "tls-verify": False, "tls-ca-file": "", "http-proxy": "",
    "user-agent": "", "referrer": "", "http-header-fields": [], "demuxer-lavf-o": {}, "force-media-title": "",
    "slang": [], "alang": [], "audio-delay": 0.0, "sub-delay": 0.0, "deinterlace": "no", "sharpen": 0.0,
    "af": [], "vf": [], "equalizer": "", "night-mode": "no", "replaygain": "no", "volume-boost": 1.0, "sub-files": [], "script-opts": {}, "cache": "auto", "glsl-shaders": [], "stream-record": "",
    "follow-schemes": "", "max-behind": "", "max-height": "", "hls-bitrate": "", "reconnect": "yes", "audio-spdif": "", "tone-mapping": "auto", "target-peak": "auto", "sub-forced-events-only": False,
    "video-sync": "audio", "display-fps-override": 0.0, "visualizer": "no", "visualizer-color": "",
}
#: What dopeplayer does not do, each with the values that ask for nothing.
#: Any other value is refused, as mpv refuses what it does not have.
_NOT_YET: dict[str, tuple] = {
    "vid": ("auto", "no", False), "af": ("", []), "vf": ("", []), "lavfi-complex": ("",),
    "replaygain": ("no", False, "track", "album"),
    "glsl-shaders": ("", []), "interpolation": ("no", False),
    "audio-files": ("", []),
    # Followed, but only these of what mpv knows.
    "tone-mapping": ("auto", "", "bt.2390", "clip", "mobius", "reinhard", "hable"),
    "video-sync": ("", "audio", "display-resample", "display-vdrop"),
    "rtsp-transport": ("tcp", "udp"),   # TCP, or UDP where the server has no TCP; or UDP
}
#: Taken without a word: what the player sees to by itself, and what only
#: mpv needs told. Everything else it has never heard of is refused.
_TAKEN = frozenset((
    "cache-secs", "cache-on-disk", "cache-pause-wait", "network-timeout", "vo", "terminal", "idle", "ytdl",
    "image-display-duration", "subs-fallback", "teletext-page", "video-latency-hacks", "index",
    "ab-loop-a", "ab-loop-b", "http-header-fields-append", "keepaspect", "video-aspect-override",
    "stream-lavf-o", "hls-bitrate", "sub-vsfilter-bidi-compat", "demuxer-lavf-format", "demuxer-lavf-hacks",
    "demuxer-max-bytes", "demuxer-readahead-secs", "demuxer-max-back-bytes", "demuxer-lavf-analyzeduration",
    "demuxer-lavf-probesize", "demuxer-donate-buffer", "demuxer-seekable-cache"))
#: Those of them that do something. The rest are a no to who asks what the
#: player takes (Nerd's checks, on a core that never plays).
_FOLLOWED = frozenset(("ab-loop-a", "ab-loop-b", "http-header-fields-append", "keepaspect", "video-aspect-override",
                       "hls-bitrate", "demuxer-max-back-bytes"))
#: What the app offers a choice of and the player cannot do: shown as such
#: (media/players.lacks).
_LACKS = frozenset((
    "interpolation", "glsl-shaders", "demuxer-lavf-probesize", "demuxer-max-bytes", "cache-secs",
    "network-timeout", "reconnect-delay-max"))
if not hasattr(dopeplayer.Player, "equalizer"):     # one from before it did anything to the sound
    _LACKS |= {"af", "replaygain"}
if sys.platform == "darwin":        # its sound output sends nothing untouched yet
    _LACKS |= {"audio-spdif"}
#: The sound that can go untouched to an amplifier, as mpv and the player both name it.
_UNTOUCHED = frozenset(("ac3", "eac3", "dts", "dts-hd", "truehd"))
#: The names mpv and FFmpeg give the formats, which the app knows.
_CODECS = {"Mpeg2Video": "mpeg2video", "MPEG": "mp2", "MP3": "mp3", "AAC": "aac", "H264": "h264", "Hevc": "hevc", "Vp8": "vp8", "Vp9": "vp9", "Av1": "av1", "AC-3": "ac3", "E-AC-3": "eac3", "AC-4": "ac4", "DVB": "dvb_subtitle", "CEA-608": "eia_608", "CEA-708": "eia_708",
           "Teletext": "dvb_teletext", "SRT": "subrip", "Tx3g": "mov_text", "Pgs": "hdmv_pgs_subtitle", "VobSub": "dvd_subtitle"}

#: What moves in time: its name in the player, what it is from the start, and how far it goes.
_TIMING = {"speed": ("speed", 1.0, 0.25, 4.0), "audio-delay": ("audio-delay", 0.0, -10.0, 10.0),
           "sub-delay": ("text-delay", 0.0, -60.0, 60.0)}
#: What is done to the sound: the listener's own (MPV._apply_sound). It has a
#: word for each, and takes no filters.
_SOUND = frozenset(("equalizer", "night-mode", "replaygain"))
#: How the picture is drawn: told to the player as one (MPV._apply_picture).
_PICTURE = frozenset((
    "deinterlace", "keepaspect", "video-aspect-override", "sharpen", "tone-mapping", "target-peak", "video-sync",
    "display-fps-override", "visualizer", "visualizer-color"))
#: How subtitles look, as mpv says it, before the app has set it.
_LOOK = {"sub-scale": 1.0, "sub-pos": 100.0, "sub-color": "#FFFFFF", "sub-back-color": "#00000000",
         "sub-border-style": "outline-and-shadow"}
#: The subtitle files the player reads, and the language a file's name says it is in.
_TEXT_FILE = re.compile(r".*?(?:[._-]([a-z]{2,3}))?\.(?:srt|vtt|ass|ssa|sub|ttml|dfxp)$", re.I | re.S)
#: The names mpv gives what a stream is packed in.
_CONTAINERS = {"MPEG-TS": "mpegts", "Matroska": "matroska,webm", "MP4": "mov,mp4,m4a,3gp,3g2,mj2", "HLS": "hls",
               "DASH": "dash", "RTSP": "rtsp", "WebVTT": "webvtt", "MPEG": "mp3", "ADTS": "aac", "AC-3": "ac3",
               "E-AC-3": "eac3", "FLAC": "flac"}

#: Whose fault it is, as the player says it (DOPE_FAULT in dopeplayer.h).
# How the player names the way to the card, and hwdec-current's name for it.
_CARDS = (("VideoToolbox", "videotoolbox"), ("(D3D11VA)", "d3d11va"), ("(VA-API)", "vaapi"))
#: How the player's error begins when no sound output opens (player/src/audio/output.rs),
#: and how long that lasts before it is told: a device being changed is back sooner.
_NO_OUTPUT = "Ljudkortet: "
SOUNDLESS_S = 3.0
#: The player's words where no sound of a stream can be played (player/src/player/mod.rs).
#: The format's name comes from the stream: a name's own signs alone.
_NO_FORMAT = re.compile(r"ljudet går inte att spela: ([A-Za-z0-9][A-Za-z0-9/_+ ().-]{0,59}) stöds inte")
#: Sound that has played this long without its picture is what plays.
SOUND_ALONE_S = 3.0
_FAULTS = {1: "the connection", 2: "the server", 3: "the stream", 4: "too slow", 5: "the account"}

_said: set[str] = set()
_memory = ChannelMemory()


def _once(what: str) -> None:
    if what not in _said:
        _said.add(what)
        log.info("dopeplayer: %s", what)


def _for_log(words: str) -> str:
    """The player's own words, with no server named while a private playback is on."""
    return clean(words) if privacy.withheld() else words


_listed: tuple[float, list[dict]] = (-1e9, [])


def _outputs() -> list[dict]:
    """The outputs under the names the app keeps. Asked for at most every few
    seconds: the sound server may take its time."""
    global _listed
    if time.monotonic() - _listed[0] > 3:
        found = [{"name": "alsa/" + o.id.decode("utf-8", "replace"), "description": o.name.decode("utf-8", "replace")}
                 for o in dopeplayer.outputs()]
        _listed = (time.monotonic(), [{"name": "auto", "description": "Autoselect device"}, *found])
    return _listed[1]


def _on(value: Any) -> bool:
    return value is True or str(value).lower() in ("yes", "true", "1")


def _number(value: Any, otherwise: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return otherwise


def heard(level: float) -> float:
    """A volume of *level* per cent as the player takes it: it squares what
    it is given, and the app's numbers have always been cubed (mpv's way), so
    a level sounds as it did in every version before."""
    return max(0.0, level / 100) ** 1.5


def _known(name: str, value: Any, asked: bool = False) -> None:
    """Raises, as mpv does, for an option the player does not follow -
    where somebody *asked* whether it does, also for what is only let pass."""
    if asked and name in _TAKEN - _FOLLOWED:
        raise AttributeError(f"{name} does nothing in dopeplayer")
    plain = _NOT_YET.get(name)
    if name == "audio-spdif":
        known = set(_words(value)) <= _UNTOUCHED and (not value or name not in _LACKS)
        what = name
    elif name == "equalizer":
        known, what = not value or len(bands := _words(value)) == 10 and all(abs(_number(b, math.nan)) <= 12 for b in bands), name
    elif name == "audio-files-append":
        known, what = MPV.separate_sound and str(value).startswith(("http://", "https://")), name
    elif plain is None:
        known = name in _DEFAULTS or name in _TIMING or name in _LOOK or name in _TAKEN or name in _READ
        what = name
    else:
        known = any(value == p and isinstance(value, bool) == isinstance(p, bool) or str(value) == str(p)
                    or isinstance(p, float) and _number(value, math.nan) == p for p in plain)
        # The value only as a plain word: a path or an address is not the log's.
        what = f"{name}={value}" if re.fullmatch(r"[\w.,#-]{1,30}", str(value)) else name
    if not known:
        _once(f"{what} is not in the player yet")
        raise AttributeError(f"{name} is not in dopeplayer yet")


def _words(value: Any) -> list[str]:
    parts = value.split(",") if isinstance(value, str) else value or []
    return [str(p).strip() for p in parts if str(p).strip()]


def _keys(demuxer: Any) -> str:
    """The stream's keys, given to FFmpeg's reader, as dopeplayer takes them."""
    given = demuxer if isinstance(demuxer, dict) else {}
    many = str(given.get("decryption_keys") or "")
    return many.replace(":", ",").replace("=", ":") or str(given.get("decryption_key") or "")


def _key_server(options: dict[str, Any]) -> str:
    """Whom the player may ask for a locked stream's keys: a server the stream
    itself names ("stream") only through the app's bridge, which judges where
    that lands, and with none of the source's own headers that hold a login,
    which would go there too. Else only one the app has given."""
    fields = options["http-header-fields"]
    lines = [fields] if isinstance(fields, str) else fields or []
    headers = {name.strip(): value.strip() for name, _colon, value in (str(line).partition(":") for line in lines)}
    if options["referrer"]:
        headers["Referer"] = str(options["referrer"])
    # The player keeps these two to the stream's own server.
    others = {k: v for k, v in headers.items() if k.lower() not in ("authorization", "cookie")}
    return "stream" if options["http-proxy"] and not net_bridge.split_headers(others)[1] else "given"


def _lock_words(info: Any, reason: int) -> str:
    """Why a locked stream does not play, in the app's words: "" where the
    player's own reason says it better."""
    # A system this computer does not have is named below, not a server that failed.
    if dopeplayer.LICENSE_GRANTED < getattr(info, "license", 0) != dopeplayer.LICENSE_UNSUPPORTED:
        return tr("diag_license_failed")
    lock = getattr(info, "protection", 0)
    names = [name for bit, name in _DRMS if lock & bit]
    if reason == _KEY and names and not lock & dopeplayer.SYSTEM_CLEARKEY:
        return tr("diag_protected", drm=" / ".join(names))
    return ""


def _most_bits(value: Any) -> str:
    """hls-bitrate as the player's highest: "min" is the lowest there is."""
    return "1" if value == "min" else str(int(_number(value))) if _number(value) > 0 else ""


def _rewinds(url: str, back: Any, own: str) -> int:
    """How many MB of a channel the player keeps in its memory to go back in:
    what the app asks of a player that rewinds by itself, a whole number of
    bytes. What it says of every other stream ("50MiB") is mpv's own habit, and
    the app's buffer on disk (*own*) has it all already."""
    if type(back) is not int or back <= 0 or "://" not in url or own and url.startswith(own):
        return 0
    return min(8192, math.ceil(back / (1 << 20)))


def _sound_headers(options: dict[str, Any]) -> dict[str, str]:
    """Who asks and from where, to the sound's own address too. Nothing else
    of the picture's headers: they may open an account."""
    headers = {"User-Agent": str(options["user-agent"] or ""), "Referer": str(options["referrer"] or "")}
    for line in options["http-header-fields"] or []:
        name, _colon, value = str(line).partition(":")
        if name.strip().lower() == "x-forwarded-for":
            headers["X-Forwarded-For"] = value.strip()
    return {name: value for name, value in headers.items() if value}


def _file_options(text: str) -> dict[str, Any]:
    """loadfile's options: ``a=b,c=%3%x,y``."""
    out, at = {}, 0
    while at < len(text):
        name, eq, _rest = text[at:].partition("=")
        if not eq:
            break
        at += len(name) + 1
        counted = re.match(r"%(\d+)%", text[at:])
        if counted:
            at += counted.end()
            raw = text[at:].encode()[:int(counted[1])]
            value = raw.decode("utf-8", "replace")
        else:
            value = text[at:].split(",", 1)[0]
        out[name] = value
        at += len(value) + 1
    return out


class _ForFile:
    """Options for what plays now alone: the next stream has the ones from
    before, but where the app has set another meanwhile."""

    def __init__(self, core: MPV) -> None:
        self._core = core

    def __getitem__(self, name: str) -> Any:
        return self._core[name]

    def __setitem__(self, name: str, value: Any) -> None:
        core = self._core
        before = core._options.get(name, _observe_nothing)
        core[name] = value
        core._for_file[name] = (core._options.get(name), core._for_file.get(name, (None, before))[1])


class MPV:
    #: Another subtitle, and a second, are chosen without reading anything again.
    changes_text_freely = True
    #: An adaptive stream's versions are its own to choose among, up to a bitrate:
    #: there is no list for the app to choose a picture's size from.
    lists_variants = False
    #: A picture's sound from an address of its own (a web page's, core/ytdlp.py).
    separate_sound = hasattr(dopeplayer.Player, "buffer")       # as old as that
    #: An adaptive stream's most lines are an option of its own (core/hls_cap.py).
    takes_height = True
    #: It connects again by itself, and is told not to ("reconnect").
    own_reconnect = True
    #: How far behind a channel it plays is one option of its own (core/live_latency.py).
    own_distance = True
    #: Not seekable says only that a stream has no length, not that it is live.
    unsure_of_archives = True
    lacks = _LACKS
    #: It draws sound as a figure by itself: "visualizer", no filter graph.
    draws_sound = True
    #: Equaliser, night mode and more than full volume are words of its own, no filters.
    shapes_sound = "af" not in _LACKS
    #: A list that only names another address is followed as far as it is told (core/net_bridge.follow_schemes).
    follows_lists = True
    #: It can record without playing (core/own_recorder.py).
    records = hasattr(dopeplayer.Player, "recording")

    def __init__(self, **options: Any) -> None:
        self._options: dict[str, Any] = {}
        self._lock = threading.RLock()          # the player and its drawing
        self._player: dopeplayer.Player | None = None
        self._device = ""
        self._network: dict[str, str] = {}      # as dopeplayer has them now
        self._headers: set[str] = set()
        self._for_file: dict[str, tuple[Any, Any]] = {}
        self._files: dict[int, str] = {}        # the subtitle files added to what plays, by their id
        self._listeners: list[tuple[Callable, frozenset[str]]] = []
        self._observers: list[list] = []        # [name, handler, last value]
        self._drawers: list[MpvRenderContext] = []
        self._overlays: dict[int, tuple] = {}
        self._signs = threading.Lock()          # those, and the player they go to: never held while drawing
        self._todo: queue.SimpleQueue = queue.SimpleQueue()
        self._entry = self._playing = 0
        self._opened = -1                       # the entry the player really has open
        self._file: dict[str, Any] = {}
        self._path: str | None = None
        self._coming: tuple[str, dict[str, Any]] | None = None  # the song after this one
        self._blind = False                     # the sound alone, though there is a picture
        self._passed = 0                        # how many it has gone on to by itself
        self._title = ""                        # what the app calls the one it went on to
        self._error = ""
        self._paused = self._eof = False
        self._idle = True
        self._loaded = self._restarted = False
        self._zero: float | None = None
        self._start = 0.0
        self._starts = False                    # the player opens there by itself
        self._shown = 0
        self._numbers: dict[tuple[int, int], int] = {}
        self._seeking: float | None = None
        self._state = dopeplayer.State(position=-1, duration=-1, first_frame_ms=-1)
        self._media = dopeplayer.Media()
        self._info = dopeplayer.Info(av_sync=math.nan)
        self._tracks: list = []
        self._loud = False
        self._locked = self._misfit = False     # it plays with keys, which do not fit
        self._keeps = 0                         # MB of the channel kept to go back in
        self._untouched = ""                    # what it said of sound sent as it is
        self._soundless: float | None = None    # since when no sound output could be opened
        self._mute_format = ""                  # the sound's format, where none of it can be played
        self._decodes = "no"                    # who decodes, as mpv's hwdec-current says it
        self._card = "vulkan"
        self._learning = ""                     # the channel's address, for its memory
        self._behind: tuple = ("", "", None)    # the app's buffer, the channel it holds, and its trouble
        self._over: Callable[[], bool] | None = None    # whether that buffer has given its provider up
        self._dry: float | None = None          # since when nothing is left of what it held
        self._stood = -1.0                      # where it stood then
        self._sound_from: float | None = None   # where sound alone began, its picture not come
        self._unseen = False                    # so long that it plays, without one
        self._blamed = self._fault = 0          # the trouble told to the player, and whose fault it says it is
        self._closed = False
        self._memory_file: int | None = None    # a private subtitle
        self._packing: threading.Thread | None = None   # a picture being saved
        self._heard = 0                         # the last event of its journal
        self._diary = PlayLog()
        self._simulated = 0                     # which journey the player was given (core/simulate.py)
        self._badge: Any = None                 # what is simulated, in the picture
        self._size = (0, 0)
        self._waiter_out = threading.Event()    # the picture thread is not in the player
        self._waiter_go = threading.Event()
        self._stir = threading.Event()          # it looks again whether it has something to do
        self._show: Any = None                  # the player's own thread, when it shows the picture (picture_to)
        self._shows = threading.Lock()          # which player that thread has
        self._threads: list[threading.Thread] = []
        self._asked = False                     # only asked what it takes
        for name, value in options.items():
            self[name] = value
        if options.get("vo") == "null" and options.get("ao") == "null":
            self._asked = True                  # no player, no sound card, unless it is given something to play
        else:
            self._begin()

    def _begin(self) -> None:
        self._asked = False
        self._open_player()
        self._threads = [threading.Thread(target=run, daemon=True, name=f"dopeplayer-{name}")
                         for name, run in (("pictures", self._pictures), ("work", self._work))]
        for thread in self._threads:
            thread.start()

    # -- options and properties ---------------------------------------------------

    def __setitem__(self, name: str, value: Any) -> None:
        name = name.replace("_", "-").removeprefix("file-local-options/").removeprefix("options/")
        self._alive()
        if name == "pause":
            self._paused = _on(value)
            self._diary.moved()
            self._todo.put(self._apply_pause)
            return
        if name == "chapter":
            self._to_chapter(int(value))
            return
        _known(name, value, self._asked)
        if name == "demuxer-lavf-o" and isinstance(value, str):
            value = _file_options(value)
        if name == "stream-record":
            self._record(str(value or ""))
            return
        if name in _LOOK:
            self._look_of(name, value)
        if name in ("secondary-sid", "secondary-sub-visibility"):
            self._second(name, value)
            return
        self._options[name] = value
        if name in ("volume", "mute", "volume-boost", "ao"):
            self._todo.put(self._apply_volume)
        elif name in _SOUND:
            self._todo.put(self._apply_sound)
        elif name in _PICTURE:
            self._todo.put(self._apply_picture)
        elif name in _TIMING:
            self._todo.put(self._apply_timing)
        elif name == "audio-spdif":
            self._todo.put(self._apply_untouched)
        elif name == "audio-device":
            self._todo.put(self._apply_output)
        elif name in ("ab-loop-a", "ab-loop-b"):
            self._todo.put(self._apply_loop)
        elif name == "max-behind":
            self._todo.put(self._apply_distance)
        elif name in ("aid", "sid", "sub-visibility", "alang", "slang", "sub-forced-events-only"):
            self._todo.put(self._apply_tracks)

    def by_hand(self, name: str) -> None:
        """The person changes *name* (the player's word for it) in the app itself."""
        def let_go() -> None:
            own = getattr(self._player, "let_go", None)
            if callable(own):
                own(name)
        self._todo.put(let_go)

    def __getitem__(self, name: str) -> Any:
        return self._get(name.replace("_", "-").removeprefix("options/"))

    def __setattr__(self, name: str, value: Any) -> None:
        if name.startswith("_"):
            object.__setattr__(self, name, value)
        else:
            self[name] = value

    @property
    def file_local(self) -> _ForFile:
        return _ForFile(self)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return self._get(name.replace("_", "-"))

    def _alive(self) -> None:
        if self.__dict__.get("_closed"):
            raise RuntimeError("the player is closed")

    def check_core_alive(self) -> None:
        self._alive()

    def _get(self, name: str) -> Any:
        self._alive()
        reader = _READ.get(name)
        if reader is not None:
            return reader(self)
        if name in self._options:
            return self._options[name]
        if name in _DEFAULTS:
            return _DEFAULTS[name]
        raise AttributeError(f"dopeplayer has no {name}")

    def _wish(self, name: str) -> Any:
        """An option as the app set it, whatever plays."""
        return self._options.get(name, _DEFAULTS[name])

    # -- what the app asks for ----------------------------------------------------

    def play(self, url: str) -> None:
        self._load(url, {})

    def loadfile(self, url: str, mode: str = "replace", **options: Any) -> None:
        self.command("loadfile", url, mode, "-1", ",".join(f"{k}={v}" for k, v in options.items()))

    def command(self, name: str, *args: Any) -> None:
        self._alive()
        run = getattr(self, "_do_" + name.replace("-", "_"), None)
        if run is None:
            _once(f"the command {name} is not in the player yet")
            raise RuntimeError(f"{name} is not in dopeplayer yet")
        run(*args)

    def command_async(self, name: str, *args: Any) -> concurrent.futures.Future:
        done: concurrent.futures.Future = concurrent.futures.Future()
        if name == "screenshot-to-file":        # a big picture takes a while to pack
            self._alive()
            path, what = str(args[0]), str(args[1]) if len(args) > 1 else "subtitles"
            self._todo.put(lambda: self._start_picture(path, what, done))
            return done
        self.command(name, *args)
        done.set_result(None)
        return done

    def _do_loadfile(self, url: str, mode: str = "replace", *rest: Any) -> None:
        if mode != "replace" and (mode != "append" or not self.shapes_sound):
            raise RuntimeError("dopeplayer keeps no playlist")
        options = _file_options(str(rest[-1])) if rest else {}
        for name, value in options.items():
            _known(name, value)
        if "demuxer-lavf-o" in options:
            options["demuxer-lavf-o"] = _file_options(options["demuxer-lavf-o"])
        if "http-header-fields-append" in options:
            headers = self._wish("http-header-fields") or []
            options["http-header-fields"] = [*([headers] if isinstance(headers, str) else headers),
                                             options.pop("http-header-fields-append")]
        if mode == "append":
            entry = self._entry
            self._todo.put(lambda: self._then(entry, url, options))
            return
        self._load(url, options)

    def _do_stop(self) -> None:
        with self._signs:
            self._entry += 1
            self._options["stream-record"] = ""
        self._todo.put(self._stop)

    def _record(self, path: str) -> None:
        """Records what plays, over the connection it plays from, or stops.
        Asked for before the stream is open, it begins as it opens."""
        with self._signs:
            player = self._player
            if self._opened == self._entry and player is not None:
                if not player.record(path or None) and path:
                    raise _not_recorded(player)
            self._options["stream-record"] = path

    # A recording with a connection of its own, and nothing played: on a core
    # made for it (core/own_recorder.py), with the network options set on it.

    def record_open(self, address: str, path: str | Callable[..., Any]) -> None:
        """*address* into *path*, or as MPEG-TS to a function given (name,
        bytes) from the player's thread, which reads no further until it is
        back; both empty ends it."""
        if self._player is None:
            self._open_player()
            self._set_network({**_DEFAULTS, **self._options})
        player = self._player
        assert player is not None
        if callable(path):
            player.set("record-format", "ts")
            if not player.convert(address, path):
                raise _not_recorded(player)
        elif not path:
            player.record(None)
        elif not player.record(path, address=address):
            raise _not_recorded(player)

    def record_read(self, read: Callable[[int], bytes], path: str) -> None:
        """What *read* gives (so many bytes at most, none at the end) into *path*."""
        if self._player is None:
            self._open_player()
        assert self._player is not None
        if not self._player.convert(read, path):
            raise _not_recorded(self._player)

    def recording(self) -> dopeplayer.Recording:
        assert self._player is not None
        return self._player.recording

    def record_error(self) -> str:
        return (self._player.record_error if self._player is not None else "") or ""

    def _overlay_add(self, oid: int, x: int, y: int, address: str, offset: int, _format: str,
                     width: int, height: int, stride: int) -> None:
        """A widget of the window over the picture. Its pixels are copied
        here, so that a player made later (another sound card) has them too."""
        pixels = ctypes.string_at(int(str(address).removeprefix("&")) + offset, stride * height)
        with self._signs:
            self._overlays[oid] = (oid, x, y, width, height, stride, pixels)
            if self._player is not None:
                self._player.overlay(*self._overlays[oid])

    def _overlay_remove(self, oid: int) -> None:
        with self._signs:
            if self._overlays.pop(oid, None) and self._player is not None:
                self._player.overlay(oid)

    # The player's picture is drawn on a thread of its own only by a player
    # that draws the window's widgets over it (video_thread.can_start).
    if hasattr(dopeplayer.Player, "overlay"):
        _do_overlay_add, _do_overlay_remove = _overlay_add, _overlay_remove

    def _do_playlist_clear(self) -> None:
        entry = self._entry
        self._todo.put(lambda: self._then(entry, None, {}))

    def _then(self, entry: int, url: str | None, options: dict[str, Any]) -> None:
        """What plays once this is over, with no gap between two songs; None: nothing."""
        if entry != self._entry or self._player is None or self._path is None or not (url or self._coming):
            return
        self._coming = None
        self._player.next(url)
        if url:
            self._coming = (url, options)

    def _went_on(self, player: dopeplayer.Player) -> None:
        """The song asked for has begun by itself: told as an end and a
        beginning, as when the app opens it."""
        coming, self._coming = self._coming, None
        with self._signs:
            if coming is None or self._entry != self._playing:
                return                          # something else is asked for already
            self._entry += 1
            entry = self._opened = self._entry
        url, options = coming
        self._end(MpvEventEndFile.EOF)
        self._path, self._file, self._playing = url, {**_DEFAULTS, **self._options, **options}, entry
        self._title = str(options.get("force-media-title") or "")
        self._loaded = self._restarted = self._eof = self._idle = False
        self._zero, self._start, self._seeking = None, 0.0, None
        with self._signs:
            self._numbers, self._files, self._tracks = {}, {}, []
        self._diary.opened(url)
        self._tell("start-file", playlist_entry_id=entry)

    def _do_ao_reload(self) -> None:
        pass                    # the sound card is opened again by the player itself

    # There are no scripts, so no script-message-to either: the app then
    # asks yt-dlp itself (embedded.has_ytdl_hook).

    # Subtitles. Read and chosen at once: the player takes them from any thread,
    # and the app asks right after whether it took.

    def _look_of(self, name: str, value: Any) -> None:
        """How subtitles look, told to the player there is."""
        if "color" in name and not re.fullmatch(r"#(?:[0-9a-f]{2})?[0-9a-f]{6}", str(value), re.I):
            raise ValueError(f"{name}: not a colour")
        with self._signs:
            if self._player is not None:
                self._dress(self._player, {name: value})

    def _dress(self, player: dopeplayer.Player, also: dict[str, Any]) -> None:
        look = {**_LOOK, **{n: self._options[n] for n in _LOOK if n in self._options}, **also}
        box = look["sub-border-style"] in ("background-box", "opaque-box")
        for name, value in (("text-size", f"{min(4.0, max(0.25, _number(look['sub-scale'], 1.0))):.3f}"),
                            ("text-position", f"{min(100.0, max(0.0, _number(look['sub-pos'], 100.0))):.2f}"),
                            ("text-color", str(look["sub-color"])),
                            ("text-background", str(look["sub-back-color"]) if box else "")):
            player.set(name, value)

    def _number_of(self, kind: int, own: int) -> int:
        """A track's number as the app knows it, from 1 for each kind."""
        with self._signs:
            if (kind, own) not in self._numbers:
                self._numbers[kind, own] = 1 + sum(k == kind for k, _ in self._numbers)
            return self._numbers[kind, own]

    def _own_id(self, kind: int, number: Any) -> int | None:
        want = int(_number(number, -1))
        return next((own for (k, own), n in list(self._numbers.items()) if k == kind and n == want), None)

    def _second(self, name: str, value: Any) -> None:
        """The subtitle above the picture, beside the one below, or none."""
        wish = {n: self._wish(n) for n in ("secondary-sid", "secondary-sub-visibility")}
        wish[name] = value
        want = wish["secondary-sid"]
        off = want in ("no", False, "auto") or not _on(wish["secondary-sub-visibility"])
        own = None if want in ("no", False, "auto") else self._own_id(dopeplayer.TEXT, want)
        with self._signs:
            if self._player is not None and self._loaded:
                took = self._player.choose(dopeplayer.SECOND_TEXT, dopeplayer.OFF if off else -3 if own is None else own)
                if not took and not off:
                    raise ValueError("the second subtitle did not take")
        self._options[name] = value

    def _do_sub_add(self, path: str, how: str = "select", title: str = "", language: str = "") -> None:
        if path.startswith("hex://"):           # private: never on a disk (ui/subtitle_search.py)
            self._add_unwritten(bytes.fromhex(path[6:]), how, title, language)
            return
        named = _TEXT_FILE.match(path.partition("?")[0] if "://" in path else path)
        if "://" not in path and (named is None or not os.path.isfile(path)):
            raise RuntimeError("no subtitle file the player reads")
        with self._signs:
            if self._player is None or self._opened != self._entry:
                raise RuntimeError("nothing plays")
            own = self._add_text(self._player, path, title, language or (named and named[1]) or "")
        if how == "select":
            self["sid"] = self._number_of(dopeplayer.TEXT, own)

    def _add_unwritten(self, data: bytes, how: str, title: str, language: str) -> None:
        """Subtitles there is no file of, through one in memory that has no
        name anywhere. Where the system has no such thing it is a no."""
        if not hasattr(os, "memfd_create"):
            raise RuntimeError("no file in memory here")
        if self._memory_file is not None:
            os.close(self._memory_file)
        self._memory_file = os.memfd_create("text")
        os.write(self._memory_file, data)
        with self._signs:
            if self._player is None or self._opened != self._entry:
                raise RuntimeError("nothing plays")
            own = self._add_text(self._player, f"/proc/self/fd/{self._memory_file}", title or "-", language)
        if how == "select":
            self["sid"] = self._number_of(dopeplayer.TEXT, own)

    def _add_text(self, player: dopeplayer.Player, path: str, title: str = "", language: str = "") -> int:
        own = player.add_text(path, language.lower(), title or os.path.basename(path.partition("?")[0]))
        self._files[own] = path
        return own

    def _do_screenshot_to_file(self, path: str, what: str = "subtitles", *_more: Any) -> None:
        self.command_async("screenshot-to-file", path, what).result(10)

    def _start_picture(self, *what: Any) -> None:
        """On a thread of its own, which the player outlives (_picture_done)."""
        self._picture_done()
        self._packing = threading.Thread(target=self._picture_to, args=(self._player, *what), daemon=True,
                                         name="dopeplayer-still")
        self._packing.start()

    def _picture_done(self) -> None:
        if self._packing is not None:
            self._packing.join()
            self._packing = None

    @staticmethod
    def _picture_to(player: dopeplayer.Player | None, path: str, what: str, done: concurrent.futures.Future) -> None:
        try:
            png = player.still(what == "subtitles") if player is not None else None
            if not png:
                raise RuntimeError("no picture to save")
            with open(path, "wb") as f:
                f.write(png)
        except Exception as e:
            done.set_exception(e)
        else:
            done.set_result(None)

    def _do_change_list(self, name: str, how: str, value: str = "") -> None:
        if name == "sub-files":
            self._options[name] = [] if how == "clr" else [*self._wish(name), value]
            return
        if how in ("append", "add") and name != "script-opts":
            _once(f"{name} is not in the player yet")
            raise RuntimeError(f"{name} is not in dopeplayer yet")

    def _to_chapter(self, number: int) -> None:
        chapters = self._chapters()
        if not 0 <= number < len(chapters):
            raise ValueError("no such chapter")
        self._do_seek(chapters[number]["time"], "absolute")

    def _chapter(self) -> int | None:
        """The chapter that plays, from 0; -1 before the first."""
        starts = [c["time"] for c in self._chapters()]
        return sum(at <= self._state.position + 0.05 for at in starts) - 1 if starts else None

    def _do_seek(self, seconds: Any, how: str = "relative", *_exact: Any) -> None:
        kind = str(how).split("+")[0]
        self._todo.put(lambda: self._seek(float(seconds), kind))

    def _do_af(self, how: str, *_args: Any) -> None:
        if how not in ("remove", "del", "clr"):
            _once("sound filters are not in the player yet")
            raise RuntimeError("dopeplayer has no sound filters")

    def _load(self, url: str, extra: dict[str, Any]) -> None:
        self._alive()
        with self._signs:                       # a recording is of one stream: it ends with it
            self._entry += 1
            self._options["stream-record"] = ""
        self._options["secondary-sid"] = "no"
        for name, (local, before) in self._for_file.items():
            if self._options.get(name) == local:
                if before is _observe_nothing:
                    self._options.pop(name, None)
                else:
                    self._options[name] = before
        self._for_file = {}
        entry, options = self._entry, {**_DEFAULTS, **self._options, **extra}
        if not self._threads:
            self._begin()
        self._todo.put(lambda: self._open(entry, str(url), options))

    def terminate(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._waiter_go.set()
        self._stir.set()
        for thread in self._threads:
            if thread is not threading.current_thread():
                thread.join(10)
        if any(t.is_alive() for t in self._threads if t is not threading.current_thread()):
            # Closing a player a thread still is inside ends the app.
            log.warning("player: a thread of it did not end - the player is left open")
            return
        self._learnt()
        self._picture_done()
        with self._lock:
            with self._signs, self._shows:
                player, self._player = self._player, None
                if self._show is not None:
                    self._show.player(None)
            if player is not None:
                player.close()
        if self._memory_file is not None:
            os.close(self._memory_file)
            self._memory_file = None

    # -- events -------------------------------------------------------------------

    def event_callback(self, *names: str) -> Callable:
        def register(function: Callable) -> Callable:
            self._listeners.append((function, frozenset(names)))
            return function
        return register

    def register_event_callback(self, function: Callable) -> None:
        self._listeners.append((function, frozenset(_EVENTS)))

    def unregister_event_callback(self, function: Callable) -> None:
        self._listeners = [each for each in self._listeners if each[0] is not function]

    def observe_property(self, name: str, handler: Callable) -> None:
        self._observers.append([name, handler, _observe_nothing])

    def unobserve_property(self, name: str, handler: Callable) -> None:
        self._observers = [o for o in self._observers if o[0] != name or o[1] is not handler]

    def set_loglevel(self, level: str) -> None:
        self._loud = level != "no"

    def _tell(self, name: str, **data: Any) -> None:
        event = SimpleNamespace(event_id=SimpleNamespace(value=_EVENTS[name]), reply_userdata=0,
                                data=SimpleNamespace(**data) if data else None)
        for function, names in list(self._listeners):
            if name in names:
                self._safely(function, event)

    @staticmethod
    def _safely(function: Callable, *args: Any) -> None:
        try:
            function(*args)
        except Exception as e:
            log.debug("dopeplayer: a listener failed: %s: %s", type(e).__name__, e)

    # -- the picture thread -------------------------------------------------------

    def picture_to(self, show: Any) -> None:
        """The picture shown by the player's own thread (a dopeplayer.Show),
        or by whoever draws from here again (None). Told every new player this
        core makes, and off the one that goes."""
        with self._shows:
            old, self._show = self._show, show
            if old is not None:
                old.player(None)
            if show is not None and self._player is not None:
                show.player(self._player)
        self._stir.set()

    def picture_size(self, width: int, height: int) -> None:
        self._size = (width, height)

    def picture_pace(self) -> tuple[Any, float]:
        """(what plays - another one after a pause -, the ms from one
        picture to the next, 0 when that is not known)."""
        media = self._media
        ms = 1000 * media.rate_den / media.rate_num if media.rate_num and not self._paused else 0.0
        return (self._entry, self._paused), ms

    def _pictures(self) -> None:
        thread_first()
        shown = -1
        while not self._closed:
            show = self._show
            if show is not None or not self._waiter_go.is_set():
                self._waiter_out.set()
                self._stir.wait(1)
                self._stir.clear()
                continue
            self._waiter_out.clear()
            player = self._player
            if player is None:
                time.sleep(0.02)                # being made again
            elif player.wait_frame(100):
                show = self._show
                if show is not None:            # it took over meanwhile: this one is its
                    show.redraw()
                    continue
                before, shown = shown, player.state.shown
                for drawer in list(self._drawers):
                    drawer.new_frame(shown != before)
        self._waiter_out.set()

    def _open_player(self) -> None:
        device = self._wanted_device()
        if self._player is not None and device == self._device:
            return
        self._waiter_out.clear()
        self._waiter_go.clear()
        self._stir.set()
        self._picture_done()
        if self._player is not None:
            self._waiter_out.wait(5)
        with self._lock:
            with self._signs, self._shows:
                old, self._player = self._player, None
                if self._show is not None:
                    self._show.player(None)
            if old is not None:
                old.close()             # its connection first: some accounts allow one
            player = OwnPlayer(device or None, self)
            with self._signs:
                for each in self._overlays.values():
                    player.overlay(*each)
                with self._shows:
                    self._player = player
                    if self._show is not None:
                        self._show.player(player)
            self._device = device
            self._network, self._headers = {}, set()
            self._simulated = 0
        self._waiter_go.set()
        self._stir.set()

    # -- the work thread ----------------------------------------------------------

    def _work(self) -> None:
        while not self._closed:
            try:
                job = self._todo.get(timeout=_TICK)
            except queue.Empty:
                job = None
            if self._closed:
                return
            try:
                if job is not None:
                    job()
                self._look()
            except Exception as e:
                log.warning("dopeplayer: %s: %s", type(e).__name__, e)

    def _learnt(self) -> None:
        """Keeps what the player knows of the channel that plays, for next time."""
        if self._player is not None and self._learning:
            try:
                _memory.keep(self._learning, self._player.memory)
            except Exception as e:
                log.debug("channel memory: %s", type(e).__name__)

    def plays_channel(self, base: str, channel: str, trouble: Callable[[], int] | None = None,
                      over: Callable[[], bool] | None = None) -> None:
        """What is played from under *base* (the app's own rewind buffer, a new
        address each time) is *channel*: what is learnt is kept as the channel's.
        *trouble* says what is wrong with the provider behind it (core/stream_trouble),
        *over* that the buffer has given it up: nothing more comes."""
        self._behind, self._over = (base, channel, trouble), over

    def _blame(self, player: dopeplayer.Player) -> None:
        """Whose fault it is that the picture stands still, 0 while it moves."""
        base, _channel, trouble = self._behind
        if trouble is not None and self._relayed and self._path and self._path.startswith(base):
            wrong = trouble()
            if wrong != self._blamed:
                self._blamed = wrong
                player.set("relay-reason", str(wrong))
        fault = getattr(player, "fault", 0)
        if fault != self._fault:
            self._fault = fault
            self._diary.say(f"trouble: {_FAULTS.get(fault, 'unknown')}, reason {player.reason}" if fault else "the trouble is over", own=True)

    def _given_up(self, player: dopeplayer.Player, media: dopeplayer.Media) -> None:
        """The buffer gave its provider up: once what it held has been played,
        that is the end - said as one, so that the app goes on at once. The
        player asks a server again for as long as it takes, and this one has
        nothing more to give."""
        base = self._behind[0]
        if (self._path is None or self._eof or self._paused
                or self._loaded and not media.waiting and media.buffered > 0.1
                or self._over is None or not self._path.startswith(base) or not self._over()):
            self._dry = None
            return
        now, at = time.monotonic(), self._state.position
        # Nothing left and nothing moves: the end too, though it does not say it waits.
        unsaid = self._loaded and not media.waiting
        if self._dry is None or unsaid and at != self._stood:
            self._dry, self._stood = now, at
        if now - self._dry < (1.5 if unsaid else 0.5):
            return
        self._dry = None
        self._diary.say("the buffer has given up: the stream is over")
        if not self._loaded:
            why, reason = player.error or "the stream could not be opened", player.reason
            player.stop()
            self._fail(why, reason)
        elif str(self._file.get("keep-open", "no")) in ("yes", "always", "True"):
            self._at_end()
        else:
            player.stop()
            self._end(MpvEventEndFile.EOF)

    def _at_end(self) -> None:
        """It stands at its end, paused - in the player too, so that its clock
        stands and going back shows the picture there, paused."""
        self._eof = self._paused = True
        self._apply_pause()

    def _recall(self, url: str) -> None:
        """What was learnt of a channel, given to the player just before it opens."""
        base, channel, _trouble = self._behind
        if base and url.startswith(base):
            url = channel
        # What began in private stays out, also when private viewing ends before it does.
        self._learning = url if (channel == url or url.startswith(("http://", "https://"))) and not privacy.withheld() else ""
        if self._player is None or not hasattr(dopeplayer.Player, "memory"):
            self._learning = ""
            return
        known = _memory.recall(url) if self._learning else ""
        try:
            self._player.set("memory", known)
        except ValueError:
            self._player.set("memory", "")
        if known:
            self._diary.say(f"remembers the channel: {known}")

    @staticmethod
    def _slow_to_open(target: str) -> bool:
        """A file is opened once before any lock is held: a share or a disk
        that sleeps keeps this thread waiting, and not the window. True when
        *target* is a file; what the player cannot open it says itself."""
        if "://" in target or not os.path.isfile(target):
            return False
        try:
            with open(target, "rb"):
                return True
        except OSError:
            return False

    def _open(self, entry: int, url: str, options: dict[str, Any]) -> None:
        if entry != self._entry:
            return                      # a newer one is already asked for
        self._learnt()
        self._decodes, self._untouched, self._soundless, self._mute_format = "no", "", None, ""
        if (self._player is not None and self._path is not None
                and _here(url) and not _here(self._path)):
            # The app's own buffer reads the provider next, and begins once this
            # is told as ended: closed before it is said.
            self._player.stop()
        self._end(MpvEventEndFile.ABORTED)
        self._path, self._file, self._info = url, options, dopeplayer.Info(av_sync=math.nan)
        self._playing, self._coming, self._title = entry, None, ""
        self._loaded = self._restarted = self._eof = self._idle = False
        self._sound_from, self._unseen = None, False
        self._zero = None               # a channel's time at its first picture
        self._numbers, self._files, self._tracks, self._seeking = {}, {}, [], None
        self._locked, self._misfit = bool(_keys(options["demuxer-lavf-o"])), False
        self._start = max(0.0, _number(options.get("start")))
        if self._player is not None:
            self._listen(self._player)      # the last of the channel before, under its own number
            self._diary.say("changes")
        self._diary.opened(url)
        self._tell("start-file", playlist_entry_id=entry)
        try:
            self._open_player()
            assert self._player is not None
            self._set_network(options)
            self._apply_volume()
            self._apply_sound()
            self._set_newer("video", "no" if options.get("vid") in ("no", False) else "yes")
            self._apply_picture()
            self._apply_untouched()
            self._apply_distance()
            self._apply_card(options)
            self._apply_timing()
            self._dress(self._player, {})
            self._player.set("max-bitrate", _most_bits(options.get("hls-bitrate")))
            for name, value in (("max-height", options["max-height"]),
                                ("reconnect", "yes" if _on(options["reconnect"]) else "no")):
                self._set_newer(name, str(value or ""))
            # Where a film is gone on with: opened there, its beginning never read.
            self._starts = self._set_newer("start", f"{self._start:.3f}" if self._start > 0 else "")
            self._keeps = _rewinds(url, options.get("demuxer-max-back-bytes"), self._behind[0])
            self._player.set("timeshift", str(self._keeps))
            self._recall(url)
            self._simulate(self._player)
            if simulate.words():
                self._diary.say(f"simulating: on: {simulate.words()}", own=True)
            self._blamed = self._fault = 0
            base = self._behind[0]
            try:
                self._player.set("relay", "yes" if base and url.startswith(base) else "no")
                self._relayed = True
            except ValueError:                  # a player from before it could
                self._relayed = False
            target = commands.opened_as(url)
            if self._slow_to_open(target) and entry != self._entry:
                return                      # chosen away from while the share woke
            with self._signs:
                sound = str(options.get("audio-files-append") or "")
                if sound:
                    self._player.open(target, sound, _sound_headers(options))
                else:
                    self._player.open(target)
                self._opened = entry
                self._passed = 0                # counted from each open
                self._blind = self._player.value("video") == "no"
                path = self._options.get("stream-record")
                if path and not self._player.record(path):
                    self._options["stream-record"] = ""
                    log.error("dopeplayer: not recording: %s", self._player.record_error)
        except Exception as e:
            reason = self._player.reason if self._player and isinstance(e, OSError) else 0
            self._player and self._player.stop()
            if isinstance(e, _Refused):
                self._fail(str(e), words=str(e))
            else:
                self._fail(str(e) if isinstance(e, OSError) else type(e).__name__, reason)
            return
        if self._paused:
            self._apply_pause()

    def _set_newer(self, name: str, value: str) -> bool:
        """What a player from before it could does without: whether it took."""
        assert self._player is not None
        try:
            self._player.set(name, value)
            return True
        except ValueError:
            _once(f"{name} is not in this player: it is older than the app")
            return False

    def _set_network(self, options: dict[str, Any]) -> None:
        """Every option of the stream's connection, or an error: a stream is
        never opened past the app's bridge or with its certificate unchecked."""
        player = self._player
        assert player is not None
        want = {"user-agent": str(options["user-agent"] or ""), "proxy": str(options["http-proxy"] or ""),
                "tls-ca-file": str(options["tls-ca-file"] or ""), "tls-verify": "yes" if _on(options["tls-verify"]) else "no",
                "clearkey": _keys(options["demuxer-lavf-o"])}
        headers = options["http-header-fields"]
        for line in [headers] if isinstance(headers, str) else headers or []:
            name, colon, value = str(line).partition(":")
            if colon:
                want["header:" + name.strip()] = value.strip()
        if options["referrer"]:
            want["header:Referer"] = str(options["referrer"])
        for name in self._network.keys() - want.keys():
            player.set(name, "")
        for name, value in want.items():
            if self._network.get(name) != value:
                self._network.pop(name, None)
                try:
                    player.set(name, value)
                except ValueError:
                    raise _Refused(tr("proxy_not_taken") if name == "proxy" else
                                   f"{name.split(':')[0]} not taken: the stream is not opened") from None
                self._network[name] = value
        self._set_newer("rtsp-transport", "udp" if options.get("rtsp-transport") == "udp" else "auto")
        self._set_newer("license", _key_server(options))
        self._set_newer("follow-schemes", str(options.get("follow-schemes") or ""))

    def _stop(self) -> None:
        self._learnt()
        self._learning = ""
        if self._player is not None:
            self._player.stop()
        self._end(MpvEventEndFile.ABORTED)

    def _fail(self, why: str, reason: int = 0, words: str = "") -> None:
        """It could not be played. *why* is the player's own text, for the log
        alone; the person is told *reason* (a DOPE_REASON), or *words*, in
        the app's language."""
        if reason == _KEY and self._locked and not self._misfit:
            self._no_fit()
        words = words or _lock_words(self._info, reason)
        self._error = why
        self._diary.say(f"ERROR: {why}")
        if self._loud:
            self._tell("log-message", level="error", prefix="dopeplayer", text=why + "\n")
        self._end(MpvEventEndFile.ERROR, words or tr(why_key(reason) or "webp_failed"))

    def _end(self, reason: int, error: str = "") -> None:
        if self._path is None:
            return
        self._path = None
        self._idle, self._loaded, self._restarted = True, False, False
        self._tell("end-file", reason=reason, error=error, playlist_entry_id=self._playing)

    def _apply_pause(self) -> None:
        if self._player is not None and self._path is not None:
            self._player.pause(self._paused)

    def _apply_picture(self) -> None:
        player = self._player
        if player is None:
            return
        fields = self._wish("deinterlace")
        player.set("deinterlace", "auto" if fields == "auto" else "always" if _on(fields) else "no")
        player.set("aspect", self._aspect())
        player.set("sharpen", f"{min(3.0, max(0.0, _number(self._wish('sharpen')))):g}")
        player.set("tone-mapping", str(self._wish("tone-mapping") or "auto"))
        peak = _number(self._wish("target-peak"))
        player.set("target-peak", f"{min(2000.0, max(50.0, peak)):g}" if peak > 0 else "auto")
        # Nerd's display sync: the pictures laid on the screen's swaps
        # (MpvRenderContext.report_swap), and with resample the speed a
        # hair off so that they come out even. The rate is the window's.
        sync, rate = str(self._wish("video-sync")), _number(self._wish("display-fps-override"))
        player.set("display-rate", f"{rate:g}" if sync.startswith("display-") and 10 <= rate <= 1000 else "")
        player.set("display-adapt", "yes" if sync == "display-resample" else "no")
        color = str(self._wish("visualizer-color") or "")
        if re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            player.set("visualizer-color", color)
        player.set("visualizer", str(self._wish("visualizer") or "no"))

    def _apply_card(self, options: dict[str, Any]) -> None:
        """The GPU decodes when it can, for the stream about to open. The
        player goes back to the processor by itself when the card cannot."""
        if self._player is not None:
            want = "no" if simulate.no_card() else options.get("hwdec") or "no"     # the first of a list is the choice, the rest its way back
            want = str(want[0] if isinstance(want, (list, tuple)) else want).split(",")[0].strip()
            # On - direct is "auto-safe", On - safe has "copy" in its name, as mpv says them.
            self._player.set("hwdec", "no" if want in ("no", "False") else "auto" if "copy" in want else "direct")

    def _aspect(self) -> str:
        """The picture's shape as the player takes it: empty is its own."""
        if str(self._options.get("keepaspect", True)).lower() in ("no", "false"):
            return "stretch"
        shape = str(self._options.get("video-aspect-override", "-1"))
        return shape if re.fullmatch(r"\d+(\.\d+)?(:\d+(\.\d+)?)?", shape) and _number(shape, 1.0) > 0 else ""

    def _timing(self, name: str) -> float:
        _name, usual, least, most = _TIMING[name]
        return min(most, max(least, _number(self._options.get(name), usual)))

    def _apply_timing(self) -> None:
        if self._player is not None:
            for name, (own, *_rest) in _TIMING.items():
                self._player.set(own, f"{self._timing(name):.4f}")

    def _apply_distance(self) -> None:
        """So many seconds behind a channel at most; empty is the player's own."""
        if self._player is not None:
            wish = _number(self._wish("max-behind"), -1.0)
            self._player.set("max-behind", f"{min(30.0, wish):g}" if wish >= 0 else "")

    def _apply_loop(self) -> None:
        """From A to B again and again; the player forgets it with the stream."""
        if self._player is None or self._path is None:
            return
        a, b = (_number(self._options.get(name, "no"), -1.0) for name in ("ab-loop-a", "ab-loop-b"))
        if a >= 0 and b > a:
            self._player.repeat(a, b)
        else:
            self._player.repeat()

    def _do_frame_step(self, *_args: Any) -> None:
        self._todo.put(lambda: self._step(True))

    def _do_frame_back_step(self, *_args: Any) -> None:
        self._todo.put(lambda: self._step(False))

    def _step(self, forward: bool) -> None:
        if self._player is not None and self._path is not None and self._player.step(forward):
            self._paused = True

    def _chapters(self) -> list[dict]:
        if self._player is None or not self._loaded:
            return []
        return [{"time": each.start, "title": each.title.decode("utf-8", "replace")} for each in self._player.chapters]

    def _apply_output(self) -> None:
        """Another output while it plays. One that is not there waits for the
        next channel, whose player is opened with it and says what is wrong."""
        name = self._wanted_device()
        if self._player is not None and name != self._device and (not name or f"alsa/{name}" in {d["name"] for d in _outputs()}):
            self._player.set("audio-output", name)
            self._device = name

    def _apply_untouched(self) -> None:
        """What goes to an amplifier as it is; what cannot is decoded, and its journal says which."""
        if self._player is not None:
            self._player.set("passthrough", ",".join(_words(self._wish("audio-spdif"))))

    def _simulate(self, player: dopeplayer.Player) -> None:
        """A bad network chosen for a test, and what is on in the picture."""
        if not simulate.available():
            return
        if self._simulated != simulate.number():
            number, journey = simulate.for_player()
            try:
                player.set("simulate", journey)
            except ValueError:
                _once("this player has no simulated network")
            self._simulated = number
        for line in simulate.news():
            self._diary.say(f"simulating: {line}", own=True)
        if self._badge is None:
            from .simulate_badge import Badge
            self._badge = Badge()
        self._badge.look(player, self._size)

    def _wanted_device(self) -> str:
        device = str(self._options.get("audio-device") or "auto")
        return "" if device == "auto" else device.removeprefix("alsa/")

    def _deinterlaces(self) -> bool:
        return self._wish("deinterlace") not in ("no", False)

    def _apply_volume(self) -> None:
        if self._player is None:
            return
        silent = _on(self._wish("mute")) or self._wish("ao") == "null" or self._wish("aid") in ("no", False)
        boost = min(2.0, max(1.0, _number(self._wish("volume-boost"), 1.0)))
        self._player.volume(0.0 if silent else heard(_number(self._wish("volume"), 100.0)) * boost)

    def _apply_sound(self) -> None:
        """The listener's own, at once; nothing of it touches sound sent as it is."""
        if self._player is not None and self.shapes_sound:
            even = self._wish("replaygain")
            for name, value in (("equalizer", str(self._wish("equalizer") or "")),
                                ("night-mode", "yes" if _on(self._wish("night-mode")) else "no"),
                                ("replaygain", even if even in ("track", "album") else "no")):
                self._player.set(name, value)

    def _said_of_it(self) -> dict[str, str]:
        """What the song, or a station just now, says it is called."""
        with self._signs:
            if self._player is None or not self._loaded or not self.shapes_sound:
                return {}
            said = self._player.tags
        title, artist = said.get("title", ""), said.get("artist", "")
        if title and "://" in (self._path or ""):
            said["icy-title"] = f"{artist} - {title}" if artist else title
        return said

    def cover(self) -> bytes | None:
        """The picture inside what plays."""
        with self._signs:
            return self._player.cover if self._player is not None and self._loaded and self.shapes_sound else None

    def _apply_tracks(self) -> None:
        player = self._player
        if player is None:
            return
        for option, name in (("alang", "audio-language"), ("slang", "text-language")):
            player.set(name, ",".join(_words(self._wish(option))))
        player.set("text-forced", "yes" if _on(self._wish("sub-forced-events-only")) else "no")
        self._apply_volume()
        if not self._loaded:
            return
        for kind, option in ((dopeplayer.AUDIO, "aid"), (dopeplayer.TEXT, "sid")):
            want = self._wish(option)
            hidden = kind == dopeplayer.TEXT and not _on(self._wish("sub-visibility"))
            if want in ("no", False) or hidden:
                if kind == dopeplayer.TEXT:
                    player.choose(kind, dopeplayer.OFF)
                continue
            # A file of subtitles added for the title comes before the title's own.
            mine = next(iter(self._files), None) if kind == dopeplayer.TEXT and want == "auto" else None
            chosen = mine if mine is not None else dopeplayer.AUTO if want == "auto" else self._own_id(kind, want)
            if chosen is not None:
                player.choose(kind, chosen)

    def _seek(self, seconds: float, kind: str) -> None:
        if self._player is None or self._path is None:
            return
        state = self._player.state
        if kind == "relative":
            seconds += max(0.0, min(state.position, state.duration) if state.duration > 0 else state.position)
        elif kind == "absolute":
            seconds += self._zero or 0.0
        elif kind in ("absolute-percent", "relative-percent"):
            seconds = state.duration * seconds / 100 + (max(0.0, state.position) if kind[0] == "r" else 0)
        self._tell("seek")
        self._diary.moved()
        if self._player.seek(max(0.0, seconds)):
            self._seeking, self._shown, self._eof = time.monotonic(), state.shown, False
        else:
            self._tell("playback-restart")

    def _listen(self, player: dopeplayer.Player) -> None:
        for number, event in player.events(self._heard):
            self._heard = number
            log.info("stream: %s", _for_log(event))
            self._diary.say(event)
            if event.partition(": ")[2].startswith("bilden avkodas "):
                self._card = next((way for said, way in _CARDS if said in event), "vulkan")
                self._decodes = f"{self._card}-copy" if "på grafikkortet" in event else "no"
            elif event.partition(": ")[2].startswith("skickar "):
                self._untouched = event.partition(": ")[2]
            elif event.partition(": ")[2].startswith("bilden visas direkt") and self._decodes != "no":
                self._decodes = self._card
            elif event.partition(": ")[2].startswith("bilden går genom") and self._decodes != "no":
                self._decodes = f"{self._card}-copy"

    def _hear(self, player: dopeplayer.Player, media: dopeplayer.Media) -> None:
        """The picture goes on without its sound when no output can be opened,
        and the player asks for one again and again: said here, or nobody knows why."""
        words = (player.error or "") if not media.failed else ""
        found = None if media.has_audio else _NO_FORMAT.fullmatch(words)
        if found and found[1] != self._mute_format:
            log.warning("the sound cannot be played: %s", found[1])
        self._mute_format = found[1] if found else ""
        error = words if media.has_audio else ""
        if not error.startswith(_NO_OUTPUT):
            self._soundless = None
        elif self._soundless is None:
            self._soundless = time.monotonic()
            log.warning("no sound output could be opened: %s", _for_log(error))
            self._diary.say(error)

    def _look(self) -> None:
        """What has happened since the last look."""
        player = self._player
        if player is None:
            return
        passed = player.passed if self._coming else self._passed
        if passed != self._passed:
            self._passed = passed
            self._went_on(player)
        state, media = player.state, player.media
        if self._blind:
            media.has_video = 0
        self._state, self._media, self._info = state, media, player.info
        self._listen(player)
        self._simulate(player)
        if self._path is not None:
            self._diary.look(state, media, self._paused)
            if media.failed and not self._broken_off(state):
                why, reason = player.error or "playback failed", player.reason
                self._diary.say(f"reason {reason}")
                player.stop()
                self._fail(why, reason)
            else:
                self._look_for_picture(state, media)
                self._follow(player, state, media)
                self._hear(player, media)
                self._blame(player)
                self._given_up(player, media)
                self._mistrust(state)
        for observer in list(self._observers):
            try:
                value = self._get(observer[0])
            except AttributeError:
                value = None
            if value != observer[2]:
                observer[2] = value
                self._safely(observer[1], observer[0], value)

    def _look_for_picture(self, state: dopeplayer.State, media: dopeplayer.Media) -> None:
        """A picture that is listed and never comes, or that the player cannot
        show, and sound that plays: after a while that is what plays."""
        if self._unseen or not (self._loaded and media.has_video and media.has_audio) or state.first_frame_ms >= 0:
            return
        if state.position < 0 or media.waiting:
            self._sound_from = None
        elif self._sound_from is None or state.position < self._sound_from:
            self._sound_from = state.position
        elif state.position - self._sound_from >= SOUND_ALONE_S:
            self._unseen = True
            self._diary.say("the sound plays without its picture")

    def _broken_off(self, state: dopeplayer.State) -> bool:
        """A film or an episode from the network whose provider went away
        after it had begun: it stands at its end, there where it broke off, as
        mpv left it - the app goes on from that place when the provider is
        back (ui/mw_title_drop.py). Said as an error it would have no place."""
        if self._eof:
            return True
        if (not self._begun() or self._zero is not None or state.duration <= 0
                or not (self._path or "").lower().startswith(("http://", "https://"))
                or self._player is None or self._player.reason == _FORMAT
                or str(self._file.get("keep-open", "no")) not in ("yes", "always", "True")):
            return False
        self._diary.say("the stream was cut short: stays where it is")
        self._at_end()
        return True

    def _mistrust(self, state: dopeplayer.State) -> None:
        """A key whose id is right and whose bytes are not is refused nowhere:
        every picture comes out as a mess. Said as a key that does not fit
        (core/key_check.py), once."""
        if self._locked and not self._misfit and state.shown >= 12 and state.damaged >= 0.9 * state.shown:
            self._no_fit()

    def _no_fit(self) -> None:
        self._misfit = True
        self._diary.say("the key does not fit: every picture is damaged", own=True)
        if self._loud:
            self._tell("log-message", level="error", prefix=key_check.OWN, text=key_check.OWN_WORDS + "\n")

    def _follow(self, player: dopeplayer.Player, state: dopeplayer.State, media: dopeplayer.Media) -> None:
        files = set(self._files)        # first: one may be added meanwhile
        tracks = player.tracks if media.has_audio or media.has_video else []
        new = False
        for t in tracks:
            if (t.kind, t.id) not in self._numbers:
                self._number_of(t.kind, t.id)
                new = True
        for gone in files - {t.id for t in tracks if t.kind == dopeplayer.TEXT} if self._loaded else ():
            self._files.pop(gone, None)
            log.warning("dopeplayer: a subtitle file was not read: %s", _for_log(player.error or "no text in it"))
        self._tracks = tracks
        if not self._loaded and (media.has_video or media.has_audio):
            self._loaded = True
            if self._start and not self._starts and state.can_seek and player.seek(self._start):
                self._state = state = player.state      # never said to be at its beginning first
            for path in self._file.get("sub-files") or []:
                try:                    # after the title's own, so that those keep their numbers
                    self._do_sub_add(path, "auto")
                except Exception as e:
                    log.warning("dopeplayer: a subtitle file was not added: %s", e)
            self._tell("file-loaded")
            new = True
        if new:
            names = ", ".join(f"{t.codec.decode('utf-8', 'replace')}" for t in tracks)
            self._diary.say(f"tracks: {self._codec(media.video_codec) if media.has_video else 'NO PICTURE'} | {names or 'no sound'}")
            self._apply_tracks()
        seen = bool(media.has_video) and not self._unseen
        begun = state.first_frame_ms >= 0 if seen else state.position >= 0
        if begun and self._zero is None and (self._in_memory() or not state.can_seek and state.duration <= 0 and player.window is None):
            # A channel says the time of its sender's clock, days of it: from
            # its first picture here, as mpv counts and the rewind buffer reads it.
            self._zero = state.position
        if not self._restarted and begun and not (media.waiting and media.has_audio):
            self._restarted = True
            self._tell("playback-restart")
        if self._seeking is not None and ((state.shown > self._shown if seen else not media.waiting)
                                          or state.ended and time.monotonic() - self._seeking > 1.0):
            # (over, and nothing more shown: moved to where the file has nothing)
            self._seeking = None
            self._tell("playback-restart")
        if state.ended and not self._eof and self._loaded and self._seeking is None:
            # Over before anything of it came is no end, but why nothing did.
            never = ((player.error or "it ended before it began", player.reason)
                     if state.position < 0 and state.first_frame_ms < 0 else None)
            if not never and str(self._file.get("loop-file", "no")) not in ("no", "False", "0") and state.can_seek:
                self._seek(0, "absolute")
            elif not never and str(self._file.get("keep-open", "no")) in ("yes", "always", "True"):
                self._at_end()
            else:
                player.stop()
                if self._locked and media.has_video and state.first_frame_ms < 0:
                    self._no_fit()              # the end, and not one picture came through
                    self._end(MpvEventEndFile.ERROR, tr("diag_key_mismatch"))
                elif never:
                    self._fail(*never)
                else:
                    self._end(MpvEventEndFile.EOF)

    # -- what the app reads -------------------------------------------------------

    def _begun(self) -> bool:
        return self._path is not None and self._loaded and self._state.position >= 0 \
            and (self._state.first_frame_ms >= 0 or self._unseen or not self._media.has_video)

    def _in_memory(self) -> bool:
        """A channel in one piece, gone back in only in what the player has kept.
        mpv calls that not seekable, and the app asks the buffer instead."""
        return bool(self._keeps) and self._state.duration <= 0 and self._container() == "mpegts"

    def _window(self) -> tuple[float, float] | None:
        """What can be gone back to: a channel's own list or what is kept of
        it, and all of a file on this computer."""
        if self._player is None or not self._begun():
            return None
        window = self._player.window
        if window:
            zero = self._zero or 0.0
            return max(0.0, window[0] - zero), max(0.0, window[1] - zero)
        path = self._path or ""
        if self._state.can_seek and self._state.duration > 0 and ("://" not in path or path.startswith("file:")):
            return 0.0, self._state.duration
        return None

    def _cache_state(self) -> dict[str, Any]:
        window, position = self._window(), self._at()
        end = position + self._media.buffered
        if window and self._in_memory():
            # The player goes no nearer the channel than a second (EDGE in its
            # shift.rs), and may itself play inside it.
            window, end = (window[0], max(window[1], position)), max(window[1] + 1.0, position)
        return {"seekable-ranges": [{"start": window[0], "end": window[1]}] if window else [],
                "cache-duration": max(0.0, end - position), "cache-end": end, "reader-pts": position,
                "underrun": self._stalled(), "eof": bool(self._state.ended), "idle": self._path is None}

    def _figures(self) -> dict[str, int]:
        """The player's own counts, for Stats for nerds: pictures shown, left
        out and damaged on the way, stops and new connections, and what kind
        of picture it is ("hdr": 0 none, 1 PQ, 2 HLG; the rest as dope_info in
        dopeplayer.h has them, 0 not known or a player from before it said)."""
        state, media = self._state, self._media
        return {**{name: int(getattr(state, name)) for name in ("shown", "dropped", "damaged", "stalls", "reconnects")},
                **{name: int(getattr(self._info, name, 0)) for name in ("depth", "sampling", "matrix", "primaries", "range",
                                                                      "dolby_vision", "atmos")},
                "hdr": int(media.hdr), "interlaced": int(media.interlaced), "keeps_mb": int(self._keeps)}

    def _figure(self) -> bool:
        """There is something to draw though it is sound alone: the visualiser."""
        return self._begun() and not self._media.has_video and self._wish("visualizer") not in ("no", "", None)

    def _position(self) -> float | None:
        """Where it is: the clock goes on past the end of a film, and is
        never shown past it."""
        if not self._begun():
            return None
        at, end = self._at(), self._state.duration
        return min(at, end) if end > 0 else at

    def _at(self) -> float:
        return max(0.0, self._state.position - (self._zero or 0.0))

    def _stalled(self) -> bool:
        return self._path is not None and self._loaded and not self._paused and bool(self._media.waiting)

    def _fps(self) -> float | None:
        return self._media.rate_num / self._media.rate_den if self._media.rate_den else None

    def _container(self) -> str | None:
        name = self._info.container.decode("utf-8", "replace")
        return _CONTAINERS.get(name, name.lower()) or None if self._path is not None and self._loaded else None

    def _codec(self, raw: bytes) -> str:
        name = raw.decode("utf-8", "replace")
        return _CODECS.get(name, name.lower())

    def _track_list(self) -> list[dict]:
        m, out = self._media, []
        if self._path is None or not self._loaded:
            return []
        if m.has_video:
            out.append({"id": 1, "type": "video", "selected": True, "albumart": False, "image": False, "default": True,
                        "external": False, "codec": self._codec(m.video_codec), "demux-w": m.width or None,
                        "demux-h": m.height or None, "demux-fps": self._fps()})
        want = self._wish("sid")
        for t in self._tracks:
            audio = t.kind == dopeplayer.AUDIO
            number = self._numbers.get((t.kind, t.id))
            if number is None:
                continue
            # A hidden subtitle is still the chosen one.
            chosen = bool(t.selected) if audio or want in ("auto", "no", False) else number == int(_number(want, -1))
            each = {"id": number, "type": "audio" if audio else "sub", "selected": chosen, "default": bool(t.is_default),
                    "forced": bool(t.forced), "hearing-impaired": bool(t.hearing_impaired),
                    "visual-impaired": bool(t.described), "external": not audio and t.id in self._files,
                    "codec": self._codec(t.codec)}
            if each["external"]:
                each["external-filename"] = self._files.get(t.id, "")
            for key, value in (("lang", t.language), ("title", t.name)):
                if value:
                    each[key] = value.decode("utf-8", "replace")
            if t.codec == b"Teletext":     # each page is a track of its own
                each["teletext-page"] = each.get("title", "")
                each["title"] = f"teletext {each.get('title', '')}".strip()
            if audio and t.selected and m.sample_rate:
                each["demux-samplerate"], each["demux-channel-count"] = m.sample_rate, m.channels
            out.append(each)
        return out

    def _chosen(self, kind: str, option: str) -> Any:
        """The number of the track that plays; the wish before it is known."""
        if self._path is None or not self._loaded:
            return self._options.get(option, "auto")
        return next((t["id"] for t in self._track_list() if t["type"] == kind and t["selected"]), False)

    def _video_params(self) -> dict | None:
        m = self._media
        if self._path is None or not m.width or self._state.first_frame_ms < 0:
            return None
        own = self._figures()
        matrix = own["matrix"] if own["matrix"] > 2 else 709 if m.height >= 720 else 601
        return {"w": m.width, "h": m.height,
                "pixelformat": f"yuv{own['sampling'] or 420}p{own['depth'] if own['depth'] > 8 else ''}",
                "dw": round(m.height * m.aspect_w / m.aspect_h) if m.aspect_h else m.width, "dh": m.height,
                "aspect": m.aspect_w / m.aspect_h if m.aspect_h else m.width / m.height,
                "colormatrix": f"bt.{matrix}"}


def _here(url: str) -> bool:
    """Whether *url* is the app's own server: its rewind buffer, not a provider."""
    return url.startswith("http://127.0.0.1:")


class _Refused(Exception):
    pass


def _not_recorded(player: dopeplayer.Player) -> RuntimeError:
    """Why a recording did not begin, its DOPE_REASON as ``reason``."""
    error: Any = RuntimeError(player.record_error or "nothing to record")
    error.reason = int(player.recording.reason)
    return error


_observe_nothing = object()

_READ: dict[str, Callable[[MPV], Any]] = {
    "path": lambda s: s._path,
    "pause": lambda s: s._paused,
    "duration": lambda s: s._state.duration if s._begun() and s._state.duration > 0 else None,
    "playback-time": lambda s: s._position(),
    "time-pos": lambda s: s._position(),
    "dope-fault": lambda s: s._fault,
    "idle-active": lambda s: s._idle,
    "core-idle": lambda s: s._idle or s._paused or s._eof or not s._begun() or bool(s._media.waiting),
    # Plays as sound alone, for its picture is in a format the player has not.
    "picture-refused": lambda s: s._unseen and s._player is not None and s._player.reason == _FORMAT,
    "eof-reached": lambda s: s._eof if s._path is not None else None,
    "paused-for-cache": lambda s: s._stalled() and s._restarted,
    "cache-buffering-state": lambda s: None if s._idle else (min(99, int(s._media.buffered * 100)) if s._stalled() else 100),
    "seeking": lambda s: s._seeking is not None,
    "secondary-sid": lambda s: False if s._wish("secondary-sid") in ("no", "auto") else s._wish("secondary-sid"),
    "stream-open-filename": lambda s: s._path,
    "demuxer-via-network": lambda s: "://" in s._path and not s._path.startswith("file:") if s._path is not None else None,
    "seekable": lambda s: bool(s._state.can_seek) and not s._in_memory() if s._loaded else None,
    "partially-seekable": lambda s: False,
    "track-list": lambda s: s._track_list(),
    "aid": lambda s: s._chosen("audio", "aid"),
    "sid": lambda s: s._chosen("sub", "sid"),
    "speed": lambda s: s._timing("speed"),
    "video-params": lambda s: s._video_params(),
    "video-out-params": lambda s: s._video_params(),
    "width": lambda s: s._media.width or None,
    "height": lambda s: s._media.height or None,
    "vo-configured": lambda s: s._video_params() is not None or s._figure(),
    "container-fps": lambda s: s._fps(),
    "estimated-vf-fps": lambda s: s._fps(),
    "estimated-frame-number": lambda s: s._state.shown,
    "frame-drop-count": lambda s: s._state.dropped,
    "vo-drop-frame-count": lambda s: 0,
    "decoder-frame-drop-count": lambda s: 0,
    "demuxer-cache-duration": lambda s: s._media.buffered,
    "demuxer-cache-time": lambda s: s._at() + s._media.buffered,
    "demuxer-cache-state": lambda s: s._cache_state(),
    "hwdec-current": lambda s: s._decodes,
    "media-title": lambda s: s._title or s._options.get("force-media-title") or None,
    "metadata": lambda s: s._said_of_it(),
    "chapter-list": lambda s: s._chapters(),
    "chapter": lambda s: s._chapter(),
    "video-format": lambda s: s._codec(s._media.video_codec) if s._path is not None and s._media.has_video else None,
    "file-format": lambda s: s._container(),
    "avsync": lambda s: None if s._path is None or math.isnan(s._info.av_sync) else s._info.av_sync,
    "video-bitrate": lambda s: (s._info.video_bitrate or None) if s._path is not None else None,
    "cache-speed": lambda s: s._info.net_speed if s._path is not None else None,
    "stream-path": lambda s: s._path,
    "playlist-path": lambda s: None,
    "deinterlace-active": lambda s: s._deinterlaces() and (bool(s._media.interlaced) or s._wish("deinterlace") != "auto"),
    "mpv-version": lambda s: "dopeplayer",
    "ffmpeg-version": lambda s: "8.1",           # no FFmpeg, but it takes a key for each track as 8.1 does
    "audio-device-list": lambda s: _outputs(),
    "audio-codec-name": lambda s: next((t["codec"] for t in s._track_list() if t["type"] == "audio" and t["selected"]), None),
    "dope-soundless": lambda s: s._soundless is not None and time.monotonic() - s._soundless > SOUNDLESS_S,
    "dope-mute-format": lambda s: s._mute_format,
    "dope-untouched": lambda s: s._untouched,
    "dope-api": lambda s: dopeplayer._lib.dope_api(),
    "dope-figures": lambda s: s._figures(),
    "audio-params": lambda s: {"samplerate": s._media.sample_rate, "channel-count": s._media.channels}
    if s._media.sample_rate else None,
    "demuxer-lavf-list": lambda s: ["hls", "dash", "mov", "mp4", "mpegts", "matroska", "rtsp", "rtp", "udp"],
}


class MpvRenderContext:
    """Draws a core's picture in the OpenGL context current when it is made."""

    def __init__(self, core: MPV, _api: str = "opengl", opengl_init_params: dict | None = None, **_more: Any) -> None:
        get = (opengl_init_params or {})["get_proc_address"]
        self._core = core
        self._painter: dopeplayer.Painter | None = dopeplayer.Painter(lambda name: get(None, name))
        self._new, self._told = True, 0.0
        self.update_cb: Callable | None = None
        core._drawers.append(self)

    def new_frame(self, picture: bool = True) -> None:      # the picture thread
        """Something new to draw: a picture of the video, or only a widget
        over it, which the diary does not count."""
        told = self._told
        if picture:
            if self._new and told:
                self._core._diary.undrawn(told)
            else:
                self._told = time.monotonic()
        self._new = True
        told = self.update_cb
        if told is not None:
            try:
                told()
            except RuntimeError:                # its window has just gone
                pass

    def update(self) -> bool:
        return self._new

    def render(self, flip_y: bool = False, opengl_fbo: dict | None = None, skip_rendering: bool = False,
               **_more: Any) -> None:
        new, told, self._new, self._told = self._new, self._told, False, 0.0
        if skip_rendering:              # covered: the picture has gone by unseen
            self._core._diary.moved()
            return
        fbo = opengl_fbo or {}
        core = self._core
        core._size = (fbo["w"], fbo["h"])
        with core._lock:
            if self._painter is not None:
                self._painter.draw(core._player, fbo["fbo"], fbo["w"], fbo["h"], bool(flip_y))
        if new and told:
            core._diary.drawn(told, (fbo["w"], fbo["h"]), core._paused)

    def clear(self, fbo: dict) -> None:
        if self._painter is not None:
            self._painter.draw(None, fbo["fbo"], fbo["w"], fbo["h"])

    def report_swap(self) -> None:
        """The screen has just turned to what was drawn: said right after the
        swap itself, on the thread that made it (nothing else drives the
        player's display-rate)."""
        core = self._core
        with core._lock:
            if core._player is not None:
                core._player.swapped()

    def free(self) -> None:
        if self in self._core._drawers:
            self._core._drawers.remove(self)
        painter, self._painter = self._painter, None
        if painter is not None:
            painter.close()

