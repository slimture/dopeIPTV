"""A YouTube live stream above 1080p: the list its player needs, written here.

YouTube's ready-made live stream (HLS) ends at 1080p. The larger pictures come
only in pieces a few seconds long, each at the picture's own address with its
number after it, and nothing lists them. The app asks yt-dlp for those
addresses once more (``sharper``), reads the start of one piece of the picture
and one of the sound - its number, how long the pieces are, when it begins -
and writes a DASH manifest that counts on from there (``manifest``).

The manifest is given to the player by a server on this computer's loopback
alone, under a key of 192 bits, and only while the app runs. The pieces
themselves are the player's to fetch, straight from YouTube. Everywhere else
the stream goes on being its 1080p address (``opened_for`` is asked at the
load alone): casting, multiview and a window of its own play that one, and so
does the player when the larger picture had to be opened again at once.
"""
from __future__ import annotations

import hmac
import math
import os
import re
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from . import safe_json, ytdlp
from ._lazy_requests import requests
from .exclusive_bind import ConnectionLimitMixin, ExclusiveBindMixin
from .log import log, note_web

#: How much of a piece is read for what its start says.
HEAD_BYTES = 8192
#: How many pieces behind the newest the list begins.
BEHIND = 6
#: How long a piece may be, in seconds.
PIECE_MIN, PIECE_MAX = 0.5, 30.0
#: Opened again within this many seconds, the larger picture did not play:
#: the 1080p stream instead.
AGAIN_S = 30.0
#: Manifests kept at once.
KEPT = 4
_CODEC = re.compile(r"[A-Za-z0-9.]{1,40}")
_DURATION = re.compile(rb"Target-Duration-Us: (\d{1,9})\r")
_NUMBER = re.compile(r"\d{1,15}")
#: Which picture first where the size and the frame rate are the same: what
#: most computers decode in the graphics card.
_FAMILIES = ("avc1", "av01", "vp9")


class NoList(Exception):
    """No list can be written for this stream; the 1080p one plays."""


def is_youtube(page: str) -> bool:
    host = ytdlp._host(page)
    return host == "youtu.be" or host == "youtube.com" or host.endswith(".youtube.com")


def _number(value: Any) -> float:
    ok = isinstance(value, (int, float)) and not isinstance(value, bool)
    return float(value) if ok and math.isfinite(value) and 0 <= value < 1e9 else 0.0


def _family(codec: str) -> int:
    first = codec.split(".")[0].lower().replace("vp09", "vp9")
    return _FAMILIES.index(first) if first in _FAMILIES else -1


def _google(address: str) -> bool:
    host = ytdlp._host(address)
    return address.lower().startswith("https://") and host.endswith(".googlevideo.com")


def pick(info: Any, height: int, hdr: bool = False) -> tuple[dict, dict]:
    """(the picture, the sound) of yt-dlp's formats *info*: the largest
    picture above 1080 up to *height*, in SDR unless *hdr*, and the best AAC.
    NoList where there is none."""
    formats = info.get("formats") if isinstance(info, dict) else None
    pictures, sounds = [], []
    for f in formats[:1000] if isinstance(formats, list) else ():
        if not isinstance(f, dict) or f.get("protocol") != "https" or f.get("fragments"):
            continue
        address = ytdlp._address(f.get("url"))
        if not address or not _google(address):
            continue
        picture, sound = str(f.get("vcodec") or ""), str(f.get("acodec") or "")
        kind = f.get("container")
        rate = _number(f.get("tbr"))
        if picture == "none" and kind == "m4a_dash" and sound.startswith("mp4a.") \
                and _CODEC.fullmatch(sound):
            sounds.append((rate, address, f))
        elif sound == "none" and kind in ("webm_dash", "mp4_dash") \
                and _CODEC.fullmatch(picture) and _family(picture) >= 0:
            lines = _number(f.get("height"))
            if not ytdlp.HEIGHT < lines <= height:
                continue
            if not hdr and f.get("dynamic_range") not in (None, "SDR"):
                continue
            pictures.append((lines, _number(f.get("fps")), _family(picture), rate, address, f))
    if not pictures or not sounds:
        raise NoList("no larger picture")
    return (max(pictures, key=lambda p: p[:4])[-1], max(sounds, key=lambda s: s[0])[-1])


def begins(data: bytes) -> float:
    """When a piece begins, in seconds of the stream's own time, from its
    first bytes: WebM's first cluster, or MP4's ``tfdt`` in the time its
    sound track counts in (``mdhd``)."""
    at = data.find(b"\x1f\x43\xb6\x75")
    if data[:4] == b"\x1a\x45\xdf\xa3" and at > 0 and at + 4 < len(data):
        first = data[at + 4]
        size = 9 - first.bit_length() if first else 0
        clock = at + 4 + size
        if size and data[clock:clock + 1] == b"\xe7" and clock + 1 < len(data):
            long = data[clock + 1] & 0x7F
            raw = data[clock + 2:clock + 2 + long]
            if data[clock + 1] & 0x80 and 1 <= long <= 8 and len(raw) == long:
                return int.from_bytes(raw, "big") / 1000
    at, scale = data.find(b"tfdt"), data.find(b"mdhd")
    if data[4:8] == b"ftyp" and at > 0 and scale > 0:
        where = scale + (24 if data[scale + 4:scale + 5] == b"\x01" else 16)
        ticks = int.from_bytes(data[where:where + 4], "big")
        long = 8 if data[at + 4:at + 5] == b"\x01" else 4
        raw = data[at + 8:at + 8 + long]
        if ticks and len(raw) == long:
            return int.from_bytes(raw, "big") / ticks
    raise NoList("a piece that does not say when it begins")


def _head(address: str, headers: dict[str, str], number: int | None,
          get: Callable[..., Any]) -> tuple[bytes, int]:
    """(the first bytes of piece *number* - the newest for None -, the
    newest one's number)."""
    asked = f"{address}&range=0-{HEAD_BYTES - 1}" + (f"&sq={number}" if number is not None else "")
    with get(asked, headers=headers, timeout=10, stream=True) as r:
        if r.status_code != 200:
            raise NoList(f"HTTP {r.status_code}")
        newest = str(r.headers.get("X-Head-Seqnum") or "")
        data = b""
        for part in r.iter_content(HEAD_BYTES):
            data += part
            if len(data) >= HEAD_BYTES:
                break
    if not _NUMBER.fullmatch(newest):
        raise NoList("no number")
    return data[:HEAD_BYTES], int(newest)


def manifest(picture: dict, sound: dict, first: int, piece: float,
             starts: tuple[float, float], begun: float) -> str:
    """The list: pieces of *piece* seconds from number *first* on, whose
    picture and sound begin at *starts*, the first of them begun at *begun*
    by this computer's clock."""
    def part(f: dict, mime: str, codec: str, more: str, start: float) -> str:
        address = escape(str(f["url"]).replace("$", "$$"), quote=True)
        return (f'<AdaptationSet mimeType="{mime}"><SegmentTemplate media="{address}'
                f'&amp;sq=$Number$" startNumber="{first}" timescale="1000" '
                f'duration="{round(piece * 1000)}" presentationTimeOffset="{round(start * 1000)}"/>'
                f'<Representation id="{mime[0]}" codecs="{codec}" '
                f'bandwidth="{max(1, round(_number(f.get("tbr")) * 1000))}"{more}/></AdaptationSet>')
    size = "".join(f' {name}="{int(_number(f))}"' for name, f in (
        ("width", picture.get("width")), ("height", picture.get("height"))) if _number(f))
    kind = "video/webm" if picture.get("container") == "webm_dash" else "video/mp4"
    when = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(math.ceil(begun)))
    return ('<?xml version="1.0" encoding="UTF-8"?>'
            '<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="dynamic" '
            'profiles="urn:mpeg:dash:profile:isoff-live:2011" '
            f'availabilityStartTime="{when}" suggestedPresentationDelay="PT{4 * piece:.3f}S">'
            '<Period id="1" start="PT0S">'
            + part(picture, kind, str(picture["vcodec"]), size, starts[0])
            + part(sound, "audio/mp4", str(sound["acodec"]), "", starts[1])
            + "</Period></MPD>")


def write(info: Any, height: int, hdr: bool = False, *, get: Callable[..., Any] | None = None,
          now: Callable[[], float] = time.time) -> tuple[str, int]:
    """(the list for the live stream yt-dlp answered *info* for, its
    picture's lines). NoList where it cannot be written."""
    get = get or requests.get
    picture, sound = pick(info, height, hdr)
    note_web(picture["url"], sound["url"])
    theirs = [ytdlp._headers_of([f.get("http_headers")]) for f in (picture, sound)]
    _data, newest = _head(picture["url"], theirs[0], None, get)
    asked = now()
    first = max(0, newest - BEHIND)
    seen, _n = _head(picture["url"], theirs[0], first, get)
    heard, _n = _head(sound["url"], theirs[1], first, get)
    said = _DURATION.search(seen)
    piece = int(said[1]) / 1e6 if said else 0.0
    if not PIECE_MIN <= piece <= PIECE_MAX:
        raise NoList("pieces of no known length")
    starts = begins(seen), begins(heard)
    if abs(starts[0] - starts[1]) > piece:
        raise NoList("picture and sound that do not begin together")
    return (manifest(picture, sound, first, piece, starts, asked - (newest - first + 1) * piece),
            int(_number(picture["height"])))


# -- given to the player -------------------------------------------------------------

class _Handler(BaseHTTPRequestHandler):
    timeout = 10

    def do_GET(self) -> None:  # noqa: N802
        server = self.server
        assert isinstance(server, _Server)
        text = None
        if self.headers.get("Host") == f"127.0.0.1:{server.server_port}" \
                and not self.headers.get("Origin") and not self.headers.get("Sec-Fetch-Site"):
            text = _text_at(self.path)
        body = (text or "").encode()
        self.send_response(200 if text else 404)
        self.send_header("Content-Type", "application/dash+xml")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        pass


class _Server(ConnectionLimitMixin, ExclusiveBindMixin, ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    max_connections = 16

    def handle_error(self, request: Any, client_address: Any) -> None:
        log.debug("live list: a request failed")


class _Kept:
    def __init__(self, text: str) -> None:
        self.key = secrets.token_urlsafe(24)
        self.text = text
        self.opened = 0.0


_lock = threading.Lock()
_server: _Server | None = None
_kept: OrderedDict[str, _Kept] = OrderedDict()


def _text_at(path: str) -> str | None:
    found = None
    with _lock:
        for k in _kept.values():
            if hmac.compare_digest(path.encode("latin-1", "replace"), f"/{k.key}/live.mpd".encode()):
                found = k.text
    return found


def keep(address: str, text: str) -> None:
    """The list *text* is what the stream at *address* is opened by."""
    global _server
    with _lock:
        if _server is None:
            _server = _Server(("127.0.0.1", 0), _Handler)
            threading.Thread(target=_server.serve_forever, kwargs={"poll_interval": 0.5},
                             name="live-list", daemon=True).start()
        _kept.pop(address, None)
        _kept[address] = _Kept(text)
        while len(_kept) > KEPT:
            _kept.popitem(last=False)


def opened_for(address: str, clock: Callable[[], float] = time.monotonic) -> str:
    """What the player opens for a web page's stream at *address*: its list
    here, or the address itself. A list opened again within AGAIN_S did not
    play, and is let go."""
    with _lock:
        k = _kept.get(address)
        if k is None or _server is None:
            return address
        if k.opened and clock() - k.opened < AGAIN_S:
            del _kept[address]
            log.info("web stream: the larger live picture did not go on - its 1080p stream instead")
            return address
        k.opened = clock()
        return f"http://127.0.0.1:{_server.server_port}/{k.key}/live.mpd"


def sharper(path: str, page: str, answer: dict[str, Any], height: int, hdr: bool = False, *,
            run: Callable[..., Any] = ytdlp.capped_run, timeout: float = 30.0,
            get: Callable[..., Any] | None = None) -> bool:
    """(worker) A live YouTube *page* yt-dlp gave *answer* for: its picture
    above 1080p, where *height* allows one and it has one, kept for the
    player. Never raises: without it the 1080p stream plays."""
    if height <= ytdlp.HEIGHT or not answer.get("live") or not is_youtube(page):
        return False
    if any(os.environ.get(name) for name in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY")):
        return False        # the player would ask the proxy for the list here
    try:
        if not ytdlp._may_run(path):
            return False
        done = run([path, "-J", "--no-playlist", "--extractor-args", "youtube:formats=incomplete",
                    "--", page], timeout=timeout, **ytdlp._run_kwargs())
        if getattr(done, "returncode", 1) != 0:
            raise NoList("yt-dlp did not answer")
        text, lines = write(safe_json.loads(getattr(done, "stdout", "") or ""), height, hdr, get=get)
        keep(str(answer["url"]), text)
    except NoList as e:
        log.info("web stream: live in 1080p at most (%s)", e)
        return False
    except Exception as e:
        log.info("web stream: live in 1080p at most (%s)", type(e).__name__)
        return False
    log.info("web stream: live in %dp", lines)
    return True
