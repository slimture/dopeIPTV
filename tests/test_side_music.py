"""Music beside a video (ui/mw_side_music.py, media/side_music.py).

A song started while a video plays goes on beside it and the video goes on
muted; a video started while a song plays takes the player and the song
goes on beside it from where it was. Its sound back where the app took it
away, not where the person turned it on or off; a station, TV mode or the
setting off: one at a time. The window's way is run in a real window with
the player's play() and the side core stood in for; the core itself is run
for real where libmpv is here, with no sound output."""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""
import json, os, sys, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tempfile.mkdtemp())
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])

from dopeiptv.core.stores import PlaylistStore
from dopeiptv.providers.client import DemoClient
from dopeiptv.media import side_music
from dopeiptv.ui import main_window as mw

made = []


class FakeSide(side_music.SideMusic):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.plays = []
        self._made = False
        self._paused = False
        self._pos = 0.0
        made.append(self)

    @property
    def made(self):
        return self._made

    def play(self, url, start=0.0, volume=None, device="auto", replaygain="no", af="",
             station=False):
        self._made = True
        self.station = station
        self.url = url
        self.plays.append({"url": url, "start": start, "volume": volume,
                           "replaygain": replaygain, "af": af, "station": station})
        self._pos = start
        return True

    @property
    def paused(self):
        return self._paused

    def set_paused(self, paused):
        self._paused = bool(paused)

    @property
    def idle(self):
        return not self.url

    def position(self):
        return self._pos

    def duration(self):
        return 200.0

    def seek(self, s):
        self._pos = s

    def icy_title(self):
        return "Song now" if self.station else ""

    def close(self):
        self._made = False
        self.url = ""


side_music.SideMusic = FakeSide

s = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
s.setValue("sound_beside_video", "both")        # the question has its own steps below
w = mw.MainWindow(DemoClient(), s, PlaylistStore(s))
if w.player is None:
    print("SKIP: no embedded player here")
    sys.exit(0)
w.show()
for _ in range(20):
    app.processEvents()

player = w.player
opened = []


starts = []


def play(url, title, *a, **k):
    opened.append(url)
    starts.append(k.get("start", a[0] if a else 0.0))
    player.current_url = url
    player._paused = False          # as play() leaves it (its _play_sound)
    player._volume_for_stream()     # the level of what plays: _play_sound's too
    return True


player.play = play
player.playback_position = lambda: 42.0
out = {}
folder = tempfile.mkdtemp()
songs = []
for n in ("one", "two", "three"):
    p = os.path.join(folder, n + ".mp3")
    open(p, "wb").write(b"ID3")
    songs.append(p)
rows = [{"name": os.path.basename(p)[:-4], "_path": p, "_kind": "local", "_music": True,
         "_artist": "Band"} for p in songs]
film = os.path.join(folder, "film.mkv")
open(film, "wb").write(b"x")
one = {"name": "One", "stream_id": 1, "category_id": "1"}


def side():
    return w._sm


def music(start):
    # Music's own way into the queue (mw_music._mu_play): the queue built
    # by hand, then its song played through the window's queue.
    w._track_queue = [dict(r) for r in rows]
    w._track_index = -1
    w._queue_explicit = True
    w._play_queued(start)


def state(label):
    sd = side()
    strip = w._sm_strip
    out[label] = {
        "opened": list(opened),
        "side": [] if sd is None else [(os.path.basename(p["url"]), p["start"]) for p in sd.plays],
        "on": w._sm_on(),
        "muted": bool(player._muted),
        "app_muted": bool(w._sm_muted_main),
        "strip": bool(strip is not None and strip.isVisible()),
        "local_playing": w._local_is_playing(),
        "queue": [os.path.basename(r.get("_path", "")) for r in (w._track_queue or [])],
        "marked": os.path.basename(w._sm_song_path() or ""),
    }


# 1. A channel plays; a song from Music: beside it, the channel muted.
w._start_playback("http://192.0.2.1/live/u/p/1.ts", "One", None, 1, "live", item=one)
music(0)
state("song_over_channel")

# 2. The next song by the strip; previous back; the strip's pause.
w._sm_step(1)
state("next")
w._sm_strip.toggled.emit()
out["paused"] = side().paused
w._sm_strip.toggled.emit()

# 2b. The strip's cover and words open the song in Music - a click, or
# Enter once Tab reached them; Now playing stays the video's.
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
jumps = []
real_jump = w._mu_jump
w._mu_jump = lambda path, queue_at=None: jumps.append((os.path.basename(path), queue_at))
opener = w._sm_strip.opener
QTest.mouseClick(opener, Qt.MouseButton.LeftButton)
opener.setFocus(Qt.FocusReason.TabFocusReason)
QTest.keyClick(opener, Qt.Key.Key_Return)
w._mu_jump = real_jump
out["open"] = {"jumps": jumps, "name": opener.accessibleName(),
               "says": opener.accessibleDescription(), "tip": opener.toolTip(),
               "tab_only": opener.focusPolicy() == Qt.FocusPolicy.TabFocus,
               "cursor": opener.cursor().shape() == Qt.CursorShape.PointingHandCursor}

# 3. Another channel: the music goes on, the channel still muted.
opened.clear()
w._start_playback("http://192.0.2.1/live/u/p/2.ts", "Two", None, 2, "live",
                  item={"name": "Two", "stream_id": 2, "category_id": "1"})
state("zap_beside")

# 4. The person turns the video's sound on: both heard; the music ends -
# the sound stays theirs.
player.toggle_mute()
w._sm_tick()
state("unmuted_by_person")
sd = side()
sd.url = ""            # the last song played to its end
w._sm_index = len(w._sm_queue) - 1
w._sm_ended()
state("music_over")

# 5. A song plays in the player alone; a film starts over it: the song goes
# on beside it from where it was, the film muted.
player.stop_btn.click()
out["stopped_player"] = player.current_url
opened.clear()
music(1)
state("song_alone")
w._start_playback(film, "Film", None, film, "local",
                  item={"name": "Film", "_path": film, "_kind": "local"})
state("video_over_song")

# 6. The music ends by its strip's Stop: the film's sound back.
w._sm_strip.stopped.emit()
state("stopped")

# 7. A station while music plays beside a channel, one at a time.
w.settings.setValue("sound_beside_video", "one")
w._start_playback("http://192.0.2.1/live/u/p/1.ts", "One", None, 1, "live", item=one)
music(0)
w._start_playback("http://192.0.2.9/stream.mp3", "Station", None, "st-1", "radio",
                  item={"name": "Station", "stationuuid": "st-1"})
state("station")
w.settings.setValue("sound_beside_video", "both")

# 8. The setting off: a song replaces the video, as before.
w.settings.setValue("sound_beside_video", "one")
w._start_playback("http://192.0.2.1/live/u/p/1.ts", "One", None, 1, "live", item=one)
opened.clear()
music(2)
state("setting_off")
w.settings.setValue("sound_beside_video", "both")

# 9. The media keys: the music while the video is not heard.
w._start_playback("http://192.0.2.1/live/u/p/1.ts", "One", None, 1, "live", item=one)
music(0)
snap = w.mpris_snapshot()
out["keys_snapshot"] = [snap.get("title"), snap.get("audio"), snap.get("track", "")[:5]]
w.mpris_command("next")
out["keys_next"] = os.path.basename(side().url)

# 10a. The home server's music beside a channel: the song through the
# relay on this computer, the channel muted, the server's pill not put on the
# channel; the relay held while the song plays beside it, let go once it ends.
w._sm_strip.stopped.emit()
from types import SimpleNamespace
from dopeiptv.core import server_songs


class Relay:
    prefix = "http://127.0.0.1:9/r/k/"
    running = True

    def __init__(self):
        self.holds = []
        self.closed = False

    def owns(self, url):
        return isinstance(url, str) and url.startswith(self.prefix)

    def music_url(self, tid, fmt):
        return f"{self.prefix}{tid}.{fmt}"

    def hold(self, on):
        self.holds.append(bool(on))

    def idle(self):
        return True

    def watching(self):
        return False

    def close(self, wait=True):
        self.closed = True


relay = Relay()
sid = "0" * 32
w._hs_relay = relay
w._hs_relay_for = lambda _p: relay
w._mu_srv_paired = lambda: SimpleNamespace(sid=sid, name="Home", kids=False, may=lambda _w: True)
srv_rows = [{"name": n, "_path": server_songs.name_of(sid, "al_" + "1" * 20, "t_" + c * 20, "mp3"),
             "_kind": "local", "_music": True, "_artist": "Band"} for n, c in (("A", "a"), ("B", "b"))]
w._start_playback("http://192.0.2.1/live/u/p/1.ts", "One", None, 1, "live", item=one)
opened.clear()
w._track_queue = [dict(r) for r in srv_rows]
w._track_index = -1
w._queue_explicit = True
w._play_queued(0)
state("server_song")
out["server_song"]["origin"] = player.origin_name()
out["server_song"]["path"] = w._sm_song_path() or ""
w._hs_hold_look()
out["server_held"] = {"relay": w._hs_relay is relay, "closed": relay.closed,
                      "holds": list(relay.holds)}
w._sm_strip.stopped.emit()
w._hs_hold_look()
out["server_let_go"] = {"relay": w._hs_relay is relay, "closed": relay.closed,
                        "last": relay.holds[-1] if relay.holds else None,
                        "muted": bool(player._muted)}

# 10b. Opened for real: the Music place, on the song in its queue - the
# video still what plays in the player.
w._start_playback("http://192.0.2.1/live/u/p/1.ts", "One", None, 1, "live", item=one)
music(1)
w._sm_strip.opened.emit()
for _ in range(5):
    app.processEvents()
out["opened_music"] = {"place": w._place, "showing": w._mu_showing(),
                       "section": w._mu_section(), "player": player.current_url,
                       "song": os.path.basename(w._sm_song_path() or "")}

# 11. The video gone, the music takes the player back: the song beside it
# goes on in the player from where it is, at the strip's level, the strip
# gone, the player's sound on.
from dopeiptv.ui import mw_side_music
mw_side_music.HELD_MS = 200
mw_side_music.END_LOOK_MS = 200
w._sm_strip.stopped.emit()
w._start_playback("http://192.0.2.1/live/u/p/1.ts", "One", None, 1, "live", item=one)
music(1)
side()._pos = 73.0
w._sm_set_level(35)
opened.clear()
starts.clear()
player.stop_btn.click()
QTest.qWait(50)
state("back_after_stop")
out["back_after_stop"].update(start=starts[-1] if starts else None, level=player.vol.value(),
                              kind=(w._last_playback or {}).get("kind"),
                              strip_on=bool(w._sm_timer and w._sm_timer.isActive()))

# 12. Paused beside the video, it comes back paused - here a film over the
# song in the player takes it beside again first (a round trip).
w._start_playback("http://192.0.2.1/live/u/p/2.ts", "Two", None, 2, "live",
                  item={"name": "Two", "stream_id": 2, "category_id": "1"})
state("round_trip")
side().set_paused(True)
toggles = []
player.toggle_pause = lambda: toggles.append(1)
opened.clear()
player.stop_btn.click()
QTest.qWait(50)
del player.toggle_pause
state("back_paused")
out["back_paused"]["toggles"] = len(toggles)

# 13. Waiting to follow the home server's next title: the music stays beside.
w._start_playback("http://192.0.2.1/live/u/p/1.ts", "One", None, 1, "live", item=one)
state("beside_again")
opened.clear()
player.stop_btn.click()
w._hs_wait_host = ("paired", 1)
QTest.qWait(50)
state("waits_for_server")
w._hs_wait_host = None
w._sm_strip.stopped.emit()

# 14. A Stop made so the home server can open a channel here: the music
# waits beside it - and comes back if nothing came.
w._start_playback("http://192.0.2.1/live/u/p/1.ts", "One", None, 1, "live", item=one)
music(0)
w._sm_held = True
player.stop_btn.click()
QTest.qWait(50)
w._start_playback("http://192.0.2.1/live/u/p/2.ts", "Two", None, 2, "live",
                  item={"name": "Two", "stream_id": 2, "category_id": "1"})
QTest.qWait(300)
state("held_channel_came")
w._sm_held = True
opened.clear()
player.stop_btn.click()
QTest.qWait(50)
state("held_waiting")
QTest.qWait(300)
state("held_nothing_came")

# 15. A film played to its end: the music back once nothing came after it;
# the next thing that begins meanwhile keeps it beside.
film_row = {"name": "Film", "stream_id": 77, "category_id": "1"}
w._start_playback("http://192.0.2.1/movie/u/p/77.mkv", "Film", None, 77, "movie", item=film_row)
state("film_over_song")
player._eof_seen = True
opened.clear()
player.finished.emit()
QTest.qWait(400)
state("back_after_end")
w._start_playback("http://192.0.2.1/movie/u/p/77.mkv", "Film", None, 77, "movie", item=film_row)
player._eof_seen = True
player.finished.emit()
w._start_playback("http://192.0.2.1/live/u/p/1.ts", "One", None, 1, "live", item=one)
QTest.qWait(400)
state("next_came_after_end")

# 16. A radio station over a channel: beside it, its logo's strip without
# previous and next, what it says is on, its level its own.
def station(key="st-9"):
    w._radio_play({"name": "Station", "stationuuid": key, "url": "http://192.0.2.9/s.mp3",
                   "stream_icon": "", "_kind": "radio", "_key": "radio:" + key})


def level_state(label):
    out[label] = {"tv": w.settings.value("volume"), "music": w.settings.value("volume_music"),
                  "radio": w.settings.value("volume_radio"), "player": player.vol.value(),
                  "before_mute": getattr(player, "_vol_before_mute", None)}


def fresh():
    if w._sm_on():
        w._sm_strip.stopped.emit()
    player.stop_btn.click()
    QTest.qWait(30)
    if player.current_url:
        player.stop_btn.click()
    QTest.qWait(30)
    if player._muted:
        player.toggle_mute()
    opened.clear()


fresh()
w._start_playback("http://192.0.2.1/live/u/p/1.ts", "One", None, 1, "live", item=one)
opened.clear()
station()
w._sm_tick()
state("radio_over_channel")
strip = w._sm_strip
out["radio_strip"] = {"prev": strip.prev_btn.isHidden(), "next": strip.next_btn.isHidden(),
                      "words": list(strip._words), "name": strip.accessibleName(),
                      "station": side().station, "history": w.history.entries[0].get("name"),
                      "card": w._rap_playing_key() if hasattr(w, "_rap_playing_key") else ""}
keys = w.mpris_snapshot()
out["radio_keys"] = [keys["title"], keys["artist"], keys["live"], keys["can_next"], keys["can_prev"]]
w._sm_set_level(20)
level_state("radio_level")

# 16b. It drops: tried again, then given up.
from dopeiptv.ui import mw_side_music as msm
msm.STATION_WAITS = (0.01, 0.01)
n = len(side().plays)


def dropping(url, *a, **k):
    FakeSide.play(side_now, url, *a, **k)
    side_now.url_was, side_now._gone = url, True
    return True


side_now = side()
FakeSide.idle = property(lambda self: getattr(self, "_gone", False) or not self.url)
side_now._gone = True
side_now.play = dropping


def tried(times):       # until it was opened *times* more: a busy computer takes longer
    for _ in range(500):
        if len(side_now.plays) - n >= times:
            break
        QTest.qWait(10)
    QTest.qWait(40)                 # and no oftener than that


w._sm_ended()
tried(1)
out["radio_again"] = {"tried": len(side_now.plays) - n, "on": w._sm_on()}
w._sm_ended()
tried(2)
w._sm_ended()
QTest.qWait(40)
state("radio_given_up")
FakeSide.idle = property(lambda self: not self.url)

# 17. A channel over a station in the player: the station goes on beside it,
# and takes the player back once the channel is stopped.
fresh()
station()
state("radio_alone")
level_state("radio_alone_level")
w._start_playback("http://192.0.2.1/live/u/p/1.ts", "One", None, 1, "live", item=one)
state("channel_over_radio")
level_state("channel_over_radio_level")
opened.clear()
player.stop_btn.click()
QTest.qWait(50)
state("radio_back")
out["radio_back"]["kind"] = (w._last_playback or {}).get("kind")

# 17b. Begun in private viewing, which ends while it plays: private to its
# end, a channel over it and back in the player too.
from dopeiptv.core import privacy


def came_back():                        # what played beside has the player again
    for _ in range(500):
        if not w._sm_on() and player.current_url:
            return
        QTest.qWait(10)


def private_and_back(start, name, beside=lambda: None):
    fresh()
    w.history.entries = []              # what the steps above played
    privacy.set_private(True)
    start()
    privacy.set_private(False)
    w._start_playback("http://192.0.2.1/live/u/p/1.ts", "One", None, 1, "live", item=one)
    channel = privacy.playing_private()
    beside()
    player.stop_btn.click()
    came_back()
    lp = w._last_playback or {}
    out[name] = {"channel": channel, "kind": lp.get("kind"),
                 "private": privacy.playback_private(lp.get("kind"), lp.get("key")),
                 "history": [e["name"] for e in w.history.items() if e["name"] == "three"]}


private_and_back(lambda: music(2), "private_song")
private_and_back(station, "private_station")


def dropped():                          # the station drops and is opened again
    n = len(side().plays)
    FakeSide.idle = property(lambda self: True)
    w._sm_tries = 0
    w._sm_ended()
    for _ in range(500):
        if len(side().plays) > n:
            break
        QTest.qWait(10)
    FakeSide.idle = property(lambda self: not self.url)


private_and_back(station, "private_dropped", dropped)
fresh()
w._start_playback("http://192.0.2.1/live/u/p/1.ts", "One", None, 1, "live", item=one)
music(2)
player.stop_btn.click()
came_back()
out["open_song"] = [e["name"] for e in w.history.items() if e["name"] == "three"]
fresh()
w._start_playback("http://192.0.2.1/live/u/p/1.ts", "One", None, 1, "live", item=one)
station()

# 18. The sleep timer: everything goes quiet.
w._start_playback("http://192.0.2.1/live/u/p/1.ts", "One", None, 1, "live", item=one)
opened.clear()
player._on_sleep_elapsed()
QTest.qWait(50)
state("slept")

# 19. Asked: Cancel starts nothing, one starts the new one alone, both both;
# remembered only with an answer; no question of a start from elsewhere.
asked = []
answer = {"idx": None, "tick": False}


def choice(title, message, options, *a, **k):
    asked.append([title, [o[0] for o in options]])
    if answer["tick"]:
        k["session_check"][1]()
    return answer["idx"]


w._choice_dialog = choice
w.settings.setValue("sound_beside_video", "ask")
fresh()
w._start_playback("http://192.0.2.1/live/u/p/1.ts", "One", None, 1, "live", item=one)
opened.clear()
answer.update(idx=2, tick=True)
station()
state("ask_cancel")
out["ask_cancel"].update(asked=len(asked), kept=w.settings.value("sound_beside_video"))
answer.update(idx=1, tick=False)
station()
state("ask_one")
answer.update(idx=None)
opened.clear()
w._start_playback("http://192.0.2.1/live/u/p/1.ts", "One", None, 1, "live", item=one)
state("ask_closed")
answer.update(idx=0, tick=True)
w._start_playback("http://192.0.2.1/live/u/p/1.ts", "One", None, 1, "live", item=one)
state("ask_both")
out["ask_both"].update(asked=len(asked), kept=w.settings.value("sound_beside_video"),
                       old=w.settings.value("music_with_video"))
w.settings.setValue("sound_beside_video", "ask")
w._start_playback("http://192.0.2.1/live/u/p/2.ts", "Two", None, 2, "live", item=dict(one, stream_id=2))
out["zap_not_asked"] = len(asked)
fresh()
w._start_playback("http://192.0.2.1/live/u/p/1.ts", "One", None, 1, "live", item=one)
n = len(asked)
w._remote_asks = True
station()
state("remote_radio")
w._start_playback("http://192.0.2.1/live/u/p/1.ts", "One", None, 1, "live", item=one)
music(0)
w._remote_asks = False
state("remote_music")
out["remote_asked"] = len(asked) - n
w.settings.setValue("sound_beside_video", "both")

# 10. TV mode: one at a time - the music ends, the sound back.
w.enter_tv_mode()
state("tv_mode")
print("RESULT" + json.dumps(out), flush=True)
os._exit(0)
"""


@pytest.fixture(scope="module")
def seen(tmp_path_factory):
    pytest.importorskip("PyQt6.QtWidgets")
    home = tmp_path_factory.mktemp("side-music")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        env[var] = str(home / var.lower())
    out = subprocess.run([sys.executable, "-c", _CHILD],
                         cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    if out.stdout.startswith("SKIP"):
        pytest.skip(out.stdout.strip())
    line = next((ln for ln in out.stdout.splitlines() if ln.startswith("RESULT")), None)
    assert line, out.stdout[-2000:] + out.stderr[-4000:]
    return json.loads(line[6:])


def test_the_music_place_marks_the_song_beside_the_video(seen):
    assert seen["song_over_channel"]["marked"] == "one.mp3"
    assert seen["next"]["marked"] == "two.mp3"
    assert seen["video_over_song"]["marked"] == "two.mp3"
    assert seen["stopped"]["marked"] == ""


def test_the_mark_is_the_side_song_s_while_a_video_plays():
    """mw_music's mark: the song beside the video, by its path, in the list
    and the queue alike - as the player's song is marked."""
    from types import SimpleNamespace

    from dopeiptv.ui.mw_music import _MusicMixin

    class View:
        def __init__(self, cards):
            self.cards, self.marked = cards, "unset"

        def items(self):
            return self.cards

        def set_playing(self, key):
            self.marked = key

    song = SimpleNamespace(path="/music/two.mp3")
    other = SimpleNamespace(path="/music/one.mp3")
    page = SimpleNamespace(view=View([SimpleNamespace(key="s1", data=("song", other)),
                                      SimpleNamespace(key="s2", data=("song", song))]),
                           queue=View([]))
    fake = SimpleNamespace(
        _mu_page=page, _track_index=1,
        _last_playback={"url": "/films/film.mkv", "kind": "local", "item": {"name": "Film"}},
        player=SimpleNamespace(current_url="/films/film.mkv"),
        _sm_song_path=lambda: "/music/two.mp3")
    import dopeiptv.ui.mw_music as mm
    real = mm.sip.isdeleted
    mm.sip.isdeleted = lambda _o: False
    try:
        _MusicMixin._mu_mark_playing(fake)
    finally:
        mm.sip.isdeleted = real
    assert page.view.marked == "s2" and page.queue.marked == "q1"
    fake._sm_song_path = lambda: None          # the music over: the film is no song
    try:
        mm.sip.isdeleted = lambda _o: False
        _MusicMixin._mu_mark_playing(fake)
    finally:
        mm.sip.isdeleted = real
    assert page.view.marked is None


def test_the_strip_opens_the_song_in_music(seen):
    """The cover and words beside the video are one button: a click or
    Enter opens Music on the song playing there, by its row in the queue."""
    o = seen["open"]
    assert o["jumps"] == [["two.mp3", 1], ["two.mp3", 1]], o
    assert o["name"] == "Show the song in Music" and o["tip"] == o["name"]
    assert o["says"] == "two · Band" and o["tab_only"] and o["cursor"]
    m = seen["opened_music"]
    assert m["place"] == "music" and m["showing"] and m["section"] == "queue", m
    assert m["song"] == "two.mp3" and m["player"].endswith("/live/u/p/1.ts"), m


def test_opening_the_side_song_never_moves_the_player_s_queue_index():
    """mw_side_music's _sm_open: the song's own row in the window's queue,
    never the player's index (a local series may hold it)."""
    from types import SimpleNamespace

    from dopeiptv.ui.mw_side_music import _SideMusicMixin
    jumps = []
    fake = SimpleNamespace(
        _track_index=7, _track_queue=[{"_path": "/m/a.mp3"}, {"_path": "/m/b.mp3"}],
        _sm_station=lambda: False, _sm_song_path=lambda: "/m/b.mp3", _kids_never_places=lambda: set(),
        _mu_jump=lambda path, queue_at=None: jumps.append((path, queue_at)))
    fake._sm_queue_holding = lambda path, near=-1: _SideMusicMixin._sm_queue_holding(fake, path)
    _SideMusicMixin._sm_open(fake)
    assert jumps == [("/m/b.mp3", 1)] and fake._track_index == 7
    fake._sm_song_path = lambda: None
    _SideMusicMixin._sm_open(fake)
    fake._sm_song_path = lambda: "/m/b.mp3"
    fake._kids_never_places = lambda: {"music"}
    _SideMusicMixin._sm_open(fake)
    assert jumps == [("/m/b.mp3", 1)], "nothing with no song, nor for a kids profile"


def test_a_slow_logo_is_not_put_on_the_station_picked_after_it(monkeypatch):
    """Each station is the first of a queue of its own: the place in the
    queue cannot tell whose logo came."""
    from unittest.mock import MagicMock

    from dopeiptv.ui import mw_side_music
    monkeypatch.setattr(mw_side_music.sip, "isdeleted", lambda _w: False)
    strip, waiting = MagicMock(), {}

    class Window(mw_side_music._SideMusicMixin):
        _sm = MagicMock(made=True, url="http://radio")
        _sm_timer = MagicMock()
        _sm_strip = strip
        logos = MagicMock(get=lambda icon, got: waiting.__setitem__(icon, got))
        _sm_volume = _mpris_soon = lambda self: None
        _np_cached = lambda self, icon: None        # noqa: E731

        def _sm_build_strip(self):
            return strip

    win = Window()
    for icon in ("one.png", "two.png"):
        row = {"_kind": "radio", "name": icon, "stream_icon": icon}
        win._sm_queue, win._sm_index = [row], 0
        win._sm_show(row)
    strip.set_art.reset_mock()
    first, second = MagicMock(), MagicMock()
    for pm in (first, second):
        pm.isNull.return_value = False
    waiting["one.png"](first)
    strip.set_art.assert_not_called()
    waiting["two.png"](second)
    strip.set_art.assert_called_once_with(second)


def test_a_song_over_a_channel_plays_beside_it(seen):
    s = seen["song_over_channel"]
    assert s["opened"] == ["http://192.0.2.1/live/u/p/1.ts"]     # the player not touched
    assert s["side"] == [["one.mp3", 0.0]]
    assert s["on"] and s["muted"] and s["app_muted"] and s["strip"]
    assert s["queue"] == ["one.mp3", "two.mp3", "three.mp3"]


def test_the_strip_steps_and_pauses_the_music(seen):
    assert seen["next"]["side"][-1] == ["two.mp3", 0.0]
    assert seen["paused"] is True


def test_a_zap_keeps_the_music_and_the_channel_muted(seen):
    s = seen["zap_beside"]
    assert s["opened"] == ["http://192.0.2.1/live/u/p/2.ts"]
    assert s["on"] and s["muted"] and s["app_muted"]
    assert s["side"][-1] == ["two.mp3", 0.0]          # nothing started again


def test_the_sound_the_person_turned_on_stays_theirs(seen):
    assert seen["unmuted_by_person"]["on"] and not seen["unmuted_by_person"]["muted"]
    assert not seen["unmuted_by_person"]["app_muted"]
    s = seen["music_over"]
    assert not s["on"] and not s["strip"] and not s["muted"]


def test_a_video_over_a_song_takes_the_player_and_the_song_goes_on(seen):
    alone = seen["song_alone"]
    assert alone["opened"][-1].endswith("two.mp3") and not alone["on"]
    s = seen["video_over_song"]
    assert s["opened"][-1].endswith("film.mkv")
    assert s["side"] == [["two.mp3", 42.0]]           # from where it was
    assert s["on"] and s["muted"] and s["app_muted"] and s["strip"]
    assert s["local_playing"] is False                # the film never steps the music
    assert s["queue"] == ["one.mp3", "two.mp3", "three.mp3"]


def test_stop_ends_the_music_and_gives_the_sound_back(seen):
    s = seen["stopped"]
    assert not s["on"] and not s["strip"] and not s["muted"] and not s["app_muted"]


def test_a_station_is_one_at_a_time(seen):
    s = seen["station"]
    assert s["opened"][-1] == "http://192.0.2.9/stream.mp3"
    assert not s["on"] and not s["muted"]


def test_with_the_setting_off_a_song_replaces_the_video(seen):
    s = seen["setting_off"]
    assert s["opened"] and s["opened"][-1].endswith("three.mp3")
    assert not s["on"] and not s["muted"]


def test_the_media_keys_drive_what_is_heard(seen):
    assert seen["keys_snapshot"] == ["one", True, "side:"]
    assert seen["keys_next"] == "two.mp3"


def test_the_home_servers_music_plays_beside_a_channel(seen):
    """A song of the home server's music started from Music while a channel
    plays: beside it, from the relay on this computer - no second account
    connection -, the channel muted and the song marked; the server's pill
    stays off the channel. The relay is held while the song plays beside the
    channel and let go once it ends, the channel's sound back."""
    s = seen["server_song"]
    assert s["opened"] == []                                   # the player not touched
    assert s["side"] == [["t_aaaaaaaaaaaaaaaaaaaa.mp3", 0.0]]
    assert s["on"] and s["muted"] and s["app_muted"] and s["strip"]
    assert s["path"].startswith("srvmusic:") and s["path"].endswith("/t_aaaaaaaaaaaaaaaaaaaa.mp3")
    assert s["origin"] != "Home"
    held = seen["server_held"]
    assert held["relay"] and not held["closed"] and held["holds"] and all(held["holds"])
    gone = seen["server_let_go"]
    assert gone["last"] is False and gone["closed"] and not gone["relay"]
    assert not gone["muted"]


def test_stop_gives_the_player_back_to_the_music(seen):
    """The video stopped: the song beside it goes on in the player from where
    it was, at the strip's level, its strip gone, the player's sound on."""
    s = seen["back_after_stop"]
    assert s["opened"] and s["opened"][-1].endswith("two.mp3")
    assert s["start"] == 73.0 and s["kind"] == "local"
    assert not s["on"] and not s["strip"] and not s["strip_on"]
    assert not s["muted"] and not s["app_muted"]
    assert s["level"] == 35
    assert s["local_playing"] is True                 # the player's queue steps it again
    assert s["queue"] == ["one.mp3", "two.mp3", "three.mp3"]


def test_paused_beside_the_video_it_comes_back_paused(seen):
    trip = seen["round_trip"]
    assert trip["on"] and trip["side"][-1] == ["two.mp3", 42.0]
    s = seen["back_paused"]
    assert s["opened"] and s["opened"][-1].endswith("two.mp3")
    assert not s["on"] and s["toggles"] == 1


def test_waiting_for_the_home_server_keeps_the_music_beside(seen):
    assert seen["beside_again"]["on"]
    s = seen["waits_for_server"]
    assert s["opened"] == [] and s["on"] and s["strip"]


def test_a_stop_for_the_servers_channel_keeps_the_music_beside_it(seen):
    came = seen["held_channel_came"]
    assert came["on"] and came["opened"][-1].endswith("2.ts")
    waiting = seen["held_waiting"]
    assert waiting["opened"] == [] and waiting["on"]
    s = seen["held_nothing_came"]
    assert s["opened"] and s["opened"][-1].endswith(".mp3") and not s["on"]


def test_a_film_played_to_its_end_gives_the_player_back(seen):
    assert seen["film_over_song"]["on"]
    s = seen["back_after_end"]
    assert s["opened"] and s["opened"][-1].endswith(".mp3") and not s["on"]
    nxt = seen["next_came_after_end"]
    assert nxt["on"] and nxt["opened"][-1].endswith("1.ts")


def test_a_station_over_a_channel_plays_beside_it(seen):
    s = seen["radio_over_channel"]
    assert s["opened"] == [] and s["side"][-1] == ["s.mp3", 0.0]
    assert s["on"] and s["muted"] and s["app_muted"] and s["strip"]
    strip = seen["radio_strip"]
    assert strip["prev"] and strip["next"] and strip["station"]
    assert strip["words"][0] == "Station" and strip["name"] == "Radio beside the video"
    assert strip["history"] == "Station" and strip["card"] == "radio:st-9"
    assert seen["radio_keys"][2:] == [True, False, False]


def test_a_station_that_drops_is_tried_again_then_given_up(seen):
    assert seen["radio_again"] == {"tried": 1, "on": True}
    s = seen["radio_given_up"]
    assert not s["on"] and not s["muted"] and not s["strip"]


def test_a_channel_over_a_station_and_back(seen):
    assert seen["radio_alone"]["opened"] == ["http://192.0.2.9/s.mp3"]
    s = seen["channel_over_radio"]
    assert s["on"] and s["muted"] and s["opened"][-1].endswith("1.ts")
    back = seen["radio_back"]
    assert back["opened"] == ["http://192.0.2.9/s.mp3"] and back["kind"] == "radio"
    assert not back["on"] and not back["muted"] and not back["strip"]


def test_what_began_privately_comes_back_from_beside_a_video_private(seen):
    """The channel took the one private mark there is, and the song came back
    to the player as a playback of its own: named in History."""
    for name, kind in (("private_song", "local"), ("private_station", "radio"),
                       ("private_dropped", "radio")):
        got = seen[name]
        assert got["kind"] == kind and got["private"] and not got["history"], (name, got)
        assert not got["channel"], "the channel itself is not private"
    assert seen["open_song"] == ["three"], "one played openly is kept as ever"


def test_the_radio_never_moves_televisions_volume(seen):
    lev = seen["radio_level"]
    assert int(lev["radio"]) == 20 and lev["tv"] in (None, "100", 100)
    assert seen["radio_alone_level"]["player"] == 20      # the same level in the player
    assert seen["channel_over_radio_level"]["before_mute"] == 100


def test_the_sleep_timer_stops_what_plays_beside_too(seen):
    s = seen["slept"]
    assert s["opened"] == [] and not s["on"]


def test_the_question_and_its_answers(seen):
    s = seen["ask_cancel"]
    assert s["asked"] == 1 and s["opened"] == [] and not s["on"] and s["kept"] == "ask"
    one = seen["ask_one"]
    assert one["opened"] == ["http://192.0.2.9/s.mp3"] and not one["on"]
    closed = seen["ask_closed"]
    assert closed["opened"] == [] and not closed["on"]     # the station plays on
    both = seen["ask_both"]
    assert both["on"] and both["muted"] and both["opened"][-1].endswith("1.ts")
    assert both["asked"] == 4 and both["kept"] == "both" and both["old"] == "true"
    assert seen["zap_not_asked"] == 4                      # they play together already


def test_a_start_from_elsewhere_is_never_left_waiting(seen):
    assert seen["remote_asked"] == 0
    assert not seen["remote_radio"]["on"]                  # a station alone, as before
    assert seen["remote_music"]["on"]                      # music beside, as before


def test_the_choice_and_an_older_apps_switch():
    from dopeiptv.core import beside

    class S(dict):
        def value(self, k, d=None):
            return self.get(k, d)

        def setValue(self, k, v):  # noqa: N802
            self[k] = v
    s = S()
    assert beside.choice(s) == beside.ASK
    s["music_with_video"] = "false"
    assert beside.choice(s) == beside.ONE
    beside.store(s, beside.BOTH)
    assert beside.choice(s) == beside.BOTH and s["music_with_video"] == "true"
    s["sound_beside_video"] = "nonsense"
    assert beside.choice(s) == beside.ASK


def test_each_kind_of_sound_has_a_level_of_its_own():
    from dopeiptv.core import channel_volume as cv

    class S(dict):
        def value(self, k, d=None):
            return self.get(k, d)
    s = S(volume="60")
    assert [cv.general(s, k) for k in (cv.TV, cv.MUSIC, cv.STATIONS)] == [60, 60, 60]
    s["volume_radio"] = "25"
    assert cv.general(s, cv.STATIONS) == 25 and cv.general(s, cv.TV) == 60
    s["volume_music"] = "nan"
    assert cv.general(s, cv.MUSIC) in range(0, 101)


def test_tv_mode_is_one_at_a_time(seen):
    s = seen["tv_mode"]
    assert not s["on"] and not s["muted"]


def test_the_core_plays_for_real():
    """The sound-only core: a song from a point, its end said once it went
    idle, a song that cannot open said, and nothing held once closed."""
    out = subprocess.run([sys.executable, "-c", _CORE], cwd=ROOT, capture_output=True,
                         text=True, timeout=120, env=dict(os.environ, QT_QPA_PLATFORM="offscreen"))
    line = next((ln for ln in out.stdout.splitlines() if ln.startswith("RESULT")), None)
    if line is None and "SKIP" in out.stdout:
        pytest.skip(out.stdout.strip())
    assert line, out.stdout[-2000:] + out.stderr[-3000:]
    got = json.loads(line[6:])
    assert got["started"] and 0.9 <= got["first_pos"] < 2.5
    assert got["ended"] >= 1 and got["idle_after"] is True
    assert got["failed"] and got["closed"] is False


_CORE = r"""
import json, os, shutil, subprocess, sys, tempfile, time
from PyQt6.QtCore import QCoreApplication
app = QCoreApplication([])
ffmpeg = shutil.which("ffmpeg")
if not ffmpeg:
    print("SKIP: no ffmpeg here"); sys.exit(0)
folder = tempfile.mkdtemp()
song = os.path.join(folder, "a.wav")
subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                "-i", "sine=frequency=440:duration=2", song], check=True)
from dopeiptv.media import side_music


class Quiet(side_music.SideMusic):
    def _make(self):
        core = super()._make()
        if core is not None:
            core["ao"] = "null"
        return core


s = Quiet()
got = {"ended": 0, "failed": []}
s.ended.connect(lambda: got.__setitem__("ended", got["ended"] + 1))
s.failed.connect(lambda w: got["failed"].append(w))
got["started"] = s.play(song, start=1.0, volume=40)
if not got["started"]:
    print("SKIP: no core here"); sys.exit(0)
t0 = time.time()
got["first_pos"] = 0.0
while time.time() - t0 < 4:
    app.processEvents()
    time.sleep(0.05)
    if not got["first_pos"]:
        got["first_pos"] = s.position()
    if got["ended"]:
        break
got["idle_after"] = s.idle
s.play(os.path.join(folder, "missing.mp3"))
t0 = time.time()
while time.time() - t0 < 3 and not got["failed"]:
    app.processEvents()
    time.sleep(0.05)
s.close()
got["closed"] = s.made
print("RESULT" + json.dumps(got), flush=True)
"""


_STATION = r"""
import json, os, shutil, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from PyQt6.QtCore import QCoreApplication
app = QCoreApplication([])
ffmpeg = shutil.which("ffmpeg")
if not ffmpeg:
    print("SKIP: no ffmpeg here"); sys.exit(0)
# On the air: another six seconds each time it is asked. The same ones again
# are a file that has ended, to the player.
sounds = [subprocess.run([ffmpeg, "-loglevel", "error", "-f", "lavfi", "-i", f"sine=f={440 + 90 * n}:d=6",
                          "-ar", "48000", "-f", "adts", "-"], capture_output=True).stdout for n in range(6)]
asked = []


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        sound = sounds[len(asked) % len(sounds)]
        asked.append(self.headers.get("User-Agent"))
        self.send_response(200)
        self.send_header("Content-Type", "audio/aac")
        self.send_header("icy-metaint", "4000")
        self.end_headers()
        words = b"StreamTitle='Artist - Song';"
        words += bytes(-len(words) % 16)
        try:
            for i in range(0, len(sound), 4000):
                self.wfile.write(sound[i:i + 4000].ljust(4000, bytes(1)))
                self.wfile.write(bytes([len(words) // 16]) + words)
        except OSError:
            pass


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
srv.daemon_threads = True
threading.Thread(target=srv.serve_forever, daemon=True).start()
from dopeiptv.media import side_music


class Quiet(side_music.SideMusic):
    def _make(self):
        core = super()._make()
        if core is not None:
            core["ao"] = "null"
        return core


s = Quiet()
ends = []
s.ended.connect(lambda: ends.append("ended"))
s.failed.connect(ends.append)
got = {"started": s.play(f"http://127.0.0.1:{srv.server_port}/live.aac", volume=40, station=True)}
if not got["started"]:
    print("SKIP: no core here"); sys.exit(0)
got.update(title="", pos=0.0)
until = time.time() + 15
while time.time() < until and not ends and not (len(asked) > 2 and got["title"] and got["pos"] > 1):
    app.processEvents()
    time.sleep(0.05)
    got["title"] = got["title"] or s.icy_title()
    got["pos"] = max(got["pos"], s.position())
got.update(ends=ends[:1], asked=len(asked), agent=asked[0] if asked else "", first=s._core is not None)
core = s._core
got["refused"] = [s.play(u, station=True) for u in
                  ("file:///etc/hostname", "lavfi://sine", "av://lavfi:sine", "/etc/hostname")]
song = os.path.join(os.environ["TMPDIR"] if os.environ.get("TMPDIR") else "/tmp", "none.mp3")
s.play(song)                            # a song after a station: a core of its own
got["new_core"] = s._core is not core
s.close()
print("RESULT" + json.dumps(got), flush=True)
os._exit(0)
"""


def test_the_core_plays_a_station_for_real():
    """A radio server on this computer: heard, what it says is on read, asked
    for again when it goes quiet; only a network stream is opened as a station, and a song after
    it gets a core of its own - nothing of the station's way out left on it."""
    out = subprocess.run([sys.executable, "-c", _STATION], cwd=ROOT, capture_output=True,
                         text=True, timeout=60, env=dict(os.environ, QT_QPA_PLATFORM="offscreen"))
    if "SKIP" in out.stdout:
        pytest.skip(out.stdout.strip())
    line = next((ln for ln in out.stdout.splitlines() if ln.startswith("RESULT")), None)
    assert line, out.stdout[-2000:] + out.stderr[-3000:]
    got = json.loads(line[6:])
    assert got["started"] and got["pos"] > 1
    # The station went quiet: asked for again by the player, and no end while it is.
    assert got["ends"] == [] and got["asked"] > 1
    assert got["title"] == "Artist - Song" and got["agent"] == "dopeIPTV/1.0"
    assert got["refused"] == [False] * 4 and got["new_core"]
