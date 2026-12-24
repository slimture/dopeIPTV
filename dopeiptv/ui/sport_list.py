"""The Guide page's Sport view, pure presentation (core/sport.py decides
what is in it): what sport is on now and later as a calm list under its
sections - On now, Later today, Tomorrow - each event its time, its
title, its channel (and how many more carry it) and, while it is on, how far
it got.

One painted list (``SportList``): the arrows step over the headings, Enter
or a double click plays (``play``), the menu key or a right click asks for
its menu (``menu``); a calm word while there is nothing (``set_empty``).
Every row says what it shows to a screen reader; mirrored right to left.
"""

from __future__ import annotations

import time
from datetime import datetime

from PyQt6.QtCore import QAbstractListModel, QModelIndex, QPoint, QRect, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PyQt6.QtWidgets import QAbstractItemView, QListView, QStyle, QStyledItemDelegate

from ..core import sport
from ..i18n import tr
from . import a11y
from .theme import P

_ROW = Qt.ItemDataRole.UserRole + 1
SECTION_WORDS = {sport.NOW: "sport_on_now", sport.TODAY: "detail_later_today",
                 sport.TOMORROW: "detail_tomorrow"}


def hhmm(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%H:%M")


def channel_words(ev: sport.Event) -> str:
    """The event's channel, and how many more carry it ("Sky Sports 1 +2")."""
    name = str(ev.channel.get("name") or "").strip() or "?"
    more = len(ev.channels) - 1
    return tr("sport_more_channels", name=name, n=more) if more > 0 else name


def row_words(ev: sport.Event, now: float, hidden: bool = False) -> str:
    """What a screen reader says of a row: the same as the row shows."""
    when = f"{hhmm(ev.start)}–{hhmm(ev.stop)}"
    parts = [tr("sport_hidden") if hidden else ev.label, channel_words(ev), when]
    prog = None if hidden else ev.progress(now)
    if prog is not None:
        parts.append(f"{round(prog * 100)}%")
    return ", ".join(parts)


class SportModel(QAbstractListModel):
    """Headings and events, in the order they are shown."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.rows: list[tuple[str, object]] = []
        self.now = time.time()
        self.spoilers = False
        self.revealed: sport.Event | None = None

    def hidden(self, event: sport.Event) -> bool:
        return self.spoilers and event is not self.revealed

    def set_events(self, evs: list[sport.Event], now: float) -> None:
        self.beginResetModel()
        self.revealed = None
        self.now = now
        self.rows = []
        for sec, items in sport.sections(evs, now):
            self.rows.append(("head", sec))
            self.rows.extend(("event", ev) for ev in items)
        self.endResetModel()

    def tick(self, now: float) -> None:
        """The minute moved: the bars and the sections' words follow."""
        self.now = now
        if self.rows:
            self.dataChanged.emit(self.index(0), self.index(len(self.rows) - 1))

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.rows)

    def flags(self, index):
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        if self.rows[index.row()][0] == "head":
            return Qt.ItemFlag.ItemIsEnabled
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self.rows):
            return None
        kind, value = self.rows[index.row()]
        if role == _ROW:
            return (kind, value)
        if role in (Qt.ItemDataRole.AccessibleTextRole, Qt.ItemDataRole.DisplayRole):
            if kind == "head":
                return tr(SECTION_WORDS.get(str(value), "detail_tomorrow"))
            return row_words(value, self.now, self.hidden(value)) if isinstance(value, sport.Event) else ""
        return None

    def event_at(self, row: int) -> sport.Event | None:
        if 0 <= row < len(self.rows) and self.rows[row][0] == "event":
            value = self.rows[row][1]
            return value if isinstance(value, sport.Event) else None
        return None


class SportDelegate(QStyledItemDelegate):
    HEAD_H = 34
    ROW_H = 54
    PAD = 12
    TIME_W = 58

    def sizeHint(self, option, index) -> QSize:
        kind, _v = index.data(_ROW) or ("event", None)
        return QSize(200, self.HEAD_H if kind == "head" else self.ROW_H)

    def paint(self, painter: QPainter, option, index) -> None:
        kind, value = index.data(_ROW) or ("", None)
        r = option.rect
        rtl = option.direction == Qt.LayoutDirection.RightToLeft
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        def place(x: int, y: int, w: int, h: int) -> QRect:
            """A rect from the row's leading edge, mirrored right to left."""
            if rtl:
                return QRect(r.right() - x - w + 1, y, w, h)
            return QRect(r.left() + x, y, w, h)
        lead = Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft
        if kind == "head":
            f = QFont(option.font)
            f.setPixelSize(13)
            f.setBold(True)
            painter.setFont(f)
            painter.setPen(QColor(P["muted"]))
            text = tr(SECTION_WORDS.get(str(value), "detail_tomorrow"))
            painter.drawText(place(self.PAD, r.top() + 8, r.width() - 2 * self.PAD, r.height() - 8),
                             lead | Qt.AlignmentFlag.AlignVCenter, text)
            painter.restore()
            return
        ev = value if isinstance(value, sport.Event) else None
        if ev is None:
            painter.restore()
            return
        model = index.model()
        now = getattr(model, "now", time.time())
        if option.state & QStyle.StateFlag.State_Selected:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(P["sel"]))
            painter.drawRoundedRect(r.adjusted(2, 1, -2, -1), 6, 6)
        elif option.state & QStyle.StateFlag.State_MouseOver:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(P["hover"]))
            painter.drawRoundedRect(r.adjusted(2, 1, -2, -1), 6, 6)
        hidden = model.hidden(ev)
        on = ev.on_now(now)
        small = QFont(option.font)
        small.setPixelSize(12)
        big = QFont(option.font)
        big.setPixelSize(14)
        big.setBold(True)
        top = r.top() + 8
        painter.setFont(small)
        painter.setPen(QColor(P["accent_ink"] if on else P["text2"]))
        painter.drawText(place(self.PAD, top, self.TIME_W, 18), lead | Qt.AlignmentFlag.AlignVCenter,
                         hhmm(ev.start))
        painter.setPen(QColor(P["muted"]))
        painter.drawText(place(self.PAD, top + 20, self.TIME_W, 18),
                         lead | Qt.AlignmentFlag.AlignVCenter, hhmm(ev.stop))
        x = self.PAD + self.TIME_W + 8
        w = max(10, r.width() - x - self.PAD)
        painter.setFont(big)
        painter.setPen(QColor(P["text"]))
        fm = QFontMetrics(big)
        painter.drawText(place(x, top - 1, w, 20), lead | Qt.AlignmentFlag.AlignVCenter,
                         fm.elidedText(tr("sport_hidden") if hidden else ev.label,
                                       Qt.TextElideMode.ElideRight, w))
        painter.setFont(small)
        painter.setPen(QColor(P["muted"]))
        prog = None if hidden else ev.progress(now)
        words_w = w if prog is None else max(10, w - 110)
        fs = QFontMetrics(small)
        painter.drawText(place(x, top + 20, words_w, 18), lead | Qt.AlignmentFlag.AlignVCenter,
                         fs.elidedText(channel_words(ev), Qt.TextElideMode.ElideRight, words_w))
        if prog is not None:
            bar_w = 96
            bar = place(x + w - bar_w, top + 27, bar_w, 4)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(P["btn"]))
            painter.drawRoundedRect(bar, 2, 2)
            done = max(2, round(bar_w * prog))
            fill = QRect(bar.right() - done + 1 if rtl else bar.left(), bar.top(), done, bar.height())
            painter.setBrush(QColor(P["accent"]))
            painter.drawRoundedRect(fill, 2, 2)
        painter.restore()
        a11y.keyboard_ring(painter, option)


class SportList(QListView):
    """The Sport view's list: Up and Down over the events alone."""

    play = pyqtSignal(object)
    menu = pyqtSignal(object, QPoint)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.model_ = SportModel(self)
        self.setModel(self.model_)
        self.setItemDelegate(SportDelegate(self))
        self.setUniformItemSizes(False)
        self.setMouseTracking(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setFrameShape(QListView.Shape.NoFrame)
        self.setAccessibleName(tr("genre_sport"))
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._context)
        self.doubleClicked.connect(self._activated)
        self._empty = ""
        self.restyle()
        a11y.show_current(self)

    def restyle(self) -> None:
        self.setStyleSheet(f"QListView{{background:{P['bg']}; border:none; outline:none;}}")

    def set_events(self, evs: list[sport.Event], now: float | None = None) -> None:
        """The events shown; the one picked stays picked where it still is."""
        cur = self.current_event()
        self.model_.set_events(evs, time.time() if now is None else now)
        if cur is not None:
            for i in range(self.model_.rowCount()):
                ev = self.model_.event_at(i)
                if ev is not None and sport.identity(ev.entry) == sport.identity(cur.entry):
                    self.setCurrentIndex(self.model_.index(i))
                    break
        self.viewport().update()

    def tick(self, now: float | None = None) -> None:
        self.model_.tick(time.time() if now is None else now)

    def set_empty(self, text: str) -> None:
        """The calm word shown while there is no event."""
        self._empty = text
        self.viewport().update()

    def current_event(self) -> sport.Event | None:
        idx = self.currentIndex()
        return self.model_.event_at(idx.row()) if idx.isValid() else None

    def step(self, by: int) -> bool:
        """The event *by* rows on (headings stepped over); False at an end."""
        n = self.model_.rowCount()
        row = self.currentIndex().row() if self.currentIndex().isValid() else (-1 if by > 0 else n)
        row += by
        while 0 <= row < n and self.model_.event_at(row) is None:
            row += 1 if by > 0 else -1
        if not 0 <= row < n:
            return False
        self.setCurrentIndex(self.model_.index(row))
        self.scrollTo(self.model_.index(row))
        return True

    def keyPressEvent(self, e) -> None:
        k = e.key()
        if k in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            self.step(-1 if k == Qt.Key.Key_Up else 1)
            return
        if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            ev = self.current_event()
            if ev is not None:
                self.play.emit(ev)
            return
        if k == Qt.Key.Key_Menu:
            ev = self.current_event()
            rect = self.visualRect(self.currentIndex()) if ev else self.viewport().rect()
            self.menu.emit(ev, self.viewport().mapToGlobal(rect.center()))
            return
        super().keyPressEvent(e)

    def _activated(self, index) -> None:
        ev = self.model_.event_at(index.row())
        if ev is not None:
            self.play.emit(ev)

    def _context(self, pos: QPoint) -> None:
        idx = self.indexAt(pos)
        ev = self.model_.event_at(idx.row()) if idx.isValid() else None
        if ev is not None:
            self.setCurrentIndex(idx)
        self.menu.emit(ev, self.viewport().mapToGlobal(pos))

    def paintEvent(self, e) -> None:
        super().paintEvent(e)
        if self.model_.rowCount() == 0 and self._empty:
            p = QPainter(self.viewport())
            p.setPen(QColor(P["muted"]))
            p.drawText(self.viewport().rect().adjusted(24, 24, -24, -24),
                       Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop
                       | Qt.TextFlag.TextWordWrap, self._empty)
            p.end()
