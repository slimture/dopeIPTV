"""What the paired server plays, where the picture would be.

One card (``ServerActivity``) in two forms. While nothing plays here it
stands in the picture's place and reads like a paused one: the server's pill
in its corner (media/origin_pill.py's - the same one a joined stream has
over its picture, with the same choices behind it), in the middle what the
server plays - the channel's logo where this computer has it, LIVE, the
channel, the programme - and one button, Join; under it who is watching. While something of this computer's own plays it
is one calm row over the player: the pill, what the server plays, Join.

More than one broadcast: an arrow at each side steps through them and a row
of dots says which one shows, as a picture carousel does.

No video or artwork is fetched to draw it: the logo is one the window's
loaders already hold (set_logo), else there is none.
"""
from __future__ import annotations

from typing import Callable

from PyQt6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QFontMetrics, QLinearGradient, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QLabel, QMenu, QPushButton, QSizePolicy, QToolButton, QWidget

from ..i18n import tr
from ..media.control_icons import _control_icon
from ..media.origin_pill import OriginPill
from . import a11y
from .cast_card import ArtTile, ElidedLabel
from .channel_list import paint_chevron
from .theme import P, corner_radius, ink_on, tinted
from .widgets import plain_text

#: The room round the card's parts.
MARGIN = 12
#: The row over a playing player.
ROW_H = 50
#: The least the tall form is, whatever the picture's height is set to.
TALL_LEAST = 150
#: A round arrow to the broadcast before or after.
ARROW = 28
#: A dot, the gap between two, and the most drawn at once.
DOT = 6
DOT_GAP = 6
DOTS_MOST = 7
#: Between an arrow and the dots where they stand in one line.
PAGER_GAP = 6
#: The least room for the words between two arrows at the card's sides.
WORDS_LEAST = 110
#: The channel's logo over its name in the tall form, and the gap under it.
LOGO = 64
LOGO_GAP = 10


class _Line(ElidedLabel):
    """One line that ends in "…" where its room ends - in the card's middle
    (``centred``) or at its start."""

    centred = False

    def paintEvent(self, _event) -> None:             # noqa: N802 - Qt hook
        p = QPainter(self)
        try:
            r = self.contentsRect()
            text = QFontMetrics(self.font()).elidedText(
                self.text(), Qt.TextElideMode.ElideRight, r.width())
            rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
            side = (Qt.AlignmentFlag.AlignHCenter if self.centred
                    else Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft)
            p.setPen(self.palette().color(self.foregroundRole()))
            p.drawText(r, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignAbsolute | side),
                       text)
        finally:
            p.end()


class _Arrow(QToolButton):
    """A round button, its chevron toward the broadcast before or after."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setFixedSize(ARROW, ARROW)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.left = False                               # which way its chevron points
        self.inks = (P["pane"], P["pane"], P["text"])   # at rest, lit, the chevron

    def paintEvent(self, _event) -> None:             # noqa: N802 - Qt hook
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            rest, lit, ink = (QColor(c) for c in self.inks)
            hot = self.underMouse() or self.hasFocus() or self.isDown()
            # The keyboard's place: a ring in the text's colour, as Join's.
            p.setPen(QPen(ink, 1.5) if self.hasFocus() else Qt.PenStyle.NoPen)
            p.setBrush(lit if hot else rest)
            p.drawEllipse(QRectF(self.rect()).adjusted(1, 1, -1, -1))
            paint_chevron(p, QRectF(self.rect()), False, self.left, ink)
        finally:
            p.end()


class _Dots(QWidget):
    """Which of the server's broadcasts shows: a dot each, the shown one in
    ink. More than ``DOTS_MOST``: those round the shown one, an end dot
    smaller where more follow that way."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._index = self._total = 0
        self.inks = (P["text"], P["muted"])             # the shown one, the others

    def set_place(self, index: int, total: int) -> None:
        total = max(0, int(total))
        index = min(max(0, int(index)), max(0, total - 1))
        self._index, self._total = index, total
        self.resize(self.sizeHint())
        self.update()

    def place(self) -> tuple[int, int]:
        """Which one shows, counted from 0, and of how many."""
        return self._index, self._total

    def span(self) -> tuple[int, int]:
        """The first broadcast with a dot drawn, and how many have one."""
        n = min(self._total, DOTS_MOST)
        return min(max(0, self._index - n // 2), self._total - n), n

    def sizeHint(self) -> QSize:                      # noqa: N802 - Qt hook
        n = min(self._total, DOTS_MOST)
        return QSize(max(0, n * DOT + (n - 1) * DOT_GAP), DOT)

    def paintEvent(self, _event) -> None:             # noqa: N802 - Qt hook
        first, n = self.span()
        if not n:
            return
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            on, off = (QColor(c) for c in self.inks)
            off.setAlpha(120)
            rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
            for i in range(n):
                more = (i == 0 and first > 0) or (i == n - 1 and first + n < self._total)
                d = DOT - 2 if more else DOT
                slot = n - 1 - i if rtl else i
                p.setBrush(on if first + i == self._index else off)
                p.drawEllipse(QPointF(slot * (DOT + DOT_GAP) + DOT / 2, DOT / 2), d / 2, d / 2)
        finally:
            p.end()


class ServerActivity(QWidget):
    """One broadcast at a time, keeping the chosen one across status updates."""

    step = pyqtSignal(int)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.hide()
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        # Each control hidden until it has its words (a11y.words_later).
        self.pill = a11y.words_later(OriginPill(self, card=True))
        self.pill.hide()
        self.pill.clicked.connect(self._open_menu)
        # Behind the pill, as over a joined stream's picture.
        self.here = QAction(tr("hs_here"), self)
        self.here.setToolTip(tr("hs_here_hint"))
        self.stop = QAction(tr("hs_stop_server"), self)
        self.live = QLabel(self)
        self.channel = _Line(parent=self)
        self.programme = _Line(parent=self)
        self.join = a11y.words_later(QPushButton(self))
        self.join.setCursor(Qt.CursorShape.PointingHandCursor)
        self.screen = QLabel(self)
        self.devices = ElidedLabel(parent=self)
        # The channel's logo, on a tile as the cast card has it - only one
        # the window hands it (set_logo), never letters in its place.
        self.art = ArtTile(self)
        self.art.setFixedSize(LOGO, LOGO)
        self.note = QLabel(self)
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        self.note.setWordWrap(True)
        self.note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.prev = a11y.words_later(self._arrow(-1))
        self.dots = _Dots(self)
        self.next = a11y.words_later(self._arrow(1))
        for part in (self.art, self.live, self.channel, self.programme, self.join, self.screen,
                     self.devices, self.note, self.prev, self.dots, self.next):
            part.hide()
        self.setTabOrder(self.pill, self.prev)
        self.setTabOrder(self.prev, self.next)
        self.setTabOrder(self.next, self.join)
        self._look: tuple | None = None
        self._surface = P["pane"]
        self._row = False           # one row over a playing player
        self._tall = 0              # the picture's height, from the window
        self._icon: Callable[[str], QPixmap] | None = None
        self._channel = ""          # the channel shown, whose logo set_logo may give
        # What there is to show; which of it shows is the room's to say.
        self._has: dict[str, bool] = {}

    def _arrow(self, by: int) -> _Arrow:
        btn = _Arrow(self)
        btn.clicked.connect(lambda: self.step.emit(by))
        return btn

    def set_icon(self, icon: Callable[[str], QPixmap]) -> None:
        """Who draws the server's mark in a colour (the window's own)."""
        self._icon = icon

    # -- the look ----------------------------------------------------------------

    def _style(self) -> None:
        look = (P["accent"], P["text"], P["text2"], P["bg"], P["ok"], P["pane"],
                corner_radius(14), self._row)
        if self._look == look:
            return
        self._look = look
        accent, text, secondary, bg, ok, _pane, _radius, row = look
        surface, ink = tinted(accent, bg, 0.095, text)
        self._surface = surface
        _, sub = tinted(secondary, surface, 0, text)
        _, live = tinted(ok, surface, 0, text)
        base = "background:transparent; border:none; padding:0;"
        self.live.setStyleSheet(base + f"color:{live};font-size:11px;font-weight:700;")
        self.screen.setStyleSheet(base)
        self.channel.setStyleSheet(
            base + f"color:{text};font-size:{15 if row else 22}px;font-weight:700;")
        self.programme.setStyleSheet(base + f"color:{sub};font-size:{13 if row else 14}px;")
        self.devices.setStyleSheet(base + f"color:{sub};font-size:12px;")
        self.note.setStyleSheet(base + f"color:{sub};font-size:12px;")
        radius = round(corner_radius(15 if row else 20))
        self.join.setStyleSheet(
            f"QPushButton{{background:{accent};color:{ink_on(accent)};border-radius:{radius}px;"
            f"font-size:{13 if row else 15}px;font-weight:700;"
            f"padding:{6 if row else 10}px {14 if row else 24}px;border:2px solid transparent;}}"
            f"QPushButton:hover, QPushButton:focus{{border-color:{text};}}"
            f"QPushButton:pressed{{background:{ink};color:{ink_on(ink)};}}")
        self.join.setIcon(_control_icon("play", ink_on(accent), 20))
        self.join.setIconSize(QSize(14 if row else 18, 14 if row else 18))
        rest, lit = (tinted(text, surface, ratio, text)[0] for ratio in (0.09, 0.2))
        for btn in (self.prev, self.next):
            btn.inks = (rest, lit, text)
            btn.update()
        self.dots.inks = (ink, sub)
        self.dots.update()
        self.update()

    # -- what it shows ------------------------------------------------------------

    def clear(self) -> None:
        self.hide()
        for label in (self.channel, self.programme, self.devices):
            label.clear()
            label.setToolTip("")
        self.pill.set_look("", None, False)
        self.join.setAccessibleName("")
        for part in (self.pill, self.join, self.art, self.prev, self.dots, self.next):
            part.hide()
        self._channel = ""
        self.art.set_picture(None, "logo", "")

    def _set_pill(self, server: str, menu: bool) -> None:
        self.pill.set_look(server, self._icon, menu)
        self.pill.show()
        self.pill.setAccessibleName(tr("hs_title") + " · " + server)
        self.pill.setToolTip(plain_text(tr("hs_head_paired", name=server)))

    def show_idle(self, server: str, tall: int = 0) -> None:
        """A successful status read with no visible broadcast."""
        self._row, self._tall = False, int(tall or 0)
        self._style()
        for action in (self.here, self.stop):
            action.setVisible(False)
        self._set_pill(server, False)
        self.channel.clear()
        self._channel = ""
        self.art.set_picture(None, "logo", "")
        self.programme.setText(tr("toast_nothing_playing"))
        self.programme.setToolTip(plain_text(self.programme.text()))
        self.devices.clear()
        self._has = {"programme": True}
        self._settle()

    def show_channel(self, server: str, channel: str, programme: str, who: str,
                     index: int, total: int, can_join: bool, icon, *, unshared: bool = False,
                     can_move: bool = False, media: str = "", can_stop: bool = False,
                     row: bool = False, tall: int = 0) -> None:
        """What the server plays. *row*: one row over a player that plays
        something of this computer's own; else the picture's place, *tall*
        high."""
        self._row, self._tall = bool(row), int(tall or 0)
        self._style()
        self.here.setVisible(can_move)
        self.stop.setVisible(can_stop)
        self._set_pill(server, can_move or can_stop)
        badge = {"film": "nav_movies", "episode": "nav_series"}.get(media, "mv_live")
        self.live.setText("●  " + tr(badge))
        self.channel.setText(channel)
        if channel != self._channel:
            # Another channel: its logo only once the window has one for it.
            self._channel = channel
            self.art.set_picture(None, "logo", "")
        self.programme.setText(programme)
        self.screen.setPixmap(icon)
        self.devices.setText(who)
        self.join.setText(tr("together_join"))
        self.join.setAccessibleName(tr("hsw_join", channel=channel))
        self.join.setAccessibleDescription(who)
        self.note.setText(tr("hs_unshared") if unshared else "")
        self.dots.set_place(index, total)
        # The dots are a picture: which one of how many, said in figures too.
        place = f"{index + 1} / {total}"
        self.dots.setAccessibleName(place)
        for btn, previous in ((self.prev, True), (self.next, False)):
            btn.left = previous != self.isRightToLeft()
            btn.setAccessibleName(tr("tooltip_previous_channel" if previous else "tooltip_next_channel"))
            btn.setAccessibleDescription(place)
            btn.update()
        self._has = {"art": self.art.pixmap is not None and not row,
                     "live": True, "channel": True, "programme": bool(programme),
                     "who": bool(who) and not row, "join": bool(can_join),
                     "note": bool(unshared), "pager": total > 1}
        for label in (self.channel, self.programme, self.devices):
            label.setToolTip(plain_text(label.text()))
        if row and who:
            # The row has no line for who watches: said where the pointer rests.
            self.channel.setToolTip(plain_text(f"{channel} · {who}"))
        self._settle()

    def set_logo(self, channel: str, pixmap: QPixmap | None) -> None:
        """*channel*'s logo, from the window's own loaders - kept while the
        card shows that channel, nothing for any other."""
        if not channel or channel != self._channel or pixmap is None or pixmap.isNull():
            return
        self.art.set_picture(pixmap, "logo", "")
        self.art.setAccessibleName(channel)
        if not self._row and self._has.get("channel"):
            self._has["art"] = True
            self._fit()
            self.update()

    # -- the pill's menu ------------------------------------------------------------

    def choices(self) -> list[QAction]:
        """What the pill's menu holds now."""
        return [a for a in (self.here, self.stop) if a.isVisible()]

    def _open_menu(self) -> None:
        acts = self.choices()
        if not acts:
            return
        menu = QMenu(self.window())
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        menu.setToolTipsVisible(True)
        for a in acts:
            if a is self.stop and len(acts) > 1:
                menu.addSeparator()
            menu.addAction(a)
        menu.popup(self.pill.mapToGlobal(QPoint(0, self.pill.height() + 4)))

    # -- its place and size -----------------------------------------------------------

    def is_row(self) -> bool:
        return self._row

    def _settle(self) -> None:
        self._fit()
        self.show()
        self.update()

    def resizeEvent(self, event) -> None:             # noqa: N802 - Qt hook
        super().resizeEvent(event)
        self._fit()

    def showEvent(self, event) -> None:               # noqa: N802 - Qt hook
        super().showEvent(event)
        self._fit()

    def _fit(self) -> None:
        if self._look is None:
            return
        # Measured with the fonts the stylesheets give, shown yet or not.
        for part in (self.live, self.channel, self.programme, self.join, self.devices,
                     self.note):
            part.ensurePolished()
        height = self._lay_row() if self._row else self._lay_tall()
        if self.isRightToLeft():
            # Laid out from the left; mirrored whole for a right-to-left reader.
            w = self.width()
            for part in (self.pill, self.art, self.live, self.channel, self.programme, self.join,
                         self.screen, self.devices, self.note, self.prev, self.dots, self.next):
                if not part.isHidden():
                    g = part.geometry()
                    part.move(w - g.x() - g.width(), g.y())
        if height != self.height():
            self.setFixedHeight(height)

    def _pager(self, right: int, y: int, shown: bool) -> int:
        """The arrows with the dots between them in one line, ``ARROW`` high
        from *y* and ending at *right* (hidden when not *shown*); where what
        stands before them must end."""
        parts = (self.prev, self.dots, self.next)
        for part in parts:
            part.setVisible(shown)
        if not shown:
            return right
        x = begin = right - self._pager_width()
        for part in parts:
            part.move(x, y + (ARROW - part.height()) // 2)
            x += part.width() + PAGER_GAP
        return begin - 8

    def _pager_width(self) -> int:
        return 2 * ARROW + 2 * PAGER_GAP + self.dots.sizeHint().width()

    def _lay_row(self) -> int:
        """One row: the pill, LIVE, the channel and its programme, the
        pager, Join. Where the pane is narrow the programme goes first, then
        LIVE, then the pager - never the pill, the name or Join."""
        has = self._has
        w = max(120, self.width())
        mid = ROW_H // 2
        self.art.hide()
        self.screen.hide()
        self.devices.hide()
        note_h = 0
        self.note.setVisible(has.get("note", False))
        if has.get("note"):
            note_w = w - 2 * MARGIN
            note_h = self.note.heightForWidth(note_w) + 6
            self.note.setGeometry(MARGIN, ROW_H - 4, note_w, note_h - 6)
        right = w - MARGIN
        self.join.setVisible(has.get("join", False))
        if has.get("join"):
            self.join.adjustSize()
            self.join.move(right - self.join.width(), mid - self.join.height() // 2)
            right -= self.join.width() + 8
        least = self.pill.minimumSizeHint().width() + 10 + 60     # the pill and a name
        pager = has.get("pager", False) and right - MARGIN - self._pager_width() - 8 >= least
        right = self._pager(right, mid - ARROW // 2, pager)
        self.live.adjustSize()
        live = has.get("live", False) and right - MARGIN - self.live.width() - 8 >= least + 40
        self.live.setVisible(live)
        words = right - MARGIN - 10 - (self.live.width() + 8 if live else 0)
        self.pill.fit(max(self.pill.minimumSizeHint().width(), min(200, words - 60)))
        self.pill.move(MARGIN, mid - self.pill.height() // 2)
        x = MARGIN + self.pill.width() + 10
        if live:
            self.live.move(x, mid - self.live.height() // 2)
            x += self.live.width() + 8
        room = max(0, right - x)
        self.channel.centred = self.programme.centred = False
        self.channel.setVisible(has.get("channel", False))
        name_w = min(self.channel.sizeHint().width() + 2, room)
        programme = has.get("programme", False) and room - name_w - 10 >= 40
        if has.get("programme", False) and not programme and room >= 180:
            # A long name and a programme: the name gives it two fifths.
            name_w, programme = room * 3 // 5, True
        self.programme.setVisible(programme)
        h = self.channel.sizeHint().height()
        self.channel.setGeometry(x, mid - h // 2, max(0, name_w), h)
        if programme:
            h = self.programme.sizeHint().height()
            px = x + name_w + 10
            self.programme.setGeometry(px, mid - h // 2, max(0, right - px), h)
        return ROW_H + note_h

    def _lay_tall(self) -> int:
        """The picture's place: the pill in its corner, the rest in the
        middle, one under another. More than one broadcast: an arrow at each
        side and the dots along the foot - or, on a pane too narrow for the
        words between two arrows, the arrows beside the dots there."""
        has = self._has
        w = max(120, self.width())
        inner = w - 2 * MARGIN
        if has.get("join"):
            self.join.adjustSize()
        between = max(WORDS_LEAST, self.join.width() if has.get("join") else 0)
        sides = has.get("pager", False) and inner - 2 * (ARROW + 8) >= between
        below = has.get("pager", False) and not sides and inner >= self._pager_width()
        edge = ARROW + 8 if sides else 0                # an arrow's room at each side
        foot = DOT + 10 if sides else ARROW + 8 if below else 0
        words_x, words_w = MARGIN + edge, inner - 2 * edge
        self.pill.fit(max(self.pill.minimumSizeHint().width(), inner))
        self.pill.move(MARGIN, MARGIN)
        self.channel.centred = self.programme.centred = True
        for part, key in ((self.live, "live"), (self.channel, "channel"),
                          (self.programme, "programme"), (self.join, "join"),
                          (self.screen, "who"), (self.devices, "who"), (self.note, "note")):
            part.setVisible(has.get(key, False))
        # What stands in the middle, each with the gap after it.
        block: list[tuple[QWidget | None, int, int]] = []     # (part, height, gap after)
        if has.get("live"):
            self.live.adjustSize()
            block.append((self.live, self.live.height(), 5))
        if has.get("channel"):
            block.append((self.channel, self.channel.sizeHint().height(), 1))
        if has.get("programme"):
            block.append((self.programme, self.programme.sizeHint().height(), 14))
        if has.get("join"):
            block.append((self.join, self.join.height(), 12))
        if has.get("who"):
            block.append((None, max(16, self.devices.sizeHint().height()), 6))
        if has.get("note"):
            block.append((self.note, self.note.heightForWidth(words_w), 0))
        need = sum(h + gap for _p, h, gap in block) - (block[-1][2] if block else 0)
        top = MARGIN + self.pill.height() + 8
        # The logo over the rest where the picture's place has room for it:
        # it never makes the card taller.
        art = bool(has.get("art") and block
                   and top + need + LOGO + LOGO_GAP + MARGIN + foot <= max(TALL_LEAST, self._tall))
        self.art.setVisible(art)
        if art:
            block.insert(0, (self.art, LOGO, LOGO_GAP))
            need += LOGO + LOGO_GAP
        height = max(TALL_LEAST, self._tall, top + need + MARGIN + foot)
        y = top + max(0, (height - MARGIN - foot - top - need) // 2)
        for part, h, gap in block:
            if part is None:
                self._lay_who(w, words_w, y, h)
            elif part in (self.channel, self.programme, self.note):
                part.setGeometry(words_x, y, words_w, h)
            else:
                part.move(max(words_x, (w - part.width()) // 2), y)
            y += h + gap
        for part in (self.prev, self.dots, self.next):
            part.setVisible(sides or below)
        if sides:
            at = max(top, (height - ARROW) // 2)
            self.prev.move(MARGIN, at)
            self.next.move(w - MARGIN - ARROW, at)
            self.dots.move((w - self.dots.width()) // 2, height - MARGIN - DOT)
        elif below:
            self._pager((w + self._pager_width()) // 2, height - MARGIN - ARROW, True)
        return height

    def _lay_who(self, w: int, room: int, y: int, h: int) -> None:
        """Who watches, with its mark before it, in the card's middle, no
        wider than *room*."""
        icon_w = 16
        text_w = min(self.devices.sizeHint().width() + 2, room - icon_w - 6)
        x = (w - (icon_w + 6 + text_w)) // 2
        self.screen.setGeometry(x, y + (h - icon_w) // 2, icon_w, icon_w)
        self.devices.setGeometry(QRect(x + icon_w + 6, y, max(0, text_w), h))

    def paintEvent(self, _event) -> None:             # noqa: N802 - Qt hook
        if self._look is None:
            return
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            wash = QLinearGradient(r.topLeft(), r.bottomRight())
            wash.setColorAt(0, QColor(self._surface))
            wash.setColorAt(1, QColor(P["pane"]))
            edge = QColor(P["accent"])
            edge.setAlpha(70)
            p.setPen(QPen(edge, 1))
            p.setBrush(wash)
            radius = corner_radius(14)
            p.drawRoundedRect(r, radius, radius)
        finally:
            p.end()
