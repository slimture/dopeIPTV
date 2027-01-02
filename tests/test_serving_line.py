"""Who watches through this computer, said in its window
(ui/serving_line.py, ui/mw_serving.py): every channel a device gets, never a
private one's name, no names to a kids profile or while the parental lock is
shut, and nothing made before a device watches."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

pytest.importorskip("PyQt6")

from dopeiptv.i18n import tr  # noqa: E402
from dopeiptv.ui.serving_line import lines, songs  # noqa: E402

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _ch(name, *devices, private=False):
    return {"name": "" if private else name, "private": private,
            "viewers": [{"client": f"192.0.2.{i}", **({"device": d} if d and not private else {})}
                        for i, d in enumerate(devices, 1)]}


def test_each_watched_channel_with_its_devices():
    got = lines({"channels": [_ch("News", "Phone", "TV"), _ch("Nobody"), _ch("Sport", None)]}, True)
    assert got == ["News · Phone, TV", "Sport · " + tr("hsw_h_taken")]


def test_a_private_channel_says_neither_its_name_nor_its_device():
    st = {"channels": [_ch("Secret", "Phone", private=True)]}
    st["channels"][0]["viewers"][0]["device"] = "Phone"     # even if one were handed on
    assert lines(st, True) == [tr("private_menu")]


def test_no_names_where_they_may_not_be_said():
    st = {"channels": [_ch("News", "Phone"), _ch("Sport", "Phone", "TV")]}
    assert lines(st, False) == [tr("srv_head_watch", n=2)]
    assert lines({"channels": [_ch("News", "Phone")]}, False) == [tr("srv_head_watch_one")]


def test_a_song_is_heard_not_watched():
    st = {"channels": [_ch("News", "TV"), {**_ch("Song", "Phone"), "song": True}]}
    assert songs(st) == {"Song"} and lines(st, True) == ["News · TV", "Song · Phone"]


def test_nothing_while_nobody_watches():
    assert lines(None, True) == lines({"channels": [_ch("News")]}, True) == []


_CHILD = r"""
import os, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])
tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tmp)
s = QSettings(os.path.join(tmp, "s.ini"), QSettings.Format.IniFormat)
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.i18n import tr
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui.main_window import MainWindow
from tests.port_util import free_port
import threading

w = MainWindow(DemoClient(), s, PlaylistStore(s))
w.resize(1280, 800)
w.show()


def until(what, s=10):
    end = time.monotonic() + s
    while not what() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    assert what()


for k, v in (("nerd_enabled", "true"), ("nerd_server", "true"),
             ("nerd_server_port", str(free_port())), ("nerd_server_api_port", str(free_port()))):
    s.setValue(k, v)
assert w._server_apply()["running"]
rs = w._home.restream
assert w._serving is None               # nothing made before a device watches
now = {"channels": []}
rs.status = lambda: now


def tell():
    # As the restream does: on a thread of its own.
    t = threading.Thread(target=lambda: rs._tell("viewer.joined"))
    t.start()
    t.join()


def ch(name, *devs):
    return {"name": name, "private": False, "viewers": [{"client": "x", "device": d} for d in devs]}


now = {"channels": [ch("News", "Phone")]}
tell()
until(lambda: w._serving is not None and w._serving.isVisible())
icon = w._serving
assert icon.badge() == 0 and icon.parentWidget() is w._side_foot
for said in (icon.accessibleName(), icon.toolTip()):
    assert "News · Phone" in said and tr("srv_through_here") in said, said

# A device that comes is said once, in a passing note no history keeps.
hub = w.notices
assert hub.note_text() == tr("hsw_h_channel", device="Phone", channel="News"), hub.note_text()
assert not any("News" in h.text for h in hub.history())
hub._note_over()
now = {"channels": [ch("Sport", "Phone")]}
tell()
until(lambda: "Sport" in icon.toolTip())
assert hub.note_text() == "", "another channel is no news"
now = {"channels": []}
tell()
until(lambda: icon.isHidden())
now = {"channels": [ch("Sport", "Phone")]}
tell()
until(lambda: icon.isVisible())
assert hub.note_text() == "", "nor is one back at once"

# Several: a count of the devices, all of the channels in the menu.
now = {"channels": [ch("C1", "TV"), ch("C2", "Phone"), ch("C3", "Phone")]}
tell()
until(lambda: icon.badge() == 2)
icon.click()
m = QApplication.activePopupWidget()
assert {"C1 · TV", "C2 · Phone", "C3 · Phone", tr("hs_title")} <= {a.text() for a in m.actions()}
m.close()

# The lock shut, or a kids profile: the names go by themselves.
now = {"channels": [ch("News", "Phone")]}
tell()
until(lambda: "News" in icon.toolTip())
w._hsw_titles_ok = lambda: False
until(lambda: "News" not in icon.toolTip() and "News" not in icon.accessibleName())
assert tr("srv_head_watch_one") in icon.toolTip()
now = {"channels": [ch("News", "Phone"), ch("Late", "Tablet")]}
hub._note_over()
tell()
until(lambda: icon.badge() == 2)
assert hub.note_text() == "", "no name where none may be said"
del w._hsw_titles_ok

# Nobody watches any more: gone, and no timer left.
now = {"channels": []}
tell()
until(lambda: icon.isHidden())
assert not w._serving_look.isActive()

# A film of this computer's own that a device plays is said alike, and goes.
from types import SimpleNamespace
from dopeiptv.core.file_watch import Played
files = w._home.media_traffic.files
hub._note_over()
t = threading.Thread(target=lambda: files.end(files.begin(
    SimpleNamespace(id="d9", name="Ipad"), "x", Played("/f/a.mkv", "A film"))))
t.start()
t.join()
until(lambda: icon.isVisible())
assert "A film · Ipad" in icon.toolTip() and "A film" in hub.note_text()
files.left("d9", "/f/a.mkv")
until(lambda: icon.isHidden())
for at, film in (("192.0.2.1", "Film one"), ("192.0.2.2", "Film two")):
    hub._note_over()
    files.end(files.begin(SimpleNamespace(name="DLNA"), at, Played("/f/" + film, film)))
    until(lambda: film in hub.note_text())
    assert "192.0.2" not in hub.note_text() + icon.toolTip() + icon.accessibleName()
assert icon.badge() == 2
for at, film in (("192.0.2.1", "Film one"), ("192.0.2.2", "Film two")):
    files.left(at, "/f/" + film)
until(lambda: icon.isHidden())

# The server off while a device watched: gone at once.
now = {"channels": [ch("News", "Phone")]}
tell()
until(lambda: icon.isVisible())
w._server_stop(wait=True)
assert icon.isHidden() and rs.on_watch is None and files.on_watch is None
print("SERVING-OK")
w.close()
"""


def test_the_window_says_who_watches_through_it():
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=os.pathsep.join(
        p for p in (os.environ.get("PYTHONPATH", ""), _REPO_ROOT) if p))
    r = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                       capture_output=True, text=True, timeout=120)
    assert "SERVING-OK" in r.stdout, r.stdout[-2000:] + r.stderr[-4000:]
