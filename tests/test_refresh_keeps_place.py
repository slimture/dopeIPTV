"""The source read again keeps the place in the list (#40): with a source
set to refresh every two hours, the list went back to its top while a
channel played on, and the next channel was the first one instead of the
one after it. The category on screen and the row picked are picked again
once the new list is in; Local files, Radio and Recordings - nothing of the
source in them - are left as they are.

Runs in a subprocess, as the other window tests do (the window's GL widget
can abort at interpreter exit): the child's marker is what is asserted."""
import os
import subprocess
import sys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""
import os, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtWidgets import QApplication

from dopeiptv.providers.client import DemoClient
from dopeiptv.ui.main_window import MainWindow

app = QApplication.instance() or QApplication([])
settings = QSettings("dopeiptv-test", "refresh-place")
settings.clear()
w = MainWindow(DemoClient(), settings)


def pump(until, secs=20.0):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        app.processEvents()
        if until():
            return True
        time.sleep(0.01)
    return False


def current_cat():
    it = w.cat_list.currentItem()
    return it.data(Qt.ItemDataRole.UserRole) if it else None


def picked_key():
    idx = w.listw.currentIndex()
    it = w.list_model.item_at(idx.row()) if idx.isValid() else None
    return w._item_key(it) if it else None


def listed(cat):
    # The list holds that category's channels (it loads off the window's
    # thread: the rows before it stay until it is in).
    rows = [w.list_model.item_at(i) for i in range(w.list_model.rowCount())]
    return len(rows) > 1 and all(str(r.get("category_id")) == str(cat) for r in rows)


w.switch_mode("live")
assert pump(lambda: w.cat_list.count() > 2 and w.list_model.rowCount() > 0)
# A category that is not where the list lands by itself, with more than one
# channel - and its last channel, not its first.
row = next(i for i in range(w.cat_list.count() - 1, 0, -1)
           if len(w.client.live_streams(w.cat_list.item(i).data(Qt.ItemDataRole.UserRole))) > 1)
cat = w.cat_list.item(row).data(Qt.ItemDataRole.UserRole)
if w.cat_list.currentRow() == row:
    w.cat_list.setCurrentRow(0)
    assert pump(lambda: w.list_model.rowCount() > 2)
w.cat_list.setCurrentRow(row)
assert pump(lambda: listed(cat)), cat
n = w.list_model.rowCount() - 1
w.listw.setCurrentIndex(w.list_model.index(n))
key = picked_key()
assert key is not None

w.refresh_playlist()
assert pump(lambda: current_cat() is not None and listed(cat) and picked_key() is not None)
assert current_cat() == cat, (current_cat(), cat)
assert str(picked_key()) == str(key), (picked_key(), key)
assert w.listw.currentIndex().row() == n
# The list read again meanwhile (the guide, the modes): the row comes back
# in it too.
w._load_items(cat)
assert pump(lambda: listed(cat) and picked_key() is not None)
assert str(picked_key()) == str(key)

# Settings > Sources' Refresh and the File menu's Refresh playlist: a
# button's clicked and an action's triggered hand their slot False - a real
# refresh all the same, the place kept (#40: they were no refresh at all).
from PyQt6.QtWidgets import QPushButton
from dopeiptv.i18n import tr
kept = []
real_keep = w._refresh_keep_place
w._refresh_keep_place = lambda: (kept.append(w.mode), real_keep())[1]
button = QPushButton()
button.clicked.connect(w.refresh_playlist)
menu_refresh = next(a for a in w.findChildren(type(w.menuBar().actions()[0]))
                    if a.text() == tr("menu_refresh_playlist"))
for go in (button.click, menu_refresh.trigger):
    w.listw.setCurrentIndex(w.list_model.index(n))
    go()
    assert kept and kept[-1] == "live", kept
    assert pump(lambda: listed(cat) and picked_key() is not None)
    assert str(picked_key()) == str(key), (picked_key(), key)
assert len(kept) == 2, kept
w._refresh_keep_place = real_keep

# Nothing picked in the list laid out anew, a channel playing in it: the
# next channel is the one after what plays, never the first (#40).
from PyQt6.QtCore import QModelIndex
w._playing_key, w._playing_group = key, "live"
w.listw.setCurrentIndex(QModelIndex())
played = []
w.play = lambda *a, **k: played.append(picked_key())
w._zap(-1)
assert w.listw.currentIndex().row() == n - 1, (w.listw.currentIndex().row(), n)
assert played == [picked_key()]

# A source switched to keeps nothing of the one before (force=False).
w.refresh_playlist(force=False)
assert w._refresh_place is None

# Local files, Radio and Recordings hold nothing of the source.
calls = []
w._load_categories = lambda: calls.append(w.mode)
for mode in ("local", "radio", "rec"):
    w.mode = mode
    w.refresh_playlist()
assert calls == [], calls
w.mode = "live"
w.refresh_playlist()
assert calls == ["live"], calls
print("REFRESH_OK")
"""


def test_a_refresh_keeps_the_category_and_the_row():
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                         capture_output=True, text=True, timeout=180)
    assert "REFRESH_OK" in out.stdout, out.stdout + out.stderr[-3000:]
