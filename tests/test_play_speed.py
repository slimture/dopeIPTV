"""Playback speed: the seven steps, where a speed is offered (what has a
length, a programme from the archive - never a live channel), the options
menu's entry with the speed in force checked, the pill over the picture,
normal speed again for every stream (written to mpv only after one that was
not), the keys, Watch together's lock, and TV mode's tile.
"""
from __future__ import annotations

import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from dopeiptv.core import play_speed as ps
from dopeiptv.core import shortcut_keys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_the_steps_and_how_they_are_written():
    assert ps.SPEEDS == (0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0)
    assert ps.snap(1.4) == 1.5 and ps.snap("0.6") == 0.5 and ps.snap(9) == 2.0
    for bad in (None, "x", float("nan"), float("inf"), True):
        assert ps.snap(bad) == ps.NORMAL
    assert ps.step(1.0, 1) == 1.25 and ps.step(1.0, -1) == 0.75
    assert ps.step(2.0, 1) == 2.0 and ps.step(0.5, -1) == 0.5      # never past the ends
    assert ps.step(1.5, 0) == 1.5
    assert [ps.cycle(s) for s in ps.SPEEDS] == [0.75, 1.0, 1.25, 1.5, 1.75, 2.0, 0.5]
    assert ps.label(1.5) == "1.5×" and ps.label(0.75) == "0.75×" and ps.label(2) == "2×"
    assert ps.label(1.25, ",") == "1,25×"


def test_only_what_has_a_length_or_plays_from_the_archive():
    assert ps.offered("vod", 5400.0)
    assert ps.offered("program", None)               # its bar is the programme's
    assert not ps.offered("vod", None)               # a web stream, a radio station
    assert not ps.offered("vod", 0.5)
    assert not ps.offered("live", 5400.0) and not ps.offered("timeline", 5400.0)
    assert not ps.offered("vod", 5400.0, playing=False)


def test_its_keys_are_vlcs_and_rebindable():
    assert shortcut_keys.DEFAULTS["speed_slower"] == "["
    assert shortcut_keys.DEFAULTS["speed_faster"] == "]"
    assert shortcut_keys.DEFAULTS["speed_normal"] == "="
    for sid in ("speed_slower", "speed_faster", "speed_normal"):
        assert shortcut_keys.reserved(shortcut_keys.DEFAULTS[sid]) is None
    over, lost = shortcut_keys.assign({}, "speed_faster", "Ctrl+Up")
    assert shortcut_keys.effective(over)["speed_faster"] == "Ctrl+Up" and not lost


_CHILD = r"""
import os, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QMenu
app = QApplication.instance() or QApplication([])
s = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
from dopeiptv.i18n import tr
from dopeiptv.media.embedded import EmbeddedPlayer


class Core(dict):
    # mpv as far as play() goes: properties noted, commands and loads taken.
    def __init__(self):
        super().__init__()
        object.__setattr__(self, "sets", [])
        object.__setattr__(self, "duration", 5400.0)
        object.__setattr__(self, "pause", False)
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
p.current_url = "http://h/movie/1.mkv"
p.set_seek_mode("vod")


def speed_menu():
    menu = QMenu()
    p.populate_options_menu(menu)
    hit = [a for a in menu.actions() if a.text() == tr("opt_speed")]
    return menu, (hit[0] if hit else None)


menu, act = speed_menu()
assert act is not None and act.isEnabled() and act.menu() is not None
entries = act.menu().actions()
assert [a.text() for a in entries] == ["0.5×", "0.75×", tr("opt_speed_normal"), "1.25×", "1.5×",
                                       "1.75×", "2×"], [a.text() for a in entries]
assert [a.isChecked() for a in entries] == [False, False, True, False, False, False, False]
# In the group of how it plays on, before the sleep timer.
texts = [a.text() for a in menu.actions()]
assert texts.index(tr("opt_speed")) + 1 == texts.index(tr("opt_sleep_timer")), texts
entries[4].trigger()
assert p.speed() == 1.5 and ("speed", 1.5) in core.sets
assert not p.speed_badge.isHidden() and p.speed_badge.text() == "1.5×"
menu, act = speed_menu()
assert [a.isChecked() for a in act.menu().actions()][4]

# Normal speed again for the next stream - written to mpv once, then not.
core.sets.clear()
assert p.play("http://h/movie/2.mkv", "Two")
assert core.sets.count(("speed", 1.0)) == 1 and p.speed() == 1.0, core.sets
assert p.speed_badge.isHidden()
core.sets.clear()
assert p.play("http://h/movie/3.mkv", "Three")
assert not [k for k, _v in core.sets if k == "speed"], core.sets

# The same title opened again (the app's reconnect, a programme's archive
# sought) plays on at its speed; another title, or after Stop, at normal.
assert p.play("http://h/movie/5.mkv", "Five", buffer_key="movie:5") and p.set_speed(1.75)
core.sets.clear()
assert p.play("http://h/movie/5.mkv", "Five", buffer_key="movie:5")
assert p.speed() == 1.75 and not [k for k, _v in core.sets if k == "speed"], core.sets
assert not p.speed_badge.isHidden()
p.stop()
core.sets.clear()
assert p.play("http://h/movie/5.mkv", "Five", buffer_key="movie:5")
assert p.speed() == 1.0 and ("speed", 1.0) in core.sets

# Never for a live channel: no entry, and nothing set.
p.set_seek_mode("live")
assert speed_menu()[1] is None and not p.set_speed(1.5) and p.speed() == 1.0
# A programme from the archive has it.
p.set_seek_mode("program")
assert speed_menu()[1] is not None and p.set_speed(2.0)
# Back to live on the same stream: normal speed at once.
p.set_seek_mode("timeline")
assert p.speed() == 1.0 and core.get("speed") == 1.0 and p.speed_badge.isHidden()
# A title with no length (a web stream, a station): none either.
p.set_seek_mode("vod")
core.duration = None
assert speed_menu()[1] is None
core.duration = 5400.0

# Locked (Watch together): there, greyed, saying why - and nothing changes.
p.speed_lock = lambda: tr("speed_together")
menu, act = speed_menu()
assert act is not None and not act.isEnabled() and act.toolTip() == tr("speed_together")
assert menu.toolTipsVisible()
assert not p.set_speed(1.5) and p.speed() == 1.0
assert p.set_speed(1.0)                      # normal is always to be had
p.speed_lock = None

# Stop: the pill goes.
p.set_speed(1.25)
assert not p.speed_badge.isHidden()
p.stop()
assert p.speed_badge.isHidden()
print("SPEED_OK", flush=True)
"""


def test_the_player_offers_it_checks_it_and_starts_every_stream_at_normal():
    pytest.importorskip("PyQt6.QtWidgets")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                         capture_output=True, text=True, timeout=180)
    assert "SPEED_OK" in out.stdout, out.stdout + out.stderr[-3000:]


class _Player:
    def __init__(self, offered=True, lock=""):
        self.speed_now = 1.0
        self.offered, self.lock = offered, lock
        self.said: list[str] = []

    def speed(self):
        return self.speed_now

    def speed_offered(self):
        return self.offered

    def speed_locked(self):
        return self.lock

    def set_speed(self, v):
        if v != 1.0 and (self.lock or not self.offered):
            return False
        self.speed_now = ps.snap(v)
        return True

    def speed_step(self, direction):
        target = 1.0 if direction == 0 else ps.step(self.speed_now, direction)
        return target if self.set_speed(target) else None

    def speed_label(self, v=None):
        return ps.label(self.speed_now if v is None else v)

    def show_number_entry(self, text, ms):
        self.said.append(text)


def _window(player, typing=False, room=None):
    from dopeiptv.ui.mw_player_tools import _PlayerToolsMixin
    w = SimpleNamespace(player=player, _typing=lambda: typing, _player_up=lambda: True,
                        _together_room=room)
    for name in ("_shortcut_speed", "_shortcut_speed_slower", "_shortcut_speed_faster",
                 "_shortcut_speed_normal", "_speed_lock_reason", "_tv_speed_tile",
                 "_tv_speed_next", "_player_tool_applies"):
        setattr(w, name, getattr(_PlayerToolsMixin, name).__get__(w))
    return w


def test_the_keys_step_say_and_respect_the_lock():
    from dopeiptv.i18n import tr
    p = _Player()
    w = _window(p)
    w._shortcut_speed_faster()
    w._shortcut_speed_faster()
    assert p.speed_now == 1.5 and p.said == ["1.25×", "1.5×"]
    w._shortcut_speed_normal()
    assert p.speed_now == 1.0 and p.said[-1] == tr("sc_speed_normal")
    w._shortcut_speed_slower()
    assert p.speed_now == 0.75
    # Typing in a field, or nothing to speed up: nothing.
    _window(p, typing=True)._shortcut_speed_faster()
    q = _Player(offered=False)
    _window(q)._shortcut_speed_faster()
    assert p.speed_now == 0.75 and q.speed_now == 1.0 and q.said == []
    # Locked: said why, nothing changes.
    r = _Player(lock=tr("speed_together"))
    _window(r)._shortcut_speed_faster()
    assert r.speed_now == 1.0 and r.said == [tr("speed_together")]
    # The window's lock is Watch together's room.
    assert _window(p, room=object())._speed_lock_reason() == tr("speed_together")
    assert _window(p)._speed_lock_reason() == ""


def test_tv_modes_tile_is_there_only_where_a_speed_is_offered():
    from dopeiptv.i18n import tr
    p = _Player()
    w = _window(p)
    assert w._tv_speed_tile() == (True, tr("opt_speed_normal"), True)
    w._tv_speed_next()
    assert p.speed_now == 1.25 and w._tv_speed_tile() == (True, "1.25×", True)
    assert _window(_Player(offered=False))._tv_speed_tile() == (False, "", False)
    locked = _Player(lock=tr("speed_together"))
    assert _window(locked)._tv_speed_tile() == (True, tr("speed_together"), False)
    _window(locked)._tv_speed_next()
    assert locked.speed_now == 1.0
    assert _window(None)._tv_speed_tile() == (False, "", False)


def test_the_palette_lists_its_keys_only_where_they_apply():
    from dopeiptv.ui.mw_player_tools import TOOL_ACTIONS
    assert {"speed_slower", "speed_faster", "speed_normal"} <= TOOL_ACTIONS
    assert TOOL_ACTIONS <= set(shortcut_keys.DEFAULTS)
    assert _window(_Player())._player_tool_applies("speed_faster")
    assert not _window(_Player(offered=False))._player_tool_applies("speed_faster")
    assert not _window(_Player(lock="x"))._player_tool_applies("speed_faster")
    w = _window(_Player())
    w._player_up = lambda: False
    assert not w._player_tool_applies("speed_faster")


def test_a_room_of_watch_together_puts_it_back_to_normal():
    import inspect

    from dopeiptv.ui.mw_together import _TogetherMixin
    src = inspect.getsource(_TogetherMixin._together_enter)
    assert src.index("together.Room(") < src.index("p.set_speed(play_speed.NORMAL)")
    from dopeiptv.ui.mw_build_detail import _BuildDetailMixin
    assert "self._player_tools_wire(self.player)" in inspect.getsource(
        _BuildDetailMixin._build_player)
