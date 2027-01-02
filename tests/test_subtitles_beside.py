"""A video of this computer's has the subtitle files beside it among its
tracks (#95), and Load subtitle file opens in the video's own folder."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

import pytest

from dopeiptv.core import subtitle_files
from dopeiptv.media import beside
from tests.own_player import CLIP, needs_player, playing_core, until

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRT = "1\n00:00:00,000 --> 00:00:03,000\nHello\n"


def _film(tmp_path, *subs, name="Taxing Love (2018) - Bluray-1080p - x264 AAC"):
    film = tmp_path / f"{name}.ts"
    shutil.copy(CLIP, film)
    for s in subs:
        (tmp_path / f"{name}{s}").write_text(SRT)
    return str(film)


def _looked(b):
    assert b._looked.wait(5)
    return b


def test_the_files_are_named_by_their_language_or_their_name(tmp_path):
    film = _film(tmp_path, ".srt", ".en.sdh.srt", ".th.ssa")
    (tmp_path / "Other film.srt").write_text(SRT)
    (tmp_path / "Taxing Love (2018) - Bluray-1080p - x264 AAC.sv.srt").write_text("<html>")
    (tmp_path / "Taxing Love (2018) - Bluray-1080p - x264 AAC.th.ssa").write_text(
        "[Events]\nDialogue: 0,0:00:00.00,0:00:02.00,D,,0,0,0,,Hi\n")
    got = {(f.lang, f.title, f.plain) for f in _looked(beside.for_play(film, []))._files}
    assert got == {("", os.path.basename(film)[:-3] + ".srt", True),
                   ("en", "English SDH", False), ("th", "Thai", False)}


def test_one_the_title_came_with_is_not_added_twice(tmp_path):
    film = _film(tmp_path, ".srt", ".sv.srt")
    have = film[:-3] + ".srt"
    assert [f.lang for f in _looked(beside.for_play(film, [have]))._files] == ["sv"]


def test_only_a_video_file_here_is_looked_beside(tmp_path):
    for url in ("", "http://x.example/a.mkv", "file:///a/b.mkv", "b.mkv", str(tmp_path / "a.mp3")):
        assert beside.for_play(url, []) is None


def test_a_player_between_two_files_is_asked_again(tmp_path):
    b = _looked(beside.for_play(_film(tmp_path, ".srt"), []))

    class M:
        track_list = [{"id": 1, "type": "video"}]
        asked: list = []

        def command(self, *a):
            self.asked.append(a)
            if len(self.asked) == 1:
                raise RuntimeError("nothing plays")
    m = M()
    b.poll(m)
    assert b._added is None and b.awaited([])
    b.poll(m)
    b.poll(m)
    assert len(m.asked) == 2 and m.asked[1][0::2][:2] == ("sub-add", "cached")
    there = [{"id": 4, "external-filename": b._files[0].path}]
    assert b.awaited([]) and not b.awaited(there)
    assert b.best(there) is there[0] and b.best([{"id": 1}]) is None


@needs_player
def test_the_player_lists_them_and_picks_none_by_itself(tmp_path):
    film = _film(tmp_path, ".srt", ".sv.srt")
    core = playing_core()
    try:
        core["sub-visibility"] = True
        core["sid"] = "auto"
        core.play(film)
        assert until(lambda: core.track_list)
        b = _looked(beside.for_play(film, []))
        b.poll(core)

        def subs():
            return [t for t in core.track_list if t["type"] == "sub"]
        assert until(lambda: len(subs()) == 2)
        assert not b.awaited(subs())
        assert all(t["external"] for t in subs())
        assert b.best(subs())["external-filename"].endswith("AAC.srt")
        core["sid"] = b.best(subs())["id"]
        assert until(lambda: b.best(subs())["selected"])
    finally:
        core.terminate()


@pytest.mark.parametrize("name, lang", [
    ("A Film.Thai.ssa", "th"), ("A Film (Director Cut).thai.forced.ass", "th"),
    ("Film (2004) - English.srt", "en"), ("Film_Svenska.srt", "sv"),
    ("English.srt", ""), ("A Film (2004).srt", ""), ("The Thai Cave.srt", ""), ("A Film.th.srt", "")])
def test_a_language_spelled_out_last_in_a_file_s_name(name, lang):
    assert subtitle_files.spelled_out("/films/" + name) == lang


@needs_player
def test_a_picked_file_has_the_language_its_name_says(tmp_path):
    film = _film(tmp_path)
    core = playing_core()
    try:
        core.play(film)
        assert until(lambda: core.track_list)
        for n, (name, lang) in enumerate((("Other.Thai.srt", "th"), ("Other.de.srt", "de"), ("Other.srt", "")), 1):
            (tmp_path / name).write_text("1\n00:00:00,000 --> 00:00:09,000\nWords\n", encoding="utf-8")
            core.command("sub-add", str(tmp_path / name), "select", "", "")

            def subs():
                return [t for t in core.track_list if t["type"] == "sub"]
            assert until(lambda n=n: len(subs()) == n)
            assert (subs()[-1].get("lang") or "") == lang
    finally:
        core.terminate()


def _folder(tmp_path, *names):
    for n in names:
        (tmp_path / n).write_text(SRT)


def _akin(tmp_path, video):
    return [(os.path.basename(f.path), f.words.lang) for f in subtitle_files.akin(str(tmp_path / video))]


def test_one_of_the_same_film_named_otherwise(tmp_path):
    """The folder of #95."""
    short, cut = "A Moment to Remember (2004).mkv", \
        "A.Moment.to.Remember.2004.Director's.Cut.1080p.BluRay.DTS.x264-DON.mkv"
    _folder(tmp_path, short, cut, "A Moment to Remember (2004).en.srt",
            "A Moment to Remember (Director Cut).Thai.ssa", "A Moment to Remember.Thai.ssa",
            "A Moment to Remember-Thai.zip", "A Moment.srt", "A Moment to Remember 2.srt",
            "A Moment to Remember (1999).srt", "Another Film.Thai.srt")
    thai = [("A Moment to Remember (Director Cut).Thai.ssa", "th"), ("A Moment to Remember.Thai.ssa", "th")]
    assert _akin(tmp_path, short) == _akin(tmp_path, cut) == thai
    assert [f.words.lang for f in subtitle_files.beside(str(tmp_path / short))] == ["en"]


def test_no_episode_and_no_other_film_s(tmp_path):
    _folder(tmp_path, "Show S01E01.mkv", "Show.S01E02.srt", "Show.srt", "Show 01.mkv", "Show 02.srt",
            "Let.It.Be.1970.mkv", "Let.It.Be.srt", "Let It.srt", "2012 (2009).mkv", "2012.sv.srt",
            "1080p.mkv", "x.srt")
    assert _akin(tmp_path, "Show S01E01.mkv") == [] == _akin(tmp_path, "Show 01.mkv")
    assert _akin(tmp_path, "Let.It.Be.1970.mkv") == [("Let.It.Be.srt", "")]
    assert _akin(tmp_path, "2012 (2009).mkv") == [("2012.sv.srt", "sv")]
    assert _akin(tmp_path, "1080p.mkv") == [] == _akin(tmp_path, "not there.mkv")


def test_it_is_listed_last_by_its_name_and_never_picked_by_the_app(tmp_path):
    film = _film(tmp_path, ".en.srt")
    (tmp_path / "Taxing Love.Thai.srt").write_text(SRT)
    b = _looked(beside.for_play(film, []))
    assert [(f.title, f.lang, f.akin) for f in b._files] == [
        ("English", "en", False), ("Taxing Love.Thai.srt", "th", True)]
    b._added = b._files
    subs = [{"id": i, "external-filename": f.path} for i, f in enumerate(b._files)]
    assert b.choosable(subs) == subs[:1]


_CHILD = r"""
import os, sys, time
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication
from dopeiptv.media.embedded import EmbeddedPlayer
from dopeiptv.ui import file_pick
film, mode = sys.argv[1:3]
app = QApplication([])
s = QSettings(os.path.join(os.path.dirname(film), "s.ini"), QSettings.Format.IniFormat)
s.setValue("sub_mode", mode)
p = EmbeddedPlayer(settings=s)
class M(dict):
    pause = False
    track_list = []
    duration = playback_time = None
    def command(self, *a):
        if a[0] == "sub-add":
            self.track_list = self.track_list + [{"id": len(self.track_list), "type": "sub",
                "external": True, "external-filename": a[1], "title": a[3], "lang": a[4], "selected": False}]
    def play(self, url):
        self.track_list = [{"id": 1, "type": "video"}]
    def __getattr__(self, n):
        return None
m = p.video.mpv = M()
assert p.play(film, "Film")
end = time.monotonic() + 5
while (p._beside._added is None or p._sub_rule) and time.monotonic() < end:
    p._poll_position()
    time.sleep(0.02)
print("SUBS", len(m.track_list) - 1, "SHOWN", m.get("sub-visibility"), "SID", m.get("sid"))
asked = []
file_pick.open_file = lambda parent, title, start="", filters="", details=True: asked.append(start) or ""
p._load_subtitle_file()
assert asked == [os.path.dirname(film)], asked
file_pick.open_file = lambda *a, **k: asked.append(a[2]) or os.path.join(os.path.dirname(film), "no.srt")
p.current_url = "http://x.example/a.mkv"
p._load_subtitle_file()
p._load_subtitle_file()
assert asked[1:] == [os.path.expanduser("~"), os.path.dirname(film)], asked
print("FOLDER_OK")
p.current_url = film
first = p._beside
assert p.play(film, "Film") and first._over and not p._beside._over
second = p._beside
p.stop()
assert second._over and p._beside is None
print("OVER_OK")
"""


@pytest.mark.parametrize("mode, shown", [("auto", True), ("off", False)])
def test_the_window_s_player_shows_it_as_the_setting_says(tmp_path, mode, shown):
    film = _film(tmp_path, ".srt")
    r = subprocess.run([sys.executable, "-c", _CHILD, film, mode], capture_output=True, text=True,
                       cwd=ROOT, timeout=120, env=dict(os.environ, QT_QPA_PLATFORM="offscreen"))
    assert f"SUBS 1 SHOWN {shown}" in r.stdout and "FOLDER_OK" in r.stdout and "OVER_OK" in r.stdout, r.stdout + r.stderr[-2500:]


def test_the_window_s_player_shows_none_named_otherwise(tmp_path):
    film = _film(tmp_path)
    (tmp_path / "Taxing Love.Thai.srt").write_text(SRT)
    r = subprocess.run([sys.executable, "-c", _CHILD, film, "auto"], capture_output=True, text=True,
                       cwd=ROOT, timeout=120, env=dict(os.environ, QT_QPA_PLATFORM="offscreen"))
    assert "SUBS 1 SHOWN" in r.stdout and "SUBS 1 SHOWN True" not in r.stdout, r.stdout + r.stderr[-2500:]


def test_the_home_server_and_the_player_go_by_the_same_rules():
    from dopeiptv.services import server_subtitles
    assert server_subtitles.beside is subtitle_files.beside


@pytest.fixture
def slow_folder(tmp_path, monkeypatch):
    """A film with a subtitle that needs a copy in the cache, in a folder that
    answers only once it is let go: (film, the cache, what was logged, go)."""
    import logging
    import threading

    from dopeiptv.core import app_folders, privacy
    from dopeiptv.core.log import log
    film = _film(tmp_path, name="The Bridge")
    (tmp_path / "The Bridge.sv.srt").write_text(
        "1\n00:00:01,000 --> 00:00:02,000\n\u202bHej.\u202c\n", encoding="utf-8")
    cache = tmp_path / "cache"
    monkeypatch.setattr(app_folders, "cache", lambda: str(cache))
    go, real, said = threading.Event(), subtitle_files.beside, []
    monkeypatch.setattr(subtitle_files, "beside", lambda video: go.wait(5) and real(video))

    class Catch(logging.Handler):
        def emit(self, record):
            said.append(record.getMessage())
    h, level = Catch(), log.level
    log.setLevel(logging.DEBUG)
    log.addHandler(h)
    yield film, cache, said, go
    go.set()
    log.removeHandler(h)
    log.setLevel(level)
    privacy.set_private(False)
    privacy.playback_stopped()


def test_a_late_look_says_nothing_of_a_film_that_was_private(slow_folder):
    from dopeiptv.core import privacy
    film, cache, said, go = slow_folder
    privacy.set_private(True)
    privacy.playback_started("movie", 7)
    b = beside.for_play(film, [])
    privacy.set_private(False)
    privacy.playback_stopped()
    go.set()
    assert [f.path for f in _looked(b)._files] == [film[:-3] + ".sv.srt"]
    assert not cache.exists() and not [s for s in said if "Bridge" in s]


def test_a_look_whose_play_is_over_writes_and_says_nothing(slow_folder):
    film, cache, said, go = slow_folder
    b = beside.for_play(film, [])
    b.over()
    go.set()
    assert not _looked(b)._files and not cache.exists() and not said
    b.poll(None)                # and adds nothing to what plays instead


def test_a_film_that_is_not_private_has_its_copy(slow_folder):
    film, cache, said, go = slow_folder
    go.set()
    (f,) = _looked(beside.for_play(film, []))._files
    assert f.path.startswith(str(cache)) and [s for s in said if "The Bridge.sv.srt" in s]


def _names(tmp_path, video):
    return [os.path.basename(f.path) for f in subtitle_files.beside(str(tmp_path / video))]


def test_a_subtitle_is_the_video_s_whose_name_fits_it_best(tmp_path):
    _folder(tmp_path, "Film.mkv", "FILM.2.MP4", "Film.20.mkv", "Film.srt", "Film.sv.srt", "Film.en.forced.srt",
            "Film.2.srt", "film.2.SV.srt", "Film.20.sv.srt", "Film.3.srt")
    (tmp_path / "Subs").mkdir()
    for n in ("Film", "Film.2"):
        (tmp_path / "Subs" / n).mkdir()
        (tmp_path / "Subs" / n / "2_English.srt").write_text(SRT)
    # "Film.3.srt" is no other video's here, and is Film's as ever.
    assert _names(tmp_path, "Film.mkv") == [
        "Film.3.srt", "Film.en.forced.srt", "Film.srt", "Film.sv.srt", "2_English.srt"]
    assert _names(tmp_path, "FILM.2.MP4") == ["Film.2.srt", "film.2.SV.srt", "2_English.srt"]
    assert _names(tmp_path, "Film.20.mkv") == ["Film.20.sv.srt"]
    found = {f.path for v in ("Film.mkv", "FILM.2.MP4") for f in subtitle_files.beside(str(tmp_path / v))
             if "2_English" in f.path}
    assert found == {str(tmp_path / "Subs" / n / "2_English.srt") for n in ("Film", "Film.2")}
    assert _akin(tmp_path, "Film.mkv") == [], "nor by the other way, as one named otherwise"


def test_a_film_alone_has_every_file_that_begins_with_its_name(tmp_path):
    _folder(tmp_path, "Film.mkv", "Film.2.srt", "Film.sv.srt", "Film.en.forced.srt", "Film.srt")
    (tmp_path / "Subs").mkdir()
    (tmp_path / "Subs" / "Film.2.srt").write_text(SRT)
    assert _names(tmp_path, "Film.mkv") == [
        "Film.2.srt", "Film.en.forced.srt", "Film.srt", "Film.sv.srt", "Film.2.srt"]


def test_the_same_film_in_two_files_shares_its_subtitles(tmp_path):
    _folder(tmp_path, "Film.mkv", "Film.mp4", "Film.sv.srt")
    assert _names(tmp_path, "Film.mkv") == _names(tmp_path, "Film.mp4") == ["Film.sv.srt"]


class _Core(dict):
    track_list: list = []

    def command(self, *a):
        self.track_list = [*self.track_list, {"id": len(self.track_list), "type": "sub", "external": True,
                                              "external-filename": a[1], "title": a[3], "lang": a[4]}]


def _shown(tmp_path, mode, langs, files=(), inside=(), selected=None):
    """What the subtitle setting shows of a film with the subtitle *files*
    beside it and the tracks *inside* it ("swe", "eng forced"): a file's
    words, a track's, or None."""
    from types import SimpleNamespace

    from dopeiptv.media.tracks import TracksMixin
    for f in files:
        (tmp_path / f"Film.{f}.srt").write_text(SRT)
    kept = dict(zip(("sub_lang", "sub_lang2"), langs, strict=False))
    core = _Core()
    p = TracksMixin()
    p._settings = SimpleNamespace(value=lambda k, d=None: kept.get(k, d))
    p.video = SimpleNamespace(mpv=core)
    p._sub_defaults(mode, False, core.__setitem__)
    assert core["sub-visibility"] is (mode == "forced")
    core.track_list = [{"id": 0, "type": "video"}] + [
        {"id": n, "type": "sub", "lang": t.split()[0], "forced": "forced" in t, "default": "default" in t,
         "selected": t == selected} for n, t in enumerate(inside, 1)]
    p._beside = _looked(beside.for_play(str(tmp_path / "Film.mkv"), []))
    p._beside.poll(core)
    p._apply_sub_rule(core)
    assert p._sub_rule is None
    if not core["sub-visibility"]:
        return None
    sid = core["sid"]
    if sid == "auto":
        return selected
    t = core.track_list[sid]
    return os.path.basename(t["external-filename"])[5:-4] if t.get("external") else inside[sid - 1]


@pytest.mark.parametrize("mode", ["lang", "auto"])
@pytest.mark.parametrize("langs, files, inside, selected, shown", [
    (("swe", "eng"), ("en", "sv"), (), None, "sv"),                     # #95's folder, the order of its names
    (("eng", "swe"), ("en", "sv"), (), None, "en"),
    (("swe", "eng"), ("en",), (), None, "en"),                          # the fallback where there is no other
    (("swe", "eng"), (), ("eng", "swe"), "eng", "swe"),
    (("swe", "eng"), (), ("swe", "eng"), "swe", "swe"),
    (("swe", "eng"), ("sv",), ("eng",), "eng", "sv"),                   # the film's own in the fallback alone
    (("swe",), ("sv",), ("swe",), "swe", "swe"),                        # the one chosen already stays
    (("swe",), (), ("swe", "sv"), "sv", "sv"),
    (("swe", "eng"), ("en", "sv.forced"), (), None, "en"),              # signs alone are no subtitles in it
    (("swe", "eng"), (), ("eng", "swe forced"), "eng", "eng"),
    (("swe", "eng"), (), ("swe forced", "eng"), None, "swe forced"),    # first in the film: as ever
    (("ger",), ("en", "sv"), (), None, None),
])
def test_the_languages_are_taken_in_the_person_s_order(tmp_path, mode, langs, files, inside, selected, shown):
    assert _shown(tmp_path, mode, langs, files, inside, selected) == shown


@pytest.mark.parametrize("langs, files, inside, selected, shown", [
    (("swe",), ("sv", "sv.forced"), (), None, "sv.forced"),
    (("swe", "eng"), ("en.forced", "sv.forced"), (), None, "sv.forced"),
    (("swe", "eng"), ("en.forced", "sv"), (), None, "en.forced"),
    (("swe",), ("sv.forced",), ("eng",), None, "sv.forced"),
    (("swe", "eng"), ("sv.forced",), ("eng forced",), "eng forced", "sv.forced"),
    (("swe",), ("sv.forced",), ("swe forced",), "swe forced", "swe forced"),     # the film's own first
    (("swe", "eng"), ("en.forced",), ("swe forced",), "swe forced", "swe forced"),
    (("swe",), ("sv", "en.forced", "forced"), (), None, None),                   # none in the language
    ((), ("sv.forced",), (), None, None),                                        # no language chosen
    (("swe",), (), ("swe", "eng forced"), "eng forced", "eng forced"),           # what the player chose stays
])
def test_only_forced_takes_the_file_marked_so(tmp_path, langs, files, inside, selected, shown):
    assert _shown(tmp_path, "forced", langs, files, inside, selected) == shown


def test_only_forced_leaves_one_of_the_same_film_named_otherwise(tmp_path):
    (tmp_path / "Film (Director Cut).sv.forced.srt").write_text(SRT)
    assert _shown(tmp_path, "forced", ("swe",)) is None


@needs_player
def test_the_player_shows_a_whole_file_marked_forced(tmp_path):
    """Chosen by its number, its lines are drawn though the player shows
    forced subtitles alone."""
    film = _film(tmp_path, ".sv.srt", ".sv.forced.srt", name="Film")
    core = playing_core()
    try:
        core["sub-forced-events-only"] = True
        core["slang"] = "swe,sv"
        core["sid"], core["sub-visibility"] = "auto", True
        core.play(film)
        assert until(lambda: core.track_list)
        b = _looked(beside.for_play(film, []))
        b.poll(core)

        def subs():
            return [t for t in core.track_list if t["type"] == "sub"]
        assert until(lambda: len(subs()) == 2) and not any(t["selected"] for t in subs())
        (signs,) = [t for t in subs() if b.forced(t)]
        assert signs["external-filename"].endswith(".sv.forced.srt")
        core["sid"] = signs["id"]
        core.pause = True

        def drawn():
            return core._player.still() != core._player.still(text=False)
        assert until(drawn, 5), "no words on the picture"
        core["sid"] = "auto"                    # left to the player, it knows none marked so
        assert until(lambda: not drawn(), 5)
    finally:
        core.terminate()


@needs_player
def test_the_window_never_asks_the_folder_for_what_the_look_found(tmp_path, monkeypatch):
    """A drive gone slow after the look held the window, a file at a time."""
    import threading
    film = _film(tmp_path, ".srt", ".sv.srt")
    other = tmp_path / "Other.srt"
    other.write_text(SRT)
    core = playing_core()
    asked: list[str] = []
    for name in ("isfile", "exists", "getsize"):
        def ask(path, real=getattr(os.path, name)):
            if threading.current_thread() is threading.main_thread():
                asked.append(str(path))
            return real(path)
        monkeypatch.setattr(os.path, name, ask)
    try:
        core.play(film)
        assert until(lambda: core.track_list)
        b = _looked(beside.for_play(film, []))
        asked.clear()
        b.poll(core)
        assert len(b._added) == 2 and not asked

        def subs():
            return [t for t in core.track_list if t["type"] == "sub"]
        assert until(lambda: len(subs()) == 2)
        core.command("sub-add", str(other), "select")       # picked by hand: looked at first
        assert asked == [str(other)] and until(lambda: len(subs()) == 3)
        with pytest.raises(RuntimeError):
            core.command("sub-add", str(tmp_path / "gone.srt"), "select")
    finally:
        core.terminate()
