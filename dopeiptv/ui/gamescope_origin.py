"""Under gamescope every window at the screen's top-left corner (#60).

Gamescope - Steam's Gaming Mode - shows the window that has the focus alone,
scaled to the screen, and composites it and the pointer it draws as if the
window stood at the screen's origin: a window's own X11 position is ignored
there (steamcompmgr.cpp's ``MouseCursor::paint``: "Compositing ignores the
focused window's X11 origin"). The pointer the person moves lands shifted by
that position, so a click went that far from what was under the pointer - by
the main window's +96,+54, by Settings' +430,+87, scaled up hundreds of
pixels on the screen. A window kept at 0,0 has nothing to be shifted by.

A window at 0,0 but smaller than the screen was still off: gamescope scales
it up and centres it between bars (Settings, 1040x918, drawn 1223x1080 at
+348+0), and the pointer missed by that too, while the main window - the
screen's size, shown as it is - lined up. So a window that may grow to the
screen's size is given it: gamescope shows it unscaled, at the origin. One
at least half the screen wide (``WIDE``: Settings) fills it; a narrower one -
About, a question - would look stretched, so its window takes the screen
while what it holds keeps its own size in the middle (``padding``: margins of
the window's own, taken off again as it changes).

A window of a fixed size - ui/message_box.py's questions fix theirs as they
show - is no exception: under gamescope its cap is lifted (``uncap``) and its
fixed size is the size it keeps in the middle. Its own sizing runs in its
showEvent, after the application's filter has seen the Show, so a window is
placed again once that has run.

``OriginKeeper`` watches the application's windows as they show, move and
resize, and puts each one that is not full screen at 0,0 at the screen's
size: the main window, Settings, every dialog and question, the pop-out,
multiview. Popups, tooltips and a splash are left
where Qt puts them - they open against their window, which is now at the
origin. Nothing outside gamescope: the window arms it only there
(``mw_tv._gamescope_arm``), beside the menu's wake (gamescope_wake.py). The
sizes it gives are not kept as the person's (``keeps_sizes``).
"""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QMargins, QObject, QPoint, QRect, QSize, Qt, QTimer
from PyQt6.QtWidgets import QApplication, QWidget

from ..core.log import log

#: Windows left where Qt puts them: they open against the window they belong
#: to, and gamescope shows them with it.
LEFT_ALONE = (Qt.WindowType.Popup, Qt.WindowType.ToolTip, Qt.WindowType.SplashScreen,
              Qt.WindowType.Desktop)
#: A window at least this share of the screen's width fills the screen; a
#: narrower one keeps its size in the middle of a window that does.
WIDE = 0.5
#: The margins the keeper gave a window (a property of the window's own).
PAD = "_gamescope_pad"
#: Qt's "no limit" for a widget's size.
QWIDGETSIZE_MAX = 16777215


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
        kind = event.type()
        if kind in (QEvent.Type.Show, QEvent.Type.Move, QEvent.Type.Resize):
            if isinstance(obj, QWidget) and obj.isWindow():
                if kind == QEvent.Type.Show:
                    # Once its own showEvent has sized it (message_box): placed
                    # before, its margins would count in the size it fixes.
                    QTimer.singleShot(0, lambda w=obj: self.place(w))
                elif obj.isVisible():
                    self.place(obj)
        return False

    def place(self, w: QWidget) -> bool:
        """*w* at 0,0 - the screen's size when it may be that large - unless
        it is one to leave alone, full screen, or there already; True when it
        was moved or sized."""
        if self._placing:
            return False
        try:
            if w.windowType() in LEFT_ALONE or w.isFullScreen() or w.isMaximized():
                return False
            screen = w.screen()
            whole = screen.geometry() if screen is not None else QRect()
            frame = w.frameGeometry()
            had = _pad_of(w)
            pad = had
            if whole.isEmpty():
                target = QRect(QPoint(0, 0), frame.size())
            else:
                target = QRect(QPoint(0, 0), whole.size())
                own = QSize(frame.width() - had.left() - had.right(),
                            frame.height() - had.top() - had.bottom())
                if own.width() <= 0 or own.height() <= 0:
                    own = frame.size()      # made smaller than its margins: its size
                pad = padding(own, whole.size())
            capped = not fits(w.maximumSize(), target.size())
            if frame == target and pad == had and not capped:
                return False
            self._placing = True
            try:
                if capped:
                    uncap(w)
                if pad != had:
                    w.setContentsMargins(w.contentsMargins() - had + pad)
                    w.setProperty(PAD, (pad.left(), pad.top(), pad.right(), pad.bottom()))
                frame = w.frameGeometry()
                if target.size() != frame.size():
                    # The frame's size is the target's: whatever border the
                    # window has (none under gamescope) comes off its inside.
                    w.resize(target.size() - (frame.size() - w.geometry().size()))
                w.move(0, 0)
            finally:
                self._placing = False
        except RuntimeError:            # deleted under us
            return False
        if not self._said:
            self._said = True
            log.info("gamescope: windows kept at the screen's corner and size - the "
                     "pointer lines up with what is under it (#60)")
        return True


def keeps_sizes(env=None) -> bool:
    """Whether a window's size and place are the person's, to be kept for the
    next time (the main window's, the pop-out's, multiview's): not under
    gamescope, where the keeper gives every window the screen's - kept, they
    would open that large on the desktop afterwards (a Steam Deck's desktop
    mode)."""
    from .tv_mode import under_gamescope
    return not under_gamescope(env)


def padding(own: QSize, screen: QSize) -> QMargins:
    """The margins that keep a window's own size *own* in the middle of the
    screen - none for one at least ``WIDE`` of its width, which fills it."""
    if own.width() >= screen.width() * WIDE:
        return QMargins()
    dx = max(0, screen.width() - own.width())
    dy = max(0, screen.height() - own.height())
    return QMargins(dx // 2, dy // 2, dx - dx // 2, dy - dy // 2)


def uncap(w: QWidget) -> None:
    """*w* free to be as large as the screen: a fixed size of its own is the
    size it keeps in the middle (``padding``), not its window's."""
    w.setMaximumSize(QWIDGETSIZE_MAX, QWIDGETSIZE_MAX)


def _pad_of(w: QWidget) -> QMargins:
    """The margins the keeper gave *w* before - none it did not."""
    got = w.property(PAD)
    if isinstance(got, (tuple, list)) and len(got) == 4:
        return QMargins(*(int(v) for v in got))
    return QMargins()


def fits(most: QSize, screen: QSize) -> bool:
    """Whether a window that may be at most *most* may be the screen's size
    *screen* - none for a screen of no size."""
    return (screen.width() > 0 and screen.height() > 0
            and most.width() >= screen.width() and most.height() >= screen.height())
