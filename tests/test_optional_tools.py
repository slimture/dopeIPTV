"""Visibility of optional tools in a profile and in the Settings window."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import pytest

pytest.importorskip("PyQt6.QtWidgets")
from PyQt6.QtCore import QSettings  # noqa: E402

from dopeiptv.core import optional_tools, profiles  # noqa: E402


def test_tool_visibility_survives_reopening_for_only_its_profile(tmp_path):
    path = str(tmp_path / "profiles.ini")
    raw = QSettings(path, QSettings.Format.IniFormat)
    first = profiles.PinnedSettings(raw, "one")
    second = profiles.PinnedSettings(raw, "two")
    for name in optional_tools.NAMES:
        assert optional_tools.enabled(first, name)
        optional_tools.set_enabled(first, name, False)
        assert optional_tools.enabled(second, name)
    optional_tools.set_enabled(second, "tips", False)
    raw.sync()

    reopened = QSettings(path, QSettings.Format.IniFormat)
    first = profiles.PinnedSettings(reopened, "one")
    second = profiles.PinnedSettings(reopened, "two")
    for name in optional_tools.NAMES:
        assert not optional_tools.enabled(first, name)
        optional_tools.set_enabled(first, name, True)
        assert optional_tools.enabled(first, name)
        assert optional_tools.enabled(second, name) == (name != "tips")
        assert not reopened.contains(optional_tools.PREFIX + name)


def test_unrecognised_tool_or_invalid_switch_does_not_write(tmp_path):
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    assert not optional_tools.enabled(settings, "unknown")
    with pytest.raises(ValueError):
        optional_tools.set_enabled(settings, "unknown", True)
    with pytest.raises(ValueError):
        optional_tools.set_enabled(settings, "sport", "false")
    assert not settings.allKeys()


def _check_settings_dialog():
    """Run in a child process because the real main window owns a GL widget."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QAbstractButton, QApplication, QDialog, QLabel

    from dopeiptv.core import sport_watch
    from dopeiptv.core.stores import PlaylistStore
    from dopeiptv.i18n import set_language, tr
    from dopeiptv.providers.client import DemoClient
    from dopeiptv.ui.main_window import MainWindow
    from dopeiptv.ui.settings_appearance import APP_ICON, COLORS, SIDEBAR, TOOLS
    from dopeiptv.ui.settings_ui import IconTile, SettingsShell, ThemeTile

    app = QApplication([])
    set_language("sv")
    settings = profiles.ProfileSettings(sys.argv[1], QSettings.Format.IniFormat)
    registry = profiles.start(settings, [], "A")
    other = profiles.PinnedSettings(settings, registry.add("B").id)
    optional_tools.set_enabled(other, "folders", False)
    saved = sport_watch.Preferences((sport_watch.Watch("Team A"),), spoilers=True)
    assert sport_watch.save(settings, saved)
    preset = {"language": "sv", "audio_lang": "swe", "sub_mode": "off",
              "view_density": "large", "sort_order": "alpha_desc"}
    for key, value in preset.items():
        settings.setValue(key, value)
    window = MainWindow(DemoClient(), settings, PlaylistStore(settings))

    def visit(dialog):
        shell = dialog.findChild(SettingsShell)
        dialog.resize(680, 420)
        dialog.show()
        shell.show_page("appearance")
        page = shell.stack.currentWidget()
        tabs = page.tabs
        assert [tabs.tabText(i) for i in range(tabs.count())] == [
            tr("appearance_colors"), tr("set_card_lists"), tr("appearance_sidebar"),
            tr("appearance_tools"), tr("set_card_app_icon")]
        assert tabs.accessibleName() == page.title
        reset = next(b for b in dialog.findChildren(QAbstractButton) if b.text() == tr("tools_restore"))
        scope = next(t for t in dialog.findChildren(QLabel) if t.text() == tr("tools_profile"))
        count = dialog.findChild(QLabel, "ToolsCount")
        # A regular visit shows a single section. Keyboard navigation must
        # reach both ends of a scrolling tab bar and keep the footer in sync.
        if before:
            assert page.active_section() == COLORS
            assert {c.section for c in page.cards if c.isVisible()} == {COLORS}
        page.select_section(SIDEBAR)
        tabs.setFocus()
        QTest.keyClick(tabs, Qt.Key.Key_Right)
        app.processEvents()
        assert page.active_section() == TOOLS and count.isVisible()
        assert reset.isVisible() and scope.isVisible()
        assert not page.horizontalScrollBar().maximum()
        assert dialog.rect().contains(reset.mapTo(dialog, reset.rect().center()))
        QTest.keyClick(tabs, Qt.Key.Key_Right)
        app.processEvents()
        assert page.active_section() == APP_ICON and not count.isVisible()
        assert any(t.isVisible() for t in page.findChildren(IconTile))
        assert not reset.isVisible() and not scope.isVisible()
        assert not page.horizontalScrollBar().maximum()
        QTest.keyClick(tabs, Qt.Key.Key_Left)
        assert page.active_section() == TOOLS and reset.isVisible() and scope.isVisible()
        for _ in range(TOOLS - COLORS):
            QTest.keyClick(tabs, Qt.Key.Key_Left)
        app.processEvents()
        assert page.active_section() == COLORS and not count.isVisible()
        assert any(t.isVisible() for t in page.findChildren(ThemeTile))
        assert not any(t.isVisible() for t in page.findChildren(IconTile))
        assert not page.horizontalScrollBar().maximum()
        page.select_section(SIDEBAR)
        shell.search.setText(tr("optional_tools"))
        app.processEvents()
        assert not tabs.isVisible()
        buttons = {b.property("optionalTool"): b for b in dialog.findChildren(QAbstractButton)
                   if b.property("optionalTool") and b.isVisible()}
        assert set(buttons) == set(optional_tools.NAMES)
        assert all(b.isChecked() == before for b in buttons.values())
        # Clearing a global search restores our tab. A palette hit switches tabs.
        shell.search.clear()
        assert tabs.isVisible() and page.active_section() == SIDEBAR and not buttons["sport"].isVisible()
        entry = next(r for r in shell.index() if r["page"] == "appearance"
                     and r["name"] == tr("genre_sport"))
        assert shell.highlight("appearance", entry["card"], entry["row"], entry["name"])
        assert page.active_section() == TOOLS and buttons["sport"].isVisible()
        assert reset.isVisible() and scope.isVisible() and reset.isEnabled() != before
        if before:
            from types import SimpleNamespace
            from dopeiptv.ui import message_box
            # Disable and re-enable within a single event loop turn.
            multi = window._multiview_win = SimpleNamespace(_automatic_sync=object())
            buttons["multiview"].click()
            buttons["multiview"].click()
            assert multi._automatic_sync is None
            window._multiview_win = None
            buttons["sport"].click()
            buttons["tips"].click()
            assert count.text() == tr("tools_visible", n=6, total=8)
            assert sport_watch.save(settings, sport_watch.Preferences((
                sport_watch.Watch("Team A", record=True),)))
            confirm = message_box.confirm
            try:
                message_box.confirm = lambda *a, **kw: False
                reset.click()
                assert not buttons["sport"].isChecked() and not buttons["tips"].isChecked()
                message_box.confirm = lambda *a, **kw: True
                reset.click()
            finally:
                message_box.confirm = confirm
            assert not reset.isEnabled() and all(b.isChecked() for b in buttons.values())
            assert sport_watch.load(settings).watches[0].record
            assert sport_watch.save(settings, saved)
            assert not optional_tools.enabled(other, "folders")
        # A tool can also be found by its own name, even after it was hidden.
        sport = buttons["sport"]
        shell.search.setText("zzzz-no-such-tool")
        app.processEvents()
        assert not sport.isVisible() and not reset.isVisible() and not scope.isVisible()
        shell.search.setText(sport.text())
        app.processEvents()
        assert shell.search_hits() and sport.isVisible()
        assert not reset.isVisible() and not scope.isVisible()
        assert any(label.isVisible() and label.text() == tr("optional_tools_hint")
                   for label in dialog.findChildren(QLabel))
        assert any(item["page"] == "appearance" and item["name"] == tr("optional_tools")
                   for item in shell.index())
        sport.click()
        assert sport.isChecked() != before
        # A scan may reply in the very next event. No timer should have
        # to run before it sees that the profile opted out.
        assert optional_tools.enabled(settings, "sport") != before
        assert all(optional_tools.enabled(settings, name) == before
                   for name in buttons if name != "sport")
        shell.search.setText(tr("optional_tools"))
        for name, button in buttons.items():
            if name != "sport":
                button.click()
        # A retained dialog cannot write these settings after a remote
        # profile switch, even when the profile returns to its old id.
        window._profile_gen += 1
        sport.click()
        assert optional_tools.enabled(settings, "sport") != before
        dialog.accept()
        return 1

    QDialog.exec = visit
    for before in (True, False):
        window.open_settings()
        assert all(optional_tools.enabled(settings, name) != before for name in optional_tools.NAMES)
        assert all(optional_tools.enabled(other, name) == (name != "folders")
                   for name in optional_tools.NAMES)
        assert sport_watch.load(settings) == saved
        assert {k: settings.value(k) for k in preset} == preset
    print("OPTIONAL_TOOLS_OK", flush=True)
    os._exit(0)


def test_search_toggle_and_reopen_settings_without_losing_other_preferences(tmp_path):
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", HOME=str(tmp_path),
               XDG_CONFIG_HOME=str(tmp_path), XDG_CACHE_HOME=str(tmp_path), XDG_DATA_HOME=str(tmp_path))
    result = subprocess.run(
        [sys.executable, "-c", "from tests.test_optional_tools import _check_settings_dialog; "
         "_check_settings_dialog()", str(tmp_path / "settings.ini")],
        cwd=Path(__file__).resolve().parents[1], env=env, capture_output=True, text=True, timeout=120)
    assert "OPTIONAL_TOOLS_OK" in result.stdout, result.stdout[-2000:] + result.stderr[-3000:]
