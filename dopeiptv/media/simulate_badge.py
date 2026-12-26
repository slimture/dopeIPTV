"""What is simulated just now (core/simulate.py), small in the picture's upper
middle: the network and the computer chosen, and how the network does - "Train:
tunnel, 8 s left". Drawn into the picture by the player itself, so that it is
there in full screen and the pop-out as well. Nothing is drawn while nothing is
simulated.
"""
from __future__ import annotations

from typing import Any

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter

from ..core import simulate
from ..i18n import tr

#: Above the ids the window's own widgets have (video_thread.OVERLAY_IDS).
OVERLAY_ID = 1000


def words() -> str:
    """The badge's text, or nothing."""
    name, what, left, rate, delay = simulate.status()
    parts = []
    if name:
        if what in ("tunnel", "mast", "down", "stop"):
            now = tr(f"sim_now_{what}", seconds=max(1, round(left)))
        else:
            now = f"{rate / 1e6:.0f} Mbit/s, {delay * 1000:.0f} ms"
        parts.append(f"{tr(f'sim_short_{name}')}: {now}")
    if simulate.computer():
        parts.append(tr(f"sim_{simulate.computer()}"))
    if simulate.no_card():
        parts.append(tr("sim_no_card"))
    return "  ·  ".join(parts)


def bad() -> bool:
    name, what, *_ = simulate.status()
    return bool(name) and what in ("tunnel", "mast", "down")


def draw(text: str, height: int, alarm: bool) -> QImage:
    """*text* on a dark pill, sized for a picture *height* pixels high."""
    font = QFont()
    font.setPixelSize(max(12, min(40, height // 42)))
    font.setBold(True)
    metrics = QFontMetricsF(font)
    pad = metrics.height() * 0.5
    image = QImage(int(metrics.horizontalAdvance(text) + 2 * pad) + 1, int(metrics.height() + pad) + 1,
                   QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(170, 40, 30, 225) if alarm else QColor(0, 0, 0, 170))
    box = QRectF(image.rect())
    painter.drawRoundedRect(box, box.height() / 3, box.height() / 3)
    painter.setPen(QColor(255, 255, 255))
    painter.setFont(font)
    painter.drawText(box, Qt.AlignmentFlag.AlignCenter, text)
    painter.end()
    return image


class Badge:
    """One player's; told of each look (dope_core._look)."""

    def __init__(self) -> None:
        self._shown: tuple[Any, ...] | None = None

    def look(self, player: Any, size: tuple[int, int]) -> None:
        text = words() if size[0] > 0 else ""
        want = (id(player), text, bad(), size) if text else None
        if want == self._shown:
            return
        if want is None:
            player.overlay(OVERLAY_ID)
        else:
            image = draw(text, size[1], want[2])
            bits = image.constBits()
            assert bits is not None
            player.overlay(OVERLAY_ID, (size[0] - image.width()) // 2, max(4, size[1] // 60), image.width(), image.height(),
                           image.bytesPerLine(), bits.asstring(image.sizeInBytes()))
        self._shown = want
