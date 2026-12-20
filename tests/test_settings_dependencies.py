"""Dependent controls in the actual settings pages, including search and persistence."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

_CHILD = r"""
import os
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QComboBox, QDialog
from dopeiptv.core import rec_mp4
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.i18n import set_language, tr
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui.main_window import MainWindow
from dopeiptv.ui.settings_ui import SettingsShell, ToggleSwitch

app = QApplication([])
set_language("sv")
s = QSettings(os.path.join(os.environ["HOME"], "test.ini"), QSettings.Format.IniFormat)
initial = {"sub_mode": "off", "sub_lang": "swe", "sub_lang2": "jpn", "sub_live": "true",
           "live_rewind_minutes": "0", "live_rewind_space_gb": "17", rec_mp4.SETTING: "false"}
for key, value in initial.items():
    s.setValue(key, value)
win = MainWindow(DemoClient(), s, PlaylistStore(s))


def row(shell, key):
    return next(r for page in shell.pages for card in page.cards for r, _ in card.rows
                if getattr(r, "label", None) is not None and r.label.text() == tr(key))


def inspect(dialog):
    shell = dialog.findChild(SettingsShell)
    shell.build_all()
    main = row(shell, "setting_subtitles")
    mode = main.findChild(QComboBox)
    assert mode.currentData() == "off" and not main.hint_label.isHidden()
    assert mode.accessibleDescription() == main.hint_label.text()
    for page, target, switch in (
        ("audio", "setting_sub_lang", "setting_subtitles"),
        ("audio", "setting_sub_lang_fallback", "setting_subtitles"),
        ("audio", "setting_sub_live", "setting_subtitles"),
        ("audio", "setting_sub_second", "setting_subtitles"),
        ("playback", "setting_dvr_space", "setting_live_rewind"),
        ("recording", "rec_mp4_keep_subs", "rec_mp4_setting"),
    ):
        dependent, controller = row(shell, target), row(shell, switch)
        assert dependent.isHidden() and dependent.search_fallback is controller, target
        shell.search.setText(tr(target))
        assert page in shell.search_hits(), target
        assert dependent.isHidden() and controller.isVisibleTo(shell.results), target
        shell.search.clear()
        hit = next(item for item in shell.index() if item["name"] == tr(target) and item["page"] == page)
        assert shell.highlight(page, hit["card"], hit["row"], hit["name"])
        assert shell.found_row() is controller
    shell.search.setText("fallback subtitle language")
    assert main.isVisibleTo(shell.results)
    mode.setCurrentIndex(mode.findData("lang"))
    assert row(shell, "setting_sub_lang_fallback").isVisibleTo(shell.results)
    shell.search.clear()
    assert main.hint_label.isHidden()
    assert not row(shell, "setting_sub_live").isHidden()
    mode.setCurrentIndex(mode.findData("off"))
    assert row(shell, "setting_sub_live").isHidden()
    return 0


QDialog.exec = inspect
win.open_settings()
# The two unlisted values remain intact while their controls are hidden.
assert all(s.value(k) == v for k, v in initial.items())
assert not s.contains("_prepare_second_subtitle")


def edit(dialog):
    shell = dialog.findChild(SettingsShell)
    shell.show_page("audio")
    mode = row(shell, "setting_subtitles").findChild(QComboBox)
    mode.setCurrentIndex(mode.findData("auto"))
    fallback = row(shell, "setting_sub_lang_fallback").findChild(QComboBox)
    fallback.setCurrentIndex(fallback.findData("eng"))
    live = row(shell, "setting_sub_live").findChild(ToggleSwitch)
    live.click()
    second = row(shell, "setting_sub_second").findChild(ToggleSwitch)
    assert not second.isChecked()
    second.click()
    mode.setCurrentIndex(mode.findData("off"))
    assert not live.isChecked() and fallback.currentData() == "eng"
    return 0


QDialog.exec = edit
win.open_settings()
assert s.value("sub_mode") == "off" and s.value("sub_live") == "false"
assert s.value("sub_lang") == "swe" and s.value("sub_lang2") == "eng"
assert s.value("_prepare_second_subtitle") == "true"
print("DEPENDENCIES_OK", flush=True)
os._exit(0)
"""


def test_hidden_rows_and_rapid_toggle_preserve_preferences(tmp_path):
    env = dict(os.environ, HOME=str(tmp_path), XDG_CONFIG_HOME=str(tmp_path), QT_QPA_PLATFORM="offscreen")
    result = subprocess.run([sys.executable, "-c", _CHILD], cwd=Path(__file__).parents[1], env=env,
                            capture_output=True, text=True, timeout=120)
    assert "DEPENDENCIES_OK" in result.stdout, result.stdout[-2000:] + result.stderr[-3000:]
