"""The player's first play of a run starts the mpv core, and starting it
lets the event loop run: a play that arrives there (a second key press, a
remote's command) runs whole inside the first. The first one then gives way
- it once went on with a rewind buffer the other had left, so the window
said one channel, the player was told to load a dead address of the other,
and the statistics began for the wrong one. A real window (offscreen, in a
child process); the mpv core and the provider's connection are stand-ins."""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""
import json, os, sys, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["DOPEIPTV_NETWORK"] = "0"
from pathlib import Path
from unittest.mock import MagicMock
from PyQt6.QtCore import QSettings, QTimer
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tempfile.mkdtemp())
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])
from dopeiptv.core.dvr_pool import DvrPool
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import main_window as mw

s = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
w = mw.MainWindow(DemoClient(), s, PlaylistStore(s))
if w.player is None:
    print("SKIP: no embedded player here")
    os._exit(0)
w.show()
for _ in range(20):
    app.processEvents()
p = w.player
assert p.video.mpv is None, "the core starts with the first play"


class Connection:                      # the provider's, counted and never made
    def __init__(self, url, store, **k):
        self.url, self.state, self.connections, self.alive = url, "connecting", 0, False
        self.refused, self.cuts, self.failed_tries = None, 0, 0
        self.contested = self.hls_hint = False

    def start(self):
        self.state = "streaming"

    def stop(self, wait=0.0):
        self.state = "stopped"

    def join(self, timeout=None):
        pass


p._dvr_pool = DvrPool(Path(tempfile.mkdtemp()), 600, 1 << 30, ingest_factory=Connection)
loads = []
core = MagicMock()
core.play.side_effect = loads.append
core.command.side_effect = lambda *a: loads.append(a[1]) if a and a[0] == "loadfile" else None
p.video.ensure_started = lambda: setattr(p.video, "mpv", core)
w.wake.acquire = lambda *a, **k: None
external = []
mw.launch_player = lambda *a, **k: external.append(a[:2])
begun = []
w._stats_begin = lambda key, *a, **k: begun.append(key)

one = {"name": "One", "stream_id": 1, "category_id": "1"}
two = {"name": "Two", "stream_id": 2, "category_id": "1"}
A, B = "http://192.0.2.1/live/u/p/1.ts", "http://192.0.2.1/live/u/p/2.ts"
# Queued as the first play begins: it runs while the core starts.
QTimer.singleShot(0, lambda: w._start_playback(B, "Two", None, 2, "live", item=two))
time.sleep(0.05)
w._start_playback(A, "One", None, 1, "live", item=one)

sess = p._dvr
port = str(sess.server.port) if sess is not None and sess.server is not None else ""
print("RESULT" + json.dumps({
    "window": w._playing_key, "player": p.current_url, "session": sess.url if sess else None,
    "loads": len(loads), "last_to_session": bool(port and loads and f":{port}/" in loads[-1]),
    "begun": begun, "external": external}), flush=True)
os._exit(0)
"""


def test_a_play_that_arrives_while_the_core_starts_is_the_one_that_plays(tmp_path):
    pytest.importorskip("PyQt6.QtWidgets")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        env[var] = str(tmp_path / var.lower())
    got = subprocess.run([sys.executable, "-c", _CHILD], cwd=ROOT, env=env,
                         capture_output=True, text=True, timeout=180)
    if got.stdout.startswith("SKIP"):
        pytest.skip(got.stdout.strip())
    line = next((ln for ln in got.stdout.splitlines() if ln.startswith("RESULT")), None)
    assert line, got.stdout[-2000:] + got.stderr[-4000:]
    seen = json.loads(line[6:])
    two = "http://192.0.2.1/live/u/p/2.ts"
    assert seen["window"] == 2 and seen["player"] == two and seen["session"] == two, seen
    assert seen["loads"] == 1 and seen["last_to_session"], "one load, of the buffer that is open"
    assert seen["begun"] == [2], "nothing told of the play that gave way"
    assert seen["external"] == []
