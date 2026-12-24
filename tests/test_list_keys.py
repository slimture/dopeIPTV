"""The arrows and Page Down in the lists the places are made of (ui/a11y.py
list_move): Left goes left in a grid laid out right to left too - Qt goes
to the one before, which stands on its right -, and Page Down goes a page
of what shows, not to the end, in a list a page shows a part of."""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def app():
    from PyQt6.QtWidgets import QApplication
    a = QApplication.instance() or QApplication([])
    from dopeiptv.ui import theme as th
    th.apply_theme(theme="graphite")
    return a


def _spin(app, n=6):
    for _ in range(n):
        app.processEvents()


def _press(view, name):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    QTest.keyClick(view, getattr(Qt.Key, "Key_" + name))
    return view.currentIndex().row()


def _middle(view, row):
    return view.visualRect(view.model().index(row, 0)).center()


def _cards(n, heading_at=None):
    from dopeiptv.ui import media_cards as mc
    out = [mc.Card(key=str(i), title=f"Film {i}") for i in range(n)]
    if heading_at is not None:
        out.insert(heading_at, mc.Card(key="", title="Later", heading=True))
    return out


def _grid():
    from dopeiptv.ui import media_cards as mc
    v = mc.CardView(None, "poster")
    v.set_items(_cards(40))
    return v


def _strip():
    from dopeiptv.ui import media_cards as mc
    v = mc.CardStrip(None)
    v.set_items(_cards(40))
    return v


def _channels():
    from PyQt6.QtCore import QSize
    from PyQt6.QtGui import QStandardItem, QStandardItemModel
    from PyQt6.QtWidgets import QListView
    from dopeiptv.ui.channel_list import ChannelListView
    v = ChannelListView()
    m = QStandardItemModel(v)
    for i in range(40):
        m.appendRow(QStandardItem(str(i)))
    v.setModel(m)
    v.setViewMode(QListView.ViewMode.IconMode)
    v.setGridSize(QSize(120, 120))
    return v


@pytest.mark.parametrize("rtl", [False, True])
@pytest.mark.parametrize("make", [_grid, _strip, _channels])
def test_left_goes_left_and_right_goes_right(app, make, rtl):
    from PyQt6.QtCore import Qt
    v = make()
    v.setLayoutDirection(Qt.LayoutDirection.RightToLeft if rtl else Qt.LayoutDirection.LeftToRight)
    v.resize(900, 600)
    v.show()
    _spin(app)
    v.setCurrentIndex(v.model().index(1, 0))
    for key in ("Left", "Right", "Right", "Left"):
        before = _middle(v, v.currentIndex().row())
        after = _middle(v, _press(v, key))
        assert after.y() == before.y()
        assert (after.x() < before.x()) == (key == "Left"), key
    v.deleteLater()


def test_tv_modes_posters_too(app):
    from PyQt6.QtCore import Qt
    from dopeiptv.ui.tv_widgets import TvGrid
    v = TvGrid(None)
    v.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    v.resize(1600, 900)
    v.set_items([{"name": str(i), "stream_id": i} for i in range(40)])
    v.show()
    _spin(app)
    before = _middle(v, 0)
    assert not v.step("right")                  # at the line's start: off to what is beside
    assert v.step("left") and _middle(v, v.row()).x() < before.x()
    v.deleteLater()


def test_a_heading_is_stepped_over_both_ways_right_to_left(app):
    from PyQt6.QtCore import Qt
    from dopeiptv.ui import media_cards as mc
    v = mc.CardView(None, "poster")
    v.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    v.resize(900, 600)
    v.set_items(_cards(20, heading_at=4))
    v.show()
    _spin(app)
    v.setCurrentIndex(v.model().index(3, 0))
    assert _press(v, "Left") == 5
    assert _press(v, "Right") == 3
    v.deleteLater()


@pytest.mark.parametrize("layout", ["poster", "list"])
def test_page_down_goes_a_page_of_what_shows(app, layout):
    from dopeiptv.ui import media_cards as mc
    page = mc.PlacePage("Movies")
    page.resize(900, 700)
    v = mc.CardView(None, layout)
    page.set_content(v)
    v.set_items(_cards(500))
    page.show()
    _spin(app)
    v.focus_key("1")
    shown = page.area.viewport().height()
    before = _middle(v, 1)
    for _ in range(3):
        row = _press(v, "PageDown")
        now = _middle(v, row)
        assert 0 < now.y() - before.y() <= shown and now.x() == before.x()
        top, bottom = v.shown_span()
        assert top <= now.y() <= bottom
        before = now
    for _ in range(3):
        row = _press(v, "PageUp")
    assert row <= v.metrics.cols * 2 and row < 10
    v.focus_key("498")
    assert _press(v, "PageDown") >= 495
    page.close()
    page.deleteLater()


def test_page_down_among_a_seasons_episodes(app):
    from dopeiptv.core import series_view as sv
    from dopeiptv.ui.series_page import SeriesPage
    page = SeriesPage(None)
    page.resize(900, 700)
    page.show()
    eps = [{"id": str(i), "title": f"Part {i}", "episode_num": i, "season": 1} for i in range(1, 81)]
    page.set_seasons([sv.Season(1, eps)], [("Season 1", "")], 0)
    _spin(app)
    page.focus_episode("1")
    row = _press(page.view, "PageDown")
    assert 0 < row < 20
    page.close()
    page.deleteLater()
