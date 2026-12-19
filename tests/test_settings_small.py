"""Settings on a small screen, including a wide sidebar saved on a larger one."""

import os

import pytest

pytest.importorskip("PyQt6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtGui import QIcon  # noqa: E402
from PyQt6.QtWidgets import (  # noqa: E402
    QApplication, QComboBox, QLabel, QPushButton,
)

from dopeiptv.ui.settings_ui import SettingsPage, SettingsShell  # noqa: E402

app = QApplication.instance() or QApplication([])


def _settle():
    # Word-wrapped labels and scrollbars can each cause another layout pass.
    for _ in range(4):
        app.processEvents()


@pytest.mark.parametrize("rtl", [False, True])
def test_field_wraps_below_its_label_and_saved_sidebar_recovers(rtl):
    shell = SettingsShell("Search", "Nothing")
    shell.setLayoutDirection(Qt.LayoutDirection.RightToLeft if rtl
                             else Qt.LayoutDirection.LeftToRight)
    page = shell.add_page(SettingsPage("audio", "Audio"), QIcon())
    field = QComboBox()
    field.addItems(["One", "Two"])
    field.setMinimumWidth(300)
    badge = QLabel("Profilens egen")
    badge.setFixedWidth(110)
    note = QLabel("Status")
    row = page.card().row("Reservundertextspråk", field, badge=badge, below=note)
    saved = []
    shell.side_moved.connect(saved.append)
    shell.set_side_width(shell.SIDE_MAX)
    shell.resize(800, 500)
    shell.show_page("audio")
    shell.show()
    _settle()
    try:
        assert shell.stack.width() >= shell.PAGE_LEAST
        assert shell.side.width() == shell.side_width() < shell.SIDE_MAX
        assert page.horizontalScrollBar().maximum() == 0
        assert row.label.geometry().bottom() < field.y() < note.y()
        assert badge.geometry().bottom() < field.y()
        assert row.rect().contains(field.geometry())
        field.setCurrentIndex(1)
        shell.resize(1280, 620)
        _settle()
        assert shell.side_width() == shell.SIDE_MAX
        assert row.label.y() <= field.geometry().bottom()
        assert field.y() <= row.label.geometry().bottom()
        assert not row.label.geometry().intersects(field.geometry())
        shell.resize(680, 480)
        _settle()
        assert page.horizontalScrollBar().maximum() == 0
        assert row.label.geometry().bottom() < field.y() < note.y()
        assert field.currentIndex() == 1
        assert not saved  # only dragging writes a new preference
    finally:
        shell.close()


@pytest.mark.parametrize("rtl", [False, True])
def test_wrapped_actions_keep_their_search_terms_and_trailing_button(rtl):
    page = SettingsPage("playlists", "Playlists")
    page.setLayoutDirection(Qt.LayoutDirection.RightToLeft if rtl
                            else Qt.LayoutDirection.LeftToRight)
    card = page.card()
    add, edit, use = (QPushButton(text) for text in ("Add", "Edit", "Use"))
    for button in (add, edit, use):
        button.setFixedSize(180, 34)
    card.buttons(add, edit, trailing=use, search="Xtream")
    page.resize(550, 380)
    page.show()
    _settle()
    try:
        assert page.horizontalScrollBar().maximum() == 0
        assert add.y() == edit.y() < use.y()
        assert (add.x() > edit.x()) == rtl
        assert use.x() == (0 if rtl else use.parentWidget().width() - use.width())
        assert use.parentWidget().rect().contains(use.geometry())
        assert card.apply_filter("xtream use", False)
        page.resize(900, 380)
        _settle()
        assert add.y() == edit.y() == use.y()
        assert not edit.geometry().intersects(use.geometry())
    finally:
        page.close()
