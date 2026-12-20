"""First-source guidance, live changes and links in the real Settings shell."""
from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

pytest.importorskip("PyQt6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6 import sip  # noqa: E402
from PyQt6.QtCore import QSettings, Qt  # noqa: E402
from PyQt6.QtGui import QIcon, QPixmap  # noqa: E402
from PyQt6.QtWidgets import QApplication, QDialog, QPushButton, QVBoxLayout  # noqa: E402

from dopeiptv import i18n  # noqa: E402
from dopeiptv.core.stores import PlaylistStore  # noqa: E402
from dopeiptv.i18n import tr  # noqa: E402
from dopeiptv.ui import set_content  # noqa: E402
from dopeiptv.ui.settings_ui import (  # noqa: E402
    PlaylistDelegate, ReorderList, SettingsPage, SettingsShell, settings_style,
)

app = QApplication.instance() or QApplication([])


@pytest.fixture
def setup(tmp_path):
    dialogs = []
    before = i18n.current_language()

    def build(lang="sv", *, kids=False, unavailable=False):
        i18n.set_language(lang)
        settings = QSettings(str(tmp_path / "sources.ini"), QSettings.Format.IniFormat)
        d = QDialog()
        dialogs.append(d)
        d.setStyleSheet(settings_style())
        if i18n.is_rtl():
            d.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        shell = SettingsShell(tr("set_search"), tr("set_search_none"))
        QVBoxLayout(d).addWidget(shell)
        pages = {}
        for key, title in (("general", "set_page_general"), ("playlists", "set_page_sources"),
                           ("local", "nav_local"), ("home_server", "hs_title")):
            pages[key] = shell.add_page(SettingsPage(key, tr(title)), QIcon())
        if not kids:
            pages["home_server"].sections([tr("hs_tab_devices"), tr("hs_tab_files")])
        shell.arrange([("Settings", list(pages))])
        events = []
        win = SimpleNamespace(settings=settings, current=True, kids=kids, serving=False,
                              _action_pixmap=lambda *_: QPixmap(), _local_dirs=lambda: [],
                              _update_playlist_btn=lambda: events.append("sidebar"),
                              refresh_playlist=lambda: events.append("refresh"),
                              _format_account=lambda *args: "OK")
        win._profile_kids = lambda: win.kids
        store = None if unavailable else PlaylistStore(settings)
        ctx = SimpleNamespace(win=win, pages=pages, dialog=d, shell=shell, store=store,
                              events=events, current_profile=lambda: win.current,
                              shared={"home_server": SimpleNamespace(server_on=lambda: win.serving)},
                              is_on=lambda *_: False, nerd_link=lambda *_: None,
                              add_playlist=lambda: events.append("add"),
                              edit_source=lambda pid: events.append(("edit", pid)),
                              account_of=lambda pl, done: events.append(("account", pl["id"])))
        pages["playlists"].set_builder(lambda: set_content.build_sources(ctx))
        pages["local"].set_builder(lambda: set_content.build_local(ctx))
        shell.show_page("general")
        shell.ready()
        d.resize(710, 480)
        d.show()
        app.processEvents()
        return ctx

    try:
        yield build
    finally:
        for d in dialogs:
            sip.delete(d)
        i18n.set_language(before)


def button(ctx, key):
    return next(b for b in ctx.dialog.findChildren(QPushButton) if b.text() == tr(key))


def link(page, key):
    return next(r.link for c in page.cards for r, _ in c.rows
                if getattr(r, "link", None) is not None and r.label.text() == tr(key))


@pytest.mark.parametrize("language", ["en", "sv", "de", "ar"])
def test_empty_page_has_one_primary_action_and_fits_narrow_windows(setup, language):
    ctx = setup(language)
    ctx.shell.show_page("playlists")
    app.processEvents()
    page = ctx.pages["playlists"]
    first = button(ctx, "sources_add")
    assert first.isVisible() and first.isEnabled() and first.objectName() == "Primary"
    assert not page.findChild(ReorderList).isVisible()
    assert not button(ctx, "btn_use").isVisible()
    assert not button(ctx, "btn_refresh").isVisible()
    titles = [card.property("_title").text() for card in page.cards if card.isVisible()]
    assert titles == [tr("sources_first"), tr("sources_need"), tr("sources_other")]
    assert not page.horizontalScrollBar().maximum()
    assert not ctx.events
    first.click()
    assert ctx.events == ["add"]
    ctx.win.current = False
    first.click()
    assert ctx.events == ["add"]


def test_search_can_find_the_first_action_and_follow_links_without_loading_sources(setup):
    ctx = setup()
    page = ctx.pages["playlists"]
    shell = ctx.shell
    for query in ("M3U", "Xtream", "XMLTV", "Plex"):
        shell.search.setText(query)
        assert "playlists" in shell.search_hits()
        assert button(ctx, "sources_add").isVisibleTo(shell.results)
    assert not ctx.events
    ctx.pages["home_server"].select_section(2)
    for key, target in (("sources_local", "local"), ("sources_server", "home_server")):
        shell.search.setText(tr(key))
        action = link(page, key)
        assert action.isVisibleTo(shell.results)
        action.click()
        assert shell.current_key() == target and not shell.search.text()
    assert ctx.pages["home_server"].active_section() == 1
    assert not ctx.events and not ctx.win.serving


def test_add_from_a_search_with_other_results_returns_to_sources(setup):
    ctx = setup()
    ctx.pages["general"].card().row("XMLTV")
    ctx.shell.search.setText("XMLTV")
    assert ctx.shell.current_key() == "general" and not ctx.events
    button(ctx, "sources_add").click()
    assert ctx.events == ["add"]
    assert ctx.shell.current_key() == "playlists" and not ctx.shell.search.text()


def test_first_add_restore_and_last_removal_in_one_window(setup, monkeypatch):
    ctx = setup()
    page = ctx.pages["playlists"]
    ctx.shell.show_page("playlists")
    listing = page.findChild(ReorderList)
    actions = ctx.shared["sources"]

    def commands():
        return {r["name"]: r for r in ctx.shell.index() if r["page"] == "playlists"}

    def highlight(entry):
        assert ctx.shell.highlight("playlists", entry["card"], entry["row"], entry["name"])
        return ctx.shell.found_row()

    def add():
        ctx.store.add({"id": "a", "kind": "m3u", "name": "Nordic",
                       "server": "https://example.invalid/path?password=secret"})
        actions["reload"]()
        actions["select"]("a")
        actions["connected"]()

    ctx.add_playlist = add
    empty = commands()
    assert tr("set_account") not in empty
    button(ctx, "sources_add").click()
    saved = commands()
    assert tr("sources_connect") not in saved
    assert highlight(empty[tr("sources_connect")]).isAncestorOf(button(ctx, "btn_add"))
    assert listing.isVisible() and not button(ctx, "sources_add").isVisible()
    assert button(ctx, "btn_add").isVisible() and not button(ctx, "btn_use").isEnabled()
    item = listing.item(0)
    assert item.data(PlaylistDelegate.ROLE)["active"]
    assert tr("pl_in_use") in item.data(Qt.ItemDataRole.AccessibleTextRole)
    assert item.data(PlaylistDelegate.ROLE)["server"] == "https://example.invalid"
    assert "secret" not in repr(ctx.shell.index())
    button(ctx, "btn_edit").click()
    button(ctx, "btn_refresh").click()
    assert ctx.events == ["sidebar", ("edit", "a"), "refresh"]
    monkeypatch.setattr(set_content, "confirm", lambda *a, **k: True)
    button(ctx, "btn_remove").click()
    assert button(ctx, "sources_add").isVisible() and not listing.isVisible()
    assert highlight(saved[tr("set_account")]).isAncestorOf(button(ctx, "sources_add"))
    assert commands().keys() == empty.keys()
    add()
    assert listing.isVisible() and not button(ctx, "sources_add").isVisible()


def test_indexing_a_saved_account_waits_for_an_actual_visit(setup):
    ctx = setup()
    ctx.store.add({"id": "a", "kind": "xtream", "name": "Nordic",
                   "server": "nordic:secret@example.invalid:8080/"})
    ctx.shell.search.setText("Nordic")
    assert "playlists" in ctx.shell.search_hits() and ctx.shell.index()
    assert "secret" not in repr(ctx.shell.index())
    listing = ctx.pages["playlists"].body.findChild(ReorderList)
    assert listing.item(0).data(PlaylistDelegate.ROLE)["server"] == "example.invalid:8080"
    ctx.shell.search.clear()
    assert not ctx.events
    ctx.shell.show_page("playlists")
    assert ctx.events == [("account", "a")]


def test_unavailable_management_does_not_offer_first_source(setup):
    ctx = setup(unavailable=True)
    ctx.shell.show_page("playlists")
    assert not button(ctx, "sources_add").isVisible()
    assert not button(ctx, "btn_add").isEnabled()
    assert not ctx.events


def test_local_sharing_only_on_this_computers_running_server_for_an_adult(setup):
    ctx = setup()
    ctx.shell.show_page("local")
    sharing = link(ctx.pages["local"], "srv_lib")
    assert not sharing.isVisible()
    ctx.shell.show_page("home_server")
    ctx.win.serving = True
    ctx.shell.show_page("local")
    assert sharing.isVisible()
    sharing.click()
    assert ctx.shell.current_key() == "home_server"
    assert ctx.pages["home_server"].active_section() == 2
    ctx.shell.show_page("local")
    ctx.win.kids = True
    sharing.click()
    assert ctx.shell.current_key() == "local"
    child = setup(kids=True)
    child.win.serving = True
    child.shell.search.setText(tr("srv_lib"))
    assert "local" not in child.shell.search_hits()
