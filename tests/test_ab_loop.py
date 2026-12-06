"""Nerd: an A–B loop and one frame at a time.

Only while Nerd is on and for what can be sought (never a live channel):
the options menu's "Loop from here (A)", "…to here (B)" once the picture is
past A, "Stop looping"; mpv's ab-loop-a / ab-loop-b set and taken off, the
stretch shaded on the seek bars, every new stream without the last one's
loop (written only after one). The keys step a frame while paused. Their
rows in Settings show only while Nerd is on.
"""
from __future__ import annotations

import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from dopeiptv.core import shortcut_keys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_its_keys_are_mpvs_and_nerds_alone():
    assert shortcut_keys.DEFAULTS["frame_back"] == ","
    assert shortcut_keys.DEFAULTS["frame_next"] == "."
    assert shortcut_keys.NERD_ONLY == {"frame_back", "frame_next"}
    for sid in shortcut_keys.NERD_ONLY:
        assert shortcut_keys.reserved(shortcut_keys.DEFAULTS[sid]) is None


_CHILD = r"""
import os, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QMenu
app = QApplication.instance() or QApplication([])
s = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
from dopeiptv.core import nerd
from dopeiptv.i18n import tr
from dopeiptv.media.embedded import EmbeddedPlayer


class Core(dict):
    def __init__(self):
        super().__init__()
        for k, v in (("sets", []), ("cmds", []), ("pause", False), ("duration", 600.0),
                     ("playback_time", 100.0)):
            object.__setattr__(self, k, v)
    def __setitem__(self, k, v):
        self.sets.append((k, v))
        super().__setitem__(k, v)
    def __getattr__(self, name):
        return None
    def command(self, *a):
        self.cmds.append(a)
    def play(self, url):
        pass


nerd.install(s)
p = EmbeddedPlayer(settings=s)
core = Core()
p.video.mpv = core
assert p.play("http://h/movie/1.mkv", "One", buffer_key="movie:1")
MENUS = []


def loop_entries():
    menu = QMenu()
    MENUS.append(menu)
    p.populate_options_menu(menu)
    names = (tr("ab_from_here"), tr("ab_to_here"), tr("ab_stop"))
    return {a.text(): a for a in menu.actions() if a.text() in names}, [a.text() for a in menu.actions()]


# Nerd off: nothing, and the keys do nothing.
assert loop_entries()[0] == {} and not p.ab_loop_from_here()
object.__setattr__(core, "pause", True)
core.cmds.clear()
assert not p.frame_step(False) and core.cmds == []
s.setValue("nerd_enabled", "true")
nerd.install(s)
got, texts = loop_entries()
assert list(got) == [tr("ab_from_here")], got
# In the group of how it plays on, before the sleep timer.
assert texts.index(tr("ab_from_here")) + 1 == texts.index(tr("opt_sleep_timer")), texts
got[tr("ab_from_here")].trigger()
assert core.get("ab-loop-a") == 100.0 and p.seek._span == (100.0 / 600, None)
assert p.fs_seek._span == p.seek._span
got, _t = loop_entries()
assert tr("ab_to_here") not in got and tr("ab_stop") in got     # not past A yet
object.__setattr__(core, "playback_time", 160.0)
got, _t = loop_entries()
got[tr("ab_to_here")].trigger()
assert core.get("ab-loop-b") == 160.0 and p.seek._span == (100.0 / 600, 160.0 / 600)
# A after B: B goes.
object.__setattr__(core, "playback_time", 200.0)
assert p.ab_loop_from_here() and core.get("ab-loop-b") == "no" and p._ab_b is None
object.__setattr__(core, "playback_time", 260.0)
assert p.ab_loop_to_here()
got, _t = loop_entries()
got[tr("ab_stop")].trigger()
assert core.get("ab-loop-a") == "no" and core.get("ab-loop-b") == "no" and p.seek._span is None

# A new stream starts without the last one's loop - written once, then not.
assert p.ab_loop_from_here()
core.sets.clear()
assert p.play("http://h/movie/2.mkv", "Two", buffer_key="movie:2")
assert ("ab-loop-a", "no") in core.sets and ("ab-loop-b", "no") in core.sets
core.sets.clear()
assert p.play("http://h/movie/3.mkv", "Three", buffer_key="movie:3")
assert not [k for k, _v in core.sets if k.startswith("ab-loop")], core.sets
# Stop takes it off too.
assert p.ab_loop_from_here()
p.stop()
assert core.get("ab-loop-a") == "no" and p._ab_a is None

# Never for a live channel.
assert p.play("http://h/movie/3.mkv", "Three", buffer_key="movie:3")
p.set_seek_mode("live")
assert loop_entries()[0] == {} and not p.ab_loop_from_here() and not p.frame_step(False)
p.set_seek_mode("vod")

# One frame at a time, while paused.
object.__setattr__(core, "pause", False)
core.cmds.clear()
assert not p.frame_step(False) and core.cmds == []
object.__setattr__(core, "pause", True)
assert p.frame_step(False) and p.frame_step(True)
assert core.cmds == [("frame-step",), ("frame-back-step",)]
print("AB_OK", flush=True)
"""


def test_the_player_loops_marks_and_steps_only_with_nerd_and_a_length():
    pytest.importorskip("PyQt6.QtWidgets")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                         capture_output=True, text=True, timeout=180)
    assert "AB_OK" in out.stdout, out.stdout + out.stderr[-3000:]


@pytest.fixture(scope="module")
def app():
    pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_the_seek_bar_shades_the_loop_and_draws(app):
    from dopeiptv.media.seek_slider import _SeekSlider
    bar = _SeekSlider()
    bar.resize(300, 24)
    bar.set_span((0.25, 0.5))
    assert bar._span == (0.25, 0.5)
    bar.set_span((-1.0, 9.0))
    assert bar._span == (0.0, 1.0)
    bar.set_span((0.6, 0.2))                       # B before A: nothing before A
    assert bar._span == (0.6, 0.6)
    bar.set_span((0.3, None))
    assert not bar.grab().isNull()
    bar.set_span(None)
    assert bar._span is None and not bar.grab().isNull()


def test_the_keys_step_only_where_they_apply(app):
    from dopeiptv.ui.mw_player_tools import _PlayerToolsMixin
    asked = []
    p = SimpleNamespace(frame_step=lambda back: asked.append(back) or True,
                        ab_offered=lambda: True, _paused=True)
    w = SimpleNamespace(player=p, _typing=lambda: False, _player_up=lambda: True)
    for name in ("_shortcut_frame_back", "_shortcut_frame_next", "_player_tool_applies"):
        setattr(w, name, getattr(_PlayerToolsMixin, name).__get__(w))
    w._shortcut_frame_back()
    w._shortcut_frame_next()
    assert asked == [True, False]
    assert w._player_tool_applies("frame_next")
    p._paused = False
    assert not w._player_tool_applies("frame_next")
    w._typing = lambda: True
    w._shortcut_frame_next()
    assert asked == [True, False]


def test_their_rows_in_settings_show_only_while_nerd_is_on(app, tmp_path):
    from PyQt6.QtCore import QSettings
    from PyQt6.QtWidgets import QDialog

    from dopeiptv.core import nerd
    from dopeiptv.i18n import tr
    from dopeiptv.ui.settings_ui import SettingsPage
    from dopeiptv.ui.shortcuts import ShortcutEditor
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    try:
        for on in (False, True):
            s.setValue("nerd_enabled", "true" if on else "false")
            nerd.install(s)
            d = QDialog()
            page = SettingsPage("shortcuts", "Keys", "")
            card = page.card(tr("sc_title"))
            ShortcutEditor(card, "", d)
            rows = {w.label.text(): w for w, _t in card.rows if getattr(w, "label", None)}
            for sid in shortcut_keys.NERD_ONLY:
                assert rows[tr(shortcut_keys.LABELS[sid])].isHidden() is (not on), (sid, on)
            assert not rows[tr("sc_snapshot")].isHidden()
    finally:
        nerd.install(None)


def test_a_real_core_takes_the_loop_and_lets_it_go():
    try:
        import locale

        import mpv
        locale.setlocale(locale.LC_NUMERIC, "C")
        m = mpv.MPV(vo="null", ao="null", terminal=False, idle=True)
    except Exception as e:            # no libmpv on this machine
        pytest.skip(f"libmpv not here: {e}")
    try:
        m["ab-loop-a"] = 1.5
        m["ab-loop-b"] = 2.5
        assert m["ab-loop-a"] == 1.5 and m["ab-loop-b"] == 2.5
        m["ab-loop-a"] = "no"
        m["ab-loop-b"] = "no"
        assert m["ab-loop-a"] == "no" and m["ab-loop-b"] == "no"
    finally:
        m.terminate()
