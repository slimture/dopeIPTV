"""The live source switch in the desktop Playback settings is opt-in per profile."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys


_CHILD = r"""
import os
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QDialog
from dopeiptv.core import profiles
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.i18n import set_language, tr
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import source_retry
from dopeiptv.ui.main_window import MainWindow
from dopeiptv.ui.settings_ui import SettingsShell, ToggleSwitch

app = QApplication([])
set_language("sv")
settings = profiles.ProfileSettings(os.path.join(os.environ["HOME"], "user.ini"),
                                    QSettings.Format.IniFormat)
registry = profiles.start(settings, [], "A")
first, second = profiles.active_id(), registry.add("B").id
a, b = profiles.pinned(settings, first), profiles.pinned(settings, second)
win = MainWindow(DemoClient(), settings, PlaylistStore(settings))
starts = []
win._start_playback = lambda *a, **k: starts.append("start")
win.player.play = lambda *a, **k: starts.append("play")

def visit(expected, *, toggle=False, search=False):
    seen = []

    def inspect(dialog):
        shell = dialog.findChild(SettingsShell)
        shell.show_page("playback")
        page = next(p for p in shell.pages if p.key == "playback")
        page.select_section(2)  # Streaming
        card, index, row = next(
            (c, i, r) for c in page.cards for i, (r, _) in enumerate(c.rows)
            if getattr(r, "label", None) is not None and r.label.text() == tr("source_switch"))
        main = card.rows[index-1][0]
        assert index > 0 and main.label.text() == tr("setting_auto_reconnect")
        reconnect = main.findChild(ToggleSwitch)
        switch = row.findChild(ToggleSwitch)
        assert reconnect.isChecked() and row.isVisibleTo(page)
        assert switch.accessibleName() == tr("source_switch")
        assert switch.isChecked() == source_retry.configured(win) == expected
        if search:
            for query in (tr("source_switch"), "switch source"):
                shell.search.setText(query)
                assert "playback" in shell.search_hits() and row.isVisibleTo(shell.results)
                shell.search.clear()
            # With automatic reconnect off, search points to its control.
            reconnect.click()
            shell.search.setText(tr("source_switch"))
            assert row.isHidden() and main.isVisibleTo(shell.results)
            reconnect.click()
            assert row.isVisibleTo(shell.results) and switch.isChecked() == expected
            shell.search.clear()
        if toggle:
            switch.click()
            assert switch.isChecked() != expected
        seen.append(True)
        return 0

    QDialog.exec = inspect
    win.open_settings(at_page="playback")
    assert seen == [True]
    assert source_retry.configured(win) == (expected != toggle)

visit(False, search=True)
assert a.value(source_retry.KEY) is None
visit(False, toggle=True)
assert a.value(source_retry.KEY) == "true" and b.value(source_retry.KEY) is None
assert win.switch_profile(second)
visit(False, toggle=True)
assert win.switch_profile(first)
visit(True, toggle=True, search=True)
assert a.value(source_retry.KEY) == "false" and b.value(source_retry.KEY) == "true"
visit(False)
assert win.switch_profile(second)
visit(True)
# Nerd's failover turned on while it had a switch of its own: the one switch
# stands on and nothing is written - it goes on as it did - until it is
# turned off here, which ends both.
from dopeiptv.core import nerd
assert win.switch_profile(first)
a.remove(source_retry.KEY)
settings.setValue("nerd_enabled", "true")
settings.setValue("nerd_failover", "true")
nerd.install(settings)
assert source_retry.shown_on(win) and win._failover_on() and not source_retry.configured(win)

def look(press):
    def inspect(dialog):
        shell = dialog.findChild(SettingsShell)
        shell.show_page("playback")
        page = next(p for p in shell.pages if p.key == "playback")
        switch = next(s for s in page.findChildren(ToggleSwitch)
                      if s.accessibleName() == tr("source_switch"))
        assert switch.isChecked()
        if press:
            switch.click()
        return 0
    QDialog.exec = inspect
    win.open_settings(at_page="playback")

look(False)
assert a.value(source_retry.KEY) is None and win._failover_on()
look(True)
assert a.value(source_retry.KEY) == "false" and not win._failover_on()
assert not source_retry.shown_on(win)
app.processEvents()
assert not starts, starts
print("SWITCH_SETTINGS_OK", flush=True)
os._exit(0)
"""


def test_source_switch_setting_search_and_profile_isolation(tmp_path):
    env = dict(os.environ, HOME=str(tmp_path), QT_QPA_PLATFORM="offscreen",
               XDG_CONFIG_HOME=str(tmp_path), XDG_CACHE_HOME=str(tmp_path),
               XDG_DATA_HOME=str(tmp_path), XDG_STATE_HOME=str(tmp_path))
    result = subprocess.run([sys.executable, "-c", _CHILD], cwd=Path(__file__).resolve().parents[1],
                            env=env, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0 and "SWITCH_SETTINGS_OK" in result.stdout, result.stderr[-3000:]
