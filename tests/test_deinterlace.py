"""Deinterlacing: Off by default, Automatic (mpv's "auto": only frames
flagged interlaced) or Always. A key never written reads as Off - nothing
changes for anyone who does not choose it -, the old switch's "true" as
Always and "false" as Off; a libmpv that refuses "auto" gets "no" in its
place unless Always was chosen - found out once per core, said in the log
once, never a play that fails for it; a channel's own Nerd setting keeps
winning, with the same three choices; the filter's trouble said in the log,
the picture playing on; multiview's cells never deinterlaced by it.
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from dopeiptv.core import channel_prefs
from dopeiptv.core import deinterlace as di

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_what_a_stored_value_means():
    assert di.DEFAULT == di.OFF
    assert di.mode(None) == di.OFF                   # never written: Off, as before
    assert di.mode("true") == di.ALWAYS and di.mode(True) == di.ALWAYS   # the old switch on
    assert di.mode("false") == di.OFF and di.mode(False) == di.OFF       # the old switch off
    assert di.mode("auto") == di.AUTO
    assert di.mode("x") == di.OFF and di.mode("") == di.OFF
    assert [di.stored(m) for m in di.MODES] == ["auto", "true", "false"]
    assert [di.mode(di.stored(m)) for m in di.MODES] == list(di.MODES)
    assert [di.mpv_value(m) for m in di.MODES] == ["auto", "yes", "no"]
    assert [di.mpv_value(m, takes_auto=False) for m in di.MODES] == ["no", "yes", "no"]
    assert di.words(di.AUTO, True) == "auto - on" and di.words(di.OFF) == "off"
    assert "no auto" in di.words(di.AUTO, takes_auto=False)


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


def _libmpv():
    try:
        import locale

        import mpv
        locale.setlocale(locale.LC_NUMERIC, "C")
        return mpv.MPV(vo="null", ao="null", terminal=False)
    except Exception as e:            # no libmpv on this machine
        pytest.skip(f"libmpv not here: {e}")


class _Player:
    """The player's deinterlacing alone, on a real core."""
    DEINT_SAID_MAX = 5

    def __init__(self):
        self._deint_core = (None, None)
        self._deint_choice = di.OFF
        self._deint_said = 0


def _bound(p, name):
    from dopeiptv.media.embedded import EmbeddedPlayer
    return getattr(EmbeddedPlayer, name).__get__(p)


def test_a_real_core_that_refuses_auto_gets_no_found_once(caplog):
    m = _libmpv()
    try:
        p = _Player()
        for name in ("_deint_ear", "_deint_takes", "_deint_hears"):
            setattr(p, name, _bound(p, name))
        apply = _bound(p, "_apply_deinterlace")
        with caplog.at_level(logging.INFO, logger="dopeiptv"):
            apply(m, di.AUTO)
            apply(m, di.AUTO)
        said = [r for r in caplog.records if "automatic deinterlacing" in r.getMessage()]
        if p._deint_takes(m) is True:
            # A libmpv that has it (the bundles' 0.42, Windows' builds).
            assert m["deinterlace"] == "auto" and not said
        else:
            # This machine's 0.37: refused, "no" in its place, said once.
            assert p._deint_takes(m) is False and m["deinterlace"] in (False, "no")
            assert len(said) == 1
        apply(m, di.ALWAYS)
        assert m["deinterlace"] in (True, "yes")
        apply(m, di.OFF)
        assert m["deinterlace"] in (False, "no")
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
    refuse_auto = False
    def __setitem__(self, k, v):
        if k == "deinterlace" and v == "auto" and self.refuse_auto:
            raise TypeError("invalid value")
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
p.apply_default_options()
assert core["deinterlace"] == "no", core.get("deinterlace")        # never written: Off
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
# A core that refuses "auto": "no", and the play goes on.
old = Core()
old.refuse_auto = True
p.video.mpv = old
s.setValue("video_deinterlace", "auto")
assert p.play("http://h/live/1.ts", "One", buffer_key="live:1")
assert old["deinterlace"] == "no" and p._deint_takes(old) is False
s.setValue("video_deinterlace", "true")
p.apply_default_options()
assert old["deinterlace"] == "yes"                                 # Always: what was chosen
s.setValue("video_deinterlace", "auto")
p.apply_default_options()
assert old["deinterlace"] == "no"
assert "no auto" in p.deint_words()
s.remove("video_deinterlace")
p.apply_default_options()
assert old["deinterlace"] == "no" and p.deint_words() == "off"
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
assert [a.isChecked() for a in got] == [False, False, True]        # never written: Off
s.setValue("video_deinterlace", "true")
assert [a.isChecked() for a in deint_menu()] == [False, True, False]
deint_menu()[0].trigger()                                          # Automatic picked
assert s.value("video_deinterlace") == "auto"
assert [a.isChecked() for a in deint_menu()] == [True, False, False]
print("DEINT_OK", flush=True)
"""


def test_the_player_reads_the_three_and_falls_back_quietly():
    pytest.importorskip("PyQt6.QtWidgets")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                         capture_output=True, text=True, timeout=180)
    assert "DEINT_OK" in out.stdout, out.stdout + out.stderr[-3000:]


def test_what_is_the_filters_word():
    # The chain, the filter that puts it in, the wrapper that makes bwdif or
    # vavpp - libmpv 0.37's own prefix for "Creating filter 'vavpp' failed."
    for prefix in ("vf", "user_filter_wrapper", "userdeint", "vf/userdeint", "VAVPP"):
        assert di.about_filter(prefix), prefix
    assert di.about_filter("cplayer", "Could not insert deinterlacing filter")
    assert di.about_filter("ffmpeg", "bwdif: invalid size")
    for prefix, text in (("cplayer", "No video or audio streams selected."),
                         ("ffmpeg/video", "error while decoding MB 3 4"),
                         ("ao/pulse", "underrun"), ("", ""), (None, None)):
        assert not di.about_filter(prefix, text), (prefix, text)
    assert not di.about_filter("lavf", "x" * 1_000_000 + "deinterlac")   # read bounded


class _Core:
    """A core's log, as python-mpv hands it over."""

    def __init__(self):
        self.level = None
        self.ears = []
        self.props = {}

    def event_callback(self, kind):
        assert kind == "log-message"

        def add(fn):
            self.ears.append(fn)
            return fn
        return add

    def set_loglevel(self, level):
        self.level = level

    def __setitem__(self, k, v):
        self.props[k] = v

    def say(self, level, prefix, text):
        for ear in self.ears:
            ear(SimpleNamespace(data=SimpleNamespace(level=level, prefix=prefix, text=text)))


def test_the_filters_trouble_is_said_and_the_picture_plays_on(caplog):
    p = _Player()
    for name in ("_deint_ear", "_deint_takes", "_deint_hears"):
        setattr(p, name, _bound(p, name))
    apply = _bound(p, "_apply_deinterlace")
    m = _Core()
    apply(m, di.OFF)
    assert m.ears == [] and m.level is None          # Off: the core told nothing new
    with caplog.at_level(logging.WARNING, logger="dopeiptv"):
        apply(m, di.ALWAYS)
        apply(m, di.ALWAYS)
        assert len(m.ears) == 1 and m.level == "error"   # one ear a core
        m.say("error", "user_filter_wrapper", "Creating filter 'vavpp' failed.")
        m.say("error", "cplayer", "Something else entirely")
        m.say("info", "vf", "[userdeint] 1920x1080 vaapi")
        for _ in range(20):
            m.say("error", "vf", "Could not insert deinterlacing filter")
        said = [r.getMessage() for r in caplog.records if "deinterlace: mpv" in r.getMessage()]
        assert len(said) == _Player.DEINT_SAID_MAX       # bounded
        assert "vavpp" in said[0] and "plays on" in said[0]
        assert not any("Something else" in w for w in said)
        caplog.clear()
        apply(m, di.OFF)                                 # quiet again
        assert m.level == "no" and m.props["deinterlace"] == "no"
        m.say("error", "vf", "Could not insert deinterlacing filter")
        assert not caplog.records
    # A ClearKey stream listened to keeps the core loud (media/key_watch.py).
    m2 = _Core()
    apply(m2, di.AUTO)
    p._kw_loud = True
    apply(m2, di.OFF)
    assert m2.level == "error"
    # A core that takes no ear, or fails as it is told: nothing raised.
    apply(SimpleNamespace(), di.AUTO)
    apply(None, di.ALWAYS)


def test_a_real_core_hears_the_filters_wrapper(caplog):
    # libmpv's own words for a deinterlacer it could not make reach the log;
    # and with the filter in, the picture plays.
    m = _libmpv()
    try:
        p = _Player()
        for name in ("_deint_ear", "_deint_takes", "_deint_hears"):
            setattr(p, name, _bound(p, name))
        with caplog.at_level(logging.WARNING, logger="dopeiptv"):
            _bound(p, "_apply_deinterlace")(m, di.ALWAYS)
            m["vf"] = "vavpp"               # VA-API's deinterlacer with no VA-API here
            m.play("av://lavfi:testsrc=duration=2:size=320x240:rate=25")
            for _ in range(80):
                if any("vavpp" in r.getMessage() for r in caplog.records):
                    break
                import time
                time.sleep(0.05)
        said = [r.getMessage() for r in caplog.records if "deinterlace: mpv" in r.getMessage()]
        if not said:
            pytest.skip("this libmpv cannot open lavfi's test picture")
        assert "vavpp" in said[0]
        m["vf"] = ""
        m.play("av://lavfi:testsrc=duration=2:size=320x240:rate=25")
        m.wait_for_playback(timeout=10)       # deinterlaced, it plays
        assert m["deinterlace"] in (True, "yes")
    finally:
        m.terminate()


def test_multiview_cells_are_never_deinterlaced_by_it():
    # Twice the frames in every cell: a cell has no deinterlacing of its own,
    # so mpv's default ("no") is what it gets.
    for name in ("multiview_cell.py", "multiview_window.py", "mw_multiview.py"):
        with open(os.path.join(_REPO_ROOT, "dopeiptv", "ui", name), encoding="utf-8") as f:
            assert "deinterlace" not in f.read(), name


def test_the_player_holds_no_core_for_its_deinterlacing():
    # Every other ear of the player keeps a core by its weakref: one held
    # past its shutdown is what crashes libmpv as the app closes.
    import gc
    import weakref

    class Core(dict):
        def event_callback(self, *names):
            return lambda fn: fn

        def set_loglevel(self, level):
            self["level"] = level

    p = _Player()
    for name in ("_deint_ear", "_deint_takes", "_deint_hears"):
        setattr(p, name, _bound(p, name))
    core = Core()
    _bound(p, "_apply_deinterlace")(core, di.AUTO)
    assert core["deinterlace"] == "auto" and p._deint_takes(core) is True
    assert p._deint_hears(core) and core["level"] == "error"
    gone = weakref.ref(core)
    del core
    gc.collect()
    assert gone() is None
    other = Core()
    assert p._deint_takes(other) is None and not p._deint_hears(other)
