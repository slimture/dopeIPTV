"""A selected source and a connected one can be different in Settings."""
from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

pytest.importorskip("PyQt6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6 import sip  # noqa: E402
from PyQt6.QtCore import QSettings  # noqa: E402
from PyQt6.QtWidgets import QApplication, QDialog, QLineEdit, QPushButton  # noqa: E402

from dopeiptv.core.stores import PlaylistStore  # noqa: E402
from dopeiptv.i18n import current_language, set_language, tr  # noqa: E402
from dopeiptv.ui import set_content, set_services  # noqa: E402
from dopeiptv.ui.mw_settings import _SettingsSources  # noqa: E402
from dopeiptv.ui.settings_follow import ShownControls  # noqa: E402
from dopeiptv.ui.settings_ui import PlaylistDelegate, ReorderList, SettingsPage  # noqa: E402

app = QApplication.instance() or QApplication([])


@pytest.fixture
def settings(tmp_path):
    previous = current_language()
    set_language("sv")
    try:
        yield QSettings(str(tmp_path / "source.ini"), QSettings.Format.IniFormat)
    finally:
        set_language(previous)


@pytest.fixture
def sources(settings):
    store = PlaylistStore(settings)
    for pid in ("a", "b"):
        store.add({"id": pid, "name": pid.upper(), "kind": "m3u"})
    requests = []
    win = SimpleNamespace(playlist_store=store, empty=True, _update_playlist_btn=lambda: None,
                          refresh_playlist=lambda: None,
                          switch_playlist=lambda pid, then: requests.append((pid, then)))
    win._no_own_source = lambda: win.empty
    dialog = QDialog()
    page = SettingsPage("playlists", tr("tab_playlists"))
    page.setParent(dialog)
    ctx = SimpleNamespace(win=win, dialog=dialog, pages={"playlists": page}, store=store,
                          nerd_link=lambda *a: None, shared={}, account_of=None, edit_source=None,
                          add_playlist=None)
    set_content.build_sources(ctx)
    buttons = {button.text(): button for button in page.findChildren(QPushButton)}
    listing = page.findChild(ReorderList)

    def finish():
        pid, then = requests.pop()
        win.empty = False
        store.set_active(pid)
        then()

    def badges():
        return [listing.item(i).data(PlaylistDelegate.ROLE)["active"] for i in range(listing.count())]

    yield SimpleNamespace(ctx=ctx, use=buttons[tr("btn_use")], refresh=buttons[tr("btn_refresh")],
                          listing=listing, requests=requests, finish=finish, badges=badges)
    if not sip.isdeleted(dialog):
        sip.delete(dialog)


def test_use_connects_the_saved_choice_after_a_failed_login(sources):
    s = sources
    assert s.ctx.store.active_id == "a" and s.listing.currentRow() == 0
    assert s.badges() == [False, False] and s.use.isEnabled() and not s.refresh.isEnabled()
    s.use.click()
    assert [pid for pid, _ in s.requests] == ["a"]
    s.requests.clear()  # a failed switch has no success callback
    assert s.badges() == [False, False] and s.use.isEnabled()
    s.use.click()
    s.finish()
    assert s.badges() == [True, False] and not s.use.isEnabled() and s.refresh.isEnabled()
    s.use.click()
    assert not s.requests


def test_slow_switch_leaves_the_new_selection_alone(sources):
    s = sources
    s.use.click()
    s.finish()
    s.listing.setCurrentRow(1)
    assert s.use.isEnabled() and not s.refresh.isEnabled()
    s.use.click()
    assert s.badges() == [True, False]
    s.listing.setCurrentRow(0)
    s.finish()
    assert s.listing.currentRow() == 0 and s.badges() == [False, True]
    assert s.use.isEnabled() and not s.refresh.isEnabled()


def test_restore_and_late_success_after_closing_settings(sources):
    s = sources
    handlers = _SettingsSources(s.ctx.win, s.ctx.dialog, None, s.ctx.shared, lambda: False)
    handlers.added()
    s.finish()
    assert s.badges() == [True, False] and not s.use.isEnabled()
    s.listing.setCurrentRow(1)
    s.use.click()
    sip.delete(s.ctx.dialog)
    s.finish()  # a successful connection can arrive after the dialog is gone


def test_removing_the_connected_source_waits_for_the_replacement(sources, monkeypatch):
    s = sources
    s.use.click()
    s.finish()
    monkeypatch.setattr(set_content, "confirm", lambda *args, **kw: True)
    remove = next(b for b in s.ctx.dialog.findChildren(QPushButton) if b.text() == tr("btn_remove"))
    remove.click()
    assert s.ctx.store.active_id == "b" and s.badges() == [False]
    assert s.use.isEnabled() and not s.refresh.isEnabled()
    s.finish()
    assert s.badges() == [True] and not s.use.isEnabled() and s.refresh.isEnabled()


def test_opensubtitles_account_fields_have_distinct_localized_names(settings):
    settings.setValue("os_username", "example")
    settings.setValue("os_password", "sample")
    win = SimpleNamespace(settings=settings, _build_radio_card=lambda *a: None,
                          _build_listenbrainz_card=lambda *a: None)
    page = SettingsPage("integrations", "OpenSubtitles")
    ctx = SimpleNamespace(win=win, dialog=None, pages={"integrations": page}, page_commits={},
                          shown=ShownControls(settings))
    set_services.build_integrations(ctx)
    fields = {e.placeholderText(): e for e in page.findChildren(QLineEdit)}
    user, password = fields[tr("login_username")], fields[tr("login_password")]
    assert user.accessibleName() == tr("login_username")
    assert password.accessibleName() == tr("login_password")
    assert password.echoMode() == QLineEdit.EchoMode.Password
    sip.delete(page)
