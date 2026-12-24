"""Recently added keeps what it read a few minutes: never past the parental
lock being shut, a category hidden, or a refresh."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""
import os, tempfile, time
from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtWidgets import QApplication
_tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, _tmp)
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.providers.client import OfflineClient
from dopeiptv.ui import main_window as mw_mod, theme
from dopeiptv.ui.main_window import MainWindow


class Client(OfflineClient):
    lists_recent = True
    films = [{"stream_id": 1, "name": "Family film", "category_id": "1", "added": "100"},
             {"stream_id": 2, "name": "Locked film", "category_id": "9", "added": "200"}]

    def __init__(self):
        super().__init__()
        self.server = "http://pa.invalid"

    def vod_categories(self):
        return [{"category_id": "1", "category_name": "Family"},
                {"category_id": "9", "category_name": "Private"}]

    def vod_streams(self, category_id=None):
        return [f for f in Client.films if category_id in (None, f["category_id"])]


app = QApplication([])
st = QSettings(os.path.join(_tmp, "s.ini"), QSettings.Format.IniFormat)
theme.apply_theme(st)
store = PlaylistStore(st)
store.add({"id": "pa", "name": "Pirat", "kind": "xtream", "server": "http://pa.invalid",
           "username": "u", "password": "p", "epg_url": "", "refresh": "never"})
store.set_active("pa")
mw_mod.launch_player = lambda *a, **k: None
w = MainWindow(Client(), st, store)
w.cover.resolver = None
w.resize(1200, 800)
w.show()


def names():
    return [w.list_model.item_at(i)["name"] for i in range(w.list_model.rowCount())]


def until(what, why):
    end = time.monotonic() + 20
    while time.monotonic() < end:
        app.processEvents()
        if what():
            return
        time.sleep(0.01)
    raise SystemExit(f"{why}: {w._current_cat} {names()}")


def pick(cid):
    row = lambda: next((i for i in range(w.cat_list.count())
                        if w.cat_list.item(i).data(Qt.ItemDataRole.UserRole) == cid), -1)
    until(lambda: row() >= 0, f"no category {cid}")
    w.cat_list.setCurrentRow(row())
    until(lambda: w._current_cat == cid, f"category {cid} not picked")


w.parental.set_pin("123456")
w.overrides.update("vod", "9", locked=True)
w.parental.session_unlocked = True
w.switch_mode("vod")
pick("__recent__")
until(lambda: names() == ["Locked film", "Family film"], "unlocked")

# The lock shut (Settings > Parental lock > Lock now) with the list showing.
w.parental.lock_session()
w._load_categories()
until(lambda: names() == ["Family film"], "locked titles after Lock now")
pick(None)
pick("__recent__")
until(lambda: names() == ["Family film"], "locked titles, picked again")

# A category hidden meanwhile.
w.overrides.update("vod", "9", locked=False, hidden=True)
w._load_categories()
until(lambda: names() == ["Family film"], "a hidden category")
print("LOCK_OK", flush=True)

# Refresh reads it anew.
Client.films = [{"stream_id": 3, "name": "New film", "category_id": "1", "added": "300"}, *Client.films]
w.refresh_playlist()
until(lambda: names() == ["New film", "Family film"], "not refreshed")
print("REFRESH_OK", flush=True)
os._exit(0)
"""


@pytest.fixture(scope="module")
def said(tmp_path_factory):
    pytest.importorskip("PyQt6")
    tmp = str(tmp_path_factory.mktemp("recent"))
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", XDG_CONFIG_HOME=tmp, HOME=tmp,
               XDG_CACHE_HOME=os.path.join(tmp, "cache"), DOPEIPTV_NETWORK="0")
    p = subprocess.run([sys.executable, "-c", _CHILD], capture_output=True, text=True, env=env,
                       cwd=_REPO_ROOT, timeout=300)
    return p.stdout + p.stderr[-3000:]


def test_recently_added_follows_the_lock_and_hidden_categories(said):
    assert "LOCK_OK" in said, said


def test_refresh_reads_recently_added_anew(said):
    assert "REFRESH_OK" in said, said
