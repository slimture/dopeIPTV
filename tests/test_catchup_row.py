"""With catch-up among TV's categories (#88): there once a list read here has
a channel with an archive, only those, never one of a locked or hidden
category - and gone once the source's whole list has none."""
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
    rows = [{"stream_id": 1, "name": "Plain", "category_id": "1", "tv_archive": 0},
            {"stream_id": 2, "name": "Kept", "category_id": "1", "tv_archive": 1, "tv_archive_duration": "7"},
            {"stream_id": 3, "name": "Locked", "category_id": "9", "tv_archive": "1", "tv_archive_duration": 3},
            {"stream_id": 4, "name": "Odd", "category_id": "2", "tv_archive": "x"}]
    asked = []

    def __init__(self):
        super().__init__()
        self.server = "http://pa.invalid"

    def live_categories(self):
        return [{"category_id": "1", "category_name": "Family"},
                {"category_id": "2", "category_name": "Other"},
                {"category_id": "9", "category_name": "Private"}]

    def live_streams(self, category_id=None):
        Client.asked.append(category_id)
        return [dict(f) for f in Client.rows if category_id in (None, f["category_id"])]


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


def has_row():
    return any(w.cat_list.item(i).data(Qt.ItemDataRole.UserRole) == "__catchup__"
               for i in range(w.cat_list.count()))


w._ensure_xmltv_loaded = lambda: None
w.parental.set_pin("123456")
w.overrides.update("live", "9", locked=True)
w.switch_mode("live")
# A category without one says nothing; one with it brings the row at once,
# after the app's own rows and with the picked category as it was.
pick("2")
until(lambda: names() == ["Odd"], "other")
assert not has_row()
pick("1")
until(lambda: names() == ["Plain", "Kept"], "family")
until(has_row, "no row")
assert w.cat_list.currentItem().data(Qt.ItemDataRole.UserRole) == "1"
order = [w.cat_list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(w.cat_list.count())]
assert order.index("__recent__") + 1 == order.index("__catchup__") < order.index("1"), order
pick("__catchup__")
until(lambda: names() == ["Kept"], "with catch-up")
assert set(Client.asked) <= {None, "1", "2"}, Client.asked
print("ROW_OK", flush=True)

w.parental.session_unlocked = True
w._load_categories()
until(lambda: names() == ["Kept", "Locked"], "unlocked")
assert has_row() and w._current_cat == "__catchup__"
w.parental.lock_session()
w._load_categories()
until(lambda: names() == ["Kept"], "locked again")
w.overrides.update("live", "1", hidden=True)
w._load_categories()
until(lambda: names() == [], "hidden")
print("LOCK_OK", flush=True)

w.overrides.update("live", "1", hidden=False)
Client.rows = [dict(r, tv_archive=0) for r in Client.rows]
w._load_categories()
pick(None)
until(lambda: len(names()) == 3, "all")
w._load_categories()
until(lambda: not has_row(), "the row stayed")
print("GONE_OK", flush=True)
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


def test_the_row_comes_by_itself_and_holds_only_channels_with_an_archive(said):
    assert "ROW_OK" in said, said


def test_locked_and_hidden_categories_stay_out(said):
    assert "LOCK_OK" in said, said


def test_it_goes_when_the_whole_list_has_none(said):
    assert "GONE_OK" in said, said
