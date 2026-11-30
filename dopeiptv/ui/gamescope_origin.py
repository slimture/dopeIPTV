"""Under gamescope every window at the screen's top-left corner (#60).

Gamescope - Steam's Gaming Mode - shows the window that has the focus alone,
scaled to the screen, and composites it and the pointer it draws as if the
window stood at the screen's origin: a window's own X11 position is ignored
there (steamcompmgr.cpp's ``MouseCursor::paint``: "Compositing ignores the
focused window's X11 origin"). The pointer the person moves lands shifted by
that position, so a click went that far from what was under the pointer - by
the main window's +96,+54, by Settings' +430,+87, scaled up hundreds of
pixels on the screen. A window kept at 0,0 has nothing to be shifted by.

``OriginKeeper`` watches the application's windows as they show and move and
puts each one that is not full screen at 0,0: the main window, Settings,
every dialog and question, the pop-out, multiview. Popups, tooltips and a
splash are left where Qt puts them - they open against their window, which
is now at the origin. Nothing outside gamescope: the window arms it only
there (``mw_tv._gamescope_arm``), beside the menu's wake (gamescope_wake.py).
"""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QObject, QPoint, Qt
from PyQt6.QtWidgets import QApplication, QWidget

from ..core.log import log

#: Windows left where Qt puts them: they open against the window they belong
#: to, and gamescope shows them with it.
LEFT_ALONE = (Qt.WindowType.Popup, Qt.WindowType.ToolTip, Qt.WindowType.SplashScreen,
              Qt.WindowType.Desktop)


class OriginKeeper(QObject):
    """An application-wide event filter that keeps every window at 0,0
    (module docstring). ``install`` puts it on the application once."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._placing = False
        self._said = False

    def install(self) -> None:
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
            for w in QApplication.topLevelWidgets():
                if w.isVisible():
                    self.place(w)

    def eventFilter(self, obj, event) -> bool:      # noqa: N802 - Qt's name
        if event.type() in (QEvent.Type.Show, QEvent.Type.Move):
            if isinstance(obj, QWidget) and obj.isWindow():
                self.place(obj)
        return False

    def place(self, w: QWidget) -> bool:
        """*w* at 0,0 unless it is one to leave alone, full screen, or there
        already; True when it was moved."""
        if self._placing:
            return False
        try:
            if w.windowType() in LEFT_ALONE or w.isFullScreen() or w.isMaximized():
                return False
            if w.frameGeometry().topLeft() == QPoint(0, 0):
                return False
            self._placing = True
            try:
                w.move(0, 0)
            finally:
                self._placing = False
        except RuntimeError:            # deleted under us
            return False
        if not self._said:
            self._said = True
            log.info("gamescope: windows kept at the screen's corner - the pointer "
                     "lines up with what is under it (#60)")
        return True
