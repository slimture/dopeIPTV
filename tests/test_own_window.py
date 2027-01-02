"""A stream in a window of its own (media/players.launch_window,
core/window_handoff.py, ui/own_window.py): the app once more, handed what to
play through its standard input - and nothing of it anywhere else."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from dopeiptv.core import agent_fallback, nerd, offline, privacy, stream_extras, window_handoff
from dopeiptv.core.playlist_extras import Extras

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
URL = "http://tv.invalid/live/someuser/s3cr3tword/1.ts"
NOT_STREAMS = ("--log-file=/tmp/x", "concat:/etc/passwd|/etc/hosts", "gopher://127.0.0.1:6379/_FLUSHALL",
               "fd:0", "pipe:0", "ytdl://file:///etc/passwd", "", " ")


class Settings(dict):
    """A QSettings' words, over a dict."""

    def value(self, key, default=None, type=None):  # noqa: A002
        return self.get(key, default)

    def allKeys(self):  # noqa: N802
        return list(self)


class _Pipe(io.BytesIO):
    def close(self):
        self.whole = self.getvalue()
        super().close()


@pytest.fixture(autouse=True)
def clean():
    yield
    offline.reset()
    privacy.set_private(False)
    nerd.set_source(None)
    nerd.install(Settings())
    stream_extras.clear()
    agent_fallback.forget()


@pytest.fixture
def players(monkeypatch):
    pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.media import players
    players.started = []
    players.told = []

    def popen(cmd, **k):
        proc = SimpleNamespace(cmd=cmd, k=k, stdin=_Pipe(), poll=lambda: None)
        players.started.append(proc)
        return proc
    monkeypatch.setattr(players.subprocess, "Popen", popen)
    monkeypatch.setattr(players, "_watch_window", lambda *a: None)
    for how in ("warning", "information"):
        monkeypatch.setattr(players.message_box, how, lambda *a, **_k: players.told.append(a[-1]))
    return players


def _handed(proc) -> dict:
    end = time.monotonic() + 5
    while not hasattr(proc.stdin, "whole") and time.monotonic() < end:
        time.sleep(0.01)
    return json.loads(proc.stdin.whole)


def test_the_address_goes_in_through_standard_input_and_nowhere_else(players, monkeypatch):
    monkeypatch.setenv("DOPEIPTV_LOG_FILE", "/tmp/app.log")
    lines: list[str] = []
    monkeypatch.setattr(players.log, "info", lambda msg, *a: lines.append(msg % a if a else msg))
    parent = SimpleNamespace(settings=Settings(volume=40), _external_launched=lambda proc: None)
    for url in (URL, "rtsp://cam:s3cr3tword@cam.invalid/live", "srt://h.invalid:9?passphrase=s3cr3tword",
                "/films/a film.mkv"):
        players.started.clear()
        proc = players.launch_window(url, "A title", parent, live=True,
                                     headers={"Referer": "http://s3cr3tword.invalid/"})
        assert proc is players.started[0]
        assert proc.cmd[-1] == window_handoff.FLAG
        said = repr(proc.cmd) + repr(proc.k["env"])
        assert url not in said and "s3cr3tword" not in said and "A title" not in said
        assert "DOPEIPTV_LOG_FILE" not in proc.k["env"], "never writing in the app's own log"
        got = _handed(proc)
        assert got["url"] == url and got["title"] == "A title" and got["settings"] == {"volume": 40}
    assert lines and not any("s3cr3tword" in line for line in lines)


def test_the_window_is_a_program_of_its_own_that_outlives_the_app(players, monkeypatch):
    players.launch_window(URL, "T")
    k = players.started[0].k
    if sys.platform == "win32":
        assert k["creationflags"]
    else:
        assert k["start_new_session"] is True
    # A frozen build and an AppImage start themselves, never Python.
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.delenv("APPIMAGE", raising=False)
    assert window_handoff.argv() == [sys.executable, window_handoff.FLAG]
    assert window_handoff.environment()["PYINSTALLER_RESET_ENVIRONMENT"] == "1"


@pytest.mark.parametrize("url", NOT_STREAMS)
def test_what_is_no_streams_address_opens_no_window(players, url):
    released: list = []
    parent = SimpleNamespace(_external_launched=released.append)
    assert players.launch_window(url, "T", parent) is None
    assert players.started == [] and players.told == [players.tr("open_address_bad")]
    assert released == [None]


def test_a_pages_sound_is_judged_as_its_picture_is(players):
    assert players.launch_window(URL, "T", web=True, sound="pipe:0") is None
    assert players.started == [] and players.told == [players.tr("open_address_bad")]


def test_offline_no_window_is_opened_on_the_internet(players, tmp_path):
    said: list = []
    parent = SimpleNamespace(_offline_refused=said.append)
    web = tmp_path / "web.m3u8"
    web.write_text("#EXTM3U\n#EXTINF:6,\nhttps://cdn.example.com/1.ts\n")
    offline.set_mode(offline.HAND, offline.WHY_HAND)
    for url in ("http://8.8.8.8/live/1.ts", "srt://cdn.example.com:9000", str(web)):
        assert players.launch_window(url, "T", parent) is None
    assert players.launch_window("udp://@239.0.0.1:1", "T", parent,
                                 sound="https://cdn.example.com/a.m4a") is None
    assert players.started == [] and len(said) == 4
    players.launch_window("rtmp://cdn.example.com/live", "T")
    assert players.started == [] and players.told == [players.tr("offline_needs_network")]
    for url in ("udp://@239.0.0.1:1234", "/films/a film.mkv"):
        players.launch_window(url, "T", parent)
    assert len(players.started) == 2
    # The window itself knows it too, whatever a reconnect would ask later.
    assert _handed(players.started[0])["offline"] == offline.WHY_HAND


def test_the_vpn_guard_is_asked_and_its_no_opens_nothing(players):
    asked, released = [], []
    parent = SimpleNamespace(_vpn_guard_blocks=lambda url: asked.append(url) or True,
                             _external_launched=released.append)
    assert players.launch_window(URL, "T", parent) is None
    assert asked == [URL] and players.started == [] and released == [None]


def test_only_what_the_player_reads_is_handed_over():
    s = Settings({"volume": 50, "language": "sv", "sub_scale": 1.2, "nerd_enabled": "true",
                  "nerd_proxy": "socks5://h:1", "video_own_thread": "true", "hwdec_mode": "auto-safe", "mac_picture": "opengl",
                  "hdr_screen": "true",
                  "playlists": '[{"password": "s3cr3tword"}]', "trakt_token": "s3cr3tword",
                  "sub_api_token": "s3cr3tword", "nerd_mqtt_password": "s3cr3tword",
                  "nerd_server_token": "s3cr3tword", "opensubtitles_password": "s3cr3tword",
                  "strm_keys": "s3cr3tword", "home_server": "s3cr3tword"})
    got = window_handoff.settings_for(s)
    assert "s3cr3tword" not in json.dumps(got)
    assert set(got) == {"volume", "language", "sub_scale", "nerd_enabled", "nerd_proxy",
                        "video_own_thread", "hwdec_mode", "mac_picture", "hdr_screen"}


def test_a_window_plays_with_the_sources_options_and_the_streams_own_headers_and_keys():
    nerd.set_source({"options": {"user_agent": "tivimate", "headers": "X-Key: s3cr3tword"},
                     "kind": "xtream", "server": "http://tv.invalid"})
    extras = Extras(headers=(("Referer", "http://portal.invalid/"),),
                    keys=(("0" * 32, "1" * 32),))
    stream_extras.note(URL, extras)
    agent_fallback.choose(URL)
    source, other = nerd.source(), agent_fallback.agent_for(URL)
    data = window_handoff.packet(URL, "T", Settings(volume=30), live=True)
    # The other process: none of it known there.
    nerd.set_source(None)
    stream_extras.note(URL, Extras())
    got = window_handoff.take(data)
    assert got["url"] == URL and got["live"] is True and got["settings"].value("volume") == 30
    assert nerd.source() == source
    assert stream_extras.of(URL, use=True).headers == extras.headers
    assert tuple(stream_extras.of(URL, use=True).keys) == extras.keys
    assert other and agent_fallback.agent_for(URL) == other
    assert privacy.for_log("T") == "<private>"
    from dopeiptv.core.log import redact_text
    assert "s3cr3tword" not in redact_text(f"opening {URL}: s3cr3tword")


def test_an_address_from_outside_gets_none_of_the_sources_options():
    nerd.set_source({"options": {"headers": "X-Key: s3cr3tword"}, "kind": "xtream", "server": "x"})
    for how in ({"outside": True}, {"web": True}):
        assert b"s3cr3tword" not in window_handoff.packet("http://other.invalid/a.mp3", "T", Settings(), **how)


@pytest.mark.parametrize("data", [b"", b"{}", b"[]", b"s3cr3tword", b'{"url": 5, "settings": {}}',
                                  b'{"url": "", "settings": {}}'])
def test_what_is_no_packet_is_refused_without_quoting_it(data):
    with pytest.raises(ValueError) as e:
        window_handoff.take(data)
    assert "s3cr3tword" not in str(e.value) and e.value.__cause__ is None


def test_a_large_packet_is_written_beside_the_window():
    """A pipe holds 64 KB (4 KB on Windows): the app never waits for a
    window that is slow to start."""
    r, w = os.pipe()
    data = b"x" * 1_000_000
    start = time.monotonic()
    thread = window_handoff.hand_over(os.fdopen(w, "wb", buffering=0), data).thread
    assert time.monotonic() - start < 0.5 and thread is not threading.main_thread()
    with os.fdopen(r, "rb") as f:
        assert len(f.read()) == len(data)
    # A window that is gone already: nothing raised.
    r, w = os.pipe()
    os.close(r)
    window_handoff.hand_over(os.fdopen(w, "wb", buffering=0), data).thread.join(5)


def test_what_follows_the_packet_comes_a_line_at_a_time_and_then_the_end():
    r, w = os.pipe()
    lines, told = window_handoff.Lines(r), []
    out = window_handoff.hand_over(os.fdopen(w, "wb", buffering=0), window_handoff.line({"n": 1}), 4)
    assert json.loads(lines.next()) == {"n": 1}
    done = threading.Event()
    window_handoff.listen(lines, lambda got: told.append(got) or (got is None and done.set()))
    out.put(window_handoff.line({"queue": {}}))
    out.put(b"")                                # a list that did not come to be
    out.put(window_handoff.line({"place": 5}))
    assert done.wait(5) and told == [{"queue": {}}, {"place": 5}, None]
    os.close(r)


def test_the_list_a_window_steps_through_has_each_channels_own_way_and_no_others_settings():
    from dopeiptv.core.channel_prefs import STORE_KEY
    other = "http://tv.invalid/live/someuser/s3cr3tword/2.ts"
    stream_extras.note(other, Extras(headers=(("Referer", "http://portal.invalid/"),)))
    settings = Settings({STORE_KEY: json.dumps({"s:1": {"adelay": 0.1}, "s:2": {"adelay": 0.2}, "s:3": {"adelay": 0.3}})})
    data = window_handoff.packet(URL, "T", settings, live=True, more={"chan": "s:1", "queue": {
        "at": 0, "items": [{"url": URL, "chan": "s:1"}, {"url": other, "chan": "s:2"}]}})
    stream_extras.note(other, Extras())
    got = window_handoff.take(data)
    assert json.loads(got["settings"].value(STORE_KEY)) == {"s:1": {"adelay": 0.1}}
    assert set(got["queue"]["chans"]) == {"s:1", "s:2"}
    window_handoff.set_way(got["queue"]["items"][1])
    assert stream_extras.of(other, use=True).headers == (("Referer", "http://portal.invalid/"),)


def test_a_window_that_ends_badly_is_said_in_the_app(players, monkeypatch):
    toasts: list = []
    parent = SimpleNamespace(_show_toast=lambda text, *_a: toasts.append(text))
    monkeypatch.setattr(players, "_windows", [
        (SimpleNamespace(poll=lambda: 0), "Closed", parent),
        (SimpleNamespace(poll=lambda: -11), "Crashed", parent),
        (SimpleNamespace(poll=lambda: window_handoff.CANNOT_SHOW), "Blind", parent),
        (SimpleNamespace(poll=lambda: None), "Playing", parent)])
    players._look_at_windows()
    assert toasts == [players.tr("own_window_gone", title="Crashed"), players.tr("own_window_failed")]
    assert [w[1] for w in players._windows] == ["Playing"]


@pytest.mark.parametrize("how", [["dopeiptv.py"], ["-m", "dopeiptv.launcher"]])
def test_both_ways_in_reach_the_window_which_ends_when_handed_nothing(how, tmp_path):
    pytest.importorskip("PyQt6.QtWidgets")
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "XDG_CONFIG_HOME": str(tmp_path)}
    done = subprocess.run([sys.executable, *how, window_handoff.FLAG], cwd=ROOT, env=env, input=b"s3cr3tword",
                          capture_output=True, timeout=120, check=False)
    assert done.returncode == 2, done.stderr[-2000:]
    assert b"nothing to play was handed over" in done.stderr and b"s3cr3tword" not in done.stderr


_WINDOW = r"""
import os, sys
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtWidgets import QApplication
app = QApplication([])
from dopeiptv.core import offline
from dopeiptv.core.window_handoff import Snapshot
from dopeiptv.i18n import tr
from dopeiptv.ui import own_window
from dopeiptv.ui.own_window import OwnWindow

kept = []
def window(**what):
    w = OwnWindow({"url": "http://192.0.2.1/1.ts", "title": "T", "settings": Snapshot({}), **what})
    w.plays = []
    kept.append(w)
    w.player.play = lambda url, title, **k: w.plays.append((url, k)) or w.opens
    w.opens = True
    w.show()
    return w

# A live channel is opened again, one try at a time, then the reason is said.
w = window(live=True)
w._ask_why = lambda msg: w.said.append(msg)
w.said = []
w.play()
assert len(w.plays) == 1 and w.plays[0][1]["own_buffer"] is False
for n, wait in enumerate(own_window.WAITS_S, 1):
    w._failed("gone")
    w._failed("gone again")                 # said twice for one failure: one wait
    assert w._again.isActive() and w._again.interval() == wait * 1000
    assert w._tries == n and w.words.text() == tr("status_reconnecting")
    w._again.stop()
w._failed("gone")
assert w.said == ["gone"]
w._started()
assert not w.line.isVisible()

# A film's end is its end, and Play starts it over; one whose connection went
# goes on where it was.
f = window(url="http://192.0.2.1/movie/u/p/1.mkv", live=True)       # a film among channels
assert f.live is False
f.play()
f._ended()
assert not f._again.isActive() and not f.line.isVisible()
f._paused(False)
assert len(f.plays) == 2 and f.plays[1][1]["start"] == 0.0
f._broke_off(61.5)
f._again.stop()
f.play()
assert f.plays[2][1]["start"] == 61.5

# A film that dropped is tried on, further and further apart, for as long as
# the app itself would; what the tries say is not shown as the end of it.
clock = [1000.0]
own_window.time = type("T", (), {"monotonic": staticmethod(lambda: clock[0])})
def film(**settings):
    d = window(url="http://192.0.2.1/movie/u/p/2.mkv", settings=Snapshot(settings))
    d.said = []
    d._ask_why = d.said.append
    d.play()
    return d
d = film()
d._failed("no")
assert d.said == ["no"] and not d._again.isActive(), "one that never started says why at once"
d = film()
d._broke_off(61.5)
for wait in [*own_window.WAITS_S, 30, 30, 30]:
    assert d._again.isActive() and d._again.interval() == wait * 1000 and d.said == []
    assert d.words.text() == tr("status_reconnecting")
    d._again.stop()
    d.play()
    assert d.plays[-1][1]["start"] == 61.5
    d._failed("gone")
d._again.stop()
clock[0] += own_window.GIVE_UP_S + 1
d._failed("gone")
assert d.said == ["gone"] and not d._again.isActive()
d.try_again()                           # by hand: a new quarter of an hour
d._failed("gone")
assert d._again.isActive()
n = len(d.plays)
d.player.resume_requested.emit()        # Play during the wait: at once, and once
assert len(d.plays) == n + 1 and not d._again.isActive()
d._broke_off(200.0)                     # it got further: a new drop
assert d._again.interval() == own_window.WAITS_S[0] * 1000
d._again.stop()
d.player._user_paused = True
d._failed("gone")
assert not d._again.isActive(), "paused, it is not opened to play by itself"
# With the reconnect off it is only said, and Play goes on from there.
d = film(auto_reconnect_live="false")
d._broke_off(61.5)
assert d.said == [""] and not d._again.isActive()
d.player.resume_requested.emit()
assert d.plays[-1][1]["start"] == 61.5
# Nothing is opened by Play while the app still holds the stream.
d = film()
d._app = object()
d.player.resume_requested.emit()
assert len(d.plays) == 1

# Through a series: on by itself, back to where it was, and no further than
# its ends; from the app's reading of a channel nowhere.
def ep(n, **k):
    return {"url": f"http://192.0.2.1/series/u/p/{n}.mkv", "title": f"E{n}", "buffer_key": f"episode:{n}", **k}
s = window(**ep(1), queue={"kind": "episode", "at": 0, "items": [ep(1), ep(2, start=70.0, aid=3), ep(3)]})
s.player.playback_duration = lambda: 1000.0
s.player.playback_position = lambda: 400.0
s.play()
s.step(-1)
assert len(s.plays) == 1
s._started()
s.step(1)
assert s.plays[-1][0].endswith("/2.mkv") and s.plays[-1][1]["start"] == 70.0 and s.windowTitle() == "E2"
s._started()
s.step(-1)
assert s.plays[-1][1]["start"] == 400.0
s._started()
s._ended()                              # seen to its end: the next one, by itself
assert s.plays[-1][0].endswith("/2.mkv")
s._started()
s.step(-1)
assert s.plays[-1][1]["start"] == 0.0, "seen: from its start"
s.what["settings"].setValue("autoplay_next_episode", "false")
s._started()
n = len(s.plays)
s._ended()
assert len(s.plays) == n

def ch(n):
    return {"url": f"http://192.0.2.1/{n}.ts", "title": f"C{n}", "buffer_key": f"live:{n}"}
c = window(**ch(1), live=True, own_buffer=True)
c.play()
c.step(1)
assert len(c.plays) == 1                # no list yet
c._told({"queue": {"kind": "channel", "at": 0, "round": True, "items": [ch(1), ch(2), ch(3)]}})
c.step(-1)
assert c.plays[-1][0].endswith("/3.ts") and c.plays[-1][1]["own_buffer"] and c._been == [2]
from dopeiptv.media import own_player
c._owns, c._steps[1]["own"] = ["", "[*]\n"], 1
installed = []
own_player.install = installed.append
c.step(-1)
assert installed == ["[*]\n"], "the person's own settings for the one it goes to"
c._reads_app = True
c.step(1)
assert len(c.plays) == 3 and c.words.text() == tr("own_window_app_reads")

# The person's equaliser is heard here too, from the first picture; off, the
# player is not told of it.
for on, told in (("true", [([6.0, -2.0, 0.0], 0)]), ("false", [])):
    q = window(settings=Snapshot({"eq_on": on, "eq_gains": "6,-2"}))
    q.asked = []
    q.player.set_equaliser = lambda gains, q=q: q.asked.append((gains[:3], len(q.plays)))
    q.play()
    assert q.asked == told and len(q.plays) == 1

# Not opened: the player's own word, with a way on.
f.opens = False
f.play()
assert f.line.isVisible() and f.words.text() == tr("play_not_started") and f.again_btn.isVisible()
f.player.refusal = ""
offline.set_mode(offline.HAND, offline.WHY_HAND)
n = len(w.plays)
web = window(url="http://8.8.8.8/1.ts")
web.play()
assert web.plays == [] and web.words.text() == tr("offline_needs_network")
print("OWN_WINDOW_OK", flush=True)
os._exit(0)
"""


def test_the_window_opens_again_ends_and_says_what_went_wrong(tmp_path):
    pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.media import players
    if not players.embedded_playback_supported():
        pytest.skip("no player here")
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "XDG_CONFIG_HOME": str(tmp_path)}
    done = subprocess.run([sys.executable, "-c", _WINDOW], cwd=ROOT, env=env, capture_output=True,
                          text=True, timeout=120, check=False)
    assert "OWN_WINDOW_OK" in done.stdout, done.stdout[-2000:] + done.stderr[-4000:]
