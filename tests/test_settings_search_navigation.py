"""Settings links, aliases and command targets in an isolated offline window."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys


_CHILD = r"""
import os
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QDialog
from dopeiptv import i18n
from dopeiptv.core.palette_match import Index
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.i18n import tr
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui.main_window import MainWindow
from dopeiptv.ui.settings_ui import SettingsShell

app = QApplication([])
s = QSettings(os.path.join(os.environ["HOME"], "s.ini"), QSettings.Format.IniFormat)
s.setValue("nerd_enabled", "true")
s.setValue("sub_mode", "off")
i18n.set_language("sv")
w = MainWindow(DemoClient(), s, PlaylistStore(s))

def check(d):
    shell = d.findChild(SettingsShell)
    pages = {p.key: p for p in shell.pages}
    visits = []
    d.show()
    app.processEvents()
    shell.search.setText("Xtream")
    assert "playlists" in shell.search_hits()
    pages["playlists"].on_visit = lambda: visits.append("playlists")
    index = shell.index()
    lookup = Index(r["text"] for r in index)
    for query, key, label in [
        ("M3U", "playlists", "sources_connect"),
        ("Xtream", "playlists", "sources_connect"),
        ("barnlas", "parental", "set_card_pin"),
        ("parental controls", "parental", "set_card_pin"),
        ("GPU", "audio", "setting_hwdec"),
        ("hardvaruacceleration", "audio", "setting_hwdec"),
        ("hardware acceleration", "audio", "setting_hwdec"),
        ("textning", "audio", "setting_subtitles"),
        ("closed captions", "audio", "setting_subtitles"),
        ("subs", "audio", "setting_subtitles"),
        ("buffring", "playback", "setting_network_buffer"),
        ("buffering", "playback", "setting_network_buffer"),
        ("timeshift", "playback", "setting_live_rewind"),
        ("flera kanaler", "multiview", "mv_set_cells"),
    ]:
        shell.search.setText(query)
        assert key in shell.search_hits(), (query, shell.search_hits())
        entry = next((index[i] for i in lookup.search(query, len(index))
                      if index[i]["page"] == key and index[i]["name"] == tr(label)), None)
        assert entry is not None, (query, key, tr(label))
        row = pages[key].cards[entry["card"]].rows[entry["row"]][0]
        assert row.isVisibleTo(shell.results), (query, key)
    # The sidebar jumps within results. Deliberate links leave results.
    shell.search.setText("M3U")
    shell.show_page("playlists")
    assert shell.search.text() == "M3U" and shell.stack.currentWidget() is shell.results
    assert not visits
    for page, query, target in [
        ("audio", tr("set_link_picture", n=5), "nerd_player"),
        ("appearance", tr("card_popular"), "metadata"),
        ("privacy", tr("sync_title"), "sync"),
    ]:
        shell.search.setText(query)
        row = next(r for card in pages[page].cards for r, _ in card.rows
                   if getattr(r, "link", None) is not None and r.label.text() == query)
        assert row.isVisibleTo(shell.results)
        row.link.click()
        app.processEvents()
        assert shell.stack.currentWidget() is pages[target], (query, shell.current_key())
        assert not shell.search.text() and shell.return_key() == target
    assert not visits
    # Opening an item when its dependent row is hidden highlights the
    # control that unlocks it. Nothing changes until the person acts.
    shell.search.setText("GPU")
    r = next(r for r in index if r["page"] == "audio" and r["name"] == tr("setting_sub_lang_fallback"))
    assert shell.highlight("audio", r["card"], r["row"], r["name"])
    assert shell.found_row().label.text() == tr("setting_subtitles")
    assert shell.found_row().isVisibleTo(pages["audio"])
    assert s.value("sub_mode") == "off"
    shell.set_group_enabled("nerd", False)
    shell.search.setText("GPU")
    assert not shell.follow_link("nerd_player")
    assert not shell.follow_link("missing")
    assert shell.search.text() == "GPU" and "nerd_player" not in shell.search_hits()
    assert not visits
    d.hide()
    return 0

QDialog.exec = check
w.open_settings()
print("SEARCH_LINKS_OK", flush=True)
os._exit(0)
"""


def test_search_aliases_navigation_and_hidden_rows(tmp_path):
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ, HOME=str(tmp_path), QT_QPA_PLATFORM="offscreen", PYTHONPATH=str(root) + os.pathsep + os.environ.get("PYTHONPATH", ""))
    result = subprocess.run([sys.executable, "-c", _CHILD], cwd=root, env=env,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0 and "SEARCH_LINKS_OK" in result.stdout, result.stderr[-2500:]


def test_aliases_keep_english_and_technical_terms_in_every_language():
    from dopeiptv import i18n
    from dopeiptv.core.palette_match import words
    from dopeiptv.ui.settings_ui import _row_terms, all_found, findable

    before = i18n.current_language()
    try:
        for language in i18n.LANGUAGES:
            i18n.set_language(language)
            terms = _row_terms("audio", i18n.tr("setting_hwdec"))
            text = findable(*terms)
            assert all_found(words("GPU hwdec hardware acceleration"), text), language
            assert all_found(words(i18n.tr("set_terms_hwdec")), text), language
    finally:
        i18n.set_language(before)
