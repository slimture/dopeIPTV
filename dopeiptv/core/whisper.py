"""Subtitles made from a file's sound, on this computer: whisper.cpp's
command-line program (``whisper-cli``) and its speech models. No Qt: the
window (ui/mw_whisper.py) runs these on a worker of its own.

**Nothing leaves the computer.** The sound is read by the app's own ffmpeg
into a WAV file of this user's (16 kHz, mono, 16-bit - what whisper reads),
whisper-cli turns it into SRT, and both run here; the only request is the
speech model's download, which the person asks for, from Hugging Face.

**The program.** whisper.cpp's whisper-cli, built from the source
packaging/build-inputs.json pins (packaging/whisper/build.sh) - never a
Python package and never a program downloaded: the bundle's own beside a
frozen build's files (the Flatpak's in /app/bin), else one on the PATH (a
checkout, a distribution's package), else the absolute path
``DOPEIPTV_WHISPER`` names (``program``). Started with an argument list,
never a shell; its paths are the values of their options (``--model``,
``--file``, ``--output-file``), all of them the app's own - the person's
file never reaches its arguments, only ffmpeg's, as ``file:`` + its path
(``extract_args``: ``-protocol_whitelist file``, so no name reads as an
option or another protocol). Run at a low priority (nice 10, Windows'
BELOW_NORMAL, no console window) on about half the cores (``threads_for``),
in its own folder (ggml looks for its processor variants there and in the
folder it starts in). Its output is read a line at a time, every line cut
to ``LINE_MAX`` and no more than ``OUTPUT_MAX`` kept looking at
(``parse_progress``, ``parse_language``, ``parse_segment_end``); what it
says of the words heard is never logged.

**The models** (``MODELS``): multilingual alone - translating into English
needs one -, each named with its file's size and SHA-256, the only bytes
taken. Downloaded only when the person asks (``download_model``): https
alone, the redirects followed by hand and only to Hugging Face's own hosts
(``host_ok``: huggingface.co, its storage on hf.co), never while offline
mode is on, through the app's guarded request path (core/_lazy_requests.py),
streamed into ``<file>.part`` (``O_NOFOLLOW``, 0600) in the app's data
folder's ``whisper/`` (0700, this user's: ``models_dir``), read no further
than the size the table names and put in place only once that size and
SHA-256 are what it holds - else removed. Hashed again before every use
(``model_ok``): one changed since is not used, and removed.

**The result** (``place_srt``): ``<video>.<language>.srt`` beside the file
(``.en.srt`` translated; the language whisper found when it was asked to
find it), never over a file already there (`` (2)``, `` (3)``... added),
written as ``.part`` first; where that folder cannot be written, in the
folder the caller names (the app's subtitles cache) - and it says which.

**Only the person's own files** (``is_local_file``): a file on this
computer by its absolute path - never a stream, an address or a link to a
device. Never for what plays privately: the window asks
core/privacy.playback_private and stops a run as private viewing begins;
the run's work folder (the WAV) is removed when it ends, whatever ended it.
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from .. import VERSION
from .log import log

#: The program's name, and the environment variable that may name one.
NAME = "whisper-cli"
ENV = "DOPEIPTV_WHISPER"
#: Where the Flatpak puts it (packaging/flatpak's whisper-cpp module).
FLATPAK_PROGRAM = "/app/bin/" + NAME

#: Where the models come from: whisper.cpp's own models on Hugging Face.
BASE_URL = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/"
#: How many redirects a download follows (Hugging Face sends one, to its
#: storage).
HOPS = 5
#: A line of the program's output looked at no further than this, and the
#: run's output no further than OUTPUT_MAX in all (the rest is read and let
#: go, so the program never waits on a full pipe).
LINE_MAX = 4096
OUTPUT_MAX = 64 * 1024 * 1024
#: The SRT whisper wrote, read no further than this (a film's is ~100 KB).
SRT_MAX = 32 * 1024 * 1024
#: How long the sound's extraction and a model's check may take at most.
EXTRACT_TIMEOUT_S = 6 * 3600
#: The program's version asked, within this long.
VERSION_TIMEOUT_S = 10
#: Windows' BELOW_NORMAL_PRIORITY_CLASS; the nice value elsewhere.
_BELOW_NORMAL = 0x00004000
NICE = 10

_LANG = re.compile(r"[a-z]{2,3}")


class WhisperError(Exception):
    """A run or a download that could not be done: *code* says why in the
    app's words (ui/mw_whisper.py), *detail* is for the log alone."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code if not detail else f"{code}: {detail}")
        self.code = code
        self.detail = detail


# -- the program ---------------------------------------------------------------------

def _runnable(path: str) -> bool:
    try:
        return os.path.isfile(path) and (sys.platform == "win32" or os.access(path, os.X_OK))
    except OSError:
        return False


def program(frozen: bool | None = None, which: Callable[[str], str | None] | None = None,
            environ: Any = None) -> str | None:
    """``whisper-cli``: a packaged build's own - beside a frozen build's
    files, or the Flatpak's in /app/bin -, else one on the PATH, else the
    absolute path ``DOPEIPTV_WHISPER`` names; None for none (the feature is
    then not offered)."""
    env = os.environ if environ is None else environ
    exe = NAME + (".exe" if sys.platform == "win32" else "")
    if getattr(sys, "frozen", False) if frozen is None else frozen:
        base = getattr(sys, "_MEIPASS", None) or os.path.dirname(sys.executable)
        for cand in (os.path.join(base, exe), os.path.join(os.path.dirname(sys.executable), exe)):
            if _runnable(cand):
                return cand
    if env.get("FLATPAK_ID") and _runnable(FLATPAK_PROGRAM):
        return FLATPAK_PROGRAM
    if which is None:
        from .player_exec import find_program, mac_program

        def which(name: str) -> str | None:
            return find_program(name) or mac_program(name)
    found = which(NAME)
    if found:
        return found
    named = str(env.get(ENV, "") or "")
    if named and os.path.isabs(named) and _runnable(named):
        return named
    return None


def _popen_kwargs(cwd: str | None = None) -> dict[str, Any]:
    from .player_exec import NO_WINDOW
    kw: dict[str, Any] = {"stdin": subprocess.DEVNULL, "cwd": cwd}
    if sys.platform == "win32":
        kw["creationflags"] = NO_WINDOW | _BELOW_NORMAL
    return kw


def _lower(pid: int) -> None:
    """A program just started runs at a low priority (Linux, macOS)."""
    if sys.platform == "win32" or not hasattr(os, "setpriority"):
        return
    try:
        os.setpriority(os.PRIO_PROCESS, pid, NICE)
    except OSError:
        pass


def version_of(path: str, run: Callable[..., Any] = subprocess.run) -> str:
    """What ``whisper-cli --version`` says its version is ("1.9.6"), "" for
    nothing it would say."""
    try:
        out = run([path, "--version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                  timeout=VERSION_TIMEOUT_S, **_popen_kwargs(os.path.dirname(path) or None))
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""
    return parse_version(bytes(getattr(out, "stdout", b"") or b""))


def threads_for(cores: int | None = None) -> int:
    """About half the cores: the computer stays usable while it works."""
    n = os.cpu_count() if cores is None else cores
    return max(1, min(32, int(n or 2) // 2))


# -- the models ----------------------------------------------------------------------

@dataclass(frozen=True)
class Model:
    """One speech model: its *key* (what the settings keep), its *file* on
    Hugging Face, its *size* in bytes and *sha256*, and the i18n key of the
    words it goes by (fast, better, best)."""
    key: str
    file: str
    size: int
    sha256: str
    words: str


#: The models offered, multilingual alone. Each file's size and SHA-256 are
#: Hugging Face's own record of the file - its LFS pointer,
#: huggingface.co/ggerganov/whisper.cpp/raw/main/<file>: "oid sha256:..."
#: and "size ..." - read when the table was written, never a list
#: downloaded beside the model. A newer model is a new line here, with its
#: pointer read again.
MODELS: tuple[Model, ...] = (
    Model("base", "ggml-base.bin", 147951465,
          "60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe", "whisper_model_base"),
    Model("small", "ggml-small.bin", 487601967,
          "1be3a9b2063867b937e64e2ec7483364a79917e157fa98c5d94b5c1fffea987b", "whisper_model_small"),
    Model("large-v3-turbo", "ggml-large-v3-turbo.bin", 1624555275,
          "1fc70f774d38eb169993ac391eea357ef47c88757ef72ee5943879b7e8e2bc69",
          "whisper_model_large"),
)
#: The model chosen until the person picks another.
DEFAULT_MODEL = "small"
#: The setting naming the model to use (this computer's: never synced or in
#: a backup - core/sync.py, core/backup.py).
MODEL_KEY = "whisper_model"


def well_formed(model: Any) -> bool:
    """A table entry the app may download: a multilingual ggml model's file
    name, a size, a SHA-256."""
    return (isinstance(model, Model)
            and re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,40}", model.key or "") is not None
            and re.fullmatch(r"ggml-[a-z0-9.-]{1,40}\.bin", model.file or "") is not None
            and ".en." not in model.file and not model.file.endswith(".en.bin")
            and isinstance(model.size, int) and 1 << 20 <= model.size <= 4 << 30
            and re.fullmatch(r"[0-9a-f]{64}", model.sha256 or "") is not None)


def models(table: tuple[Model, ...] | None = None) -> tuple[Model, ...]:
    """The table's models the app may download (``well_formed``)."""
    return tuple(m for m in (MODELS if table is None else table) if well_formed(m))


def model_by_key(key: Any, table: tuple[Model, ...] | None = None) -> Model | None:
    return next((m for m in models(table) if m.key == str(key or "")), None)


def models_dir(base: str | Path | None = None) -> Path:
    """The models' folder: the app's data folder's ``whisper/``."""
    if base is not None:
        return Path(base)
    from .app_folders import data
    return data() / "whisper"


def ensure_private(folder: Path) -> Path:
    """*folder* made (0700) and checked: a folder, no link, this user's -
    WhisperError("folder") otherwise."""
    try:
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        st = os.lstat(folder)
    except OSError as e:
        raise WhisperError("folder", str(e)) from e
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise WhisperError("folder", "not a folder")
    getuid = getattr(os, "getuid", None)
    if getuid is not None and st.st_uid != getuid():
        raise WhisperError("folder", "another account's")
    if os.name == "posix" and st.st_mode & 0o077:
        try:
            os.chmod(folder, 0o700)
        except OSError as e:
            raise WhisperError("folder", str(e)) from e
    return folder


def model_path(model: Model, base: str | Path | None = None) -> Path:
    return models_dir(base) / model.file


def _open_read(path: Path) -> int:
    return os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))


def sha256_of(path: Path, cancelled: Callable[[], bool] | None = None,
              most: int | None = None) -> tuple[str, int]:
    """(SHA-256, size) of the regular file *path*, read through no link and
    no further than *most* bytes past which it is not what is wanted."""
    fd = _open_read(path)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("not a file")
        digest = hashlib.sha256()
        size = 0
        while True:
            if cancelled is not None and cancelled():
                raise WhisperError("cancelled")
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                break
            size += len(chunk)
            if most is not None and size > most:
                break
            digest.update(chunk)
        return digest.hexdigest(), size
    finally:
        os.close(fd)


def on_disk(base: str | Path | None = None,
            table: tuple[Model, ...] | None = None) -> list[tuple[Model, int]]:
    """The models there are files of (and their size on the disk), without
    reading them - for Settings. Whether one is whole is ``model_ok``'s to
    say, right before it is used."""
    out = []
    for m in models(table):
        try:
            st = os.lstat(model_path(m, base))
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode):
            out.append((m, st.st_size))
    return out


def model_ok(model: Model, base: str | Path | None = None,
             cancelled: Callable[[], bool] | None = None) -> bool:
    """Whether the downloaded *model* is still the file its SHA-256 names -
    hashed every time it is asked, which is right before every use. One
    changed since is not used: removed, and said in the log."""
    path = model_path(model, base)
    try:
        if os.lstat(path).st_size != model.size:
            raise ValueError("size")
        digest, size = sha256_of(path, cancelled, most=model.size)
        if size != model.size or digest != model.sha256:
            raise ValueError("checksum")
        return True
    except FileNotFoundError:
        return False
    except (OSError, ValueError) as e:
        log.warning("whisper: the %s model no longer matches its checksum (%s) - not used",
                    model.key, e)
        remove_model(model, base)
        return False


def remove_model(model: Model, base: str | Path | None = None) -> None:
    for path in (model_path(model, base), models_dir(base) / (model.file + ".part")):
        try:
            os.remove(path)
        except OSError:
            pass


# -- the download --------------------------------------------------------------------

def host_ok(url: str) -> bool:
    """An address a model is fetched from: https on Hugging Face's own
    hosts alone - huggingface.co and its storage under hf.co."""
    try:
        parts = urlsplit(str(url or ""))
        host = (parts.hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    if parts.scheme != "https" or not host or parts.username or parts.password:
        return False
    return (host == "huggingface.co" or host.endswith(".huggingface.co")
            or host == "hf.co" or host.endswith(".hf.co"))


def _get(url: str, get: Callable[..., Any] | None = None, **kw: Any) -> Any:
    """GET *url* with its redirects followed by hand (selfupdate._get_https's
    way): each hop https and on Hugging Face's own hosts (``host_ok``), only
    the app's name and version with each."""
    if get is None:
        from ._lazy_requests import requests
        get = requests.get
    headers = {"User-Agent": f"dopeIPTV/{VERSION}"}
    for _ in range(HOPS + 1):
        if not str(url).startswith("https://"):
            raise WhisperError("not_https", "")
        if not host_ok(url):
            raise WhisperError("host", urlsplit(url).hostname or "")
        r = get(url, allow_redirects=False, headers=dict(headers), **kw)
        if not getattr(r, "is_redirect", False):
            return r
        nxt = urljoin(url, r.headers.get("Location") or "")
        r.close()
        url = nxt
    raise WhisperError("download", "too many redirects")


def download_model(model: Model, base: str | Path | None = None, *,
                   get: Callable[..., Any] | None = None,
                   progress: Callable[[int, int], None] | None = None,
                   cancelled: Callable[[], bool] | None = None,
                   base_url: str = BASE_URL) -> Path:
    """*model* downloaded into the models' folder, the person having asked:
    never while offline mode is on, its bytes taken only to the size the
    table names, put in place only once that size and SHA-256 are what came
    - else the ``.part`` removed and WhisperError("checksum")."""
    from . import offline
    if not well_formed(model):
        raise WhisperError("model", "not one the app knows")
    if offline.on():
        raise WhisperError("offline")
    folder = ensure_private(models_dir(base))
    try:
        if shutil.disk_usage(folder).free < model.size + (64 << 20):
            raise WhisperError("disk")
    except OSError:
        pass
    final = folder / model.file
    part = folder / (model.file + ".part")
    try:
        os.remove(part)
    except OSError:
        pass
    flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_BINARY", 0))
    digest = hashlib.sha256()
    size = 0
    ok = False
    try:
        from ._lazy_requests import requests as _rq
        try:
            fd = os.open(part, flags, 0o600)
        except OSError as e:
            raise WhisperError("write", str(e)) from e
        with os.fdopen(fd, "wb") as fh:
            try:
                with _get(base_url + model.file, get=get, stream=True, timeout=30) as resp:
                    if resp.status_code != 200:
                        raise WhisperError("download", f"HTTP {resp.status_code}")
                    try:
                        told = int(resp.headers.get("Content-Length") or 0)
                    except (TypeError, ValueError):
                        told = 0
                    if told and told != model.size:
                        raise WhisperError("checksum", f"{told} bytes offered")
                    for chunk in resp.iter_content(1 << 20):
                        if cancelled is not None and cancelled():
                            raise WhisperError("cancelled")
                        if not chunk:
                            continue
                        size += len(chunk)
                        if size > model.size:
                            raise WhisperError("checksum", "larger than its size")
                        fh.write(chunk)
                        digest.update(chunk)
                        if progress is not None:
                            progress(size, model.size)
            except _rq.RequestException as e:
                raise WhisperError("download", type(e).__name__) from e
        if size != model.size or digest.hexdigest() != model.sha256:
            raise WhisperError("checksum", model.file)
        os.replace(part, final)
        ok = True
    finally:
        if not ok:
            try:
                os.remove(part)
            except OSError:
                pass
    log.info("whisper: the %s model downloaded (%d bytes, the SHA-256 this build names)",
             model.key, size)
    return final


# -- the commands --------------------------------------------------------------------

def looks_local(path: Any) -> bool:
    """Whether *path* is written as a file of this computer: an absolute
    path - never an address (a scheme), a network share's path or one a
    program could read as an option. Nothing read from the disk."""
    text = str(path or "")
    if not text or len(text) > 4096 or "\x00" in text or "\n" in text or "\r" in text:
        return False
    if text.startswith(("\\\\", "//", "-")):
        return False                    # a network share's path
    if re.match(r"[A-Za-z][A-Za-z0-9+.-]+:", text):
        return False                    # an address, not a drive's path
    return os.path.isabs(text)


def is_local_file(path: Any) -> bool:
    """A regular file of this computer by its absolute path (``looks_local``)."""
    if not looks_local(path):
        return False
    try:
        return stat.S_ISREG(os.stat(str(path)).st_mode)
    except (OSError, ValueError):
        return False


def extract_args(ffmpeg: str, video: str, wav: str) -> list[str]:
    """ffmpeg's command reading *video*'s first sound into *wav* as whisper
    reads it: 16 kHz, mono, 16-bit. The file alone read (``file:`` before
    its path, no other protocol), nothing but that sound written."""
    return [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
            "-protocol_whitelist", "file", "-i", "file:" + video,
            "-map", "0:a:0", "-vn", "-sn", "-dn",
            "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-f", "wav", "file:" + wav]


def language_ok(language: Any) -> bool:
    """A language whisper is asked for: "auto", or a two- or three-letter
    code (whisper's own)."""
    text = str(language or "")
    return text == "auto" or _LANG.fullmatch(text) is not None


def whisper_args(program: str, model: str, wav: str, out_base: str, *,
                 language: str = "auto", translate: bool = False,
                 threads: int | None = None) -> list[str]:
    """whisper-cli's command: *wav* into ``<out_base>.srt`` with *model*,
    the spoken *language* (or "auto"), into English with *translate*. Every
    path the value of its option, so none reads as one."""
    if not language_ok(language):
        raise WhisperError("language", "")
    cmd = [program, "--model", model, "--language", language,
           "--threads", str(threads_for() if threads is None else max(1, int(threads))),
           "--output-srt", "--output-file", out_base, "--print-progress"]
    if translate:
        cmd.append("--translate")
    cmd += ["--file", wav]
    return cmd


# -- what the program says -----------------------------------------------------------

_PROGRESS = re.compile(r"progress[ \t]{0,8}=[ \t]{0,8}(\d{1,3})[ \t]{0,8}%")
_DETECTED = re.compile(r"auto-detected language:[ \t]{0,8}([a-z]{2,3})\b")
_SEGMENT = re.compile(r"\[(\d{1,3}):(\d{2}):(\d{2})[.,](\d{3})[ \t]{0,8}-->[ \t]{0,8}"
                      r"(\d{1,3}):(\d{2}):(\d{2})[.,](\d{3})\]")


def _line(text: Any) -> str:
    if isinstance(text, bytes):
        text = text[:LINE_MAX].decode("utf-8", "replace")
    return str(text or "")[:LINE_MAX]


def parse_version(text: Any) -> str:
    """The version ``--version`` says ("whisper.cpp version: 1.9.6" ->
    "1.9.6"), "" for none."""
    m = re.search(r"version:[ \t]{0,8}v?(\d{1,4}(?:\.\d{1,4}){1,3})", _line(text))
    return m.group(1) if m else ""


def parse_progress(line: Any) -> int | None:
    """The percent a progress line says (0-100), None for any other line."""
    m = _PROGRESS.search(_line(line))
    if not m:
        return None
    n = int(m.group(1))
    return n if 0 <= n <= 100 else None


def parse_language(line: Any) -> str | None:
    """The language whisper found by itself ("sv"), None for any other line."""
    m = _DETECTED.search(_line(line))
    return m.group(1) if m else None


def parse_segment_end(line: Any) -> float | None:
    """Where a line of words whisper printed ends, in seconds into the
    sound ("[00:01:02.000 --> 00:01:05.500]  ..." -> 65.5); None for any
    other line. Only the times are read, never the words."""
    m = _SEGMENT.match(_line(line))
    if not m:
        return None
    h, mi, s, ms = (int(m.group(i)) for i in (5, 6, 7, 8))
    if mi > 59 or s > 59:
        return None
    return h * 3600 + mi * 60 + s + ms / 1000.0


# -- the result ----------------------------------------------------------------------

def srt_name(video: str, language: str, translate: bool = False, n: int = 1) -> str:
    """``<video's name>.<language>.srt`` (``.en.srt`` translated), with
    `` (n)`` for the n-th."""
    stem = os.path.splitext(os.path.basename(video))[0] or "subtitles"
    lang = "en" if translate else (language if _LANG.fullmatch(language or "") else "und")
    return f"{stem}.{lang}.srt" if n <= 1 else f"{stem}.{lang} ({n}).srt"


def _write_new(folder: str, video: str, language: str, translate: bool, data: bytes) -> str:
    """*data* as a new file in *folder* - never over one there: written as
    ``.part`` first, then given the first free name."""
    part = os.path.join(folder, f".{secrets.token_hex(6)}.srt.part")
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_BINARY", 0), 0o644)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        for n in range(1, 1000):
            target = os.path.join(folder, srt_name(video, language, translate, n))
            try:
                os.link(part, target)        # fails on a name already taken
                return target
            except FileExistsError:
                continue
            except OSError:
                # A drive with no hard links (FAT, a share): the name looked
                # at, then taken - the moment between is the person's own
                # folder's, and Windows' rename never replaces.
                if os.path.lexists(target):
                    continue
                os.rename(part, target)
                return target
        raise OSError("no free name")
    finally:
        try:
            os.remove(part)
        except OSError:
            pass


def place_srt(srt: str, video: str, language: str, translate: bool,
              fallback: str | None) -> tuple[str, bool]:
    """The SRT whisper wrote put beside *video* - or, that folder not
    writable, in *fallback* -: (its path, whether beside the video)."""
    try:
        fd = _open_read(Path(srt))
        try:
            data = os.read(fd, SRT_MAX + 1)
        finally:
            os.close(fd)
    except OSError as e:
        raise WhisperError("whisper", f"no subtitle written ({e})") from e
    if len(data) > SRT_MAX:
        raise WhisperError("whisper", "the subtitle is too large")
    try:
        return _write_new(os.path.dirname(video), video, language, translate, data), True
    except OSError as e:
        log.info("whisper: the video's folder cannot be written (%s) - the subtitle "
                 "goes to the app's cache", e.strerror or e)
    if not fallback:
        raise WhisperError("write", "no folder")
    try:
        os.makedirs(fallback, exist_ok=True)
        return _write_new(fallback, video, language, translate, data), False
    except OSError as e:
        raise WhisperError("write", str(e)) from e


# -- a run ---------------------------------------------------------------------------

#: The stages a run reports: the model checked, the sound read, the words.
CHECK, SOUND, WORDS = "check", "sound", "words"


@dataclass
class Result:
    path: str
    language: str
    beside: bool


def sweep_work(work_base: str) -> None:
    """What an earlier run left in the work folder (a crash's WAV) gone:
    one run at a time, so every run's folder there is a finished one."""
    try:
        names = os.listdir(work_base)
    except OSError:
        return
    for name in names:
        if name.startswith("run-"):
            shutil.rmtree(os.path.join(work_base, name), ignore_errors=True)


class Run:
    """One file's subtitles made: ``start`` on a worker, ``cancel`` from any
    thread (the program running ends at once). *progress(stage, percent,
    seconds_left)*: percent and seconds None where they are not known."""

    def __init__(self, *, video: str, program: str, ffmpeg: str, model: Model,
                 language: str = "auto", translate: bool = False,
                 work_base: str, fallback: str | None,
                 models_base: str | Path | None = None,
                 progress: Callable[[str, int | None, float | None], None] | None = None,
                 threads: int | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.video, self.program, self.ffmpeg, self.model = video, program, ffmpeg, model
        self.language, self.translate = language, translate
        self.work_base, self.fallback, self.models_base = work_base, fallback, models_base
        self.progress = progress
        self.threads = threads
        self._clock = clock
        self._cancelled = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()

    def cancel(self) -> None:
        self._cancelled.set()
        with self._lock:
            proc = self._proc
        if proc is not None:
            try:
                proc.kill()
            except OSError:
                pass

    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    def _say(self, stage: str, percent: int | None = None, left: float | None = None) -> None:
        if self.progress is not None:
            self.progress(stage, percent, left)

    def _check(self) -> None:
        if self.cancelled():
            raise WhisperError("cancelled")

    def start(self) -> Result:
        """The whole run, on the caller's thread (a worker): the model
        checked, the sound read, the words made, the SRT put in place. Its
        work folder gone whatever ended it."""
        if not is_local_file(self.video):
            raise WhisperError("not_local")
        if not language_ok(self.language):
            raise WhisperError("language")
        self._say(CHECK)
        if not model_ok(self.model, self.models_base, self.cancelled):
            self._check()
            raise WhisperError("no_model")
        self._check()
        base = ensure_private(Path(self.work_base))
        sweep_work(str(base))
        work = tempfile.mkdtemp(prefix="run-", dir=str(base))
        try:
            wav = os.path.join(work, "sound.wav")
            # Made this user's alone before ffmpeg writes into it (-y keeps
            # its mode), in a folder no other account may enter.
            os.close(os.open(wav, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                             | getattr(os, "O_NOFOLLOW", 0), 0o600))
            self._say(SOUND)
            self._extract(wav)
            self._check()
            length = max(0.0, (os.path.getsize(wav) - 44) / 32000.0)
            out_base = os.path.join(work, "subtitles")
            found = self._words(wav, out_base, length)
            self._check()
            language = "en" if self.translate else (
                self.language if self.language != "auto" else (found or "und"))
            path, beside = place_srt(out_base + ".srt", self.video, language,
                                     self.translate, self.fallback)
            return Result(path, language, beside)
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def _spawn(self, cmd: list[str], cwd: str | None) -> subprocess.Popen:
        with self._lock:
            self._check()
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        **_popen_kwargs(cwd))
            except OSError as e:
                raise WhisperError("start", str(e)) from e
            self._proc = proc
        _lower(proc.pid)
        return proc

    def _drain(self, proc: subprocess.Popen, each: Callable[[str], None] | None) -> None:
        """Every line *proc* writes read (each cut to LINE_MAX), the first
        OUTPUT_MAX bytes handed to *each*, the rest let go."""
        assert proc.stdout is not None
        seen = 0
        while True:
            raw = proc.stdout.readline(LINE_MAX)
            if not raw:
                break
            seen += len(raw)
            if each is not None and seen <= OUTPUT_MAX:
                each(raw.decode("utf-8", "replace"))

    def _finish(self, proc: subprocess.Popen, timeout: float) -> int:
        try:
            return proc.wait(timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(10)
            raise WhisperError("timeout") from None
        finally:
            with self._lock:
                self._proc = None

    def _extract(self, wav: str) -> None:
        said: list[str] = []
        proc = self._spawn(extract_args(self.ffmpeg, self.video, wav), os.path.dirname(wav))
        self._drain(proc, lambda line: said.append(line) if len(said) < 20 else None)
        code = self._finish(proc, EXTRACT_TIMEOUT_S)
        self._check()
        if code != 0 or not os.path.isfile(wav) or os.path.getsize(wav) <= 44:
            text = " ".join(s.strip() for s in said)[-300:]
            if "matches no streams" in text or "does not contain any stream" in text:
                raise WhisperError("no_sound")
            raise WhisperError("extract", f"ffmpeg ended with {code}")

    def _words(self, wav: str, out_base: str, length: float) -> str | None:
        found: list[str] = []
        began = self._clock()
        state = {"percent": 0}

        def each(line: str) -> None:
            lang = parse_language(line)
            if lang and not found:
                found.append(lang)
            p = parse_progress(line)
            end = parse_segment_end(line)
            if p is None and end is not None and length > 0:
                p = int(min(99, end * 100 / length))
            if p is None or p <= state["percent"]:
                return
            state["percent"] = p
            spent = self._clock() - began
            left = spent * (100 - p) / p if p >= 3 else None
            self._say(WORDS, p, left)

        self._say(WORDS, 0, None)
        cmd = whisper_args(self.program, str(model_path(self.model, self.models_base)), wav,
                           out_base, language=self.language, translate=self.translate,
                           threads=self.threads)
        proc = self._spawn(cmd, os.path.dirname(self.program) or None)
        self._drain(proc, each)
        code = self._finish(proc, 48 * 3600)
        self._check()
        if code != 0 or not os.path.isfile(out_base + ".srt"):
            raise WhisperError("whisper", f"whisper-cli ended with {code}")
        return found[0] if found else None
