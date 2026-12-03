"""Home's sidebar leads into Home's page (ui/mw_mitt.py, ``_mitt_left_follow``):
a row picked on the left - with the mouse or the keyboard - shows what it
stands for on the page, never the old list in its place, where the overview
never came back but by Home picked again: All the Overview; Channels,
Movies, Series the favourites of that kind among the folders; a folder that
folder, its kind's chip lit. What is picked on the page lights its row on
the left. A row the page does not show (Watched on Trakt) is its list, and a
row picked after it brings the page back. A locked folder asks for the PIN
once; refused, the page stays as it was."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""
import os, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6 import sip
from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QListWidgetItem

_tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, _tmp)

from dopeiptv.core.stores import PlaylistStore
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import main_window as mw_mod
from dopeiptv.ui.main_window import MainWindow
from dopeiptv.ui.mw_mitt import LOOSE

app = QApplication.instance() or QApplication([])
settings = QSettings(os.path.join(_tmp, "s.ini"), QSettings.Format.IniFormat)
store = PlaylistStore(settings)
store.add({"id": "pa", "name": "Pirat", "kind": "xtream", "server": "http://pa.invalid",
           "username": "u", "password": "p", "epg_url": "", "refresh": "never"})
store.set_active("pa")
mw_mod.launch_player = lambda *a, **k: None                  # never a real mpv
w = MainWindow(DemoClient(), settings, store)
w.cover.resolver = None

def idle(secs):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)

w.resize(1440, 900)
w.show()
idle(1.0)
chans = w.client.live_streams(None)
for c in chans[:3]:
    w.favs.add("all", dict(c))
w.favs.add("Sport", dict(chans[0]))
w.favs.add("test", dict(chans[1]))
w.favs.add("Vuxen", dict(chans[2]))
w.favs.set_group_locked("Vuxen", True)
w.movie_favs.add("all", {"stream_id": 40, "name": "Favourite Film"})

def lit():
    return [w.cat_list.item(i).text().strip() for i in range(w.cat_list.count())
            if w.cat_list.item(i).isSelected()]

def page():
    p = w._mitt_page
    return (w._mitt_showing(), p.tab(), w._mitt_folder if p.tab() == "folders" else "", p.chip())

def row(text):
    for i in range(w.cat_list.count()):
        if w.cat_list.item(i).text().strip().startswith(text):
            return w.cat_list.item(i)
    raise AssertionError((text, [w.cat_list.item(i).text() for i in range(w.cat_list.count())]))

def click(text):
    it = row(text)
    w.cat_list.setCurrentItem(it)
    if not sip.isdeleted(it):           # a PIN given reads the column again
        w.cat_list.itemClicked.emit(it)
    idle(0.4)

# Home with the list under it on Watch later: the page brings the favourites'.
w.switch_mode("watchlist")
idle(0.3)
w._show_place("mitt")
idle(1.0)
assert w.mode == "fav", w.mode
assert page()[:2] == (True, "overview") and lit() == ["All"], (page(), lit())

# A folder on the left: the folder on the page - the page stays (the bug).
click("test")
assert page() == (True, "folders", "test", "channel"), page()
assert lit() == ["test"], lit()
click("Channels")
assert page() == (True, "folders", LOOSE, "channel"), page()
click("Movies")
assert page() == (True, "folders", LOOSE, "film"), page()
click("All")
assert page() == (True, "overview", "", "all"), page()
assert lit() == ["All"], lit()

# Picked on the page: the row on the left follows.
p = w._mitt_page
p.set_tab("folders")
w._mitt_tab_changed("folders")
idle(0.3)
sport = next(c for c in p.folder_tiles.items() if c.data == "Sport")
w._mitt_folder_picked(sport)
idle(0.3)
assert page()[:3] == (True, "folders", "Sport") and lit() == ["Sport"], (page(), lit())
p.set_tab("overview")
w._mitt_tab_changed("overview")
idle(0.3)
assert lit() == ["All"], lit()

# The keyboard on the left: the page follows each row.
w.cat_list.setFocus()
idle(0.2)
w.cat_list.setCurrentRow(0)
idle(0.2)
QTest.keyClick(w.cat_list, Qt.Key.Key_Down)
idle(0.4)
assert lit() == ["Channels"] and page() == (True, "folders", LOOSE, "channel"), (lit(), page())
QTest.keyClick(w.cat_list, Qt.Key.Key_Down)
idle(0.4)
assert lit() == ["Sport"] and page()[:3] == (True, "folders", "Sport"), (lit(), page())

# A locked folder: the PIN asked once; refused, the page stays as it was.
asked = []
w._request_unlock = lambda: asked.append(1) or False
click("Vuxen")
assert len(asked) == 1, asked
assert page()[:3] == (True, "folders", "Sport"), page()
assert lit() == ["Sport"], lit()
# Given: the folder opens on the page.
w._request_unlock = lambda: asked.append(1) or setattr(w.parental, "session_unlocked", True) or True
click("Vuxen")
assert page()[:3] == (True, "folders", "Vuxen"), page()
assert lit()[0].startswith("Vuxen"), lit()
w.parental.session_unlocked = False

# A row the page does not show: its list. A row after it: the page again.
trakt = QListWidgetItem("Watched on Trakt")
trakt.setData(Qt.ItemDataRole.UserRole, ("trakt", None))
w.cat_list.addItem(trakt)
w.cat_list.setCurrentItem(trakt)
w.cat_list.itemClicked.emit(trakt)
idle(0.4)
assert not w._mitt_showing() and w._place == "mitt", (w._mitt_showing(), w._place)
click("test")
assert page() == (True, "folders", "test", "channel"), page()

# Elsewhere the sidebar is that place's own.
w._show_place("tv")
idle(0.6)
assert not w._mitt_showing()
w._show_place("mitt")
idle(0.6)
assert page()[:3] == (True, "folders", "test") and lit() == ["test"], (page(), lit())
print("MITT_SIDEBAR_OK", flush=True)
os._exit(0)
"""


def test_homes_sidebar_leads_into_homes_page(tmp_path):
    pytest.importorskip("PyQt6")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", XDG_CONFIG_HOME=str(tmp_path))
    proc = subprocess.run([sys.executable, "-c", _CHILD], capture_output=True, text=True,
                          env=env, cwd=_REPO_ROOT, timeout=300)
    assert "MITT_SIDEBAR_OK" in proc.stdout, (
        f"stdout={proc.stdout[-3000:]!r}\nstderr={proc.stderr[-5000:]!r}")
