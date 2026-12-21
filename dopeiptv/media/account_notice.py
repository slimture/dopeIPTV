"""The message over the picture that the account seems to be playing
somewhere else - or that the app's own connections take it up. When it is
said, and its words, is ui/mw_account_use.py's.

Two forms of the same words. The *card* sits where the loading indicator
does, for when there is no picture to disturb: what is going on, and two
ways on. The *strip* is one line low in the picture's corner, for when the
picture still runs. Both on the loading indicator's plate, in the theme's
colours and sized by the picture; neither takes the focus by itself. TV
mode's arrows, OK and Back come in through ``tv_action``.

It says "seems": a provider's own count of what is in use is often wrong
(core/connections.py). What a button does is for whoever listens to
``go_on`` and ``stop``; nothing here touches the stream."""
from __future__ import annotations

from PyQt6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PyQt6.QtWidgets import QPushButton, QWidget

from ..i18n import tr
from ..ui.theme import P, corner_radius
from .loading_overlay import _clamp, colours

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
        #: TV mode's choice: the ring without the focus.
        self.chosen = False

    def dress(self, size: int, pad: int, primary: bool, bare: bool = False) -> None:
        back, over, ink = ((P["accent"], P["accent_hi"], P["on_accent"]) if primary
                           else (P["btn_hover"], P["scroll"], P["text"]))
        edge = "transparent" if primary or bare else P["border_in"]
        if bare:
            back, ink = "transparent", P["text2"]
        if self.chosen:
            edge = P["text"]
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
                 title: str = "", body: str = "") -> None:
        super().__init__(parent)
        self.form = form
        self.words = {"title": title, "body": body}
        self._title = QRect()
        self._body = QRect()
        self._mark = QRectF()
        self._tf, self._bf = QFont(self.font()), QFont(self.font())
        self._radius = 12.0
        self._area: tuple[QRect, int] | None = None
        self.dressed = ""               # the theme it was laid out in
        self._on = _Button(self)
        self._stop = _Button(self)
        self._on.clicked.connect(self.go_on)
        self._stop.clicked.connect(self.stop)
        self._stop.setText(tr("acct_stop"))
        if form == CARD:
            self._on.setText(tr("acct_go_on"))
            self.setTabOrder(self._on, self._stop)
        else:
            self._on.setText("✕")
            self._on.setAccessibleName(tr("common_close"))
            self._on.setToolTip(tr("common_close"))
            self.setTabOrder(self._stop, self._on)
        self.setAccessibleName(self.words["title"])
        self.setAccessibleDescription(self.words["body"] if form == CARD else "")
        self.hide()

    def tv_action(self, action: str) -> bool:
        """One of TV mode's actions: the arrows go between the two buttons
        (up and down in a card alone - over a picture they change the
        channel), OK picks, Back is "Continue here". False for one it does
        not take."""
        if action in ("left", "right") or (self.form == CARD and action in ("up", "down")):
            self.choose(self._stop if self._on.chosen else self._on)
        elif action == "ok":
            (self._stop if self._stop.chosen else self._on).click()
        elif action == "back":
            self._on.click()
        else:
            return False
        return True

    def choose(self, button: _Button | None = None) -> None:
        """TV mode: the ring on *button*, on "Continue here" to begin with."""
        for b in (self._on, self._stop):
            b.chosen = b is (button or self._on)
        if self._area is not None:
            self.place(*self._area)

    def placed(self) -> tuple[QRect, int] | None:
        return self._area

    def chosen(self) -> bool:
        return self._on.chosen or self._stop.chosen

    def place(self, area: QRect, floor: int = 0) -> None:
        """Lay it out for the picture *area* (the parent's coordinates);
        *floor*: what the strip keeps free along the bottom (full screen's
        bar)."""
        self._area = (QRect(area), floor)
        self.dressed = P["text"] + P["accent"]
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


class AccountNoticeMixin:
    """The player's side: the one message there is, kept on the surface that
    shows the picture - docked, full screen or the pop-out."""

    _an: AccountNotice | None = None
    _an_over: QWidget | None = None     # TV mode's info bar: the strip above it

    def show_account_notice(self, form: str, title: str, body: str, tv: bool = False,
                            over: QWidget | None = None) -> None:
        """The message in *form* - one already up changes to it. *tv*: run
        from a remote, the ring on its first button; *over*: a bar low in
        the picture the strip stays above while it shows."""
        self._an_over = over
        an = self._an
        if an is not None and (an.form, an.words) != (form, {"title": title, "body": body}):
            self.hide_account_notice()
            an = None
        if an is None:
            an = self._an = AccountNotice(self, form, title, body)     # type: ignore[arg-type]
            an.go_on.connect(lambda: self.account_answered.emit(True))
            an.stop.connect(lambda: self.account_answered.emit(False))
        if tv and not an.chosen():
            an.choose()
        self.sync_account_notice()
        self._ld_refresh()              # a card has the loading indicator's place
        if form == CARD:
            self.center_btn.hide()

    def hide_account_notice(self) -> None:
        an, self._an = self._an, None
        if an is not None:
            an.hide()
            an.deleteLater()
            self._ld_refresh()

    def account_card_shown(self) -> bool:
        return self._an is not None and self._an.form == CARD

    def account_notice_key(self, action: str) -> bool:
        """TV mode's *action*, taken by the message while it is up."""
        return self._an is not None and self._an.isVisible() and self._an.tv_action(action)

    def sync_account_notice(self) -> None:
        """Over the picture as it is now: its window, size and theme."""
        an, surf = self._an, getattr(self, "_ov_surface", None)
        if an is None or surf is None:
            return
        par = surf.parentWidget() or self
        if an.parentWidget() is not par:
            an.setParent(par)
        area = QRect(surf.mapTo(par, QPoint(0, 0)), surf.size())
        floor = 0
        if self._fs_ui:
            floor = self.fs_controls.sizeHint().height() + 12
        elif self._seek_mode in ("vod", "program"):
            floor = self.seek_overlay.sizeHint().height()       # the hover scrubber
        elif getattr(self, "_local_buffer_enabled", False) or self._seek_mode == "timeline":
            floor = max(self.local_buffer_bar.sizeHint().height(),
                        self.ts_timeline.sizeHint().height())
        bar = self._an_over
        if bar is not None and bar.isVisible():
            floor = max(floor, area.bottom() - bar.mapTo(self, QPoint(0, 0)).y())
        if an.isHidden() or an.placed() != (area, floor) or an.dressed != P["text"] + P["accent"]:
            an.place(area, floor)
            an.show()
            an.raise_()
