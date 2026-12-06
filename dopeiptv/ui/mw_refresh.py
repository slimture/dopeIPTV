"""Nerd: the display's refresh rate follows what plays, in the window
(core/refresh_rate.py decides and switches; off by default, Nerd > Player).

A look every ``LOOK_MS`` while the setting is on (``_refresh_tick``): a
video that fills the screen - full screen, TV mode, the pop-out's full
screen - with a frame rate mpv knows (its container's, else its filters'
estimate) has the screen it is on switched to a rate that is a whole
multiple of it, once per stream; out of full screen, stopped, or the
setting turned off, the screen is put back as it was. The app's end puts it
back too (core/refresh_rate registers that at exit), and a start after a
run that could not puts back what that run left (``_refresh_arm``). The
switching itself runs on a thread of its own, one step after another in
the order asked (xrandr may take a moment), never the window's. macOS and
Wayland are not switched, said once; a switch that fails is said once and
not tried again this run.

Mixed into MainWindow; it never raises.
"""
from __future__ import annotations

import os
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor

from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QGuiApplication

from ..core import nerd, refresh_rate
from ..core.log import log
from ..core.workers import on_gui_thread
from ..i18n import tr

#: How often it looks, while the setting is on (ms).
LOOK_MS = 1000


class _RefreshMixin:
    _rr_display = None
    _rr_done: tuple | None = None
    _rr_told = False
    _rr_failed: set = set()
    _rr_jobs: ThreadPoolExecutor | None = None

    def _refresh_marker(self) -> str:
        """The file beside the settings that says what to put back."""
        s = getattr(self, "settings", None)
        raw = getattr(s, "raw", None)
        store = raw() if callable(raw) else s
        name = getattr(store, "fileName", lambda: "")()
        folder = os.path.dirname(str(name or ""))
        return os.path.join(folder, refresh_rate.MARKER) if folder and os.path.isdir(folder) else ""

    def _refresh_arm(self) -> None:
        """The window is up: what a run before left switched put back; the
        look started."""
        try:
            marker = self._refresh_marker()
            if marker and os.path.exists(marker) and sys.platform.startswith("linux"):
                refresh_rate.restore_left(marker, shutil.which("xrandr") or "")
        except Exception as e:
            log.debug("refresh rate: what the last run left not looked at: %s", e)
        self._rr_failed = set()
        self._rr_jobs = ThreadPoolExecutor(max_workers=1, thread_name_prefix="refresh-rate")
        self._rr_timer = QTimer(self)
        self._rr_timer.setInterval(LOOK_MS)
        self._rr_timer.timeout.connect(self._refresh_tick)
        self._rr_timer.start()

    def _refresh_wanted(self) -> bool:
        n = nerd.current()
        return bool(n.on and n.flag(refresh_rate.SETTING))

    def _refresh_display(self):
        """The way to switch here (made once), or None - said once why."""
        if self._rr_display is not None:
            return self._rr_display
        xrandr = shutil.which("xrandr") if sys.platform.startswith("linux") else None
        why = refresh_rate.why_not(sys.platform, QGuiApplication.platformName(), xrandr=xrandr)
        if why:
            if not self._rr_told:
                self._rr_told = True
                log.info("refresh rate: not switched here (%s)", why)
                self._flash_status(tr(f"refresh_not_{why}"))
            return None
        try:
            if sys.platform.startswith("win"):
                self._rr_display = refresh_rate.WinDisplay()
            else:
                self._rr_display = refresh_rate.Xrandr(xrandr or "", self._refresh_marker())
        except Exception as e:
            log.warning("refresh rate: no way to switch it: %s", e)
            self._rr_told = True
        return self._rr_display

    def _refresh_fps(self) -> float | None:
        p = getattr(self, "player", None)
        m = getattr(getattr(p, "video", None), "mpv", None)
        if m is None:
            return None
        for prop in ("container_fps", "estimated_vf_fps"):
            try:
                fps = refresh_rate.fps_ok(getattr(m, prop))
            except Exception:
                fps = None
            if fps is not None:
                return fps
        return None

    def _refresh_screen(self) -> str:
        p = getattr(self, "player", None)
        win = p.window() if p is not None else None
        handle = win.windowHandle() if win is not None else None
        screen = handle.screen() if handle is not None else None
        return screen.name() if screen is not None else ""

    def _refresh_tick(self) -> None:
        try:
            self._refresh_look()
        except Exception as e:
            log.debug("refresh rate: %s", e)

    def _refresh_look(self) -> None:
        p = getattr(self, "player", None)
        filling = bool(p is not None and getattr(p, "_fs_ui", False)
                       and getattr(p, "current_url", None)
                       and not getattr(p, "audio_only", lambda: False)())
        display = self._rr_display
        if not filling or not self._refresh_wanted():
            if display is not None and self._rr_done is not None:
                self._refresh_job(display.restore)
            self._rr_done = None
            return
        fps = self._refresh_fps()
        if fps is None:
            return
        key = (p.current_url, round(fps, 3))
        if key == self._rr_done:
            return
        self._rr_done = key
        display = self._refresh_display()
        screen = self._refresh_screen()
        if display is None or not screen or (screen, key[1]) in self._rr_failed:
            return

        def follow() -> None:
            if display.follow(screen, fps) is False:
                on_gui_thread(self._refresh_failed, screen, key[1])
        self._refresh_job(follow)

    def _refresh_job(self, fn) -> None:
        """*fn* on the switching thread, after what was asked before it."""
        jobs = self._rr_jobs
        if jobs is None:
            return
        try:
            jobs.submit(fn)
        except RuntimeError:
            pass            # shut down: the app is closing

    def _refresh_failed(self, screen: str, fps: float) -> None:
        if (screen, fps) not in self._rr_failed:
            self._rr_failed.add((screen, fps))
            self._flash_status(tr("refresh_failed"))
