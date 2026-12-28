"""Download wherever a film or a series is met, not only in its category
(ui/mw_downloads.py): a Search result's menu, Home's cards - this source's
and another's, downloaded from there with the source in use kept - and the
column under the video for a film played from Search."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""
import json, os, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from datetime import datetime
from PyQt6.QtCore import QPoint, QSettings
from PyQt6.QtWidgets import QApplication, QMenu

_tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, _tmp)

from dopeiptv.core import downloads as dl
from dopeiptv.core import mitt, search_all as sa
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.i18n import tr
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import main_window as mw_mod
from dopeiptv.ui.main_window import MainWindow

menus, pick = [], []
def _exec(self, *a, **k):
    acts = [x for x in self.actions() if not x.isSeparator() and x.menu() is None]
    menus.append([x.text() for x in acts])
    if pick:
        want = pick.pop(0)
        next(x for x in acts if x.text() == want).trigger()
QMenu.exec = _exec

app = QApplication.instance() or QApplication([])
settings = QSettings(os.path.join(_tmp, "s.ini"), QSettings.Format.IniFormat)
settings.setValue(dl.DIR_KEY, os.path.join(_tmp, "Downloads"))
store = PlaylistStore(settings)
for pid, name in (("pa", "Pirat"), ("pb", "Nordic")):
    store.add({"id": pid, "name": name, "kind": "xtream", "server": f"http://{pid}.invalid",
               "username": "u", "password": "p", "epg_url": "", "refresh": "never"})
store.set_active("pa")
mw_mod.launch_window = lambda *a, **k: None
w = MainWindow(DemoClient(), settings, store)
w.cover.resolver = None
w._choice_dialog = lambda *a, **k: 0

def queued():
    got = sorted((j.source, j.kind, j.stream_id) for j in w.downloads.jobs())
    for j in w.downloads.jobs():
        w.downloads.cancel(j.id)
    return got

def film(sid):
    return {"stream_id": sid, "name": f"Film {sid}", "container_extension": "mkv"}

# -- Search: a film and a series, of the source in use and of another --------------------
here, there = sa.Source("pa", "Pirat"), sa.Source("pb", "Nordic")
for source, sid in ((here, 11), (there, 12)):
    pick.append(tr("dl_download"))
    w._sa_menu(sa.Hit("movies", source, film(sid), f"Film {sid}"), QPoint(0, 0))
    assert queued() == [(source.id, "movie", str(sid))], source.id
    w._sa_menu(sa.Hit("series", source, {"series_id": 5, "name": "Serie"}, "Serie"),
               QPoint(0, 0))
    assert tr("dl_all_episodes") in menus[-1], menus[-1]
assert store.active_id == "pa"                          # never switched to download

# -- Home: History's film of each source, and an episode --------------------------------
def card(kind, row, source):
    ident = str(row.get("_key"))
    return mitt.Entry(kind, ident, row["name"], row, source)

class Card:
    def __init__(self, data):
        self.data = data

def hist(name, kind, key):
    return {"name": name, "_kind": kind, "_key": key,
            "_url": f"http://x.invalid/{kind}/{key}.mkv",
            "_watched_at": datetime.now().isoformat()}

for source, key in (("pa", 30), ("pb", 31)):
    for kind, word in ((mitt.FILM, "movie"), (mitt.EPISODE, "episode")):
        pick.append(tr("dl_download"))
        w._mitt_menu("history", Card(card(kind, hist("T", word, key), source)), QPoint(0, 0))
        assert queued() == [(source, word, str(key))], (source, word)

# -- a locked category's film Home still has from before: the PIN first ------------------
asked, answer = [], [False]
def unlock():
    asked.append(1)
    return answer[0]
w._request_unlock = unlock
w._lock_shut = lambda: {"vod": {"77"}, "series": {"78"}}
w._mitt_shut = lambda source, unlocked: {"vod": {"77"}, "series": {"78"}}
for source in ("pa", "pb"):
    for given in (False, True):
        answer[0] = given
        del asked[:]
        pick.append(tr("dl_download"))
        row = dict(hist("Shut", "movie", 40), category_id="77")
        w._mitt_menu("history", Card(card(mitt.FILM, row, source)), QPoint(0, 0))
        assert asked == [1] and len(queued()) == given, (source, given, asked)
del asked[:]
answer[0] = False
w._dl_queue_many("episode", [{"id": 1}, {"id": 2}], {"series_id": 5, "category_id": "78"})
w._dl_series_all({"series_id": 5, "category_id": "78"}, None, "pb")
assert asked == [1, 1] and not queued(), asked
w._lock_shut = w._mitt_shut = lambda *a: {}

# -- the column under the video: a film played from Search ------------------------------
shown = []
w._md_download = lambda kind, *a, **k: shown.append(kind)
w._links_later = lambda *a, **k: False
w._start_playback = lambda *a, **k: None
w.client.vod_url = lambda sid, ext=None: f"http://pa.invalid/movie/{sid}.mkv"
w._sa_movie_here(film(13))
assert shown[-1] == "download", shown
w._dl_detail_clicked()
assert queued() == [("pa", "movie", "13")]
print("ALL OK", flush=True)
os._exit(0)
"""


def test_download_is_offered_wherever_a_title_is_met(tmp_path):
    pytest.importorskip("PyQt6.QtWidgets")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", HOME=str(tmp_path),
               XDG_CONFIG_HOME=str(tmp_path), XDG_CACHE_HOME=str(tmp_path),
               XDG_DATA_HOME=str(tmp_path))
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                         capture_output=True, text=True, encoding="utf-8",
                         errors="replace", timeout=120)
    assert "ALL OK" in out.stdout, out.stdout + out.stderr[-4000:]
