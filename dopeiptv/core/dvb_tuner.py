"""A DVB tuner of this computer's own - a DVB-T/T2, DVB-C or DVB-S/S2 USB
stick - as a source of live TV, on Linux alone, through the system's own
dvbv5 tools (v4l-utils; dvb-tools on Debian and Ubuntu): ``dvbv5-scan``
finds its channels, ``dvbv5-zap`` tunes one and hands its transport stream
over on its standard output. No driver or library of the app's, nothing
bundled; never offered in the Flatpak, whose sandbox has neither the tools
nor the device (``offered``).

What the app keeps: the channels a scan found, written again from what was
read here (``channels_text``) into the app's own data folder (``folder``:
0700, each file 0600), one file per tuner, reception, region and scan
(``family_id``). A channel plays as ``dvbtuner://localhost/adapterA/
frontendF/<file>/<key>`` - an address of the app's alone, which only the
rewind buffer reads (core/dvr_ingest.py: ``open_stream`` in place of a
provider's answer): dvbv5-zap's output is its one connection, the player plays the
buffer's loopback server as for any channel, and the process ends with the
buffer's connection - Stop, another channel, the app closing (``stop_all``).

What the tools write is read as from outside: the channels file bounded and
strict (``parse_channels``), their messages kept to a short tail. Each tool
gets an argument list, never a shell, its options first and the file it is
given after ``--``; a channel's name is never an argument - it is tuned
from a file of one entry the app writes (``tune_text``), named ``dopeiptv``.
"""

from __future__ import annotations

import atexit
import hashlib
import os
import re
import select
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from .log import log

SCHEME = "dvbtuner"
DEV = "/dev/dvb"
SCAN, ZAP = "dvbv5-scan", "dvbv5-zap"
#: Reception -> the delivery systems a channel of it may name.
SYSTEMS = {"t": ("DVBT", "DVBT2"), "c": ("DVBC/ANNEX_A", "DVBC/ANNEX_C"),
           "s": ("DVBS", "DVBS2")}
FAMILIES = tuple(SYSTEMS)
LABELS = {"t": "dvb_sys_t", "c": "dvb_sys_c", "s": "dvb_sys_s"}
#: Where distributions put the initial scan files (dtv-scan-tables).
SCAN_ROOTS = ("/usr/share/dvb", "/usr/share/dvbv5", "/usr/local/share/dvb",
              "/usr/local/share/dvbv5")
SCAN_DIRS = {"t": "dvb-t", "c": "dvb-c", "s": "dvb-s"}
#: A dish's LNB: the usual Universal one (DiSEqC is not asked).
LNB = "UNIVERSAL"
TUNE_NAME = "dopeiptv"

MAX_BYTES = 4 << 20
MAX_CHANNELS = 5000
MAX_KEYS = 64
NAME_MAX = 120
LISTED_MAX = 2000
TUNERS_MAX = 16
SCAN_TIMEOUT = 30 * 60.0
TAIL = 4096
FIRST_S = 20.0      # from the start to the first bytes: tuned and locked
SILENCE_S = 10.0    # nothing more: the signal or the stick is gone
CLOSE_WAIT = 2.0

_KEY = re.compile(r"[A-Z][A-Za-z0-9_]{0,31}")
_VALUE = re.compile(r"[A-Za-z0-9 ./_+:,()-]{0,200}")
_DEVICE = re.compile(r"(adapter|frontend)(\d{1,2})")
_URL = re.compile(r"dvbtuner://localhost/adapter(\d{1,2})/frontend(\d{1,2})"
                  r"(?:/([0-9a-f]{16})/([a-z0-9-]{1,80}))?")


class TunerError(Exception):
    """Why the tuner could not do it: *key*, the i18n key of the words."""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


# -- the tuners and the tools -------------------------------------------------------

def tuners(root: str | None = None) -> list[tuple[int, int]]:
    """(adapter, frontend) of every DVB frontend this computer has."""
    root = DEV if root is None else root
    out: list[tuple[int, int]] = []
    try:
        adapters = sorted(os.listdir(root))[:256]
    except OSError:
        return []
    for a in adapters:
        m = _DEVICE.fullmatch(a)
        if m is None or m.group(1) != "adapter":
            continue
        try:
            names = sorted(os.listdir(os.path.join(root, a)))[:256]
        except OSError:
            continue
        for f in names:
            n = _DEVICE.fullmatch(f)
            if n is not None and n.group(1) == "frontend":
                out.append((int(m.group(2)), int(n.group(2))))
    return sorted(out)[:TUNERS_MAX]


def offered(platform: str | None = None, env: Any = None, root: str | None = None) -> bool:
    """Whether a DVB tuner is offered as a source at all: Linux, outside
    the Flatpak, with a frontend under /dev/dvb."""
    platform = sys.platform if platform is None else platform
    env = os.environ if env is None else env
    return platform.startswith("linux") and not env.get("FLATPAK_ID") and bool(tuners(root))


def tool(name: str) -> str | None:
    from .player_exec import find_program
    return find_program(name)


def missing_tools() -> list[str]:
    """The dvbv5 tools this computer lacks (dvb_tools_missing says which
    package has them)."""
    return [t for t in (SCAN, ZAP) if not tool(t)]


def scan_files(family: str, roots: tuple[str, ...] = SCAN_ROOTS) -> list[str]:
    """The initial scan files the system ships for *family*, by name."""
    sub = SCAN_DIRS.get(family)
    found: dict[str, str] = {}
    for root in roots if sub else ():
        d = os.path.join(root, str(sub))
        try:
            names = sorted(os.listdir(d))[:LISTED_MAX]
        except OSError:
            continue
        for n in names:
            path = os.path.join(d, n)
            if not n.startswith(".") and n not in found and os.path.isfile(path):
                found[n] = path
    return [found[n] for n in sorted(found, key=str.lower)][:LISTED_MAX]


# -- addresses ------------------------------------------------------------------------

@dataclass(frozen=True)
class Where:
    adapter: int
    frontend: int
    fid: str = ""
    key: str = ""

    @property
    def device(self) -> str:
        return f"{DEV}/adapter{self.adapter}/frontend{self.frontend}"


def server_of(adapter: int, frontend: int) -> str:
    return f"{SCHEME}://localhost/adapter{adapter}/frontend{frontend}"


def stream_url(server: str, fid: str, key: str) -> str:
    return f"{server}/{fid}/{key}"


def where(address: str) -> Where | None:
    m = _URL.fullmatch(str(address or "").strip())
    if m is None:
        return None
    return Where(int(m.group(1)), int(m.group(2)), m.group(3) or "", m.group(4) or "")


def is_tuner(url: Any) -> bool:
    """Whether *url* is a channel of a DVB tuner of this computer's."""
    return str(url or "").strip().lower().startswith(SCHEME + ":")


def family_id(w: Where, family: str, scan_file: str, scan_id: str) -> str:
    """The channels file's name: the tuner, its reception, the region's
    scan file and the scan (a new scan id: search again)."""
    text = "\0".join((str(w.adapter), str(w.frontend), family, scan_file, scan_id))
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]


# -- the channels file --------------------------------------------------------------

@dataclass(frozen=True)
class Channel:
    name: str
    family: str
    key: str
    number: int
    radio: bool
    props: tuple[tuple[str, str], ...]


def _digits(value: str | None, most: int) -> int | None:
    v = value or ""
    return int(v) if v.isascii() and v.isdigit() and len(v) <= most else None


def _name(line: str) -> str | None:
    if not line.endswith("]"):
        return None
    name = line[1:-1].strip()
    if not name or len(name) > NAME_MAX or not name.isprintable():
        return None
    return name


def _channel(name: str, props: list[tuple[str, str]]) -> Channel | None:
    d = dict(props)
    system = d.get("DELIVERY_SYSTEM", "")
    family = next((f for f, names in SYSTEMS.items() if system in names), None)
    freq, sid = _digits(d.get("FREQUENCY"), 11), _digits(d.get("SERVICE_ID"), 5)
    if family is None or not freq or sid is None or not 0 < sid <= 0xFFFF:
        return None
    pol = d.get("POLARIZATION", "")[:1].lower()
    key = "-".join((family, str(freq), str(_digits(d.get("STREAM_ID"), 10) or 0),
                    pol if pol and pol in "hvlr" else "x",
                    str(_digits(d.get("SAT_NUMBER"), 3) or 0), str(sid)))
    radio = not any(_digits(p, 4) for p in d.get("VIDEO_PID", "").split())
    number = _digits(d.get("VCHANNEL", "").split(".")[0], 5) or 0
    return Channel(name, family, key, number, radio, tuple(props))


def parse_channels(data: bytes | str) -> list[Channel]:
    """A dvbv5 channels file's channels - ``[name]`` and ``KEY = VALUE``
    lines - read as from outside: at most MAX_BYTES (more is no channels
    file), MAX_CHANNELS, MAX_KEYS a channel; a line not of the form, of a
    key or value outside their characters, left out (never written to a
    tool's file); a channel kept only with a delivery system of a reception
    here, a frequency and a service id, once by its key. Never raises."""
    if len(data) > MAX_BYTES:
        return []
    text = data.decode("utf-8", "replace") if isinstance(data, bytes) else data
    out: list[Channel] = []
    keys: set[str] = set()
    name: str | None = None
    props: list[tuple[str, str]] = []

    def done() -> None:
        ch = _channel(name, props) if name is not None else None
        if ch is not None and ch.key not in keys and len(out) < MAX_CHANNELS:
            keys.add(ch.key)
            out.append(ch)

    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("["):
            done()
            name, props = _name(s), []
            continue
        k, sep, v = s.partition("=")
        k, v = k.strip(), v.strip()
        if (name is None or not sep or len(props) >= MAX_KEYS or not _KEY.fullmatch(k)
                or not _VALUE.fullmatch(v) or any(k == p for p, _v in props)):
            continue
        props.append((k, v))
    done()
    return out


def channels_text(channels: list[Channel], name: str | None = None) -> str:
    """*channels* as a dvbv5 channels file - each under *name* when given."""
    parts: list[str] = []
    for ch in channels:
        parts.append(f"[{name or ch.name}]\n")
        parts += [f"\t{k} = {v}\n" for k, v in ch.props]
        parts.append("\n")
    return "".join(parts)


def tune_text(ch: Channel) -> str:
    """The one-entry file dvbv5-zap tunes *ch* from, by TUNE_NAME."""
    return channels_text([ch], TUNE_NAME)


def folder() -> Path:
    """The app's own folder for the tuners' files (0700, never a link)."""
    from . import app_folders
    d = app_folders.data() / "dvb"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    if d.is_symlink() or not d.is_dir():
        raise OSError("the tuners' folder is not the app's own")
    os.chmod(d, 0o700)
    return d


def _write_private(path: Path, text: str) -> None:
    fd, part = tempfile.mkstemp(dir=str(path.parent), prefix=".part-")   # 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(part, path)
    except BaseException:
        _unlink(part)
        raise


def _unlink(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _read(path: str | Path) -> bytes:
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return b""
    with os.fdopen(fd, "rb") as f:
        return f.read(MAX_BYTES + 1)


_KEPT: dict[str, tuple[tuple[int, int], list[Channel]]] = {}
_KEPT_LOCK = threading.Lock()


def read_channels(path: Path) -> list[Channel]:
    """The channels kept at *path*, read again only once it changed."""
    try:
        st = os.stat(path, follow_symlinks=False)
        stamp = (st.st_mtime_ns, st.st_size)
    except OSError:
        return []
    with _KEPT_LOCK:
        kept = _KEPT.get(str(path))
        if kept is not None and kept[0] == stamp:
            return kept[1]
    channels = parse_channels(_read(path))
    with _KEPT_LOCK:
        if len(_KEPT) >= 8:
            _KEPT.clear()
        _KEPT[str(path)] = (stamp, channels)
    return channels


def channels(w: Where, fid: str, family: str, scan_file: str,
             scanner: "Scanner | None") -> list[Channel]:
    """The tuner's channels: kept from its scan, else scanned now by
    *scanner* - none without one (a list asked for by the way)."""
    path = folder() / f"{fid}.conf"
    kept = read_channels(path)
    if kept or scanner is None:
        return kept
    return scanner.run(w, family, scan_file, path)


def channel_of(w: Where | None) -> Channel | None:
    if w is None or not w.fid:
        return None
    try:
        path = folder() / f"{w.fid}.conf"
    except OSError:
        return None
    return next((ch for ch in read_channels(path) if ch.key == w.key), None)


# -- the programs -------------------------------------------------------------------

def _lnb(family: str) -> list[str]:
    return ["-l", LNB] if family == "s" else []


def scan_args(exe: str, w: Where, family: str, out: str, scan_file: str) -> list[str]:
    return [exe, "-a", str(w.adapter), "-f", str(w.frontend), *_lnb(family),
            "-o", out, "--", scan_file]


def zap_args(exe: str, w: Where, family: str, tune: str) -> list[str]:
    # -p: the PAT and PMT with the channel's own streams, a TS a player reads.
    return [exe, "-a", str(w.adapter), "-f", str(w.frontend), *_lnb(family),
            "-c", tune, "-p", "-o", "-", "--", TUNE_NAME]


_LIVE: set[subprocess.Popen] = set()
_LIVE_LOCK = threading.Lock()


def _start(args: list[str], **kw: Any) -> subprocess.Popen:
    from .xdg import system_env
    proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, env=system_env(),
                            close_fds=True, **kw)
    with _LIVE_LOCK:
        _LIVE.add(proc)
    return proc


def _end(proc: subprocess.Popen, streams: bool = True) -> None:
    """*proc* ended - asked, then made to - and waited for: no zombie; its
    pipes closed unless *streams* is False (a reader closes its own)."""
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(CLOSE_WAIT)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(CLOSE_WAIT)
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning("DVB: a tuner program did not end: %s", type(e).__name__)
    for stream in (proc.stdout, proc.stderr) if streams else ():
        try:
            if stream is not None:
                stream.close()
        except OSError:
            pass
    with _LIVE_LOCK:
        _LIVE.discard(proc)


def stop_all() -> None:
    """Every tuner program the app started ended (the window's close, the
    process's exit): a scan or a channel still tuned never outlives it."""
    with _LIVE_LOCK:
        procs = list(_LIVE)
    for proc in procs:
        _end(proc)


atexit.register(stop_all)


class _Tail:
    """A program's messages read as they come, the last TAIL bytes kept."""

    def __init__(self, stream: Any) -> None:
        self._buf = bytearray()
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._read, args=(stream,),
                                        name="dvb-messages", daemon=True)
        self._thread.start()

    def _read(self, stream: Any) -> None:
        try:
            while True:
                chunk = stream.read1(4096)
                if not chunk:
                    return
                with self._lock:
                    self._buf += chunk
                    del self._buf[:-TAIL]
        except (OSError, ValueError, AttributeError):
            return

    def text(self, wait: float = 0.0) -> str:
        if wait:
            self._thread.join(wait)
        with self._lock:
            return bytes(self._buf).decode("utf-8", "replace")


def _why(said: str, w: Where) -> str:
    """What a tool's messages, and the device, say went wrong (a key)."""
    if not os.path.exists(w.device):
        return "err_dvb_gone"
    return "err_dvb_busy" if "busy" in said.lower() else ""


class Scanner:
    """dvbv5-scan once, on the caller's thread (a worker); ``stop`` from any
    thread ends it, the half-written file gone with it."""

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            proc = self._proc
        if proc is not None:
            _end(proc)

    def run(self, w: Where, family: str, scan_file: str, out: Path,
            timeout: float = SCAN_TIMEOUT) -> list[Channel]:
        exe = tool(SCAN)
        if not exe:
            raise TunerError("dvb_tools_missing")
        if not os.path.exists(w.device):
            raise TunerError("err_dvb_gone")
        if not (scan_file and os.path.isabs(scan_file) and os.path.isfile(scan_file)):
            raise TunerError("dvb_region_needed")
        fd, part = tempfile.mkstemp(dir=str(out.parent), prefix=".scan-", suffix=".conf")
        os.close(fd)
        try:
            said = self._run(scan_args(exe, w, family, part, scan_file), timeout)
            found = parse_channels(_read(part))
        finally:
            _unlink(part)
        if not found:
            raise TunerError(_why(said, w) or "err_dvb_nothing")
        _write_private(out, channels_text(found))
        log.info("DVB: %d channel(s) found on adapter %d", len(found), w.adapter)
        return found

    def _run(self, args: list[str], timeout: float) -> str:
        with self._lock:
            if self._stop.is_set():
                raise TunerError("err_dvb_scan_failed")
            try:
                proc = self._proc = _start(args, stdout=subprocess.PIPE,
                                           stderr=subprocess.STDOUT)
            except OSError as e:
                log.warning("DVB: the scan did not start: %s", type(e).__name__)
                raise TunerError("err_dvb_scan_failed") from None
        tail = _Tail(proc.stdout)
        ends = time.monotonic() + timeout
        said, late = "", False
        try:
            while proc.poll() is None and not self._stop.wait(0.2):
                if time.monotonic() > ends:
                    late = True
                    break
            if proc.poll() is not None:
                said = tail.text(wait=CLOSE_WAIT)   # its last words before the pipe goes
        finally:
            _end(proc)
            with self._lock:
                self._proc = None
        if late:
            log.warning("DVB: the scan took too long - ended")
        if late or self._stop.is_set():
            raise TunerError("err_dvb_scan_failed")
        return said


# -- playing ------------------------------------------------------------------------

_SAID: dict[str, str] = {}


def _note(url: str, key: str) -> None:
    if len(_SAID) >= 64:
        _SAID.pop(next(iter(_SAID)), None)
    _SAID[url] = key


def problem(url: str) -> str:
    """Why channel *url* cannot be tuned now (a key), "" when it can."""
    w = where(url)
    if w is None or not w.fid or not sys.platform.startswith("linux"):
        return "err_dvb_failed"
    if not os.path.exists(w.device):
        return "err_dvb_gone"
    if not tool(ZAP):
        return "dvb_tools_missing"
    return "" if channel_of(w) is not None else "err_dvb_channel"


def refusal(url: str) -> str:
    """Why channel *url* cannot be tuned now in the person's words, "" when
    it can (the player asks before it opens anything for it)."""
    from ..i18n import tr
    key = problem(url)
    return tr(key) if key else ""


def words(url: str) -> str:
    """Why channel *url* does not play, in the person's words."""
    from ..i18n import tr
    return tr(problem(url) or _SAID.get(url) or "err_dvb_failed")


class _Tuned:
    """dvbv5-zap's standard output as the Ingest reads a provider's answer:
    its one connection, ended with the program (``close``)."""

    raw = None
    headers: dict[str, str] = {}

    def __init__(self, url: str, proc: subprocess.Popen, tune: str) -> None:
        self.url, self.proc, self.tune = url, proc, tune
        self._said = _Tail(proc.stderr)
        # Its output is read by its descriptor on the Ingest's thread, and
        # closed by the reader: closed under it from another thread, the
        # number could be a new file's by the next read.
        self._lock = threading.Lock()
        self._reading = self._closed = False

    def raise_for_status(self) -> None:
        return None

    def _refused(self) -> Exception:
        from .dvr_ingest import NotAStream
        self.proc.poll()
        w = where(self.url)
        key = (_why(self._said.text(wait=0.5), w) if w is not None else "") or (
            "err_dvb_no_signal" if self.proc.returncode is None else "err_dvb_failed")
        _note(self.url, key)
        log.info("DVB: no stream from the tuner (%s)", key)
        return NotAStream(f"no stream from the tuner ({key})")

    def iter_content(self, size: int) -> Iterator[bytes]:
        out = self.proc.stdout
        with self._lock:
            if out is None or self._closed or self._reading:
                return
            self._reading = True
        try:
            fd, wait, got = out.fileno(), FIRST_S, False
            while True:
                try:
                    ready = select.select([fd], [], [], wait)[0]
                    data = os.read(fd, size) if ready else b""
                except (OSError, ValueError):
                    return
                if not data:
                    if not got and not self._closed:
                        raise self._refused()
                    return
                got, wait = True, SILENCE_S
                yield data
        finally:
            with self._lock:
                self._reading = False
            out.close()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            reading = self._reading
        # Ended, its output ends: a reader sees it at once and closes it.
        _end(self.proc, streams=False)
        if not reading and self.proc.stdout is not None:
            self.proc.stdout.close()
        if self.proc.stderr is not None:
            self.proc.stderr.close()
        _unlink(self.tune)


def open_stream(url: str, **_kw: Any) -> _Tuned:
    """Channel *url* tuned: dvbv5-zap started on it, its output the answer
    - NotAStream, with nothing started, when it cannot be (``problem``)."""
    from .dvr_ingest import NotAStream
    key = problem(url)
    w, exe = where(url), tool(ZAP)
    ch = channel_of(w) if not key else None
    if key or w is None or ch is None or not exe:
        key = key or "err_dvb_failed"
        _note(url, key)
        raise NotAStream(f"no stream from the tuner ({key})")
    fd, tune = tempfile.mkstemp(dir=str(folder()), prefix=".tune-", suffix=".conf")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(tune_text(ch))
    try:
        proc = _start(zap_args(exe, w, ch.family, tune), stdout=subprocess.PIPE,
                      stderr=subprocess.PIPE)
    except OSError as e:
        _unlink(tune)
        _note(url, "err_dvb_failed")
        raise NotAStream(f"no stream from the tuner ({type(e).__name__})") from None
    log.info("DVB: adapter %d frontend %d tuned", w.adapter, w.frontend)
    return _Tuned(url, proc, tune)
