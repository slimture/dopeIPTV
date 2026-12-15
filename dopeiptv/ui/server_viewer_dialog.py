"""Who this computer is on the paired home server, asked (ui/mw_music_viewer.py
opens it and acts on the answer; core/server_viewer.py reads the profiles):
the household's profiles as the server has them, as the tiles of "Who's
watching?" - an avatar and a name, "PIN" under one with a PIN, "Kids" under
a kids profile -, the one this computer is now marked; arrows move between
them, Enter or a click picks one. It only shows and says which was picked
(``picked``): nothing is asked of the server here, and no PIN.
"""
from __future__ import annotations

from typing import Any

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QKeyEvent, QPainter, QPaintEvent, QPen
from PyQt6.QtWidgets import QDialog, QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from ..i18n import tr
from .profiles_ui import ProfileTile
from .theme import P, ink_on

#: An avatar's side, the tiles in a row, and the most shown.
SIDE = 88
COLUMNS = 4
MOST = 12


class ViewerTile(ProfileTile):
    """A profile of the server's; the one this computer is has a check on
    its avatar's corner."""

    def __init__(self, viewer: Any, current: bool, parent=None) -> None:
        super().__init__(viewer, SIDE, parent)
        self.current = current
        tags = [t for t, on in ((tr("profile_kids_tag"), viewer.kids),
                                (tr("profile_pin_on"), viewer.has_pin),
                                (tr("profile_in_use"), current)) if on]
        self.setAccessibleDescription(", ".join(tags))

    def paintEvent(self, e: QPaintEvent) -> None:
        super().paintEvent(e)
        if not self.current:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        x = (self.width() - SIDE) / 2
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        box = QRectF(x - 4 if rtl else x + SIDE - 20, 14 + SIDE - 20, 24, 24)
        p.setPen(QPen(QColor(P["bg"]), 3))
        p.setBrush(QColor(P["accent"]))
        p.drawEllipse(box)
        p.setPen(QPen(QColor(ink_on(P["accent"])), 2.2, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        c = box.center()
        p.drawPolyline(QPointF(c.x() - 5, c.y()), QPointF(c.x() - 1.5, c.y() + 3.5),
                       QPointF(c.x() + 5, c.y() - 3.5))
        p.end()


class ViewerDialog(QDialog):
    """The household's profiles on the server *name*; ``picked`` is the one
    chosen once it is accepted (None when closed)."""

    #: Left and Right are its own, never a seek of what plays
    #: (media/embedded.sideways_view).
    takes_sideways = True

    def __init__(self, parent, name: str, viewers: Any, current: str = "") -> None:
        super().__init__(parent)
        self.picked: Any = None
        self.setWindowTitle(tr("hs_viewer_title"))
        col = QVBoxLayout(self)
        col.setContentsMargins(28, 24, 28, 20)
        col.setSpacing(8)
        head = QLabel(tr("hs_viewer_title"))
        head.setStyleSheet(f"font-size:18px; font-weight:700; color:{P['text']};")
        head.setAlignment(Qt.AlignmentFlag.AlignCenter)
        col.addWidget(head)
        self.intro = QLabel(tr("hs_viewer_intro", name=name))
        self.intro.setTextFormat(Qt.TextFormat.PlainText)      # a server's name: never markup
        self.intro.setWordWrap(True)
        self.intro.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.intro.setStyleSheet(f"font-size:13px; color:{P['text2']};")
        col.addWidget(self.intro)
        col.addSpacing(10)
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(4)
        self.tiles: list[ViewerTile] = []
        items = list(viewers)[:MOST]
        self._cols = min(COLUMNS, max(1, len(items)))
        for i, v in enumerate(items):
            tile = ViewerTile(v, v.id == current)
            tile.clicked.connect(lambda _c=False, t=tile: self._pick(t))
            grid.addWidget(tile, i // self._cols, i % self._cols)
            self.tiles.append(tile)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addLayout(grid)
        row.addStretch(1)
        col.addLayout(row)
        col.addSpacing(6)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel = QPushButton(tr("common_cancel"))
        self.cancel.setAutoDefault(False)
        self.cancel.clicked.connect(self.reject)
        buttons.addWidget(self.cancel)
        col.addLayout(buttons)
        self.setMinimumWidth(max(420, self._cols * (SIDE + 44) + 56))
        first = next((t for t in self.tiles if t.current), self.tiles[0] if self.tiles else None)
        if first is not None:
            first.setFocus(Qt.FocusReason.OtherFocusReason)

    def _pick(self, tile: ViewerTile) -> None:
        self.picked = tile.profile
        self.accept()

    def keyPressEvent(self, e: QKeyEvent) -> None:
        fw = self.focusWidget()
        cur = next((i for i, t in enumerate(self.tiles) if t is fw), None)
        step = {Qt.Key.Key_Left.value: -1, Qt.Key.Key_Right.value: 1,
                Qt.Key.Key_Up.value: -self._cols, Qt.Key.Key_Down.value: self._cols}.get(e.key())
        if step is not None and self.tiles:
            if self.layoutDirection() == Qt.LayoutDirection.RightToLeft and abs(step) == 1:
                step = -step
            if cur is None:
                self.tiles[0].setFocus()
            elif 0 <= cur + step < len(self.tiles):
                self.tiles[cur + step].setFocus()
            elif step == self._cols:
                self.cancel.setFocus()
            return
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space) and cur is not None:
            self._pick(self.tiles[cur])
            return
        super().keyPressEvent(e)
