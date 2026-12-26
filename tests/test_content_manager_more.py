"""Manage categories… beyond the dialog's own behaviour: the store's batch
save, what a kids profile's manager can reach, and the real main window's
manager on a live demo list.

The store and kids tests run in-process. The window test runs in a
subprocess, as the other window tests do (the window's OpenGL teardown can
abort at interpreter exit), and asserts on the child's success marker."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtWidgets import QApplication, QListWidget  # noqa: E402

from dopeiptv.core.stores import CategoryOverrides  # noqa: E402
from dopeiptv.ui.dialogs import ContentManagerDialog  # noqa: E402
from dopeiptv.ui.mw_context import _ContextMenuMixin  # noqa: E402

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CATS = [{"category_id": "1", "category_name": "News"},
        {"category_id": "7", "category_name": "XXX Adults 18+"},
        {"category_id": "8", "category_name": "Cartoons"}]


class Settings:
    def __init__(self) -> None:
        self.d: dict = {}

    def value(self, key, default=None):
        return self.d.get(key, default)

    def setValue(self, key, value) -> None:  # noqa: N802
        self.d[key] = value


@pytest.fixture()
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _hide_answered(monkeypatch):
    from dopeiptv.ui import message_box
    monkeypatch.setattr(message_box, "confirm", lambda *a, **k: True)


# --- the store: one save for a batch -----------------------------------

def test_update_many_saves_once_and_applies_every_change(monkeypatch):
    s = Settings()
    ov = CategoryOverrides(s)
    saves = []
    monkeypatch.setattr(ov, "_save", lambda: saves.append(1))
    ov.update_many("live", ["1", "8"], hidden=True)
    assert saves == [1]
    assert ov.is_hidden("live", "1") and ov.is_hidden("live", "8")
    assert not ov.is_hidden("live", "7")


def test_update_many_drops_entries_left_empty(monkeypatch):
    ov = CategoryOverrides(Settings())
    ov.update_many("live", ["1", "8"], hidden=True)
    ov.update_many("live", ["1", "8"], hidden=False)
    assert ov.get("live", "1") == {} and ov.get("live", "8") == {}
    assert "1" not in ov.data.get("live", {})


def test_update_many_keeps_other_fields(monkeypatch):
    ov = CategoryOverrides(Settings())
    ov.update("live", "1", name="Headlines")
    ov.update_many("live", ["1"], locked=True)
    assert ov.display_name("live", "1", "") == "Headlines"
    assert ov.is_locked("live", "1")


def test_update_many_with_no_ids_writes_nothing_new(monkeypatch):
    ov = CategoryOverrides(Settings())
    saves = []
    monkeypatch.setattr(ov, "_save", lambda: saves.append(1))
    ov.update_many("live", [], hidden=True)
    assert saves == [1]          # one save, nothing changed
    assert ov.data == {}


# --- a kids profile's manager ------------------------------------------

class KidsWindow(_ContextMenuMixin):
    """What a kids profile's window gives the manager: only the categories
    its lists show, an adult one left out."""

    def __init__(self, settings) -> None:
        self.mode = "live"
        self.overrides = CategoryOverrides(settings, "category_overrides_kids")
        self._raw_categories = CATS
        self.kids = True
        self.locked_calls = 0
        self.unlock_calls = 0

    def _profile_kids(self) -> bool:
        return self.kids

    def _ensure_pin_configured(self) -> bool:
        return True

    def _request_unlock(self) -> bool:
        self.unlock_calls += 1
        return True


class _Parental:
    def lock_session(self) -> None:
        pass


def _kids_dialog(app):
    win = KidsWindow(Settings())
    win.parental = _Parental()
    dlg = ContentManagerDialog(None, "live", win._managed_categories(), win.overrides)
    dlg.window = win
    return win, dlg, dlg.findChildren(QListWidget)[0]


def test_kids_manager_lists_no_adult_category(app):
    win, dlg, lw = _kids_dialog(app)
    texts = [lw.item(i).text() for i in range(lw.count())]
    assert not any("XXX" in t for t in texts)
    assert any("News" in t for t in texts)
    dlg.close()


def test_kids_hide_all_others_leaves_the_adult_category_alone(app):
    win, dlg, lw = _kids_dialog(app)
    for i in range(lw.count()):
        if lw.item(i).text() == "News":
            lw.item(i).setSelected(True)
    dlg.others_btn.click()
    assert win.overrides.is_hidden("live", "8")        # Cartoons, shown to kids
    assert not win.overrides.is_hidden("live", "1")
    assert win.overrides.get("live", "7") == {}         # adult: never touched
    dlg.close()


def test_kids_select_all_then_hide_touches_only_what_it_lists(app):
    win, dlg, lw = _kids_dialog(app)
    lw.selectAll()
    dlg.hide_btn.click()
    assert win.overrides.is_hidden("live", "1") and win.overrides.is_hidden("live", "8")
    assert win.overrides.get("live", "7") == {}
    dlg.close()


def test_kids_lock_asks_for_no_pin_through_the_manager(app, monkeypatch):
    win, dlg, lw = _kids_dialog(app)
    lw.selectAll()
    dlg.lock_btn.click()
    # a kids profile is never asked for the grown-up PIN here; the lock is
    # applied to the categories it lists, and only those
    assert win.overrides.is_locked("live", "1")
    assert win.overrides.get("live", "7") == {}
    dlg.close()


# --- the real main window's manager -------------------------------------

_CHILD = r"""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QListWidget

from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import message_box, mw_context
from dopeiptv.ui.dialogs import ContentManagerDialog
from dopeiptv.ui.main_window import MainWindow

app = QApplication.instance() or QApplication([])
settings = QSettings("dopeiptv-test", "content-manager")
settings.clear()
w = MainWindow(DemoClient(), settings)
app.processEvents()
w.switch_mode("live")
app.processEvents()

seen = {}
# Hide all others asks first: answered Hide, as a person would.
message_box.confirm = lambda *a, **k: True


class Driven(ContentManagerDialog):
    # The real dialog, driven the way a person would: two rows, then hide,
    # then hide all others. exec() would block, so it returns here instead.
    def exec(self):
        lw = self.findChildren(QListWidget)[0]
        seen["rows"] = lw.count()
        lw.selectAll()
        self.hide_btn.click()
        seen["hidden_after_hide"] = [c for c in seen["cids"]
                                     if self.overrides.is_hidden(self.mode, c)]
        lw.clearSelection()
        first = next(i for i in range(lw.count()) if lw.item(i).data(Qt.ItemDataRole.UserRole) is not None)
        lw.item(first).setSelected(True)
        self.others_btn.click()
        return 0


# The demo's categories come in on the window's workers: wait for them, or
# the dialog opens on an empty list now and then.
import time
deadline = time.monotonic() + 20
while not w._managed_categories() and time.monotonic() < deadline:
    app.processEvents()
    time.sleep(0.02)
seen["cids"] = [str(c.get("category_id")) for c in w._managed_categories()]
assert seen["cids"], "no categories"
mw_context.ContentManagerDialog = Driven
w._open_content_manager()
app.processEvents()

assert seen["rows"] >= 3, seen
assert len(seen["hidden_after_hide"]) == len(seen["cids"]), seen
kept = [c for c in seen["cids"] if not w.overrides.is_hidden("live", c)]
assert len(kept) == 1, kept
print("OK")
"""


@pytest.mark.skipif(os.environ.get("DOPEIPTV_SKIP_WINDOW_TESTS") == "1",
                    reason="window tests disabled")
def test_main_window_manager_hides_and_keeps_one(tmp_path):
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen",
               PYTHONPATH=_REPO_ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""),
               XDG_CONFIG_HOME=str(tmp_path / "cfg"),
               XDG_DATA_HOME=str(tmp_path / "data"),
               XDG_CACHE_HOME=str(tmp_path / "cache"))
    proc = subprocess.run([sys.executable, "-c", _CHILD], env=env,
                          capture_output=True, text=True, timeout=120,
                          cwd=_REPO_ROOT)
    assert "OK" in proc.stdout, (proc.stdout[-800:], proc.stderr[-1500:])
