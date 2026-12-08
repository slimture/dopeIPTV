"""Home's favourite folder in its grid as bands of its kinds (#75): its
channels, stations and web streams first as TV's grid's square tiles, then
its films and series as posters - and a drag within a band said as the
same place in the folder's own list."""
from __future__ import annotations

import pytest

pytest.importorskip("PyQt6.QtWidgets")


@pytest.fixture(scope="module")
def app():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _folder():
    from dopeiptv.ui.media_cards import Card
    from dopeiptv.ui.mitt_page import FolderItemsView
    logo = FolderItemsView.LOGO
    cards = [Card(key="ch1", title="News", rank=logo), Card(key="ch2", title="Sport", rank=logo),
             Card(key="f1", title="Film one"), Card(key="f2", title="Film two"),
             Card(key="s1", title="A series"), Card(key="r1", title="Radio One", rank=logo)]
    return cards, ["chan", "chan", "film", "film", "series", "radio"]


def test_the_grid_puts_the_logos_first_as_square_tiles_and_the_rest_as_posters(app):
    from dopeiptv.ui import media_cards as mc
    from dopeiptv.ui.mitt_page import MittPage
    page = MittPage()
    page.resize(1000, 900)
    page.show()
    page.set_tab("folders")
    page.set_folder_layout("grid")
    cards, kinds = _folder()
    page.set_folder_items("Mine", "", cards, "", True, kinds)
    app.processEvents()
    assert [c.key for c in page.folder_logos.items()] == ["ch1", "ch2", "r1"]
    assert page.folder_logos.groups == ["chan", "chan", "radio"]
    assert [c.key for c in page.folder_posters.items()] == ["f1", "f2", "s1"]
    assert page.folder_posters.groups == ["film", "film", "series"]
    assert [c.key for c in page.folder_items.items()] == [c.key for c in cards]
    assert not page.folder_logos.isHidden() and not page.folder_posters.isHidden()
    assert page.folder_items.isHidden()
    # The logos' band above the posters', each card the band's own shape.
    assert page.folder_logos.geometry().bottom() < page.folder_posters.geometry().top()
    sq, po = page.folder_logos.metrics, page.folder_posters.metrics
    assert sq.picture_h == sq.card_w - 2 * mc.CARD_PAD, "a channel's tile is square"
    assert po.picture_h == round((po.card_w - 2 * mc.CARD_PAD) * 1.5), "a film a poster"
    # The size picked holds for both bands; TV's grid's tile at each step.
    page.set_folder_size("large")
    assert page.folder_logos.size == page.folder_posters.size == "large"
    from dopeiptv.core import view_size
    assert view_size.card_min("large", "square") == 170
    # A folder of channels alone: no posters' band; of films alone, no logos'.
    page.set_folder_items("Mine", "", cards[:2], "", True, kinds[:2])
    assert not page.folder_logos.isHidden() and page.folder_posters.isHidden()
    page.set_folder_items("Mine", "", cards[2:4], "", True, kinds[2:4])
    assert page.folder_logos.isHidden() and not page.folder_posters.isHidden()
    # As rows: one list of every kind, no bands.
    page.set_folder_items("Mine", "", cards, "", True, kinds)
    page.set_folder_layout("list")
    assert page.folder_logos.isHidden() and page.folder_posters.isHidden()
    assert not page.folder_items.isHidden()
    page.close()


def test_a_drop_in_a_band_is_the_same_place_in_the_folder_s_list(app):
    from dopeiptv.ui.mitt_page import MittPage
    page = MittPage()
    page.set_tab("folders")
    page.set_folder_layout("grid")
    cards, kinds = _folder()
    page.set_folder_items("Mine", "", cards, "", True, kinds)
    said: list = []
    page.folder_reorder.connect(lambda moved, at: said.append(([c.key for c in moved], at)))
    by = {c.key: c for c in cards}
    logos, posters = page.folder_logos, page.folder_posters
    # News after Sport: before the first film in the folder's list.
    logos.reordered.emit([by["ch1"]], 2)
    # Film two before Film one.
    posters.reordered.emit([by["f2"]], 0)
    # The series stays at the end of the films: after Film two.
    posters.reordered.emit([by["s1"]], 2)
    # The station at its own place - never "after Sport", which in the
    # folder's list is before the films and series.
    logos.reordered.emit([by["r1"]], 2)
    assert said == [(["ch1"], 2), (["f2"], 2), (["s1"], 4), (["r1"], 5)]
    page.close()
