"""The music panel's upcoming songs and lyrics, with one delegate for all songs."""
from __future__ import annotations

from dataclasses import dataclass

from PyQt6.QtCore import QRect, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFontMetrics, QPixmap
from PyQt6.QtWidgets import QListView, QStyle, QStyledItemDelegate

from .seek_slider import _format_time


@dataclass(frozen=True)
class SongRow:
    """A coming song: *key* its star's ("" for a song that has none);
    *mark*: a small picture in the star's place for such a song (where it
    is from)."""
    artist: str
    seconds: float | None
    key: str
    art: QPixmap | None
    mark: QPixmap | None = None


class ScrollingList(QListView):
    def wheelEvent(self, event):
        # Some touchpads send precise pixel deltas without any wheel ticks.
        pixels = event.pixelDelta().y()
        if pixels:
            bar = self.verticalScrollBar()
            bar.setValue(bar.value() - pixels)
        else:
            super().wheelEvent(event)
        event.accept()  # at the ends too, never hand a gesture to the player


class Upcoming(ScrollingList):
    star = pyqtSignal(int)

    def __init__(self, parent):
        super().__init__(parent)
        self.setItemDelegate(_Songs(self))
        self.setMouseTracking(True)
        self._pressed = -1

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.currentIndex().isValid():
            self.clicked.emit(self.currentIndex())
            return
        if event.key() == Qt.Key.Key_Space and self.currentIndex().isValid():
            self.star.emit(self.currentIndex().row())
            return
        super().keyPressEvent(event)

    def _star_at(self, event):
        pt = event.position().toPoint()
        index = self.indexAt(pt)
        if index.isValid() and _star(self.visualRect(index), self.isRightToLeft()).contains(pt):
            return index.row()
        return -1

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = self._star_at(event)
            if self._pressed >= 0:
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._pressed >= 0:
            row, self._pressed = self._pressed, -1
            if row == self._star_at(event):
                self.star.emit(row)
            event.accept()
            return
        super().mouseReleaseEvent(event)


def _star(rect, rtl):
    return QRect(rect.x() + 46 if rtl else rect.right() - 81, rect.y() + 7, 36, 36)


class _Songs(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(120, 50)

    def paint(self, painter, option, index):
        view = self.parent()
        panel = view.parentWidget()
        rect = option.rect
        rtl = view.isRightToLeft()
        row = panel.rows[index.row()] if index.row() < len(panel.rows) else None
        colors = panel.colors
        painter.save()
        painter.setClipRect(rect)
        if option.state & (QStyle.StateFlag.State_MouseOver | QStyle.StateFlag.State_Selected):
            painter.fillRect(rect, QColor(colors["btn_hover"]))
        leading = Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft
        middle = Qt.AlignmentFlag.AlignVCenter
        title = index.data() or ""
        art = row.art if row else None
        tile = QRect(rect.right() - 40 if rtl else rect.x() + 6, rect.y() + 8, 34, 34)
        if art and not art.isNull():
            painter.drawPixmap(tile, art)
        else:
            painter.fillRect(tile, QColor(colors["btn"]))
            painter.setPen(QColor(colors["text2"]))
            painter.drawText(tile, Qt.AlignmentFlag.AlignCenter, title[:1])
        font = option.font
        left = rect.x() + (84 if rtl else 51)
        width = max(0, rect.width() - 136)
        artist = row.artist if row else ""
        font.setPixelSize(14)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor(colors["text"]))
        painter.drawText(QRect(left, rect.y() + (6 if artist else 15), width, 20), leading | middle,
                         QFontMetrics(font).elidedText(title, Qt.TextElideMode.ElideRight, width))
        font.setPixelSize(12)
        font.setBold(False)
        painter.setFont(font)
        painter.setPen(QColor(colors["text2"]))
        if artist:
            painter.drawText(QRect(left, rect.y() + 26, width, 17), leading | middle,
                             QFontMetrics(font).elidedText(artist, Qt.TextElideMode.ElideRight, width))
        if row and row.seconds:
            x = rect.x() if rtl else rect.right() - 45
            painter.drawText(QRect(x, rect.y(), 46, 50), Qt.AlignmentFlag.AlignCenter,
                             _format_time(row.seconds))
        if row and row.key:
            icon = panel.stars[row.key in panel.favorites]
            icon.paint(painter, _star(rect, rtl).adjusted(10, 10, -10, -10))
        elif row and row.mark is not None and not row.mark.isNull():
            box = _star(rect, rtl).adjusted(10, 10, -10, -10)
            painter.drawPixmap(box, row.mark)
        painter.restore()
