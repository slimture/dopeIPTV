"""A window that holds a picture gets a border of one pixel in full screen
on Windows while the picture has its own thread (#68): without it some
drivers took the borderless window that covers the screen for an exclusive
full screen one, and the right-click menu and the tooltips never showed
over it. Qt's own `HasBorderInFullScreen` does the same; PyQt6 does not
reach it, so core/platform_windows puts WS_BORDER on the window itself and
Qt's saved style takes it away again as the window leaves full screen.
No Windows here: user32 is a fake that keeps what it was asked."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6 import sip
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QWidget

from dopeiptv.core import platform_windows as pw
from dopeiptv.core import video_mode
from dopeiptv.media import video_thread as vt

app = QApplication.instance() or QApplication([])

#: WS_POPUP | WS_VISIBLE | WS_CLIPSIBLINGS | WS_CLIPCHILDREN: Qt's full screen.
FULL = 0x96000000
#: WS_OVERLAPPEDWINDOW | WS_VISIBLE: a normal window (its caption has the border).
NORMAL = 0x16CF0000


class _User32:
    """user32 as the border's calls see it; *ptr* False is 32-bit Windows,
    which has only the plain GetWindowLongW / SetWindowLongW."""

    def __init__(self, style: int, ptr: bool = True, fail: bool = False):
        self.style, self.fail, self.calls = style, fail, []
        if ptr:
            self.GetWindowLongPtrW = self._get
            self.SetWindowLongPtrW = self._put
        else:
            self.GetWindowLongW = self._get
            self.SetWindowLongW = self._put

    def _get(self, hwnd, index):
        self.calls.append(("get", hwnd, index))
        if self.fail:
            raise OSError("access denied")
        return self.style

    def _put(self, hwnd, index, style):
        self.calls.append(("put", hwnd, index, style))
        self.style = style
        return 0

    def SetWindowPos(self, hwnd, after, x, y, cx, cy, flags):
        self.calls.append(("pos", hwnd, after, x, y, cx, cy, flags))
        return 1


@pytest.fixture(autouse=True)
def _fresh():
    video_mode.reset()
    yield
    video_mode.reset()


# -- the style -------------------------------------------------------------------

def test_a_full_screen_popup_gets_the_border_and_nothing_else():
    assert pw.with_border(FULL) == FULL | pw.WS_BORDER
    assert pw.with_border(FULL | pw.WS_BORDER) is None       # there already
    assert pw.with_border(NORMAL) is None                    # not full screen (yet)
    # 64-bit Windows hands the style back sign-extended: still read right,
    # and the high bits stay as they were.
    signed = FULL - (1 << 32)
    assert signed < 0
    assert pw.with_border(signed) == signed | pw.WS_BORDER
    assert pw.with_border(signed | pw.WS_BORDER) is None


def test_the_border_is_put_on_and_the_frame_read_again():
    u = _User32(FULL)
    assert pw.border_in_full_screen(0x1234, u) is True
    assert u.calls[0] == ("get", 0x1234, pw.GWL_STYLE)
    assert u.calls[1] == ("put", 0x1234, pw.GWL_STYLE, FULL | pw.WS_BORDER)
    _, hwnd, after, x, y, cx, cy, flags = u.calls[2]
    assert (hwnd, after, x, y, cx, cy) == (0x1234, None, 0, 0, 0, 0)
    # The frame recalculated, nothing moved, sized, raised or activated.
    for bit in (0x0001, 0x0002, 0x0004, 0x0010, 0x0020, 0x0200):
        assert flags & bit, hex(bit)
    assert len(u.calls) == 3


def test_asked_again_it_does_nothing():
    u = _User32(FULL)
    assert pw.border_in_full_screen(7, u) is True
    u.calls.clear()
    assert pw.border_in_full_screen(7, u) is False
    assert [c[0] for c in u.calls] == ["get"]


def test_not_full_screen_or_no_window_nothing_changes():
    u = _User32(NORMAL)
    assert pw.border_in_full_screen(7, u) is False
    assert [c[0] for c in u.calls] == ["get"]
    u = _User32(FULL)
    assert pw.border_in_full_screen(0, u) is False
    assert u.calls == []


def test_32_bit_windows_uses_the_plain_calls():
    u = _User32(FULL, ptr=False)
    assert pw.border_in_full_screen(9, u) is True
    assert ("put", 9, pw.GWL_STYLE, FULL | pw.WS_BORDER) in u.calls


def test_a_call_that_fails_is_no_error():
    u = _User32(FULL, fail=True)
    assert pw.border_in_full_screen(9, u) is False


def test_off_windows_it_touches_nothing():
    assert pw.border_in_full_screen(9) is False


# -- the windows that hold a picture -----------------------------------------------

class _Win(vt.WindowChanges, QWidget):
    pass


def _armed(monkeypatch, mode: str = video_mode.THREAD):
    """Windows' behaviour on any system, the picture in *mode*; returns the
    windows the border was asked for."""
    asked: list = []
    monkeypatch.setattr(vt, "BORDER_IN_FULL_SCREEN", True)
    monkeypatch.setattr(vt, "BORDER_TRIES_MS", (0, 20))
    monkeypatch.setattr(pw, "border_in_full_screen",
                        lambda hwnd, user32=None: asked.append(hwnd) or len(asked) == 1)
    if mode:
        video_mode.chosen(mode)
        video_mode.note(mode)
    return asked


def _settle():
    QTest.qWait(80)


def test_going_full_screen_with_the_own_thread_asks_for_the_border(monkeypatch):
    asked = _armed(monkeypatch)
    w = _Win()
    w.showFullScreen()
    _settle()
    assert asked and set(asked) == {int(w.winId())}
    w.close()


def test_before_the_first_picture_the_own_thread_to_come_counts(monkeypatch):
    asked = _armed(monkeypatch, mode="")
    video_mode.chosen(video_mode.THREAD)
    assert video_mode.pending()
    w = _Win()
    w.showFullScreen()
    _settle()
    assert asked
    w.close()


def test_the_window_thread_picture_is_left_as_it_was(monkeypatch):
    # The reporter's machine showed menus with the window's thread drawing:
    # nothing that works is changed.
    asked = _armed(monkeypatch, mode=video_mode.WINDOW)
    w = _Win()
    w.showFullScreen()
    _settle()
    assert asked == []
    w.close()


def test_maximized_or_normal_is_no_full_screen(monkeypatch):
    asked = _armed(monkeypatch)
    w = _Win()
    w.showMaximized()
    _settle()
    w.showNormal()
    _settle()
    assert asked == []
    w.close()


def test_full_screen_left_before_the_look_asks_nothing(monkeypatch):
    asked = _armed(monkeypatch)
    w = _Win()
    w.showFullScreen()
    w.showNormal()
    _settle()
    assert asked == []
    w.close()


def test_other_systems_never_ask(monkeypatch):
    asked = _armed(monkeypatch)
    monkeypatch.setattr(vt, "BORDER_IN_FULL_SCREEN", False)
    w = _Win()
    w.showFullScreen()
    _settle()
    assert asked == []
    w.close()


def test_a_window_already_gone_is_no_error(monkeypatch):
    asked = _armed(monkeypatch)
    w = _Win()
    sip.delete(w)
    _Win._border_in_full_screen(w)
    assert asked == []


def test_the_flag_is_windows_alone():
    import sys
    assert vt.BORDER_IN_FULL_SCREEN is (sys.platform == "win32")


def test_every_window_with_a_picture_takes_it():
    from dopeiptv.ui.main_window import MainWindow
    from dopeiptv.ui.mw_multiview import _MultiviewWindow
    from dopeiptv.ui.mw_popout import _PopoutWindow
    for cls in (MainWindow, _PopoutWindow, _MultiviewWindow):
        assert cls.changeEvent is vt.WindowChanges.changeEvent, cls.__name__
