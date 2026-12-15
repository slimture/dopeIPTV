"""Edit folder: a favourites folder's name, icon, colour and lock in one
window (ui/mw_fav_folders.py opens it and puts the answer in place - in
every source that holds the folder, all or none).

``FolderDialog(parent, name, look, ...)``: the name in a field (a name
another folder has says the two become one), the icon - none, one of the
app's drawn ones (core/fav_look.ICONS) or an emoji typed or pasted -, the
colour - none or one of the theme's accents - and, for a folder of
channels, whether the PIN locks it. A preview shows the folder as the lists
will. Each set of choices is one Tab stop, the arrow keys choose in it
(``ChoiceGrid``); every word is plain text. After ``exec()``: ``name``,
``look``, ``locked``."""

from __future__ import annotations

from typing import Callable, Sequence

from PyQt6.QtCore import QPointF, QRect, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QKeyEvent, QMouseEvent, QPainter, QPaintEvent, QPen
from PyQt6.QtWidgets import (QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QLineEdit,
                             QVBoxLayout, QWidget)

from ..core import fav_look
from ..core.fav_look import Look
from ..i18n import tr
from . import fav_icons
from .theme import ACCENTS, P, corner_radius


class ChoiceGrid(QWidget):
    """A set of choices painted as cells in rows of *columns*: one Tab stop,
    the arrow keys (Home, End) and a click choose, the one chosen ringed, a
    screen reader told "<label>: <its words>". *paint(p, rect, key)* draws a
    cell; *words(key)* names it."""

    #: Left and Right are its own, never a seek of what plays
    #: (media/embedded.sideways_view).
    takes_sideways = True

    changed = pyqtSignal(str)

    def __init__(self, label: str, keys: Sequence[str], columns: int, cell: int,
                 paint: Callable[[QPainter, QRectF, str], None],
                 words: Callable[[str], str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.label, self.keys, self.columns, self.cell = label, list(keys), columns, cell
        self._paint, self._words = paint, words
        self.current = self.keys[0] if self.keys else ""
        self.gap = 6
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._name()

    def rows(self) -> int:
        return (len(self.keys) + self.columns - 1) // self.columns

    def sizeHint(self) -> QSize:
        cols = min(self.columns, len(self.keys))
        return QSize(cols * self.cell + (cols - 1) * self.gap + 4,
                     self.rows() * self.cell + (self.rows() - 1) * self.gap + 4)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def set_current(self, key: str, say: bool = False) -> None:
        if key not in self.keys or key == self.current:
            return
        self.current = key
        self._name()
        self.update()
        if say:
            self.changed.emit(key)

    def _name(self) -> None:
        self.setAccessibleName(f"{self.label}: {self._words(self.current)}")

    def cell_rect(self, i: int) -> QRect:
        r, c = divmod(i, self.columns)
        x = 2 + c * (self.cell + self.gap)
        if self.layoutDirection() == Qt.LayoutDirection.RightToLeft:
            x = self.width() - x - self.cell
        return QRect(x, 2 + r * (self.cell + self.gap), self.cell, self.cell)

    def _at(self, pos) -> str:
        for i, key in enumerate(self.keys):
            if self.cell_rect(i).contains(pos):
                return key
        return ""

    def mousePressEvent(self, e: QMouseEvent) -> None:
        key = self._at(e.position().toPoint())
        if key:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.set_current(key, say=True)
            self.setToolTip(self._words(key))
        else:
            super().mousePressEvent(e)

    def keyPressEvent(self, e: QKeyEvent) -> None:
        if not self.keys:
            return super().keyPressEvent(e)
        i = self.keys.index(self.current) if self.current in self.keys else 0
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        step = {Qt.Key.Key_Left: 1 if rtl else -1, Qt.Key.Key_Right: -1 if rtl else 1,
                Qt.Key.Key_Up: -self.columns, Qt.Key.Key_Down: self.columns}.get(Qt.Key(e.key()))
        if step is not None:
            j = i + step
            if 0 <= j < len(self.keys):
                self.set_current(self.keys[j], say=True)
            return
        if e.key() == Qt.Key.Key_Home:
            self.set_current(self.keys[0], say=True)
            return
        if e.key() == Qt.Key.Key_End:
            self.set_current(self.keys[-1], say=True)
            return
        super().keyPressEvent(e)

    def paintEvent(self, _e: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        radius = corner_radius(9)
        for i, key in enumerate(self.keys):
            rect = QRectF(self.cell_rect(i))
            chosen = key == self.current
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(P["sel"] if chosen else P["btn"]))
            p.drawRoundedRect(rect, radius, radius)
            self._paint(p, rect, key)
            if chosen:
                ring = QColor(P["accent"] if self.hasFocus() else P["text2"])
                p.setPen(QPen(ring, 2))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(rect.adjusted(1, 1, -1, -1), radius, radius)
        p.end()


class FolderBadge(QWidget):
    """The folder as the lists show it: its icon on its colour (or the
    page's surface), its initials while it has no icon."""

    def __init__(self, side: int = 56, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.side = side
        self.look = Look()
        self.title = ""
        self.setFixedSize(side, side)

    def set_folder(self, title: str, look: Look) -> None:
        self.title, self.look = title, look
        self.setAccessibleName(" ".join(x for x in (title, fav_icons.words_of(look)) if x))
        self.update()

    def paintEvent(self, _e: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint_badge(p, QRectF(0, 0, self.side, self.side), self.look, self.title)
        p.end()


def paint_badge(p: QPainter, rect: QRectF, look: Look, title: str = "",
                radius: float | None = None) -> None:
    """A folder's badge in *rect*: its colour as the tile - the page's own
    surface for none - and its icon in the ink that reads on it, an emoji
    as itself, the folder's initials while it has no icon."""
    colours = fav_icons.badge_colours(look)
    fill, ink = colours if colours is not None else (QColor(P["btn"]), QColor(P["text2"]))
    r = radius if radius is not None else corner_radius(rect.width() * 0.24)
    p.save()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(fill)
    p.drawRoundedRect(rect, r, r)
    inner = rect.adjusted(rect.width() * 0.22, rect.height() * 0.22,
                          -rect.width() * 0.22, -rect.height() * 0.22)
    if not fav_icons.paint_icon(p, inner, look, ink):
        from .media_cards import initials_of
        font = QFont(p.font())
        font.setPixelSize(max(8, round(rect.height() * 0.36)))
        font.setBold(True)
        p.setFont(font)
        p.setPen(ink)
        p.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), initials_of(title or "?"))
    p.restore()


def _hint(text: str) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setStyleSheet(f"color:{P['muted']}; font-size:12px; background:transparent;")
    return label


def _heading(text: str) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setStyleSheet(f"color:{P['text']}; font-weight:600; background:transparent;")
    return label


#: The icon grid's choices: none first, then the drawn icons. An emoji is
#: chosen in its own field.
NONE = ""
EMOJI = "\x00emoji"


class FolderDialog(QDialog):
    """Edit folder: see the module's words. *others*: the other folders'
    names (a name one of them has merges the two); *lockable*: the folder
    holds channels (or is locked) - the lock is offered."""

    def __init__(self, parent: QWidget | None, name: str, look: Look,
                 others: Sequence[str] = (), lockable: bool = False,
                 locked: bool = False) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("fav_edit_title"))
        self.setMinimumWidth(460)
        self._others = {n.casefold(): n for n in others if n != name}
        self.name, self.look, self.locked = name, look, locked
        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        top = QHBoxLayout()
        self.badge = FolderBadge(56)
        top.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignTop)
        top.addSpacing(8)
        name_col = QVBoxLayout()
        name_col.addWidget(_heading(tr("fav_edit_name")))
        self.name_field = QLineEdit(name)
        self.name_field.setMaxLength(fav_look.NAME_MAX)
        self.name_field.setAccessibleName(tr("fav_edit_name"))
        self.name_field.textChanged.connect(self._sync)
        name_col.addWidget(self.name_field)
        self.name_note = _hint("")
        self.name_note.hide()
        name_col.addWidget(self.name_note)
        top.addLayout(name_col, 1)
        lay.addLayout(top)

        lay.addSpacing(4)
        lay.addWidget(_heading(tr("fav_edit_icon")))
        self.icons = ChoiceGrid(tr("fav_edit_icon"), [NONE, *fav_look.ICONS], 7, 40,
                                self._paint_icon, self._icon_words)
        self.icons.set_current(look.icon if look.drawn else NONE)
        self.icons.changed.connect(self._icon_picked)
        lay.addWidget(self.icons, 0, Qt.AlignmentFlag.AlignLeft)
        erow = QHBoxLayout()
        elabel = QLabel(tr("fav_edit_emoji"))
        elabel.setTextFormat(Qt.TextFormat.PlainText)
        erow.addWidget(elabel)
        self.emoji = QLineEdit(look.emoji)
        self.emoji.setMaxLength(fav_look.EMOJI_MAX)
        self.emoji.setFixedWidth(120)
        self.emoji.setPlaceholderText(tr("fav_edit_emoji_hint"))
        self.emoji.setAccessibleName(tr("fav_edit_emoji"))
        self.emoji.textChanged.connect(self._emoji_typed)
        erow.addWidget(self.emoji)
        erow.addStretch(1)
        lay.addLayout(erow)
        self.emoji_note = _hint(tr("fav_edit_emoji_bad"))
        self.emoji_note.setStyleSheet(f"color:{P['error']}; font-size:12px; background:transparent;")
        self.emoji_note.hide()
        lay.addWidget(self.emoji_note)

        lay.addSpacing(4)
        lay.addWidget(_heading(tr("fav_edit_colour")))
        self.colours = ChoiceGrid(tr("fav_edit_colour"), [NONE, *fav_look.ACCENTS], 11, 30,
                                  self._paint_colour, self._colour_words)
        self.colours.set_current(look.accent or NONE)
        self.colours.changed.connect(lambda _k: self._sync())
        lay.addWidget(self.colours, 0, Qt.AlignmentFlag.AlignLeft)

        self.lock_box = None
        if lockable:
            from .settings_ui import ToggleSwitch
            lay.addSpacing(4)
            lrow = QHBoxLayout()
            lcol = QVBoxLayout()
            lcol.addWidget(_heading(tr("fav_edit_lock")))
            lcol.addWidget(_hint(tr("fav_edit_lock_hint")))
            lrow.addLayout(lcol, 1)
            self.lock_box = ToggleSwitch(locked)
            self.lock_box.setAccessibleName(tr("fav_edit_lock"))
            lrow.addWidget(self.lock_box, 0, Qt.AlignmentFlag.AlignVCenter)
            lay.addLayout(lrow)

        self.error = QLabel("")
        self.error.setTextFormat(Qt.TextFormat.PlainText)
        self.error.setStyleSheet(f"color:{P['error']};")
        self.error.hide()
        lay.addWidget(self.error)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Save
                               | QDialogButtonBox.StandardButton.Cancel)
        box.accepted.connect(self._save)
        box.rejected.connect(self.reject)
        lay.addWidget(box)
        self._sync()

    # -- the choices ---------------------------------------------------------------

    def _paint_icon(self, p: QPainter, rect: QRectF, key: str) -> None:
        inner = rect.adjusted(9, 9, -9, -9)
        ink = QColor(P["text2"])
        if key == NONE:
            pen = QPen(QColor(P["muted"]), 1.6)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawLine(inner.bottomLeft(), inner.topRight())
            return
        fav_icons.paint_drawn(p, inner, key, ink)

    def _icon_words(self, key: str) -> str:
        return tr("fav_edit_icon_none") if key == NONE else tr(fav_look.ICON_WORDS[key])

    def _paint_colour(self, p: QPainter, rect: QRectF, key: str) -> None:
        inner = rect.adjusted(6, 6, -6, -6)
        if key == NONE:
            pen = QPen(QColor(P["muted"]), 1.6)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(inner)
            d = inner.width() * 0.15
            p.drawLine(inner.bottomLeft() + QPointF(d, -d), inner.topRight() + QPointF(-d, d))
            return
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(ACCENTS[key][1]))
        p.drawEllipse(inner)

    def _colour_words(self, key: str) -> str:
        return tr("fav_edit_colour_none") if key == NONE else tr(f"accent_{key}")

    def _icon_picked(self, _key: str) -> None:
        if self.emoji.text():
            self.emoji.blockSignals(True)
            self.emoji.clear()
            self.emoji.blockSignals(False)
        self._sync()

    def _emoji_typed(self, text: str) -> None:
        if text.strip():
            self.icons.set_current(NONE)
        self._sync()

    def _icon(self) -> str:
        typed = self.emoji.text().strip()
        if typed:
            return typed if fav_look.is_emoji(typed) else ""
        return self.icons.current

    def _sync(self) -> None:
        typed = self.emoji.text().strip()
        self.emoji_note.setVisible(bool(typed) and not fav_look.is_emoji(typed))
        accent = self.colours.current if self.colours.current != NONE else ""
        name = self.name_field.text().strip()
        other = self._others.get(name.casefold()) if name else None
        self.name_note.setText(tr("fav_edit_merge_note") if other else "")
        self.name_note.setVisible(bool(other))
        self.badge.set_folder(name or self.name, Look(self._icon(), accent))

    def _save(self) -> None:
        name = self.name_field.text().strip()
        if not name:
            self.error.setText(tr("fav_edit_name_empty"))
            self.error.show()
            self.name_field.setFocus()
            return
        typed = self.emoji.text().strip()
        if typed and not fav_look.is_emoji(typed):
            self.emoji.setFocus()
            return
        accent = self.colours.current if self.colours.current != NONE else ""
        self.name = name
        self.look = Look(self._icon(), accent)
        self.locked = bool(self.lock_box.isChecked()) if self.lock_box is not None else self.locked
        self.accept()
