"""The watch settings' sections, dependencies, links and compact layout."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys


_CHILD = r"""
import os
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QDialog
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.i18n import set_language, tr
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import source_retry
from dopeiptv.ui.main_window import MainWindow
from dopeiptv.ui.settings_ui import SettingsShell, ToggleSwitch

app = QApplication([])
set_language("sv")
s = QSettings(os.path.join(os.environ["HOME"], "watch.ini"), QSettings.Format.IniFormat)
initial = {"auto_reconnect_live": "true", source_retry.KEY: "true",
           "sub_mode": "off", "sub_lang": "swe", "sub_live": "true",
           "live_rewind_minutes": "0", "cache_secs": "30", "audio_lang": "eng"}
for key, value in initial.items():
    s.setValue(key, value)
win = MainWindow(DemoClient(), s, PlaylistStore(s))
started = []
win._start_playback = lambda *a, **k: started.append(True)
if win.player:
    win.player.play = lambda *a, **k: started.append(True)

def inspect(d):
    d.resize(800, 500)
    d.show()
    shell = d.findChild(SettingsShell)
    pages = {p.key: p for p in shell.pages}
    sections = {
        "playback": [
            ("setting_seek_step", "setting_stream_info", "set_upcoming_prompt",
             "setting_autoplay_preview", "setting_autoplay_next", "setting_skip_intro"),
            ("setting_auto_reconnect", "source_switch", "setting_network_buffer", "ytdlp_title"),
            ("setting_live_rewind",)],
        "audio": [
            ("setting_subtitles", "setting_sub_size", "whisper_model"),
            ("setting_audio_lang", "night_mode", "setting_channel_volume", "set_music_level"),
            ("setting_hwdec", "setting_aspect_ratio", "setting_deinterlace")],
        "recording": [
            ("rec_saved_in", "rec_mp4_setting", "rec_total_label"),
            ("rec_pad_before", "rec_pad_after"),
            ("dl_folder", "dl_cap")],
    }

    def row(page, label):
        hits = [r for c in page.cards for r, _ in c.rows
                if getattr(r, "label", None) is not None and r.label.text() == tr(label)]
        assert len(hits) == 1, (page.key, label)
        return hits[0]

    for key, tabs in sections.items():
        shell.show_page(key)
        page = pages[key]
        assert page.tabs.count() == 3
        assert all(row(page, label).isVisibleTo(page) for label in tabs[0])
        for section in (2, 3, 1):
            page.select_section(section)
            app.processEvents()
            app.processEvents()
            assert page.horizontalScrollBar().maximum() == 0, (key, section)
            for n, labels in enumerate(tabs, 1):
                for label in labels:
                    assert row(page, label).isVisibleTo(page) == (n == section), (key, section, label)
            if key == "audio" and section == 2:
                night = row(page, "night_mode")
                volume = row(page, "setting_channel_volume")
                card = next(c for c in page.cards if any(r is night for r, _ in c.rows))
                rows = [r for r, _ in card.rows]
                assert rows[rows.index(night) + 1] is volume
                assert volume.findChild(ToggleSwitch).isVisibleTo(page)

    # The Recordings menu links to a card with no labelled rows.
    assert shell.highlight("recording", -1, -1, tr("set_card_series"))
    assert pages["recording"].active_section() == 2
    assert shell.found_row().isVisibleTo(pages["recording"])
    assert shell.found_row().parentWidget().property("_title").text() == tr("set_card_series")

    # A matched dependent setting opens the correct section even when
    # hidden. Navigating here must leave the user's choices as they were.
    page = pages["playback"]
    reconnect = row(page, "setting_auto_reconnect")
    switch = row(page, "source_switch")
    assert reconnect.parentWidget() is switch.parentWidget()
    assert row(page, "setting_autoplay_next").parentWidget() is not row(page, "setting_seek_step").parentWidget()
    reconnect.findChild(ToggleSwitch).click()
    shell.search.setText(tr("source_switch"))
    assert reconnect.isVisibleTo(shell.results) and switch.isHidden()
    shell.search.clear()
    hit = next(r for r in shell.index() if r["page"] == "playback" and r["name"] == tr("source_switch"))
    assert shell.highlight("playback", hit["card"], hit["row"], hit["name"])
    assert shell.found_row() is reconnect and reconnect.isVisibleTo(page)
    reconnect.findChild(ToggleSwitch).click()
    assert switch.isVisibleTo(page) and switch.findChild(ToggleSwitch).isChecked()

    for name, target, label in (("set_card_rewind", "playback", "setting_live_rewind"),
                                ("tab_recording", "recording", "rec_pad_after")):
        shell.show_page("guide")
        row(pages["guide"], name).link.click()
        assert shell.stack.currentWidget() is pages[target]
        assert row(pages[target], label).isVisibleTo(pages[target])
    return 0

QDialog.exec = inspect
win.open_settings(at_page="playback")
assert all(s.value(k) == v for k, v in initial.items())
assert not started
print("WATCH_SECTIONS_OK", flush=True)
os._exit(0)
"""


def test_watch_sections_and_links(tmp_path):
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ, HOME=str(tmp_path), QT_QPA_PLATFORM="offscreen", PYTHONPATH=str(root) + os.pathsep + os.environ.get("PYTHONPATH", ""),
               XDG_CONFIG_HOME=str(tmp_path), XDG_CACHE_HOME=str(tmp_path),
               XDG_DATA_HOME=str(tmp_path), XDG_STATE_HOME=str(tmp_path))
    result = subprocess.run([sys.executable, "-c", _CHILD], cwd=root, env=env,
                            capture_output=True, text=True, timeout=100)
    assert result.returncode == 0 and "WATCH_SECTIONS_OK" in result.stdout, result.stderr[-2500:]
