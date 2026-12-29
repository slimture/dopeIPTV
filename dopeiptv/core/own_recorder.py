"""Recording, downloading and repacking with the app's own player
(dopeplayer): a connection of its own, or a file on this computer, written
as MPEG-TS or MP4 without being re-encoded. No Qt.

``OwnRecorder`` answers what the recordings ask of it as a process does
(``poll``, ``wait``, ``terminate``, ``kill``). A stream is reached the way the player reaches it: the
app's bridge, the source's own headers and its certificate's check
(core/nerd.apply_stream), or it is not opened.
"""
from __future__ import annotations

import os
import queue
import subprocess
import threading
import time
from collections.abc import Callable
from typing import Any

from . import player_exec
from .log import log

#: What a recorder that never gets a byte is given before it has failed (s).
STARVED_S = 30.0
#: How long an archive's stretch may give nothing while the player asks for it
#: again. For a file cut halfway it gives up by itself after about 20.
ENDED_S = 30.0
_TICK = 0.2


#: DOPE_REASON_BLOCKED: the server lets nobody in, or not this app (a 403).
BLOCKED = 3
#: DOPE_REASON_DENIED: an address of a protocol that is not opened.
DENIED = 14
#: What the player reads besides http(s) and a file ("").
SCHEMES = frozenset(("", "file", "http", "https", "rtsp", "rtsps", "udp", "rtp", "srt", "rtmp", "rtmps"))


def takes(url: str) -> bool:
    """Whether the player can record *url*: an address it reads, a file, or
    a DVB tuner's channel, which the app reads and hands it (``Inlet``)."""
    from .dvb_tuner import is_tuner
    return player_exec.own_records() and (player_exec.address_scheme(url) in SCHEMES or is_tuner(url))


class Inlet:
    """What the app reads itself, on its way to the player: written as a
    program's standard input is, read by the player as it needs it."""

    def __init__(self, waiting: int = 256) -> None:
        self._pieces: queue.Queue[bytes] = queue.Queue(waiting)
        self._rest = b""
        self._shut = threading.Event()

    def write(self, data: bytes) -> None:
        while not self._shut.is_set():
            try:
                self._pieces.put(bytes(data), timeout=_TICK)
                return
            except queue.Full:
                continue
        raise BrokenPipeError

    def close(self) -> None:
        self._shut.set()

    def read(self, size: int) -> bytes:
        """At most *size* bytes; b"" once it is closed and empty."""
        while not self._rest:
            over = self._shut.is_set()
            try:
                self._rest = self._pieces.get(timeout=0 if over else _TICK)
            except queue.Empty:
                if over:
                    return b""
        out, self._rest = self._rest[:size], self._rest[size:]
        return out


class OwnRecorder:
    """*url* (an address, or a file) into *path*, MP4 or MKV by its ending
    and else MPEG-TS, for *seconds* or until it ends. Raises when it cannot
    begin. ``error`` says why it ended (never an address), ``reason`` its
    DOPE_REASON. A DVB tuner's channel is written to ``stdin`` by the app.
    *path* may be a function given the MPEG-TS a piece at a time, from the
    player's thread: it reads no faster than that takes it, and ends where
    that says False. *agent*: the app's own user agent for it, else
    core/agent_fallback.py's; a server that turns dopeIPTV's away is asked
    once more as VLC, once the first connection is closed. *live* False: an
    archive's stretch, which a new connection starts again from its top, so
    that ends it (``_over``)."""

    pid = 0
    stdin: Inlet | None = None

    def __init__(self, url: str, path: str | Callable[[bytes], bool],
                 source: dict | None = None, seconds: float | None = None,
                 keys: tuple[tuple[str, str], ...] = (), agent: str = "", live: bool = True) -> None:
        if player_exec.own_core is None:
            raise RuntimeError("no player of the app's own")
        self.returncode: int | None = None
        self.error, self.omitted, self.bytes, self.seconds, self.reason = "", 0, 0, 0.0, 0
        self.missing = 0                        # pieces of an HLS film its server did not have
        self._until = time.monotonic() + seconds if seconds else None
        self._stop, self._ended = threading.Event(), threading.Event()
        self._to = (lambda _name, data: path(data or b"")) if callable(path) else path
        self._url, self._source, self._keys = url, source, keys
        #: The user agent sent where the app chose it - never one the person
        #: or the playlist named, which is never replaced.
        self._sent = ""
        self._let_in, self._again = False, 0        # connections made again
        self._live, self._grew = live, (0, 0.0)     # the bytes there were, and when
        self._open(agent)
        threading.Thread(target=self._watch, daemon=True, name="own-recorder").start()

    def _open(self, agent: str = "") -> None:
        """A core of its own that reads the address into the file."""
        assert player_exec.own_core is not None
        url, source = self._url, self._source
        self._core = core = player_exec.own_core()(vo="null", ao="null")
        try:
            target = url
            from .dvb_tuner import is_tuner
            if is_tuner(url):
                self.stdin = Inlet()
                core.record_read(self.stdin.read, self._to)
            elif "://" in url:
                from . import agent_fallback, commands, nerd, rtsp, stream_extras
                core["user-agent"] = agent = agent or agent_fallback.agent(url)
                nerd.apply_stream(core, source, False, url=url)
                self._sent = "" if nerd.names_agent(source, url) else agent
                stream_extras.apply_keys(core, self._keys, url)
                for name, value in rtsp.mpv_options(source, url).items():
                    core[name] = value
                target = commands.opened_as(nerd.opened_for(core, url))
            if self.stdin is None:
                core.record_open(target, self._to)
        except BaseException:
            core.terminate()
            raise

    def _as_vlc(self) -> bool:
        """Turned away with nothing read: whether it is asked again now, as
        VLC (core/agent_fallback.py) - the connection before it closed first."""
        from . import agent_fallback
        if self.reason != BLOCKED or self.bytes or not self._sent \
                or not agent_fallback.refused(self._url, self._sent):
            return False
        self._core.terminate()
        self._open(agent_fallback.agent(self._url))
        return True

    def _over(self) -> bool:
        """Whether an archive's stretch has ended: a server that says neither
        how long it is nor gives parts of it leaves the player to think that
        a channel dropped, and it asks again - to be sent the programme from
        its top once more, or turned away for as long as it asks. One cut
        halfway and gone on with from there is the same stretch still."""
        now = time.monotonic()
        if self.bytes != self._grew[0]:
            self._grew = self.bytes, now
        over = self._again > 0 or bool(self.bytes and self.reason and now - self._grew[1] >= ENDED_S)
        if over:
            log.info("dopeplayer: the archive has no more of it - ended")
        return over

    def _watch(self) -> None:
        begun, code = time.monotonic(), 1
        try:
            while True:
                stopping = self._stop.wait(_TICK) or bool(self._until and time.monotonic() >= self._until)
                if stopping:
                    if self.stdin is not None:
                        self.stdin.close()
                    self._core.record_open("", "")          # comes back within a second or so
                state = self._look()
                if state == 4 and not stopping and self._as_vlc():
                    begun = time.monotonic()
                    continue
                if state in (3, 4):
                    code = 0 if state == 3 else 1
                    break
                if not self._live and not stopping and self._over():
                    self._stop.set()
                    continue
                if stopping and state in (0, 1):
                    break                                   # nothing came to be kept
                if not self.bytes and time.monotonic() - begun > STARVED_S:
                    self.error = self.error or "nothing came"
                    break
        except Exception as e:
            self.error = type(e).__name__
        finally:
            if self.stdin is not None:
                self.stdin.close()
            self._core.terminate()
            self.returncode = code
            self._ended.set()

    def _look(self) -> int:
        now = self._core.recording()
        self.bytes, self.seconds, self.omitted = max(0, now.bytes), now.seconds, now.omitted
        self.missing, self._again = int(getattr(now, "missing", 0)), int(getattr(now, "reconnects", 0))
        self.error, self.reason = self._core.record_error(), int(getattr(now, "reason", 0))
        if self.bytes and self._sent and not self._let_in:
            from . import agent_fallback
            self._let_in = True
            agent_fallback.answered(self._url, self._sent)
        return now.state

    def poll(self) -> int | None:
        return self.returncode if self._ended.is_set() else None

    def wait(self, timeout: float | None = None) -> int:
        if not self._ended.wait(timeout):
            raise subprocess.TimeoutExpired("dopeplayer", timeout or 0.0)
        return self.returncode or 0

    def terminate(self) -> None:
        self._stop.set()

    kill = terminate


#: The repacks running now, each with whether it was told to stop.
_repacks: dict[OwnRecorder, bool] = {}
_repacks_lock = threading.Lock()


def stop_repacks() -> None:
    """Every repack running now told to stop: none of them is whole."""
    with _repacks_lock:
        for recorder in _repacks:
            _repacks[recorder] = True
            recorder.terminate()


def repack(src: str, out: str, timeout: float) -> tuple[int, str, OwnRecorder | None]:
    """The file *src* as *out* (MP4 by its ending): (0, what could not go
    along, the recorder), or (1, why, None)."""
    try:
        recorder: Any = OwnRecorder(src, out)
        with _repacks_lock:
            _repacks[recorder] = False
        try:
            recorder.wait(timeout)
        finally:
            with _repacks_lock:
                stopped = _repacks.pop(recorder)
        if stopped:
            return 1, "stopped", None           # its file looks finished, and is not
    except subprocess.TimeoutExpired:
        recorder.terminate()
        return 1, "timed out", None
    except Exception as e:
        return 1, f"{type(e).__name__}: {e}", None
    if recorder.returncode or not os.path.exists(out):
        return 1, recorder.error or "nothing written", None
    log.info("dopeplayer: a file repacked, %d MB, %.0f s", recorder.bytes >> 20, recorder.seconds)
    return 0, recorder.error if recorder.omitted else "", recorder
