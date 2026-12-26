"""DOPEIPTV_GUI_RENDER=tuned: the window-thread video surface without its
waits on the window's thread. Off, the surface is what it always was."""
from __future__ import annotations

from types import SimpleNamespace

from dopeiptv.media import video_surface as vs


class _FakeCore(dict):
    def __setitem__(self, key, value):
        super().__setitem__(key, value)


class _Owner:
    EXTRA_OPTS: dict = {}
    variant_picker = False
    hwdec_pref = None


def _build(monkeypatch, owner, **how) -> dict:
    monkeypatch.delenv("DOPEIPTV_HWDEC", raising=False)
    monkeypatch.setattr(vs, "_libmpv", SimpleNamespace(MPV=_FakeCore))
    return vs.build_core(owner, **how)


def test_tuned_is_off_unless_asked(monkeypatch):
    monkeypatch.delenv("DOPEIPTV_GUI_RENDER", raising=False)
    assert vs.gui_render_tuned() is False
    monkeypatch.setenv("DOPEIPTV_GUI_RENDER", "Tuned ")
    assert vs.gui_render_tuned() is True
    monkeypatch.setenv("DOPEIPTV_GUI_RENDER", "legacy")
    assert vs.gui_render_tuned() is False


def test_the_core_has_the_same_options_with_it_and_without(monkeypatch):
    core = _build(monkeypatch, _Owner(), tuned=False)
    assert core["keep-open"] == "yes" and core["hwdec"] == "no"
    assert core == _build(monkeypatch, _Owner(), tuned=True)


def test_a_surfaces_own_options_go_last(monkeypatch):
    class Owner(_Owner):
        EXTRA_OPTS = {"ao": "null", "keep-open": "no"}
    core = _build(monkeypatch, Owner())
    assert core["ao"] == "null" and core["keep-open"] == "no"


def test_prepare_gui_render_leaves_the_format_alone_unless_tuned(monkeypatch):
    from PyQt6.QtGui import QSurfaceFormat
    before = QSurfaceFormat.defaultFormat().swapInterval()
    monkeypatch.delenv("DOPEIPTV_GUI_RENDER", raising=False)
    vs.prepare_gui_render()
    assert QSurfaceFormat.defaultFormat().swapInterval() == before
    monkeypatch.setenv("DOPEIPTV_GUI_RENDER", "tuned")
    try:
        vs.prepare_gui_render()
        assert QSurfaceFormat.defaultFormat().swapInterval() == 0
    finally:
        fmt = QSurfaceFormat.defaultFormat()
        fmt.setSwapInterval(before)
        QSurfaceFormat.setDefaultFormat(fmt)
