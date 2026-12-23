"""The strip under the video while music or a radio station plays beside
it, pure presentation
(ui/mw_side_music.py fills it and hears its buttons): the song's cover - or
a note on a tile -, its title, its artist and how far it got, previous,
play / pause and next, its own volume, and Stop. The cover and the words
one button (`opened`): the Music place on the song, as Now playing opens
what the player plays. A station (`set_station`) has its logo whole, what it
says is on, and neither previous nor next; its words open Radio. No surface of its own: a hairline above and below
in the theme's line colour, its words, buttons and volume in the theme's
inks - so it is calm on every theme (the selection colour it had stood out
where a theme's is strong, Kanagawa's teal); every control named for a
screen reader; mirrored right to left by the layout."""

from __future__ import annotations

from PyQt6 import sip
from PyQt6.QtCore import QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPainterPath, QPixmap
from PyQt6.QtWidgets import (QHBoxLayout, QLabel, QSizePolicy, QToolButton, QVBoxLayout,
                             QWidget)

from ..i18n import tr
from ..media.control_icons import _control_icon
from ..media.seek_slider import VolumeSlider
from .theme import P
from .widgets import _ClickableWidget

COVER = 40
ICON = 18


def clock(seconds: float) -> str:
    """1:05 or 1:02:05 - never negative."""
    s = max(0, int(seconds or 0))
    h, rest = divmod(s, 3600)
    m, sec = divmod(rest, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def time_line(position: float, duration: float) -> str:
    if duration > 0:
        return f"{clock(position)} / {clock(duration)}"
    return clock(position) if position > 0 else ""


class _Cover(QLabel):
    """The cover, rounded; a note on a tile while there is none."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(COVER, COVER)
        self._art: QPixmap | None = None
        self.whole = False              # a station's logo: never cut
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_art(self, art: QPixmap | None) -> None:
        self._art = art if art is not None and not art.isNull() else None
        self.update()

    def paintEvent(self, _e) -> None:  # noqa: N802 - Qt's name
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        r = self.rect()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(P["hover"]))
        p.drawRoundedRect(r, 6, 6)
        if self._art is not None:
            dpr = self.devicePixelRatioF()
            scaled = self._art.scaled(QSize(int(r.width() * dpr), int(r.height() * dpr)),
                                      Qt.AspectRatioMode.KeepAspectRatio if self.whole else
                                      Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                      Qt.TransformationMode.SmoothTransformation)
            scaled.setDevicePixelRatio(dpr)
            path = QPainterPath()
            path.addRoundedRect(QRectF(r), 6, 6)
            p.setClipPath(path)
            x = (r.width() - scaled.width() / dpr) / 2
            y = (r.height() - scaled.height() / dpr) / 2
            p.drawPixmap(int(x), int(y), scaled)
        else:
            p.setPen(QColor(P["muted"]))
            f = QFont(self.font())
            f.setPixelSize(20)
            p.setFont(f)
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, "♪")
        p.end()


class SideMusicStrip(QWidget):
    """Under the video, above the details - only while music plays beside
    a video."""

    previous = pyqtSignal()
    toggled = pyqtSignal()
    next = pyqtSignal()
    stopped = pyqtSignal()
    volume = pyqtSignal(int)
    opened = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, objectName="SideMusicStrip")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.setAccessibleName(tr("side_music_label"))
        self.setToolTip(tr("side_music_tip"))
        # The opener's own margins and the row's add up to the room the
        # strip always had round its cover and words.
        row = QHBoxLayout(self)
        row.setContentsMargins(4, 4, 8, 4)
        row.setSpacing(4)
        # The cover and the words: one button to the song in Music - Tab
        # reaches it, a click never leaves the keyboard's ring on it.
        self.opener = _ClickableWidget(self)
        self.opener.setObjectName("SideMusicOpen")
        self.opener.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.opener.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.opener.setCursor(Qt.CursorShape.PointingHandCursor)
        self.opener.setToolTip(tr("side_music_open"))
        self.opener.setAccessibleName(tr("side_music_open"))
        self.opener.clicked.connect(self.opened.emit)
        inner = QHBoxLayout(self.opener)
        inner.setContentsMargins(4, 2, 4, 2)
        inner.setSpacing(8)
        self.cover = _Cover(self.opener)
        inner.addWidget(self.cover)
        words = QVBoxLayout()
        words.setContentsMargins(0, 0, 0, 0)
        words.setSpacing(1)
        self.title = QLabel("")
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setMinimumWidth(40)
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        words.addWidget(self.title)
        self.line = QLabel("")
        self.line.setTextFormat(Qt.TextFormat.PlainText)
        self.line.setMinimumWidth(40)
        self.line.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        words.addWidget(self.line)
        inner.addLayout(words, 1)
        row.addWidget(self.opener, 1)
        controls = QHBoxLayout()
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(8)
        row.addLayout(controls)
        self.prev_btn = self._button("prev", tr("music_previous"), self.previous)
        self.play_btn = self._button("pause", tr("btn_pause"), self.toggled)
        self.next_btn = self._button("next", tr("tooltip_next_song"), self.next)
        for b in (self.prev_btn, self.play_btn, self.next_btn):
            controls.addWidget(b)
        # The player's own volume control: the wheel a step at a time, the
        # level said while it changes.
        self.vol = VolumeSlider(lambda n: tr("tv_volume", n=n))
        self.vol.setFixedWidth(84)
        self.vol.setAccessibleName(tr("side_music_volume"))
        self.vol.valueChanged.connect(self.volume.emit)
        controls.addWidget(self.vol)
        self.stop_btn = self._button("stop", tr("side_music_stop"), self.stopped)
        controls.addWidget(self.stop_btn)
        self._paused = False
        self._words = ("", "", "")
        self.restyle()
        self.hide()

    def _button(self, icon: str, words: str, signal) -> QToolButton:
        b = QToolButton(self)
        b.setAutoRaise(True)
        b.setFixedSize(30, 30)
        b.setIconSize(QSize(ICON, ICON))
        b.setToolTip(words)
        b.setAccessibleName(words)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setProperty("glyph", icon)
        b.clicked.connect(signal.emit)
        return b

    # -- what it shows ---------------------------------------------------------------------
    def set_station(self, station: bool) -> None:
        """A radio station, or a song: its words, its picture, its buttons."""
        self.cover.whole = station
        self.prev_btn.setVisible(not station)
        self.next_btn.setVisible(not station)
        self.setAccessibleName(tr("side_radio_label" if station else "side_music_label"))
        self.setToolTip(tr("side_radio_tip" if station else "side_music_tip"))
        words = tr("side_radio_open" if station else "side_music_open")
        self.opener.setToolTip(words)
        self.opener.setAccessibleName(words)
        level = tr("side_radio_volume" if station else "side_music_volume")
        self.vol.setAccessibleName(level)
        stop = tr("side_radio_stop" if station else "side_music_stop")
        self.stop_btn.setToolTip(stop)
        self.stop_btn.setAccessibleName(stop)

    def show_line(self, words: str) -> None:
        """A station's second line: what it says is on, or how it is."""
        self._words = (self._words[0], "", words)
        self._fit_words()

    def show_song(self, title: str, artist: str, art: QPixmap | None = None) -> None:
        self._words = (title, artist, self._words[2])
        self._fit_words()
        if art is not None:
            self.cover.set_art(art)

    def set_art(self, art: QPixmap | None) -> None:
        self.cover.set_art(art)

    def show_time(self, position: float, duration: float) -> None:
        self._words = (self._words[0], self._words[1], time_line(position, duration))
        self._fit_words()

    def set_paused(self, paused: bool) -> None:
        if paused == self._paused:
            return
        self._paused = paused
        words = tr("btn_play") if paused else tr("btn_pause")
        self.play_btn.setProperty("glyph", "play" if paused else "pause")
        self.play_btn.setToolTip(words)
        self.play_btn.setAccessibleName(words)
        self._paint_icons()

    def set_volume(self, level: int) -> None:
        self.vol.blockSignals(True)
        self.vol.setValue(max(0, min(100, int(level))))
        self.vol.blockSignals(False)

    def _fit_words(self) -> None:
        title, artist, when = self._words
        fm = self.title.fontMetrics()
        self.title.setText(fm.elidedText(title, Qt.TextElideMode.ElideRight,
                                         max(40, self.title.width())))
        line = " · ".join(x for x in (artist, when) if x)
        fm = self.line.fontMetrics()
        self.line.setText(fm.elidedText(line, Qt.TextElideMode.ElideRight,
                                        max(40, self.line.width())))
        self.title.setAccessibleName(title)
        self.line.setAccessibleName(line)
        self.opener.setAccessibleDescription(" · ".join(x for x in (title, artist) if x))

    def resizeEvent(self, e) -> None:  # noqa: N802 - Qt's name
        super().resizeEvent(e)
        self._fit_words()

    # -- the theme -------------------------------------------------------------------------
    def restyle(self) -> None:
        if sip.isdeleted(self):
            return
        ink = QColor(P["text"])
        wash = f"rgba({ink.red()},{ink.green()},{ink.blue()},0.07)"
        self.setStyleSheet(
            f"QWidget#SideMusicStrip {{ background:transparent; border:none;"
            f" border-top:1px solid {P['border']}; border-bottom:1px solid {P['border']}; }}"
            f"QWidget#SideMusicOpen:hover {{ background:{wash}; border-radius:8px; }}"
            f"QToolButton {{ background:transparent; border:none; border-radius:15px; }}"
            f"QToolButton:hover {{ background:{P['hover']}; }}"
            f"QToolButton:focus {{ border:2px solid {P['accent']}; }}"
            f"QSlider::groove:horizontal {{ height:4px; background:{P['hover']}; border-radius:2px; }}"
            f"QSlider::sub-page:horizontal {{ background:{P['text2']}; border-radius:2px; }}"
            f"QSlider::handle:horizontal {{ background:{P['text']}; width:12px; height:12px;"
            f" margin:-4px 0; border-radius:6px; }}"
            f"QSlider::handle:horizontal:focus {{ border:2px solid {P['accent']}; }}")
        self.title.setStyleSheet(
            f"font-size:12px; font-weight:600; color:{P['text']}; background:transparent;")
        self.line.setStyleSheet(f"font-size:11px; color:{P['muted']}; background:transparent;")
        self._paint_icons()
        self.cover.update()

    def _paint_icons(self) -> None:
        colour = P.get("text2", P["text"])
        for b in (self.prev_btn, self.play_btn, self.next_btn, self.stop_btn):
            b.setIcon(_control_icon(str(b.property("glyph")), colour, ICON))
