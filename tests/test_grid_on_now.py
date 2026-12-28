"""The grid says what is on under a channel (#85): in TV's grid and in Home's
favourite folders - the guide in memory only, nothing where a channel has
none, no other list's tiles touched, and as before when it is turned off."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

pytest.importorskip("PyQt6")

from tests.test_tv_place import NOW, Guide, _host, app  # noqa: E402,F401

ROWS = [{"stream_id": 1, "name": "One", "epg_channel_id": "ch1"},
        {"stream_id": 3, "name": "None", "epg_channel_id": "none"}]


def _tv(monkeypatch, on="true", mode="live", guide=None):
    from dopeiptv.ui.channel_list import GRID_NOW_KEY, ChannelDelegate, ChannelListModel
    monkeypatch.setattr(time, "time", lambda: NOW)
    host = _host(guide)
    host.settings = SimpleNamespace(value=lambda k, d=None: on if k == GRID_NOW_KEY else d)
    host.mode = mode
    d = ChannelDelegate(host, "medium")
    d.set_grid(True)
    m = ChannelListModel()
    m.set_items([dict(r) for r in ROWS], "live" if mode == "live" else "vod")
    return host, d, m


def _tile(d, m, row):
    from PyQt6.QtCore import QRect
    from PyQt6.QtGui import QColor, QImage, QPainter
    from PyQt6.QtWidgets import QStyleOptionViewItem
    size = d.grid_size()
    img = QImage(size, QImage.Format.Format_RGB32)
    img.fill(QColor("#101010"))
    opt = QStyleOptionViewItem()
    opt.rect = QRect(0, 0, size.width(), size.height())
    p = QPainter(img)
    d.paint(p, opt, m.index(row))
    p.end()
    # The room under the name alone.
    return img.copy(0, d.cell_h - 12, size.width(), size.height() - d.cell_h + 12)


def _inks(img):
    return len({img.pixel(x, y) for x in range(img.width()) for y in range(img.height())})


def test_a_tile_says_what_is_on_and_one_without_a_guide_nothing(app, monkeypatch):  # noqa: F811
    host, d, m = _tv(monkeypatch)
    assert d.grid_size().height() == d.cell_h + d._now_room() > d.cell_h
    assert "Kvällsnytt" in d.words_for(ROWS[0], "live")
    assert _inks(_tile(d, m, 0)) > 3
    assert _inks(_tile(d, m, 1)) < _inks(_tile(d, m, 0))
    host.close()


def test_turned_off_the_tile_is_as_before(app, monkeypatch):  # noqa: F811
    g = Guide()
    host, d, m = _tv(monkeypatch, on="false", guide=g)
    assert d.grid_size().height() == d.cell_h and d._now_room() == 0
    assert "Kvällsnytt" not in d.words_for(ROWS[0], "live")
    _tile(d, m, 0)
    assert g.asked == []
    host.close()


def test_films_keep_their_tiles(app, monkeypatch):  # noqa: F811
    host, d, _m = _tv(monkeypatch, mode="vod")
    assert d.grid_size().height() == d.cell_h
    host.close()


def test_a_guide_not_in_memory_is_never_loaded_by_a_paint(app, monkeypatch):  # noqa: F811
    host, d, m = _tv(monkeypatch, guide=Guide(loaded=False))
    _tile(d, m, 0)              # the guide's own ensure_loaded fails the test
    host.close()


def test_homes_folder_says_it_and_keeps_the_source(app):  # noqa: F811
    from dopeiptv.ui.media_cards import Card
    from dopeiptv.ui.mitt_page import FolderItemsView, FolderPosterView
    from dopeiptv.ui.tv_place import NowNext
    logo = FolderItemsView.LOGO
    one = Card(key="a", title="One", line="Channel", rank=logo)
    many = Card(key="b", title="Two", line="Channel · Source", rank=logo)
    none = Card(key="c", title="Three", line="Channel", rank=logo)
    film = Card(key="d", title="Film", line="Film")
    t = time.time()
    v = FolderPosterView(None)
    v.set_items([one, many, none, film])
    assert v.line_of(one) == "Channel"              # nobody to ask yet
    v.now_for = lambda c: None if c.key == "c" else NowNext("News", t - 60, t + 60, "", 0.0)
    assert [v.line_of(c) for c in (one, many, none, film)] == \
        ["News", "News · Source", "Channel", "Film"]
    v.resize(900, 500)
    v.show()
    for _ in range(5):
        app.processEvents()
    v.viewport().grab()                             # paints with the bar
    from PyQt6.QtCore import Qt
    said = v.model_.data(v.model_.index(0, 0), Qt.ItemDataRole.AccessibleTextRole)
    assert "News" in said
    v.close()


def test_home_asks_the_source_in_use_alone_and_once_a_minute(monkeypatch):
    from dopeiptv.core import mitt
    from dopeiptv.ui import mw_mitt
    asked = []
    clock = [NOW]
    monkeypatch.setattr(time, "time", lambda: clock[0])

    class Win(mw_mitt._MittMixin):
        xmltv = SimpleNamespace(
            is_loaded=lambda: True,
            listings_for=lambda row, n: asked.append(row) or [
                {"title": "News", "start_timestamp": NOW - 60, "stop_timestamp": NOW + 600}])

        def _mitt_active(self):
            return "s1"

    w = Win.__new__(Win)

    def card(key, source, kind=mitt.CHANNEL):
        e = mitt.Entry.__new__(mitt.Entry)
        for k, v in (("kind", kind), ("source", source), ("row", {"n": key})):
            object.__setattr__(e, k, v)
        return SimpleNamespace(key=key, data=e)

    here, other = card("a", "s1"), card("b", "s2")
    assert w._mitt_folder_now(here).title == "News"
    assert w._mitt_folder_now(here).title == "News" and len(asked) == 1
    assert w._mitt_folder_now(other) is None and len(asked) == 1
    clock[0] += 60
    w._mitt_folder_now(here)
    assert len(asked) == 2
    w._mitt_grid_now = False
    assert w._mitt_folder_now(here) is None
