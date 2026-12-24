"""TV mode: a channel whose stream ends while TV mode's page is in front of
the picture (its guide, search or options over it, or Back) is not opened
again then - nobody is looking - and the player says its end only once: back
on the picture it stood still for good. It is opened again as the picture
comes back, in a real window (offscreen, in a child process)."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""
import json, os, sys, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["DOPEIPTV_NETWORK"] = "0"
from PyQt6.QtCore import QSettings
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tempfile.mkdtemp())
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import main_window as mw

s = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
s.setValue("tv_inputs", "false")
if AUTO_OFF:
    s.setValue("auto_reconnect_live", "false")
w = mw.MainWindow(DemoClient(), s, PlaylistStore(s))
if w.player is None:
    print("SKIP: no embedded player here")
    os._exit(0)
w.show()


def until(cond, secs=10.0):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return bool(cond())


until(lambda: False, 0.3)
p = w.player
plays = []


def play(url, title, *a, **k):
    plays.append(url)
    p.current_url, p._frame_told = url, True
    p._play_gen = getattr(p, "_play_gen", 0) + 1
    return True


p.play = play
p.playback_position = lambda: 120.0
w.wake.acquire = lambda *a, **k: None
w.wake.release = lambda *a, **k: None
mw.launch_player = lambda *a, **k: None
one = {"name": "One", "stream_id": 1, "category_id": "1"}
URL = "http://192.0.2.1/live/u/p/1.m3u8"
out = {}

w.tv_command("tv", "on")
assert until(lambda: w._tv_on)
w._start_playback(URL, "One", None, 1, "live", item=one)
assert until(lambda: w._tv_watching and p.isVisible())
w._tv_browse("guide")
assert until(lambda: w._tv_holds_picture() and not p.isVisible())
plays.clear()
w._on_player_finished()                 # the provider ended the stream
until(lambda: False, 1.0)
out["behind"] = len(plays)              # nobody is looking: not opened again
w._tv_picture()
out["back"] = until(lambda: len(plays) == 1, 5.0)
plays.clear()
w._tv_browse("guide")
until(lambda: not p.isVisible())
w._tv_picture()                         # the stream plays: nothing to open again
until(lambda: False, 1.0)
out["again"] = len(plays)
print("RESULT" + json.dumps(out), flush=True)
os._exit(0)
"""


def _run(tmp_path, auto_off: bool) -> dict:
    pytest.importorskip("PyQt6.QtWidgets")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        env[var] = str(tmp_path / var.lower())
    code = f"AUTO_OFF = {auto_off!r}\n" + _CHILD
    got = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                         capture_output=True, text=True, timeout=180)
    if got.stdout.startswith("SKIP"):
        pytest.skip(got.stdout.strip())
    line = next((ln for ln in got.stdout.splitlines() if ln.startswith("RESULT")), None)
    assert line, got.stdout[-2000:] + got.stderr[-4000:]
    import json
    return json.loads(line[6:])


def test_a_channel_that_ended_behind_the_page_is_opened_again_on_the_picture(tmp_path):
    got = _run(tmp_path, False)
    assert got["behind"] == 0, "never opened again with nobody watching"
    assert got["back"] is True, "back on the picture it is opened again"
    assert got["again"] == 0, "once: a stream that plays is left alone"


def test_with_the_reconnect_off_it_stays_as_it_ended(tmp_path):
    got = _run(tmp_path, True)
    assert got["behind"] == 0 and got["back"] is False
