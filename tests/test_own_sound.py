"""The sound on our own player: the equaliser, night mode, even loudness and more
than full volume are words of its own, and where sound
goes untouched to an amplifier the controls say they are not heard."""
from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from dopeiptv.core import nerd, night_mode
from dopeiptv.media.audio_effects import AudioEffectsMixin


class Core(dict):
    def command(self, *what):
        raise AssertionError(f"a filter was asked for: {what}")


class Settings(dict):
    value = dict.get
    setValue = dict.__setitem__


class Player(AudioEffectsMixin):
    def __init__(self):
        self.video = NS(mpv=Core({"night-mode": "no", "volume-boost": 1.0, "dope-untouched": ""}))
        self._settings, self.current_url = Settings(), "http://a.invalid/1"


def test_the_equaliser_is_ten_numbers_and_flat_is_none():
    p = Player()
    p.set_equaliser((6, 0, 0, 0, 0, 0, 0, 0, 0, -20))
    assert p.video.mpv["equalizer"] == "6.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,-12.0"
    p.set_equaliser((0,) * 10)
    assert p.video.mpv["equalizer"] == ""
    p.set_equaliser((6,) * 10, False)
    assert p.video.mpv["equalizer"] == ""


def test_night_mode_is_a_word():
    m = Player().video.mpv
    assert night_mode.apply(m, True) and m["night-mode"] == "yes" and night_mode.is_on(m)
    assert night_mode.apply(m, False) and not night_mode.is_on(m)


def test_louder_than_full_is_kept_and_only_what_is_offered():
    p = Player()
    p.set_boost(1.5)
    assert p.video.mpv["volume-boost"] == 1.5 and p.boost() == 1.5
    for odd in ("9", "nan", "x", None):
        p._settings["volume_boost"] = odd
        assert p.boost() == 1.0
    p._apply_boost()
    assert p.video.mpv["volume-boost"] == 1.0


@pytest.mark.parametrize("said, untouched", [
    ("sends Dolby Digital untouched to the audio output", True),
    ("does not send Dolby Digital untouched: the audio output is neither HDMI nor S/PDIF", False), ("", False)])
def test_sound_sent_untouched_is_known(said, untouched):
    p = Player()
    p.video.mpv["dope-untouched"] = said
    assert p.sound_untouched() is untouched
    p.current_url = None
    assert not p.sound_untouched()


def test_the_settings_say_it_only_while_nerd_sends_it():
    s = Settings(nerd_enabled="true", nerd_spdif="ac3,dts")
    assert nerd.sends_untouched(s)
    s["nerd_enabled"] = "false"
    assert not nerd.sends_untouched(s)
    s.update(nerd_enabled="true", nerd_spdif="")
    assert not nerd.sends_untouched(s) and not nerd.sends_untouched(None)


class _Told(Core):
    """A core that notes all it is told, in order."""

    def __init__(self):
        super().__init__()
        object.__setattr__(self, "told", [])

    def __setitem__(self, name, value):
        self.told.append((name, value))
        super().__setitem__(name, value)

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return None

    def __setattr__(self, name, value):
        self.told.append((name, value))

    def command(self, *what):
        self.told.append(what)

    def play(self, url):
        self.told.append(("play", url))


@pytest.fixture
def first(monkeypatch):
    """A real player before its first title: its core comes as it plays."""
    pytest.importorskip("PyQt6")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication

    from dopeiptv.media.embedded import EmbeddedPlayer
    app = QApplication.instance() or QApplication([])
    p = EmbeddedPlayer()
    p.app = app

    def core():
        if p.video.mpv is None:
            p.video.mpv = _Told()
    monkeypatch.setattr(p, "_core_start", core)
    yield p
    p.video.mpv = None
    p.shutdown()


SOUND = ("equalizer", "replaygain", "visualizer", "visualizer-color")


def _sound(p):
    return [t for t in p.video.mpv.told if t[0] in SOUND]


def test_the_first_title_has_the_equaliser_and_the_even_loudness_before_it_opens(first):
    p = first
    p.set_equaliser((6,) * 3)                   # as the window asks, before play()
    p.set_replaygain("album")
    assert p.video.mpv is None and p.play("http://192.0.2.1/1.mp4", "One")
    eq = ("equalizer", "6.0,6.0,6.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0")
    assert _sound(p) == [eq, ("replaygain", "album")]
    told = p.video.mpv.told
    assert told.index(eq) < told.index(("play", "http://192.0.2.1/1.mp4"))
    told.clear()                                # the next: nothing said twice
    p.set_equaliser((6,) * 3)
    p.set_replaygain("album")
    assert p.play("http://192.0.2.1/2.mp4", "Two") and _sound(p) == []


def test_the_first_song_or_station_has_its_visualiser_and_a_film_after_it_none(first):
    p = first
    p.set_visualiser(True, "wave")
    p.set_visualiser(False)                     # a film first after all
    assert p._vis_due == ""
    p.set_visualiser(True, "wave")
    assert p.play("http://192.0.2.1/1.mp3", "One")
    assert ("visualizer", "wave") in _sound(p)
    p.set_visualiser(False)
    assert p._vis_now == (False, "") and p._vis_due == ""


@pytest.mark.parametrize("asked", ["never", "off", "flat", "taken back"])
def test_a_first_title_without_them_is_told_nothing_of_them(first, asked):
    p = first
    if asked == "off":
        p.set_equaliser((6,) * 10, False)
        p.set_replaygain("no")
    elif asked == "flat":
        p.set_equaliser((0,) * 10)
    elif asked == "taken back":
        p.set_equaliser((6,) * 10)
        p.set_replaygain("track")
        p.set_equaliser((6,) * 10, False)
        p.set_replaygain("no")
    assert p.play("http://192.0.2.1/1.mp4", "One") and _sound(p) == []


def _falls_back(p, monkeypatch):
    """The picture's thread could not draw: a surface and a core of its own."""
    from dopeiptv.media import embedded
    monkeypatch.setattr(embedded, "swap_for_fallback", lambda old, _wire: old)
    monkeypatch.setattr(p.video, "threaded", True, raising=False)
    p._video_fallback("no picture")
    p.video.threaded = False
    p.video.mpv = None
    p.app.processEvents()


def test_a_core_that_takes_anothers_place_gets_the_sound_it_had(first, monkeypatch):
    p = first
    p._core_start()
    p.set_equaliser((6,) * 10)
    p.set_replaygain("album")
    p.set_visualiser(True, "wave")
    assert p.play("http://192.0.2.1/1.mp3", "One")
    old = p.video.mpv
    _falls_back(p, monkeypatch)
    assert p.video.mpv is not None and p.video.mpv is not old
    assert ("play", "http://192.0.2.1/1.mp3") in p.video.mpv.told
    assert p.video.mpv["equalizer"].startswith("6.0,") and p.video.mpv["replaygain"] == "album"
    assert p.video.mpv["visualizer"] == "wave"


def test_a_core_that_takes_anothers_place_is_told_nothing_that_was_off(first, monkeypatch):
    p = first
    assert p.play("http://192.0.2.1/1.mp4", "One")
    _falls_back(p, monkeypatch)
    assert ("play", "http://192.0.2.1/1.mp4") in p.video.mpv.told and _sound(p) == []
