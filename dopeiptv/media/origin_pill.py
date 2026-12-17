"""Where what plays comes from, said in the picture's top-left corner.

While the window says what plays is another computer's (``set_origin``: a
paired home server's stream) a pill there names it - its icon, its name, a
chevron - and a click opens the window's own menu for it (watch only here,
stop here, stop on the server). It is up with the player's controls: in
the docked player while the pointer moves over the picture and
``HOVER_MS`` after, as the docked scrubber comes and goes, in full screen
and a pop-out that hides its bar with their controls, going with them - and
for ``FIRST_MS`` from the moment a stream's origin is told and again from
its first picture (a stream slow to start used them up while it loaded), so
one joined anywhere says where it is from. The TIMESHIFT and speed pills sit
beside it; stats for nerds, which lie in the same corner, have it to
themselves while they show.

While the window waits for that computer to play again
(``set_origin_waiting``) one line in the picture's middle says so, with its
one way out.

The player knows nothing of servers: it is told a name, who draws the icon
and who fills the menu. Mixed into EmbeddedPlayer; it reads the player's
attributes.
"""
from __future__ import annotations

from typing import Callable

from PyQt6.QtCore import QPoint, QPointF, QRectF, QSize, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QMenu, QPushButton, QWidget

from ..core.log import log
from ..ui.theme import P, corner_radius, tinted

#: How long the pill stays up from the moment a stream's origin is told,
#: and from that stream's first picture, whatever the controls do (ms).
FIRST_MS = 8000
#: How long the pill stays up in the docked player after the pointer last
#: moved over the picture (ms) - the player's controls' own fade.
HOVER_MS = 3000
#: The picture's own ground, for the ink that must read on the pill there.
_GLASS = "#141418"

IconFn = Callable[[str], QPixmap]


def _plain(words: str) -> str:
    """*words* for a tooltip, which has no plain mode: what Qt would read
    as markup escaped (ui/widgets.plain_text's rule - media imports nothing
    of ui but its colours)."""
    words = str(words or "")
    return (Qt.convertFromPlainText(words, Qt.WhiteSpaceMode.WhiteSpaceNormal)
            if Qt.mightBeRichText(words) else words)


class OriginPill(QPushButton):
    """The pill itself, painted: icon, name and - where a click opens a
    menu - a chevron. On the picture (dark glass, white ink) or, *card*, on
    a surface of the theme's own."""

    HEIGHT = 26
    PAD = 10
    ICON = 14
    GAP = 6
    CHEVRON = 8

    def __init__(self, parent: QWidget | None = None, *, card: bool = False) -> None:
        super().__init__(parent)
        self._card = card
        self._name = ""
        self._icon: IconFn | None = None
        self._has_menu = False
        self.setObjectName("OriginPill")
        self.setFlat(True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        # Over the picture the keys are the player's (the same choices are
        # in its options menu); on a card it is a control like any other.
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus if card else Qt.FocusPolicy.NoFocus)
        self.setFixedHeight(self.HEIGHT)

    def name(self) -> str:
        return self._name

    def has_menu(self) -> bool:
        return self._has_menu

    def set_look(self, name: str, icon: IconFn | None, menu: bool) -> None:
        self._name = str(name or "")
        self._icon = icon
        self._has_menu = bool(menu)
        self.setCursor(Qt.CursorShape.PointingHandCursor if menu
                       else Qt.CursorShape.ArrowCursor)
        self.fit(self.maximumWidth())
        self.update()

    def _font(self) -> QFont:
        f = QFont(self.font())
        f.setPixelSize(12)
        f.setWeight(QFont.Weight.Bold)
        return f

    def _fixed(self) -> int:
        """Everything but the name: the padding, the icon, the chevron."""
        w = 2 * self.PAD
        if self._icon is not None:
            w += self.ICON + self.GAP
        if self._has_menu:
            w += self.GAP + self.CHEVRON
        return w

    def sizeHint(self) -> QSize:                      # noqa: N802 - Qt hook
        text = QFontMetrics(self._font()).horizontalAdvance(self._name)
        return QSize(self._fixed() + text + 1, self.HEIGHT)

    def minimumSizeHint(self) -> QSize:               # noqa: N802 - Qt hook
        return QSize(self._fixed() + 24, self.HEIGHT)

    def fit(self, room: int) -> None:
        """As wide as its words, never wider than *room*: the name ends in
        "…" where the room does."""
        want = self.sizeHint().width()
        least = self.minimumSizeHint().width()
        self.setFixedWidth(max(least, min(want, int(room)))
                           if 0 < room < 16_000_000 else want)

    def _colours(self) -> tuple[QColor, QColor | None, str, str]:
        hot = self._has_menu and (self.underMouse() or self.isDown())
        if self._card:
            fill = tinted(P["text"], P["pane"], 0.15 if hot else 0.09, P["text"])[0]
            return QColor(fill), None, P["text"], tinted(P["accent"], fill, 0, P["text"])[1]
        fill = QColor(0, 0, 0, 200 if hot else 150)
        return fill, QColor(255, 255, 255, 46), "#FFFFFF", tinted(P["accent"], _GLASS, 0, "#FFFFFF")[1]

    def paintEvent(self, _event) -> None:             # noqa: N802 - Qt hook
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            fill, edge, ink, mark = self._colours()
            r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            radius = corner_radius(r.height() / 2)
            p.setPen(QPen(edge, 1) if edge is not None else Qt.PenStyle.NoPen)
            p.setBrush(fill)
            p.drawRoundedRect(r, radius, radius)
            if self.hasFocus():
                p.setPen(QPen(QColor(P["accent"]), 2))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
            rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
            left, right = float(self.PAD), float(self.width() - self.PAD)
            mid = self.height() / 2
            if self._icon is not None:
                try:
                    pm = self._icon(mark)
                except Exception as e:      # the window's painter, not ours
                    log.debug("origin pill: no icon: %s", e)
                    pm = None
                x = right - self.ICON if rtl else left
                if pm is not None and not pm.isNull():
                    p.drawPixmap(QPointF(x, mid - self.ICON / 2), pm)
                if rtl:
                    right -= self.ICON + self.GAP
                else:
                    left += self.ICON + self.GAP
            if self._has_menu:
                x = left if rtl else right - self.CHEVRON
                tick = QPainterPath()
                tick.moveTo(x + 0.5, mid - 1.5)
                tick.lineTo(x + self.CHEVRON / 2, mid + 2.5)
                tick.lineTo(x + self.CHEVRON - 0.5, mid - 1.5)
                pen = QPen(QColor(ink), 1.6)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                p.setPen(pen)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setOpacity(0.8)
                p.drawPath(tick)
                p.setOpacity(1.0)
                if rtl:
                    left += self.CHEVRON + self.GAP
                else:
                    right -= self.CHEVRON + self.GAP
            font = self._font()
            p.setFont(font)
            p.setPen(QColor(ink))
            room = max(0.0, right - left)
            text = QFontMetrics(font).elidedText(self._name, Qt.TextElideMode.ElideRight,
                                                 int(room) + 1)
            p.drawText(QRectF(left, 0, room + 1, self.height()),
                       int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignAbsolute
                           | (Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft)),
                       text)
        finally:
            p.end()


class OriginWait(QFrame):
    """One line where the picture would be while the window waits for the
    other computer to play again: what it waits for and the one way out."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("OriginWait")
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 7, 8, 7)
        row.setSpacing(8)
        self.icon = QLabel()
        self.icon.setStyleSheet("background: transparent;")
        self.words = QLabel()
        self.words.setTextFormat(Qt.TextFormat.PlainText)
        self.words.setWordWrap(True)
        self.leave = QPushButton()      # shown with its words (set_words)
        self.leave.setCursor(Qt.CursorShape.PointingHandCursor)
        self.leave.hide()
        row.addWidget(self.icon)
        row.addWidget(self.words, 1)
        row.addWidget(self.leave)

    def set_words(self, words: str, leave: str, icon: IconFn | None) -> None:
        self.words.setText(words)
        self.leave.setText(leave)
        self.leave.show()
        self.leave.setAccessibleName(leave)
        self.leave.setAccessibleDescription(words)
        pm = None
        if icon is not None:
            try:
                pm = icon(tinted(P["accent"], _GLASS, 0, "#FFFFFF")[1])
            except Exception as e:
                log.debug("origin wait: no icon: %s", e)
        self.icon.setVisible(pm is not None)
        if pm is not None:
            self.icon.setPixmap(pm)
        radius = round(corner_radius(10))
        self.setStyleSheet(
            f"QFrame#OriginWait {{ background: rgba(20,20,26,225);"
            f" border: 1px solid rgba(255,255,255,46); border-radius: {radius}px; }}"
            "QFrame#OriginWait QLabel { background: transparent; color: #FFFFFF;"
            " font-size: 13px; font-weight: 600; }"
            "QFrame#OriginWait QPushButton { background: rgba(255,255,255,30);"
            " color: #FFFFFF; border: 2px solid transparent;"
            f" border-radius: {max(2, radius - 3)}px; padding: 5px 11px;"
            " font-size: 12px; font-weight: 600; }"
            "QFrame#OriginWait QPushButton:hover { background: rgba(255,255,255,54); }"
            f"QFrame#OriginWait QPushButton:focus {{ border-color: {P['accent']}; }}")


class OriginPillMixin:
    def _origin_init(self) -> None:
        # (name, tip, icon, fill): what the window said plays from elsewhere,
        # and the stream it said it of - another one is nobody's until told.
        self._origin: tuple | None = None
        self._origin_url: str | None = None
        self._origin_wait: Callable[[], None] | None = None
        # Siblings of the video like the TIMESHIFT pill, never children of
        # the GL surface (see EmbeddedPlayer's _blackout).
        # Named when the window says whose it is (it marks both controls so:
        # ui/mw_build_detail.py - media imports nothing of ui but its colours).
        b = self.origin_btn = OriginPill(self)
        b.clicked.connect(self._origin_clicked)
        b.hide()
        w = self.origin_wait = OriginWait(self)
        w.leave.clicked.connect(self._origin_leave)
        w.hide()
        self._origin_first = QTimer(self)
        self._origin_first.setSingleShot(True)
        self._origin_first.setInterval(FIRST_MS)
        self._origin_first.timeout.connect(self._origin_sync)
        self._origin_hover = QTimer(self)
        self._origin_hover.setSingleShot(True)
        self._origin_hover.setInterval(HOVER_MS)
        self._origin_hover.timeout.connect(self._origin_sync)
        self.stats_shown.connect(lambda _on: self._origin_sync())
        self.first_frame.connect(lambda _ahead: self._origin_picture())

    # -- what the window says ---------------------------------------------------

    def set_origin(self, name: str, *, tip: str = "", icon: IconFn | None = None,
                   menu: Callable[[QMenu], None] | None = None) -> None:
        """What plays comes from *name*: the pill in the picture's corner,
        with *tip* (plain words) said for it and *menu* filling its menu on
        a click (none: the pill only says where it is from)."""
        name = str(name or "").strip()
        if not name:
            self.clear_origin()
            return
        fresh = self._origin is None or self._origin[:2] != (name, tip)
        self._origin = (name, tip, icon, menu)
        self._origin_url = self.current_url
        self._origin_wait = None
        self.origin_wait.hide()
        b = self.origin_btn
        b.set_look(name, icon, menu is not None)
        # A title in it is a provider's word: never read as markup.
        b.setToolTip(_plain(tip))
        b.setAccessibleName(tip or name)
        if fresh:
            self._origin_first.start()
        self._origin_sync()

    def set_origin_waiting(self, words: str, leave: str, on_leave: Callable[[], None],
                           icon: IconFn | None = None) -> None:
        """Nothing plays and the window waits for the other computer:
        *words* in the picture's middle and one button, *leave*."""
        self._origin = None
        self._origin_url = None
        self._origin_first.stop()
        self._origin_wait = on_leave
        self.origin_wait.set_words(words, leave, icon)
        self._origin_sync()

    def clear_origin(self) -> None:
        if self._origin is None and self._origin_wait is None:
            return
        self._origin = None
        self._origin_url = None
        self._origin_wait = None
        self._origin_first.stop()
        self._origin_sync()

    def origin_name(self) -> str:
        """Whose stream the pill names now ("" for none)."""
        if self._origin is None or self.current_url != self._origin_url:
            return ""
        return self._origin[0]

    def origin_waiting(self) -> bool:
        return self._origin_wait is not None

    # -- when it shows -----------------------------------------------------------

    def _origin_up(self) -> bool:
        """Whether the pill shows now: up with the player's controls."""
        if (self._origin is None or self.current_url is None
                or self.current_url != self._origin_url):
            return False
        if self._stats_timer.isActive():
            return False                # the same corner is the stats'
        if self._origin_first.isActive() or self._origin_menu_open():
            return True
        if self._fs_ui:
            return self.fs_controls.isVisible()
        if self._in_popout() and self._popout_autohide:
            return self.bar.isVisible()
        return self._origin_hover.isActive()

    def _origin_reveal(self) -> None:
        """The pointer moved over the picture: up for HOVER_MS from now
        where nothing else decides it (the docked player)."""
        if self._origin is None:
            return
        self._origin_hover.start()
        self._origin_sync()

    def _origin_picture(self) -> None:
        """The stream's first picture: its first moments again from now -
        a stream that took longer than FIRST_MS to start (the server
        opening a channel nobody watched there) had used them up while it
        loaded, and the pill was gone as the picture came."""
        if self._origin is not None and self.current_url == self._origin_url:
            self._origin_first.start()
        self._origin_sync()

    def _origin_menu_open(self) -> bool:
        menu = getattr(self, "_origin_menu", None)
        try:
            return menu is not None and menu.isVisible()
        except RuntimeError:            # deleted with its window
            return False

    def _origin_sync(self) -> None:
        """Show, place or hide the pill and the waiting line for the state
        the player is in now; the pills beside it follow."""
        b, w = self.origin_btn, self.origin_wait
        if self._origin_up():
            self._place_origin()
            if b.isHidden():
                b.show()
            b.raise_()
        elif not b.isHidden():
            b.hide()
        if self._origin_wait is not None and self.current_url is None:
            self._place_origin_wait()
            if w.isHidden():
                w.show()
            w.raise_()
        elif not w.isHidden():
            w.hide()
        self._origin_neighbours()

    def _origin_neighbours(self) -> None:
        if self.live_badge.isVisible():
            self._place_live_badge()
        if self.speed_badge.isVisible():
            self._place_speed_badge()

    def _origin_corner(self, widget: QWidget) -> QPoint:
        """The top-left of the surface that has the picture, in *widget*'s
        parent's coordinates (they need not share a parent: the pop-out)."""
        surf = self._ov_surface
        par = widget.parentWidget()
        try:
            return surf.mapTo(par, QPoint(0, 0)) if par is not None else surf.geometry().topLeft()
        except (RuntimeError, TypeError):
            return surf.geometry().topLeft()

    def _place_origin(self) -> None:
        b = self.origin_btn
        b.fit(max(60, self._ov_surface.width() - 24))
        tl = self._origin_corner(b)
        b.move(tl.x() + 12, tl.y() + 12)

    def _place_origin_wait(self) -> None:
        w, surf = self.origin_wait, self._ov_surface
        # One line where the picture has the room, wrapped where it has not.
        cap = max(120, surf.width() - 24)
        w.words.setWordWrap(False)
        hint = w.sizeHint()
        if hint.width() <= cap:
            w.resize(hint)
        else:
            w.words.setWordWrap(True)
            tall = w.heightForWidth(cap)
            w.resize(cap, tall if tall > 0 else w.sizeHint().height())
        tl = self._origin_corner(w)
        w.move(tl.x() + max(12, (surf.width() - w.width()) // 2),
               tl.y() + max(12, (surf.height() - w.height()) // 2))

    def _origin_beside(self, badge: QWidget) -> tuple[int, int] | None:
        """Where *badge* (the TIMESHIFT or speed pill) goes when the origin
        pill is up over the same picture: right of it, on its middle line."""
        b = self.origin_btn
        if b.isHidden() or b.parentWidget() is not badge.parentWidget():
            return None
        g = b.geometry()
        return g.right() + 8, g.top() + (g.height() - badge.height()) // 2

    # -- a click -----------------------------------------------------------------

    def _origin_clicked(self) -> None:
        fill = self._origin[3] if self._origin else None
        if fill is None:
            return
        b = self.origin_btn
        # The pill's own window's: in the pop-out it lies in another one.
        menu = self._origin_menu = QMenu(b.window())
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        try:
            fill(menu)
        except Exception as e:          # the window's, never the player's fault
            log.warning("origin pill: its menu was not filled: %s", e)
        if menu.isEmpty():
            menu.deleteLater()
            self._origin_menu = None
            return
        menu.aboutToHide.connect(lambda: QTimer.singleShot(0, self._origin_sync))
        # Shown and left to its signals, never exec'd inside the press
        # (ui/widgets.popup_menu_over_video says why); on macOS a native
        # window of its own, so the picture does not show through it.
        from .video_thread import native_menu
        native_menu(menu)
        menu.popup(b.mapToGlobal(QPoint(0, b.height() + 4)))

    def _origin_leave(self) -> None:
        fn = self._origin_wait
        if fn is not None:
            fn()
