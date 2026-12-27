"""Browsing long lists in the real window: posters shown as they come, the
provider asked about the channel stopped on alone, the words over the
picture kept to what plays, a name that is a number. Each test a window of
its own in a process of its own, over a made-up source; no network."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_WINDOW = r"""
import os, sys, time
from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

_tmp = os.environ["LIST_TMP"]
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, _tmp)

from dopeiptv.core.stores import PlaylistStore
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import main_window as mw_mod

app = QApplication.instance() or QApplication([])
settings = QSettings(os.path.join(_tmp, "s.ini"), QSettings.Format.IniFormat)
settings.setValue("check_updates", "false")
store = PlaylistStore(settings)
store.add({"id": "pa", "name": "Pirat", "kind": "xtream", "server": "http://pa.invalid",
           "username": "u", "password": "p", "epg_url": "", "refresh": "never"})
store.set_active("pa")
mw_mod.launch_player = lambda *a, **k: None

class Client(DemoClient):
    def __init__(self):
        super().__init__()
        self.live = [{"stream_id": i, "name": f"Channel {i}", "category_id": "1", "num": i,
                      "epg_channel_id": f"c{i}", "stream_icon": ""} for i in range(200)]
        self.films = [{"stream_id": i, "name": f"Film {i}", "category_id": "1",
                       "container_extension": "mkv", "stream_icon": ""} for i in range(200)]
        self.asked = []
    def live_categories(self): return [{"category_id": "1", "category_name": "One"}]
    vod_categories = series_categories = live_categories
    def live_streams(self, c=None): return list(self.live)
    def vod_streams(self, c=None): return list(self.films)
    def series_list(self, c=None): return []
    def short_epg(self, sid, limit=0): self.asked.append(sid); return []
    def epg_table(self, sid): return []

def idle(secs):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)

def settle(cond, what, secs=20):
    end = time.monotonic() + secs
    while not cond():
        assert time.monotonic() < end, "timed out: " + what
        app.processEvents()
        time.sleep(0.005)

client = Client()
w = mw_mod.MainWindow(client, settings, store)
w.cover.resolver = None
w.resize(1300, 850)
w.show()

def show_list(mode, rows):
    if w.mode != mode:
        w.switch_mode(mode)
    settle(lambda: w.cat_list.count() > 1, "the categories")
    for i in range(w.cat_list.count()):
        if w.cat_list.item(i).data(Qt.ItemDataRole.UserRole) == "1":
            w.cat_list.setCurrentRow(i)
    settle(lambda: w.list_model.rowCount() == rows, "the list")

def pick(row):
    w.listw.setCurrentIndex(w.list_model.index(row, 0))

def done():
    print("ALL-OK")
    sys.stdout.flush()
    os._exit(0)
"""


def _run(body: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen", LIST_TMP=tmp, HOME=tmp,
                   XDG_CONFIG_HOME=tmp, XDG_CACHE_HOME=tmp, XDG_DATA_HOME=tmp,
                   DOPEIPTV_NETWORK="0", DBUS_SESSION_BUS_ADDRESS="unix:path=/dev/null")
        env["PYTHONPATH"] = os.pathsep.join(
            p for p in (env.get("PYTHONPATH"), _REPO_ROOT) if p)
        r = subprocess.run([sys.executable, "-c", _WINDOW + body + "\ndone()\n"], env=env,
                           cwd=_REPO_ROOT, capture_output=True, text=True, timeout=120)
    assert "ALL-OK" in r.stdout, r.stdout + r.stderr


def test_posters_are_shown_while_answers_keep_coming():
    _run(r"""
idle(1.0)
drawn = []
w._poster_refresh_timer.timeout.connect(lambda: drawn.append(1))
# An answer every 20 ms, with never the 150 ms of quiet it waited for.
end = time.monotonic() + 1.5
while time.monotonic() < end:
    w.cover._on_poster_ready()
    app.processEvents()
    time.sleep(0.02)
assert len(drawn) >= 3, drawn
""")


def test_the_words_over_the_picture_are_of_what_plays():
    _run(r"""
show_list("live", 200)
now = time.time()
client.short_epg = lambda sid, limit=0: [
    {"title": f"On {sid}", "description": "", "_plain": True, "start_timestamp": now - 600,
     "stop_timestamp": now + 1800}]

class Player:
    said = "Channel 0"
    def set_overlay_info(self, text): self.said = text
    def __getattr__(self, name): return lambda *a, **k: None

real, w.player = w.player, Player()
w._playing_key, w._playing_group = 0, "live"
def shown(row):
    pick(row)
    settle(lambda: w._current_epg and w._current_epg["title"] == f"On {row}", "its programme")
shown(7)
assert w.player.said == "Channel 0", w.player.said
w._playing_key = 9                                  # the one picked is what plays
shown(9)
assert w.player.said.startswith("Channel 9") and "On 9" in w.player.said, w.player.said
w._playing_key, w._playing_group, w.player.said = 11, "vod", "A film"     # a film of that id
shown(11)
assert w.player.said == "A film", w.player.said
w.player = real
""")


def test_channels_run_through_are_not_asked_about():
    _run(r"""
show_list("live", 200)
idle(0.5)
client.asked.clear()
pick(3)                                             # picked by itself: asked at once
settle(lambda: client.asked == [3], "the row picked", secs=5)
idle(0.4)
client.asked.clear()
for row in range(10, 60):                           # an arrow key held
    pick(row)
    app.processEvents()
settle(lambda: 59 in client.asked, "the row stopped on", secs=5)
idle(0.4)
assert client.asked[-1] == 59 and len(client.asked) <= 3, client.asked
""")


def test_an_earlier_jump_does_not_end_a_later_one():
    _run(r"""
show_list("live", 200)
w.PENDING_JUMP_MS = 600
w._reveal_item_in_list({"stream_id": "gone", "category_id": "1"}, "live")
idle(0.4)
w._reveal_item_in_list({"stream_id": "later", "category_id": "1"}, "live")
idle(0.4)                                           # past the first jump's time
assert w._pending_jump_key == "later", w._pending_jump_key
settle(lambda: w._pending_jump_key is None, "the later one given up in its turn", secs=5)
""")


def test_another_category_begins_at_its_top_and_the_same_one_keeps_its_place():
    _run(r"""
def more(self=None):
    return [{"category_id": "1", "category_name": "One"},
            {"category_id": "2", "category_name": "Two"}]
client.live_categories = client.vod_categories = more
client.live_streams = lambda c=None: [
    {**r, "stream_id": r["stream_id"] + (1000 if str(c) == "2" else 0),
     "category_id": str(c or 1)} for r in client.live]

def category(cid):
    for i in range(w.cat_list.count()):
        if w.cat_list.item(i).data(Qt.ItemDataRole.UserRole) == cid:
            w.cat_list.setCurrentRow(i)
    first = 1000 if cid == "2" else 0
    settle(lambda: w.list_model.rowCount() == 200
           and w.list_model.item_at(0)["stream_id"] == first, "category " + cid)
    idle(0.3)

show_list("live", 200)
category("1")
bar = w.listw.verticalScrollBar()
assert bar.maximum() > 0
bar.setValue(bar.maximum() // 2)
idle(0.1)
place = bar.value()
w._apply_filter()                   # the same list, drawn again
idle(0.3)
assert bar.value() == place, (bar.value(), place)
w._load_items("1")                  # and read again
idle(0.5)
assert bar.value() == place, (bar.value(), place)
category("2")
assert bar.value() == 0, bar.value()
# A jump to a channel far down another category still lands on it.
w._pending_jump_key = 150
category("1")
assert w.listw.currentIndex().row() == 150 and bar.value() > 0
""")
