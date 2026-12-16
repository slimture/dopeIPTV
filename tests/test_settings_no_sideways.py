"""Settings never scroll sideways (ui/settings_ui.py's ``OneRowWhileRoom``,
the accent's dots in ui/set_system.py): the dots stay on one line while
their row leaves the label room beside them and "This profile's", and wrap
into even rows where it does not - a narrower window, the sidebar dragged
wide - instead of a page wider than the window, cut on its right."""
from __future__ import annotations

import pytest
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QLabel, QWidget

from dopeiptv.ui.settings_ui import ChoicePicker, ColorDot, OneRowWhileRoom


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def _row(app, width: int, chip: bool = True):
    row = QWidget()
    h = QHBoxLayout(row)
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(16)
    h.addWidget(QLabel("Accent color"), 1)
    badge = QLabel("This profile's") if chip else None
    if badge is not None:
        h.addWidget(badge)
    picker = ChoicePicker([ColorDot(k, k, "#336699") for k in "abcdefghijkl"], "a",
                          spacing=6, one_row=True)
    h.addWidget(picker, 1)
    least = 6 * (ColorDot.D + 6)
    OneRowWhileRoom(row, picker, least, (badge,))
    row.resize(width, 80)
    row.show()
    for _ in range(5):
        app.processEvents()
    return row, picker, least


def test_one_line_while_there_is_room(app):
    row, picker, _least = _row(app, 1200)
    one = picker.sizeHint().width()
    assert picker.minimumWidth() == one and picker.maximumWidth() > one
    assert picker.heightForWidth(one) == picker.tiles[0].sizeHint().height()
    row.close()


def test_two_even_rows_where_there_is_not(app):
    row, picker, least = _row(app, 560)
    assert picker.minimumWidth() == picker.maximumWidth() == least
    assert row.minimumSizeHint().width() <= 560, "never wider than its row"
    tops = sorted({t.y() for t in picker.tiles})
    assert len(tops) == 2
    assert [sum(1 for t in picker.tiles if t.y() == y) for y in tops] == [6, 6]
    row.close()


def test_back_on_one_line_as_the_row_grows(app):
    row, picker, least = _row(app, 560)
    row.resize(1200, 80)
    for _ in range(5):
        app.processEvents()
    assert picker.minimumWidth() == picker.sizeHint().width() > least
    row.close()
