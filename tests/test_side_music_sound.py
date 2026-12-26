"""The sound settings reach the music beside a video, the sound that is
heard (ui/mw_side_music.py, media/side_music.py). The window, its player's play() and the side core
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



got = []
FakeSide.set_sound = lambda self, device, af: got.append((device, af))
w._start_playback(*CHANNEL, item=one)
music(0)
w._sm_tick()
out["none"] = [side().plays[-1]["af"], got[-1]]
s.setValue("audio_device", "alsa/other")
s.setValue("night_mode", "true")
s.setValue("eq_on", "true")
s.setValue("eq_gains", "3,0,0,0,0,0,0,0,0,0")
w._sm_tick()
out["changed"] = got[-1]
w._sm_step(1)                   # and the next song has them from its start
out["next"] = [side().plays[-1]["af"]]
player._night_refused = True    # this ffmpeg cannot build it: never a silent song
w._sm_tick()
out["refused"] = got[-1][1]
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


def test_the_output_night_mode_and_the_equaliser_reach_the_song_that_plays(seen):
    from dopeiptv.media.side_music import NIGHT
    assert seen["none"] == ["", ["auto", ""]]
    device, af = seen["changed"]
    assert device == "alsa/other"
    assert af.startswith("3.0,0.0") and af.endswith(NIGHT)
    assert seen["next"] == [af]
    assert seen["refused"] == af.removesuffix(NIGHT)


def test_the_core_is_told_once_and_only_what_changed():
    pytest.importorskip("PyQt6.QtCore")
    from dopeiptv.media.side_music import SideMusic

    class Core(dict):
        audio_device_list = [{"name": "alsa/other", "description": "Other"}]
        told: list = []

        def __setitem__(self, k, v):
            self.told.append((k, v))

    sd = SideMusic()
    sd._core = core = Core()
    sd.set_sound("auto", "")
    assert core.told == []
    sd.set_sound("alsa/other", "")
    sd.set_sound("alsa/other", "")
    assert core.told == [("audio-device", "alsa/other")]
    sd.set_sound("alsa/gone", "@x:lavfi=[anull]")
    assert core.told[1:] == [("af", "@x:lavfi=[anull]"), ("audio-device", "auto")]


def test_the_equaliser_and_night_mode_reach_the_player_for_real():
    """A real core, no sound output: both are taken, and taken off again."""
    from dopeiptv.media import players
    from dopeiptv.media.side_music import NIGHT, SideMusic
    if players._libmpv is None:
        pytest.skip("no player here")
    core = players.throwaway_mpv(sound=True, vid="no")
    if core is None:
        pytest.skip("no core here")
    gains = ",".join(["3.0"] + ["0.0"] * 9)
    sd = SideMusic()
    sd._core = core
    try:
        core["ao"] = "null"
        sd.set_sound("auto", gains + NIGHT)
        assert core["equalizer"] == gains and core["night-mode"] == "yes"
        sd.set_sound("auto", NIGHT)
        assert core["equalizer"] == "" and core["night-mode"] == "yes"
        sd.set_sound("auto", "")
        assert core["equalizer"] == "" and core["night-mode"] == "no"
    finally:
        sd._core = None
        core.terminate()
