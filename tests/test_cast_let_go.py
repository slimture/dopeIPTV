"""Something played here while a cast runs: the TV lets go of the stream
first (ui/mw_cast._cast_let_go). It was opened at once, beside the TV's own
connection - one too many on an account of one - in a real window, with a
receiver that takes its time to answer."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""
import os, sys, tempfile, threading, time
from PyQt6.QtCore import QSettings, QTimer
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tempfile.mkdtemp())
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import main_window as mw

s = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
w = mw.MainWindow(DemoClient(), s, PlaylistStore(s))
if w.player is None:
    print("SKIP: no embedded player here")
    sys.exit(0)
w.show()
for _ in range(20):
    app.processEvents()
plays = []


class TV:
    active, state = None, "PLAYING/NONE"

    def __init__(self):
        self.answer = threading.Event()
        self.stopped_at = 0.0

    def stop(self):
        assert threading.current_thread() is not threading.main_thread()
        self.answer.wait(10)
        self.active, self.stopped_at = None, time.monotonic()

    def bridged(self):
        return False

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return lambda *a, **k: None


def play(url, title, *a, **k):
    plays.append((url, time.monotonic()))
    w.player.current_url = url
    return True


w.player.play = play
real_cast = w.cast


def cast():
    plays.clear()
    w.player.current_url = None
    w._playing_key = w._playing_group = None
    w.cast = TV()
    w.cast.active = object()
    w._cast_device, w._cast_ctx = "Kitchen", {}
    return w.cast


def start(n, **k):
    w._start_playback("http://192.0.2.1/live/u/p/%d.ts" % n, "Ch %d" % n, None, n, "live",
                      item={"name": "Ch %d" % n, "stream_id": n}, to_cast=False, **k)


# Opened only once the TV has answered, the window alive meanwhile.
tv = cast()
beats = []
beat = QTimer()
beat.timeout.connect(lambda: beats.append(list(plays)))
beat.start(20)
QTimer.singleShot(400, tv.answer.set)
start(1)
assert [u[-4:] for u, _ in plays] == ["1.ts"], plays
assert plays[0][1] >= tv.stopped_at > 0
assert len(beats) > 5 and not any(beats[:5]), beats
assert w._cast_device is None and w._cast_waiting == 0
beat.stop()

# Another channel meanwhile: it alone plays - and waits for the TV as well.
tv = cast()
QTimer.singleShot(150, lambda: start(3))
QTimer.singleShot(500, tv.answer.set)
start(2)
assert [u[-4:] for u, _ in plays] == ["3.ts"], plays
assert plays[0][1] >= tv.stopped_at and w._playing_key == 3

# A file of one's own waits for nothing, and wins over the one that waits.
tv = cast()
path = tempfile.mkstemp(suffix=".mkv")[1]
QTimer.singleShot(150, lambda: w._start_playback(path, "Own", None, path, "local", record=False))
start(2)
assert [u for u, _ in plays] == [path] and not tv.answer.is_set(), plays
tv.answer.set()

# Stop meanwhile, as the media keys and TV mode press it: nothing plays.
tv = cast()
stoppable = []
QTimer.singleShot(150, lambda: (stoppable.append(w._stoppable()), w.mpris_command("stop")))
start(4)
assert stoppable == [True] and not plays, (stoppable, plays)
tv.answer.set()

# A TV that never answers holds nothing up for good.
tv = cast()
w.CAST_LET_GO_S = 0.5
t0 = time.monotonic()
start(5)
assert len(plays) == 1 and 0.4 < time.monotonic() - t0 < 3 and not tv.answer.is_set()
tv.answer.set()

# Stop casting on the card, then play at once: that stop is waited for too.
tv = cast()
w.CAST_LET_GO_S = 4.0
w._end_cast("stopped from the cast card")
QTimer.singleShot(300, tv.answer.set)
start(6)
assert len(plays) == 1 and plays[0][1] >= tv.stopped_at > 0
print("LET_GO_OK", flush=True)
os._exit(0)
"""


def test_the_tv_lets_go_before_it_plays_here(tmp_path):
    pytest.importorskip("PyQt6.QtWidgets")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        env[var] = str(tmp_path / var.lower())
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=ROOT, env=env,
                         capture_output=True, text=True, timeout=120)
    if out.stdout.startswith("SKIP"):
        pytest.skip(out.stdout.strip())
    assert "LET_GO_OK" in out.stdout, out.stdout[-2000:] + out.stderr[-4000:]
