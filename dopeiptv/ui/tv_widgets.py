"""TV mode's building blocks, drawn to be read from the sofa: tiles,
shelves, big lists and a poster grid, the on-screen keyboard, the colour
keys, the info bar and the REC mark over the picture, and the app's
questions asked large (``TvAsk``), answered with the remote.

Sizes are for a 1080-line screen (``px``: scaled to the one TV mode opens
on); colours are the theme's (``P``), the accent being the focus ring.
Pure presentation - what a tile does is the screen's (ui/tv_mode.py).
"""

from __future__ import annotations

import time

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QPointF, QRect, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import (
    QAbstractButton, QAbstractItemView, QDialog, QFrame, QGridLayout, QHBoxLayout,
    QLabel, QListView, QScrollArea, QStyledItemDelegate, QVBoxLayout,
    QWidget,
)

from ..core import tv_nav
from ..i18n import tr
from .channel_list import ChannelListModel
from .series_cards import ImageSource
from .theme import ACCENTS, P

_unit = [1.0]


def set_unit(screen_height: int) -> float:
    """Scale TV mode's sizes to *screen_height* (1.0 on a 1080-line one)."""
    _unit[0] = max(0.6, min(1.6, (screen_height or 1080) / 1080.0))
    return _unit[0]


def px(n: float) -> int:
    return max(1, int(round(n * _unit[0])))


def font(size: float, bold: bool = False) -> QFont:
    f = QFont()
    f.setPixelSize(px(size))
    f.setBold(bold)
    return f


def colour(key: str, alpha: float = 1.0) -> QColor:
    c = QColor(P.get(key, P.get("text", "")))
    c.setAlphaF(max(0.0, min(1.0, alpha)))
    return c


#: The remote's colour keys, in their order, and the colour each is drawn in.
COLOUR_KEYS: tuple[tuple[str, str], ...] = (
    ("red", ACCENTS["red"][1]), ("green", ACCENTS["green"][1]),
    ("yellow", ACCENTS["gold"][1]), ("blue", ACCENTS["blue"][1]))


def reveal(w: QWidget) -> None:
    """Scroll every scroll area *w* is in so it is on screen."""
    parent = w.parentWidget()
    while parent is not None:
        if isinstance(parent, QScrollArea) and parent.widget() is not None:
            parent.ensureWidgetVisible(w, px(48), px(36))
        parent = parent.parentWidget()


def _rounded(r: QRectF, radius: float) -> QPainterPath:
    path = QPainterPath()
    path.addRoundedRect(r, radius, radius)
    return path


def _cover(pm: QPixmap, w: int, h: int) -> QPixmap:
    return pm.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                     Qt.TransformationMode.SmoothTransformation)


def _contain(pm: QPixmap, w: int, h: int) -> QPixmap:
    return pm.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatio,
                     Qt.TransformationMode.SmoothTransformation)


def draw_image(p: QPainter, r: QRectF, pm: QPixmap | None, contain: bool,
               placeholder: str = "") -> None:
    """A picture in *r*: a logo whole on a plate (*contain*), a poster
    filling it, or the first letter of *placeholder* when there is none."""
    path = _rounded(r, px(12))
    p.save()
    p.setClipPath(path)
    p.fillPath(path, colour("pane" if contain else "btn"))
    if pm is not None and not pm.isNull():
        if contain:
            pad = px(18)
            img = _contain(pm, int(r.width()) - 2 * pad, int(r.height()) - 2 * pad)
            p.drawPixmap(int(r.x() + (r.width() - img.width()) / 2),
                         int(r.y() + (r.height() - img.height()) / 2), img)
        else:
            img = _cover(pm, int(r.width()), int(r.height()))
            p.drawPixmap(int(r.x() - (img.width() - r.width()) / 2),
                         int(r.y() - (img.height() - r.height()) / 2), img)
    elif placeholder:
        p.setPen(colour("muted"))
        p.setFont(font(min(r.height() * 0.4, 64), bold=True))
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, placeholder[:1].upper())
    p.restore()


def draw_bar(p: QPainter, r: QRectF, frac: float, on_accent: bool = False) -> None:
    """A progress bar along *r*: the part done in the accent (in the ink on
    the accent, *on_accent*, over a row filled with it)."""
    frac = max(0.0, min(1.0, frac))
    p.save()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(colour("on_accent" if on_accent else "text", 0.22))
    p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
    if frac > 0:
        done = QRectF(r.x(), r.y(), max(r.height(), r.width() * frac), r.height())
        p.setBrush(colour("on_accent" if on_accent else "accent"))
        p.drawRoundedRect(done, r.height() / 2, r.height() / 2)
    p.restore()


def draw_ring(p: QPainter, r: QRectF, radius: float) -> None:
    """The focus ring: thick, in the accent, with a thin line of the text
    colour inside it so it reads on a poster of any colour."""
    p.save()
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(colour("accent"), px(5)))
    p.drawRoundedRect(r, radius, radius)
    inner = r.adjusted(px(4), px(4), -px(4), -px(4))
    p.setPen(QPen(colour("text", 0.85), max(1, px(1.5))))
    p.drawRoundedRect(inner, max(1.0, radius - px(4)), max(1.0, radius - px(4)))
    p.restore()


# -- tiles --------------------------------------------------------------------------

class TvTile(QAbstractButton):
    """One focusable tile: a picture with a title and a line under it
    (*kind* "poster", "wide" or "logo"), or a plain button of words ("key",
    "option", "tab"). OK clicks it."""

    RING = 8        # room kept around the tile for the focus ring

    def __init__(self, title: str, sub: str = "", w: int = 300, h: int = 170,
                 kind: str = "logo", progress: float | None = None,
                 parent=None) -> None:
        super().__init__(parent)
        self.kind = kind
        self.title, self.sub = title, sub
        self.progress = progress
        self.payload: object = None
        self.current = False        # a tab: the screen on show
        self.ink = ""               # a word tile's words in this P colour (unfocused)
        self._pm: QPixmap | None = None
        self._img_w, self._img_h = px(w), px(h)
        self._elastic = False       # narrower where the room is (set_width)
        if kind == "tab":
            # As wide as its word, in any language.
            text_w = QFontMetrics(font(28, bold=True)).horizontalAdvance(title)
            self._img_w = max(self._img_w, text_w + px(56))
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(title)
        self.setAccessibleDescription(sub)      # the line under it (what is on)
        ring = px(self.RING)
        if kind in ("key", "option", "tab"):
            self.setFixedSize(self._img_w + 2 * ring, self._img_h + 2 * ring)
        else:
            self.setFixedSize(self._img_w + 2 * ring,
                              self._img_h + 2 * ring + px(78))

    def set_text(self, title: str, sub: str = "") -> None:
        self.title, self.sub = title, sub
        self.setAccessibleName(title)
        self.setAccessibleDescription(sub)
        self.update()

    def set_pixmap(self, pm: QPixmap | None) -> None:
        self._pm = pm
        self.update()

    def set_width(self, width: int, shrink: bool = False) -> None:
        """*width* pixels across, the focus ring's room included: fixed, or
        with *shrink* at most that - narrower where its layout has less
        room, its words then elided at their own size (a word tile)."""
        h = self.height()
        self._elastic = shrink
        if shrink:
            self.setMinimumSize(min(width, px(160)), h)
            self.setMaximumSize(width, h)
        else:
            self.setFixedSize(width, h)
        self._img_w = max(1, width - 2 * px(self.RING))
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(self.maximumWidth(), self.maximumHeight())

    def focusInEvent(self, e) -> None:
        super().focusInEvent(e)
        reveal(self)
        self.update()

    def focusOutEvent(self, e) -> None:
        super().focusOutEvent(e)
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        ring = px(self.RING)
        focus = self.hasFocus()
        enabled = self.isEnabled()
        if self.kind in ("key", "option", "tab"):
            r = QRectF(ring, ring, max(1, self.width() - 2 * ring), self._img_h)
            radius = r.height() / 2 if self.kind == "tab" else px(14)
            if focus:
                fill, ink = colour("accent"), colour("on_accent")
            elif self.current:
                fill, ink = colour("sel"), colour("text")
            elif self.kind == "tab":
                fill, ink = QColor(Qt.GlobalColor.transparent), colour("text2")
            else:
                fill, ink = colour("btn"), colour(self.ink or "text")
            if not enabled:
                ink = colour("muted2")
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fill)
            p.drawRoundedRect(r, radius, radius)
            if focus:
                draw_ring(p, r.adjusted(-ring / 2, -ring / 2, ring / 2, ring / 2),
                          radius + ring / 2)
            p.setPen(ink)
            if self.kind == "option":
                inner = r.adjusted(px(28), 0, -px(28), 0)
                p.setFont(font(28, bold=True))
                title_w = p.fontMetrics().horizontalAdvance(self.title)
                p.drawText(inner, Qt.AlignmentFlag.AlignVCenter
                           | Qt.AlignmentFlag.AlignLeft, self.title)
                if self.sub:
                    p.setFont(font(26))
                    room = max(0, int(inner.width()) - title_w - px(24))
                    text = p.fontMetrics().elidedText(self.sub, Qt.TextElideMode.ElideRight, room)
                    p.drawText(inner, Qt.AlignmentFlag.AlignVCenter
                               | Qt.AlignmentFlag.AlignRight, text)
                if self.payload == ("option", "source"):
                    p.setPen(QPen(ink, px(3)))
                    x, y = r.right() - px(14), r.center().y()
                    p.drawLine(QPointF(x - px(6), y - px(3)), QPointF(x, y + px(3)))
                    p.drawLine(QPointF(x, y + px(3)), QPointF(x + px(6), y - px(3)))
            else:
                # Smaller until it fits: a word of some languages is long.
                # Still too long (or a tile that takes the room it gets):
                # cut at the end.
                size = 30 if self.kind == "key" else 28
                room = int(r.width() - px(48 if self._elastic else 16))
                p.setFont(font(size, bold=True))
                while (not self._elastic and size > 16
                       and p.fontMetrics().horizontalAdvance(self.title) > room):
                    size -= 2
                    p.setFont(font(size, bold=True))
                text = self.title
                if p.fontMetrics().horizontalAdvance(text) > room:
                    text = p.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight,
                                                      max(1, room))
                p.drawText(r, Qt.AlignmentFlag.AlignCenter, text)
            if self.kind == "tab" and self.current and not focus:
                bar = QRectF(r.center().x() - px(22), r.bottom() - px(6), px(44), px(4))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(colour("accent"))
                p.drawRoundedRect(bar, px(2), px(2))
            p.end()
            return
        r = QRectF(ring, ring, self._img_w, self._img_h)
        draw_image(p, r, self._pm, self.kind == "logo", self.title)
        if self.progress is not None:
            draw_bar(p, QRectF(r.x() + px(14), r.bottom() - px(18),
                               r.width() - px(28), px(8)), self.progress)
        if focus:
            draw_ring(p, r.adjusted(-ring / 2, -ring / 2, ring / 2, ring / 2),
                      px(12) + ring / 2)
        text = QRectF(ring, r.bottom() + px(10), self._img_w, px(36))
        p.setPen(colour("text") if focus else colour("text2"))
        p.setFont(font(26, bold=focus))
        fm = p.fontMetrics()
        p.drawText(text, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   fm.elidedText(self.title, Qt.TextElideMode.ElideRight, int(text.width())))
        if self.sub:
            sub = QRectF(ring, text.bottom() + px(2), self._img_w, px(30))
            p.setPen(colour("muted"))
            p.setFont(font(22))
            fm = p.fontMetrics()
            p.drawText(sub, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       fm.elidedText(self.sub, Qt.TextElideMode.ElideRight, int(sub.width())))
        p.end()


class TvShelf(QWidget):
    """A titled row of tiles that scrolls sideways as the focus moves."""

    def __init__(self, title: str, parent=None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(px(8))
        self.title = QLabel(title)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setFont(font(32, bold=True))
        self.title.setStyleSheet(f"color:{P['text']};")
        lay.addWidget(self.title)
        self.area = QScrollArea()
        self.area.setFrameShape(QFrame.Shape.NoFrame)
        self.area.setWidgetResizable(True)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.area.setStyleSheet("background: transparent;")
        self.area.viewport().setAutoFillBackground(False)
        row = QWidget()
        row.setStyleSheet("background: transparent;")
        self._row = QHBoxLayout(row)
        self._row.setContentsMargins(0, 0, 0, 0)
        self._row.setSpacing(px(14))
        self._row.addStretch(1)
        self.area.setWidget(row)
        lay.addWidget(self.area)
        self._tiles: list[TvTile] = []

    def add(self, tile: TvTile) -> TvTile:
        self._row.insertWidget(self._row.count() - 1, tile)
        self._tiles.append(tile)
        self.area.setFixedHeight(tile.height())
        return tile

    def tiles(self) -> list[TvTile]:
        return list(self._tiles)

    def clear(self) -> None:
        """Every tile taken away - a shelf whose content changed."""
        for tile in self._tiles:
            self._row.removeWidget(tile)
            tile.hide()
            tile.deleteLater()
        self._tiles = []


class TvKeyboard(QWidget):
    """The on-screen keyboard: letters, digits, space, delete and clear,
    each a tile the arrows reach. ``pressed`` says which: a character,
    "space", "del" or "clear"."""

    pressed = pyqtSignal(str)
    CHARS = "abcdefghijklmnopqrstuvwxyz0123456789"
    COLUMNS = 6

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(px(2))
        self.keys: list[TvTile] = []
        n = 0
        for ch in self.CHARS:
            self._add(grid, n, ch.upper(), ch, 1)
            n += 1
        for label, value, span in ((tr("tv_key_space"), "space", 2),
                                   (tr("tv_key_delete"), "del", 2),
                                   (tr("tv_key_clear"), "clear", 2)):
            self._add(grid, n, label, value, span)
            n += span

    def _add(self, grid: QGridLayout, n: int, label: str, value: str,
             span: int) -> None:
        w = 72 * span + (span - 1) * 18
        key = TvTile(label, w=w, h=72, kind="key")
        key.payload = value
        key.clicked.connect(self._clicked)
        grid.addWidget(key, n // self.COLUMNS, n % self.COLUMNS, 1, span)
        self.keys.append(key)

    def _clicked(self) -> None:
        key = self.sender()
        if isinstance(key, TvTile) and isinstance(key.payload, str):
            self.pressed.emit(key.payload)


def paint_keys(p: QPainter, x: float, top: float, h: float,
               labels: dict[str, str], pad: dict[str, str] | None = None) -> None:
    """What the four colour keys do, along a line from *x*: a dot in the
    key's colour and its word - or, while a game controller is in use, the
    pad's own button as it is printed on it (*pad*: core/tv_input.pad_labels,
    #44), a key cap with its name, and the word. With a pad, *labels*'
    "tabs" is said last with the pad's shoulders (#49)."""
    p.setFont(font(24))
    fm = p.fontMetrics()
    d = px(20)
    cap_font = font(20, bold=True)
    pad = pad or {}

    def cap(button: str) -> None:
        nonlocal x
        p.setFont(cap_font)
        cw = p.fontMetrics().horizontalAdvance(button) + px(18)
        ch = px(30)
        box = QRectF(x, top + (h - ch) / 2, max(cw, ch), ch)
        pen = QPen(colour("text2"))
        pen.setWidthF(max(1.0, px(2)))
        p.setPen(pen)
        p.setBrush(colour("text", 0.08))
        p.drawRoundedRect(box, ch / 2, ch / 2)
        p.setPen(colour("text"))
        p.drawText(box, Qt.AlignmentFlag.AlignCenter, button)
        x += box.width() + px(10)
        p.setFont(font(24))

    keys: list[tuple[str, str | None]] = list(COLOUR_KEYS)
    if pad.get("tab_prev") and pad.get("tab_next") and labels.get("tabs"):
        keys.append(("tabs", None))
    for key, col in keys:
        text = labels.get(key, "")
        if not text:
            continue
        if col is None:
            cap(pad["tab_prev"])
            cap(pad["tab_next"])
        elif pad.get(key):
            cap(pad[key])
        else:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(col))
            p.drawEllipse(QRectF(x, top + (h - d) / 2, d, d))
            x += d + px(10)
        p.setPen(colour("text2"))
        p.drawText(QRectF(x, top, fm.horizontalAdvance(text) + 2, h),
                   Qt.AlignmentFlag.AlignVCenter, text)
        x += fm.horizontalAdvance(text) + px(36)


class ColourLegend(QWidget):
    """What the remote's four colour keys do here: a dot and a word each -
    a game controller's own buttons while one is in use (set_pad)."""

    def __init__(self, labels: dict[str, str], parent=None) -> None:
        super().__init__(parent)
        self._labels = labels
        self._pad: dict[str, str] = {}
        self.setFixedHeight(px(40))

    def set_pad(self, pad: dict[str, str]) -> None:
        """The pad's buttons for the colour keys ({}: the colour dots)."""
        if pad != self._pad:
            self._pad = dict(pad)
            self.update()

    def set_label(self, key: str, text: str) -> None:
        """Another word for one key: what it does where the focus is."""
        if self._labels.get(key) != text:
            self._labels = {**self._labels, key: text}
            self.update()

    def label(self, key: str) -> str:
        return self._labels.get(key, "")

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint_keys(p, 0.0, 0.0, float(self.height()), self._labels, self._pad)
        p.end()


# -- lists ----------------------------------------------------------------------------

class _ImageSource(ImageSource):
    """Pictures for a delegate: from the loader's memory when there, else
    asked for - again once the loader's memory let one go - the view
    repainted when they come (series_cards.ImageSource)."""

    def __init__(self, view: QAbstractItemView, loader) -> None:
        self._view = view
        super().__init__(loader, self._update_view)

    def _update_view(self) -> None:
        view = self._view
        if not sip.isdeleted(view):
            view.viewport().update()


class TvRowDelegate(QStyledItemDelegate):
    """A big list row: a channel's number and logo, its name, and a line
    under it (what is on, for a channel)."""

    def __init__(self, view: "TvList", loader, sub_fn=None, logos: bool = True) -> None:
        super().__init__(view)
        self._view = view
        self._images = _ImageSource(view, loader)
        self._sub_fn = sub_fn
        self._logos = logos

    def sizeHint(self, option, index) -> QSize:
        return QSize(option.rect.width(), px(self._view.ROW_H))

    def paint(self, p: QPainter, option, index) -> None:
        it = index.data(Qt.ItemDataRole.UserRole) or {}
        r = QRectF(option.rect).adjusted(px(4), px(3), -px(4), -px(3))
        current = index == self._view.currentIndex()
        focus = current and self._view.hasFocus()
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if focus:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(colour("accent"))
            p.drawRoundedRect(r, px(12), px(12))
            ink, sub_ink = colour("on_accent"), colour("on_accent", 0.85)
        else:
            if current:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(colour("sel"))
                p.drawRoundedRect(r, px(12), px(12))
            ink, sub_ink = colour("text"), colour("muted")
        x = r.x() + px(18)
        num = it.get("num")
        if num not in (None, "") and self._logos:
            p.setPen(sub_ink)
            p.setFont(font(24, bold=True))
            p.drawText(QRectF(x, r.y(), px(64), r.height()),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, str(num))
            x += px(80)
        look = it.get("_look")
        if look is not None:
            # A favourite folder's icon (ui/fav_icons.py) - a folder for one
            # with none: in its colour where it has one, on the accent in
            # the row's own ink.
            from ..core import fav_look
            from . import fav_icons
            side = px(40)
            box = QRectF(x, r.y() + (r.height() - side) / 2, side, side)
            tint = fav_icons.accent_hex(look)
            pen = ink if focus or not tint else QColor(tint)
            if not fav_icons.paint_icon(p, box, look, pen):
                fav_icons.paint_drawn(p, box, fav_look.DEFAULT_ICON, pen)
            x += side + px(16)
        if self._logos:
            box = QRectF(x, r.y() + px(8), px(96), r.height() - px(16))
            pm = self._images.get(it.get("stream_icon"))
            if pm is not None and not pm.isNull():
                img = _contain(pm, int(box.width()), int(box.height()))
                p.drawPixmap(int(box.x() + (box.width() - img.width()) / 2),
                             int(box.y() + (box.height() - img.height()) / 2), img)
            x += box.width() + px(18)
        sub, frac = self._sub_fn(it) if self._sub_fn else ("", None)
        right = r.right() - px(18)
        name_r = QRectF(x, r.y() + (px(10) if sub else 0), right - x,
                        r.height() / 2 if sub else r.height())
        p.setPen(ink)
        p.setFont(font(28, bold=True))
        fm = p.fontMetrics()
        name = str(it.get("name") or it.get("title") or "?")
        p.drawText(name_r, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   fm.elidedText(name, Qt.TextElideMode.ElideRight, int(name_r.width())))
        if sub:
            sub_r = QRectF(x, r.center().y(), right - x, r.height() / 2 - px(14))
            p.setPen(sub_ink)
            p.setFont(font(22))
            fm = p.fontMetrics()
            p.drawText(sub_r, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                       fm.elidedText(sub, Qt.TextElideMode.ElideRight, int(sub_r.width())))
        if frac is not None:
            draw_bar(p, QRectF(x, r.bottom() - px(10), min(px(260), right - x), px(5)), frac, focus)
        p.restore()


class TvList(QListView):
    """A big list the arrows move through row by row; at its top or bottom
    the arrow leaves it (``step`` says False)."""

    ROW_H = 92

    def __init__(self, loader=None, sub_fn=None, logos: bool = True,
                 row_h: int | None = None, parent=None) -> None:
        super().__init__(parent)
        if row_h:
            self.ROW_H = row_h
        self.model_ = ChannelListModel(self)
        self._sub_fn, self._numbers = sub_fn, logos
        self.model_.describe = self._words
        self.setModel(self.model_)
        self.setItemDelegate(TvRowDelegate(self, loader, sub_fn, logos))
        self.setUniformItemSizes(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setStyleSheet("QListView { background: transparent; border: none; }")

    def _words(self, it: dict, kind: str) -> str:
        """What a screen reader says for a row: all it shows - its number,
        its name, the line under it and how far its bar got."""
        num = it.get("num") if self._numbers else None
        name = str(it.get("name") or it.get("title") or "?")
        sub, frac = self._sub_fn(it) if self._sub_fn else ("", None)
        parts = [name if num in (None, "") else f"{num} {name}",
                 ", ".join(s.strip() for s in str(sub or "").split("·") if s.strip())]
        if kind != "live" and frac is not None and 0 < frac < 1:
            parts.append(tr("card_progress_a11y", n=round(frac * 100)))
        return ", ".join(p for p in parts if p)

    def set_items(self, items: list, kind: str = "live", row: int = 0) -> None:
        self.model_.set_items(list(items), kind)
        if items:
            self.set_row(max(0, min(row, len(items) - 1)))

    def items(self) -> list:
        return [self.model_.item_at(i) for i in range(self.model_.rowCount())]

    def count(self) -> int:
        return self.model_.rowCount()

    def row(self) -> int:
        return self.currentIndex().row()

    def current_item(self):
        return self.model_.item_at(self.row())

    def set_row(self, row: int) -> None:
        idx = self.model_.index(row)
        self.setCurrentIndex(idx)
        self.scrollTo(idx, QAbstractItemView.ScrollHint.EnsureVisible)
        self.viewport().update()

    def step(self, direction: str, by: int = 1) -> bool:
        """Move *by* rows up or down; False at the edge (or sideways)."""
        n, row = self.count(), self.row()
        if direction not in ("up", "down") or n == 0:
            return False
        if row < 0:
            self.set_row(0)
            return True
        new = row - by if direction == "up" else row + by
        if not 0 <= new < n:
            if by > 1:
                new = max(0, min(n - 1, new))
                if new == row:
                    return False
            else:
                return False
        self.set_row(new)
        return True

    def page_rows(self) -> int:
        return max(1, self.viewport().height() // max(1, px(self.ROW_H)))

    def focusInEvent(self, e) -> None:
        super().focusInEvent(e)
        if self.count() and self.row() < 0:
            self.set_row(0)
        self.viewport().update()

    def focusOutEvent(self, e) -> None:
        super().focusOutEvent(e)
        self.viewport().update()


class TvPosterDelegate(QStyledItemDelegate):
    """A poster in the grid with its title under it - and over its foot, for
    one still on its way (``_state``), how it goes and the bar of it."""

    def __init__(self, view: "TvGrid", loader, art_fn) -> None:
        super().__init__(view)
        self._view = view
        self._images = _ImageSource(view, loader)
        self._art_fn = art_fn

    def sizeHint(self, option, index) -> QSize:
        return self._view.gridSize()

    def paint(self, p: QPainter, option, index) -> None:
        it = index.data(Qt.ItemDataRole.UserRole) or {}
        cell = QRectF(option.rect)
        ring = px(TvTile.RING)
        img = QRectF(cell.x() + ring, cell.y() + ring, cell.width() - 2 * ring,
                     cell.height() - 2 * ring - px(48))
        current = index == self._view.currentIndex()
        focus = current and self._view.hasFocus()
        name = str(it.get("name") or it.get("title") or "?")
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        draw_image(p, img, self._images.get(self._art_fn(it)), False, name)
        if it.get("_state"):
            self._paint_state(p, img, str(it["_state"]), it.get("_frac"))
        if focus:
            draw_ring(p, img.adjusted(-ring / 2, -ring / 2, ring / 2, ring / 2),
                      px(12) + ring / 2)
        text = QRectF(img.x(), img.bottom() + px(6), img.width(), px(36))
        p.setPen(colour("text") if focus else colour("text2"))
        p.setFont(font(24, bold=focus))
        fm = p.fontMetrics()
        p.drawText(text, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   fm.elidedText(name, Qt.TextElideMode.ElideRight, int(text.width())))
        p.restore()

    @staticmethod
    def _paint_state(p: QPainter, img: QRectF, words: str, frac: float | None) -> None:
        pad = px(12)
        h = min(px(100), img.height() / 2)
        band = QRectF(img.x(), img.bottom() - h, img.width(), h)
        p.save()
        p.setClipPath(_rounded(img, px(12)))
        p.fillRect(band, colour("pane", 0.92))
        p.setPen(colour("text"))
        p.setFont(font(21, bold=True))
        p.drawText(band.adjusted(pad, px(8), -pad, -px(22)),
                   int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
                       | Qt.TextFlag.TextWordWrap), words)
        if frac is not None:
            draw_bar(p, QRectF(band.x() + pad, band.bottom() - px(16),
                               band.width() - 2 * pad, px(6)), frac)
        p.restore()


class TvGrid(QListView):
    """Posters in rows; the arrows move cell by cell and leave it at its
    edges. Their size TV mode's Options picks (``set_scale``)."""

    CELL = (236, 400)

    def __init__(self, loader=None, art_fn=None, parent=None) -> None:
        super().__init__(parent)
        self.model_ = ChannelListModel(self)
        self.model_.describe = self._words
        self.setModel(self.model_)
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setFlow(QListView.Flow.LeftToRight)
        self.setWrapping(True)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setMovement(QListView.Movement.Static)
        self.setUniformItemSizes(True)
        self.setGridSize(QSize(px(self.CELL[0]), px(self.CELL[1])))
        self.setItemDelegate(TvPosterDelegate(self, loader, art_fn or (lambda it: None)))
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setStyleSheet("QListView { background: transparent; border: none; }")

    @staticmethod
    def _words(it: dict, _kind: str) -> str:
        """What a screen reader says for a poster: its title and how it goes."""
        return ", ".join(x for x in (str(it.get("name") or it.get("title") or "?"),
                                     str(it.get("_state") or "")) if x)

    def set_scale(self, scale: float) -> None:
        """The posters *scale* times their normal size (core/view_size:
        Smaller, Normal, Larger)."""
        size = QSize(px(self.CELL[0] * scale), px(self.CELL[1] * scale))
        if size != self.gridSize():
            self.setGridSize(size)
            self.doItemsLayout()

    def set_items(self, items: list, kind: str = "vod") -> None:
        self.model_.set_items(list(items), kind)
        if items:
            self.set_row(0)

    def items(self) -> list:
        return [self.model_.item_at(i) for i in range(self.model_.rowCount())]

    def count(self) -> int:
        return self.model_.rowCount()

    def row(self) -> int:
        return self.currentIndex().row()

    def current_item(self):
        return self.model_.item_at(self.row())

    def set_row(self, row: int) -> None:
        idx = self.model_.index(row)
        self.setCurrentIndex(idx)
        self.scrollTo(idx, QAbstractItemView.ScrollHint.EnsureVisible)
        self.viewport().update()

    def columns(self) -> int:
        return max(1, self.viewport().width() // max(1, self.gridSize().width()))

    def step(self, direction: str, by: int = 1) -> bool:
        row = self.row()
        if row < 0:
            if self.count():
                self.set_row(0)
                return True
            return False
        if self.isRightToLeft():        # the first cell of a line is its rightmost
            direction = {"left": "right", "right": "left"}.get(direction, direction)
        new = row
        for _ in range(max(1, by)):
            nxt = tv_nav.grid_step(new, self.count(), self.columns(), direction)
            if nxt is None:
                break
            new = nxt
        if new == row:
            return False
        self.set_row(new)
        return True

    def focusInEvent(self, e) -> None:
        super().focusInEvent(e)
        if self.count() and self.row() < 0:
            self.set_row(0)
        self.viewport().update()

    def focusOutEvent(self, e) -> None:
        super().focusOutEvent(e)
        self.viewport().update()


# -- over the picture ------------------------------------------------------------------

class TvInfoBar(QWidget):
    """The big bar over the picture: the channel (its number, logo and
    name) or the title, what is on with its progress, what is next, the
    clock - and what the colour keys do. Shown on a key, gone by itself.
    It follows the widget it lies over: TV mode shows it as the picture
    goes full screen, before the player has its full size - placed once
    then, it lay squeezed to the left for up to a second."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.info: dict = {}
        self.legend: dict[str, str] = {}
        self.pad: dict[str, str] = {}
        self.hide()
        if parent is not None:
            parent.installEventFilter(self)

    def eventFilter(self, obj, event) -> bool:
        try:
            if (event.type() == QEvent.Type.Resize and obj is self.parentWidget()
                    and not sip.isdeleted(self) and self.isVisible()):
                self.place(obj.rect())
        except RuntimeError:
            pass
        return False

    def showEvent(self, event) -> None:
        parent = self.parentWidget()
        if parent is not None:
            self.place(parent.rect())
        super().showEvent(event)

    def set_info(self, info: dict, legend: dict[str, str],
                 pad: dict[str, str] | None = None) -> None:
        self.info = dict(info)
        self.legend = dict(legend)
        self.pad = dict(pad or {})
        self.update()

    def place(self, area: QRect) -> None:
        self.setGeometry(self.rect_in(area))

    @staticmethod
    def rect_in(area: QRect) -> QRect:
        """Along the bottom of *area*, inside the screen's safe margins."""
        mx, my = int(area.width() * 0.05), int(area.height() * 0.05)
        h = px(300)
        return QRect(area.x() + mx, area.bottom() - my - h, max(px(400), area.width() - 2 * mx), h)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        r = QRectF(self.rect())
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(colour("bg", 0.9))
        p.drawRoundedRect(r, px(22), px(22))
        info = self.info
        pad = px(32)
        x = r.x() + pad
        top = r.y() + pad
        logo = info.get("logo")
        if isinstance(logo, QPixmap) and not logo.isNull():
            box = QRectF(x, top, px(150), px(110))
            draw_image(p, box, logo, True)
            x = box.right() + px(28)
        right = r.right() - pad
        clock = time.strftime("%H:%M")
        p.setFont(font(30, bold=True))
        fm = p.fontMetrics()
        cw = fm.horizontalAdvance(clock)
        p.setPen(colour("text2"))
        p.drawText(QRectF(right - cw, top, cw, px(44)),
                   Qt.AlignmentFlag.AlignVCenter, clock)
        head = " ".join(str(v) for v in (info.get("num"), info.get("name")) if v)
        p.setPen(colour("text"))
        p.setFont(font(40, bold=True))
        fm = p.fontMetrics()
        p.drawText(QRectF(x, top, right - cw - px(24) - x, px(52)),
                   Qt.AlignmentFlag.AlignVCenter,
                   fm.elidedText(head, Qt.TextElideMode.ElideRight, int(right - cw - px(24) - x)))
        y = top + px(60)
        title = str(info.get("title") or "")
        when = str(info.get("when") or "")
        p.setFont(font(30))
        fm = p.fontMetrics()
        ww = fm.horizontalAdvance(when)
        if when:
            p.setPen(colour("text2"))
            p.drawText(QRectF(right - ww, y, ww, px(42)), Qt.AlignmentFlag.AlignVCenter, when)
        p.setPen(colour("text"))
        p.drawText(QRectF(x, y, right - ww - px(24) - x, px(42)), Qt.AlignmentFlag.AlignVCenter,
                   fm.elidedText(title, Qt.TextElideMode.ElideRight, int(right - ww - px(24) - x)))
        y += px(52)
        frac = info.get("progress")
        if isinstance(frac, (int, float)):
            draw_bar(p, QRectF(x, y, right - x, px(10)), float(frac))
        y += px(22)
        nxt = str(info.get("next") or "")
        if nxt:
            p.setPen(colour("muted"))
            p.setFont(font(26))
            fm = p.fontMetrics()
            p.drawText(QRectF(x, y, right - x, px(38)), Qt.AlignmentFlag.AlignVCenter,
                       fm.elidedText(nxt, Qt.TextElideMode.ElideRight, int(right - x)))
        # The colour keys along the bottom edge.
        paint_keys(p, r.x() + pad, r.bottom() - pad - px(34), float(px(34)),
                   self.legend, self.pad)
        p.end()


class TvRecMark(QWidget):
    """A recording running, over the picture in TV mode: a red dot and REC
    on a plate in the theme's colours, in the picture's top corner inside
    the safe margins (the number and the sleep timer have the other one).
    Takes no mouse and no focus; placed again as its parent changes size."""

    #: As the window's own indicator says it ("● REC").
    TEXT = "REC"

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAccessibleName(tr("rec_status_recording"))
        parent.installEventFilter(self)
        self.hide()

    def sizeHint(self) -> QSize:
        words = QFontMetrics(font(30, bold=True)).horizontalAdvance(self.TEXT)
        return QSize(px(22) + px(20) + px(12) + words + px(26), px(56))

    def place(self) -> None:
        host = self.parentWidget()
        if host is None:
            return
        r, size = host.rect(), self.sizeHint()
        self.setGeometry(r.x() + int(r.width() * 0.05), r.y() + int(r.height() * 0.05),
                         size.width(), size.height())

    def eventFilter(self, obj, e) -> bool:  # noqa: N802 - Qt's name
        if obj is self.parentWidget() and e.type() == QEvent.Type.Resize:
            self.place()
        return False

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(colour("bg", 0.85))
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        d = px(20)
        x = r.x() + px(22)
        p.setBrush(colour("rec"))
        p.drawEllipse(QRectF(x, r.center().y() - d / 2, d, d))
        x += d + px(12)
        p.setPen(colour("text"))
        p.setFont(font(30, bold=True))
        p.drawText(QRectF(x, r.y(), max(1.0, r.right() - x), r.height()),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.TEXT)
        p.end()


class TvAsk(QDialog):
    """A question while TV mode is on (ui/mw_tv.py ``_tv_ask``): the app's
    own words and choices, large, centred over TV mode's full screen - a
    window of its own, so never under the picture. The focus starts on the
    app's primary choice (else the first); the arrows go from choice to
    choice (and to "Don't show this again", which OK turns on and off), OK
    picks one, Back is no answer - as closing the app's own question is.
    A pad's, LIRC's or the phone's action comes in through ``tv_action``;
    ``chosen`` is the choice's index, or None."""

    WIDTH = 1000
    _KEYS = {Qt.Key.Key_Up: "up", Qt.Key.Key_Down: "down", Qt.Key.Key_Left: "left",
             Qt.Key.Key_Right: "right", Qt.Key.Key_Return: "ok", Qt.Key.Key_Enter: "ok",
             Qt.Key.Key_Select: "ok", Qt.Key.Key_Escape: "back", Qt.Key.Key_Back: "back",
             Qt.Key.Key_Exit: "back", Qt.Key.Key_Backspace: "back"}
    _HELD = (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
             | Qt.KeyboardModifier.MetaModifier)

    def __init__(self, parent: QWidget | None, title: str, message: str,
                 options: list[tuple[str, str]], dont: bool | str = False) -> None:
        super().__init__(parent)
        self.setObjectName("TvAsk")
        self.setWindowTitle(title)
        self.setModal(True)
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setStyleSheet(f"#TvAsk {{ background: {P['pane']};"
                           f" border: {px(2)}px solid {P['border']}; }}")
        self.chosen: int | None = None
        self.dont_on = False
        self._at = 0
        room = parent.window().width() if parent is not None else 0
        width = px(self.WIDTH) if room <= 0 else min(px(self.WIDTH), int(room * 0.82))
        ring = px(TvTile.RING)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(px(40), px(36), px(40), px(36))
        lay.setSpacing(px(12))
        for text, size, key in ((title, 36, "text"), (message, 28, "text2")):
            lbl = QLabel(text)
            lbl.setTextFormat(Qt.TextFormat.PlainText)  # the question names a title
            lbl.setFont(font(size, bold=key == "text"))
            lbl.setWordWrap(True)
            lbl.setFixedWidth(width)
            lbl.setContentsMargins(ring, 0, ring, 0)
            lbl.setStyleSheet(f"color:{P[key]};")
            lay.addWidget(lbl)
            if not text:
                lbl.hide()
        lay.addSpacing(px(8))
        self.choices: list[TvTile] = []
        for i, (label, kind) in enumerate(options):
            tile = TvTile(str(label), w=self.WIDTH, h=84, kind="option")
            tile.set_width(width)
            tile.payload = ("choice", i)
            if kind == "danger":
                tile.ink = "rec"
            tile.clicked.connect(lambda _c=False, i=i: self._pick(i))
            lay.addWidget(tile)
            self.choices.append(tile)
        self.dont: TvTile | None = None
        if dont:
            lay.addSpacing(px(8))
            label = dont if isinstance(dont, str) else tr("dont_show_again")
            self.dont = TvTile(label, tr("option_off"), w=self.WIDTH, h=72,
                               kind="option")
            self.dont.set_width(width)
            self.dont.clicked.connect(self._toggle_dont)
            lay.addWidget(self.dont)
        for tile in self.items():
            tile.installEventFilter(self)
        # The focus on the choice the app puts first in weight (its primary,
        # often the one that opens nothing), else on the first.
        self._at = next((i for i, (_label, kind) in enumerate(options) if kind == "primary"), 0)

    def items(self) -> list[TvTile]:
        return self.choices + ([self.dont] if self.dont is not None else [])

    def _pick(self, i: int) -> None:
        self.chosen = i
        self.accept()

    def _toggle_dont(self) -> None:
        if self.dont is None:
            return
        self.dont_on = not self.dont_on
        self.dont.set_text(self.dont.title, tr("option_on") if self.dont_on else tr("option_off"))

    def focus_at(self) -> TvTile | None:
        items = self.items()
        return items[self._at] if items else None

    def _focus(self, i: int) -> None:
        items = self.items()
        if not items:
            return
        self._at = max(0, min(len(items) - 1, i))
        items[self._at].setFocus(Qt.FocusReason.OtherFocusReason)
        for tile in items:
            tile.update()

    def tv_action(self, action: str) -> bool:
        """One of TV mode's actions; False for one it does not take."""
        if action in ("up", "left"):
            self._focus(self._at - 1)
        elif action in ("down", "right"):
            self._focus(self._at + 1)
        elif action == "ok":
            tile = self.focus_at()
            if tile is not None:
                tile.click()
        elif action == "back":
            self.reject()
        else:
            return False
        return True

    def eventFilter(self, obj, e) -> bool:  # noqa: N802 - Qt's name
        items = self.items()
        if obj in items:
            if e.type() == QEvent.Type.FocusIn:
                self._at = items.index(obj)
            elif e.type() == QEvent.Type.KeyPress and not (e.modifiers() & self._HELD):
                action = self._KEYS.get(e.key())
                if action is not None:
                    self.tv_action(action)
                    return True
        return super().eventFilter(obj, e)

    def keyPressEvent(self, e) -> None:
        action = self._KEYS.get(e.key())
        if action is not None and not (e.modifiers() & self._HELD):
            self.tv_action(action)
            return
        super().keyPressEvent(e)

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.adjustSize()
        host = self.parentWidget()
        area = host.window().frameGeometry() if host is not None else None
        if area is None or area.isEmpty():
            scr = self.screen()
            area = scr.geometry() if scr is not None else None
        if area is not None:
            g = self.frameGeometry()
            g.moveCenter(area.center())
            self.move(g.topLeft())
        self.raise_()
        self.activateWindow()
        self._focus(self._at)

