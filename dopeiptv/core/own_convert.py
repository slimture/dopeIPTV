"""What the app's own player (dopeplayer) does beside playing: tells what a
file holds, takes a picture out of one, and copies a stream or a file into
another form. No Qt until a picture is made a JPEG, no window, no sound
card - the same on a server without a screen.

* ``look`` - a file's container, tracks and length; ``picture`` - the frame
  at a time, a JPEG. Files on this computer alone, by their full path: a
  file that turns out to be a playlist names nothing that is fetched here
  (``local``). At most ``AT_ONCE`` at a time, each given up on after
  ``LOOK_S`` - the thread that waits goes on, whatever a broken disk does.
* ``Conversion`` - one source into one form (``to``: a file, or a function
  that takes what is made), on threads of its own. It answers what a
  process does (``poll``, ``wait``, ``kill``), so whoever started one can
  watch and stop it the same way. ``kill`` comes back at once: from then on
  nothing more is written.
* ``keyframe_at`` - where a copy that starts at a moment really begins.

**A picture is copied, or made H.264** (``PICTURE_CODER``): only where the
player's library has the setting - ``makes_pictures`` asks it, once; one
from before the encoder says no, and so does everything that needs it.
``picture_options`` are the settings, every one named each time, so that
nothing is left of a run before on the same player.

**Why something did not work** is a number of the player's (``reason``,
DOPE_REASON_*): ``why_key`` is the app's own words for it, in the person's
language. The player's text is for the log alone.
"""
from __future__ import annotations

import os
import re
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from .log import log

#: The player's setting that makes the picture H.264 (its name and value).
PICTURE_CODER = ("record-video", "h264")
#: The value that makes over only what is not plain H.264, or larger or
#: faster than asked for.
WHERE_NEEDED = "fit"

#: DOPE_REASON_* (dopeplayer.h) as the app says them. 6 and 10 - what came
#: cannot be played, or not be put in that form - are said by who asked.
WHY = {1: "own_why_full", 2: "own_why_login", 3: "own_why_blocked", 4: "own_why_missing",
       5: "own_why_down", 7: "own_why_silent", 8: "own_why_unreachable", 9: "own_why_insecure",
       11: "own_why_disk_full", 12: "own_why_disk", 13: "own_why_key", 14: "own_why_denied",
       15: "own_why_file"}
#: What DOPE_REASON_* a format that cannot be written is, and a full disk.
FORMAT = 10
DISK_FULL = 11
#: A film whose file holds less than it says (MP4, MKV): all there was of it
#: is made and ended as it should, and the player calls it an error - with
#: MISSING, as a server that had none of it, and these words.
MISSING = 4
CUT_OFF = "filen tog slut för tidigt"


def made_all(state: int, reason: int, error: str) -> bool:
    """Whether a run that ended in *state* made all there was of its source:
    what plays, though the film goes on for longer (*reason* says so)."""
    return state == 3 or state == 4 and reason == MISSING and error == CUT_OFF

#: Files looked into at the same time, and how long one may take.
AT_ONCE = 2
LOOK_S = 20.0
#: How long a conversion that was stopped is waited for.
STOP_S = 5.0
_TICK = 0.1
_JPEG = 85

_ADDRESS = re.compile(r"\S+://\S*")

_turn = threading.BoundedSemaphore(AT_ONCE)


def _plain(text: str | None) -> str:
    """The player's words with every address left out."""
    return _ADDRESS.sub("<the stream>", text or "")[:300]


class Failed(Exception):
    """The player could not do it; its words name no address."""


def _player() -> Any:
    """A player of its own, which asks no server a file or a stream names for
    keys unless its way out is the app's bridge (``Conversion``)."""
    import dopeplayer
    player = dopeplayer.Player()
    player.set("license", "given")
    return player


def available() -> bool:
    """Whether the player's library is there to be used."""
    try:
        import dopeplayer  # noqa: F401
    except (ImportError, OSError, AttributeError):
        return False
    return True


_makes: tuple[Any, bool] = (None, False)


def makes_pictures() -> bool:
    """Whether a picture can be made into H.264 here: asked of the library
    itself, once - it may be one from before the encoder."""
    global _makes
    try:
        import dopeplayer
        if _makes[0] is dopeplayer:
            return _makes[1]
        player = _player()
    except (ImportError, OSError, AttributeError):
        return False
    try:
        player.set(*PICTURE_CODER)
        can = True
    except (ValueError, OSError):
        can = False
        log.info("own convert: this player cannot make a picture into H.264")
    finally:
        player.close()
    _makes = (dopeplayer, can)
    return can


def picture_options(way: str = "copy", height: int = 0, rate: int = 0, bitrate: int = 0,
                    burn: int | None = None, threads: int = 0, live: bool | None = None) -> dict[str, Any]:
    """The player's settings for a picture made *way* ("copy", "h264",
    ``WHERE_NEEDED``): at most *height* lines, *rate* frames and *bitrate*
    bits a second, subtitle number *burn* drawn in, on *threads* threads,
    *live* rather skipping frames than falling behind. One that is made anew
    is read by the graphics card where it can (the player falls back by
    itself, and H.264 is always written in software). All of them, what is
    not asked for as the player has it. None at all for a copy on a library
    without the encoder, which knows none of them."""
    if way == "copy" and burn is None and not makes_pictures():
        return {}
    return {"record-video": way, "record-video-hwdec": "" if way == "copy" else "auto",
            "record-video-height": height or "", "record-video-rate": rate or "",
            "record-video-bitrate": bitrate or "", "record-burn-text": "" if burn is None else burn,
            "record-video-threads": threads or "", "record-live": {None: "", True: "yes", False: "no"}[live]}


def why_key(reason: int) -> str:
    """The app's words for a DOPE_REASON, "" for one it has none for."""
    return WHY.get(int(reason or 0), "")


def local(path: str) -> bool:
    """*path* is a plain file of this computer, by its full path."""
    return bool(path) and "://" not in path and os.path.isabs(path) and os.path.isfile(path)


def _bounded(work: Callable[[Any], Any], timeout: float) -> Any:
    """*work(player)* on a thread of its own, waited for *timeout* s; None
    when it did not come back or could not. A place among ``AT_ONCE`` is
    held until the work is really over."""
    until = time.monotonic() + timeout
    if not _turn.acquire(timeout=timeout):
        return None
    got: list[Any] = []

    def run() -> None:
        try:
            player = _player()
            try:
                got.append(work(player))
            finally:
                player.close()
        except Exception as e:  # noqa: BLE001 - a file nothing can be made of
            log.debug("own convert: a file could not be read (%s)", type(e).__name__)
        finally:
            _turn.release()
    t = threading.Thread(target=run, daemon=True, name="own-look")
    t.start()
    t.join(max(0.1, until - time.monotonic()))
    return got[0] if got else None


def look(path: str, timeout: float = LOOK_S) -> tuple[Any, list[Any]] | None:
    """What the file at *path* holds: dopeplayer's (Contents, [Content]), or
    None for one that cannot be read."""
    if not local(path):
        return None
    got: tuple[Any, list[Any]] | None = _bounded(lambda p: p.look(path), timeout)
    return got


def duration(path: str, picture: bool = False) -> float | None:
    """A file's length in seconds, None when it does not say (or, with
    *picture*, when there is no picture in it)."""
    got = look(path)
    if got is None or got[0].seconds <= 0:
        return None
    if picture and not any(t.kind == 0 for t in got[1]):
        return None
    return float(got[0].seconds)


def picture(path: str, seconds: float, width: int, timeout: float = LOOK_S) -> bytes | None:
    """The frame at *seconds* of the file at *path* as a JPEG at most
    *width* wide, None when there is none to have."""
    if not local(path):
        return None
    png = _bounded(lambda p: p.picture(path, max(0.0, seconds), width), timeout)
    return _jpeg(png) if png else None


def _jpeg(png: bytes) -> bytes | None:
    from PyQt6.QtCore import QBuffer, QIODevice

    from .workers import decode_image
    img = decode_image(png, own=True)
    buf = QBuffer()
    if img is None or not buf.open(QIODevice.OpenModeFlag.WriteOnly) \
            or not img.save(buf, "JPEG", _JPEG):
        return None
    return bytes(buf.data().data())


def picture_file(path: str, seconds: float, width: int, out: str) -> bool:
    """``picture`` kept as the file *out*, whole or not at all."""
    data = picture(path, seconds, width)
    if not data:
        return False
    part = f"{out}.{os.getpid()}-{threading.get_ident()}.part"
    try:
        with open(part, "wb") as f:
            f.write(data)
        os.replace(part, out)
    except OSError:
        try:
            os.unlink(part)
        except OSError:
            pass
        return False
    return True


class Conversion:
    """*source* - an address, a file, a list of them that become one, or a
    function asked for so many bytes (b"" at the end) - copied into *form*
    ("ts", "hls", "wav", "vtt"...) as *options* say (dopeplayer's names),
    from *start* seconds in. *to* a file, or a function given (name, bytes)
    from a thread of the player's - bytes None: that file is to go; False
    from it ends the conversion. Raises Failed when it cannot begin.

    Its answers are a process's: ``poll`` None while it runs, then 0 when
    all there was of it was made, 1 when not (``error`` says why, ``reason`` its
    DOPE_REASON). ``started``: where in the source it really begins, None
    until it is known; ``missing``: pieces of an HLS film its server did not
    have; ``dropped``: frames left out to keep up."""

    def __init__(self, source: Any, to: Any, form: str, options: Mapping[str, Any] | None = None,
                 start: float = 0.0, on_end: Callable[[], Any] | None = None) -> None:
        self.error, self.seconds, self.reconnects = "", 0.0, 0
        self.reason, self.missing, self.dropped = 0, 0, 0
        self.started: float | None = None
        self._code: int | None = None
        self._killed = threading.Event()
        self._ended = threading.Event()
        self._on_end = on_end
        try:
            self._p = _player()
        except (ImportError, OSError, AttributeError) as e:
            raise Failed("the player is not there") from e
        try:
            self._p.set("record-format", form)
            for name, value in (options or {}).items():
                self._p.set(name, value)
            if (options or {}).get("proxy"):
                self._p.set("license", "stream")
            begun = self._p.convert(self._from(source), self._into(to), start)
            why = "" if begun else _plain(self._p.record_error) or "it could not begin"
        except Exception as e:  # noqa: BLE001 - said as one thing
            begun, why = False, type(e).__name__
        if not begun:
            self._p.close()
            raise Failed(why)
        threading.Thread(target=self._run, daemon=True, name="own-convert").start()

    def _from(self, source: Any) -> Any:
        if not callable(source):
            return source

        def read(size: int) -> bytes:
            return b"" if self._killed.is_set() else source(size)
        return read

    def _into(self, to: Any) -> Any:
        if not callable(to):
            return to

        def write(name: str | None, data: bytes | None) -> bool:
            return not self._killed.is_set() and to(name, data) is not False
        return write

    def _run(self) -> None:
        code = 1
        try:
            while True:
                stopping = self._killed.wait(_TICK)
                now = self._p.recording
                self._note(now)
                if now.state not in (1, 2):
                    said = str(self._p.record_error or "") if now.state == 4 else ""
                    code = 0 if made_all(now.state, self.reason, said) and not stopping else 1
                    break
                if stopping:
                    self._p.stop_recording()
                    break
            if code and not self._killed.is_set():
                self.error = _plain(self._p.record_error) or "it ended"
        except Exception as e:  # noqa: BLE001 - its end is all that is left to tell
            self.error = type(e).__name__
        finally:
            self._code = code
            try:
                self._p.close()             # waits for what the player still asks
            finally:
                self._ended.set()
                if self._on_end is not None:
                    self._on_end()

    def _note(self, now: Any) -> None:
        self.seconds, self.reconnects = float(now.seconds), int(now.reconnects)
        self.dropped = int(getattr(now, "dropped", 0))
        self.reason, self.missing = int(getattr(now, "reason", 0)), int(getattr(now, "missing", 0))
        started = float(getattr(now, "started", -1.0))
        if now.state in (2, 3) and started >= 0:
            self.started = started

    def poll(self) -> int | None:
        return self._code if self._ended.is_set() else None

    def wait(self, timeout: float | None = None) -> int | None:
        self._ended.wait(timeout)
        return self.poll()

    def kill(self) -> None:
        self._killed.set()

    def close(self) -> None:
        """Stopped, and its connection gone (``STOP_S`` at most)."""
        self.kill()
        if threading.current_thread().name != "own-convert":
            self._ended.wait(STOP_S)


# -- where a copy begins --------------------------------------------------------------------

#: How long the search for it may take.
_SEARCH_S = 4.0


def keyframe_at(path: str, start: float) -> float:
    """Where a run over the file at *path* that starts at *start* begins: its
    key frame at or before it, as the player says when it is there. *start*
    itself when it is not said in time."""
    if start <= 0 or not local(path):
        return max(0.0, start)
    over = threading.Event()
    try:
        job = Conversion(path, lambda _name, _data: True, "ts", start=start, on_end=over.set)
    except Failed:
        return start
    until = time.monotonic() + _SEARCH_S
    while job.started is None and not over.wait(0.01) and time.monotonic() < until:
        pass
    began = job.started
    job.close()
    return start if began is None else round(min(began, start), 3)


def opening(path: str) -> bytes:
    """How the file at *path* begins as an MP4 (its ``moov``: what a decoder
    must know first), b"" when none can be made of it."""
    got = bytearray()
    whole = threading.Event()

    def take(_name: str | None, data: bytes | None) -> bool:
        got.extend(data or b"")
        if b"moof" in got or len(got) > 4_000_000:
            whole.set()
            return False
        return True
    if not local(path):
        return b""
    try:
        job = Conversion(path, take, "mp4", on_end=whole.set)
    except Failed:
        return b""
    whole.wait(_SEARCH_S)
    job.close()
    return bytes(got).partition(b"moof")[0]


def options_text(keys: Iterable[tuple[str, str]]) -> str:
    """ClearKey keys (key id, key) as the player's "clearkey" takes them."""
    return ",".join(f"{kid}:{key}" if kid else key for kid, key in keys)
