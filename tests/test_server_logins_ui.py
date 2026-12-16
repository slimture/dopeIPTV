"""The logins for players and Prometheus on screen: the server's page's
section (core/server_page.py: its words, plain text, its own CSP; the
switches saved with the rest) and the window's two switches on Nerd's
server card (ui/nerd_settings.py), each stored as its key. Server mode's
own switch, on Settings > Home server since 1.7.4: tests/test_home_run.py."""
from __future__ import annotations

import pytest
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication

from dopeiptv import i18n
from dopeiptv.core import server_page
from dopeiptv.services import home_server as hs


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_the_page_has_its_logins_section_in_plain_words():
    for k in server_page.WORDS:
        assert i18n.tr(k) != k, k
    html, csp = server_page.render({"bg": "#101010"}, {"bg": "#ffffff"},
                                   {k: i18n.tr(k) for k in server_page.WORDS})
    text = html.decode()
    for part in ('id="sLogins" hidden', 'id="loginName"', 'id="loginKind"', 'id="loginNew"',
                 'id="cLoginMade"', 'id="xtream"', 'id="metrics"', 'api("api/logins"'):
        assert part in text, part
    assert "innerHTML" not in text and "script-src 'sha256-" in csp
    # Made, revoked, and a paired device removed (showDevices).
    assert text.count("banner(e.words || W.srv_offline)") == 4, \
        "a refused login said in the server's words, not as the server being away"
    assert "connect-src 'self'" in csp


def test_the_window_s_server_card_stores_the_two_switches(app, tmp_path):
    from PyQt6.QtGui import QPixmap
    from PyQt6.QtWidgets import QDialog

    from dopeiptv.core import nerd
    from dopeiptv.ui import nerd_settings
    from dopeiptv.ui.settings_ui import SettingsPage, SettingsShell, ToggleSwitch, page_icon
    i18n.set_language("en")
    settings = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    for k, v in (("nerd_enabled", "true"), ("nerd_server", "true"), (hs.K_XTREAM, "true")):
        settings.setValue(k, v)
    shell = SettingsShell("Search", "none")
    page = shell.add_page(SettingsPage("nerd", "Nerd", ""),
                          page_icon("nerd", lambda k, sz, c: QPixmap(sz, sz)))
    d = QDialog()
    try:
        commit = nerd_settings.build(page, settings, d)
        switches = {s.accessibleName(): s for s in page.findChildren(ToggleSwitch)}
        xtream, metrics = switches[i18n.tr("srv_xtream")], switches[i18n.tr("srv_metrics")]
        assert xtream.isChecked() and not metrics.isChecked()
        metrics.setChecked(True)
        xtream.setChecked(False)
        stored: dict = {}
        commit(lambda k, v: stored.__setitem__(k, v))
        assert stored[hs.K_METRICS] == "true" and stored[hs.K_XTREAM] == "false"
    finally:
        nerd.install(None)


def test_a_switch_from_before_1_6_9_is_still_the_server_s_to_settle(app, tmp_path):
    """The other half of tests/test_home_run.py's first switch-on: server
    mode on from before 1.6.9 with no door stored and the card only looked at - nothing stored by the card, so the
    server's first start still finds what that server had (every device on
    this computer's networks) and the window tells it once."""
    from PyQt6.QtGui import QPixmap
    from PyQt6.QtWidgets import QDialog

    from dopeiptv.core import nerd
    from dopeiptv.ui import nerd_settings
    from dopeiptv.ui.settings_ui import SettingsPage, SettingsShell, page_icon
    i18n.set_language("en")
    settings = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    settings.setValue("nerd_enabled", "true")
    settings.setValue(hs.K_ON, "true")
    shell = SettingsShell("Search", "none")
    page = shell.add_page(SettingsPage("nerd", "Nerd", ""),
                          page_icon("nerd", lambda k, sz, c: QPixmap(sz, sz)))
    d = QDialog()
    try:
        commit = nerd_settings.build(page, settings, d)
        commit(settings.setValue)
        assert settings.value(hs.K_OPEN) is None
        assert settings.value(hs.K_OPEN_TOLD) is None
        assert hs.read_config(settings).open == hs.OPEN_HOME
        assert hs.open_untold(settings)
    finally:
        nerd.install(None)


def test_a_card_only_looked_at_with_server_mode_off_still_writes_no_door(app, tmp_path):
    """The other half: the door is not stored for a card only looked at
    while server mode stays off - what an older app's server finds the
    first time it starts is still its own."""
    from PyQt6.QtGui import QPixmap
    from PyQt6.QtWidgets import QDialog

    from dopeiptv.core import nerd
    from dopeiptv.ui import nerd_settings
    from dopeiptv.ui.settings_ui import SettingsPage, SettingsShell, page_icon
    i18n.set_language("en")
    settings = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    settings.setValue("nerd_enabled", "true")
    shell = SettingsShell("Search", "none")
    page = shell.add_page(SettingsPage("nerd", "Nerd", ""),
                          page_icon("nerd", lambda k, sz, c: QPixmap(sz, sz)))
    d = QDialog()
    try:
        commit = nerd_settings.build(page, settings, d)
        stored: dict = {}
        commit(lambda k, v: stored.__setitem__(k, v))
        assert hs.K_OPEN not in stored
    finally:
        nerd.install(None)
