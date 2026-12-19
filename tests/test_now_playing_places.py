"""The sidebar logo's jump to what plays, from wherever one stands.

A page that lies over the middle pane's list - the Guide, Search, Music,
Downloaded, Home - once kept the jump out of sight: the row was picked in
the list under the page and nothing was seen to happen. Here every kind of
title is played through the window's own paths and the jump pressed from
each kind of place; it must land where the title is listed, its card (or
row) picked and on screen: a channel in TV, a film in Movies, a file in its
folder, a recording in Recordings, a download in Downloaded (the source's
own film there too when it was started there, in Movies when started
there), a podcast's episode among its podcast's, a station in Radio, a song
in Music - and, paired with a home server, a file of the server's library
in the server's library in Local files (LIBRARY), never among the recordings. A
web stream is in no list: it is said, and nothing moves. With Local files
shown as a library, a film at the top of a folder is picked in that
folder's library, from another folder too.

The jump's own counter is its own: Music's Now playing card counts its
songs under another name, and a jump once dropped a song's late tags."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""
import json, os, sys, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtWidgets import QApplication
videos, tunes, rec, dldir, mode = sys.argv[1:6]
paired_on = mode == "paired"
_tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, _tmp)
import dopeiptv.providers.cast_bridge as cb
cb.ffmpeg_path = lambda: None
from dopeiptv.core._lazy_requests import requests as rq
def offline(*_a, **_k):
    raise OSError("offline in the test")
rq.get = offline
from dopeiptv.core import downloads as dlmod
from dopeiptv.core import server_link as sl
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.providers import podcasts as pc
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import main_window as mw_mod
from dopeiptv.ui import mw_home_library as hl
from dopeiptv.ui.main_window import MainWindow
from dopeiptv.ui.mw_radio import FAVS, PODCASTS
app = QApplication.instance() or QApplication([])
settings = QSettings(os.path.join(_tmp, "s.ini"), QSettings.Format.IniFormat)
settings.setValue("home_enabled", "false")
settings.setValue("music_art_online", "false")
settings.setValue("recordings_dir", rec)
settings.setValue("local_dirs", json.dumps([videos, tunes]))
settings.setValue(dlmod.DIR_KEY, dldir)
SOURCE = "a1b2c3d4"
store = PlaylistStore(settings)
store.add({"id": SOURCE, "name": "Pirat", "kind": "xtream", "server": "http://192.0.2.1",
           "username": "kund", "password": "hemligt"})
client = DemoClient()
FILM = str(client.vod_streams()[0]["stream_id"])

def sidecar(folder, name, info):
    os.makedirs(os.path.join(dldir, *folder), exist_ok=True)
    p = os.path.join(dldir, *folder, name)
    open(p, "wb").write(b"0" * 64)
    open(p + dlmod.SIDECAR, "w").write(json.dumps(info))
    return p
DL_OWN = sidecar(("Movies",), "Own film.mp4", {
    "kind": "movie", "source": SOURCE, "stream_id": FILM, "key": FILM, "title": "Own film",
    "added": 1765000000})
DL_OTHER = sidecar(("Movies",), "Other film.mp4", {
    "kind": "movie", "source": "ffff0000", "stream_id": "7", "key": "7", "title": "Other film",
    "added": 1765000001})
for n in (1, 2):
    DL_EP = sidecar(("Series", "Show"), "Show S01E0%d.mp4" % n, {
        "kind": "episode", "source": "ffff0000", "stream_id": str(900 + n), "key": str(900 + n),
        "title": "Show S01E0%d" % n, "added": 1765000001 + n, "series_id": "55",
        "series_title": "Show", "season": 1, "episode": n, "episode_title": "Part %d" % n})
FEED = pc.Feed("https://feeds.example/show.xml", "The Show", episodes=tuple(
    pc.Episode("podcast:ep%d" % i, "Episode %d" % i, "https://cdn.example/e%d.mp3" % i)
    for i in range(1, 6)))
pc.fetch_feed = lambda url, home_ok=False: FEED
mw_mod.launch_player = lambda *a, **k: None
w = MainWindow(client, settings, store)
w.cover.resolver = None
w.resize(1440, 900)
w.show()
player = w.player
assert player is not None
def play(url, title, *a, **k):
    player.current_url = url
    return True
player.play = play
w.wake.acquire = lambda *a, **k: None
w.wake.release = lambda *a, **k: None
said = []
w._show_toast = lambda text, *a, **k: said.append(text)

if paired_on:
    paired = sl.Paired("0" * 32, "Home", "192.0.2.50", 3676, b"\0" * 32, "d_" + "0" * 16,
                       ("admin",), False, token="dpt1_x")
    w._hs_paired = lambda: paired
    LFILM = sl.LibItem("l_" + "a" * 20, "film", "Heat", "1995", 4000, "mkv", False)
    LVIDEO = sl.LibItem("l_" + "b" * 20, "video", "beach", "", 300, "mp4", False,
                        collection="Holiday")
    LSHOW = sl.LibSeries("s_" + "c" * 20, "Bluey", 1, 2, False)
    LEPS = [sl.LibItem("l_" + "d" * 20, "episode", "Magic Xylophone", "", 300, "mp4", False,
                       series=LSHOW.id, season=1, episode=1)]
    sl.library = lambda p: (True, [LFILM], [LSHOW], [LVIDEO])
    sl.library_episodes = lambda p, sid: LEPS if sid == LSHOW.id else []
    class Relay:
        running = True
        def library_url(self, lid, fmt): return "http://127.0.0.1:1/k/%s.%s" % (lid, fmt)
        def owns(self, url): return isinstance(url, str) and url.startswith("http://127.0.0.1:1/")
        def hold(self, on): pass
        def idle(self): return True
        def watching(self): return False
        def close(self, wait=True): pass
    relay = Relay()
    w._hs_relay = relay
    w._hs_relay_for = lambda p: relay
    w._hs_hold_relay = lambda: None
    sl.activity = lambda p: sl.Status(channels=(), window_idle=True)
    sl.host_channel = lambda p: None
    sl.host_playback = lambda p: None
    w._hs_sources_soon = lambda force=False: None
    w._hs_activity_sync()

def settle(cond, secs=10):
    end = time.time() + secs
    while not cond() and time.time() < end:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()
    return bool(cond())

def pump(n=10):
    for _ in range(n):
        app.processEvents()
        time.sleep(0.01)

ROLE = Qt.ItemDataRole.UserRole

def cat_row(data):
    for i in range(w.cat_list.count()):
        if w.cat_list.item(i).data(ROLE) == data:
            return i
    raise AssertionError("no category %r" % (data,))

def local_idle():
    return (getattr(w, "_local_listing", None) is None
            and not getattr(w, "_local_scan_active", False)
            and w.list_model.rowCount() > 0)

def stand_local(root):
    w._show_place("local")
    assert settle(lambda: w._place == "local")
    w._local_library_pick(hl.OWN)       # this computer's, under LIBRARY
    w.cat_list.setCurrentRow(cat_row(root))
    while getattr(w, "_local_ctx", None) or getattr(w, "_local_series", None):
        w._local_up()
    assert settle(lambda: w._current_cat == root and local_idle()), "the folder " + root

def row_where(test, what):
    assert settle(lambda: any(r and not r.get("_header") and test(r) for r in w.list_model.items())), what
    for i in range(w.list_model.rowCount()):
        it = w.list_model.item_at(i)
        if it and not it.get("_header") and test(it):
            w.listw.setCurrentIndex(w.list_model.index(i))
            return it

def started(what):
    pump(15)
    assert w._playing_key is not None and player.current_url, "did not start: " + what

def stop():
    player.current_url = None
    w._playing_key = w._playing_group = w._playing_item = None
    w._last_playback = None
    pump()

def downloaded_top():
    w._show_place("dl")
    assert settle(w._dl_showing), "Downloaded"
    w._dl_series = None
    w._dl_render()
    assert settle(lambda: len(w._dl_page.view.items()) >= 3), "the downloads"

def dl_card(path):
    downloaded_top()
    return next(c for c in w._dl_page.view.items() if getattr(c.data, "path", "") == path)

def dl_key(path):
    it = next(i for i in w._dl_visible() if i.path == path)
    return "dl:" + "|".join(it.ident)

# -- each kind, started as a person starts it: (the place it is listed in, its key there) --------

def a_channel():
    w._show_place("tv")
    assert settle(lambda: w._place == "tv" and w.list_model.rowCount() > 0)
    row_where(lambda r: r.get("stream_id") is not None, "a channel")
    w.play(); started("a channel")
    return "tv", str(w._playing_key)

def a_film():
    w._show_place("films")
    assert settle(lambda: w._place == "films" and w.list_model.rowCount() > 0)
    row_where(lambda r: str(r.get("stream_id")) != FILM and r.get("stream_id") is not None, "a film")
    w.play(); started("a film")
    return "films", str(w._playing_key)

def a_file():
    stand_local(videos)
    path = os.path.join(videos, "Top film.mkv")
    row_where(lambda r: r.get("_key") == path, "the file")
    w.play(); started("a file")
    return "local", path

def a_recording():
    w._show_place("rec")
    it = row_where(lambda r: r.get("_kind") == "recording", "a recording")
    w.play(); started("a recording")
    return "rec", str(it["_key"])

def a_download_of_another_source():
    w._dl_activate(dl_card(DL_OTHER)); started("another source's download")
    return "dl", dl_key(DL_OTHER)

def an_episode_download_of_another_source():
    dl_card(DL_OTHER)
    show = next(c for c in w._dl_page.view.items() if str(c.key).startswith("dls:"))
    w._dl_activate(show); pump(10)
    card = next(c for c in w._dl_page.view.items() if getattr(c.data, "path", "") == DL_EP)
    w._dl_activate(card); started("another source's episode")
    return "dl", dl_key(DL_EP)

def own_download_from_downloaded():
    w._dl_activate(dl_card(DL_OWN)); started("the source's own download")
    return "dl", dl_key(DL_OWN)

def own_download_from_movies():
    w._show_place("films")
    assert settle(lambda: w._place == "films" and w.list_model.rowCount() > 0)
    row_where(lambda r: str(r.get("stream_id")) == FILM, "the downloaded film in Movies")
    w.play(); started("the downloaded film from Movies")
    assert player.current_url == DL_OWN, player.current_url
    return "films", FILM

def a_station():
    w.radio_favs.add("", {"name": "P3", "url": "https://radio.example/p3", "stationuuid": "u-1",
                          "country": "Sweden"})
    w._show_place("radio")
    assert settle(lambda: w._place == "radio")
    w.cat_list.setCurrentRow(cat_row(FAVS))
    row_where(lambda r: r.get("_kind") == "radio", "a station")
    w.play(); started("a station")
    return "radio", str(w._playing_key)

def a_podcast_episode():
    w._podcasts().subscribe({"feed": FEED.url, "name": "The Show"})
    w._show_place("radio")
    assert settle(lambda: w._place == "radio")
    w.cat_list.setCurrentRow(cat_row(PODCASTS))
    row_where(lambda r: r.get("_kind") == "podcast", "the podcast")
    w.play(); pump(10)
    row_where(lambda r: r.get("_key") == "podcast:ep3", "its episode")
    w.play(); started("an episode of a podcast")
    return "radio", "podcast:ep3"

def a_song():
    w._show_place("music")
    assert settle(lambda: w._place == "music" and getattr(w, "_mu_lib", None) is not None
                  and len(w._mu_lib.songs) >= 3, 30), "the music library"
    tracks = sorted(w._mu_lib.songs, key=lambda t: t.path)
    w._mu_play(tracks, 1); started("a song")
    return "music", tracks[1].path

def a_web_stream():
    url = "https://video.example/watch"
    w._start_playback(url, "A web stream", None, url, "web", record=False,
                      item={"name": "A web stream", "url": url, "_kind": "web", "_key": url})
    started("a web stream")
    return None, url

def server_library(kind=hl.FILMS):
    w._show_place("local")
    assert settle(lambda: w._place == "local")
    assert settle(w._local_srv_offered, 20), "the server's library under LIBRARY"
    w._local_library_pick(hl.SERVER)
    w.cat_list.setCurrentRow(cat_row(hl.cat_of(kind)))
    if len(w._hs_lib_at) > 1:
        w._hs_lib_go(w._hs_lib_at[:1])

def a_server_film():
    server_library(hl.FILMS)
    row_where(lambda r: r.get("_kind") == "srvlib", "a film of the server's"); w.play()
    started("a film of the server's library")
    return "local", str(w._playing_key)

def a_server_episode():
    server_library(hl.SERIES)
    row_where(lambda r: r.get("_kind") == "srvlibseries", "a series of the server's"); w.play(); pump(10)
    row_where(lambda r: r.get("_kind") == "srvlib", "its episode"); w.play()
    started("an episode of the server's library")
    return "local", str(w._playing_key)

# -- what a person sees picked ----------------------------------------------------------------

def page_view():
    if w._place == "music":
        return w._mu_page, w._mu_page.view
    found = w._np_cards()
    return found if found else (None, None)

def picked():
    # (the place shown, the key picked there, whether that card or row is on screen)
    page, view = page_view()
    if view is not None and view.isVisible():
        ix, items = view.currentIndex(), view.items()
        if not ix.isValid() or ix.row() >= len(items):
            return (w._place, None, False)
        r = view.visualRect(ix)
        top = view.mapTo(page, r.topLeft()).y()
        return (w._place, str(items[ix.row()].key), 0 <= top and top + r.height() <= page.height())
    lw = w.listw
    if not lw.isVisible() or w._mid_stack.currentIndex() != 0:
        return (w._place, None, False)
    ix = lw.currentIndex()
    it = w.list_model.item_at(ix.row()) if ix.isValid() else None
    key = w._item_key(it) if it else None
    return (w._place, None if key is None else str(key),
            bool(it) and lw.viewport().rect().intersects(lw.visualRect(ix)))

STANDS = {
    "Home": lambda: w._show_place("mitt"),
    "TV": lambda: w._show_place("tv"),
    "the Guide": lambda: w._show_place("guide"),
    "Search": lambda: w._show_place("search"),
    "Music": lambda: w._show_place("music"),
    "Downloaded": downloaded_top,
    "Local files": lambda: stand_local(videos),
}
KINDS = [a_channel, a_film, a_file, a_recording, a_download_of_another_source,
         an_episode_download_of_another_source, own_download_from_downloaded,
         own_download_from_movies, a_station, a_podcast_episode, a_song, a_web_stream]
if paired_on:
    STANDS["the server's library"] = server_library
    STANDS["Recordings"] = lambda: w._show_place("rec")
    KINDS = [a_server_film, a_server_episode, a_file]

assert settle(lambda: w.list_model.rowCount() > 0), "the first list"
bad = []
for kind in KINDS:
    stop()
    place, key = kind()
    for name, stand in STANDS.items():
        stand()
        pump(12)
        del said[:]
        music_gen = getattr(w, "_np_gen", 0)
        before = picked()
        w._jump_to_now_playing()

        def landed():
            now = picked()
            if place is None:                   # in no list: said, nothing moved
                return bool(said) and now[0] == before[0]
            want_place, want_key = place, key
            if kind is own_download_from_movies and before[0] == "dl":
                want_place, want_key = "dl", dl_key(DL_OWN)     # its card where one stands
            if want_place == "music":
                return now[0] == "music" and now[1] is not None and want_key in now[1] and now[2]
            return now == (want_place, want_key, True)
        if not settle(landed):
            bad.append("plays %s, standing in %s: before %r, after %r, said %r"
                       % (kind.__name__, name, before, picked(), said))
        if getattr(w, "_np_gen", 0) != music_gen:
            bad.append("the jump moved Music's own counter (%s, %s)" % (kind.__name__, name))
if not paired_on:
    # -- Local files as a library: a film at the top of one folder, from another folder ----
    # Its row is in that folder's library. A listing opened over the library
    # instead was drawn over by the library read meanwhile, and the film not picked.
    stop()
    settings.setValue("local_view", "series")
    film = os.path.join(videos, "Top film.mkv")
    stand_local(videos)
    row_where(lambda r: r.get("_key") == film, "the film in the library")
    w.play(); started("a film of the library")
    # The first visit to Tunes: hold its first answer back until the
    # click. No row left over from Videos may satisfy the jump.
    from dopeiptv.ui import mw_local_library as ll
    original = ll.run_async
    held = []
    ll.run_async = lambda pool, job, done, failed: held.append((pool, job, done, failed))
    try:
        w.cat_list.setCurrentRow(cat_row(tunes))
        assert w._current_cat == tunes and w._local_scan_active and held
        w._jump_to_now_playing()
        assert w._current_cat == videos
    finally:
        ll.run_async = original
    for pool, job, done, failed in held:
        original(pool, job, done, failed)
    assert settle(lambda: local_idle() and picked() == ("local", film, True))
    stand_local(tunes)
    w._jump_to_now_playing()
    # The library is read on the pool: a slow runner (four parts at once)
    # took longer than ten seconds.
    if not settle(lambda: picked() == ("local", film, True) and not w._local_ctx, 30):
        bad.append("the library's film from another folder: %r, in %r" % (picked(), w._local_ctx))
print("RESULT" + json.dumps(bad), flush=True)
os._exit(0)
"""


def _run(tmp_path, mode: str) -> list[str]:
    pytest.importorskip("PyQt6")
    rec = tmp_path / "Recordings"
    rec.mkdir()
    for name, ch in (("Evening News 2026-11-16 21.00.ts", "SVT1"),
                     ("Football 2026-11-15 18.00.ts", "TV4")):
        (rec / name).write_bytes(b"\0" * 4000)
        (rec / (name + ".info.json")).write_text(json.dumps(
            {"title": "", "description": "", "icon": "", "channel": ch, "start": 1763330400}))
    videos = tmp_path / "Videos"
    (videos / "Sub").mkdir(parents=True)
    for name in ("Top film.mkv", "Another.mkv", os.path.join("Sub", "One.mkv")):
        (videos / name).write_bytes(b"0")
    tunes = tmp_path / "Tunes"
    (tunes / "Album").mkdir(parents=True)
    for i in (1, 2, 3):
        (tunes / "Album" / f"Song {i:02d}.mp3").write_bytes(b"0")
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", XDG_CONFIG_HOME=str(tmp_path / "c"),
               XDG_DATA_HOME=str(tmp_path / "d"), XDG_CACHE_HOME=str(tmp_path / "k"))
    proc = subprocess.run(
        [sys.executable, "-c", _CHILD, str(videos), str(tunes), str(rec), str(downloads), mode],
        capture_output=True, text=True, env=env, cwd=_REPO_ROOT, timeout=420)
    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT")), None)
    assert line is not None, f"stdout={proc.stdout[-3000:]!r}\nstderr={proc.stderr[-4000:]!r}"
    return json.loads(line[len("RESULT"):])


def test_the_jump_lands_on_what_plays_from_every_place(tmp_path):
    assert _run(tmp_path, "alone") == []


def test_the_jump_lands_on_a_paired_server_s_library(tmp_path):
    assert _run(tmp_path, "paired") == []
