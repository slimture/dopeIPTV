"""Nerd's display sync and motion interpolation told the screen's refresh
rate (ui/mw_display_fps.py): the render API's output tells mpv none, so
mpv fell back to audio sync and interpolation never engaged. With either
on, display-fps-override is the rate of the screen the picture is on, and
follows it; with both off it is put back, and for everyone else nothing is
ever told. Fake windows, screens and core - no GPU here."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from dopeiptv.core import nerd
from dopeiptv.ui import mw_display_fps as dfps

NAME, OLD = nerd.DISPLAY_FPS


class Signal:
    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)

    def disconnect(self, slot):
        if slot not in self.slots:
            raise TypeError("not connected")
        self.slots.remove(slot)

    def emit(self, *args):
        for slot in list(self.slots):
            slot(*args)


class Screen:
    def __init__(self, rate):
        self.rate = rate
        self.refreshRateChanged = Signal()

    def refreshRate(self):
        return self.rate


class Handle:
    def __init__(self, screen):
        self._screen = screen
        self.screenChanged = Signal()

    def screen(self):
        return self._screen

    def move_to(self, screen):
        self._screen = screen
        self.screenChanged.emit(screen)


class Core(dict):
    """A core that notes every option set; *refuses* names it has not."""

    def __init__(self, refuses=()):
        super().__init__()
        self.refuses = set(refuses)
        self.sets = []

    def __setitem__(self, key, value):
        if key in self.refuses:
            raise AttributeError(("mpv property does not exist", -8))
        self.sets.append((key, value))
        super().__setitem__(key, value)


class Settings(dict):
    def value(self, key, default=None):
        return self.get(key, default)


class Window(dfps._DisplayFpsMixin):
    def __init__(self, handle, core):
        self.handle = handle
        self._popout_win = None
        win = SimpleNamespace(windowHandle=lambda: self.handle)
        self.player = SimpleNamespace(window=lambda: win, video=SimpleNamespace(mpv=core),
                                      first_frame=Signal())


@pytest.fixture
def settings(monkeypatch):
    s = Settings(nerd_enabled="true")
    monkeypatch.setattr(nerd, "current", lambda: nerd.Nerd(s))
    return s


def _window(core=None, rate=59.94):
    screen = Screen(rate)
    w = Window(Handle(screen), core if core is not None else Core())
    w._dfps_arm()
    return w, screen


def test_nothing_is_told_with_neither_on(settings):
    w, screen = _window()
    core = w.player.video.mpv
    w.player.first_frame.emit(0.0)
    settings["nerd_enabled"] = "false"
    settings["nerd_video_sync"] = "display-resample"      # Nerd off: none of it applies
    w._dfps_sync()
    w.player.first_frame.emit(0.0)
    assert core.sets == []
    assert w.handle.screenChanged.slots == [] and screen.refreshRateChanged.slots == []


def test_display_sync_is_told_the_screens_rate(settings):
    settings["nerd_video_sync"] = "display-resample"
    w, screen = _window()
    core = w.player.video.mpv
    assert core.sets == [(NAME, 59.94)]
    w.player.first_frame.emit(0.0)                         # the same core and rate: once
    assert core.sets == [(NAME, 59.94)]
    assert w.handle.screenChanged.slots and screen.refreshRateChanged.slots


def test_it_follows_the_screen_and_its_rate(settings):
    settings["nerd_video_sync"] = "display-vdrop"
    w, first = _window()
    core = w.player.video.mpv
    other = Screen(144.0)
    w.handle.move_to(other)
    assert core[NAME] == 144.0
    assert first.refreshRateChanged.slots == [] and other.refreshRateChanged.slots
    other.rate = 120.0                                     # Nerd's refresh rate switched it
    other.refreshRateChanged.emit(120.0)
    assert core.sets == [(NAME, 59.94), (NAME, 144.0), (NAME, 120.0)]


def test_interpolation_alone_tells_it_too(settings):
    settings["nerd_interpolation"] = "true"
    w, _screen = _window(rate=50.0)
    assert w.player.video.mpv.sets == [(NAME, 50.0)]


def test_turned_off_it_is_put_back_and_nothing_followed(settings):
    settings["nerd_interpolation"] = "true"
    w, screen = _window()
    core = w.player.video.mpv
    settings["nerd_interpolation"] = "false"
    w._dfps_sync()                                         # Settings' commit
    assert core[NAME] == dfps.UNSET == 0.0
    assert w.handle.screenChanged.slots == [] and screen.refreshRateChanged.slots == []
    w.player.first_frame.emit(0.0)
    w._dfps_sync()
    assert core.sets == [(NAME, 59.94), (NAME, 0.0)]       # put back once, then nothing


def test_an_older_libmpv_takes_its_older_name(settings):
    settings["nerd_video_sync"] = "display-resample"
    w, _screen = _window(core=Core(refuses={NAME}))
    core = w.player.video.mpv
    assert core.sets == [(OLD, 59.94)]
    settings["nerd_video_sync"] = ""
    w._dfps_sync()
    assert core.sets == [(OLD, 59.94), (OLD, 0.0)]


def test_a_core_that_has_neither_is_no_error(settings):
    settings["nerd_video_sync"] = "display-resample"
    w, _screen = _window(core=Core(refuses={NAME, OLD}))
    w.player.first_frame.emit(0.0)
    settings["nerd_video_sync"] = ""
    w._dfps_sync()
    assert w.player.video.mpv.sets == []


def test_the_persons_own_option_is_theirs(settings):
    settings["nerd_video_sync"] = "display-resample"
    settings["nerd_mpv_options"] = "display-fps-override=50"
    w, _screen = _window()
    assert w.player.video.mpv.sets == []
    # Set by the app first, then typed by the person: never put back over it.
    settings["nerd_mpv_options"] = ""
    w._dfps_sync()
    core = w.player.video.mpv
    assert core.sets == [(NAME, 59.94)]
    settings["nerd_mpv_options"] = "override-display-fps=50"
    w._dfps_sync()
    assert core.sets == [(NAME, 59.94)]


def test_a_new_core_is_told_as_its_stream_begins(settings):
    settings["nerd_video_sync"] = "display-resample"
    w, _screen = _window()
    old = w.player.video.mpv
    new = Core()
    w.player.video.mpv = new                               # a fallback's surface, its own core
    w.player.first_frame.emit(0.0)
    assert new.sets == [(NAME, 59.94)] and old.sets == [(NAME, 59.94)]
    settings["nerd_video_sync"] = ""
    w._dfps_sync()
    assert old.sets == [(NAME, 59.94)] and new.sets[-1] == (NAME, 0.0)


def test_the_pop_outs_screen_while_the_picture_is_popped_out(settings):
    settings["nerd_video_sync"] = "display-resample"
    w, _screen = _window()
    core = w.player.video.mpv
    pop_handle = Handle(Screen(75.0))
    w._popout_win = SimpleNamespace(windowHandle=lambda: pop_handle)
    w._dfps_sync()
    assert core[NAME] == 75.0 and pop_handle.screenChanged.slots
    assert w.handle.screenChanged.slots == []              # the main window no longer followed
    w._popout_win = None
    w._dfps_sync()
    assert core[NAME] == 59.94 and pop_handle.screenChanged.slots == []


def test_no_rate_no_window_no_core(settings):
    settings["nerd_video_sync"] = "display-resample"
    w, _screen = _window(rate=0.0)                         # a screen that says none
    assert w.player.video.mpv.sets == []
    w.handle = None                                        # not shown yet
    w._dfps_sync()
    w.player.video.mpv = None
    w._dfps_sync()
    assert dfps.screen_rate(Screen(float("nan"))) is None
    assert dfps.screen_rate(Screen(5000.0)) is None
    assert dfps.screen_rate(Screen(59.94006)) == 59.94
    assert dfps.screen_rate(None) is None


def test_display_fps_wanted():
    s = Settings()
    n = nerd.Nerd(s)
    assert not n.display_fps_wanted()
    s["nerd_video_sync"] = "display-resample"
    assert not n.display_fps_wanted()                      # Nerd off
    s["nerd_enabled"] = "true"
    assert n.display_fps_wanted()
    s["nerd_video_sync"] = "audio"
    assert not n.display_fps_wanted()
    s["nerd_interpolation"] = "true"
    assert n.display_fps_wanted()
    s["nerd_mpv_options"] = "display-fps-override=60"
    assert not n.display_fps_wanted()
    assert n.typed_keys() == {"display-fps-override"} and not n.typed_tls()


def test_real_qt_windows_and_screens(settings, monkeypatch):
    """Qt's own QWindow and QScreen: the signals take the slot, a gone
    window is let go of without an error."""
    pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtCore import QCoreApplication, QEvent
    from PyQt6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication([])
    settings["nerd_video_sync"] = "display-resample"
    widget = QWidget()
    widget.show()
    app.processEvents()
    core = Core()
    w = Window(None, core)
    w.player.window = lambda: widget
    calls = []
    real = w._dfps_sync

    def counted(*args):
        calls.append(args)
        real(*args)
    w._dfps_sync = counted                                 # what the signals are given
    w._dfps_arm()
    rate = dfps.screen_rate(widget.windowHandle().screen())
    if rate is not None:
        assert core.sets == [(NAME, rate)]
    assert w._dfps_window is widget.windowHandle()
    pop = QWidget()
    pop.show()
    app.processEvents()
    w._popout_win = pop
    w._dfps_sync()
    assert w._dfps_window is pop.windowHandle()
    before = len(calls)
    main = widget.windowHandle()
    main.screenChanged.emit(main.screen())                 # let go of: not heard
    assert len(calls) == before
    pop.windowHandle().screenChanged.emit(pop.windowHandle().screen())
    assert len(calls) == before + 1
    pop.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    w._popout_win = None
    w._dfps_sync()                                         # the gone one's signal: no error
    assert w._dfps_window is widget.windowHandle()
    settings["nerd_video_sync"] = ""
    w._dfps_sync()
    assert w._dfps_window is None and w._dfps_screen is None
    widget.deleteLater()
    app.processEvents()


def test_the_window_wires_it():
    """Armed with the window, asked again on Settings' commit and as the
    picture pops out or comes back; never a timer of its own."""
    import inspect

    pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.ui import main_window, mw_popout, mw_settings
    assert issubclass(main_window.MainWindow, dfps._DisplayFpsMixin)
    assert "self._dfps_arm()" in inspect.getsource(main_window.MainWindow.__init__)
    commit = inspect.getsource(mw_settings._SettingsMixin._settings_commit)
    assert commit.index("self._nerd_to_player()") < commit.index("self._dfps_sync()")
    for fn in (mw_popout._PopoutMixin._toggle_popout, mw_popout._PopoutMixin._exit_popout):
        assert '"_dfps_soon"' in inspect.getsource(fn), fn.__name__
    src = inspect.getsource(dfps)
    assert "QTimer(" not in src and "singleShot(0, self._dfps_sync)" in src


def test_a_whole_rate_windows_rounds_down_is_the_screens_real_one():
    from types import SimpleNamespace
    from dopeiptv.ui import mw_display_fps as d
    rate = lambda r: d.screen_rate(SimpleNamespace(refreshRate=lambda: r))
    assert rate(59) == 59.94 and rate(23) == 23.976 and rate(29) == 29.97
    assert rate(60) == 60 and rate(59.94) == 59.94 and rate(144) == 144
