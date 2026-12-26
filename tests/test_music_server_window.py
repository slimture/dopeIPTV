"""The paired home server's music in a real window (offscreen; the server's
answers stood in for, ui/mw_music_server.py): LIBRARY in the left column
only while the server shares music with this computer - never in a kids
profile -, two libraries that never mix, the server's shown with its pill in
the header, its playlists asking who one is and no star while nobody is
chosen there (tests/test_music_viewer_window.py chooses), a song of it
played through the relay
under its name in the app with nothing kept in History, the queue and Now
playing saying where it is from, Now playing's jump back to its library, a
cover fetched once into the app's cache, and a server that cannot be reached
said nowhere."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from types import SimpleNamespace
from typing import Any

import pytest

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
albums = [server_songs.AlbumRow(AL1, "Robyn"), server_songs.AlbumRow(AL2, "Bob Hund")]
songs = [server_songs.SongRow(tid(1), AL1, "Honey", "Robyn", "Honey", 1, 1, "2018", 240.0, "flac"),
         server_songs.SongRow(tid(2), AL1, "Missing U", "Robyn", "Honey", 1, 2, "2018", 200.0, "flac"),
         server_songs.SongRow(tid(3), AL2, "Tralala", "Bob Hund", "Omslag", 1, 1, "1996", 180.0, "mp3")]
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
    return server_songs.State(False, False, False, 2, 2, 3)


def catalogue(p):
    reads.append(p.sid)
    return server_songs.tracks_of(p.sid, albums, songs)


def cover(p, t):
    covers.append(t)
    return JPEG if t == tid(1) else None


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
store = PlaylistStore(s)
w = mw.MainWindow(DemoClient(), s, store)
if w.player is None:
    print("SKIP: no embedded player here")
    sys.exit(0)
w.show()
out = {}


def pump(n=10):
    for _ in range(n):
        app.processEvents()
        time.sleep(0.01)


def until(cond, secs=20.0):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if cond():
            return True
        pump(3)
    return bool(cond())


pump(20)
plays = []


def play(url, title, *a, **k):
    plays.append([url, title])
    w.player.current_url = url
    return True


w.player.play = play
w.player.set_replaygain = lambda mode: None
w.wake.acquire = lambda *a, **k: None
paired = SimpleNamespace(sid=SID, name="NAS", kids=False, may=lambda scope: scope == "watch")
state = {"paired": None}
relay = Relay()
w._hs_paired = lambda: state["paired"]
w._hs_relay_for = lambda _p: relay
w._hs_relay = relay
w._hs_hold_relay = lambda: None
w._apply_sidebar_chrome(False)      # small offscreen displays start on the icon rail

# Not paired: Music is as it always was.
w._show_place("music")
page, libs = w._mu_page, w._mu_side_libs
until(lambda: w._mu_lib is not None and len(w._mu_tracks) == 2)
pump(10)
out["unpaired"] = [libs.isVisible(), w._mu_side_lib_title.isVisible(), looks == [],
                   page.header._count_full, page.origin.isVisible(),
                   w._mu_side_lists.isVisible(), whos == []]

# Paired with a server that shares music: LIBRARY, this computer's still shown.
state["paired"] = paired
w._show_place("tv")
w._show_place("music")
until(lambda: libs.isVisible())
pump(5)
out["offered"] = [[libs.item(i).text(), libs.item(i).data(ms.COUNT_ROLE),
                   libs.item(i).data(Qt.ItemDataRole.AccessibleTextRole)]
                  for i in range(libs.count())]
out["offered_at"] = [w._mu_at, libs.currentRow(), [c.title for c in page.view.items()],
                     page.header._count_full, reads == [], w._mu_side_lib_title.text()]

# The server's library picked: its albums alone, its pill, and - nobody chosen
# there - no star, its playlists asking who one is.
QTest.mouseClick(libs.viewport(), Qt.MouseButton.LeftButton,
                 pos=libs.visualItemRect(libs.item(1)).center())
until(lambda: w._mu_at == ms.SERVER and len(page.view.items()) == 2)
until(lambda: w._mu_who_state == "ask")
pump(5)
side = w._mu_side_lists
out["server"] = [sorted(c.title for c in page.view.items()), page.header._count_full,
                 page.origin.isVisible(), page.origin.name(), page.origin.accessibleName(),
                 page.header.switch.keys(), page.view.stars_shown(), libs.currentRow(),
                 w._mu_side_lists.isVisible(), w._mu_side_add.isVisible(),
                 s.value(ms.LIB_KEY), page.new_list.isVisible()]
out["nobody"] = [[side.item(i).text() for i in range(side.count())],
                 w._mu_side_who.isVisible(), w._mu_side_title.isVisible(), len(whos),
                 s.value("home_server_viewer", "")]
out["names"] = sorted(t.path for t in w._mu_tracks)
w._mu_section_picked("artists")
out["server_artists"] = sorted(c.title for c in page.view.items())
w._mu_section_picked("songs")
out["server_songs"] = sorted(c.title for c in page.view.items())
w._mu_section_picked("albums")

# A cover is fetched once into the app's cache; a miss is not kept.
until(lambda: len(w._mu_shelf(ms.SERVER).inner) == 1 and len(covers) >= 2)
kept = list(w._mu_shelf(ms.SERVER).inner.values())
out["covers"] = [sorted(set(covers)), len(covers), [os.path.isfile(p) for p in kept],
                 [os.path.basename(os.path.dirname(p)) for p in kept],
                 [oct(os.stat(p).st_mode & 0o777) for p in kept]]

# An album of the server's opened and played: through the relay, nothing kept.
before = json.dumps(w.history.items()) if hasattr(w.history, "items") else ""
honey = next(c for c in page.view.items() if c.title == "Honey")
w._mu_activate(honey)
out["album"] = [c.title for c in page.view.items()]
page.head.play.emit()
pump(10)
lp = w._last_playback
np = w.player.now_playing()
out["played"] = [plays[-1], lp["kind"], lp["key"], bool(lp["item"].get("_srv_song")),
                 [it["name"] for it in w._track_queue], w._track_index]
out["history_same"] = (json.dumps(w.history.items()) if hasattr(w.history, "items") else "") == before
out["now"] = [np is not None and np.music, np.title, list(np.lines), np.stars, np.coming,
              [r.key for r in np.songs], [r.mark is not None for r in np.songs]]
controls = w.player._np_card.controls
out["controls"] = [controls.star.isVisible(), controls.add.isVisible(),
                   controls.prev.isVisible(), controls.next.isVisible()]
out["pill"] = [w.player.origin_name(), w._mu_srv_pill()]
out["gapless"] = w._np_next_song() is None
stars_before = [list(w._mu_stars("own")), list(w._mu_stars("server"))]
w._mu_toggle_star(lp["key"])
out["no_star"] = [list(w._mu_stars("own")), list(w._mu_stars("server"))] == stars_before
out["cover_now"] = until(lambda: w.player.now_playing().art is not None, 5.0)

# The next song: its own address, made for that play.
out["step"] = [w._queue_step(1), plays[-1], w._track_index, w._last_playback["key"]]

# Now playing's jump comes back to the server's library, from this computer's.
QTest.mouseClick(libs.viewport(), Qt.MouseButton.LeftButton,
                 pos=libs.visualItemRect(libs.item(0)).center())
pump(5)
out["own_again"] = [w._mu_at, [c.title for c in page.view.items()], page.origin.isVisible(),
                    "lists" in page.header.switch.keys(), page.view.stars_shown(),
                    w._mu_side_lists.isVisible(), page.header._count_full]
w._show_place("tv")
w._sidebar_logo.clicked.emit()
pump(8)
view = page.view
out["jump"] = [w._place, w._mu_at, w._mu_open, libs.currentRow(),
               view.currentIndex().isValid() and view.items()[view.currentIndex().row()].title]

# One's own song put next after a server's: the queue holds both, each its own.
w._mu_library_pick(ms.OWN)
forsta = next(t for t in w._mu_tracks if t.title == "Första")
w._mu_enqueue([forsta], True)
tralala = next(t for t in w._mu_shelf(ms.SERVER).tracks if t.title == "Tralala")
w._mu_enqueue([tralala], False)
np = w.player.now_playing()
out["mixed"] = [[it["name"] for it in w._track_queue], [bool(r.key) for r in np.songs],
                [r.mark is not None for r in np.songs]]
# Now playing's own list of what comes: the server's mark where a star would be.
tracks = controls.tracks
tracks.setGeometry(0, 0, 320, 120)
tracks.doItemsLayout()
drawn = tracks.grab().toImage()


def slot(row):
    r = tracks.visualRect(controls.names.index(row))
    return drawn.copy(QRect(r.right() - 81, r.y() + 7, 36, 36).adjusted(10, 10, -10, -10))


own_slot, srv_slot = slot(0), slot(1)
inks = {srv_slot.pixel(x, y) for x in range(srv_slot.width()) for y in range(srv_slot.height())}
out["mark_drawn"] = [len(inks) > 1, own_slot != srv_slot, controls.names.stringList()]
before_star = [list(w._mu_stars("own")), list(w._mu_stars("server"))]
controls.tracks.star.emit(1)
out["mark_no_star"] = [list(w._mu_stars("own")), list(w._mu_stars("server"))] == before_star
w._mu_section_picked("queue")
pump(5)
out["queue_lines"] = [[c.title, tr("hs_rec_where") in (getattr(c, "line", "") or "")]
                      for c in page.queue.items()]
w._mu_section_picked("albums")

# Stop, then Play: the song again, from an address made anew.
w._queue_step(-1) if w._track_index > 0 else None
made = Relay.made
w._resume_last()
pump(5)
out["resume"] = [Relay.made == made + 1, plays[-1][0].startswith("http://127.0.0.1:1/k"),
                 plays[-1][0].endswith(".flac"), w._last_playback["kind"]]
q_, i_ = list(w._track_queue), w._track_index
again_ = [r for r in q_ if r.get("_srv_song")][0]
w._track_queue = [dict(again_), q_[-1], dict(again_), q_[-1]]
w._play_queued(2)
w.player.current_url = None
w._resume_last()                # the copy that played, not the first
out["resume_twice"] = [w._track_index, w._last_playback["key"] == again_["_path"]]
w._track_queue = q_
w._play_queued(i_)

# The server not reached: nothing is said, what was read stays.
w._mu_library_pick(ms.SERVER)
until(lambda: len(page.view.items()) == 2)
broken.append(1)
said = []
with patch.object(w, "_show_toast", side_effect=lambda *a, **k: said.append(a)), \
        patch.object(w, "_flash_status", side_effect=lambda *a, **k: said.append(a)):
    n = len(looks)
    w._mu_srv_look(force=True)
    until(lambda: len(looks) > n and not w._mu_srv_asking)
    pump(5)
out["unreachable"] = [said, libs.isVisible(), sorted(c.title for c in page.view.items()),
                      w._mu_srv_error]
broken.clear()

# The library shown last comes back by itself - unless something was picked.
w._mu_srv_gone()
out["gone"] = [w._mu_at, libs.isVisible(), ms.SERVER in w._mu_shelves]
w._show_place("tv")
server_songs.look = lambda p: server_songs.State(walking=True)
server_songs.catalogue = lambda p: []
w._show_place("music")
assert until(lambda: w._mu_at == ms.SERVER and not w._mu_srv_loading)
assert w._mu_srv_timer is not None and w._mu_srv_timer.isActive()
server_songs.look, server_songs.catalogue = look, catalogue
w._mu_srv_walk_tick()
assert until(lambda: w._mu_at == ms.SERVER and len(page.view.items()) == 2)
assert not w._mu_srv_timer.isActive()
out["remembered"] = [w._mu_at, libs.currentRow(), page.origin.isVisible()]

# A kids profile: no library of the server's, none of its songs played.
song = w._last_playback["key"]
with patch.object(w, "_profile_kids", return_value=True):
    w._place_music_refresh()
    pump(5)
    out["kids"] = [w._mu_at, libs.isVisible(), ms.SERVER in w._mu_shelves, w._mu_srv_url(song),
                   w._mu_srv_state is None]

# Unpaired again: this computer's library, as it always was.
state["paired"] = None
w._show_place("tv")
w._show_place("music")
pump(10)
out["unpaired_again"] = [w._mu_at, libs.isVisible(), page.origin.isVisible(),
                         [c.title for c in page.view.items()], page.header._count_full,
                         w._mu_srv_url(song), w._mu_side_lists.isVisible()]
print("RESULT " + json.dumps(out))
"""


@pytest.fixture(scope="module")
def seen():
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""))
    r = subprocess.run([sys.executable, "-c", _CHILD], env=env, capture_output=True,
                       text=True, timeout=240, cwd=ROOT)
    if "SKIP:" in r.stdout:
        pytest.skip("no embedded player here")
    line = next((x for x in r.stdout.splitlines() if x.startswith("RESULT ")), None)
    assert line, r.stdout[-3000:] + r.stderr[-6000:]
    return json.loads(line[len("RESULT "):])


SID = "f" * 32


def _tid(n: int) -> str:
    return "t_" + f"{n:020x}"


def test_nothing_of_it_while_no_server_is_paired(seen):
    libs, title, unasked, count, pill, lists, nobody_asked = seen["unpaired"]
    assert not libs and not title and unasked and nobody_asked
    assert count == "1 album" and not pill and lists


def test_library_names_both_with_their_albums_and_shows_this_computer_s(seen):
    assert seen["offered"] == [["This computer", 1, "This computer, 1 album"],
                               ["Home server · NAS", 2, "Home server · NAS, 2 albums"]]
    at, row, cards, count, unread, title = seen["offered_at"]
    assert at == "own" and row == 0 and cards == ["Isola"]
    assert count == "This computer · 1 album"
    assert unread, "the server's catalogue is read only once its library is shown"
    assert title == "LIBRARY"


def test_the_server_s_library_is_its_own_with_its_pill_and_nobody_s_playlists(seen):
    (cards, count, pill, name, words, sections, stars, row, lists, add, kept,
     new_list) = seen["server"]
    assert cards == ["Honey", "Omslag"]
    assert count == "2 albums · plays through the home server"
    assert pill and name == "NAS" and words == "Streaming from Home server · NAS"
    assert sections == ["albums", "artists", "songs", "lists", "queue"]
    assert not stars and row == 1 and not add and not new_list
    assert kept == "server"
    # Nobody is chosen there: the column's one row asks who, nothing is kept.
    rows, avatar, title, asked, choice = seen["nobody"]
    assert lists and rows == ["Choose who you are…"] and title and not avatar
    assert asked == 1 and choice == ""
    assert seen["server_artists"] == ["Bob Hund", "Robyn"]
    assert seen["server_songs"] == ["Honey", "Missing U", "Tralala"]


def test_a_server_song_s_name_is_the_app_s_own_never_an_address(seen):
    assert seen["names"] == [f"srvmusic:{SID}/al_{'1' * 20}/{_tid(1)}.flac",
                             f"srvmusic:{SID}/al_{'1' * 20}/{_tid(2)}.flac",
                             f"srvmusic:{SID}/al_{'2' * 20}/{_tid(3)}.mp3"]


def test_a_cover_is_fetched_once_into_the_cache_and_a_miss_is_not_kept(seen):
    asked, times, there, folder, mode = seen["covers"]
    assert asked == [_tid(1), _tid(3)] and times == 2
    assert there == [True] and folder == ["server-music-covers"] and mode == ["0o600"]


def test_an_album_plays_through_the_relay_and_nothing_is_kept(seen):
    assert seen["album"] == ["Honey", "Missing U"]
    (url, title), kind, key, away, queue, index = seen["played"]
    assert url == f"http://127.0.0.1:1/k1/{_tid(1)}.flac" and title == "Honey"
    assert kind == "local" and away and queue == ["Honey", "Missing U"] and index == 0
    assert key == f"srvmusic:{SID}/al_{'1' * 20}/{_tid(1)}.flac"
    assert seen["history_same"]


def test_now_playing_says_where_it_is_from_and_offers_no_star(seen):
    music, title, lines, stars, coming, keys, marks = seen["now"]
    assert music and title == "Honey" and lines == ["Robyn", "Honey · 2018"]
    assert stars is False and coming == "Missing U"
    assert keys == [""] and marks == [True]
    assert seen["controls"] == [False, False, True, True]
    assert seen["pill"] == ["NAS", True]
    assert seen["gapless"], "the server's next song starts as the queue starts it"
    assert seen["no_star"]
    assert seen["cover_now"]


def test_the_next_song_gets_an_address_of_its_own(seen):
    stepped, (url, title), index, key = seen["step"]
    assert stepped and url == f"http://127.0.0.1:1/k2/{_tid(2)}.flac" and title == "Missing U"
    assert index == 1 and key.endswith(f"{_tid(2)}.flac")


def test_now_playing_jumps_back_to_the_server_s_library(seen):
    at, cards, pill, lists, stars, side, count = seen["own_again"]
    assert at == "own" and cards == ["Isola"] and not pill and lists and stars and side
    assert count == "This computer · 1 album"
    place, at, opened, row, current = seen["jump"]
    assert place == "music" and at == "server" and row == 1
    assert opened[0] == "album" and current == "Missing U"


def test_a_queue_of_both_keeps_each_its_own(seen):
    queue, starred, marked = seen["mixed"]
    assert queue == ["Honey", "Missing U", "Första", "Tralala"]
    assert starred == [True, False] and marked == [False, True]
    assert seen["queue_lines"] == [["Honey", True], ["Missing U", True], ["Första", False],
                                   ["Tralala", True]]
    drawn, differs, names = seen["mark_drawn"]
    assert names == ["Första", "Tralala"]
    assert drawn and differs, "the server's mark is drawn where the star would be"
    assert seen["mark_no_star"], "a click there stars nothing"


def test_play_after_stop_makes_the_address_anew(seen):
    assert seen["resume_twice"] == [2, True]
    assert seen["resume"] == [True, True, True, "local"]


def test_a_server_not_reached_is_said_nowhere(seen):
    said, libs, cards, error = seen["unreachable"]
    assert said == [] and libs and cards == ["Honey", "Omslag"] and error == "unreachable"


def test_the_library_shown_last_comes_back(seen):
    assert seen["gone"] == ["own", False, False]
    assert seen["remembered"] == ["server", 1, True]


def test_never_in_a_kids_profile_and_gone_when_unpaired(seen):
    assert seen["kids"] == ["own", False, False, "", True]
    at, libs, pill, cards, count, url, lists = seen["unpaired_again"]
    assert at == "own" and not libs and not pill and cards == ["Isola"]
    assert count == "1 album" and url == "" and lists


# -- the gate, on a stand-in ----------------------------------------------------------------


class _Window:
    def __init__(self, paired: Any, kids: bool = False) -> None:
        self.paired, self.kids = paired, kids

    def _hs_paired(self) -> Any:
        return self.paired

    def _profile_kids(self) -> bool:
        return self.kids


def _gate(paired: Any, kids: bool = False) -> Any:
    from dopeiptv.ui.mw_music_server import MusicServer

    class W(_Window, MusicServer):
        pass

    return W(paired, kids)._mu_srv_paired()


def _paired(**more: Any) -> Any:
    base = {"sid": SID, "name": "NAS", "kids": False, "may": lambda scope: scope == "watch"}
    return SimpleNamespace(**{**base, **more})


def test_only_a_computer_that_may_watch_and_never_a_child_s():
    ok = _paired()
    assert _gate(ok) is ok
    assert _gate(None) is None
    assert _gate(_paired(kids=True)) is None, "a child's device"
    assert _gate(_paired(may=lambda _s: False)) is None, "may not watch there"
    assert _gate(ok, kids=True) is None, "a kids profile"


def test_the_name_s_prefix_is_the_reader_s():
    from dopeiptv.core import server_songs
    from dopeiptv.ui import mw_music_server as ms

    assert ms.PREFIX == server_songs.PREFIX
    name = server_songs.name_of(SID, "al_" + "1" * 20, _tid(1), "flac")
    assert ms.server_song(name) and not ms.server_song("/music/a.flac")
    assert not ms.server_song(None)
