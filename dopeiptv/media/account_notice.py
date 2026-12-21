"""PROTOTYPE - the message that the account seems to be playing somewhere
else. Nothing in the app makes one yet: tools/account_notice_demo.py shows
it over a playing picture.

Two forms of the same words. The *card* sits where the loading indicator
does, for when there is no picture to disturb: what is going on, and two
ways on. The *strip* is one line low in the picture's corner, for when the
picture still runs. Both on the loading indicator's plate, in the theme's
colours and sized by the picture; neither takes the focus by itself.

It says "seems": a provider's own count of what is in use is often wrong
(core/connections.py). What a button does is for whoever listens to
``go_on`` and ``stop``; nothing here touches the stream."""
from __future__ import annotations

from PyQt6.QtCore import QPointF, QRect, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PyQt6.QtWidgets import QPushButton, QWidget

from ..ui.theme import P, corner_radius
from .loading_overlay import _clamp, colours

#: The words, in English until the proposal is decided (then i18n.py).
WORDS = {
    "title": "Your account seems to be playing on another device",
    "body": "It allows one stream at a time, so the two interrupt each other. "
            "Stop it there, or stop here.",
    "go_on": "Continue here",
    "stop": "Stop here",
    "close": "Close",
}

CARD, STRIP = "card", "strip"

#: A little denser than the loading indicator's: a button must stand out
#: from it over a white picture too.
PLATE_ALPHA = 0.96


class _Button(QPushButton):
    """A flat button; a ring in the text's colour while the keyboard is on it."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAutoDefault(True)

    def dress(self, size: int, pad: int, primary: bool, bare: bool = False) -> None:
        back, over, ink = ((P["accent"], P["accent_hi"], P["on_accent"]) if primary
                           else (P["btn_hover"], P["scroll"], P["text"]))
        edge = "transparent" if primary or bare else P["border_in"]
        if bare:
            back, ink = "transparent", P["text2"]
        r = round(corner_radius(size * 0.62))
        self.setStyleSheet(
            f"QPushButton {{ background:{back}; color:{ink}; border:2px solid {edge};"
            f" border-radius:{r}px; padding:0 {pad}px; font-size:{size}px;"
            f" font-weight:600; min-width:0; min-height:0; }}"
            f"QPushButton:hover {{ background:{over}; }}"
            f"QPushButton:focus {{ border-color:{P['text']}; }}")


class AccountNotice(QWidget):
    """The message, as a CARD or a STRIP (see the module)."""

    go_on = pyqtSignal()
    stop = pyqtSignal()

    #: How far the strip keeps from the picture's edges.
    INSET = 24

    def __init__(self, parent: QWidget | None = None, form: str = CARD,
                 words: dict[str, str] | None = None) -> None:
        super().__init__(parent)
        self.form = form
        self.words = {**WORDS, **(words or {})}
        self._title = QRect()
        self._body = QRect()
        self._mark = QRectF()
        self._tf, self._bf = QFont(self.font()), QFont(self.font())
        self._radius = 12.0
        self._on = _Button(self)
        self._stop = _Button(self)
        self._on.clicked.connect(self.go_on)
        self._stop.clicked.connect(self.stop)
        self._stop.setText(self.words["stop"])
        if form == CARD:
            self._on.setText(self.words["go_on"])
            self.setTabOrder(self._on, self._stop)
        else:
            self._on.setText("✕")
            self._on.setAccessibleName(self.words["close"])
            self._on.setToolTip(self.words["close"])
            self.setTabOrder(self._stop, self._on)
        self.setAccessibleName(self.words["title"])
        self.setAccessibleDescription(self.words["body"] if form == CARD else "")
        self.hide()

    def place(self, area: QRect, floor: int = 0) -> None:
        """Lay it out for the picture *area* (the parent's coordinates);
        *floor*: what the strip keeps free along the bottom (full screen's
        bar)."""
        w, h = max(1, area.width()), max(1, area.height())
        s = _clamp(h / 800.0, 0.4, 1.35)
        size = self._card(w, h, s) if self.form == CARD else self._strip(w, s)
        if self.form == CARD:
            x = area.x() + (w - size.width()) // 2
            y = area.y() + max(6, min(round(h * 0.47) - size.height() // 2,
                                      h - size.height() - 6))
        else:
            inset = self.INSET if w >= 640 else 10
            # The end side: full screen's channel and programme are on the other.
            x = area.x() + w - inset - size.width()
            if self.layoutDirection() == Qt.LayoutDirection.RightToLeft:
                x = area.x() + inset
            y = area.y() + h - size.height() - inset - floor
        self.setGeometry(x, y, size.width(), size.height())
        self.update()

    def _card(self, w: int, h: int, s: float) -> QSize:
        pad = round(_clamp(28 * s, 14, 38))
        gap = round(_clamp(14 * s, 8, 20))
        self._tf.setPixelSize(round(_clamp(23 * s, 14, 31)))
        self._tf.setWeight(QFont.Weight.DemiBold)
        self._bf.setPixelSize(round(_clamp(17 * s, 12, 23)))
        bs = round(_clamp(16 * s, 12, 22))
        bh = round(bs * 2.35)
        for b, primary in ((self._on, True), (self._stop, False)):
            b.dress(bs, round(bs * 1.1), primary)
        ons, stops = self._on.sizeHint().width(), self._stop.sizeHint().width()
        row = ons + gap + stops
        inner = min(w - 24 - 2 * pad, max(row, round(520 * max(s, 0.62))))
        flags = int(Qt.AlignmentFlag.AlignHCenter) | int(Qt.TextFlag.TextWordWrap)

        def tall(font: QFont, text: str) -> int:
            return QFontMetrics(font).boundingRect(QRect(0, 0, inner, 10_000), flags, text).height()

        stacked = row > inner
        buttons = 2 * bh + gap // 2 if stacked else bh
        th, bh_text = tall(self._tf, self.words["title"]), tall(self._bf, self.words["body"])
        mark = round(_clamp(46 * s, 26, 62))
        # The mark goes first in a low picture, then the explanation: what
        # it is about and the two ways on always stay.
        for with_mark, with_body in ((True, True), (False, True), (False, False)):
            height = (pad + (mark + gap if with_mark else 0) + th
                      + (gap // 2 + bh_text if with_body else 0) + round(gap * 1.4) + buttons + pad)
            if height <= h - 12:
                break
        y = pad
        self._mark = QRectF()
        if with_mark:
            self._mark = QRectF(pad + (inner - mark * 1.5) / 2, y, mark * 1.5, mark)
            y += mark + gap
        self._title = QRect(pad, y, inner, th)
        y += th
        self._body = QRect()
        if with_body:
            y += gap // 2
            self._body = QRect(pad, y, inner, bh_text)
            y += bh_text
        y += round(gap * 1.4)
        if stacked:
            self._on.setGeometry(pad, y, inner, bh)
            self._stop.setGeometry(pad, y + bh + gap // 2, inner, bh)
        else:
            left = pad + (inner - row) // 2
            first, second = (self._on, ons), (self._stop, stops)
            if self.layoutDirection() == Qt.LayoutDirection.RightToLeft:
                first, second = second, first
            first[0].setGeometry(left, y, first[1], bh)
            second[0].setGeometry(left + first[1] + gap, y, second[1], bh)
        self._radius = corner_radius(round(_clamp(18 * s, 11, 24)))
        return QSize(inner + 2 * pad, height)

    def _strip(self, w: int, s: float) -> QSize:
        size = round(_clamp(16 * s, 13, 21))
        self._tf.setPixelSize(size)
        self._tf.setWeight(QFont.Weight.Medium)
        pad, gap = round(size * 0.7), round(size * 0.8)
        bh = round(size * 2.1)
        self._stop.dress(size - 1, round(size * 0.8), False)
        self._on.dress(size - 1, 0, False, bare=True)
        sw = self._stop.sizeHint().width()
        mark = round(size * 1.35)
        fixed = pad + round(mark * 1.5) + gap + gap + sw + 4 + bh + pad
        fm = QFontMetrics(self._tf)
        flags = int(Qt.AlignmentFlag.AlignVCenter) | int(Qt.TextFlag.TextWordWrap)
        text = self.words["title"]
        room = max(60, min(w - 20, round(900 * max(s, 0.7))) - fixed)
        box = fm.boundingRect(QRect(0, 0, room, 10_000), flags, text)
        tw = min(room, box.width() + 2)
        height = max(bh, box.height()) + 2 * round(pad * 0.75)
        width = fixed + tw
        mid = height // 2
        x = pad
        spots = []
        for part in (round(mark * 1.5), gap, tw, gap, sw, 4, bh):
            spots.append((x, part))
            x += part
        if self.layoutDirection() == Qt.LayoutDirection.RightToLeft:
            spots = [(width - at - part, part) for at, part in spots]
        self._mark = QRectF(spots[0][0], mid - mark / 2, spots[0][1], mark)
        self._title = QRect(spots[2][0], 0, tw, height)
        self._stop.setGeometry(spots[4][0], mid - bh // 2, sw, bh)
        self._on.setGeometry(spots[6][0], mid - bh // 2, bh, bh)
        self._radius = corner_radius(round(_clamp(14 * s, 11, 20)))
        return QSize(width, height)

    def paintEvent(self, _event) -> None:             # noqa: N802 - Qt hook
        plate, text, muted = colours()
        plate.setAlphaF(PLATE_ALPHA)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(plate)
        p.drawRoundedRect(QRectF(self.rect()), self._radius, self._radius)
        if not self._mark.isNull():
            paint_two_screens(p, self._mark, muted, QColor(P["accent"]))
        wrap = int(Qt.TextFlag.TextWordWrap)
        side = Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop
        if self.form == STRIP:
            side = Qt.AlignmentFlag.AlignVCenter | (
                Qt.AlignmentFlag.AlignRight
                if self.layoutDirection() == Qt.LayoutDirection.RightToLeft
                else Qt.AlignmentFlag.AlignLeft)
        p.setPen(text)
        p.setFont(self._tf)
        p.drawText(self._title, int(side) | wrap, self.words["title"])
        if not self._body.isNull():
            p.setPen(muted)
            p.setFont(self._bf)
            p.drawText(self._body, int(side) | wrap, self.words["body"])
        p.end()


def paint_two_screens(p: QPainter, r: QRectF, far: QColor, near: QColor) -> None:
    """Two screens side by side in *r*: another one, and this one playing."""
    pen = QPen(far)
    pen.setWidthF(max(1.5, r.height() * 0.07))
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    w, h, line = r.width(), r.height(), pen.widthF()
    p.setBrush(Qt.BrushStyle.NoBrush)
    for x, colour in ((r.x() + line / 2, far), (r.x() + w * 0.59 - line / 2, near)):
        pen.setColor(colour)
        p.setPen(pen)
        box = QRectF(x, r.y() + h * 0.16, w * 0.41, h * 0.5)
        p.drawRoundedRect(box, h * 0.09, h * 0.09)
        mid = box.center().x()
        p.drawLine(QPointF(mid - w * 0.09, r.y() + h * 0.84), QPointF(mid + w * 0.09, r.y() + h * 0.84))
        c, t = box.center(), h * 0.11
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(colour)
        p.drawPolygon([QPointF(c.x() - t * 0.75, c.y() - t), QPointF(c.x() + t, c.y()),
                       QPointF(c.x() - t * 0.75, c.y() + t)])
        p.setBrush(Qt.BrushStyle.NoBrush)
