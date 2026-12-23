"""Read-only copies of the bytes the window's player has received.

Only the window's secret loopback address can start or move a provider
read. A paired device reads the bounded window via the authenticated API.
A cache miss never asks the provider, changes the host's playhead or
evicts a block. Nothing is written to disk.
"""
from __future__ import annotations

import hmac
import re
import secrets
import select
import threading
import time
from collections import deque
from itertools import chain
from typing import Any

from ..core import server_relay
from ..core.log import log
from ..core.restream import write_media

CHUNK = server_relay.CHUNK
BLOCKS = 2048                         # 128 MiB at most, including the index
INDEX = 4 * 1024 * 1024               # protect header and tail on long titles
_FILE = re.compile(r"bytes (\d{1,18})-(\d{1,18})/(\d{1,18})")
#: How long a buffer waits for the window's player to show its first picture
#: before devices are told of it all the same (one paused as it opened).
SETTLE_S = 8.0
#: How far ahead of the window's read a device may stand and still be held:
#: the window reaches it by itself.
AHEAD = 8 * 1024 * 1024
#: How long a device is held there while the window has no answer from the
#: provider: a dropped connection opened again.
GONE_S = 25.0
FILE_ID = re.compile(r"m_[0-9a-f]{24}")


class Movie:
    def __init__(self, source: dict, url: str, fmt: str) -> None:
        self.ident = "m_" + secrets.token_hex(12)
        self.fmt = fmt
        self.url = url
        self._source = source
        self._ready = threading.Condition()
        self._opening = threading.Lock()
        self._generation = 0
        self._response: Any = None
        self._ask: Any = None       # its request on the way now (dvr_ingest.Opening)
        self._closed = False
        self._index: dict[int, bytes] = {}
        self._blocks: deque[tuple[int, bytes]] = deque()
        self._size = 0
        self._video = False
        self._since = 0.0           # when its first bytes came
        #: Where the window's read goes on: the one place more bytes come to.
        self._edge = -1
        self._late = self._told = False
        self.relay = server_relay.Relay(None, owner=self)
        self.relay.hold(True)

    @property
    def address(self) -> str:
        return self.relay.url(self.ident, self.fmt)

    @property
    def size(self) -> int:
        with self._ready:
            return self._size if self._video and not self._closed else 0

    def settled(self, playing: bool) -> bool:
        """Whether a device can read it from where the window plays. A player
        opening a file reads its head, its index and only then the place it
        starts at: a device told of it in between asked for a place not
        there yet, was refused and started over, or waited at the head's end
        for bytes that never come there. *playing*: the player's first
        picture is up."""
        with self._ready:
            if not self._size or not self._video or self._closed:
                return False
            late = not playing and time.monotonic() - self._since >= SETTLE_S
            say, self._late = late and not self._late, self._late or late
            told = (playing or late) and not self._told
            self._told = self._told or told
        if told:
            log.info("server: the window's title is shared (%s, index %s)", self.fmt,
                     "read" if self.read(self.size - 1) else "not read")
        if say:
            log.info("server: devices are told of what the window opened before its picture is up")
        return playing or late

    def close(self) -> None:
        from ..core.dvr_ingest import _hard_close
        with self._ready:
            self._closed = True
            response, self._response = self._response, None
            ask = self._ask
            self._blocks.clear()
            self._index.clear()
            self._ready.notify_all()
        if ask is not None:
            ask.cut()
        self.relay.close(wait=False)
        if response is not None:
            threading.Thread(target=_hard_close, args=(response,), daemon=True).start()

    def _open(self, want: str) -> Any:
        from ..core import nerd, offline
        from ..core.dvr_ingest import USER_AGENT, Opening, _hard_close, open_for
        if offline.stream_refusal(self.url) or nerd.blocks_stream(self.url, self._source.get("_kind")):
            return None
        with self._ready:
            self._generation += 1
            gen = self._generation
        with self._opening:
            with self._ready:
                if self._closed or gen != self._generation:
                    return None
                before, self._response = self._response, None
                ask = self._ask = Opening()
            if before is not None:
                _hard_close(before)
            headers = {"Accept-Encoding": "identity", "User-Agent": USER_AGENT}
            if want:
                headers["Range"] = want
            with ask:
                response = open_for(self._source, self.url, stream=True, timeout=(10, 30),
                                    headers=headers)
            with self._ready:
                if not self._closed and gen == self._generation:
                    self._response = response
                    return response
            _hard_close(response)
            return None

    def play(self, handler: Any, method: str, want: str) -> None:
        """Only for the window's own loopback player."""
        if method == "HEAD":
            handler.send_response(200)
            handler.send_header("Accept-Ranges", "bytes")
            handler.send_header("Content-Type", server_relay.TYPES[self.fmt])
            if self.size:
                handler.send_header("Content-Length", str(self.size))
            handler.end_headers()
            return
        try:
            resp = self._open(want)
        except Exception as e:  # noqa: BLE001 - never include a provider URL
            self.relay.say(type(e).__name__)
            resp = None
        if resp is None:
            handler._plain(502)
            return
        try:
            status = resp.status_code
            if status not in (200, 206):
                log.info("server: movie upstream HTTP %d%s", status,
                         " (proxy authentication requested)" if status == 407
                         and resp.headers.get("Proxy-Authenticate") else "")
                handler._plain(status if status in (401, 403, 404, 416, 429) else 502)
                return
            raw = str(resp.headers.get("Content-Length", ""))
            length = int(raw) if re.fullmatch(r"[0-9]{1,18}", raw) else 0
            offset, size = 0, length
            content_range = str(resp.headers.get("Content-Range", ""))
            if status == 206:
                match = _FILE.fullmatch(content_range)
                if not match:
                    handler._plain(502)
                    return
                offset, end, size = map(int, match.groups())
                if not offset <= end < size or length and length != end - offset + 1:
                    handler._plain(502)
                    return
                length = end - offset + 1
            with self._ready:
                if self._response is resp:
                    self._edge = offset
                    self._ready.notify_all()    # who waited where it read before
            handler.send_response(status)
            if status == 206:
                handler.send_header("Content-Range", content_range)
            if length:
                handler.send_header("Content-Length", str(length))
            handler.send_header("Connection", "close")
            handler.send_header("Cache-Control", "no-store")
            handler.send_header("Content-Type", server_relay.TYPES[self.fmt])
            if status == 206 or resp.headers.get("Accept-Ranges") == "bytes":
                handler.send_header("Accept-Ranges", "bytes")
            handler.end_headers()
            while True:
                data = resp.raw.read(CHUNK)
                if not data:
                    break
                with self._ready:
                    if self._closed or self._response is not resp:
                        break
                    if size and offset + len(data) <= size:
                        self._keep(offset, data, size)
                handler.wfile.write(data)
                offset += len(data)
        except Exception as e:  # noqa: BLE001 - a seek also closes the preceding response
            if self._response is resp and not isinstance(e, OSError):
                self.relay.say(type(e).__name__)
        finally:
            with self._ready:
                if self._response is resp:
                    self._response = None
            resp.close()

    def _keep(self, offset: int, data: bytes, size: int) -> None:
        if self._size and self._size != size:
            self._video = False
            self._index.clear()
            self._blocks.clear()
        self._size = size
        if offset == 0:
            self._video = data[4:8] == b"ftyp" or data.startswith(b"\x1aE\xdf\xa3")
            self._since = self._since or time.monotonic()
        if ((offset < INDEX or offset >= size - INDEX)
                and (offset in self._index or len(self._index) < min(BLOCKS, 2 * INDEX // CHUNK))):
            self._index[offset] = data
        else:
            self._blocks.append((offset, data))
        while len(self._blocks) + len(self._index) > BLOCKS:
            self._blocks.popleft()
        self._edge = offset + len(data)
        self._ready.notify_all()

    def coming(self, offset: int) -> str:
        """Whether byte *offset* comes by itself: "open" while the window
        reads toward it - paused, or with all it wants read ahead, it goes
        on later -, "gone" while it has no answer from the provider, "" for
        one it does not read toward."""
        with self._ready:
            if self._closed or not self._video or not 0 <= offset - self._edge <= AHEAD:
                return ""
            return "open" if self._response is not None else "gone"

    def read(self, offset: int, wait: float = 0) -> bytes:
        """Only wait at the growing edge - where the window's own read goes
        on. A seek into a gap fails promptly, and so does the end of what
        was read before the window jumped elsewhere: nothing comes there."""
        end = time.monotonic() + wait
        with self._ready:
            while not self._closed and self._video:
                for pos, part in chain(reversed(self._blocks), self._index.items()):
                    if pos <= offset < pos + len(part):
                        return part[offset - pos:]
                if not 0 <= offset - self._edge <= AHEAD or not self._ready.wait(max(0, end - time.monotonic())):
                    break
        return b""


def visible(api: Any, dev: Any, p: dict) -> dict:
    """Resolve the same IDs and filters as browsing this server. Never
    include a provider URL, credentials or a path from the window."""
    from . import server_library as lib, server_vod as vod
    from .server_api import ApiError
    out = {"kind": p["kind"], "paused": p["paused"], "position": p.get("position", 0)}
    try:
        if "library" in p:
            shelf, entry = lib._item(api, dev, p["library"])
            if entry.kind != p["kind"]:
                return {}
            out.update(name=entry.title, id=entry.iid, format=entry.ext.lstrip("."))
            show = shelf.snapshot().series.get(entry.sid)
            if show and show.fid == entry.fid:
                out.update(name=show.title, episode=entry.title)
            return out
        if p["kind"] == "film":
            title = vod.playable(api, dev, p["source"], film_id=p["stream"])
        else:
            title = vod.playable(api, dev, p["source"], series_id=p["series"], episode_id=p["stream"])
        out["name"] = title.name
        if title.episode_title:
            out["episode"] = title.episode_title
        movie = getattr(getattr(api.home.host, "win", None), "_server_movie", None)
        if movie is not None and p.get("buffer") == movie.ident and movie.size:
            # The buffer id expires on each change. These catalogue ids let
            # a viewer keep their own place without storing a relay URL.
            out.update(id=movie.ident, format=movie.fmt, source=title.source,
                       stream=title.ident, series=title.series)
            if "seek" in p:
                out["seek"] = p["seek"]
            if movie.fmt == "mkv" and movie.read(movie.size - 1):
                out["indexed"] = True
        return out
    except ApiError as exc:
        if exc.status == 404:
            return {}
        raise


def _left(h: Any) -> bool:
    """Whether the device closed its connection: it sends nothing more after
    its request, so anything to read is its goodbye."""
    try:
        return bool(select.select([h.connection], [], [], 0)[0])
    except (OSError, ValueError):
        return True


def _next(h: Any, movie: Movie, offset: int, allowed: Any) -> bytes:
    """The bytes from *offset*, waited for as long as they are on their way:
    a window paused for an hour holds its followers, never ends them - a
    body cut short there read as the title's end. b"" once they do not
    come, the device left or *allowed* says no."""
    gone = 0.0
    while True:
        part = movie.read(offset, wait=1)
        if part:
            return part
        state, now = movie.coming(offset), time.monotonic()
        if state == "gone":
            gone = gone or now
        else:
            gone = 0.0
        if not state or (gone and now - gone >= GONE_S) or _left(h) or not allowed():
            return b""


def serve(h: Any, dev: Any, movie: Movie, method: str, current: Any) -> None:
    """A read-only range. The window and the pairing must stay current."""
    from .server_api import ANSWER_S, SAFE_HEADERS
    from .server_rec import read_range
    size = movie.size
    want = read_range(h.headers.get("Range"), size)
    first, last = want if isinstance(want, tuple) else (0, size - 1)
    part = movie.read(first)
    missing = not size or want is False or not part
    log.debug("server: %s reads the window's film or episode from byte %d of %d%s", dev.name,
              first, size, ": not read by the window" if missing else "")
    headers = {**SAFE_HEADERS, "Accept-Ranges": "bytes", "Cache-Control": "no-store",
               "Content-Type": server_relay.TYPES[movie.fmt],
               "X-dopeIPTV-Server": h.api.home.mark, "Connection": "close",
               "Content-Length": "0" if missing else str(last - first + 1)}
    if missing:
        headers["Content-Range"] = f"bytes */{size}"
    elif want:
        headers["Content-Range"] = f"bytes {first}-{last}/{size}"
    h.close_connection = True
    h.send_response(416 if missing else 206 if want else 200)
    for k, v in headers.items():
        h.send_header(k, v)
    h.end_headers()
    if missing or method == "HEAD":
        return

    def allowed() -> bool:
        paired = h.api.store.get(dev.id)
        return bool(paired and hmac.compare_digest(paired.token_sha256, dev.token_sha256)
                    and current(paired))
    checked = time.monotonic()
    while first <= last and part:
        if time.monotonic() - checked >= 1:
            if not allowed():
                break
            checked = time.monotonic()
        part = part[:last - first + 1]
        h._idle_limit(ANSWER_S)
        write_media(h, part)
        first += len(part)
        if first <= last:
            part = _next(h, movie, first, allowed)
