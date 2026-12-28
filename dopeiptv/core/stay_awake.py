"""The computer kept from going to sleep by itself while it is of use to
others: a device plays through the home server, or a recording goes on.

`StayAwake.look` is asked every half minute by the window (ui/mw_server.py) and
by ``dopeiptv --server`` (headless.py) with how much media the server has sent
(core/restream.MediaTraffic) and whether anything records here. The screen may
go dark as ever, and a person who puts the computer to sleep, or closes its
lid, is not stopped: only the sleep for want of anybody at it. Once nothing has
been sent for `GRACE_S` it sleeps as it is set to. No Qt but D-Bus on Linux.

macOS: ``caffeinate -i``. Windows: SetThreadExecutionState without the screen.
Linux: the desktop's own way (KDE's and Xfce's PowerManagement, GNOME's session)
and logind's, whichever answer; the Flatpak may ask none of them.
"""
from __future__ import annotations

import sys
import time
from typing import Any

from .. import APP_NAME
from .log import log

#: A device that pauses, or reads ahead, sends for nothing this long.
GRACE_S = 5 * 60.0
#: How often it is looked at.
LOOK_S = 30.0
REASON = "Recording, or serving a device at home"
#: GNOME's session: no suspend. A bus that does not answer is not waited for long.
_NO_SUSPEND, _TIMEOUT_MS = 4, 2000


class _Linux:
    def __init__(self) -> None:
        self._undo: list[Any] = []

    @property
    def held(self) -> bool:
        return bool(self._undo)

    def acquire(self, reason: str) -> None:
        try:
            from PyQt6.QtCore import QMetaType
            from PyQt6.QtDBus import QDBusArgument, QDBusConnection, QDBusInterface
        except Exception:
            return

        def ask(bus: Any, name: str, path: str, face: str, *args: Any) -> tuple[Any, Any]:
            iface = QDBusInterface(name, path, face, bus)
            if not iface.isValid():
                return None, None
            iface.setTimeout(_TIMEOUT_MS)
            got = iface.call("Inhibit", *args).arguments()
            return iface, got[0] if got and not isinstance(got[0], str) else None

        def number(value: int) -> Any:
            arg = QDBusArgument()
            kind: Any = QMetaType.Type.UInt.value    # PyQt 6.10 says it is a Type
            arg.add(value, kind)
            return arg

        session, system = QDBusConnection.sessionBus(), QDBusConnection.systemBus()
        if session.isConnected():
            name = "org.freedesktop.PowerManagement.Inhibit"
            face, cookie = ask(session, name, "/org/freedesktop/PowerManagement/Inhibit", name,
                               APP_NAME, reason)
            if cookie is not None:
                self._undo.append(lambda f=face, c=number(cookie): f.call("UnInhibit", c))
            name = "org.gnome.SessionManager"
            face, cookie = ask(session, name, "/org/gnome/SessionManager", name,
                               APP_NAME, number(0), reason, number(_NO_SUSPEND))
            if cookie is not None:
                self._undo.append(lambda f=face, c=number(cookie): f.call("Uninhibit", c))
        if system.isConnected():
            name = "org.freedesktop.login1"
            _face, fd = ask(system, name, "/org/freedesktop/login1", name + ".Manager",
                            "idle", APP_NAME, reason, "block")
            if fd is not None:          # held for as long as this file is open
                self._undo.append(lambda f=fd: f.setFileDescriptor(-1))

    def release(self) -> None:
        undo, self._undo = self._undo, []
        for each in undo:
            try:
                each()
            except Exception as e:
                log.debug("stay awake: not let go of: %s", e)


def _system_lock() -> Any:
    if sys.platform == "darwin":
        from .platform_macos import WakeLockMacOS
        return WakeLockMacOS(screen=False)
    if sys.platform == "win32":
        from .platform_windows import WakeLockWindows
        return WakeLockWindows(screen=False)
    return _Linux()


class StayAwake:
    """What keeps the computer awake for others. One thread's."""

    def __init__(self, lock: Any = None) -> None:
        self._lock = lock
        self._sent = 0
        self._last: float | None = None     # media was last sent

    @property
    def held(self) -> bool:
        return self._lock is not None and bool(self._lock.held)

    def look(self, sent: int, recording: bool, now: float | None = None) -> bool:
        """*sent*: the server's count of media bytes (0: no server). Whether
        the computer is kept awake."""
        now = time.monotonic() if now is None else now
        if sent > self._sent:
            self._last = now
        self._sent = sent                   # a new server counts from nothing
        want = recording or (self._last is not None and now - self._last < GRACE_S)
        if want and not self.held:
            if self._lock is None:
                self._lock = _system_lock()
            self._lock.acquire(REASON)
            if self._lock.held:
                log.info("stay awake: the computer does not go to sleep by itself now (%s)",
                         "recording" if recording else "a device plays through the server")
        elif not want and self.held:
            self._lock.release()
            log.info("stay awake: no longer needed, the computer sleeps as it is set to")
        return self.held

    def close(self) -> None:
        if self.held:
            self._lock.release()


def records(jobs: Any) -> bool:
    """Whether one of the recorder's *jobs* records here (not in the other
    recorder, which keeps the computer awake itself)."""
    return any(j.get("status") == "recording" and not j.get("_elsewhere") for j in list(jobs or ()))
