"""The play queue in a real window (ui/mw_queue.py, ui/mw_side_music.py): a
song that is in it more than once. The window, its player's play() and the
side core stood in for as in tests/test_side_music.py."""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest
from tests.test_side_music import _CHILD as _SIDE

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_HEAD, _MARK, _REST = _SIDE.partition("# 1. A channel plays;")
assert _MARK

_CHILD = _HEAD + r"""
from PyQt6.QtTest import QTest
from dopeiptv.core import disk_look
from dopeiptv.core import music as core_music

CHANNEL = ("http://192.0.2.1/live/u/p/1.ts", "One", None, 1, "live")


def names(q):
    return [os.path.basename(r["_path"]) for r in q]


def now():
    return os.path.basename(player.current_url or "")


def until(done, ms=5000):
    while not done() and ms > 0:
        QTest.qWait(10)
        ms -= 10


def quiet():
    # Nothing plays, nothing in the queue.
    if w._sm_on():
        w._sm_end()
    player.stop_btn.click()
    until(lambda: not player.current_url)
    w.queue_clear()


# A song put next that is in the queue later too.
music(0)
w.queue_add([dict(rows[2])], play_next=True)
played = [now()]
while w._queue_autoplay() and len(played) < 9:
    played.append(now())
out["twice"] = {"queue": names(w._track_queue), "played": played}
quiet()

# ...and beside a video.
w._start_playback(*CHANNEL, item=one)
music(0)
w.queue_add([dict(rows[2])], play_next=True)
played = [os.path.basename(w._sm_song_path())]
while w._sm_step(1) and len(played) < 9:
    played.append(os.path.basename(w._sm_song_path()))
out["twice_beside"] = played
quiet()

# An album played, then stopped; an episode of a local series: from its
# folder's list, from its series' page, from the phone.
eps = []
for n in (1, 2, 3):
    p = os.path.join(folder, f"Show S01E0{n}.mkv")
    open(p, "wb").write(b"x")
    eps.append({"name": f"E{n}", "_path": p, "_key": p, "_kind": "local"})
out["series"] = {}
for way in ("list", "page", "phone"):
    w._mu_play([core_music.track_of(p, {"title": "t"}) for p in songs], 0)
    player.stop_btn.click()
    until(lambda: not player.current_url)
    if way == "list":
        w._local_listing_rows = lambda *_a: [dict(e) for e in eps]
        w._start_playback(eps[0]["_path"], "E1", None, eps[0]["_path"], "local", item=dict(eps[0]))
    elif way == "page":
        w._sp_queue = lambda _ep: [dict(e) for e in eps]
        w._sp_play_local(dict(eps[0]))
    else:
        w._pb_play_local(eps[0]["_path"], [e["_path"] for e in eps])
    first = now()
    w._queue_autoplay()
    out["series"][way] = [first, now(), w._sm_on()]
    quiet()
# A film: the music queued by hand is not lost to it.
w._mu_play([core_music.track_of(p, {"title": "t"}) for p in songs], 0)
player.stop_btn.click()
until(lambda: not player.current_url)
w._start_playback(film, "Film", None, film, "local", item={"name": "Film", "_path": film, "_kind": "local"})
out["film_keeps"] = [n for n in names(w._track_queue) if n.endswith(".mp3")]
quiet()

# "Play both at the same time?" over an episode: Cancel leaves its queue.
w.settings.setValue("sound_beside_video", "ask")
asked = []
w._choice_dialog = lambda *a, **k: asked.append(a[0]) or 2
with w._queue_offer([dict(e) for e in eps]):
    w._start_playback(eps[0]["_path"], "E1", None, eps[0]["_path"], "local", item=dict(eps[0]))
w._mu_play([core_music.track_of(p, {"title": "t"}) for p in songs], 0)
out["cancel"] = [len(asked), now(), names(w._track_queue), w._track_index, w._queue_explicit]
# ...and in Music's own Queue, songs added beside an episode's.
w.queue_add([dict(rows[0])])
w._mu_queue_play(type("Card", (), {"data": 3})())
out["cancel_queue"] = [len(asked), now(), w._track_index]
w._queue_autoplay()
out["cancel_next"] = now()
quiet()

# The queue cleared while its song plays beside a video.
w.settings.setValue("sound_beside_video", "both")
w._start_playback(*CHANNEL, item=one)
music(0)
w.queue_clear()
out["cleared"] = [os.path.basename(w._sm_song_path() or ""), w._sm_step(1), w._sm_on()]
quiet()

# A station, and a song of a folder, back in the player: the place shown stays.
out["stays"] = {}
for what in ("station", "song"):
    w._show_place("tv")
    w._start_playback(*CHANNEL, item=one)
    with w._from_pane():
        if what == "station":
            w._radio_play({"name": "Station", "stationuuid": "st", "url": "http://192.0.2.9/s.mp3",
                           "stream_icon": "", "_kind": "radio", "_key": "radio:st"})
        else:
            w._start_playback(songs[0], "one", None, songs[0], "local",
                              item={"name": "one", "_path": songs[0], "_kind": "local"})
    w._show_place("tv")
    app.processEvents()
    followed = []
    w._pane_follow = lambda *a: followed.append(a)
    beside, player_was = w._sm_on(), player.current_url
    player.stop_btn.click()
    until(lambda: player.current_url and player.current_url != player_was)
    QTest.qWait(50)
    del w._pane_follow
    out["stays"][what] = [beside, w._sm_on(), bool(player.current_url), followed, w._place,
                          callable(w._from_pane)]
    quiet()
# An album on a disk that sleeps: who opens its songs waits for it, never the
# window - and once it is awake a song that is gone is passed over.
import builtins, threading
from dopeiptv.core import audiotags

nas = os.path.join(folder, "nas")
os.mkdir(nas)
far = [{"name": n, "_path": os.path.join(nas, n + ".mp3"), "_kind": "local", "_music": True}
       for n in ("a", "b", "gone", "c")]
for r in far:
    if r["name"] != "gone":
        open(r["_path"], "wb").write(b"ID3")
awake, held = threading.Event(), []
os_stat, os_open = os.stat, builtins.open


def sleeps(fn):
    def ask(path, *a, **k):
        if isinstance(path, str) and path.startswith(nas):
            if threading.current_thread() is threading.main_thread():
                held.append(path)
            assert awake.wait(0 if held else 60)
        return fn(path, *a, **k)
    return ask


os.stat, builtins.open = sleeps(os_stat), sleeps(os_open)
audiotags.read_tags = lambda path: open(path, "rb").close() or ({"artist": "Who", "title": "Song"}, None)
w.settings.setValue("sound_beside_video", "both")
w.queue_add([dict(r) for r in far])
w._play_queued(0)
asleep = [now()]
w._queue_step(1)
asleep.append(now())
w._show_detail(dict(far[0]))
words = [w.media_plot.text()]
quiet_held = list(held)
awake.set()
until(lambda: "Who" in w.media_plot.text())
words.append(w.media_plot.text())
until(lambda: not disk_look._FILES.waiting)
w._queue_step(1)
out["asleep"] = [asleep, quiet_held, now(), "Who" in words[0], "Who" in words[1]]
os.stat, builtins.open = os_stat, os_open
quiet()
# more steps
print("RESULT" + json.dumps(out), flush=True)
os._exit(0)
"""


@pytest.fixture(scope="module")
def seen(tmp_path_factory):
    pytest.importorskip("PyQt6.QtWidgets")
    home = tmp_path_factory.mktemp("music-queue")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        env[var] = str(home / var.lower())
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=ROOT, env=env, capture_output=True,
                         text=True, timeout=300)
    if out.stdout.startswith("SKIP"):
        pytest.skip(out.stdout.strip())
    line = next((ln for ln in out.stdout.splitlines() if ln.startswith("RESULT")), None)
    assert line, out.stdout[-2000:] + out.stderr[-4000:]
    return json.loads(line[6:])


def test_a_song_twice_in_the_queue_plays_twice_and_the_queue_ends(seen):
    order = ["one.mp3", "three.mp3", "two.mp3", "three.mp3"]
    assert seen["twice"] == {"queue": order, "played": order}
    assert seen["twice_beside"] == order


def test_a_local_series_plays_on_after_an_album_was_played(seen):
    assert seen["series"] == dict.fromkeys(
        ("list", "page", "phone"), ["Show S01E01.mkv", "Show S01E02.mkv", False])
    assert seen["film_keeps"] == ["one.mp3", "two.mp3", "three.mp3"]


def test_cancel_in_play_both_leaves_the_queue_of_what_plays(seen):
    episodes = ["Show S01E01.mkv", "Show S01E02.mkv", "Show S01E03.mkv"]
    assert seen["cancel"] == [1, episodes[0], episodes, 0, False]
    assert seen["cancel_queue"] == [2, episodes[0], 0]
    assert seen["cancel_next"] == episodes[1]


def test_a_queue_cleared_beside_a_video_ends_with_its_song(seen):
    assert seen["cleared"] == ["one.mp3", False, True]


def test_a_station_or_a_song_back_in_the_player_leaves_the_place_shown(seen):
    assert seen["stays"] == dict.fromkeys(("station", "song"), [True, False, True, [], "tv", True])


def test_an_album_on_a_sleeping_disk_never_holds_the_window(seen):
    assert seen["asleep"] == [["a.mp3", "b.mp3"], [], "c.mp3", False, True]
