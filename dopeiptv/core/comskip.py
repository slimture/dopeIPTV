"""The adverts in a recording, found by comskip where it is installed - no
Qt (core/recording.py runs it; the player offers "Skip ad" at each break,
media/skip_intro.py).

**Which comskip** (``find``): the one on this computer's PATH, found as
core/player_exec.find_program finds every program (on Windows never the
current folder, never a batch file). Never bundled, never downloaded.

**When** (``Runner``): once a recording has ended well - and been saved as
MP4 where that is on - while Settings > Recording's "Find the adverts in
recordings" is on (``SETTING``, off by default), never for one of what
played privately (the recorder's to say). One at a time, on a thread of its
own, at the lowest priority the system has (nice 19, Windows' idle class),
for at most ``timeout_for`` its size - one that runs past it is killed with
its process group, and that recording is left without marks. Nothing new
starts while the computer is about to power off (``hold``); power off when
done waits for what runs and what is queued (``busy``).

**How** (``command``): an argument list, never a shell - an ini of the
app's own (``INI``: only the EDL and the frames' list written), a folder of
its own in the app's cache made for this run (0700) as the output and the
working folder, and the recording by its absolute path, which cannot be
read as an option. comskip reads the recording only; nothing is written
beside it, and the run's folder goes once its output is read.

**What it says** (``read_edl``, ``read_txt``): read as from outside - at
most ``OUTPUT_MAX`` bytes and ``LINES_MAX`` lines, each number through
core/num.py in range, the frame rate from the list's own header - each
break a core/skip_marks AD mark (``skip_marks.clean``: ``LEAST_S`` to
``MOST_S`` long, at most ``ADS_MAX``).

**Where it is kept** (``store``, ``marks_for``): one small JSON per
recording in the cache's ``comskip`` folder (0600), named by a hash of its
path, with the file's size and time: marks for another file at that path
are none. Moved with a recording renamed or moved (``move``), gone with one
deleted (``drop``) - and with the cache. The recording itself is never
changed, cut or deleted here.
"""
from __future__ import annotations

import collections
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from typing import Any, Callable

from . import skip_marks
from .log import log
from .num import digits, number

#: Settings > Recording's switch (off by default).
SETTING = "rec_comskip"
#: The folder in the app's cache.
FOLDER = "comskip"
#: What comskip is told: write the EDL and its frames' list, nothing else
#: worth keeping (its other outputs are off by default).
INI = ("[Main Settings]\nverbose=0\n[Output Control]\noutput_default=1\noutput_edl=1\n"
       "output_chapters=0\noutput_srt=0\noutput_smi=0\noutput_timing=0\noutput_tuning=0\n"
       "output_training=0\noutput_debugwindow=0\n")
#: comskip's output read no further than this.
OUTPUT_MAX = 256 * 1024
LINES_MAX = 2000
#: No break starts or ends past this (s): a week.
TIME_MOST = 7 * 86400.0
#: A frame rate taken from the frames' list: 1 to 300 a second.
FPS_LEAST, FPS_MOST = 1.0, 300.0
#: How long a run may take: a quarter of an hour per GB, half an hour at
#: least, six hours at most.
PER_GB_S, LEAST_S, MOST_S = 15 * 60.0, 30 * 60.0, 6 * 3600.0
#: Recordings waiting their turn, at most.
QUEUE_MAX = 64
#: A kept file's marks read no further than this.
KEPT_MAX = 64 * 1024
#: comskip's exit codes that mean it ran: 1 - breaks found, 0 - none.
_RAN = (0, 1)
_HEADER = re.compile(r"FILE PROCESSING COMPLETE\s+([0-9]{1,12})\s+FRAMES AT\s+([0-9]{1,6})")

# Windows: no console, the idle priority class, a process group of its own.
_WIN_FLAGS = 0x08000000 | 0x00000040 | 0x00000200


def enabled(settings: Any) -> bool:
    try:
        return str(settings.value(SETTING, "false")).lower() in ("true", "1")
    except Exception:
        return False


def find() -> str | None:
    """comskip on this computer's PATH, else None."""
    from .player_exec import find_program
    return find_program("comskip")


def timeout_for(size: int) -> float:
    return max(LEAST_S, min(MOST_S, size / 1e9 * PER_GB_S))


def command(exe: str, video: str, out_dir: str, ini: str) -> list[str]:
    """comskip's argument list for *video* (its absolute path: never read
    as an option), its output in *out_dir*."""
    return [exe, f"--ini={ini}", f"--output={out_dir}", os.path.abspath(video)]


# -- what it says -------------------------------------------------------------------------

def _lines(data: bytes) -> list[str]:
    text = data[:OUTPUT_MAX].decode("utf-8", "replace")
    return text.splitlines()[:LINES_MAX]


def read_edl(data: bytes) -> list[skip_marks.Mark]:
    """An EDL's breaks ("start end type", seconds; type 0 - cut - or 3 - a
    commercial break) as AD marks, read as from outside."""
    raw: list[tuple[str, float, float]] = []
    for line in _lines(data):
        parts = line.split()
        if len(parts) not in (2, 3):
            continue
        a = number(parts[0], None, lo=0.0, hi=TIME_MOST)
        b = number(parts[1], None, lo=0.0, hi=TIME_MOST)
        kind = digits(parts[2], 2) if len(parts) == 3 else 0
        if a is None or b is None or kind not in (0, 3):
            continue
        raw.append((skip_marks.AD, a, b))
    return skip_marks.clean(raw)


def read_txt(data: bytes) -> list[skip_marks.Mark]:
    """comskip's frames' list - its header's frame rate (hundredths), then
    "first last" frames per break - as AD marks, read as from outside."""
    lines = _lines(data)
    head = _HEADER.search(lines[0]) if lines else None
    if head is None:
        return []
    fps = (digits(head.group(2), 6) or 0) / 100.0
    if not FPS_LEAST <= fps <= FPS_MOST:
        return []
    raw: list[tuple[str, float, float]] = []
    for line in lines[1:]:
        parts = line.split()
        if len(parts) != 2:
            continue
        a, b = digits(parts[0], 12), digits(parts[1], 12)
        if a is None or b is None:
            continue
        start, end = max(0, a - 1) / fps, max(0, b - 1) / fps
        if end <= TIME_MOST:
            raw.append((skip_marks.AD, start, end))
    return skip_marks.clean(raw)


def _read_small(path: str, most: int) -> bytes | None:
    """A file of the app's own as from outside: no link, a regular file,
    at most *most* bytes - None for anything else."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
                     | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    try:
        with os.fdopen(fd, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                return None
            data = fh.read(most + 1)
    except OSError:
        return None
    return data if len(data) <= most else None


def output_of(work: str, video: str) -> list[skip_marks.Mark] | None:
    """What a run left in *work* for *video*: its EDL, else its frames'
    list; None when it left neither."""
    stem = os.path.splitext(os.path.basename(video))[0]
    for name, reader in ((stem + ".edl", read_edl), (stem + ".txt", read_txt)):
        data = _read_small(os.path.join(work, name), OUTPUT_MAX)
        if data is not None:
            return reader(data)
    return None


# -- where it is kept -----------------------------------------------------------------------

def kept_path(folder: str, video: str) -> str:
    key = hashlib.sha256(os.path.abspath(video).encode("utf-8", "surrogatepass")).hexdigest()
    return os.path.join(folder, key[:40] + ".json")


def _stamp(video: str) -> tuple[int, int] | None:
    try:
        st = os.stat(video)
    except OSError:
        return None
    return (st.st_size, int(st.st_mtime)) if stat.S_ISREG(st.st_mode) else None


def store(folder: str, video: str, marks: list[skip_marks.Mark]) -> None:
    """*video*'s marks kept (none found is kept too: not asked again)."""
    from .source_files import write_private
    stamp = _stamp(video)
    if stamp is None:
        return
    data = {"v": 1, "path": os.path.abspath(video), "size": stamp[0], "mtime": stamp[1],
            "marks": skip_marks.rows(marks)}
    write_private(kept_path(folder, video), json.dumps(data).encode("utf-8"))


def _kept(folder: str, video: str) -> dict | None:
    from . import safe_json
    raw = _read_small(kept_path(folder, video), KEPT_MAX)
    if raw is None:
        return None
    try:
        data = safe_json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None
    return data if isinstance(data, dict) and data.get("v") == 1 else None


def marks_for(folder: str, video: str) -> list[list[Any]]:
    """(off the window's thread) *video*'s advert breaks as the player takes
    them (skip_marks.rows) - [] for none known, or ones kept for another
    file that was at its path."""
    data = _kept(folder, video)
    stamp = _stamp(video)
    if (data is None or stamp is None or data.get("path") != os.path.abspath(video)
            or (data.get("size"), data.get("mtime")) != stamp):
        return []
    return skip_marks.rows([m for m in skip_marks.clean(data.get("marks"))
                            if m.kind == skip_marks.AD])


def known(folder: str, video: str) -> bool:
    """Whether *video* was looked through already (marks kept for it)."""
    data = _kept(folder, video)
    return (data is not None and data.get("path") == os.path.abspath(video)
            and (data.get("size"), data.get("mtime")) == _stamp(video))


def drop(folder: str, video: str) -> None:
    """A deleted recording's marks gone with it."""
    try:
        os.remove(kept_path(folder, video))
    except OSError:
        pass


def move(folder: str, old: str, new: str) -> None:
    """A recording renamed or moved: its marks go with it."""
    data = _kept(folder, old)
    drop(folder, old)
    if data is None or data.get("path") != os.path.abspath(old):
        return
    try:
        store(folder, new, skip_marks.clean(data.get("marks")))
    except OSError as e:
        log.debug("comskip: the marks not moved: %s", e)


# -- running it ---------------------------------------------------------------------------------

def _popen_options() -> dict[str, Any]:
    from .xdg import system_env
    kw: dict[str, Any] = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                          "stderr": subprocess.DEVNULL, "close_fds": True, "env": system_env()}
    if sys.platform == "win32":
        kw["creationflags"] = _WIN_FLAGS
    else:
        kw["start_new_session"] = True
    return kw


def _kill(proc: Any) -> None:
    try:
        if sys.platform != "win32":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except (OSError, AttributeError):
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(5)
    except Exception:
        pass


def analyse(video: str, exe: str, folder: str, stop: threading.Event | None = None,
            popen: Callable[..., Any] = subprocess.Popen,
            clock: Callable[[], float] = time.monotonic) -> tuple[int, str]:
    """Look through *video* now (blocks: a thread of its own): (breaks
    found, "") once its marks are kept, else (-1, why). *stop* ends it."""
    import secrets

    from .source_files import private_dir, write_private
    stamp = _stamp(video)
    if stamp is None:
        return -1, "not a file"
    work = os.path.join(folder, "run-" + secrets.token_hex(8))
    try:
        private_dir(work)
        ini = os.path.join(work, "dopeiptv.ini")
        write_private(ini, INI.encode("ascii"))
        proc = popen(command(exe, video, work, ini), cwd=work, **_popen_options())
        if sys.platform != "win32":
            try:
                os.setpriority(os.PRIO_PROCESS, proc.pid, 19)
            except (OSError, AttributeError):
                pass
        deadline = clock() + timeout_for(stamp[0])
        rc = None
        while rc is None:
            try:
                rc = proc.wait(1.0)
            except subprocess.TimeoutExpired:
                if (stop is not None and stop.is_set()) or clock() > deadline:
                    _kill(proc)
                    return -1, "stopped" if stop is not None and stop.is_set() else "timed out"
        if rc not in _RAN:
            return -1, f"exit {rc}"
        marks = output_of(work, video)
        if marks is None:
            return -1, "no output"
        store(folder, video, marks)
        return len(marks), ""
    except OSError as e:
        return -1, f"{type(e).__name__}: {e.strerror or e}"
    finally:
        shutil.rmtree(work, ignore_errors=True)


class Runner:
    """The recordings waiting for comskip, looked through one at a time on
    a thread of its own (``add``); ``busy`` - what runs and waits - for the
    power off when done, ``hold`` while the computer is about to power off,
    ``stop`` as the app closes (what runs is killed: its recording is left
    without marks)."""

    def __init__(self, folder: str, find: Callable[[], str | None] = find,
                 popen: Callable[..., Any] = subprocess.Popen) -> None:
        self.folder = folder
        self._find = find
        self._popen = popen
        self._lock = threading.Lock()
        self._queue: collections.deque[str] = collections.deque()
        self._running = ""
        self._thread: threading.Thread | None = None
        self._held = False
        self._stop = threading.Event()
        #: What runs now (killed by stop: never left behind as the app ends).
        self._proc: Any = None

    def _start(self, *args: Any, **kwargs: Any) -> Any:
        proc = self._popen(*args, **kwargs)
        with self._lock:
            self._proc = proc
        if self._stop.is_set():
            _kill(proc)                 # stopped while it began
        return proc

    def add(self, video: str) -> bool:
        """*video* looked through once its turn comes; False when it is
        queued already, the queue is full or the app closes."""
        with self._lock:
            if (self._stop.is_set() or video in self._queue or video == self._running
                    or len(self._queue) >= QUEUE_MAX):
                return False
            self._queue.append(video)
            self._kick()
        return True

    def _kick(self) -> None:
        if self._held or (self._thread is not None and self._thread.is_alive()):
            return
        self._thread = threading.Thread(target=self._run, name="comskip", daemon=True)
        self._thread.start()

    def busy(self) -> int:
        """What runs now, and - unless held - what waits its turn."""
        with self._lock:
            return (1 if self._running else 0) + (0 if self._held else len(self._queue))

    def hold(self, on: bool) -> None:
        """Nothing new starts while *on* (the computer is about to power off)."""
        with self._lock:
            self._held = bool(on)
            if not on and self._queue:
                self._kick()

    def stop(self) -> None:
        """The app closes: nothing more starts, and what runs is killed now
        - its recording left without marks, nothing left running."""
        with self._lock:
            self._stop.set()
            self._queue.clear()
            proc, self._proc = self._proc, None
        if proc is not None:
            try:
                running = proc.poll() is None
            except Exception:
                running = True
            if running:
                _kill(proc)

    def _next(self) -> str:
        with self._lock:
            self._running = ""
            self._proc = None
            if self._held or self._stop.is_set() or not self._queue:
                return ""
            self._running = self._queue.popleft()
            return self._running

    def _run(self) -> None:
        while True:
            video = self._next()
            if not video:
                return
            try:
                exe = self._find()
                if not exe:
                    log.info("comskip: not installed - a recording not looked through for adverts")
                    continue
                if known(self.folder, video):
                    continue
                started = time.monotonic()
                n, why = analyse(video, exe, self.folder, self._stop, self._start)
                if why:
                    log.info("comskip: a recording not looked through for adverts - %s", why)
                else:
                    log.info("comskip: %d advert break(s) found in a recording (%.0f s)",
                             n, time.monotonic() - started)
            except Exception:           # never out of the thread
                log.warning("comskip: a recording not looked through", exc_info=True)
