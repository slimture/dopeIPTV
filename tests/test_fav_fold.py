"""★ Favourites folded away in the categories of TV, Movies and Series
(ui/mw_fav_folders.py ``_fav_fold``, ui/channel_list.py ``FOLD_ROLE``): the
chevron at the row's end folds and unfolds its folders and "+ New folder…",
a click on the rest of the row shows every favourite as before; folded, the
row says how many folders it holds, and a screen reader hears it. Left and
Right on the row fold and unfold. Each place its own, each profile's own;
unfolded at first. A folder picked as it folds: ★ Favourites picked in its
place; the folder the list remembers unfolds the block at start, and so
does a new folder."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest
from PyQt6.QtCore import QRect

from dopeiptv.core import profiles, sync
from dopeiptv.ui import channel_list

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_the_chevron_is_at_the_rows_end_in_either_direction():
    row = QRect(10, 20, 200, 30)
    ltr = channel_list.fold_rect(row)
    rtl = channel_list.fold_rect(row, rtl=True)
    assert ltr.right() == row.right() and ltr.width() == channel_list.FOLD_W
    assert rtl.left() == row.left() and rtl.width() == channel_list.FOLD_W
    assert ltr.top() == row.top() and ltr.height() == row.height()
    assert channel_list.fold_rect(QRect(0, 0, 12, 30)).width() == 12


def test_the_fold_is_each_profiles_own_and_synced_with_the_rest_of_the_look():
    assert "fav_cat_folded" in profiles.OWN_KEYS
    assert "fav_cat_folded" in sync.SETTINGS_ALLOW


_CHILD = r"""
import os, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QPoint, QSettings, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

_tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, _tmp)

from dopeiptv.core.stores import PlaylistStore
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import main_window as mw_mod
from dopeiptv.ui.channel_list import FOLD_ROLE, fold_rect
from dopeiptv.ui.main_window import MainWindow
from dopeiptv.ui.mw_fav_folders import FOLD_KEY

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

def settle(cond, secs=10.0):
    # A place's categories are read on the pool: under a full suite's load
    # that took longer than any fixed wait (Movies' were still empty).
    end = time.time() + secs
    while time.time() < end and not cond():
        app.processEvents()
        time.sleep(0.02)
    return cond()

w.resize(1440, 900)
w.show()
idle(1.0)
chans = w.client.live_streams(None)
for c in chans[:3]:
    w.favs.add("all", dict(c))
for name in ("Sport", "Nyheter", "Barn"):
    w.favs.add(name, dict(chans[0]))
w.movie_favs.add("all", {"stream_id": 40, "name": "Favourite Film"})
w.movie_favs.add("Klassiker", {"stream_id": 40, "name": "Favourite Film"})
w._show_place("tv")
idle(0.6)
w._load_categories()
idle(0.4)

def texts():
    return [w.cat_list.item(i).text().strip() for i in range(w.cat_list.count())]

def is_head(it):
    return it is not None and it.data(Qt.ItemDataRole.UserRole) == "__fav__"

def head():
    for i in range(w.cat_list.count()):
        if is_head(w.cat_list.item(i)):
            return w.cat_list.item(i)
    raise AssertionError(texts())

def chevron():
    r = w.cat_list.visualItemRect(head())
    QTest.mouseClick(w.cat_list.viewport(), Qt.MouseButton.LeftButton,
                     Qt.KeyboardModifier.NoModifier, fold_rect(r).center())
    idle(0.3)

# Unfolded at first: the folders and "+ New folder…" under ★ Favourites.
assert head().data(FOLD_ROLE) == (False, 3), head().data(FOLD_ROLE)
assert "Sport" in texts() and any(t.startswith("New folder") for t in texts()), texts()
before = w.cat_list.currentItem().text()

# The chevron: folded - the row picked stays as it was.
chevron()
assert head().data(FOLD_ROLE) == (True, 3), head().data(FOLD_ROLE)
assert "Sport" not in texts() and not any(t.startswith("New folder") for t in texts()), texts()
assert w.cat_list.currentItem().text() == before, w.cat_list.currentItem().text()
assert str(w.settings.value(FOLD_KEY)) == "live", w.settings.value(FOLD_KEY)
said = head().data(Qt.ItemDataRole.AccessibleTextRole)
assert "collapsed" in said and "3" in said, said
# Again: unfolded.
chevron()
assert "Sport" in texts() and head().data(FOLD_ROLE) == (False, 3)
assert "expanded" in head().data(Qt.ItemDataRole.AccessibleTextRole)

# The rest of the row: every favourite, as before.
r = w.cat_list.visualItemRect(head())
QTest.mouseClick(w.cat_list.viewport(), Qt.MouseButton.LeftButton,
                 Qt.KeyboardModifier.NoModifier, QPoint(r.left() + 30, r.center().y()))
idle(0.3)
assert is_head(w.cat_list.currentItem()), w.cat_list.currentItem().text()
assert w.list_model.rowCount() == 3, w.list_model.rowCount()

# Left folds, Right unfolds, on the row.
w.cat_list.setFocus()
idle(0.1)
QTest.keyClick(w.cat_list, Qt.Key.Key_Left)
idle(0.3)
assert "Sport" not in texts() and is_head(w.cat_list.currentItem())
QTest.keyClick(w.cat_list, Qt.Key.Key_Right)
idle(0.3)
assert "Sport" in texts(), texts()

# A folder picked as it folds: ★ Favourites in its place, its list shown.
sport = next(w.cat_list.item(i) for i in range(w.cat_list.count())
             if w.cat_list.item(i).text() == "Sport")
w.cat_list.setCurrentItem(sport)
idle(0.3)
w._fav_fold(True)
idle(0.3)
assert is_head(w.cat_list.currentItem()), w.cat_list.currentItem().text()
assert w._current_cat == "__fav__", w._current_cat

# Each place its own: Movies' block unfolded while TV's is folded.
w._show_place("films")
assert settle(lambda: "Klassiker" in texts()), texts()
w._show_place("tv")
assert settle(lambda: any(is_head(w.cat_list.item(i)) for i in range(w.cat_list.count()))), texts()
idle(0.3)
assert "Sport" not in texts(), texts()

# The folder the list remembers unfolds the block as it is read.
w._last_cat["live"] = "__fav__:Barn"
w._load_categories()
idle(0.3)
assert "Barn" in texts() and w.cat_list.currentItem().text() == "Barn", texts()
assert not str(w.settings.value(FOLD_KEY) or ""), w.settings.value(FOLD_KEY)

# A new folder unfolds it.
w._fav_fold(True)
idle(0.2)
w._fav_unfold_for(w.favs)
w.favs.ensure_group("Ny")
w._load_categories()
idle(0.3)
assert "Ny" in texts(), texts()
print("FAV_FOLD_OK", flush=True)
os._exit(0)
"""


def test_favourites_fold_away_in_the_categories(tmp_path):
    pytest.importorskip("PyQt6")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", XDG_CONFIG_HOME=str(tmp_path))
    proc = subprocess.run([sys.executable, "-c", _CHILD], capture_output=True, text=True,
                          env=env, cwd=_REPO_ROOT, timeout=300)
    assert "FAV_FOLD_OK" in proc.stdout, (
        f"stdout={proc.stdout[-3000:]!r}\nstderr={proc.stderr[-5000:]!r}")
