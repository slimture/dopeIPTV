"""Standby, no Qt: the window closes and ``dopeiptv --server --standby``
records what is scheduled in its place (ui/mw_standby.py asks, this starts).

**What starts** (``server_argv``): this very copy of the app, as it runs -
the AppImage's own file (``own_appimage``: only when this process runs from
it - an APPIMAGE a program inherited from an AppImage's terminal names
another program), the frozen program, or the checkout's
``dopeiptv.py`` under the same Python - with ``--server --standby`` (with
*standby* False ``--server`` alone: what core/server_autostart.py starts
with the computer). An argument list, never a shell, and nothing from
outside in it. Not offered
in the Flatpak (``available``): a program the sandbox starts ends with it.

**How** (``start``): with no console window on Windows, in a session of its
own elsewhere (closing the terminal the window came from does not end it),
its input and output nowhere - it logs as the server always does. The
bundle's own library paths and the AppImage runtime's variables are left
out, as the update's restart leaves them (core/selfupdate.py).

**What it is** (headless.py's ``--standby``): server mode's recorder, its
tuner and page on this computer alone (loopback, any free port, no UDP
discovery) - unless server mode is on, when it is server mode as the
person set it. The window waits for its presence among the recordings'
claims (core/rec_claims.py: ``server.alive``, ``WAIT_S``) before it closes,
so what records now is carried on to it (core/rec_close.py)."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Mapping

from .log import log

#: The server's argument that makes it a standby (headless.py).
FLAG = "--standby"
#: How long the window waits for the server's presence before it gives up
#: and stays open.
WAIT_S = 30.0
#: The AppImage runtime's variables: the server's AppImage sets its own.
_RUNTIME_VARS = ("APPIMAGE", "APPDIR", "ARGV0", "OWD")

# Windows: no console, a process group of its own (Ctrl+C in a console the
# window was started from does not reach it).
_CREATE_NO_WINDOW = 0x08000000
_CREATE_NEW_PROCESS_GROUP = 0x00000200


def available(env: Mapping[str, str] | None = None) -> bool:
    """Whether standby can be offered: never inside the Flatpak, whose
    sandbox ends every program it started as the window's ends, nor the
    Snap (core/snap.py), whose server could not be told from the window's
    own run of it."""
    env = os.environ if env is None else env
    from . import snap
    return not env.get("FLATPAK_ID") and not snap.in_snap(env)


def own_appimage(env: Mapping[str, str], frozen: bool, executable: str) -> str:
    """The AppImage this very process runs from - "" for none. The AppImage
    runtime hands APPIMAGE and APPDIR on to every program started under it
    (a terminal, an IDE), so they say only that some AppImage ran: they are
    this copy's alone when it is frozen and its program is inside that
    APPDIR, the AppImage's own mount."""
    appimage, appdir = env.get("APPIMAGE") or "", env.get("APPDIR") or ""
    if not (frozen and appimage.startswith("/") and appdir.startswith("/") and executable):
        return ""
    try:
        exe = os.path.realpath(executable)
        mount = os.path.realpath(appdir)
        inside = mount != "/" and os.path.commonpath([exe, mount]) == mount
    except (OSError, ValueError):
        return ""
    return appimage if inside else ""


def _this_process() -> tuple[bool, str]:
    return bool(getattr(sys, "frozen", False)), sys.executable


#: Whether this run said once why APPIMAGE was not taken as its own.
_told_not_own = False


def this_appimage(env: Mapping[str, str] | None = None) -> str:
    """`own_appimage` for this very process - the AppImage it runs from, or
    "": never one whose runtime only handed its variables on (a .deb copy
    started from that AppImage's terminal). What updates itself in place
    (core/selfupdate.appimage_path), the menu entry's launcher
    (core/desktop_entry) and server mode's page take the AppImage from. A
    frozen copy with APPIMAGE set that is not taken says why, once a run -
    a launcher that hands on APPIMAGE without APPDIR loses self-update."""
    frozen, executable = _this_process()
    env = os.environ if env is None else env
    found = own_appimage(env, frozen, executable)
    if not found and frozen and env.get("APPIMAGE"):
        _say_not_own(env, executable)
    return found


def _say_not_own(env: Mapping[str, str], executable: str) -> None:
    global _told_not_own
    if _told_not_own:
        return
    _told_not_own = True
    appdir = env.get("APPDIR") or ""
    why = ("APPDIR is not set" if not appdir
           else "APPDIR is not an absolute path" if not appdir.startswith("/")
           else "APPIMAGE is not an absolute path" if not env.get("APPIMAGE", "").startswith("/")
           else f"this program ({os.path.basename(executable)}) does not run from inside APPDIR")
    log.info("AppImage: APPIMAGE is set but not taken as this copy's own - %s; "
             "it does not update itself in place", why)


def app_argv(*tail: str, env: Mapping[str, str] | None = None, frozen: bool | None = None,
             executable: str = "", root: str = "") -> list[str]:
    """This copy of the app started once more with the arguments *tail*: its
    AppImage, the frozen program, or Python on dopeiptv.py."""
    env = os.environ if env is None else env
    frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    executable = executable or sys.executable
    appimage = own_appimage(env, frozen, executable)
    if appimage:
        return [appimage, *tail]
    if frozen:
        return [executable, *tail]
    root = root or str(Path(__file__).resolve().parent.parent.parent)
    return [executable, os.path.join(root, "dopeiptv.py"), *tail]


def server_argv(env: Mapping[str, str] | None = None, frozen: bool | None = None,
                executable: str | None = None, root: str | None = None,
                standby: bool = True) -> list[str]:
    """The command that starts this copy of the app as a standby server -
    or, with *standby* False, as a plain ``--server`` (what starts with the
    computer, core/server_autostart.py)."""
    tail = ["--server", FLAG] if standby else ["--server"]
    return app_argv(*tail, env=env, frozen=frozen, executable=executable or "", root=root or "")


def child_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment the server starts with: the system's library paths
    (a frozen bundle's own left out) and none of the AppImage runtime's."""
    if env is None:
        from .xdg import system_env
        out = dict(system_env())
    else:
        out = dict(env)
    for var in _RUNTIME_VARS:
        out.pop(var, None)
    # A PyInstaller program started by another is its own, not a part of the
    # one that starts it (the installer's start does the same, winupdate.py).
    out["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return out


def popen_options(platform: str | None = None) -> dict[str, Any]:
    """Popen's options for a server that outlives the window."""
    platform = platform or sys.platform
    kw: dict[str, Any] = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                          "stderr": subprocess.DEVNULL, "close_fds": True}
    if platform == "win32":
        kw["creationflags"] = _CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    return kw


def start(popen: Callable[..., Any] = subprocess.Popen,
          argv: list[str] | None = None, env: Mapping[str, str] | None = None) -> Any:
    """Start the standby server; its process. OSError when it cannot."""
    return popen(argv or server_argv(), env=child_env(env), **popen_options())


class Lifetime:
    """How long a ``--standby`` server lives (headless.py): it is the
    window's stand-in, never a server of its own. It ends once a window runs
    again and it records nothing itself - or once that recording ends -
    but never while the window that started it is still there: until no
    window has run (``away``), the one that runs is that one, closing - or
    asking about its recordings, however long that goes unanswered - and
    what it records is carried on to this server only as it closes. A
    window that runs within ``grace`` seconds of that one going
    (``gone_at``) is waited out to the end of them."""

    GRACE_S = 120.0

    def __init__(self, grace: float = GRACE_S) -> None:
        self.grace = grace
        self.started: float | None = None
        self.away = False
        #: When the presence of the window that started it went.
        self.gone_at: float | None = None

    def ends(self, window: bool, recording: bool, now: float) -> bool:
        if self.started is None:
            self.started = now
        if not window:
            if not self.away:
                self.away, self.gone_at = True, now
            return False
        if not self.away or recording:
            return False                # the one that started it, or it records
        return now - (self.gone_at or 0.0) >= self.grace
