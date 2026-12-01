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
        question = QDialog(main)                    # one of a fixed size keeps it
        question.setFixedSize(240, 120)
        question.move(200, 150)
        question.show()
        QApplication.processEvents()
        assert question.frameGeometry().topLeft() == QPoint(0, 0)
        assert question.size() == QSize(240, 120)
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
