"""A film, an episode or an archive stretch whose connection drops in the
middle is never taken for its end (ui/mw_title_drop.py, mw_timeshift's
_ts_go_on): on from where it was, no next episode; and a channel after a film
opens once the film's own connection is closed."""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from types import SimpleNamespace as N

import pytest

from dopeiptv.core import dvr_ingest as di
from tests.test_fullscreen_wayland import ROOT, desktop  # noqa: F401 - the fixture
from tests.test_home_watch import _PRE, _child
from tests.test_link_real import clips  # noqa: F401 - the fixture


@pytest.mark.parametrize("key, url, at, whole, broke", [
    ("movie:1", "http://h/a.mkv", 600, 6000, True),
    ("episode:1", "https://h/a.mkv", 600, 1500, True),
    ("movie:1", "http://h/a.mkv", 5750, 6000, False),       # the last 5 %
    ("episode:1", "http://h/a.mkv", 275, 300, False),       # the last 30 s
    ("movie:1", "http://h/a.mkv", 600, 0, False),           # its length not known
    ("movie:1", "/films/a.mkv", 600, 6000, False),
    ("live:1", "http://h/1.ts", 600, 6000, False),
    ("local:1", "http://h/a.mkv", 600, 6000, False),
    (None, "http://h/a.mkv", 600, 6000, False),
])
def test_what_broke_off_and_what_ended(key, url, at, whole, broke):
    pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.media.embedded import EmbeddedPlayer
    p = N(_play_args=(url, "t", 0.0, {"buffer_key": key}), _loop_this=False, current_url=url,
          playback_duration=lambda: whole, playback_position=lambda: at)
    assert (EmbeddedPlayer._broke_off(p) is not None) == broke


def _dropped_film(monkeypatch):
    """A film that dropped, opened again: the window's part alone, its
    timers by hand (``due``: runs the last one set)."""
    pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtCore import QObject

    from dopeiptv.ui import mw_title_drop as td
    timers, opened, said = [], [], []
    monkeypatch.setattr(td, "QTimer", N(singleShot=lambda ms, fn: timers.append((ms, fn))))
    monkeypatch.setattr(td, "tell", lambda *_a: None)

    class Window(td._TitleDropMixin, QObject):
        series_ctx = None
        _save_resume_position = _set_status = lambda *_a, **_k: None
        _auto_reconnect_live = lambda self: True
        _offline = lambda self: False
        _show_stream_error = lambda self, text: said.append(text)

        def _start_playback(self, url, *_a, **_k):
            opened.append(url)
            self._last_playback = dict(self._last_playback)
            self.player.current_url = url
            self.player._frame_told = self.player._user_paused = False

    w = Window()
    w._last_playback = {"key": "m1", "kind": "movie", "url": "http://h/a.mkv", "title": "T",
                        "icon_url": ""}
    w.player = N(current_url="http://h/a.mkv", _frame_told=True, _user_paused=False,
                 at_drop=lambda: False, set_overlay_info=lambda *_a: None)
    w._title_drop = td.Drop("m1", "movie", 600.0, time.monotonic(), w._last_playback, 1)
    w._title_reopen(w._title_drop)

    def due():
        ms, fn = timers.pop()
        assert not timers
        fn()
        return ms
    return w, opened, said, timers, due


def test_a_film_paused_while_it_was_opened_again_stays_paused(monkeypatch):
    w, opened, said, timers, due = _dropped_film(monkeypatch)
    w.player._user_paused = True
    for _ in range(3):              # however long the pause
        due()
    assert len(opened) == 1 and w.player._user_paused and not w._title_drop.waiting
    # Played again: a whole wait of its own before it counts as failed.
    w.player._user_paused = False
    due()
    assert not w._title_drop.waiting
    due()
    assert w._title_drop.waiting, "nothing came of it: counted as failed"


def test_a_paused_film_whose_picture_came_after_play_is_left_alone(monkeypatch):
    w, opened, said, timers, due = _dropped_film(monkeypatch)
    w.player._user_paused = True
    due()
    w.player._user_paused, w.player._frame_told = False, True
    due()
    assert not timers and len(opened) == 1 and not w._title_drop.waiting


def test_a_silent_try_that_is_not_paused_still_counts_as_failed(monkeypatch):
    w, opened, said, timers, due = _dropped_film(monkeypatch)
    due()
    assert w._title_drop.waiting and len(timers) == 1


def test_a_paused_film_whose_try_fails_waits_for_play(monkeypatch):
    w, opened, said, timers, due = _dropped_film(monkeypatch)
    timers.clear()
    w.player._user_paused = True
    assert w._title_failed()
    assert not timers and said and len(opened) == 1
    assert w._title_resume() and len(opened) == 2, "Play goes on from there"


def test_a_pause_of_another_title_ends_the_wait(monkeypatch):
    w, opened, said, timers, due = _dropped_film(monkeypatch)
    w.player._user_paused = True
    w._last_playback = {"key": "m2", "kind": "movie", "url": "x"}
    due()
    assert not timers and len(opened) == 1


def test_the_buffer_waits_for_a_file_on_its_way_out(monkeypatch):
    opened = []

    def opener(src, url, **kw):
        opened.append(time.monotonic())
        raise OSError("enough")
    monkeypatch.setattr(di.Ingest, "_open_source", staticmethod(opener))
    leaving, other = di.Leaving("http://h.test:80/film.mkv"), di.Leaving("http://else.test/a")
    from tests.test_one_connection import Store
    i = di.Ingest("http://h.test:80/1.ts", Store())
    threading.Timer(0.4, leaving.gone).start()
    began = time.monotonic()
    i.start()
    try:
        assert di.wait_until(lambda: opened, 3) and opened[0] - began >= 0.35
    finally:
        i.stop(wait=3)
        leaving.gone()
        other.gone()
    assert not di._LEAVING


def test_the_provider_is_let_go_before_the_buffer_hears_it():
    import socket

    from tests.own_player import CLIP, playing_core, plays, until
    core = playing_core()
    closed: list = []

    def serve(told):
        listener = socket.create_server(("127.0.0.1", 0))

        def one(c):
            with c, open(CLIP, "rb") as f:
                c.recv(4096)
                c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n\r\n" + f.read())
                while True:
                    try:
                        if not c.recv(1024):
                            break
                    except OSError:
                        break
                told.append(time.monotonic())

        def go():
            while True:
                try:
                    threading.Thread(target=one, args=(listener.accept()[0],), daemon=True).start()
                except OSError:
                    return
        threading.Thread(target=go, daemon=True).start()
        return listener

    far, near = serve(closed), serve([])
    ended: list = []

    @core.event_callback("end-file")
    def _ended(_evt):
        time.sleep(0.05)            # the server's own thread notes the close meanwhile
        ended.append(bool(closed))
    try:
        core.loadfile(f"http://localhost:{far.getsockname()[1]}/a.ts")
        assert plays(core)
        closed.clear()
        core.loadfile(f"http://127.0.0.1:{near.getsockname()[1]}/b.ts")
        assert until(lambda: ended) and ended[0]
    finally:
        core.terminate()
        far.close()
        near.close()


def test_the_archive_goes_on_where_it_dropped(tmp_path_factory):
    assert _child(_PRE + r"""
w._hs_paired = lambda: None
w._timeshift_days = lambda it: 3
w._effective_ts_minutes = lambda it: 3 * 1440
w.client.timeshift_urls = lambda sid, when, minutes: [f"http://192.0.2.1/{int(when.timestamp())}.ts"]
probed, started, live = [], [], []
w._probe_ts_candidates = lambda urls: (probed.append(1), (urls[0], False))[1]
w._start_playback = lambda url, *a, **k: started.append(int(url.split("/")[-1][:-3]))
w.play_live_channel = lambda it: live.append(1)
pos = [0.0]
player.playback_position = lambda: pos[0]
player.playback_duration = lambda: 3600.0
now = time.time()
prog = {"start_timestamp": now - 7200, "stop_timestamp": now - 3600, "title": "P"}
w._play_timeshift(ROW[1], prog=prog)
wait_for(lambda: started)
w._playing_catchup, w._last_playback = True, {"kind": "live", "item": ROW[1], "key": 1}
first = started[0]
def ended(at):
    started.clear(); probed.clear(); live.clear(); pos[0] = float(at)
    w._on_player_finished()
ended(1200)
assert started and abs(started[0] - (first + 1200)) < 3 and not probed and not live, (started, first)
assert w._ts_program_start == prog["start_timestamp"], "the bar keeps the whole programme"
# The bar begins where the archive does: at the second the address says, or
# the minute where it says no more than that.
assert int(w._ts_segment_start) == started[0]
ended(2350)
assert started and abs(started[0] - prog["stop_timestamp"]) < 3 and not live, "its real end: on with the next"
assert w._ts_program_start is None, "one the guide does not know: the live timeline"
exact, w.client.timeshift_urls = w.client.timeshift_urls, lambda sid, when, minutes: [
    f"http://192.0.2.1/{int(when.timestamp()) // 60}.ts"]
off = {"start_timestamp": now // 60 * 60 - 7170, "stop_timestamp": now - 3600, "title": "Q"}
started.clear(); w._play_timeshift(ROW[1], prog=off); wait_for(lambda: started)
assert w._ts_segment_start == started[0] * 60 == off["start_timestamp"] - 30, w._ts_segment_start
w.client.timeshift_urls = exact
started.clear()
# A gap in the archive: the same place again and again is its end.
w._play_timeshift(ROW[1], prog=prog); wait_for(lambda: started)
ended(600)
for _ in range(3):
    if live: break
    w._ts_segment_start -= 600      # it got nowhere: the same place
    ended(600)
assert live and not started
w.settings.setValue("auto_reconnect_live", "false")
w._ts_went_on = None
w._play_timeshift(ROW[1], prog=prog); wait_for(lambda: started)
ended(1200)
assert live and not started
# Asked for up to now and watched to its end: what was sent meanwhile is
# played on, whatever the reconnect says - live only close behind it.
w._ts_went_on = None
started.clear(); w._play_timeshift(ROW[1], back_min=10); wait_for(lambda: started)
first = started[0]
w._ts_segment_start -= 600; w._ts_segment_end -= 600        # ten minutes later
ended(600)
assert started and abs(started[0] - first) < 3 and not live, (started, first)
w._ts_segment_start = time.time() - 640
ended(600)
assert live and not started
# A step on the bar of a programme on the air stops short of now, and
# begins at the very second where the archive can be wound.
from types import SimpleNamespace
seen = []
w._start_playback = lambda url, *a, **k: (started.append(url), seen.append(k.get("start_at", 0.0)))
w.client.timeshift_urls = lambda sid, when, minutes: [f"http://192.0.2.1/{int(when.timestamp()) // 60}.ts"]
air = {"start_timestamp": now // 60 * 60 - 600, "stop_timestamp": now + 3000, "title": "R"}
for winds in (True, False):
    player.video.mpv = SimpleNamespace(seekable=winds)
    started.clear(); w._play_timeshift(ROW[1], prog=air); wait_for(lambda: started)
    pos[0] = 5.0
    started.clear(); seen.clear(); w._seek_program(130); wait_for(lambda: started)
    assert seen == [10.0 if winds else 0.0], (winds, seen)
    started.clear(); w._seek_program(3000); wait_for(lambda: started)
    assert int(started[0].split("/")[-1][:-3]) * 60 <= time.time() - 60, started
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
""", tmp_path_factory)


_ARCHIVE = _PRE + r"""
import threading
from dopeiptv.core import connections
from dopeiptv.core.connections import Use
w._hs_paired = lambda: None
w._timeshift_days = lambda it: 9
w._effective_ts_minutes = lambda it: 9 * 1440
w.client.timeshift_urls = lambda sid, when, minutes: [
    f"http://192.0.2.1/{f}/{int(when.timestamp())}.ts" for f in "abc"]
looked, started, live, shown, dead = [], [], [], [], []
class Held:
    def __init__(self): self.go = threading.Event(); self.answer = None
held = Held()
def look(urls):
    looked.append(list(urls)); held.go.wait(5); return held.answer(urls)
w._probe_ts_candidates = look
def start(url, *a, **k):
    started.append(url); w._playing_catchup = True; player.current_url = url
w._start_playback = start
w.play_live_channel = lambda it: live.append(1)
w._mark_ts_broken = lambda it: dead.append(1)
player.playback_position = lambda: 0.0
held_now, cap = [1], [None]
w._conn_uses = lambda *a, **k: [Use("player", w._conn_source(), "http://192.0.2.1/1.ts")] * held_now[0]
w._conn_cap = lambda account: cap[0]
LIVE = {"kind": "live", "item": ROW[1], "key": 1, "url": "http://192.0.2.1/1.ts"}
def reset():
    for x in (looked, started, live, dead): x.clear()
    held.go.clear(); player.current_url = LIVE["url"]; w._last_playback = dict(LIVE)
    w._playing_catchup = False; w._reconnect_off = False
def back(minutes): w._play_timeshift(ROW[1], back_min=minutes)
def settle():
    held.go.set()
    end = time.monotonic() + 0.5
    while time.monotonic() < end:
        app.processEvents(); time.sleep(0.01)
"""


def test_the_archive_is_never_looked_for_over_a_second_connection(tmp_path_factory):
    src = _ARCHIVE + r"""
# What plays holds the account and its limit is full, or not known: no look.
for cap[0] in (None, 1):
    reset(); back(120)
    assert started and not looked, cap
# Another format plays: it is asked first the next time.
assert started[0].split("/")[3] == "a"
w._ts_candidate_started = time.monotonic()
w._playback_error("no")
assert [u.split("/")[3] for u in started] == ["a", "b"]
w._ts_format_plays()
reset(); back(60)
assert started[0].split("/")[3] == "b" and not looked
# None plays: looked for less far back, now that nothing holds the account.
held.answer = lambda urls: (None, True)
held_now[0] = 1
w._ts_candidate_started = time.monotonic()
conn = w._conn_uses
w._conn_uses = lambda *a, **k: conn() if player.current_url else []
for _ in range(3):
    w._playback_error("no")
assert len(started) == 3, started
wait_for(lambda: looked); settle(); wait_for(lambda: live)
assert live, "the channel's live picture is put back"
# Room for one more, said by the provider: looked for beside it, as ever.
reset(); w._conn_uses = conn; cap[0] = 2
held.answer = lambda urls: (urls[0], False)
back(120); wait_for(lambda: looked)
assert not started
settle(); wait_for(lambda: started)
assert started
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
"""
    assert _child(src, tmp_path_factory)


def test_an_archive_found_late_never_starts_over_what_was_picked_since(tmp_path_factory):
    src = _ARCHIVE + r"""
cap[0] = 2
held.answer = lambda urls: (urls[0], False)
for since in ("channel", "film", "stop", None):
    reset(); back(120); wait_for(lambda: looked)
    if since == "channel": w._last_playback = dict(LIVE, key=2)
    if since == "film": w._last_playback = {"kind": "movie", "key": 1}
    if since == "stop": w._reconnect_off = True
    settle(); wait_for(lambda: started) if since is None else None
    assert bool(started) == (since is None), (since, started)
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
"""
    assert _child(src, tmp_path_factory)


def test_offline_mode_waits_for_a_channel_between_two_tries(tmp_path_factory):
    src = _ARCHIVE + r"""
LIVE["url"] = "http://tv.example.com/1.ts"
reset()
w._playing_group, w._diag_shown = "live", False
assert w._off_network_plays()
player.current_url = None               # between two tries of the reconnect
assert w._off_network_plays()
w._diag_shown = True                    # given up for good
assert not w._off_network_plays()
w._slow_reconnect_armed = True          # said why, and tried again in a while
assert w._off_network_plays()
print("RESULT" + json.dumps(True), flush=True)
os._exit(0)
"""
    assert _child(src, tmp_path_factory)


@pytest.fixture(scope="module")
def real(desktop, clips, tmp_path_factory):  # noqa: F811
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc=size=320x180:rate=25:duration=120", "-c:v", "mpeg4", "-b:v", "300k",
                    "-movflags", "+faststart", str(clips / "film.mp4")], check=True, timeout=60)
    runs = {}
    for name in ("film", "episode", "zap"):
        home = tmp_path_factory.mktemp(name)
        runs[name] = (home, subprocess.Popen(
            [sys.executable, str(ROOT / "tests" / "link_rig" / "film.py"), str(clips), name],
            env={**desktop, "HOME": str(home)}, cwd=ROOT, stdout=subprocess.PIPE,
            stderr=open(home / "err", "wb"), text=True))
    got = {}
    for name, (home, p) in runs.items():
        try:
            out, _ = p.communicate(timeout=150)
        except subprocess.TimeoutExpired:
            p.kill()
            out, _ = p.communicate()
        for line in out.splitlines():
            if line.startswith('{"scene"'):
                got[json.loads(line)["scene"]] = json.loads(line)
        got["err " + name] = (home / "err").read_text(errors="replace")[-3000:]
    return got


@pytest.mark.parametrize("name, key", [("film", "f1"), ("episode", 1)])
def test_a_title_goes_on_where_its_connection_dropped(real, name, key):
    got = real.get(name)
    assert got, real["err " + name]
    assert got["fell"] and got["at_once"] and got["key"] == key and got["plays"], got
    assert abs(got["at"] - got["where"]) < 12 and not got["asked"], got
    assert len(set(got["started"])) == 1, "never the next episode"


def test_an_episode_played_to_its_end_still_goes_on_to_the_next(real):
    got = real.get("end")
    assert got and got["key"] == 2, real.get("err episode")


def test_a_channel_after_a_film_never_has_two_connections(real):
    got = real.get("zap")
    assert got, real["err zap"]
    i = max(n for n, x in enumerate(got["live"]) if x[:3] == ["open", "client", 1] and x[3])
    assert got["live"][i][3] == 1, got["live"]
