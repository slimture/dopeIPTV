"""Clickable parts of a song card. Only the controls take mouse events,
so the rest of the picture keeps the player's normal gestures."""
from __future__ import annotations

from PyQt6.QtCore import QRect, QStringListModel, Qt, pyqtSignal
from PyQt6.QtGui import QRegion
from PyQt6.QtWidgets import QListView, QPushButton, QWidget

from ..i18n import tr


class _Upcoming(QListView):
    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.currentIndex().isValid():
            self.clicked.emit(self.currentIndex())
            return
        super().keyPressEvent(event)


class SongControls(QWidget):
    requested = pyqtSignal(str, int)

    def __init__(self, parent):
        super().__init__(parent)
        self.hide()
        self.artist = self._button("artist")
        self.add = self._button("add")
        self.queue = self._button("queue")
        self.tracks = _Upcoming(self)
        self.names = QStringListModel(self)
        self.tracks.setModel(self.names)
        self.tracks.setEditTriggers(QListView.EditTrigger.NoEditTriggers)
        self.tracks.setUniformItemSizes(True)
        self.tracks.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tracks.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        self.tracks.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.tracks.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        self.tracks.clicked.connect(lambda i: self.requested.emit("play", i.row()))
        self._tracks: tuple[str, ...] = ()
        self._style = None

    def _button(self, key):
        btn = QPushButton(self)
        btn.setFlat(True)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(lambda: self.requested.emit(key, -1))
        return btn

    def _look(self, size, palette):
        style = (size, palette["text"], palette["accent"], palette["input"], palette["text2"])
        if style == self._style:
            return
        self._style = style
        self.setStyleSheet(
            f"QPushButton {{ color:{palette['accent']}; border:none; background:transparent;"
            f" font-size:{size}px; font-weight:600; padding:0px; border-radius:6px; }}"
            f"QPushButton:hover, QPushButton:focus {{ background:{palette['input']}; }}"
            f"QListView {{ background:transparent; color:{palette['text']}; border:none;"
            f" font-size:{max(13, size - 2)}px; outline:0px; }}"
            "QListView::item { padding:8px 10px; border-radius:6px; }"
            f"QListView::item:hover, QListView::item:selected {{ background:{palette['input']};"
            f" color:{palette['accent']}; }}")
        self.add.setStyleSheet(f"font-size:22px; border:1px solid {palette['text2']}; border-radius:14px;")
        self.queue.setStyleSheet(f"font-size:13px; color:{palette['text2']};")

    def place(self, card, rect: QRect, show_list: bool, side: bool, palette):
        self.setGeometry(card.geometry())
        np = card.showing
        self._look(max(14, min(20, self.height() // 48)), palette)
        artist = np.lines[0] if np.lines else ""
        names = (np.coming, *np.following) if np.coming else ()
        if self._tracks != names:
            self._tracks = names
            self.names.setStringList(list(names))
            self.tracks.scrollToTop()
        rtl = self.isRightToLeft()
        w = max(0, rect.width() - 42)
        fm = self.artist.fontMetrics()
        available = max(0, w - 80) if side else w
        name = fm.elidedText(artist, Qt.TextElideMode.ElideRight, available)
        length = min(available, fm.horizontalAdvance(name) + 14)
        x = rect.x() if side else rect.x() + max(0, (w - length) // 2)
        y = rect.y()
        region = QRegion()

        def put(widget, box, visible=True):
            nonlocal region
            widget.setVisible(visible)
            if visible:
                if rtl:
                    box.moveLeft(self.width() - box.right() - 1)
                widget.setGeometry(box)
                region = region.united(QRegion(box))

        self.artist.setText(name.replace("&", "&&"))
        self.artist.setAccessibleName(artist)
        put(self.artist, QRect(x, y, length, 30), bool(artist and length > 14))
        self.add.setText("+")
        self.add.setToolTip(tr("music_to_list"))
        self.add.setAccessibleName(tr("music_to_list"))
        put(self.add, QRect(x + length + 6, y + 1, 28, 28))
        self.queue.setAccessibleName(tr("music_queue"))
        self.tracks.setAccessibleName(tr("sp_up_next"))
        if side:
            self.queue.setText(f"{tr('music_queue')}  ·  {len(names)}")
            put(self.queue, QRect(rect.right() - 84, y, 84, 30), w > 100)
            self.tracks.hide()
        else:
            y += 61
            label = f"{tr('sp_up_next')}  ·  {len(names)}     {tr('music_queue')}  ›"
            self.queue.setText(label if names else tr("music_queue") + "  ›")
            put(self.queue, QRect(rect.x(), y, rect.width(), 30), rect.bottom() >= y + 29)
            y += 34
            put(self.tracks, QRect(rect.x(), y, rect.width(), rect.bottom() - y + 1),
                bool(names and show_list and rect.bottom() >= y + 32))
        self.setMask(region)
        self.setVisible(not region.isEmpty())
