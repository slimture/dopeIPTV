"""Small standalone widgets used by the main window (no window-state coupling)."""

from __future__ import annotations

import sys
from pathlib import Path

from PyQt6 import sip
from PyQt6.QtCore import (
    QEvent, QObject, QPointF, QRect, QRectF, QSize, Qt, QTimer, pyqtSignal,
)
from PyQt6.QtGui import (
    QColor, QFont, QFontDatabase, QIcon, QImage, QImageReader, QPainter,
    QPainterPath, QPen, QPixmap,
)
from PyQt6.QtWidgets import QPushButton, QWidget

from .. import APP_NAME
from ..media.menus import submenu  # noqa: F401 - the window's side takes it from here
from . import theme as _theme
from .theme import HEART, P, on_accent


def mono_font() -> QFont:
    """The system's own fixed-width font (Menlo, DejaVu Sans Mono,
    Consolas...). A family named "monospace" is fontconfig's, Linux's alone:
    asked for by that name on macOS, Qt went through every font's aliases
    first ("Populating font family aliases took 150 ms") and warned."""
    font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    font.setStyleHint(QFont.StyleHint.TypeWriter)
    return font


def mono_family() -> str:
    """mono_font()'s family, for a style sheet or rich text, quoted."""
    return "'" + mono_font().family().replace("'", "") + "'"


class WhileShown(QObject):
    """*timer* runs only while *widget* is on screen: started as it is shown
    (and *on_show* called once, at once), stopped as it is hidden - its own
    hide() or a parent's. A ticker for something on screen woke the app
    for nothing the rest of the time (docs/PERFORMANCE.md). Starting the
    timer while the widget is hidden is the caller's mistake; this only
    follows the widget from here on."""

    def __init__(self, widget: QWidget, timer: QTimer, on_show=None) -> None:
        super().__init__(widget)
        self._timer = timer
        self._on_show = on_show
        widget.installEventFilter(self)
        if widget.isVisible():
            timer.start()

    def eventFilter(self, obj, ev) -> bool:  # noqa: N802 - Qt hook
        kind = ev.type()
        if kind == QEvent.Type.Show:
            if not self._timer.isActive():
                self._timer.start()
                if self._on_show is not None:
                    QTimer.singleShot(0, self._on_show)
        elif kind == QEvent.Type.Hide:
            self._timer.stop()
        return False


def popup_menu_over_video(menu, global_pos) -> None:
    """Pop *menu* at *global_pos* over the video - shown, not run (popup(),
    never exec()).

    These menus open on a right-button press, and Qt follows every right
    press with a context-menu event of its own once the press is handled -
    since Qt 6.9 to the widget the pointer was last over. exec() inside the
    press ran the menu's own loop first, so that event came after a click
    on one of its items, to the widget under that item: where the menu hung
    over a list or the guide, its row's own menu opened (record...), as if
    the click went through the menu. Shown and left to its signals, the
    press ends at once and the event goes to the video, nobody's menu.

    On macOS a QMenu shown over a layer-backed QOpenGLWidget bleeds through -
    the GL surface keeps repainting behind the non-native popup, so the video
    shows through the menu. Forcing the menu to a native window (winId
    materialises its own NSWindow surface) makes it composite above the GL
    layer. A no-op cost elsewhere, so it's unconditional apart from darwin
    (media/video_thread.native_menu: never its siblings with it while the
    picture may have a thread of its own)."""
    if sys.platform == "darwin":
        from ..media.video_thread import native_menu
        native_menu(menu)
    menu.popup(global_pos)


RESIZE_MARGIN = 8          # grab band along a frameless window's edges
RESIZE_MIN_W = 320
RESIZE_MIN_H = 180


def frameless_resize_edges(win, gpos, margin: int = RESIZE_MARGIN) -> "Qt.Edge":
    """Which edges of *win* the pointer (a global QPoint) is close enough to
    grab for a resize.

    Our video windows (pop-out, multiview) are title-bar-less by default, which
    leaves them without any resize grips - the video itself has to be the
    handle. Returns no edges when the title bar is on (the system frame has its
    own grips), and while maximised or fullscreen, where a click near the
    screen edge must still reach the video."""
    if win is None or win.isMaximized() or win.isFullScreen():
        return Qt.Edge(0)
    if not (win.windowFlags() & Qt.WindowType.FramelessWindowHint):
        return Qt.Edge(0)
    g = win.frameGeometry()
    edges = Qt.Edge(0)
    if gpos.x() <= g.left() + margin:
        edges |= Qt.Edge.LeftEdge
    elif gpos.x() >= g.right() - margin:
        edges |= Qt.Edge.RightEdge
    if gpos.y() <= g.top() + margin:
        edges |= Qt.Edge.TopEdge
    elif gpos.y() >= g.bottom() - margin:
        edges |= Qt.Edge.BottomEdge
    return edges


def resize_edge_cursor(edges) -> "Qt.CursorShape":
    """The pointer shape for a grab on *edges*, so the (invisible) grab band is
    discoverable by hovering it."""
    if ((Qt.Edge.LeftEdge in edges and Qt.Edge.TopEdge in edges)
            or (Qt.Edge.RightEdge in edges and Qt.Edge.BottomEdge in edges)):
        return Qt.CursorShape.SizeFDiagCursor
    if ((Qt.Edge.RightEdge in edges and Qt.Edge.TopEdge in edges)
            or (Qt.Edge.LeftEdge in edges and Qt.Edge.BottomEdge in edges)):
        return Qt.CursorShape.SizeBDiagCursor
    if Qt.Edge.LeftEdge in edges or Qt.Edge.RightEdge in edges:
        return Qt.CursorShape.SizeHorCursor
    return Qt.CursorShape.SizeVerCursor


def start_frameless_resize(win, edges, gpos, *, native: bool = True) -> dict | None:
    """Begin a resize of *win*. Hands the drag to the window manager where that
    exists (X11, Wayland, Windows) and returns None - it owns the drag from
    there. Where it does not (macOS), returns the state to feed back into
    ``drag_frameless_resize`` on every mouse move. A frameless host may request
    client-side sizing with native=False."""
    handle = win.windowHandle() if win is not None and native else None
    if handle is not None and handle.startSystemResize(edges):
        return None
    return {"edges": edges, "from": gpos, "geo": QRect(win.geometry())}


def drag_frameless_resize(win, state, gpos, min_w: int = RESIZE_MIN_W,
                          min_h: int = RESIZE_MIN_H) -> None:
    """Apply one step of a self-driven resize (see start_frameless_resize).
    The edges being dragged move; the opposite ones stay put, and the window
    can't be squeezed below *min_w* x *min_h*."""
    if win is None or state is None:
        return
    g = QRect(state["geo"])
    dx = gpos.x() - state["from"].x()
    dy = gpos.y() - state["from"].y()
    edges = state["edges"]
    if Qt.Edge.LeftEdge in edges:
        g.setLeft(min(g.left() + dx, g.right() - min_w))
    elif Qt.Edge.RightEdge in edges:
        g.setRight(max(g.right() + dx, g.left() + min_w))
    if Qt.Edge.TopEdge in edges:
        g.setTop(min(g.top() + dy, g.bottom() - min_h))
    elif Qt.Edge.BottomEdge in edges:
        g.setBottom(max(g.bottom() + dy, g.top() + min_h))
    win.setGeometry(g)


def plain_text(text: str) -> str:
    """*text* - words a provider, a guide, a box or a server sent - for what
    has no plain mode of its own, a tooltip: Qt reads a tag there as markup
    (a programme called <img src=...> showed a picture), so what would be
    read so (Qt.mightBeRichText) is escaped, its line breaks kept; anything
    else is left as it is. A QLabel takes PlainText instead, and a message
    or a question goes through ui/message_box.py, plain text by itself."""
    text = str(text or "")
    return (Qt.convertFromPlainText(text, Qt.WhiteSpaceMode.WhiteSpaceNormal)
            if Qt.mightBeRichText(text) else text)


def as_label(text: str) -> str:
    """*text* as a menu entry's or a button's words: Qt reads "&" there as
    the mark of a shortcut letter, and "Picture & sound" showed as
    "Picture_sound" (the space underlined)."""
    return str(text or "").replace("&", "&&")


#: Between the facts of one line ("Xtream Codes · Status: Active"): where the
#: line wraps, the dot stays with the fact before it.
PARTS_SEP = "\u00a0· "


def parts_line(parts) -> str:
    """Facts on one line, a dot between them, each kept whole where the line
    wraps (its own spaces non-breaking) - a wrapped line breaks only between
    facts, never inside one: "Status: Active · Expires: 2027-01-31 (61 days
    left) · dopeIPTV uses 1 of 1 connections". Empty facts left out."""
    kept = (str(p).strip() for p in parts if p is not None)
    return PARTS_SEP.join(p.replace(" ", "\u00a0") for p in kept if p)


def flash(button: QPushButton, words: str) -> None:
    """*words* on *button* a moment, its own back after - also when it is
    pressed once more meanwhile."""
    own = button.property("own_words")
    if own is None:
        own = button.text()
        button.setProperty("own_words", own)

    def back() -> None:
        if not sip.isdeleted(button) and button.property("own_words") is not None:
            button.setText(own)
            button.setProperty("own_words", None)
    button.setText(words)
    QTimer.singleShot(1500, back)


def heart_path(size: float) -> QPainterPath:
    """A heart filling a *size* square - the website's (public/heart.svg)."""
    k = size / 24.0
    p = QPainterPath()
    p.moveTo(12 * k, 21 * k)
    p.cubicTo(12 * k, 21 * k, 4.5 * k, 16.4 * k, 2.4 * k, 11.8 * k)
    p.cubicTo(0.9 * k, 8.4 * k, 3 * k, 4.5 * k, 6.9 * k, 4.5 * k)
    p.cubicTo(9 * k, 4.5 * k, 10.5 * k, 5.6 * k, 12 * k, 7.5 * k)
    p.cubicTo(13.5 * k, 5.6 * k, 15 * k, 4.5 * k, 17.1 * k, 4.5 * k)
    p.cubicTo(21 * k, 4.5 * k, 23.1 * k, 8.4 * k, 21.6 * k, 11.8 * k)
    p.cubicTo(19.5 * k, 16.4 * k, 12 * k, 21 * k, 12 * k, 21 * k)
    p.closeSubpath()
    return p


def heart_pixmap(size: int, colour: str, scale: int = 3) -> QPixmap:
    pm = QPixmap(size * scale, size * scale)
    pm.setDevicePixelRatio(float(scale))
    pm.fill(Qt.GlobalColor.transparent)
    pr = QPainter(pm)
    pr.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pr.setPen(Qt.PenStyle.NoPen)
    pr.setBrush(QColor(colour))
    pr.drawPath(heart_path(float(size)))
    pr.end()
    return pm


_SOLECRAFT_SVG = Path(__file__).resolve().parent.parent / "assets" / "solecraft.svg"


def solecraft_pixmap(height: int, colour: str, dpr: float = 1.0) -> QPixmap | None:
    """The Solecraft logotype *height* px tall in *colour*, or None when it
    cannot be read (no file, no SVG image plugin) - callers fall back to
    the name in text."""
    reader = QImageReader(str(_SOLECRAFT_SVG))
    size = reader.size()
    if not size.isValid() or size.height() <= 0:
        return None
    px_h = max(1, round(height * dpr))
    reader.setScaledSize(QSize(round(size.width() * px_h / size.height()), px_h))
    img = reader.read()
    if img.isNull():
        return None
    img = img.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    p = QPainter(img)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    p.fillRect(img.rect(), QColor(colour))
    p.end()
    pm = QPixmap.fromImage(img)
    pm.setDevicePixelRatio(dpr)
    return pm


class SolecraftLink(QPushButton):
    """The Solecraft logotype as a quiet link: muted at rest, the text
    colour under the pointer. Text instead where the logotype cannot be
    drawn."""

    HEIGHT = 13

    def __init__(self, url: str, rest: str, hover: str,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._url = url
        self._colours = (rest, hover)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Solecraft AB")
        self.setAccessibleName("Solecraft AB")
        self.setFlat(True)
        self.setStyleSheet(
            "QPushButton { border:none; background:transparent; padding:2px 0;"
            " font-size:12px; color:%s; }"
            "QPushButton:hover { color:%s; }" % (rest, hover))
        self._paint(rest)

    def _paint(self, colour: str) -> None:
        pm = solecraft_pixmap(self.HEIGHT, colour, self.devicePixelRatioF())
        if pm is None:
            self.setText("Solecraft AB")
            return
        self.setIcon(QIcon(pm))
        self.setIconSize(QSize(round(pm.width() / pm.devicePixelRatio()),
                               self.HEIGHT))

    def enterEvent(self, event) -> None:
        self._paint(self._colours[1])
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._paint(self._colours[0])
        super().leaveEvent(event)


_TMDB_SVG = Path(__file__).resolve().parent.parent / "assets" / "tmdb.svg"
TMDB_URL = "https://www.themoviedb.org"


def tmdb_pixmap(height: int, dpr: float = 1.0) -> QPixmap | None:
    """TMDB's own logo (its short one, as TMDB publishes it - colours left
    as they are) *height* px tall, or None when it cannot be read."""
    reader = QImageReader(str(_TMDB_SVG))
    size = reader.size()
    if not size.isValid() or size.height() <= 0:
        return None
    px_h = max(1, round(height * dpr))
    reader.setScaledSize(QSize(round(size.width() * px_h / size.height()), px_h))
    img = reader.read()
    if img.isNull():
        return None
    pm = QPixmap.fromImage(img)
    pm.setDevicePixelRatio(dpr)
    return pm


class TmdbLink(QPushButton):
    """TMDB's logo beside the credit TMDB asks for, a link to its site;
    small, well below the app's own mark. The name in text where the logo
    cannot be drawn."""

    HEIGHT = 10

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("TMDB - themoviedb.org")
        self.setAccessibleName("TMDB")
        self.setFlat(True)
        self.setStyleSheet("QPushButton { border:none; background:transparent;"
                           " padding:3px 0; font-size:11px; }")
        pm = tmdb_pixmap(self.HEIGHT, self.devicePixelRatioF())
        if pm is None:
            self.setText("TMDB")
        else:
            self.setIcon(QIcon(pm))
            self.setIconSize(QSize(round(pm.width() / pm.devicePixelRatio()),
                                   self.HEIGHT))


class _ChipPainting:
    """A button drawn as a filled circle with its icon in the middle, once
    ``set_chip`` has been called (until then it paints as ever).

    One antialiased ellipse for the fill and one for the edge: a style
    sheet's border-radius drew the ring as four arcs with seams between
    them, and on a 36x34 button not even a circle - it looked unfilled."""

    _chip: tuple[QColor, QColor, QColor] | None = None

    def set_chip(self, fill: QColor, edge: QColor, hover_edge: QColor) -> None:
        self._chip = (fill, edge, hover_edge)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.update()

    def paintEvent(self, event) -> None:
        if self._chip is None:
            super().paintEvent(event)
            return
        fill, edge, hover_edge = self._chip
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        d = float(min(self.width(), self.height()))
        circle = QRectF((self.width() - d) / 2, (self.height() - d) / 2, d, d)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(fill)
        p.drawEllipse(circle)
        hot = self.underMouse() or self.isDown()
        pen = QPen(hover_edge if hot else edge, 1.5 if hot else 1.0)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        inset = pen.widthF() / 2
        p.drawEllipse(circle.adjusted(inset, inset, -inset, -inset))
        size = self.iconSize()
        if not self.icon().isNull() and size.width() > 0:
            pm = self.icon().pixmap(size, self.devicePixelRatioF())
            p.drawPixmap(QPointF(circle.center().x() - size.width() / 2,
                                 circle.center().y() - size.height() / 2), pm)
        p.end()

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self.update()


class HeartButton(_ChipPainting, QPushButton):
    """A heart: at rest in *rest* (the heart's own red by default, or a
    muted tone), heart-red under the pointer - still, no beating (a moving
    heart in the window read as nagging). ``set_rest`` re-tints it for a new
    theme. ``set_chip`` puts it on a filled circle."""

    SIZE = 18

    def __init__(self, parent=None, objectName: str = "", text: str = "",
                 size: int = 0, rest: str = "") -> None:
        super().__init__(text, parent)
        if objectName:
            self.setObjectName(objectName)
        if size:
            self.SIZE = size
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._rest = rest or HEART
        self._paint(self._rest)

    def _paint(self, colour: str) -> None:
        self.setIcon(QIcon(heart_pixmap(self.SIZE, colour)))
        self.setIconSize(QSize(self.SIZE, self.SIZE))

    def set_rest(self, colour: str) -> None:
        self._rest = colour
        if not self.underMouse():
            self._paint(colour)

    def set_heart_size(self, size: int) -> None:
        """The heart drawn at *size* (the icon rail's smaller one)."""
        if size != self.SIZE:
            self.SIZE = size
            self._paint(HEART if self.underMouse() else self._rest)

    def enterEvent(self, event) -> None:
        self._paint(HEART)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._paint(self._rest)
        super().leaveEvent(event)


class _ClickableWidget(QWidget):
    """Plain QWidget that emits clicked() on a left-button press - and, once
    it takes the keyboard's focus (``setFocusPolicy``), on Enter or Space,
    with a ring in the accent while it has it."""

    clicked = pyqtSignal()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    def keyPressEvent(self, event) -> None:      # noqa: N802 - Qt hook
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space) \
                and not event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier:
            self.clicked.emit()
            return
        super().keyPressEvent(event)

    def focusInEvent(self, event) -> None:       # noqa: N802 - Qt hook
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event) -> None:      # noqa: N802 - Qt hook
        super().focusOutEvent(event)
        self.update()

    def paintEvent(self, event) -> None:         # noqa: N802 - Qt hook
        super().paintEvent(event)
        if not self.hasFocus():
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(_theme.ACCENT), 2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 8, 8)
        p.end()


class MenuBarDot(QWidget):
    """A small accent dot on a menu bar's title (the menu holding something
    new), laid over the bar and following it; clicks go through."""

    D = 6

    def __init__(self, bar: QWidget, action) -> None:
        super().__init__(bar)
        self._bar, self._action = bar, action
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFixedSize(self.D + 2, self.D + 2)
        bar.installEventFilter(self)
        self.hide()

    def set_on(self, on: bool) -> None:
        self.setVisible(on)
        if on:
            self.place()
            self.raise_()

    def place(self) -> None:
        r = self._bar.actionGeometry(self._action)
        if r.isEmpty():
            return
        # Just past the end of the title, its top at the top of the capitals.
        fm = self._bar.fontMetrics()
        text_w = fm.horizontalAdvance(self._action.text().replace("&", ""))
        x = r.center().x() + text_w // 2 + 1
        if self._bar.layoutDirection() == Qt.LayoutDirection.RightToLeft:
            x = r.center().x() - text_w // 2 - 1 - self.width()
        baseline = r.center().y() + (fm.ascent() - fm.descent()) // 2
        self.move(x, max(0, baseline - fm.capHeight() - 1))

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt hook
        if self.isVisible() and event.type() in (QEvent.Type.Resize, QEvent.Type.Show,
                                                 QEvent.Type.LayoutRequest, QEvent.Type.FontChange,
                                                 QEvent.Type.StyleChange):
            self.place()
        return False

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt hook
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(P.get("accent", _theme.ACCENT)))
        p.drawEllipse(QRectF(1, 1, self.D, self.D))
        p.end()


def heart_shape(box: QRectF) -> QPainterPath:
    """A heart filling ``box``: two lobes on top, the point at the bottom."""
    cx, w, hh = box.center().x(), box.width(), box.height() / 0.82
    cy = box.top() + box.height() * (0.40 / 0.82)
    p = QPainterPath()
    p.moveTo(cx, cy + hh * 0.42)
    p.cubicTo(cx - w * 0.62, cy - hh * 0.02, cx - w * 0.48, cy - hh * 0.58, cx, cy - hh * 0.22)
    p.cubicTo(cx + w * 0.48, cy - hh * 0.58, cx + w * 0.62, cy - hh * 0.02, cx, cy + hh * 0.42)
    p.closeSubpath()
    return p


class _SidebarLogo(QWidget):
    """Themed mark at the top of the sidebar. A rounded accent pill with a
    play triangle on the left and three vertical audio/EQ bars on the right,
    like a stylised IPTV signal indicator. Wider than tall (roughly 2:1) so
    it fills the sidebar column nicely without a wordmark. Recolours live
    from ``P['accent']`` when the theme/accent changes (call ``update()``
    afterwards). Identical on Linux and macOS - no OS-specific paths."""

    LOGO_W = 92
    LOGO_H = 40

    clicked = pyqtSignal()
    update_clicked = pyqtSignal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedHeight(self.LOGO_H + 10)
        self.setToolTip(APP_NAME)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._update_on = False
        self._update_color = QColor("#E5484D")
        self._update_follow_accent = False
        self._bounce_dy = 0.0

    def set_compact(self, on: bool) -> None:
        """Rail mode: the same mark scaled down to fit the 60 px icon rail
        (instance attrs shadow the class constants; paintEvent reads self.*,
        so everything - pill, triangle, bars, badge - scales together)."""
        if on:
            # The 60 px rail minus the sidebar's 12 px side margins leaves
            # exactly 36 px. At 36 the mark filled that to the pixel and the
            # update badge - which overhangs the mark's right edge by half its
            # radius - was cut off. Leave a few px of slack for the badge and
            # for antialiasing on the edges.
            self.LOGO_W, self.LOGO_H = 30, 15
        else:
            for a in ("LOGO_W", "LOGO_H"):
                self.__dict__.pop(a, None)
        self.setFixedHeight(self.LOGO_H + 10)
        self.update()

    def set_update(self, on: bool, color=None, follow_accent: bool = False) -> None:
        """Show/hide the corner update badge and set its colour. Pass an
        explicit ``color`` for a fixed hue, or ``follow_accent=True`` to track
        the live theme accent (so it keeps matching when the theme changes)."""
        self._update_on = bool(on)
        self._update_follow_accent = bool(follow_accent)
        if color is not None:
            self._update_color = QColor(color)
        self.update()

    def _badge_rect(self) -> "QRectF":
        w, h = float(self.LOGO_W), float(self.LOGO_H)
        x0 = (self.width() - w) / 2.0
        y0 = (self.height() - h) / 2.0
        # Badge scales with the mark (10 px at full size, smaller on the rail).
        r = max(6.0, h * 0.25)
        cx, cy = x0 + w - r * 0.5, y0 + r * 0.5
        # Keep the badge inside the widget: it deliberately overhangs the
        # mark's corner, and on the narrow rail that overhang fell outside the
        # widget and got clipped.
        cx = min(cx, self.width() - r)
        cy = max(cy, r)
        return QRectF(cx - r, cy - r, 2 * r, 2 * r)

    def bounce(self, hops: int = 4, period_ms: int = 4000) -> None:
        """Hop the update badge ``hops`` times, one hop every ``period_ms``, to
        catch the eye at startup without nagging. Each cycle is a quick hop up
        and back down followed by a long rest before the next hop."""
        from PyQt6.QtCore import QVariantAnimation, QEasingCurve
        amp = -10.0
        anim = QVariantAnimation(self)
        anim.setDuration(period_ms)
        anim.setStartValue(0.0)
        anim.setKeyValueAt(0.05, amp)        # up quickly
        anim.setKeyValueAt(0.16, 0.0)        # settle back down
        anim.setEndValue(0.0)                # long rest until the next hop
        anim.setEasingCurve(QEasingCurve.Type.OutQuad)
        anim.setLoopCount(max(1, hops))
        anim.valueChanged.connect(self._on_bounce)
        anim.finished.connect(lambda: self._on_bounce(0.0))
        anim.start()
        self._bounce_anim = anim

    def _on_bounce(self, v) -> None:
        self._bounce_dy = float(v)
        self.update()

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            if self._update_on and self._badge_rect().contains(e.position()):
                self.update_clicked.emit()
            else:
                self.clicked.emit()
            e.accept()
            return
        super().mousePressEvent(e)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = float(self.LOGO_W), float(self.LOGO_H)
        x0 = (self.width() - w) / 2.0
        y0 = (self.height() - h) / 2.0
        accent = QColor(P.get("accent", "#4C8DFF"))
        ink = QColor(P.get("on_accent", "#FFFFFF"))
        # Rounded pill as the base.
        pill = QPainterPath()
        pill.addRoundedRect(x0, y0, w, h, h * 0.30, h * 0.30)
        painter.fillPath(pill, accent)

        # Left half: play triangle. Nudged right by a fraction so its
        # optical centre lines up with its geometric third of the pill.
        left_cx = x0 + w * 0.28
        cy = y0 + h * 0.50
        tri_h = h * 0.46
        tri_w = h * 0.42
        tri = QPainterPath()
        tri.moveTo(left_cx - tri_w * 0.55, cy - tri_h * 0.5)
        tri.lineTo(left_cx - tri_w * 0.55, cy + tri_h * 0.5)
        tri.lineTo(left_cx + tri_w * 0.55, cy)
        tri.closeSubpath()
        painter.fillPath(tri, ink)

        # Slim white divider between the play half and the signal half - a
        # subtle vertical rule that gives the mark structure.
        pen_div = QPen(QColor(ink.red(), ink.green(), ink.blue(), 90))
        pen_div.setWidthF(1.2)
        painter.setPen(pen_div)
        div_x = x0 + w * 0.48
        painter.drawLine(QPointF(div_x, y0 + h * 0.22),
                         QPointF(div_x, y0 + h * 0.78))

        # Right half: three vertical bars of varying heights (the middle is
        # tallest), reading as an EQ / signal-strength indicator.
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(ink)
        base_y = y0 + h * 0.72
        bar_w = h * 0.14
        heights = (h * 0.28, h * 0.46, h * 0.34)
        first_x = x0 + w * 0.58
        gap = h * 0.14
        for i, bh in enumerate(heights):
            bx = first_x + i * (bar_w + gap)
            painter.drawRoundedRect(
                QRectF(bx, base_y - bh, bar_w, bh),
                bar_w * 0.4, bar_w * 0.4)

        # Update badge: a small coloured circle with a white up-arrow in the
        # pill's top-right corner, drawn on top so it's always visible (a child
        # widget over this custom paint didn't render). Colour comes from the
        # caller (red at startup, theme accent after 30 s); a transient bounce
        # offset nudges it up.
        if self._update_on:
            br = self._badge_rect()
            cx = br.center().x()
            cy = br.center().y() + self._bounce_dy
            r = br.width() / 2.0
            badge_color = (QColor(P.get("accent", "#4C8DFF"))
                           if self._update_follow_accent else self._update_color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(badge_color)
            painter.drawEllipse(QPointF(cx, cy), r, r)
            aw, ah = r * 0.60, r * 0.72
            arrow = QPainterPath()
            arrow.moveTo(cx, cy - ah * 0.62)                 # tip
            arrow.lineTo(cx - aw, cy + ah * 0.12)
            arrow.lineTo(cx - aw * 0.42, cy + ah * 0.12)
            arrow.lineTo(cx - aw * 0.42, cy + ah * 0.62)     # stem
            arrow.lineTo(cx + aw * 0.42, cy + ah * 0.62)
            arrow.lineTo(cx + aw * 0.42, cy + ah * 0.12)
            arrow.lineTo(cx + aw, cy + ah * 0.12)
            arrow.closeSubpath()
            painter.fillPath(arrow, QColor(on_accent(badge_color.name())))
        painter.end()

#: The glyphs ``paint_strip_glyph`` draws.
STRIP_GLYPHS = ("minus", "plus", "pause", "play", "stop", "volume", "muted", "airplay",
                "rewind", "back", "forward", "cast", "tracks", "screen", "speaker")


def paint_strip_glyph(pr: QPainter, kind: str, s: float, col: QColor,
                      label: str = "") -> None:
    """One of the cast controls' glyphs (``STRIP_GLYPHS``) in an *s* px
    box at the painter's origin, in *col*. "back" and "forward" carry
    *label* (the seconds a skip takes) inside their arrow."""
    pr.save()
    pr.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(col)
    pen.setWidthF(s * 0.13)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    pr.setPen(pen)
    if kind == "stop":
        pr.setPen(Qt.PenStyle.NoPen)
        pr.setBrush(col)
        pr.drawRoundedRect(QRectF(s * 0.24, s * 0.24, s * 0.52, s * 0.52), s * 0.09, s * 0.09)
    elif kind in ("back", "forward"):
        # A circle wound back (or on), its arrowhead where the gap is, and
        # the seconds inside - the shape every remote uses for a skip.
        pen.setWidthF(s * 0.08)
        pr.setPen(pen)
        pr.setBrush(Qt.BrushStyle.NoBrush)
        cx, cy, r = s * 0.5, s * 0.55, s * 0.37
        ring = QRectF(cx - r, cy - r, 2 * r, 2 * r)
        fwd = kind == "forward"
        # From the top round to just short of it again, open where the
        # arrow points: to the left going back, to the right going on.
        pr.drawArc(ring, 90 * 16, (320 if fwd else -320) * 16)
        pr.setPen(Qt.PenStyle.NoPen)
        pr.setBrush(col)
        way = 1.0 if fwd else -1.0
        head = QPainterPath()
        head.moveTo(cx + way * s * 0.20, cy - r)
        head.lineTo(cx - way * s * 0.01, cy - r - s * 0.14)
        head.lineTo(cx - way * s * 0.01, cy - r + s * 0.14)
        head.closeSubpath()
        pr.drawPath(head)
        if label:
            f = QFont()
            f.setPixelSize(max(6, round(s * 0.32)))
            f.setWeight(QFont.Weight.Bold)
            pr.setFont(f)
            pr.setPen(col)
            pr.drawText(ring, int(Qt.AlignmentFlag.AlignCenter), label)
    elif kind == "cast":                    # a screen, the cast waves in its corner
        pen.setWidthF(s * 0.09)
        pr.setPen(pen)
        pr.setBrush(Qt.BrushStyle.NoBrush)
        frame = QPainterPath()
        frame.moveTo(s * 0.08, s * 0.38)
        frame.lineTo(s * 0.08, s * 0.24)
        frame.quadTo(s * 0.08, s * 0.16, s * 0.16, s * 0.16)
        frame.lineTo(s * 0.84, s * 0.16)
        frame.quadTo(s * 0.92, s * 0.16, s * 0.92, s * 0.24)
        frame.lineTo(s * 0.92, s * 0.76)
        frame.quadTo(s * 0.92, s * 0.84, s * 0.84, s * 0.84)
        frame.lineTo(s * 0.58, s * 0.84)
        pr.drawPath(frame)
        for r in (0.18, 0.34):
            pr.drawArc(QRectF(s * (0.08 - r), s * (0.84 - r), s * r * 2, s * r * 2),
                       0, 90 * 16)
        pr.setPen(Qt.PenStyle.NoPen)
        pr.setBrush(col)
        pr.drawEllipse(QPointF(s * 0.10, s * 0.82), s * 0.06, s * 0.06)
    elif kind == "screen":                  # a TV on its foot
        pen.setWidthF(s * 0.09)
        pr.setPen(pen)
        pr.setBrush(Qt.BrushStyle.NoBrush)
        pr.drawRoundedRect(QRectF(s * 0.08, s * 0.16, s * 0.84, s * 0.54), s * 0.08, s * 0.08)
        pr.drawLine(QPointF(s * 0.34, s * 0.86), QPointF(s * 0.66, s * 0.86))
    elif kind == "speaker":                 # a box, its two cones
        pen.setWidthF(s * 0.09)
        pr.setPen(pen)
        pr.setBrush(Qt.BrushStyle.NoBrush)
        pr.drawRoundedRect(QRectF(s * 0.22, s * 0.08, s * 0.56, s * 0.84), s * 0.10, s * 0.10)
        pr.drawEllipse(QPointF(s * 0.5, s * 0.62), s * 0.14, s * 0.14)
        pr.setPen(Qt.PenStyle.NoPen)
        pr.setBrush(col)
        pr.drawEllipse(QPointF(s * 0.5, s * 0.29), s * 0.07, s * 0.07)
    elif kind in ("minus", "plus"):
        pr.drawLine(QPointF(s * 0.22, s * 0.5), QPointF(s * 0.78, s * 0.5))
        if kind == "plus":
            pr.drawLine(QPointF(s * 0.5, s * 0.22), QPointF(s * 0.5, s * 0.78))
    elif kind == "pause":
        pen.setWidthF(s * 0.18)
        pr.setPen(pen)
        pr.drawLine(QPointF(s * 0.36, s * 0.22), QPointF(s * 0.36, s * 0.78))
        pr.drawLine(QPointF(s * 0.64, s * 0.22), QPointF(s * 0.64, s * 0.78))
    elif kind == "play":
        pr.setPen(Qt.PenStyle.NoPen)
        pr.setBrush(col)
        tri = QPainterPath()
        tri.moveTo(s * 0.30, s * 0.20)
        tri.lineTo(s * 0.80, s * 0.50)
        tri.lineTo(s * 0.30, s * 0.80)
        tri.closeSubpath()
        pr.drawPath(tri)
    elif kind in ("volume", "muted"):
        pr.setPen(Qt.PenStyle.NoPen)
        pr.setBrush(col)
        cone = QPainterPath()               # a small speaker
        cone.moveTo(s * 0.10, s * 0.38)
        cone.lineTo(s * 0.28, s * 0.38)
        cone.lineTo(s * 0.48, s * 0.20)
        cone.lineTo(s * 0.48, s * 0.80)
        cone.lineTo(s * 0.28, s * 0.62)
        cone.lineTo(s * 0.10, s * 0.62)
        cone.closeSubpath()
        pr.drawPath(cone)
        pen.setWidthF(s * 0.10)
        pr.setPen(pen)
        pr.setBrush(Qt.BrushStyle.NoBrush)
        if kind == "muted":                 # struck through
            pr.drawLine(QPointF(s * 0.60, s * 0.34),
                        QPointF(s * 0.88, s * 0.66))
            pr.drawLine(QPointF(s * 0.88, s * 0.34),
                        QPointF(s * 0.60, s * 0.66))
        else:                               # two waves
            for r in (0.16, 0.28):
                pr.drawArc(QRectF(s * (0.56 - r), s * (0.5 - r),
                                  s * r * 2, s * r * 2),
                           -60 * 16, 120 * 16)
    elif kind == "airplay":                 # a screen, a triangle under it
        pen.setWidthF(s * 0.10)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        pr.setPen(pen)
        pr.setBrush(Qt.BrushStyle.NoBrush)
        frame = QPainterPath()              # open at the bottom, mid-way
        frame.moveTo(s * 0.32, s * 0.70)
        frame.lineTo(s * 0.14, s * 0.70)
        frame.quadTo(s * 0.08, s * 0.70, s * 0.08, s * 0.64)
        frame.lineTo(s * 0.08, s * 0.20)
        frame.quadTo(s * 0.08, s * 0.14, s * 0.14, s * 0.14)
        frame.lineTo(s * 0.86, s * 0.14)
        frame.quadTo(s * 0.92, s * 0.14, s * 0.92, s * 0.20)
        frame.lineTo(s * 0.92, s * 0.64)
        frame.quadTo(s * 0.92, s * 0.70, s * 0.86, s * 0.70)
        frame.lineTo(s * 0.68, s * 0.70)
        pr.drawPath(frame)
        pr.setPen(Qt.PenStyle.NoPen)
        pr.setBrush(col)
        tri = QPainterPath()
        tri.moveTo(s * 0.50, s * 0.52)
        tri.lineTo(s * 0.76, s * 0.90)
        tri.lineTo(s * 0.24, s * 0.90)
        tri.closeSubpath()
        pr.drawPath(tri)
    elif kind == "rewind":                  # a clock wound back
        pen.setWidthF(s * 0.10)
        pr.setPen(pen)
        pr.setBrush(Qt.BrushStyle.NoBrush)
        # Most of a circle, with an arrowhead where the gap is - the shape
        # every remote uses for going back in time.
        pr.drawArc(QRectF(s * 0.16, s * 0.16, s * 0.68, s * 0.68),
                   100 * 16, 300 * 16)
        pr.setPen(Qt.PenStyle.NoPen)
        pr.setBrush(col)
        head = QPainterPath()
        head.moveTo(s * 0.50, s * 0.04)
        head.lineTo(s * 0.50, s * 0.30)
        head.lineTo(s * 0.26, s * 0.17)
        head.closeSubpath()
        pr.drawPath(head)
        pr.setPen(pen)                      # the hands
        pr.drawLine(QPointF(s * 0.50, s * 0.50), QPointF(s * 0.50, s * 0.32))
        pr.drawLine(QPointF(s * 0.50, s * 0.50), QPointF(s * 0.66, s * 0.58))
    else:                                   # "tracks": a caption, two lines of it
        pen.setWidthF(s * 0.085)
        pr.setPen(pen)
        pr.setBrush(Qt.BrushStyle.NoBrush)
        pr.drawRoundedRect(QRectF(s * 0.07, s * 0.16, s * 0.86, s * 0.68), s * 0.14, s * 0.14)
        for y, cut in ((0.47, (0.26, 0.40, 0.56, 0.74)), (0.65, (0.26, 0.52, 0.68, 0.74))):
            pr.drawLine(QPointF(s * cut[0], s * y), QPointF(s * cut[1], s * y))
            pr.drawLine(QPointF(s * cut[2], s * y), QPointF(s * cut[3], s * y))
    pr.restore()
