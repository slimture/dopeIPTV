"""The combined Home server page using the real client and host controls."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QSettings
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication, QDialog, QLabel, QPushButton, QWidget

from dopeiptv.core import remote_find, server_link
from dopeiptv.i18n import tr
from dopeiptv.services import home_server as hs
from dopeiptv.ui import message_box, mw_home_server, set_home_devices, set_services
from dopeiptv.ui.home_tiles import StatusHead, TileRow
from dopeiptv.ui.settings_ui import SettingsPage, SettingsShell, ToggleSwitch


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _page(tmp_path, monkeypatch, *, serving=False, paired=False, kids=False):
    class Window(QWidget, mw_home_server._HomeServerMixin):
        pool = None

        def _profile_kids(self):
            return kids

        def _hs_paired(self):
            if paired:
                return server_link.Paired("id", "Cabin", "192.0.2.1", 3676, bytes(32),
                                          "tv", ("watch",), kids)

        def _server_state(self):
            return {"running": serving}

    win = Window()
    win.settings = QSettings(str(tmp_path / "home.ini"), QSettings.Format.IniFormat)
    if serving:
        win.settings.setValue(hs.K_ON, "true")
        win.settings.setValue(hs.K_ON_MOVED, "true")
        win.settings.setValue(hs.K_NAME, "Kitchen")
        win.settings.setValue(remote_find.K_REMOTE, "true")
        api = SimpleNamespace(router_state=lambda: None)
        win._home = SimpleNamespace(running=True, api=api)
    # No server or network is needed for either side of the page.
    monkeypatch.setattr(remote_find, "global_ipv6", lambda: [])
    monkeypatch.setattr(mw_home_server, "run_async", lambda *args: None)
    monkeypatch.setattr(set_home_devices, "run_async", lambda *args: args[2]([]))
    shell = SettingsShell("Search", "None")
    page = shell.add_page(SettingsPage("home_server", tr("hs_title")), QIcon())
    ctx = SimpleNamespace(win=win, dialog=QDialog(), pages={page.key: page}, shared={},
                          page_commits={}, page_follows={}, nerd_link=lambda *args: None)
    set_services.build_home_server(ctx)
    shell.resize(1040, 670)
    shell.show_page(page.key)
    shell.show()
    QApplication.processEvents()
    return ctx, page, shell


def _buttons(page, key):
    return [b for b in page.findChildren(QPushButton) if b.text() == tr(key) and b.isVisible()]


def _switch(page, key):
    return next(s for s in page.findChildren(ToggleSwitch) if s.accessibleName() == tr(key))


def test_role_choice_and_permissions(app, tmp_path, monkeypatch):
    ctx, page, shell = _page(tmp_path, monkeypatch)
    assert not page.tabs.isVisible()
    assert _buttons(page, "srv_start_use_btn")
    monkeypatch.setattr(message_box, "confirm", lambda *args, **kw: False)
    _buttons(page, "srv_start_serve_btn")[0].click()
    assert not page.tabs.isVisible()
    monkeypatch.setattr(message_box, "confirm", lambda *args, **kw: True)
    _buttons(page, "srv_start_serve_btn")[0].click()
    assert page.tabs.isVisible() and page.active_section() == 1
    assert not _buttons(page, "srv_start_use_btn")
    page.select_section(4)
    assert _buttons(page, "srv_start_use_btn")
    assert not _switch(page, "srv_router").isVisible(), "remote access is still off"
    _switch(page, "nerd_server").click()
    assert not page.tabs.isVisible() and _buttons(page, "srv_start_serve_btn")
    assert not ctx.win.settings.allKeys()
    shell.close()


@pytest.mark.parametrize("kids", [False, True])
def test_watch_only_client_has_no_empty_tabs(app, tmp_path, monkeypatch, kids):
    ctx, page, shell = _page(tmp_path, monkeypatch, paired=True, kids=kids, serving=kids)
    assert page.tabs is None or not page.tabs.isVisible()
    assert _buttons(page, "hs_forget") and _switch(page, "hs_watch").isVisible()
    assert not _switch(page, "hs_record").isVisible()
    assert bool(_buttons(page, "srv_start_serve_btn")) == (not kids)
    if kids:
        assert not ctx.shared["home_server"].server_on()
        assert not page.apply_filter("VLAN")
    shell.close()


def test_local_status_on_every_tab_and_separate_paired_server(app, tmp_path, monkeypatch):
    ctx, page, shell = _page(tmp_path, monkeypatch, paired=True, serving=True)
    initial = {k: ctx.win.settings.value(k) for k in ctx.win.settings.allKeys()}
    local = ctx.shared["home_server"].header.findChild(StatusHead)
    for i, key in enumerate(("hs_tab_devices", "hs_tab_files", "hs_tab_remote", "srv_advanced"), 1):
        page.select_section(i)
        app.processEvents()
        assert page.section_title(i) == tr(key)
        assert local.isVisible() and "Kitchen" in local.title.text()
        assert tr("srv_head_on") in local.title.text()
        assert bool(_buttons(page, "hs_forget")) == (i == 4)
        assert _switch(page, "srv_lib").isVisible() == (i == 2)
        assert _switch(page, "srv_router").isVisible() == (i == 4)
        assert not _switch(page, "hs_record").isVisible()
    page.select_section(1)
    vlan = next(r for r in shell.index() if r["name"] == tr("srv_nets_label"))
    assert shell.highlight(page.key, vlan["card"], vlan["row"], vlan["name"])
    assert page.active_section() == 4 and shell.found_row().isVisible()
    assert {k: ctx.win.settings.value(k) for k in ctx.win.settings.allKeys()} == initial
    shell.close()


def test_device_tiles_fit_their_rows_after_resize(app, tmp_path, monkeypatch):
    ctx, page, shell = _page(tmp_path, monkeypatch, serving=True)
    tiles = next(t for t in page.findChildren(TileRow) if t.isVisible())
    heading = next(h for h in page.findChildren(QLabel, "SettingsCardTitle")
                   if h.text() == tr("hs_card_devices") and h.isVisible())
    for width in (1040, 650, 1040):
        shell.resize(width, 670)
        app.processEvents()
        app.processEvents()
        last = tiles.tiles[-1]
        bottom = last.mapTo(page.body, last.rect().bottomLeft()).y()
        top = heading.mapTo(page.body, heading.rect().topLeft()).y()
        assert 0 < top - bottom < 64, (width, top, bottom)
    shell.close()
