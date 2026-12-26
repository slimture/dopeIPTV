"""Where the app keeps what it keeps, asked in one place: its main settings
(``main_settings``), its cache (``cache``), its log files (``logs``), its
data (``data``: the app's own yt-dlp), the folder a program the app starts
is handed its address in (``runtime``) and the recordings' folder while
none is chosen (``recordings``). No Qt at import, nothing kept: each answer
is worked out as it is asked, so the environment and Qt's names as they are
at that moment decide it.

While a throwaway demo server runs (core/demo_folder.ACTIVE - set by
demo_folder.point alone, before anything reads a setting) every answer is
the demo folder's own part, on every system:

  main settings  an INI file under its ``config`` (``config/dopeiptv/
                 dopeiptv.ini``: QSettings' IniFormat, after point's setPath).
                 QSettings(ORG, ORG) is NativeFormat whatever setDefaultFormat
                 says - on macOS a plist in ~/Library/Preferences, on Windows
                 the registry - and no folder can be given to either, so the
                 demo could not keep it apart from this computer's own
  cache          ``cache/dopeiptv/dopeIPTV`` (the guide's copy, the lists, the
                 pictures, the rewind buffers, comskip's findings)
  logs           ``state/dopeiptv/logs``
  data           ``data/dopeiptv``
  runtime        ``runtime`` - only while it is a folder of this user's alone,
                 no link (``_not_private``); else no folder at all: Refused,
                 said once, and a program is not handed its address rather
                 than in a file outside the demo's folder
  recordings     ``recordings``

DOPEIPTV_HOME (an absolute path) keeps a second copy of the app apart from the
one in use the same way: main settings, cache, logs and data in that folder's
``config``, ``cache``, ``state`` and ``data``, on every system. spela-mac.sh
sets it: the XDG variables spela.sh sets on Linux move neither a plist nor
~/Library. A demo goes before it.

The same layout a demo had on Linux before through the XDG variables
(core/demo_folder.PARTS) - but the main settings, which are an INI file
named ``dopeiptv.ini`` now: the demo is in no release, there is no file of
an earlier one to carry over.

Otherwise what each place asked before, byte for byte - but for one
check added to the runtime folder: the main settings QSettings(ORG, ORG);
the cache Qt's CacheLocation as it is now (each place keeps its own
fallback for none); the logs and the data each system's own folder
(``logs``, ``data``); the runtime folder Linux's $XDG_RUNTIME_DIR when it
is an absolute path to a folder of this user's that no other account may
enter - that it is a folder (S_ISDIR) is new: core/player_exec's
private_folder took a file of this user's at 0600 there too, where no
private file can be made -, else None - the system's temporary folder,
where a private file is made under a name nobody can guess
(core/player_exec.private_file); the recordings DOPEIPTV_RECORDINGS's
folder (a container's volume, core/recording.FOLDER_ENV), else
~/Videos/dopeIPTV.
"""
from __future__ import annotations

import errno
import os
import stat
import sys
import threading
from pathlib import Path
from typing import Any

_said: set[str] = set()
_said_lock = threading.Lock()


class Refused(OSError):
    """A demo's runtime folder that is not this user's alone (or is a link):
    no private file is made, there or anywhere else."""


def demo() -> Any:
    """The demo's folder this process serves from (core/demo_folder.ACTIVE),
    or None - every run but a demo's."""
    from . import demo_folder
    return demo_folder.ACTIVE


def home() -> str:
    """The folder a second copy of the app keeps everything in
    (DOPEIPTV_HOME), "" for none."""
    path = os.environ.get("DOPEIPTV_HOME", "").strip()
    return path if os.path.isabs(path) else ""


def settings_at() -> tuple[Any, ...]:
    """What QSettings is made with for the app's main settings: the app's name
    alone, or an INI file of its own with ``home``."""
    from .. import ORG
    if home() and demo() is None:
        from PyQt6.QtCore import QSettings
        return os.path.join(home(), "config", ORG, ORG + ".ini"), QSettings.Format.IniFormat
    return ORG, ORG


def point_home() -> None:
    """The settings files beside the main ones (resume, follow, cache) in
    ``home`` too: before the first is opened."""
    if home() and demo() is None:
        from PyQt6.QtCore import QSettings
        QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, os.path.join(home(), "config"))


def main_settings() -> Any:
    """The app's main settings: QSettings(ORG, ORG) (NativeFormat: a plist
    on macOS, the registry on Windows, an INI file elsewhere) - in a demo
    the INI file under its ``config``."""
    from PyQt6.QtCore import QSettings

    from .. import ORG
    if demo() is not None:
        return QSettings(QSettings.Format.IniFormat, QSettings.Scope.UserScope, ORG, ORG)
    return QSettings(*settings_at())


def cache() -> str:
    """The app's cache folder: Qt's CacheLocation now ("" when Qt has none:
    each place falls back as it did) - in a demo its ``cache``'s."""
    d = demo()
    if d is not None:
        from .. import APP_NAME, ORG
        return os.path.join(d.part("cache"), ORG, APP_NAME)
    if home():
        from .. import APP_NAME, ORG
        return os.path.join(home(), "cache", ORG, APP_NAME)
    from PyQt6.QtCore import QStandardPaths
    return QStandardPaths.writableLocation(QStandardPaths.StandardLocation.CacheLocation)


def logs() -> str:
    """Where the app keeps its own log files (Nerd: Save a log file):
    ~/.local/state/dopeiptv/logs on Linux (XDG_STATE_HOME; a Flatpak's own),
    ~/Library/Logs/dopeIPTV on a Mac, %LOCALAPPDATA%\\dopeiptv\\logs on
    Windows - in a demo its ``state``'s."""
    d = demo()
    if d is not None:
        return os.path.join(d.part("state"), "dopeiptv", "logs")
    if home():
        return os.path.join(home(), "state", "dopeiptv", "logs")
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, "dopeiptv", "logs")
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Logs/dopeIPTV")
    state = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(state, "dopeiptv", "logs")


def data() -> Path:
    """The app's own data folder: ~/.local/share/dopeiptv (XDG_DATA_HOME),
    ~/Library/Application Support/dopeIPTV, %LOCALAPPDATA%\\dopeiptv - in a
    demo its ``data``'s."""
    d = demo()
    if d is not None:
        return Path(d.part("data")) / "dopeiptv"
    if home():
        return Path(home()) / "data" / "dopeiptv"
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")) / "dopeiptv"
    if sys.platform == "darwin":
        return Path(os.path.expanduser("~/Library/Application Support/dopeIPTV"))
    return Path(os.environ.get("XDG_DATA_HOME")
                or os.path.expanduser("~/.local/share")) / "dopeiptv"


def _not_private(path: str) -> str:
    """Why *path* cannot hold a private file - "" when it is a folder of this
    user's that no other account may enter, and no link."""
    try:
        st = os.lstat(path)
    except OSError as e:
        return f"cannot be read ({e.strerror or e})"
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        return "is not a folder (a link is not taken)"
    getuid = getattr(os, "getuid", None)
    if getuid is not None and st.st_uid != getuid():
        return "belongs to another account"
    if os.name == "posix" and st.st_mode & 0o077:
        return "may be read by other accounts"
    return ""


def runtime() -> str | None:
    """Where a private file that hands a program its address is made: on
    Linux the user's own runtime folder (in memory, 0700, theirs - and a
    folder: an S_ISDIR check core/player_exec's private_folder did not
    have); None for the system's temporary folder. In a demo its ``runtime``, used only
    while it is this user's alone and no link - Refused (said once) when it
    is not: nothing lands outside the demo's folder."""
    d = demo()
    if d is not None:
        path = d.part("runtime")
        why = _not_private(path)
        if why:
            say_once("runtime", "demo: its runtime folder %s %s - no stream that needs a "
                     "private file is started", path, why)
            raise Refused(errno.EACCES, f"the demo's runtime folder {path} {why}")
        return path
    run = os.environ.get("XDG_RUNTIME_DIR") or ""
    if sys.platform.startswith("linux") and os.path.isabs(run):
        try:
            st = os.stat(run)
            if stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() \
                    and not st.st_mode & 0o077:
                return run
        except OSError:
            pass
    return None


def recordings() -> str:
    """The recordings' folder while none is chosen in the settings: the one
    DOPEIPTV_RECORDINGS names (a container's volume), else ~/Videos/dopeIPTV
    - in a demo its ``recordings``."""
    d = demo()
    if d is not None:
        return str(d.recordings)
    from . import snap
    from .recording import env_folder
    return env_folder() or os.path.join(snap.real_home(), "Videos", "dopeIPTV")


def say_once(key: str, message: str, *args: Any) -> None:
    """*message* in the log at warning, once a run for *key*."""
    with _said_lock:
        if key in _said:
            return
        _said.add(key)
    from .log import log
    log.warning(message, *args)
