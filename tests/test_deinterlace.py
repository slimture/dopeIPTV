"""Deinterlacing: Automatic by default (the app's own player touches only
pictures really sent as two fields), Always or Off. A key never written
reads as Automatic, the old switch's "true" as Always and "false" as Off; a
channel's own Nerd setting keeps winning, with the same three choices;
multiview's cells never deinterlaced by it.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

from dopeiptv.core import channel_prefs
from dopeiptv.core import deinterlace as di
from dopeiptv.media.players import throwaway_mpv
from tests.own_player import CLIP, needs_player

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_what_a_stored_value_means():
    assert di.DEFAULT == di.AUTO
    assert di.mode(None) == di.AUTO                  # never written: Automatic
    assert di.mode("true") == di.ALWAYS and di.mode(True) == di.ALWAYS   # the old switch on
    assert di.mode("false") == di.OFF and di.mode(False) == di.OFF       # the old switch off
    assert di.mode("auto") == di.AUTO
    assert di.mode("x") == di.AUTO and di.mode("") == di.AUTO
    assert [di.stored(m) for m in di.MODES] == ["auto", "true", "false"]
    assert [di.mode(di.stored(m)) for m in di.MODES] == list(di.MODES)
    assert [di.player_value(m) for m in di.MODES] == ["auto", "yes", "no"]
    assert di.words(di.AUTO, True) == "auto - on" and di.words(di.OFF) == "off"


def test_a_channels_own_has_the_same_three():
    assert channel_prefs.DEINT == ("auto", "on", "off")
    assert channel_prefs.deinterlace({"deint": "auto"}, di.OFF) == di.AUTO
    assert channel_prefs.deinterlace({"deint": "on"}, di.AUTO) == di.ALWAYS
    assert channel_prefs.deinterlace({"deint": "off"}, di.AUTO) == di.OFF
    assert channel_prefs.deinterlace({}, di.ALWAYS) == di.ALWAYS


@pytest.fixture(scope="module")
def app():
    widgets = pytest.importorskip("PyQt6.QtWidgets")
    return widgets.QApplication.instance() or widgets.QApplication([])


def test_the_channels_dialog_offers_them(app):
    from dopeiptv.ui.dialogs import ChannelSettingsDialog
    d = ChannelSettingsDialog(None, "TV4 HD", {"deint": "auto"})
    assert [d.deint.itemData(i) for i in range(d.deint.count())] == ["", "auto", "on", "off"]
    assert d.choice() == {"deint": "auto"}


class _Player:
    """The player's deinterlacing alone, on a real core."""
    _deint_choice = di.OFF


def _bound(p, name):
    from dopeiptv.media.embedded import EmbeddedPlayer
    return getattr(EmbeddedPlayer, name).__get__(p)


@needs_player
def test_the_apps_own_player_takes_all_three():
    m = throwaway_mpv()
    try:
        apply = _bound(_Player(), "_apply_deinterlace")
        for choice, told in ((di.AUTO, "auto"), (di.ALWAYS, "yes"), (di.OFF, "no"), (di.AUTO, "auto")):
            apply(m, choice)
            assert m["deinterlace"] == told
        # And it plays with it: a picture not sent as fields is left as it is.
        m["keep-open"] = "yes"
        m.play(CLIP)
        end = time.monotonic() + 10
        while m.width is None or m.time_pos is None:
            assert time.monotonic() < end, "no picture"
            time.sleep(0.02)
        assert not m.deinterlace_active
        apply(m, di.ALWAYS)
        assert m.deinterlace_active
    finally:
        m.terminate()


_CHILD = r"""
import os, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])
s = QSettings(os.path.join(tempfile.mkdtemp(), "s.ini"), QSettings.Format.IniFormat)
from dopeiptv.media.embedded import EmbeddedPlayer


class Core(dict):
    def __getattr__(self, name):
        return None
    def command(self, *a):
        pass
    def play(self, url):
        pass


p = EmbeddedPlayer(settings=s)
core = Core()
p.video.mpv = core
p.apply_default_options()
assert core["deinterlace"] == "auto", core.get("deinterlace")      # never written: Automatic
s.setValue("video_deinterlace", "false")
p.apply_default_options()
assert core["deinterlace"] == "no"                                 # Off chosen
s.setValue("video_deinterlace", "auto")
p.apply_default_options()
assert core["deinterlace"] == "auto"                               # Automatic chosen
s.setValue("video_deinterlace", "true")
p.apply_default_options()
assert core["deinterlace"] == "yes"                                # the old switch on
s.setValue("video_deinterlace", "false")
p.apply_default_options()
assert core["deinterlace"] == "no"                                 # the old switch off
s.setValue("video_deinterlace", "auto")
# A channel's own (Nerd) wins, its old "on" and "off" as before.
p._chan_own = {"deint": "off"}
p.apply_default_options()
assert core["deinterlace"] == "no"
s.remove("video_deinterlace")
p._chan_own = {"deint": "on"}
p.apply_default_options()
assert core["deinterlace"] == "yes"
p._chan_own = {"deint": "auto"}
p.apply_default_options()
assert core["deinterlace"] == "auto"
p._chan_own = {}
s.setValue("video_deinterlace", "false")
p.apply_default_options()
assert p.deint_words() == "off"
s.remove("video_deinterlace")
# The options menu's Video > Deinterlace: the three, the mode chosen checked.
from PyQt6.QtWidgets import QMenu
from dopeiptv.i18n import tr


kept = []


def deint_menu():
    menu = QMenu()
    kept.append(menu)
    p.populate_options_menu(menu)
    video = next(a.menu() for a in menu.actions()
                 if a.menu() and a.text().split("\t")[0] == tr("opt_video"))
    sub = next(a.menu() for a in video.actions()
               if a.menu() and a.text() == tr("setting_deinterlace"))
    return sub.actions()


got = deint_menu()
assert [a.text() for a in got] == [tr("option_deint_auto"), tr("option_deint_always"),
                                   tr("option_off")], [a.text() for a in got]
assert [a.isChecked() for a in got] == [True, False, False]        # never written: Automatic
s.setValue("video_deinterlace", "true")
assert [a.isChecked() for a in deint_menu()] == [False, True, False]
deint_menu()[2].trigger()                                          # Off picked
assert s.value("video_deinterlace") == "false"
assert [a.isChecked() for a in deint_menu()] == [False, False, True]
deint_menu()[0].trigger()                                          # Automatic picked
assert s.value("video_deinterlace") == "auto"
assert [a.isChecked() for a in deint_menu()] == [True, False, False]
print("DEINT_OK", flush=True)
"""


def test_the_player_reads_the_three():
    pytest.importorskip("PyQt6.QtWidgets")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                         capture_output=True, text=True, timeout=180)
    assert "DEINT_OK" in out.stdout, out.stdout + out.stderr[-3000:]


def test_multiview_cells_are_never_deinterlaced_by_it():
    # Twice the frames in every cell: a cell has no deinterlacing of its own,
    # so mpv's default ("no") is what it gets.
    for name in ("multiview_cell.py", "multiview_window.py", "mw_multiview.py"):
        with open(os.path.join(_REPO_ROOT, "dopeiptv", "ui", name), encoding="utf-8") as f:
            assert "deinterlace" not in f.read(), name
