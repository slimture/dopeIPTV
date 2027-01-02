"""yt-dlp: what lets the player open YouTube Live, Twitch and sites like
them. The app runs it for such an address and hands
the player the stream it names (``resolve``) - a picture and its sound
apart, as YouTube mostly offers them now, the sound as a track of that file
alone - its answer read as from outside (``read_answer``), its warnings
kept out of what the person is told and left in the log scrubbed.

Where it comes from:

- the system's, on the PATH (a distribution's package, pip, Homebrew);
- or a copy the app keeps in the user's data folder: the official release
  binary for this platform from github.com/yt-dlp/yt-dlp - only the release
  this build names, and only the file whose SHA-256 it names
  (core/ytdlp_pin.py: pinned once yt-dlp's own PGP signature checked out,
  and part of the app's signed release - no checksum list downloaded with
  the file is trusted). A newer app names a newer release, and the copy
  follows it (looked at once a day, nothing asked of the network unless the
  named release changed). A copy the app did not put there itself is not
  run, nor one whose bytes no longer hash to the SHA-256 it was put there
  with - looked at right before every run. YouTube changes often: where the named release is too old, the
  system's yt-dlp (kept up to date by its package manager) is the way.

It is never in the app's own packages. The managed copy can be turned off
(``ytdlp_managed``): then only the system's is used and nothing is
downloaded. Requests name the app (``dopeIPTV/<version>``), nothing else.

No Qt: the window runs these on a worker thread.
"""

from __future__ import annotations

import hashlib
import itertools
import os
import platform
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .. import VERSION
from ._lazy_requests import requests
from . import safe_json, stream_address, ytdlp_pin
from .log import for_people, log, note_web, redact_url
from .xdg import system_env

RELEASES = "https://github.com/yt-dlp/yt-dlp/releases"
SUMS = "SHA2-256SUMS"
#: Settings: the app-managed copy on (the default), and when it was last
#: compared with the newest release (seconds since the epoch).
SETTING_MANAGED = "ytdlp_managed"
SETTING_HEIGHT = "ytdlp_height"
SETTING_CHECKED = "ytdlp_checked"
CHECK_EVERY = 24 * 3600
#: A release binary is 15-40 MB; past this it is not one.
MAX_BYTES = 200 * 1024 * 1024
_TAG_FILE = "release.txt"
#: Written by install() beside the copy it checked: its tag, SHA-256, size
#: and modification time. A copy without it, or that no longer matches it,
#: is none of the app's (an older app's, unpinned) and is not run.
_MARK_FILE = "pinned.txt"
_TAG_RE = re.compile(r"[0-9A-Za-z][0-9A-Za-z._-]{0,63}")
#: The format the app asks for when it resolves an address,
#: quality first: picture and sound in one stream
#: from 720p up to 1080p - a live stream's HLS is, at those sizes -, else
#: the best picture up to 1080p with the best sound beside it - YouTube now
#: mostly offers the two apart, and its one stream with both (format 18)
#: is 360p, which must not win over a 1080p pair -, else one stream with
#: both up to 1080p, else any picture with any sound, else the best there
#: is (yt-dlp's "best": one stream, its codecs told or not). The player
#: plays a sound apart as an external track of that picture's file alone
#: (media/embedded.web_file_options). A part of a pair is never DASH's fragments: their address
#: is the manifest's, no stream of that part alone.
_WHOLE = "[protocol!=http_dash_segments]"
#: yt-dlp calls a picture that does not say otherwise SDR.
_SDR = "[dynamic_range=SDR]"
FORMAT = ("best[vcodec!=none][acodec!=none][height>=720][height<=1080]"
          f"/bestvideo[height<=1080]{_WHOLE}+bestaudio{_WHOLE}"
          "/best[vcodec!=none][acodec!=none][height<=1080]"
          f"/bestvideo{_WHOLE}+bestaudio{_WHOLE}"
          "/best")
#: The highest picture asked for, chosen by the person (``SETTING_HEIGHT``):
#: ``FORMAT``'s 1080p unless changed.
HEIGHTS = (720, 1080, 1440, 2160)
HEIGHT = 1080
#: The longest stream address taken from yt-dlp's answer: a googlevideo
#: address is a few kilobytes; past this it is not one.
ADDRESS_MAX = 16 * 1024
#: The longest title read from it.
_TEXT_MAX = 4096
#: Headers looked at in its answer (a format's http_headers are a handful).
_HEADERS_LOOKED = 64
#: How long an address that is not open yet is waited for, at most.
WAIT_MAX_S = 30
#: How many of yt-dlp's last warnings a page that failed leaves in the log.
WARNINGS_KEPT = 4
#: What yt-dlp says when it has no JavaScript runtime to solve YouTube's
#: challenges with - "No supported JavaScript runtime could be found",
#: "YouTube extraction without a JS runtime has been deprecated, and some
#: formats may be missing", "... Ensure you have a supported JavaScript
#: runtime ..." (yt-dlp 2025.11.12 on; its wiki's EJS page): YouTube's
#: formats are then fewer, at times none the app asks for.
_NO_RUNTIME = re.compile(r"\b(?:JavaScript|JS) runtime\b", re.IGNORECASE)

#: Sites whose addresses go through yt-dlp (the host or a subdomain of it).
WEB_HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com", "twitch.tv",
             "kick.com", "dailymotion.com", "dai.ly", "vimeo.com", "rumble.com",
             "bilibili.com", "trovo.live")
_TWITCH_PAGES = frozenset({"videos", "directory", "downloads", "jobs", "p",
                           "settings", "subscriptions", "inventory", "wallet",
                           "drops", "search", "turbo", "friends", "messages"})


class YtdlpError(Exception):
    """*reason*: platform (no release binary for this computer), pin (this
    build names no release, or none for this computer), download, checksum, runs (the
    downloaded binary does not start), busy (the copy is in use), missing,
    failed (yt-dlp could not open the address; *detail* says why), offline
    (offline mode is on: not run). *no_runtime*: a page that failed while
    yt-dlp said it has no JavaScript runtime to use (``_NO_RUNTIME``)."""

    def __init__(self, reason: str, detail: str = "", no_runtime: bool = False) -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail
        self.no_runtime = no_runtime


# -- the addresses ----------------------------------------------------------------

def _host(url: str) -> str:
    try:
        u = urlsplit(str(url or "").strip())
    except ValueError:
        return ""
    if u.scheme.lower() not in ("http", "https"):
        return ""
    return (u.hostname or "").lower().rstrip(".")


def is_web_stream(url: str) -> bool:
    """An address of YouTube, Twitch or a site like them (yt-dlp's)."""
    host = _host(url)
    return bool(host) and any(host == h or host.endswith("." + h) for h in WEB_HOSTS)


def looks_live(url: str) -> bool:
    """Whether the address itself says it is a live stream: a Twitch or
    Kick channel, a YouTube channel's /live or a /live/<id> link."""
    host = _host(url)
    if not host:
        return False
    parts = [p for p in urlsplit(url).path.split("/") if p]
    if host == "twitch.tv" or host.endswith(".twitch.tv"):
        return len(parts) == 1 and parts[0].lower() not in _TWITCH_PAGES
    if host == "kick.com" or host.endswith(".kick.com"):
        return len(parts) == 1
    if host == "youtube.com" or host.endswith(".youtube.com"):
        if len(parts) >= 2 and parts[0] == "live":
            return True
        return bool(parts) and parts[-1] == "live" and len(parts) in (2, 3)
    return False


def display_name(url: str) -> str:
    """A name for an address until the stream says its own:
    ``twitch.tv/somechannel``."""
    host = _host(url)
    if not host:
        return str(url or "")
    if host.startswith(("www.", "m.")):
        host = host.split(".", 1)[1]
    u = urlsplit(url)
    path = u.path.rstrip("/")
    if not path and u.query:
        path = "?" + u.query
    text = host + path
    return text if len(text) <= 80 else text[:79] + "…"


# -- where it is ---------------------------------------------------------------------

def data_dir() -> Path:
    """The app's own data folder: ~/.local/share/dopeiptv (XDG_DATA_HOME),
    ~/Library/Application Support/dopeIPTV, %LOCALAPPDATA%\\dopeiptv - a
    demo server's own folder's while one runs (core/app_folders.data)."""
    from .app_folders import data
    return data()


def managed_dir(base: str | Path | None = None) -> Path:
    return Path(base) if base else data_dir() / "yt-dlp"


def managed_path(base: str | Path | None = None, system: str | None = None) -> Path:
    exe = "yt-dlp.exe" if (system or sys.platform) == "win32" else "yt-dlp"
    return managed_dir(base) / exe


def _is_musl() -> bool:
    try:
        return platform.libc_ver()[0] != "glibc" and any(
            Path("/lib").glob("ld-musl-*.so.1"))
    except OSError:
        return False


def asset_name(system: str | None = None, machine: str | None = None,
               musl: bool | None = None) -> str | None:
    """The release file for this computer, or None where yt-dlp ships no
    binary for it."""
    system = system or sys.platform
    m = (platform.machine() if machine is None else machine).lower()
    if system.startswith("linux"):
        if musl is None:
            musl = _is_musl()
        base = "yt-dlp_musllinux" if musl else "yt-dlp_linux"
        if m in ("x86_64", "amd64"):
            return base
        if m in ("aarch64", "arm64"):
            return base + "_aarch64"
        if m.startswith("armv7") and not musl:
            return "yt-dlp_linux_armv7l"
        return None
    if system == "darwin":
        return "yt-dlp_macos"
    if system == "win32":
        if m in ("amd64", "x86_64"):
            return "yt-dlp.exe"
        if m in ("arm64", "aarch64"):
            return "yt-dlp_arm64.exe"
        if m in ("x86", "i386", "i686"):
            return "yt-dlp_x86.exe"
    return None


@dataclass(frozen=True)
class Found:
    path: str
    managed: bool


def _runnable(p: Path) -> bool:
    try:
        return p.is_file() and (sys.platform == "win32" or os.access(p, os.X_OK))
    except OSError:
        return False


def pinned(pin: Any = None) -> tuple[str, dict[str, str]] | None:
    """The release this build names and its files' SHA-256s
    (core/ytdlp_pin.py), or None - none named, or not one well formed."""
    p = ytdlp_pin.PIN if pin is None else pin
    if not isinstance(p, dict):
        return None
    tag, sums = p.get("tag"), p.get("sums")
    if not isinstance(tag, str) or not _TAG_RE.fullmatch(tag) or not isinstance(sums, dict):
        return None
    good = {str(k): str(v).lower() for k, v in sums.items()
            if isinstance(k, str) and isinstance(v, str) and re.fullmatch(r"[0-9a-fA-F]{64}", v)}
    return (tag, good) if good else None


def _mark_of(p: Path) -> str:
    st = p.stat()
    return f"{st.st_size} {st.st_mtime_ns}"


def _mark(base: str | Path | None, tag: str, sha256: str) -> None:
    """The copy just checked marked as the app's own: its release and
    SHA-256, its size and time as they are now."""
    folder = managed_dir(base)
    (folder / _TAG_FILE).write_text(tag + "\n", encoding="utf-8")
    (folder / _MARK_FILE).write_text(f"{tag} {sha256} {_mark_of(managed_path(base))}\n",
                                     encoding="utf-8")


def _sha256_of(p: Path) -> str:
    digest = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _marked(base: str | Path | None = None) -> list[str] | None:
    """The managed copy's mark (tag, SHA-256, size, time), or None."""
    try:
        mark = (managed_dir(base) / _MARK_FILE).read_text(encoding="utf-8").split()
    except OSError:
        return None
    return mark if len(mark) == 4 and re.fullmatch(r"[0-9a-fA-F]{64}", mark[1]) else None


def own_copy(base: str | Path | None = None) -> bool:
    """Whether the managed copy is one install() put there and checked: its
    mark says so, its size and time are what they were, and its bytes hash
    to the SHA-256 the mark keeps (the pinned release's) - hashed every time
    it is asked, which is right before every run (a few MB: milliseconds),
    so a file swapped under the same size and time is not run either."""
    p = managed_path(base)
    mark = _marked(base)
    try:
        if mark is None or not _runnable(p) or " ".join(mark[2:]) != _mark_of(p):
            return False
        if _sha256_of(p) != mark[1].lower():
            log.warning("yt-dlp: the app's copy no longer matches its checksum - not run")
            return False
        return True
    except OSError:
        return False


def _may_run(path: str) -> bool:
    """Whether *path* may be run now: the system's yt-dlp is the system's;
    the app's own copy (where the app keeps it, or any copy with the app's
    mark beside it) only while it still hashes to its mark - looked at
    again right before each run."""
    p = Path(path)
    try:
        managed = p == managed_path() or (p == managed_path(p.parent)
                                          and (p.parent / _MARK_FILE).exists())
    except OSError:
        managed = False
    return own_copy(p.parent) if managed else True


def find(managed_on: bool = True, base: str | Path | None = None,
         which: Callable[[str], str | None] = shutil.which) -> Found | None:
    """The yt-dlp to use: the app's copy while the managed copy is on and
    there is one the app put there itself (``own_copy``), else the
    system's on the PATH."""
    if managed_on:
        p = managed_path(base)
        if own_copy(base):
            return Found(str(p), True)
    system = which("yt-dlp")
    return Found(system, False) if system else None


def installed_tag(base: str | Path | None = None) -> str:
    try:
        return (managed_dir(base) / _TAG_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def update_due(last_checked: Any, now: float | None = None) -> bool:
    """At most once a day (and again when the clock went back)."""
    try:
        last = float(last_checked or 0)
    except (TypeError, ValueError):
        last = 0.0
    now = time.time() if now is None else now
    return last <= 0 or now - last >= CHECK_EVERY or now < last


# -- running it ----------------------------------------------------------------------

def _run_kwargs() -> dict[str, Any]:
    kw: dict[str, Any] = {"env": system_env(), "stdin": subprocess.DEVNULL,
                          "capture_output": True, "text": True}
    if sys.platform == "win32":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return kw


def version_of(path: str, run: Callable[..., Any] = subprocess.run,
               timeout: float = 60.0) -> str:
    """``yt-dlp --version`` - its release ("2025.10.22"), or "" when it
    does not run (the app's own copy: or no longer hashes to its mark)."""
    if not _may_run(path):
        return ""
    try:
        done = run([path, "--version"], timeout=timeout, **_run_kwargs())
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        log.info("yt-dlp at %s does not run: %s", path, type(e).__name__)
        return ""
    if getattr(done, "returncode", 1) != 0:
        return ""
    out = str(getattr(done, "stdout", "") or "").strip().splitlines()
    return out[0].strip()[:40] if out else ""


def _last_error(text: str) -> str:
    """Why yt-dlp failed, in its own words: its last ERROR line, else its
    last line that is no warning (those go to the log, ``_warnings``) - an
    address in it cut to its scheme and host (core/log.for_people): it is
    shown to the person and logged."""
    lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
    for ln in reversed(lines):
        if ln.startswith("ERROR:"):
            return for_people(ln[6:].strip()[:2000])[:300]
    said = [ln for ln in lines if not ln.startswith("WARNING:")]
    return for_people(said[-1][:2000])[:300] if said else ""


def _warnings(text: str) -> list[str]:
    """yt-dlp's last ``WARNINGS_KEPT`` warnings as the log may keep them:
    every address cut to its scheme and host and what the log masks masked
    (core/log.for_people), each cut to 300 characters."""
    said = [ln.strip()[8:].strip() for ln in str(text or "").splitlines()
            if ln.strip().startswith("WARNING:")]
    return [for_people(w[:2000])[:300] for w in said[-WARNINGS_KEPT:] if w]


#: The most yt-dlp may answer ``resolve`` with, read as it comes: a page's
#: answer is a few hundred kilobytes; past this the program is stopped and
#: the answer refused (AGENTS.md rule 5; an outside review of 1.7.1).
OUTPUT_MAX = 16 * 1024 * 1024
#: What is kept of what yt-dlp says on stderr: its last words, its error.
_ERR_KEEP = 64 * 1024


class TooLarge(subprocess.SubprocessError):
    """yt-dlp answered with more than ``OUTPUT_MAX``: stopped, not read."""


class _Group:
    """A program started with whatever it starts itself as one group, so
    that all of it ends together: the official yt-dlp binary is a loader
    that starts the real one, and killing the loader alone left that one
    running, its pipes open. A session of its own on Linux and macOS, a job
    object on Windows - never anything the program did not start."""

    def __init__(self, cmd: list[str], **kw: Any) -> None:
        self.job: Any = None
        if sys.platform != "win32":
            kw["start_new_session"] = True
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw)
        if sys.platform == "win32":
            self.job = _job_of(self.proc)

    def kill(self) -> None:
        """All of it ended. Only before the program itself was waited for:
        until then its number is nobody else's."""
        if self.proc.returncode is not None:
            return
        if sys.platform != "win32":
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except OSError:
                pass
        elif self.job is not None:
            try:
                _kernel32().TerminateJobObject(self.job, 1)
            except OSError:
                pass
        self.proc.kill()

    def close(self) -> None:
        if self.job is not None:
            job, self.job = self.job, None
            _kernel32().CloseHandle(job)


def _kernel32() -> Any:
    import ctypes
    from ctypes import wintypes
    k: Any = ctypes.WinDLL("kernel32", use_last_error=True)     # type: ignore[attr-defined]
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    return k


def _job_of(proc: subprocess.Popen) -> Any:
    """Windows: a job object holding *proc* and what it starts from here
    on, or None - then the program alone is ended, as before."""
    try:
        k = _kernel32()
        job = k.CreateJobObjectW(None, None)
        if job and not k.AssignProcessToJobObject(job, int(proc._handle)):  # type: ignore[attr-defined]
            k.CloseHandle(job)
            job = None
        return job or None
    except (OSError, AttributeError, TypeError, ValueError):
        return None


def capped_run(cmd: list[str], timeout: float, cap: int = OUTPUT_MAX,
               **kw: Any) -> subprocess.CompletedProcess:
    """``subprocess.run`` as ``resolve`` asks it, its output read no further
    than *cap* bytes - past it the program is killed and ``TooLarge``
    raised - and of stderr only the last ``_ERR_KEEP``. Past *timeout* it is
    killed with all it started (``_Group``), and the call returns. *kw* as
    ``_run_kwargs`` gives them (capture_output, text: what this does)."""
    kw.pop("capture_output", None)
    text = bool(kw.pop("text", False))
    ends = time.monotonic() + timeout
    group = _Group(cmd, **kw)
    proc = group.proc
    out, err = bytearray(), bytearray()
    over, moved = threading.Event(), threading.Event()
    done: list[str] = []

    # Each pipe is closed by its own reader: closed from here while it is
    # read, the call waited for whoever still held the other end.
    def take_out(pipe: Any) -> None:
        while chunk := pipe.read1(65536):
            if len(out) + len(chunk) > cap:
                over.set()
                return
            out.extend(chunk)

    def take_err(pipe: Any) -> None:
        while chunk := pipe.read1(65536):
            err.extend(chunk)
            if len(err) > _ERR_KEEP:
                del err[:len(err) - _ERR_KEEP]

    def reading(take: Callable[[Any], None], pipe: Any) -> None:
        try:
            with pipe:
                take(pipe)
        finally:
            done.append(take.__name__)
            moved.set()

    readers = [threading.Thread(target=reading, args=a, daemon=True)
               for a in ((take_out, proc.stdout), (take_err, proc.stderr))]
    for t in readers:
        t.start()
    try:
        while len(done) < len(readers) and not over.is_set():
            if not moved.wait(max(0.0, ends - time.monotonic())):
                raise subprocess.TimeoutExpired(cmd, timeout)
            moved.clear()
        if not over.is_set():
            proc.wait(timeout=max(0.0, ends - time.monotonic()))
    finally:
        group.kill()                # nothing once it ended by itself
        try:
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass                    # held by the system: not waited for
        group.close()
        for t in readers:
            t.join(0.5)
    if over.is_set():
        raise TooLarge(f"more than {cap} bytes")
    if text:
        return subprocess.CompletedProcess(cmd, proc.returncode, out.decode("utf-8", "replace"),
                                           err.decode("utf-8", "replace"))
    return subprocess.CompletedProcess(cmd, proc.returncode, bytes(out), bytes(err))


def height_of(value: Any) -> int:
    """The highest picture as stored, 1080 for anything not offered."""
    try:
        n = int(value)
    except (TypeError, ValueError, OverflowError):
        return HEIGHT
    return n if n in HEIGHTS else HEIGHT


def format_for(height: int, hdr: bool = False) -> str:
    """What yt-dlp is asked for, up to *height* lines. Above 1080 a picture
    larger than that first - one stream with its sound, else the two apart -
    and where the page has none, exactly what is asked for at 1080. A picture
    the screen is not given HDR for (*hdr* False) is asked for without it:
    turned into SDR here it is ten bits decoded for nothing seen (#89). A page
    that has it in HDR alone gives that."""
    asked = _asked_for(height)
    if hdr:
        return asked
    out = []
    for part in asked.split("/"):
        if part.startswith("bestvideo"):      # a stream with its sound is not HDR
            out.append(part.replace("bestvideo", f"bestvideo{_SDR}", 1))
        out.append(part)
    return "/".join(out)


def _asked_for(height: int) -> str:
    if height == HEIGHT or height not in HEIGHTS:
        return FORMAT
    if height < HEIGHT:
        return FORMAT.replace(f"[height<={HEIGHT}]", f"[height<={height}]")
    larger = f"[height>{HEIGHT}][height<={height}]"
    return (f"best[vcodec!=none][acodec!=none]{larger}"
            f"/bestvideo{larger}{_WHOLE}+bestaudio{_WHOLE}/{FORMAT}")


def resolve(path: str, url: str, run: Callable[..., Any] = capped_run,
            timeout: float = 60.0, sleep: Callable[[float], Any] = time.sleep,
            height: int = HEIGHT, hdr: bool = False) -> dict[str, Any]:
    """Ask yt-dlp for the stream behind *url* (``format_for`` *height*): {"url", "audio",
    "title", "live", "headers"} - "url" the picture's address (or the one
    stream with picture and sound, or sound alone), "audio" the sound's own
    address where yt-dlp picked the two apart, else "" (``read_answer``).
    For any address the app plays through it. The app's own copy is hashed against
    its mark first; while offline mode refuses *url* nothing runs - yt-dlp
    goes to the page itself. A page that fails leaves yt-dlp's last
    warnings in the log, scrubbed - never in what the person is told - and
    says in the error's *no_runtime* that yt-dlp had no JavaScript runtime.
    YouTube opens some videos' addresses a few seconds after it gave them
    and answers 403 until then; yt-dlp says when (``available_at``, by this
    computer's clock), and that is waited for here, *sleep*, as yt-dlp's
    own downloads do."""
    from . import offline
    if offline.refusal(url):
        raise YtdlpError("offline", "offline mode")
    if not _may_run(path):
        raise YtdlpError("checksum", "the app's copy changed since it was checked")
    cmd = [path, "-J", "--no-playlist", "-f", format_for(height, hdr), "--", url]
    try:
        done = run(cmd, timeout=timeout, **_run_kwargs())
    except subprocess.TimeoutExpired as e:
        raise YtdlpError("failed", "timeout") from e
    except TooLarge as e:
        raise YtdlpError("failed", "an answer too large") from e
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        raise YtdlpError("missing", type(e).__name__) from e
    said = getattr(done, "stderr", "") or ""
    said = said.decode("utf-8", "replace") if isinstance(said, bytes) else str(said)
    try:
        if getattr(done, "returncode", 1) != 0:
            raise YtdlpError("failed", _last_error(said))
        info = read_answer(getattr(done, "stdout", "") or "")
        # Their tokens and the person's own IP address never in a log line:
        # each named by its scheme and host alone from now on.
        note_web(url, info["url"], info["audio"])
        wait = min(WAIT_MAX_S, info.pop("opens", 0) - time.time())
        if wait > 0:
            log.info("yt-dlp: the site opens the address in %.0f s - waited for", wait)
            sleep(wait)
        return info
    except YtdlpError as e:
        warned = _warnings(said)
        if warned:
            from .privacy import for_log
            log.info("yt-dlp: what it warned of before the page failed: %s",
                     for_log(" | ".join(warned)))
        e.no_runtime = bool(_NO_RUNTIME.search(said))
        raise


def _address(value: Any) -> str:
    """An http(s) address from yt-dlp's answer, or "": text of printable
    ASCII with no space, a host, at most ``ADDRESS_MAX``, and never one a
    source on the internet may not hand the player - this computer, a
    link-local host, the home network (core/stream_address.refusal): the
    pages yt-dlp is asked for are the internet's (``is_web_stream``).
    Nothing else is handed to the player."""
    if not isinstance(value, str) or not 0 < len(value) <= ADDRESS_MAX:
        return ""
    if not value.isascii() or not value.isprintable() or " " in value:
        return ""
    if stream_address.refusal(value, internet=True):
        return ""
    return value if _host(value) else ""


def _sound_alone(fmt: dict) -> bool:
    """A format of sound and no picture (yt-dlp's vcodec "none")."""
    return fmt.get("vcodec") == "none" and fmt.get("acodec") != "none"


def _picked(info: dict) -> tuple[str, str, list[Any]]:
    """(the address to play, the sound's own address or "", the http_headers
    to read, in order) of yt-dlp's pick: one format - its own ``url`` - or
    two merged - ``requested_formats``, the picture's and the sound's, each
    with its own ``url`` and ``http_headers``. One part alone is played as
    the stream, sound alone too. ("", "", []) for anything else: more parts
    than two, two that are not a picture and a sound, a part that is no
    format, DASH's fragments (its address the manifest's) or whose address
    is no http(s) one - never a picture played without the sound it was
    picked with."""
    parts = info.get("requested_formats")
    if isinstance(parts, list) and parts:
        if len(parts) > 2 or not all(isinstance(p, dict) and "fragments" not in p
                                     for p in parts):
            return "", "", []
        sound = next((p for p in parts if _sound_alone(p)), None)
        picture = next((p for p in parts if not _sound_alone(p)), None)
        if len(parts) == 2 and (sound is None or picture is None):
            return "", "", []
        first = picture if picture is not None else sound
        assert first is not None
        stream = _address(first.get("url"))
        other = sound if picture is not None and sound is not None else None
        audio = _address(other.get("url")) if other is not None else ""
        if not stream or (other is not None and not audio):
            return "", "", []
        return stream, audio, [info.get("http_headers"), first.get("http_headers"),
                               other.get("http_headers") if other is not None else None]
    return _address(info.get("url")), "", [info.get("http_headers")]


def _opens(info: dict) -> int:
    """When the last of the picked formats opens (``available_at``, seconds
    since the epoch), 0 where yt-dlp says nothing of it."""
    parts = info.get("requested_formats")
    times = [p.get("available_at") for p in (parts if isinstance(parts, list) and parts else [info])
             if isinstance(p, dict)]
    return max((t for t in times if type(t) is int and 0 < t < 2 ** 40), default=0)


def _headers_of(places: list[Any]) -> dict[str, str]:
    """The first of *places* that is a set of headers, as a header may be
    sent (core/playlist_extras.clean_header): names and values text, at most
    HEADERS_MAX of them."""
    from .playlist_extras import HEADERS_MAX, clean_header
    for found in places:
        if not isinstance(found, dict):
            continue
        out: dict[str, str] = {}
        for k, v in itertools.islice(found.items(), _HEADERS_LOOKED):
            got = clean_header(k, v) if isinstance(k, str) and isinstance(v, str) else None
            if got is not None and len(out) < HEADERS_MAX:
                out[got[0]] = got[1]
        return out
    return {}


def _text(value: Any) -> str:
    return " ".join(value[:_TEXT_MAX].split()) if isinstance(value, str) else ""


def read_answer(text: str | bytes) -> dict[str, Any]:
    """yt-dlp's ``-J`` answer read as from outside (AGENTS.md rule 5): JSON
    no deeper than core/safe_json takes, the addresses http(s) alone
    (``_picked``), the headers as a header may be sent (``_headers_of``), the
    title words cut short, live only for a true ``is_live``. YtdlpError
    ("failed") for an answer with nothing to play."""
    try:
        info = safe_json.loads(text)
    except ValueError as e:
        raise YtdlpError("failed", "no answer") from e
    if not isinstance(info, dict):
        raise YtdlpError("failed", "no answer")
    stream, audio, places = _picked(info)
    if not stream:
        raise YtdlpError("failed", "no stream to play")
    title = _text(info.get("title"))
    who = _text(info.get("uploader")) or _text(info.get("channel"))
    if who and title and who.casefold() not in title.casefold():
        title = f"{who} - {title}"
    answer = {"url": stream, "audio": audio, "title": (title or who)[:200],
              "live": info.get("is_live") is True, "headers": _headers_of(places)}
    opens = _opens(info)
    return {**answer, "opens": opens} if opens else answer


# -- the managed copy ----------------------------------------------------------------

def _headers() -> dict[str, str]:
    return {"User-Agent": f"dopeIPTV/{VERSION}"}


def _get(url: str, **kw: Any) -> Any:
    """GET *url* with its redirects followed by hand, each https - a
    release's file moves on to GitHub's storage, never to plain http
    (selfupdate._get_https); only the app's name and version with each."""
    from .selfupdate import UpdateError, _get_https
    try:
        return _get_https(url, headers=lambda _url: _headers(), get=requests.get, **kw)
    except UpdateError as e:
        raise YtdlpError("download", str(e)) from e


def parse_sums(text: str) -> dict[str, str]:
    """SHA2-256SUMS: file name -> its SHA-256 (lower-case hex)."""
    out: dict[str, str] = {}
    for line in str(text or "").splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            out[parts[-1].lstrip("*")] = parts[0].lower()
    return out


def install(base: str | Path | None = None, *, releases: str = RELEASES,
            pin: Any = None, asset: str | None = None,
            run: Callable[..., Any] = subprocess.run,
            progress: Callable[[int, int], None] | None = None,
            cancelled: Callable[[], bool] | None = None) -> str:
    """Download the release binary this build names into the managed
    folder: its SHA-256 must be the one the build names (``pinned``; no
    checksum list is downloaded), then it is tried (``--version``), then
    put in place of the old copy in one step and marked as the app's own.
    Returns the release's tag."""
    asset = asset or asset_name()
    if not asset:
        raise YtdlpError("platform", f"{sys.platform} {platform.machine()}")
    named = pinned(pin)
    if named is None:
        raise YtdlpError("pin", "this build names no yt-dlp release")
    tag, sums = named
    want = sums.get(asset)
    if not want:
        raise YtdlpError("pin", f"{asset} is not named for {tag}")
    folder = managed_dir(base)
    folder.mkdir(parents=True, exist_ok=True)
    final = managed_path(base)
    tmp = folder / f"{final.stem}.download{final.suffix}"
    try:
        digest = hashlib.sha256()
        size = 0
        try:
            with _get(f"{releases}/download/{tag}/{asset}", stream=True, timeout=30) as resp:
                if resp.status_code != 200:
                    raise YtdlpError("download", f"HTTP {resp.status_code}")
                total = int(resp.headers.get("Content-Length") or 0)
                with open(tmp, "wb") as fh:
                    for chunk in resp.iter_content(256 * 1024):
                        if cancelled is not None and cancelled():
                            raise YtdlpError("cancelled")
                        if not chunk:
                            continue
                        fh.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
                        if size > MAX_BYTES:
                            raise YtdlpError("download", "too large")
                        if progress is not None:
                            progress(size, total)
        except requests.RequestException as e:
            raise YtdlpError("download", type(e).__name__) from e
        if digest.hexdigest() != want:
            raise YtdlpError("checksum", asset)
        os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)   # this user's alone
        if not version_of(str(tmp), run):
            raise YtdlpError("runs", asset)
        try:
            os.replace(tmp, final)
        except PermissionError as e:
            raise YtdlpError("busy", str(final)) from e
        _mark(base, tag, want)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    log.info("yt-dlp %s installed at %s (%d bytes, the SHA-256 this build names)", tag, final, size)
    return tag


def update(base: str | Path | None = None, *, releases: str = RELEASES,
           pin: Any = None, run: Callable[..., Any] = subprocess.run,
           progress: Callable[[int, int], None] | None = None) -> str | None:
    """The managed copy brought to the release this build names. The new
    tag when it was updated, None when it already was that one (nothing
    asked of the network) or the build names none."""
    named = pinned(pin)
    if named is None:
        return None
    if named[0] == installed_tag(base) and own_copy(base):
        return None
    return install(base, releases=releases, pin=pin, run=run, progress=progress)


def describe(found: Found | None, version: str = "") -> str:
    """For the log: which yt-dlp, never more."""
    if found is None:
        return "none"
    return f"{'managed' if found.managed else 'system'} {version or '?'} ({redact_url(found.path)})"
