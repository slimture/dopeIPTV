"""Navigation between real sections in the settings shell."""
from __future__ import annotations

import pytest

pytest.importorskip("PyQt6.QtWidgets")
from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtGui import QIcon  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication, QDialog, QPushButton, QVBoxLayout  # noqa: E402

from dopeiptv.ui.settings_ui import SettingsPage, SettingsShell  # noqa: E402


@pytest.fixture
def settings():
    app = QApplication.instance() or QApplication([])
    dialog = QDialog()
    shell = SettingsShell("Search", "None")
    QVBoxLayout(dialog).addWidget(shell)
    page = shell.add_page(SettingsPage("page", "Devices", "Pick a role"), QIcon())
    page.card().note("Status")
    page.card("Setup", section=1).row("Name", QPushButton("Edit"))
    advanced = page.card("Options", section=2)
    advanced.row("Custom port", QPushButton("Change"))
    page.sections(["Basic", "Files & ports"])
    page.apply_filter("")
    shell.show_page("page")
    shell.ready()
    dialog.show()
    app.processEvents()
    yield shell, page
    dialog.close()
    dialog.deleteLater()
    app.processEvents()


def test_enter_opens_matching_tab_without_triggering_the_control(settings):
    shell, page = settings
    status, basic, options = page.cards
    assert page.active_section() == 1 and status.isVisible() and basic.isVisible()
    assert not options.isVisible() and page.tabs.count() == 2
    assert page.section_title(2) == "Files & ports"
    target = options.findChild(QPushButton)
    clicks = []
    target.clicked.connect(lambda: clicks.append(True))
    shell.search.setFocus()
    shell.search.setText("files custom")
    assert shell.search_hits() == ["page"] and not page.tabs.isVisible()
    assert not basic.isVisible() and target.isVisible()
    QTest.keyClick(shell.search, Qt.Key.Key_Return)
    QApplication.processEvents()
    assert not shell.search.text() and page.tabs.isVisible()
    assert page.active_section() == 2 and target.hasFocus() and status.isVisible()
    assert not basic.isVisible() and not clicks
    assert shell.found_row() is options.rows[0][0]


def test_clear_search_preserves_tab_and_role_switch_preserves_query(settings):
    shell, page = settings
    status, basic, options = page.cards
    assert shell.follow_link(page.key, section=2)
    shell.search.setText("name")
    page.show_sections(False)
    assert page.active_section() == 0 and not page.tabs.isVisible()
    assert basic.isVisible() and not options.isVisible() and not status.isVisible()
    page.show_sections(True)
    assert not page.tabs.isVisible() and basic.isVisible() and not options.isVisible()
    shell.search.clear()
    assert page.active_section() == 2 and status.isVisible() and options.isVisible()
    assert not basic.isVisible()
    page.show_sections(False)
    assert page._subtitle.isVisible() and basic.isVisible() and options.isVisible()
    page.show_sections(True)
    assert not page._subtitle.isVisible() and page.active_section() == 2
    assert shell.follow_link(page.key, section=1)
    assert page.active_section() == 1 and not options.isVisible()


def test_the_picked_tab_is_as_tall_as_its_bar():
    """The keyboard's ring made the tab clicked 2 px taller than the bar,
    which cut its rounded corners off."""
    from dopeiptv.ui.settings_ui import settings_style
    from dopeiptv.ui.theme import build_style
    app = QApplication.instance() or QApplication([])
    before = app.styleSheet()
    app.setStyleSheet(build_style())
    dialog = QDialog()
    dialog.setStyleSheet(settings_style())
    page = SettingsPage("page", "Recording")
    QVBoxLayout(dialog).addWidget(page)
    tabs = page.sections(["Storage", "Scheduling", "Downloads"])
    try:
        dialog.show()
        dialog.activateWindow()
        app.processEvents()
        for i in range(3):
            QTest.mouseClick(tabs, Qt.MouseButton.LeftButton, pos=tabs.tabRect(i).center())
            app.processEvents()
            assert tabs.currentIndex() == i and tabs.hasFocus()
            assert tabs.height() == tabs.sizeHint().height() == tabs.tabRect(i).height()
    finally:
        dialog.close()
        dialog.deleteLater()
        app.setStyleSheet(before)
        app.processEvents()
