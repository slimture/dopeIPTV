"""Nerd: the display's refresh rate follows what plays, in the window
(core/refresh_rate.py decides and switches; off by default, Nerd > Player).

A look every ``LOOK_MS`` while the setting is on (``_refresh_tick``): a
video that fills the screen - full screen, TV mode, the pop-out's full
screen - with a frame rate the player knows (its container's, else its filters'
estimate) has the screen it is on switched to a rate that is a whole
multiple of it, once per stream - a rate the player only estimates once it has
stood still (``refresh_rate.Steady``), once; out of full screen, stopped,
on another screen, or the setting turned off, the screen is put back as it
was. The window's close puts it back too (``_refresh_shutdown``, waited
for a moment: the app leaves through os._exit, so nothing registered at
exit runs), and a start after a run that could not puts back what that run
left (``_refresh_arm``, on the switching thread). The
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
        self._rr_failed = set()
        self._rr_steady = refresh_rate.Steady()
        self._rr_jobs = ThreadPoolExecutor(max_workers=1, thread_name_prefix="refresh-rate")
        try:
            marker = self._refresh_marker()
            if marker and os.path.exists(marker) and sys.platform.startswith("linux"):
                xrandr = shutil.which("xrandr") or ""

                def left() -> None:
                    try:
                        refresh_rate.restore_left(marker, xrandr)
                    except Exception as e:
                        log.debug("refresh rate: what the last run left not put back: %s", e)
                self._refresh_job(left)
        except Exception as e:
            log.debug("refresh rate: what the last run left not looked at: %s", e)
        # Looked at only while a video fills a screen with the setting on
        # (_refresh_soon, from full screen's start): no timer while idle.
        self._rr_timer = QTimer(self)
        self._rr_timer.setInterval(LOOK_MS)
        self._rr_timer.timeout.connect(self._refresh_tick)

    def _refresh_soon(self) -> None:
        """A video began to fill a screen: looked at once a second while it
        does and the setting is on - the look stops the timer after."""
        timer = getattr(self, "_rr_timer", None)
        if timer is None or self._rr_jobs is None or not self._refresh_wanted():
            return
        if not timer.isActive():
            timer.start()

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

    def _refresh_fps(self) -> tuple[float | None, bool]:
        """The frame rate, and whether it is the container's own (else
        the player's estimate, which moves)."""
        p = getattr(self, "player", None)
        m = getattr(getattr(p, "video", None), "mpv", None)
        if m is None:
            return None, False
        for prop in ("container_fps", "estimated_vf_fps"):
            try:
                fps = refresh_rate.fps_ok(getattr(m, prop))
            except Exception:
                fps = None
            if fps is not None:
                return fps, prop == "container_fps"
        return None, False

    def _refresh_screen(self) -> str:
        """The screen the picture fills: the pop-out's while it is full
        screen (the docked player stays in the main window), else the
        player's own window's."""
        p = getattr(self, "player", None)
        pop = getattr(self, "_popout_win", None)
        if pop is not None and pop.isFullScreen():
            win = pop
        else:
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
            steady = getattr(self, "_rr_steady", None)
            if steady is not None:
                steady.reset()
            self._rr_steady_url = None
            timer = getattr(self, "_rr_timer", None)
            if timer is not None:
                timer.stop()
            return
        fps, own = self._refresh_fps()
        if fps is None:
            return
        screen = self._refresh_screen()
        done = self._rr_done
        if own:
            key = (p.current_url, screen, round(fps, 3))
        else:
            # An estimate: once per stream and screen, once it stands still.
            key = (p.current_url, screen, None)
            if key == done:
                return
            steady = getattr(self, "_rr_steady", None)
            if steady is None:
                steady = self._rr_steady = refresh_rate.Steady()
            if getattr(self, "_rr_steady_url", None) != p.current_url:
                self._rr_steady_url = p.current_url
                steady.reset()
            fps = steady.feed(fps)
            if fps is None:
                return
        if key == done:
            return
        self._rr_done = key
        display = self._refresh_display()
        if display is not None and done is not None and done[1] != screen:
            self._refresh_job(display.restore)      # the screen it left, as it was
        rate = round(fps, 3)
        if display is None or not screen or (screen, rate) in self._rr_failed:
            return

        def follow() -> None:
            if display.follow(screen, fps) is False:
                on_gui_thread(self._refresh_failed, screen, rate)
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

    def _refresh_shutdown(self, wait: float = 6.0) -> None:
        """The window closes: no more looks, and a screen still switched put
        back before the app is gone - waited for at most *wait* seconds
        (after that the file beside the settings puts it back at the next
        start)."""
        timer = getattr(self, "_rr_timer", None)
        if timer is not None:
            timer.stop()
        jobs, display = self._rr_jobs, self._rr_display
        self._rr_jobs = None
        if jobs is None:
            return
        try:
            if display is not None:
                jobs.submit(display.restore).result(timeout=wait)
        except Exception as e:
            log.warning("refresh rate: the screen not put back as the window closed (%s)",
                        type(e).__name__)
        jobs.shutdown(wait=False, cancel_futures=True)

    def _refresh_failed(self, screen: str, fps: float) -> None:
        if (screen, fps) not in self._rr_failed:
            self._rr_failed.add((screen, fps))
            self._flash_status(tr("refresh_failed"))
