"""AirPlay's bridge: any stream as HLS an Apple TV plays.

An Apple TV fetches what it is handed itself, and it plays HLS and MP4 -
not a continuous MPEG transport stream, not Matroska, not MP2 sound. So
before an address goes to it, the plan decides (plan()):

- Already HLS or MP4 (an Xtream channel's .m3u8, an MP4 film) with codecs
  it takes: handed over as it is, no bridge.
- Anything else: the app's own player (cast_player.py) repackages it here
  as HLS with fragmented MP4 segments and a small HTTP server serves that on
  the LAN, under a path with an unguessable token:

      provider --> our player (copied) --> HTTP --> Apple TV

H.264 and HEVC pictures and AAC, AC-3 and E-AC-3 sound are copied
untouched, which costs almost nothing. Sound the Apple TV refuses (MP2,
MP3...) becomes AAC, with more than two channels (DTS, TrueHD...) E-AC-3; a
picture it refuses (MPEG-2, MPEG-4 Part 2, VP9...) is made H.264 by the same
player (cast_picture.py). What nobody knew of the stream is found out as it
is read, and it is begun again as H.264 once (``_ended``). A channel keeps a rolling live playlist (LIVE_WINDOW_S of it, so a pause holds); a
film keeps every segment and its playlist ends as a VOD one, so the TV's
own remote can scrub it - but for one that plays privately, whose beginning
goes as its room in memory fills.

The archive and the rewind buffer come in pieces (providers/cast_feed.py):
then the converter reads them one after the other, and the playlist
is one EVENT playlist that grows for as long as the cast runs - the Apple
TV plays on from one piece into the next, and can go back within what is
written.

A subtitle that was chosen goes along, as to a Chromecast (cast_bridge.py):
one of text as WebVTT beside the picture, the only one the playlist names
and asked to be shown (``shown_subtitle``); one that is a picture drawn into
the video (cast_picture.py). Either way the stream comes through here, also
one the Apple TV could fetch itself. None rides along a feed.

Platform-neutral on purpose: the AVKit side is services/airplay_macos.py,
and everything here is tested on Linux.
"""
from __future__ import annotations

import os
import math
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

from ..core import channel_prefs, net_bridge, own_convert, run_folder
from ..core.log import log
from ..core.player_exec import NO_WINDOW
from ..core.exclusive_bind import ConnectionLimitMixin, ExclusiveBindMixin, IdleTimeoutMixin
from . import cast_feed, cast_picture, cast_player
from .cast_bridge import (PRIVATE_CAP, WATCH_EVERY, CastBridge, _endless, _hls_file, _hls_name_ok,
                          _timeshift, cast_cache_dir, folder_bytes, lan_address,
                          private_cap, private_cast_dir)
from .cast_bridge import hand_over as cast_hand_over

# What an Apple TV plays out of an HLS stream: these are copied untouched.
COPY_VIDEO = frozenset({"h264", "hevc"})
COPY_AUDIO = frozenset({"aac", "ac3", "eac3"})
# Names players give the same codec, in one word.
_ALIASES = {
    "avc": "h264", "avc1": "h264", "h265": "hevc", "hvc1": "hevc",
    "hev1": "hevc", "mpeg2": "mpeg2video", "ac-3": "ac3", "e-ac-3": "eac3",
    "ec-3": "eac3", "aac-latm": "aac_latm", "latm": "aac_latm",
}
# The player says which codecs play, not which of them is the picture: known names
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

# Seconds per segment of a film - Apple's HLS authoring spec asks for 6.
SEGMENT_S = 6
#: The least a playlist says its picture may peak at, in bits a second.
PEAK_MIN = 20_000_000
ASKED_SAID = 12         # the receiver's first files, each named in the log
BEFORE_LEAST_S = 30.0   # a film begun later than this is told where it is (told_from)
FILM_LEAD_S = 24.0      # a film is handed over with this much of it made
FILM_LEAD_WAIT_S = 3.0  # ... or with two segments this long after its first
FILM_ONE_WAIT_S = 9.0   # ... or with the one there is after this long
#: A channel's, and a seek's pieces' (cast_feed): the Apple TV wants LEAD of
#: them before it takes a stream, so a channel is on the TV after 6 s of it
#: rather than 18.
LIVE_SEGMENT_S = 2
#: However far apart the picture's key frames are: a film with ten seconds
#: between them had the Apple TV wait for thirty at every jump. Called 2 in
#: the playlist, as HLS rounds.
SEGMENT_MOST_S = 2.4
LIVE_WINDOW_S = 300         # how much of a channel the playlist keeps
LEAD = 3                    # segments a live playlist has before it goes
#: How far behind the newest piece a channel is begun, where there is that
#: much: a provider sends in lumps, and the Apple TV stood still for seconds
#: at one with only the LEAD pieces in hand.
RESERVE_S = 18.0
#: A provider gives its first seconds at once: with LEAD made, so long is
#: waited for the rest of them.
RESERVE_WAIT_S = 1.5
READY_WAIT_S = 30.0         # how long the first playlist may take
ANEW_S = 2.0                # a run begun again waits so long for the provider
PLAYLIST = cast_player.MASTER

SOCKETFILTERFW = "/usr/libexec/ApplicationFirewall/socketfilterfw"


def codec_name(codec: str) -> str:
    c = (codec or "").strip().lower()
    return _ALIASES.get(c, c)


def split_codecs(codecs: list[str] | tuple[str, ...]) -> tuple[list[str], list[str]]:
    """(picture codecs, sound codecs) among *codecs*, by one name each;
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


def is_picture(subs: dict[str, Any] | None) -> bool:
    """Whether the subtitle *subs* is a picture (DVB, PGS, VobSub): drawn
    into the video, or not shown at all."""
    return subs is not None and str(subs.get("codec") or "").lower() in cast_picture.BITMAP_SUBS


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
    url: str                # direct: what the TV fetches; else what is read here
    live: bool = False
    video: str = "copy"     # "copy" or "h264"
    audio: str = "copy"     # "copy", "aac" or "eac3"
    audio_track: int = 0    # among the stream's sound tracks
    why: str = ""
    codec: str = ""         # the picture's, when it cannot be copied
    burn: int | None = None     # the subtitle drawn into the picture, among all of them

    @property
    def picture(self) -> cast_picture.Picture | None:
        """What the picture has to be made into, None when it is copied."""
        if self.direct or self.video == "copy":
            return None
        return cast_picture.Picture(self.codec, burn=self.burn)


def plan(url: str, source: str = "", codecs: list[str] | tuple[str, ...] = (),
         live: bool = False, audio_track: int = 0,
         own_network: bool = False, subs: dict[str, Any] | None = None) -> Plan:
    """The way *url* (what a receiver would be offered - a channel's HLS
    address) or *source* (what the player reads) reaches the Apple TV.

    *codecs*: what is known to play (the player's names, picture and sound mixed;
    empty when unknown). *own_network*: the source sends a user agent,
    headers or a proxy of its own - which the Apple TV would not, so only
    the player here, which does, may read it. *subs*: the subtitle chosen,
    as cast_player.look lists it."""
    video, audio = split_codecs(codecs)
    v_ok = all(c in COPY_VIDEO for c in video)
    a_ok = all(c in COPY_AUDIO for c in audio)
    # HEVC never goes as it is: an Apple TV plays HEVC in HLS only in fMP4
    # segments tagged hvc1, and a provider's HLS is MPEG-TS - the sound
    # plays, the picture stays black. The bridge copies it into fMP4 with
    # that tag; no picture is converted.
    hevc = "hevc" in video
    burn = int(subs.get("index") or 0) if is_picture(subs) and subs is not None else None
    if v_ok and a_ok and audio_track == 0 and not own_network and not hevc and subs is None:
        for cand in (url, source):
            if cand and direct_ok(cand):
                return Plan(True, cand, live, why="already HLS or MP4")
    reasons = [r for r, bad in (
        (f"picture {','.join(video)} to h264", not v_ok),
        ("HEVC copied into fMP4, the only HLS an Apple TV plays it in", v_ok and hevc),
        (f"sound {','.join(audio)} to aac", not a_ok),
        (f"sound track {audio_track}", audio_track > 0),
        ("a subtitle beside the picture", subs is not None and burn is None),
        ("a subtitle drawn into the picture", burn is not None),
        ("the source's own user agent, headers or proxy", own_network))
        if bad]
    return Plan(False, source or url, live,
                video="copy" if v_ok and burn is None else "h264",
                audio="copy" if a_ok else "aac", burn=burn,
                audio_track=max(0, int(audio_track)),
                codec=next((c for c in video if c not in COPY_VIDEO), ""),
                why="; ".join(reasons) or "not HLS or MP4")


def refine(p: Plan, probed: dict[str, Any]) -> Plan:
    """*p* with what the player found in the stream: which codecs to copy."""
    if p.direct:
        return p
    found = [str(probed.get("video") or "")]
    tracks = list(probed.get("audio") or [])
    if 0 <= p.audio_track < len(tracks):
        found.append(str(tracks[p.audio_track]))
    video, audio = split_codecs(found)
    v_ok = all(c in COPY_VIDEO for c in video)
    a_ok = all(c in COPY_AUDIO for c in audio)
    channels = list(probed.get("channels") or [])
    many = p.audio_track < len(channels) and channels[p.audio_track] > 2
    return replace(p, video="copy" if v_ok and p.burn is None else "h264",
                   audio="copy" if a_ok else "eac3" if many else "aac",
                   codec="" if v_ok else video[0])


# -- reading the provider -------------------------------------------------------

def endless(source: str) -> bool:
    """A broadcast by its address: a panel's live and archive streams."""
    return _endless(source)


def probe(source: str, agent: str = "", timeout: float = 20.0,
          headers: dict[str, str] | None = None) -> dict[str, Any]:
    """The stream's codecs and length, from the app's own player: "video",
    "audio" (each track's), "channels" (theirs), "duration" (0 for a broadcast),
    and its "tracks" as a cast's menu lists them; empty on any
    failure - not knowing is a reason to copy, never to refuse. An http(s)
    *source* is read as an alias through the app's bridge (hand_over), with
    the source's user *agent* and *headers*."""
    out: dict[str, Any] = {"video": "", "audio": [], "duration": 0.0}
    way = hand_over(source, headers)
    if way is None:
        return out
    try:
        found = cast_player.look(source, way, agent, timeout)
    finally:
        way.close()
    return {"video": codec_name(found["video"]), "duration": found["duration"],
            "audio": [codec_name(t["codec"]) for t in found["audio"]],
            "channels": [int(t.get("channels") or 0) for t in found["audio"]],
            "tracks": {"audio": found["audio"], "subtitle": found["subtitle"]}}


def hand_over(url: str, headers: dict[str, str] | None = None) -> net_bridge.Handoff | None:
    """How the player reads the stream at *url*: cast_bridge.hand_over's
    way - an alias through the app's bridge, the source's own *headers*
    added there."""
    return cast_hand_over(url, headers)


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
          ".mp4": "video/mp4", ".vtt": "text/vtt"}


def _apple_language(tag: str) -> str:
    """A language as HLS names it (RFC 5646: two letters where there are
    two), which is how the Apple TV's menu knows it."""
    tag = tag.lower()
    for code, others in channel_prefs.LANGUAGES.items():
        if tag == code or tag in others:
            return others[0]
    return tag


def shown_subtitle(master: bytes) -> bytes:
    """*master* with its subtitle as an Apple TV shows it: its language in
    HLS's own words, and never FORCED - one that is, is left out of the
    Apple TV's menu and shown only when Apple thinks it is needed, and this
    one was chosen."""
    out = []
    for line in master.decode("utf-8", "replace").splitlines(keepends=True):
        if line.startswith("#EXT-X-MEDIA:TYPE=SUBTITLES"):
            line = line.replace(",FORCED=YES", ",FORCED=NO")
            tag = re.search(r',LANGUAGE="([^"]*)"', line)
            if tag is not None:
                line = line.replace(tag[0], f',LANGUAGE="{_apple_language(str(tag[1]))}"')
        out.append(line)
    return "".join(out).encode()


def roomy(master: bytes) -> bytes:
    """*master* with a peak of PEAK_MIN at least: it is written as the first
    segment is ready, which is often a dark opening. Never more than the
    picture was seen to need where that is higher: with three times a 4K
    film's, the Apple TV read the playlists and asked for no picture."""
    return re.sub(rb"(?<![-A-Z])BANDWIDTH=(\d+)", lambda m: b"BANDWIDTH=%d" % max(int(m.group(1)), PEAK_MIN), master)


_HIGH_TIER = re.compile(rb"(\b(?:hvc1|hev1)\.[0-9A-Za-z]+\.[0-9A-Fa-f]+\.)H(?=\d)")


def main_tier(master: bytes) -> bytes:
    """*master* with an HEVC picture's High tier not named. An Apple TV plays
    such a picture (many 4K films are one), but told of it beforehand it
    reads the playlists and stands still, without a word of why."""
    return _HIGH_TIER.sub(rb"\1L", master)


_PROMISES = re.compile(rb',(?:CODECS|RESOLUTION|FRAME-RATE|VIDEO-RANGE)=(?:"[^"]*"|[^,\r\n]*)')
_HDR = re.compile(rb",VIDEO-RANGE=(?!SDR)")


def unpromised(master: bytes) -> bytes:
    """*master* with nothing said of an HDR or High tier picture but its rate.
    An Apple TV plays such a film from the picture's own playlist, which says
    nothing; told beforehand what it is, it read the playlists and asked for
    no picture. Only what is needed for the sound and the subtitle stays."""
    if _HDR.search(master) is None and _HIGH_TIER.search(master) is None:
        return master
    return b"".join(_PROMISES.sub(b"", line) if line.startswith(b"#EXT-X-STREAM-INF:") else line
                    for line in master.splitlines(keepends=True))


_LONG = re.compile(rb"^#EXTINF:(\d+(?:\.\d+)?)", re.M)
_TARGET = re.compile(rb"^#EXT-X-TARGETDURATION:\d+", re.M)


def told_from(playlist: bytes, start: float) -> bytes:
    """A film's *playlist*, begun *start* seconds into it, as one of the whole
    film: what comes before is listed as missing (EXT-X-GAP, RFC 8216bis) and
    playing begins after it - so the TV's own clock says where in the film
    it is, not 0:00."""
    aim = _TARGET.search(playlist)
    at = playlist.find(b"#EXTINF:")
    if start <= 0 or aim is None or at < 0:
        return playlist
    count = max(1, math.ceil(start / max(1, int(aim[0].rsplit(b":", 1)[1]))))
    end = b"vtt" if b".vtt" in playlist else b"m4s"
    gap = b"#EXT-X-GAP\n#EXTINF:%.5f,\ngap.%s\n" % (start / count, end)
    head = playlist[:at].replace(b"#EXT-X-VERSION:7", b"#EXT-X-VERSION:8").replace(
        b"#EXT-X-START:TIME-OFFSET=0,", b"#EXT-X-START:TIME-OFFSET=%.3f," % start)
    return head + gap * count + playlist[at:]


class _Folder(cast_player.Folder):
    """A run's files, the subtitle named for Apple. A channel's (*live*)
    playlists promise no longer pieces than they hold, rounded as HLS rounds
    them: an Apple TV begins only with LEAD times that promise in the list,
    and pieces of 3.2 s that were called 4 had it wait for one more - or
    never begin."""

    high_tier = False
    live = False
    target = LIVE_SEGMENT_S
    newest = -1             # the number of the newest piece
    gap = 0.0               # the longest time between two pieces
    _made_at = _began = 0.0

    def put(self, name: str | None, data: bytes | None, stopping: threading.Event) -> bool:
        if self.live and data is not None and name is not None and name.endswith(".m3u8") and name != PLAYLIST:
            longest = max((float(x) for x in _LONG.findall(data)), default=0.0)
            self.target = max(self.target, int(longest + 0.5))
            data = _TARGET.sub(b"#EXT-X-TARGETDURATION:%d" % self.target, data)
            if not self.from_start:
                data = cast_player.start_behind(data, RESERVE_S)
        hit = cast_player._SEGMENT.match(name) if self.live and data is not None and name else None
        if hit and hit.group(1) == self._leading:
            now = time.monotonic()
            if self._made_at:
                self.gap = max(self.gap, now - self._made_at)
            self._made_at, self.newest = now, int(hit.group(2))
        return super().put(name, data, stopping)

    def begins(self) -> bool:
        """Whether an Apple TV begins a channel on what is made."""
        return self.ready(LEAD) and (self.ended or self.seconds >= LEAD * self.target - 0.05)

    def reserved(self) -> bool:
        """Whether there is a reserve to begin with, or no more to wait for."""
        if not self.begins():
            return False
        self._began = self._began or time.monotonic()
        return self.from_start or self.ended or self.seconds >= RESERVE_S \
            or time.monotonic() - self._began >= RESERVE_WAIT_S

    def begun(self) -> bool:
        return self._asked >= LEAD

    def hand(self) -> str:
        """How a channel stands, for the log: the pieces the receiver has
        not asked for, how long since one was made, and the longest between
        two since this was last said."""
        now = time.monotonic()
        since = now - self._made_at if self._made_at else 0.0
        gap, self.gap = max(self.gap, since), 0.0
        return (f"{max(0, self.newest - self._asked)} piece(s) made and not asked for, the last made "
                f"{since:.1f} s ago, the longest between two {gap:.1f} s")

    def _chosen(self, data: bytes) -> bytes:
        data = super()._chosen(data)
        self.high_tier = _HIGH_TIER.search(data) is not None
        return main_tier(roomy(shown_subtitle(unpromised(data))))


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
        if bridge.made is not None:
            bridge.made.asked(name)
        file = _hls_file(bridge.folder, name)
        bridge.gave(who, name, file is not None)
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
        if ext == ".m3u8" and name != PLAYLIST:
            data = told_from(data, bridge.before)
        if ext == ".vtt":
            bridge.reads_subtitle(who)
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
        self.prefix: str | None = None
        self.folder: str | None = None
        self._first_at = 0.0        # when the run's first segment was seen
        self.made: _Folder | None = None     # the files in it
        #: What it converts is private: its segments in memory alone.
        self.private = False
        self.url: str = ""
        self.plan: Plan | None = None
        self.error = ""
        #: Why the last run, done as it was, is not the whole stream; "" when it is.
        self.cut = ""
        #: The picture's codec, when it turned out to be one that cannot be copied.
        self.unfit = ""
        #: Why the last run ended before its time (a DOPE_REASON), 0 for none.
        self.reason = 0
        #: Begins the run again with its picture made H.264, when that is why
        #: the last one ended (``wait_ready`` calls it, once).
        self._anew: Callable[[], None] | None = None
        # Whether anything but this computer asked for the stream: the
        # Apple TV got through (the firewall let it).
        self.remote_seen = False
        #: Seconds of a film before what is made, told to the TV as missing.
        self.before = 0.0
        # How far a film may be made ahead of the TV, as Settings say
        # (CastHub.set_room); a channel is bound by its window (LIVE_WINDOW_S).
        self._cap = CastBridge.CAP
        #: The pieces the converter reads (the archive, the rewind buffer), if any.
        self.feed: cast_feed.Feed | None = None
        #: How the player reads an http(s) stream: its alias through the app's
        #: bridge (hand_over), for the run.
        self._way: net_bridge.Handoff | None = None
        self._own: set[str] = set()
        #: The one address besides this computer's own that is served: the
        #: first that asked for this run's stream - the Apple TV (admits).
        self._peer: str | None = None
        self._refused_told = self._subs_told = False
        self._asked: dict[str, int] = {}    # what the receiver was given, by its name
        self.asked_at, self._offers = 0.0, 0    # when it last asked for something new
        self._private_cap = 0
        #: A run on the disk stopped because private viewing began.
        self.private_stopped = False
        self._run = 0
        # One run at a time between start() and the watch that may end it.
        self._run_lock = threading.RLock()
        self._server: _Server | None = None
        self._proc: cast_player.Conversion | None = None
        self._lock = threading.Lock()

    @staticmethod
    def available() -> bool:
        return cast_player.available()

    @property
    def cap(self) -> int:
        return self._cap

    @cap.setter
    def cap(self, value: int) -> None:
        """Said while a film goes, it holds from now on."""
        self._cap = value
        made = self.made
        if made is not None and made.cap:
            made.cap = value

    def broke_off(self) -> str:
        """Why what is served stops before the stream's own end; "" when it
        does not."""
        return self.error or self.cut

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

    def start(self, p: Plan, start: float = 0.0, agent: str = "",
              feed: cast_feed.Feed | None = None,
              headers: dict[str, str] | None = None,
              audio: dict[str, Any] | None = None,
              subs: dict[str, Any] | None = None) -> str:
        """Begin converting *p* and serving it (_start); returns the
        playlist's address on the LAN - and watch the run while it lasts
        (_watch). *agent*, *headers*: the source's own (Nerd's). *audio*:
        the sound track chosen, as it was listed (p.audio_track alone
        without it). *subs*: the subtitle chosen, sent beside the picture
        unless *p* draws it in."""
        if feed is not None or p.burn is not None:
            subs = None
        with self._run_lock:
            try:
                cast_picture.check(p.picture)       # before the running one is stopped
            except Exception:
                if feed is not None:
                    feed.close()
                raise
            url = self._start(p, start, agent, feed, headers, audio, subs)
            run = self._run
        threading.Thread(target=self._watch, args=(run,), name="airplay-watch",
                         daemon=True).start()
        return url

    def _start(self, p: Plan, start: float, agent: str,
               feed: cast_feed.Feed | None, headers: dict[str, str] | None,
               audio: dict[str, Any] | None, subs: dict[str, Any] | None) -> str:
        """Begin converting *p* and serving it; returns the playlist's
        address on the LAN. The converter starts at once: by the time
        someone has picked their Apple TV, the first segments are there.
        With *feed*, it reads its pieces; the bridge owns it from now and
        closes it when another stream replaces it or the bridge stops."""
        self._stop(keep=feed)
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
        if feed is None:
            # Through the app's bridge, which adds Nerd's proxy and headers
            # and keeps what a playlist names off this computer and the home
            # network (core/net_bridge.py).
            way = hand_over(p.url, headers)
            if way is None:
                from ..i18n import LocalizedError
                raise LocalizedError("cast_err_no_bridge")
            self._way = way
        self.plan, self.error, self.unfit, self.remote_seen = p, "", "", False
        self.reason, self._anew = 0, None
        self._peer, self._refused_told, self.private_stopped = None, False, False
        self._subs_told, self._asked, self.asked_at, self._offers = False, {}, 0.0, 0
        self._private_cap = private_cap(private_dir, PRIVATE_CAP) if private_dir else 0
        self._run += 1
        if private_dir:
            self.folder = tempfile.mkdtemp(prefix=f"{os.getpid()}-airplay-", dir=private_dir)
        else:
            self.folder = run_folder.make(_cache_dir(), folder_prefix())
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
        try:
            self._convert(p, start, agent, feed, headers,
                          audio or ({"index": p.audio_track} if p.audio_track else None), subs)
        except Exception as e:
            self.error = str(e)
            if feed is not None:
                feed.close()
            self.stop()
            raise RuntimeError(f"the player did not start ({e})") from e
        log.info("airplay bridge: serving on port %d (%s; picture %s, sound "
                 "%s%s, %s)", server.server_address[1], p.why,
                 p.video, p.audio,
                 ", the subtitle drawn in" if p.burn is not None
                 else ", the subtitle as webvtt beside it" if subs is not None else "",
                 f"the {feed.kind} in pieces, one playlist" if feed is not None
                 else "live" if p.live else "film")
        return self.url

    def _convert(self, p: Plan, start: float, agent: str, feed: cast_feed.Feed | None,
                 headers: dict[str, str] | None, audio: dict[str, Any] | None,
                 subs: dict[str, Any] | None) -> None:
        way, rolling, run = self._way, p.live and (feed is None or feed.live), self._run
        # The chosen sound alone is taken, by its number in the stream.
        self._first_at, self.cut = 0.0, ""
        self.made = _Folder(self.folder or "", None, subs, from_start=not rolling,
                            cap=0 if rolling else self.cap, room=self._private_cap if self.private else 0)
        self.before = 0.0 if p.live or feed is not None or start < BEFORE_LEAST_S else start
        origin: Any = p.url if way is None or way.bridge is not None else way.address
        body: cast_feed.Body | None = None
        let_go = None
        if feed is not None:
            self.feed = feed
            pipe = feed.attach(agent, headers)
            origin, let_go = pipe.read, pipe.let_go
        elif way is not None and way.bridge is not None and _timeshift(p.url):
            # Its end is the end of the stretch: never a connection made anew.
            body = cast_feed.Body(way, agent, start)
            origin, let_go = body.read, body.let_go
        # A channel's segments are shorter, see LIVE_SEGMENT_S. HEVC comes tagged
        # hvc1 from the player, the one way Apple plays it.
        def again(codec: str) -> None:
            self._convert(replace(p, video="h264", codec=codec), start, agent, feed, headers, audio, subs)

        def ended(code: int, error: str, reason: int, missing: int) -> None:
            self._ended(code, error, reason, missing, run, again)

        # A jump in a film: short pieces, for the TV to begin at once.
        short = feed is not None or p.live or self.before > 0
        self.made.live = short
        track, made = None if audio is None else int(audio.get("index") or 0), self.made

        def put(name: str | None, data: bytes | None, stopping: threading.Event) -> bool:
            if track is not None and data is not None and name == PLAYLIST \
                    and not any(s.encode() in data for s in cast_player.SOUNDS):
                log.info("airplay bridge: the chosen sound is not in the stream - its first one instead")
                self._anew = lambda: self._convert(p, start, agent, feed, headers, None, subs)
                return False
            if p.picture is not None and data is not None and cast_player.lost_picture(name, data):
                self.error = "the picture could not be made into H.264"
                return False
            return made.put(name, data, stopping)

        self._proc = cast_player.Conversion(
            origin, put, "hls", sound="fit" if p.audio == "copy" else p.audio,
            segment=LIVE_SEGMENT_S if short else SEGMENT_S, most=SEGMENT_MOST_S if short else 0.0,
            window=LIVE_WINDOW_S // LIVE_SEGMENT_S if rolling else 0,
            start=start if feed is None and body is None else 0.0,
            agent=agent, way=way, picture=p.picture, track=track, let_go=let_go, at_end=ended)

    def _ended(self, code: int, error: str, reason: int, missing: int, run: int,
               again: Callable[[str], None]) -> None:
        """Why a run ended before its time, in the player's words - *again*
        kept when all it takes is a picture made H.264 (it is given what
        the picture is)."""
        if self._run == run and not code:
            self.cut = cast_player.cut_short(code, reason, missing)
        elif self._run == run and self._anew is None:
            log.info("airplay bridge: the player: %s", error or "it stopped")
            unfit = cast_player.unfit_picture(error)
            self.unfit, self.reason = unfit, reason
            if self.unfit and self.plan is not None and self.plan.video == "copy" and cast_picture.ready():
                self._anew = lambda: again(unfit)
                return
            self.error = self.error or error or "the player stopped"

    def why(self) -> str:
        """The app's words' key for why the last run did not work, or ""."""
        return own_convert.why_key(self.reason)

    def written(self) -> float:
        """Seconds the playlist holds - how far the TV can move in it."""
        return self.made.seconds if self.made is not None else 0.0

    def ready(self) -> bool:
        """The playlist has enough to start: LEAD segments of a channel (an
        Apple TV starts three segments from the live edge - pieces read here
        too: handed one, the Apple TV played on where it was), FILM_LEAD_S of
        a film - or all there is of something shorter. A film's playlist is
        read again only after as long as its longest segment: handed one of
        ten seconds alone, the Apple TV had played it before it knew of the
        next. A server that is slow about it is waited for FILM_LEAD_WAIT_S, and
        for the second segment FILM_ONE_WAIT_S."""
        made = self.made
        if made is None:
            return False
        if getattr(made, "live", False) or self.plan is not None and self.plan.live:
            return made.reserved()
        if not made.ready(1):
            self._first_at = 0.0
            return False
        self._first_at = self._first_at or time.monotonic()
        proc = self._proc
        waited = time.monotonic() - self._first_at
        return made.ended or made.seconds >= FILM_LEAD_S or proc is None or proc.poll() is not None \
            or waited >= (FILM_LEAD_WAIT_S if made.ready(2) else FILM_ONE_WAIT_S)

    def wait_ready(self, timeout: float = READY_WAIT_S,
                   stopping: Callable[[], bool] | None = None) -> bool:
        """Wait for ready(); False when the player gave up (self.error says
        why), the time ran out or *stopping* says the cast went away."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.ready():
                return True
            proc = self._proc
            if proc is None or (stopping is not None and stopping()):
                return False
            if proc.poll() is not None:
                if self.ready():
                    return True
                again, self._anew = self._anew, None
                if again is not None and self._made_over(again):
                    end = time.monotonic() + timeout
                    continue
                self.error = self.error or "nothing in the stream to play"
                return False
            time.sleep(0.1)
        self.error = self.error or "no stream after %d s" % timeout
        return False

    def _made_over(self, again: Callable[[], None]) -> bool:
        """The run begun again another way - its picture made H.264, or
        without the sound that was not there -, once the provider has had
        its moment to see the last one go."""
        if self.unfit:
            log.info("airplay bridge: the picture is %s - making it H.264", self.unfit)
        run = self._run
        time.sleep(ANEW_S)
        with self._run_lock:
            if self._run != run or self._server is None or self.plan is None:
                return False
            if self.unfit:
                self.plan = replace(self.plan, video="h264", codec=self.unfit)
            self.unfit, self.reason = "", 0
            try:
                again()
            except Exception as e:      # noqa: BLE001 - said as any run's end
                self.error = str(e) or type(e).__name__
                return False
            return True

    def _watch(self, run: int) -> None:
        """Once a second while run *run* lasts: private viewing begun since
        it started (core/privacy) ends a run whose segments are on the disk
        at once - sent again, it is converted in memory or not at all; a
        private run's segments kept within their room (private_cap), past
        which the converter stops - as it does with less free on the disk than a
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
                    log.warning("airplay bridge: %d MB free on the disk - the conversion stopped", free >> 20)
                    self.error = "the disk is nearly full"
                elif folder_bytes(self.folder) <= self._private_cap:
                    continue
                else:
                    log.warning("airplay bridge: a private cast's segments reached their room in "
                                "memory (%d MB) - the converter stopped", self._private_cap >> 20)
                    self.error = "no more room in memory for a private cast"
                proc = self._proc
            if proc is not None and proc.poll() is None:
                proc.terminate()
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

    def gave(self, addr: str, name: str, there: bool) -> None:
        """What the receiver asked for, for the log: its first files, and
        any that was not there."""
        if addr in self._own:
            return
        with self._lock:
            times = self._asked[name] = self._asked.pop(name, 0) + 1
            count = len(self._asked)
            if times == 1:
                self.asked_at = time.monotonic()
        if times == 1 and (count <= ASKED_SAID or not there):
            log.debug("airplay bridge: the receiver asked for %s%s", name, "" if there else " - not there")

    def offered_anew(self) -> str:
        """The address for a receiver that never began, as one it has not
        met; what it asks for is counted from here."""
        with self._lock:
            self._asked, self.asked_at = {}, 0.0
            self._offers += 1
            return f"{self.url}?{self._offers}"

    def asked_for(self) -> str:
        """The receiver's files so far: how many, and the last one."""
        with self._lock:
            names = list(self._asked)
        return f"{len(names)} file(s), the last {names[-1]}" if names else "nothing"

    def _text(self, name: str) -> str:
        try:
            with open(os.path.join(self.folder or "", name), encoding="utf-8", errors="replace") as f:
                return f.read()
        except OSError:
            return ""

    def shape(self) -> str:
        """What the playlists promise the receiver, for the log: numbers
        and codecs alone."""
        wide = next((line for line in self._text(PLAYLIST).splitlines()
                     if line.startswith("#EXT-X-STREAM-INF:")), "").partition(":")[2]
        rows = [line for line in self._text("main.m3u8").splitlines() if line.startswith("#")]
        long = [line[8:].rstrip(",") for line in rows if line.startswith("#EXTINF:")]
        return f"{wide}; {' '.join(r[1:] for r in rows if not r.startswith(('#EXTINF', '#EXTM3U')))[:300]}; pieces of {', '.join(long[:6])} s"

    def hand(self) -> str:
        """A channel's reserve, for the log ("" for a film, and before the
        receiver has begun)."""
        made = self.made
        return made.hand() if made is not None and made.live and not made.from_start and made.begun() else ""

    def plain(self) -> bool:
        """The picture's own playlist offered instead of the one above it,
        which says what the stream is and may promise something the receiver
        will not begin on. Only where the sound is in it too; a subtitle is
        left out. Whether ``url`` is another now."""
        text = self._text(PLAYLIST)
        if not self.url.endswith("/" + PLAYLIST) or "main.m3u8" not in text or "TYPE=AUDIO" in text:
            return False
        self.url = self.url.removesuffix(PLAYLIST) + "main.m3u8"
        return True

    def high_tier(self) -> bool:
        """An HEVC picture of the High tier (main_tier)."""
        return bool(getattr(self.made, "high_tier", False))

    def reads_subtitle(self, addr: str) -> None:
        """The receiver asked for a piece of the subtitle: said once a run -
        whether it does is the first thing to know when none is seen."""
        if addr not in self._own and not self._subs_told:
            self._subs_told = True
            log.info("airplay bridge: the receiver is reading the subtitle")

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
            proc.terminate()
            try:
                proc.wait(timeout=1.5)
            except Exception:
                log.info("airplay bridge: the converter is slow to stop - not waiting for it")
        if server is not None:
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass
            log.info("airplay bridge: stopped")
        if folder:
            run_folder.remove(folder)
        if way is not None:
            way.close()
        self.prefix, self.url, self.made = None, "", None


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


def sweep_leftovers(base: str | None = None,
                    run: Callable[..., Any] = subprocess.run) -> int:
    """Remove the files of an AirPlay run that could not tidy up (a crash,
    a kill); how many runs' there were. Only of a copy no longer running:
    another copy's cast goes on. Its folder's lock says so
    (core/run_folder.py) - where there is none, the process in its name
    (``_owner``, ``_alive``)."""
    try:
        base = base or cast_cache_dir()
        names = [n for n in os.listdir(base) if n.startswith("airplay-")]
    except OSError:
        return 0
    swept = 0
    for name in names:
        path = os.path.join(base, name)
        held, owner = run_folder.in_use(path), _owner(name)
        if held or held is None and owner is not None and _alive(owner, run):
            continue
        if held is False and not run_folder.leftover(path):
            continue                    # another copy's, made this moment
        shutil.rmtree(os.path.join(base, name), ignore_errors=True)
        swept += 1
    return swept


def _cache_dir() -> str:
    """The cast cache folder, swept of what an AirPlay run that could not
    tidy up (a crash, a kill) left behind."""
    base = cast_cache_dir()
    sweep_leftovers(base)
    return base
