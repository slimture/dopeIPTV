"""The programs the app starts: where they are, and how one is handed an
address. In ``core`` because both the recording manager (``core``) and the
players (``media``) need it, and neither layer should reach up into the other.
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


def without_mpv() -> bool:
    """Whether the app does without mpv and FFmpeg: neither is started, not
    even one the computer has. It does, unless they are asked for by name
    (DOPE_WITHOUT_MPV=0): then ffmpeg, or mpv, takes over a recording, a
    download or an MP4 the app's own player could not make. Never by itself:
    what the player cannot do is to be seen, not covered up. A package made
    without them says so as it starts (packaging/own_player.py)."""
    return os.environ.get("DOPE_WITHOUT_MPV", "") != "0"


#: Popen creationflags for a console program (ffmpeg, ffprobe) started from
#: the app. A windowed Windows build has no console of its own, so Windows
#: gave each one a console window: one flashing up per thumbnail and probe,
#: and one sitting open for the whole of a recording - close it and the
#: recording died. CREATE_NO_WINDOW; 0 everywhere else, where Popen accepts
#: nothing but 0.
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


#: What a stream's address starts with, for a program that is handed one to
#: fetch (the recorder, a cast's converter). Not on it, on purpose: what
#: reads this computer's own files and sockets by another name (concat:,
#: subfile:, fd:, pipe:, unix:, cache:, async:) and gopher:, which sends
#: whatever the address says to any port. A playlist's line is whatever its
#: author wrote.
STREAM_SCHEMES = frozenset({
    "http", "https", "rtsp", "rtsps", "rtp", "srtp", "udp", "udplite",
    "rtmp", "rtmpe", "rtmps", "rtmpt", "rtmpte", "rtmpts",
    "mms", "mmsh", "mmst", "srt", "rist", "ftp"})
#: ffmpeg's own names for what those are read with, and what is inside them:
#: an HLS list's segments (http, https), their keys (crypto, data), a proxy
#: (httpproxy), RTSP's and RTMP's carriers (tcp, tls, udp, rtp, ffrtmp*).
FFMPEG_PROTOCOLS = ("http,https,tcp,tls,udp,udplite,rtp,srtp,crypto,httpproxy,data,"
                    "rtmp,rtmpe,rtmps,rtmpt,rtmpte,rtmpts,ffrtmpcrypt,ffrtmphttp,"
                    "mmsh,mmst,srt,rist,ftp")
#: What ffmpeg reads for an address it is handed through the bridge (an
#: alias, core/net_bridge.py): http to the bridge, an https segment elsewhere
#: through its tunnel (httpproxy, tls), an HLS list's keys (crypto, data) -
#: nothing more, since nothing but the bridge is reached.
BRIDGED_PROTOCOLS = "http,https,tcp,tls,httpproxy,crypto,data"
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


def ffmpeg_protocols(address: str, bridged: bool = False) -> list[str]:
    """ffmpeg's input options that keep what it reads for a stream at
    *address* to a stream's protocols (FFMPEG_PROTOCOLS) - the address
    itself, a redirect's, and whatever a playlist behind it names; with
    *bridged* (an alias read through core/net_bridge.py) to what the bridge
    needs, BRIDGED_PROTOCOLS. A private list (private_list): read as the
    concat list it is, the file and a stream's protocols. None for a file's
    own path: ffmpeg's own rule for a file stands (the file and what lies
    beside it)."""
    if is_private_list(address):
        return ["-f", "concat", "-safe", "0", "-protocol_whitelist", "file," + FFMPEG_PROTOCOLS]
    if is_local_file(address):
        return []
    return ["-protocol_whitelist", BRIDGED_PROTOCOLS if bridged else FFMPEG_PROTOCOLS]


def _concat_word(text: str) -> str:
    """*text* as one word of ffmpeg's concat list: in single quotes, a quote
    in it closed, escaped and opened again."""
    return "'" + text.replace("'", "'\\''") + "'"


def concat_list(url: str, options: list[str] | tuple[str, ...] = ()) -> str:
    """ffmpeg's concat list (ffconcat) that reads *url* - the one way to hand
    ffmpeg an address that is not its argument - with *options* (["-key",
    "value", ...], the input's own) as its ``option`` lines (which an
    ffmpeg older than 5 does not know: its caller gives none then)."""
    lines = ["ffconcat version 1.0", f"file {_concat_word(url)}"]
    for key, value in zip(options[0::2], options[1::2], strict=False):
        lines.append(f"option {key.lstrip('-')} {_concat_word(value)}")
    return "\n".join(lines) + "\n"


#: A private concat list a converter reads a stream from (private_list).
LIST_PREFIX = "dopeiptv-read-"
LIST_SUFFIX = ".ffconcat"
#: How long one may stay while its program may start again - a cast's
#: converter on a receiver's new request: its feature drops it first.
LIST_KEEP_S = 12 * 3600.0


def private_list(url: str) -> str:
    """A private concat list (private_file) that hands a converter *url*
    - an address handed_privately says is not to be an argument -, kept
    until its feature drops it (drop_file) or LIST_KEEP_S; "" when none can
    be made, or for an address that would be two lines."""
    if any(c in url for c in "\r\n"):
        return ""
    return private_file(concat_list(url), LIST_PREFIX, LIST_SUFFIX, keep=LIST_KEEP_S)


def is_private_list(address: str) -> bool:
    """Whether *address* is a private list private_list made."""
    text = str(address or "")
    return (is_local_file(text) and text.endswith(LIST_SUFFIX)
            and os.path.basename(text).startswith(LIST_PREFIX))


def carries_login(address: str) -> bool:
    """Whether *address* holds what opens an account: a login before its
    host (user:password@), or a query word for a password, a key or a token
    (LOGIN_WORDS). An Xtream login in an http path is not seen here - every
    http(s) address is handed to a program as if it held one."""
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


#: A multicast group's schemes: an address and a port, nothing that opens
#: an account - the one kind of network address still handed to a program
#: as an argument (handed_privately), unless a login stands in it.
GROUP_SCHEMES = frozenset(("udp", "udplite", "rtp"))


def handed_privately(address: str) -> bool:
    """Whether a program the app starts gets *address* in a private file
    (private_file) rather than as an argument: every network address of a
    stream (STREAM_SCHEMES) but a multicast group's - a token may stand in
    an rtsp or rtmp address's path, or under a query word carries_login
    does not know - and a group's with a login in it. A file's path and
    anything else as before. http(s) the bridge's or a handoff's anyway."""
    scheme = address_scheme(address)
    if scheme not in STREAM_SCHEMES:
        return False
    return scheme not in GROUP_SCHEMES or carries_login(address)


#: How long a private file that hands a program its address waits before it
#: is deleted: the program reads it as it starts.
HANDOFF_S = 60.0


def private_folder() -> str | None:
    """Where a private file is made: on Linux the user's own runtime folder
    (in memory, 0700, theirs); None for the system's temporary folder, where
    the file is made 0600 under a name nobody can guess. In a demo server
    its own folder's (core/app_folders.runtime) - app_folders.Refused when
    that is not this user's alone: never the temporary folder instead."""
    from .app_folders import runtime
    return runtime()


def private_file(text: str, prefix: str, suffix: str, folder: str | None = None,
                 keep: float = HANDOFF_S) -> str:
    """A file holding *text* for a program the app starts, this user's
    alone (0600, a name nobody can guess, in *folder* or private_folder()),
    deleted after *keep* seconds; one a crash left behind is swept. Its path,
    or "" when it cannot be made. An address goes to a program this way, not
    as an argument: every account on a Linux computer can read a process's
    command line (/proc/<pid>/cmdline)."""
    import tempfile
    import threading
    import time

    from .app_folders import Refused
    try:
        where = folder if folder is not None else private_folder()
    except Refused:
        # A demo's runtime folder not this user's alone: no file anywhere
        # else, so the program is not started (said once, app_folders).
        return ""
    base = where or tempfile.gettempdir()
    try:
        for old in os.listdir(base):
            path = os.path.join(base, old)
            if old.startswith(prefix) and time.time() - os.path.getmtime(path) > 10 * max(keep, 1.0):
                os.remove(path)
    except OSError:
        pass
    try:
        fd, path = tempfile.mkstemp(prefix=prefix, suffix=suffix, dir=where)
    except OSError as e:
        from .log import log
        log.warning("no private file to hand a program its address (%s)", e)
        return ""
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)

    def gone() -> None:
        drop_file(path)
    timer = threading.Timer(keep, gone)
    timer.daemon = True
    timer.start()
    return path


def drop_file(path: str) -> None:
    """A private file gone (one already gone too)."""
    try:
        os.remove(path)
    except OSError:
        pass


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
    opened a file from could hold an ffmpeg.exe of its own. Only the PATH's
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


def bundled_program(name: str) -> str | None:
    """*name* as a packaged build ships it, beside its own program - not on
    the PATH; None when this is no packaged build or it has none."""
    if not getattr(sys, "frozen", False):
        return None
    exe = name + ".exe" if sys.platform == "win32" else name
    beside = os.path.dirname(sys.executable)
    for folder in (getattr(sys, "_MEIPASS", None) or beside, beside):
        path = os.path.join(folder, exe)
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def bundled_or_system(name: str) -> str | None:
    """Which *name* (ffmpeg, ffprobe) the app runs, wherever it runs it: the
    one a packaged build ships, else the PATH's (find_program), else on a Mac
    Homebrew's or MacPorts' (mac_program)."""
    return bundled_program(name) or find_program(name) or mac_program(name)


def find_player_executable(player: str) -> str | None:
    """The mpv the recorder falls back on without ffmpeg (core/recording.py),
    or None if it isn't installed."""
    if without_mpv():
        return None
    candidates = [player]
    if sys.platform == "darwin":
        from .platform_macos import extra_player_candidates
        candidates += extra_player_candidates(player)
    for c in candidates:
        if os.path.isabs(c):
            if os.path.isfile(c) and os.access(c, os.X_OK):
                return c
        else:
            found = find_program(c)
            if found:
                return found
    return None
