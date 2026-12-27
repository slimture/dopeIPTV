"""How the player does while a person watches, for whoever builds it to read.

Written only when ``DOPE_SPELLOGG`` names a file (spela.sh does), and only
from the player: what happened, and every five seconds how it goes. Never an
address, a login or a channel's name - a channel is a number, in the order
they were opened.
"""
from __future__ import annotations

import ctypes
import itertools
import logging
import logging.handlers
import os
import re
import sys
import threading
import time
from typing import Any

from ..core.log import log as app_log, redact

EVERY = 5.0
HITCH = 0.1             # a picture standing this long is seen
SLOW = 0.06             # a picture waiting this long to be drawn: the window is busy
_ADDRESS = re.compile(r"\b([a-zA-Z][a-zA-Z0-9+.-]{1,15})://[^\s'\"<>()]+")
_IP = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b(?::\d+)?|\[[0-9A-Fa-f:]{3,}\](?::\d+)?")
_HOST = re.compile(r"\b(?:[\w-]+\.)+[^\W\d_]{2,}\b\.?(?::\d+)?(?:/\S*)?")

_cores, _channels = itertools.count(1), itertools.count(1)
_out: logging.Logger | None = None


def clean(text: Any) -> str:
    """*text* on one line, without addresses."""
    text = _ADDRESS.sub(r"\1://<address>", " ".join(str(text).split()))
    return redact(_HOST.sub("<address>", _IP.sub("<address>", text)))


class _FromTheApp(logging.Handler):
    """The app's own lines on its buffer and network, which say what the
    player saw. Not "play:", which names the channel."""
    ABOUT = ("DVR", "net bridge", "video:", "video thread:", "offline mode")

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = record.getMessage()
            if _out is not None and text.startswith(self.ABOUT):
                _out.info("the app: %s", clean(text))
        except Exception:
            self.handleError(record)


def _file() -> logging.Logger | None:
    global _out
    path = os.environ.get("DOPE_SPELLOGG")
    if _out is None and path:
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            handler = logging.handlers.RotatingFileHandler(path, maxBytes=4_000_000, backupCount=3, encoding="utf-8")
        except OSError:
            os.environ.pop("DOPE_SPELLOGG")     # said once, by its absence
            return None
        handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%m-%d %H:%M:%S"))
        _out = logging.Logger("spellogg")       # its own: nothing else gets in, and it goes nowhere else
        _out.addHandler(handler)
        app_log.addHandler(_FromTheApp())
    return _out


_PLAYERS = re.compile(r"lib(?:dopeplayer|mpv|vlc|vlccore|avcodec|avformat|gstreamer-1\.0|xine)\b[^/\s]*")


def _images(lib: Any = None) -> list[str]:
    """macOS: the paths of what dyld has loaded into this process."""
    lib = ctypes.CDLL(None) if lib is None else lib
    lib._dyld_image_count.restype = ctypes.c_uint32
    name = lib._dyld_get_image_name
    name.argtypes, name.restype = [ctypes.c_uint32], ctypes.c_char_p
    return [(name(n) or b"").decode("utf-8", "replace") for n in range(lib._dyld_image_count())]


def loaded() -> str:
    """Which players and decoders are in this process, as the system itself
    says: the proof of what makes the picture. Linux and macOS."""
    try:
        if sys.platform == "darwin":
            lines = _images()
        else:
            with open("/proc/self/maps", encoding="utf-8", errors="replace") as f:
                lines = list(f)
    except (OSError, AttributeError):
        return "unknown"
    found = {m[0] for line in lines if (m := _PLAYERS.search(line))}
    return ", ".join(sorted(found)) or "none"


def window_does() -> str:
    """What the window's thread is in, innermost first: names from the code
    alone, never a value."""
    frame, names = sys._current_frames().get(threading.main_thread().ident or 0), []
    while frame is not None and len(names) < 8:
        code = frame.f_code
        names.append(f"{os.path.basename(code.co_filename)[:-3]}.{code.co_name}:{frame.f_lineno}")
        frame = frame.f_back
    return " < ".join(names) or "unknown"


class PlayLog:
    """One player's lines."""

    def __init__(self) -> None:
        self._name = f"player {next(_cores)}"
        self._channel = 0
        self._last: tuple[float, float, int] | None = None      # clock, processor, pictures
        self._drawn: tuple[float, tuple[int, int], int] | None = None       # when, size, channel
        self._hitch = self._busy = ""
        self._moved = 0.0
        self._edge: float | None = None         # the clock less the stream's time, when it came the soonest
        self._where = ""        # the thread the picture is drawn on, once said

    def say(self, what: str, own: bool = False) -> None:
        """*own* is words made here, with no address to look for."""
        out = _file()
        if out is not None:
            out.info("%s channel %d: %s", self._name, self._channel, what if own else clean(what))

    def opened(self, url: str) -> None:
        self._channel, self._last, self._edge = next(_channels), None, None
        kind = url.split("://")[0] if "://" in url else "file"
        end = re.search(r"\.(ts|m3u8|mpd|mkv|mp4|m4v|mp3|aac|webm|mov)(?:$|\?)", url, re.I)
        buffer = re.match(r"http://127\.0\.0\.1:\d+/[\w-]{24}/(?:live|s/\d+)\.ts$", url)
        self.say(f"opens {kind}{' ' + end[1].lower() if end else ''}{' from our own buffer' if buffer else ''}")

    def undrawn(self, told: float) -> None:
        """Another picture is ready and the one from *told* is still not drawn."""
        if not self._busy and time.monotonic() - told > SLOW and _file() is not None:
            self._busy = window_does()

    def drawn(self, told: float, size: tuple[int, int], still: bool) -> None:
        """A new picture is on its way to the screen: the player had it ready
        at *told*. Says when the picture stood still, and on whose account."""
        now, before = time.monotonic(), self._drawn
        where = "the window's" if threading.current_thread() is threading.main_thread() else "its own"
        if where != self._where:
            self._where = where
            self.say(f"the picture is drawn on {where} thread", own=True)
        busy, self._busy = self._busy, ""
        self._drawn = None if still else (now, size, self._channel)
        if before is None or still or before[2] != self._channel or not HITCH <= now - before[0] < 5:
            return
        late = now - told
        window = late > (now - before[0]) / 2
        slow = "the picture's own thread had to wait" if where == "its own" else "the window drew late"
        why = slow if window else "the player gave no picture"
        load = getattr(os, "getloadavg", None)      # not on Windows
        self._hitch = (f"{'after a seek: ' if now - self._moved < 2 else 'hitch: '}the picture stood still {(now - before[0]) * 1000:.0f} ms, {why} ({late * 1000:.0f} ms)"
                       f"{', the window changed size' if size != before[1] else ''}"
                       f"{f', {load()[0]:.0f} threads want to run' if load else ''}"
                       f"{f' | the window was busy with {busy}' if window and busy else ''}")

    def moved(self) -> None:
        """A seek or a pause: standing still is as it should be."""
        self._drawn, self._moved, self._edge = None, time.monotonic(), None

    def _behind(self, now: float, state: Any) -> str:
        """How long after the soonest it could have been: what the stops, and going slower, have cost."""
        return "" if self._edge is None else f" behind {now - self._edge - state.position:.1f} s"

    def look(self, state: Any, media: Any, paused: bool) -> None:
        """Every five seconds, how it goes, and each hitch at once."""
        hitch, self._hitch = self._hitch, ""
        if hitch:                               # written here, not while drawing
            self.say(hitch, own=True)
        now = time.monotonic()
        front = now - state.position - media.buffered
        self._edge = None if state.position < 0 else front if self._edge is None else min(self._edge, front)
        if self._last is not None and now - self._last[0] < EVERY or _file() is None:
            return
        cpu, before, self._last = time.process_time(), self._last, (now, time.process_time(), state.shown)
        if before is None:
            self.say(f"player libraries in memory: {loaded()}", own=True)
            return
        gone = now - before[0]
        rate = media.rate_num / media.rate_den if media.rate_den else 0
        self.say(f"{media.video_codec.decode('utf-8', 'replace') or '-'} {media.width}x{media.height}"
                 f"{' interlaced' if media.interlaced else ''} {(state.shown - before[2]) / gone:.1f}/{rate:.1f} pictures/s"
                 f" | at {state.position:.1f} ahead {media.buffered:.1f} s{self._behind(now, state)} | dropped {state.dropped} damaged {state.damaged}"
                 f" stops {state.stalls} reconnects {state.reconnects} | start {state.first_frame_ms} ms"
                 f" | processor {(cpu - before[1]) / gone * 100:.0f} %"
                 f"{' | PAUSED' if paused else ''}{' | WAITING FOR DATA' if media.waiting else ''}")
