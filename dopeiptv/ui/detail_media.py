"""A film's, a series' or an episode's part of the detail column under the
video, pure presentation (ui/mw_detail_media.py fills it and acts on it).

* Beside the poster (the window's own, put in ``art``): the title, one line
  of what it is ("2021 · 1 h 52 min · Drama"), one rating - TMDB's, else the
  provider's, where it comes from in its words - with the IMDb link, the
  director, a download's state in words, how far it got.
* One row of actions: Play or Continue (Pause while it plays) as wide as
  its words, then as icons Download - its own state drawn: to download, how
  far, paused, failed, downloaded -, Favorite, Watch later, Cast to TV and
  More. The poster keeps its own play / pause button (the window's).
* The plot in three lines with More, the cast once as photos (a click: their
  titles at the source, ui/person_page.py), and TMDB's credit when TMDB
  told any of it.

Every glyph is drawn here (``glyph``), in the theme's colours; words are
plain text and every control has words a screen reader says.
"""

from __future__ import annotations

import zlib
from typing import Any, Sequence

from PyQt6.QtCore import QPoint, QPointF, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PyQt6.QtWidgets import (
    QGridLayout, QHBoxLayout, QLabel, QProgressBar, QPushButton, QSizePolicy,
    QToolButton, QVBoxLayout, QWidget,
)

from ..i18n import tr
from .series_cards import wrap_lines
from .theme import ACCENTS, P, corner_radius
from .widgets import _ClickableWidget, as_label, plain_text

__all__ = ["MediaDetail", "PlotText", "glyph", "circle_picture", "STAR"]

#: The poster's place beside the words (the sketch's 2:3, smaller than the
#: old column's, so the title and its line have room beside it).
POSTER = (132, 198)
#: The actions' height and the square ones' side.
ACTION_H = 40
#: The primary action's least width ("Play" alone is short).
PRIMARY_MIN_W = 132
#: A cast member's photo, and the least width of their column.
# A cast member's photo and tile: small enough that a row of them sits
# under the plot without taking the column over.
PHOTO, TILE_W = 44, 70
#: How the cast shows under a title (Settings > Posters and info, CAST_KEY):
#: photos, a line of names under the director, or not at all.
CAST_KEY = "detail_cast"
CAST_LOOKS = ("photos", "names", "off")

STAR = [(12, 2.5), (14.9, 8.7), (21.5, 9.4), (16.5, 13.9), (17.9, 20.5), (12, 17.3),
        (6.1, 20.5), (7.5, 13.9), (2.5, 9.4), (9.1, 8.7)]


# -- glyphs ------------------------------------------------------------------------

def glyph(kind: str, size: int, colour: str, dpr: float = 1.0, *, filled: bool = False,
          fraction: float = 0.0, track: str = "", rtl: bool = False) -> QIcon:
    """A small icon drawn on a 24-unit grid: play, pause, download, heart,
    clock, cast, more, check, ring (*fraction* of a circle in *colour* over
    *track*), paused (a ring with two bars), alert, external, star, chevron
    (toward the end of the line; *rtl* mirrors it), down, up, rec, bell,
    guide, start. *filled*: a heart or a clock filled."""
    s = max(1, int(size))
    pm = QPixmap(round(s * dpr), round(s * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(s / 24.0, s / 24.0)
    col = QColor(colour)
    pen = QPen(col, 2.0)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    if rtl and kind in ("chevron", "start", "play"):
        p.translate(24, 0)
        p.scale(-1, 1)

    def stroke(path: QPainterPath) -> None:
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)

    def fill(path: QPainterPath, c: QColor | None = None) -> None:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c or col)
        p.drawPath(path)

    def poly(points: Sequence[tuple[float, float]]) -> QPainterPath:
        path = QPainterPath()
        path.addPolygon(QPolygonF([QPointF(x, y) for x, y in points]))
        path.closeSubpath()
        return path

    def lines(*points: tuple[float, float]) -> QPainterPath:
        path = QPainterPath(QPointF(*points[0]))
        for pt in points[1:]:
            path.lineTo(QPointF(*pt))
        return path

    if kind == "play":
        fill(poly([(7, 4.5), (19.5, 12), (7, 19.5)]))
    elif kind == "pause":
        for x in (6.5, 13.5):
            path = QPainterPath()
            path.addRoundedRect(QRectF(x, 5, 4, 14), 1.2, 1.2)
            fill(path)
    elif kind == "download":
        stroke(lines((12, 4), (12, 15)))
        stroke(lines((7, 10), (12, 15), (17, 10)))
        stroke(lines((5, 20), (19, 20)))
    elif kind == "heart":
        path = QPainterPath(QPointF(12, 20))
        path.cubicTo(8, 17.5, 4.5, 14, 4.5, 10)
        path.cubicTo(4.5, 7.4, 6.6, 5.6, 9, 5.6)
        path.cubicTo(10.4, 5.6, 11.4, 6.3, 12, 7.3)
        path.cubicTo(12.6, 6.3, 13.6, 5.6, 15, 5.6)
        path.cubicTo(17.4, 5.6, 19.5, 7.4, 19.5, 10)
        path.cubicTo(19.5, 14, 16, 17.5, 12, 20)
        if filled:
            fill(path)
        stroke(path)
    elif kind == "clock":
        ring = QPainterPath()
        ring.addEllipse(QPointF(12, 12), 8, 8)
        if filled:
            fill(ring)
            hands = QPen(QColor(P.get("on_accent", "#FFFFFF")), 2.0)
            hands.setCapStyle(Qt.PenCapStyle.RoundCap)
            hands.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(hands)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(lines((12, 8), (12, 12), (15, 14)))
        else:
            stroke(ring)
            stroke(lines((12, 8), (12, 12), (15, 14)))
    elif kind == "cast":
        frame = QPainterPath(QPointF(3, 8))
        frame.lineTo(3, 6)
        frame.quadTo(3, 5, 4, 5)
        frame.lineTo(20, 5)
        frame.quadTo(21, 5, 21, 6)
        frame.lineTo(21, 18)
        frame.quadTo(21, 19, 20, 19)
        frame.lineTo(14, 19)
        stroke(frame)
        for r in (8, 4):
            arc = QPainterPath()
            box = QRectF(3 - r, 20 - r, 2 * r, 2 * r)
            arc.arcMoveTo(box, 90)
            arc.arcTo(box, 90, -90)
            stroke(arc)
        dot = QPainterPath()
        dot.addEllipse(QPointF(3.6, 19.4), 1.1, 1.1)
        fill(dot)
    elif kind == "more":
        for x in (5, 12, 19):
            dot = QPainterPath()
            dot.addEllipse(QPointF(x, 12), 1.9, 1.9)
            fill(dot)
    elif kind == "check":
        p.setPen(QPen(col, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                      Qt.PenJoinStyle.RoundJoin))
        p.drawPath(lines((5, 12.5), (9.5, 17), (19, 7)))
    elif kind in ("ring", "paused"):
        under = QPen(QColor(track or P.get("btn_hover", "#3A3A44")), 3.0)
        p.setPen(under)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(12, 12), 8, 8)
        frac = max(0.0, min(1.0, float(fraction)))
        if frac > 0:
            arc = QPen(col, 3.0)
            arc.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(arc)
            p.drawArc(QRectF(4, 4, 16, 16), 90 * 16, -round(frac * 360 * 16))
        if kind == "paused":
            for x in (9.6, 12.8):
                bar = QPainterPath()
                bar.addRoundedRect(QRectF(x, 9, 1.8, 6), 0.6, 0.6)
                fill(bar)
    elif kind == "alert":
        ring = QPainterPath()
        ring.addEllipse(QPointF(12, 12), 8.5, 8.5)
        stroke(ring)
        stroke(lines((12, 7.5), (12, 13)))
        dot = QPainterPath()
        dot.addEllipse(QPointF(12, 16.4), 1.2, 1.2)
        fill(dot)
    elif kind == "external":
        stroke(lines((14, 4), (20, 4), (20, 10)))
        stroke(lines((20, 4), (11, 13)))
        box = QPainterPath(QPointF(18, 14))
        box.lineTo(18, 19)
        box.quadTo(18, 20, 17, 20)
        box.lineTo(5, 20)
        box.quadTo(4, 20, 4, 19)
        box.lineTo(4, 7)
        box.quadTo(4, 6, 5, 6)
        box.lineTo(10, 6)
        stroke(box)
    elif kind == "star":
        fill(poly(STAR))
    elif kind == "chevron":
        stroke(lines((9, 6), (15, 12), (9, 18)))
    elif kind == "down":
        stroke(lines((6, 9), (12, 15), (18, 9)))
    elif kind == "up":
        stroke(lines((6, 15), (12, 9), (18, 15)))
    elif kind == "rec":
        dot = QPainterPath()
        dot.addEllipse(QPointF(12, 12), 7, 7)
        fill(dot)
    elif kind == "bell":
        bell = QPainterPath(QPointF(6, 16))
        bell.lineTo(6, 11)
        bell.arcTo(QRectF(6, 5, 12, 12), 180, -180)
        bell.lineTo(18, 16)
        bell.lineTo(19.5, 18)
        bell.lineTo(4.5, 18)
        bell.closeSubpath()
        stroke(bell)
        clap = QPainterPath()
        clap.arcMoveTo(QRectF(10, 18, 4, 4), 180)
        clap.arcTo(QRectF(10, 18, 4, 4), 180, 180)
        stroke(clap)
    elif kind == "guide":
        box = QPainterPath()
        box.addRoundedRect(QRectF(3, 4, 18, 16), 2, 2)
        stroke(box)
        stroke(lines((3, 9), (21, 9)))
        stroke(lines((9, 9), (9, 20)))
    elif kind == "start":
        stroke(lines((6, 5), (6, 19)))
        fill(poly([(19, 5), (10, 12), (19, 19)]))
    p.end()
    return QIcon(pm)


def circle_picture(pm: QPixmap, size: int, dpr: float = 1.0) -> QPixmap:
    """*pm* cut to a circle of *size*, covering it (a cast member's photo)."""
    px = max(1, round(size * dpr))
    scaled = pm.scaled(px, px, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                       Qt.TransformationMode.SmoothTransformation)
    x = max(0, (scaled.width() - px) // 2)
    y = max(0, (scaled.height() - px) // 2)
    out = QPixmap(px, px)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    path.addEllipse(0, 0, px, px)
    p.setClipPath(path)
    p.drawPixmap(0, 0, scaled.copy(x, y, px, px))
    p.end()
    out.setDevicePixelRatio(dpr)
    return out


def initials(name: str) -> str:
    """Up to two letters of *name*, for a photo the person has none of."""
    words = [w for w in str(name or "").split() if w[:1].isalnum()]
    if not words:
        return "?"
    if len(words) == 1:
        return words[0][:1].upper()
    return (words[0][:1] + words[-1][:1]).upper()


def tint_of(name: str) -> str:
    """One of the theme's accents for *name* - the same name the same
    colour, a row of initials not all one."""
    names = sorted(ACCENTS)
    return ACCENTS[names[zlib.crc32(str(name).encode("utf-8")) % len(names)]][1]


# -- the plot ---------------------------------------------------------------------

class PlotText(QWidget):
    """Words of the provider's or the guide's in *lines* lines, the last
    one cut, with More beside them - or all of them, with Less."""

    def __init__(self, lines: int = 3, size: int = 14, parent=None) -> None:
        super().__init__(parent)
        self._lines = lines
        self._size = size
        self._text = ""
        self._open = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self.label = QLabel()
        self.label.setWordWrap(True)
        # The provider's or the guide's words: never markup.
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeading)
        self.label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lay.addWidget(self.label)
        self.more = QPushButton(tr("sp_more"))
        self.more.setObjectName("DetailLink")
        self.more.setFlat(True)
        self.more.setCursor(Qt.CursorShape.PointingHandCursor)
        self.more.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.more.clicked.connect(self._toggle)
        self.more.hide()
        lay.addWidget(self.more, 0, Qt.AlignmentFlag.AlignLeading)
        self.restyle()

    def restyle(self) -> None:
        self.label.setStyleSheet(f"color:{P['text2']}; font-size:{self._size}px;"
                                 " background:transparent;")
        self.more.setStyleSheet(
            f"QPushButton#DetailLink {{ color:{P['accent']}; background:transparent;"
            " border:none; padding:0; font-size:13px; font-weight:600; }"
            f"QPushButton#DetailLink:hover {{ color:{P['accent_hi']}; }}")
        self._fit()

    def set_text(self, text: str) -> None:
        text = " ".join(str(text or "").split())
        if text != self._text:
            self._open = False
        self._text = text
        self.setVisible(bool(text))
        self._fit()

    def text(self) -> str:
        return self._text

    def _toggle(self) -> None:
        self._open = not self._open
        self._fit()

    def _fit(self) -> None:
        if not self._text:
            self.label.setText("")
            self.more.hide()
            return
        self.label.ensurePolished()
        fm = self.label.fontMetrics()
        width = self.label.contentsRect().width()
        if width < 60:
            width = max(60, self.width() or 300)
        # A few pixels short of the label: its own wrap never splits a line
        # this made.
        cut = wrap_lines(fm, self._text, width - 6, self._lines + 1)
        long = len(cut) > self._lines
        if long and not self._open:
            self.label.setText("\n".join(wrap_lines(fm, self._text, width - 6, self._lines)))
        else:
            self.label.setText(self._text)
        self.more.setVisible(long)
        self.more.setText(tr("sp_less") if self._open else tr("sp_more"))
        self.label.setAccessibleDescription(self._text)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._fit()


# -- the small parts --------------------------------------------------------------

class RatingChip(QWidget):
    """One rating in a calm pill: a star, the value, and a muted word for
    where it comes from (TMDB's name; none for the provider's - its
    tooltip says it)."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._value = ""
        self._source = ""
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def set_rating(self, value: str, source: str, tip: str) -> None:
        self._value, self._source = value, source
        self.setToolTip(plain_text(tip))
        self.setAccessibleName(f"{value} {source}".strip())
        self.setAccessibleDescription(tip)
        self.updateGeometry()
        self.update()

    def _parts(self) -> tuple[int, int, int]:
        f = self.font()
        f.setPixelSize(13)
        f.setWeight(600)
        from PyQt6.QtGui import QFontMetrics
        fm = QFontMetrics(f)
        vw = fm.horizontalAdvance(self._value)
        f.setWeight(500)
        sw = QFontMetrics(f).horizontalAdvance(self._source) if self._source else 0
        return vw, sw, fm.height()

    def sizeHint(self) -> QSize:
        vw, sw, h = self._parts()
        return QSize(10 + 13 + 6 + vw + (6 + sw if sw else 0) + 10, max(24, h + 8))

    def paintEvent(self, _e) -> None:
        vw, sw, _h = self._parts()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(P["btn"]))
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        rtl = self.isRightToLeft()
        x = r.width() - 10 if rtl else 10.0
        star = glyph("star", 13, P["warn"], self.devicePixelRatioF() or 1.0)
        sx = x - 13 if rtl else x
        p.drawPixmap(QPointF(sx, (r.height() - 13) / 2), star.pixmap(13, 13))
        x = sx - 6 if rtl else sx + 13 + 6
        f = self.font()
        f.setPixelSize(13)
        f.setWeight(600)
        p.setFont(f)
        p.setPen(QColor(P["text"]))
        vx = x - vw if rtl else x
        p.drawText(QRectF(vx, 0, vw + 2, r.height()), int(Qt.AlignmentFlag.AlignVCenter), self._value)
        if self._source:
            f.setWeight(500)
            p.setFont(f)
            p.setPen(QColor(P["muted"]))
            x = vx - 6 - sw if rtl else vx + vw + 6
            p.drawText(QRectF(x, 0, sw + 2, r.height()), int(Qt.AlignmentFlag.AlignVCenter),
                       self._source)
        p.end()


class ActionButton(QToolButton):
    """A square action beside the primary one: its glyph drawn here, its
    words in its tooltip and for a screen reader; a toggle's on state on a
    wash of the accent."""

    def __init__(self, kind: str, words: str, toggle: bool = False, parent=None) -> None:
        super().__init__(parent)
        self.kind = kind
        self.setObjectName("DetailAction")
        self.setCheckable(toggle)
        self.setFixedSize(ACTION_H, ACTION_H)
        self.setIconSize(QSize(20, 20))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.fraction = 0.0
        self.set_words(words)
        self.toggled.connect(lambda _on: self.redraw())

    def set_words(self, words: str) -> None:
        self.setToolTip(plain_text(words))
        self.setAccessibleName(words)

    def set_kind(self, kind: str, fraction: float = 0.0) -> None:
        self.kind, self.fraction = kind, fraction
        self.redraw()

    def redraw(self) -> None:
        dpr = self.devicePixelRatioF() or 1.0
        on = self.isCheckable() and self.isChecked()
        colour = {"check": P["ok"], "alert": P["error"]}.get(self.kind, P["text2"])
        if self.kind in ("ring", "paused"):
            colour = P["accent"]
        if on:
            colour = P["warn"] if self.kind == "star" else P["accent"]
        self.setIcon(glyph(self.kind, 20, colour, dpr, filled=on, fraction=self.fraction,
                           track=P["btn_hover"]))

    def restyle(self) -> None:
        r = round(corner_radius(10))
        self.setStyleSheet(
            f"QToolButton#DetailAction {{ background:{P['btn']}; border:none; border-radius:{r}px; }}"
            f"QToolButton#DetailAction:hover {{ background:{P['btn_hover']}; }}"
            f"QToolButton#DetailAction:checked {{ background:{P['sel']}; }}"
            f"QToolButton#DetailAction:focus {{ border:2px solid {P['accent']}; }}")
        self.redraw()


class PersonTile(_ClickableWidget):
    """A cast member: their photo (their initials on a disc of an accent
    while there is none), their name and the part they play."""

    def __init__(self, name: str, role: str, clickable: bool = True, parent=None) -> None:
        super().__init__(parent)
        self.name, self.role = name, role
        self.setAccessibleName(name)
        if clickable:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            self.setAccessibleDescription(tr("detail_cast_find", name=name))
            self.setToolTip(plain_text(tr("detail_cast_find", name=name)))
        else:
            self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(2, 4, 2, 4)
        lay.setSpacing(4)
        self.photo = QLabel()
        self.photo.setFixedSize(PHOTO, PHOTO)
        self.photo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.photo, 0, Qt.AlignmentFlag.AlignHCenter)
        self.name_lbl = QLabel(name)
        self.name_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.name_lbl.setWordWrap(True)
        self.name_lbl.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        lay.addWidget(self.name_lbl)
        self.role_lbl = QLabel(role)
        self.role_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.role_lbl.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.role_lbl.setVisible(bool(role))
        lay.addWidget(self.role_lbl)
        lay.addStretch(1)
        self._picture: QPixmap | None = None
        self.restyle()

    def set_photo(self, pm: QPixmap | None) -> None:
        if pm is None or pm.isNull():
            return
        self._picture = pm
        self.photo.setText("")
        self.photo.setStyleSheet("background:transparent;")
        self.photo.setPixmap(circle_picture(pm, PHOTO, self.devicePixelRatioF() or 1.0))

    def restyle(self) -> None:
        if self._picture is None:
            self.photo.setText(initials(self.name))
            self.photo.setStyleSheet(
                f"background:{tint_of(self.name)}; color:{P['on_accent']}; border-radius:{PHOTO // 2}px;"
                " font-size:15px; font-weight:700;")
        self.name_lbl.setStyleSheet(f"color:{P['text']}; font-size:11px; font-weight:600;"
                                    " background:transparent;")
        self.role_lbl.setStyleSheet(f"color:{P['muted']}; font-size:11px; background:transparent;")
        self._fit_role()

    def _fit_role(self) -> None:
        fm = self.role_lbl.fontMetrics()
        w = max(40, self.width() - 6)
        self.role_lbl.setText(fm.elidedText(self.role, Qt.TextElideMode.ElideRight, w))

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._fit_role()


class CastLine(QWidget):
    """The cast as a line of names under the director (CAST_KEY "names"):
    "Cast" and each name a quiet link to their titles where TMDB can find
    them, SHOWN of them and "+N" for the rest."""

    person = pyqtSignal(str, object)
    SHOWN = 8

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        from .settings_ui import FlowLayout
        self._flow = FlowLayout(self, spacing=2)
        self.label = QLabel(tr("detail_cast"))
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self._people: list[tuple[str, Any]] = []
        self._clickable = True
        self._open = False
        self.names: list[QToolButton] = []
        self.more_btn: QToolButton | None = None
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.restyle()

    def set_people(self, people: Sequence[tuple[str, str, Any, Any]],
                   clickable: bool = True) -> None:
        self._people = [(str(n), pid) for n, _r, _u, pid in people if n]
        self._clickable = clickable
        self._open = False
        self._lay_out()

    def _lay_out(self) -> None:
        while self._flow.count():
            item = self._flow.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None and w is not self.label:
                w.hide()
                w.deleteLater()
        self.names, self.more_btn = [], None
        if not self._people:
            self.hide()
            return
        self._flow.addWidget(self.label)
        shown = self._people if self._open else self._people[:self.SHOWN]
        last = len(shown) - 1
        for i, (name, pid) in enumerate(shown):
            b = QToolButton(self)
            b.setObjectName("DetailCastName")
            b.setText(as_label(name + ("," if i < last else "")))
            b.setAccessibleName(name)
            b.setAutoRaise(True)
            if self._clickable:
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.setFocusPolicy(Qt.FocusPolicy.TabFocus)
                b.setToolTip(plain_text(tr("detail_cast_find", name=name)))
                b.clicked.connect(lambda _c=False, n=name, p=pid: self.person.emit(n, p))
            else:
                b.setEnabled(False)
            self._flow.addWidget(b)
            self.names.append(b)
        rest = len(self._people) - len(shown)
        if rest > 0:
            m = QToolButton(self)
            m.setObjectName("DetailCastMore")
            m.setText(f"+{rest}")
            m.setAccessibleName(tr("sp_more"))
            m.setAutoRaise(True)
            m.setCursor(Qt.CursorShape.PointingHandCursor)
            m.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            m.clicked.connect(self._open_all)
            self._flow.addWidget(m)
            self.more_btn = m
        self.restyle()
        self.show()

    def _open_all(self) -> None:
        self._open = True
        self._lay_out()

    def restyle(self) -> None:
        self.label.setStyleSheet(f"color:{P['muted']}; font-size:12px; background:transparent;"
                                 " padding-right:4px;")
        css = (f"QToolButton#DetailCastName, QToolButton#DetailCastMore {{"
               f" color:{P['text2']}; background:transparent; border:none; padding:0 1px;"
               " font-size:12px; }"
               f"QToolButton#DetailCastName:hover, QToolButton#DetailCastMore:hover {{"
               f" color:{P['accent']}; text-decoration:underline; }}"
               f"QToolButton#DetailCastName:disabled {{ color:{P['text2']}; }}"
               f"QToolButton#DetailCastName:focus, QToolButton#DetailCastMore:focus {{"
               f" color:{P['accent']}; text-decoration:underline; }}")
        self.setStyleSheet(css)


class CastGrid(QWidget):
    """The cast once: a heading and a row of photos - as many as the
    column has room for, all of them once the chevron opens it."""

    person = pyqtSignal(str, object)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._open = False
        self._cols = 4
        self.tiles: list[PersonTile] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(8)
        self.heading = QLabel(tr("detail_cast"))
        self.heading.setTextFormat(Qt.TextFormat.PlainText)
        head.addWidget(self.heading, 1)
        self.toggle = QToolButton()
        self.toggle.setObjectName("DetailRound")
        self.toggle.setFixedSize(30, 30)
        self.toggle.setIconSize(QSize(14, 14))
        self.toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.toggle.clicked.connect(self._flip)
        head.addWidget(self.toggle)
        lay.addLayout(head)
        self._grid_host = QWidget()
        self._grid = QGridLayout(self._grid_host)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(8)
        self._grid.setVerticalSpacing(10)
        lay.addWidget(self._grid_host)
        # Its own floor, two tiles: the row laid out for a wide column would
        # otherwise hold the column at that width once it narrows again.
        self.setMinimumWidth(2 * TILE_W + 8)
        self.restyle()

    def set_people(self, people: Sequence[tuple[str, str, Any, Any]], loader: Any = None,
                   clickable: bool = True) -> None:
        """*people*: (name, role, photo address or None, TMDB person id or
        None) each; *loader* gets the photos (``get(url, callback)``).
        *clickable*: a click finds their titles (TMDB tells them)."""
        for t in self.tiles:
            self._grid.removeWidget(t)
            t.hide()
            t.deleteLater()
        self.tiles = []
        self._open = False
        for name, role, url, pid in people:
            if not name:
                continue
            t = PersonTile(name, role or "", clickable)
            if clickable:
                t.clicked.connect(lambda n=name, i=pid: self.person.emit(n, i))
            self.tiles.append(t)
            if url and loader is not None:
                loader.get(url, lambda pm, tile=t: self._photo(tile, pm))
        self.setVisible(bool(self.tiles))
        self._lay_out()

    @staticmethod
    def _photo(tile: PersonTile, pm: QPixmap | None) -> None:
        try:
            tile.set_photo(pm)
        except RuntimeError:
            pass                # the tile went with another title

    def _flip(self) -> None:
        self._open = not self._open
        self._lay_out()

    def _columns(self) -> int:
        """As many tiles as the column's width holds, two at least - no
        upper bound: a wide column showed six with ever wider gaps between
        them while the rest waited behind the chevron."""
        return max(2, (max(self.width(), 2 * TILE_W) + 8) // (TILE_W + 8))

    def _lay_out(self) -> None:
        cols = self._columns()
        before = max(self._cols, cols)
        self._cols = cols
        while self._grid.count():
            self._grid.takeAt(0)
        shown = self.tiles if self._open else self.tiles[:cols]
        for i, t in enumerate(self.tiles):
            if t in shown:
                self._grid.addWidget(t, i // cols, i % cols, Qt.AlignmentFlag.AlignTop)
                t.show()
            else:
                t.hide()
        for c in range(before):
            self._grid.setColumnStretch(c, 1 if c < cols else 0)
        more = len(self.tiles) > cols
        self.toggle.setVisible(more)
        words = tr("sp_less") if self._open else tr("sp_more")
        self.toggle.setToolTip(plain_text(words))
        self.toggle.setAccessibleName(words)
        self._toggle_icon()

    def _toggle_icon(self) -> None:
        dpr = self.devicePixelRatioF() or 1.0
        self.toggle.setIcon(glyph("up" if self._open else "down", 14, P["text2"], dpr))

    def restyle(self) -> None:
        self.heading.setStyleSheet(f"color:{P['text']}; font-size:14px; font-weight:600;"
                                   " background:transparent;")
        self.toggle.setStyleSheet(
            f"QToolButton#DetailRound {{ background:{P['btn']}; border:none; border-radius:15px; }}"
            f"QToolButton#DetailRound:hover {{ background:{P['btn_hover']}; }}"
            f"QToolButton#DetailRound:focus {{ border:2px solid {P['accent']}; }}")
        for t in self.tiles:
            t.restyle()
        self._toggle_icon()

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        if self._columns() != self._cols:
            self._lay_out()


# -- the whole --------------------------------------------------------------------

class MediaDetail(QWidget):
    """A film's, a series' or an episode's part of the column (see the
    module's docstring). The window puts its poster in ``art`` and fills the
    rest through the ``set_*`` calls; what the person does comes back as
    signals."""

    primary_clicked = pyqtSignal()
    download_clicked = pyqtSignal()
    favorite_toggled = pyqtSignal(bool)
    later_toggled = pyqtSignal(bool)
    cast_clicked = pyqtSignal()
    more_clicked = pyqtSignal(QPoint)
    imdb_clicked = pyqtSignal()
    person_clicked = pyqtSignal(str, object)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("MediaDetail")
        self._primary_kind = "play"
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(16)

        top = QHBoxLayout()
        top.setSpacing(16)
        self.art = QWidget()
        self.art.setFixedWidth(POSTER[0])
        self.art_lay = QVBoxLayout(self.art)
        self.art_lay.setContentsMargins(0, 0, 0, 0)
        self.art_lay.setSpacing(0)
        top.addWidget(self.art, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(7)
        self.title = QLabel()
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setWordWrap(True)
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        col.addWidget(self.title)
        self.line = QLabel()
        self.line.setTextFormat(Qt.TextFormat.PlainText)
        self.line.setWordWrap(True)
        self.line.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        col.addWidget(self.line)
        chips = QHBoxLayout()
        chips.setSpacing(8)
        self.rating = RatingChip()
        chips.addWidget(self.rating)
        self.imdb = QToolButton()
        self.imdb.setObjectName("DetailImdb")
        self.imdb.setText("IMDb")
        self.imdb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.imdb.setIconSize(QSize(11, 11))
        self.imdb.setCursor(Qt.CursorShape.PointingHandCursor)
        self.imdb.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.imdb.setToolTip(plain_text(tr("detail_view_imdb")))
        self.imdb.setAccessibleName(tr("detail_view_imdb"))
        self.imdb.clicked.connect(self.imdb_clicked)
        chips.addWidget(self.imdb)
        chips.addStretch(1)
        self._chips = chips
        col.addLayout(chips)
        self.director = QLabel()
        self.director.setTextFormat(Qt.TextFormat.PlainText)
        self.director.setWordWrap(True)
        self.director.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        col.addWidget(self.director)
        self.cast_line = CastLine()
        self.cast_line.hide()
        col.addWidget(self.cast_line)
        self._cast_look = "photos"
        self.state = QLabel()
        self.state.setTextFormat(Qt.TextFormat.PlainText)
        self.state.setWordWrap(True)
        self.state.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        col.addWidget(self.state)
        prog = QVBoxLayout()
        prog.setSpacing(5)
        self.left = QLabel()
        self.left.setTextFormat(Qt.TextFormat.PlainText)
        prog.addWidget(self.left)
        self.bar = QProgressBar()
        self.bar.setObjectName("EpgBar")
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 1000)
        self.bar.setFixedHeight(4)
        prog.addWidget(self.bar)
        col.addSpacing(2)
        col.addLayout(prog)
        col.addStretch(1)
        top.addLayout(col, 1)
        lay.addLayout(top)

        acts = QHBoxLayout()
        acts.setSpacing(8)
        self.play = QPushButton()
        self.play.setObjectName("Primary")
        self.play.setMinimumHeight(ACTION_H)
        self.play.setIconSize(QSize(14, 14))
        self.play.setCursor(Qt.CursorShape.PointingHandCursor)
        # As wide as its words and a little more - never the row's whole
        # width: stretched over the column it read as a long bar, not a button.
        self.play.setMinimumWidth(PRIMARY_MIN_W)
        self.play.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.play.clicked.connect(self.primary_clicked)
        acts.addWidget(self.play)
        self.download = ActionButton("download", tr("dl_download"))
        self.download.clicked.connect(self.download_clicked)
        self.favorite = ActionButton("heart", tr("sp_favorite"), toggle=True)
        self.favorite.clicked.connect(lambda: self.favorite_toggled.emit(self.favorite.isChecked()))
        self.later = ActionButton("clock", tr("sp_watch_later"), toggle=True)
        self.later.clicked.connect(lambda: self.later_toggled.emit(self.later.isChecked()))
        self.cast = ActionButton("cast", tr("ctx_cast_to_chromecast"))
        self.cast.clicked.connect(self.cast_clicked)
        self.more = ActionButton("more", tr("sp_more_actions"))
        self.more.clicked.connect(
            lambda: self.more_clicked.emit(self.more.mapToGlobal(QPoint(0, self.more.height()))))
        self.actions = [self.download, self.favorite, self.later, self.cast, self.more]
        for b in self.actions:
            acts.addWidget(b)
        acts.addStretch(1)
        lay.addLayout(acts)

        self.plot = PlotText(3, 14)
        lay.addWidget(self.plot)
        self.people = CastGrid()
        self.people.person.connect(self.person_clicked)
        self.cast_line.person.connect(self.person_clicked)
        lay.addWidget(self.people)
        self.credit = QLabel(tr("detail_tmdb_credit"))
        self.credit.setTextFormat(Qt.TextFormat.PlainText)
        self.credit.setWordWrap(True)
        lay.addWidget(self.credit)
        self.clear()
        self.restyle()

    # -- what it shows -----------------------------------------------------------

    def clear(self) -> None:
        self.title.setText("")
        for w in (self.line, self.director, self.state):
            w.setText("")
            w.hide()
        self.rating.hide()
        self.imdb.hide()
        self.left.hide()
        self.bar.hide()
        self.plot.set_text("")
        self.people.set_people([])
        self.cast_line.set_people([])
        self.credit.hide()
        self.set_primary("play", tr("btn_play"))
        self.set_download(None)
        self.set_toggles(None, None)
        self.cast.hide()
        self.more.hide()

    def set_head(self, title: str, line: str = "", director: str = "") -> None:
        self.title.setText(title)
        self.title.setAccessibleName(title)
        self._text(self.line, line)
        self._text(self.director, director)

    def set_line(self, line: str) -> None:
        self._text(self.line, line)

    def set_director(self, text: str) -> None:
        self._text(self.director, text)

    def set_state(self, text: str) -> None:
        """A download's state in words ("Downloaded · 1.4 GB")."""
        self._text(self.state, text)

    @staticmethod
    def _text(lbl: QLabel, text: str) -> None:
        lbl.setText(text)
        lbl.setVisible(bool(text))

    def set_rating(self, value: str, source: str = "", tip: str = "") -> None:
        """One rating ("7.4"), its source's short name (TMDB) and the
        words that say where it comes from; an empty *value* hides it."""
        if not value:
            self.rating.hide()
            return
        self.rating.set_rating(value, source, tip)
        self.rating.show()

    def set_imdb(self, shown: bool) -> None:
        self.imdb.setVisible(shown)

    def set_progress(self, fraction: float | None, left: str = "") -> None:
        if fraction is None:
            self.left.hide()
            self.bar.hide()
            return
        self.bar.setValue(round(max(0.0, min(1.0, fraction)) * 1000))
        self.bar.show()
        self.left.setText(left)
        self.left.setVisible(bool(left))

    def set_primary(self, kind: str, text: str, enabled: bool = True) -> None:
        """The primary action: "play", "continue", "pause" or "episodes",
        with its words."""
        self._primary_kind = kind
        self.play.setText(("  " + text) if text else "")
        self.play.setAccessibleName(text)
        self.play.setEnabled(enabled)
        self._primary_icon()

    def primary_kind(self) -> str:
        return self._primary_kind

    def _primary_icon(self) -> None:
        dpr = self.devicePixelRatioF() or 1.0
        icon = {"pause": "pause", "episodes": "chevron"}.get(self._primary_kind, "play")
        self.play.setIcon(glyph(icon, 14, P["on_accent"], dpr, rtl=self.isRightToLeft()))

    def set_download(self, kind: str | None, fraction: float = 0.0, words: str = "") -> None:
        """The download's own state, drawn: "download", "ring" (how far,
        *fraction*), "paused", "alert" (failed), "check" (downloaded); None
        hides it. *words*: what a click does."""
        if kind is None:
            self.download.hide()
            return
        self.download.set_kind(kind, fraction)
        self.download.set_words(words or tr("dl_download"))
        self.download.show()

    def set_toggles(self, favorite: bool | None, later: bool | None) -> None:
        """Favorite and Watch later, on or off; None hides one."""
        for b, on in ((self.favorite, favorite), (self.later, later)):
            b.setVisible(on is not None)
            if on is not None:
                b.blockSignals(True)
                b.setChecked(bool(on))
                b.blockSignals(False)
                b.redraw()

    def set_extra(self, cast: bool, more: bool) -> None:
        self.cast.setVisible(cast)
        self.more.setVisible(more)

    def set_plot(self, text: str) -> None:
        self.plot.set_text(text)

    def set_people(self, people: Sequence[tuple[str, str, Any, Any]], loader: Any = None,
                   clickable: bool = True) -> None:
        """The cast as Settings says it shows (set_cast_look): its photos,
        a line of names, or nothing - no photo asked for where none shows."""
        people = list(people)
        look = self._cast_look
        self.people.set_people(people if look == "photos" else [],
                               loader if look == "photos" else None, clickable)
        self.cast_line.set_people(people if look == "names" else [], clickable)
        self._cast_people = (people, loader, clickable)

    def set_cast_look(self, look: str) -> None:
        """Settings > Posters and info > Cast under a title (CAST_KEY):
        "photos", "names" or "off"; the cast shown again as it says."""
        look = look if look in CAST_LOOKS else "photos"
        if look == self._cast_look:
            return
        self._cast_look = look
        people, loader, clickable = getattr(self, "_cast_people", ([], None, True))
        self.set_people(people, loader, clickable)

    def set_credit(self, shown: bool) -> None:
        self.credit.setVisible(shown)

    # -- look ----------------------------------------------------------------------

    def restyle(self) -> None:
        self.title.setStyleSheet(f"color:{P['text']}; font-size:22px; font-weight:700;"
                                 " background:transparent;")
        self.line.setStyleSheet(f"color:{P['text2']}; font-size:13px; background:transparent;")
        self.director.setStyleSheet(f"color:{P['muted']}; font-size:12px; background:transparent;")
        self.state.setStyleSheet(f"color:{P['text2']}; font-size:12px; background:transparent;")
        self.left.setStyleSheet(f"color:{P['text2']}; font-size:12px; background:transparent;")
        self.credit.setStyleSheet(f"color:{P['muted']}; font-size:11px; background:transparent;")
        self.imdb.setStyleSheet(
            f"QToolButton#DetailImdb {{ background:{P['input']}; color:{P['text2']}; border:none;"
            " border-radius:12px; padding:3px 10px; font-size:13px; }"
            f"QToolButton#DetailImdb:hover {{ background:{P['btn']}; color:{P['text']}; }}"
            f"QToolButton#DetailImdb:focus {{ border:2px solid {P['accent']}; }}")
        dpr = self.devicePixelRatioF() or 1.0
        self.imdb.setIcon(glyph("external", 11, P["text2"], dpr))
        self.imdb.setLayoutDirection(Qt.LayoutDirection.LeftToRight if self.isRightToLeft()
                                     else Qt.LayoutDirection.RightToLeft)
        for b in self.actions:
            b.restyle()
        self.plot.restyle()
        self.people.restyle()
        self.cast_line.restyle()
        self._primary_icon()
        self.rating.update()

    def retranslate(self) -> None:
        self.download.set_words(tr("dl_download"))
        self.favorite.set_words(tr("sp_favorite"))
        self.later.set_words(tr("sp_watch_later"))
        self.cast.set_words(tr("ctx_cast_to_chromecast"))
        self.more.set_words(tr("sp_more_actions"))
        self.imdb.setToolTip(plain_text(tr("detail_view_imdb")))
        self.imdb.setAccessibleName(tr("detail_view_imdb"))
        self.people.heading.setText(tr("detail_cast"))
        self.cast_line.label.setText(tr("detail_cast"))
        self.credit.setText(tr("detail_tmdb_credit"))

    def changeEvent(self, e) -> None:
        super().changeEvent(e)
        if e.type() == e.Type.LayoutDirectionChange:
            self.restyle()
