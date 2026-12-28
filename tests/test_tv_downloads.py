"""Downloads from the sofa: TV mode's red key on a film, an episode or a
series (ui/tv_mode.py, ui/mw_tv_library.py ``_tv_dl_menu``) offers what the
title's menu in the window does, through the same actions, and the Library's
Downloaded lists those still to come first, with how they go."""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""
import json, os, sys, tempfile, threading, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from PyQt6.QtCore import QSettings
tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tmp)
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])

from dopeiptv.core import downloads as dl
from dopeiptv.core import privacy
from dopeiptv.core import tv_library as tl
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import main_window as mw

DATA = b"\x00\x00\x00\x20ftypisom" + bytes(range(256)) * 2400
go = threading.Event()
SHOTS = os.environ.get("TV_DL_SHOTS")


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        rng = self.headers.get("Range")
        start = int(rng.split("=", 1)[1].split("-", 1)[0]) if rng else 0
        self.send_response(206 if rng else 200)
        if rng:
            self.send_header("Content-Range", f"bytes {start}-{len(DATA) - 1}/{len(DATA)}")
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(len(DATA) - start))
        self.end_headers()
        body = DATA[start:]
        half = len(DATA) // 2
        try:
            self.wfile.write(body[:half])
            self.wfile.flush()
            go.wait(60)
            self.wfile.write(body[half:])
        except OSError:
            pass


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
srv.daemon_threads = True
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_address[1]}"
out = {}


def pump(n=10):
    for _ in range(n):
        app.processEvents()
        time.sleep(0.01)


def until(cond, secs=20.0):
    end = time.monotonic() + secs
    while time.monotonic() < end and not cond():
        pump(3)
    return bool(cond())


def shot(name):
    if SHOTS:
        pump(20)
        w._tv_page.grab().save(os.path.join(SHOTS, name + ".png"))


s = QSettings(os.path.join(tmp, "s.ini"), QSettings.Format.IniFormat)
s.setValue(dl.DIR_KEY, os.path.join(tmp, "Downloads"))
store = PlaylistStore(s)
store.add({"id": "a1b2c3d4", "name": "Pirat", "kind": "xtream", "server": "http://192.0.2.1",
           "username": "u", "password": "p"})
client = DemoClient()
films = [{"name": f"Film {n}", "stream_id": 9000 + n, "container_extension": "mp4",
          "category_id": "3"} for n in range(4)]
shows = [{"name": "Huset", "series_id": 77, "category_id": "7"}]
eps = {str(s_): [{"id": str(500 + 10 * s_ + n), "title": f"Del {n}", "season": s_,
                  "episode_num": n, "container_extension": "mp4", "info": {}} for n in (1, 2)]
       for s_ in (1, 2)}
client.vod_categories = lambda: [{"category_id": "3", "category_name": "Familj"}]
client.series_categories = lambda: [{"category_id": "7", "category_name": "Drama"}]
client.vod_streams = lambda cid=None: [dict(f) for f in films]
client.series_list = lambda cid=None: [dict(x) for x in shows]
client.series_info = lambda sid: {"episodes": {k: [dict(e) for e in v] for k, v in eps.items()}}
w = mw.MainWindow(client, s, store)
if w.player is None:
    print("SKIP: no embedded player here")
    sys.exit(0)
w.show()
pump(20)
d = w.downloads
w._dl_born -= 1000
d.rest_s = 0
d.resolve = lambda job: (f"{base}/{job.stream_id}.mp4", None)
asked, pick = [], []


def ask(title, message, options, *a, **k):
    words = [o[0] for o in options]
    asked.append([title, message, words])
    want = pick.pop(0) if pick else None
    return words.index(want) if want is not None else None


w._tv_ask = ask
plays = []
w._start_playback = lambda *a, **k: plays.append(a[1])
w.enter_tv_mode()
until(lambda: w._tv_page is not None and w._tv_page.isVisible())
page = w._tv_page
page.resize(1920, 1080)
said = []
flash = page.flash
page.flash = lambda text, ms=2000: (said.append(text), flash(text, ms))
red = lambda: page.legend.label("red")

# -- a film: the red key says Download, and downloads it -------------------------------
out["home_red"] = red()
scr = page.show_screen("vod")
until(lambda: scr.grid.count() == 4)
out["cats_red"] = red()
page.set_focus(scr.grid)
out["film_red"] = red()
shot("film")
pick.append("Download")
w._tv_action("red")
out["film_menu"], out["film_said"] = asked[-1], said[-1:]
scr.grid.set_row(1)
pick.append("Download")
w._tv_action("red")
until(lambda: d.current() is not None and d.current().done > 0)
w._dl_tick()
scr.grid.set_row(0)
w._tv_action("red")
out["running_menu"] = asked[-1]

# -- the Library's Downloaded: those to come first, moving on where they stand ----------
lib = page.show_screen("library")
lib.cats.set_row(tl.ORDER.index(tl.DOWNLOADS))
lib.load_items()
page.set_focus(lib.grid)
states = lambda: [(r["name"], r.get("_state"), r.get("_frac")) for r in lib.grid.items()]
until(lambda: "%" in str(states()[0][1]) and states()[0][2])
out["coming"] = states()
out["words"] = [lib.grid.model_.data(lib.grid.model_.index(0), 11)]
shot("downloaded")
first = lib.grid.items()[0]
sets = []
real_set = lib.grid.set_items
lib.grid.set_items = lambda *a: (sets.append(1), real_set(*a))
w._tvl_downloads_changed()
out["in_place"] = [not sets, lib.grid.items()[0] is first]
lib.grid.set_row(1)
pick.append("Pause download")
w._tv_action("ok")                      # OK on one to come: what it may do
out["waiting_menu"] = asked[-1]
w._dl_tick()
out["paused"] = states()[1][1]
out["never_played"] = list(plays)
lib.grid.set_row(0)
go.set()
until(lambda: d.find("a1b2c3d4", "movie", "9000") is not None)
until(lambda: any(not st for _n, st, _f in states()))
out["done"] = [states(), lib.grid.current_item()["name"]]
out["done_said"] = said[-1]
w._tv_action("ok")
out["played"] = list(plays)

# -- deleted with the remote; the last one gone leaves the focus somewhere ---------------
pick += ["Delete download", "Delete download"]
w._tv_action("red")
until(lambda: d.find("a1b2c3d4", "movie", "9000") is None)
w._dl_tick()
out["deleted"] = [n for n, _s, _f in states()]
pick.append("Cancel download")
w._tv_action("red")
w._dl_tick()
out["empty"] = [lib.grid.count(), lib.note.text(), page.focus_widget() is lib.cats, red()]

# -- a series from its poster, an episode's season -------------------------------------------
ser = page.show_screen("series")
until(lambda: ser.grid.count() == 1)
page.set_focus(ser.grid)
w._tv_action("red")
out["series_menu"] = asked[-1]
w._tv_action("ok")
until(lambda: ser.episodes.count() == 2)
out["episode_red"] = red()
go.clear()
pick.append("Download this season")
w._tv_action("red")
out["episode_menu"] = asked[-1]
out["season"] = [(j.kind, j.stream_id, j.meta.get("series_title")) for j in d.jobs()]
out["season_said"] = said[-1]
for j in d.jobs():
    d.cancel(j.id)
go.set()

# -- a search result, a row of Continue watching ------------------------------------------------
sea = page.show_screen("search")
sea.set_text("film 2")
until(lambda: any(sh.tiles() for sh in sea.shelves))
page.set_focus(sea.shelves[0].tiles()[0])
out["search_red"] = red()
got = w._tv_dl_continue({"_kind": "episode", "_key": "512", "name": "Del 2",
                         "_url": "http://x.invalid/series/u/p/512.mkv",
                         "_series_ctx": dict(shows[0])})
out["continue"] = [got[0], got[1]["id"], got[1]["container_extension"], got[2]["series_id"]]
out["continue_other"] = w._tv_dl_continue({"_kind": "local", "_key": "/x"})

# -- while viewing privately: said, never downloaded; a kids profile only its lists' -------------
real_private = privacy.private
privacy.private = lambda: True
n = len(asked)
w._tv_action("red")
out["private"] = [len(asked) == n, said[-1], len(d.jobs())]
privacy.private = real_private
w._dl_allowed = lambda *a, **k: False
page.refresh_red()
w._tv_action("red")
out["kids"] = [len(asked) == n, red()]
del w._dl_allowed

# -- a name is words, never markup, and never wider than the page ---------------------------------
flash("<b>x</b> " + "long " * 200)
pump(3)
out["flash"] = [page.flash_lbl.textFormat().name, page.flash_lbl.x() >= 0]
w._dl_shutdown()
print("RESULT" + json.dumps(out), flush=True)
os._exit(0)
"""


@pytest.fixture(scope="module")
def seen(tmp_path_factory):
    pytest.importorskip("PyQt6.QtWidgets")
    home = tmp_path_factory.mktemp("tv-downloads")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    for var in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        env.pop(var, None)
    for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        env[var] = str(home / var.lower())
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=ROOT, env=env,
                         capture_output=True, text=True, timeout=300)
    if out.stdout.startswith("SKIP"):
        pytest.skip(out.stdout.strip())
    line = next((ln for ln in out.stdout.splitlines() if ln.startswith("RESULT")), None)
    assert line, out.stdout[-2000:] + out.stderr[-4000:]
    return json.loads(line[6:])


def test_the_red_key_names_what_it_does_where_the_focus_is(seen):
    assert seen["home_red"] == seen["cats_red"] == "Favorite"
    assert seen["film_red"] == seen["episode_red"] == seen["search_red"] == "Download"


def test_a_film_is_downloaded_with_the_red_key(seen):
    assert seen["film_menu"] == ["Film 0", "", ["Download", "Close"]]
    assert seen["film_said"] == ["Added to downloads: Film 0"]
    title, about, words = seen["running_menu"]
    assert title == "Film 0" and about.startswith("Downloading")
    assert words == ["Pause download", "Cancel download", "Close"]


def test_those_to_come_stand_first_with_how_they_go(seen):
    (one, state, frac), (two, waits, none) = seen["coming"]
    assert (one, two) == ("Film 0", "Film 1")
    assert "%" in state and 0 < frac < 1 and waits and none is None
    assert seen["words"][0].startswith("Film 0, Downloading")
    assert seen["in_place"] == [True, True]     # never set anew while nothing came or went


def test_ok_on_one_to_come_asks_what_to_do_and_plays_nothing(seen):
    assert "Pause download" in seen["waiting_menu"][2]
    assert seen["paused"] == "Download paused" and seen["never_played"] == []


def test_one_that_is_done_keeps_the_focus_and_plays(seen):
    rows, current = seen["done"]
    assert current == "Film 0" and ["Film 0", None, None] in rows
    assert seen["done_said"] == "Downloaded: Film 0" and seen["played"] == ["Film 0"]


def test_deleted_with_the_remote(seen):
    assert seen["deleted"] == ["Film 1"]
    count, note, on_cats, red = seen["empty"]
    assert count == 0 and on_cats and red == "Favorite" and "Download" in note


def test_a_series_and_a_season(seen):
    assert seen["series_menu"] == ["Huset", "", ["Download all episodes", "Close"]]
    assert seen["episode_menu"][2] == ["Download", "Download this season",
                                       "Download all episodes", "Close"]
    assert seen["season"] == [["episode", "511", "Huset"], ["episode", "512", "Huset"]]
    assert seen["season_said"] == "2 episodes added to downloads"


def test_a_row_of_continue_watching(seen):
    assert seen["continue"] == ["episode", "512", "mkv", 77]
    assert seen["continue_other"] is None


def test_private_viewing_and_a_kids_profile(seen):
    asked_nothing, said, queued = seen["private"]
    assert asked_nothing and "privately" in said and queued == 0
    assert seen["kids"] == [True, "Favorite"]


def test_a_title_flashed_is_plain_words_inside_the_page(seen):
    assert seen["flash"] == ["PlainText", True]
