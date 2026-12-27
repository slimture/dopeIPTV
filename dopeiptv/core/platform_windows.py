"""Windows platform support: OpenGL context, wakelock.

Mirrors ``platform_macos`` for the Windows target. Everything here is only
reached when ``sys.platform == "win32"``; the module is import-safe on other
platforms (no Windows-only symbols are touched at import time), so the test
suite can import it anywhere.
"""
from __future__ import annotations

import os
import sys

from .player_exec import system_program


def setup_opengl() -> None:
    """Enable GL context sharing for the libmpv render widget.

    We deliberately do NOT force a global desktop-OpenGL surface format here.
    Setting ``QSurfaceFormat.setDefaultFormat()`` / ``AA_UseDesktopOpenGL``
    app-wide made Qt composite *every* top-level window through that one
    context, and on some machines that left the whole UI black (only the native
    window chrome drawn). The player's ``QOpenGLWidget`` negotiates a working
    context on its own - exactly like the Linux build, which sets nothing - so
    all we do is allow context sharing.
    """
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication

    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)


class WakeLockWindows:
    """Keep the display and system awake via SetThreadExecutionState
    (*screen* False: the system alone). Windows keeps one state a thread, so
    what every lock wants is told together: one let go of leaves the other's."""

    ES_CONTINUOUS = 0x80000000
    ES_SYSTEM_REQUIRED = 0x00000001
    ES_DISPLAY_REQUIRED = 0x00000002

    _wants: dict[int, int] = {}

    def __init__(self, screen: bool = True) -> None:
        self._held = False
        self._flags = self.ES_SYSTEM_REQUIRED | (self.ES_DISPLAY_REQUIRED if screen else 0)

    def _tell(self) -> None:
        import ctypes
        flags = self.ES_CONTINUOUS
        for each in self._wants.values():
            flags |= each
        ctypes.windll.kernel32.SetThreadExecutionState(flags)  # type: ignore[attr-defined,unused-ignore]

    @property
    def held(self) -> bool:
        return self._held

    def acquire(self, reason: str = "Playing video") -> None:
        self._wants[id(self)] = self._flags
        try:
            self._tell()
            self._held = True
        except Exception:
            self._wants.pop(id(self), None)

    def release(self) -> None:
        self._wants.pop(id(self), None)
        try:
            self._tell()
        except Exception:
            pass
        self._held = False


def create_shortcut(desktop: bool = True, start_menu: bool = True,
                    name: str = "dopeIPTV") -> list[str]:
    """Create .lnk shortcuts to the running exe (Start menu and/or desktop),
    so the portable build feels installed without an installer. Returns the
    shortcut paths created. A no-op returning [] off Windows or from a source
    run. Uses PowerShell's WScript.Shell COM, so it needs no extra dependency
    and writes nothing to the registry - each shortcut is a single file the
    user can delete."""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return []
    import subprocess

    exe = sys.executable
    workdir = os.path.dirname(exe)
    targets = []
    if start_menu and os.environ.get("APPDATA"):
        targets.append(os.path.join(
            os.environ["APPDATA"], "Microsoft", "Windows", "Start Menu",
            "Programs", f"{name}.lnk"))
    if desktop and os.environ.get("USERPROFILE"):
        targets.append(os.path.join(
            os.environ["USERPROFILE"], "Desktop", f"{name}.lnk"))

    def _q(s: str) -> str:                 # PowerShell single-quote escaping
        return s.replace("'", "''")

    made: list[str] = []
    for lnk in targets:
        try:
            os.makedirs(os.path.dirname(lnk), exist_ok=True)
            ps = (
                "$w=New-Object -ComObject WScript.Shell;"
                f"$s=$w.CreateShortcut('{_q(lnk)}');"
                f"$s.TargetPath='{_q(exe)}';"
                f"$s.WorkingDirectory='{_q(workdir)}';"
                f"$s.IconLocation='{_q(exe)},0';"
                "$s.Save()"
            )
            subprocess.run(
                [system_program("WindowsPowerShell", "v1.0", "powershell.exe"),
                 "-NoProfile", "-NonInteractive", "-Command", ps],
                creationflags=0x08000000,   # CREATE_NO_WINDOW - no console flash
                timeout=15, check=True,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            made.append(lnk)
        except Exception:
            pass
    return made


