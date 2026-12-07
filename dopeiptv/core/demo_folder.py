"""The throwaway demo server's folder: ``dopeiptv --server --demo`` (headless.py)
serves the app's demo channels (providers/demo.py) with no account - for
testing end to end and for showing the apps - and never touches the
person's own settings. No Qt at import.

``make``: a folder of its own - a fresh one under the system's temporary
folder (``PREFIX``, 0700: tempfile.mkdtemp), removed when the server stops
(``remove``), or the one ``--demo-folder DIR`` points at, kept: one that is
empty, or one an earlier demo made (it holds ``MARK``, a file of this
user's) - never a folder of the person's with anything else in it, never a
link, never another account's, nor one with a link or another account's
file anywhere in it (``_no_links``: a planted ``config`` link could lead to
this computer's own settings). Its parts (``DemoFolder``, ``FOLDERS``):
``config`` (the settings, the server's key and its paired devices, the
claims of its recordings), ``cache`` (the guide's copy, the rewind
buffers), ``data``, ``state``, ``runtime`` and ``recordings`` - each
checked as it is used (``_part``: this user's, no link, 0700).

``point`` sends everything there before anything reads a setting: Qt's
settings as INI files under ``config`` (the main settings, resume, follow
and cache), and the XDG folders and the recordings' (core/recording.
FOLDER_ENV) in the environment - what Linux and the container read - and
it marks the folder as this process's (``ACTIVE``), which core/app_folders
asks for every folder the app keeps something in: the main settings an INI
file there on every system (QSettings(ORG, ORG) is the system's own on
macOS and Windows - a plist, the registry - that no folder can be given),
the cache, the logs, the data, the runtime folder and the recordings'.
On Linux, in the container and on macOS (``available``); not on Windows,
where it has never been tried.

``find`` is dopeiptvctl's (``--demo-folder DIR``): an existing demo's
folder alone, pointed at the same way, so ``pair new`` reaches the demo.
"""
from __future__ import annotations

import os
import shutil
import stat
import sys
import tempfile
from dataclasses import dataclass

#: What marks a folder as a demo's own, and a fresh one's name.
MARK = ".dopeiptv-demo"
PREFIX = "dopeiptv-demo-"
#: The parts of it, by the environment variable each stands for.
PARTS = {"XDG_CONFIG_HOME": "config", "XDG_CACHE_HOME": "cache", "XDG_DATA_HOME": "data",
         "XDG_STATE_HOME": "state", "XDG_RUNTIME_DIR": "runtime"}
RECORDINGS_ENV = "DOPEIPTV_RECORDINGS"
#: Every part made or checked before use: those above, the recordings',
#: Qt's system-wide settings'.
FOLDERS = (*PARTS.values(), "recordings", "system")
#: An earlier demo's folder is looked through before it is taken, no deeper
#: and no further than this.
WALK_MAX = 20_000


def available(platform: str | None = None) -> bool:
    """Whether a demo runs here: Linux (and the container) and macOS - every
    folder the app keeps something in asked of core/app_folders, which
    answers with the demo's own parts while one runs (the main settings an
    INI file there: QSettings(ORG, ORG) is NativeFormat whatever
    setDefaultFormat says, a plist on macOS). Not Windows, where it has
    never been tried."""
    return (sys.platform if platform is None else platform) != "win32"


#: What a demo that does not start on Windows says (``available``).
NOT_HERE = "the demo server runs on Linux, macOS and in Docker - not on Windows, where it " \
           "has never been tried"


class DemoError(Exception):
    """A folder that cannot be the demo's, in plain words."""


@dataclass(frozen=True)
class DemoFolder:
    path: str
    #: Made here: removed when the server stops. One the person pointed at is
    #: theirs, and kept.
    own: bool

    def part(self, name: str) -> str:
        return os.path.join(self.path, name)

    @property
    def config(self) -> str:
        return self.part("config")

    @property
    def recordings(self) -> str:
        return self.part("recordings")


def _mine(st: os.stat_result) -> bool:
    getuid = getattr(os, "getuid", None)
    return getuid is None or st.st_uid == getuid()


def _mark(path: str) -> None:
    fd = os.open(os.path.join(path, MARK), os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                 | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as fh:
        fh.write("dopeIPTV demo server - this folder is the demo's own\n")


def _own_folder(path: str) -> None:
    """*path* a folder of this user's, no link - DemoError else - narrowed
    to 0700."""
    try:
        st = os.lstat(path)
    except OSError as e:
        raise DemoError(f"{path} cannot be read ({e.strerror or e})") from None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise DemoError(f"{path} is not a folder (a link is not taken)")
    if not _mine(st):
        raise DemoError(f"{path} belongs to another account")
    if os.name == "posix" and stat.S_IMODE(st.st_mode) != 0o700:
        os.chmod(path, 0o700)


def _marked(path: str) -> bool:
    """Whether *path* holds a demo's mark: a file of this user's, no link."""
    try:
        st = os.lstat(os.path.join(path, MARK))
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and _mine(st)


def _no_links(path: str) -> None:
    """Nothing in *path* - at any depth, up to WALK_MAX entries - is a link
    or another account's: a planted ``config`` link could otherwise lead
    the demo to this computer's own settings. DemoError for one."""
    seen = 0
    todo = [path]
    while todo:
        here = todo.pop()
        try:
            entries = list(os.scandir(here))
        except OSError as e:
            raise DemoError(f"{here} cannot be read ({e.strerror or e})") from None
        for entry in entries:
            seen += 1
            if seen > WALK_MAX:
                raise DemoError(f"{path} holds too many files to look through - start the demo "
                                "with an empty folder")
            st = entry.stat(follow_symlinks=False)
            if stat.S_ISLNK(st.st_mode):
                raise DemoError(f"{entry.path} is a link - the demo's folder holds none")
            if not _mine(st):
                raise DemoError(f"{entry.path} belongs to another account")
            if stat.S_ISDIR(st.st_mode):
                todo.append(entry.path)


def _checked(path: str, made_here: bool) -> None:
    """*path* as a demo's folder: a folder of this user's, no link, 0700 -
    and, unless just made, empty or marked as a demo's (``_marked``) with
    no link and nothing of another account's anywhere in it."""
    _own_folder(path)
    if made_here:
        return
    try:
        names = os.listdir(path)
    except OSError as e:
        raise DemoError(f"{path} cannot be read ({e.strerror or e})") from None
    if names and not _marked(path):
        raise DemoError(f"{path} holds other files - the demo takes an empty folder, or "
                        "one an earlier demo made")
    _no_links(path)


def _part(folder: "DemoFolder", name: str) -> str:
    """A part of *folder*, made if it is not there - and, either way, a
    folder of this user's, no link, 0700 (``_own_folder``)."""
    path = folder.part(name)
    if not os.path.lexists(path):
        try:
            os.mkdir(path, 0o700)
        except OSError as e:
            raise DemoError(f"{path} cannot be made ({e.strerror or e})") from None
    _own_folder(path)
    return path


def make(given: str | None = None) -> DemoFolder:
    """The demo's folder: a fresh one of its own (removed when it stops),
    or *given* (kept) - DemoError when that cannot be the demo's."""
    if not given:
        path = tempfile.mkdtemp(prefix=PREFIX)
        _checked(path, made_here=True)
        _mark(path)
        return DemoFolder(path, own=True)
    path = os.path.abspath(os.path.expanduser(given))
    if any(c == '"' or ord(c) < 32 for c in path):
        raise DemoError("a folder whose name holds a quote or a control character is not taken")
    made = False
    if not os.path.lexists(path):
        try:
            os.makedirs(path, mode=0o700)
        except OSError as e:
            raise DemoError(f"{path} cannot be made ({e.strerror or e})") from None
        made = True
    _checked(path, made_here=made)
    _mark(path)
    return DemoFolder(path, own=False)


def find(given: str) -> DemoFolder:
    """An existing demo's folder for dopeiptvctl: DemoError for one that is
    not (or not this user's)."""
    path = os.path.abspath(os.path.expanduser(given))
    if not _marked(path):
        raise DemoError(f"{path} is not a demo server's folder")
    _checked(path, made_here=False)
    return DemoFolder(path, own=False)


def point(folder: DemoFolder, environ: dict[str, str] | None = None) -> None:
    """Everything the app keeps sent into *folder* for this process: the
    XDG folders - the runtime one too: a stream's address handed to a
    program goes there (core/player_exec.private_file; a demo's streams
    carry no login), and a buffer private viewing would keep in memory
    finds no tmpfs there and is not kept (core/memory_safe) - and the
    recordings' in the environment, Qt's settings as INI files under its
    ``config`` (before any QSettings is made), and the folder marked as
    this process's (``ACTIVE``: core/app_folders answers with its parts on
    every system). Each part made, or checked for a folder of this user's,
    no link, 0700 (``_part``), before it is named: DemoError for one that
    is not. With *environ* (a test's) only that is changed."""
    global ACTIVE
    env = os.environ if environ is None else environ
    made = {name: _part(folder, name) for name in FOLDERS}
    for var, name in PARTS.items():
        env[var] = made[name]
    env[RECORDINGS_ENV] = made["recordings"]
    if environ is not None:
        return
    ACTIVE = folder
    from PyQt6.QtCore import QSettings
    ini, native = QSettings.Format.IniFormat, QSettings.Format.NativeFormat
    user, system = QSettings.Scope.UserScope, QSettings.Scope.SystemScope
    # The settings QSettings() makes with no format named INI files too.
    QSettings.setDefaultFormat(ini)
    for fmt in (ini, native):
        QSettings.setPath(fmt, user, made["config"])
        QSettings.setPath(fmt, system, made["system"])


def remove(folder: DemoFolder) -> bool:
    """The folder gone, when it is the demo's own (made here, under the
    temporary folder - real paths on both sides: macOS's /var is a link to
    /private/var -, still marked) - never one the person pointed at.
    Whether it went."""
    path = folder.path
    if not folder.own or not os.path.basename(path).startswith(PREFIX):
        return False
    if os.path.dirname(os.path.realpath(path)) != os.path.realpath(tempfile.gettempdir()):
        return False
    try:
        st = os.lstat(os.path.join(path, MARK))
    except OSError:
        return False
    if not stat.S_ISREG(st.st_mode):
        return False
    # rmtree follows no link out of the folder (where the system lets it
    # tell, rmtree.avoids_symlink_attacks).
    shutil.rmtree(path, ignore_errors=True)
    return not os.path.lexists(path)


def shown(folder: DemoFolder) -> str:
    """The folder as a command shows it (dopeiptvctl's --demo-folder): in
    double quotes - which services/home_server.without_folders keeps from
    a browser not allowed yet."""
    return f'"{folder.path}"'


#: The demo's folder this process serves from (``point``, and nothing else
#: sets it): where core/app_folders sends every folder, and what the
#: commands it shows name (services/home_server.ctl_command); None in any
#: other run.
ACTIVE: DemoFolder | None = None
