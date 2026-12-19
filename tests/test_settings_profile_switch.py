"""A remote profile switch while the real Settings dialog is running."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import traceback

import pytest

pytest.importorskip("PyQt6.QtWidgets")


def _check():
    from PyQt6.QtCore import QSettings, QTimer
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QAbstractButton, QApplication, QComboBox, QDialog

    from dopeiptv.core import optional_tools, profiles
    from dopeiptv.core.stores import PlaylistStore
    from dopeiptv.i18n import tr
    from dopeiptv.providers.client import DemoClient
    from dopeiptv.ui.main_window import MainWindow
    from dopeiptv.ui.settings_ui import ColorDot, SettingsShell, ThemeTile, ToggleSwitch

    app = QApplication([])
    settings = profiles.ProfileSettings(sys.argv[1], QSettings.Format.IniFormat)
    registry = profiles.start(settings, [], "A")
    first, second = profiles.active_id(), registry.add("B").id
    a, b = profiles.pinned(settings, first), profiles.pinned(settings, second)
    a.setValue("audio_lang", "swe")
    b.setValue("audio_lang", "fre")
    b.setValue("theme", "nord")
    b.setValue("accent", "green")
    b.setValue("theme_follow_system", "false")
    store = PlaylistStore(settings)
    win = MainWindow(DemoClient(), settings, store)

    def visit(step, page):
        errors = []

        def inside():
            dialog = app.activeModalWidget()
            try:
                step(dialog, dialog.findChild(SettingsShell))
            except BaseException:
                errors.append(traceback.format_exc())
            finally:
                if dialog is not None and dialog.isVisible():
                    dialog.reject()

        QTimer.singleShot(20, inside)
        win.open_settings(at_page=page)
        assert not errors, errors
        assert win._settings_before_profile_switch is None

    def audio(dialog):
        return next(box for box in dialog.findChildren(QComboBox)
                    if box.accessibleName() == tr("setting_audio_lang"))

    def switch(dialog, shell):
        win._profiles_changed()
        assert not win.switch_profile("missing")
        assert win.switch_profile(first) and dialog.isVisible()
        # A PIN question or an editor on top of Settings must finish first.
        editor = QDialog(dialog)
        editor.setModal(True)
        editor.show()
        with pytest.raises(ValueError, match="Settings"):
            win._profile_switch_remote({"id": second})
        assert editor.isVisible() and profiles.active_id() == first
        editor.reject()
        shell.show_page("appearance")
        old_theme = next(t for t in dialog.findChildren(ThemeTile) if t.key == "light")
        old_accent = next(t for t in dialog.findChildren(ColorDot) if t.key == "red")
        follow = next(t for t in dialog.findChildren(ToggleSwitch)
                      if t.accessibleName() == tr("setting_follow_system"))
        sport = next(t for t in dialog.findChildren(QAbstractButton)
                     if t.property("optionalTool") == "sport")
        shell.show_page("audio")
        box = audio(dialog)
        assert box.currentData() == "swe"
        box.setCurrentIndex(box.findData("eng"))
        # Switch before the normal 350 ms Settings timer can fire.
        assert a.value("audio_lang") == "swe"
        win._settings_index = [{"name": "A"}]
        assert win._profile_switch_remote({"id": second})["ok"]
        assert dialog.isHidden() and profiles.active_id() == second
        assert a.value("audio_lang") == "eng"
        # The old widgets are retained for late Qt events.
        old_theme.click()
        old_accent.click()
        follow.click()
        sport.click()
        box.setCurrentIndex(box.findData("ger"))

    visit(switch, "audio")
    QTest.qWait(450)
    assert win._settings_index is None
    assert a.value("audio_lang") == "eng" and b.value("audio_lang") == "fre"
    assert (b.value("theme"), b.value("accent")) == ("nord", "green")
    assert b.value("theme_follow_system") == "false" and optional_tools.enabled(b, "sport")

    def reopened(dialog, shell):
        box = audio(dialog)
        assert box.currentData() == "fre"
        box.setCurrentIndex(box.findData("ger"))
        shell.show_page("appearance")
        next(t for t in dialog.findChildren(ColorDot) if t.key == "red").click()

    visit(reopened, "audio")
    assert b.value("audio_lang") == "ger" and b.value("accent") == "red"
    assert a.value("audio_lang") == "eng"

    # Leaving a source editor normally saves it and may reconnect. Never
    # force that transition on behalf of a remote requesting a switch.
    server = "http://example.invalid/list.m3u"
    source = store.add({"name": "Local", "kind": "m3u", "server": server})
    reconnects = []
    win.switch_playlist = lambda *a, **k: reconnects.append(a)
    win._settings_source = source["id"]

    def editing(dialog, shell):
        field = shell.sub.server
        field.setText(server + "2")
        assert not win.switch_profile(first)
        assert dialog.isVisible() and profiles.active_id() == second
        assert store.get(source["id"])["server"] == server
        field.setText(server)
        picker = shell.sub.guide_file
        picker.path = str(Path(sys.argv[1]).with_name("pending.xml"))
        assert not win.switch_profile(first) and dialog.isVisible()
        picker.path = ""
        assert win.switch_profile(first) and dialog.isHidden()

    visit(editing, "playlists")
    assert not reconnects and profiles.active_id() == first
    print("SETTINGS_SWITCH_OK", flush=True)
    os._exit(0)


def test_settings_during_remote_switch(tmp_path):
    # Isolate the application's GL widget and profile registry.
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", HOME=str(tmp_path),
               XDG_CONFIG_HOME=str(tmp_path), XDG_CACHE_HOME=str(tmp_path), XDG_DATA_HOME=str(tmp_path))
    result = subprocess.run(
        [sys.executable, "-c", "from tests.test_settings_profile_switch import _check; _check()",
         str(tmp_path / "settings.ini")],
        cwd=Path(__file__).resolve().parents[1], env=env, capture_output=True, text=True, timeout=120)
    assert "SETTINGS_SWITCH_OK" in result.stdout, result.stdout[-2000:] + result.stderr[-3000:]
