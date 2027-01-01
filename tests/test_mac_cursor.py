"""The pointer hidden over the video on macOS (core/platform_macos.py,
media/embedded._MacInputFilter): the override cursor alone is a cursor rect
on Qt's own view, and over the picture's own native view (the video drawn on
its own thread) AppKit put the arrow back - so AppKit is asked as well,
hidden until the mouse moves. A move Qt sends while the pointer rests where
it was hidden does not bring it back; a real one, or a click, does."""
from __future__ import annotations

import sys
import types

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt  # noqa: E402
from PyQt6.QtGui import QCursor, QMouseEvent  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from dopeiptv.core import platform_macos  # noqa: E402

_APP = QApplication.instance() or QApplication([])


@pytest.fixture
def appkit(monkeypatch):
    calls: list[bool] = []

    class NSCursor:
        @staticmethod
        def setHiddenUntilMouseMoves_(flag):
            calls.append(flag)

    monkeypatch.setitem(sys.modules, "AppKit", types.SimpleNamespace(NSCursor=NSCursor))
    monkeypatch.setattr(platform_macos, "_cursor_hidden", False)
    monkeypatch.setattr(platform_macos, "_hidden_at", None)
    yield calls
    platform_macos.set_cursor_hidden(False)


def test_hidden_through_appkit_as_well_and_shown_again(appkit):
    platform_macos.set_cursor_hidden(True)
    assert appkit == [True]
    assert QApplication.overrideCursor().shape() == Qt.CursorShape.BlankCursor
    platform_macos.set_cursor_hidden(True)            # balanced: once
    assert appkit == [True]
    platform_macos.set_cursor_hidden(False)
    assert appkit == [True, False]
    assert QApplication.overrideCursor() is None


def test_a_move_where_the_pointer_rests_is_no_move(appkit):
    assert platform_macos.cursor_moved(1, 2)          # nothing hidden: every move counts
    platform_macos.set_cursor_hidden(True)
    at = QCursor.pos()
    assert not platform_macos.cursor_moved(at.x(), at.y())
    assert platform_macos.cursor_moved(at.x() + 3, at.y())


def test_no_pyobjc_leaves_the_override_cursor(monkeypatch):
    monkeypatch.setitem(sys.modules, "AppKit", None)  # import fails
    monkeypatch.setattr(platform_macos, "_cursor_hidden", False)
    platform_macos.set_cursor_hidden(True)
    assert QApplication.overrideCursor().shape() == Qt.CursorShape.BlankCursor
    platform_macos.set_cursor_hidden(False)
    assert QApplication.overrideCursor() is None


def test_the_filter_brings_it_back_only_for_a_real_move_or_a_click(appkit, monkeypatch):
    from dopeiptv.media import embedded

    f = embedded._MacInputFilter.__new__(embedded._MacInputFilter)
    monkeypatch.setattr(embedded._MacInputFilter, "_IS_MAC", True)
    monkeypatch.setattr(embedded._MacInputFilter, "_over_video", lambda self: False)
    f._cursor_timer = types.SimpleNamespace(start=lambda: None, stop=lambda: None)

    def mouse(kind, pos):
        return QMouseEvent(kind, QPointF(0, 0), QPointF(pos), Qt.MouseButton.NoButton,
                           Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)

    platform_macos.set_cursor_hidden(True)
    at = QCursor.pos()
    f.eventFilter(None, mouse(QEvent.Type.MouseMove, at))
    assert platform_macos._cursor_hidden and appkit == [True]
    f.eventFilter(None, mouse(QEvent.Type.MouseMove, at + QPoint(4, 0)))
    assert not platform_macos._cursor_hidden and appkit == [True, False]
    platform_macos.set_cursor_hidden(True)
    f.eventFilter(None, mouse(QEvent.Type.MouseButtonPress, QCursor.pos()))
    assert not platform_macos._cursor_hidden


def test_a_hidden_pointer_that_moves_is_seen_though_macos_never_says_so(appkit, monkeypatch, request):
    """Full screen on a Mac: the pointer went and only a click brought it
    back, since the window was sent no moves."""
    from PyQt6.QtCore import QObject
    from dopeiptv.media import embedded

    at, told = [QPoint(100, 100)], []
    monkeypatch.setattr(embedded, "QCursor", types.SimpleNamespace(pos=lambda: at[0]))
    player = QObject()
    player._fs_ui = True
    f = embedded._MacInputFilter(player)

    def ended():
        """Its timer went off in a later test, on a player that is none: an
        exception in a slot, which ends the process under PyQt."""
        f._cursor_timer.stop()
        f._cursor_watch.stop()
        QApplication.instance().removeEventFilter(f)
    request.addfinalizer(ended)
    monkeypatch.setattr(f, "_over_video", lambda: True)
    front = [False]
    monkeypatch.setattr(f, "_app_in_front", lambda: front[0])
    f._maybe_hide_cursor()
    assert not platform_macos.cursor_is_hidden()        # another app's window is on top
    front[0] = True
    monkeypatch.setattr(f, "_pointer_moved",
                        lambda p: (told.append(p), setattr(f, "_last_at", p)))
    f._maybe_hide_cursor()
    assert platform_macos.cursor_is_hidden() and f._cursor_watch.isActive()
    f._cursor_look()
    assert platform_macos.cursor_is_hidden() and not told
    at[0] = QPoint(110, 100)
    f._cursor_look()
    assert not platform_macos.cursor_is_hidden() and told == [at[0]]
    assert f._cursor_timer.isActive()                   # and goes again
    f._cursor_look()                                    # at rest: nothing more
    assert len(told) == 1 and f._cursor_watch.isActive()
    player._fs_ui = False
    f._cursor_look()
    assert not f._cursor_watch.isActive()


def test_after_full_screen_a_divider_is_felt_though_macos_sends_no_moves(monkeypatch, request):
    """The window's frame back, macOS sent no moves until a click: a divider
    between the lists had to be pressed before it could be seen."""
    from PyQt6.QtCore import QObject
    from PyQt6.QtWidgets import QSplitter, QWidget
    from dopeiptv.media import embedded

    held = [0]
    monkeypatch.setitem(sys.modules, "AppKit", types.SimpleNamespace(
        NSEvent=types.SimpleNamespace(pressedMouseButtons=lambda: held[0])))
    # The release of the double click that left full screen was lost: Qt
    # still thinks the button is down.
    lost = QWidget()
    lost.show()
    QTest.mousePress(lost, Qt.MouseButton.LeftButton)
    split = QSplitter(Qt.Orientation.Horizontal)
    split.setHandleWidth(6)
    for _ in range(2):
        split.addWidget(QWidget())
    split.resize(400, 200)
    split.setSizes([200, 194])
    split.show()
    _APP.processEvents()
    handle = split.handle(1)
    on_it = handle.mapToGlobal(handle.rect().center())
    at = [split.mapToGlobal(QPoint(50, 50))]
    monkeypatch.setattr(embedded, "QCursor", types.SimpleNamespace(pos=lambda: at[0]))
    monkeypatch.setattr(embedded._MacInputFilter, "_IS_MAC", True)
    monkeypatch.setattr(QApplication, "topLevelAt", staticmethod(lambda *_a: split))
    player = QObject()
    player._fs_ui, player.video = False, None
    f = embedded._MacInputFilter(player)

    def ended():
        f._cursor_timer.stop()
        f._cursor_watch.stop()
        QApplication.instance().removeEventFilter(f)
        split.close()
        QTest.mouseRelease(lost, Qt.MouseButton.LeftButton)
        lost.close()
    request.addfinalizer(ended)
    monkeypatch.setattr(f, "_over_video", lambda: False)
    monkeypatch.setattr(f, "_app_in_front", lambda: True)
    f.moves_may_be_lost()
    f._cursor_look()
    assert f._cursor_watch.isActive() and not handle.underMouse()
    held[0] = 1
    at[0] = on_it
    f._cursor_look()
    assert not handle.underMouse(), "a drag's own moves always come"
    held[0] = 0
    at[0] = on_it - QPoint(20, 0)
    f._cursor_look()
    at[0] = on_it
    f._cursor_look()
    assert handle.underMouse(), "entered: its cursor shows and it can be dragged"
    at[0] = split.mapToGlobal(QPoint(300, 50))
    f._cursor_look()
    assert not handle.underMouse()
    # Its own moves come again, a good many: it is left to macOS.
    assert f._real_wanted == f._REAL_MOVES, "one handed over is not one of macOS's"

    class Real(QMouseEvent):
        def spontaneous(self):
            return True
    for x in range(10, 10 + 5 * f._REAL_MOVES, 5):
        pos = QPointF(split.mapToGlobal(QPoint(x, 50)))
        ev = Real(QEvent.Type.MouseMove, pos, pos, Qt.MouseButton.NoButton,
                  Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
        f.eventFilter(split, ev)
        f.eventFilter(handle, ev)               # the same move, at the next widget
    at[0] = split.mapToGlobal(QPoint(x, 50))
    f._cursor_look()
    assert not f._cursor_watch.isActive()


def test_moves_over_the_picture_alone_are_not_trusted(monkeypatch, request):
    """They came over the picture and still not over the lists beside it."""
    from PyQt6.QtCore import QObject
    from dopeiptv.media import embedded
    player = QObject()
    player._fs_ui, player.video = False, None
    f = embedded._MacInputFilter(player)

    def ended():
        f._cursor_watch.stop()
        QApplication.instance().removeEventFilter(f)
    request.addfinalizer(ended)
    over = [True]
    monkeypatch.setattr(f, "_over_video", lambda: over[0])
    f.moves_may_be_lost()

    def move(x):
        f._count_real(types.SimpleNamespace(type=lambda: QEvent.Type.MouseMove, spontaneous=lambda: True,
                                            buttons=lambda: Qt.MouseButton.NoButton,
                                            globalPosition=lambda: QPointF(x, 900)))
    for x in range(500, 1500, 10):
        move(x)
    assert f._real_wanted == f._REAL_MOVES
    over[0] = False
    move(600)
    assert f._real_wanted == f._REAL_MOVES - 1
    f._handed_at = QPoint(700, 900)
    move(701)
    assert f._real_wanted == f._REAL_MOVES - 1, "one handed over is not one of macOS's"


def test_what_a_double_click_asks_for_waits_until_the_button_is_up(monkeypatch):
    """A Mac's window changed in the middle of a click never got its release,
    and no moves of the pointer after it."""
    from PyQt6.QtWidgets import QWidget
    held, did = [True], []
    monkeypatch.setattr(platform_macos, "button_held", lambda: held[0])
    monkeypatch.setattr(sys, "platform", "linux")
    assert not platform_macos.after_release(lambda: did.append("linux"))
    monkeypatch.setattr(sys, "platform", "darwin")
    w = QWidget()
    w.show()
    QTest.mousePress(w, Qt.MouseButton.LeftButton)
    assert platform_macos.after_release(lambda: did.append("up"))
    QTest.qWait(60)
    assert not did
    held[0] = False                             # macOS knows, Qt has not heard
    QTest.qWait(40)
    assert not did
    QTest.mouseRelease(w, Qt.MouseButton.LeftButton)
    QTest.qWait(60)
    assert did == ["up"]
    assert not platform_macos.after_release(lambda: did.append("at once")), "nothing is held"
    # A release Qt never hears of does not keep it for ever.
    QTest.mousePress(w, Qt.MouseButton.LeftButton)
    assert platform_macos.after_release(lambda: did.append("late"))
    QTest.qWait(600)
    assert did == ["up", "late"]
    QTest.mouseRelease(w, Qt.MouseButton.LeftButton)
    w.close()


def test_a_click_after_full_screen_is_no_proof_that_moves_come(monkeypatch, request):
    """One click, and nothing more was handed over though macOS still sent
    nothing: each divider had to be clicked before it could be dragged."""
    from PyQt6.QtCore import QObject
    from dopeiptv.media import embedded
    player = QObject()
    player._fs_ui, player.video = False, None
    f = embedded._MacInputFilter(player)

    def ended():
        f._cursor_watch.stop()
        QApplication.instance().removeEventFilter(f)
    request.addfinalizer(ended)
    monkeypatch.setattr(f, "_over_video", lambda: False)
    said = []
    monkeypatch.setattr(embedded.log, "info", lambda words, *a: said.append(words % a))
    f.moves_may_be_lost()

    def tell(kind, x, held=Qt.MouseButton.NoButton):
        f._count_real(types.SimpleNamespace(type=lambda: kind, spontaneous=lambda: True, buttons=lambda: held,
                                            globalPosition=lambda: QPointF(x, 900)))
    left = Qt.MouseButton.LeftButton
    tell(QEvent.Type.MouseButtonPress, 900, left)
    for x in (910, 920, 930):
        tell(QEvent.Type.MouseMove, x, left)
    tell(QEvent.Type.MouseButtonRelease, 930)
    assert f._real_wanted == f._REAL_MOVES, "a click, or a drag's moves, ended the handing over"
    assert len(said) == 1 and "3 moves while held" in said[0]
