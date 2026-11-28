"""Manage categories… acts on every row selected at once: Hide, Lock and
Unlock go to each one, the PIN is asked once, and Rename needs exactly one."""
from __future__ import annotations

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtWidgets import QApplication, QListWidget  # noqa: E402

from dopeiptv.core.stores import CategoryOverrides  # noqa: E402
from dopeiptv.ui import message_box  # noqa: E402
from dopeiptv.ui.dialogs import ContentManagerDialog  # noqa: E402

CATS = [
    {"category_id": "1", "category_name": "News"},
    {"category_id": "2", "category_name": "Sport"},
    {"category_id": "3", "category_name": "Movies"},
]


@pytest.fixture()
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _answers(monkeypatch):
    """Hide all others asks first; here it is answered Hide, and what it was
    asked is kept (title, words, the two buttons)."""
    asked: list = []

    def confirm(parent, title, text, **kw):
        asked.append((title, text, kw))
        return confirm.answer

    confirm.answer = True
    monkeypatch.setattr(message_box, "confirm", confirm)
    return confirm, asked


class Settings:
    def __init__(self) -> None:
        self.d: dict = {}

    def value(self, key, default=None):
        return self.d.get(key, default)

    def setValue(self, key, value):
        self.d[key] = value

    def sync(self):
        pass


class Window:
    """Stands in for the main window: the PIN is always there, not unlocked."""

    def __init__(self, overrides) -> None:
        self.overrides = overrides
        self.pin_asks = 0
        self.unlock_asks = 0
        self.parental = type("P", (), {"lock_session": lambda self: None})()

    def _ensure_pin_configured(self) -> bool:
        self.pin_asks += 1
        return True

    def _request_unlock(self) -> bool:
        self.unlock_asks += 1
        return True


def _dialog():
    ov = CategoryOverrides(Settings())
    win = Window(ov)
    dlg = ContentManagerDialog(None, "live", CATS, ov)
    dlg.window = win
    return dlg, dlg.findChildren(QListWidget)[0], win, ov


def _select(lw, *names):
    lw.clearSelection()
    for i in range(lw.count()):
        if any(n in lw.item(i).text() for n in names):
            lw.item(i).setSelected(True)


def test_several_rows_are_selected_at_once(app):
    dlg, lw, _, _ = _dialog()
    _select(lw, "News", "Movies")
    assert len(dlg._selected_cids()) == 2
    dlg.close()


def test_hide_applies_to_every_selected_row(app):
    dlg, lw, _, ov = _dialog()
    _select(lw, "News", "Sport")
    dlg.hide_btn.click()
    assert ov.is_hidden("live", "1") and ov.is_hidden("live", "2")
    assert not ov.is_hidden("live", "3")
    # all hidden now, so the same button unhides them all
    _select(lw, "News", "Sport")
    dlg.hide_btn.click()
    assert not ov.is_hidden("live", "1") and not ov.is_hidden("live", "2")
    dlg.close()


def test_hide_with_mixed_rows_hides_them_all(app):
    dlg, lw, _, ov = _dialog()
    ov.update("live", "1", hidden=True)
    _select(lw, "News", "Movies")
    dlg.hide_btn.click()
    assert ov.is_hidden("live", "1") and ov.is_hidden("live", "3")
    dlg.close()


def test_lock_asks_the_pin_once_for_all_rows(app):
    dlg, lw, win, ov = _dialog()
    _select(lw, "News", "Sport", "Movies")
    dlg.lock_btn.click()
    assert win.pin_asks == 1
    assert all(ov.is_locked("live", c) for c in ("1", "2", "3"))
    dlg.close()


def test_unlock_asks_once_and_only_changes_locked_rows(app):
    dlg, lw, win, ov = _dialog()
    ov.update("live", "1", locked=True)
    ov.update("live", "2", locked=True)
    _select(lw, "News", "Sport", "Movies")
    dlg.lock_btn.click()   # mixed: locks all three
    assert win.pin_asks == 1 and all(ov.is_locked("live", c) for c in ("1", "2", "3"))
    _select(lw, "News", "Sport", "Movies")
    dlg.lock_btn.click()   # all locked: unlocks all, asked once
    assert win.unlock_asks == 1
    assert not any(ov.is_locked("live", c) for c in ("1", "2", "3"))
    dlg.close()


def test_rename_needs_exactly_one_row(app, monkeypatch):
    dlg, lw, _, ov = _dialog()
    _select(lw, "News", "Sport")
    assert not dlg.rename_btn.isEnabled()
    asked = []
    monkeypatch.setattr(message_box, "get_text", lambda *a, **k: asked.append(1) or ("", False))
    dlg._rename()
    assert asked == []
    _select(lw, "News")
    assert dlg.rename_btn.isEnabled()
    monkeypatch.setattr(message_box, "get_text", lambda *a, **k: ("Headlines", True))
    dlg._rename()
    assert ov.display_name("live", "1", "") == "Headlines"
    dlg.close()


def _texts(lw):
    return [lw.item(i).text() for i in range(lw.count())]


def test_hidden_categories_are_grouped_under_a_heading(app):
    dlg, lw, _, ov = _dialog()
    ov.update("live", "2", hidden=True)
    dlg._populate()
    texts = _texts(lw)
    assert texts[0].endswith("Hidden (1)") and texts[1] == "Sport"
    assert any(t.endswith("Visible (2)") for t in texts)
    # no inline status flags any more
    assert not any("[" in t for t in texts)
    dlg.close()


def test_headings_never_join_a_selection(app):
    dlg, lw, _, ov = _dialog()
    ov.update("live", "2", hidden=True)
    dlg._populate()
    lw.selectAll()
    cids = dlg._selected_cids()
    assert None not in cids and set(cids) == {"1", "2", "3"}
    dlg.close()


def test_hide_all_others_keeps_only_the_selection(app):
    dlg, lw, _, ov = _dialog()
    ov.update("live", "3", hidden=True)   # a selected one that was hidden
    _select(lw, "News", "Movies")
    dlg.others_btn.click()
    assert not ov.is_hidden("live", "1")
    assert ov.is_hidden("live", "2")
    assert not ov.is_hidden("live", "3")
    dlg.close()


def test_hide_all_others_is_off_without_a_selection(app):
    dlg, lw, _, _ = _dialog()
    lw.clearSelection()
    assert not dlg.others_btn.isEnabled()
    dlg.close()


def _heading(lw, prefix):
    return next(lw.item(i) for i in range(lw.count())
                if lw.item(i).text().endswith(prefix))


def test_a_group_folds_and_unfolds_from_its_heading(app):
    dlg, lw, _, ov = _dialog()
    ov.update("live", "2", hidden=True)
    dlg._populate()
    lw.setCurrentItem(_heading(lw, "Hidden (1)"))
    dlg.eventFilter(lw, _key(Qt.Key.Key_Return))
    texts = _texts(lw)
    assert "Sport" not in texts and texts[0].startswith("▸")
    dlg._toggle_group("hidden")
    assert "Sport" in _texts(lw)
    dlg.close()


def test_a_click_on_the_heading_folds_it(app):
    dlg, lw, _, ov = _dialog()
    ov.update("live", "2", hidden=True)
    dlg._populate()
    dlg._clicked(_heading(lw, "Hidden (1)"))
    assert "Sport" not in _texts(lw)
    dlg.close()


def test_a_folded_group_is_not_acted_on(app):
    dlg, lw, _, ov = _dialog()
    ov.update("live", "2", hidden=True)
    dlg._populate()
    lw.selectAll()
    dlg._toggle_group("hidden")
    assert set(dlg._selected_cids()) == {"1", "3"}
    dlg.close()


def test_the_filter_narrows_the_list_by_name(app):
    dlg, lw, _, _ = _dialog()
    dlg.filter.setText("mov")
    dlg._timer.stop()
    dlg._rebuild()
    texts = _texts(lw)
    assert "Movies" in texts and "News" not in texts and "Sport" not in texts
    assert dlg.none_label.isHidden()
    dlg.close()


def test_the_filter_says_when_nothing_matches(app):
    dlg, lw, _, _ = _dialog()
    dlg.filter.setText("zzz")
    dlg._rebuild()
    assert lw.count() == 0
    assert not dlg.none_label.isHidden()
    dlg.close()


def test_a_filtered_out_row_leaves_the_selection(app):
    dlg, lw, _, _ = _dialog()
    _select(lw, "News", "Sport")
    dlg.filter.setText("sport")
    dlg._rebuild()
    assert dlg._selected_cids() == ["2"]
    dlg.close()


def test_hide_others_covers_filtered_out_categories(app):
    dlg, lw, _, ov = _dialog()
    _select(lw, "News")
    dlg.filter.setText("news")
    dlg._rebuild()
    dlg.others_btn.click()
    assert ov.is_hidden("live", "2") and ov.is_hidden("live", "3")
    assert not ov.is_hidden("live", "1")
    dlg.close()


def test_a_big_change_is_saved_once(app, monkeypatch):
    dlg, lw, _, ov = _dialog()
    saves = []
    monkeypatch.setattr(ov, "_save", lambda: saves.append(1))
    lw.selectAll()
    dlg.hide_btn.click()
    assert len(saves) == 1
    assert all(ov.is_hidden("live", c) for c in ("1", "2", "3"))
    dlg.close()


def test_a_large_list_builds_and_filters_quickly(app):
    import time
    many = [{"category_id": str(i), "category_name": f"Category {i:05d}"} for i in range(8000)]
    ov = CategoryOverrides(Settings())
    for i in range(0, 8000, 3):
        ov.update("live", str(i), hidden=True)
    dlg = ContentManagerDialog(None, "live", many, ov)
    dlg.window = Window(ov)
    lw = dlg.findChildren(QListWidget)[0]
    t0 = time.monotonic()
    dlg.filter.setText("0042")
    dlg._rebuild()
    assert time.monotonic() - t0 < 1.0
    assert lw.count() > 0
    lw.selectAll()
    t0 = time.monotonic()
    dlg.others_btn.click()
    assert time.monotonic() - t0 < 5.0
    dlg.close()


def _key(key):
    from PyQt6.QtCore import QEvent
    from PyQt6.QtGui import QKeyEvent
    return QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)


def test_hide_others_asks_first_with_how_many_also_out_of_sight(app, _answers):
    confirm, asked = _answers
    dlg, lw, _, ov = _dialog()
    _select(lw, "News")
    dlg.filter.setText("news")          # Sport and Movies are filtered out
    dlg._rebuild()
    dlg.others_btn.click()
    assert len(asked) == 1
    title, text, kw = asked[0]
    assert "2" in text and "2" in kw["yes"]
    assert ov.is_hidden("live", "2") and ov.is_hidden("live", "3")
    dlg.close()


def test_hide_others_answered_no_changes_nothing(app, _answers):
    confirm, asked = _answers
    confirm.answer = False
    dlg, lw, _, ov = _dialog()
    ov.update("live", "1", hidden=True)
    dlg._populate()
    _select(lw, "News")
    dlg.others_btn.click()
    assert asked
    assert ov.is_hidden("live", "1")                 # the selected one not shown either
    assert not ov.is_hidden("live", "2") and not ov.is_hidden("live", "3")
    dlg.close()


def test_hide_others_with_one_to_hide_says_it_in_the_singular(app, _answers):
    confirm, asked = _answers
    dlg, lw, _, ov = _dialog()
    _select(lw, "News", "Sport")
    dlg.others_btn.click()
    assert "1 category" in asked[0][1]
    assert ov.is_hidden("live", "3")
    dlg.close()


def test_hide_others_with_nothing_else_to_hide_asks_nothing(app, _answers):
    confirm, asked = _answers
    dlg, lw, _, ov = _dialog()
    ov.update("live", "2", hidden=True)
    ov.update("live", "3", hidden=True)
    ov.update("live", "1", hidden=True)
    dlg._populate()
    _select(lw, "News")
    dlg.others_btn.click()
    assert asked == []
    assert not ov.is_hidden("live", "1")             # shown again, no question
    dlg.close()


def test_a_hidden_category_that_is_locked_says_so(app):
    from dopeiptv.i18n import tr
    dlg, lw, _, ov = _dialog()
    ov.update("live", "2", hidden=True, locked=True)
    ov.update("live", "3", hidden=True)
    dlg._populate()
    texts = [lw.item(i).text() for i in range(lw.count())]
    assert any("Sport" in t and tr("cat_locked_suffix") in t for t in texts)
    assert not any("Movies" in t and tr("cat_locked_suffix") in t for t in texts)
    dlg.close()
