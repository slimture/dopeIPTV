"""Settings > Home server's own pieces, pure presentation: a tile that
offers one way - its drawn icon, its name, a line of what it does and one
button (``Tile``) -, the tiles side by side as the room allows and one
under another on a narrow page, each row as tall as its tallest (``TileRow``,
``TileLayout``), and the line at the top of a server's section that says how
it stands - a dot, its words, its buttons (``StatusHead``). Every word
plain text, every control named for a screen reader, mirrored right to
left."""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import QPointF, QRect, QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLayout, QPushButton, QSizePolicy, QStyle, QVBoxLayout,
    QWidget, QWidgetItem,
)

from .list_place import line_of
from .theme import P

#: The icon's tile, and the icon on it.
BADGE, ICON = 40, 22
#: Room between tiles.
GAP = 12
#: A tile's narrowest: fewer side by side below it.
TILE_MIN = 210

#: How a server stands, as its dot says it.
OK, WAIT, BAD, OFF = "ok", "wait", "bad", "off"


def _label(text: str, name: str) -> QLabel:
    label = QLabel(line_of([text]))
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setObjectName(name)
    return label


class Badge(QWidget):
    """A drawn icon (settings_ui's page icons) on a soft square of the
    accent."""

    def __init__(self, kind: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.kind = kind
        self.setFixedSize(BADGE, BADGE)

    def paintEvent(self, _event: Any) -> None:  # noqa: N802 - Qt hook
        from .settings_ui import _own_icon
        pr = QPainter(self)
        pr.setRenderHint(QPainter.RenderHint.Antialiasing)
        wash = QColor(P["accent"])
        wash.setAlphaF(0.16)
        pr.setPen(Qt.PenStyle.NoPen)
        pr.setBrush(wash)
        pr.drawRoundedRect(QRectF(0, 0, BADGE, BADGE), 10, 10)
        pm = _own_icon(self.kind, ICON, P["accent"])
        if pm is not None:
            at = (BADGE - ICON) / 2
            pr.drawPixmap(QPointF(at, at), pm)


class Tile(QFrame):
    """One way to do something: *icon* (a drawn kind), *title*, *text* and
    the button that does it (*action*; *primary* on the accent)."""

    def __init__(self, icon: str, title: str, text: str, action: str,
                 primary: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("HomeTile")
        col = QVBoxLayout(self)
        col.setContentsMargins(18, 16, 18, 16)
        col.setSpacing(6)
        self.badge = Badge(icon, self)
        col.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignLeading)
        col.addSpacing(4)
        self.title = _label(title, "HomeTileTitle")
        self.text = _label(text, "HomeTileText")
        col.addWidget(self.title)
        col.addWidget(self.text)
        col.addStretch(1)
        col.addSpacing(6)
        self.button = QPushButton(action)
        if primary:
            self.button.setObjectName("Primary")
        self.button.setAccessibleName(action)
        self.button.setAccessibleDescription(f"{title}. {text}")
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.button)
        row.addStretch(1)
        col.addLayout(row)
        policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)


class TileLayout(QLayout):
    """Tiles in even columns - as many as fit at TILE_MIN, no more than
    there are, none alone on a last row (``columns``) - in rows as tall as
    their tallest; a hidden tile takes no place."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._items: list[Any] = []
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item: Any) -> None:  # noqa: N802 - Qt's name
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, i: int) -> Any:  # noqa: N802 - Qt's name
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i: int) -> Any:  # noqa: N802 - Qt's name
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self) -> Qt.Orientation:  # noqa: N802 - Qt's name
        return Qt.Orientation.Horizontal

    def hasHeightForWidth(self) -> bool:  # noqa: N802 - Qt's name
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 - Qt's name
        return self._arrange(QRect(0, 0, width, 0), False)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802 - Qt's name
        super().setGeometry(rect)
        self._arrange(rect, True)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt's name
        n = max(1, len(self._shown()))
        width = n * TILE_MIN + (n - 1) * GAP
        return QSize(width, self.heightForWidth(width))

    def minimumSize(self) -> QSize:  # noqa: N802 - Qt's name
        # Its height side by side, the least it takes: one under another they
        # need more, which heightForWidth says - asked for here at every
        # width, the page scrolled on into an empty half screen.
        return QSize(TILE_MIN, self.sizeHint().height())

    def _shown(self) -> list[Any]:
        return [it for it in self._items if not it.isEmpty()]

    def columns(self, width: int) -> int:
        """How many tiles side by side at *width* - never one tile alone
        on a last row under three or more (four tiles two by two, not
        three and one)."""
        n = len(self._shown())
        fit = max(1, (width + GAP) // (TILE_MIN + GAP))
        cols = max(1, min(n, fit))
        while cols > 2 and n % cols == 1:
            cols -= 1
        return cols

    def _arrange(self, rect: QRect, apply: bool) -> int:
        items = self._shown()
        if not items:
            return 0
        cols = self.columns(rect.width())
        col_w = (rect.width() - GAP * (cols - 1)) / cols
        parent = self.parentWidget()
        direction = parent.layoutDirection() if parent is not None else Qt.LayoutDirection.LeftToRight
        y = rect.y()
        for start in range(0, len(items), cols):
            row = items[start:start + cols]
            height = 0
            for it in row:
                h = it.heightForWidth(int(col_w)) if it.hasHeightForWidth() else -1
                height = max(height, h if h > 0 else it.sizeHint().height(),
                             it.minimumSize().height())
            if apply:
                for k, it in enumerate(row):
                    x = rect.x() + round(k * (col_w + GAP))
                    place = QRect(x, y, int(col_w), height)
                    it.setGeometry(QStyle.visualRect(direction, rect, place))
            y += height + GAP
        return y - GAP - rect.y()


class TileRow(QWidget):
    """The tiles of one choice, in a TileLayout."""

    def __init__(self, tiles: list[Tile], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.tiles = list(tiles)
        lay = TileLayout(self)
        for tile in self.tiles:
            lay.addItem(QWidgetItem(tile))
            tile.setParent(self)
        policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def hasHeightForWidth(self) -> bool:  # noqa: N802 - Qt's name
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 - Qt's name
        lay = self.layout()
        return lay.heightForWidth(width) if lay is not None else 0

    def show_tile(self, tile: Tile, on: bool) -> None:
        """*tile* shown or not, the rest laid out again."""
        if tile.isHidden() == on:
            tile.setVisible(on)
            self.updateGeometry()


class Dot(QWidget):
    """How a server stands, as a dot in a soft ring of its colour: the
    theme's green running, its warning colour starting, its red stopped by
    a fault, muted off."""

    SIDE = 22

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state = OFF
        self.setFixedSize(self.SIDE, self.SIDE)

    def set_state(self, state: str) -> None:
        if state != self.state:
            self.state = state
            self.update()

    def paintEvent(self, _event: Any) -> None:  # noqa: N802 - Qt hook
        colour = QColor(P.get({OK: "ok", WAIT: "warn", BAD: "error"}.get(self.state, "muted"),
                              P["muted"]))
        pr = QPainter(self)
        pr.setRenderHint(QPainter.RenderHint.Antialiasing)
        pr.setPen(Qt.PenStyle.NoPen)
        ring = QColor(colour)
        ring.setAlphaF(0.22)
        pr.setBrush(ring)
        pr.drawEllipse(QRectF(0, 0, self.SIDE, self.SIDE))
        pr.setBrush(colour)
        pr.drawEllipse(QRectF(5, 5, self.SIDE - 10, self.SIDE - 10))


class StatusHead(QWidget):
    """The top of a server's section: its dot, what it is doing in a few
    words and a line under them, and its buttons at the end (``add``)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 8, 0, 8)
        row.setSpacing(14)
        self.dot = Dot(self)
        row.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignVCenter)
        text = QVBoxLayout()
        text.setSpacing(2)
        self.title = _label("", "HomeHeadTitle")
        self.line = _label("", "HomeHeadLine")
        text.addWidget(self.title)
        text.addWidget(self.line)
        row.addLayout(text, 1)
        self.tools = QHBoxLayout()
        self.tools.setSpacing(10)
        row.addLayout(self.tools)

    def add(self, widget: QWidget) -> None:
        self.tools.addWidget(widget, 0, Qt.AlignmentFlag.AlignVCenter)

    def set_state(self, state: str, title: str, line: str) -> None:
        self.dot.set_state(state)
        for label, words in ((self.title, line_of([title])), (self.line, line_of([line]))):
            if label.text() != words:
                label.setText(words)
        self.line.setVisible(bool(line))
        self.setAccessibleName(title)
        self.setAccessibleDescription(line)
