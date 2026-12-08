"""A favourites folder's icon on screen (core/fav_look.py says what it is):
the app's drawn icons painted from their shapes in any colour and size, an
emoji as text, and the folder's accent as the theme has it.

``paint_icon(p, rect, look, ink)`` paints into a box; ``icon_pixmap`` and
``icon_of`` make one for a list's row or a button (cached by what is drawn,
size and pixel ratio); ``accent_hex`` is a folder's colour in this theme -
"" for none; ``badge_colours`` the tile and ink of a folder's badge."""

from __future__ import annotations

from functools import lru_cache

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap

from ..core import fav_look
from ..core.fav_look import Look
from . import theme


def path_of(d: str) -> QPainterPath:
    """Path data (core/fav_look.path_ops) as a QPainterPath."""
    path = QPainterPath()
    for op in fav_look.path_ops(d):
        kind = op[0]
        if kind == "M":
            path.moveTo(op[1], op[2])
        elif kind == "L":
            path.lineTo(op[1], op[2])
        elif kind == "C":
            path.cubicTo(op[1], op[2], op[3], op[4], op[5], op[6])
        elif kind == "Q":
            path.quadTo(op[1], op[2], op[3], op[4])
        elif kind == "Z":
            path.closeSubpath()
    return path


@lru_cache(maxsize=64)
def _paths(name: str) -> tuple[tuple[QPainterPath, bool], ...]:
    """Icon *name*'s shapes as paths, each with whether it is filled."""
    out = []
    for shape in fav_look.shapes(name):
        kind = shape[0]
        path = QPainterPath()
        if kind == "p":
            path = path_of(shape[1])
        elif kind in ("c", "d"):
            path.addEllipse(QPointF(shape[1], shape[2]), shape[3], shape[3])
        elif kind == "r":
            path.addRoundedRect(QRectF(shape[1], shape[2], shape[3], shape[4]), shape[5], shape[5])
        out.append((path, kind == "d"))
    return tuple(out)


def paint_drawn(p: QPainter, rect: QRectF, name: str, ink: QColor) -> None:
    """Drawn icon *name* in *ink*, scaled into the square in *rect*."""
    side = min(rect.width(), rect.height())
    if side <= 0:
        return
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(rect.center().x() - side / 2, rect.center().y() - side / 2)
    p.scale(side / 24.0, side / 24.0)
    pen = QPen(ink, 2.0)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    for path, filled in _paths(name):
        if filled:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(ink)
        else:
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
    p.restore()


def paint_emoji(p: QPainter, rect: QRectF, text: str, ink: QColor | None = None) -> None:
    """An emoji drawn as text in the system's own font, filling *rect* (a
    pen of *ink* set: Qt draws no text with none, a colour emoji too)."""
    side = min(rect.width(), rect.height())
    if side <= 0 or not text:
        return
    p.save()
    font = QFont(p.font())
    font.setPixelSize(max(6, round(side * 0.82)))
    p.setFont(font)
    p.setPen(ink if ink is not None else QColor("#ffffff"))
    p.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), text)
    p.restore()


def paint_icon(p: QPainter, rect: QRectF, look: Look, ink: QColor) -> bool:
    """*look*'s icon into *rect*: a drawn one in *ink*, an emoji as itself.
    False when the look has no icon (nothing painted)."""
    if look.drawn:
        paint_drawn(p, rect, look.icon, ink)
        return True
    if look.emoji:
        paint_emoji(p, rect, look.emoji, ink)
        return True
    return False


def accent_hex(look: Look) -> str:
    """The folder's colour in this theme (#rrggbb), "" for none."""
    entry = theme.ACCENTS.get(look.accent) if look.accent else None
    return entry[1] if entry else ""


def badge_colours(look: Look) -> tuple[QColor, QColor] | None:
    """A folder's badge: its accent as the tile with the ink that reads on
    it, or None for a folder of no colour (the page's own surface)."""
    hexv = accent_hex(look)
    if not hexv:
        return None
    return QColor(hexv), QColor(theme.ink_on(hexv))


@lru_cache(maxsize=256)
def _pixmap(icon: str, ink: str, size: int, dpr: float) -> QPixmap:
    pm = QPixmap(max(1, round(size * dpr)), max(1, round(size * dpr)))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    try:
        paint_icon(p, QRectF(0, 0, size, size), Look(icon), QColor(ink))
    finally:
        p.end()
    return pm


def icon_pixmap(look: Look, size: int, ink: str, dpr: float = 1.0) -> QPixmap | None:
    """*look*'s icon as a pixmap of *size* (logical pixels), None for none.
    A drawn one in its accent where it has one, else in *ink*."""
    if not look.icon:
        return None
    colour = accent_hex(look) or ink
    return _pixmap(look.icon, colour, int(size), float(dpr))


def icon_of(look: Look, size: int, ink: str, dpr: float = 1.0) -> QIcon:
    """*look*'s icon for a list's row or a button (an empty icon for none)."""
    pm = icon_pixmap(look, size, ink, dpr)
    return QIcon(pm) if pm is not None else QIcon()


@lru_cache(maxsize=64)
def _mark_pixmap(name: str, ink: str, size: int, dpr: float) -> QPixmap:
    pm = QPixmap(max(1, round(size * dpr)), max(1, round(size * dpr)))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    try:
        paint_drawn(p, QRectF(0, 0, size, size), name, QColor(ink))
    finally:
        p.end()
    return pm


def mark_icon(name: str, ink: str, size: int = 16, dpr: float = 1.0) -> QIcon:
    """One of the app's own marks (core/fav_look.MARKS, or a drawn icon of
    ``ICONS``) in *ink*, for a category column's row."""
    return QIcon(_mark_pixmap(name, ink, int(size), float(dpr)))


#: ★ Favorites' star: gold, made to read on the sidebar at least this well -
#: and a favourite's mark in the lists, in its folder's colour, on its row.
STAR_CONTRAST = 3.0


def readable(ink: str, ground: str, toward: str = "", need: float = STAR_CONTRAST) -> str:
    """*ink* (#rrggbb) as a mark painted on *ground*: itself while it reads
    at *need*:1 there, else moved toward *toward* - the theme's text colour
    unless given - and on to black or white until it does (theme.tinted's
    way): gold or mint on a light theme still a mark that reads."""
    return _readable(ink, ground, toward or theme.P.get("text", "#E8E8EE"), float(need))


@lru_cache(maxsize=512)
def _readable(ink: str, ground: str, toward: str, need: float) -> str:
    return theme.tinted(ink, ground, 0.0, toward, need=need)[1]


def mark_ink(name: str) -> str:
    """The ink a row of the app's own draws its mark in, in this theme: the
    rows' second text colour, ★ Favorites' star gold - moved toward the
    text colour on a light theme until it reads (``STAR_CONTRAST``)."""
    P = theme.P
    if name == "star":
        return readable(theme.ACCENTS["gold"][1], P.get("side", "#16161C"))
    return P.get("text2", "#C9C9D2")


def own_mark(name: str, dpr: float = 1.0) -> QIcon:
    """A category column's row of the app's own: its mark in this theme's
    ink (``mark_ink``)."""
    return mark_icon(name, mark_ink(name), dpr=dpr)


def forget() -> None:
    """The pixmaps made let go (a theme changed: the accents with it)."""
    _pixmap.cache_clear()
    _mark_pixmap.cache_clear()


def words_of(look: Look) -> str:
    """What a screen reader says of the icon: its words for a drawn one
    (the i18n key's), the emoji itself, "" for none."""
    from ..i18n import tr
    if look.drawn:
        return tr(fav_look.ICON_WORDS[look.icon])
    return look.emoji
