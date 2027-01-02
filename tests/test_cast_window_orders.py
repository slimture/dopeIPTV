"""The window's side of a cast that starts, is stopped, or never starts:
real window, real cast window, the real hub on pretend Chromecasts
(tests/cast_world.py). What the TV plays, what the window says it plays and
what is kept and reported of it are the same thing."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_START = r"""
import os, sys, tempfile, threading, time
from types import SimpleNamespace as NS
from PyQt6.QtCore import QSettings, QTimer
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tempfile.mkdtemp())
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.providers import casting, chromecast as cc_mod
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import cast_dialog, main_window as mw, mw_cast
from tests.cast_world import Chromecast, World

s = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
w = mw.MainWindow(DemoClient(), s, PlaylistStore(s))
if w.player is None:
    print("SKIP: no embedded player here")
    sys.exit(0)
w.show()


def until(what, seconds=15.0):
    end = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < end, what
        app.processEvents()
        time.sleep(0.005)


quick = NS(sleep=lambda n: time.sleep(n / 50), monotonic=time.monotonic, time=time.time)
cc_mod.time = quick
world = World()
tvs = {n: Chromecast(world, n) for n in ("Kitchen", "Living room")}
cc_mod._discover = lambda: []
cc_mod._resolve_redirects = lambda url: (url, "video/mp4")
cc_mod._probe_codecs = lambda url: []
cc_mod.CastBridge.available = staticmethod(lambda: False)
hub = casting.CastHub()
hub.chromecast.devices = list(tvs.values())
hub.scan = lambda: sorted(tvs)
hub.dlna.scan = hub.kodi.scan = lambda *a: []
w.cast = hub
calls = []
# Cleared, a cast stands at its start until hub_starting() has seen it: on a
# busy computer a whole one could pass between two looks.
hold = threading.Event()
hold.set()
sent = hub.cast


def counted(*a, **k):
    calls.append(1)
    try:
        hold.wait(20)
        return sent(*a, **k)
    finally:
        calls.pop()


hub.cast = counted
w._choice_dialog = lambda *a, **k: 0
w._conn_ok_cast = lambda *a, **k: True
w._links_later = lambda *a, **k: False
w._ask_resume = lambda at: at
w.client.vod_url = lambda i, e=None: "http://192.0.2.9/movie/u/p/%s.mp4" % i
w.client.live_url = lambda i, e="ts": "http://192.0.2.9/live/u/p/%s.%s" % (i, e)
w.client.episode_url = lambda i, e=None: "http://192.0.2.9/series/u/p/%s.mp4" % i
cast_dialog.probe_tracks = lambda url: {"duration": 7000.0}
from dopeiptv.providers import cast_bridge
cast_bridge.probe_tracks = lambda *a, **k: {"duration": 7000.0}
here = []


def play(url, title, *a, **k):
    here.append((url, dict(world.on)))
    w.player.current_url = url
    return True


w.player.play = play


def in_window(it, act):
    '''The cast window opened on *it*, *act* done in it, then closed.'''
    def go():
        d = app.activeModalWidget()
        if d is None or not d.list.count() or (d.probe and not d.duration and not d.live):
            QTimer.singleShot(20, go)
            return
        act(d)
        QTimer.singleShot(0, d.reject)
    QTimer.singleShot(20, go)
    w._open_cast_dialog(it)


def press(name):
    def act(d):
        d.list.setCurrentRow(next(i for i in range(d.list.count())
                                  if d.list.item(i).text() == name))
        d._cast()
    return act


def film(n):
    return {"_kind": "movie", "stream_id": n, "name": "Film %d" % n}


def channel(n):
    return {"_kind": "live", "stream_id": n, "name": "Channel %d" % n}


def hub_starting():
    if not calls:
        return False
    hold.set()
    return True


def settled():
    return not calls and not getattr(w, "_cast_inflight", 0) and not w._cast_zap_busy
"""

_LIST = r"""
from dopeiptv.ui import cast_quick
seen, windows = [], []


def pick(what):
    def menu(self, at=None):
        seen.append([a.text() for a in self.actions() if a.text()])
        return next((a for a in self.actions() if a.text() == what), None)
    cast_quick.CastList.exec = menu


_shown = cast_dialog.CastDialog.exec
def shown(self):
    windows.append(self.status.text())
    QTimer.singleShot(0, self.reject)
    return _shown(self)
cast_dialog.CastDialog.exec = shown
from dopeiptv.i18n import tr
MORE = tr("cast_more_choices")
HEAD = tr("cast_title")
REST = [tr("cast_rescan"), tr("cast_add_by_address"), MORE]


def none_left():
    # A window never shown goes too, as one that was.
    from PyQt6.QtCore import QEvent
    until(lambda: app.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
          or not w.findChildren(cast_dialog.CastDialog))
"""

_CASES = {
    "one_click_and_it_plays_there": _LIST + r"""
s.setValue("cast_devices", "Kitchen\nLiving room")
cast_dialog.remember_device(s, False, "Living room")
pick("Kitchen")
w._cast_pick(film(1))
until(lambda: world.on.get("Kitchen") and settled())
assert seen == [[HEAD, "Living room", "Kitchen", *REST]] and not windows, (seen, windows)
assert w._cast_device == "Kitchen" and w._cast_ctx["key"] == w._item_key(film(1))
none_left()
# Used last, so first now; another title on another TV.
pick("Living room")
w._cast_pick(channel(2))
until(lambda: world.on.get("Living room") and settled())
assert seen[-1][1] == "Kitchen" and not windows and w._cast_device == "Living room"
none_left()
# Esc: nothing happens. The last row: the window, as before the list.
on = dict(world.on)
pick("nothing")
w._cast_pick(film(3))
assert not windows and world.on == on
pick(MORE)
w._cast_pick(film(3))
assert len(windows) == 1 and world.on == on and w._cast_device == "Living room"
none_left()
""",
    "the_list_says_what_went_wrong_in_the_window": _LIST + r"""
s.setValue("cast_devices", "Kitchen\nGone")
asked = []
scan = hub.scan
hub.scan = lambda: asked.append(1) or scan()
# Not met in this run: looked for first. Not there: the window says what is.
pick("Gone")
w._cast_pick(film(1))
until(lambda: windows)
assert asked == [1] and "2" in windows[0] and not world.on, windows
none_left()
# Refused by the TV: the window with why, and nothing left behind.
def refuse(*a, **k):
    raise RuntimeError("the TV said no")
hub.cast = refuse
pick("Kitchen")
w._cast_pick(film(1))
until(lambda: len(windows) == 2)
assert "the TV said no" in windows[1] and asked == [1] and not w._cast_device, windows
none_left()
assert w._cast_ctx is None or not hub.active
""",
    "the_window_where_there_is_no_list": _LIST + r"""
# No TV known yet: the list searches by itself, open meanwhile.
pick("nothing")
w._cast_pick(film(1))
assert seen == [[HEAD, tr("cast_scanning"), *REST[1:]]] and not windows, seen
until(lambda: s.value("cast_devices"))
assert "Kitchen" in s.value("cast_devices").split("\n")
l = cast_quick.CastList(w, lambda: w._cast_names(False), w._cast_device_kind, lambda: ["Kitchen", "Attic"], w._cast_found)
l.search()
assert not l._again.isEnabled()
until(lambda: l._again.isEnabled())
assert [a.text() for a in l._rows_of_devices()] == ["Kitchen", "Attic"]
# A device added by its address is in the list at once.
def add_then_leave(self, at=None):
    seen.append([a.text() for a in self.actions() if a.text()])
    return self.actions()[-2] if len(seen) == 2 else None
cast_quick.CastList.exec = add_then_leave
w.add_cast_device = lambda parent, current=None: "Den"
w._cast_pick(film(1))
assert "Den" in seen[-1] and len(seen) == 3 and not windows
s.setValue("cast_devices", "")
hub.added = [NS(OFFERED="AirPlay (Apple TV)", KIND="airplay")]
assert w._cast_names(True) == ["AirPlay (Apple TV)"]
s.setValue("cast_devices", "Kitchen")
assert w._cast_names(True) == ["Kitchen", "AirPlay (Apple TV)"]
# A speaker has a picture of its own and comes last, unless used last.
s.setValue("cast_devices", "Hall\nKitchen")
s.setValue("cast_speakers", "Hall")
assert w._cast_names(False) == ["Kitchen", "AirPlay (Apple TV)", "Hall"]
assert [w._cast_device_kind(n) for n in w._cast_names(False)] == ["screen", "airplay", "speaker"]
cast_dialog.remember_device(s, False, "Hall")
assert w._cast_names(False)[0] == "Hall"
# Over the button pressed, never on it, and inside the window.
from PyQt6.QtCore import QPoint, QSize
from PyQt6.QtWidgets import QPushButton
b = QPushButton("x", w)
b.setGeometry(w.width() - 60, w.height() - 60, 40, 30)
b.show()
size, corner = QSize(200, 220), b.mapToGlobal(QPoint(0, 0))
at = cast_quick.place(w, b, size)
assert at.y() + size.height() < corner.y() and at.x() + size.width() <= w.mapToGlobal(QPoint(w.width(), 0)).x(), at
""",
    "tv_modes_stop_and_pause_are_the_casts": r"""
# Nothing plays here and a cast runs: a remote's Pause and Stop in TV mode
# drive the TV, as the media keys do outside it.
in_window(film(1), press("Kitchen"))
until(lambda: world.on.get("Kitchen") and settled())
asked = []
w._cast_command = lambda name, arg, cast: asked.append(name) or True
w.enter_tv_mode()
until(lambda: w._tv_on)
w._tv_action("play_pause")
w._tv_action("stop")
assert asked == ["playpause", "stop"], asked
""",
    "played_here_while_it_starts": r"""
# Cast pressed, the window closed, a channel played here at once: it plays
# here as it always did, and the TV is never given a stream beside it.
tvs["Kitchen"].wait = lambda timeout=None: time.sleep(0.4)
in_window(channel(1), press("Kitchen"))
assert hub.active is None
w._start_playback("http://192.0.2.9/live/u/p/2.ts", "Channel 2", None, 2, "live",
                  item=channel(2))
assert here == [("http://192.0.2.9/live/u/p/2.ts", {})], here
until(settled)
assert not world.log and hub.active is None and w._cast_device is None, world.log
""",
    "played_here_as_the_tv_is_given_the_stream": r"""
# The TV has the address and is launching its app: it is undone before the
# channel is opened here, so the account never has both.
from tests import cast_world
real = cast_world.threading.Timer
cast_world.threading = NS(Timer=lambda s, fn: real(0.5, fn), Lock=threading.Lock,
                          Event=threading.Event)
at = []
w.player.play = lambda url, *a, **k: (play(url, ""), at.append(len(world.log)))[0] or True
in_window(channel(1), press("Kitchen"))
until(lambda: hub.turn.handed)
assert not world.on
w._start_playback("http://192.0.2.9/live/u/p/2.ts", "Channel 2", None, 2, "live",
                  item=channel(2))
assert [h[1] for h in here] == [{}] and w._cast_waiting == 0, here
until(settled)
end = time.monotonic() + 0.8                    # past the TV's own launch
until(lambda: time.monotonic() > end)
assert [e for e in world.log[at[0]:] if e[1] != "stop"] == [], (at, world.log)
assert not world.on and hub.active is None
""",
    "a_play_waits_for_a_starting_cast_no_longer_than_its_limit": r"""
loops = []
real_loop = mw_cast.QEventLoop
mw_cast.QEventLoop = lambda: (loops.append(1), real_loop())[1]


def here_now(n, kind="live", url=None):
    here.clear()
    t0 = time.monotonic()
    w._start_playback(url or "http://192.0.2.9/live/u/p/%d.ts" % n, "Channel", None, n, kind,
                      item=channel(n) if kind == "live" else None, record=False)
    assert len(here) == 1, here
    return time.monotonic() - t0


# Nothing cast: no wait at all.
here_now(2)
assert not loops
# A TV that takes its time to connect: the limit, not its time.
w.CAST_LET_GO_S = 0.4
gate, asked = threading.Event(), []
tvs["Kitchen"].wait = lambda timeout=None: (asked.append(1), gate.wait(20))
in_window(channel(1), press("Kitchen"))
until(lambda: asked)
took = here_now(3)
assert 0.3 < took < 3 and len(loops) == 1 and not gate.is_set(), (took, loops)
# A file of one's own takes nothing of the account: not even that.
own = tempfile.mkstemp(suffix=".mkv")[1]
here_now(own, "local", own)
assert len(loops) == 1
gate.set()
until(settled)
assert not world.log and hub.active is None, world.log
here_now(4)
assert len(loops) == 1                          # over: no wait again
""",
    "its_connection_is_counted_while_it_starts": r"""
# Between the player's stop and the TV's first picture the account's
# connection is the cast's: server mode never gives it to a device.
w._conn_source = lambda: "a"


def used(source="a"):
    return w._server_do("app_use", {"pid": source})[0]


gate, asked = threading.Event(), []
tvs["Kitchen"].wait = lambda timeout=None: (asked.append(1), gate.wait(20))
assert used() == 0
w._start_playback("http://192.0.2.9/live/u/p/1.ts", "Channel 1", None, 1, "live",
                  item=channel(1))
assert used() == 1
in_window(channel(1), press("Kitchen"))
until(lambda: asked)
assert not w.player.current_url and hub.active is None
assert used() == 1 and used("b") == 0, (used(), used("b"))
gate.set()
seen = set()
until(lambda: seen.add(used()) or (w._cast_device == "Kitchen" and settled()))
assert seen == {1} and used() == 1, seen
w._end_cast("test")
until(lambda: hub.active is None)
assert used() == 0


# One that never comes up holds it until it has failed, and no longer.
def refuse(timeout=None):
    asked.append(1)
    gate.wait(20)
    raise OSError("no answer")


gate.clear()
asked.clear()
tvs["Living room"].wait = refuse
in_window(channel(2), press("Living room"))
until(lambda: asked)
assert used() == 1
# Stopped meanwhile: still being undone, still counted.
w._end_cast("test")
assert used() == 1
gate.set()
until(lambda: settled() and not hub.starting())
assert used() == 0 and hub.active is None
""",
    "stopped_in_the_window_while_it_starts": r"""
def act(d):
    hold.clear()
    press("Kitchen")(d)
    until(hub_starting)
    d._stop()
in_window(channel(1), act)
until(settled)
until(lambda: hub.active is None)
assert not world.on and w._cast_device is None, world.log
""",
    "stop_ends_a_track_change_on_its_way": r"""
in_window(film(1), press("Kitchen"))
until(lambda: w._cast_device == "Kitchen" and settled())
hold.clear()
w._recast_with(None, None)
until(hub_starting)
w._end_cast("test")
until(settled)
until(lambda: not world.on)
assert w._cast_device is None and hub.active is None
""",
    "a_window_closed_changes_nothing": r"""
in_window(film(1), press("Kitchen"))
until(lambda: w._cast_device == "Kitchen" and settled())
kept = []
w.resume = NS(record=lambda g, k, p, d, item=None: kept.append((k, item["name"])))
w._cast_ctx["resume"] = w.resume
running = w._cast_ctx
w.resume.saved_position = lambda *a, **k: 0.0
in_window(film(2), lambda d: None)
assert w._cast_ctx is running and w._cast_ctx["title"] == "Film 1"
hub.chromecast.last_position = 2500.0
# The TV that stalls is sent what it was showing.
w._cast_restart(w._cast_ctx)
until(settled)
assert world.on == {"Kitchen": "http://192.0.2.9/movie/u/p/1.mp4"}, world.on
hub.chromecast.last_position = 2500.0
w._end_cast("test")
assert kept == [(1, "Film 1")], kept
""",
    "a_cast_that_never_reached_the_tv_leaves_it": r"""
in_window(film(1), press("Kitchen"))
until(lambda: w._cast_device == "Kitchen" and settled())
running = w._cast_ctx
del hub.chromecast.devices[1]                   # Living room has gone
in_window(film(2), press("Living room"))
until(settled)
assert w._cast_ctx is running and w._cast_device == "Kitchen"
assert world.on == {"Kitchen": "http://192.0.2.9/movie/u/p/1.mp4"}
w._end_cast("test")
until(lambda: not world.on)
""",
    "moved_to_another_tv": r"""
in_window(film(1), press("Kitchen"))
until(lambda: w._cast_device == "Kitchen" and settled())
in_window(film(2), press("Living room"))
until(lambda: w._cast_device == "Living room" and settled())
assert world.on == {"Living room": "http://192.0.2.9/movie/u/p/2.mp4"} and world.most == 1
assert w._cast_ctx["title"] == "Film 2"
""",
    "the_next_episode_is_the_cast_s_own": r"""
a = [{"id": 101, "title": "A 1"}, {"id": 102, "title": "A 2"}]
b = [{"id": 201, "title": "B 1", "_kind": "episode"}, {"id": 202, "title": "B 2"}]
w.series_ctx = {"series_id": 1, "name": "Show A"}
w._ep_queue_override, w._ep_index_override = a, 0
w._start_playback("http://192.0.2.9/series/u/p/101.mp4", "A 1", None, 101, "episode", item=a[0])
w.player.current_url = None
w._episode_rows = lambda info, series: b
w.client.series_info = lambda sid: {"of": sid}
w.series_ctx = {"series_id": 2, "name": "Show B"}
in_window(b[0], press("Kitchen"))
w.series_ctx = None
until(lambda: w._cast_device == "Kitchen" and settled())
until(lambda: w._last_playback.get("ep_index", -1) == 0)
assert w._last_playback["series_ctx"]["name"] == "Show B" and w._has_next_episode()
hub.chromecast.state = "IDLE/FINISHED"
w._show_cast_position()
until(lambda: world.on == {"Kitchen": "http://192.0.2.9/series/u/p/202.mp4"})
""",
    "reported_where_the_tv_got_to": r"""
told, scrobbled = [], []
server = NS(REPORT_EVERY=0.05, report_target=lambda *a: {"kind": "movie", "id": "9"},
            report=lambda what, t, pos, dur, **k: told.append((what, round(pos), round(dur))))
w._ms_client = lambda *a: server
w._ms_resume_at = lambda key, kind, item, local: local
in_window(film(9), press("Kitchen"))
until(lambda: w._cast_device == "Kitchen" and settled())
assert told[0][0] == "start"
hub.chromecast.last_position, hub.chromecast.position_at = 5400.0, 0.0
until(lambda: ("progress", 5400, 7000) in told)
w._trakt_active = {"payload": {"movie": 9}, "client": NS(
    scrobble_stop=lambda p, percent: scrobbled.append(round(percent)))}
assert round(w._simkl_progress()) == 77
w._end_cast("test")
assert told[-1] == ("stop", 5400, 7000) and w._ms_now is None, told
until(lambda: scrobbled == [77])
# The player's own again once the cast is over.
w.player.progress_percent = lambda: 12.0
assert w._simkl_progress() == 12.0
""",
}


@pytest.mark.parametrize("case", sorted(_CASES))
def test_window(case, tmp_path):
    env = dict(os.environ, HOME=str(tmp_path), XDG_CONFIG_HOME=str(tmp_path / "c"),
               XDG_CACHE_HOME=str(tmp_path / "k"), QT_QPA_PLATFORM="offscreen", DOPEIPTV_LOG="info",
               PYTHONPATH=os.pathsep.join([ROOT, os.environ.get("PYTHONPATH", "")]))
    code = _START + _CASES[case] + "\nprint('CASE_OK', flush=True)\nos._exit(0)\n"
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=120)
    if "SKIP:" in r.stdout:
        pytest.skip(r.stdout.strip())
    assert "CASE_OK" in r.stdout, r.stdout + r.stderr[-6000:]
