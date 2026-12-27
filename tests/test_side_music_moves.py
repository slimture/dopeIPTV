"""Music beside a video that moves to a TV or to a multiview cell
(ui/mw_side_music.py): it stays beside it. The window, its player's play() and the side core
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



class Cast:
    active = None
    def __getattr__(self, n):
        return lambda *a, **k: None
    def stop(self):
        log_.append("TV stopped")
        self.active = None
    def ended_elsewhere(self):
        return False


log_ = []
real_cast = w.cast
w.cast = Cast()
w._save_cast_position = lambda: None
w._cast_drop_feed = lambda ending=False: log_.append("feed dropped")
w._start_playback(*CHANNEL, item=one)
music(0)
log_.clear()
w.stop_local_playback_for_cast()
QTest.qWait(100)
out["setting_up"] = [now(), w._sm_on(), list(log_)]
w.cast.active, w._cast_device = "TV", "TV"
if w._sm_on():
    w._sm.url = ""              # played to its end
    w._sm_ended()
else:
    w._on_player_finished()
QTest.qWait(50)
out["next_song"] = [now(), os.path.basename(w._sm_song_path() or ""), list(log_)]
music(2)                        # a song picked meanwhile: beside the TV too
out["picked"] = [now(), os.path.basename(w._sm_song_path() or ""), list(log_)]
w.cast.active = w._cast_device = None
w._sm_end()

from dopeiptv.ui import message_box
asked = []
message_box.choose = lambda *a, **k: (asked.append(a[1]), 1)[1]


class Cell:
    url = CHANNEL[0]

    def moving(self):
        return True


class Grid:
    cells = [Cell()]
    _conflict_kept = False


w._start_playback(*CHANNEL, item=one)
music(0)
log_.clear()
w._multiview_win = Grid()
w._close_multiview = lambda *a, **k: log_.append("grid closed")
w._stop_docked_for_multiview()
QTest.qWait(100)
out["cell"] = [now(), w._sm_on(), asked, list(log_)]
w._multiview_win = None
w._sm_end()

w._start_playback(*CHANNEL, item=one)       # and Stop as before
music(0)
player.stop_btn.click()
out["stop"] = [until(lambda: now() == "one.mp3"), w._sm_on()]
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


def test_the_video_cast_leaves_the_music_beside_it_and_the_cast_alone(seen):
    assert seen["setting_up"] == ["", True, []]
    assert seen["next_song"] == ["", "two.mp3", []]
    assert seen["picked"] == ["", "three.mp3", []]


def test_the_video_sent_to_a_cell_leaves_the_music_beside_it_and_the_grid_open(seen):
    assert seen["cell"] == ["", True, [], []]


def test_stop_still_gives_the_player_to_the_music(seen):
    assert seen["stop"] == [True, False]
