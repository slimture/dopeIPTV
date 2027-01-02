"""The picture shown by the player's own thread (media/show_thread.py): what
the window's thread tells it, and in what order. The player's `Show` is stood
in for here; the real one plays in tests/test_fullscreen_wayland.py."""
from __future__ import annotations

import os
import threading
import time
from types import SimpleNamespace as NS

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication

from dopeiptv.core import video_mode
from dopeiptv.media import show_thread, video_macos as vm, video_thread as vt
from dopeiptv.media.video_thread import _Target
from tests.test_video_macos import _make as mac_context, _QWindow

app = QApplication.instance() or QApplication([])


class Show:
    """dopeplayer.Show: what it was told, in order."""

    def __init__(self):
        self.told, self.busy, self.running = [], False, 1
        self.count, self.gap, self.waits, self.in_hdr = 0, 0.0, 0.0, 0

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return lambda *args: self.told.append((name, *args))

    def window(self, handle, _ms=1000):
        self.told.append(("window", handle))
        return not self.busy

    def pause(self, _ms=1000):
        if not self.busy:
            self.told.append(("pause",))
        return not self.busy

    @property
    def numbers(self):
        gap, self.gap = self.gap, 0.0
        return NS(shown=self.count, waiting_ms=self.waits, longest_ms=gap, late_ms=1.0, lock_ms=2.0,
                  draw_ms=3.0, upload_ms=2.0, swap_ms=4.0, running=self.running, hdr=self.in_hdr)

    def names(self):
        return [each[0] for each in self.told]


class Core:
    def __init__(self):
        self.shows, self.size, self.pace = [], None, (1, 20.0)

    def picture_to(self, show):
        self.shows.append(show)

    def picture_size(self, *size):
        self.size = size

    def picture_pace(self):
        return self.pace


@pytest.fixture
def made(monkeypatch):
    show, core = Show(), Core()
    monkeypatch.setattr(show_thread.ShowRenderer, "_make", staticmethod(lambda gl, fmt: show))
    r = show_thread.ShowRenderer(core, "test", vt._Told())
    r._timer.stop()
    yield r, show, core
    show.busy = False
    r.finish()


def test_the_size_is_told_before_the_window_and_the_window_only_when_it_is_another(made):
    r, show, core = made
    one, two = _QWindow(0xA), _QWindow(0xB)
    r.set_target(_Target(one, 640, 360, True))
    assert show.told == [("size", 640, 360), ("window", 0xA), ("redraw",)] and core.size == (640, 360)
    show.told.clear()
    r.set_target(_Target(one, 800, 450, True))
    assert show.told == [("size", 800, 450), ("redraw",)]
    show.told.clear()
    r.set_target(_Target(two, 800, 450, True))
    assert ("window", 0xB) in show.told
    show.told.clear()
    r.set_target(_Target(two, 800, 450, False))     # hidden: nothing is drawn, and it is let go of
    assert show.told == [("window", None)]
    r.set_target(_Target(two, 800, 450, True))
    assert show.told[-2:] == [("window", 0xB), ("redraw",)]


def test_a_window_that_goes_is_let_go_of_and_another_s_is_left_alone(made):
    r, show, _core = made
    one = _QWindow(0xA)
    r.set_target(_Target(one, 640, 360, True))
    show.told.clear()
    assert r.release(_QWindow(0xB)) and not show.told
    assert r.release(one) and show.told == [("window", None)]
    # Made again with the same number: told of anew.
    r.set_target(_Target(one, 640, 360, True))
    assert ("window", 0xA) in show.told[1:]
    show.busy = True
    assert r.release(one) is False
    # Still drawn into: asked again, it is let go of then.
    show.busy = False
    show.told.clear()
    assert r.release(one) and show.told == [("window", None)]
    # Hidden while a frame was long in it, and shown again: handed over anew,
    # as the thread left it once it was free.
    r.set_target(_Target(one, 640, 360, True))
    show.busy = True
    r.set_target(_Target(one, 640, 360, False))
    show.busy = False
    show.told.clear()
    r.set_target(_Target(one, 640, 360, True))
    assert ("window", 0xA) in show.told


def test_the_end_waits_for_a_frame_and_never_for_ever(made):
    r, show, core = made
    show.busy = True
    r.stop()
    assert r.isRunning() and r.finish() is False and "close" not in show.names()
    show.busy = False
    assert not r.isRunning()            # looked at now and then once told to stop
    assert core.shows == [show, None]   # the core's again before the thread is closed
    assert show.names()[-1] == "close" and r.rctx is None
    assert r.finish() and show.names().count("close") == 1


def test_how_it_goes_is_said_once_each_time(made, monkeypatch):
    r, show, core = made
    said, shown, failed = [], [], []
    monkeypatch.setattr(show_thread, "log", NS(info=lambda *a: said.append(a), debug=lambda *a: said.append(a)))
    r._told.shown.connect(lambda: shown.append(1))
    r._told.failed.connect(failed.append)
    r._look()
    assert not shown
    show.count, show.gap = 3, 300.0
    r._entry = 0                                # another channel: its first gap is no hitch
    r._look()
    assert shown == [1] and not said
    show.count, show.gap = 90, 45.0
    assert r.frames == 90                       # asked in between: the gap is still known
    r._look()
    assert shown == [1] and len(said) == 1 and 45.0 in said[0]
    show.gap = 25.0                             # as even as a film on a screen gets
    r._look()
    assert len(said) == 1
    show.running = 0
    r._look(), r._look()
    assert len(failed) == 1


def test_a_picture_the_screen_takes_too_few_of_is_said_once_with_what_the_system_says(made, monkeypatch):
    r, show, _core = made
    said = []
    monkeypatch.setattr(show_thread.log, "info", lambda text, *args: said.append(text % args))
    window = _QWindow(0xA)
    window.covered = lambda: False
    r.set_target(_Target(window, 640, 360, True))
    show.count = 100
    r._look(), r._look()                            # the first picture; then as it goes
    said.clear()
    show.count, show.waits = 103, 900.0
    r._look()
    show.count = 105
    r._look()
    assert len([s for s in said if "few pictures" in s]) == 1 and "its window seen" in said[0]
    show.count, show.waits, show.gap = 200, 0.0, 9000.0
    r._look()
    assert "stood still for 9.0 s" in said[-1]
    said.clear()
    r._look()                                       # paused: none wait, nothing to say
    assert not said


def test_a_picture_only_waits_where_there_is_a_window(made):
    r, show, _core = made
    show.waits = 500.0
    assert r.pending_since == 0.0
    r.set_target(_Target(_QWindow(0xA), 640, 360, True))
    assert 0.3 < time.monotonic() - r.pending_since < 5


def test_hiding_a_window_on_wayland_lets_go_of_it_first(monkeypatch):
    going = []
    win = vt._VideoWindow(lambda: None, going.append)
    monkeypatch.setattr(vt, "_HIDDEN_IS_GONE", [False])
    win.visibleChanged.emit(False)
    assert not going                    # the app's own thread draws through Qt, which sees to it
    monkeypatch.setattr(vt, "_HIDDEN_IS_GONE", [True])
    win.visibleChanged.emit(True)
    assert not going
    win.visibleChanged.emit(False)
    assert going == [win]


def test_where_the_player_cannot_the_app_s_own_thread_draws(monkeypatch):
    def cannot(*_a):
        raise OSError("no EGL")
    s = NS(mpv=Core(), _name="test", _told=vt._Told())
    monkeypatch.setattr(show_thread.ShowRenderer, "_make", staticmethod(cannot))
    assert vt.ThreadedVideoSurface._make_show(s, None) is None and not s.mpv.shows
    monkeypatch.setattr(show_thread.ShowRenderer, "_make", staticmethod(lambda gl, fmt: Show()))
    monkeypatch.setenv(show_thread.ENV, "0")
    assert vt.ThreadedVideoSurface._make_show(s, None) is None
    monkeypatch.delenv(show_thread.ENV)
    r = vt.ThreadedVideoSurface._make_show(s, None)
    assert isinstance(r, show_thread.ShowRenderer) and r.finish()


# -- the core: which player the thread has -----------------------------------------------

class _Player:
    def __init__(self, name, told):
        self.name, self.told = name, told
        self.state = NS(shown=0)

    def wait_frame(self, _ms):
        self.told.append(("wait", self.name))
        time.sleep(0.002)
        return False

    def overlay(self, *_a):
        pass

    def close(self):
        self.told.append(("close", self.name))


def test_the_thread_is_given_each_new_player_and_off_the_old_before_it_closes(monkeypatch):
    from dopeiptv.media import dope_core
    told, names = [], iter("abc")
    monkeypatch.setattr(dope_core, "OwnPlayer", lambda _d, _c: _Player(next(names), told))
    core = dope_core.MPV(vo="null", ao="null")          # nothing begun
    core._open_player()
    show = Show()
    show.player = lambda p: told.append(("shows", p and p.name))
    pictures = threading.Thread(target=core._pictures, daemon=True)
    pictures.start()
    try:
        while ("wait", "a") not in told:
            time.sleep(0.002)
        core.picture_to(show)
        time.sleep(0.05)
        told.clear()
        time.sleep(0.05)
        assert not told                                 # nobody else waits for its pictures
        core._device = "another"
        t = time.monotonic()
        core._open_player()
        assert time.monotonic() - t < 0.5
        assert told == [("shows", None), ("close", "a"), ("shows", "b")]
        core.picture_to(None)
        assert told[-1] == ("shows", None) or ("shows", None) in told[3:]
        end = time.monotonic() + 2
        while ("wait", "b") not in told and time.monotonic() < end:
            time.sleep(0.002)
        assert ("wait", "b") in told                    # drawn from the core again
    finally:
        core._closed = True
        core._stir.set()
        pictures.join(3)
    assert not pictures.is_alive()


# -- macOS: the app's context, the player's thread ------------------------------------------

def _mac():
    gl, log, appkit, views = mac_context()
    appkit.NSOpenGLContext.currentContext = lambda: None
    appkit.NSOpenGLContext.clearCurrentContext = lambda: log.add("clearCurrent")
    assert gl.prepare() == ""
    appkit.ctx.ptr = 0xC7
    log.clear()
    assert gl.for_show() == 0xC7
    assert log.names("main")[-2:] == ["clearCurrent", "pool-"]    # nothing left current on the window's thread
    assert gl.info.startswith("Fake GPU")
    show = Show()
    gl.shown_by(show)
    log.clear()
    return gl, log, show


def test_the_mac_s_context_is_changed_only_while_the_thread_is_held(monkeypatch):
    gl, log, show = _mac()
    assert gl.attach(_Target(_QWindow(0xA), 640, 360, True)).w == 1280
    assert show.names() == ["pause", "resume"]
    assert log.names("main") == ["lock", "pool+", "bestResolution", "setView", "update", "pool-", "unlock"]
    show.busy = True                    # in a frame: tried again in a moment, nothing touched
    log.clear()
    assert gl.attach(_Target(_QWindow(0xB), 640, 360, True)) is None and not log
    show.busy = False
    show.told.clear()
    gl.shown_by(None)
    gl.close()
    assert not show.told and "clearDrawable" in log.names() and gl._ctx is None


def test_a_window_change_holds_the_player_s_thread():
    gl, _log, show = _mac()
    try:
        with vm.window_change():
            assert show.names() == ["pause"]
            with vm.window_change():    # the outer one holds
                pass
            gl.attach(_Target(_QWindow(0xA), 640, 360, True))
            assert show.names() == ["pause"]
        assert show.names() == ["pause", "resume"]
        show.told.clear()
        with vm.window_change():
            gl.shown_by(None)           # the player stopped inside it
        assert show.names() == ["pause"] and gl._gate.acquire(timeout=0)
        gl._gate.release()
    finally:
        gl.shown_by(None)
        gl.close()


def test_a_picture_held_long_by_a_window_change_is_said(monkeypatch):
    gl, _log, show = _mac()
    said = []
    monkeypatch.setattr(vm, "log", NS(info=lambda *a: said.append(a), warning=lambda *a: None))
    with vm.window_change():
        pass
    assert not said
    with vm.window_change():
        time.sleep(0.03)
    assert len(said) == 1 and said[0][1] >= 30 and show.names()[-1] == "resume"
    gl.shown_by(None)
    gl.close()


def test_how_long_the_app_held_the_lock_is_told_once(monkeypatch):
    import sys
    told = []
    monkeypatch.setitem(sys.modules, "dopeplayer",
                        NS(show_lock=lambda ms: told.append(ms) or len(told) < 3, show_unlock=lambda: told.append("let go")))
    lock = vm._OneAtATime()
    with lock:
        time.sleep(0.02)
    assert told == [-1, "let go"]
    assert 20 <= lock.longest_ms() < 2000
    assert lock.longest_ms() == 0.0
    assert not lock.acquire(0.5) and lock.longest_ms() == 0.0


@pytest.fixture
def hdr(monkeypatch):
    """HDR chosen or not, as the settings say it; as it was afterwards."""
    monkeypatch.delenv(video_mode.HDR_ENV, raising=False)
    monkeypatch.setitem(video_mode._state, "hdr", "")
    monkeypatch.setattr(show_thread, "_LIVE", show_thread.weakref.WeakSet())
    return monkeypatch


def _screens(monkeypatch, *rooms):
    def screen(room):
        return NS(maximumPotentialExtendedDynamicRangeColorComponentValue=lambda: room)
    monkeypatch.setattr(show_thread.sys, "platform", "darwin")
    monkeypatch.setitem(show_thread.sys.modules, "AppKit", NS(NSScreen=NS(screens=lambda: [screen(x) for x in rooms])))
    return screen


def _told_hdr(show):
    return [each[1] for each in show.told if each[0] == "hdr"]


def test_hdr_is_on_from_the_start_on_a_mac_alone(hdr):
    for system, on in (("darwin", True), ("win32", False), ("linux", False)):
        hdr.setattr(video_mode.sys, "platform", system)
        assert video_mode.is_hdr("") is on and video_mode.is_hdr(None) is on
        assert video_mode.is_hdr("true") and not video_mode.is_hdr("false")     # what was chosen stays


def test_a_sites_hdr_picture_is_asked_for_only_where_a_screen_shows_it(hdr):
    video_mode.choose_hdr("true")
    hdr.setitem(video_mode._state, "mac", "")
    hdr.setitem(video_mode._state, "no_metal", "")
    hdr.delenv(video_mode.METAL_ENV, raising=False)
    for rooms, shows in (((1.0,), False), ((1.0, 16.0), True)):
        _screens(hdr, *rooms)
        assert show_thread.hdr_here() is shows
    hdr.setitem(video_mode._state, "mac", video_mode.OPENGL)
    assert not show_thread.hdr_here()
    hdr.setattr(show_thread.sys, "platform", "linux")
    assert show_thread.hdr_here()
    video_mode.choose_hdr("false")
    assert not show_thread.hdr_here()


def test_hdr_is_off_until_chosen_and_the_environment_goes_first(hdr):
    hdr.setattr(video_mode.sys, "platform", "linux")
    assert not video_mode.hdr()
    for value, on in (("true", True), ("false", False), ("", False), (None, False), (True, True), ("nonsense", False)):
        video_mode.choose_hdr(value)
        assert video_mode.hdr() is on
    hdr.setenv(video_mode.HDR_ENV, "1")
    assert video_mode.hdr()
    video_mode.choose_hdr("true")
    hdr.setenv(video_mode.HDR_ENV, "0")
    assert not video_mode.hdr()


def test_hdr_goes_on_and_off_at_once_with_the_picture_left_playing(hdr, made):
    r, show, _core = made
    hdr.setattr(show_thread.sys, "platform", "linux")
    hdr.setattr(show_thread.QGuiApplication, "platformName", staticmethod(lambda: "wayland"))
    show_thread._LIVE.add(r)
    show_thread.hdr_chosen()
    assert not show.told and r.hdr_shown() is False
    video_mode.choose_hdr("true")
    show_thread.hdr_chosen()
    show_thread.hdr_chosen()
    assert show.told == [("hdr", True), ("redraw",)]
    assert r.hdr_shown() is False                   # an ordinary screen, or film
    show.in_hdr = 1
    assert r.hdr_shown() is True                    # the player's own word
    video_mode.choose_hdr("false")
    show_thread.hdr_chosen()
    assert _told_hdr(show) == [True, False] and r.hdr_shown() is False


def test_hdr_is_never_told_on_x11_nor_with_a_macs_opengl(hdr, made):
    r, show, _core = made
    video_mode.choose_hdr("true")
    hdr.setattr(show_thread.sys, "platform", "linux")
    hdr.setattr(show_thread.QGuiApplication, "platformName", staticmethod(lambda: "xcb"))
    r.sync_hdr()
    _screens(hdr, 16.0)
    r._gl = NS(metal=False, lock_held_ms=lambda: 0.0, shown_by=lambda s: None)
    r.sync_hdr()
    assert not show.told


def test_hdr_on_a_mac_follows_the_screen_the_picture_is_on(hdr, made):
    r, show, _core = made
    screen, in_hdr = _screens(hdr, 1.0, 1.0), [False]
    r._gl = NS(metal=True, in_hdr=lambda: in_hdr[0], lock_held_ms=lambda: 0.0, shown_by=lambda s: None)
    video_mode.choose_hdr("true")
    r.sync_hdr()
    assert not show.told                            # no screen here shows it
    on = [screen(16.0)]
    window = NS(nsview=NS(window=lambda: NS(screen=lambda: on[0])))
    r._window = window
    r._look()                                       # looked at every two seconds
    assert _told_hdr(show) == [True] and r.hdr_shown() is False     # an ordinary film
    in_hdr[0] = True
    assert r.hdr_shown() is True
    on[0] = screen(1.0)                             # dragged to an ordinary screen
    r._look()
    assert _told_hdr(show) == [True, False] and r.hdr_shown() is False
    # AppKit that does not answer is an ordinary screen.
    hdr.setitem(show_thread.sys.modules, "AppKit", None)
    r.sync_hdr()
    assert _told_hdr(show) == [True, False]
    r._window = None


def test_a_new_picture_is_told_of_hdr_as_it_is_made(hdr):
    hdr.setattr(show_thread.sys, "platform", "win32")
    video_mode.choose_hdr("true")
    show = Show()
    hdr.setattr(show_thread.ShowRenderer, "_make", staticmethod(lambda gl, fmt: show))
    r = show_thread.ShowRenderer(Core(), "test", vt._Told())
    r._timer.stop()
    assert _told_hdr(show) == [True] and r in show_thread._LIVE
    assert r.finish() and r.hdr_shown() is False
    show_thread.hdr_chosen()                        # one that ended is told nothing
    assert _told_hdr(show) == [True]


@pytest.mark.parametrize("name, answer, none", [("demuxer-cache-state", (1.0, 9.0), []), ("chapter-list", [], [])])
def test_the_player_is_not_closed_under_who_asks_it_nor_keeps_them_waiting(monkeypatch, name, answer, none):
    """The window asks while another sound card makes the player anew: the
    old one closes when it has answered, and who asks meanwhile is told at
    once that nothing plays."""
    from dopeiptv.media import dope_core
    told, names = [], iter("ab")
    inside, leave, closing, closed = (threading.Event() for _ in range(4))

    class Asked(_Player):
        def _answer(self):
            inside.set()
            assert leave.wait(5)
            told.append(("answered", self.name))
            return answer
        window = chapters = property(_answer)

        def close(self):
            super().close()
            closing.set()
            assert closed.wait(5)
    monkeypatch.setattr(dope_core, "OwnPlayer", lambda _d, _c: Asked(next(names), told))
    core = dope_core.MPV(vo="null", ao="null")
    core._open_player()
    core._loaded = True
    monkeypatch.setattr(core, "_begun", lambda: True)
    asks = threading.Thread(target=lambda: core[name], daemon=True)
    asks.start()
    assert inside.wait(5)
    core._device = "another"
    core._waiter_out.wait = lambda _s: True             # no picture thread here
    opens = threading.Thread(target=core._open_player, daemon=True)
    opens.start()
    while core._player is not None:
        time.sleep(0.001)
    assert not closing.wait(0.1)                        # the answer is still being given
    leave.set()
    assert closing.wait(5) and told == [("answered", "a"), ("close", "a")]
    got = core[name]                                    # not waited for, though it closes still
    assert not closed.is_set() and (got["seekable-ranges"] if isinstance(got, dict) else got) == none
    closed.set()
    for thread in (asks, opens):
        thread.join(5)
        assert not thread.is_alive()
    assert core._player.name == "b"
