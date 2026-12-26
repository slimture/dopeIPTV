"""The column under the video follows Home (#75): the title picked or rested
on there - a click, the arrows - else what plays that was played from
there, through the lists' own ways of showing one (mw_detail): a channel's
card with its programmes as TV's list shows them, another source's from its
own guide at its own offset as Every source does, a film or a series in the
media form, an episode, a station and a file as History's rows. Picking
plays nothing; the poster's button and the form's primary play what the
column shows as Home plays it, More is Home's own menu; what plays
privately asks the provider nothing; another source's title nothing of the
source in use."""
from __future__ import annotations

import os
import subprocess
import sys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""
import json, os, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QPoint, QSettings, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

_tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, _tmp)

from dopeiptv.core import mitt, privacy
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import main_window as mw_mod

app = QApplication.instance() or QApplication([])
settings = QSettings(os.path.join(_tmp, "s.ini"), QSettings.Format.IniFormat)
store = PlaylistStore(settings)
store.add({"id": "pa", "name": "Pirat", "kind": "xtream", "server": "http://pa.invalid",
           "username": "u", "password": "p", "epg_url": "", "refresh": "never"})
store.add({"id": "pb", "name": "Nordic", "kind": "xtream", "server": "http://pb.invalid",
           "username": "u", "password": "p", "epg_url": "", "refresh": "never"})
store.set_active("pa")
mw_mod.launch_window = lambda *a, **k: None
w = mw_mod.MainWindow(DemoClient(), settings, store)
w.cover.resolver = None
w._choice_dialog = lambda *a, **k: 0
w.client.vod_url = lambda sid, ext=None: f"http://pa.invalid/movie/{sid}.mkv"
asked = []
w.client.vod_info = lambda sid: asked.append(("vod", sid)) or {"info": {"plot": "A plot."}}
w.client.series_info = lambda sid: asked.append(("series", sid)) or {"info": {}}
w.client.short_epg = lambda sid, n=0: asked.append(("epg", sid)) or []
w.client.epg_table = lambda sid: asked.append(("table", sid)) or []

def settle(cond, secs=10, what=""):
    # Back as soon as it holds: one more turn of the loop could change it
    # again (Home's tick each second).
    end = time.time() + secs
    while not cond():
        assert time.time() < end, "timed out: " + what
        app.processEvents()
        time.sleep(0.01)

def idle(secs):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)

w.resize(1440, 900)
w.show()
settle(lambda: w.list_model.rowCount() > 0 or w.mode != "live", what="the window")
idle(0.5)
plays = []
def fake_play(url, title, start=0.0, **_k):
    plays.append(url)
    w.player.current_url = url
    return True
w.player.play = fake_play

chans = w.client.live_streams(None)
own = w._own(w.settings)
w.favs.add("all", dict(chans[1]))
w.radio_favs.add("all", {"stationuuid": "u1", "name": "Radio Klassisk", "url": "http://r.invalid/1",
                         "country": "Sweden"})
w.movie_favs.add("all", {"stream_id": 40, "name": "Favourite Film"})
w.movie_favs.add("all", {"stream_id": 41, "name": "Second Film"})
own.setValue("favorites_pb", json.dumps({"all": [{"stream_id": 77, "name": "Nordic One",
                                                  "epg_channel_id": "n1"}]}))
own.setValue("movie_favorites_pb", json.dumps({"all": [{"stream_id": 40, "name": "Nordic Film"}]}))
w.resume.record("episode", "504", 600, 2700,
                item={"id": "504", "name": "E4", "season": 2, "episode_num": 4},
                series_ctx={"series_id": 9, "name": "Kustlinjen"})

# The reporter's case: a channel picked in TV's list first.
w._show_place("tv")
settle(lambda: w.list_model.rowCount() > 0, what="TV's list")
w.listw.setCurrentIndex(w.list_model.index(0, 0))
app.processEvents()
tv_key = w._current_key

assert w._mitt_show() is True
page = w._mitt_page
settle(lambda: w._mitt_data is not None and page.sections["live"].isVisibleTo(page),
       what="Home read")
idle(0.4)

def find(name, pred):
    for it in page.section_items(name):
        e = getattr(it, "data", None)
        if isinstance(e, mitt.Entry) and pred(e):
            return it
    raise AssertionError(name)

def view_of(name):
    return page.rows[name].strip if name in page.rows else \
        {"live": page.tiles, "queue": page.queue, "history": page.timeline}[name]

def followed(item):
    # Once the arrows rest (the column follows after DETAIL_MS), however
    # slow the machine.
    settle(lambda: not w._mitt_detail_timer.isActive()
           and (w._mitt_detail_shown or (None, None, None))[2] == item.data.key,
           what="the column followed")
    idle(0.1)

def pick(name, item):
    v = view_of(name)
    v.setFocus()
    v.setCurrentIndex(v.model_.index(v.row_of(item.key), 0))   # laid out anew or not
    followed(item)

# Autoplay on: a click plays, as on Home today - the arrows still only pick.
w.settings.setValue("autoplay_preview", "true")

# -- a channel of the source in use: its card and programmes, nothing played ----------
before = len(plays)
chan = find("live", lambda e: e.kind == "channel" and e.source == "pa")
pick("live", chan)
assert w._detail_mode == "channel", w._detail_mode
assert w._current_key != tv_key and str(w._current_key) == str(chans[1]["stream_id"])
assert w.channel_card.name.text() == w.channel_display_name(chans[1]), w.channel_card.name.text()
settle(lambda: ("epg", chans[1]["stream_id"]) in asked, what="its programmes asked")
idle(0.5)
assert len(plays) == before and not w._preview_timer.isActive(), "a pick played"

# -- another source's channel: its own guide at its own offset ------------------------
class Table:
    delay_minutes = 0
    def __init__(self):
        self.asked = []
    def listings(self, it, since):
        self.asked.append(dict(it))
        return [{"title": "Nordic News", "start_timestamp": time.time() - 600,
                 "stop_timestamp": time.time() + 600, "_plain": True}]
table = Table()
w._xs_tables = {"pb": table}
w._xs_delay = lambda pl: 90 if isinstance(pl, dict) and pl.get("id") == "pb" else 0
shown = []
real_show_epg = w._show_epg
w._show_epg = lambda listings, key, delay_minutes=None: (
    shown.append((list(listings or []), key, delay_minutes)),
    real_show_epg(listings, key, delay_minutes))
del asked[:]
pick("live", find("live", lambda e: e.source == "pb"))
assert w._detail_mode == "channel"
assert w._dc_item.get("_xs") == "pb" and w._dc_item.get("stream_id") is None, w._dc_item
assert table.asked and table.asked[-1]["_key"] == "failover:pb:77", table.asked
assert shown[-1][2] == 90 and shown[-1][1] == "failover:pb:77", shown[-1]
assert not any(a[0] in ("epg", "table") for a in asked), asked
assert len(plays) == before

# -- a film: the media form with its details; another source's asks nothing here -------
del asked[:]
pick("favorites", find("favorites", lambda e: e.kind == "film" and e.source == "pa"
                       and e.ident == "40"))
assert w._detail_mode == "media" and w._md_kind == "vod"
assert w._md_item.get("stream_id") == 40
settle(lambda: ("vod", 40) in asked, what="the film's details")
assert len(plays) == before
del asked[:]
pick("favorites", find("favorites", lambda e: e.kind == "film" and e.source == "pb"))
assert w._detail_mode == "media" and w._md_kind == "vod"
assert w._md_item.get("stream_id") is None and w.media_detail.favorite.isHidden()
idle(0.3)
assert asked == [], asked

# -- an episode, a station: the forms the lists use ------------------------------------
pick("continue", find("continue", lambda e: e.kind == "episode"))
assert w._detail_mode == "media" and w._md_kind == "episode"
pick("live", find("live", lambda e: e.kind == "radio"))
assert w._detail_mode == "plain" and "Radio Klassisk" in w.media_plot.text()
assert len(plays) == before

# -- a list's own current title picked again: a click on it, Tab into its list ---------
w.settings.setValue("autoplay_preview", "false")     # the click below only picks
fav, cont = view_of("favorites"), view_of("continue")
pb_film = find("favorites", lambda e: e.kind == "film" and e.source == "pb")
episode = find("continue", lambda e: e.kind == "episode")
# Each still its list's current title from its pick above; the station since.
assert fav.current_item() is pb_film and w._mitt_detail_shown[2] != pb_film.data.key
QTest.mouseClick(fav.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                 fav.visualRect(fav.currentIndex()).center())
followed(pb_film)
assert w._md_item.get("stream_id") is None and w._md_kind == "vod"
assert cont.current_item() is episode
cont.setFocus(Qt.FocusReason.TabFocusReason)
followed(episode)
assert w._md_kind == "episode"
assert len(plays) == before
w.settings.setValue("autoplay_preview", "true")

# -- the poster's button and the form's primary play what the column shows -------------
pick("favorites", find("favorites", lambda e: e.kind == "film" and e.ident == "41"))
w._play_overlay_clicked()
settle(lambda: (w._last_playback or {}).get("kind") == "movie"
       and str(w._last_playback["key"]) == "41", what="the film the column shows played")
pick("live", chan)
w._play_overlay_clicked()
settle(lambda: (w._last_playback or {}).get("kind") == "live"
       and str(w._last_playback["key"]) == str(chans[1]["stream_id"]),
       what="the channel the column shows played")
# More: Home's own menu for it.
menus = []
real_menu = w._mitt_menu
w._mitt_menu = lambda section, item, pos: menus.append((section, item))
pick("favorites", find("favorites", lambda e: e.kind == "film" and e.ident == "40"))
w._md_more(QPoint(0, 0))
assert menus and menus[-1][0] == "favorites" and menus[-1][1].data.ident == "40", menus
w._mitt_menu = real_menu
# A page opened over Home (the Guide) leaves the column as it was: its
# poster's button plays what it shows, never the list's row under Home.
w._show_place("guide")
settle(lambda: w._place == "guide", what="the Guide over Home")
assert w._mitt_detail_shown[2] == find("favorites", lambda e: e.ident == "40").data.key
w._play_overlay_clicked()
settle(lambda: (w._last_playback or {}).get("kind") == "movie"
       and str(w._last_playback["key"]) == "40", what="the film the column shows, from the Guide")
w._show_place("mitt")
settle(lambda: w._mitt_showing(), what="Home again")
w._mitt_activate("live", chan)         # the channel plays from Home again, as below
settle(lambda: (w._last_playback or {}).get("kind") == "live", what="the channel again")
pick("favorites", find("favorites", lambda e: e.kind == "film" and e.ident == "41"))
pick("favorites", find("favorites", lambda e: e.kind == "film" and e.ident == "40"))

# -- Home read again under the pick (something else started, a store): it stays shown,
# not what plays from Home since (the channel above) ------------------------------------
film40 = find("favorites", lambda e: e.kind == "film" and e.ident == "40")
if fav.current_item() is not film40:
    pick("favorites", film40)          # Home read again since its pick (the channel played)
assert fav.current_item() is film40 and w._mitt_detail_shown[2] == film40.data.key
w._mitt_render()
assert fav.current_item() is not film40, "laid out anew"
w._mitt_detail_soon()                                # as Home's tick does then
settle(lambda: not w._mitt_detail_timer.isActive(), what="the column looked again")
idle(0.1)
assert w._mitt_detail_shown[2] == film40.data.key and w._md_kind == "vod", w._mitt_detail_shown

# -- what plays from Home, with nothing picked there: the column shows it --------------
w.settings.setValue("autoplay_preview", "false")     # TV's pick below previews nothing
w._show_place("tv")
settle(lambda: w.list_model.rowCount() > 0, what="TV again")
w.listw.setCurrentIndex(w.list_model.index(2, 0))
app.processEvents()
assert w._mitt_show() is True
settle(lambda: str(w._current_key) == str(chans[1]["stream_id"]), what="what plays shown")

# -- what plays privately asks the provider nothing ------------------------------------
privacy.set_private(True)
try:
    del asked[:]
    w._info_cache.pop(("vod", 40), None)
    film = find("favorites", lambda e: e.kind == "film" and e.ident == "40" and e.source == "pa")
    page.activated.emit("favorites", film)
    settle(lambda: not w._mitt_detail_timer.isActive()
           and (w._mitt_detail_shown or (None, None, None))[2] == film.data.key,
           what="the private film shown")
    idle(0.2)
    assert w._last_playback["kind"] == "movie" and str(w._last_playback["key"]) == "40"
    assert w._detail_mode == "media" and w._md_item.get("stream_id") == 40
    assert ("vod", 40) not in asked, asked
    page.activated.emit("live", chan)
    settle(lambda: not w._mitt_detail_timer.isActive() and w._detail_mode == "channel",
           what="the private channel shown")
    idle(0.2)
    assert not any(a[0] in ("epg", "table") for a in asked), asked
finally:
    privacy.set_private(False)
print("HOME_DETAIL_OK", flush=True)
os._exit(0)
"""


def test_the_column_under_the_video_follows_home():
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=_REPO_ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""))
    r = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                       capture_output=True, text=True, timeout=240)
    assert "HOME_DETAIL_OK" in r.stdout, (r.stdout[-3000:], r.stderr[-6000:])
