"""Windows' full screen keeps the menus over the picture without a line
round it (#68). Some drivers (an AMD Radeon in #68) flipped the OpenGL
buffer of the picture's own window straight onto the screen once that
window covered the whole screen - an exclusive full screen of their own -
and the menus and tooltips, windows of their own, were never seen over it.

The picture's window is now a pixel taller than its screen there, the
extra row past the screen's bottom edge: its buffer is no longer the
screen's size and Windows keeps drawing the windows over it. The window
the person sees is left alone - no border (Qt's `HasBorderInFullScreen`
kept the menus too, but showed as a line round the picture) and nothing
of Qt's full screen touched (WS_BORDER behind Qt's back made it take the
window for one out of full screen: no title bar after it).

No Windows here: what is checked is the geometry - the picture's window
taller exactly while its owner covers its screen, as tall as its place
otherwise and on every other system - and that the surfaces use it."""
from __future__ import annotations

import inspect
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QPoint, QSize
from PyQt6.QtGui import QMoveEvent, QResizeEvent, QShowEvent
from PyQt6.QtWidgets import QApplication, QMainWindow, QWidget

from dopeiptv.media import video_thread as vt

app = QApplication.instance() or QApplication([])

_KEEP: list = []


class _Owner(QWidget):
    """Stands in for a surface: its picture box in a `_PictureLayout`."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._box = QWidget(self)
        self._pic_layout = vt._PictureLayout(self, self._box)


def _full_screen_owner():
    top = QMainWindow()
    owner = _Owner()
    top.setCentralWidget(owner)
    _KEEP.append(top)
    top.showFullScreen()
    app.processEvents()
    return top, owner


def _settle():
    for _ in range(3):
        app.processEvents()


def test_one_pixel_taller_while_it_covers_its_screen_on_windows():
    top, owner = _full_screen_owner()
    assert vt.covers_its_screen(owner)
    assert vt.fit_picture(owner, platform="win32") == vt.TALLER_BY == 1
    _settle()
    assert owner._box.geometry().size() == QSize(owner.width(), owner.height() + 1)
    assert owner._box.geometry().topLeft() == QPoint(0, 0)   # the extra row at the bottom
    top.close()


def test_as_tall_as_its_place_again_once_out_of_full_screen():
    top, owner = _full_screen_owner()
    vt.fit_picture(owner, platform="win32")
    top.showNormal()
    top.resize(640, 400)
    _settle()
    assert not vt.covers_its_screen(owner)
    assert vt.fit_picture(owner, platform="win32") == 0
    _settle()
    assert owner._box.geometry() == owner.rect()
    top.close()


def test_the_layout_keeps_it_taller_through_a_relayout_and_a_show():
    top, owner = _full_screen_owner()
    vt.fit_picture(owner, platform="win32")
    _settle()
    owner._box.hide()
    _settle()
    owner._box.show()
    _settle()
    assert owner._box.height() == owner.height() + 1
    owner._pic_layout.invalidate()
    owner._pic_layout.activate()
    assert owner._box.height() == owner.height() + 1
    top.close()


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_other_systems_keep_the_picture_as_tall_as_its_place(platform):
    top, owner = _full_screen_owner()
    assert vt.covers_its_screen(owner)
    assert vt.fit_picture(owner, platform=platform) == 0
    _settle()
    assert owner._box.geometry() == owner.rect()
    top.close()


def test_a_place_short_of_the_screen_is_not_covering_it():
    top = QWidget()
    _KEEP.append(top)
    owner = _Owner(top)
    screen = app.primaryScreen().geometry()
    top.setGeometry(screen.x(), screen.y(), screen.width(), screen.height())
    owner.setGeometry(0, 0, screen.width(), screen.height() - 40)
    top.show()
    _settle()
    assert not vt.covers_its_screen(owner)
    assert vt.fit_picture(owner, platform="win32") == 0
    top.close()


def test_a_hidden_widget_covers_nothing():
    owner = _Owner()
    assert vt.covers_its_screen(owner) is False


def test_the_flag_is_windows_alone():
    assert vt.TALLER_THAN_SCREEN is (sys.platform == "win32")


def test_both_surfaces_draw_in_a_picture_layout_and_fit_it():
    """The player's surface (main window, multiview cells) and the pop-out's
    mirror: the picture's box in a `_PictureLayout`, fitted as they show,
    resize and move."""
    calls: list = []
    host = QWidget()
    _KEEP.append(host)
    s = vt.ThreadedVideoSurface(host)
    m = vt.ThreadedMirror(s, host)
    real = vt.fit_picture
    try:
        vt.fit_picture = lambda owner, platform=None: calls.append(owner) or 0
        for w in (s, m):
            assert isinstance(w._pic_layout, vt._PictureLayout)
            assert w._pic_layout._box is w._box
            calls.clear()
            w.resizeEvent(QResizeEvent(QSize(10, 10), QSize(5, 5)))
            w.moveEvent(QMoveEvent(QPoint(1, 1), QPoint(0, 0)))
            assert calls == [w, w], type(w).__name__
        calls.clear()
        m.showEvent(QShowEvent())
        assert calls == [m]
    finally:
        vt.fit_picture = real
        s.shutdown()


def test_no_border_of_any_kind():
    """Neither of the borders: no WS_BORDER behind Qt's back, no Qt
    `HasBorderInFullScreen` property on the window."""
    from dopeiptv.core import platform_windows
    src = inspect.getsource(platform_windows) + inspect.getsource(vt)
    for word in ("SetWindowLongPtrW", "SWP_FRAMECHANGED", "GWL_STYLE",
                 "_q_has_border_in_fullscreen"):
        assert word not in src, word

    class _Win(vt.WindowChanges, QWidget):
        pass
    w = _Win()
    assert w.windowHandle() is None          # nothing made early
    w.show()
    app.processEvents()
    assert not w.windowHandle().property("_q_has_border_in_fullscreen")
    w.close()
