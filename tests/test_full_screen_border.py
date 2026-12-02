"""A window that holds a picture asks Qt, on Windows, for Qt's own border
of one pixel in full screen (#68): without it some drivers took the
borderless OpenGL window that covers the screen for an exclusive full
screen one, and the right-click menu and the tooltips never showed over it.

The first try put WS_BORDER on the window behind Qt's back: the menus
showed, but Qt then measured a full screen window two pixels short of the
screen, took it for one out of full screen (its state went NoState), and
leaving full screen gave back a window with Qt's popup style - no title
bar, no way to move it. Qt's own flag (`HasBorderInFullScreen`) is what its
full screen code knows about: it adds the border, counts it as it checks
the window still covers the screen, and takes it away with the rest. PyQt6
does not wrap it, so the window's QWindow carries the property Qt's Windows
plugin reads as it makes the native window - set before that is made.
No Windows here: what is checked is that the property is on the window Qt
makes, before it is made, and that nothing else changes."""
from __future__ import annotations

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QMainWindow, QWidget

from dopeiptv.media import video_thread as vt

app = QApplication.instance() or QApplication([])


class _Win(vt.WindowChanges, QWidget):
    pass


class _Main(vt.WindowChanges, QMainWindow):
    pass


@pytest.fixture
def windows_border(monkeypatch):
    monkeypatch.setattr(vt, "BORDER_IN_FULL_SCREEN", True)


def _asked(w) -> bool:
    handle = w.windowHandle()
    return handle is not None and bool(handle.property(vt.BORDER_PROPERTY))


def test_the_property_is_qts_own_name():
    # qwindowswindow.cpp: QWindowsWindow::hasBorderInFullScreenProperty,
    # read in its constructor (Qt 5.7 to 6.12, the release's Qt).
    assert vt.BORDER_PROPERTY == "_q_has_border_in_fullscreen"


@pytest.mark.parametrize("cls", [_Win, _Main])
def test_asked_before_the_native_window_is_made(windows_border, cls):
    w = cls()
    assert not w.testAttribute(Qt.WidgetAttribute.WA_WState_Created)
    assert _asked(w)
    handle = w.windowHandle()
    w.show()
    app.processEvents()
    # The very window Qt made the native window for carries it.
    assert w.testAttribute(Qt.WidgetAttribute.WA_WState_Created)
    assert w.windowHandle() is handle and _asked(w)
    w.close()


def test_full_screen_on_and_off_as_before(windows_border):
    w = _Main()
    w.show()
    app.processEvents()
    w.showFullScreen()
    app.processEvents()
    assert w.isFullScreen()
    w.showNormal()
    app.processEvents()
    assert not w.isFullScreen()
    w.close()


def test_too_late_for_a_window_made_already(windows_border):
    w = QWidget()
    w.show()
    app.processEvents()
    assert vt.border_in_full_screen(w) is False
    assert not w.windowHandle().property(vt.BORDER_PROPERTY)
    w.close()


def test_other_systems_ask_nothing(monkeypatch):
    monkeypatch.setattr(vt, "BORDER_IN_FULL_SCREEN", False)
    w = _Win()
    assert w.windowHandle() is None               # nothing made early either
    assert not w.testAttribute(Qt.WidgetAttribute.WA_NativeWindow)


def test_the_flag_is_windows_alone():
    assert vt.BORDER_IN_FULL_SCREEN is (sys.platform == "win32")


def test_no_border_behind_qts_back():
    """The first try's Win32 calls are gone: a style Qt does not know of
    made it take the window for one out of full screen."""
    import inspect

    from dopeiptv.core import platform_windows
    src = inspect.getsource(platform_windows) + inspect.getsource(vt)
    for word in ("SetWindowLongPtrW", "WS_BORDER", "SWP_FRAMECHANGED", "GWL_STYLE"):
        assert word not in src, word


def test_every_window_with_a_picture_asks_as_it_is_made():
    """The main window, the pop-out and multiview reach WindowChanges'
    __init__ first thing: WindowChanges before every other base that has an
    __init__, and their own __init__ through super() - never a Qt class's
    __init__ called by name, which would step over it."""
    import inspect

    from dopeiptv.ui.main_window import MainWindow
    from dopeiptv.ui.mw_multiview import _MultiviewWindow
    from dopeiptv.ui.mw_popout import _PopoutWindow
    for cls in (MainWindow, _PopoutWindow, _MultiviewWindow):
        mro = cls.__mro__
        assert mro.index(vt.WindowChanges) < mro.index(QWidget), cls.__name__
        between = mro[1:mro.index(vt.WindowChanges)]
        assert not any("__init__" in vars(base) for base in between), cls.__name__
        src = inspect.getsource(cls.__init__)
        assert "super().__init__()" in src, cls.__name__
        assert "QWidget.__init__(self" not in src and "QMainWindow.__init__(self" not in src
