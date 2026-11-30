"""Under gamescope every window at the screen's corner (#60,
dopeiptv/ui/gamescope_origin.py): gamescope composites the focused window
and its pointer as if it stood at the origin, so a window elsewhere had its
clicks land shifted by its own position - Settings' by hundreds of pixels.
Popups and tooltips are left where Qt puts them; nothing outside gamescope.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QPoint, Qt  # noqa: E402
from PyQt6.QtWidgets import QApplication, QDialog, QMenu, QWidget  # noqa: E402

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
        assert main.frameGeometry().topLeft() == QPoint(0, 0)
        settings = QDialog(main)
        settings.resize(300, 200)
        settings.move(430, 87)
        settings.show()
        QApplication.processEvents()
        assert settings.frameGeometry().topLeft() == QPoint(0, 0)
        settings.move(50, 60)                       # moved later: back again
        QApplication.processEvents()
        assert settings.frameGeometry().topLeft() == QPoint(0, 0)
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


def test_armed_only_under_gamescope():
    from dopeiptv.ui.tv_mode import under_gamescope
    assert under_gamescope({"GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"})
    assert under_gamescope({"XDG_CURRENT_DESKTOP": "gamescope"})
    assert not under_gamescope({"XDG_CURRENT_DESKTOP": "KDE"})
    import inspect

    from dopeiptv.ui.mw_tv import _TvMixin
    src = inspect.getsource(_TvMixin._gamescope_arm)
    assert src.index("under_gamescope()") < src.index("OriginKeeper(")
