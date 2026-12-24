"""TV mode's Channels and Movies ask a source again that did not answer the
first time they were opened - each time the screen is opened, never in a
loop - instead of staying empty until the app is restarted (a real window,
offscreen, in a child process as the other TV tests).
"""
from __future__ import annotations

import os
import subprocess
import sys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""
import os, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])
tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tmp)
s = QSettings(os.path.join(tmp, "s.ini"), QSettings.Format.IniFormat)
s.setValue("tv_inputs", "false")
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.i18n import tr
from dopeiptv.providers.client import DemoClient
import dopeiptv.ui.main_window as mw

mw.launch_player = lambda *a, **k: None


class Client(DemoClient):
    down = True

    def vod_categories(self):
        if self.down:
            raise OSError("no answer")
        return [{"category_id": "9", "category_name": "Drama"}]

    def vod_streams(self, category_id=None):
        return [{"stream_id": 100, "name": "Film", "category_id": "9"}]

    def live_categories(self):
        if self.down:
            raise OSError("no answer")
        return [{"category_id": "1", "category_name": "Info & Updates"},
                {"category_id": "2", "category_name": "Sweden"}]

    def live_streams(self, category_id=None):
        rows = [{"stream_id": i + 1, "num": i + 1, "name": f"Info {i + 1}", "stream_icon": "",
                 "category_id": "1", "epg_channel_id": ""} for i in range(3)]
        rows += [{"stream_id": 10 + i, "num": 10 + i, "name": f"SE {i}", "stream_icon": "",
                  "category_id": "2", "epg_channel_id": f"se{i}.se"} for i in range(4)]
        return [r for r in rows if category_id in (None, r["category_id"])]

    def live_url(self, sid, fmt="ts"):
        return f"http://tv.invalid/{sid}.ts"


w = mw.MainWindow(Client(), s, PlaylistStore(s))
if w.player is None:
    print("TV_SKIP: no embedded player here", flush=True)
    os._exit(0)
w.player.play = lambda *a, **k: True
w.wake.acquire = w.wake.release = lambda *a, **k: None
w.show()


def spin(secs=0.2):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)


def until(cond, secs=5.0):
    end = time.monotonic() + secs
    while not cond() and time.monotonic() < end:
        spin(0.02)
    return cond()


spin(0.6)
assert w.handle_command({"tv": True})["ok"]
spin(0.3)
page = w._tv_page
asked = []
for name in ("live_categories", "vod_categories"):
    fn = getattr(Client, name)
    setattr(Client, name, lambda self, fn=fn, name=name: (asked.append(name), fn(self))[1])
for key, name in (("channels", "live_categories"), ("vod", "vod_categories")):
    Client.down = True
    asked.clear()
    scr = page.show_screen(key)
    assert until(lambda: asked.count(name) == 1), (key, asked)
    assert until(lambda: scr.note.text() != tr("status_loading_channels")), key
    spin(0.3)
    assert asked.count(name) == 1, (key, asked)         # one ask for one look
    if key == "channels":
        # The guide waits for Channels: a failed ask is no loop between them.
        page.show_screen("guide")
        spin(0.5)
        assert asked.count(name) <= 2, asked
    Client.down = False
    page.show_screen("home")
    page.show_screen(key)
    assert until(lambda: scr.cats.count() >= 2), (key, scr.cats.count())
print("TV_OK", flush=True)
os._exit(0)
"""


def test_a_source_that_did_not_answer_is_asked_again(tmp_path):
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", HOME=str(tmp_path))
    env["PYTHONPATH"] = os.pathsep.join(
        [_REPO_ROOT, *filter(None, [os.environ.get("PYTHONPATH")])])
    r = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                       capture_output=True, text=True, timeout=180)
    if "TV_SKIP" in r.stdout:
        return
    assert "TV_OK" in r.stdout, (r.stdout + r.stderr)[-3000:]
