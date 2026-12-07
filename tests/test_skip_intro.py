"""Skip intro: where a title's intro, recap and credits are - a media
server's marks (Jellyfin's chapters, Plex's Marker elements) read from what
loading the title brings anyway, or a file's chapters by their titles - read
as from outside; the pill over the picture only inside a marked stretch of a
title with a length, never live, never with the setting off; a click, Enter
on the picture or the remote's OK goes to the stretch's end; nothing is
skipped by itself; an ordinary play tells mpv nothing new (play_ops).
"""
from __future__ import annotations

import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from dopeiptv.core import chapters as ch
from dopeiptv.core import skip_marks as sm

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_a_chapters_whole_title_names_a_stretch():
    for title in ("Intro", "INTRO 2", "Opening Credits", "OP1", "Previously on", "Recap",
                  "End Credits", "Credits", "Outro", "ED"):
        assert sm.kind_of(title) is not None, title
    assert sm.kind_of("Intro") == sm.INTRO and sm.kind_of("Recap") == sm.RECAP
    assert sm.kind_of("End credits") == sm.CREDITS
    for title in ("The Opening Night", "Introducing Bob", "Ending", "Chapter 1", "", None, 5,
                  "credits roll over the city"):
        assert sm.kind_of(title) is None, title


def test_chapters_mark_their_stretch_up_to_the_next():
    chs = ch.parse([{"title": "Cold open", "time": 0}, {"title": "Intro", "time": 60},
                    {"title": "Story", "time": 150}, {"title": "Credits", "time": 2500}], 2640)
    got = sm.from_chapters(chs, 2640)
    assert got == [sm.Mark("intro", 60.0, 150.0), sm.Mark("credits", 2500.0, 2640.0)]
    # The last one's end is not known without a length: none for it.
    assert sm.from_chapters(chs, None) == [sm.Mark("intro", 60.0, 150.0)]
    # Too short, or most of the film: no stretch to skip.
    short = ch.parse([{"title": "Intro", "time": 0}, {"title": "x", "time": 2}], 100)
    assert sm.from_chapters(short, 100) == []
    long_ = ch.parse([{"title": "Opening", "time": 0}, {"title": "x", "time": 3000}], 5000)
    assert sm.from_chapters(long_, 5000) == []


def test_a_servers_marks_are_read_as_from_outside():
    jelly = [{"StartPositionTicks": 0, "Name": "Prologue"},
             {"StartPositionTicks": 30 * sm.TICKS, "Name": "Intro"},
             {"StartPositionTicks": 95 * sm.TICKS, "Name": "Part 1"},
             {"StartPositionTicks": "x", "Name": "Credits"}, "junk",
             {"StartPositionTicks": float("inf"), "Name": "Credits"}]
    assert sm.from_jellyfin(jelly, 1300) == [sm.Mark("intro", 30.0, 95.0)]
    plex = [{"type": "intro", "startTimeOffset": 12000, "endTimeOffset": 70500},
            {"type": "credits", "startTimeOffset": 1250000, "endTimeOffset": 1320000, "final": True},
            {"type": "commercial", "startTimeOffset": 0, "endTimeOffset": 60000},
            {"type": "intro", "startTimeOffset": None, "endTimeOffset": 9000}, [], "x"]
    assert sm.from_plex(plex, 1300) == [sm.Mark("intro", 12.0, 70.5),
                                        sm.Mark("credits", 1250.0, 1300.0)]
    assert sm.from_plex({"type": "intro", "startTimeOffset": 0, "endTimeOffset": 30000}) == [
        sm.Mark("intro", 0.0, 30.0)]
    for nothing in (None, "x", 5, {}, [{}]):
        assert sm.from_plex(nothing) == [] and sm.from_jellyfin(nothing) == []
    # As a row keeps them, and back: bounded and checked again.
    rows = sm.rows([sm.Mark("intro", 1.0, 30.0)] * 40)
    assert len(sm.clean(rows)) == sm.MARKS_MAX
    assert sm.clean([["nope", 0, 30], ["intro", True, 30], ["intro", 0, "x"], ["intro", 0]]) == []
    assert sm.clean([["intro", -5, 30]]) == [sm.Mark("intro", 0.0, 30.0)]


def test_where_the_picture_is_and_what_a_server_keeps_first():
    marks = [sm.Mark("intro", 30.0, 90.0), sm.Mark("credits", 1200.0, 1300.0)]
    assert sm.at(marks, 29.6) == marks[0]          # a hair early: a seek lands so
    assert sm.at(marks, 60) == marks[0]
    assert sm.at(marks, 89.0) is None              # its last moments: never flashes up
    assert sm.at(marks, 100) is None and sm.at(marks, "x") is None and sm.at([], 5) is None
    file_marks = [sm.Mark("intro", 32.0, 88.0), sm.Mark("recap", 0.0, 25.0)]
    assert sm.merged(marks, file_marks) == [sm.Mark("recap", 0.0, 25.0)] + marks


def test_jellyfin_brings_them_on_the_requests_that_load_the_title():
    from dopeiptv.providers import jellyfin
    c = jellyfin.JellyfinClient("http://192.168.1.5:8096", "tok", "u1")
    asked = []

    def fake_json(path, params=None, timeout=None, method="GET", body=None):
        asked.append((path, dict(params or {})))
        return {"Items": [{"Id": "e" * 32, "Name": "Pilot", "RunTimeTicks": 2600 * sm.TICKS,
                           "Chapters": [{"StartPositionTicks": 60 * sm.TICKS, "Name": "Intro"},
                                        {"StartPositionTicks": 140 * sm.TICKS, "Name": "Act 1"}]}]}
    c.json = fake_json
    eps = c._episodes_of("s" * 32)
    assert asked and "Chapters" in asked[0][1]["Fields"]
    assert eps[0]["skip"] == [["intro", 60.0, 140.0]]
    row = c._episode_row(eps[0])
    assert c.marks_of("episode", row["id"]) == [["intro", 60.0, 140.0]]
    assert c.marks_of("episode", "nope") == [] and c.marks_of("live", 1) == []
    # No chapters asked of the episode list's neighbours: the resume list.
    assert "Chapters" not in jellyfin.EPISODE_FIELDS


def test_plex_asks_no_list_for_them():
    from dopeiptv.providers import plex
    c = plex.PlexClient("http://192.168.1.6:32400", "tok")
    asked = []

    def fake_metadata(path, params):
        asked.append((path, dict(params)))
        return [{"ratingKey": "77", "title": "Pilot", "duration": 1800000,
                 "Marker": [{"type": "intro", "startTimeOffset": 5000, "endTimeOffset": 65000}],
                 "Media": [{"Part": [{"key": "/library/parts/9/file.mkv"}]}]}]
    c._metadata = fake_metadata
    eps = c._episodes_of("12")
    assert "includeMarkers" not in asked[0][1]       # asked of the item as it plays
    assert eps[0]["skip"] == [["intro", 5.0, 65.0]]  # an answer that brings them is read
    film = c._film({"ratingKey": "5", "title": "F", "duration": 6000000,
                    "Marker": [{"type": "credits", "startTimeOffset": 5800000,
                                "endTimeOffset": 6000000}]}, "1")
    assert film["skip"] == [["credits", 5800.0, 6000.0]]
    assert "skip" not in c._film({"ratingKey": "6", "title": "G"}, "1")


class _Http(Exception):
    pass


def test_jellyfin_is_asked_for_its_segments_once_as_a_title_starts():
    from dopeiptv.core._lazy_requests import requests
    from dopeiptv.providers import jellyfin
    c = jellyfin.JellyfinClient("http://192.168.1.5:8096", "tok", "u1")
    asked = []
    answer = {"Items": [{"Type": "Intro", "StartTicks": 40 * sm.TICKS, "EndTicks": 100 * sm.TICKS},
                        {"Type": "Outro", "StartTicks": 2500 * sm.TICKS, "EndTicks": 2600 * sm.TICKS},
                        {"Type": "Commercial", "StartTicks": 0, "EndTicks": 30 * sm.TICKS},
                        {"Type": "Recap", "StartTicks": "x"}, "junk"]}

    def fake_json(path, params=None, timeout=None, method="GET", body=None):
        asked.append(path)
        if path.startswith("/MediaSegments/"):
            return answer
        return {"Items": [{"Id": "e" * 32, "Name": "Pilot", "RunTimeTicks": 2600 * sm.TICKS,
                           "Chapters": [{"StartPositionTicks": 0, "Name": "Recap"},
                                        {"StartPositionTicks": 30 * sm.TICKS, "Name": "Act"}]}]}
    c.json = fake_json
    row = c._episode_row(c._episodes_of("s" * 32)[0])
    asked.clear()
    got = c.fetch_marks("episode", row["id"])
    assert asked == ["/MediaSegments/" + "e" * 32]
    assert got == [["recap", 0.0, 30.0], ["intro", 40.0, 100.0], ["credits", 2500.0, 2600.0]]
    assert c.marks_of("episode", row["id"]) == got
    assert c.fetch_marks("episode", row["id"]) == got and len(asked) == 1     # once a title
    assert c.fetch_marks("episode", 999) == [] and c.fetch_marks("live", row["id"]) == []

    # An older server (or Emby): a 404, none, and never asked again.
    c2 = jellyfin.JellyfinClient("http://192.168.1.5:8096", "tok", "u1")
    calls = []

    def missing(path, params=None, timeout=None, method="GET", body=None):
        calls.append(path)
        if path.startswith("/MediaSegments/"):
            err = requests.HTTPError("404")
            err.response = SimpleNamespace(status_code=404)
            raise err
        return {"Items": [{"Id": i * 32, "Name": "E", "RunTimeTicks": 0} for i in "ab"]}
    c2.json = missing
    eps = [c2._episode_row(e) for e in c2._episodes_of("s" * 32)]
    calls.clear()
    assert c2.fetch_marks("episode", eps[0]["id"]) == []
    assert c2.fetch_marks("episode", eps[1]["id"]) == []
    assert calls == ["/MediaSegments/" + "a" * 32]


def test_plex_is_asked_for_the_items_markers_once_as_it_starts():
    from dopeiptv.providers import plex
    c = plex.PlexClient("http://192.168.1.6:32400", "tok")
    asked = []

    def fake_mc(path, params=None, timeout=None, method="GET"):
        asked.append((path, dict(params or {})))
        return {"Metadata": [{"ratingKey": "5", "Marker": [
            {"type": "intro", "startTimeOffset": 0, "endTimeOffset": 50000},
            {"type": "credits", "startTimeOffset": 5800000, "endTimeOffset": 6000000}]}]}
    c.mc = fake_mc
    c._take_media({"movies": [{"key": "5", "title": "F", "category": "1", "url": "http://x/f.mkv",
                               "secs": 6000}], "series": [], "movie_libraries": [("1", "Films")],
                   "series_libraries": [], "resume": []})
    sid = c._movies[0]["stream_id"]                  # the list as loaded, nothing asked
    got = c.fetch_marks("movie", sid)
    assert asked == [("/library/metadata/5", {"includeMarkers": "1"})]
    assert got == [["intro", 0.0, 50.0], ["credits", 5800.0, 6000.0]]
    c.fetch_marks("movie", sid)
    assert len(asked) == 1


def test_the_window_hands_a_servers_marks_to_the_player():
    from dopeiptv.ui.mw_play_extras import _PlayExtrasMixin
    got = []
    client = SimpleNamespace(marks_of=lambda kind, key: [["intro", 10, 40]] if kind == "movie" else [])
    w = SimpleNamespace(player=SimpleNamespace(set_skip_marks=got.append), client=client)
    run = _PlayExtrasMixin._player_extras.__get__(w)
    run("http://x/1.mkv", 1, "movie", {})
    run("http://x/live.ts", 2, "live", {})
    assert got == [[["intro", 10, 40]]]
    # A source with no marks, a client that fails: nothing, never an error.
    w.client = SimpleNamespace(marks_of=lambda *a: 1 / 0)
    run("http://x/1.mkv", 1, "movie", {})
    w.client = object()
    run("http://x/1.mkv", 1, "movie", {})
    assert got == [[["intro", 10, 40]]]


def test_the_server_is_asked_as_it_starts_never_for_a_private_playback(monkeypatch):
    from dopeiptv.core import privacy
    from dopeiptv.ui import mw_play_extras as mpe
    monkeypatch.setattr(mpe, "run_async", lambda pool, fn, done, fail=None: done(fn()))
    got, asked = [], []
    client = SimpleNamespace(marks_of=lambda kind, key: [],
                             fetch_marks=lambda kind, key: asked.append((kind, key))
                             or [["intro", 5, 50]])
    p = SimpleNamespace(set_skip_marks=got.append, current_url="http://x/1.mkv")
    w = SimpleNamespace(player=p, client=client, pool=None)
    for name in ("_player_extras", "_extras_marks_in", "_extras_marks_failed"):
        setattr(w, name, getattr(mpe._PlayExtrasMixin, name).__get__(w))
    w._player_extras("http://x/1.mkv", 1, "movie", {})
    assert asked == [("movie", 1)] and got == [[["intro", 5, 50]]]
    w._player_extras("http://x/live.ts", 2, "live", {})          # never for live TV
    assert asked == [("movie", 1)]
    # Another stream by the time it came: not handed over.
    p.current_url = "http://x/other.mkv"
    w._player_extras("http://x/1.mkv", 1, "movie", {})
    assert len(got) == 1
    # Private: nothing asked at all.
    monkeypatch.setattr(privacy, "playback_private", lambda kind, key: True)
    p.current_url = "http://x/1.mkv"
    w._player_extras("http://x/1.mkv", 1, "movie", {})
    assert len(asked) == 2 and len(got) == 1


def test_the_remotes_ok_takes_it_over_the_picture():
    from dopeiptv.ui.mw_tv import _TvMixin
    taken = []
    shown = {"pill": True}
    said = []

    def reveal():
        shown["pill"] = True
        said.append("pill back")
    p = SimpleNamespace(skip_offered=lambda: shown["pill"], skip_reveal=reveal,
                        skip_take=lambda: taken.append(1) or True)
    w = SimpleNamespace(player=p, _last_playback={"kind": "movie"}, _chan_buffer="",
                        _tv_info=None, _tv_held=False,
                        _tv_show_info=lambda: said.append("info"))
    ok = _TvMixin._tv_watch_action.__get__(w)
    ok("ok")
    assert taken == [1] and said == []
    # The pill faded: OK shows the info bar as it always did and brings the
    # pill back - nothing skipped; the next OK skips. (The phone remote's OK
    # comes this same way: tv_command -> _tv_input -> _tv_watch_action.)
    shown["pill"] = False
    ok("ok")
    assert taken == [1] and said == ["pill back", "info"]
    ok("ok")
    assert taken == [1, 1] and said == ["pill back", "info"]


_CHILD = r"""
import os, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QEvent, QSettings, Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])
s = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
from dopeiptv.i18n import tr
from dopeiptv.media.embedded import EmbeddedPlayer

CHAPS = []


class Core(dict):
    def __init__(self):
        super().__init__()
        for k, v in (("pause", False), ("duration", 1500.0), ("playback_time", 0.0),
                     ("cmds", [])):
            object.__setattr__(self, k, v)
    @property
    def chapter_list(self):
        return CHAPS
    def __getattr__(self, name):
        return None
    def command(self, *a):
        self.cmds.append(a)
    def play(self, url):
        pass


p = EmbeddedPlayer(settings=s)
p.resize(800, 450)
core = Core()
p.video.mpv = core


def at(t):
    object.__setattr__(core, "playback_time", t)
    p._poll_position()


assert p.play("http://h/movie/1.mkv", "One", buffer_key="movie:1")
p.set_seek_mode("vod")
p.set_skip_marks([["intro", 30, 90], ["credits", 1400, 1500]])
at(10)
assert p.skip_btn.isHidden() and not p.skip_offered()
at(40)
assert not p.skip_btn.isHidden() and p.skip_btn.text() == tr("skip_intro")
assert p.skip_btn.accessibleName() == tr("skip_intro")
# Enter on the picture: to the stretch's end, and the pill gone.
core.cmds.clear()
QApplication.sendEvent(p.video, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return,
                                          Qt.KeyboardModifier.NoModifier))
assert core.cmds == [("seek", 90.0, "absolute")], core.cmds
assert p.skip_btn.isHidden() and not p.skip_offered()
# mpv takes the seek a moment later: the poll still reads the old place, and
# the pill stays away - one press is enough.
at(40)
at(41)
assert p.skip_btn.isHidden() and not p.skip_offered()
# Past it: nothing, and Enter on the picture is Enter again.
at(95)
assert p.skip_btn.isHidden()
core.cmds.clear()
ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier)
QApplication.sendEvent(p.video, ev)
assert core.cmds == []
# The credits, by a click.
at(1420)
assert p.skip_btn.text() == tr("skip_credits")
core.cmds.clear()
p.skip_btn.click()
assert core.cmds == [("seek", 1500.0, "absolute")]
# ... and the "Next episode" card offers more than the credits do.
p.set_next_available(True)
at(1430)
assert not p.nextup_btn.isHidden() and p.skip_btn.isHidden()
p.set_next_available(False)
# It fades, and a move over the picture brings it back while it lasts.
at(40)
p._skip_fade.timeout.emit()
# Faded: Enter and OK skip nothing, they bring it back (skip_reveal) - and
# skip once it is on screen again.
assert p.skip_btn.isHidden() and not p.skip_offered()
assert p.skip_reveal() and not p.skip_btn.isHidden() and p.skip_offered()
assert not p.skip_reveal()                       # on screen: nothing to bring back
p._skip_fade.timeout.emit()
assert p.skip_btn.isHidden() and not p.skip_offered()
p._pointer_over_picture()
assert not p.skip_btn.isHidden() and p.skip_offered()
# Enter on the picture with the pill faded: no seek, the pill back; again: skipped.
p._skip_fade.timeout.emit()
n = len(core.cmds)
enter = lambda: QApplication.sendEvent(p.video, QKeyEvent(          # noqa: E731
    QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier))
enter()
assert len(core.cmds) == n and not p.skip_btn.isHidden()
enter()
assert core.cmds[n:] == [("seek", 90.0, "absolute")]
at(40)
# Never on live TV.
p.set_seek_mode("live")
at(40)
assert p.skip_btn.isHidden() and not p.skip_offered()
p.set_seek_mode("vod")
# The setting off: no pill at all.
s.setValue("skip_intro_show", "false")
at(41)
assert p.skip_btn.isHidden()
s.setValue("skip_intro_show", "true")
# A new title forgets the last one's marks; a file's own chapters mark it.
CHAPS[:] = [{"title": "Recap", "time": 0.0}, {"title": "Story", "time": 45.0}]
assert p.play("http://h/movie/2.mkv", "Two", buffer_key="movie:2")
p.set_seek_mode("vod")
at(20)
assert p.skip_btn.text() == tr("skip_recap") and not p.skip_btn.isHidden()
at(50)
assert p.skip_btn.isHidden()
# A recap skipped into an intro: nothing while the seek is on its way, the
# intro offered once it has landed.
p.set_skip_marks([["recap", 0, 30], ["intro", 30, 90]])
at(10)
assert p.skip_btn.text() == tr("skip_recap") and not p.skip_btn.isHidden()
core.cmds.clear()
p.skip_btn.click()
assert core.cmds == [("seek", 30.0, "absolute")]
at(10)
assert p.skip_btn.isHidden()
at(30)
assert not p.skip_btn.isHidden() and p.skip_btn.text() == tr("skip_intro")
# A seek that never lands (a slow server): the stretch offered again after
# SETTLE_S, never held back for good.
p.skip_btn.click()
at(40)
assert p.skip_btn.isHidden()
import dopeiptv.media.skip_intro as _si
_now = _si.time.monotonic
_si.time.monotonic = lambda: _now() + _si.SETTLE_S + 1
at(40)
assert not p.skip_btn.isHidden() and p.skip_btn.text() == tr("skip_intro")
_si.time.monotonic = _now
# Landed past it, a seek back into it offers it at once.
p.skip_btn.click()
at(95)
at(40)
assert not p.skip_btn.isHidden()
p.stop()
assert p.skip_btn.isHidden() and p._skip_source == []
print("SKIP_OK", flush=True)
"""


def test_the_player_offers_it_only_inside_a_marked_stretch():
    pytest.importorskip("PyQt6.QtWidgets")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                         capture_output=True, text=True, timeout=180)
    assert "SKIP_OK" in out.stdout, out.stdout + out.stderr[-3000:]
