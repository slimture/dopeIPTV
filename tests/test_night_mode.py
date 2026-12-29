"""Night mode for the sound: a word of the player's own.

That it is written only when the state changes (an ordinary play with night
mode off touches nothing), that a core made after the choice gets it at its
first play, that it never touches the sound track chosen, the options menu's
switch, the key, and the setting - and the player taking it while it plays.
"""
from __future__ import annotations

import inspect
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from dopeiptv.core import night_mode as nm
from dopeiptv.core import shortcut_keys
from tests.own_player import CLIP, playing_core, plays, until

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _Settings(dict):
    def value(self, key, default=None):
        return self.get(key, default)

    def setValue(self, key, value):  # noqa: N802 - Qt's name
        self[key] = value


class FakeCore(dict):
    """What is written to the player, in order."""

    def __init__(self, **options):
        super().__init__({"night-mode": "no", **options})
        self.writes: list[tuple] = []

    def __setitem__(self, name, value):
        self.writes.append((name, value))
        super().__setitem__(name, value)

    @property
    def aid(self):
        return self["aid"]

    @aid.setter
    def aid(self, value):
        raise AssertionError("night mode chooses no sound track")


def test_the_setting_is_off_unless_turned_on():
    s = _Settings()
    assert not nm.enabled(s) and not nm.enabled(None)
    nm.store(s, True)
    assert s[nm.KEY] == "true" and nm.enabled(s)
    nm.store(s, False)
    assert not nm.enabled(s)


def test_on_and_off_and_a_player_that_is_gone():
    m = FakeCore()
    assert nm.apply(m, True) and nm.is_on(m)
    assert nm.apply(m, False) and not nm.is_on(m)
    assert not nm.apply(None, True)                    # never raises


def _player(core, settings=None, on=False):
    """The player's night mode as its methods see it, without a GL surface."""
    from dopeiptv.media.embedded import EmbeddedPlayer
    told = []
    p = SimpleNamespace(video=SimpleNamespace(mpv=core), _settings=settings,
                        _night_on=on, _night_core=None, _night_now=False,
                        current_url="http://h/live/1.ts",
                        night_mode_changed=SimpleNamespace(emit=told.append))
    for name in ("set_night_mode", "toggle_night_mode", "_sync_night"):
        setattr(p, name, getattr(EmbeddedPlayer, name).__get__(p))
    return p, told


def test_the_player_is_written_to_only_when_night_mode_changes():
    pytest.importorskip("PyQt6.QtWidgets")
    core = FakeCore()
    p, _told = _player(core)
    p._sync_night()                       # every play(): off, never on
    assert core.writes == []              # the core is not touched at all
    p.set_night_mode(True)
    assert core.writes == [("night-mode", "yes")]
    for _play in range(3):                # channel changes, the rewind buffer
        p._sync_night()
    assert len(core.writes) == 1          # it holds from stream to stream
    p.set_night_mode(False)
    p._sync_night()
    assert core.writes[1:] == [("night-mode", "no")]


def test_a_core_made_after_the_choice_gets_it_at_its_first_play():
    pytest.importorskip("PyQt6.QtWidgets")
    p, _told = _player(None, on=True)
    p.set_night_mode(True)                # no core yet (its GL surface is lazy)
    for core in (FakeCore(), FakeCore()):  # its first, and one after a rebuild
        p.video.mpv = core
        p._sync_night()
        assert core.writes == [("night-mode", "yes")]


def test_the_menu_and_key_toggle_remember_and_tell():
    pytest.importorskip("PyQt6.QtWidgets")
    s = _Settings()
    core = FakeCore()
    p, told = _player(core, s)
    assert p.toggle_night_mode() is True
    assert s[nm.KEY] == "true" and nm.is_on(core) and told == [True]
    assert p.toggle_night_mode() is False
    assert s[nm.KEY] == "false" and not nm.is_on(core) and told == [True, False]
    # Settings switches it through the same way (it stores the key itself).
    p.set_night_mode(True)
    assert told == [True, False, True] and s[nm.KEY] == "false"


def test_the_window_says_it_once_however_it_was_switched():
    pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.i18n import tr
    from dopeiptv.ui.mw_shortcuts import _ShortcutsMixin
    said, status = [], []
    p, _told = _player(FakeCore(), _Settings())
    p.isVisible = lambda: True
    p.show_number_entry = lambda text, ms: said.append(text)
    w = SimpleNamespace(player=p, _typing=lambda: False, _flash_status=status.append)
    for name in ("_shortcut_night_mode", "_night_mode_told", "_night_say"):
        setattr(w, name, getattr(_ShortcutsMixin, name).__get__(w))
    p.night_mode_changed = SimpleNamespace(emit=w._night_mode_told)
    w._shortcut_night_mode()                  # the key
    assert said == [tr("night_on")]           # once, not twice
    p.toggle_night_mode()                     # the player's menu
    p.set_night_mode(True)                    # Settings
    assert said == [tr("night_on"), tr("night_off"), tr("night_on")] and status == []
    p.current_url = None                      # no picture: the status line
    p.set_night_mode(False)
    assert status == [tr("night_off")]
    # The window hears it from the player (its part of the window's
    # build, ui/mw_build_detail.py).
    from dopeiptv.ui.main_window import MainWindow
    src = inspect.getsource(MainWindow._build_player)
    assert "night_mode_changed.connect(self._night_mode_told)" in src


def test_every_play_puts_it_on_its_core_before_the_stream_opens():
    pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.media.embedded import EmbeddedPlayer
    src = inspect.getsource(EmbeddedPlayer.play)
    assert src.index("self._sync_night()") < src.index("self._play_load(")
    load = inspect.getsource(EmbeddedPlayer._play_load)
    assert "opened = _opened_for(m, source or url)" in load and "m.play(opened)" in load
    # The video side is never part of it.
    night = inspect.getsource(EmbeddedPlayer._sync_night) + inspect.getsource(nm)
    for prop in ("visualizer", '"vf"', '"vid"', '"hwdec"', '"video'):
        assert prop not in night, prop


def test_its_key_is_n_and_rebindable():
    assert shortcut_keys.DEFAULTS["night_mode"] == "N"
    from dopeiptv.i18n import _STRINGS
    assert _STRINGS[shortcut_keys.LABELS["night_mode"]]["en"]
    over, lost = shortcut_keys.assign({}, "night_mode", "Ctrl+Alt+N")
    assert shortcut_keys.effective(over)["night_mode"] == "Ctrl+Alt+N" and not lost


_CHILD = r"""
import os, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QMenu
app = QApplication.instance() or QApplication([])
s = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
from dopeiptv.core import night_mode as nm
from dopeiptv.i18n import tr
from dopeiptv.media import embedded
from dopeiptv.media.embedded import EmbeddedPlayer
p = EmbeddedPlayer(settings=s)
p.night_key = lambda: "N"
menu = QMenu()
p.populate_options_menu(menu)
acts = [a for a in menu.actions() if a.text().split("\t")[0] == tr("night_mode")]
assert len(acts) == 1, [a.text() for a in menu.actions()]
act = acts[0]
assert act.isCheckable() and not act.isChecked() and act.text().endswith("\tN")
told = []
p.night_mode_changed.connect(told.append)
act.trigger()
assert s.value(nm.KEY) == "true" and p.night_mode_on() and told == [True]
menu2 = QMenu()
p.populate_options_menu(menu2)
assert [a for a in menu2.actions() if a.text().startswith(tr("night_mode"))][0].isChecked()
# A player made with it on starts with it on.
assert EmbeddedPlayer(settings=s).night_mode_on()
print("NIGHT_OK", flush=True)
"""


def test_the_options_menu_has_the_switch():
    pytest.importorskip("PyQt6.QtWidgets")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                         capture_output=True, text=True, timeout=120)
    assert "NIGHT_OK" in out.stdout, out.stdout + out.stderr[-3000:]


def test_the_player_takes_and_drops_it_beside_the_equaliser():
    """(What night mode does to the sound is measured in the player's own
    tests.)"""
    m = playing_core()
    try:
        m["equalizer"] = "3,0,0,0,0,0,0,0,0,0"
        m.play(CLIP)
        assert plays(m)
        assert not nm.is_on(m)
        assert nm.apply(m, True) and nm.is_on(m) and m.aid
        assert nm.apply(m, False) and not nm.is_on(m) and m.aid
        assert m["equalizer"] == "3,0,0,0,0,0,0,0,0,0"
    finally:
        m.terminate()


def test_a_sound_track_turned_off_stays_off_with_night_mode_on():
    """Night mode switched, the stream sought in and the next one opened:
    none of it brings back a sound the person turned off."""
    pytest.importorskip("PyQt6.QtWidgets")
    m = playing_core()
    begun = []
    m.event_callback("playback-restart")(lambda _e: begun.append(1))
    p, _told = _player(m)
    try:
        m.play(CLIP)
        assert plays(m)
        m["aid"] = "no"
        p.set_night_mode(True)
        seen = len(begun)
        m.command("seek", 0.5, "absolute")
        assert until(lambda: len(begun) > seen)
        for on in (False, True):
            p.set_night_mode(on)
            p._sync_night()
        assert not until(lambda: m._wish("aid") != "no", 0.5) and nm.is_on(m)
    finally:
        m.terminate()
