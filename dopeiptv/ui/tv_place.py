"""The TV place's own pieces, pure presentation (ui/mw_place_tv.py puts them
in the window; the shared ones are ui/media_cards.py's):

* ``guide_now_next``: a channel's programme now and next, from a guide
  already in memory (providers/epg.XmltvGuide.schedule) - never a load;
* ``TvRow`` / ``paint_tv_row``: a live channel's row in the middle list,
  painted by ui/channel_list.ChannelDelegate - its number, logo and name
  with the marks the list carries (stream health's dot and a box's tuner
  ring before the name; the favourite's star and catch-up's marker after
  it), what is on (the time it began, its title, a bar of how far) and
  "Then ..." next: Small and Medium on one line with the next programme in
  a column of its own, Large and Extra large with a bigger logo and the
  next programme under the bar (core/view_size), on a narrow pane the name
  over what is on.
  The one playing (here or on a TV) on the accent's wash with its bar and
  Playing under its name - on a narrow pane beside it (issue #54: the bar
  alone was missed); a "channel" that is only a heading in the
  provider's list ("-= Sweden =-", core/guide_rows) painted as a heading;
  Nerd's technical line under what is on; mirrored right to left;
* ``ChannelCardRow``: Recently watched - a heading over small cards (the
  logo, the name, what is on now) that scroll sideways;
* ``TvPlaceTop``: the shared header - the category, the filter, the sort,
  the size and Grid / List, as Movies and Series have them, and the
  window's own buttons at its end - over that row: the PlacePage form over
  a list that scrolls itself.

Every row is painted in a view of uniform rows: nothing here is a widget per
channel, and the guide is asked only for the rows that paint.
"""

from __future__ import annotations

import time
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Sequence

from PyQt6.QtCore import QPoint, QRect, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import QStyle, QStyledItemDelegate, QVBoxLayout, QWidget

from ..core import view_size
from ..core.guide_rows import section_heading
from ..i18n import tr
from .media_cards import (
    BOLD, CH_PAD_X, CHANNEL_DENSITY, LINE_PX, SMALL_PX, STAR, STRIP_CARD_W, STRIP_GAP, TITLE_PX, Card,
    CardRow, NowNext, PageHeader, Pictures, _aligned, begin_paint, card_pills, channel_parts, clock,
    colour, fav_icon_side, fav_mark_width, flat, header_filter, initials_of, mirror_filter, paint_bar,
    paint_fav_mark, paint_picture, paint_pills, paint_ring, pill_height, pill_metrics, pills_width,
    playing_fill, playing_ink, px_font, size_options, surface, then_text,
)
from .theme import P, corner_radius

__all__ = [
    "DENSITIES", "ChannelCardRow", "TvPlaceTop", "TvRow", "guide_now_next", "info_line_h",
    "paint_tv_row", "tv_row_height",
]

#: The row densities, Small to Extra large (core/view_size.tv_row_density).
DENSITIES = ("small", "compact", "airy", "xlarge")
#: How long a programme may run: the airing one began at most this long ago.
_MAX_PROG_SECS = 86400


# -- what is on (pure) ------------------------------------------------------------------

def guide_now(guide: Any) -> float:
    """The guide's own now: the clock less its delay (Settings > Guide)."""
    try:
        delay = float(getattr(guide, "delay_minutes", 0) or 0)
    except (TypeError, ValueError):
        delay = 0.0
    return time.time() - delay * 60


def guide_now_next(guide: Any, item: dict, now: float | None = None) -> NowNext | None:
    """*item*'s programme on the air and the one after it, from *guide*'s
    schedule as it is in memory - None without a guide in memory or a
    schedule for the channel. Never loads, never downloads."""
    if guide is None or not item:
        return None
    schedule = getattr(guide, "schedule", None)
    if not callable(schedule):
        # A guide that only says what is on (its title and how far).
        now_for = getattr(guide, "now_for", None)
        try:
            got = now_for(item) if callable(now_for) else None
        except Exception:
            got = None
        return NowNext(title=str(got[0] or "")) if got else None
    try:
        sched = schedule(item)
    except Exception:
        return None
    if not sched:
        return None
    starts, stops, titles = sched[0], sched[1], sched[2]
    n = len(starts)
    if not n:
        return None
    now = guide_now(guide) if now is None else now
    lo = bisect_left(starts, now - _MAX_PROG_SECS)
    hi = bisect_right(starts, now)
    cur = next((j for j in range(lo, hi) if stops[j] > now), None)
    nxt = hi if hi < n else None
    if cur is None and nxt is None:
        return None
    nn = NowNext()
    if cur is not None:
        nn.title = str(titles[cur] or "")
        nn.start, nn.stop = float(starts[cur]), float(stops[cur])
    if nxt is not None:
        nn.next_title = str(titles[nxt] or "")
        nn.next_start = float(starts[nxt])
    return nn


# -- a channel's row --------------------------------------------------------------------

#: The technical line's room under what is on (core/stream_info.py).
def info_line_h() -> int:
    return QFontMetrics(_font(SMALL_PX)).height() + 4


def tv_row_height(density: str, info_line: bool = False) -> int:
    """A row's height at *density*, with room for the technical line."""
    h = CHANNEL_DENSITY.get(density, CHANNEL_DENSITY["compact"])[0]
    return h + (info_line_h() if info_line else 0)


@dataclass(slots=True)
class TvRow:
    """What one channel's row shows, worked out by the delegate from the
    window: *number* as shown (the user's own with Nerd), *logo* the
    picture when it is in memory, *now* the guide's now and next and *now_at*
    the guide's own time for its bar, *playing* here or on a TV, *health*
    stream health's colour (None: no dot), *tuner* a box's quiet ring,
    *info* the technical line, *tint_fg* / *tint_bg* the row's own colours,
    *heading* the provider's section heading this "channel" is - *strong*
    for a source's own heading in Every source (its name and count);
    *source* the source it is of, after its name, where every source's
    channels are one list (Every source, all together: #47); *locked* the
    DRM only it opens (core/playlist_extras: Widevine...) - a lock after its
    name; *cut* set by the painting when the name did not fit (its tooltip
    says it whole)."""
    name: str = ""
    number: str = ""
    logo: QPixmap | None = None
    now: NowNext | None = None
    now_at: float = 0.0
    playing: bool = False
    favourite: bool = False
    #: The favourite's folder look (core/fav_look.Look): its icon in the
    #: star's place, in the folder's colour - None or no icon: the star.
    fav_look: Any = None
    archive: bool = False
    health: str | None = None
    tuner: bool = False
    info: str = ""
    tint_fg: str = ""
    tint_bg: str = ""
    heading: str | None = None
    strong: bool = False
    source: str = ""
    locked: str = ""
    cut: bool = False


_fonts: dict[tuple[int, int], QFont] = {}


def _font(px: int, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    key = (px, int(weight.value))
    f = _fonts.get(key)
    if f is None:
        f = _fonts[key] = px_font(px, weight)
    return f


def heading_of(name: str | None) -> str | None:
    """The heading a provider's "channel" really is ("-= Sweden =-"), or
    None for a channel."""
    try:
        return section_heading(name)
    except Exception:
        return None


#: The chosen row's surface (``media_cards.surface``: 1 the rows', 2 hover).
SELECTED_LEVEL = 2.8


def _veil(tint_hex: str) -> QColor:
    """Hover over a row of its own colour: a veil that keeps the colour."""
    c = QColor(tint_hex)
    lum = 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()
    return QColor(0, 0, 0, 40) if lum > 140 else QColor(255, 255, 255, 40)


def paint_row_ground(p: QPainter, rect: QRect, row: int, count: int, rtl: bool,
                     playing: bool, hover: bool, selected: bool, tint_bg: str = "") -> str:
    """The rows as one surface: rounded at the first row's top and the last
    row's foot, a hairline between rows, a row's own colour kept (veiled on
    hover), the chosen row in the selection's colour, the one playing on
    the accent's wash with its bar at the start of the line. The row's
    colour (#rrggbb), for the marks painted on it."""
    radius = corner_radius(12)
    top, bottom = row == 0, row == count - 1
    r = QRectF(rect)
    path = QPainterPath()
    if top or bottom:
        rr = min(radius, r.height() / 2)
        path.addRoundedRect(r, rr, rr)
        if not top:
            path.addRect(QRectF(r.x(), r.y(), r.width(), rr))
        if not bottom:
            path.addRect(QRectF(r.x(), r.bottom() - rr, r.width(), rr + 1))
        path.setFillRule(Qt.FillRule.WindingFill)
        path = path.simplified()
    else:
        path.addRect(r)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    if selected:
        # A shade past hover: the row a zap or an arrow lands on reads at
        # a glance on the rows' own surface (the theme's "sel" all but
        # vanished on it).
        fill = surface(SELECTED_LEVEL)
        p.fillPath(path, fill)
    elif playing:
        fill = playing_fill()
        p.fillPath(path, fill)
    else:
        if hover:
            if tint_bg:
                p.fillPath(path, QColor(tint_bg))
                p.fillPath(path, _veil(tint_bg))
                fill = QColor(flat(_veil(tint_bg), tint_bg))
            else:
                fill = surface(2.0)
                p.fillPath(path, fill)
        else:
            fill = QColor(tint_bg) if tint_bg else surface(1.0)
            p.fillPath(path, fill)
    if not top and not playing and not selected and not tint_bg:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(colour("bg", 0.9))
        p.drawRect(QRectF(r.x() + 12, r.y(), r.width() - 24, 1))
    if playing:
        bar = QRectF(r.right() - 3 if rtl else r.x(), r.y() + 8, 3, r.height() - 16)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(colour("accent"))
        p.drawRoundedRect(bar, 1.5, 1.5)
    p.restore()
    return fill.name()


#: Below this row width the name and what is on share one column.
NARROW_FROM = 440

#: The marks after a name: the favourite's star (media_cards' ``STAR``, or
#: its folder's icon), catch-up's rewind.
ARCHIVE = "archive"
#: Catch-up's mark, drawn: its size. Most of a list may have it, so it is
#: small and quiet, as in the guide.
ARCHIVE_W, ARCHIVE_H = 9, 7
#: Pixels kept free after a name before it is cut with "…": a scaled
#: screen draws text a little wider than it measures.
NAME_SLACK = 3
DOT = 8
MARK_GAP = 6
#: A protected channel's lock after its name, drawn: its width.
LOCK_W = 9


def paint_lock(p: QPainter, box: QRect, ink: QColor) -> None:
    """A small padlock in the middle of *box*, in *ink*: a protected
    channel's mark (drawn, so every font has it)."""
    w = min(box.width(), LOCK_W)
    h = round(w * 1.15)
    x = box.x() + (box.width() - w) / 2
    y = box.y() + (box.height() - h) / 2
    body = QRectF(x, y + h * 0.42, w, h * 0.58)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(ink)
    pen.setWidthF(1.4)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    shackle = QPainterPath()
    sx, sw = x + w * 0.2, w * 0.6
    shackle.moveTo(sx, body.top())
    shackle.lineTo(sx, y + sw / 2)
    shackle.arcTo(QRectF(sx, y, sw, sw), 180, -180)
    shackle.lineTo(sx + sw, body.top())
    p.drawPath(shackle)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(ink)
    p.drawRoundedRect(body, 1.5, 1.5)
    p.restore()


def paint_archive(p: QPainter, box: QRect, ink: QColor) -> None:
    """Catch-up's two small triangles pointing back in the middle of *box*,
    drawn so every font and system has them alike."""
    x = box.x() + (box.width() - ARCHIVE_W) / 2
    cy = box.y() + box.height() / 2
    w = ARCHIVE_W / 2
    path = QPainterPath()
    for left in (x, x + w):
        path.moveTo(left + w, cy - ARCHIVE_H / 2)
        path.lineTo(left, cy)
        path.lineTo(left + w, cy + ARCHIVE_H / 2)
        path.closeSubpath()
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(ink)
    p.drawPath(path)
    p.restore()


def _marks_after(r: TvRow) -> list[str]:
    return [m for m, on in ((STAR, r.favourite), (ARCHIVE, r.archive)) if on]


#: A folder's icon in the star's place: about the marks' height (the
#: cards' rule, media_cards.fav_icon_side).
_icon_side = fav_icon_side


def _mark_w(mfm: QFontMetrics, m: str, look: Any = None) -> int:
    """The width mark *m* takes after a name - the star's place as wide as
    a folder's icon needs when its look has one (media_cards.fav_mark_width,
    the cards' rule too)."""
    return fav_mark_width(mfm, look) if m == STAR else ARCHIVE_W


def _paint_mark(p: QPainter, box: QRect, m: str, look: Any, font: QFont,
                mfm: QFontMetrics, ground: str = "") -> None:
    """Mark *m* in *box*: the favourite's as the cards paint it
    (media_cards.paint_fav_mark: its folder's icon in its colour where its
    look has one, else the star - in the folder's colour, else the warm
    one - made to read on *ground*, the row's colour) and catch-up's rewind
    small and quiet."""
    p.setFont(font)
    if m == STAR:
        paint_fav_mark(p, box, look, mfm, ground)
        return
    paint_archive(p, box, colour("muted"))


#: The most of a name's line a source's name after it may take.
SOURCE_SHARE = 0.4


def name_need(names: Iterable[str], marks: bool = True,
              sources: Iterable[str] = ()) -> int:
    """The width a name column needs for *names* (the list's, as shown):
    the widest in the row's name font, the room a dot and a ring take
    before it and, with *marks*, the favourite's and catch-up's after it,
    the widest of *sources* - the source each row names after it - and the
    slack a scaled screen needs (issue #35)."""
    nfm = QFontMetrics(_font(TITLE_PX, BOLD))
    widest = max((nfm.horizontalAdvance(n) for n in names if n), default=0)
    if widest <= 0:
        return 0
    mfm = QFontMetrics(_font(SMALL_PX, BOLD))
    after = (ARCHIVE_W + max(mfm.horizontalAdvance(STAR), _icon_side(mfm))
             + 2 * MARK_GAP + LOCK_W + MARK_GAP) if marks else 0
    sfm = QFontMetrics(_font(SMALL_PX))
    src = max((sfm.horizontalAdvance(t) for t in sources if t), default=0)
    after += src + 2 * MARK_GAP if src else 0
    return widest + 2 * (DOT + MARK_GAP) + after + 2 * NAME_SLACK


def paint_tv_row(p: QPainter, rect: QRect, row: int, count: int, r: TvRow, density: str,
                 rtl: bool, hover: bool = False, selected: bool = False,
                 pictures: Pictures | None = None, name_w: int = 0,
                 numbers: bool = True) -> dict[str, QRect]:
    """*r* painted in *rect* (the list's row *row* of *count*); the parts
    it went into (for the tests). Without *numbers* no number and no room
    for one (Settings > Appearance, "Show channel numbers")."""
    pictures = pictures if pictures is not None else Pictures()
    begin_paint(p)
    try:
        ground = paint_row_ground(p, rect, row, count, rtl, r.playing, hover, selected,
                                  "" if selected else r.tint_bg)
        if r.heading:
            _paint_heading(p, rect, r.heading, rtl, r.strong)
            return {"heading": rect}
        parts = channel_parts(rect, density, rtl, name_w, numbers=numbers)
        align = _aligned(rtl)
        small = _font(SMALL_PX)
        sfm = QFontMetrics(small)
        if r.number and numbers:
            p.setFont(small)
            p.setPen(colour("muted"))
            num_align = (Qt.AlignmentFlag.AlignLeft if rtl else Qt.AlignmentFlag.AlignRight) \
                | Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignAbsolute
            p.drawText(parts["num"], int(num_align), sfm.elidedText(
                r.number, Qt.TextElideMode.ElideLeft, parts["num"].width()))
        paint_picture(p, parts["logo"], r.logo, pictures, corner_radius(8),
                      initials_of(r.name, 3), fit=True)
        nn = r.now
        airy = view_size.two_line(density)
        if rect.width() < NARROW_FROM:
            # A narrow pane: the name over what is on, in one column, and
            # Playing on the name's line - the wash and bar alone were
            # missed (issue #54).
            text = parts["name"].united(parts["now"])
            name_h = QFontMetrics(_font(TITLE_PX, BOLD)).height()
            now_h = _now_block(nn, r, airy)[3]
            gap = 4 if now_h else 0
            y = rect.y() + (rect.height() - name_h - gap - now_h) // 2
            parts["name"] = QRect(text.x(), y, text.width(), name_h)
            parts["now"] = QRect(text.x(), y + name_h + gap, text.width(), max(1, now_h))
            parts["name_text"] = _paint_name(p, parts["name"], r, rtl, selected,
                                             beside=True, ground=ground)
        else:
            if not _now_block(nn, r, airy)[3] and not then_text(nn):
                # Nothing on the guide for it: the name has the row, not
                # only its column - cut at the column, beside empty space,
                # a long name ("01:05 Pittsburgh - Ca...") was read in part.
                parts["name"] = parts["name"].united(parts["now"])
                if parts["next"].isValid():
                    parts["name"] = parts["name"].united(parts["next"])
            parts["name_text"] = _paint_name(p, parts["name"], r, rtl, selected, ground=ground)
        _paint_now(p, parts["now"], nn, r, rtl, airy)
        nxt = parts["next"]
        if nxt.isValid() and nn is not None:
            text = then_text(nn)
            if text:
                p.setFont(small)
                p.setPen(colour("muted"))
                p.drawText(nxt, int(align), sfm.elidedText(
                    text, Qt.TextElideMode.ElideRight, nxt.width()))
        return parts
    finally:
        p.restore()


def _paint_heading(p: QPainter, rect: QRect, text: str, rtl: bool,
                   strong: bool = False) -> None:
    """A provider's heading in its muted capitals - a source's own
    (*strong*) as its name is written, in the row's title type."""
    if strong:
        f = QFont(_font(TITLE_PX, BOLD))
        p.setFont(f)
        p.setPen(colour("text"))
    else:
        f = QFont(_font(LINE_PX, BOLD))
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.8)
        p.setFont(f)
        p.setPen(colour("muted"))
        text = text.upper()
    box = rect.adjusted(CH_PAD_X, 0, -CH_PAD_X, 0)
    fm = QFontMetrics(f)
    p.drawText(box, int(_aligned(rtl)), fm.elidedText(
        text, Qt.TextElideMode.ElideRight, box.width()))


def _paint_name(p: QPainter, name_r: QRect, r: TvRow, rtl: bool, selected: bool,
                beside: bool = False, ground: str = "") -> QRect:
    """The name with its marks (made to read on *ground*, the row's colour),
    and Playing under it - or *beside* it, last on its line, the name cut to
    leave it room; where the name went."""
    name_f = _font(TITLE_PX, BOLD)
    nfm = QFontMetrics(name_f)
    pills = card_pills(Card(), r.playing)
    ph = pill_height()
    pills_w = pills_width(pills, pill_metrics()) if pills and beside else 0
    block = nfm.height() + (4 + ph if pills and not beside else 0)
    y = name_r.y() + (name_r.height() - block) // 2
    line = QRect(name_r.x(), y, name_r.width(), nfm.height())
    # Before the name: stream health's dot, a box's ring (core/tuners.py).
    lead = [k for k, on in (("dot", bool(r.health)), ("ring", r.tuner)) if on]
    lead_w = len(lead) * (DOT + MARK_GAP)
    x = line.right() + 1 - DOT if rtl else line.x()
    cy = line.y() + line.height() / 2
    for kind in lead:
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        box = QRectF(x, cy - DOT / 2, DOT, DOT)
        if kind == "dot":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(r.health or P["muted"]))
            p.drawEllipse(box)
        else:
            pen = QPen(colour("muted"))
            pen.setWidthF(1.4)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(box.adjusted(0.7, 0.7, -0.7, -0.7))
        p.restore()
        x += -(DOT + MARK_GAP) if rtl else DOT + MARK_GAP
    # After it: the favourite's star and catch-up's marker.
    marks = _marks_after(r)
    mark_f = _font(SMALL_PX, BOLD)
    mfm = QFontMetrics(mark_f)
    lock_w = LOCK_W + MARK_GAP if r.locked else 0
    marks_w = (sum(_mark_w(mfm, m, r.fav_look) + MARK_GAP for m in marks) + lock_w
               + (NAME_SLACK if (marks or lock_w) else 0))
    # The source it is of, last (Every source, all together): its name cut
    # first to a share of the line, the channel's name keeps the rest.
    src_f = _font(SMALL_PX)
    sfm = QFontMetrics(src_f)
    src = sfm.elidedText(r.source, Qt.TextElideMode.ElideRight,
                         int(line.width() * SOURCE_SHARE)) if r.source else ""
    src_w = sfm.horizontalAdvance(src) + 2 * MARK_GAP if src else 0
    room = max(10, line.width() - lead_w - marks_w - src_w - (pills_w + 2 * MARK_GAP if pills_w else 0))
    # A little slack: with the screen scaled (Windows at 125 or 150 %) the
    # drawn text comes out a pixel or two wider than its measure (issue #35).
    text = nfm.elidedText(r.name, Qt.TextElideMode.ElideRight, max(10, room - NAME_SLACK))
    r.cut = text != r.name
    tw = min(room, nfm.horizontalAdvance(text))
    tx = line.right() + 1 - lead_w - tw if rtl else line.x() + lead_w
    name_box = QRect(tx, line.y(), tw + 1, line.height())
    p.setFont(name_f)
    if r.playing and not selected:
        ink = playing_ink()
    elif r.tint_fg and not selected:
        ink = QColor(r.tint_fg)
    else:
        ink = colour("text")
    p.setPen(ink)
    # Never clipped to its measure: the last letter was cut off ("BBC Eart").
    p.drawText(name_box, int(_aligned(rtl)) | int(Qt.TextFlag.TextDontClip), text)
    if marks:
        p.setFont(mark_f)
        mx = tx - MARK_GAP - NAME_SLACK if rtl else tx + tw + MARK_GAP + NAME_SLACK
        for m in marks:
            mw = _mark_w(mfm, m, r.fav_look)
            box = QRect(mx - mw if rtl else mx, line.y(), mw + 1, line.height())
            _paint_mark(p, box, m, r.fav_look, mark_f, mfm, ground)
            mx += -(mw + MARK_GAP) if rtl else mw + MARK_GAP
    if lock_w:
        before = sum(_mark_w(mfm, m, r.fav_look) + MARK_GAP for m in marks)
        lx = (tx - MARK_GAP - NAME_SLACK - before - LOCK_W if rtl
              else tx + tw + MARK_GAP + NAME_SLACK + before)
        paint_lock(p, QRect(lx, line.y(), LOCK_W, line.height()), colour("muted"))
    if src:
        sw = sfm.horizontalAdvance(src)
        after = tw + lead_w + marks_w + 2 * MARK_GAP
        sx = line.right() + 1 - after - sw if rtl else line.x() + after
        p.setFont(src_f)
        p.setPen(colour("muted"))
        p.drawText(QRect(sx, line.y(), sw + 1, line.height()),
                   int(_aligned(rtl)) | int(Qt.TextFlag.TextDontClip), src)
    if pills_w:
        after = tw + lead_w + marks_w + src_w + 2 * MARK_GAP
        px = line.right() + 1 - after - pills_w if rtl else line.x() + after
        paint_pills(p, pills, QRect(px, line.y(), pills_w, line.height()), rtl)
    elif pills:
        paint_pills(p, pills, QRect(name_r.x(), y + nfm.height() + 4, name_r.width(), ph), rtl)
    return name_box


def _now_block(nn: NowNext | None, row: TvRow, airy: bool):
    """(on now, "Then ...", how far, the block's height) of what is on."""
    sfm = QFontMetrics(_font(SMALL_PX))
    tfm = QFontMetrics(_font(TITLE_PX, QFont.Weight.Medium))
    has_now = nn is not None and bool(nn.title)
    then = then_text(nn) if (airy and nn is not None) else ""
    frac = nn.fraction(row.now_at or None) if has_now and nn is not None else None
    line_h = max(sfm.height(), tfm.height())
    block = ((line_h if has_now else 0) + (7 if frac is not None else 0)
             + ((4 if has_now else 0) + sfm.height() if then else 0)
             + ((4 if (has_now or then) else 0) + sfm.height() if row.info else 0))
    return has_now, then, frac, block


def _paint_now(p: QPainter, r: QRect, nn: NowNext | None, row: TvRow, rtl: bool,
               airy: bool) -> None:
    """What is on: the time it began and its title, the bar of how far,
    "Then ..." under it (airy), the technical line last."""
    small = _font(SMALL_PX)
    title_f = _font(TITLE_PX, QFont.Weight.Medium)
    sfm, tfm = QFontMetrics(small), QFontMetrics(title_f)
    has_now, then, frac, block = _now_block(nn, row, airy)
    line_h = max(sfm.height(), tfm.height())
    if block <= 0:
        return
    y = r.y() + (r.height() - block) // 2
    align = int(_aligned(rtl))
    if has_now and nn is not None:
        when = clock(nn.start)
        when_w = sfm.horizontalAdvance(when) + 8 if when else 0
        if when:
            p.setFont(small)
            p.setPen(colour("muted"))
            wr = QRect(r.right() - when_w + 1, y, when_w, line_h) if rtl \
                else QRect(r.x(), y, when_w, line_h)
            p.drawText(wr, align, when)
        tr_ = QRect(r.x(), y, r.width() - when_w, line_h) if rtl \
            else QRect(r.x() + when_w, y, r.width() - when_w, line_h)
        p.setFont(title_f)
        p.setPen(colour("text2"))
        p.drawText(tr_, align, tfm.elidedText(nn.title, Qt.TextElideMode.ElideRight,
                                              max(10, tr_.width())))
        y += line_h
        if frac is not None:
            w = min(360, r.width())
            x = r.right() - w + 1 if rtl else r.x()
            paint_bar(p, QRectF(x, y + 4, w, 3), frac, rtl)
            y += 7
    if then:
        y += 4 if has_now else 0
        p.setFont(small)
        p.setPen(colour("muted"))
        p.drawText(QRect(r.x(), y, r.width(), sfm.height()), align,
                   sfm.elidedText(then, Qt.TextElideMode.ElideRight, r.width()))
        y += sfm.height()
    if row.info:
        y += 4 if (has_now or then) else 0
        p.setFont(small)
        p.setPen(colour("muted"))
        p.drawText(QRect(r.x(), y, r.width(), sfm.height()), align,
                   sfm.elidedText(row.info, Qt.TextElideMode.ElideRight, r.width()))


# -- Recently watched -------------------------------------------------------------------

CARD_H = 56
CARD_LOGO = 36
CARD_PAD = 10


class ChannelCardDelegate(QStyledItemDelegate):
    """A small channel card: its logo on a tile, the name, what is on now
    (Playing before it on the one that plays)."""

    def __init__(self, strip) -> None:
        super().__init__(strip)
        self._strip = strip

    def sizeHint(self, option, index) -> QSize:
        return QSize(STRIP_CARD_W + STRIP_GAP, CARD_H)

    def paint(self, p: QPainter, option, index) -> None:
        s = self._strip
        card = s.model_.item_at(index.row())
        if card is None:
            return
        rtl = option.direction == Qt.LayoutDirection.RightToLeft
        playing = bool(card.key) and card.key == s.playing_key
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        focus = s.hasFocus() and index == s.currentIndex()
        slot = option.rect
        box = QRect(slot.x() + (STRIP_GAP if rtl else 0), slot.y(),
                    max(1, slot.width() - STRIP_GAP), slot.height())
        begin_paint(p)
        try:
            radius = corner_radius(12)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(playing_fill() if playing
                       else surface(2.0 if (hover or selected) else 1.0))
            p.drawRoundedRect(QRectF(box), radius, radius)
            if focus:
                paint_ring(p, QRectF(box), radius)
            logo = QRect(box.x() + CARD_PAD, box.y() + (box.height() - CARD_LOGO) // 2,
                         CARD_LOGO, CARD_LOGO)
            tx = logo.right() + 1 + 10
            text = QRect(tx, box.y() + 6, max(10, box.right() - 12 - tx + 1),
                         box.height() - 12)
            if rtl:
                logo = QStyle.visualRect(Qt.LayoutDirection.RightToLeft, box, logo)
                text = QStyle.visualRect(Qt.LayoutDirection.RightToLeft, box, text)
            pm = s.images.get(card.image) if card.image else None
            paint_picture(p, logo, pm, s.pictures, corner_radius(8),
                          card.initials or initials_of(card.title, 3), fit=True)
            tf, lf = _font(TITLE_PX, BOLD), _font(LINE_PX)
            tfm, lfm = QFontMetrics(tf), QFontMetrics(lf)
            line = s.line_of(card) if s.line_of is not None else card.line
            pills = card_pills(card, playing)
            two = bool(line or pills)
            block = tfm.height() + (2 + max(lfm.height(), pill_height() if pills else 0)
                                    if two else 0)
            y = text.y() + (text.height() - block) // 2
            align = int(_aligned(rtl))
            p.setFont(tf)
            p.setPen(playing_ink() if playing else colour("text"))
            p.drawText(QRect(text.x(), y, text.width(), tfm.height()), align,
                       tfm.elidedText(card.title, Qt.TextElideMode.ElideRight, text.width()))
            y += tfm.height() + 2
            if two:
                lh = max(lfm.height(), pill_height() if pills else 0)
                lr = QRect(text.x(), y, text.width(), lh)
                used = paint_pills(p, pills[:1], lr, rtl) + 8 if pills else 0
                room = max(10, text.width() - used)
                p.setFont(lf)
                p.setPen(colour("muted"))
                p.drawText(QRect(lr.x() if rtl else lr.x() + used, y, room, lh), align,
                           lfm.elidedText(line, Qt.TextElideMode.ElideRight, room))
        finally:
            p.restore()


class ChannelCardRow(CardRow):
    """Recently watched: a heading over the channels' small cards in one row
    that scrolls sideways; hidden while it has none. *line_of(card)* gives a
    card's line as it is painted (what is on now)."""

    def __init__(self, title: str = "", loader=None, parent=None) -> None:
        super().__init__(title, loader, "wide", parent)
        self.setObjectName("TvRecentRow")
        self.strip.line_of = None
        self.strip.setItemDelegate(ChannelCardDelegate(self.strip))
        self.strip.setFixedHeight(CARD_H)

    #: Its heading's size: the place's own line (the category, "Every
    #: source") and Every source's headings are this size, so it is too -
    #: not the poster pages' bigger row headings (#55).
    HEADING_PX = PageHeader.TITLE_PX

    def restyle(self) -> None:
        super().restyle()
        self.heading.setStyleSheet(f"color:{P['text']}; font-size:{self.HEADING_PX}px;"
                                   " font-weight:600; background:transparent;")

    def set_line_of(self, fn: Callable[[Card], str] | None) -> None:
        self.strip.line_of = fn
        self.strip.viewport().update()

    def keys(self) -> list[str]:
        return [c.key for c in self.cards()]

    def refresh(self) -> None:
        """Painted again: what is on moved on."""
        self.strip.viewport().update()


class TvPlaceTop(QWidget):
    """The TV place over its list: the shared header - the filter, the
    sort, the size and Grid / List, as Movies and Series have them - and
    Recently watched. Says what the person picks: an order
    (``sort_changed``), a size (``size_changed``), grid or list
    (``layout_changed``), words to filter by (``filter_changed``), a card
    (``activated``), a card's menu (``menu``)."""

    sort_changed = pyqtSignal(str)
    size_changed = pyqtSignal(str)
    layout_changed = pyqtSignal(str)
    filter_changed = pyqtSignal(str)
    activated = pyqtSignal(object)
    menu = pyqtSignal(object, QPoint)
    #: A favourite channel's card's menu (the Favourites row).
    fav_menu = pyqtSignal(object, QPoint)
    #: "Hide this row" from Recently watched's heading (its row's name).
    hide_requested = pyqtSignal(str)

    # The places' one inset (media_cards.PlacePage.MARGIN_X); the rows under
    # it have it too (the list body's margins, ui/mw_build.py), so the title,
    # the cards and the rows line up (6 px set them apart from what is below).
    MARGIN_X, MARGIN_TOP, MARGIN_BOTTOM, SPACING = 24, 6, 2, 16
    #: Compact (Just the list): closer to the list's top and to the rows.
    COMPACT_TOP, COMPACT_SPACING = 0, 10

    def __init__(self, loader=None, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("TvPlaceTop")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(self.MARGIN_X, self.MARGIN_TOP, self.MARGIN_X,
                               self.MARGIN_BOTTOM)
        lay.setSpacing(self.SPACING)
        self.header = PageHeader("")
        self.header.sort_changed.connect(self.sort_changed)
        self.header.size_changed.connect(self.size_changed)
        self.header.view_changed.connect(self.layout_changed)
        # The filter in the header, where Movies and Series have it (it sat
        # under Recently watched): the list's own filter mirrored - the
        # places' one filter (media_cards.header_filter).
        self.filter = header_filter(self.header)
        self._mirroring = False
        self.filter.textChanged.connect(self._typed)
        lay.addWidget(self.header)
        # The favourite channels first, with what is on now (as Recently
        # watched under it; ui/mw_place_tv's _place_tv_favs).
        self.favs = ChannelCardRow(tr("nav_favorites"), loader)
        self.favs.setObjectName("TvFavRow")
        self.favs.activated.connect(self.activated)
        self.favs.menu.connect(self.fav_menu)
        self.favs.set_hide_key("tv_favs")
        self.favs.hide_requested.connect(self.hide_requested)
        lay.addWidget(self.favs)
        self.recent = ChannelCardRow(tr("tv_recent"), loader)
        self.recent.activated.connect(self.activated)
        self.recent.menu.connect(self.menu)
        self.recent.set_hide_key("tv_recent")
        self.recent.hide_requested.connect(self.hide_requested)
        lay.addWidget(self.recent)
        self._lay = lay
        self._size = view_size.DEFAULT
        self._layout = "list"
        self._sort_opts: list[tuple[str, str]] = []
        self._title = ""
        # Nothing here holds the middle pane wider than it may go (240 px):
        # the header's line is cut to its room and its controls step aside
        # on a narrow pane (PageHeader._fit_controls).
        self.setMinimumWidth(1)
        self.retranslate()

    def restyle(self) -> None:
        self.header.restyle()
        self.favs.restyle()
        self.recent.restyle()

    def retranslate(self) -> None:
        self.favs.set_title(tr("nav_favorites"))
        self.recent.set_title(tr("tv_recent"))
        self.filter.setPlaceholderText(tr("tv_filter_placeholder"))
        self.filter.setAccessibleName(tr("tv_filter_placeholder"))
        self.header.set_sizes(size_options(), self._size)
        self.header.set_views([("grid", tr("card_grid")), ("list", tr("card_list"))],
                              self._layout)

    def set_compact(self, on: bool) -> None:
        """Compact (Just the list): the header's, and less room round it."""
        self._lay.setContentsMargins(self.MARGIN_X, self.COMPACT_TOP if on else self.MARGIN_TOP,
                                     self.MARGIN_X, self.MARGIN_BOTTOM)
        self._lay.setSpacing(self.COMPACT_SPACING if on else self.SPACING)
        self.header.set_compact(on)

    def is_compact(self) -> bool:
        return self.header.is_compact()

    def set_title(self, text: str) -> None:
        self._title = text
        self.header.set_title(text)

    def title_text(self) -> str:
        return self._title

    def set_count(self, text: str) -> None:
        self.header.set_count(text)

    def set_sort(self, options: Sequence[tuple[str, str]], current: str,
                 shown: str = "") -> None:
        options = list(options)
        if options != self._sort_opts:
            self._sort_opts = options
            self.header.set_sort(options, current, shown)
        else:
            self.header.set_sort_key(current, shown)

    def set_size(self, size: str) -> None:
        """The size button on *size* (Small ... Extra large)."""
        self._size = view_size.valid(size)
        self.header.set_size_key(self._size)

    def size(self) -> str:
        return self._size

    def set_layout(self, grid: bool) -> None:
        """The switch on Grid or List."""
        self._layout = "grid" if grid else "list"
        self.header.set_view_key(self._layout)

    def layout_kind(self) -> str:
        return self._layout

    def _typed(self, text: str) -> None:
        if not self._mirroring:
            self.filter_changed.emit(text)

    def set_filter_text(self, text: str) -> None:
        """The list's filter as typed elsewhere, without saying it back -
        the field's own signals left on, so its clear button follows."""
        self._mirroring = True
        try:
            mirror_filter(self.filter, text)
        finally:
            self._mirroring = False

    def set_recent(self, cards: list[Card]) -> None:
        self._fill(self.recent, cards)

    def set_favs(self, cards: list[Card]) -> None:
        """The favourite channels' cards (none: the row hidden)."""
        self._fill(self.favs, cards)

    @staticmethod
    def _fill(row: "ChannelCardRow", cards: list[Card]) -> None:
        if [c.key for c in cards] == row.keys():
            old = {c.key: c for c in row.cards()}
            for c in cards:
                o = old.get(c.key)
                if o is not None:
                    o.title, o.line, o.image, o.data = c.title, c.line, c.image, c.data
            row.setVisible(bool(cards))
            row.refresh()
            return
        row.set_cards(cards)

    def set_playing(self, key: str | None) -> None:
        self.favs.set_playing(key)
        self.recent.set_playing(key)
