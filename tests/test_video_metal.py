"""macOS's picture with Metal (media/video_metal.py) and the way between it
and OpenGL (media/video_thread.py), with stand-ins for AppKit, PyObjC and the
player. The real drawing only on a Mac (--video-check on the runners)."""
from __future__ import annotations

import os
import threading
from types import SimpleNamespace as NS

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QWidget

from dopeiptv.core import video_mode
from dopeiptv.media import show_thread, video_macos as vm, video_metal, video_thread as vt
from dopeiptv.media.video_thread import _Target
from tests.test_show_thread import Core, Show
from tests.test_video_macos import NSView as PlainView, ViewKit

app = QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv(video_mode.METAL_ENV, raising=False)
    monkeypatch.delenv(show_thread.ENV, raising=False)
    video_mode.reset()
    yield
    video_mode.reset()


class Layer:
    """A CALayer: what it lies in, what lies in it."""
    _next = [0x9000]

    def __init__(self):
        Layer._next[0] += 0x10
        self.ptr, self.sup, self.subs, self.told = Layer._next[0], None, [], []

    @classmethod
    def alloc(cls):
        return NS(init=cls)

    def superlayer(self):
        return self.sup

    def addSublayer_(self, layer):
        layer.removeFromSuperlayer()
        self.subs.append(layer)
        layer.sup = self

    def removeFromSuperlayer(self):
        if self.sup is not None:
            self.sup.subs.remove(self)
            self.sup = None

    def device(self):
        return NS(name=lambda: "Fake GPU")

    def __getattr__(self, name):
        if name.startswith("set"):
            return lambda value: self.told.append((name, value))
        raise AttributeError(name)


class NSView(PlainView):
    """The picture's view with a layer of its own under it."""

    def setWantsLayer_(self, on):
        self.under = Layer() if on else None

    def layer(self):
        return self.under

    def __setattr__(self, name, value):     # the plain one keeps a flag by that name
        if name != "layer":
            super().__setattr__(name, value)


class Kit(ViewKit):
    def __init__(self):
        super().__init__()
        self.NSView = NSView
        self.NSNull = NS(null=lambda: "still")
        self.objc.lookUpClass = staticmethod(lambda name: {"CAMetalLayer": Layer}[name])


def _metal():
    kit = Kit()
    layer = video_metal.MacMetal(appkit=kit, objc_mod=kit.objc)
    assert layer.prepare() == ""
    return kit, layer


def _view(kit, host=0x10, rect=(0, 0, 640, 360)):
    v = vm.PictureView(appkit=kit, objc_mod=kit.objc)
    v.place(host, rect, True)
    return v


def test_the_layer_fills_the_view_in_the_screen_s_pixels_and_only_a_change_reaches_it():
    kit, m = _metal()
    pv = _view(kit)
    raw = m._layer
    assert dict(raw.told)["setAutoresizingMask_"] == 18         # follows a resize by itself
    assert set(dict(raw.told)["setActions_"]) >= {"bounds", "position"}     # and slides nowhere
    out = m.attach(_Target(pv, 1, 1, True))
    assert (out.window, out.w, out.h, out.exposed) == (pv, 1280, 720, True)
    assert raw.sup is pv.nsview.under and ("setContentsScale_", 2.0) in raw.told
    assert ("setFrame_", ((0.0, 0.0), (640.0, 360.0))) in raw.told
    raw.told.clear()
    changes = m.changes
    m.attach(_Target(pv, 1, 1, True))
    m.forget()                                      # raised: looked at, where it was
    assert not raw.told and m.changes == changes
    pv.place(0x10, (0, 0, 800, 450), True)
    assert m.attach(_Target(pv, 1, 1, True)).w == 1600 and m.changes == changes + 1


def test_the_pop_out_s_view_gets_the_same_layer_and_the_old_view_s_going_leaves_it():
    kit, m = _metal()
    mini, pop = _view(kit), _view(kit, 0x20)
    m.attach(_Target(mini, 1, 1, True))
    m.attach(_Target(pop, 1, 1, True))
    assert m._layer.sup is pop.nsview.under and not mini.nsview.under.subs
    m.detach(mini)
    assert m._layer.sup is pop.nsview.under
    m.detach(pop)
    assert m._layer.sup is None
    assert m.attach(_Target(pop, 1, 1, False)).exposed is False and m._layer.sup is None
    m.attach(_Target(mini, 1, 1, True))
    raw = m._layer
    m.close(), m.close()
    assert raw.sup is None and m._layer is None


def test_a_view_not_made_yet_waits_and_one_without_a_layer_is_a_reason():
    kit, m = _metal()
    assert m.attach(_Target(vm.PictureView(kit, kit.objc), 9, 9, True)).exposed is False
    pv = _view(kit)
    pv.nsview.under = None
    with pytest.raises(vm.MacGLError):
        m.attach(_Target(pv, 1, 1, True))
    got = []
    t = threading.Thread(target=lambda: got.append(pytest.raises(vm.MacGLError, m.for_show)))
    t.start(), t.join()
    assert got


def test_no_metal_layer_is_a_reason_and_no_crash():
    kit = Kit()
    kit.objc.lookUpClass = staticmethod(lambda name: {}[name])
    assert "KeyError" in video_metal.MacMetal(kit, kit.objc).prepare()


def test_the_choice_the_switch_and_a_failure(monkeypatch):
    assert video_mode.metal() == (True, "")
    assert video_mode.choose_mac_way("opengl") and not video_mode.choose_mac_way("opengl")
    assert not video_mode.metal()[0]
    assert video_mode.choose_mac_way("") and video_mode.metal()[0]
    video_mode.note_metal_failed("no card")
    assert video_mode.metal() == (False, "no card")
    assert not video_mode.choose_mac_way("metal") and not video_mode.metal()[0]
    video_mode.choose_mac_way("opengl"), video_mode.choose_mac_way("metal")
    assert video_mode.metal()[0]                    # asked for again by hand: tried again
    monkeypatch.setenv(video_mode.METAL_ENV, "0")
    assert not video_mode.metal()[0]


def test_the_player_is_asked_for_metal_with_the_layer(monkeypatch):
    import sys
    asked = []
    monkeypatch.setitem(sys.modules, "dopeplayer", NS(Show=lambda *a, **kw: asked.append((a, kw))))
    _kit, m = _metal()
    show_thread.ShowRenderer._make(m, None)
    show_thread.ShowRenderer._make(NS(for_show=lambda: 7), None)
    assert asked == [((m.handle,), {"metal": True}), ((7,), {})]


# -- the surface: from one to the other ------------------------------------------------------

class _GL:
    """MacGL as the surface uses it."""
    format, info, changes = "OpenGL 4.1 core", "Fake GPU", 0
    closed = 0

    def prepare(self):
        return ""

    def for_show(self):
        return 7

    def shown_by(self, show):
        pass

    def lock_held_ms(self):
        return 0.0

    def attach(self, target):
        return target

    def forget(self):
        pass

    def detach(self, window):
        pass

    def close(self):
        _GL.closed += 1


class _Core(Core):
    ended = 0

    def terminate(self):
        self.ended += 1


@pytest.fixture
def mac(monkeypatch):
    """A surface on a Mac's stand-ins, with whatever Show the player gives."""
    kit, shows = Kit(), []
    monkeypatch.setattr(vt, "_kind", lambda: vt.NSGL)
    monkeypatch.setattr(video_metal, "MacMetal",
                        lambda real=video_metal.MacMetal: real(appkit=kit, objc_mod=kit.objc))
    monkeypatch.setattr(vm, "MacGL", _GL)

    def make(gl, _fmt):
        show = Show()
        show.metal = getattr(gl, "metal", False)
        shows.append(show)
        return show
    monkeypatch.setattr(show_thread.ShowRenderer, "_make", staticmethod(make))
    host = QWidget()
    s = vt.ThreadedVideoSurface(host)
    s._place.view._appkit, s._place.view._objc = kit, kit.objc
    s.mpv = _Core()
    yield s, shows, monkeypatch
    s.shutdown()


def test_metal_first_and_opengl_where_it_cannot_start(mac):
    s, shows, monkeypatch = mac
    assert s._new_renderer(True) == "" and shows[-1].metal is True
    assert s.gl_info == "Metal, Fake GPU" and s._metal
    video_mode.note(video_mode.THREAD)
    assert video_mode.line() == "Video: own thread (Metal)"
    from dopeiptv.ui.nerd_settings import video_path_chip, video_path_text
    assert video_path_text().endswith("\u00b7 Metal") and "Metal" in video_path_chip()[0].text()
    s._stop_renderer()

    def only_gl(gl, _fmt):
        if getattr(gl, "metal", False):
            raise OSError("no card with Metal")
        shows.append(Show())
        return shows[-1]
    monkeypatch.setattr(show_thread.ShowRenderer, "_make", staticmethod(only_gl))
    assert s._new_renderer(True) == "" and not s._metal
    assert "no card with Metal" in video_mode.metal()[1]
    assert video_mode.line() == "Video: own thread (OpenGL)"


def test_metal_that_stops_goes_over_to_opengl_with_the_stream_playing_on(mac):
    s, shows, _mp = mac
    assert s._new_renderer(True) == ""
    core, gave_up = s.mpv, []
    s.fallback.connect(gave_up.append)
    s.set_blank(True)
    shows[0].running = 0
    s._renderer._look()                             # the player says its thread ended
    assert len(shows) == 2 and not s._metal and shows[0].names()[-1] == "close"
    assert s.mpv is core and not core.ended and not gave_up
    assert core.shows[-1] is shows[1] and ("black", True) in shows[1].told
    assert not video_mode.metal()[0]
    shows[1].running = 0                            # OpenGL too: the window's thread, as ever
    s._renderer._look()
    assert gave_up and core.ended == 1


def test_the_choice_in_settings_is_taken_at_once(mac):
    s, shows, _mp = mac
    assert s._new_renderer(True) == ""
    core = s.mpv
    vt.mac_way_chosen()                             # nothing changed
    assert len(shows) == 1
    video_mode.choose_mac_way("opengl")
    vt.mac_way_chosen()
    assert len(shows) == 2 and not s._metal
    video_mode.choose_mac_way("metal")
    vt.mac_way_chosen()
    assert len(shows) == 3 and s._metal and s.mpv is core and not core.ended


def test_a_view_that_failed_itself_is_not_tried_with_the_other(mac):
    s, shows, _mp = mac
    assert s._new_renderer(True) == ""
    gave_up = []
    s.fallback.connect(gave_up.append)
    s._place._closed = True
    s._render_failed("the picture's view: gone")
    assert len(shows) == 1 and gave_up


def test_another_view_is_made_when_the_way_changes():
    kit = Kit()
    pv = _view(kit)
    first = pv.nsview
    pv.renew()
    assert first.sup is None and pv.nsview is None and not pv.gone
    pv.place(0x10, (0, 0, 640, 360), True)
    assert pv.nsview is not first and pv.shown


class _Top:
    """The window as Qt has it: covered, macOS says it is not exposed."""
    exposed, states = True, Qt.WindowState.WindowNoState

    def isExposed(self):
        return self.exposed

    def isVisible(self):
        return True

    def windowStates(self):
        return self.states

    def removeEventFilter(self, _f):
        pass


def _covering(s, show, monkeypatch):
    top, place = _Top(), s._place
    monkeypatch.setattr(place, "sync", lambda tell=True: s._window_changed() if tell else None)
    monkeypatch.setattr(vt, "UNSEEN_S", 0.0)
    monkeypatch.setattr(s._gl, "attach", lambda t: t, raising=False)
    monkeypatch.setattr(vt, "_owner_target", lambda owner: owner._place.target(True))
    place._top, place.view.shown = top, True
    s._window_changed()
    assert s._drawn
    return top


def test_covered_with_opengl_as_the_system_says_it_it_stops_and_is_back_at_once(mac):
    # Qt says "exposed" all along: only macOS knows.
    s, shows, monkeypatch = mac
    video_mode.choose_mac_way("opengl")
    assert s._new_renderer(True) == "" and not s._metal
    show, place = shows[0], s._place
    top = _covering(s, show, monkeypatch)
    says = [vm.OCCLUSION_VISIBLE]
    place.view.nsview = NS(window=lambda: NS(occlusionState=lambda: says[0]), superview=lambda: None)
    real = vt._alive
    monkeypatch.setattr(vt, "_alive", lambda w: w is top or real(w))
    says[0] = 0
    s._window_changed()
    assert not s._drawn and show.told[-1] == ("window", None) and place._peek.isActive()
    assert "covered" in place.covered()
    before = len(show.told)
    place._look_again()                             # still covered
    assert len(show.told) == before
    says[0] = vm.OCCLUSION_VISIBLE
    place._look_again()
    assert s._drawn and not place._peek.isActive() and s._renderer._back.isActive()
    names = [each[0] for each in show.told[before:]]
    assert "window" in names and names[-1] == "redraw" and top.exposed


def test_a_covered_window_keeps_its_picture_with_metal_and_stops_minimized(mac):
    s, shows, monkeypatch = mac
    assert s._new_renderer(True) == ""
    show = shows[0]
    top = _covering(s, show, monkeypatch)
    show.count = 5
    top.exposed = False
    s._window_changed()
    assert s._drawn and ("window", None) not in show.told
    before = show.names().count("redraw")
    top.exposed = True
    s._window_changed()
    assert show.names().count("redraw") == before + 1
    top.exposed, top.states = False, Qt.WindowState.WindowMinimized
    s._window_changed()
    assert not s._drawn and show.told[-1] == ("window", None)


def test_covered_before_its_first_picture_metal_is_not_taken_for_broken(mac):
    s, shows, monkeypatch = mac
    assert s._new_renderer(True) == ""
    top = _covering(s, shows[0], monkeypatch)
    top.exposed, shows[0].waits = False, 60_000.0
    s._window_changed()
    s._check_stuck()
    assert not s._drawn and s._metal and len(shows) == 1


def test_covered_for_a_moment_the_picture_is_asked_for_again(mac):
    s, shows, monkeypatch = mac
    assert s._new_renderer(True) == ""
    show = shows[0]
    top = _covering(s, show, monkeypatch)
    monkeypatch.setattr(vt, "UNSEEN_S", 60.0)
    top.exposed = False
    s._window_changed()
    assert s._drawn and ("window", None) not in show.told
    before = show.names().count("redraw")
    top.exposed = True
    s._window_changed()
    assert show.names().count("redraw") == before + 1


def test_a_view_whose_window_does_not_say_is_not_covered():
    view = vm.PictureView(appkit=object(), objc_mod=object())
    assert view.covered() is None
    view.nsview = NS(window=lambda: None)
    assert view.covered() is None


def test_a_window_just_opened_is_not_waited_for_though_the_system_calls_it_covered(mac):
    s, shows, monkeypatch = mac
    assert s._new_renderer(True) == ""
    shows[0].count = 5
    place = s._place
    place.view.nsview = NS(window=lambda: NS(occlusionState=lambda: 0), superview=lambda: None)
    _covering(s, shows[0], monkeypatch)             # its first look: it draws
    s._window_changed()                             # and goes on
    assert s._drawn and ("window", None) not in shows[0].told
