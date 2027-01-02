"""The seek bar's hover tip (media/seek_slider.py): the time under the
pointer just below the bar. The picture drawn on its own thread is a native
window over the window's widgets, and a label among them went behind it (the
scrubber floating on it, the timeline). On macOS the tip is a small window of
its own; elsewhere such a window was the desktop's to place and draw - on
GNOME it never showed, in weston it lost its background - so a bar on the
picture keeps its tip beside the picture (set_tip_host), where the surface
draws it into the picture with the bar's own overlay."""
from __future__ import annotations

import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt  # noqa: E402
from PyQt6.QtGui import QMouseEvent  # noqa: E402
from PyQt6.QtWidgets import QApplication, QVBoxLayout, QWidget  # noqa: E402

from dopeiptv.media import seek_slider  # noqa: E402


def _hover(own_window: bool, monkeypatch):
    monkeypatch.setattr(seek_slider, "TIP_WINDOW", own_window)
    app = QApplication.instance() or QApplication([])
    win = QWidget()
    win.resize(600, 300)
    lay = QVBoxLayout(win)
    bar = seek_slider._SeekSlider()
    bar.setRange(0, 1000)
    bar.set_time_provider(lambda f: f"21:{int(f * 59):02d}")
    lay.addStretch(1)
    lay.addWidget(bar)
    win.show()
    app.processEvents()
    x = bar.width() // 2
    ev = QMouseEvent(QEvent.Type.MouseMove, QPointF(x, 5), QPointF(bar.mapToGlobal(QPoint(x, 5))),
                     Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
    bar.mouseMoveEvent(ev)
    app.processEvents()
    tip = bar._hover_tip
    base = bar.mapTo(win, QPoint(x, bar.height()))
    want = QPoint(max(4, min(base.x() - tip.width() // 2, win.width() - tip.width() - 4)),
                  min(base.y() + 6, win.height() - tip.height() - 4))
    return app, win, bar, tip, want


def test_the_tip_is_a_window_of_its_own_on_macos_alone():
    assert seek_slider.TIP_WINDOW is (sys.platform == "darwin")


def test_the_tip_is_a_window_of_its_own_over_everything(monkeypatch):
    app, win, bar, tip, want = _hover(True, monkeypatch)
    assert tip.isWindow() and tip.isVisible() and tip.text().startswith("21:")
    assert tip.windowFlags() & Qt.WindowType.ToolTip
    assert tip.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    assert tip.pos() == win.mapToGlobal(want)
    bar.leaveEvent(QEvent(QEvent.Type.Leave))
    assert not tip.isVisible()
    win.close()


def test_without_its_own_window_the_tip_is_a_label_in_the_window(monkeypatch):
    app, win, bar, tip, want = _hover(False, monkeypatch)
    assert not tip.isWindow() and tip.parent() is win and tip.isVisible()
    assert tip.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    assert tip.pos() == want
    win.close()


def _move(bar, x):
    ev = QMouseEvent(QEvent.Type.MouseMove, QPointF(x, 5), QPointF(bar.mapToGlobal(QPoint(x, 5))),
                     Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
    bar.mouseMoveEvent(ev)


def test_a_bar_on_the_picture_keeps_its_tip_beside_the_picture(monkeypatch):
    """The player's layout in small: the picture and the bar floating on it
    are children of one widget; the tip joins them, after the picture - so
    the surface's overlays (video_thread._Overlays) draw it into the picture,
    as they draw the bar."""
    monkeypatch.setattr(seek_slider, "TIP_WINDOW", False)
    from dopeiptv.media.video_thread import _Overlays
    app = QApplication.instance() or QApplication([])
    win = QWidget()
    win.resize(700, 400)
    lay = QVBoxLayout(win)
    player = QWidget()
    lay.addWidget(player)
    picture = QWidget(player)
    picture.setGeometry(0, 0, 640, 300)
    picture.mpv = None                  # what the overlays ask of a surface
    floating = QWidget(player)
    floating.setGeometry(10, 250, 620, 30)
    bar = seek_slider._SeekSlider(floating)
    bar.setGeometry(0, 0, 620, 30)
    bar.setRange(0, 1000)
    bar.set_time_provider(lambda f: f"21:{int(f * 59):02d}")
    bar.set_tip_host(lambda: picture.parentWidget())
    win.show()
    app.processEvents()
    _move(bar, 300)
    app.processEvents()
    tip = bar._hover_tip
    assert not tip.isWindow() and tip.parent() is player and tip.isVisible()
    assert tip.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    base = bar.mapTo(player, QPoint(300, bar.height()))
    assert tip.pos() == QPoint(max(4, min(base.x() - tip.width() // 2,
                                          player.width() - tip.width() - 4)),
                               min(base.y() + 6, player.height() - tip.height() - 4))
    # Among what the picture draws over itself, with the bar.
    over = _Overlays(picture)
    try:
        shown = over._candidates()
        assert floating in shown and tip in shown
    finally:
        over.uninstall()
    # Moved on: the same tip follows; left: gone.
    _move(bar, 500)
    assert bar._hover_tip is tip and tip.pos().x() > base.x() - tip.width() // 2
    bar.leaveEvent(QEvent(QEvent.Type.Leave))
    assert not tip.isVisible()
    win.close()


def test_a_host_that_is_gone_or_elsewhere_leaves_the_tip_in_the_window(monkeypatch):
    monkeypatch.setattr(seek_slider, "TIP_WINDOW", False)
    app = QApplication.instance() or QApplication([])
    win = QWidget()
    win.resize(600, 300)
    lay = QVBoxLayout(win)
    bar = seek_slider._SeekSlider()
    bar.setRange(0, 1000)
    bar.set_time_provider(lambda f: "21:00")
    lay.addStretch(1)
    lay.addWidget(bar)
    other = QWidget()                  # another window's widget: never the tip's home
    bar.set_tip_host(lambda: other)
    win.show()
    app.processEvents()
    _move(bar, 100)
    assert bar._hover_tip.parent() is win

    def gone():
        raise RuntimeError("wrapped C/C++ object has been deleted")
    bar.set_tip_host(gone)
    _move(bar, 120)
    assert bar._hover_tip.parent() is win and bar._hover_tip.isVisible()
    win.close()
    other.deleteLater()


@pytest.mark.parametrize("hidden", [False, True])
def test_a_bar_hidden_in_the_middle_of_a_drag_is_not_held_for_good(hidden):
    """The next title begins while the handle is held: the bar is hidden and
    Qt never hands it the release. Still held, it followed nothing any more."""
    from PyQt6.QtTest import QTest
    app = QApplication.instance() or QApplication([])
    win = QWidget()
    lay = QVBoxLayout(win)
    bar = seek_slider._SeekSlider()
    bar.setRange(0, 100)
    lay.addWidget(bar)
    win.resize(400, 120)
    win.show()
    app.processEvents()
    went: list[int] = []
    bar.seek_requested.connect(went.append)
    at = bar.mapTo(win, QPoint(bar.width() // 2, bar.height() // 2))
    left, none = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
    QTest.mousePress(win.windowHandle(), left, none, at)
    assert bar.dragging
    if hidden:
        bar.hide()
        bar.show()
        app.processEvents()
    QTest.mouseRelease(win.windowHandle(), left, none, at)
    app.processEvents()
    assert not bar.dragging
    assert len(went) == (0 if hidden else 1)     # a drag nobody finished seeks nowhere
    win.close()
