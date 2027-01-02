"""A local bridge that makes a stream castable when the receiver refuses it.

Some channels are perfectly ordinary H.264 video with Dolby Digital Plus
audio. The player plays them without blinking; a Chromecast that is not an
Ultra or a Google TV has no E-AC-3 decoder at all and answers IDLE/ERROR
without ever saying why. No address, no MIME type and no retry can change
that - the only way such a channel reaches the TV is to hand it something it
can decode.

So the app's own player converts it here (cast_player.py) and this serves
the result on the LAN:

    provider --> our player (audio to AAC, video copied) --> HTTP --> Chromecast

Copying the video is the whole trick: it costs almost nothing, and it is
only the audio that the receiver could not decode. A picture the receiver
cannot take is made H.264 by the same player (cast_picture.py): one it has
no decoder for, one larger or faster than it takes, half pictures for an
older one, a subtitle that is a picture. What a stream holds is often not
known before it is read; one that turns out so is begun again as H.264
(``_anew``), and remembered (``_learnt``) for the next seek in it.

The bridge is started only when a direct cast will not do, it serves exactly
one stream at a time, and stopping the cast stops both the server and the
converter.

One fragmented MP4 down one response is what most casts get. HLS is for what
that cannot carry: a text subtitle (WebVTT beside the picture), another
sound track than the first, and the archive and the rewind buffer, which
come in pieces (cast_feed.py) - the receiver plays on from one piece into
the next and can go back within what is written, and a pause still costs
the provider nothing (the segments go on being written).
"""

from __future__ import annotations

import hmac
import ipaddress
import os
import re
import secrets
import shutil
import socket
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO

from ..core import net_bridge, own_convert
from ..core.exclusive_bind import ConnectionLimitMixin, ExclusiveBindMixin, IdleTimeoutMixin
from ..core.log import log
from . import cast_feed, cast_picture, cast_player
from .cast_picture import BITMAP_SUBS

if TYPE_CHECKING:
    from . import cast_beside       # brought in by the first cast that needs it

# What a Cast receiver decodes. Anything outside these has to be made into
# something else; anything inside is copied through untouched.
SAFE_VIDEO = {"h264", "avc1", "vp8"}
SAFE_AUDIO = {"aac", "aac-latm", "mp3", "vorbis", "opus"}
#: Pictures the newer receivers decode (Ultra, Google TV) and the others not.
NEWER_VIDEO = {"hevc", "h265", "vp9", "av1"}
#: Pictures no receiver decodes.
OLD_VIDEO = {"mpeg2", "mpeg2video", "mpeg1", "mpeg1video", "mpeg4", "vc1"}

# A player User-Agent: panels routinely refuse anything that looks automated.
_UA = "VLC/3.0.20 LibVLC/3.0.20"


# What each generation of receiver can take, as (max lines, max frames a
# second). Zero means no limit.
#
# Named after what the device IS, because nobody knows their receiver's
# maximum profile level and everybody knows which one they bought:
#
#   Chromecast 1 (2013)                 1080p30   H.264 up to L4.1
#   Chromecast 2, 3, Audio (2015-18)    1080p60
#   Chromecast with Google TV HD (2022) 1080p60
#   Ultra (2016), Google TV 4K (2020),
#   Google TV Streamer (2024)           2160p60   HEVC/VP9, HDR
#
# The limit is the decoder and the size, not the bitrate - a 4K stream is
# not slow on a first-generation dongle, it is undecodable.
QUALITY = {
    "original": (0, 0),        # newest: 4K and 60 fps, nothing adapted
    "hd": (1080, 0),           # ordinary: 4K comes down to 1080, frame rate
                               # left alone, because 1080p60 is within it
    "oldest": (1080, 30),      # first generation: 1080p30 is its ceiling
}

def normalise_quality(value: str | None) -> str:
    """A stored setting, in today's terms.

    Devices have been written down as "720p", "720p30" and "older" as this
    question changed shape. Every one of those was somebody saying "this is
    an old receiver", so they all mean the oldest tier now - which is
    kinder to them than they were: it caps a 4K film at 1080p30 instead of
    720p, and a first-generation dongle decodes 1080p30 perfectly well.
    """
    if not value or value == "original":
        return "original"
    if value in QUALITY:
        return value
    return "oldest"

def cast_cache_dir() -> str:
    """Where a cast's working files live, swept clean of older runs.

    The app's own cache directory, so it is on disk (a Linux /tmp is often
    tmpfs, which is RAM, and a paused broadcast runs to gigabytes) and so a
    user clearing the cache picks it up. Anything left behind by a run that
    did not get to tidy up - a crash, a kill - goes on the way in, because
    nobody wants to discover four gigabytes of a fortnight-old pause. Never
    what another copy of the app is casting from now (core/run_folder.py).
    """
    try:
        from ..core.workers import default_image_cache_dir
        base = default_image_cache_dir("cast")
    except Exception:
        base = Path.home() / ".cache" / "dopeiptv" / "cast"
    base.mkdir(parents=True, exist_ok=True)
    from ..core import run_folder
    run_folder.sweep(str(base), "cast-")
    return str(base)


#: A private cast's work in memory at most this much, and at most half of
#: what that memory has free (the rest of the system lives there too).
PRIVATE_CAP = 1 << 30
#: Less than this free there and a private cast is not converted at all.
PRIVATE_LEAST = 64 << 20


def private_cast_dir() -> str | None:
    """Where a cast's working files live while what it plays is private
    (core/privacy): a folder in memory that swap cannot carry to a disk
    (core/memory_safe), with what a run that ended without tidying left
    there swept - or None, and a private cast is converted nowhere."""
    try:
        from ..core import memory_safe
        base = memory_safe.private_folder("cast")
        if base is None:
            return None
        memory_safe.sweep(base)
        return str(base)
    except Exception as e:      # never on a disk instead
        log.info("cast bridge: no folder in memory for a private cast (%s)", e)
        return None


def private_cap(folder: str, cap: int) -> int:
    """What a private cast's work may take in *folder*: the cap Settings
    give, PRIVATE_CAP, half of what is free there - 0 when that is too
    little to be worth it."""
    try:
        free = shutil.disk_usage(folder).free
    except OSError:
        return 0
    room = min(int(cap), PRIVATE_CAP, max(0, free - PRIVATE_LEAST) // 2)
    return room if room >= PRIVATE_LEAST else 0


#: How often a running converter looks at private viewing and its room.
WATCH_EVERY = 1.0


def folder_bytes(folder: str | None) -> int:
    """What the files under *folder* take - a converter's work."""
    total = 0
    for root, _dirs, files in os.walk(folder or ""):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


def lan_address(towards: Iterable[str] = ()) -> str:
    """This machine's address on the LAN, as the receiver will see it: the
    one on the way to *towards* (the receiver's addresses) when they are
    known - with a VPN on, the way out is the tunnel, where no TV is.

    A UDP socket is 'connected' to an outside address to find out which
    interface the kernel would route through - nothing is sent, and it is the
    only way that survives a machine with several interfaces (Wi-Fi, Ethernet,
    a VPN, Docker) where the hostname resolves to the wrong one.
    """
    for address in towards:
        here = _way_to(address, 9)
        if here and not here.startswith(("127.", "0.")):
            return here
    return _way_to("8.8.8.8", 80) or "127.0.0.1"


def _way_to(address: str, port: int) -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((address, port))
        return str(s.getsockname()[0])
    except Exception:
        return ""
    finally:
        s.close()


def search_addresses() -> list[str]:
    """Where a search for receivers goes out: as it always has, and from
    every other network card at home - with a VPN on the first is the
    tunnel's."""
    from .castv2 import _own_addresses
    return list(dict.fromkeys([lan_address(), *_own_addresses()]))


def _whose(url: str) -> dict | None:
    """The source a cast's stream at *url* is from, as the bridge judges
    where its connections may land: the cast's (core/nerd.cast_source) - or
    none for the app's own server on this computer (the rewind buffer's)."""
    if cast_feed.is_loopback(url):
        return None
    from ..core import nerd
    return nerd.cast_source()


def hand_over(url: str, headers: dict | None = None) -> "net_bridge.Handoff | None":
    """How the player reads a cast's stream at *url* (core/net_bridge
    .hand_over): an alias through the app's bridge for an http(s) address,
    the address itself for anything else - it stays inside the app. None
    when an http(s) one cannot be handed over so - nothing is started."""
    if not url.lower().startswith(("http://", "https://")):
        return net_bridge.Handoff(url)
    way = net_bridge.hand_over(_whose(url), url, headers)
    if way is None:
        log.warning("cast bridge: the converter cannot be handed this stream privately - "
                    "not started")
    return way


def probe_tracks(source: str) -> dict:
    """What *source* holds (cast_player.look), read as a cast reads it.
    Empty on any failure: not being able to list the tracks is a reason to
    offer no choice, never a reason to block a cast."""
    way = hand_over(source)
    if way is None:
        return cast_player.empty()
    try:
        return cast_player.look(source, way, _UA)
    finally:
        way.close()


def _endless(source: str) -> bool:
    """Whether this is a broadcast rather than something with an end.

    Decides how much of an HLS set is kept: a channel rolls a short window
    and deletes behind itself, a film keeps every segment so the
    television's own remote can scrub it. Read off the address because that
    is what the bridge is given - a panel's live and catch-up streams both
    say so in their path, and everything else is a file with a length.
    """
    path = source.split("?", 1)[0].lower()
    return "/live/" in path or _timeshift(source)


def _timeshift(source: str) -> bool:
    path = source.split("?", 1)[0].lower()
    return "/timeshift/" in path or "timeshift.php" in path


HLS_SEGMENT = 2          # seconds per segment (longer where the picture has fewer places to cut)
HLS_WINDOW = 12          # segments a broadcast keeps listed
#: How many streams' pictures are remembered as ones to make over.
LEARNT_MAX = 50


def picture_for(codecs: list[str], quality: str, subs: dict | None, newer: bool,
                draw: bool = False) -> cast_picture.Picture | None:
    """What the picture has to be made into before the receiver takes
    it, or None: it is copied. Unknown codecs are assumed fine - being wrong
    means the same refusal we already had. *newer*: the receiver decodes
    HEVC and the like. *draw*: a text subtitle is drawn in as well."""
    height, fps = QUALITY.get(quality, (0, 0))
    burn = None
    if subs is not None and (draw or str(subs.get("codec") or "").lower() in BITMAP_SUBS):
        burn = int(subs.get("index") or 0)
    bad = next((c for c in codecs if c in OLD_VIDEO or c in NEWER_VIDEO and not newer), "")
    if not (height or fps or bad or burn is not None):
        return None
    return cast_picture.Picture(bad, height, fps, burn)


#: The sample entries of an MP4's picture, as the codecs they are.
_ENTRIES = {b"hvc1": "hevc", b"hev1": "hevc", b"vp09": "vp9", b"av01": "av1", b"mp4v": "mpeg2video", b"vc-1": "vc1"}


def picture_in(init: bytes) -> str:
    """The codec of the picture an MP4's opening announces, "" for H.264 or
    none: what a stream nobody had looked into turned out to be."""
    at = init.find(b"stsd")
    while at >= 0:
        name = _ENTRIES.get(init[at + 16:at + 20])
        if name:
            return name
        at = init.find(b"stsd", at + 4)
    return ""


class _Spool:
    """The recording behind a cast, in pieces, so what has been watched can
    be thrown away while the rest keeps arriving.

    One file would have answered just as well until the arithmetic was done:
    it grows for the whole sending, not just for a pause, and a football
    match is three hours. What actually has to be kept is the stretch between
    the slowest reader and the write head - seconds of it while the
    television is playing, and exactly the length of a pause while it is not.
    Pieces make that possible: finish one, and once everybody is past it, it
    is deleted.
    """

    PIECE = 16_000_000          # a few seconds of a copied broadcast

    def __init__(self, folder: str, cap: int, room: int = 0) -> None:
        self.folder, self.cap = folder, cap
        #: All it may take (a private cast's memory): three quarters of it are
        #: used ahead of the television, in pieces small enough that the one
        #: behind and the one being written fit in the rest.
        self.room = room
        if room:
            self.PIECE = min(self.PIECE, room // 16)
        self.index = 0          # the piece being written
        self.total = 0
        # The fragmented MP4's opening - everything before the first moof.
        # A television that drops its connection during a pause and comes
        # back needs this before anything else will decode, and by then the
        # piece it was in has usually been thrown away.
        self.init = b""
        self._sniff: bytes | None = b""
        self.full = False       # at the cap: waiting for the television
        self._w: BinaryIO | None = None
        self._wrote = 0
        self._at: dict[int, int] = {}       # reader id -> piece it is on
        self.oldest = 0                     # the first piece still on disk
        self._done = False                  # its run is over: gone with its last reader
        self._lock = threading.Lock()
        os.makedirs(folder, exist_ok=True)

    def _path(self, i: int) -> str:
        return os.path.join(self.folder, f"piece{i:05d}")

    def write(self, data: bytes, stopping: threading.Event) -> bool:
        """Take *data* - waiting while the cap's worth lies ahead of the
        television; False when the run is to end."""
        return all(self._write(data[at:at + self.PIECE], stopping) for at in range(0, len(data), self.PIECE))

    def _write(self, data: bytes, stopping: threading.Event) -> bool:
        while not self._room():
            if not self.full:
                log.info("cast bridge: %d MB ahead of the television - waiting for it", self.cap // 10**6)
                self.full = True
            if stopping.wait(0.25):
                return False
        self.full = False
        with self._lock:
            if self._done:
                return False
            if self._sniff is not None:
                self._sniff += data
                cut = self._sniff.find(b"moof")
                if cut >= 4:
                    self.init, self._sniff = self._sniff[:cut - 4], None
                elif len(self._sniff) > 4_000_000:
                    self._sniff = None      # not fragmented; give up looking
            while data:
                if self._w is None or self._wrote >= self.PIECE:
                    self._roll()
                room = self.PIECE - self._wrote
                assert self._w is not None
                self._w.write(data[:room])
                self._w.flush()
                self._wrote += len(data[:room])
                self.total += len(data[:room])
                data = data[room:]
            self._prune()
        return not stopping.is_set()

    def _room(self) -> bool:
        # How far ahead of the slowest reader we have got. That, and not
        # the length of the sending, is what a pause actually costs.
        with self._lock:
            behind = self.index - (min(self._at.values()) if self._at else 0)
            return behind * self.PIECE < (min(self.cap, self.room * 3 // 4) if self.room else self.cap)

    def _roll(self) -> None:
        if self._w is not None:
            self._w.close()
            self.index += 1
        self._w = open(self._path(self.index), "wb")
        self._wrote = 0

    def _prune(self) -> None:
        keep = min(self._at.values()) if self._at else self.index
        for i in range(self.oldest, max(0, keep - 1)):
            try:
                os.remove(self._path(i))
            except OSError:
                pass
            self.oldest = i + 1

    def first_kept(self) -> int:
        """The oldest piece still on disk. Where a television that dropped
        its connection during a pause has to pick the recording up again -
        starting at the beginning would be starting at a file that was
        thrown away twenty minutes ago, and it simply waited for ever."""
        with self._lock:
            return self.oldest

    def complete(self, i: int) -> bool:
        """Whether piece *i* has been written in full."""
        with self._lock:
            return i < self.index

    def reader(self) -> "_SpoolReader":
        return _SpoolReader(self)

    def close(self) -> None:
        """Nothing more is written. What there is goes once nobody reads it:
        a television plays on to the end of what was made for it."""
        with self._lock:
            if self._w is not None:
                try:
                    self._w.close()
                except OSError:
                    pass
                self._w = None
            self._done = True
        self.tidy()

    def tidy(self) -> None:
        with self._lock:
            over = self._done and not self._at
        if over:
            shutil.rmtree(self.folder, ignore_errors=True)


class _SpoolReader:
    """One television's way through the recording."""

    def __init__(self, spool: _Spool) -> None:
        self.spool = spool
        self.i = spool.first_kept()
        self._f: BinaryIO | None = None
        # Coming in part way through means coming in without the opening the
        # decoder needs, and in the middle of a fragment. Hand over the
        # opening, then skip to where the next fragment starts.
        self._head = spool.init if self.i else b""
        self._align = self.i > 0
        # Under the spool's lock: write() takes min() over these on the
        # converter's thread, and a dict that grows during that iteration raises -
        # which ended the cast whenever the receiver reconnected.
        with spool._lock:
            spool._at[id(self)] = self.i

    def read(self, n: int) -> bytes:
        """The next bytes, or b"" when there are none yet."""
        if self._head:
            head, self._head = self._head, b""
            return head
        while True:
            if self._f is None:
                path = self.spool._path(self.i)
                if not os.path.exists(path):
                    return b""
                self._f = open(path, "rb")
            chunk = self._f.read(n)
            if chunk:
                if self._align:
                    cut = chunk.find(b"moof")
                    if cut < 4:
                        continue            # still mid-fragment; keep looking
                    self._align, chunk = False, chunk[cut - 4:]
                return chunk
            # Nothing more in this piece. Move on only once it is finished -
            # otherwise this is simply the write head, and more is coming.
            if not self.spool.complete(self.i):
                return b""
            self._f.close()
            self._f, self.i = None, self.i + 1
            with self.spool._lock:
                self.spool._at[id(self)] = self.i

    def close(self) -> None:
        if self._f is not None:
            try:
                self._f.close()
            except OSError:
                pass
            self._f = None
        with self.spool._lock:
            self.spool._at.pop(id(self), None)
        self.spool.tidy()


def _same(given: str, own: str | None) -> bool:
    """Whether *given* (off the network) is *own* - an address with the
    run's token in it - compared in the same time whatever the two share:
    how soon a comparison stops says how much of a guess was right."""
    if not own:
        return False
    return hmac.compare_digest(given.encode("utf-8", "replace"), own.encode("utf-8"))


def _under(path: str, prefix: str | None) -> bool:
    """Whether *path* starts with the run's *prefix* (its token)."""
    return bool(prefix) and _same(path[:len(prefix or "")], prefix)


class _Server(ConnectionLimitMixin, ExclusiveBindMixin, ThreadingHTTPServer):
    """The bridge's own HTTP server, with the shouting turned off.

    A Chromecast opens connections, probes them and drops them as a matter
    of course, and socketserver prints a full traceback for every one -
    pages of "Connection reset by peer" that look like the app falling over
    and say nothing about the cast.
    """

    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, BrokenPipeError,
                            TimeoutError, ConnectionAbortedError)):
            return                      # the receiver hung up; not our news
        log.info("cast bridge: a request failed (%s)", exc)


# The only file names this server will answer for. The bridge listens on the
# LAN so the television can reach it, which means anything else on the
# network can ask it for a file too - and every name it should ever be asked
# for is one we wrote into a playlist ourselves: a letter or digit, then
# letters, digits, dots, underscores and hyphens. Checked character by
# character, not with a regular expression: one pass over a name a stranger
# on the network chose, whatever its shape (the pattern it replaces was
# capped by length for the same reason, and code scanning still read it as
# a backtracking risk).
_HLS_FIRST = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789")
_HLS_CHARS = _HLS_FIRST | frozenset("._-")
# Longer than any name the player gives a playlist or a segment, by a wide margin.
_HLS_NAME_MAX = 128


def _hls_name_ok(name: str) -> bool:
    return (0 < len(name) <= _HLS_NAME_MAX and name[0] in _HLS_FIRST
            and all(c in _HLS_CHARS for c in name))


def _hls_file(folder: str | None, name: str) -> str | None:
    """The path of *name* inside *folder*, or None if it is not there.

    The name off the network is COMPARED against a listing we produce; the
    path handed back is the directory entry's own. Nothing from the request
    is ever joined onto a path, so there is no traversal to reason about -
    on any platform's idea of a separator, and with no second guard needed
    after the fact to check where the join landed.
    """
    if not folder:
        return None
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.name == name and entry.is_file():
                    return entry.path
    except OSError:
        pass                        # the folder went away mid-cast
    return None


def _peer(address: str) -> str:
    """An address as it is compared: an IPv4-mapped IPv6 as its IPv4."""
    try:
        ip = ipaddress.ip_address(str(address or "").split("%", 1)[0])
    except ValueError:
        return str(address or "")
    mapped = getattr(ip, "ipv4_mapped", None)
    return str(mapped or ip)


def receiver_addresses(receiver: str) -> frozenset[str]:
    """The addresses the receiver *receiver* (its address or name, as the
    cast found it) may fetch from: the address itself, or what its name
    resolves to - empty when that is not known, and then the token alone
    guards the stream, as before."""
    host = str(receiver or "").strip().strip("[]")
    if not host:
        return frozenset()
    try:
        return frozenset({_peer(str(ipaddress.ip_address(host.split("%", 1)[0])))})
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return frozenset()
    return frozenset(_peer(str(info[4][0])) for info in infos)


class _Handler(IdleTimeoutMixin, BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):        # noqa: A003 - stdlib hook
        pass                                  # the app has its own log

    def _from_receiver(self) -> bool:
        """Whether the request comes from the receiver the cast went to:
        anyone else on the network who saw the address on its way (plain
        http) gets nothing of the stream, nor a converter of its own."""
        bridge = self.server.bridge  # type: ignore[attr-defined]
        if bridge.admits(_peer(self.client_address[0]), self.path):
            return True
        bridge.refused_peer(self.client_address[0])
        self.send_error(403)
        return False

    def _headers(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        # No length is known - the response ends when the stream does, which
        # for a live channel means when the cast is stopped.
        self.send_header("Connection", "close")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()

    def do_HEAD(self) -> None:
        if not self._from_receiver():
            return
        if not _same(self.path, self.server.bridge.path):  # type: ignore[attr-defined]
            self.send_error(404)
            return
        self._headers()

    _TYPES = {".m3u8": "application/vnd.apple.mpegurl", ".m4s": "video/iso.segment",
              ".mp4": "video/mp4", ".vtt": "text/vtt"}

    def _serve_hls(self) -> None:
        """Hand over one file of the HLS set.

        Everything the receiver asks for is named in a playlist we wrote,
        so only a plain name _hls_name_ok accepts, resolving inside our own
        folder, is ever answered. Anything else is somebody on the network
        asking for something we never offered.

        The CORS header is not decoration here. A Cast receiver fetches the
        WebVTT rendition with a cross-origin request and drops it silently
        without one, which looks exactly like a stream that simply has no
        subtitles.
        """
        bridge = self.server.bridge  # type: ignore[attr-defined]
        # The query string is not part of the name: a receiver that appends
        # one should still get its file rather than a 404.
        name = self.path[len(bridge.prefix or ""):].split("?", 1)[0]
        # An ALLOWLIST, not a list of things to keep out. Every file we write
        # is a plain playlist or segment name, so anything else is somebody
        # asking for something we never offered - and a blocklist has to
        # think of every separator there is, which is how rejecting "/" let a
        # Windows backslash walk straight out of the folder. Requiring the
        # first character to be alphanumeric rules out ".." and dotfiles too.
        if not _hls_name_ok(name):
            self.send_error(404)
            return
        bridge.asked_at = time.monotonic()
        if not bridge.hls_ready(name):
            self.send_error(503)
            return
        # Look the name up in a listing of our own folder rather than
        # building a path out of the request - see _hls_file. That is what
        # keeps the network out of the filesystem; the pattern above is the
        # cheap first word, not the thing being relied on.
        path = _hls_file(bridge.hls_dir, name)
        if path is None:
            self.send_error(404)
            return
        try:
            with open(path, "rb") as f:
                body = f.read()
        except OSError:
            self.send_error(404)
            return
        if bridge.folder is not None:
            bridge.folder.asked(name)
        if len(bridge.handed) < 12:
            bridge.handed.append(name)
        # Once, and then quiet. Whether the receiver fetches the subtitles
        # at all is the one thing the sender cannot otherwise know - a
        # track can be present, switched on, and never read - so it is
        # worth a line. It is not worth one per segment for the length of a
        # film, which is what it was: forty lines a minute, saying the same
        # thing forty times.
        if name.endswith(".vtt") and not bridge.said_subs:
            bridge.said_subs = True
            log.info("cast bridge: the receiver is reading the subtitles "
                     "(%s, %d bytes)", name, len(body))
        self.send_response(200)
        self.send_header(
            "Content-Type",
            self._TYPES.get(os.path.splitext(name)[1], "application/octet-stream"))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass
        bridge.asked_at = time.monotonic()      # a slow TV reads this long

    def _serve_text(self, texts: cast_beside.Texts) -> None:
        """A slot's text, as far as it is known (cast_beside.Texts)."""
        bridge = self.server.bridge  # type: ignore[attr-defined]
        name = self.path[len(bridge.prefix or ""):] if _under(self.path, bridge.prefix) else ""
        from . import cast_beside
        slot = next((n for n in range(1, cast_beside.SLOTS + 1) if name == slot_name(n)), 0)
        if not slot:
            self.send_error(404)
            return
        body = texts.document(slot)
        if not bridge.said_subs:
            bridge.said_subs = True
            log.info("cast bridge: the receiver is reading the subtitles (%d bytes)", len(body))
        self.send_response(200)
        self.send_header("Content-Type", "text/vtt; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _serve_joined(self, texts: cast_beside.Texts) -> None:
        """The run's segments as one MP4, for as long as there is more of it
        (cast_beside.Joined). A TV that asks anew goes on from the oldest
        there still is."""
        bridge = self.server.bridge  # type: ignore[attr-defined]
        bridge.asked_at = time.monotonic()
        if not bridge.hls_ready(cast_player.MASTER):
            self.send_error(503)
            return
        from . import cast_beside
        made, began, sent = bridge.folder, time.monotonic(), 0
        try:
            init = Path(made.path, "main-init.mp4").read_bytes()
            joiner = cast_beside.Joiner(init, made.zero)
            number = made.oldest
            self._headers()
            self.wfile.write(init)
            while bridge.folder is made and bridge.texts is texts:
                more = bridge.running()         # before the look: its last segment counts
                number = max(number, made.oldest)
                segment = made.segment(number)
                if segment is None:
                    if made.ended or not more:
                        break
                    time.sleep(0.05)
                    continue
                for piece in joiner.fragments(segment):
                    self.wfile.write(piece)
                    sent += len(piece)
                    bridge.asked_at = time.monotonic()
                made.zero, number = joiner.zero, number + 1
            log.info("cast bridge: the film was read to its end after %d s, %.1f MB",
                     time.monotonic() - began, sent / 1e6)
        except (BrokenPipeError, ConnectionResetError):
            log.info("cast bridge: the receiver closed the connection after %d s, %.1f MB",
                     time.monotonic() - began, sent / 1e6)
        except (OSError, ValueError) as e:
            log.info("cast bridge: the film could not be joined (%s)", type(e).__name__)

    def do_GET(self) -> None:
        bridge = self.server.bridge  # type: ignore[attr-defined]
        if not self._from_receiver():
            return
        texts = bridge.texts
        if texts is not None:
            if _same(self.path, bridge.path):
                self._serve_joined(texts)
            else:
                self._serve_text(texts)
            return
        if bridge.hls and _under(self.path, bridge.prefix):
            self._serve_hls()
            return
        if not _same(self.path, bridge.path):
            self.send_error(404)
            return
        proc, spool = bridge.first_frames()
        if proc is None:
            self.send_error(503)
            return
        self._headers()
        began, sent = time.monotonic(), 0
        try:
            # Read from the spool, never from the converter. A television
            # takes its stream at the speed it plays it, and that speed went
            # all the way back up the chain: the converter stopped reading
            # the panel, and the panel - which has no patience for a
            # connection nobody is reading - closed it. The spool absorbs the panel's burst
            # at full speed so the connection is always being drained, and
            # the receiver is served from disk at whatever pace suits it.
            reader = spool.reader()
            try:
                while True:
                    more = bridge.filling(proc)     # before the read: its last bytes count
                    chunk = reader.read(65536)
                    if chunk:
                        self.wfile.write(chunk)
                        sent += len(chunk)
                        continue
                    if not more:
                        break
                    time.sleep(0.2)     # caught up with the converter
            finally:
                reader.close()
            log.info("cast bridge: the stream ended after %d s and %.1f MB "
                     "(exit %s) - the receiver has nothing more to play",
                     time.monotonic() - began, sent / 1e6,
                     proc.poll())
        except (BrokenPipeError, ConnectionResetError):
            log.info("cast bridge: the receiver closed the connection "
                     "after %d s", time.monotonic() - began)
        finally:
            bridge.reader_gone(proc)


def slot_name(number: int) -> str:
    return f"s{number}.vtt"


class CastBridge:
    """Serves one transcoded stream on the LAN for as long as a cast runs."""

    def __init__(self) -> None:
        self.path: str | None = None
        self.prefix: str | None = None
        self.source: str | None = None
        # Delivered as HLS instead of one long fragmented MP4: for a text
        # subtitle, which travels beside the picture as a WebVTT rendition,
        # another sound track than the first, and pieces.
        self.hls = False
        self.hls_dir: str | None = None
        self.folder: cast_player.Folder | None = None
        #: The subtitles beside a film sent as one MP4 (cast_beside.py), or
        #: None: the other two ways.
        self.texts: cast_beside.Texts | None = None
        #: The pieces the converter reads (the archive, the rewind buffer), if any.
        self.feed: cast_feed.Feed | None = None
        self.said_subs = False
        #: The playlist's files the receiver was handed, the first of them.
        self.handed: list[str] = []
        #: No playlist, whatever was chosen (start's *whole*).
        self.whole = False
        #: What the receiver is doing, in its own words ("PAUSED/None"); ""
        #: when nobody says. A run nobody reads is judged by it (_unread).
        self.receiver_state: Callable[[], str] = lambda: ""
        # When the receiver was last served a file of the playlist's.
        self.asked_at = 0.0
        # Whether the receiver has been handed the opening playlist yet.
        # Only that first one waits for a head start.
        self.hls_started = False
        self._tried = False
        # When the last run was torn down. A panel goes on counting a
        # session for a moment after the socket closes, and this account
        # allows one - so a new converter started too soon is a second
        # connection as far as the provider is concerned, and it cuts one
        # of them.
        self.stopped_at = 0.0
        #: The tracks chosen (cast_player.look's), None for the first sound
        #: and no subtitle.
        self.audio: dict | None = None
        self.subs: dict | None = None
        self.newer = False
        self.picture: cast_picture.Picture | None = None
        #: The picture's codec when the stream turned out to hold one the
        #: receiver has no decoder for and nothing here could make over.
        self.unfit = ""
        #: How the sound goes (cast_player.sound_for).
        self.sound = "aac"
        #: Why the last run ended before its time (a DOPE_REASON), 0 for none.
        self.reason = 0
        #: The run that ended is to be begun again at once, another way: its
        #: picture made over, or without the track that was not there.
        self._anew = False
        self._track_gone = 0        # how many of the sounds to try were not there
        self.beside = False
        #: Streams whose picture turned out to need making over: its codec.
        self._learnt: dict[str, str] = {}
        self.start_at = 0.0
        self.quality = "original"
        # Set to why it failed, when it did in a way that will fail the
        # same way every time. Read by spawn(), so a run that cannot work is
        # not attempted twice more while the TV waits.
        self.fatal: str = ""
        #: What the last run said as it broke off by itself, "" for one that
        #: goes or came to its end.
        self.broken = ""
        # How much room a pause may take. Set from Settings; the default is
        # about half an hour of a paused HD channel.
        self._cap = self.CAP
        # Which run of the bridge this is. A request that is still retrying
        # belongs to the run it began in - see first_frames().
        self.generation = 0
        #: The receiver's addresses, the only ones served (empty: any).
        self.peers: frozenset[str] = frozenset()
        self._refused_told = False
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._procs: list[cast_player.Conversion] = []
        # The stream now being served, and how many are reading it.
        self._current: tuple[cast_player.Conversion, _Spool, int] | None = None
        self._spools: dict[cast_player.Conversion, _Spool] = {}
        self._readers: dict[cast_player.Conversion, int] = {}
        self._tmp: str | None = None
        #: How the player reads the source: an http(s) one's alias through the app's
        #: bridge (hand_over), for the run.
        self._way: net_bridge.Handoff | None = None
        #: What it converts is private (core/privacy): its work only in
        #: memory out of a disk's reach (private_cast_dir), never on one.
        self.private = False
        self._private_dir: str | None = None
        self._private_cap = 0
        #: A run on the disk stopped because private viewing began - the
        #: window sends the cast again (ui/mw_cast._cast_private_on).
        self.private_stopped = False
        self._lock = threading.Lock()
        # One run at a time between start() and the watch that may end it.
        self._run_lock = threading.RLock()
        self._spawning = threading.Lock()
        #: One start at a time in first_frames - the run's own, so that a
        #: newer run never waits for the tries of the one before.
        self._starting = threading.Lock()

    @property
    def cap(self) -> int:
        return self._cap

    @cap.setter
    def cap(self, value: int) -> None:
        """Said while a run goes, it holds from now on."""
        self._cap = value
        with self._lock:
            made, spools = self.folder, list(self._spools.values())
        if made is not None:
            made.cap = value
        for spool in spools:
            spool.cap = value

    def broke_off(self) -> str:
        """Why what is served stops before the stream's own end; "" when it
        does not."""
        return self.fatal or self.broken

    @staticmethod
    def available() -> bool:
        return cast_player.available()

    def start(self, source: str, codecs: list[str] | None = None,
              audio: dict | None = None, subs: dict | None = None,
              start_at: float = 0.0, quality: str = "original",
              feed: cast_feed.Feed | None = None, receiver: str = "",
              newer: bool = False, surround: bool = False, whole: bool = False,
              beside: bool = False) -> str:
        """Begin serving *source* re-muxed for the receiver; returns the URL
        (_start) - and watch the run while it lasts (_watch). *audio*,
        *subs*: the tracks chosen, as cast_player.look lists them. *newer*:
        the receiver decodes HEVC and the like; *surround*: AC-3 and E-AC-3.
        *whole*: it refuses the playlist a chosen track is sent in - one MP4
        instead, the chosen sound alone in it and the subtitle drawn in.
        *beside*: a film as one MP4 whose text subtitles are read beside it."""
        codecs = [c.lower() for c in (codecs or [])]
        with self._run_lock:
            self.beside = beside and feed is None and not _endless(source)
            whole = whole and not self.beside
            picture = picture_for(codecs, quality, subs if feed is None else None, newer, whole)
            known = self._learnt.get(source, "")
            if known and not (newer and known in NEWER_VIDEO | SAFE_VIDEO) and cast_picture.ready():
                picture = replace(picture or cast_picture.Picture(), codec=known)
            try:
                cast_picture.check(picture)     # before the running one is stopped
            except Exception:
                if feed is not None:
                    feed.close()
                raise
            self.picture, self.newer, self.whole = picture, newer, whole
            self.sound = cast_player.sound_for(surround, audio, codecs)
            url = self._start(source, audio, subs, start_at, quality, feed, receiver)
            gen = self.generation
        threading.Thread(target=self._watch, args=(gen,), name="cast-watch",
                         daemon=True).start()
        return url

    def _watch(self, gen: int) -> None:
        """Once a second while run *gen* lasts: private viewing begun since
        it started (core/privacy) ends a run whose work is on the disk at
        once - whatever the window was doing meanwhile; sent again, it is
        converted in memory or not at all. A private run's work is kept
        within its room (private_cap): past it, the converter stops - never
        a byte more in memory, never one on the disk."""
        from ..core import privacy
        while True:
            privacy.wait_change(WATCH_EVERY)     # at once as it begins
            with self._run_lock:
                if self.generation != gen or self._server is None:
                    return
                if self._procs:
                    if (self.hls or self.texts is not None) and self._unread():
                        self._stop()
                        return
                    if not self.private and self._disk_full():
                        self.fatal = "the disk is nearly full"
                        with self._lock:
                            procs = list(self._procs)
                        for p in procs:
                            self.kill(p)
                        continue
                if not self.private:
                    if privacy.playing_private():
                        log.info("cast bridge: private viewing began - the converter's work "
                                 "on the disk stopped")
                        self.private_stopped = True
                        self.fatal = "private viewing began"
                        self._stop()
                        return
                    continue
                used = folder_bytes(self._tmp)
                if used <= self._private_cap:
                    continue
                log.warning("cast bridge: a private cast's work reached its room in memory "
                            "(%d MB) - the converter stopped", self._private_cap >> 20)
                self.fatal = "no more room in memory for a private cast"
                with self._lock:
                    procs = list(self._procs)
            for p in procs:
                self.kill(p)
            return

    def _unread(self) -> bool:
        """A playlist's converter that no receiver reads any more: a TV
        stopped with its own remote, or unplugged, says nothing here, and the
        converter would hold the provider's connection and fill the disk for
        as long as the app runs. (One long response sees its reader go,
        reader_gone.) A TV that is paused is left alone however long, and one
        that plays gets far longer than it can play without asking."""
        state = (self.receiver_state() or "").upper()
        if state.startswith("PAUSED"):
            self.asked_at = time.monotonic()    # counted from when it goes on
            return False
        quiet = time.monotonic() - self.asked_at
        if quiet < (self.UNREAD_IDLE_S if state.startswith("IDLE") else self.UNREAD_S):
            return False
        log.info("cast bridge: nobody has read the playlist for %.0f s (receiver %s) - "
                 "the converter stopped", quiet, state or "not known")
        return True

    def _disk_full(self) -> bool:
        """Less free where the work is than a recording leaves (a playlist
        keeps every segment, so the TV can go back in them): the converter stops, and the
        TV plays what there is."""
        from ..core.recording import DISK_FLOOR
        try:
            free = shutil.disk_usage(self._tmp or "").free
        except OSError:
            return False
        if free >= DISK_FLOOR:
            return False
        log.warning("cast bridge: %d MB free on the disk - the converter stopped", free >> 20)
        return True

    def _start(self, source: str, audio: dict | None, subs: dict | None,
               start_at: float, quality: str,
               feed: cast_feed.Feed | None, receiver: str) -> str:
        """Begin serving *source* re-muxed for the receiver; returns the URL.

        The converter is not started here - it starts when the Chromecast
        actually asks for the stream, so a receiver that never connects costs
        nothing. With *feed*, it reads the broadcast's pieces from it instead of
        *source* (which is then only what the logs name), and the receiver
        gets one HLS playlist. No subtitle rides along a feed. The bridge
        owns *feed* from now: it is closed when another stream replaces it
        or the bridge stops. *receiver*: the receiver's address (or name),
        the only one then served (``receiver_addresses``).
        """
        self._stop(keep=feed)
        # What plays privately: its work in memory out of a disk's reach, or
        # not converted at all - the run before has gone already, so nothing
        # more of it is written anywhere.
        from ..core import privacy
        self.private = bool(privacy.playing_private())
        self._private_dir, self._private_cap = None, 0
        self.private_stopped = False
        if self.private:
            folder = private_cast_dir()
            room = private_cap(folder, self.cap) if folder else 0
            if not room:
                if feed is not None:
                    feed.close()
                log.info("cast bridge: a private cast is not converted - no memory out of a "
                         "disk's reach for its work")
                from ..i18n import LocalizedError
                raise LocalizedError("cast_err_private_memory")
            self._private_dir, self._private_cap = folder, room
            log.info("cast bridge: a private cast's work in memory (%d MB)", room >> 20)
        self.peers = receiver_addresses(receiver)
        self._refused_told = False
        self.fatal = self.unfit = self.broken = ""    # a new run gets to fail on its own terms
        self.reason, self._anew, self._track_gone = 0, False, 0
        self.handed = []
        self._starting = threading.Lock()
        self.generation += 1
        self.asked_at = time.monotonic()
        if feed is None:
            # Through the app's bridge, which keeps what a playlist names
            # off this computer and the home network (core/net_bridge.py).
            way = hand_over(source)
            if way is None:
                from ..i18n import LocalizedError
                raise LocalizedError("cast_err_no_bridge")
            self._way = way
        self.source = source
        self.audio, self.subs = audio, subs
        self.start_at = start_at
        self.quality = quality
        self.feed = feed
        if feed is not None:
            self.subs, self.start_at = None, 0.0
        # A text subtitle goes beside the picture as a WebVTT rendition,
        # which means HLS: a set of files rather than one long response. So
        # does a sound track that is not the first, the only one a receiver
        # plays of an MP4 - a playlist can hold the chosen one alone.
        beside = self.subs is not None and (self.picture is None or self.picture.burn is None)
        self.texts = None
        if self.beside:
            from . import cast_beside
            self.texts, beside = cast_beside.Texts(self.subs if beside else None), False
        self.hls = feed is not None or not self.whole and self.texts is None and (beside or bool((audio or {}).get("index")))
        self.prefix = f"/{secrets.token_urlsafe(18)}/"
        if self.hls:
            self.hls_dir = os.path.join(self._tmpdir(), "hls")
            self.path = self.prefix + cast_player.MASTER
        else:
            self.path = self.prefix + "stream.mp4"
            if self.texts is not None:
                self.hls_dir = os.path.join(self._tmpdir(), "hls")
        self._server = _Server(("0.0.0.0", 0), _Handler)
        self._server.bridge = self            # type: ignore[attr-defined]
        self._server.daemon_threads = True
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.2},
            daemon=True)
        self._thread.start()
        port = self._server.server_address[1]
        # Anything still running belongs to the run just torn down. A
        # receiver request can land between stop() and here, and its entry then counts as "this run already has a
        # converter", so the real one never starts and the cast dies with
        # no playlist at all. Kill the straggler and forget it; it is also
        # holding a provider connection this account cannot spare.
        with self._lock:
            strays, self._procs = list(self._procs), []
        for old in strays:
            log.info("cast bridge: a converter from the last run was still "
                     "starting - stopping it")
            self.kill(old)
        url = f"http://{lan_address(sorted(self.peers))}:{port}{self.path}"
        log.info("cast bridge: serving %s (video %s, %s as aac%s)", self.path.rsplit("/", 1)[-1],
                 "copied" if self.picture is None else "made anew",
                 f"sound track {audio.get('index')}" if audio is not None else "the sound",
                 f", the {feed.kind} in pieces as one playlist" if feed is not None
                 else "" if self.subs is None
                 else ", the subtitle as webvtt beside it" if beside or self.texts is not None and self.texts.chosen else ", the subtitle drawn in")
        return url

    # How much has to come out of the converter before a byte of it is handed to
    # the receiver. A run that dies before this never happened as far as the
    # TV is concerned, and can simply be tried again; one that dies after it
    # cannot, because a fragmented MP4 has no way to start over mid-response.
    # How far the recording may run ahead of the television - which is to
    # say, how long a pause may be. Not the length of the sending: what has
    # been watched is thrown away as it goes, so an evening's viewing costs
    # the same few seconds of disk as a minute of it.
    UNREAD_IDLE_S = 60.0     # a receiver that says it stopped, and asks for nothing
    UNREAD_S = 300.0         # one that says it plays, or says nothing
    CAP = 4_500_000_000      # about half an hour of a paused HD channel
    OPENING = 64_000         # enough to know bytes are coming out at all
    SETTLE = 0.7
    # How long a provider goes on counting a session after we close it.
    SETTLE_AFTER_STOP = 2.0             # and long enough for a doomed run to fall over

    def _tmpdir(self) -> str:
        """The scratch directory this run of the bridge owns.

        Under the app's cache directory, never the system temp folder: on
        many Linux systems /tmp is tmpfs, which is RAM - and a paused
        broadcast can run to gigabytes. It is also never the recordings
        folder: nothing here is a recording anyone asked to keep, and it is
        all deleted the moment the cast ends.
        """
        if not self._tmp:
            if self.private:
                # Named for this process, so a crash's leftovers are swept
                # (private_cast_dir); never cast_cache_dir, a disk.
                if not self._private_dir:
                    raise OSError("no folder in memory for a private cast")
                self._tmp = tempfile.mkdtemp(prefix=f"{os.getpid()}-cast-",
                                             dir=self._private_dir)
            else:
                from ..core import run_folder
                self._tmp = run_folder.make(cast_cache_dir(), "cast-")
        return self._tmp

    def on_disk(self) -> bool:
        """Whether a run is going whose work is on the disk - for private
        viewing turned on meanwhile, which sends the cast again."""
        return self._server is not None and not self.private

    # How long the receiver may be kept waiting for the first playlist.
    # The converter has to open the provider, find the streams and write a segment
    # before there is anything to hand over, and over a slow link that is
    # seconds rather than milliseconds.
    HLS_WAIT = 25.0

    # How many segments must exist before the receiver is handed the
    # playlist. Handing it over at the first one starts the television at
    # the very edge of what has been made, and it then races the converter
    # for the rest of the film - which on anything expensive to convert it
    # wins, and the picture sits black behind a spinner:
    #   receiver BUFFERING - converter is 1 segments written, 0 MB
    # Three segments is about six seconds of head start, paid once: a panel
    # that sends little faster than the film plays makes it wait as long.
    HLS_LEAD = 3

    def admits(self, who: str, path: str) -> bool:
        """Whether *who* may be served *path*: the receiver's addresses when
        they are known; when not, the first address that asks for this run's
        own stream becomes the one (the receiver asks within seconds of being
        told) - a request for anything else binds nothing."""
        with self._lock:
            if self.peers:
                return who in self.peers
            ours = _same(path, self.path) or (self.hls and _under(path, self.prefix))
            if ours:
                self.peers = frozenset({who})
                log.info("cast bridge: the receiver's address not known - served to the first that asked")
            return True

    def refused_peer(self, address: str) -> None:
        """Someone other than the receiver asked for the stream: said once a run."""
        if not self._refused_told:
            self._refused_told = True
            log.warning("cast bridge: a request from another address than the receiver was refused")

    def hls_ready(self, name: str) -> bool:
        """Whether *name* can be served, 
        starting the converter if it has not been.

        Nothing runs until the receiver actually asks, exactly as for a
        single-response cast: a television that never connects costs the
        provider nothing.

        Only the first playlist is waited for. Everything after it is named
        in a playlist we wrote, so by the time it is asked for it exists -
        and waiting on a segment that the converter has not reached yet would hold
        a connection open for the whole of a live stream.
        """
        folder = self.hls_dir
        if not folder:
            return False
        with self._spawning:                # a receiver may ask twice at once
            if not self._procs and not self.fatal and self.spawn() is None:
                return False
        # A segment, or a playlist that is not the first one asked for:
        # everything after the opening is named in a playlist we wrote, so
        # by the time it is requested it exists.
        if not name.endswith(".m3u8") or self.hls_started:
            return os.path.exists(os.path.join(folder, name))
        deadline = time.monotonic() + self.HLS_WAIT
        made, late = self.folder, False
        while time.monotonic() < deadline and made is not None and made is self.folder:
            if made.ready(*((1,) if self.texts is not None else (self.HLS_LEAD, self.HLS_LEAD * HLS_SEGMENT))):
                self.hls_started = True
                log.info("cast bridge: the playlist is ready, %d segments and %.0f s "
                         "ahead of the television", made.count, made.seconds)
                return True
            if self.fatal or not any(p.poll() is None for p in self._procs):
                if made.ready(1):
                    break
                # It ended with nothing: a panel still counting the
                # connection just dropped. Asked again as an MP4 cast is.
                again = self._anew and not late
                if not self._again():
                    break
                if again:                   # it has its whole time to start, once
                    late, deadline = True, time.monotonic() + self.HLS_WAIT
                made = self.folder
            time.sleep(0.05)
        # Out of time. Hand over whatever exists rather than nothing: a
        # short lead is a stutter, and no playlist at all is a dead cast.
        if made is not None and made.ready(1):
            self.hls_started = True
            log.info("cast bridge: handing the playlist over with only %d "
                     "segments - the converter is slower than the film", made.count)
            return True
        log.info("cast bridge: no playlist - nothing to hand the receiver")
        return False

    def described(self) -> str:
        """What the playlist says of its picture and sound, for the log."""
        try:
            text = Path(self.hls_dir or "", cast_player.MASTER).read_text()
        except OSError:
            return "no playlist"
        return " ".join(re.findall(r'CODECS="[^"]*"', text)) or "no codecs"

    def _again(self) -> bool:
        """Another try at an HLS run that gave nothing: at once when it is
        to be made another way (``_anew``), else once, after a moment."""
        if self._other_way():
            return self.spawn() is not None
        with self._lock:
            if self._tried or self.fatal or self._server is None:
                return False
            self._tried = True
            old, self._procs = list(self._procs), []
        for p in old:
            self.kill(p)
        mine = self.generation
        log.info("cast bridge: the stream stopped short - trying again in 6 s")
        time.sleep(6)
        return self.generation == mine and self.spawn() is not None

    def _other_way(self) -> bool:
        """The run that ended is to be made another way (``_anew``): it is
        gone, and the provider given the moment it needs to see so (spawn)."""
        if not self._anew:
            return False
        self._anew = False
        with self._lock:
            old = list(self._procs)
        for p in old:
            self.kill(p)
        self.stopped_at = time.monotonic()
        return True

    def why(self) -> str:
        """The app's words' key for why the last run did not work, or ""."""
        return own_convert.why_key(self.reason)

    def lead(self) -> str:
        """How far ahead of the television the converter is, in words.

        The one number that separates the two reasons a receiver
        rebuffers, and it has never been in the log:

          a small or shrinking lead - the converter cannot keep up, and the
          TV is catching it. The cure is upstream (the provider).
          a lead at the cap - the converter waits for the TV and does not
          read the provider, so the panel hangs up and the reconnect may
          stall the picture. The cure is the cap.

        Both look identical on screen: BUFFERING, PLAYING, BUFFERING.
        """
        if self.hls or self.texts is not None:
            made = self.folder
            if made is None or not made.count:
                return "writing a playlist"
            return f"{made.count} segments written, {made.ahead() / 1e6:.0f} MB ahead"
        cur = self._current
        if not cur:
            return "nothing running"
        _proc, spool, _n = cur
        with spool._lock:
            behind = spool.index - (min(spool._at.values())
                                    if spool._at else spool.index)
        ahead = behind * spool.PIECE
        return (f"{ahead / 1e6:.0f} MB ahead"
                + (" - SPOOL FULL, the converter waits" if spool.full else ""))

    def written(self) -> float:
        """Seconds a feed's playlist holds - how far the receiver can
        move in it; 0 for anything else."""
        made = self.folder
        return made.seconds if self.feed is not None and made is not None else 0.0

    def running(self) -> bool:
        with self._lock:
            return any(p.poll() is None for p in self._procs)

    def slot_url(self, number: int) -> str:
        """Where the TV reads the text of slot *number*."""
        port = self._server.server_address[1] if self._server is not None else 0
        return f"http://{lan_address(sorted(self.peers))}:{port}{self.prefix}{slot_name(number)}"

    def filling(self, proc: cast_player.Conversion) -> bool:
        """Whether more is still on its way into the spool."""
        return proc.poll() is None

    def reader_gone(self, proc: cast_player.Conversion) -> None:
        """A reader finished. Keep the converter for whoever else is still reading.

        Killing it on the first disconnect is what turned a Chromecast's
        ordinary reconnect into a fresh converter, a fresh request to the panel
        and a stretch played from its beginning again - on an account with
        one connection, the previous one still counted, so the new one was
        cut short as well.
        """
        with self._lock:
            self._readers[proc] = self._readers.get(proc, 1) - 1
            if self._readers[proc] > 0:
                return
            self._readers.pop(proc, None)
        self.kill(proc)

    def first_frames(self) -> tuple[cast_player.Conversion | None, "_Spool | None"]:
        """Start the converter and hold the opening back until it is plainly going.

        These panels refuse a stream while they are still counting a
        connection that has just been dropped - and on the pause-and-resume
        path one is always dropped a moment earlier, because the receiver
        only lets go of the live stream when the archive replaces it. The
        converter then reads a fraction of a second and stops, and those few
        hundred kilobytes used to go straight to the TV, which
        played them and reported IDLE/FINISHED - a black screen, from a cast
        that had simply been asked a few seconds too early. The count frees
        up within seconds, so hold the opening back until there is enough of
        it to be sure, and until then a failure costs nothing but a wait.
        """
        mine, turn = self.generation, self._starting
        with turn:                      # a receiver may ask twice at once
            return self._first_frames(mine)

    def _first_frames(self, mine: int) -> tuple[cast_player.Conversion | None, "_Spool | None"]:
        # Already running for this stretch? Then this is the same stream
        # asked for twice - a receiver reconnecting, or checking - and it
        # reads the spool that is already filling. Starting a second converter
        # for it is what "it keeps restarting" was made of.
        with self._lock:
            live = self._current
            if (live and live[2] == mine and live[0].poll() in (None, 0)):
                self._readers[live[0]] = self._readers.get(live[0], 0) + 1
                log.info("cast bridge: another reader joined the stream "
                         "already running")
                return live[0], live[1]
        waits = [0, 6, 10]
        while waits:
            wait = waits.pop(0)
            if wait and not self.fatal:
                log.info("cast bridge: the stream stopped short - trying "
                         "again in %d s", wait)
                time.sleep(wait)
            # The bridge may have been started again while this request was
            # waiting - a track changed, a film moved to another point. That
            # is a different stream with a different receiver behind it, and
            # spawning into it put TWO converters on the same account: they took
            # a connection each, cut each other off, and neither arrived.
            if self.generation != mine:
                log.info("cast bridge: this request belongs to a stream that "
                         "has been replaced - letting it go")
                return None, None
            proc = self.spawn()
            if proc is None:
                return None, None
            began = time.monotonic()
            spool = self._spools.get(proc)
            if spool is None:
                return None, None           # stopped meanwhile
            while proc.poll() is None and spool.total < self.OPENING:
                time.sleep(0.05)
            size = spool.total
            # Not how much came out, but whether the run is sound. One the
            # panel refuses dies with almost nothing and a non-zero code; one
            # that is still going, or that finished cleanly with a stretch
            # worth playing, is served either way - a stretch that simply
            # ended is what the continuation is for.
            if size >= self.OPENING:
                time.sleep(self.SETTLE)
                if proc.poll() in (None, 0) and self.generation == mine:
                    log.info("cast bridge: the stream is going (%.1f s to "
                             "the first %d kB)", time.monotonic() - began,
                             size // 1000)
                    with self._lock:
                        self._current = (proc, spool, mine)
                        self._readers[proc] = 1
                    return proc, spool
            self.kill(proc)
            if self._other_way():
                waits.insert(0, 0)
        log.info("cast bridge: the stream would not start")
        return None, None

    def spawn(self) -> cast_player.Conversion | None:
        # A stopped bridge has no source, and a retry that ignored that
        # resurrected the converter after the cast had already moved on - two
        # of them then read the same channel and fought over the one connection.
        source, way, feed, gen = self.source, self._way, self.feed, self.generation
        if not source or self._server is None or (way is None and feed is None):
            return None
        if self.fatal:
            log.info("cast bridge: not trying again - %s", self.fatal)
            return None
        # Let the provider notice the last one has gone. Changing subtitle
        # three times in a row does three of these in a few seconds, and
        # the third found the panel still counting the second.
        wait = self.SETTLE_AFTER_STOP - (time.monotonic() - self.stopped_at)
        if 0 < wait <= self.SETTLE_AFTER_STOP:
            log.info("cast bridge: letting the provider release the last "
                     "connection (%.1f s)", wait)
            time.sleep(wait)
        if self.generation != gen or self._server is None:
            return None
        # A private run's room is the bridge's to guard (_watch): its files
        # wait well before that.
        cap, room = self.cap, self._private_cap if self.private else 0
        self.broken = ""
        made: cast_player.Folder | None
        endless = feed is None and _endless(source)
        spool = None
        body: cast_feed.Body | None = None
        # The chosen sound alone is taken, by its number in the stream: then
        # there is no other for the TV to pick. One that is not there after
        # all (an archive of another day) leaves the cast its own first sound.
        wanted: list[int | None] = [None] if self.audio is None else [int(self.audio.get("index") or 0), None]
        if self.texts is not None and wanted != [0, None]:
            wanted.insert(-1, 0)        # one sound alone is in the picture's own segments
        track = wanted[min(self._track_gone, len(wanted) - 1)]
        if self.texts is not None:
            from . import cast_beside
            made = cast_beside.Joined(self.hls_dir or "", self.texts, cap, room)
            put: Callable[..., bool] = made.put
        elif self.hls:
            made = cast_player.Folder(self.hls_dir or "", None, self.subs, from_start=not endless, cap=cap, room=room)
            put = made.put
        else:
            made = None
            spool = _Spool(tempfile.mkdtemp(prefix="spool", dir=self._tmpdir()), cap, room)

            def spooled(_name: str | None, data: bytes | None, stopping: threading.Event, spool=spool) -> bool:
                return data is None or spool.write(data, stopping)
            put = spooled

        def take(name: str | None, data: bytes | None, stopping: threading.Event) -> bool:
            if data is not None and (name is None or name.endswith("-init.mp4")) and not self._fits(data):
                return False
            if data is not None and track is not None and name == cast_player.MASTER \
                    and not any(s.encode() in data for s in cast_player.SOUNDS):
                log.info("cast bridge: the chosen sound is not in the stream - its first one instead")
                self._track_gone, self._anew = self._track_gone + 1, True
                return False
            if self.picture is not None and data is not None and cast_player.lost_picture(name, data):
                # Sound alone would play without a word of why.
                self.fatal = "the picture could not be made into H.264"
                self.unfit = self.picture.codec
                return False
            return put(name, data, stopping)

        log.info("cast bridge: starting the converter")
        try:
            origin: Any = way.address if way is not None and way.bridge is None else source
            let_go = None
            if feed is not None:
                pipe = feed.attach(_UA)
                origin, let_go = pipe.read, pipe.let_go
            elif way is not None and way.bridge is not None and _timeshift(source):
                # The panel closes an archive window at its write head: that
                # is the END of the stretch, never a connection to make anew.
                body = cast_feed.Body(way, _UA, self.start_at)
                origin, let_go = body.read, body.let_go
            proc = cast_player.Conversion(
                origin, take, "hls" if self.hls or self.texts is not None else "mp4", sound=self.sound, segment=HLS_SEGMENT,
                window=HLS_WINDOW if endless else 0, live=endless,
                start=self.start_at if feed is None and body is None else 0.0,
                agent=_UA, way=way, picture=self.picture, track=track, let_go=let_go,
                at_end=lambda code, error, reason, missing: self._ended(code, error, reason, missing, gen))
        except Exception as e:      # noqa: BLE001 - said; the receiver gets nothing
            log.info("cast bridge: could not start the converter (%s)", e)
            if feed is not None:
                feed.detach()
            if body is not None:
                body.close()
            if spool is not None:
                spool.close()
            return None
        with self._lock:
            if self.generation == gen and self._server is not None:
                self.folder = made
                self._procs.append(proc)
                if spool is not None:
                    self._spools[proc] = spool
                return proc
        proc.terminate()                    # the cast moved on meanwhile
        if spool is not None:
            spool.close()
        return None

    def _fits(self, head: bytes) -> bool:
        """Whether the receiver takes the picture an MP4's opening
        announces: one it has no decoder for, or half pictures for an older
        one, is made over (``_refuse``)."""
        if self.picture is not None and self.picture.always or b"moov" not in head[:4096]:
            return True
        codec = picture_in(head)
        if codec in NEWER_VIDEO and self.newer:
            return True
        if not codec:
            from ..core import h264_head
            made = None if self.newer or not cast_picture.ready() else h264_head.of_mp4(head)
            if made is None or not made.interlaced:
                return True
            codec = "h264"
        self._refuse(codec)
        return False

    def _refuse(self, codec: str) -> None:
        """The stream's picture is *codec*, which the receiver does not take:
        begun again as H.264 - or, where the player cannot, said in
        ``unfit`` and ``fatal``."""
        if cast_picture.ready() and (self.picture is None or not self.picture.always):
            log.info("cast bridge: the picture is %s, which this receiver does not play - making it H.264",
                     "sent in half pictures" if codec == "h264" else codec)
            self.picture = replace(self.picture or cast_picture.Picture(), codec=codec)
            if self.source:
                self._learnt.pop(self.source, None)
                self._learnt[self.source] = codec
                while len(self._learnt) > LEARNT_MAX:
                    self._learnt.pop(next(iter(self._learnt)))
            self._anew = True
            return
        self.unfit = codec
        self.fatal = f"the picture is {codec}, which this receiver does not decode"

    def _ended(self, code: int, error: str, reason: int, missing: int, gen: int) -> None:
        """Why a run ended by itself, before its time: in the player's words,
        which name no address. Thrown away, it would leave exactly the kind
        of silent failure this whole feature exists to end."""
        if self.fatal or self._anew or self.generation != gen:
            return
        if not code:
            self.broken = cast_player.cut_short(code, reason, missing)
            return
        self.broken = error or "the converter stopped"
        if not error:
            return
        self.reason = reason
        log.info("cast bridge: the player: %s", error)
        codec = cast_player.unfit_picture(error)
        if codec:
            self._refuse(codec)

    def kill(self, proc: cast_player.Conversion) -> None:
        with self._lock:
            if proc in self._procs:
                self._procs.remove(proc)
            spool = self._spools.pop(proc, None)
            self._readers.pop(proc, None)
            if self._current and self._current[0] is proc:
                self._current = None
        # A short wait on purpose: this runs on the way out of the app, where
        # every second spent here is a second the whole shutdown does not have.
        proc.terminate()
        try:
            proc.wait(timeout=1.5)
        except Exception:
            log.info("cast bridge: the converter is slow to stop - not waiting for it")
        if spool is not None:
            spool.close()

    def stop(self) -> None:
        self._stop()

    def _stop(self, keep: cast_feed.Feed | None = None) -> None:
        with self._lock:
            procs, self._procs = list(self._procs), []
            feed, self.feed = self.feed, None
            way, self._way = self._way, None
        if feed is not None:
            # Done with, unless it is the one being started again.
            feed.detach() if feed is keep else feed.close()
        for p in procs:
            self.kill(p)
        if way is not None:
            way.close()
        ran = self._server is not None
        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass
            log.info("cast bridge: stopped")
        self._server = None
        self._thread = None
        # Only when something was actually torn down. Setting it
        # unconditionally made every cast wait two seconds for a connection
        # that had never been opened - start() tears down first, always, so
        # a fresh cast paid the price of a re-cast.
        if procs or ran:
            self.stopped_at = time.monotonic()
        self.path = self.source = self.prefix = None
        self.hls, self.hls_dir, self.folder = False, None, None
        self.texts = None
        self.said_subs = self.hls_started = self._tried = False
        if self._tmp:
            from ..core import run_folder
            run_folder.remove(self._tmp)
            self._tmp = None
