"""Music in a real window (offscreen), over songs of our own on the disk: the
place walks the folders added to Local files alone and shows them as
albums, artists and songs; an album opens with its discs apart and plays
from its first song through the window's one playback path; a song's menu
puts it next in the queue or at its end; the queue's section moves and
takes out songs while the one playing goes on; what plays is shown as Now
playing in the picture's place, with even loudness only for one's own
songs - and Settings turns both off."""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_reopening_music_while_index_loads_does_not_reread_tags(tmp_path, monkeypatch):
    from dopeiptv.core import music
    from dopeiptv.ui import mw_music

    song = tmp_path / "one.flac"
    song.write_bytes(b"sample")
    path = str(tmp_path / "music_index.json")
    st = song.stat()
    cached = music.track_of(str(song), {"title": "Original"}, None, st.st_size, int(st.st_mtime))
    assert music.save(path, [cached])
    tasks = []
    monkeypatch.setattr(mw_music, "run_async", lambda pool, work, done, failed: tasks.append((work, done)))
    window = mw_music._MusicMixin()
    window._mu_init()
    window.pool = None
    window._mu_index_path = lambda: path
    window._mu_roots = lambda: [str(tmp_path)]
    window._mu_render = lambda: None
    window._mu_look()
    window._mu_look()
    assert len(tasks) == 1
    while tasks:
        work, done = tasks.pop(0)
        done(work())
    assert window._mu_tracks == [cached]
    assert window._mu_scan.read == 0


def test_the_first_walk_s_words_count_on_and_stop_with_it(monkeypatch):
    from types import SimpleNamespace

    from dopeiptv import i18n
    from dopeiptv.core import music
    from dopeiptv.ui import mw_music

    i18n.set_language("en")
    said, stopped = [], []
    monkeypatch.setattr(mw_music.sip, "isdeleted", lambda _p: False)
    window = mw_music._MusicMixin()
    window._mu_init()
    window._mu_page = SimpleNamespace(isVisible=lambda: True, set_note=said.append)
    window._mu_count_timer = SimpleNamespace(stop=lambda: stopped.append(True))
    scan = window._mu_scan = music.Scan(["/x"])
    scan.dirs = 1500
    window._mu_count_walk()
    assert said[-1].endswith("1500 folders") and not stopped
    # Its first songs show: the header says how far it has come instead.
    shelf, head = window._mu_shelf(mw_music.OWN), []
    window._mu_page.header = SimpleNamespace(set_count=head.append)
    window._mu_head_words = "2 albums"
    shelf.tracks = scan.tracks = [music.track_of("/x/a.mp3", {})] * 7
    window._mu_count_walk()
    assert not head, "a walk that reads nothing new says nothing"
    scan.read = 7
    window._mu_count_walk()
    assert head == ["2 albums · " + i18n.tr("local_scanning_n", files=7, folders=1500)]
    scan.done = True
    window._mu_count_walk()
    assert len(said) == 1 and stopped


def test_a_long_first_walk_shows_and_keeps_its_songs_as_they_come(tmp_path, monkeypatch):
    """A large share: nothing showed until the whole of it was read, and an
    app closed before that began from nothing."""
    from dopeiptv.core import music
    from dopeiptv.ui import mw_music

    for name in ("one", "two", "three"):
        (tmp_path / name).mkdir()
        (tmp_path / name / f"{name}.mp3").write_bytes(b"sample")
    index = str(tmp_path / "music_index.json")
    monkeypatch.setattr(mw_music, "PART_S", 0.0)
    monkeypatch.setattr(mw_music, "SLICE_S", 2)
    real = music.Scan
    ticks = iter(range(10_000))
    monkeypatch.setattr(music, "Scan", lambda *a, **k: real(*a, **k, clock=lambda: next(ticks)))
    tasks, drawn = [], []

    def later(_pool, work, done, _failed=None):
        tasks.append((work, done))

    monkeypatch.setattr(mw_music, "run_async", later)
    window = mw_music._MusicMixin()
    window._mu_init()
    window.pool = None
    window._mu_index_path = lambda: index
    window._mu_away_path = lambda: str(tmp_path / "away.json")
    window._mu_roots = lambda: [str(tmp_path)]
    window._mu_render = lambda: drawn.append((len(window._mu_tracks), window._mu_scan and window._mu_scan.done))
    window._mu_look()
    kept = []
    while tasks:
        work, done = tasks.pop(0)
        done(work())
        kept.append(len(music.load(index)[0]))
    assert (1, False) in drawn and drawn[-1] == (3, True), drawn
    assert 1 in kept and kept[-1] == 3
    assert not window._mu_away, "nothing on its way was taken for gone"


def test_the_songs_are_sorted_out_where_they_are_read_never_on_the_window_s_thread(
        tmp_path, monkeypatch):
    """A hundred thousand songs held the window for seconds as the index
    came in, and at each letter typed over them."""
    from dopeiptv.core import music
    from dopeiptv.ui import mw_music

    (tmp_path / "two.flac").write_bytes(b"sample")
    path = str(tmp_path / "music_index.json")
    assert music.save(path, [music.track_of(str(tmp_path / "one.flac"), {"title": "One"})])
    tasks, working, wrong = [], [False], []
    real_sort, real_fold = music.Library.__init__, music.fold

    def sort(self, *a, **k):
        if not working[0]:
            wrong.append("sorted")
        real_sort(self, *a, **k)

    monkeypatch.setattr(music.Library, "__init__", sort)
    monkeypatch.setattr(mw_music, "run_async", lambda pool, work, done, failed: tasks.append((work, done)))
    window = mw_music._MusicMixin()
    window._mu_init()
    window.pool = None
    window._mu_index_path = lambda: path
    window._mu_away_path = lambda: str(tmp_path / "away.json")
    window._mu_roots = lambda: [str(tmp_path)]
    window._mu_render = lambda: None
    window._mu_look()
    seen = []
    while tasks:
        work, done = tasks.pop(0)
        working[0] = True
        got = work()
        working[0] = False
        done(got)
        seen.append([t.title for t in window._mu_tracks])
    assert ["One"] in seen and seen[-1] == ["two"] and wrong == []

    folded = []
    monkeypatch.setattr(music, "fold", lambda text: folded.append(text) or real_fold(text))
    assert [t.title for t in window._mu_lib.matching("tw")[2]] == ["two"]
    assert "two" not in folded          # its words were ready
    (row,) = window._mu_rows(window._mu_tracks)
    assert row["_song_id"] == mw_music.song_id(row["_path"])


_CHILD = r"""
import json, os, sys, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
tmp = tempfile.mkdtemp()
os.environ["XDG_CACHE_HOME"] = os.path.join(tmp, "cache")
from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtTest import QTest
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tmp)
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])

from dopeiptv.core import places
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import main_window as mw
from dopeiptv.ui import mw_now_playing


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
for n, title in enumerate(["Första", "Andra", "Tredje"], 1):
    flac(os.path.join(lib, "Kent", "Isola", f"{n:02d} {title}.flac"),
         ["ARTIST=Kent", "ALBUM=Isola", f"TITLE={title}", f"TRACKNUMBER={n}", "DATE=1997"])
for disc, n, title in ((1, 1, "Ett"), (2, 1, "Två")):
    flac(os.path.join(lib, "Kent", "Box", f"{disc}-{n:02d} {title}.flac"),
         ["ARTIST=Kent", "ALBUM=Box", f"TITLE={title}", f"TRACKNUMBER={n}",
          f"DISCNUMBER={disc}", "DATE=2009"])
flac(os.path.join(lib, "Robyn", "Body Talk", "01 Dancing.flac"),
     ["ARTIST=Robyn", "ALBUM=Body Talk", "TITLE=Dancing", "TRACKNUMBER=1", "DATE=2010"])
# A folder not added to Local files is never walked.
flac(os.path.join(tmp, "Annat", "Hemlig", "01 Nej.flac"),
     ["ARTIST=Nej", "ALBUM=Hemlig", "TITLE=Nej", "TRACKNUMBER=1"])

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
plays, levels = [], []


def play(url, title, *a, **k):
    plays.append([url, title])
    w.player.current_url = url
    return True


w.player.play = play
w.player.set_replaygain = lambda mode: levels.append(mode)
w.wake.acquire = lambda *a, **k: None

out["nav"] = "music" in places.PLACES and "music" in places.HIDEABLE
w._show_place("music")
page = w._mu_page
until(lambda: w._mu_lib is not None and len(w._mu_tracks) == 6)
pump(10)
out["tracks"] = sorted(os.path.basename(t.path) for t in w._mu_tracks)
out["place"] = w._place
side = w._mu_side_lists
w._apply_sidebar_chrome(False)  # small offscreen displays start on the icon rail
assert w._category_panel.isHidden() and w._music_panel.isVisible()
assert side.count() == 1 and side.item(0).data(Qt.ItemDataRole.UserRole) == ""
w._apply_sidebar_chrome(True)
assert w._music_panel.isHidden() and w._category_panel.isHidden()
w._apply_sidebar_chrome(False)
assert w._music_panel.isVisible() and w._category_panel.isHidden()
cards = page.view.items()
out["albums"] = [c.title for c in cards]
out["count"] = page.header.count_label.text() if hasattr(page.header, "count_label") else ""

w._mu_section_picked("artists")
out["artists"] = [c.title for c in page.view.items()]
page.filter.setText("Kent")
w._mu_activate(next(c for c in page.view.items() if c.title == "Kent"))
w._mu_activate(next(c for c in page.view.items() if c.title == "Isola"))
assert "Kent" in page.back.accessibleName()
page.back.click()
pump(3)
assert w._mu_open[0] == "artist"
assert sorted(c.title for c in page.view.items()) == ["Box", "Isola"]
assert page.view.items()[page.view.currentIndex().row()].title == "Isola"
page.back.click()
pump(3)
assert page.filter.text() == "Kent" and w._mu_open is None
page.filter.clear()
w._mu_section_picked("songs")
out["songs"] = [c.title for c in page.view.items()]
w._mu_section_picked("albums")

box = next(c for c in page.view.items() if c.title == "Box")
w._mu_activate(box)
out["box"] = [[c.title, bool(getattr(c, "heading", False))] for c in page.view.items()]
out["head"] = [page.head.isVisible(), page.head.title.text() if hasattr(page.head, "title") else ""]
w._mu_back()

isola = next(c for c in page.view.items() if c.title == "Isola")
w._mu_activate(isola)
page.head.play.emit()
pump(10)
out["played"] = [os.path.basename(p[0]) for p in plays]
out["queue"] = [it["name"] for it in w._track_queue]
out["index"] = w._track_index
np = w.player.now_playing()
out["now_playing"] = [np is not None, getattr(np, "title", ""), list(getattr(np, "lines", [])),
                      getattr(np, "coming", "")]
out["level"] = levels[-1] if levels else None
out["from_pane_place"] = w._place
assert np.following == ("Tredje",)
assert w._info_scroll.isHidden() and w._player_resize.isHidden()
assert not w.play_mpv.isVisible()
from unittest.mock import patch
with patch("dopeiptv.ui.mw_cast.CastDialog") as dialog, \
        patch("dopeiptv.ui.cast_quick.CastList.choose", lambda self: self.MORE), patch.object(w, "_ask_resume") as ask:
    with patch.object(w, "_playing_position", return_value=86.0):
        QTest.mouseClick(w.player.cast_btn, Qt.MouseButton.LeftButton)
    assert dialog.call_count == 1, dialog.call_args
    assert dialog.call_args.args[1:3] == (plays[-1][0], "Första")
    assert dialog.call_args.kwargs["source"] == plays[-1][0]
    assert not ask.called and dialog.return_value.exec.called
music_height = w.player.height()
preferred = w._player_resize._preferred

def jump():
    w._show_place("tv")
    channel = {"name": "News", "stream_id": 3232}
    w._show_detail(channel, as_mode="live", ask=False)
    pump(3)
    assert w._info_scroll.isVisible() and w._player_resize.isVisible()
    assert w.player.height() < music_height and w._player_resize._preferred == preferred
    w._sidebar_logo.clicked.emit()
    pump(5)
    assert w._place == "music" and len(plays) == 1
    assert w._info_scroll.isHidden() and not w.play_mpv.isVisible()
    assert w.player.height() == music_height
    view = page.queue if w._mu_section() == "queue" else page.view
    assert view.currentIndex().isValid()
    assert view.items()[view.currentIndex().row()].title == "Första"

w._mu_back()
jump()
assert w._mu_open == ("album", isola.data[1].key)

def click_star():
    v = page.view
    r = v.visualRect(v.currentIndex())
    from PyQt6.QtCore import QPoint
    pt = QPoint(r.right() - 23, r.center().y())
    before = len(plays)
    QTest.mouseClick(v.viewport(), Qt.MouseButton.LeftButton, pos=pt)
    pump(2)
    assert before == len(plays)
    assert v.favorites == w.player.now_playing().favorites

click_star()
assert w.player.now_playing().song_key in page.view.favorites
click_star()
assert not page.view.favorites
w._mu_section_picked("artists")
jump()
QTest.keyClick(page.view, Qt.Key.Key_Backspace)
pump(3)
assert w._mu_open[0] == "artist"
QTest.mouseClick(page.view.viewport(), Qt.MouseButton.BackButton)
assert w._mu_open is None
w._mu_section_picked("songs")
page.filter.setText("Dancing")
jump()
assert w._mu_section() == "songs"
click_star()
assert w.player.now_playing().song_key in page.view.favorites
click_star()
assert not page.view.favorites
item = w._last_playback["item"]
w._last_playback["item"] = {"_path": item["_path"]}
jump()
w._last_playback["item"] = item

dancing = next(t for t in w._mu_tracks if t.title == "Dancing")
w._mu_enqueue([dancing], True)
assert w.player.now_playing().coming == "Dancing"
assert w.player.now_playing().following == ("Andra", "Tredje")
out["play_next"] = [it["name"] for it in w._track_queue]
ett = next(t for t in w._mu_tracks if t.title == "Ett")
w._mu_enqueue([ett], False)
out["add_end"] = [it["name"] for it in w._track_queue]
controls = w.player._np_card.controls
assert controls.names.stringList() == ["Dancing", "Andra", "Tredje", "Ett"]
from dopeiptv.core import music_lists
QTest.mouseClick(controls.star, Qt.MouseButton.LeftButton)
assert w.player.now_playing().song_key in w.player.now_playing().favorites
assert w._mu_list_cards("")[0].key == "list:"
side.itemActivated.emit(side.item(0))
assert w._mu_open == ("list", "") and side.currentRow() == 0
w._mu_back()
controls.tracks.star.emit(0)
assert w._mu_list_tracks("")[0].title == "Dancing"
assert len(w.player.now_playing().favorites) == 2
w.settings.setValue(music_lists.STARS, "[]")
w._mu_reload_lists()
assert not w.player.now_playing().favorites
assert [it["name"] for it in w._track_queue] == out["add_end"]
QTest.mouseClick(controls.artist, Qt.MouseButton.LeftButton)
assert w._mu_open[0] == "artist" and page.head.title.text() == "Kent"
w._mu_section_picked("songs")
page.header.sort_changed.emit("za")
assert w._mu_order() == "za" and page.view.items()[0].title == "Två"
QTest.mouseClick(controls.queue, Qt.MouseButton.LeftButton)
assert w._mu_section() == "queue"
with patch("dopeiptv.ui.message_box.get_text", return_value=("Trip & Home", True)):
    page.queue_bar.save_btn.click()
assert side.count() == 2 and side.item(1).text() == "Trip & Home"
# A phone adds a list while the queue is open. Clicking it goes directly
# to the list, without loading a provider category or changing the queue.
before_side = len(plays)
on_phone = json.loads(s.value("music_lists"))
on_phone["Train"] = on_phone["Trip & Home"][:2]
s.setValue("music_lists", json.dumps(on_phone))
w._mu_reload_lists()
assert side.count() == 3 and side.item(1).text() == "Train"
assert w._mu_section() == "queue"
QTest.mouseClick(side.viewport(), Qt.MouseButton.LeftButton,
                 pos=side.visualItemRect(side.item(1)).center())
assert w._mu_open == ("list", "Train") and len(w._mu_open_tracks()) == 2
assert w._place == "music" and len(plays) == before_side
assert [it["name"] for it in w._track_queue] == out["add_end"]
del on_phone["Train"]
s.setValue("music_lists", json.dumps(on_phone))
w._mu_reload_lists()
assert side.count() == 2 and w._mu_open is None
with patch.object(w, "_profile_kids", return_value=True):
    w._mu_render()
    assert w._music_panel.isHidden() and side.count() == 0
w._mu_section_picked("lists")
assert page.view.items()[0].title == "★ Favorite songs"
assert page.view.items()[1].title == "Trip & Home"
w._mu_activate(page.view.items()[1])
assert [t.title for t in w._mu_open_tracks()] == out["add_end"]
w._mu_edit_list("Trip & Home", ett.path, -1)
assert w._mu_open_tracks()[-2].title == "Ett"
w._mu_edit_list("Trip & Home", ett.path, 0)
w._mu_add_list("Trip & Home", [dancing, ett])
assert [t.title for t in w._mu_open_tracks()] == out["add_end"]
assert [it["name"] for it in w._track_queue] == out["add_end"]
# A phone editing the same profile changes the list, never this play queue.
saved_lists = json.loads(s.value("music_lists"))
saved_lists["Trip & Home"].reverse()
s.setValue("music_lists", json.dumps(saved_lists))
w._mu_reload_lists()
assert page.view.items()[0].title == "Ett"
w._mu_back()
with patch("dopeiptv.ui.message_box.confirm", return_value=True):
    w._mu_delete_list("Trip & Home")
assert [it.key for it in page.view.items()] == ["list:"] and os.path.isfile(ett.path)
assert side.item(0).text() == "Favorite songs"
phone_song = music_lists.song_id(dancing.path)
s.setValue("music_lists", json.dumps({"Star": [phone_song]}))
w._mu_reload_lists()
assert [it.key for it in page.view.items()] == ["list:"] and side.count() == 1
assert w._mu_list_tracks("") == [dancing] and phone_song in w.player.now_playing().favorites
w._mu_toggle_star(dancing.path)
assert not w._mu_list_tracks("") and phone_song not in w.player.now_playing().favorites
w._mu_section_picked("songs")
assert w._mu_order() == "za"

w._mu_section_picked("queue")
pump(5)
jump()
qcards = page.queue.items()
out["queue_cards"] = [c.title for c in qcards]
w._mu_queue_move(qcards[3], 1)
out["moved"] = [it["name"] for it in w._track_queue]
out["moved_index"] = w._track_index
playing = next(c for c in page.queue.items() if c.data == w._track_index)
w._mu_queue_remove(playing)
out["removed"] = [it["name"] for it in w._track_queue]
out["removed_index"] = w._track_index
out["still_playing"] = w.player.current_url == plays[-1][0]
w._show_place("tv")
assert w._music_panel.isHidden() and not w._category_panel.isHidden()
w._show_detail({"name": "News", "stream_id": 3232}, as_mode="live", ask=False)
pump(4)
detail = w._detail_name
w._queue_step(1)
pump(5)
assert w._place == "tv" and w._info_scroll.isVisible() and w._detail_name == detail
w._sidebar_logo.clicked.emit()
pump(5)
assert w._place == "music" and w._info_scroll.isHidden()
out["after_removed"] = os.path.basename(plays[-1][0])
w._mu_queue_clear()
out["cleared"] = [len(w._track_queue), page.queue.isVisible() is False or not page.queue.items()]
assert controls.names.rowCount() == 0

# Starting rows originally queued in Local files from Music's queue.
w._track_queue = [{"_path": t.path, "name": t.title} for t in (dancing, ett)]
w._mu_section_picked("queue")
w._mu_queue_play(page.queue.items()[0])
assert w._last_playback["item"]["_music"] and w.player.now_playing().music
assert w._queue_step(1)
w._show_place("tv")
w._sidebar_logo.clicked.emit()
pump(4)
assert w._place == "music" and w.player.now_playing().music

# Choosing a visualiser leaves the music player and its navigation in place.
from PyQt6.QtWidgets import QMenu
from dopeiptv.i18n import tr
menu = QMenu(w)
w.player.populate_options_menu(menu)
vis = next(a.menu() for a in menu.actions() if a.text() == tr("vis_title"))
assert tr("vis_off") not in [a.text() for a in vis.actions()]
with patch.object(w.player, "set_visualiser") as draw:
    next(a for a in vis.actions() if a.text() == tr("vis_style_wave")).trigger()
    draw.assert_called_with(True, "wave", playing=True)
    w.player._vis_now = (True, "wave")
    w.player._np_place()
    w.player._np_picture_seen()
    assert w.player.now_playing().music and not w.player._np_card.visual.isEmpty()
    w._show_place("tv")
    QTest.mouseClick(w._sidebar_logo, Qt.MouseButton.LeftButton)
    pump(4)
    assert w._place == "music" and controls.isVisible()
    w.player._vis_now = (False, "")
    w._np_cover_choose()
    draw.assert_called_with(False, playing=True)
    assert w.player._np_card.mask().isEmpty() and controls.isVisible()
# Even with both artwork options disabled by a previous version, show Music.
s.setValue(mw_now_playing.LEVEL_KEY, "false")
w._np_level(w._last_playback.get("url"), False)
out["level_off"] = levels[-1]
s.setValue("vis_on", "false")
w._np_cover_choose(False)
w._np_follow(w._last_playback["url"], True)
assert w._info_scroll.isHidden() and w._player_resize.isHidden()
out["cover_off"] = [s.value(mw_now_playing.COVER_KEY), w.player.now_playing().music]
# A radio station is never levelled.
s.setValue(mw_now_playing.LEVEL_KEY, "true")
w._last_playback = {"url": "http://radio.example/stream", "kind": "radio"}
w._np_level("http://radio.example/stream", True)
out["radio_level"] = levels[-1]

w._show_place("tv")
pump(5)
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


def test_the_place_walks_the_added_folders_alone(seen):
    assert seen["nav"] and seen["place"] == "music"
    assert seen["tracks"] == ["01 Dancing.flac", "01 Första.flac", "02 Andra.flac",
                              "03 Tredje.flac", "1-01 Ett.flac", "2-01 Två.flac"]


def test_albums_artists_and_songs(seen):
    assert sorted(seen["albums"]) == ["Body Talk", "Box", "Isola"]
    assert sorted(seen["artists"]) == ["Kent", "Robyn"]
    assert sorted(seen["songs"]) == ["Andra", "Dancing", "Ett", "Första", "Tredje", "Två"]


def test_an_album_opens_with_its_discs_apart(seen):
    assert seen["box"] == [["Disc 1", True], ["Ett", False],
                           ["Disc 2", True], ["Två", False]], seen["box"]
    assert seen["head"][0] is True


def test_play_starts_the_album_from_its_first_song_as_the_queue(seen):
    assert seen["played"][0] == "01 Första.flac"
    assert seen["queue"] == ["Första", "Andra", "Tredje"] and seen["index"] == 0
    shown, title, lines, coming = seen["now_playing"]
    assert shown and title == "Första" and lines == ["Kent", "Isola · 1997"] and coming == "Andra"
    assert seen["level"] == "album"
    assert seen["from_pane_place"] == "music"          # the place stays where it was


def test_play_next_and_add_to_queue(seen):
    assert seen["play_next"] == ["Första", "Dancing", "Andra", "Tredje"]
    assert seen["add_end"] == ["Första", "Dancing", "Andra", "Tredje", "Ett"]
    assert seen["queue_cards"] == seen["add_end"]


def test_the_queue_moves_and_takes_out_and_the_song_playing_goes_on(seen):
    assert seen["moved"] == ["Första", "Tredje", "Dancing", "Andra", "Ett"]
    assert seen["moved_index"] == 0
    assert seen["removed"] == ["Tredje", "Dancing", "Andra", "Ett"]
    assert seen["removed_index"] == -1 and seen["still_playing"]
    assert seen["after_removed"] == "03 Tredje.flac"   # the queue went on after it
    assert seen["cleared"][0] == 0


def test_settings_turn_the_loudness_and_the_cover_off_and_radio_is_never_levelled(seen):
    assert seen["level_off"] == "no"
    assert seen["cover_off"] == ["false", True]
    assert seen["radio_level"] == "no"
