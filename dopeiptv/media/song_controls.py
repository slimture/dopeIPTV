"""Music has its own transport above the queue. Outside the controls the
picture still receives the player's gestures."""
from __future__ import annotations

from PyQt6.QtCore import QRect, QSize, QStringListModel, Qt, pyqtSignal
from PyQt6.QtGui import QRegion
from PyQt6.QtWidgets import QLabel, QListView, QPushButton, QWidget

from ..i18n import tr
from .control_icons import _control_icon
from .seek_slider import _format_time, _SeekSlider
from .song_queue import ScrollingList, Upcoming


class SongControls(QWidget):
    requested = pyqtSignal(str, int)
    layout_changed = pyqtSignal()

    def __init__(self, parent, settings):
        super().__init__(parent)
        self.hide()
        self._settings = settings
        self._queue_open = settings is not None and settings.value("music_queue_open", "false") == "true"
        self.expanded = False
        self.rows = ()
        self.favorites = frozenset()
        self._tracks: tuple[str, ...] = ()
        self._style = None
        self._song = None
        self._words = None
        self._line = -1
        self._paused = None
        self.artist = self._button("artist")
        self.add = self._button("add")
        self.star = self._button("star")
        self.queue = self._button("queue")
        self.album = self._label()
        self.preview = self._label()
        self.elapsed = self._label()
        self.duration = self._label()
        self.seek = _SeekSlider(self)
        self.seek.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.seek.setCursor(Qt.CursorShape.PointingHandCursor)
        self.seek.set_time_provider(lambda frac: _format_time(frac * self.seek.maximum()))
        self.seek.valueChanged.connect(lambda t: self.elapsed.setText(_format_time(t)))
        self.prev, self.pause, self.next = (self._button() for _ in range(3))
        self.upcoming, self.lyrics = self._button(), self._button()
        for button in (self.upcoming, self.lyrics):
            button.setCheckable(True)
        self.upcoming.clicked.connect(self._toggle_queue)
        self.lyrics.clicked.connect(self._toggle_lyrics)
        self.names = QStringListModel(self)
        self.tracks = Upcoming(self)
        self.tracks.setModel(self.names)
        self.tracks.setUniformItemSizes(True)
        self.tracks.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        self.tracks.clicked.connect(lambda i: self.requested.emit("play", i.row()))
        self.tracks.star.connect(lambda i: self.requested.emit("star", i))
        self.verses = ScrollingList(self)
        self.lines = QStringListModel(self)
        self.verses.setModel(self.lines)
        self.verses.setWordWrap(True)
        self.verses.setResizeMode(QListView.ResizeMode.Adjust)
        for view in (self.tracks, self.verses):
            view.setEditTriggers(QListView.EditTrigger.NoEditTriggers)
            view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            view.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
            view.setTextElideMode(Qt.TextElideMode.ElideRight)

    def _label(self):
        label = QLabel(self)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        return label

    def _button(self, key=""):
        btn = QPushButton(self)
        btn.setFlat(True)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        if key:
            btn.clicked.connect(lambda: self.requested.emit(key, -1))
        return btn

    def _look(self, size, palette):
        style = (size, *palette.values())
        if self._style == style:
            return
        self._style = style
        self.colors = palette.copy()
        fg, dim, accent = palette["text"], palette["text2"], palette["accent"]
        hover, bg = palette["btn_hover"], palette["pane"]
        self.setStyleSheet(
            f"QPushButton {{ color:{fg}; border:none; background:transparent;"
            " font-size:13px; font-weight:600; padding:0px; border-radius:12px; }"
            f"QPushButton:hover, QPushButton:focus {{ background:{hover}; }}"
            f"QPushButton:checked {{ background:{hover}; color:{fg}; }}"
            f"QLabel {{ background:transparent; color:{dim}; font-size:12px; padding:0; }}"
            f"QListView {{ background:transparent; color:{dim}; border:none; outline:0px; }}")
        self.artist.setStyleSheet(f"font-size:{size}px; color:{accent};")
        self.album.setStyleSheet(f"font-size:{size}px;")
        self.queue.setStyleSheet(f"color:{accent};")
        self.verses.setStyleSheet(
            f"QListView {{ font-size:{size + 3}px; font-weight:600; }}"
            "QListView::item { padding:7px; }"
            f"QListView::item:selected {{ color:{fg}; background:{palette['btn']}; }}")
        self.seek.setStyleSheet(
            f"QSlider::groove:horizontal {{ height:4px; background:{hover}; border-radius:2px; }}"
            f"QSlider::sub-page:horizontal {{ background:{fg}; border-radius:2px; }}"
            f"QSlider::handle:horizontal {{ margin:-3px 0; width:10px; background:{fg}; border-radius:5px; }}"
            f"QSlider::handle:horizontal:hover {{ background:{accent}; }}")
        self.pause.setStyleSheet(
            f"QPushButton {{ border-radius:24px; background:{fg}; }}"
            f"QPushButton:hover, QPushButton:focus {{ background:{accent}; }}")
        self._pause_icons = [_control_icon(k, bg, 44) for k in ("pause", "play")]
        self._paused = None
        self.pause.setIconSize(QSize(44, 44))
        self.stars = [_control_icon("star", dim, 22), _control_icon("starred", "#EAAF45", 22)]
        self.star.setIconSize(QSize(22, 22))
        for button, glyph, px in ((self.prev, "prev", 36), (self.next, "next", 36),
                                  (self.add, "playlist_add", 22)):
            button.setIcon(_control_icon(glyph, fg, px))
            button.setIconSize(QSize(px, px))

    @staticmethod
    def _name(btn, key):
        btn.setToolTip(tr(key))
        btn.setAccessibleName(tr(key))

    def paused(self, paused):
        if self._paused != paused:
            self._paused = paused
            self.pause.setIcon(self._pause_icons[paused])
            self._name(self.pause, "btn_play" if paused else "btn_pause")

    def position(self, seconds, duration):
        if self.seek.dragging:
            return
        total = int(duration) if duration and 0 < duration < 2**31 else 0
        self.seek.setEnabled(bool(total))
        self.seek.setMaximum(total or 1)
        self.seek.setValue(int(seconds) if seconds and 0 < seconds <= total else 0)
        self.elapsed.setText(_format_time(self.seek.value()))
        self.duration.setText(_format_time(total) if total else "–:––")

    def _toggle_queue(self, checked):
        self.lyrics.setChecked(False)
        self._queue_open = checked
        if self._settings is not None:
            self._settings.setValue("music_queue_open", "true" if checked else "false")
        self.layout_changed.emit()

    def _toggle_lyrics(self):
        self.layout_changed.emit()
        if self.lyrics.isChecked():
            self.highlight(self._line)

    def compact(self, np):
        return not self._queue_open and not (np.words and self.lyrics.isChecked())

    def highlight(self, line):
        self._line = line
        if not self.verses.isHidden() and line >= 0:
            current = self.lines.index(line)
            self.verses.setCurrentIndex(current)
            self.verses.scrollTo(current, QListView.ScrollHint.PositionAtCenter)

    def place(self, card, rect: QRect, palette):
        self.setGeometry(card.geometry())
        np = card.showing
        self.expanded = card.full_song()
        self._look(max(14, min(17, self.height() // 46)), palette)
        self.rows, self.favorites = np.songs, np.favorites
        artist = np.lines[0] if np.lines else ""
        album = np.lines[1] if len(np.lines) > 1 else ""
        names = (np.coming, *np.following) if np.coming else ()
        if self._song != np.song_key:
            self._song = np.song_key
            self.seek.dragging = False
            self.position(0, 0)
        if self._tracks != names:
            self._tracks = names
            self.names.setStringList(list(names))
            self.tracks.scrollToTop()
        self.tracks.viewport().update()
        if self._words is not np.words:
            self._words = np.words
            self._line = -1
            self.lines.setStringList([s for _, s in np.words.lines] if np.words else [])
            self.verses.scrollToTop()
        rtl = self.isRightToLeft()
        w, y = max(0, rect.width()), rect.y()
        center = self.width() // 2
        region = QRegion()

        def put(widget, box, visible=True, mirror=True):
            nonlocal region
            widget.setVisible(visible)
            if visible:
                if mirror and rtl:
                    box.moveLeft(self.width() - box.right() - 1)
                widget.setGeometry(box)
                region = region.united(QRegion(box))

        active = np.song_key in np.favorites
        self.star.setIcon(self.stars[active])
        self._name(self.star, "ctx_remove_from_favorites" if active else "ctx_add_to_favorites")
        self._name(self.add, "music_to_list")
        self._name(self.prev, "music_previous")
        self._name(self.next, "tooltip_next_song")
        self._name(self.queue, "music_queue")
        self.seek.setAccessibleName(tr("phone_page_seek"))
        self.tracks.setAccessibleName(tr("sp_up_next"))
        self.verses.setAccessibleName(tr("music_lyrics"))
        count = f" · {len(names)}" if names else ""
        self.upcoming.setText(tr("music_queue") + count)
        self.lyrics.setText(tr("music_lyrics"))
        self.queue.setText("‹" if rtl else "›")
        self.artist.setAccessibleName(artist)
        fm = self.artist.fontMetrics()
        available = max(0, w - 112) if not self.expanded else w
        if album and self.expanded:
            available -= min(w // 2, self.album.fontMetrics().horizontalAdvance(album) + 22)
        name = fm.elidedText(artist, Qt.TextElideMode.ElideRight, max(0, available - 10))
        length = min(available, fm.horizontalAdvance(name) + 10) if name else 0
        self.artist.setText(name.replace("&", "&&"))
        if self.expanded:
            afm = self.album.fontMetrics()
            label = ("·  " if artist else "") + album if album else ""
            meta = afm.elidedText(label, Qt.TextElideMode.ElideRight, w - length)
            width = afm.horizontalAdvance(meta) + 2 if meta else 0
            x = center - (width + length) // 2
            put(self.artist, QRect(x, y, length, 26), bool(length))
            self.album.setText(meta)
            put(self.album, QRect(x + length, y, width, 26), bool(meta))
            y += 33
            time_width = 51 if w > 330 else 42
            put(self.elapsed, QRect(rect.x(), y, time_width, 22), mirror=False)
            put(self.duration, QRect(rect.right() - time_width + 1, y, time_width, 22), mirror=False)
            put(self.seek, QRect(rect.x() + time_width, y, w - time_width * 2, 22), mirror=False)
            y += 32
            step = min(68, (w - 36) // 4)
            put(self.pause, QRect(center - 24, y, 48, 48), mirror=False)
            for btn, n in ((self.star, -2), (self.prev, -1), (self.next, 1), (self.add, 2)):
                put(btn, QRect(center + n * step - 18, y + 6, 36, 36),
                    np.stars or btn in (self.prev, self.next), mirror=False)
            y += 61
            # As much room on the other side as the arrow takes: the words in the middle.
            tabs = w - 68
            split = tabs // 2 if np.words else tabs
            put(self.upcoming, QRect(rect.x() + 34, y, split, 30))
            put(self.lyrics, QRect(rect.x() + 34 + split, y, tabs - split, 30), bool(np.words))
            put(self.queue, QRect(rect.x() + w - 32, y, 32, 30))
            y += 37
            area = QRect(rect.x(), y, w, max(0, rect.bottom() - y + 1))
            words = bool(np.words and self.lyrics.isChecked())
            self.lyrics.setChecked(words)
            self.upcoming.setChecked(self._queue_open and not words)
            put(self.tracks, area, self.upcoming.isChecked())
            put(self.verses, area, words)
            title = tr("np_next", title=np.coming) if np.coming and self.compact(np) else ""
            self.preview.setText(self.preview.fontMetrics().elidedText(
                title, Qt.TextElideMode.ElideRight, w))
            put(self.preview, QRect(rect.x(), y, w, 22), bool(title))
        else:
            for widget in (self.seek, self.elapsed, self.duration, self.album, self.preview, self.tracks,
                           self.verses, self.upcoming, self.lyrics, self.prev, self.next, self.pause):
                widget.hide()
            put(self.artist, QRect(rect.x(), y, length, 30), length > 10)
            shown = (self.star, self.add, self.queue) if np.stars else (self.queue,)
            for button in (self.star, self.add):
                button.setVisible(np.stars)
            for i, button in enumerate(shown, 1):
                put(button, QRect(rect.right() + 1 - 36 * i, y, 36, 30), w >= 36 * i)
        self.setMask(region)
        self.setVisible(not region.isEmpty())
