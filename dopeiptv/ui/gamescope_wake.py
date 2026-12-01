"""Under gamescope the window draws while Steam's menu is open (#53).

gamescope (Steam's Gaming Mode) puts its own menu on the screen, and into
the stream, only with a frame the app in front draws (``paint_pipewire``,
ValveSoftware/gamescope#2125). A window that stays still draws none, so the
Xbox button's menu waited until something on screen changed.

As the menu opens, gamescope moves the pointer to it: the window gets
Leave, and Enter as the menu closes - with the cursor hidden too. From Leave
to Enter the window draws one pixel again about thirty times a second
(``FRAME_MS``), and a paused picture with it, for ``MOST_S`` at most in case
Enter never comes. Nothing runs while no menu is open, and nothing at all
outside gamescope (the window arms it only there: ``mw_tv._gamescope_arm``).
TV mode's clock (#50) and the paused picture's second (#51) stay beside it
on purpose: when Steam's input focus is stuck on its own window
(``STEAM_INPUT_FOCUS=1`` with the menu closed - seen in testing, cured by
restarting Steam), gamescope keeps the pointer on Steam's display, the
window never gets Leave, and only those once-a-second frames bring the menu
up. Do not take them out as redundant."""
from __future__ import annotations

import time
from typing import Callable

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QObject, QRect, QTimer
from PyQt6.QtWidgets import QApplication, QWidget

from ..core.log import log

#: One frame while the menu is up: about thirty a second, so moving around
#: in it follows each step.
FRAME_MS = 33
#: The longest it draws for one Leave, should Enter never come.
MOST_S = 300.0


class OverlayWake(QObject):
    """Draws a window again from the pointer leaving it until it comes back.

    ``watch`` a top-level window (the main window; every one that takes the
    focus after it is watched by itself). *paused_video* gives the paused
    picture to draw again with each frame, or None - it draws itself while it
    plays."""

    def __init__(self, parent: QObject | None = None, *,
                 paused_video: Callable[[], QWidget | None] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__(parent)
        self._paused_video = paused_video
        self._clock = clock
        self._left: QWidget | None = None
        self._until = 0.0
        self._since = 0.0
        self.frames = 0
        self._timer = QTimer(self)
        self._timer.setInterval(FRAME_MS)
        self._timer.timeout.connect(self._tick)
        app = QApplication.instance()
        if app is not None:
            app.focusWindowChanged.connect(self._focus_moved)

    @property
    def drawing(self) -> bool:
        return self._timer.isActive()

    def watch(self, window: QWidget) -> None:
        """Hear when the pointer leaves *window* and comes back (installing
        the filter again is no second one)."""
        if window is not None and not sip.isdeleted(window) and window.isWindow():
            window.installEventFilter(self)

    def _focus_moved(self, _win) -> None:
        # A dialog or another window of the app now in front: watched too.
        for w in QApplication.topLevelWidgets():
            if w.isVisible():
                self.watch(w)

    def eventFilter(self, obj, ev) -> bool:   # noqa: N802 - Qt's name
        t = ev.type()
        if t == QEvent.Type.Leave:
            if isinstance(obj, QWidget) and obj.isWindow():
                self._start(obj)
        elif t == QEvent.Type.Enter:
            self.stop("back")
        elif t in (QEvent.Type.Hide, QEvent.Type.Close) and obj is self._left:
            self.stop("hidden")
        return False

    def _start(self, window: QWidget) -> None:
        if not self._timer.isActive():
            self._since, self.frames = self._clock(), 0
            log.debug("gamescope: the pointer left the window - drawing it "
                      "while Steam's menu is up")
        self._left = window
        self._until = self._clock() + MOST_S
        self._timer.start()

    def stop(self, why: str = "") -> None:
        if self._timer.isActive():
            self._timer.stop()
            log.debug("gamescope: drawing stopped (%s) after %d frames in %.1f s",
                      why or "asked", self.frames, self._clock() - self._since)
        self._left = None

    def _tick(self) -> None:
        w = self._left
        if w is None or sip.isdeleted(w) or not w.isVisible():
            self.stop("gone")
            return
        if self._clock() >= self._until:
            self.stop("its most")
            return
        self.frames += 1
        # One pixel is a frame to gamescope: what changed on screen is its
        # own menu, which it draws itself over whatever the app hands it.
        w.update(QRect(0, 0, 1, 1))
        video = self._paused_video() if self._paused_video is not None else None
        if video is not None:
            # The picture's own surface - a window of its own over the
            # widgets - draws its last frame again.
            try:
                video.update()
            except RuntimeError:   # its widget already gone
                pass
