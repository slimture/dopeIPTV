"""What the player says that the person or the log has to know of: no sound
output at all, a private playback's server, and a picture standing still on
a system without a load average."""
from __future__ import annotations

import inspect
import os
import time
from types import SimpleNamespace as NS

import pytest

from dopeiptv.core import privacy, sound_output

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from dopeiptv.media import dope_core, play_log


def _core(**more):
    return NS(_soundless=None, _mute_format="", _diary=NS(say=lambda *_a, **_k: None), _heard=0, _decodes="no", _card="vulkan", **more)


def test_a_missing_sound_output_is_told_after_a_while_and_taken_back(monkeypatch):
    core, media = _core(), NS(has_audio=1, failed=0)
    told = dope_core._READ["dope-soundless"]
    hear = lambda error: dope_core.MPV._hear(core, NS(error=error), media)
    hear("Ljudkortet: No such file or directory")
    since = core._soundless
    assert since is not None
    hear("Ljudkortet: No such file or directory")
    assert core._soundless == since
    assert not told(core)
    core._soundless -= dope_core.SOUNDLESS_S + 1
    assert told(core)
    hear(None)
    assert core._soundless is None
    hear("Undertexten: ingen text")
    assert core._soundless is None


def test_a_sound_that_cannot_be_played_is_named_until_the_next_stream():
    core = _core()
    told = dope_core._READ["dope-mute-format"]
    hear = lambda error, audio=0, failed=0: dope_core.MPV._hear(core, NS(error=error), NS(has_audio=audio, failed=failed))
    hear("ljudet går inte att spela: AC-4 stöds inte")
    assert told(core) == "AC-4" and core._soundless is None
    hear(None, audio=1)
    assert told(core) == ""
    for error, audio, failed in (("ljudet går inte att spela: AC-4 stöds inte", 0, 1),
                                 ("ljudet går inte att spela: AC-4 stöds inte", 1, 0),
                                 ("ljudet går inte att spela: <b>x</b> stöds inte", 0, 0),
                                 ("ljudet går inte att spela: " + "x" * 200 + " stöds inte", 0, 0)):
        hear(error, audio, failed)
        assert told(core) == ""
    source = os.path.join(os.path.dirname(__file__), "..", "player", "src", "player", "mod.rs")
    with open(source, encoding="utf-8") as fh:
        assert 'format!("ljudet går inte att spela: {format} stöds inte")' in fh.read()


@pytest.mark.parametrize("proxy, headers, referrer, asks", [
    ("http://u:k@127.0.0.1:1", [], "", "stream"),
    ("http://u:k@127.0.0.1:1", ["Authorization: Bearer x", "Cookie: a=b"], "https://tv.example.com/", "stream"),
    ("http://u:k@127.0.0.1:1", ["X-Token: abc"], "", "given"),
    ("http://u:k@127.0.0.1:1", [], "https://tv.example.com/?token=0123456789abcdef", "given"),
    ("", [], "", "given"),
])
def test_a_key_server_the_stream_names_is_asked_through_the_bridge_alone(proxy, headers, referrer, asks):
    assert dope_core._key_server({"http-proxy": proxy, "http-header-fields": headers, "referrer": referrer}) == asks


def test_a_locked_stream_says_what_locks_it():
    from dopeiptv.i18n import tr
    say = lambda lock=0, license=0, reason=dope_core._KEY: dope_core._lock_words(NS(protection=lock, license=license), reason)
    assert say(2) == tr("diag_protected", drm="Widevine")
    assert say(2 | 4 | 32) == tr("diag_protected", drm="Widevine / PlayReady")
    assert say(1 | 2) == say(32) == say(16) == say(0) == say(2, reason=1) == ""
    assert [say(1, n) for n in (0, 1)] == ["", ""]
    assert {say(1, n, 7) for n in range(2, 7)} == {tr("diag_license_failed")}
    # Widevine is Android's alone: the lock named, not a server that failed.
    assert say(2, dope_core.dopeplayer.LICENSE_UNSUPPORTED) == tr("diag_protected", drm="Widevine")
    assert dope_core._lock_words(None, dope_core._KEY) == ""


def test_the_words_looked_for_are_the_players():
    source = os.path.join(os.path.dirname(__file__), "..", "player", "src", "audio", "output.rs")
    with open(source, encoding="utf-8") as fh:
        assert f'format!("{dope_core._NO_OUTPUT}{{error}}")' in fh.read()


@pytest.mark.parametrize("private", [False, True])
def test_a_private_playbacks_server_is_not_in_the_log(monkeypatch, private):
    said = []
    monkeypatch.setattr(privacy, "withheld", lambda: private)
    monkeypatch.setattr(dope_core.log, "info", lambda text, *a: said.append(text % a))
    event = "0.0 s: försöker igen: http://tv.example.com: servern svarade 503"
    dope_core.MPV._listen(_core(), NS(events=lambda _n: [(1, event)]))
    assert ("tv.example.com" in said[0]) is not private and "503" in said[0]


def test_a_hitch_is_told_where_there_is_no_load_average(monkeypatch):
    monkeypatch.delattr(os, "getloadavg", raising=False)
    log = play_log.PlayLog()
    log.drawn(time.monotonic(), (100, 100), False)
    log._drawn = (log._drawn[0] - 1, *log._drawn[1:])
    log.drawn(time.monotonic(), (100, 100), False)
    assert "stood still" in log._hitch and "threads" not in log._hitch


@pytest.mark.parametrize("old, listed, now", [
    ("pulse/alsa_output.usb", ["alsa/pulse:alsa_output.usb", "alsa/hw:0"], "alsa/pulse:alsa_output.usb"),
    ("pipewire/alsa_output.usb", ["alsa/pulse:alsa_output.usb"], "alsa/pulse:alsa_output.usb"),
    ("wasapi/{ab-1}", ["alsa/{0.0.0.00000000}.{ab-1}"], "alsa/{0.0.0.00000000}.{ab-1}"),
    ("coreaudio/USB:1", ["alsa/USB:1"], "alsa/USB:1"),
    ("pulse/usb", ["alsa/pulse:other-usb"], "pulse/usb"),
    ("pulse/usb", [], "pulse/usb"),
    ("alsa/pulse:gone", ["alsa/pulse:here"], "alsa/pulse:gone"),
])
def test_an_output_chosen_in_2_0_is_the_same_device_now(old, listed, now):
    assert sound_output.renamed(old, [{"name": n} for n in listed]) == now


def test_the_window_says_that_there_is_no_sound_output():
    from dopeiptv.i18n import tr
    from dopeiptv.ui.mw_player_tools import _PlayerToolsMixin
    said = []
    window = NS(player=NS(isVisible=lambda: True, current_url="x", show_number_entry=lambda text, _ms: said.append(text)))
    _PlayerToolsMixin._sound_missing(window)
    _PlayerToolsMixin._sound_unplayable(window, "AC-4")
    assert said == [tr("sound_missing"), tr("sound_unplayable", format="AC-4")]
    assert "AC-4" in said[1]


def test_each_core_is_followed_once():
    from dopeiptv.media.sound_output import SoundOutputMixin

    class Core:
        def __init__(self):
            self.heard = []

        def observe_property(self, name, handler):
            self.heard.append((name, handler))

    class Player:
        told = 0

        @property
        def sound_missing(self):
            return NS(emit=lambda: setattr(self, "told", self.told + 1))

        @property
        def sound_unplayable(self):
            return NS(emit=named.append)
    named: list[str] = []
    player, first, second = Player(), Core(), Core()
    for core in (first, first, second, second):
        SoundOutputMixin._hear_soundless(player, core)
    assert [len(c.heard) for c in (first, second)] == [2, 2]
    second.heard[0][1]("dope-soundless", False)
    second.heard[0][1]("dope-soundless", True)
    assert player.told == 1
    for value in ("", "AC-4", "", "AC-4"):
        second.heard[1][1]("dope-mute-format", value)
    assert named == ["AC-4", "AC-4"]


@pytest.mark.parametrize("name, data, holds", [
    ("a.srt", b"1\n00:00:01,000 --> 00:00:02,000\nHi\n", True),
    ("a.srt", "1\n00:00:01,000 --> 00:00:02,000\nHi\n".encode("utf-16"), True),
    ("a.ass", b"[Events]\nDialogue: 0,0:00:01.00,0:00:02.00,,,,,,,Hi\n", True),
    ("a.srt", b"{10}{40}Hi\n", True),
    ("a.srt", b"", False),
    ("a.srt", b"<!doctype html><title>Not found</title>", False),
    ("a.sub", b"\x00\x00\x01\xba", True),
])
def test_a_file_without_subtitles_never_takes_the_place_of_one(tmp_path, name, data, holds):
    from dopeiptv.media import tracks
    path = tmp_path / name
    path.write_bytes(data)
    assert tracks._holds_subtitles(str(path)) is holds
    assert tracks._holds_subtitles(str(tmp_path / "gone.srt")) is True


def test_any_shape_can_follow_stretch():
    from dopeiptv.media.embedded import EmbeddedPlayer
    core = {}
    player = NS(video=NS(mpv=core), _by_hand=lambda _name: None)
    player._set_mpv = lambda prop, value: core.__setitem__(prop, value)
    for mode, keeps, shape in (("stretch", False, None), ("16:9", True, "16:9"), ("stretch", False, "16:9"), ("auto", True, "-1")):
        EmbeddedPlayer._pick_aspect(player, mode)
        assert (core["keepaspect"], core.get("video-aspect-override")) == (keeps, shape)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no pipes with a name here")
def test_a_file_on_a_sleeping_share_is_opened_with_no_lock_held(monkeypatch, tmp_path):
    film = tmp_path / "film.ts"
    film.write_bytes(b"x")
    source = inspect.getsource(dope_core.MPV._open)
    assert source.index("_slow_to_open(target)") < source.index("with self._signs:")
    assert dope_core.MPV._slow_to_open(str(film))
    pipe = tmp_path / "pipe"
    os.mkfifo(pipe)
    for other in (str(tmp_path / "gone.ts"), str(tmp_path), str(pipe), "http://tv.example.com/1.ts"):
        assert not dope_core.MPV._slow_to_open(other)      # never waited for, nor read twice


def _live(**more):
    said = []
    core = NS(_path="http://127.0.0.1:1/x.ts", _behind=("http://127.0.0.1:1/", "c", None), _over=lambda: True,
              _eof=False, _paused=False, _loaded=True, _dry=None, _stood=-1.0, _file={"keep-open": "yes"},
              _state=NS(position=11.0), _diary=NS(say=said.append), _at_end=lambda: said.append("END"), **more)
    return core, said


def test_a_buffer_that_gave_up_is_the_end_though_the_player_does_not_say_it_waits(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(dope_core.time, "monotonic", lambda: clock[0])
    core, said = _live()
    look = lambda buffered, waiting=0: dope_core.MPV._given_up(core, NS(), NS(waiting=waiting, buffered=buffered))
    for buffered, move in ((3.0, 0), (0.0, 1), (0.0, 1), (0.0, 1)):      # something left, or it moves still
        clock[0] += 1.0
        core._state.position += move
        look(buffered)
    assert not said
    for _ in range(2):
        clock[0] += 1.0
        look(0.0)
    assert "END" in said


def test_sound_whose_picture_never_comes_is_what_plays():
    core = NS(_unseen=False, _loaded=True, _sound_from=None, _diary=NS(say=lambda _t: None), _path="x")
    media = NS(has_video=1, has_audio=1, waiting=0)
    look = lambda at, first=-1: dope_core.MPV._look_for_picture(core, NS(position=at, first_frame_ms=first), media)
    for at in (0.0, 1.5, 2.9):
        look(at)
        assert not core._unseen
    look(3.1)
    core._state, core._media = NS(position=3.1, first_frame_ms=-1), media
    assert core._unseen and dope_core.MPV._begun(core)
    refused = dope_core._READ["picture-refused"]
    core._player = NS(reason=0)
    assert not refused(core)            # listed and never came: nothing to say of its format
    core._player.reason = dope_core._FORMAT
    assert refused(core)
    core._unseen, core._sound_from = False, None
    look(0.0)
    look(9.0, first=400)                    # a picture came: nothing to say
    assert not core._unseen


def test_at_its_end_the_player_itself_is_paused():
    told = []
    core = NS(_apply_pause=lambda: told.append(core._paused), _eof=False, _paused=False)
    dope_core.MPV._at_end(core)
    assert core._eof and told == [True]


def test_what_is_over_before_it_began_is_an_error_and_a_seek_into_nothing_ends():
    """An MP4 whose index lies last, from a server that gives no part of it,
    ended without a word; a seek into the part a cut file has not went on for ever."""
    from types import SimpleNamespace as NS

    told: list = []
    core = NS(_files={}, _loaded=True, _tracks=[], _numbers={}, _unseen=False, _zero=0.0, _restarted=True,
              _seeking=None, _shown=5, _eof=False, _file={"keep-open": "yes"}, _locked=False,
              _in_memory=lambda: False, _tell=lambda name, **_k: told.append(name),
              _fail=lambda *a: told.append(a), _at_end=lambda: told.append("end"))
    player = NS(tracks=[], error="no index", reason=6, stop=lambda: told.append("stop"))
    media = NS(has_video=1, has_audio=1, waiting=0, video_codec=b"H264")
    follow = lambda **state: dope_core.MPV._follow(  # noqa: E731
        core, player, NS(**{"can_seek": 1, "duration": 60.0, "shown": 5, "ended": 1, **state}), media)
    follow(position=-1.0, first_frame_ms=-1)
    assert told == ["stop", ("no index", 6)]
    told.clear()
    core._seeking = time.monotonic()
    follow(position=50.0, first_frame_ms=10)
    assert told == []                       # just asked for: it may still come
    core._seeking -= 2
    follow(position=50.0, first_frame_ms=10)
    assert told == ["playback-restart", "end"] and core._seeking is None
