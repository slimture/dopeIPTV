"""yt-dlp: what lets the player open YouTube Live, Twitch and sites like
them. mpv's ytdl hook runs it for such an address; where the libmpv has no
hook (the Flatpak's is built without Lua) the app runs it itself and hands
the player the stream it names (``resolve``).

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
  with - looked at right before every run, mpv's own runs through the
  hook's wrapper too. YouTube changes often: where the named release is too old, the
  system's yt-dlp (kept up to date by its package manager) is the way.

It is never in the app's own packages. The managed copy can be turned off
(``ytdlp_managed``): then only the system's is used and nothing is
downloaded. Requests name the app (``dopeIPTV/<version>``), nothing else.

No Qt: the window runs these on a worker thread.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shlex
import shutil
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
from . import ytdlp_pin
from .log import log, redact_url
from .xdg import BUNDLE_VARS, system_env

RELEASES = "https://github.com/yt-dlp/yt-dlp/releases"
SUMS = "SHA2-256SUMS"
#: Settings: the app-managed copy on (the default), and when it was last
#: compared with the newest release (seconds since the epoch).
SETTING_MANAGED = "ytdlp_managed"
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
_WRAPPER = "yt-dlp-run"
#: The format the app asks for when it resolves an address itself: picture
#: and sound in one stream (a live stream's HLS always is).
FORMAT = ("best[vcodec!=none][acodec!=none][height<=1080]"
          "/best[vcodec!=none][acodec!=none]/best")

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
    (offline mode is on: not run)."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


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


def mpv_address(url: str) -> str:
    """The address as mpv's ytdl hook takes it straight away (instead of
    trying the web page as a stream first)."""
    return url if url.startswith("ytdl://") else "ytdl://" + url


# -- where it is ---------------------------------------------------------------------

def data_dir() -> Path:
    """The app's own data folder: ~/.local/share/dopeiptv (XDG_DATA_HOME),
    ~/Library/Application Support/dopeIPTV, %LOCALAPPDATA%\\dopeiptv."""
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")) / "dopeiptv"
    if sys.platform == "darwin":
        return Path(os.path.expanduser("~/Library/Application Support/dopeIPTV"))
    return Path(os.environ.get("XDG_DATA_HOME")
                or os.path.expanduser("~/.local/share")) / "dopeiptv"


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
    lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
    for ln in reversed(lines):
        if ln.startswith("ERROR:"):
            return ln[6:].strip()[:300]
    return lines[-1][:300] if lines else ""


#: The most yt-dlp may answer ``resolve`` with, read as it comes: a page's
#: answer is a few hundred kilobytes; past this the program is stopped and
#: the answer refused (AGENTS.md rule 5; an outside review of 1.7.1).
OUTPUT_MAX = 16 * 1024 * 1024
#: What is kept of what yt-dlp says on stderr: its last words, its error.
_ERR_KEEP = 64 * 1024


class TooLarge(subprocess.SubprocessError):
    """yt-dlp answered with more than ``OUTPUT_MAX``: stopped, not read."""


def capped_run(cmd: list[str], timeout: float, cap: int = OUTPUT_MAX,
               **kw: Any) -> subprocess.CompletedProcess:
    """``subprocess.run`` as ``resolve`` asks it, its output read no further
    than *cap* bytes - past it the program is killed and ``TooLarge``
    raised - and of stderr only the last ``_ERR_KEEP``. *kw* as
    ``_run_kwargs`` gives them (capture_output, text: what this does)."""
    kw.pop("capture_output", None)
    text = bool(kw.pop("text", False))
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw)
    out, err = bytearray(), bytearray()
    over = threading.Event()

    def take_out() -> None:
        assert proc.stdout is not None
        while chunk := proc.stdout.read(65536):
            if len(out) + len(chunk) > cap:
                over.set()
                proc.kill()
                return
            out.extend(chunk)

    def take_err() -> None:
        assert proc.stderr is not None
        while chunk := proc.stderr.read(65536):
            err.extend(chunk)
            if len(err) > _ERR_KEEP:
                del err[:len(err) - _ERR_KEEP]

    readers = [threading.Thread(target=f, daemon=True) for f in (take_out, take_err)]
    for t in readers:
        t.start()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise
    finally:
        for t in readers:
            t.join(5)
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None:
                pipe.close()
    if over.is_set():
        raise TooLarge(f"more than {cap} bytes")
    if text:
        return subprocess.CompletedProcess(cmd, proc.returncode, out.decode("utf-8", "replace"),
                                           err.decode("utf-8", "replace"))
    return subprocess.CompletedProcess(cmd, proc.returncode, bytes(out), bytes(err))


def resolve(path: str, url: str, run: Callable[..., Any] = capped_run,
            timeout: float = 60.0) -> dict[str, Any]:
    """Ask yt-dlp for the stream behind *url* (one stream with picture and
    sound): {"url", "title", "live", "headers"}. For a libmpv without the
    ytdl hook. The app's own copy is hashed against its mark first; while
    offline mode refuses *url* nothing runs - yt-dlp goes to the page itself."""
    from . import offline
    if offline.refusal(url):
        raise YtdlpError("offline", "offline mode")
    if not _may_run(path):
        raise YtdlpError("checksum", "the app's copy changed since it was checked")
    cmd = [path, "-J", "--no-playlist", "--no-warnings", "-f", FORMAT, "--", url]
    try:
        done = run(cmd, timeout=timeout, **_run_kwargs())
    except subprocess.TimeoutExpired as e:
        raise YtdlpError("failed", "timeout") from e
    except TooLarge as e:
        raise YtdlpError("failed", "an answer too large") from e
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        raise YtdlpError("missing", type(e).__name__) from e
    if getattr(done, "returncode", 1) != 0:
        raise YtdlpError("failed", _last_error(getattr(done, "stderr", "")))
    try:
        info = json.loads(getattr(done, "stdout", "") or "")
    except ValueError as e:
        raise YtdlpError("failed", "no answer") from e
    if not isinstance(info, dict):
        raise YtdlpError("failed", "no answer")
    stream = str(info.get("url") or "")
    if not stream.lower().startswith(("http://", "https://")):
        raise YtdlpError("failed", "no single stream")
    headers = info.get("http_headers")
    title = " ".join(str(info.get("title") or "").split())
    who = " ".join(str(info.get("uploader") or info.get("channel") or "").split())
    if who and title and who.casefold() not in title.casefold():
        title = f"{who} - {title}"
    return {"url": stream, "title": (title or who)[:200],
            "live": bool(info.get("is_live")),
            "headers": {str(k): str(v) for k, v in headers.items()}
            if isinstance(headers, dict) else {}}


#: What a wrapper may hash the app's copy with, the first this system has:
#: each prints the SHA-256 of what it reads first on its line.
_HASHERS = (("sha256sum",), ("shasum", "-a", "256"), ("openssl", "dgst", "-sha256", "-r"))
_HASHER: dict[str, list[str] | None] = {}


def _hasher(env: dict[str, str]) -> list[str] | None:
    """A program of this system's that prints the SHA-256 of what it reads
    - tried once on nothing, its answer checked, before it is trusted; None
    where there is none (kept per PATH for the run)."""
    where = env.get("PATH") or os.defpath
    if where in _HASHER:
        return _HASHER[where]
    found: list[str] | None = None
    empty = hashlib.sha256(b"").hexdigest()
    for cmd in _HASHERS:
        exe = shutil.which(cmd[0], path=where)
        if not exe:
            continue
        try:
            done = subprocess.run([exe, *cmd[1:]], input=b"", capture_output=True,
                                  timeout=10, env=env)
        except (OSError, subprocess.SubprocessError, ValueError):
            continue
        said = done.stdout.decode("ascii", "replace").split()
        if done.returncode == 0 and said and said[0].lower() == empty:
            found = [exe, *cmd[1:]]
            break
    if found is None:
        log.info("yt-dlp: nothing here hashes the app's copy before mpv runs it - "
                 "it is hashed before each page the app opens")
    _HASHER[where] = found
    return found


def wrapper_text(real: str, env: dict[str, str] | None,
                 check: tuple[list[str], str] | None = None) -> str:
    """A shell script that runs *real*: with the system's library paths, not
    the app bundle's (a frozen build's LD_LIBRARY_PATH and the like, which
    mpv's ytdl hook would otherwise pass on) where *env* is given - what to
    give them, a variable missing from it unset; and with *check* (a
    hashing program, the SHA-256 the app's copy has) only once its bytes
    hash to it: mpv runs it whenever it likes, so the hash is taken before
    every one of those runs too."""
    lines = ["#!/bin/sh",
             "# Written by dopeIPTV: yt-dlp without the app bundle's library paths."]
    for var in BUNDLE_VARS if env is not None else ():
        if env is not None and var in env:
            lines.append(f"{var}={shlex.quote(env[var])}; export {var}")
        else:
            lines.append(f"unset {var}")
    if check is not None:
        hasher, sha = check
        lines += ["# The app's own copy runs only while its bytes are those it checked.",
                  f"got=$({shlex.join(hasher)} < {shlex.quote(real)}) || got=",
                  'case "$got" in',
                  f"  {sha.lower()}*) ;;",
                  '  *) echo "ERROR: dopeIPTV: the app\'s copy of yt-dlp no longer matches its'
                  ' checksum - not run" >&2; exit 1 ;;',
                  "esac"]
    lines.append(f'exec {shlex.quote(real)} "$@"')
    return "\n".join(lines) + "\n"


def _hook_check(found: Found, env: dict[str, str]) -> tuple[list[str], str] | None:
    """For the app's own copy on Linux and macOS: the hashing program and
    the SHA-256 its mark keeps, for the wrapper to look at before each of
    mpv's runs; None for the system's, or where the system has no program
    to hash with (then it is hashed before each page the app opens)."""
    if not found.managed or sys.platform == "win32":
        return None
    mark = _marked(Path(found.path).parent)
    if mark is None:
        return None
    hasher = _hasher(env)
    return (hasher, mark[1]) if hasher is not None else None


def hook_path(found: Found, base: str | Path | None = None,
              frozen: bool | None = None) -> str:
    """What mpv's ytdl hook should run: yt-dlp itself, or - on Linux and
    macOS, in a frozen build or for the app's own copy - a small script
    that clears the bundle's library paths first, and runs the app's copy
    only while it still hashes to its mark."""
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if sys.platform == "win32":
        return found.path
    env = system_env()
    check = _hook_check(found, env)
    if not frozen and check is None:
        return found.path
    folder = managed_dir(base)
    target = folder / _WRAPPER
    text = wrapper_text(found.path, env if frozen else None, check)
    try:
        if not (target.is_file() and target.read_text(encoding="utf-8") == text):
            folder.mkdir(parents=True, exist_ok=True)
            tmp = folder / (_WRAPPER + ".new")
            tmp.write_text(text, encoding="utf-8")
            os.chmod(tmp, 0o700)            # this user's to run, no one else's
            os.replace(tmp, target)
    except OSError as e:
        log.info("yt-dlp: no wrapper script (%s) - using it directly", e)
        return found.path
    return str(target)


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
