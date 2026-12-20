"""Nerd's tabs share their controls with search and the old page links."""
from __future__ import annotations

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtCore import QSettings, Qt  # noqa: E402
from PyQt6.QtGui import QPixmap  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication, QDialog, QPushButton  # noqa: E402

from dopeiptv.core import nerd  # noqa: E402
from dopeiptv.i18n import tr  # noqa: E402
from dopeiptv.ui import nerd_settings  # noqa: E402
from dopeiptv.ui.settings_ui import SettingsPage, SettingsShell, ToggleSwitch, page_icon  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app, tmp_path):
    settings = QSettings(str(tmp_path / "nerd.ini"), QSettings.Format.IniFormat)
    settings.setValue("nerd_enabled", "true")
    nerd.install(settings)
    dialog = QDialog()
    shell = SettingsShell("Search", "None")

    def page(key):
        blank = lambda k, sz, c: QPixmap(sz, sz)  # noqa: E731
        p = shell.add_page(SettingsPage(key, key.title()), page_icon("nerd", blank))
        p.icon_kind, p.icon_base = "nerd", blank
        return p

    status = page("nerd")
    pages = {k: page("nerd_" + k) for k in nerd_settings.PARTS}
    home = page("home_server")
    home.sections(["Devices", "Files", "Access", "Advanced"])
    for section in range(1, 5):
        home.card(section=section).note(str(section))
    shell.set_gated("nerd", [p.key for p in pages.values()])
    try:
        commit = nerd_settings.build(status, settings, dialog, boxes=[], pages=pages,
                                     open_page=shell.show_page, follow_link=shell.follow_link,
                                     show_pages=lambda on: shell.set_group_enabled("nerd", on))
        shell.show_page("nerd")
        shell.ready()
        yield shell, status, pages, home, commit
    finally:
        shell.close()
        dialog.close()
        nerd.install(None)


def test_all_nerd_cards_have_a_tab_and_changing_tabs_stores_nothing(window):
    _shell, status, pages, _home, commit = window
    assert status.tabs is None and pages["diag"].tabs is None
    for part, count in (("net", 3), ("boxes", 3), ("player", 3), ("serve", 4)):
        page = pages[part]
        assert page.tabs.count() == count
        assert {c.section for c in page.cards} == set(range(1, count + 1))
        for section in range(1, count + 1):
            page.select_section(section)
            assert all(c.isHidden() == (c.section != section) for c in page.cards)
    stored = {}
    commit(stored.__setitem__)
    assert stored == {}


def test_search_can_reach_another_tab_and_nerd_still_gates_it(window):
    shell, _status, pages, _home, commit = window
    page = pages["serve"]
    assert shell.follow_link(page.key, section=1)
    sw = next(w for w in page.findChildren(ToggleSwitch) if w.accessibleName() == tr("nerd_mqtt"))
    assert not sw.isVisibleTo(page)
    assert page.apply_filter("MQTT")
    assert sw.isVisibleTo(page)
    page.apply_filter("")
    page.reveal_row(sw)
    assert sw.isVisibleTo(page)
    sw.setChecked(True)
    page.select_section(4)
    assert not sw.isVisibleTo(page)
    stored = {}
    commit(stored.__setitem__)
    assert stored == {"nerd_mqtt": "true"}
    commit.switch.setChecked(False)
    assert not shell.follow_link(page.key, section=3)
    shell.search.setText("MQTT")
    assert page.key not in shell.search_hits()


def test_server_and_vlan_go_to_home_advanced_even_after_a_different_tab(window):
    shell, status, pages, home, _commit = window
    serve = pages["serve"]
    serve.select_section(4)
    entry = next(r for r in status.findChildren(nerd_settings._PartRow)
                 if r.accessibleName() == serve.title)
    QTest.keyClick(entry, Qt.Key.Key_Return)
    assert shell.current_key() == serve.key
    for page, section in ((serve, 1), (pages["net"], 3)):
        if page is not serve:
            assert shell.follow_link(page.key, section=section)
        link = next(b for b in page.findChildren(QPushButton) if b.accessibleName() == tr("hs_title"))
        assert link.isVisibleTo(page)
        home.select_section(1)
        link.click()
        assert shell.current_key() == home.key and not home.cards[3].isHidden()


def test_command_palette_distinguishes_the_three_ports(window):
    shell, _status, pages, _home, _commit = window
    page = pages["serve"]
    hits = [h for h in shell.index() if h["page"] == page.key and h["name"] == tr("nerd_remote_port")]
    assert len(hits) == len({h["where"] for h in hits}) == 3
    for hit in hits:
        section = page.cards[hit["card"]].section
        assert page.section_title(section) in hit["where"]
        assert shell.highlight(page.key, hit["card"], hit["row"], hit["name"])
        assert page.active_section() == section


def test_search_for_disabled_controls_finds_the_prerequisite_without_changing_it(window):
    shell, _status, pages, _home, commit = window
    for part, query, control in (("serve", "MQTT 1883", "nerd_mqtt"),
                                 ("serve", "webhook authorization", "nerd_hooks"),
                                 ("net", "DNS DoH URL", "nerd_dns"),
                                 ("net", "wg0", "nerd_vpn_guard")):
        page = pages[part]
        shell.search.setText(query)
        assert page.key in shell.search_hits()
        row = next(w for c in page.cards for w, _ in c.rows
                   if getattr(w, "label", None) is not None and w.label.text() == tr(control))
        assert row.isVisibleTo(page.body)
        shell.search.clear()
    stored = {}
    commit(stored.__setitem__)
    assert stored == {}
