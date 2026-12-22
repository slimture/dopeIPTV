"""The sound output and the volume per channel.

mpv's devices read as from outside, the choice kept for this computer
(never synced nor in a backup), put on a core once and at once when picked,
a device that has gone giving way to the system's default and said once;
each channel's offset from the general level - learnt from a change just
after switching to it, every other change moving the general level - never
applied from nor kept of a private playback, nor with the switch off.
"""
from __future__ import annotations

import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from dopeiptv.core import backup, sync
from dopeiptv.core import channel_volume as cv
from dopeiptv.core import sound_output as so

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _Settings(dict):
    def value(self, key, default=None):
        return self.get(key, default)

    def setValue(self, key, value):  # noqa: N802 - Qt's name
        self[key] = value

    def remove(self, key):
        self.pop(key, None)


def test_mpvs_devices_are_read_as_from_outside():
    raw = [{"name": "auto", "description": "Autoselect device"},
           {"name": "pulse/usb", "description": "USB headset\x1b[31m\nred"},
           {"name": "pulse/usb", "description": "again"},
           {"name": "alsa/hdmi"},
           "not a device", {"name": 7}, {"name": "x" * 5000, "description": "long"}]
    got = so.devices(raw)
    assert got[0] == ("pulse/usb", "USB headset [31m red")
    assert got[1] == ("alsa/hdmi", "alsa/hdmi")
    assert len(got) == 3 and len(got[2][0]) == so.NAME_MAX
    assert so.devices("nope") == [] and so.devices(None) == []
    assert len(so.devices([{"name": f"d{i}"} for i in range(500)])) == so.DEVICES_MAX
    assert so.present("pulse/usb", raw) and so.present(so.AUTO, []) and not so.present("x", raw)


def test_the_choice_is_this_computers_alone():
    s = _Settings()
    assert so.chosen(s) == so.AUTO and so.chosen(None) == so.AUTO
    assert so.store(s, "pulse/usb") == "pulse/usb" and s[so.KEY] == "pulse/usb"
    assert so.store(s, so.AUTO) == so.AUTO and so.KEY not in s      # the default stores nothing
    s[so.KEY] = "\x00"
    assert so.chosen(s) == so.AUTO
    assert not sync.syncable(so.KEY) and backup.left_out(so.KEY)
    # The volume's offsets are the household's, in a backup, never synced.
    assert not sync.syncable(cv.KEY) and not backup.left_out(cv.KEY)


def test_a_channels_level_is_the_general_one_and_its_offset():
    assert cv.level(60, -20) == 40 and cv.level(90, 30) == 100 and cv.level(10, -30) == 0
    assert cv.level(60, 99) == 90                      # an offset is at most LIMIT
    for bad in (None, "x", float("nan"), True):
        assert cv.clamp_offset(bad) == 0


def test_a_change_just_after_switching_is_the_channels_and_any_other_everyones():
    # Just switched to a louder channel and turned it down: its offset.
    assert cv.split(60, 0, 45, learn=True) == (60, -15)
    # Past the limit: the rest moves the general level, what plays is as asked.
    assert cv.split(60, 0, 20, learn=True) == (50, -30)
    # Later on the same channel: the general level, the offset kept.
    assert cv.split(60, -15, 35, learn=False) == (50, -15)
    # The general level cannot go below 0: the offset gives.
    assert cv.split(5, 20, 10, learn=False) == (0, 10)
    for g, o, n, learn in ((60, -15, 0, False), (0, 0, 100, True), (100, 30, 64, False)):
        gen, off = cv.split(g, o, n, learn)
        assert cv.level(gen, off) == n


def test_the_offsets_are_kept_capped_and_read_back_safely():
    s = _Settings()
    store = cv.ChannelVolume(s, cap=3)
    for i in range(5):
        store.put(f"src:{i}", -i - 1)
    assert list(cv.parse(s[cv.KEY])) == ["src:2", "src:3", "src:4"]
    store.put("src:3", -9)                         # changed last: kept longest
    assert list(store.entries()) == ["src:2", "src:4", "src:3"]
    store.put("src:2", 0)                          # 0 is none
    assert "src:2" not in store.entries() and store.offset("src:2") == 0
    for raw in ("{", "[]", '{"a": "x", "b": true, "c": 99}', 7):
        got = cv.parse(raw)
        assert all(-cv.LIMIT <= v <= cv.LIMIT and v for v in got.values())
    assert cv.parse('{"c": 99}') == {"c": cv.LIMIT}
    assert cv.enabled(_Settings()) and not cv.enabled(_Settings({cv.SWITCH: "false"}))


_CHILD = r"""
import os, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QMenu
app = QApplication.instance() or QApplication([])
s = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
from dopeiptv.core import channel_volume as cv, privacy, sound_output as so
from dopeiptv.i18n import tr
from dopeiptv.media.embedded import EmbeddedPlayer


class Core(dict):
    def __init__(self):
        super().__init__()
        object.__setattr__(self, "sets", [])
        object.__setattr__(self, "pause", False)
        object.__setattr__(self, "audio_device_list", [
            {"name": "auto", "description": "Autoselect device"},
            {"name": "pulse/usb", "description": "USB & headset"},
            {"name": "pulse/hdmi", "description": "HDMI"}])
    def __setitem__(self, k, v):
        self.sets.append((k, v))
        super().__setitem__(k, v)
    def __getattr__(self, name):
        return None
    def command(self, *a):
        pass
    def play(self, url):
        pass


p = EmbeddedPlayer(settings=s)
core = Core()
p.video.mpv = core
p._dvr_start = lambda url, key=None: None
p.vol.setValue(70)
heard = []
p.vol.valueChanged.connect(heard.append)
gone = []
p.sound_device_gone.connect(lambda: gone.append(1))


MENUS = []


def outputs():
    menu = QMenu()
    MENUS.append(menu)                   # kept: its actions go with it
    p.populate_options_menu(menu)
    hit = [a for a in menu.actions() if a.text() == tr("opt_sound_output")]
    texts = [a.text() for a in menu.actions()]
    return hit[0].menu().actions() if hit else None, texts


def play(chan, n):
    p.set_channel(chan)
    core.sets.clear()
    assert p.play(f"http://h/live/{n}.ts", f"Ch{n}", local_buffer=True, buffer_key=f"live:{n}")


# -- the output ---------------------------------------------------------------
acts, texts = outputs()
assert texts.index(tr("opt_audio_delay")) + 1 == texts.index(tr("opt_sound_output")), texts
words = [a.text() for a in acts if not a.isSeparator()]
assert words == [tr("opt_sound_default"), "USB && headset", "HDMI"], words
assert [a.isChecked() for a in acts if not a.isSeparator()] == [True, False, False]
play(None, 1)
assert not [k for k, _v in core.sets if k == "audio-device"]   # the default, never told
acts[2].trigger()                                             # USB headset
assert s.value(so.KEY) == "pulse/usb" and core.get("audio-device") == "pulse/usb"
acts, _t = outputs()
assert [a.isChecked() for a in acts if not a.isSeparator()] == [False, True, False]
play(None, 1)
assert not [k for k, _v in core.sets if k == "audio-device"]   # this core has it
other = Core()
p.video.mpv = core = other
play(None, 1)
assert ("audio-device", "pulse/usb") in core.sets               # a new core gets it
# Unplugged: the system's default, said once; the choice stays for its return.
object.__setattr__(core, "audio_device_list", [{"name": "auto"}])
p.video.mpv = core = Core()
object.__setattr__(core, "audio_device_list", [{"name": "auto"}])
play(None, 1)
assert ("audio-device", "auto") not in core.sets and gone == [1], (core.sets, gone)
play(None, 2)
assert gone == [1] and s.value(so.KEY) == "pulse/usb"
acts, _t = outputs()
assert acts[0].isChecked()
acts[0].trigger()
assert s.value(so.KEY) is None

# -- the volume per channel ---------------------------------------------------
heard.clear()
play("src:1", 1)                     # the first channel: nothing to learn
assert p.vol.value() == 70
play("src:2", 2)                     # switched from another: a change is its own
p.vol.setValue(50)
assert cv.ChannelVolume(s).offset("src:2") == -20 and int(s.value("volume")) == 70
play("src:1", 1)
assert p.vol.value() == 70 and heard[-1] == 70  # who follows the volume hears it
assert ("volume", 70.0) in core.sets
play("src:2", 2)
assert p.vol.value() == 50 and ("volume", 50.0) in core.sets
# Later on the same channel: everyone's - turned down at night.
p._vol_learn_until = 0.0
p.vol.setValue(30)
assert int(s.value("volume")) == 50 and cv.ChannelVolume(s).offset("src:2") == -20
play("src:1", 1)
assert p.vol.value() == 50
p.play("http://h/movie/9.mkv", "Film", buffer_key="movie:9")   # no channel: the general level
assert p.vol.value() == 50
# The same channel again (a reconnect): no new window.
play("src:2", 2)
p._vol_learn_until = 0.0
play("src:2", 2)
p.vol.setValue(35)
assert cv.ChannelVolume(s).offset("src:2") == -20 and int(s.value("volume")) == 55

# Muted while switching: the channel's level kept for the unmute.
p.toggle_mute()
play("src:1", 1)
assert p.vol.value() == 0 and p._vol_before_mute == 55
p.toggle_mute()
assert p.vol.value() == 55

# Private: neither applied nor kept.
privacy.set_private(True)
play("src:2", 2)
assert p.vol.value() == 55
p.vol.setValue(45)
assert cv.ChannelVolume(s).offset("src:2") == -20 and int(s.value("volume")) == 45
privacy.set_private(False)
privacy.playback_stopped()
play("src:1", 1)
play("src:2", 2)
assert p.vol.value() == 25

# A radio station has a volume of its own too (#81), and the next one starts
# where the last was put.
def tune(uuid):
    p.set_station("radio:" + uuid)
    core.sets.clear()
    assert p.play(f"http://r/{uuid}.mp3", uuid, buffer_key="radio:" + uuid)
    assert p._chan_key is None          # no channel to Nerd, teletext...


play("src:1", 1)
general = p.vol.value()
tune("a")
assert p.vol.value() == general
p.vol.setValue(general - 15)            # too loud after the channel
assert int(s.value("volume")) == general
play("src:1", 1)
assert p.vol.value() == general         # the channel is not lower for it
tune("b")
assert p.vol.value() == general - 15 and ("volume", float(general - 15)) in core.sets
p.vol.setValue(general)                 # this one is as a channel
tune("a")
assert p.vol.value() == general - 15
tune("b")
assert p.vol.value() == general
privacy.set_private(True)
tune("a")
p.vol.setValue(general - 3)
privacy.set_private(False)
privacy.playback_stopped()
assert cv.ChannelVolume(s).offset("radio:a") == -15
s.setValue("volume", general)
p._vol_general = general
p.play("http://h/movie/9.mkv", "Film", buffer_key="movie:9")
assert p.vol.value() == general and p._vol_armed is None
p._vol_general = 45
play("src:2", 2)

# Switched off: every channel at the general level, nothing learnt.
s.setValue(cv.SWITCH, "false")
play("src:1", 1)
play("src:2", 2)
assert p.vol.value() == 45
p.vol.setValue(40)
assert cv.ChannelVolume(s).offset("src:2") == -20 and int(s.value("volume")) == 40
print("SOUND_OK", flush=True)
"""


def test_the_player_puts_the_output_on_and_keeps_each_channels_volume():
    pytest.importorskip("PyQt6.QtWidgets")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                         capture_output=True, text=True, timeout=180)
    assert "SOUND_OK" in out.stdout, out.stdout + out.stderr[-3000:]


def test_the_window_says_once_that_the_device_has_gone():
    from dopeiptv.i18n import tr
    from dopeiptv.ui.mw_player_tools import _PlayerToolsMixin
    said, notes = [], []
    p = SimpleNamespace(isVisible=lambda: True, current_url="http://h/1.ts",
                        show_number_entry=lambda text, ms: said.append(text))
    w = SimpleNamespace(player=p, _flash_status=notes.append)
    w._sound_device_gone = _PlayerToolsMixin._sound_device_gone.__get__(w)
    w._sound_device_gone()
    assert said == [tr("sound_device_gone")] and notes == []
    p.current_url = None
    w._sound_device_gone()
    assert notes == [tr("sound_device_gone")]


def test_settings_has_the_switch_beside_night_mode():
    import inspect

    from dopeiptv.ui import set_watch
    src = inspect.getsource(set_watch.build_audio)
    # Check the binding here. test_watch_sections checks the actual row
    # order on the Sound tab, independently of the subtitle tab's title.
    assert 'chvol_box = c.toggle(tr("setting_channel_volume"), channel_volume.enabled(win.settings)' in src
    assert "put(channel_volume.SWITCH, flag(chvol_box))" in src


def test_a_real_core_takes_the_output_by_name():
    try:
        import locale

        import mpv
        locale.setlocale(locale.LC_NUMERIC, "C")
        m = mpv.MPV(vo="null", ao="null", terminal=False, idle=True)
    except Exception as e:            # no libmpv on this machine
        pytest.skip(f"libmpv not here: {e}")
    try:
        listed = so.devices(m.audio_device_list)
        assert all(name != so.AUTO for name, _d in listed)
        assert so.present(so.AUTO, m.audio_device_list)
        if listed:
            m["audio-device"] = listed[0][0]
            assert m["audio-device"] == listed[0][0]
        m["audio-device"] = so.AUTO
        assert m["audio-device"] == so.AUTO
    finally:
        m.terminate()
