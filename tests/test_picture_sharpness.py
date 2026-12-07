"""The lists' pictures drawn sharp (#75): decoded no larger than the
picture is, scaled once to the box they are drawn in, at the screen's
pixel ratio, and decoded at least as large as the largest logo drawn."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

pytest.importorskip("PyQt6")


@pytest.fixture(scope="module")
def app():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _png(w: int, h: int, checker: bool = False) -> bytes:
    from PyQt6.QtCore import QBuffer, QIODevice
    from PyQt6.QtGui import QColor, QImage
    img = QImage(w, h, QImage.Format.Format_ARGB32)
    img.fill(QColor("#ffffff"))
    if checker:
        black = QColor("#000000").rgba()
        for y in range(h):
            for x in range(y % 2, w, 2):
                img.setPixel(x, y, black)
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


def test_a_picture_is_never_decoded_larger_than_it_is(app):
    """A 64 px logo stays 64 px in the cache - whoever draws it scales it
    once; made 320 px here, it was scaled twice and came out soft. A larger
    one is brought down to the cache's size as before."""
    from dopeiptv.core.workers import decode_image
    small = decode_image(_png(64, 64), 400)
    assert small is not None and (small.width(), small.height()) == (64, 64)
    wide = decode_image(_png(1200, 360), 400)
    assert wide is not None and (wide.width(), wide.height()) == (400, 120)
    exact = decode_image(_png(400, 100), 400)
    assert exact is not None and (exact.width(), exact.height()) == (400, 100)


def test_the_lists_decode_as_large_as_the_largest_logo_drawn():
    """TV's grid at Extra large draws a 200 px logo: on a screen of twice
    the pixels, 400 - a 320 px picture was blown up for it."""
    from dopeiptv.ui.channel_list import ChannelDelegate
    from dopeiptv.ui.main_window import PICTURE_PX
    assert PICTURE_PX >= 2 * max(g[2] for g in ChannelDelegate.GRID.values())


def test_the_tv_grid_draws_a_logo_pixel_for_pixel_on_a_hidpi_screen(app):
    """The logo of TV's grid scaled to the screen's pixels: a copy at its
    size in points, drawn on a screen of twice the pixels, was blown up by
    the painter without smoothing - the soft, blocky logos at every size."""
    from PyQt6.QtCore import QRect
    from PyQt6.QtGui import QColor, QImage, QPainter, QPixmap
    from PyQt6.QtWidgets import QStyle, QStyleOptionViewItem, QWidget
    from dopeiptv.ui.channel_list import ChannelDelegate, ChannelListModel

    class _Settings(dict):
        def value(self, key, default=None):
            return self.get(key, default)

    url = "https://logos.example/fine.png"
    host = QWidget()
    host.settings = _Settings()
    host._playing_key = host._playing_group = None
    host.item_tint = lambda *a: (None, None)
    host.channel_display_name = lambda it: it["name"]
    host.channel_stream_info = lambda *a: ""
    host.cover = SimpleNamespace(cover_url=lambda *a: url, should_fetch=lambda *a: False)
    host.watched_source = lambda *a: None
    host.is_item_on_watchlist = lambda *a: False
    host.is_favorite_item = lambda *a: False
    host.favorite_look = lambda *a: None
    host._timeshift_days = lambda *a: 0
    host.xmltv = SimpleNamespace(now_for=lambda *a: None)
    host.listw = SimpleNamespace(viewport=lambda: SimpleNamespace(update=lambda: None))
    d = ChannelDelegate(host, "xlarge", grid=True)
    size = d.grid_logo
    src = QPixmap()
    assert src.loadFromData(_png(2 * size, 2 * size, checker=True))
    host.logos = SimpleNamespace(cache={url: src}, get=lambda *a: None)
    model = ChannelListModel()
    model.set_items([{"name": "Fine", "stream_id": 1}], "live")
    option = QStyleOptionViewItem()
    option.rect = QRect(0, 0, d.cell_w, d.cell_h)
    option.state = QStyle.StateFlag.State_None
    img = QImage(2 * d.cell_w, 2 * d.cell_h, QImage.Format.Format_ARGB32)
    img.setDevicePixelRatio(2.0)
    img.fill(QColor("#808080"))
    p = QPainter(img)
    d.paint(p, option, model.index(0, 0))
    p.end()
    # The middle of the logo, in the image's own pixels: still the checker
    # board pixel for pixel, never a grey of it.
    x0 = 2 * ((d.cell_w - size) // 2) + size // 2
    y0 = 2 * 8 + size // 2
    whites = blacks = 0
    for y in range(y0, y0 + 16):
        for x in range(x0, x0 + 16):
            c = QColor(img.pixel(x, y))
            whites += c.lightness() > 230
            blacks += c.lightness() < 25
    assert whites > 100 and blacks > 100, (whites, blacks)
    host.close()
