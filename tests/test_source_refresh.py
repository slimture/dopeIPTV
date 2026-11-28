"""A source's own page says when its lists were last read and when they are
read again by themselves, with Refresh now beside it (#46) - for the source
in use, the only one refreshed; another one's button waits until it is
used, and offline mode refreshes nothing. The window counts a source's next
refresh from the moment it was put in use, not from the last source's."""
from __future__ import annotations

import time

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtCore import QSettings  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from dopeiptv.core import nerd  # noqa: E402
from dopeiptv.i18n import tr  # noqa: E402
from dopeiptv.ui import source_page as sp  # noqa: E402

NOW = time.mktime((2026, 11, 28, 14, 2, 0, 0, 0, -1))


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def settings(tmp_path, app):
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    nerd.install(s)
    yield s
    nerd.install(None)


class Store:
    def __init__(self, pl: dict) -> None:
        self.pl = dict(pl)

    def get(self, pid):
        return self.pl if pid == self.pl.get("id") else None

    def update(self, pid, **fields) -> None:
        self.pl.update(fields)


def page(state: dict, refresh: str = "2h", **kw):
    pl = {"id": "s1", "name": "IPTV", "kind": "xtream", "server": "http://h:8080",
          "username": "u", "password": "p", "refresh": refresh}
    calls: list = []
    d = sp.SourcePage(pl, store=Store(pl), nerd_on=False,
                      refresh_state=lambda: dict(state),
                      refresh_now=lambda: calls.append(1), **kw)
    return d, calls


# --- the words ---------------------------------------------------------------

def test_the_source_in_use_says_when_it_was_and_will_be_read(app):
    line = sp.refresh_line({"active": True, "last": NOW - 600}, "2h", NOW)
    assert line == tr("src_refresh_last_next", last=sp.clock_text(NOW - 600, NOW),
                      next=sp.clock_text(NOW - 600 + 7200, NOW))


def test_a_refresh_that_is_due_says_within_minutes(app):
    # The window looks every five minutes: one past due is a few minutes off.
    line = sp.refresh_line({"active": True, "last": NOW - 7300}, "2h", NOW)
    assert line == tr("src_refresh_last_soon", last=sp.clock_text(NOW - 7300, NOW))


def test_never_and_at_startup_say_what_happens_instead(app):
    st = {"active": True, "last": NOW - 60}
    assert sp.refresh_line(st, "never", NOW) == tr(
        "src_refresh_last_never", last=sp.clock_text(NOW - 60, NOW))
    assert sp.refresh_line(st, "startup", NOW) == tr(
        "src_refresh_last_startup", last=sp.clock_text(NOW - 60, NOW))


def test_another_source_and_offline_mode_say_why_nothing_is_read(app):
    assert sp.refresh_line({"active": False, "last": None}, "2h", NOW) == tr("src_refresh_not_active")
    assert sp.refresh_line({"active": True, "last": NOW, "offline": True}, "2h", NOW) \
        == tr("src_refresh_offline")


def test_a_moment_of_another_day_has_its_date(app):
    today = sp.clock_text(NOW - 60, NOW)
    week = sp.clock_text(NOW + 7 * 86400, NOW)
    assert len(week) > len(today) and week.endswith(sp.clock_text(NOW + 7 * 86400, NOW + 7 * 86400))


# --- the page ----------------------------------------------------------------

def test_the_page_has_refresh_now_for_the_source_in_use(settings):
    d, calls = page({"active": True, "last": time.time() - 60})
    assert d.refresh_btn is not None and d.refresh_btn.isEnabled()
    assert d.refresh_hint.text().startswith(tr("src_refresh_last_next").split("{")[0])
    d.refresh_btn.click()
    assert calls == [1]


def test_another_sources_button_waits_until_it_is_used(settings):
    d, calls = page({"active": False, "last": None})
    assert not d.refresh_btn.isEnabled()
    assert d.refresh_hint.text() == tr("src_refresh_not_active")


def test_offline_mode_refreshes_nothing(settings):
    d, _ = page({"active": True, "last": time.time(), "offline": True})
    assert not d.refresh_btn.isEnabled()
    assert d.refresh_hint.text() == tr("src_refresh_offline")


def test_the_line_follows_the_choice_made_on_the_page(settings):
    d, _ = page({"active": True, "last": time.time() - 60}, refresh="2h")
    d.refresh.setCurrentIndex(d.refresh.findData("never"))
    assert d.refresh_hint.text().endswith(tr("src_refresh_last_never").split("{last}")[1])


def test_a_page_without_the_windows_word_has_no_refresh_row(settings):
    pl = {"id": "s1", "name": "IPTV", "kind": "xtream", "server": "http://h:8080",
          "username": "u", "password": "p"}
    d = sp.SourcePage(pl, store=Store(pl), nerd_on=False)
    assert d.refresh_btn is None


# --- the window ----------------------------------------------------------------

class _Win:
    """What the window's _source_refresh_state reads."""

    def __init__(self, active_id, offline=False, own=True) -> None:
        self.playlist_store = type("S", (), {"active_id": active_id})()
        self._last_playlist_refresh = 1234.0
        self._off = offline
        self._own = own

    def _offline(self):
        return self._off

    def _no_own_source(self):
        return not self._own


def test_the_window_says_only_the_source_in_use_is_read():
    from dopeiptv.ui.main_window import MainWindow
    fn = MainWindow._source_refresh_state
    assert fn(_Win("s1"), "s1") == {"active": True, "last": 1234.0, "offline": False}
    assert fn(_Win("s1"), "s2") == {"active": False, "last": None, "offline": False}
    assert fn(_Win("s1", offline=True), "s1")["offline"] is True
    # The demo or nothing of one's own in use: no source of the list is read.
    assert fn(_Win("s1", own=False), "s1")["active"] is False


def test_a_source_put_in_use_counts_its_next_refresh_from_then():
    import inspect

    from dopeiptv.ui.main_window import MainWindow
    src = inspect.getsource(MainWindow._use_source)
    at = src.index("self._last_playlist_refresh = time.time()")
    assert at < src.index("self.refresh_playlist(force=False)")
