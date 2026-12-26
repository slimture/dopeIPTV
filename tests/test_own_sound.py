"""The sound on our own player: the equaliser, night mode, even loudness and more
than full volume are words of its own - no filter is asked of it -, and where sound
goes untouched to an amplifier the controls say they are not heard."""
from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from dopeiptv.core import nerd, night_mode
from dopeiptv.media.audio_effects import AudioEffectsMixin


class Core(dict):
    shapes_sound = True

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
    assert night_mode.apply(m, True) and m["night-mode"] == "yes" and night_mode.has_filter(m)
    assert not night_mode.rescue_sound(m), "no filter to take off"
    assert night_mode.apply(m, False) and not night_mode.has_filter(m)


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
    ("skickar Dolby Digital orört till ljudutgången", True),
    ("skickar inte Dolby Digital orört: ljudutgången är varken HDMI eller S/PDIF", False), ("", False)])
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
