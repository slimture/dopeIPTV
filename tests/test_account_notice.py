"""The prototype of the "your account seems to be playing on another device"
message: it stays inside the picture at every size, nothing in it lies on
anything else, its buttons say what was picked, and the app makes none."""
from __future__ import annotations

from pathlib import Path

import pytest
from PyQt6.QtCore import QRect, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QWidget

from dopeiptv.media.account_notice import CARD, STRIP, AccountNotice
from dopeiptv.ui.a11y import unnamed
from dopeiptv.ui.theme import apply_theme

app = QApplication.instance() or QApplication([])
apply_theme(theme="graphite")


@pytest.mark.parametrize("form", [CARD, STRIP])
@pytest.mark.parametrize("rtl", [False, True])
@pytest.mark.parametrize("size", [(320, 180), (478, 244), (1280, 720), (2560, 1440)])
def test_it_fits_the_picture_and_nothing_overlaps(form, rtl, size):
    host = QWidget()
    if rtl:
        host.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    host.resize(*size)
    note = AccountNotice(host, form)
    note.place(QRect(0, 0, *size))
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
    note = AccountNotice(host, form)
    note.place(host.rect())
    said = []
    note.go_on.connect(lambda: said.append("on"))
    note.stop.connect(lambda: said.append("stop"))
    host.show()
    note.show()
    QTest.mouseClick(note._on, Qt.MouseButton.LeftButton)
    QTest.mouseClick(note._stop, Qt.MouseButton.LeftButton)
    assert said == ["on", "stop"]


def test_the_app_makes_none_yet():
    root = Path(__file__).resolve().parent.parent / "dopeiptv"
    users = [p.name for p in root.rglob("*.py") if "account_notice import" in p.read_text(encoding="utf-8")]
    assert users == []
