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

from PyQt6.QtCore import QEvent, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPainterPath, QPixmap
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from ..i18n import tr
from .list_place import ListPlace, PlaceCardView
from .media_cards import CardRow, initials_of
from .mitt_page import QueueView
from .series_page import drawn_icon
from .theme import P, corner_radius

__all__ = ["COVER", "MusicCardView", "MusicHead", "MusicPlace", "SECTIONS"]

#: The header's switch.
SECTIONS = ("albums", "artists", "songs", "queue")
_SECTION_WORDS = {"albums": "music_albums", "artists": "music_artists",
                  "songs": "music_songs", "queue": "music_queue"}
#: An album's cover in its head.
COVER = 168


class MusicCardView(PlaceCardView):
    """The albums and artists as square covers or rows; songs as rows."""

    OBJECT_NAME = "MusicPlaceView"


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
        self.clear_btn = QPushButton(tr("queue_clear"))
        self.clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_btn.clicked.connect(self.clear)
        lay.addWidget(self.clear_btn)
        self.restyle()

    def restyle(self) -> None:
        self.words.setStyleSheet(f"color:{P['text2']}; font-size:13px; background:transparent;")

    def retranslate(self) -> None:
        self.clear_btn.setText(tr("queue_clear"))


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

    def set_sections(self, current: str) -> None:
        """Albums / Artists / Songs / Queue in the header's switch."""
        current = current if current in SECTIONS else "albums"
        opts = [(k, tr(_SECTION_WORDS[k])) for k in SECTIONS]
        sw = self.header.switch
        if sw.keys() != list(SECTIONS) or [b.text() for b in sw.buttons] != [w for _k, w in opts]:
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
        self.note_btn.setText(tr("music_add_folder"))
        self.stations.set_title(tr("radio_cat_favorites"))
        self.head.retranslate()
        self.queue_bar.retranslate()
        self.queue.setAccessibleName(tr("music_queue"))
        self.queue.setAccessibleDescription(tr("music_queue_keys"))
