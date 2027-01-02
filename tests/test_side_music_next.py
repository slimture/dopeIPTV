"""Music beside an episode that ends: the next one on its way is not called
off (ui/mw_side_music.py). The window, its player's play() and the side core
stood in for as in tests/test_side_music.py."""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest
from tests.test_side_music import _CHILD as _SIDE

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_HEAD, _MARK, _REST = _SIDE.partition("# 1. A channel plays;")
assert _MARK

_CHILD = _HEAD + r"""
from PyQt6.QtTest import QTest

CHANNEL = ("http://192.0.2.1/live/u/p/1.ts", "One", None, 1, "live")


def now():
    return os.path.basename(player.current_url or "")


def until(done, ms=8000):
    while not done() and ms > 0:
        QTest.qWait(10)
        ms -= 10
    return done()



stops = []
player.stop_btn.clicked.connect(lambda: stops.append(1))


def ends(then=lambda: None):
    # An episode plays to its end with music beside it.
    stops.clear()
    w._start_playback("http://192.0.2.1/series/u/p/1.mp4", "E1", None, "e1", "episode", item={"id": 1})
    music(0)
    then()
    player._eof_seen = True
    w._sm_back_if_idle(w._last_playback)


from dopeiptv.ui import mw_side_music
mw_side_music.END_LOOK_MS = 50

# The home server is asked: longer than a look.
w._hsw_asking = 1
ends()
QTest.qWait(200)
out["asked"] = [len(stops), w._sm_on()]
w._hsw_asking = 0               # nothing came of it: the music has the player back
out["nothing_came"] = [until(lambda: now() == "one.mp3"), w._sm_on()]
player.stop_btn.click()

# A portal is asked for the next one's address.
import threading
go = threading.Event()
w.client.slow = lambda *a: (go.wait(20), "http://192.0.2.1/series/u/p/2.mp4")[1]
w.client.link_ready = lambda *a: True
real = mw.MainWindow._link_waits
mw.MainWindow._link_waits = lambda self, plan, *a: ("slow", (1,), {})
began = []
ends(lambda: w._links_later(None, lambda: began.append(1)))
QTest.qWait(200)
out["portal"] = [len(stops), w._sm_on(), len(began)]
go.set()
out["portal_in"] = until(lambda: began == [1])
mw.MainWindow._link_waits = real
print("RESULT" + json.dumps(out), flush=True)
os._exit(0)
"""


@pytest.fixture(scope="module")
def seen(tmp_path_factory):
    pytest.importorskip("PyQt6.QtWidgets")
    home = tmp_path_factory.mktemp("side-music")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        env[var] = str(home / var.lower())
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=ROOT, env=env, capture_output=True,
                         text=True, timeout=300)
    if out.stdout.startswith("SKIP"):
        pytest.skip(out.stdout.strip())
    line = next((ln for ln in out.stdout.splitlines() if ln.startswith("RESULT")), None)
    assert line, out.stdout[-2000:] + out.stderr[-4000:]
    return json.loads(line[6:])


def test_the_next_episode_the_home_server_is_asked_for_is_not_called_off(seen):
    assert seen["asked"] == [0, True]


def test_nothing_came_the_music_has_the_player(seen):
    assert seen["nothing_came"] == [True, False]


def test_the_next_episode_a_portal_is_asked_for_is_not_called_off(seen):
    assert seen["portal"] == [0, True, 0]
    assert seen["portal_in"] is True
