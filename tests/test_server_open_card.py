"""Server mode's Settings card: what the tuner is open to without its token,
in plain words for each choice, and the choice stored as made - picking
"Every device on this network" there is told already, so the window's card
about a tuner kept open from before 1.6.9 does not say it again."""
from __future__ import annotations

import pytest
from PyQt6.QtCore import QSettings
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QApplication, QComboBox, QDialog

from dopeiptv.core import nerd
from dopeiptv.services import home_server as hs


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def settings(tmp_path):
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    s.setValue("nerd_enabled", "true")
    nerd.install(s)
    yield s
    nerd.install(None)


def _pages(settings):
    from dopeiptv.ui import nerd_settings
    from dopeiptv.ui.settings_ui import SettingsPage
    blank = lambda k, sz, c: QPixmap(sz, sz)  # noqa: E731
    page = SettingsPage("nerd", "Nerd", "")
    pages = {}
    for key in nerd_settings.PARTS:
        sp = SettingsPage(f"nerd_{key}", key.title(), "")
        sp.icon_kind, sp.icon_base = "nerd", blank
        pages[key] = sp
    commit = nerd_settings.build(page, settings, QDialog(), pages=pages, open_page=lambda k: None)
    return commit, pages


def _open_box(pages):
    return next(c for c in pages["serve"].findChildren(QComboBox) if c.findData(hs.OPEN_HOME) >= 0)


def test_the_mode_chosen_is_stored_even_never_stored_before(app, settings):
    commit, pages = _pages(settings)
    stored: dict = {}
    commit(lambda k, v: stored.__setitem__(k, v))
    assert hs.K_OPEN not in stored and hs.K_OPEN_TOLD not in stored      # untouched: nothing
    box = _open_box(pages)
    box.setCurrentIndex(box.findData(hs.OPEN_DEVICES))
    commit(lambda k, v: stored.__setitem__(k, v))
    assert stored[hs.K_OPEN] == hs.OPEN_DEVICES and hs.K_OPEN_TOLD not in stored
    box.setCurrentIndex(box.findData(hs.OPEN_HOME))
    commit(lambda k, v: stored.__setitem__(k, v))
    assert stored[hs.K_OPEN] == hs.OPEN_HOME and stored[hs.K_OPEN_TOLD] == "true"


def test_a_tuner_kept_open_and_only_looked_at_is_not_told_here(app, settings):
    settings.setValue(hs.K_OPEN, hs.OPEN_HOME)          # kept from before 1.6.9
    commit, pages = _pages(settings)
    stored: dict = {}
    commit(lambda k, v: stored.__setitem__(k, v))
    assert hs.K_OPEN_TOLD not in stored and hs.open_untold(settings)


def test_the_door_chosen_here_lets_a_backup_s_mark_go(app, settings):
    settings.setValue(hs.K_OPEN, hs.OPEN_HOME)
    settings.setValue(hs.K_OPEN_RESTORED, "true")       # a backup put back opened it
    commit, pages = _pages(settings)
    stored: dict = {}
    commit(lambda k, v: stored.__setitem__(k, v))
    assert hs.K_OPEN_RESTORED not in stored, "only looked at: the mark stays"
    box = _open_box(pages)
    box.setCurrentIndex(box.findData(hs.OPEN_OFF))
    commit(lambda k, v: stored.__setitem__(k, v))
    assert stored[hs.K_OPEN] == hs.OPEN_OFF and stored[hs.K_OPEN_RESTORED] == ""


def test_nerd_s_card_refuses_the_api_s_port_and_the_app_s_other_servers(app, settings):
    """As the API's PATCH and the page refuse it: the port field set to the
    API's port, or another of the app's servers', is said under it and not
    stored - the port stored stays; a free one is stored."""
    from dopeiptv.i18n import tr
    from dopeiptv.ui.nerd_check_line import CheckLine
    from dopeiptv.ui.settings_ui import Stepper
    settings.setValue(hs.K_PORT, "40500")
    commit, pages = _pages(settings)
    steppers = [s for s in pages["serve"].findChildren(Stepper) if s.value() == 40500]
    assert len(steppers) == 1
    port = steppers[0]
    port.setValue(3676)                                 # the server API's own
    stored: dict = {}
    commit(lambda k, v: stored.__setitem__(k, v))
    assert stored[hs.K_PORT] == "40500"
    lines = [ln for ln in pages["serve"].findChildren(CheckLine)
             if ln._title == tr("nerd_remote_port")]
    assert len(lines) == 1
    line = lines[0]
    _ran(app, line)                                     # said under the field
    assert tr("hs_adm_port_refused") in line.text.text() and not line.isHidden()
    settings.setValue("phone_remote_port", 40600)       # another of the app's servers
    port.setValue(40600)
    commit(lambda k, v: stored.__setitem__(k, v))
    assert stored[hs.K_PORT] == "40500"
    port.setValue(40700)
    commit(lambda k, v: stored.__setitem__(k, v))
    assert stored[hs.K_PORT] == "40700"
    _ran(app, line)
    assert line.isHidden(), "a free port: nothing to say"


def _ran(app, line):
    import time

    from PyQt6.QtCore import QThreadPool
    line.run()
    end = time.monotonic() + 5
    while line.text.text() == tr_checking() and time.monotonic() < end:
        QThreadPool.globalInstance().waitForDone(50)
        app.processEvents()


def tr_checking():
    from dopeiptv.i18n import tr
    return tr("nerd_ck_checking")
