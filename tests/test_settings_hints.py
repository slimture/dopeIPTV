"""A row's explanation in Settings: a long one is its first sentence and
"More"; what a choice costs or gives away is never behind it."""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QLabel  # noqa: E402

from dopeiptv import i18n  # noqa: E402
from dopeiptv.ui import settings_ui as ui  # noqa: E402

LONG = ("Off lets the processor decode: it works everywhere. On - safe lets the graphics card do it "
        "and copies each picture back, which takes <b>less</b> work.")


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def english():
    i18n.set_language("en")
    yield
    i18n.set_language("en")


def _drawn(h: ui.Hint) -> str:
    return QLabel.text(h)


def test_a_long_one_folds_out_and_in_and_is_read_whole(app):
    h = ui.Hint(LONG)
    assert h.folds() and h.text() == LONG == h.accessibleName()
    assert "works everywhere." in _drawn(h) and "graphics" not in _drawn(h) and "More" in _drawn(h)
    h.linkActivated.emit("more")
    # Words from outside stay words: never markup.
    assert "graphics" in _drawn(h) and "&lt;b&gt;less" in _drawn(h) and "Less" in _drawn(h)
    h.linkActivated.emit("more")
    assert "graphics" not in _drawn(h)
    h.setText("Short <i>words</i>.")
    assert _drawn(h) == h.text() == "Short <i>words</i>." and not h.folds()
    from PyQt6.QtCore import Qt
    assert h.textFormat() == Qt.TextFormat.PlainText


def test_a_search_shows_what_it_finds_behind_more(app):
    page = ui.SettingsPage("audio", "Audio", "")
    card = page.card("Decoding")
    row = card.row("Hardware decoding", None, LONG)
    card.apply_filter("graphics", False)
    assert "graphics" in _drawn(row.hint_label)
    card.apply_filter("", False)
    assert "graphics" not in _drawn(row.hint_label)


@pytest.mark.parametrize("text", [
    "Kör ett eget kommando efter varje inspelning, t.ex. comskip eller ett eget skript som "
    "flyttar filen dit du vill ha den på din egen server i hemnätverket.",
    "Short first. And the rest is short too.",
])
def test_no_cut_inside_an_abbreviation_or_for_little(app, text):
    assert ui.first_words(text) == ""


@pytest.mark.parametrize("lang", list(i18n.LANGUAGES))
def test_what_a_choice_costs_is_never_behind_more(app, lang):
    i18n.set_language(lang)
    for key in ui.WHOLE:
        assert i18n.tr(key) != key and ui.first_words(i18n.tr(key)) == "", (lang, key)


@pytest.mark.parametrize("lang", ["sv", "de", "ja", "zh", "hi", "ur", "ru"])
def test_other_languages_fold_at_their_own_sentence(app, lang):
    i18n.set_language(lang)
    assert ui.first_words(i18n.tr("setting_deinterlace_hint")), lang
