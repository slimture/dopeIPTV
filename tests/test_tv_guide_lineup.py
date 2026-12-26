"""TV mode's guide covers the channels TV mode's Channels shows - read
first when Channels was never opened - and Channels opens on the favorite
channels, else on the category the window's TV list was last on, else on
the first real category. The guide never falls back to the whole line-up
just because Channels was not opened: a provider's list begins with its
headings and info channels, which have no guide, and the board looked empty
(a real window, offscreen, in a child process as the other TV tests).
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

mw.launch_window = lambda *a, **k: None


class Client(DemoClient):
    def live_categories(self):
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
assert not w._favorite_channels()
# The window's TV list was last on Sweden.
w._last_cat["live"] = 2                       # an int: the provider's ids come either way
assert w.handle_command({"tv": True})["ok"]
spin(0.3)
page = w._tv_page
guide = page.screen("guide")


def names():
    g = guide.grid
    return [c.get("name") for c in g.channels] if g is not None else None


# 1. The guide first, Channels never opened: Sweden's channels, as Channels
#    shows them - never the whole line-up from its info channels.
assert "channels" not in page.screens              # never opened
page.show_screen("guide")
assert until(lambda: guide.grid is not None), "the guide is made once Channels' are in"
chans = page.screens["channels"]
assert names() == ["SE 0", "SE 1", "SE 2", "SE 3"], names()
assert (chans.cats.current_item() or {}).get("name") == "Sweden"
assert guide.note.isHidden()

# 2. Nothing known of the window's list: the first real category, as before.
w._last_cat.pop("live", None)
chans.rebuild()
guide.rebuild()
assert until(lambda: names() == ["Info 1", "Info 2", "Info 3"]), names()
assert (chans.cats.current_item() or {}).get("name") == "Info & Updates"

# 3. Favorite channels: they come first, in Channels and in the guide.
w.favs.add("all", {"stream_id": 11, "name": "SE 1", "num": 11, "epg_channel_id": "se1.se"})
w._last_cat["live"] = "2"
chans.rebuild()
guide.rebuild()
assert until(lambda: names() == ["SE 1"]), names()
assert (chans.cats.current_item() or {}).get("name") == tr("nav_favorites")

# 4. Picking another category in Channels: the guide follows it.
page.show_screen("channels")
spin(0.2)
chans.cats.set_row(next(i for i, r in enumerate(chans.cats.items()) if r.get("name") == "Sweden"))
chans.load_channels()
assert until(lambda: chans.chans.count() == 4)
page.show_screen("guide")
assert until(lambda: names() == ["SE 0", "SE 1", "SE 2", "SE 3"]), names()
print("OK", flush=True)
os._exit(0)
"""


def test_tv_guide_covers_what_channels_shows():
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=_REPO_ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""))
    r = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                       capture_output=True, text=True, timeout=180)
    if "TV_SKIP" in r.stdout:
        return
    assert "OK" in r.stdout, r.stdout[-3000:] + r.stderr[-6000:]
