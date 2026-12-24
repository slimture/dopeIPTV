"""TV mode at a title's end: the next episode plays on, however long it
takes to come, and only when nothing follows does the page come back. The
real window with its real signals, the player's own play() left out."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_START = r"""
import os, sys, tempfile, time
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
w._ask_resume = lambda at: at
w._links_later = lambda *a, **k: False
w.client.episode_url = lambda i, e=None: "http://192.0.2.9/series/u/p/%s.mp4" % i
played, looks = [], []


def play(url, title, *a, **k):
    played.append(url)
    w.player.current_url = url
    return True


w.player.play = play
w.player.stop_btn.clicked.connect(lambda: played.append("stop"))
look = w._tv_after_finish


def looked():
    looks.append(1)
    look()


w._tv_after_finish = looked


def until(what, seconds=40.0):
    end = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < end, (played, looks)
        app.processEvents()
        time.sleep(0.005)


w.enter_tv_mode()
until(lambda: w._tv_on)
eps = [{"id": n, "name": "Episode %d" % n, "season": 1, "episode_num": n,
        "container_extension": "mp4"} for n in (1, 2)]


def start(n):
    w.series_ctx = {"series_id": 7, "name": "Show"}
    w._ep_queue_override, w._ep_index_override = eps, n - 1
    w._start_playback(w.client.episode_url(n), "Episode %d" % n, None, n, "episode",
                      record=False, item=eps[n - 1])
    until(lambda: w._tv_watching)


ONE, TWO = w.client.episode_url(1), w.client.episode_url(2)
start(1)
"""

_CASES = {
    "the_next_episode_plays_on": r"""
w.player.finished.emit()
assert played == [ONE, TWO], played
until(lambda: looks)
assert played == [ONE, TWO] and w._tv_watching, played
""",
    "a_next_episode_slow_to_come_is_waited_for": r"""
# The home server asked for it, off the window's thread: longer than one look.
w._advance_to_next_episode = lambda *a, **k: True
w.player.finished.emit()
until(lambda: len(looks) == 2)
assert played == [ONE] and w._tv_watching, played
start(2)
until(lambda: len(looks) == 3)
assert played == [ONE, TWO] and w._tv_watching, played
""",
    "a_question_on_the_screen_is_waited_for": r"""
from dopeiptv.ui.tv_widgets import TvAsk
w.settings.setValue("autoplay_next_episode", "false")
d = TvAsk(w, "Resume?", "", [("Yes", "primary")])
w.player.finished.emit()
timer = QTimer()
timer.timeout.connect(lambda: len(looks) >= 2 and d.reject())
timer.start(20)
QTimer.singleShot(60000, lambda: os._exit(3))
d.exec()
assert len(looks) >= 2 and played == [ONE], (looks, played)
until(lambda: played[-1] == "stop")
""",
    "nothing_after_it_and_the_page_comes_back": r"""
start(2)
w.player.finished.emit()
until(lambda: looks)
until(lambda: not w._tv_watching)
assert played == [ONE, TWO, "stop"], played
""",
}


@pytest.mark.parametrize("name", sorted(_CASES))
def test_at_an_episodes_end(name, tmp_path):
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", HOME=str(tmp_path), PYTHONPATH=os.pathsep.join(
        [ROOT, *filter(None, [os.environ.get("PYTHONPATH")])]))
    for var in ("CONFIG", "CACHE", "DATA", "STATE"):
        env[f"XDG_{var}_HOME"] = str(tmp_path / var.lower())
    r = subprocess.run([sys.executable, "-c", _START + _CASES[name] + "\nprint('OK')\nos._exit(0)\n"],
                       cwd=ROOT, env=env, capture_output=True, text=True, timeout=180)
    if r.stdout.startswith("SKIP"):
        pytest.skip(r.stdout.strip())
    assert r.stdout.strip().endswith("OK"), (r.stdout + r.stderr)[-3000:]
