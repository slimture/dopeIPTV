"""Back to a long list of the home server's music lands where it was
(ui/mw_music.py's ``_mu_focus`` and ``_mu_scroll_when``), in a real window
(offscreen) with the server's answers stood in for: Artists scrolled far
down, an artist and its album opened, a song played, Back twice - the
artists' page where it was and on the artist, not at its top, and still
there once the server's catalogue was read again. The page takes the list's
height a moment after its cards, so the place waits for it."""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QScrollBar

from dopeiptv.ui import mw_music

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""

import json, os, sys, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
tmp = tempfile.mkdtemp()
os.environ["XDG_CACHE_HOME"] = os.path.join(tmp, "cache")
from types import SimpleNamespace
from unittest.mock import patch
from PyQt6.QtCore import QBuffer, QByteArray, QRect, QSettings, Qt
from PyQt6.QtGui import QImage
from PyQt6.QtTest import QTest
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tmp)
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])

from dopeiptv.core import server_link, server_songs, server_viewer
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.i18n import set_language, tr
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import main_window as mw
from dopeiptv.ui import mw_music_server as ms

set_language("en")


def flac(path, fields, seconds=185):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    def block(kind, data, last=False):
        return bytes([kind | (0x80 if last else 0)]) + len(data).to_bytes(3, "big") + data
    info = bytearray(34)
    info[10:18] = ((44100 << 44) | (1 << 41) | (15 << 36) | (44100 * seconds)).to_bytes(8, "big")
    vendor = b"ref"
    body = len(vendor).to_bytes(4, "little") + vendor + len(fields).to_bytes(4, "little")
    for f in fields:
        f = f.encode()
        body += len(f).to_bytes(4, "little") + f
    with open(path, "wb") as fh:
        fh.write(b"fLaC" + block(0, bytes(info)) + block(4, body, last=True))


lib = os.path.join(tmp, "Musik")
for n, title in enumerate(["Första", "Andra"], 1):
    flac(os.path.join(lib, "Kent", "Isola", f"{n:02d} {title}.flac"),
         ["ARTIST=Kent", "ALBUM=Isola", f"TITLE={title}", f"TRACKNUMBER={n}", "DATE=1997"])

# The server's music, as core/server_songs.py reads it.
SID = "f" * 32
AL1, AL2 = "al_" + "1" * 20, "al_" + "2" * 20
tid = lambda n: "t_" + f"{n:020x}"
albums, songs = [], []
n = 0
for a in range(150):
    al = "al_" + f"{a:020d}"
    albums.append(server_songs.AlbumRow(al, f"Artist {a:03d}"))
    for k in range(1, 4):
        n += 1
        songs.append(server_songs.SongRow(tid(n), al, f"Song {a}-{k}", f"Artist {a:03d}", f"Album {a:03d}", 1, k, "2000", 200.0, "flac"))
img = QImage(8, 8, QImage.Format.Format_RGB32)
img.fill(0xFF3366)
raw = QByteArray()
buf = QBuffer(raw)
buf.open(QBuffer.OpenModeFlag.WriteOnly)
img.save(buf, "JPG")
JPEG = bytes(raw)
looks, reads, covers, broken = [], [], [], []


def look(p):
    looks.append(p.sid)
    if broken:
        raise server_link.LinkError("unreachable")
    return server_songs.State(False, False, False, 150, 150, 450)


def catalogue(p):
    reads.append(p.sid)
    return server_songs.tracks_of(p.sid, albums, songs)


def cover(p, t):
    covers.append(t)
    return None


server_songs.look, server_songs.catalogue, server_songs.cover = look, catalogue, cover
# Who this computer is there: two of the household and neither its namesake, so
# it is the person's to say - nobody is chosen in this file.
whos = []


def viewers(p):
    whos.append(p.sid)
    return server_viewer.Viewers((server_viewer.Viewer("anna", "Anna"),
                                  server_viewer.Viewer("bo", "Bo", "green")), "")


server_viewer.viewers = viewers


class Relay:
    made = 0

    def music_url(self, t, fmt):
        Relay.made += 1
        return f"http://127.0.0.1:1/k{Relay.made}/{t}.{fmt}"

    def owns(self, url):
        return str(url).startswith("http://127.0.0.1:1/")


s = QSettings(os.path.join(tmp, "s.ini"), QSettings.Format.IniFormat)
s.setValue("local_dirs", json.dumps([lib]))
s.setValue("music_art_online", "false")
store = PlaylistStore(s)
w = mw.MainWindow(DemoClient(), s, store)
if w.player is None:
    print("SKIP: no embedded player here")
    sys.exit(0)
w.show()

def pump(n=10):
    for _ in range(n):
        app.processEvents()
        time.sleep(0.01)


def until(cond, secs=30.0):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if cond():
            return True
        pump(3)
    return bool(cond())


pump(20)
def play(url, title, *a, **k):
    w.player.current_url = url
    return True
w.player.play = play
w.player.set_replaygain = lambda mode: None
w.wake.acquire = lambda *a, **k: None
paired = SimpleNamespace(sid=SID, name="NAS", kids=False, may=lambda scope: scope == "watch")
relay = Relay()
w._hs_paired = lambda: paired
w._hs_relay_for = lambda _p: relay
w._hs_relay = relay
w._hs_hold_relay = lambda: None
w.resize(1300, 800)
w._show_place("music")
page, libs = w._mu_page, w._mu_side_libs
until(lambda: libs.isVisible())
w._mu_library_pick(ms.SERVER)
until(lambda: w._mu_at == ms.SERVER and len(w._mu_shelf(ms.SERVER).tracks) == 450)
pump(20)
bar = page.area.verticalScrollBar()
w._mu_section_picked("artists")
pump(20)
out = {"room": bar.maximum()}
bar.setValue(min(bar.maximum(), 6000))
pump(10)
was = bar.value()
card = None
for i, c in enumerate(page.view.items()):
    r = page.view.visualRect(page.view.model().index(i, 0))
    if page.view.mapTo(page.area.widget(), r.topLeft()).y() > was + 50:
        card = c
        break
w._mu_activate(card)
pump(20)
w._mu_activate(page.view.items()[0])
pump(20)
song = [c for c in page.view.items() if str(c.key).startswith("track:")][0]
w._mu_activate(song)
pump(40)
out["playing"] = bool(w.player.current_url)
page.back.click()
pump(30)
out["artist"] = w._mu_open == ("artist", card.key.split(":", 1)[1])
page.back.click()
seen = []
for _ in range(8):
    pump(25)
    seen.append(bar.value())
cur = page.view.currentIndex()
out["back"] = [w._mu_open, seen[-1], was, page.view.items()[cur.row()].key if cur.isValid() else None,
               card.key]
# The server asked again a minute later and its catalogue read anew: still there.
w._mu_srv_asked = 0
w._mu_srv_read_at = 0
w._mu_srv_look(force=True)
until(lambda: not w._mu_srv_loading and not w._mu_srv_asking, 10)
pump(30)
out["after_look"] = bar.value()
print("RESULT " + json.dumps(out), flush=True)
os._exit(0)
"""


@pytest.fixture(scope="module")
def seen():
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""))
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=ROOT, env=env,
                         capture_output=True, text=True, timeout=240)
    if "SKIP:" in out.stdout:
        pytest.skip(out.stdout.strip())
    line = [x for x in out.stdout.splitlines() if x.startswith("RESULT ")]
    assert line, out.stdout[-2000:] + out.stderr[-4000:]
    return json.loads(line[-1][len("RESULT "):])


def test_back_twice_lands_where_the_long_list_was(seen):
    assert seen["room"] > 6000 and seen["playing"] and seen["artist"]
    opened, top, was, current, card = seen["back"]
    assert opened is None and top == was and current == card


def test_still_there_after_the_catalogue_is_read_again(seen):
    assert seen["after_look"] == seen["back"][2]


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def _bar(high: int) -> QScrollBar:
    bar = QScrollBar(Qt.Orientation.Vertical)
    bar.setRange(0, high)
    return bar


def test_waits_for_the_page_to_be_that_tall(app):
    bar = _bar(0)
    mw_music._MusicMixin._mu_scroll_when(bar, 900, lambda: True)
    bar.setRange(0, 400)
    assert bar.value() == 400
    bar.setRange(0, 2000)
    assert bar.value() == 900
    bar.setValue(10)
    bar.setRange(0, 3000)
    assert bar.value() == 10, "done once it got there"


def test_a_scroll_made_meanwhile_wins(app):
    bar = _bar(100)
    mw_music._MusicMixin._mu_scroll_when(bar, 900, lambda: True)
    bar.setValue(50)
    bar.setRange(0, 2000)
    assert bar.value() == 50


def test_another_list_shown_meanwhile_is_left_alone(app):
    bar = _bar(0)
    mw_music._MusicMixin._mu_scroll_when(bar, 900, lambda: False)
    bar.setRange(0, 2000)
    assert bar.value() == 0
