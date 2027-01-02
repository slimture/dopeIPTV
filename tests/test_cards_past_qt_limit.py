"""A place's cards taller than Qt draws a widget (ui/media_cards.py
_PaintedView.TALLEST): the page's bar, the wheel and the keyboard
reach every card on both sides of the limit, the same way - one page with
the limit lowered under its height beside one that has room."""
import os

import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

N = 1500


@pytest.fixture(scope="module")
def app():
    from PyQt6.QtWidgets import QApplication
    a = QApplication.instance() or QApplication([])
    from dopeiptv.ui import theme as th
    th.apply_theme(theme="graphite")
    return a


def _spin(app, n=6):
    for _ in range(n):
        app.processEvents()


@pytest.fixture(params=["fits", "tall", "tall list", "tall right to left"])
def place(app, request):
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QWidget
    from dopeiptv.ui import media_cards as mc
    page = mc.PlacePage("Movies")
    page.resize(900, 700)
    row = QWidget()
    row.setFixedHeight(300)                             # Popular right now, say
    page.add_row(row)
    view = mc.CardView(None, "list" if "list" in request.param else "poster")
    if request.param != "fits":
        view.TALLEST, view.EDGE = 30_000, 1_000
    if "right" in request.param:
        page.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    page.set_content(view)
    view.set_items([mc.Card(key=str(i), title=f"Film {i}") for i in range(N)])
    page.show()
    _spin(app)
    assert view._tall == (request.param != "fits")
    assert view.height() <= 30_000 or not view._tall
    yield page, view
    page.close()
    page.deleteLater()
    _spin(app)


def _shown(view):
    """The rows whose cards show, by what Qt finds under the page - the same
    ones the view asks pictures for."""
    from PyQt6.QtCore import QPoint
    top, bottom = view.shown_span()
    rows = {view.indexAt(QPoint(x, y)).row()
            for y in range(max(0, top), bottom + 1, 20) for x in range(5, view.viewport().width(), 60)}
    rows.discard(-1)
    assert not rows or rows <= set(view.rows_on_screen())
    return rows


def _down(page, view):
    """How far down the page shows its content, in pixels."""
    return page.area.verticalScrollBar().value() + view.verticalScrollBar().value()


def test_the_last_of_a_quarter_of_a_million_is_reached(app):
    """No limit lowered: Qt's own, met by a list of 250 000."""
    from dopeiptv.ui import media_cards as mc
    page = mc.PlacePage("Movies")
    page.resize(900, 700)
    view = mc.CardView(None, "list")
    page.set_content(view)
    many = 250_000
    view.set_items([mc.Card(key=str(i), title="Film") for i in range(many)])
    page.show()
    _spin(app)
    assert view.content_height() > 16_777_215
    bar = page.area.verticalScrollBar()
    bar.setValue(bar.maximum())
    _spin(app)
    assert many - 1 in _shown(view)
    bar.setValue(0)
    assert 0 in _shown(view)
    page.close()
    page.deleteLater()
    _spin(app)


def test_the_wheel_passes_every_card_pixel_by_pixel(app, place):
    page, view = place
    bar = page.area.verticalScrollBar()
    seen, before = set(_shown(view)), _down(page, view)
    assert before == 0 and 0 in seen
    for _ in range(5000):
        bar.setValue(bar.value() + 400)                 # as a wheel's notches do
        now = _down(page, view)
        if now == before:
            break
        assert now - before == 400 or bar.value() == bar.maximum()
        before = now
        seen |= _shown(view)
    assert seen == set(range(N))
    whole = before
    for _ in range(5000):
        bar.setValue(bar.value() - 400)
        now = _down(page, view)
        if now == before:
            break
        assert before - now == 400 or bar.value() == 0
        before = now
    assert before == 0 and 0 in _shown(view) and whole > 30_000


def test_the_bars_handle_goes_as_far_as_it_is_drawn(app, place):
    page, view = place
    bar = page.area.verticalScrollBar()
    bar.setSliderDown(True)
    for part in (0.5, 0.25, 0.9):
        bar.setSliderPosition(round(bar.maximum() * part))
        middle = sorted(_shown(view))[0]
        assert abs(middle / N - part) < 0.1
        at = bar.value()
        assert at == round(bar.maximum() * part)        # the handle stays under the pointer
    bar.setSliderPosition(bar.maximum())
    assert N - 1 in _shown(view)
    bar.setSliderPosition(0)
    bar.setSliderDown(False)
    assert 0 in _shown(view) and _down(page, view) == 0


def test_the_keyboard_brings_the_card_it_goes_to(app, place):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    page, view = place
    view.setFocus()
    assert view.focus_key("0")

    def on_screen(row):
        top, bottom = view.shown_span()
        r = view.visualRect(view.model_.index(row, 0))
        return r.top() >= top - 1 and r.bottom() <= bottom + 1
    QTest.keyClick(view, Qt.Key.Key_End)
    assert view.currentIndex().row() == N - 1 and on_screen(N - 1)
    QTest.keyClick(view, Qt.Key.Key_Up)
    row = view.currentIndex().row()
    assert row < N - 1 and on_screen(row)
    QTest.keyClick(view, Qt.Key.Key_Home)
    assert view.currentIndex().row() == 0 and on_screen(0)
    for _ in range(60):
        was = view.currentIndex().row()
        QTest.keyClick(view, Qt.Key.Key_Down)
        assert view.currentIndex().row() > was and on_screen(view.currentIndex().row())
    for row in (700, 1400, 710, 3):
        view.focus_key(str(row))
        assert on_screen(row), row


def test_the_place_is_kept_and_let_go_as_the_page_is_laid_out(app, place):
    page, view = place
    bar = page.area.verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    at, shown = bar.value(), _shown(view)
    view.set_items([*view.items()])                     # the same cards drawn again
    _spin(app)
    bar.setValue(at)
    assert _shown(view) == shown
    cols = view.metrics.cols
    page.resize(700, 700)
    _spin(app, 40)
    page.resize(900, 700)
    _spin(app, 40)
    def settled():
        return view.metrics.cols == cols and abs(min(_shown(view)) - min(shown)) <= N * 0.05
    end = time.monotonic() + 5                          # a busy computer lays it out later
    while not settled() and time.monotonic() < end:
        _spin(app)
        time.sleep(0.01)
    assert settled(), (min(shown), min(_shown(view)), cols, view.metrics.cols, at, bar.value(),
                       bar.maximum(), view.size(), page.size())
    page.scroll_to_top()
    assert _down(page, view) == 0
    bar.setValue(bar.maximum())
    view.set_items(view.items()[:3])                    # a filter: it fits again
    _spin(app)
    assert not view._tall and _shown(view) == {0, 1, 2}
