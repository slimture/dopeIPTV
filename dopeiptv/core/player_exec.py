"""The app's own player for ``core`` to record with, which addresses it may be
handed, and where the programs the app starts are. In ``core`` because both
the recording manager (``core``) and the players (``media``) need it, and
neither layer should reach up into the other.
"""

from __future__ import annotations

import os
import shutil
import stat
import sys
from collections.abc import Callable
from typing import Any

#: The class of the app's own player core (media/dope_core.MPV), given by the
#: start (app.py, headless.py): ``core`` records with it (own_recorder.py)
#: and never reaches up for it. None: there is none, and nothing records.
own_core: Callable[[], Any] | None = None


def own_records() -> bool:
    """Whether the app's own player is here and can record."""
    try:
        return bool(own_core is not None and own_core().records)
    except Exception:
        return False


#: Popen creationflags for a console program started from the app. A windowed
#: Windows build has no console of its own, so Windows gave each one a
#: console window. CREATE_NO_WINDOW; 0 everywhere else, where Popen accepts
#: nothing but 0.
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


#: What a stream's address starts with, for what is handed one to fetch (the
#: recorder, a player). Not on it, on purpose: what
#: reads this computer's own files and sockets by another name (concat:,
#: subfile:, fd:, pipe:, unix:, cache:, async:) and gopher:, which sends
#: whatever the address says to any port. A playlist's line is whatever its
#: author wrote.
STREAM_SCHEMES = frozenset({
    "http", "https", "rtsp", "rtsps", "rtp", "srtp", "udp", "udplite",
    "rtmp", "rtmpe", "rtmps", "rtmpt", "rtmpte", "rtmpts",
    "mms", "mmsh", "mmst", "srt", "rist", "ftp"})
_SCHEME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789+-.")
#: A query's words that name what opens an account: a password, a key, a
#: token (srt's passphrase, an rtmp server's token...).
LOGIN_WORDS = frozenset((
    "user", "username", "login", "pass", "password", "passwd", "pwd", "passphrase",
    "token", "auth", "key", "secret", "sig", "signature", "apikey", "api_key",
    "access_token", "session", "sessionid"))


def address_scheme(address: str) -> str:
    """What ffmpeg would read *address* with, as ffmpeg itself decides it
    (libavformat's url_find_protocol): the word before the first colon, in
    lower case - "" for a file's own path, a Windows drive's too."""
    text = str(address or "")
    n = 0
    while n < len(text) and text[n] in _SCHEME_CHARS:
        n += 1
    if text.startswith("subfile,") and ":" in text[n + 1:]:
        return "subfile"
    if n == 0 or n >= len(text) or text[n] != ":":
        return ""
    if n == 1:
        return ""                       # C:\Films\a.ts
    return text[:n].lower()


def is_local_file(address: str) -> bool:
    """A file's own path, or a file:// address of one."""
    return address_scheme(address) in ("", "file")


def fetchable(address: str) -> bool:
    """Whether *address* may be handed to a program that fetches or plays
    it: a stream's address (STREAM_SCHEMES) or a file's own path - never
    what starts with a dash, which a program reads as one of its options
    (the app's own paths are whole ones, from a root or a drive)."""
    text = str(address or "").strip()
    if not text or text.startswith("-") or "\x00" in text:
        return False
    scheme = address_scheme(text)
    return scheme in STREAM_SCHEMES or scheme in ("", "file")


def carries_login(address: str) -> bool:
    """Whether *address* holds what opens an account: a login before its
    host (user:password@), or a query word for a password, a key or a token
    (LOGIN_WORDS). An Xtream login in an http path is not seen here."""
    from urllib.parse import parse_qsl, urlsplit
    try:
        parts = urlsplit(str(address or ""))
        netloc = parts.netloc
    except ValueError:
        return True
    if "@" in netloc and netloc.rpartition("@")[0]:
        return True
    words = {k.strip().lower() for k, _v in parse_qsl(parts.query, keep_blank_values=True)}
    return bool(words & LOGIN_WORDS)


def system_program(*parts: str) -> str:
    """A program of Windows' own by its full path under System32
    (%SystemRoot%\\System32\\ipconfig.exe): a bare name is looked for in
    the app's folder and the current one before the system's, where a file
    of the same name would be started instead."""
    import ntpath
    base = os.environ.get("SystemRoot") or os.environ.get("windir") or "C:\\Windows"
    return ntpath.join(base, "System32", *parts)


#: What a program on Windows' PATH may be: a program, never a batch file
#: (cmd.exe reads its arguments again - a stream's address among them).
_WIN_PROGRAM = (".exe", ".com")


def find_program(name: str) -> str | None:
    """shutil.which - but on Windows never the current folder, which it (and
    Windows itself, for a bare name) searches first: a folder the person
    opened a file from could hold a program of that name. Only the PATH's
    own folders, whole paths, and only a program found there."""
    if sys.platform != "win32":
        return shutil.which(name)
    exts = ("",) if name.lower().endswith(_WIN_PROGRAM) else _WIN_PROGRAM
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        folder = folder.strip().strip('"')
        if not folder or not os.path.isabs(folder):
            continue                    # "." or a relative one: the current folder's
        for ext in exts:
            path = os.path.join(folder, name + ext)
            if os.path.isfile(path):
                return path
    return None


#: Where Homebrew (Apple silicon's, Intel's) and MacPorts put their programs
#: on a Mac: not on the PATH of a program started from the Dock, launchd or
#: a shell that never read Homebrew's profile lines.
MAC_FOLDERS = ("/opt/homebrew/bin", "/usr/local/bin", "/opt/local/bin")


#: macOS's admin group (gid 80). Homebrew's installer makes its prefix
#: writable by it (``ug=rwx``, group admin: /opt/homebrew, Intel's
#: /usr/local), and its members may become root with sudo anyway - what
#: they could write there is nothing they could not run as root already.
MAC_ADMIN_GID = 80


def _kept_safe(st: os.stat_result, admin_gid: int | None = None) -> bool:
    """Owned by this user or root, no other account may write it - its
    group neither, unless that group is *admin_gid* (macOS's admin)."""
    if st.st_uid not in (0, os.getuid()) or st.st_mode & 0o002:
        return False
    return not st.st_mode & 0o020 or (admin_gid is not None and st.st_gid == admin_gid)


def mac_program(name: str, folders: tuple[str, ...] | None = None,
                platform: str | None = None) -> str | None:
    """On macOS, *name* in one of *folders* (MAC_FOLDERS: Homebrew's, MacPorts') after the
    PATH found none - only where the folder and the file (Homebrew's bin
    holds a link into its Cellar: the file it leads to) are owned by this
    user or root, other accounts may not write them, and nor may their
    group unless it is admin (MAC_ADMIN_GID: Homebrew's prefix is its; its
    members may sudo): a program another account could have put or changed
    there is never started. None elsewhere, and when there is none such."""
    if (sys.platform if platform is None else platform) != "darwin":
        return None
    for folder in MAC_FOLDERS if folders is None else folders:
        path = os.path.join(folder, name)
        try:
            where = os.stat(folder)
            st = os.stat(path)
        except OSError:
            continue
        admin = MAC_ADMIN_GID
        if not (stat.S_ISDIR(where.st_mode) and _kept_safe(where, admin)):
            continue
        if stat.S_ISREG(st.st_mode) and _kept_safe(st, admin) and os.access(path, os.X_OK):
            return path
    return None
