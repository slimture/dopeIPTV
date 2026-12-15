"""Watch together's strip under the video in the same calm look as the
music beside a video's: no surface of its own - a hairline over and under
it in the theme's colours, its buttons quiet with a ring only for the
keyboard - and in a new theme's colours as the theme changes."""
from __future__ import annotations

import os

import pytest

pytest.importorskip("PyQt6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication([])


class _Win:
    def together_view(self):
        return {"in": True, "code": "K7PQ-M3XT-9R", "me": "Alex",
                "members": [("Sam", "")], "conn": "ok"}


def test_no_surface_of_its_own_hairlines_in_the_themes_colours():
    from dopeiptv.ui import theme as th, together_ui
    th.apply_theme(theme="graphite")
    strip = together_ui.TogetherStrip(_Win())
    try:
        sheet = strip.styleSheet()
        assert "background:transparent" in sheet
        assert th.P["sel"] not in sheet
        assert f"border-top:1px solid {th.P['border']}" in sheet
        assert f"border-bottom:1px solid {th.P['border']}" in sheet
        for b in (strip.copy_btn, strip.more_btn, strip.leave_btn):
            assert b.focusPolicy() == Qt.FocusPolicy.TabFocus
        th.apply_theme(theme="light")
        strip.restyle()
        assert f"border-top:1px solid {th.P['border']}" in strip.styleSheet()
        assert th.P["text"] in strip.title.styleSheet()
    finally:
        th.apply_theme(theme="graphite")
        strip.deleteLater()


def test_the_window_restyles_it_with_the_theme():
    from PyQt6.QtWidgets import QWidget

    from dopeiptv.ui import mw_together

    class Strip(QWidget):
        styled = 0

        def restyle(self):
            self.styled += 1

    class Win(mw_together._TogetherMixin):
        pass

    w = Win()
    w._together_restyle()               # no strip yet: nothing to do
    w._together_strip = Strip()
    w._together_restyle()
    assert w._together_strip.styled == 1
