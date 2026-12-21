"""The "your account seems to be playing on another device" message itself
(media/account_notice.py): it stays inside the picture at every size and in
every language, nothing in it lies on anything else, and its buttons - or a
remote's keys - say what was picked. When it comes: test_account_use.py,
test_account_use_window.py, test_account_real.py."""
from __future__ import annotations

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QWidget

from dopeiptv.i18n import LANGUAGES, set_language, tr
from dopeiptv.media.account_notice import CARD, STRIP, AccountNotice
from dopeiptv.ui.a11y import unnamed
from dopeiptv.ui.theme import apply_theme

app = QApplication.instance() or QApplication([])
apply_theme(theme="graphite")


def made(host, form):
    note = AccountNotice(host, form, tr("acct_title"), tr("acct_body_one"))
    note.place(host.rect())
    return note


@pytest.mark.parametrize("form", [CARD, STRIP])
@pytest.mark.parametrize("rtl", [False, True])
@pytest.mark.parametrize("size", [(320, 180), (478, 244), (1280, 720), (2560, 1440)])
def test_it_fits_the_picture_and_nothing_overlaps(form, rtl, size):
    host = QWidget()
    if rtl:
        host.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    host.resize(*size)
    note = made(host, form)
    assert host.rect().contains(note.geometry())
    parts = [r for r in (note._mark.toAlignedRect(), note._title, note._body,
                         note._on.geometry(), note._stop.geometry()) if not r.isEmpty()]
    for i, a in enumerate(parts):
        assert note.rect().contains(a)
        assert not any(a.intersects(b) for b in parts[i + 1:])
    assert not unnamed(note)


@pytest.mark.parametrize("form", [CARD, STRIP])
def test_a_click_says_which_way(form):
    host = QWidget()
    host.resize(1280, 720)
    note = made(host, form)
    said = []
    note.go_on.connect(lambda: said.append("on"))
    note.stop.connect(lambda: said.append("stop"))
    host.show()
    note.show()
    QTest.mouseClick(note._on, Qt.MouseButton.LeftButton)
    QTest.mouseClick(note._stop, Qt.MouseButton.LeftButton)
    assert said == ["on", "stop"]


def test_the_remotes_arrows_ok_and_back():
    host = QWidget()
    host.resize(1280, 720)
    said = []
    for form, taken in ((CARD, True), (STRIP, False)):
        note = made(host, form)
        note.go_on.connect(lambda: said.append("on"))
        note.stop.connect(lambda: said.append("stop"))
        note.choose()
        assert note.tv_action("ok") and note.tv_action("right") and note.tv_action("ok")
        assert note.tv_action("back")
        assert said == ["on", "stop", "on"]
        said.clear()
        assert note.tv_action("up") is taken        # over a picture it changes the channel
        assert not note.tv_action("digit_1")


@pytest.mark.parametrize("lang", sorted(LANGUAGES))
def test_every_language_has_room_and_no_word_is_cut_off_the_buttons(lang):
    set_language(lang)
    try:
        for size in ((320, 180), (478, 244), (1280, 720)):
            for form in (CARD, STRIP):
                host = QWidget()
                host.resize(*size)
                note = made(host, form)
                assert host.rect().contains(note.geometry())
                for b in (note._on, note._stop):
                    if not b.geometry().isEmpty() and b.text():
                        assert note.rect().contains(b.geometry())
                        assert b.fontMetrics().horizontalAdvance(b.text()) <= b.width()
    finally:
        set_language("en")
