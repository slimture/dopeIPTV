"""Where Music's lists were (ui/mw_music.py's ``_mu_spots``), in a real
window (offscreen) over a library of our own on the disk: each section's
list - and each library's - comes back where it was scrolled and the card
the keys were on, when its tab is picked again, when its tab is the way out
of an album, and when the other library was looked at meanwhile. Now
playing's way into Music opens the song's album even from the queue, the
card it was opened from shown again on Back, and waits for a library still
being read instead of landing in the queue."""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""
import json, os, sys, tempfile, time
from types import SimpleNamespace
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
tmp = tempfile.mkdtemp()
os.environ["XDG_CACHE_HOME"] = os.path.join(tmp, "cache")
from PyQt6.QtCore import QSettings
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tmp)
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import main_window as mw
from dopeiptv.ui import mw_music_server as ms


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
for a in range(48):
    for n in (1, 2):
        flac(os.path.join(lib, f"Artist {a:02d}", f"Album {a:02d}", f"{n:02d} T.flac"),
             [f"ARTIST=Artist {a:02d}", f"ALBUM=Album {a:02d}", f"TITLE=Song {a}-{n}",
              f"TRACKNUMBER={n}"])
s = QSettings(os.path.join(tmp, "s.ini"), QSettings.Format.IniFormat)
s.setValue("local_dirs", json.dumps([lib]))
w = mw.MainWindow(DemoClient(), s, PlaylistStore(s))
if w.player is None:
    print("SKIP: no embedded player here")
    sys.exit(0)
w.resize(1300, 800)
w.show()
out = {}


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
w._show_place("music")
page = w._mu_page
until(lambda: w._mu_lib is not None and len(w._mu_tracks) == 96
      and w._mu_scan is not None and w._mu_scan.done)
pump(20)
bar = page.area.verticalScrollBar()
out["room"] = bar.maximum()


def current():
    idx = page.view.currentIndex()
    items = page.view.items()
    return items[idx.row()].key if idx.isValid() and idx.row() < len(items) else None


# 1. Each section's list where it was left.
w._mu_section_picked("albums"); pump(20)
bar.setValue(900); pump(10)
w._mu_section_picked("artists"); pump(20)
first_artists = bar.value()
bar.setValue(600); pump(10)
w._mu_section_picked("albums"); pump(20)
albums_again = bar.value()
w._mu_section_picked("artists"); pump(20)
out["tabs"] = [first_artists, albums_again, bar.value()]

# 2. The section's own tab inside an album: Back to its list as it was.
w._mu_section_picked("albums"); pump(20)
bar.setValue(1000); pump(10)
album = page.view.items()[30]
w._mu_activate(album); pump(10)
inside = [w._mu_open[0], bar.value()]
w._mu_section_picked("albums"); pump(30)
out["tab_back"] = inside + [w._mu_open, bar.value()]

# 3. Now playing from the queue: the song's album, and Back shows its card.
song = next(t.path for t in w._mu_tracks if "Album 40" in t.path)
w._mu_section_picked("queue"); pump(20)
w._mu_jump(song); pump(30)
opened = [w._mu_section(), w._mu_open[0] if w._mu_open else None]
page.back.click(); pump(30)
key = current()
item = next((c for c in page.view.items() if c.key == key), None)
row = page.view.model().index(page.view.items().index(item), 0) if item else None
rect = page.view.visualRect(row) if row is not None else None
top = page.view.mapTo(page.area.widget(), rect.topLeft()).y() if rect is not None else -1
out["jump"] = opened + [w._mu_open, item.title if item else None,
                        bar.value() <= top <= bar.value() + page.area.viewport().height()]

# 4. A library still being read is waited for, never the queue meanwhile.
w._mu_section_picked("queue"); pump(20)
new = os.path.join(lib, "Artist 99", "Album 99", "01 T.flac")
flac(new, ["ARTIST=Artist 99", "ALBUM=Album 99", "TITLE=New", "TRACKNUMBER=1"])
w._mu_loaded = False                  # the index from before still to be read
w._mu_jump(new)                       # ...which the place's look starts on the pool
waiting = [w._mu_section(), w._mu_jump_wait is not None]
until(lambda: w._mu_open is not None)  # read, then walked: the new song found
pump(10)
out["wait"] = waiting + [w._mu_section(), w._mu_open[0] if w._mu_open else None,
                         w._mu_jump_wait is None, current()]
# A song no album holds: the queue, at once.
w._mu_jump(os.path.join(tmp, "elsewhere.flac")); pump(20)
out["no_album"] = [w._mu_section(), w._mu_open, w._mu_jump_wait is None]

# 5. The other library looked at meanwhile: each where it was left.
w._mu_section_picked("albums"); pump(20)
bar.setValue(800); pump(10)
paired = SimpleNamespace(sid="0" * 32, name="NAS", kids=False, may=lambda scope: True)
w._mu_srv_paired = lambda: paired
w._mu_srv_offered = lambda: True
w._mu_srv_fresh = lambda: None
w._mu_srv_walk_watch = lambda: None
w._mu_take(ms.Sorted(w._mu_shelf(ms.OWN).tracks, {}, ms.SERVER), ms.SERVER)
w._mu_library_pick(ms.SERVER); pump(30)
on_server = [w._mu_at, bar.value()]
bar.setValue(300); pump(10)
w._mu_library_pick(ms.OWN); pump(30)
own_again = bar.value()
w._mu_library_pick(ms.SERVER); pump(30)
out["libraries"] = on_server + [own_again, bar.value()]
print("RESULT" + json.dumps(out), flush=True)
os._exit(0)
"""


@pytest.fixture(scope="module")
def seen(tmp_path_factory):
    pytest.importorskip("PyQt6.QtWidgets")
    home = tmp_path_factory.mktemp("music-spots")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
        env[var] = str(home / var.lower())
    out = subprocess.run([sys.executable, "-c", _CHILD],
                         cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    if out.stdout.startswith("SKIP"):
        pytest.skip(out.stdout.strip())
    line = next((ln for ln in out.stdout.splitlines() if ln.startswith("RESULT")), None)
    assert line, out.stdout[-2000:] + out.stderr[-4000:]
    return json.loads(line[6:])


def test_the_window_has_room_to_scroll(seen):
    assert seen["room"] > 1200


def test_each_section_comes_back_where_it_was(seen):
    first_artists, albums_again, artists_again = seen["tabs"]
    assert first_artists == 0                   # never looked at: from its top
    assert albums_again == 900 and artists_again == 600


def test_the_sections_own_tab_inside_an_album_is_back_to_its_list(seen):
    kind, inside, opened, top = seen["tab_back"]
    assert kind == "album" and inside == 0
    assert opened is None and top == 1000


def test_now_playing_opens_the_album_even_from_the_queue(seen):
    section, kind, opened, title, shown = seen["jump"]
    assert section == "albums" and kind == "album"
    assert opened is None and title == "Album 40" and shown


def test_a_library_still_read_is_waited_for(seen):
    section, waiting, then, opened, done, card = seen["wait"]
    assert section == "queue" and waiting            # nothing moved meanwhile
    assert then == "albums" and opened == "album" and done
    assert card and card.endswith("Album 99/01 T.flac")
    section, opened, done = seen["no_album"]
    assert section == "queue" and opened is None and done


def test_each_library_comes_back_where_it_was(seen):
    at, first, own_again, server_again = seen["libraries"]
    assert at == "server" and first == 0
    assert own_again == 800 and server_again == 300
