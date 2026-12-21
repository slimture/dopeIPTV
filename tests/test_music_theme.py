"""A new theme reaches Music: the ground under its covers took the colour of
the theme the place was made in and kept it - grey under a teal theme's
albums - because the theme's change restyled every place but Music."""
from __future__ import annotations

import os

import pytest
from PyQt6.QtGui import QColor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(scope="module")
def app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    a = QApplication.instance() or QApplication([])
    from dopeiptv.ui import theme as th
    th.apply_theme(theme="graphite")
    return a


def _let_go(place):
    from PyQt6.QtCore import QEvent
    from PyQt6.QtWidgets import QApplication
    place.close()
    place.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_a_new_theme_paints_musics_ground_in_its_colour(app, monkeypatch):
    from dopeiptv.ui import mw_music, theme
    from dopeiptv.ui.music_place import MusicPlace

    window = mw_music._MusicMixin()
    window._mu_page = MusicPlace(None)
    view = window._mu_page.view
    before = theme.P["bg"]
    new = "#062a33" if before.lower() != "#062a33" else "#1f2128"
    monkeypatch.setitem(theme.P, "bg", new)
    assert view.viewport().palette().color(view.viewport().backgroundRole()) == QColor(before)
    window._mu_restyle()
    assert view.viewport().palette().color(view.viewport().backgroundRole()) == QColor(new)
    assert new in view.styleSheet()
    _let_go(window._mu_page)


def test_both_ways_a_theme_or_language_changes_restyle_music():
    with open(os.path.join(ROOT, "dopeiptv", "ui", "mw_settings.py"), encoding="utf-8") as fh:
        src = fh.read()
    assert src.count("self._mu_restyle()") == 2
    assert src.count("self._place_radio_restyle()") == 2


def test_no_page_yet_is_nothing_to_restyle():
    from dopeiptv.ui import mw_music
    window = mw_music._MusicMixin()
    window._mu_page = None
    window._mu_restyle()
