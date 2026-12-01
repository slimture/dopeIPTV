"""One header on TV, Movies and Series (ui/media_cards.py PageHeader): the
size beside the sort, its steps checked in its menu and named in its
tooltip; on a narrow pane the window's own buttons step aside first, then
the size, then the switch - never the way back, the filter or the sort -
each back as the room is; a page that has no use for a control keeps it
hidden whatever the room. And the cards drawn at the size picked
(CardView.set_size), TV mode's posters (TvGrid.set_scale), the TV mode
info bar following the picture it lies over, Settings' sidebar groups."""
from __future__ import annotations

import pytest

pytest.importorskip("PyQt6")

from PyQt6.QtCore import QRect, QSize  # noqa: E402
from PyQt6.QtWidgets import QApplication, QLineEdit, QToolButton, QWidget  # noqa: E402

from dopeiptv.core import view_size  # noqa: E402
from dopeiptv.i18n import tr  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _header(app):
    from dopeiptv.ui.media_cards import PageHeader, size_options
    h = PageHeader("Drama")
    h.set_sort([("a", "A-Z"), ("b", "Newest")], "a")
    h.set_sizes(size_options(), "medium")
    h.set_views([("grid", "Grid"), ("list", "List")], "grid")
    f = QLineEdit()
    f.setObjectName("Search")
    f.setMinimumWidth(96)
    f.setMaximumWidth(240)
    h.add_widget(f)
    side, focus = QToolButton(), QToolButton()
    side.setAccessibleName("Hide categories")
    focus.setAccessibleName("Focus")
    h.add_tail(side)
    h.add_tail(focus)
    host = QWidget()
    h.setParent(host)
    host.show()
    return h, f, side, focus, host


def test_the_size_beside_the_sort_its_steps_in_its_menu(app):
    from dopeiptv.ui.media_cards import PageHeader, size_options
    h = PageHeader("Drama")
    assert h.size_btn.isHidden()                      # no steps, no button
    picked = []
    h.size_changed.connect(picked.append)
    h.set_sizes(size_options(), "large")
    keys = [a.data() for a in h._size_menu.actions()]
    assert keys == list(view_size.SIZES)
    assert [a.data() for a in h._size_menu.actions() if a.isChecked()] == ["large"]
    assert h.size_key() == "large"
    words = tr("card_size_a11y", size=tr("option_large"))
    assert h.size_btn.toolTip() == words and h.size_btn.accessibleName() == words
    # A pick says itself once; the same again nothing.
    next(a for a in h._size_menu.actions() if a.data() == "small").trigger()
    assert picked == ["small"] and h.size_key() == "small"
    next(a for a in h._size_menu.actions() if a.data() == "small").trigger()
    assert picked == ["small"]
    # Set from outside (another profile, sync): no signal.
    h.set_size_key("xlarge")
    assert h.size_key() == "xlarge" and picked == ["small"]
    h.set_size_key("huge")                            # not a step: kept as it was
    assert h.size_key() == "xlarge"


def test_a_narrow_pane_steps_aside_in_order_and_back(app):
    h, f, side, focus, host = _header(app)
    wide = 1400
    h.resize(wide, h.CONTROL_H)
    app.processEvents()
    for w in (h.sort_btn, h.size_btn, h.switch, side, focus, f):
        assert not w.isHidden(), w
    # Narrower step by step: the size goes first, then the switch, then the
    # window's own buttons (the last added first) - they give the pane its
    # room back; the sort and the filter stay.
    order = ((h.size_btn, "size"), (h.switch, "switch"), (focus, "focus"), (side, "side"))
    gone = []
    for width in range(wide, 120, -10):
        h.resize(width, h.CONTROL_H)
        for w, name in order:
            if w.isHidden() and name not in gone:
                gone.append(name)
                assert h.stepped_aside(w)
        # Strictly in order: nothing shown after one that stepped aside.
        hidden = [w.isHidden() for w, _n in order]
        assert hidden == sorted(hidden, reverse=True), (width, hidden)
        assert not h.sort_btn.isHidden() and not f.isHidden()
    assert gone == ["size", "switch", "focus", "side"], gone
    # Back as the room comes back, in the other order.
    back = []
    for width in range(120, wide, 10):
        h.resize(width, h.CONTROL_H)
        for w, name in order:
            if not w.isHidden() and name not in back:
                back.append(name)
                assert not h.stepped_aside(w)
    assert back == ["side", "focus", "switch", "size"], back
    host.deleteLater()


def test_the_header_never_asks_for_more_than_the_pane(app):
    h, f, side, focus, host = _header(app)
    for width in (200, 260, 340, 480, 640):
        h.resize(width, h.CONTROL_H)
        app.processEvents()
        shown = [w for w in (h.sort_btn, h.size_btn, h.switch, side, focus, f) if not w.isHidden()]
        need = sum(w.minimumWidth() if isinstance(w, QLineEdit) else w.sizeHint().width()
                   for w in shown)
        # The line keeps its least while the switch or the size shows; the
        # window's own buttons alone may take it.
        line = h.TITLE_MIN if not (h.switch.isHidden() and h.size_btn.isHidden()) else 0
        assert need + line <= width, (width, need)
    # On a pane this narrow the category column's button is still there.
    h.resize(220, h.CONTROL_H)
    assert not side.isHidden() and h.switch.isHidden() and h.size_btn.isHidden()
    host.deleteLater()


def test_a_control_a_page_has_no_use_for_stays_hidden(app):
    h, f, side, focus, host = _header(app)
    h.resize(1400, h.CONTROL_H)
    h.set_off(h.switch, True)                         # Downloaded's series: no switch
    assert h.switch.isHidden() and not h.stepped_aside(h.switch)
    h.resize(1500, h.CONTROL_H)
    assert h.switch.isHidden()
    h.set_off(h.switch, False)
    assert not h.switch.isHidden()
    h.set_off(side, True)
    assert side.isHidden()
    h.set_off(side, False)
    assert not side.isHidden()
    # No steps: no size button, whatever the room.
    h.set_sizes([])
    assert h.size_btn.isHidden() and not h.stepped_aside(h.size_btn)
    host.deleteLater()


def test_the_tails_look_like_the_sort(app):
    h, f, side, focus, host = _header(app)
    assert side.size() == QSize(h.CONTROL_H, h.CONTROL_H)
    assert h.sort_btn.styleSheet() == h.size_btn.styleSheet()
    # The same look, under the button's own name (a selector for another
    # name reaches nothing: the window's buttons came out white).
    assert side.styleSheet() == h._tool_css(side.objectName())
    named = QToolButton()
    named.setObjectName("PlaceSideTool")
    h.add_tail(named)
    css = named.styleSheet()
    assert "QToolButton#PlaceSideTool {" in css and "#MediaSort" not in css
    assert css.replace("PlaceSideTool", "MediaSort") == h.sort_btn.styleSheet()
    host.deleteLater()


def test_cards_at_the_size_picked(app):
    from dopeiptv.ui.media_cards import LIST_ROW_H, CardView, list_row_h
    v = CardView(layout="poster")
    v.resize(900, 600)
    assert v.size == "medium" and v.list_row_h == LIST_ROW_H   # as it was
    mins = {}
    for size in view_size.SIZES:
        v.set_size(size)
        assert v.size == size
        assert v.list_row_h == list_row_h(view_size.list_scale(size))
        mins[size] = v.metrics.card_w
    widths = [mins[s] for s in view_size.SIZES]
    assert widths == sorted(widths) and widths[0] < widths[-1], widths
    rows = [list_row_h(view_size.list_scale(s)) for s in view_size.SIZES]
    assert rows == sorted(rows) and rows[1] == LIST_ROW_H
    v.set_size("nonsense")
    assert v.size == "medium"


def test_tv_modes_posters_grow_and_shrink(app):
    from dopeiptv.ui.tv_widgets import TvGrid
    from dopeiptv.ui.tv_widgets import px
    g = TvGrid()
    normal = g.gridSize()
    assert normal == QSize(px(TvGrid.CELL[0]), px(TvGrid.CELL[1]))
    g.set_scale(view_size.tv_mode_scale("larger"))
    big = g.gridSize()
    g.set_scale(view_size.tv_mode_scale("smaller"))
    small = g.gridSize()
    assert small.width() < normal.width() < big.width()
    assert small.height() < normal.height() < big.height()
    g.set_scale(1.0)
    assert g.gridSize() == normal


def test_tv_modes_info_bar_follows_the_picture(app):
    from dopeiptv.ui.tv_widgets import TvInfoBar
    # The bar lies over the player, a child widget. A top-level here is
    # held to the screen's size - 800 x 800 when an earlier test made the
    # QApplication on the offscreen platform's own screen - so it never
    # grew to 1600 wide (the look-ahead's "718 > 718"); a child is not.
    window = QWidget()
    window.resize(2000, 1200)
    host = QWidget(window)
    host.resize(400, 300)
    window.show()
    bar = TvInfoBar(host)
    bar.show()
    app.processEvents()
    first = bar.geometry()
    host.resize(1600, 900)                            # the picture goes full screen
    after = bar.geometry()
    assert after.width() > first.width()
    assert after.width() == 1600 - 2 * int(1600 * 0.05)
    assert after.bottom() <= QRect(host.rect()).bottom()
    # Hidden, it is placed again as it shows.
    bar.hide()
    host.resize(1000, 600)
    bar.show()
    assert bar.geometry().width() == 1000 - 2 * int(1000 * 0.05)
    window.deleteLater()


def test_settings_sidebar_groups_stand_apart(app):
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QPixmap

    from dopeiptv.ui.settings_ui import SettingsPage, SettingsShell, page_icon
    shell = SettingsShell("Search", "none")
    blank = lambda k, sz, c: QPixmap(sz, sz)  # noqa: E731
    for key in ("playback", "guide", "sources"):
        shell.add_page(SettingsPage(key, key.title(), ""), page_icon("gear", blank))
    shell.arrange([("Watch", ["playback", "guide"]), ("Content", ["sources"])])
    nav = shell.nav
    heads = [nav.item(i) for i in range(nav.count())
             if nav.item(i).data(Qt.ItemDataRole.UserRole) is None
             and not nav.item(i).flags() & Qt.ItemFlag.ItemIsSelectable]
    assert len(heads) == 2
    first, second = (h.sizeHint().height() for h in heads)
    # The first heading at the top; each later one with room above it for
    # its hairline - the groups ran together.
    assert first == 20 and second == 40
    assert 0 < shell.nav.delegate.RULE_AT < second - nav.fontMetrics().height()


def test_a_filter_emptied_from_the_list_drops_its_clear_button(app):
    """TV's, Movies' and Series' header filters mirror the list's in one
    way (media_cards.mirror_filter), never with their signals blocked: Qt's
    clear button follows only the field's own textChanged, and Series'
    header, emptied that way while it was hidden, kept its ✕ beside Movies'
    without one."""
    import pathlib
    import time

    from dopeiptv.ui.media_cards import PageHeader, header_filter, mirror_filter

    def spin(ms):
        end = time.time() + ms / 1000
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    def cross(f):
        return [b for b in f.findChildren(QToolButton)
                if b.isVisibleTo(f) and (b.property("opacity") or 0) > 0.01]

    h = PageHeader("Series")
    f = header_filter(h)
    h.resize(700, 40)
    h.show()
    spin(50)
    mirror_filter(f, "abc")
    spin(300)
    assert cross(f), "typed text shows the clear button"
    h.hide()
    mirror_filter(f, "")                         # the list emptied elsewhere
    spin(300)
    h.show()
    spin(300)
    assert f.text() == "" and not cross(f), "an empty filter kept its ✕"
    root = pathlib.Path(__file__).resolve().parent.parent / "dopeiptv" / "ui"
    for name in ("tv_place.py", "mw_place_films.py", "mw_place_series.py"):
        text = (root / name).read_text(encoding="utf-8")
        assert "mirror_filter(" in text, name
        assert "filter.blockSignals" not in text and "f.blockSignals" not in text, name
