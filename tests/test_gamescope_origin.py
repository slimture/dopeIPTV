"""Under gamescope every window at the screen's corner (#60,
dopeiptv/ui/gamescope_origin.py): gamescope composites the focused window
and its pointer as if it stood at the origin, so a window elsewhere had its
clicks land shifted by its own position - Settings' by hundreds of pixels.
A window that may be the screen's size is given it, so gamescope shows it
unscaled - one smaller was scaled up and centred, and the pointer missed by
that too; a narrow one keeps its own size in the middle of it. Popups and
tooltips are left where Qt puts them; nothing outside gamescope.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QPoint, QRect, QSize, Qt  # noqa: E402
from PyQt6.QtWidgets import (  # noqa: E402
    QApplication, QDialog, QLabel, QMenu, QVBoxLayout, QWidget)

_APP = QApplication.instance() or QApplication([])


class _Question(QDialog):
    """As ui/message_box.MessageDialog: its size fixed in its own showEvent,
    after the application's filters have seen the Show."""

    def showEvent(self, event):     # noqa: N802 - Qt hook
        if (self.minimumWidth(), self.maximumWidth()) != (240, 240):
            self.setFixedSize(240, 120)
        super().showEvent(event)


def test_windows_go_to_the_corner_and_popups_stay():
    from dopeiptv.ui.gamescope_origin import OriginKeeper
    keeper = OriginKeeper()
    keeper.install()
    try:
        main = QWidget()
        main.setGeometry(96, 54, 400, 300)
        main.show()
        QApplication.processEvents()
        whole = QRect(QPoint(0, 0), main.screen().geometry().size())
        assert main.frameGeometry() == whole        # the corner, the screen's size
        settings = QDialog(main)                    # wide: it fills the screen
        settings.resize(whole.width() * 3 // 5, 300)
        settings.move(430, 87)
        settings.show()
        QApplication.processEvents()
        assert settings.frameGeometry() == whole
        settings.move(50, 60)                       # moved later: back again
        QApplication.processEvents()
        assert settings.frameGeometry() == whole
        settings.resize(300, 200)                   # made smaller later: again
        QApplication.processEvents()
        assert settings.frameGeometry() == whole
        about = QDialog(main)                       # narrow: its size, in the middle
        lay = QVBoxLayout(about)
        text = QLabel("About")
        lay.addWidget(text)
        about.resize(300, 200)
        about.move(120, 90)
        about.show()
        QApplication.processEvents()
        assert about.frameGeometry() == whole
        inside = about.contentsRect()
        assert abs(inside.width() - 300) <= 4 and abs(inside.height() - 200) <= 4
        mid = about.rect().center()
        assert abs(inside.center().x() - mid.x()) <= 3
        assert abs(inside.center().y() - mid.y()) <= 3
        text.setText("About\n\nwith\n\nmore\n\nlines\n\nnow")   # its own adjustSize
        about.adjustSize()
        QApplication.processEvents()
        assert about.frameGeometry() == whole
        assert about.contentsRect().width() < whole.width() // 2   # still not stretched
        about.close()
        question = _Question(main)                  # fixes its size as it shows
        question.move(200, 150)
        question.show()
        QApplication.processEvents()
        QApplication.processEvents()                # the second look, after its own
        assert question.frameGeometry() == whole    # takes the screen
        inside = question.contentsRect()            # its fixed size, in the middle
        assert abs(inside.width() - 240) <= 4 and abs(inside.height() - 120) <= 4
        assert abs(inside.center().x() - question.rect().center().x()) <= 3
        question.close()
        menu = QMenu(main)
        menu.addAction("One")
        menu.popup(QPoint(120, 140))
        QApplication.processEvents()
        assert menu.windowType() == Qt.WindowType.Popup
        assert menu.pos() != QPoint(0, 0)           # a popup opens where it is asked
        menu.close()
        settings.close()
        main.close()
    finally:
        QApplication.instance().removeEventFilter(keeper)


def test_the_apps_own_question_keeps_its_size_in_the_middle(monkeypatch):
    """ui/message_box's questions fix their size in their showEvent: under
    gamescope the window still takes the screen, the question its own size
    in the middle - one scaled up by gamescope missed the pointer (#60)."""
    from dopeiptv.ui import gamescope_origin, message_box
    from dopeiptv.ui.gamescope_origin import OriginKeeper
    # The offscreen screen is 800 wide: the question narrow there as on 1920.
    monkeypatch.setattr(gamescope_origin, "WIDE", 0.9)
    keeper = OriginKeeper()
    keeper.install()
    try:
        box = message_box.MessageDialog(None, "Pointer test", "Point at OK and click it.")
        box.show()
        QApplication.processEvents()
        QApplication.processEvents()
        whole = QRect(QPoint(0, 0), box.screen().geometry().size())
        assert box.frameGeometry() == whole
        inside = box.contentsRect()
        assert abs(inside.width() - message_box.WIDTH) <= 4
        assert inside.height() < whole.height() // 2
        assert abs(inside.center().x() - box.rect().center().x()) <= 3
        box.close()
    finally:
        QApplication.instance().removeEventFilter(keeper)


def test_fits_the_screen_only_when_it_may_be_that_large():
    from dopeiptv.ui.gamescope_origin import fits
    screen = QSize(1920, 1080)
    assert fits(QSize(16777215, 16777215), screen)     # Qt's "no limit"
    assert fits(QSize(1920, 1080), screen)
    assert not fits(QSize(1040, 16777215), screen)     # too narrow
    assert not fits(QSize(240, 120), screen)           # a fixed-size question
    assert not fits(QSize(16777215, 16777215), QSize(0, 0))


def test_narrow_windows_keep_their_size_in_the_middle():
    from dopeiptv.ui.gamescope_origin import padding
    screen = QSize(1920, 1080)
    assert padding(QSize(1040, 918), screen).isNull()      # Settings fills it
    assert padding(QSize(960, 400), screen).isNull()       # half the width: fills it
    pad = padding(QSize(520, 401), screen)                 # About: in the middle
    assert (pad.left(), pad.right(), pad.top(), pad.bottom()) == (700, 700, 339, 340)
    assert padding(QSize(520, 2000), screen).top() == 0    # taller than the screen


def test_armed_only_under_gamescope():
    from dopeiptv.ui.tv_mode import under_gamescope
    assert under_gamescope({"GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"})
    assert under_gamescope({"XDG_CURRENT_DESKTOP": "gamescope"})
    assert not under_gamescope({"XDG_CURRENT_DESKTOP": "KDE"})
    import inspect

    from dopeiptv.ui.mw_tv import _TvMixin
    src = inspect.getsource(_TvMixin._gamescope_arm)
    assert src.index("under_gamescope()") < src.index("OriginKeeper(")


def test_sizes_given_under_gamescope_are_not_kept(monkeypatch):
    """The screen's size the keeper gives a window is gamescope's, not the
    person's: kept, the window would open that large on the desktop after
    (a Steam Deck's desktop mode) - the pop-out's, multiview's and the main
    window's place and size are kept only off gamescope."""
    from PyQt6.QtCore import QRect as Rect

    from dopeiptv.ui.gamescope_origin import keeps_sizes
    from dopeiptv.ui.mw_popout import _PopoutMixin
    assert keeps_sizes({})
    assert not keeps_sizes({"GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"})
    assert not keeps_sizes({"XDG_CURRENT_DESKTOP": "gamescope"})

    class S(dict):
        def setValue(self, key, value):         # noqa: N802 - Qt's name
            self[key] = value

    class W(_PopoutMixin):
        def __init__(self):
            self.settings = S()

    w = W()
    monkeypatch.delenv("GAMESCOPE_WAYLAND_DISPLAY", raising=False)
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    w._popout_keep_geometry(Rect(10, 20, 640, 360))
    assert w.settings == {"popout_geometry": "10,20,640,360"}
    w.settings.clear()
    monkeypatch.setenv("GAMESCOPE_WAYLAND_DISPLAY", "gamescope-0")
    w._popout_keep_geometry(Rect(0, 0, 1920, 1080))
    assert w.settings == {}
