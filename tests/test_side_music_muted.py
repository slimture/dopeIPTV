"""A muted song a video is started over (ui/mw_side_music.py): it waits
beside it, silent. The window, its player's play() and the side core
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



music(1)
player.toggle_mute()
w._start_playback(*CHANNEL, item=one)
out["muted"] = [now(), side().paused, player._muted, w._sm_muted_main]
w._sm_toggle()
out["played"] = side().paused
w._sm_end()
out["after"] = player._muted            # the person's own mute stays
player.toggle_mute()
music(1)
w._start_playback(*CHANNEL, item=one)   # one that is heard goes on, as before
out["heard"] = [now(), side().paused, player._muted, w._sm_muted_main]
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


def test_a_muted_song_waits_beside_the_video(seen):
    assert seen["muted"] == ["1.ts", True, True, False]
    assert seen["played"] is False and seen["after"] is True


def test_a_song_that_is_heard_goes_on_beside_it(seen):
    assert seen["heard"] == ["1.ts", False, True, True]
