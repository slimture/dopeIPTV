"""AirPlay's bridge: any stream as HLS an Apple TV plays.

An Apple TV fetches what it is handed itself, and it plays HLS and MP4 -
not a continuous MPEG transport stream, not Matroska, not MP2 sound. So
before an address goes to it, the plan decides (plan()):

- Already HLS or MP4 (an Xtream channel's .m3u8, an MP4 film) with codecs
  it takes: handed over as it is, no bridge.
- Anything else: the bundled ffmpeg repackages it here as HLS with
  fragmented MP4 segments and a small HTTP server serves that on the LAN,
  under a path with an unguessable token:

      provider --> ffmpeg (-c copy, 2 s segments) --> HTTP --> Apple TV

H.264 and HEVC pictures and AAC, AC-3 and E-AC-3 sound are copied
untouched, which costs almost nothing. Sound the Apple TV refuses (MP2,
MP3, DTS, LATM...) becomes AAC; a picture it refuses (MPEG-2, MPEG-4 Part
2, VP9...) becomes H.264, which costs the processor and says so. A channel
keeps a rolling live playlist (LIVE_WINDOW_S of it, so a pause holds); a
film keeps every segment and its playlist ends as a VOD one, so the TV's
own remote can scrub it.

The archive and the rewind buffer come in pieces (providers/cast_feed.py):
then ffmpeg reads them one after the other from its stdin, and the playlist
is one EVENT playlist that grows for as long as the cast runs - the Apple
TV plays on from one piece into the next, and can go back within what is
written.

Platform-neutral on purpose: the AVKit side is services/airplay_macos.py,
and everything here is tested on Linux with a stand-in for ffmpeg.
"""
from __future__ import annotations

import collections
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

from ..core import ffmpeg_eof, net_bridge
from ..core.log import log
from ..core.player_exec import NO_WINDOW, ffmpeg_protocols
from ..core.exclusive_bind import ConnectionLimitMixin, ExclusiveBindMixin, IdleTimeoutMixin
from . import cast_feed
from .cast_bridge import (PRIVATE_CAP, WATCH_EVERY, _endless, _hls_file, _hls_name_ok,
                          _timeshift, cast_cache_dir, folder_bytes, ffmpeg_path, lan_address,
                          private_cap, private_cast_dir, video_encoder)
from .cast_bridge import hand_over as cast_hand_over

# What an Apple TV plays out of an HLS stream: these are copied untouched.
COPY_VIDEO = frozenset({"h264", "hevc"})
COPY_AUDIO = frozenset({"aac", "ac3", "eac3"})
# Names mpv and ffmpeg give the same codec, in ffmpeg's words.
_ALIASES = {
    "avc": "h264", "avc1": "h264", "h265": "hevc", "hvc1": "hevc",
    "hev1": "hevc", "mpeg2": "mpeg2video", "ac-3": "ac3", "e-ac-3": "eac3",
    "ec-3": "eac3", "aac-latm": "aac_latm", "latm": "aac_latm",
}
# mpv says which codecs play, not which of them is the picture: known names
# say. One that is neither is assumed fine - converting a picture for no
# reason is the expensive mistake.
_VIDEO = frozenset({
    "h264", "hevc", "mpeg2video", "mpeg1video", "mpeg4", "msmpeg4v3",
    "h263", "vp8", "vp9", "av1", "vc1", "wmv3", "theora", "mjpeg"})
_AUDIO = frozenset({
    "aac", "ac3", "eac3", "mp2", "mp3", "mp1", "aac_latm", "opus", "vorbis",
    "flac", "dts", "truehd", "alac", "wmav2", "amr_nb"})

HLS_PATHS = (".m3u8", ".m3u")
MP4_PATHS = (".mp4", ".m4v", ".mov")

# Seconds per segment - Apple's HLS authoring spec asks for 6. A copied
# picture is cut only at its own keyframes, so with 2 s a provider's
# longer GOP made segments far longer than the playlist's target, and
# the Apple TV gave up (CoreMedia -12888, playlist unchanged too long).
SEGMENT_S = 6
#: A seek's pieces (cast_feed) in shorter segments: the Apple TV wants
#: LEAD of them before it takes a stream, so a moment gone back to is on
#: the TV after 6 s of it converted rather than 18.
FEED_SEGMENT_S = 2
LIVE_WINDOW_S = 300         # how much of a channel the playlist keeps
LEAD = 3                    # segments a live playlist has before it goes
READY_WAIT_S = 30.0         # how long the first playlist may take
PLAYLIST = "index.m3u8"

SOCKETFILTERFW = "/usr/libexec/ApplicationFirewall/socketfilterfw"


def codec_name(codec: str) -> str:
    c = (codec or "").strip().lower()
    return _ALIASES.get(c, c)


def split_codecs(codecs: list[str] | tuple[str, ...]) -> tuple[list[str], list[str]]:
    """(picture codecs, sound codecs) among *codecs*, as ffmpeg names them;
    a name that is neither is left out."""
    video: list[str] = []
    audio: list[str] = []
    for c in codecs or ():
        name = codec_name(c)
        if name in _VIDEO:
            video.append(name)
        elif name in _AUDIO or name.startswith(("pcm_", "dts")):
            audio.append(name)
    return video, audio


def is_loopback(url: str) -> bool:
    """An address on this computer: the rewind buffer's own server, a
    local proxy. An Apple TV can never reach one."""
    return cast_feed.is_loopback(url)


def direct_ok(url: str) -> bool:
    """Whether an Apple TV could fetch *url* itself: http(s), not this
    computer, and HLS or MP4 by its path."""
    u = (url or "").strip()
    if not u.lower().startswith(("http://", "https://")) or is_loopback(u):
        return False
    path = u.split("?", 1)[0].split("#", 1)[0].lower()
    return path.endswith(HLS_PATHS + MP4_PATHS)


@dataclass(frozen=True)
class Plan:
    """How a stream reaches the Apple TV."""

    direct: bool            # handed over as it is
    url: str                # direct: what the TV fetches; else what ffmpeg reads
    live: bool = False
    video: str = "copy"     # "copy" or "h264"
    audio: str = "copy"     # "copy" or "aac"
    audio_track: int = 0    # what -map 0:a:N counts
    hevc: bool = False      # copied HEVC: tagged hvc1, or Apple plays nothing
    adts: bool = False      # copied AAC: from a TS it is ADTS, and MP4 wants ASC
    why: str = ""

    @property
    def costs_cpu(self) -> bool:
        return not self.direct and self.video != "copy"


def plan(url: str, source: str = "", codecs: list[str] | tuple[str, ...] = (),
         live: bool = False, audio_track: int = 0,
         own_network: bool = False) -> Plan:
    """The way *url* (what a receiver would be offered - a channel's HLS
    address) or *source* (what the player reads) reaches the Apple TV.

    *codecs*: what is known to play (mpv's names, picture and sound mixed;
    empty when unknown). *own_network*: the source sends a user agent,
    headers or a proxy of its own - which the Apple TV would not, so only
    ffmpeg, which does, may read it."""
    video, audio = split_codecs(codecs)
    v_ok = all(c in COPY_VIDEO for c in video)
    a_ok = all(c in COPY_AUDIO for c in audio)
    # HEVC never goes as it is: an Apple TV plays HEVC in HLS only in fMP4
    # segments tagged hvc1, and a provider's HLS is MPEG-TS - the sound
    # plays, the picture stays black. The bridge copies it into fMP4 with
    # that tag; no picture is converted.
    hevc = "hevc" in video
    if v_ok and a_ok and audio_track == 0 and not own_network and not hevc:
        for cand in (url, source):
            if cand and direct_ok(cand):
                return Plan(True, cand, live, why="already HLS or MP4")
    reasons = [r for r, bad in (
        (f"picture {','.join(video)} to h264", not v_ok),
        ("HEVC copied into fMP4, the only HLS an Apple TV plays it in", v_ok and hevc),
        (f"sound {','.join(audio)} to aac", not a_ok),
        (f"sound track {audio_track}", audio_track > 0),
        ("the source's own user agent, headers or proxy", own_network))
        if bad]
    return Plan(False, source or url, live,
                video="copy" if v_ok else "h264",
                audio="copy" if a_ok else "aac",
                audio_track=max(0, int(audio_track)),
                hevc=v_ok and "hevc" in video,
                adts=a_ok and bool(audio) and all(c == "aac" for c in audio),
                why="; ".join(reasons) or "not HLS or MP4")


def refine(p: Plan, probed: dict[str, Any]) -> Plan:
    """*p* with what ffmpeg found in the stream: which codecs to copy."""
    if p.direct:
        return p
    found = [str(probed.get("video") or "")]
    tracks = list(probed.get("audio") or [])
    if 0 <= p.audio_track < len(tracks):
        found.append(str(tracks[p.audio_track]))
    video, audio = split_codecs(found)
    v_ok = all(c in COPY_VIDEO for c in video)
    a_ok = all(c in COPY_AUDIO for c in audio)
    return replace(p, video="copy" if v_ok else "h264",
                   audio="copy" if a_ok else "aac",
                   hevc=v_ok and "hevc" in video,
                   adts=a_ok and audio == ["aac"])


# -- reading the provider -------------------------------------------------------

def input_options(source: str, user_agent: str = "",
                  headers: dict[str, str] | None = None) -> list[str]:
    """ffmpeg's input options for *source*: the user agent the source plays
    with (core/nerd.py), its headers that open nothing (net_bridge
    .split_headers - the rest, and Nerd's proxy, are the app's bridge's to
    add: never in ffmpeg's arguments, which every account on the computer
    reads), and reconnects for a live channel. Only for http(s): ffmpeg
    refuses an http option on a file or a UDP stream before it opens
    anything. No reconnect for an archive window, which a reconnect starts
    over from its beginning."""
    if not source.lower().startswith(("http://", "https://")):
        return []
    opts: list[str] = []
    if user_agent:
        opts += ["-user_agent", user_agent]
    safe, _held = net_bridge.split_headers(headers)
    lines = "".join(f"{k}: {v}\r\n" for k, v in safe.items()
                    if k and "\r" not in k + v and "\n" not in k + v)
    if lines:
        opts += ["-headers", lines]
    if not _timeshift(source) and ffmpeg_eof.program_reconnects(source, ffmpeg_path()):
        opts += ["-reconnect", "1", "-reconnect_streamed", "1",
                 "-reconnect_on_network_error", "1",
                 "-reconnect_delay_max", "5"]
    return opts


def _probe_limits(source: str) -> list[str]:
    # An archive window is joined mid-GOP: the picture's size comes with the
    # next keyframe, which can be past a megabyte (cast_bridge._probe_limits).
    size = "8000000" if _timeshift(source) else "2000000"
    return ["-analyzeduration", size, "-probesize", size]


def endless(source: str) -> bool:
    """A broadcast by its address: a panel's live and archive streams."""
    return _endless(source)


def _clock(text: str) -> float:
    try:
        h, m, s = text.strip().split(":")
        return int(h) * 3600 + int(m) * 60 + float(s)
    except ValueError:
        return 0.0


def parse_probe(text: str) -> dict[str, Any]:
    """What `ffmpeg -i` says about its first input: the picture's codec,
    each sound track's codec, the length in seconds (0 for a broadcast).
    ffmpeg alone, as the Mac app bundles no ffprobe."""
    out: dict[str, Any] = {"video": "", "audio": [], "duration": 0.0}
    for raw in (text or "").splitlines():
        line = raw.strip()
        if line.startswith("Duration:"):
            if not out["duration"]:
                out["duration"] = _clock(line[len("Duration:"):].split(",", 1)[0])
            continue
        if not line.startswith("Stream #0:") or "(attached pic)" in line:
            continue
        for kind in ("Video", "Audio"):
            mark = f": {kind}: "
            if mark not in line:
                continue
            words = line.split(mark, 1)[1].split()
            codec = codec_name(words[0].rstrip(",")) if words else ""
            if kind == "Video" and not out["video"]:
                out["video"] = codec
            elif kind == "Audio":
                out["audio"].append(codec)
    return out


#: A quick look (probe's *quick*): the codecs are in a transport stream's
#: program map, in its first packets - a quarter of a megabyte, not the
#: seconds a conversion's settings need.
QUICK_PROBE = ["-probesize", "262144", "-analyzeduration", "500000"]


def probe(source: str, net: list[str] | None = None, exe: str | None = None,
          timeout: float = 20.0, headers: dict[str, str] | None = None,
          quick: bool = False) -> dict[str, Any]:
    """The stream's codecs and length, from ffmpeg; empty on any failure -
    not knowing is a reason to copy, never to refuse. An http(s) *source*
    is read as an alias through the app's bridge (hand_over), *headers*
    (the source's own) added there. *quick*: only what decides the way -
    a zap waits on it (QUICK_PROBE)."""
    exe = exe or ffmpeg_path()
    if not exe:
        return parse_probe("")
    way = hand_over(source, headers)
    if way is None:
        return parse_probe("")
    try:
        res = subprocess.run(
            [exe, "-hide_banner", "-nostdin",
             *(QUICK_PROBE if quick else _probe_limits(source)),
             *(net or []), *ffmpeg_protocols(way.address, bridged=way.bridged),
             "-i", way.address],
            capture_output=True, timeout=timeout, env=way.env, creationflags=NO_WINDOW)
        found = parse_probe(res.stderr.decode("utf-8", "replace"))
    except Exception as e:
        log.info("airplay: could not look into the stream (%s)", e)
        return parse_probe("")
    finally:
        way.close()
    log.info("airplay: the stream is %s with %s sound", found["video"] or "?",
             ",".join(found["audio"]) or "no")
    return found


def hand_over(url: str, headers: dict[str, str] | None = None) -> net_bridge.Handoff | None:
    """What AirPlay's ffmpeg reads the stream at *url* by: cast_bridge
    .hand_over's way - an alias through the app's bridge, the source's own
    *headers* added there."""
    return cast_hand_over(url, headers)


def ffmpeg_args(exe: str, p: Plan, start: float = 0.0,
                net: list[str] | None = None, feed: bool = False,
                read: str = "") -> list[str]:
    """The command that writes *p* as HLS into the folder it runs in.
    *read*: what ffmpeg reads in *p.url*'s place - its alias (hand_over).

    Every name is relative and ffmpeg runs with the folder as its working
    directory, so the playlist, the init segment and the segments land side
    by side whatever this ffmpeg's idea of where an init file goes. The
    segments are fragmented MP4: what HEVC needs on an Apple TV, and what
    carries AC-3 and E-AC-3 there.

    *feed*: the pieces of a broadcast on stdin (cast_feed.Feed), written
    as one EVENT playlist that keeps every segment."""
    seg = FEED_SEGMENT_S if feed else SEGMENT_S
    if feed:
        src, opts = cast_feed.INPUT, list(cast_feed.INPUT_OPTIONS)
    else:
        real = p.url if "://" in p.url else os.path.abspath(p.url)
        src = read or real
        # ffmpeg_protocols: what the address leads to stays a stream's.
        opts = [*_probe_limits(real), *(net or []),
                *ffmpeg_protocols(src, bridged=src != real),
                *(["-ss", f"{start:.3f}"] if start > 0 else [])]
    if p.video == "copy":
        video = ["-c:v", "copy", *(["-tag:v", "hvc1"] if p.hevc else [])]
    else:
        enc = video_encoder()
        video = [
            # Only frames marked interlaced are touched, which a TV channel
            # in MPEG-2 nearly always is.
            "-vf", "yadif=deint=1", "-c:v", enc, "-pix_fmt", "yuv420p",
            *(["-b:v", "6M"] if enc != "libx264" else
              ["-preset", "veryfast", "-crf", "21", "-maxrate", "8M",
               "-bufsize", "16M"]),
            # A keyframe at every segment boundary, or the segments come out
            # as long as the encoder's own idea of a GOP.
            "-force_key_frames", f"expr:gte(t,n_forced*{seg})"]
    # Copied AAC out of a TS comes as ADTS; the MP4 segments need it as
    # ASC, or ffmpeg stops at the first packet ("Malformed AAC bitstream").
    audio = (["-c:a", "copy", *(["-bsf:a", "aac_adtstoasc"] if p.adts else [])]
             if p.audio == "copy" else
             ["-c:a", "aac", "-ac", "2", "-b:a", "192k"])
    keep = (["-hls_list_size", str(LIVE_WINDOW_S // SEGMENT_S),
             "-hls_flags", "delete_segments+temp_file"] if p.live and not feed
            else
            # A film keeps every segment; ENDLIST at its end makes the
            # playlist a whole one (served as VOD, see serve_playlist).
            ["-hls_list_size", "0", "-hls_playlist_type", "event",
             "-hls_flags", "temp_file"])
    return [
        exe, "-hide_banner", "-loglevel", "error",
        *([] if feed else ["-nostdin"]), *opts,
        "-fflags", "+genpts", "-i", src,
        # A feed carries only the chosen track (cast_feed.reader_args).
        "-map", "0:v:0?", "-map", f"0:a:{0 if feed else p.audio_track}?", "-sn", "-dn",
        *video, *audio, "-max_muxing_queue_size", "1024",
        "-f", "hls", "-hls_time", str(seg),
        "-hls_segment_type", "fmp4", "-hls_fmp4_init_filename", "init.mp4",
        *keep, "-hls_segment_filename", "s%05d.m4s", PLAYLIST,
    ]


def serve_playlist(body: bytes, from_start: bool = False) -> bytes:
    """A playlist as it goes out: a film's, once ffmpeg has finished it,
    as the VOD playlist it now is; a broadcast's pieces (*from_start*)
    played from their first segment, not from the newest."""
    if from_start:
        body = cast_feed.start_at_beginning(body)
    if b"#EXT-X-ENDLIST" in body:
        return body.replace(b"#EXT-X-PLAYLIST-TYPE:EVENT",
                            b"#EXT-X-PLAYLIST-TYPE:VOD")
    return body


def segments_in(playlist: bytes) -> int:
    return sum(1 for line in playlist.splitlines()
               if line.strip() and not line.startswith(b"#"))


# -- the firewall --------------------------------------------------------------

def parse_firewall(state: str, block_all: str, app: str) -> bool:
    """Whether socketfilterfw's answers say macOS refuses incoming
    connections for this app: the firewall on, and every connection
    blocked or this app named as blocked. Not yet asked is not refused -
    macOS asks the user then."""
    s = state.lower()
    if "disabled" in s or "state = 0" in s or "enabled" not in s:
        return False
    ba = block_all.lower()
    if "state = 2" in s or ("enabled" in ba and "disabled" not in ba):
        return True
    a = app.lower()
    return "block" in a and not any(w in a for w in ("permit", "allow", "unblock"))


def app_path() -> str:
    """This app as the firewall names it: the .app bundle when frozen."""
    exe = sys.executable
    marker = ".app/Contents/MacOS/"
    if marker in exe:
        return exe.split(marker, 1)[0] + ".app"
    return exe


def firewall_blocks(run: Callable[..., Any] = subprocess.run) -> bool:
    """macOS's application firewall would turn the Apple TV away. False
    off macOS and whenever it cannot be told."""
    if sys.platform != "darwin" or not os.access(SOCKETFILTERFW, os.X_OK):
        return False

    def ask(*args: str) -> str:
        try:
            res = run([SOCKETFILTERFW, *args], capture_output=True,
                      timeout=5)
            return (res.stdout or b"").decode("utf-8", "replace")
        except Exception:
            return ""

    blocked = parse_firewall(ask("--getglobalstate"), ask("--getblockall"),
                             ask("--getappblocked", app_path()))
    if blocked:
        log.info("airplay: the macOS firewall refuses incoming connections "
                 "for this app")
    return blocked


# -- serving -------------------------------------------------------------------

_TYPES = {".m3u8": "application/vnd.apple.mpegurl", ".m4s": "video/iso.segment",
          ".mp4": "video/mp4"}


class _Server(ConnectionLimitMixin, ExclusiveBindMixin, ThreadingHTTPServer):
    daemon_threads = True
    bridge: "AirPlayBridge"

    def handle_error(self, request: Any, client_address: Any) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, BrokenPipeError,
                            TimeoutError, ConnectionAbortedError)):
            return                      # the receiver hung up
        log.info("airplay bridge: a request failed (%s)", exc)


class _Handler(IdleTimeoutMixin, BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _Server

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass                            # the app has its own log

    def do_HEAD(self) -> None:
        self._answer(body=False)

    def do_GET(self) -> None:
        self._answer(body=True)

    def _answer(self, body: bool) -> None:
        """One file of the HLS set - only under the run's token, only a
        plain name, only one found in the run's own folder (never a path
        built from the request, as in cast_bridge._hls_file)."""
        bridge = self.server.bridge
        path = self.path.split("?", 1)[0]
        prefix = bridge.prefix
        if not prefix or not secrets.compare_digest(
                path[:len(prefix)].encode(), prefix.encode()):
            self.send_error(404)
            return
        name = path[len(prefix):]
        if not _hls_name_ok(name):
            self.send_error(404)
            return
        who = str(self.client_address[0])
        if not bridge.admits(who):
            bridge.refused_peer()
            self.send_error(403)
            return
        bridge.saw(who)
        file = _hls_file(bridge.folder, name)
        if file is None:
            self.send_error(404)
            return
        try:
            with open(file, "rb") as f:
                data = f.read()
        except OSError:
            self.send_error(404)
            return
        ext = os.path.splitext(name)[1]
        if ext == ".m3u8":
            data = serve_playlist(data, bridge.feed is not None)
        self.send_response(200)
        self.send_header("Content-Type",
                         _TYPES.get(ext, "application/octet-stream"))
        self.send_header("Content-Length", str(len(data)))
        if ext == ".m3u8":
            self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        if body:
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass


class AirPlayBridge:
    """One stream as HLS on the LAN for as long as an AirPlay cast runs."""

    def __init__(self) -> None:
        self.exe: str | None = None          # a stand-in, for tests
        self.prefix: str | None = None
        self.folder: str | None = None
        #: What it converts is private: its segments in memory alone.
        self.private = False
        self.url: str = ""
        self.plan: Plan | None = None
        self.error = ""
        # Whether anything but this computer asked for the stream: the
        # Apple TV got through (the firewall let it).
        self.remote_seen = False
        # How much room a pause may take - set by the cast strip; the live
        # window (LIVE_WINDOW_S) is what bounds it here.
        self.cap = 0
        #: The pieces ffmpeg reads (the archive, the rewind buffer), if any.
        self.feed: cast_feed.Feed | None = None
        #: How ffmpeg reads an http(s) stream: its alias through the app's
        #: bridge (hand_over), for the run.
        self._way: net_bridge.Handoff | None = None
        self._own: set[str] = set()
        #: The one address besides this computer's own that is served: the
        #: first that asked for this run's stream - the Apple TV (admits).
        self._peer: str | None = None
        self._refused_told = False
        self._private_cap = 0
        #: A run on the disk stopped because private viewing began.
        self.private_stopped = False
        self._run = 0
        # One run at a time between start() and the watch that may end it.
        self._run_lock = threading.RLock()
        self._server: _Server | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self._tail: collections.deque[str] = collections.deque(maxlen=8)
        self._lock = threading.Lock()

    @staticmethod
    def available() -> bool:
        return ffmpeg_path() is not None

    @property
    def hls(self) -> bool:
        """Serving a playlist now - what the strip asks to know whether the
        TV can move within it by itself."""
        return self._server is not None

    def running(self) -> bool:
        p = self._proc
        return p is not None and p.poll() is None

    def on_disk(self) -> bool:
        """Whether a run is going whose segments are on the disk - for
        private viewing turned on meanwhile, which sends the cast again."""
        return self._server is not None and not getattr(self, "private", False)

    def start(self, p: Plan, start: float = 0.0,
              net: list[str] | None = None,
              feed: cast_feed.Feed | None = None,
              net_for: cast_feed.NetFor | None = None,
              headers: dict[str, str] | None = None) -> str:
        """Begin converting *p* and serving it (_start); returns the
        playlist's address on the LAN - and watch the run while it lasts
        (_watch). *headers*: the source's own (Nerd's), which the app's
        bridge adds to what ffmpeg reads."""
        with self._run_lock:
            url = self._start(p, start, net, feed, net_for, headers)
            run = self._run
        threading.Thread(target=self._watch, args=(run,), name="airplay-watch",
                         daemon=True).start()
        return url

    def _start(self, p: Plan, start: float, net: list[str] | None,
               feed: cast_feed.Feed | None, net_for: cast_feed.NetFor | None,
               headers: dict[str, str] | None = None) -> str:
        """Begin converting *p* and serving it; returns the playlist's
        address on the LAN. ffmpeg starts at once: by the time someone has
        picked their Apple TV, the first segments are there. With *feed*,
        ffmpeg reads its pieces (each read with *net_for*'s options); the
        bridge owns it from now and closes it when another stream replaces
        it or the bridge stops."""
        self._stop(keep=feed)
        exe = self.exe or ffmpeg_path()
        if not exe:
            raise RuntimeError("no ffmpeg")
        # What plays privately (core/privacy): its segments in memory out of
        # a disk's reach (cast_bridge.private_cast_dir), or not converted at
        # all - never on the disk. The run before has gone already.
        from ..core import privacy
        self.private = bool(privacy.playing_private())
        private_dir = private_cast_dir() if self.private else None
        if self.private and not (private_dir and private_cap(private_dir, PRIVATE_CAP)):
            if feed is not None:
                feed.close()
            log.info("airplay bridge: a private cast is not converted - no memory out of a "
                     "disk's reach for its work")
            from ..i18n import LocalizedError
            raise LocalizedError("cast_err_private_memory")
        if feed is None and "://" in p.url:
            # Its address, Nerd's proxy and the headers that may hold a
            # token never in ffmpeg's arguments: an alias through the app's
            # bridge, which keeps what a playlist names off this computer
            # and the home network too (core/net_bridge.py).
            way = hand_over(p.url, headers)
            if way is None:
                from ..i18n import LocalizedError
                raise LocalizedError("cast_err_no_bridge")
            self._way = way
        self.plan, self.error, self.remote_seen = p, "", False
        self._peer, self._refused_told, self.private_stopped = None, False, False
        self._private_cap = private_cap(private_dir, PRIVATE_CAP) if private_dir else 0
        self._run += 1
        self._tail.clear()
        if private_dir:
            self.folder = tempfile.mkdtemp(prefix=f"{os.getpid()}-airplay-", dir=private_dir)
        else:
            self.folder = tempfile.mkdtemp(prefix=folder_prefix(), dir=_cache_dir())
        self.prefix = f"/{secrets.token_urlsafe(18)}/"
        server = _Server(("0.0.0.0", 0), _Handler)
        server.bridge = self
        threading.Thread(target=server.serve_forever,
                         kwargs={"poll_interval": 0.2}, daemon=True).start()
        self._server = server
        host = lan_address()
        self._own = {"127.0.0.1", "::1", "::ffff:127.0.0.1", host,
                     f"::ffff:{host}"}
        self.url = f"http://{host}:{server.server_address[1]}{self.prefix}{PLAYLIST}"
        way = self._way
        args = ffmpeg_args(exe, p, start, net, feed=feed is not None,
                           read=way.address if way is not None else "")
        try:
            self._proc = subprocess.Popen(
                args, cwd=self.folder,
                stdin=subprocess.PIPE if feed is not None else subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                env=way.env if way is not None else None,
                creationflags=NO_WINDOW)
        except OSError as e:
            self.stop()
            raise RuntimeError(f"ffmpeg did not start ({e})") from e
        if feed is not None and self._proc.stdin is not None:
            self.feed = feed
            feed.attach(self._proc.stdin, exe, net_for, audio=p.audio_track, headers=headers)
        # Its pid beside its files: a run that crashes leaves ffmpeg pulling
        # the channel - one of the account's connections - and the next
        # start ends it (sweep_leftovers).
        try:
            with open(os.path.join(self.folder, PIDFILE), "w") as fh:
                fh.write(str(self._proc.pid))
        except OSError:
            pass
        threading.Thread(target=self._drain, args=(self._proc,),
                         daemon=True).start()
        log.info("airplay bridge: serving on port %d (%s; picture %s, sound "
                 "%s, %s)", server.server_address[1], p.why,
                 p.video, p.audio,
                 f"the {feed.kind} in pieces, one playlist" if feed is not None
                 else "live" if p.live else "film")
        if p.costs_cpu:
            log.info("airplay bridge: the picture is converted to H.264 "
                     "here (%s) - this costs the processor", video_encoder())
        return self.url

    def _drain(self, proc: subprocess.Popen[bytes]) -> None:
        last, said = "", 0
        try:
            assert proc.stderr is not None
            for raw in iter(proc.stderr.readline, b""):
                line = raw.decode("utf-8", "replace").strip()
                if not line or line == last:
                    continue
                last = line
                self._tail.append(line)
                said += 1
                if said <= 20:
                    log.info("airplay bridge: ffmpeg: %s", line)
        except Exception:
            pass

    def _playlist(self) -> bytes:
        file = _hls_file(self.folder, PLAYLIST)
        if file is None:
            return b""
        try:
            with open(file, "rb") as f:
                return f.read()
        except OSError:
            return b""

    def written(self) -> float:
        """Seconds the playlist holds - how far the TV can move in it."""
        return cast_feed.written(self._playlist())

    def ready(self) -> bool:
        """The playlist has enough to start: LEAD segments of a channel (an
        Apple TV starts three segments from the live edge - pieces read here
        too: handed one, the Apple TV played on where it was), one of a film
        - or all there is of something shorter."""
        body = self._playlist()
        n = segments_in(body)
        if b"#EXT-X-ENDLIST" in body:
            return n > 0
        return n >= (LEAD if self.plan is not None and self.plan.live else 1)

    def wait_ready(self, timeout: float = READY_WAIT_S,
                   stopping: Callable[[], bool] | None = None) -> bool:
        """Wait for ready(); False when ffmpeg gave up (self.error says
        why), the time ran out or *stopping* says the cast went away."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.ready():
                return True
            proc = self._proc
            if proc is None or (stopping is not None and stopping()):
                return False
            if proc.poll() is not None:
                time.sleep(0.2)                 # the last lines of stderr
                if self.ready():
                    return True
                self.error = self.error or (self._tail[-1] if self._tail else
                                            f"ffmpeg exited ({proc.returncode})")
                return False
            time.sleep(0.1)
        self.error = self.error or "no stream after %d s" % timeout
        return False

    def _watch(self, run: int) -> None:
        """Once a second while run *run* lasts: private viewing begun since
        it started (core/privacy) ends a run whose segments are on the disk
        at once - sent again, it is converted in memory or not at all; a
        private run's segments kept within their room (private_cap), past
        which ffmpeg stops - as it does with less free on the disk than a
        recording leaves (a film's every segment is kept)."""
        from ..core import privacy
        from ..core.recording import DISK_FLOOR
        while True:
            privacy.wait_change(WATCH_EVERY)     # at once as it begins
            with self._run_lock:
                if self._run != run or self._server is None:
                    return
                if not self.private:
                    if privacy.playing_private():
                        log.info("airplay bridge: private viewing began - the segments on the "
                                 "disk stopped")
                        self.private_stopped = True
                        self.error = "private viewing began"
                        self._stop()
                        return
                    try:
                        free = shutil.disk_usage(self.folder or "").free
                    except OSError:
                        continue
                    if free >= DISK_FLOOR or self._proc is None or self._proc.poll() is not None:
                        continue
                    log.warning("airplay bridge: %d MB free on the disk - ffmpeg stopped", free >> 20)
                    self.error = "the disk is nearly full"
                elif folder_bytes(self.folder) <= self._private_cap:
                    continue
                else:
                    log.warning("airplay bridge: a private cast's segments reached their room in "
                                "memory (%d MB) - ffmpeg stopped", self._private_cap >> 20)
                    self.error = "no more room in memory for a private cast"
                proc = self._proc
            if proc is not None and proc.poll() is None:
                for step, grace in ((proc.terminate, 1.0), (proc.kill, 0.5)):
                    try:
                        step()
                        proc.wait(timeout=grace)
                        break
                    except Exception:
                        continue
            if self.private:
                return      # one on the disk is watched on: private viewing may begin

    def admits(self, addr: str) -> bool:
        """Whether *addr* may be served this run: this computer's own player
        always; of every other address only the first that asked for the
        run's stream - the Apple TV, which asks within seconds of being
        told. Another device that learnt the address is refused (403)."""
        if addr in self._own:
            return True
        with self._lock:
            if self._peer is None:
                self._peer = addr
                log.info("airplay bridge: served to the first receiver that asked, alone")
            return addr == self._peer

    def refused_peer(self) -> None:
        """Another address than the receiver asked: said once a run."""
        if not self._refused_told:
            self._refused_told = True
            log.warning("airplay bridge: a request from another address than the receiver was refused")

    def saw(self, addr: str) -> None:
        if addr not in self._own and not self.remote_seen:
            self.remote_seen = True
            log.info("airplay bridge: the receiver is reading the stream")

    def stop(self) -> None:
        self._stop()

    def _stop(self, keep: cast_feed.Feed | None = None) -> None:
        with self._lock:
            proc, self._proc = self._proc, None
            server, self._server = self._server, None
            folder, self.folder = self.folder, None
            feed, self.feed = self.feed, None
            way, self._way = self._way, None
        if feed is not None:
            # Done with, unless it is the one being started again.
            feed.detach() if feed is keep else feed.close()
        if proc is not None:
            for step, grace in ((proc.terminate, 1.0), (proc.kill, 0.5)):
                try:
                    step()
                    proc.wait(timeout=grace)
                    break
                except Exception:
                    continue
        if server is not None:
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass
            log.info("airplay bridge: stopped")
        if folder:
            shutil.rmtree(folder, ignore_errors=True)
        if way is not None:
            way.close()
        self.prefix, self.url = None, ""


PIDFILE = "ffmpeg.pid"
#: A run's folder names the copy of the app it is: airplay-<its pid>-...
#: Two copies may run at once, and a sweep leaves a live one's cast alone.
_OWNER = re.compile(r"airplay-(\d+)-")


def folder_prefix() -> str:
    """The start of this copy's run folders' names (``_OWNER``)."""
    return f"airplay-{os.getpid()}-"


def _owner(name: str) -> int | None:
    """The pid of the copy a run folder is from; None for a folder of a
    version before it was named (a leftover then, as it always was)."""
    m = _OWNER.match(name)
    return int(m.group(1)) if m else None


def _alive(pid: int, run: Callable[..., Any] = subprocess.run) -> bool:
    """Whether process *pid* - the copy a run folder is from - still runs;
    unknown counts as running: a live copy's cast is never ended."""
    if pid == os.getpid():
        return True
    if sys.platform == "win32":
        # os.kill(pid, 0) is no probe there: 0 is CTRL_C_EVENT.
        try:
            out = run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                      capture_output=True, text=True, timeout=3,
                      creationflags=NO_WINDOW).stdout
        except (OSError, subprocess.SubprocessError):
            return True
        return str(pid) in (out or "")
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True             # there, another account's
    return True


def _is_ffmpeg(pid: int, run: Callable[..., Any] = subprocess.run) -> bool:
    """Whether process *pid* is an ffmpeg (a pid can have been reused)."""
    try:
        if sys.platform == "win32":
            out = run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                      capture_output=True, text=True, timeout=3,
                      creationflags=NO_WINDOW).stdout
        else:
            out = run(["ps", "-p", str(pid), "-o", "comm="],
                      capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return "ffmpeg" in (out or "").lower()


def _end(pid: int, run: Callable[..., Any] = subprocess.run) -> None:
    try:
        if sys.platform == "win32":
            run(["taskkill", "/PID", str(pid), "/F"], capture_output=True,
                timeout=3, creationflags=NO_WINDOW)
        else:
            import signal
            os.kill(pid, signal.SIGTERM)
    except (OSError, subprocess.SubprocessError):
        pass


def sweep_leftovers(base: str | None = None,
                    run: Callable[..., Any] = subprocess.run) -> int:
    """End the ffmpeg of an AirPlay run that could not tidy up (a crash, a
    kill) and remove its files; how many ffmpeg were ended. Such an ffmpeg
    goes on pulling the channel, which takes one of the account's
    connections from the player. Only a run of a copy no longer running:
    another copy's cast goes on (``_owner``, ``_alive``)."""
    ended = 0
    try:
        base = base or cast_cache_dir()
        names = [n for n in os.listdir(base) if n.startswith("airplay-")]
    except OSError:
        return 0
    for name in names:
        owner = _owner(name)
        if owner is not None and _alive(owner, run):
            continue
        folder = os.path.join(base, name)
        try:
            with open(os.path.join(folder, PIDFILE)) as fh:
                pid = int(fh.read().strip() or 0)
        except (OSError, ValueError):
            pid = 0
        if pid > 0 and pid != os.getpid() and _is_ffmpeg(pid, run):
            _end(pid, run)
            ended += 1
            log.info("airplay bridge: ended an ffmpeg a run before left")
        shutil.rmtree(folder, ignore_errors=True)
    return ended


def _cache_dir() -> str:
    """The cast cache folder, swept of what an AirPlay run that could not
    tidy up (a crash, a kill) left behind."""
    base = cast_cache_dir()
    sweep_leftovers(base)
    return base
