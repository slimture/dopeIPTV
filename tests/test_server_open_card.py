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
    assert stored[hs.K_OPEN_RETOLD] == "true", "chosen here since 1.7.3: not told again"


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
    assert stored.get(hs.K_PORT, "40500") == "40500", "never the refused port"
    lines = [ln for ln in pages["serve"].findChildren(CheckLine)
             if ln._title == tr("nerd_remote_port")]
    assert len(lines) == 1
    line = lines[0]
    _ran(app, line)                                     # said under the field
    assert tr("hs_adm_port_refused") in line.text.text() and not line.isHidden()
    settings.setValue("phone_remote_port", 40600)       # another of the app's servers
    port.setValue(40600)
    commit(lambda k, v: stored.__setitem__(k, v))
    assert stored.get(hs.K_PORT, "40500") == "40500"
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


def _like_settings(settings):
    """Settings' own put (mw_settings._settings_commit): what differs from
    what is stored."""
    def put(k, v):
        cur = settings.value(k)
        if cur is None or str(cur) != str(v):
            settings.setValue(k, v)
    return put


def test_an_open_card_never_writes_back_what_a_paired_admin_changed(app, settings):
    """A paired admin narrows the door and moves the port over the API
    while the card is open: the next commit (any change, or Close) writes
    back none of what the card showed before."""
    settings.setValue(hs.K_OPEN, hs.OPEN_HOME)
    settings.setValue(hs.K_OPEN_TOLD, "true")
    settings.setValue(hs.K_PORT, "40500")
    settings.setValue(hs.K_TUNERS, "2")
    commit, pages = _pages(settings)
    settings.setValue(hs.K_OPEN, hs.OPEN_OFF)
    settings.setValue(hs.K_PORT, "40900")
    settings.setValue(hs.K_TUNERS, "3")
    commit(_like_settings(settings))
    assert settings.value(hs.K_OPEN) == hs.OPEN_OFF and settings.value(hs.K_PORT) == "40900"
    assert settings.value(hs.K_TUNERS) == "3"
    # What the person changes here is written - that alone.
    from dopeiptv.ui.settings_ui import ToggleSwitch
    adult = next(t for t in pages["serve"].findChildren(ToggleSwitch)
                 if t.accessibleName() == __import__("dopeiptv.i18n", fromlist=["tr"]).tr("srv_adult"))
    adult.setChecked(True)
    commit(_like_settings(settings))
    assert settings.value(hs.K_ADULT) == "true"
    assert settings.value(hs.K_OPEN) == hs.OPEN_OFF and settings.value(hs.K_PORT) == "40900"


def test_the_card_follows_what_changed_behind_it_where_the_person_left_it_alone(app, settings):
    from dopeiptv.ui.settings_ui import Stepper
    settings.setValue(hs.K_OPEN, hs.OPEN_HOME)
    settings.setValue(hs.K_OPEN_TOLD, "true")
    settings.setValue(hs.K_PORT, "40500")
    settings.setValue(hs.K_TUNERS, "2")
    commit, pages = _pages(settings)
    tuners = next(s for s in pages["serve"].findChildren(Stepper) if s.value() == 2)
    tuners.setValue(5)                                  # the person's own, not yet stored
    # A paired admin over the API: the door to listed devices, its name kept.
    settings.setValue(hs.K_OPEN, hs.OPEN_DEVICES)
    settings.setValue(hs.K_OPEN_HOSTS, "192.168.1.7")
    settings.setValue(hs.K_OPEN_BY, "Anna's iPad")
    settings.setValue(hs.K_PORT, "40900")
    settings.setValue(hs.K_TUNERS, "3")
    commit.follow({hs.K_OPEN, hs.K_OPEN_HOSTS, hs.K_OPEN_BY, hs.K_PORT, hs.K_TUNERS})
    box = _open_box(pages)
    assert box.currentData() == hs.OPEN_DEVICES
    assert any(s.value() == 40900 for s in pages["serve"].findChildren(Stepper))
    assert tuners.value() == 5, "the person's own change is never overwritten"
    commit(_like_settings(settings))
    assert settings.value(hs.K_OPEN) == hs.OPEN_DEVICES
    assert settings.value(hs.K_OPEN_HOSTS) == "192.168.1.7"
    assert settings.value(hs.K_OPEN_BY) == "Anna's iPad", "followed, not chosen here"
    assert settings.value(hs.K_PORT) == "40900"
    assert settings.value(hs.K_TUNERS) == "5"
    # Chosen here after following: the device's name goes, as before.
    box.setCurrentIndex(box.findData(hs.OPEN_OFF))
    commit(_like_settings(settings))
    assert settings.value(hs.K_OPEN) == hs.OPEN_OFF
    assert settings.value(hs.K_OPEN_BY) in (None, "")


def test_the_devices_field_is_not_followed_while_it_is_typed_in(app, settings):
    from PyQt6.QtWidgets import QLineEdit
    settings.setValue(hs.K_OPEN, hs.OPEN_DEVICES)
    settings.setValue(hs.K_OPEN_HOSTS, "192.168.1.7")
    commit, pages = _pages(settings)
    field = next(e for e in pages["serve"].findChildren(QLineEdit) if e.text() == "192.168.1.7")
    field.setText("192.168.1.7, 192.168.1.9")          # being typed: the door chosen here
    settings.setValue(hs.K_OPEN_HOSTS, "192.168.1.8")
    commit.follow({hs.K_OPEN_HOSTS})
    assert field.text() == "192.168.1.7, 192.168.1.9"


@pytest.mark.parametrize("stored", [False, True])
@pytest.mark.parametrize("wider", [hs.OPEN_HOME, hs.OPEN_DEVICES])
def test_a_door_chosen_and_chosen_back_is_written_back(app, settings, stored, wider):
    """Nobody -> every device (or listed devices) -> Nobody in one visit,
    whether the door was stored before or not: the tuner ends closed as the
    card shows it, never left open while it says Nobody."""
    if stored:
        settings.setValue(hs.K_OPEN, hs.OPEN_OFF)
    commit, pages = _pages(settings)
    put = _like_settings(settings)
    box = _open_box(pages)
    box.setCurrentIndex(box.findData(wider))
    commit(put)
    assert settings.value(hs.K_OPEN) == wider
    box.setCurrentIndex(box.findData(hs.OPEN_OFF))
    commit(put)
    assert settings.value(hs.K_OPEN) == hs.OPEN_OFF and hs.open_mode_of(settings) == hs.OPEN_OFF
    box.setCurrentIndex(box.findData(wider))
    commit(put)
    assert settings.value(hs.K_OPEN) == wider, "and open again: each choice written"


def test_the_card_follows_the_door_again_after_its_own_change(app, settings):
    """The person opens the door here; a paired admin (or the window's
    Close it) closes it again: the card shows it closed and writes nothing
    back."""
    settings.setValue(hs.K_OPEN, hs.OPEN_OFF)
    commit, pages = _pages(settings)
    put = _like_settings(settings)
    box = _open_box(pages)
    box.setCurrentIndex(box.findData(hs.OPEN_HOME))
    commit(put)
    settings.setValue(hs.K_OPEN, hs.OPEN_OFF)
    commit.follow({hs.K_OPEN})
    assert box.currentData() == hs.OPEN_OFF
    commit(put)
    assert settings.value(hs.K_OPEN) == hs.OPEN_OFF


def test_every_door_the_card_writes_lets_the_marks_go_and_says_it_told(app, settings):
    """The marks go with each door the card writes, not only its first:
    a device that opened it since is no longer named once the person
    chooses again, and home chosen again here is told again - though the
    same marks were written earlier in the visit."""
    settings.setValue(hs.K_OPEN, hs.OPEN_OFF)
    settings.setValue(hs.K_OPEN_BY, "Phone")
    commit, pages = _pages(settings)
    put = _like_settings(settings)
    box = _open_box(pages)
    box.setCurrentIndex(box.findData(hs.OPEN_HOME))
    commit(put)
    assert not settings.value(hs.K_OPEN_BY) and settings.value(hs.K_OPEN_TOLD) == "true"
    # A paired admin closes it, then opens it to every device: told again
    # by the window, naming the device (services/server_settings).
    settings.setValue(hs.K_OPEN, hs.OPEN_OFF)
    commit.follow({hs.K_OPEN})
    settings.setValue(hs.K_OPEN, hs.OPEN_HOME)
    settings.setValue(hs.K_OPEN_TOLD, "")
    settings.setValue(hs.K_OPEN_BY, "Tablet")
    commit.follow({hs.K_OPEN, hs.K_OPEN_TOLD, hs.K_OPEN_BY})
    assert box.currentData() == hs.OPEN_HOME
    box.setCurrentIndex(box.findData(hs.OPEN_DEVICES))
    commit(put)
    assert settings.value(hs.K_OPEN) == hs.OPEN_DEVICES and not settings.value(hs.K_OPEN_BY)
    settings.setValue(hs.K_OPEN_BY, "Tablet")           # opened by it again meanwhile
    settings.setValue(hs.K_OPEN_TOLD, "")
    box.setCurrentIndex(box.findData(hs.OPEN_HOME))
    commit(put)
    assert not settings.value(hs.K_OPEN_BY), "the device's name gone again"
    assert settings.value(hs.K_OPEN_TOLD) == "true", "chosen here again: told"


def test_the_devices_field_follows_once_the_focus_leaves_it(app, settings):
    """A change behind the devices' field while it has the focus waits for
    the focus to leave it, then shows - unless the person typed meanwhile:
    then the field stays theirs."""
    from PyQt6.QtWidgets import QLineEdit
    settings.setValue(hs.K_OPEN, hs.OPEN_DEVICES)
    settings.setValue(hs.K_OPEN_HOSTS, "192.168.1.7")
    commit, pages = _pages(settings)
    put = _like_settings(settings)
    serve = pages["serve"]
    serve.show()
    serve.activateWindow()
    field = next(e for e in serve.findChildren(QLineEdit) if e.text() == "192.168.1.7")
    box = _open_box(pages)

    def settle():
        for _ in range(5):
            app.processEvents()
    field.setFocus()
    settle()
    assert field.hasFocus()
    settings.setValue(hs.K_OPEN_HOSTS, "192.168.1.8")
    commit.follow({hs.K_OPEN_HOSTS})
    assert field.text() == "192.168.1.7", "never under the cursor"
    box.setFocus()
    settle()
    assert field.text() == "192.168.1.8"
    commit(put)
    assert settings.value(hs.K_OPEN_HOSTS) == "192.168.1.8"
    # Typed into after a change behind it: the person's own.
    field.setFocus()
    settle()
    settings.setValue(hs.K_OPEN_HOSTS, "192.168.1.9")
    commit.follow({hs.K_OPEN_HOSTS})
    field.setText("192.168.1.8, 192.168.1.20")
    box.setFocus()
    settle()
    assert field.text() == "192.168.1.8, 192.168.1.20"
    serve.close()


def test_the_open_line_says_the_devices_let_in_while_a_change_waits_for_the_field(app, settings):
    """An admin adds a device while the devices' field has the focus: the
    field stays as typed, but the line says what the tuner lets in now -
    never fewer devices than it does."""
    from PyQt6.QtWidgets import QLineEdit

    from dopeiptv.i18n import tr
    from dopeiptv.ui.nerd_check_line import CheckLine
    settings.setValue(hs.K_OPEN, hs.OPEN_DEVICES)
    settings.setValue(hs.K_OPEN_HOSTS, "192.168.1.7")
    commit, pages = _pages(settings)
    serve = pages["serve"]
    serve.show()
    serve.activateWindow()
    field = next(e for e in serve.findChildren(QLineEdit) if e.text() == "192.168.1.7")
    line = next(ln for ln in serve.findChildren(CheckLine) if ln._title == tr("srv_open"))
    box = _open_box(pages)

    def settle():
        for _ in range(5):
            app.processEvents()
    field.setFocus()
    settle()
    assert field.hasFocus()
    settings.setValue(hs.K_OPEN_HOSTS, "192.168.1.7, 192.168.1.8")   # an admin adds one
    commit.follow({hs.K_OPEN_HOSTS})
    _ran(app, line)
    assert field.text() == "192.168.1.7", "the field as it was, under the cursor"
    assert "192.168.1.8" in line.text.text() and "192.168.1.7" in line.text.text()
    box.setFocus()                                      # followed once the focus leaves
    settle()
    _ran(app, line)
    assert field.text() == "192.168.1.7, 192.168.1.8"
    assert "192.168.1.8" in line.text.text()
    serve.close()


def test_a_key_settings_refused_is_still_the_page_s_to_write(app, settings):
    """Settings' put refuses a key (a profile's own, the window built for
    another profile): the page keeps it as changed, and writes it the next
    time it can."""
    from dopeiptv.ui.settings_ui import Stepper
    settings.setValue(hs.K_TUNERS, "2")
    commit, pages = _pages(settings)
    tuners = next(s for s in pages["serve"].findChildren(Stepper) if s.value() == 2)
    tuners.setValue(4)
    commit(lambda k, v: False if k == hs.K_TUNERS else _like_settings(settings)(k, v))
    assert settings.value(hs.K_TUNERS) == "2"
    commit(_like_settings(settings))
    assert settings.value(hs.K_TUNERS) == "4"


def _hosts_field(pages, text):
    from PyQt6.QtWidgets import QLineEdit
    return next(e for e in pages["serve"].findChildren(QLineEdit) if e.text() == text)


def test_a_door_edited_here_is_written_whole_over_a_change_behind_it(app, settings):
    """The door is one: a paired admin changes one part while the person,
    not yet written, changes the other - the commit writes both as the card
    shows them, so the tuner is never open to what the card does not show."""
    # The person edits the devices; an admin opens it to every device.
    settings.setValue(hs.K_OPEN, hs.OPEN_DEVICES)
    settings.setValue(hs.K_OPEN_HOSTS, "192.168.1.7")
    commit, pages = _pages(settings)
    put = _like_settings(settings)
    box = _open_box(pages)
    _hosts_field(pages, "192.168.1.7").setText("192.168.1.7, 192.168.1.8")
    settings.setValue(hs.K_OPEN, hs.OPEN_HOME)
    settings.setValue(hs.K_OPEN_TOLD, "")
    settings.setValue(hs.K_OPEN_BY, "Tablet")
    commit.follow({hs.K_OPEN, hs.K_OPEN_TOLD, hs.K_OPEN_BY})
    commit(put)
    commit(put)
    assert box.currentData() == settings.value(hs.K_OPEN) == hs.OPEN_DEVICES
    assert settings.value(hs.K_OPEN_HOSTS) == "192.168.1.7, 192.168.1.8"
    assert not settings.value(hs.K_OPEN_BY), "the person's door: no device to name"


@pytest.mark.parametrize("was, behind", [(hs.OPEN_HOME, hs.OPEN_OFF), (hs.OPEN_OFF, hs.OPEN_HOME)])
def test_devices_typed_while_hidden_never_put_the_card_s_mode_over_one_chosen_behind_it(
        app, settings, was, behind):
    """Devices picked, an address typed, the mode picked again within one
    commit's moment; meanwhile a paired admin changes the mode. The only
    change is the hidden devices field: the mode stored stays and the card
    shows it - no home written back over a narrowing, no told nor device's
    name changed - and the devices are written for when they are let in."""
    settings.setValue(hs.K_OPEN, was)
    settings.setValue(hs.K_OPEN_TOLD, "true")
    commit, pages = _pages(settings)
    put = _like_settings(settings)
    box = _open_box(pages)
    box.setCurrentIndex(box.findData(hs.OPEN_DEVICES))
    from PyQt6.QtWidgets import QLineEdit
    field = next(e for e in pages["serve"].findChildren(QLineEdit)
                 if e.placeholderText() == "192.168.1.20, 192.168.1.21")
    field.setText("192.168.1.9")
    box.setCurrentIndex(box.findData(was))
    settings.setValue(hs.K_OPEN, behind)                # an admin, meanwhile
    keys = {hs.K_OPEN}
    if behind == hs.OPEN_HOME:
        settings.setValue(hs.K_OPEN_TOLD, "")
        settings.setValue(hs.K_OPEN_BY, "Tablet")
        keys |= {hs.K_OPEN_TOLD, hs.K_OPEN_BY}
    commit.follow(keys)
    commit(put)
    commit(put)
    assert settings.value(hs.K_OPEN) == box.currentData() == behind
    assert settings.value(hs.K_OPEN_HOSTS) == "192.168.1.9"
    if behind == hs.OPEN_HOME:
        assert settings.value(hs.K_OPEN_BY) == "Tablet" and hs.open_untold(settings)
    else:
        assert settings.value(hs.K_OPEN_TOLD) == "true"


def test_a_door_mode_chosen_here_takes_the_devices_the_card_shows(app, settings):
    settings.setValue(hs.K_OPEN, hs.OPEN_OFF)
    settings.setValue(hs.K_OPEN_HOSTS, "192.168.1.7")
    commit, pages = _pages(settings)
    put = _like_settings(settings)
    box = _open_box(pages)
    field = _hosts_field(pages, "192.168.1.7")
    box.setCurrentIndex(box.findData(hs.OPEN_DEVICES))
    settings.setValue(hs.K_OPEN_HOSTS, "10.0.0.99")      # an admin, meanwhile
    commit.follow({hs.K_OPEN_HOSTS})
    commit(put)
    commit(put)
    assert settings.value(hs.K_OPEN) == hs.OPEN_DEVICES
    assert settings.value(hs.K_OPEN_HOSTS) == field.text() == "192.168.1.7"


def test_a_change_behind_a_door_edit_taken_back_is_followed_after_the_commit(app, settings):
    """The person starts to change the door and takes it back; a change
    behind it meanwhile was left for them - once the commit has written
    nothing of the door, the card follows it."""
    settings.setValue(hs.K_OPEN, hs.OPEN_OFF)
    settings.setValue(hs.K_OPEN_HOSTS, "192.168.1.7")
    commit, pages = _pages(settings)
    put = _like_settings(settings)
    box = _open_box(pages)
    field = _hosts_field(pages, "192.168.1.7")
    box.setCurrentIndex(box.findData(hs.OPEN_DEVICES))
    settings.setValue(hs.K_OPEN, hs.OPEN_HOME)            # an admin, meanwhile
    settings.setValue(hs.K_OPEN_HOSTS, "10.0.0.99")
    commit.follow({hs.K_OPEN, hs.K_OPEN_HOSTS})
    assert field.text() == "192.168.1.7", "left for the person's edit"
    box.setCurrentIndex(box.findData(hs.OPEN_OFF))        # taken back
    commit(put)
    assert box.currentData() == hs.OPEN_HOME and field.text() == "10.0.0.99"
    assert settings.value(hs.K_OPEN) == hs.OPEN_HOME
    commit(put)
    assert settings.value(hs.K_OPEN) == hs.OPEN_HOME, "followed: nothing written back"
    assert settings.value(hs.K_OPEN_HOSTS) == "10.0.0.99"


_WINDOW = r"""
import os, sys, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QComboBox, QDialog
_tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, _tmp)
from dopeiptv.core._lazy_requests import requests as rq
def offline(*_a, **_k):
    raise OSError("offline in the test")
rq.get = offline
from dopeiptv.core.series_rules import PAD_BEFORE_KEY
from dopeiptv.providers.client import DemoClient
from dopeiptv.services import home_server as hs
from dopeiptv.ui import main_window as mw_mod
from dopeiptv.ui.main_window import MainWindow
from dopeiptv.ui.settings_ui import SettingsShell, Stepper

app = QApplication.instance() or QApplication([])
s = QSettings(os.path.join(_tmp, "s.ini"), QSettings.Format.IniFormat)
for k, v in (("home_enabled", "false"), ("nerd_enabled", "true"), (hs.K_OPEN, hs.OPEN_HOME),
             (hs.K_OPEN_TOLD, "true"), (hs.K_PORT, "40500"), (hs.K_TUNERS, "2"),
             (PAD_BEFORE_KEY, "2")):
    s.setValue(k, v)
mw_mod.launch_player = lambda *a, **k: None
w = MainWindow(DemoClient(), s)
w.cover.resolver = None
w.show()
seen = {}

def visit(dlg):
    shell = dlg.findChild(SettingsShell)
    shell.show_page("recording")
    shell.show_page("nerd_serve")
    app.processEvents()
    # A paired admin over the server's API, through the window's bridge.
    w._server_do("save", {"changes": {hs.K_OPEN: hs.OPEN_OFF, hs.K_PORT: "40900",
                                      hs.K_TUNERS: "3", PAD_BEFORE_KEY: "7"}})
    box = next(c for c in dlg.findChildren(QComboBox) if c.findData(hs.OPEN_HOME) >= 0)
    seen["door"] = box.currentData()
    seen["ports"] = sorted(st.value() for st in dlg.findChildren(Stepper))
    end = time.time() + 1.0                       # the change timer's commit
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)
    dlg.hide()
    return 0

QDialog.exec = visit
w.open_settings(at_page="nerd_serve")             # and its commit on Close
s.sync()
print("DOOR", s.value(hs.K_OPEN), "PORT", s.value(hs.K_PORT), "TUNERS", s.value(hs.K_TUNERS),
      "PAD", s.value(PAD_BEFORE_KEY), "SHOWN", seen.get("door"), 40900 in seen.get("ports", []),
      flush=True)
os._exit(0)
"""


def test_an_open_settings_window_follows_the_server_and_writes_nothing_back():
    """The window hosts the server; Settings is open on Nerd > Remote and
    automation with Recording built; a paired admin narrows the door, moves
    the port, sets the tuners and the padding: the cards show it, and the
    window's commits - the change timer's and Close's - write none of what
    they showed before."""
    import os
    import subprocess
    import sys
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", _WINDOW], cwd=root, env=env,
                         capture_output=True, text=True, timeout=240)
    line = next((ln for ln in out.stdout.splitlines() if ln.startswith("DOOR ")), "")
    assert line, out.stdout[-2000:] + out.stderr[-4000:]
    assert line.split()[1] == hs.OPEN_OFF, line
    assert "PORT 40900" in line and "TUNERS 3" in line, line
    assert "PAD 7" in line, "the Recording page's padding left as the admin set it: " + line
    assert "SHOWN off True" in line, "the card follows what changed behind it: " + line


_HEAD = r"""
import os, sys, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QComboBox, QDialog
_tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, _tmp)
from dopeiptv.core._lazy_requests import requests as rq
def offline(*_a, **_k):
    raise OSError("offline in the test")
rq.get = offline
from dopeiptv.i18n import tr
from dopeiptv.providers.client import DemoClient
from dopeiptv.services import home_server as hs
from dopeiptv.ui import main_window as mw_mod
from dopeiptv.ui.main_window import MainWindow
from dopeiptv.ui.notices import hub_of
from dopeiptv.ui.settings_ui import SettingsShell, ToggleSwitch

app = QApplication.instance() or QApplication([])
s = QSettings(os.path.join(_tmp, "s.ini"), QSettings.Format.IniFormat)
for k, v in (("home_enabled", "false"), ("nerd_enabled", "true"), (hs.K_PORT, "@PORT@")) + @EXTRA@:
    s.setValue(k, v)
mw_mod.launch_player = lambda *a, **k: None
w = MainWindow(DemoClient(), s)
w.cover.resolver = None
w.show()
seen = {}

def spin(t):
    end = time.time() + t
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)

def box_of(dlg):
    return next(c for c in dlg.findChildren(QComboBox) if c.findData(hs.OPEN_HOME) >= 0)

def card_up():
    return any(m.key == w._OPEN_CARD for m in hub_of(w).messages())
"""

_FIRST_ON = r"""
def visit(dlg):
    dlg.findChild(SettingsShell).show_page("nerd_serve")
    app.processEvents()
    box = box_of(dlg)
    seen["built"] = box.currentData()
    if MODE == "first":
        # Server mode turned on for the first time - on Home server's card,
        # where its switch is - Nerd's door left as shown.
        dlg.findChild(SettingsShell).show_page("home_server")
        app.processEvents()
        sw = next(t for t in dlg.findChildren(ToggleSwitch)
                  if t.accessibleName() == tr("nerd_server"))
        from dopeiptv.ui import message_box
        message_box.confirm = lambda *_a, **_k: True    # its question: yes
        sw.setChecked(True)
        # Settings stores it a moment later and the server starts after;
        # waited for, not timed - a busy machine took longer than 2.5 s.
        end = time.time() + 20
        while time.time() < end and getattr(getattr(w, "_home", None), "config", None) is None:
            spin(0.1)
        spin(0.3)
    else:
        # A file from before 1.6.9 whose switch came on behind the card: the
        # server stores the open door as it starts, and the card shows it.
        s.setValue(hs.K_ON, "true")
        w._server_apply()
        # Waited for, not timed: Python 3.14 on a busy runner took longer
        # than half a second to start it.
        end = time.time() + 20
        while time.time() < end and getattr(getattr(w, "_home", None), "config", None) is None:
            spin(0.1)
        spin(0.5)
    seen["after"] = box.currentData()
    seen["cfg"] = getattr(getattr(w._home, "config", None), "open", None)
    dlg.hide()
    return 0

QDialog.exec = visit
w.open_settings(at_page="nerd_serve")
spin(0.3)
s.sync()
print("RESULT", seen.get("built"), seen.get("after"), s.value(hs.K_OPEN), seen.get("cfg"),
      card_up(), flush=True)
os._exit(0)
"""


def _free_port() -> int:
    """A port nobody holds now - never a fixed one, which another test's
    connection in the ephemeral range may hold while the suite runs in
    parts at once."""
    import socket
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _run_window(extra: str, tail: str) -> str:
    """The window over a settings file of its own with *extra* set, then
    *tail*; its RESULT line."""
    import os
    import subprocess
    import sys
    script = _HEAD.replace("@PORT@", str(_free_port())).replace("@EXTRA@", extra) + tail
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", script], cwd=root, env=env,
                         capture_output=True, text=True, timeout=240)
    line = next((ln for ln in out.stdout.splitlines() if ln.startswith("RESULT ")), "")
    assert line, out.stdout[-2000:] + out.stderr[-4000:]
    return line


def test_server_mode_turned_on_in_the_window_keeps_the_tuner_closed():
    """Server mode never on before, turned on on Settings > Home server's
    card with Nerd's door as it shows - nobody: the server starts with the
    door closed, Nerd's card says so, and no card says the tuner is open as
    before 1.6.9."""
    line = _run_window("()", 'MODE = "first"\n' + _FIRST_ON)
    built, after, stored, cfg, up = line.split()[1:]
    assert (built, after, stored, cfg, up) == ("off", "off", "off", "off", "False"), line


def test_a_door_the_server_stores_as_it_starts_is_shown_on_the_open_card():
    """A file from before 1.6.9 whose switch comes on behind an open
    Settings window: the server stores the open door as it starts, and the
    card shows that door - never Nobody over a tuner open to every device."""
    line = _run_window("()", 'MODE = "behind"\n' + _FIRST_ON)
    built, after, stored, cfg = line.split()[1:5]
    assert (built, stored, cfg) == ("off", "home", "home"), line
    assert after == "home", "the card shows the door the server stored: " + line


_STALE = r"""
w._server_apply()
# The open tuner's card, 1.5 s after the server started: waited for, not
# timed - four parts of the suite at once took longer than 2.5 s.
end = time.time() + 20
while time.time() < end and not card_up():
    spin(0.1)
seen["up"] = card_up()

def visit(dlg):
    dlg.findChild(SettingsShell).show_page("nerd_serve")
    app.processEvents()
    box = box_of(dlg)
    box.setCurrentIndex(box.findData(hs.OPEN_OFF))
    spin(1.0)                                     # the change timer's commit
    dlg.hide()
    return 0

QDialog.exec = visit
w.open_settings(at_page="nerd_serve")
spin(0.5)
seen["after"] = card_up()
w._home.open_seen = lambda: ["192.168.1.50"]      # a device used it earlier this run
w._server_close_open()                            # the card's Close it, answered late
spin(0.3)
s.sync()
print("RESULT", seen["up"], seen["after"], s.value(hs.K_OPEN), w._home.config.open,
      s.value(hs.K_OPEN_HOSTS) or "-", flush=True)
os._exit(0)
"""


def test_the_open_tuner_s_card_goes_with_a_door_chosen_in_settings_and_never_widens_it():
    """A file from before 1.6.9: the card about the open tuner is up; the
    person chooses Nobody in Settings - the card goes; its Close it, answered
    late, leaves the door closed (never the devices that used it before)."""
    line = _run_window('((hs.K_ON, "true"),)', _STALE)
    up, after, stored, cfg, hosts = line.split()[1:]
    assert up == "True", "the card is up to begin with: " + line
    assert after == "False", "gone once Nobody is chosen in Settings: " + line
    assert (stored, cfg, hosts) == ("off", "off", "-"), "Close it never widens: " + line
