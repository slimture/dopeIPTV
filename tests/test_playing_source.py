"""What plays goes on by itself after a switch to another source - its next
episode, its archive, its way back to live - and every address, mark and
point is its own source's (ui/playing_source.py): the same number in the
source in use is another title. The real window, the player's play() left out."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_START = r"""
import os, sys, json, tempfile, time
from types import SimpleNamespace as N
from PyQt6.QtCore import QSettings
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tempfile.mkdtemp())
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])
from dopeiptv.core import nerd
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.i18n import tr
from dopeiptv.providers.client import make_client
from dopeiptv.ui import main_window as mw

s = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
s.setValue("playlists", json.dumps([
    {"id": p, "name": p.upper(), "kind": "xtream", "server": "http://%s.invalid" % p,
     "username": "u" + p, "password": "p" + p} for p in ("a", "b")] + EXTRA))
s.setValue("active_playlist", FIRST)
store = PlaylistStore(s)
w = mw.MainWindow(make_client(store.active()), s, store)
if w.player is None:
    print("SKIP: no embedded player here")
    os._exit(0)
w.refresh_playlist = lambda *a, **k: None
w._ask_resume = lambda at: at
played = []


def play(url, title, *a, **k):
    played.append(url)
    w.player.current_url = url
    return True


w.player.play = play
w.player.isVisible = lambda: True
w.wake.acquire = w.wake.release = lambda *a, **k: None


def until(what, seconds=30.0):
    end = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < end, (played, w.count_lbl.text())
        app.processEvents()
        time.sleep(0.005)


def switch(pid):
    w._use_source(pid, make_client(store.get(pid)))
    assert store.active_id == pid


EPS = [{"id": str(n), "name": "Episode %d" % n, "season": 1, "episode_num": n,
        "container_extension": "mkv"} for n in (11, 12, 13)]
SHOW = {"series_id": 7, "name": "Show"}


def episode(n):
    w.series_ctx = SHOW
    w._ep_queue_override, w._ep_index_override = EPS, n
    w._start_playback(w.client.episode_url(EPS[n]["id"], "mkv"), EPS[n]["name"], None, EPS[n]["id"],
                      "episode", item=EPS[n])
    w.series_ctx = None


def slow(c, lost=()):
    # *c* as a portal: a link waits on the network the first time it is asked
    # for, and the window's own thread may never be the one that waits.
    import threading
    gate, asked, ready = threading.Event(), [], {}

    def wait(name, make):
        def ask(i, ext=None):
            if (name, i) not in ready:
                assert threading.current_thread() is not threading.main_thread(), "the window waits"
                asked.append(i)
                assert gate.wait(30)
                if i in lost:
                    return ""
                ready[(name, i)] = make(i, ext)
            return ready[(name, i)]
        return ask
    c.episode_url, c.vod_url = wait("episode_url", c.episode_url), wait("vod_url", c.vod_url)
    c.link_ready = lambda name, i: name == "live_url" or (name, i) in ready
    return gate, asked


def settle(what=lambda: True):
    # Until the links asked for are in, and what came of them is done.
    until(lambda: not w._links_waiting and what())


ROW = {"stream_id": 7, "name": "News", "tv_archive": 1, "tv_archive_duration": 3}
A, B = "http://a.invalid:80/", "http://b.invalid:80/"
"""

_CASES = {
    "the_same_source_is_as_ever": r"""
from dopeiptv.ui import playing_source
playing_source.start = playing_source.advance = None
episode(0)
w._advance_episode(1)
assert played == [w.client.episode_url(n, "mkv") for n in ("11", "12")], played
assert w._failover_source is None and w._playing_src[0] == "a"
switch("b")
switch("a")                                 # back again: nothing special about it
w._advance_episode(1)
assert played[-1] == w.client.episode_url("13", "mkv"), played
w.play_live_channel(ROW)
w._on_timeshift_seek(60)
assert "/timeshift/ua/pa/" in played[-1] and w._last_playback["item"] is ROW, played
w._on_timeshift_seek(0)
assert played[-1] == w.client.live_url(7, "ts"), played
""",
    "the_next_episode_is_its_own_sources": r"""
episode(0)
mine, resume = w.client, w.resume
switch("b")
w.player.playback_position, w.player.playback_duration = lambda: 3550.0, lambda: 3600.0
w.player.progress_percent = lambda: 98.0
marks, kept = [], []
w.watched.mark_episode_local_by_stream = lambda i, source=None: marks.append((i, source))
record = resume.record
resume.record = lambda *a, **k: (kept.append(a[1]), record(*a, **k))
w.resume.record = lambda *a, **k: kept.append("b's")
w.player.finished.emit()
assert played[-1] == mine.episode_url("12", "mkv"), played
assert marks and set(marks) == {(11, "a")}, marks
assert kept and set(kept) == {"11"}, kept
assert w._playing_src[0] == "a" and w._conn_player_source() == "a"
assert w._playing_resume is resume
assert nerd.source()["_server"] == "http://a.invalid", nerd.source()
assert not [h for h in w.history.items() if h.get("_key") == "12"]
w._advance_episode(1, ask=False)            # the phone's, the media keys', TV mode's
assert played[-1] == mine.episode_url("13", "mkv"), played
w._advance_episode(-1)
assert played[-1] == mine.episode_url("12", "mkv"), played
w.play_live_channel(ROW)                    # one picked in the source in use
assert played[-1] == w.client.live_url(7, "ts") and w._playing_src[0] == "b", played
assert nerd.source()["_server"] == "http://b.invalid"
""",
    "a_portals_next_episode_never_holds_the_window": r"""
episode(0)
mine = w.client
real = [mine.episode_url(e["id"], "mkv") for e in EPS]
gate, asked = slow(mine, lost=("13",))
mine.slow_links = True
assert w._advance_episode(1, ask=False) is True and played == real[:1], "the phone is told it goes on"
assert w._advance_episode(1, ask=False) is True         # pressed once more while it waits
gate.set()
settle(lambda: len(played) > 1)
assert played == real[:2], played                       # one step
gate.clear()
none = []
assert w._advance_episode(1, fail=lambda: none.append(1)) is True
gate.set()
settle(lambda: none)
assert played == real[:2], played                       # no link: said, nothing opened
""",
    "a_portals_next_episode_is_no_more_once_something_else_was_done": r"""
def begin():
    episode(0)
    c = w.client
    c.__dict__.pop("episode_url", None)
    c.__dict__.pop("vod_url", None)
    gate, asked = slow(c)
    c.slow_links = True
    assert w._advance_episode(1) is True
    until(lambda: asked)
    return gate


for other in (lambda: w._on_player_stopped(), lambda: switch("b"), lambda: w.play_live_channel(ROW)):
    gate = begin()
    other()
    before = list(played)
    gate.set()
    settle()
    for _ in range(20):
        app.processEvents()
    assert played == before, (other, played)
    w.client.slow_links = False
    w.client.__dict__.pop("episode_url", None)
""",
    "a_portals_next_episode_after_a_switch": r"""
episode(0)
mine = w.client
want = mine.episode_url("12", "mkv")
gate, asked = slow(mine)
mine.slow_links = True
switch("b")
assert w._advance_episode(1) is True
gate.set()
settle(lambda: len(played) > 1)
assert played[-1] == want and w._playing_src[0] == "a", played
""",
    "what_else_plays_a_portals_title_waits_for_it_too": r"""
film = {"stream_id": 31, "name": "Film", "container_extension": "mkv"}
c = w.client
want = [c.vod_url(31, "mkv"), c.episode_url("12", "mkv")]
gate, asked = slow(c)
c.slow_links = True
assert w._pb_play_movie(film) is True                   # the phone's
gate.set()
settle(lambda: played)
assert played == want[:1], played
gate.clear()
w._sp_start_once = ("12", 42.0)                         # the phone's "from where I was"
w._play_continue_episode({**EPS[1], "_series_ctx": SHOW})
w._sp_start_once = None
starts = []
real = w._start_playback
w._start_playback = lambda *a, **k: (starts.append(w._sp_start_once), real(*a, **k))
gate.set()
settle(lambda: len(played) > 1)
assert played == want and starts == [("12", 42.0)], (played, starts)
assert w._last_playback["series_ctx"] == SHOW, w._last_playback
""",
    "a_window_of_its_own_is_of_the_source_in_use": r"""
episode(0)
assert w._ow_same("episode", "11")
last = dict(w._last_playback)
assert len(w._ow_episode_list(last, "a", False)["items"]) == 3
gate, asked = slow(w.client)
w.client.slow_links = True
import threading
gate.set()
t = threading.Thread(target=w.client.episode_url, args=("11", "mkv"))
t.start()
t.join()                                                # the one that plays: its link is in
assert w._ow_episode_list(last, "a", False) is None     # never asked for from here
switch("b")
assert not w._ow_same("episode", "11")                  # b's 11 is another title
""",
    "a_film_cast_from_a_portal_waits_for_its_address": r"""
c = w.client
want = c.episode_url("12", "mkv")
gate, asked = slow(c)
c.slow_links = True
told = []
real = w._stream_for
w._stream_for = lambda it: (told.append((real(it), w.series_ctx)), ("", ""))[1]
w.mode = "series"
w.series_ctx = SHOW
w._open_cast_dialog(EPS[1])
w.series_ctx = None
until(lambda: asked)
gate.set()
settle(lambda: len(told) > 1)
assert told[-1][0][0] == want and told[-1][1] == SHOW, told
""",
    "its_number_in_the_source_in_use_is_another_title": r"""
film = {"stream_id": 31, "name": "Film", "container_extension": "mkv"}
opened = []
w._open_series_page = lambda s, **k: opened.append(s)
w._pane_may_follow = lambda: True
paint = w.listw.itemDelegate()
w._start_playback(w.client.vod_url(31, "mkv"), "Film", None, 31, "movie", item=film)
assert paint._is_playing(film, "vod") and w._now_key("vod") == "31"
switch("b")
theirs = {"stream_id": 31, "name": "Another film"}
assert not paint._is_playing(theirs, "vod") and w._now_key("vod") == ""
assert w._mitt_keys() == {"a|vod:31", "|vod:31"}, w._mitt_keys()
switch("a")
assert paint._is_playing(film, "vod") and w._now_key("vod") == "31"
episode(0)
switch("b")
assert w._advance_episode(1) is True
for _ in range(20):
    app.processEvents()
w._jump_to_now_playing()
assert not opened, ("b's series with that number", opened)
switch("a")
w._jump_to_now_playing()
assert opened == [SHOW], opened
""",
    "a_removed_source_is_not_replaced_by_the_one_in_use": r"""
episode(0)
switch("b")
store.remove("a")
before = list(played)
assert w._advance_episode(1) is False
assert played == before, played
assert tr("sa_no_address", name="Episode 12") in [*w.notices.said(), w.count_lbl.text()]
""",
    "its_archive_and_back_to_live": r"""
w.play_live_channel(ROW)
mine = w.client
switch("b")
w.xmltv = N(programmes_in=lambda *a: 1 / 0, current_programme=lambda *a: 1 / 0)
w._on_timeshift_seek(60)
assert "//a.invalid" in played[-1] and "/ua/pa/" in played[-1] and "shift" in played[-1], played
assert w._playing_catchup and w._playing_src[0] == "a" and w._last_playback["item"] is ROW
first = played[-1]
assert w._try_next_ts_candidate()           # another way of writing the address
assert played[-1] != first and "//a.invalid" in played[-1], played
assert w._playing_src[0] == "a"
w._mark_ts_broken(ROW)
assert "7" in w._ts_broken_set("a") and "7" not in w._ts_broken_set(), "learnt of the wrong source"
w._on_timeshift_seek(0)
until(lambda: played[-1] == mine.live_url(7, "ts"))
assert w._conn_player_source() == "a"
""",
    "the_red_key_keeps_it_among_its_own": r"""
w.play_live_channel(ROW)
switch("b")
w._tv_toggle_favorite(w._playing_item)
assert not w.favs.is_favorite(7)
switch("a")
assert w.favs.is_favorite(7)
""",
}

_PORTAL = r"""
from tests.test_stalker_archive import MAC, NOW, ArchivePortal, prog_at
portal = ArchivePortal()
EXTRA = [{"id": "p", "name": "Portal", "kind": "stalker", "mac": MAC,
          "server": portal.url + "/stalker_portal/c/"}]
FIRST = "p"
"""

_PORTAL_CASE = r"""
it = next(r for r in w.client.live_streams(None) if r["stream_id"] == 11)
w.play_live_channel(it)
until(lambda: played)
logins = len(portal.of("handshake"))
switch("b")
w._play_timeshift(it, back_min=180)
until(lambda: len(played) == 2)
assert played[-1].startswith(portal.url + "/archive/"), played
assert w._playing_src[0] == "p" and w._ts_from_portal
w.play_live_channel(it)
until(lambda: len(played) == 3)
assert played[-1].startswith(portal.url), played
assert len(portal.of("handshake")) == logins, "logged in once more"
"""


def _run(code: str, tmp_path) -> None:
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", HOME=str(tmp_path), PYTHONPATH=os.pathsep.join(
        [ROOT, *filter(None, [os.environ.get("PYTHONPATH")])]))
    for var in ("CONFIG", "CACHE", "DATA", "STATE"):
        env[f"XDG_{var}_HOME"] = str(tmp_path / var.lower())
    r = subprocess.run([sys.executable, "-c", code + "\nprint('OK')\nos._exit(0)\n"],
                       cwd=ROOT, env=env, capture_output=True, text=True, timeout=180)
    if r.stdout.startswith("SKIP"):
        pytest.skip(r.stdout.strip())
    assert r.stdout.strip().endswith("OK"), (r.stdout + r.stderr)[-3000:]


@pytest.mark.parametrize("name", sorted(_CASES))
def test_after_a_switch(name, tmp_path):
    _run("EXTRA, FIRST = [], 'a'\n" + _START + _CASES[name], tmp_path)


def test_a_portal_is_asked_with_the_login_it_has(tmp_path):
    _run(_PORTAL + _START + _PORTAL_CASE, tmp_path)
