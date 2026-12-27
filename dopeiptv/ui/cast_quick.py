"""The short list a cast button opens (``CastList``): the devices, one click
and it plays there. What the cast window did beside that is here too - a new
search, a device added by its address -, so the window (ui/cast_dialog.py) is
left for choosing sound and subtitles first, and for what went wrong."""
from __future__ import annotations

from collections.abc import Callable, Iterable

from PyQt6.QtCore import QPoint, QSize, Qt
from PyQt6.QtGui import QAction, QColor, QCursor, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import QAbstractButton, QApplication, QMenu, QWidget

from ..core.workers import run_async
from ..i18n import tr
from .theme import P
from .widgets import paint_strip_glyph

#: Between the list and the button it belongs to.
GAP = 6


def device_icon(kind: str, dpr: float = 1.0, side: int = 16) -> QIcon:
    """A device in the list: "screen", "speaker" or "airplay"."""
    out = QIcon()
    for mode, ink in ((QIcon.Mode.Normal, P["text2"]), (QIcon.Mode.Active, P.get("on_accent", P["text"]))):
        pm = QPixmap(round(side * dpr), round(side * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        paint_strip_glyph(p, kind, float(side), QColor(ink))
        p.end()
        out.addPixmap(pm, mode)
    return out


def pressed_button(window: QWidget) -> QAbstractButton | None:
    """The window's button under the pointer: the one that was pressed."""
    at = QApplication.widgetAt(QCursor.pos())
    return at if isinstance(at, QAbstractButton) and at.window() is window else None


def place(window: QWidget, button: QAbstractButton | None, size: QSize) -> QPoint:
    """Where a list *size* large opens: over *button* (under it where there
    is no room), never on it and inside the window. With none, at the pointer
    - or, for a key or the command palette with the pointer elsewhere, in the
    window's middle."""
    if button is not None:
        corner = button.mapToGlobal(QPoint(0, 0))
        screen = button.screen().availableGeometry()
        x = min(corner.x(), window.mapToGlobal(QPoint(window.width(), 0)).x() - size.width() - GAP)
        y = corner.y() - size.height() - GAP
        if y < screen.top():
            y = corner.y() + button.height() + GAP
        return QPoint(max(screen.left(), x), y)
    at = QCursor.pos()
    return at if window.frameGeometry().contains(at) else window.mapToGlobal(window.rect().center())


class CastList(QMenu):
    """*names*: the devices to offer, asked again after a search; *kind*: what
    each is (device_icon). ``choose`` gives a device's name, ``MORE`` for the
    cast window, ``ADD`` to add a device, or "" for nothing."""

    MORE, ADD = "\0more", "\0add"

    def __init__(self, window: QWidget, names: Callable[[], Iterable[str]], kind: Callable[[str], str],
                 scan: Callable[[], list[str]], found: Callable[[list[str]], None]) -> None:
        super().__init__(window)
        self.setStyleSheet("QMenu::icon { padding-left: 10px; } QMenu::item { padding: 6px 22px 6px 10px; }")
        self._window, self._names, self._kind = window, names, kind
        self._scan, self._found = scan, found
        self._button = pressed_button(window)
        self._rows: dict[QAction, str] = {}
        self._again: QAction | None = None
        self._searching, self._said = False, ""
        self._fill()
        if not self._rows_of_devices():
            self.search()

    def _rows_of_devices(self) -> list[QAction]:
        return [a for a, name in self._rows.items() if name not in (self.MORE, self.ADD)]

    def _fill(self) -> None:
        self.clear()
        self._rows = {}
        self.addAction(tr("cast_title")).setEnabled(False)
        for name in self._names():
            row = self.addAction(device_icon(self._kind(name), self.devicePixelRatioF()), name.replace("&", "&&"))
            row.setIconVisibleInMenu(True)
            self._rows[row] = name
        if self._said:
            self.addAction(self._said).setEnabled(False)
        self.addSeparator()
        self._again = self.addAction(tr("cast_scanning") if self._searching else tr("cast_rescan"))
        self._again.setEnabled(not self._searching)
        self._rows[self.addAction(tr("cast_add_by_address"))] = self.ADD
        self._rows[self.addAction(tr("cast_more_choices"))] = self.MORE
        devices = self._rows_of_devices()
        if devices:
            self.setActiveAction(devices[0])

    def search(self) -> None:
        """The network is asked, the list open meanwhile."""
        if self._searching:
            return
        self._searching, self._said = True, ""
        self._fill()
        found = self._found

        def done(names: list[str]) -> None:
            found(list(names or []))            # kept, the list open or not
            self._searched("" if names else tr("cast_none_found"))

        run_async(self._window.pool, self._scan, done,          # type: ignore[attr-defined]
                  lambda msg: self._searched(tr("cast_scan_failed", msg=msg)))

    def _searched(self, said: str) -> None:
        try:
            self._searching, self._said = False, said
            self._fill()
            if self.isVisible():
                self.resize(self.sizeHint())
                if self._button is not None:
                    self.move(place(self._window, self._button, self.sizeHint()))
        except RuntimeError:
            pass                                # closed while it searched

    def _keeps_open(self, row: QAction | None) -> bool:
        if row is None or row is not self._again:
            return False
        self.search()
        return True

    def mouseReleaseEvent(self, e) -> None:
        if not self._keeps_open(self.actionAt(e.position().toPoint())):
            super().mouseReleaseEvent(e)

    def keyPressEvent(self, e) -> None:
        if e.key() not in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space) \
                or not self._keeps_open(self.activeAction()):
            super().keyPressEvent(e)

    def choose(self) -> str:
        got = self.exec(place(self._window, self._button, self.sizeHint()))
        name = self._rows.get(got, "") if got is not None else ""
        self.deleteLater()
        return name
