"""Music in the shared form of every place, pure presentation (the window's
side is ui/mw_music.py), on ``list_place.ListPlace``: a way back while an
album or an artist is open ("‹ Back to Albums" - the mouse's back button,
Backspace), the header (Music, an album's or an artist's name, how many,
the filter, Albums / Artists / Songs / Queue, Grid / List), My stations -
the favourite stations, as Radio has them -, an album's or an artist's own
head (its cover, its name, its artist, year, songs and length, Play and
Shuffle: ``MusicHead``), a calm word where there is nothing (with Add
folder… where no folder is added), then the albums and artists as square
covers or rows, an album's songs with their numbers and lengths - each
disc under a heading of its own -, every song, or the queue: what plays
and what comes next, dragged into another order, a song taken out with
its ✕ or Delete, Alt+Up / Alt+Down, and Clear queue (``QueueView``,
Home's own).

The cards are dressed only as they paint (``PlaceCardView``); nothing here
plays, reads a file or changes the queue - the window does.
"""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QRect, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPainterPath, QPixmap
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from ..core.music_lists import song_id
from ..i18n import tr
from ..media.control_icons import _control_icon
from ..media.origin_pill import OriginPill
from . import a11y
from .list_place import ListPlace, PlaceCardView, _Delegate
from .media_cards import CardRow, initials_of, list_row_h, paint_row_surface
from .mitt_page import QueueView
from .series_page import drawn_icon
from .theme import P, corner_radius
from .widgets import plain_text

__all__ = ["COVER", "MusicCardView", "MusicHead", "MusicPlace", "SECTIONS"]

#: The header's switch.
SECTIONS = ("albums", "artists", "songs", "lists", "queue")
_SECTION_WORDS = {"albums": "music_albums", "artists": "music_artists",
                  "songs": "music_songs", "lists": "menu_playlists", "queue": "music_queue"}
#: An album's cover in its head.
COVER = 168
#: The calm word's button, by what it offers.
_NOTE_WORDS = {"folder": "music_add_folder", "who": "hs_viewer_choose"}


def _star_box(rect, card, rtl, stars=True):
    if (not stars or not card or not card.key.startswith(("song:", "track:"))
            or rect.width() < 150):
        return QRect()
    return QRect(rect.left() + 6 if rtl else rect.right() - 41, rect.center().y() - 17, 36, 36)


class _Tracks(_Delegate):
    """Track number, title and right-aligned duration on an album."""

    def _row_content(self, p, rect, card, rtl):
        box = _star_box(rect, card, rtl, self._view.stars_shown())
        if box.isEmpty():
            return rect
        saved = song_id(card.data[1].path) in self._view.favorites
        self._view.star_icons[saved].paint(p, box.adjusted(8, 8, -8, -8))
        return rect.adjusted(36 if rtl else 0, 0, 0 if rtl else -36, 0)

    def _paint_row(self, p, rect, row, card, rtl, playing, hover, selected):
        if not card.key.startswith("track:"):
            return super()._paint_row(p, rect, row, card, rtl, playing, hover, selected)
        paint_row_surface(p, rect, row, self._view.model_.rowCount(), rtl, playing, hover, selected)
        rect = self._row_content(p, rect, card, rtl)
        middle = Qt.AlignmentFlag.AlignCenter
        edge = Qt.AlignmentFlag.AlignLeft if rtl else Qt.AlignmentFlag.AlignRight
        lead = Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft
        box = QRect(rect.right() - 42 if rtl else rect.left() + 6, rect.top(), 36, rect.height())
        title_font, small = self._view.fonts()
        p.setFont(small)
        p.setPen(QColor(P["muted"]))
        if playing:
            for dx, h in ((-6, 8), (-1, 16), (4, 11)):
                p.fillRect(box.center().x() + dx, box.center().y() - h // 2, 3, h,
                           QColor(P["accent"]))
        else:
            p.drawText(box, int(middle), card.initials)
        length = card.line.split(" · ")[-1] if card.data[1].length else ""
        gap = p.fontMetrics().horizontalAdvance(length) + 32 if length else 12
        p.drawText(rect.adjusted(16, 0, -16, 0), int(edge | Qt.AlignmentFlag.AlignVCenter), length)
        area = rect.adjusted(gap if rtl else 46, 0, -46 if rtl else -gap, 0)
        artist = card.line.rsplit(" · ", 1)[0] if " · " in card.line else (
            card.line if not length else "")
        flags = int(lead | Qt.AlignmentFlag.AlignVCenter)
        if artist:
            p.drawText(area.adjusted(0, 17, 0, 0), flags, p.fontMetrics().elidedText(
                artist, Qt.TextElideMode.ElideRight, max(0, area.width())))
            area.adjust(0, 0, 0, -15)
        p.setPen(QColor(P["accent" if playing else "text"]))
        p.setFont(title_font)
        self._shown = p.fontMetrics().elidedText(card.title, Qt.TextElideMode.ElideRight,
                                                 max(0, area.width()))
        p.drawText(area, flags, self._shown)


class MusicCardView(PlaceCardView):
    """The albums and artists as square covers or rows; songs as rows."""

    OBJECT_NAME = "MusicPlaceView"
    star = pyqtSignal(str)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._star_pressed = ""
        #: Whether the songs have their star (the window's word: none for
        #: a library whose songs cannot be starred).
        self.stars_on = None
        self.favorites = frozenset()
        self.star_icons = (_control_icon("star", P["muted"], 20),
                           _control_icon("starred", "#EAAF45", 20))
        self.setItemDelegate(_Tracks(self))

    def set_favorites(self, keys):
        self.favorites = frozenset(keys)
        self.viewport().update()

    def stars_shown(self) -> bool:
        return bool(self.stars_on()) if callable(self.stars_on) else True

    def _star_at(self, event):
        pt = event.position().toPoint()
        ix = self.indexAt(pt)
        if ix.isValid() and self.layout_kind == "list":
            card = self.model_.item_at(ix.row())
            if _star_box(self.visualRect(ix), card, self.isRightToLeft(),
                         self.stars_shown()).contains(pt):
                return card.data[1].path
        return ""

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._star_pressed = self._star_at(event)
            if self._star_pressed:
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._star_at(event):
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._star_pressed:
            path, self._star_pressed = self._star_pressed, ""
            if path == self._star_at(event):
                self.star.emit(path)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def set_items(self, items):
        compact = any(c.key.startswith("track:") for c in items)
        self.list_row_h = max(44, round(48 * self.list_scale)) if compact else list_row_h(self.list_scale)
        super().set_items(items)


class MusicHead(QWidget):
    """An album's or an artist's head: the cover (its initials on the
    accent until one comes), the name, one line (the artist, year, songs and
    length), Play and Shuffle. *play* / *shuffle* say a button was pressed."""

    play = pyqtSignal()
    shuffle = pyqtSignal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("MusicHead")
        self._cover: QPixmap | None = None
        self._initials = ""
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(20)
        self.cover = QLabel()
        self.cover.setObjectName("MusicCover")
        self.cover.setFixedSize(COVER, COVER)
        self.cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.cover, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(6)
        col.addStretch(1)
        self.kind = QLabel()
        self.kind.setTextFormat(Qt.TextFormat.PlainText)
        col.addWidget(self.kind)
        self.title = QLabel()
        self.title.setWordWrap(True)
        # A tag's words, plain: never markup.
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        col.addWidget(self.title)
        self.meta = QLabel()
        self.meta.setWordWrap(True)
        self.meta.setTextFormat(Qt.TextFormat.PlainText)
        col.addWidget(self.meta)
        col.addSpacing(8)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.play_btn = QPushButton(tr("btn_play"))
        self.play_btn.setObjectName("Primary")
        self.play_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.play_btn.setIconSize(QSize(14, 14))
        self.play_btn.clicked.connect(self.play)
        row.addWidget(self.play_btn)
        self.shuffle_btn = QPushButton(tr("music_shuffle"))
        self.shuffle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.shuffle_btn.clicked.connect(self.shuffle)
        row.addWidget(self.shuffle_btn)
        row.addStretch(1)
        col.addLayout(row)
        col.addStretch(1)
        lay.addLayout(col, 1)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.restyle()

    def show_for(self, kind: str, title: str, meta: str, play_words: str = "") -> None:
        """What the head says: *kind* over the name ("Album", "Artist")."""
        self.kind.setText(kind.upper())
        self.title.setText(title)
        self.meta.setText(meta)
        self.meta.setVisible(bool(meta))
        self.play_btn.setText("  " + (play_words or tr("btn_play")))
        self.play_btn.setAccessibleName(play_words or tr("btn_play"))
        self.shuffle_btn.setAccessibleName(tr("music_shuffle"))
        self._initials = initials_of(title)
        self.set_cover(None)

    def set_cover(self, pm: QPixmap | None) -> None:
        """The cover, cut to a square with rounded corners; None: initials."""
        self._cover = pm if pm is not None and not pm.isNull() else None
        self._paint_cover()

    def _paint_cover(self) -> None:
        dpr = self.devicePixelRatioF() or 1.0
        out = QPixmap(round(COVER * dpr), round(COVER * dpr))
        out.setDevicePixelRatio(dpr)
        out.fill(Qt.GlobalColor.transparent)
        p = QPainter(out)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        r = corner_radius(10)
        clip = QPainterPath()
        clip.addRoundedRect(0, 0, COVER, COVER, r, r)
        p.setClipPath(clip)
        pm = self._cover
        if pm is not None:
            side = min(pm.width(), pm.height())
            src = pm.copy((pm.width() - side) // 2, (pm.height() - side) // 2, side, side)
            p.drawPixmap(0, 0, COVER, COVER, src)
        else:
            p.fillRect(0, 0, COVER, COVER, QColor(P["accent"]))
            f = QFont(self.font())
            f.setPixelSize(COVER // 3)
            f.setWeight(QFont.Weight.Bold)
            p.setFont(f)
            p.setPen(QColor(P["on_accent"]))
            p.drawText(0, 0, COVER, COVER, Qt.AlignmentFlag.AlignCenter, self._initials)
        p.end()
        self.cover.setPixmap(out)

    def restyle(self) -> None:
        self.kind.setStyleSheet(f"color:{P['muted']}; font-size:11px; font-weight:700;"
                                " letter-spacing:1px; background:transparent;")
        self.title.setStyleSheet(f"color:{P['text']}; font-size:24px; font-weight:700;"
                                 " background:transparent;")
        self.meta.setStyleSheet(f"color:{P['text2']}; font-size:13px; background:transparent;")
        dpr = self.devicePixelRatioF() or 1.0
        self.play_btn.setIcon(drawn_icon("play", 14, P["on_accent"], dpr=dpr))
        self._paint_cover()

    def retranslate(self) -> None:
        self.shuffle_btn.setText(tr("music_shuffle"))


class _QueueBar(QWidget):
    """Over the queue: how many songs and how long, and Clear queue."""

    clear = pyqtSignal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        self.words = QLabel()
        self.words.setTextFormat(Qt.TextFormat.PlainText)
        lay.addWidget(self.words, 1)
        self.save_btn = QPushButton(tr("music_save_list"))
        self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        lay.addWidget(self.save_btn)
        self.clear_btn = QPushButton(tr("queue_clear"))
        self.clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_btn.clicked.connect(self.clear)
        lay.addWidget(self.clear_btn)
        self.restyle()

    def restyle(self) -> None:
        self.words.setStyleSheet(f"color:{P['text2']}; font-size:13px; background:transparent;")

    def retranslate(self) -> None:
        self.clear_btn.setText(tr("queue_clear"))
        self.save_btn.setText(tr("music_save_list"))


class MusicPlace(ListPlace):
    """The place: Back while an album or an artist is open; the header with
    the filter, the sections and Grid / List; My stations; an album's or an
    artist's head; a calm word; the albums, artists or songs - or the queue."""

    NAME = "Music"
    VIEW = MusicCardView
    GRID = "square"

    #: The queue's signals, the window's to act on.
    queue_moved = pyqtSignal(object, int)
    queue_nudged = pyqtSignal(object, int)
    queue_removed = pyqtSignal(object)
    queue_activated = pyqtSignal(object)
    queue_clear = pyqtSignal()

    def __init__(self, loader=None, parent=None) -> None:
        self.NOTE_ACTION = tr("music_add_folder")
        #: What the calm word's button offers: a folder added ("folder"),
        #: or who one is on the home server chosen ("who").
        self.note_kind = "folder"
        super().__init__(tr("nav_music"), loader, parent)
        self.queue.set_host(self.area)
        self.queue.moved.connect(lambda rect: self.reveal(self.queue, rect))
        self.retranslate()
        self.restyle()

    def event(self, e) -> bool:
        # Give ListPlace's Back key priority over the global Last channel
        # shortcut while browsing an artist or album.
        if (e.type() == QEvent.Type.ShortcutOverride and e.key() == Qt.Key.Key_Backspace
                and not e.modifiers() and not self.back.isHidden() and not self.filter.hasFocus()):
            e.accept()
            return True
        return super().event(e)

    def _make_tools(self):
        # Whose library this is, where it is another computer's: its pill
        # before the header's line (after the way back).
        self.origin = a11y.words_later(OriginPill(card=True))
        self.origin.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.header.set_badge(self.origin)
        self.new_list = self.tool_button("MusicNewList")
        self.new_list.setText("+")
        self.new_list.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        return (self.new_list,)

    def _make_rows(self, loader) -> None:
        self.stations = CardRow(tr("radio_cat_favorites"), loader, picture="poster")
        self.add_row(self.stations)
        self.head = MusicHead()
        self.add_row(self.head)
        self.head.hide()
        self.queue_bar = _QueueBar()
        self.queue_bar.clear.connect(self.queue_clear)
        self.add_row(self.queue_bar)
        self.queue_bar.hide()
        self.queue = QueueView(loader)
        self.queue.square = True
        self.queue.setObjectName("MusicQueueView")
        self.queue.moved_to.connect(self.queue_moved)
        self.queue.nudged.connect(self.queue_nudged)
        self.queue.removed.connect(self.queue_removed)
        self.queue.activated.connect(self.queue_activated)
        self.add_row(self.queue)
        self.queue.hide()

    def set_origin(self, name: str, icon, tip: str = "") -> None:
        """The pill of the computer the library shown is of ("": this
        one's, no pill). It only says so: nothing opens on a click."""
        name = str(name or "")
        was = self.header.badge_shown()
        if name and (self.origin.name() != name or not was):
            self.origin.set_look(name, icon, False)
            self.origin.setAccessibleName(tip or name)
            self.origin.setToolTip(plain_text(tip))      # a server's name: never markup
        self.header.show_badge(bool(name))
        if was != bool(name):
            self._fit_controls(force=True)

    def set_note_kind(self, kind: str) -> None:
        """What the calm word's button says (``note_kind``); the window
        acts on it."""
        self.note_kind = kind if kind in _NOTE_WORDS else "folder"
        words = tr(_NOTE_WORDS[self.note_kind])
        if self.note_btn.text() != words:
            self.note_btn.setText(words)

    def set_libraries(self, on: bool) -> None:
        """Two libraries to choose from (this computer's and a server's):
        the header's line says which one this is and how much it holds -
        with one library it says the place's name alone, as ever."""
        if self.header.show_count != bool(on):
            self.header.show_count = bool(on)
            self.header.show_badge(self.header.badge_shown())
            self._fit_controls(force=True)

    def needed_width(self) -> int:
        """With two libraries the line holds more than the name: its badge
        and its count too, before the controls stand beside it."""
        h = self.header
        more = 0
        if h.badge_shown():
            more += self.origin.sizeHint().width() + h.GAP
        if h.show_count and h._count_full:
            more += h.count.fontMetrics().horizontalAdvance(h._count_full) + 3 * h.GAP
        return super().needed_width() + more

    def set_sections(self, current: str, lists: bool = True) -> None:
        """Albums / Artists / Songs / Playlists / Queue in the header's
        switch; *lists* False for a library that has no playlists here."""
        keys = [k for k in SECTIONS if lists or k != "lists"]
        current = current if current in keys else "albums"
        opts = [(k, tr(_SECTION_WORDS[k])) for k in keys]
        sw = self.header.switch
        if sw.keys() != keys or [b.text() for b in sw.buttons] != [w for _k, w in opts]:
            self.header.set_views(opts, current)
        else:
            self.header.set_view_key(current)
        sw.setAccessibleName(tr("nav_music"))

    def show_queue(self, on: bool) -> None:
        """The queue in the cards' place, or the cards."""
        self.queue.setVisible(on)
        self.queue_bar.setVisible(on)
        self.view.setVisible(not on)
        if on:
            self.head.hide()

    def restyle(self) -> None:
        super().restyle()
        for part in ("head", "queue_bar"):
            w = getattr(self, part, None)
            if w is not None:
                w.restyle()

    def retranslate(self) -> None:
        self.setAccessibleName(tr("nav_music"))
        super().retranslate()
        self.note_btn.setText(tr(_NOTE_WORDS[self.note_kind]))
        self.stations.set_title(tr("radio_cat_favorites"))
        self.head.retranslate()
        self.queue_bar.retranslate()
        self.new_list.setAccessibleName(tr("pl_dropped_title"))
        self.new_list.setToolTip(tr("pl_dropped_title"))
        self.queue.setAccessibleName(tr("music_queue"))
        self.queue.setAccessibleDescription(tr("music_queue_keys"))
