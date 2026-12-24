"""The icons of Settings' pages and sections, drawn rather than read from files:
the same on every system, in the theme's own colours.
"""

from __future__ import annotations

import math

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

from .theme import P


def page_icon(kind: str, base, size: int = 18, tint: str | None = None) -> QIcon:
    """The sidebar icon for a page: muted at rest (or in *tint*, a
    group's own), in the accent's text colour when selected.
    *base* draws the kinds the main window already has (gear, home, ...);
    the rest are drawn here."""
    icon = QIcon()
    for mode, colour in ((QIcon.Mode.Normal, tint or P["text2"]),
                         (QIcon.Mode.Selected, P.get("on_accent", "#FFFFFF"))):
        pm = _own_icon(kind, size, colour)
        if pm is None:
            pm = base(kind, size, colour)
        icon.addPixmap(pm, mode)
    return icon


#: The icons drawn here, by (kind, size, colour): each Settings window drew
#: every page's anew. A theme's colours are a few more; kept to a bound.
_OWN_ICONS: dict[tuple[str, int, str], QPixmap | None] = {}
_OWN_ICONS_MAX = 256


def _own_icon(kind: str, s: int, colour: str) -> QPixmap | None:
    key = (kind, s, colour)
    if key not in _OWN_ICONS:
        if len(_OWN_ICONS) >= _OWN_ICONS_MAX:
            _OWN_ICONS.clear()
        _OWN_ICONS[key] = _draw_own_icon(kind, s, colour)
    return _OWN_ICONS[key]


def _draw_own_icon(kind: str, s: int, colour: str) -> QPixmap | None:
    if kind not in ("palette", "play", "subtitles", "picture", "lock",
                    "wrench", "image", "trakt", "nerd", "network", "box",
                    "knobs", "channels", "remote", "cast", "sync", "plug",
                    "pulse", "keyboard", "person", "shield", "screen", "link",
                    "tv", "film", "trophy"):
        return None
    scale = 3
    pm = QPixmap(s * scale, s * scale)
    pm.setDevicePixelRatio(float(scale))
    pm.fill(Qt.GlobalColor.transparent)
    pr = QPainter(pm)
    pr.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    col = QColor(colour)
    pen = QPen(col)
    pen.setWidthF(max(1.3, s * 0.085))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    pr.setPen(pen)
    pr.setBrush(Qt.BrushStyle.NoBrush)
    f = float(s)
    if kind == "trophy":
        pr.scale(f / 20, f / 20)
        pen.setWidthF(1.7)
        pr.setPen(pen)
        cup = QPainterPath(QPointF(5.5, 2.5))
        cup.lineTo(14.5, 2.5)
        cup.lineTo(14.5, 8)
        cup.cubicTo(14.5, 14.5, 5.5, 14.5, 5.5, 8)
        cup.closeSubpath()
        for x, end in ((2, 5.5), (18, 14.5)):
            cup.moveTo(end, 4)
            cup.lineTo(x, 4)
            cup.quadTo(x, 10, end, 10)
        pr.drawPath(cup)
        pr.drawLine(10, 13, 10, 17)
        pr.drawLine(6, 18, 14, 18)
    elif kind == "palette":
        path = QPainterPath()
        path.addEllipse(QRectF(f * 0.12, f * 0.12, f * 0.76, f * 0.76))
        pr.drawPath(path)
        pr.setPen(Qt.PenStyle.NoPen)
        pr.setBrush(col)
        for a in (200, 255, 310, 10):
            rad = math.radians(a)
            pr.drawEllipse(QPointF(f * 0.5 + math.cos(rad) * f * 0.22,
                                   f * 0.5 + math.sin(rad) * f * 0.22),
                           f * 0.06, f * 0.06)
    elif kind == "play":
        pr.drawEllipse(QRectF(f * 0.1, f * 0.1, f * 0.8, f * 0.8))
        pr.setPen(Qt.PenStyle.NoPen)
        pr.setBrush(col)
        tri = QPainterPath()
        tri.moveTo(f * 0.42, f * 0.33)
        tri.lineTo(f * 0.68, f * 0.5)
        tri.lineTo(f * 0.42, f * 0.67)
        tri.closeSubpath()
        pr.drawPath(tri)
    elif kind == "subtitles":
        pr.drawRoundedRect(QRectF(f * 0.1, f * 0.22, f * 0.8, f * 0.56),
                           f * 0.1, f * 0.1)
        pr.drawLine(QPointF(f * 0.24, f * 0.43), QPointF(f * 0.52, f * 0.43))
        pr.drawLine(QPointF(f * 0.6, f * 0.43), QPointF(f * 0.76, f * 0.43))
        pr.drawLine(QPointF(f * 0.24, f * 0.6), QPointF(f * 0.4, f * 0.6))
        pr.drawLine(QPointF(f * 0.48, f * 0.6), QPointF(f * 0.76, f * 0.6))
    elif kind == "picture":
        pr.drawRoundedRect(QRectF(f * 0.1, f * 0.18, f * 0.8, f * 0.54),
                           f * 0.08, f * 0.08)
        pr.drawLine(QPointF(f * 0.34, f * 0.86), QPointF(f * 0.66, f * 0.86))
        pr.drawLine(QPointF(f * 0.5, f * 0.72), QPointF(f * 0.5, f * 0.86))
    elif kind == "image":
        pr.drawRoundedRect(QRectF(f * 0.12, f * 0.16, f * 0.76, f * 0.68),
                           f * 0.08, f * 0.08)
        hill = QPainterPath()
        hill.moveTo(f * 0.16, f * 0.74)
        hill.lineTo(f * 0.4, f * 0.5)
        hill.lineTo(f * 0.56, f * 0.64)
        hill.lineTo(f * 0.66, f * 0.56)
        hill.lineTo(f * 0.84, f * 0.74)
        pr.drawPath(hill)
        pr.drawEllipse(QPointF(f * 0.66, f * 0.34), f * 0.06, f * 0.06)
    elif kind == "person":                  # a head and shoulders
        pr.drawEllipse(QRectF(f * 0.34, f * 0.12, f * 0.32, f * 0.32))
        body = QPainterPath()
        body.moveTo(f * 0.16, f * 0.88)
        body.cubicTo(f * 0.18, f * 0.58, f * 0.82, f * 0.58, f * 0.84, f * 0.88)
        pr.drawPath(body)
    elif kind == "lock":
        pr.drawRoundedRect(QRectF(f * 0.2, f * 0.44, f * 0.6, f * 0.44),
                           f * 0.08, f * 0.08)
        arc = QPainterPath()
        arc.moveTo(f * 0.32, f * 0.44)
        arc.lineTo(f * 0.32, f * 0.32)
        arc.arcTo(QRectF(f * 0.32, f * 0.12, f * 0.36, f * 0.36), 180, -180)
        arc.lineTo(f * 0.68, f * 0.44)
        pr.drawPath(arc)
    elif kind == "shield":                  # a shield with a check in it
        shield = QPainterPath()
        shield.moveTo(f * 0.5, f * 0.1)
        shield.lineTo(f * 0.82, f * 0.22)
        shield.lineTo(f * 0.82, f * 0.46)
        shield.cubicTo(f * 0.82, f * 0.68, f * 0.68, f * 0.82, f * 0.5, f * 0.9)
        shield.cubicTo(f * 0.32, f * 0.82, f * 0.18, f * 0.68, f * 0.18, f * 0.46)
        shield.lineTo(f * 0.18, f * 0.22)
        shield.closeSubpath()
        pr.drawPath(shield)
        tick = QPainterPath()
        tick.moveTo(f * 0.36, f * 0.5)
        tick.lineTo(f * 0.46, f * 0.6)
        tick.lineTo(f * 0.65, f * 0.4)
        pr.drawPath(tick)
    elif kind == "nerd":                    # a pair of glasses
        # Inside the same 0.1-0.9 box as the other icons, centred: temples
        # out to the edges made it wider and lower than its neighbours.
        for cx in (0.29, 0.71):
            pr.drawEllipse(QPointF(f * cx, f * 0.55), f * 0.17, f * 0.17)
        bridge = QPainterPath()
        bridge.moveTo(f * 0.44, f * 0.5)
        bridge.quadTo(f * 0.5, f * 0.43, f * 0.56, f * 0.5)
        pr.drawPath(bridge)
        pr.drawLine(QPointF(f * 0.13, f * 0.5), QPointF(f * 0.1, f * 0.3))
        pr.drawLine(QPointF(f * 0.87, f * 0.5), QPointF(f * 0.9, f * 0.3))
    elif kind == "network":                 # a globe
        pr.drawEllipse(QRectF(f * 0.1, f * 0.1, f * 0.8, f * 0.8))
        pr.drawEllipse(QRectF(f * 0.33, f * 0.1, f * 0.34, f * 0.8))
        pr.drawLine(QPointF(f * 0.12, f * 0.5), QPointF(f * 0.88, f * 0.5))
    elif kind == "box":                     # a set-top box with its light
        pr.drawRoundedRect(QRectF(f * 0.1, f * 0.34, f * 0.8, f * 0.34),
                           f * 0.07, f * 0.07)
        pr.drawLine(QPointF(f * 0.24, f * 0.78), QPointF(f * 0.24, f * 0.68))
        pr.drawLine(QPointF(f * 0.76, f * 0.78), QPointF(f * 0.76, f * 0.68))
        pr.setPen(Qt.PenStyle.NoPen)
        pr.setBrush(col)
        pr.drawEllipse(QPointF(f * 0.72, f * 0.51), f * 0.05, f * 0.05)
    elif kind == "knobs":                   # three sliders
        for x, knob in ((0.25, 0.62), (0.5, 0.36), (0.75, 0.56)):
            pr.drawLine(QPointF(f * x, f * 0.12), QPointF(f * x, f * 0.88))
            pr.setBrush(col)
            pr.drawEllipse(QPointF(f * x, f * knob), f * 0.08, f * 0.08)
            pr.setBrush(Qt.BrushStyle.NoBrush)
    elif kind == "remote":                  # a remote control
        pr.drawRoundedRect(QRectF(f * 0.32, f * 0.1, f * 0.36, f * 0.8), f * 0.1, f * 0.1)
        pr.drawEllipse(QPointF(f * 0.5, f * 0.3), f * 0.08, f * 0.08)
        pr.setPen(Qt.PenStyle.NoPen)
        pr.setBrush(col)
        for y in (0.52, 0.66):
            for x in (0.43, 0.57):
                pr.drawEllipse(QPointF(f * x, f * y), f * 0.035, f * 0.035)
        pr.setBrush(Qt.BrushStyle.NoBrush)
        pr.setPen(pen)
    elif kind == "channels":                # a list with logos
        for y in (0.24, 0.5, 0.76):
            pr.drawRoundedRect(QRectF(f * 0.1, f * (y - 0.08), f * 0.16, f * 0.16),
                               f * 0.03, f * 0.03)
            pr.drawLine(QPointF(f * 0.36, f * y), QPointF(f * 0.9, f * y))
    elif kind == "cast":                    # a screen with waves from its corner
        frame = QPainterPath()
        frame.moveTo(f * 0.1, f * 0.38)
        frame.lineTo(f * 0.1, f * 0.24)
        frame.quadTo(f * 0.1, f * 0.16, f * 0.18, f * 0.16)
        frame.lineTo(f * 0.82, f * 0.16)
        frame.quadTo(f * 0.9, f * 0.16, f * 0.9, f * 0.24)
        frame.lineTo(f * 0.9, f * 0.76)
        frame.quadTo(f * 0.9, f * 0.84, f * 0.82, f * 0.84)
        frame.lineTo(f * 0.6, f * 0.84)
        pr.drawPath(frame)
        for r in (0.22, 0.4):
            pr.drawArc(QRectF(f * (0.1 - r), f * (0.84 - r), f * r * 2, f * r * 2), 0, 90 * 16)
        pr.setPen(Qt.PenStyle.NoPen)
        pr.setBrush(col)
        pr.drawEllipse(QPointF(f * 0.12, f * 0.82), f * 0.05, f * 0.05)
    elif kind == "sync":                    # two arrows round a circle
        rect = QRectF(f * 0.16, f * 0.16, f * 0.68, f * 0.68)
        pr.drawArc(rect, 30 * 16, 150 * 16)
        pr.drawArc(rect, 210 * 16, 150 * 16)
        pr.setPen(Qt.PenStyle.NoPen)
        pr.setBrush(col)
        for cx, cy, d in ((0.79, 0.33, 1.0), (0.21, 0.67, -1.0)):
            head = QPainterPath()
            head.moveTo(f * (cx - 0.12 * d), f * (cy - 0.02 * d))
            head.lineTo(f * (cx + 0.1 * d), f * (cy - 0.06 * d))
            head.lineTo(f * (cx + 0.03 * d), f * (cy + 0.14 * d))
            head.closeSubpath()
            pr.drawPath(head)
    elif kind == "plug":                    # a plug and its cord
        pr.drawRoundedRect(QRectF(f * 0.28, f * 0.3, f * 0.44, f * 0.3), f * 0.08, f * 0.08)
        pr.drawLine(QPointF(f * 0.4, f * 0.3), QPointF(f * 0.4, f * 0.12))
        pr.drawLine(QPointF(f * 0.6, f * 0.3), QPointF(f * 0.6, f * 0.12))
        cord = QPainterPath()
        cord.moveTo(f * 0.5, f * 0.6)
        cord.lineTo(f * 0.5, f * 0.72)
        cord.quadTo(f * 0.5, f * 0.88, f * 0.66, f * 0.88)
        pr.drawPath(cord)
    elif kind == "keyboard":                # a keyboard: keys and a space bar
        pr.drawRoundedRect(QRectF(f * 0.08, f * 0.24, f * 0.84, f * 0.52),
                           f * 0.08, f * 0.08)
        pr.setPen(Qt.PenStyle.NoPen)
        pr.setBrush(col)
        k = f * 0.075
        for row, y in ((5, 0.36), (4, 0.5)):
            span = 0.64 / row
            for i in range(row):
                x = 0.18 + span * i + (span - 0.075) / 2 + (0.04 if row == 4 else 0)
                pr.drawRoundedRect(QRectF(f * x, f * y, k, k), k * 0.3, k * 0.3)
        pr.drawRoundedRect(QRectF(f * 0.3, f * 0.62, f * 0.4, k), k * 0.3, k * 0.3)
    elif kind == "pulse":                   # a heartbeat on a line
        beat = QPainterPath()
        beat.moveTo(f * 0.08, f * 0.54)
        beat.lineTo(f * 0.3, f * 0.54)
        beat.lineTo(f * 0.4, f * 0.26)
        beat.lineTo(f * 0.54, f * 0.78)
        beat.lineTo(f * 0.64, f * 0.46)
        beat.lineTo(f * 0.7, f * 0.54)
        beat.lineTo(f * 0.92, f * 0.54)
        pr.drawPath(beat)
    elif kind == "screen":                  # a computer's screen on its stand
        pr.drawRoundedRect(QRectF(f * 0.1, f * 0.16, f * 0.8, f * 0.52), f * 0.07, f * 0.07)
        pr.drawLine(QPointF(f * 0.5, f * 0.68), QPointF(f * 0.5, f * 0.84))
        pr.drawLine(QPointF(f * 0.32, f * 0.84), QPointF(f * 0.68, f * 0.84))
    elif kind == "link":                    # two links of a chain
        pr.save()
        pr.translate(f * 0.5, f * 0.5)
        pr.rotate(-45.0)
        for x in (-0.19, 0.19):
            pr.drawRoundedRect(QRectF(f * (x - 0.2), f * -0.12, f * 0.4, f * 0.24),
                               f * 0.12, f * 0.12)
        pr.restore()
    elif kind == "tv":                      # a television with its aerial
        pr.drawRoundedRect(QRectF(f * 0.1, f * 0.3, f * 0.8, f * 0.54), f * 0.07, f * 0.07)
        pr.drawLine(QPointF(f * 0.5, f * 0.3), QPointF(f * 0.34, f * 0.12))
        pr.drawLine(QPointF(f * 0.5, f * 0.3), QPointF(f * 0.66, f * 0.12))
    elif kind == "film":                    # a strip of film
        pr.drawRoundedRect(QRectF(f * 0.18, f * 0.1, f * 0.64, f * 0.8), f * 0.06, f * 0.06)
        pr.drawLine(QPointF(f * 0.34, f * 0.1), QPointF(f * 0.34, f * 0.9))
        pr.drawLine(QPointF(f * 0.66, f * 0.1), QPointF(f * 0.66, f * 0.9))
        pr.drawLine(QPointF(f * 0.34, f * 0.5), QPointF(f * 0.66, f * 0.5))
    elif kind == "trakt":
        pr.drawEllipse(QRectF(f * 0.1, f * 0.1, f * 0.8, f * 0.8))
        tick = QPainterPath()
        tick.moveTo(f * 0.32, f * 0.52)
        tick.lineTo(f * 0.45, f * 0.65)
        tick.lineTo(f * 0.7, f * 0.38)
        pr.drawPath(tick)
    else:                                   # "wrench": three sliders
        for y, x in ((0.28, 0.62), (0.5, 0.36), (0.72, 0.56)):
            pr.setPen(pen)
            pr.drawLine(QPointF(f * 0.14, f * y), QPointF(f * 0.86, f * y))
            pr.setPen(Qt.PenStyle.NoPen)
            pr.setBrush(col)
            pr.drawEllipse(QPointF(f * x, f * y), f * 0.11, f * 0.11)
            pr.setBrush(Qt.BrushStyle.NoBrush)
    pr.end()
    return pm
