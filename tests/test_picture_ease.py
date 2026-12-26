"""The easy way of drawing (core/picture_ease.py): from the start where no
graphics card draws, tried where frames are lost, kept only where it helps."""
from __future__ import annotations

import ctypes
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from dopeiptv.core import picture_ease as pe  # noqa: E402

CAREFUL = {"scale": "lanczos", "dscale": "hermite", "dither": "fruit",
           "correct-downscaling": True, "linear-downscaling": True,
           "sigmoid-upscaling": True, "hdr-compute-peak": "auto"}


class _Core:
    def __init__(self, **over) -> None:
        self.opts = {**CAREFUL, **over}

    def __getitem__(self, k):
        return self.opts[k]

    def __setitem__(self, k, v) -> None:
        if k not in self.opts:
            raise KeyError(k)
        self.opts[k] = v


@pytest.fixture(autouse=True)
def _nothing_kept():
    pe.note_kept(False)
    yield
    pe.note_kept(False)


@pytest.mark.parametrize("name, on_the_processor", [
    ("llvmpipe (LLVM 19.1.7, 256 bits)", True), ("softpipe", True),
    ("Software Rasterizer", True), ("GDI Generic", True),
    ("ANGLE (Microsoft, Microsoft Basic Render Driver Direct3D11)", True),
    ("Google SwiftShader", True), ("Apple Software Renderer", True),
    ("AMD Radeon RX 6700 XT (radeonsi, navi22, LLVM 19.1.7)", False),
    ("Mesa Intel(R) UHD Graphics 620 (KBL GT2)", False),
    ("NVIDIA GeForce GTX 1060/PCIe/SSE2", False), ("Apple M2", False),
    ("SVGA3D; build: RELEASE;  LLVM;", False), ("", False), (None, False)])
def test_a_software_opengl_is_known_by_its_name(name, on_the_processor):
    assert pe.software(name) is on_the_processor


def test_eased_and_put_back_as_it_was():
    core = _Core()
    had = pe.ease(core, ())
    assert core.opts == dict(pe.EASY) and pe.is_easy(core)
    pe.put_back(core, had)
    assert core.opts == CAREFUL and not pe.is_easy(core)


def test_what_the_person_typed_and_what_mpv_lacks_are_left_alone():
    core = _Core(scale="ewa_lanczossharp")
    del core.opts["hdr-compute-peak"]
    pe.ease(core, {"scale"})
    assert core.opts["scale"] == "ewa_lanczossharp"
    assert core.opts["dscale"] == "bilinear" and "hdr-compute-peak" not in core.opts


def _run(trial, lost_per_s, seconds, at=0.0, drops=0, playing=True, fps=50):
    """*trial* fed every 2 s; what it said, the time and the counter."""
    said = []
    for _ in range(int(seconds / 2)):
        at += 2
        drops += int(lost_per_s * 2)
        what = trial.feed(at, drops, fps, playing=playing)
        if what:
            said.append(what)
            break
    return said, at, drops


def test_steady_loss_tries_it_and_keeps_what_helps():
    t = pe.Trial()
    said, at, drops = _run(t, 30, 60)
    assert said == ["ease"] and at <= 16
    said, _at, _d = _run(t, 0, 60, at, drops)
    assert said == ["keep"] and t.done


def test_what_does_not_help_is_put_back_and_not_tried_for_ever():
    t = pe.Trial()
    at = drops = 0
    for n in range(pe.Trial.TRIES):
        said, at, drops = _run(t, 25, 60, at, drops)
        assert said == ["ease"], n
        said, at, drops = _run(t, 25, 60, at, drops)
        assert said == ["back"]
        assert _run(t, 25, 60, at, drops)[0] == []      # one trial a stream
        assert t.stream() == ""
    assert t.done


@pytest.mark.parametrize("lost, playing", [(0, True), (4, True), (30, False)])
def test_a_picture_that_keeps_up_or_does_not_play_is_never_touched(lost, playing):
    assert _run(pe.Trial(), lost, 300, playing=playing)[0] == []


def test_another_stream_in_the_middle_puts_it_back():
    t = pe.Trial()
    assert _run(t, 30, 60)[0] == ["ease"]
    assert t.stream() == "back" and not t.trying and not t.done


# -- the surfaces ----------------------------------------------------------------

_GetString = ctypes.CFUNCTYPE(ctypes.c_char_p, ctypes.c_uint)


def _gl(name: bytes):
    fn = _GetString(lambda what: name if what == 0x1F01 else b"")
    return fn, lambda _ctx, sym: ctypes.cast(fn, ctypes.c_void_p).value if sym == b"glGetString" else 0


@pytest.mark.parametrize("name, eased", [(b"llvmpipe (LLVM 19.1.7, 256 bits)", True),
                                         (b"Mesa Intel(R) UHD Graphics 620", False)])
def test_a_surface_starts_easy_only_without_a_graphics_card(name, eased):
    from dopeiptv.media import video_surface as vs
    keep, proc = _gl(name)
    core = _Core()
    vs.ease_for(core, proc)
    assert pe.is_easy(core) is eased
    assert core.opts == (dict(pe.EASY) if eased else CAREFUL)
    assert keep is not None


def test_once_kept_the_next_core_starts_easy_and_an_unreadable_name_changes_nothing():
    from dopeiptv.media import video_surface as vs
    core = _Core()
    vs.ease_for(core, "not a function")
    assert core.opts == CAREFUL
    pe.note_kept()
    vs.ease_for(core, "not a function")
    assert pe.is_easy(core)


# -- the window ------------------------------------------------------------------

class _Mpv(_Core):
    pause = paused_for_cache = seeking = core_idle = False
    video_params = {"w": 1920}
    estimated_vf_fps = container_fps = 50.0
    frame_drop_count = 0


class _Shown:
    def isVisible(self) -> bool:
        return True


@pytest.fixture
def win(monkeypatch):
    from PyQt6.QtCore import QObject
    from PyQt6.QtWidgets import QApplication

    from dopeiptv.ui import mw_picture_ease as mw
    app = QApplication.instance() or QApplication([])

    class _Win(mw._PictureEaseMixin, QObject):
        clock = 0.0

        def isVisible(self) -> bool:
            return True

        def isMinimized(self) -> bool:
            return False

        def after(self, seconds: float, lost_per_s: float) -> None:
            for _ in range(int(seconds / 2)):
                self.clock += 2
                self.player.video.mpv.frame_drop_count += int(lost_per_s * 2)
                self._picture_ease_tick()

    w = _Win()
    monkeypatch.setattr(mw.time, "monotonic", lambda: w.clock)
    w.player = type("P", (), {})()
    w.player.video, w.player.current_url = _Shown(), "a"
    w.player.video.mpv = _Mpv()
    w.player.audio_only = lambda: False
    w._picture_ease_arm()
    yield w
    w._ease_timer.stop()
    assert app is not None


def test_the_window_tries_it_keeps_it_and_stops_looking(win):
    core = win.player.video.mpv
    win.after(16, 30)
    assert pe.is_easy(core)
    win.after(20, 0)
    assert pe.kept() and pe.is_easy(core) and not win._ease_timer.isActive()


def test_the_window_puts_it_back_where_it_did_not_help(win):
    core = win.player.video.mpv
    win.after(16, 30)
    win.after(20, 30)
    assert core.opts == CAREFUL and not pe.kept() and win._ease_timer.isActive()


def test_a_channel_change_in_the_middle_puts_it_back(win):
    core = win.player.video.mpv
    win.after(16, 30)
    win.player.current_url = "b"
    win._picture_ease_tick()
    assert core.opts == CAREFUL


def test_a_new_core_in_the_middle_leaves_the_old_one_alone_and_starts_over(win):
    old = win.player.video.mpv
    win.after(16, 30)
    win.player.video.mpv = _Mpv()
    win._picture_ease_tick()
    assert old.opts == CAREFUL and win.player.video.mpv.opts == CAREFUL


def test_a_surface_that_may_not_be_eased_never_is(win, monkeypatch):
    """The window-thread surface on macOS: its pop-out would be black."""
    win.player.video.EASES = False
    win.after(40, 30)
    assert win.player.video.mpv.opts == CAREFUL and not win._ease_timer.isActive()
    from dopeiptv.media import video_surface as vs
    asked: list = []
    monkeypatch.setattr(vs, "ease_for", lambda *a: asked.append(a))
    lib = type("L", (), {"MpvRenderContext": staticmethod(lambda *a, **k: "ctx")})
    none = type("D", (), {"params": lambda s: {}, "close": lambda s: None})
    for easy in (False, True):
        vs.make_render_context("core", "proc", "no", open_device=lambda c: none(), lib=lib, easy=easy)
    assert len(asked) == 1


def test_a_picture_easy_from_the_start_is_not_looked_at(win):
    pe.ease(win.player.video.mpv, ())
    win._picture_ease_tick()
    assert not win._ease_timer.isActive()
