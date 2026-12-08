"""Home's favourite folders draw a channel as TV's grid does (#75): its logo
on a square tile of the grid's logo size for the size picked - never blown
up to the poster's box nor cut by it - while a film stays a poster."""
from __future__ import annotations

import pytest

pytest.importorskip("PyQt6")


@pytest.fixture(scope="module")
def app():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _red_box(img, colour: str = "#ff0000"):
    from PyQt6.QtGui import QColor
    want = QColor(colour)
    xs, ys = [], []
    for y in range(0, img.height()):
        for x in range(0, img.width()):
            c = QColor(img.pixel(x, y))
            if abs(c.red() - want.red()) < 12 and abs(c.green() - want.green()) < 12 \
                    and abs(c.blue() - want.blue()) < 12:
                xs.append(x)
                ys.append(y)
    if not xs:
        return None
    return min(xs), min(ys), max(xs) - min(xs) + 1, max(ys) - min(ys) + 1


@pytest.mark.parametrize("size", ["small", "medium", "large", "xlarge"])
def test_a_channel_is_drawn_as_tv_grid_draws_it(app, size):
    from PyQt6.QtGui import QColor, QPixmap
    from dopeiptv.core import view_size
    from dopeiptv.ui.channel_list import ChannelDelegate
    from dopeiptv.ui.media_cards import Card
    from dopeiptv.ui.mitt_page import FolderItemsView, FolderPosterView

    logo = QPixmap(400, 400)
    logo.fill(QColor("#ff0000"))
    poster = QPixmap(200, 300)
    poster.fill(QColor("#00ff00"))
    view = FolderPosterView(None)
    view.set_size(size)
    view.images.get = lambda url: {"logo": logo, "poster": poster}.get(url)
    view.set_items([Card(key="c", title="Sport", image="logo", rank=FolderItemsView.LOGO),
                    Card(key="f", title="Film", image="poster")])
    view.resize(1400, 1200)
    view.show()
    for _ in range(5):
        app.processEvents()
    shot = view.viewport().grab().toImage()
    m = view.metrics
    want = min(ChannelDelegate.GRID[view_size.tv_grid_level(size)][2], m.card_w)
    box = _red_box(shot)
    assert box is not None
    x, y, w, h = box
    # The grid's logo size, square - not the poster's box, nothing cut off.
    assert abs(w - want) <= 1 and abs(h - want) <= 1, (size, box, want, m)
    # In the middle of the card's picture.
    first = view.visualRect(view.model_.index(0, 0))
    assert abs((x + w / 2) - first.center().x()) <= m.slot_w / 2
    # A film stays a poster: it covers its box.
    green = _red_box(shot, "#00ff00")
    assert green is not None and abs(green[3] - m.picture_h) <= 1, (green, m)
    view.close()
