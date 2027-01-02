"""Running the home server from the app, in the window (ui/mw_home_admin.py)
against the real API: a computer paired as admin sees the server's devices
with Remove… - never on its own -, the server's settings, Save sending only
what changed and asking first before the tuner opens to more devices or
channels for adults go out (nothing sent on No), and Send the sync code…
asked first, the code read from this computer's settings and never in what
the app prints. At the end the cards on their own, the server's answers
handed in when the test chooses: an answer that comes after an edit
dropped, a save's answer keeping what was changed after it was sent, the
Xtream output and /metrics each asked about first, a port the server
refuses said as such."""
from __future__ import annotations

import dataclasses
import os
import subprocess
import sys

from dopeiptv.core import sync
from dopeiptv.services import server_settings as st
from tests.test_server_api import served  # noqa: F401 - the fixture
from tests.test_server_settings import admin, joining  # noqa: F401 - the fixture

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CODE = sync.format_code(bytes(range(32)))

_CHILD = r"""
import os, sys, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QComboBox, QDialog, QLabel, QPushButton

port, code, sync_code = int(sys.argv[1]), sys.argv[2], sys.argv[3]
_tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, _tmp)
from dopeiptv.core._lazy_requests import requests as rq
def offline(*_a, **_k):
    raise OSError("offline in the test")
rq.get = offline
from dopeiptv.core import server_link as sl
from dopeiptv.core import sync
from dopeiptv.i18n import tr
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import message_box
from dopeiptv.ui import main_window as mw_mod
from dopeiptv.ui.main_window import MainWindow
from dopeiptv.ui.settings_ui import SettingsShell, Stepper, ToggleSwitch

app = QApplication.instance() or QApplication([])
settings = QSettings(os.path.join(_tmp, "s.ini"), QSettings.Format.IniFormat)
settings.setValue("home_enabled", "false")
mw_mod.launch_window = lambda *a, **k: None
p = sl.pair(f"127.0.0.1:{port}", code, "Desk", "desktop", rounds=1000)
sl.save(settings, p)
w = MainWindow(DemoClient(), settings)
w.cover.resolver = None
w.resize(1300, 860)
w.show()

def settle(cond, secs=20, what=""):
    end = time.time() + secs
    while not cond() and time.time() < end:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()
    if not cond():
        words = [l.text() for l in QApplication.allWidgets()
                 if isinstance(l, QLabel) and l.isVisible() and l.text()]
        raise AssertionError("timed out: " + what + " | asked=" + repr(asked) + " | " + " / ".join(w for w in words if len(w) < 90))

asked, answers = [], []
def confirm(_parent, title, *_a, **_k):
    asked.append(title)
    return answers.pop(0) if answers else True
message_box.confirm = confirm
told = []
message_box.information = lambda _p, title, text, *a, **k: told.append(text)

def server_value(key):
    got = sl.request(p, "GET", "/api/v1/settings")
    return next(r["value"] for r in got["settings"] if r["key"] == key)

def device_ids():
    return {d["id"] for d in sl.request(p, "GET", "/api/v1/devices")["items"]}

def admin_page(dlg):
    dlg.show()
    shell = dlg.findChild(SettingsShell)
    page = next(x for x in shell.pages if x.key == "home_server")
    shell.show_page("home_server")
    settle(lambda: page.isVisible(), what="the page")

    def buttons(words):
        return [b for b in page.findChildren(QPushButton)
                if b.text() == words and b.isVisibleTo(page)]

    # -- the devices: Remove… on the other device, never on this computer's own
    settle(lambda: len(buttons(tr("hs_dev_remove"))) == 1, what="the devices")
    others = device_ids() - {p.device}
    assert len(others) == 1
    # -- the settings, filled as the server says
    settle(lambda: buttons(tr("common_save")), what="the settings card")
    save = buttons(tr("common_save"))[0]
    stepper = {s.accessibleName(): s for s in page.findChildren(Stepper)}
    switch = {s.accessibleName(): s for s in page.findChildren(ToggleSwitch)}
    door = next(c for c in page.findChildren(QComboBox) if c.findData("home") >= 0)
    assert door.currentData() == "off"
    saved = tr("hs_adm_saved")

    def said_saved():
        return any(l.text() == saved and l.isVisible() for l in page.findChildren(QLabel))
    stepper[tr("srv_tuners")].setValue(3)
    save.click()
    assert not save.isEnabled(), "one save at a time"
    settle(save.isEnabled, what="tuners saved")
    assert said_saved() and server_value("tuners") == 3
    assert asked == [], "nothing wider: nothing asked"
    # -- a wider door asked first; channels for adults refused: nothing sent
    door.setCurrentIndex(door.findData("home"))
    save.click()
    assert not save.isEnabled()
    settle(save.isEnabled, what="the door saved")
    assert said_saved() and server_value("open") == "home"
    assert asked == [tr("hs_adm_open_q_title")], asked
    switch[tr("srv_adult")].setChecked(True)
    answers.append(False)
    save.click()
    app.processEvents()
    assert asked[-1] == tr("hs_adm_adult_q_title")
    assert server_value("adult") is False, "No sends nothing"
    # -- Remove… asked first, a danger
    buttons(tr("hs_dev_remove"))[0].click()
    assert asked[-1] == tr("hs_dev_remove_q_title")
    settle(lambda: device_ids() == {p.device}, what="revoked")
    # -- Send the sync code…: none here yet, then asked and sent
    settle(lambda: buttons(tr("hs_adm_sync_send")), what="the sync row")
    n_asked = len(asked)
    buttons(tr("hs_adm_sync_send"))[0].click()
    assert told == [tr("hs_adm_sync_none")] and len(asked) == n_asked
    settings.setValue(sync.K_CODE, sync_code)
    buttons(tr("hs_adm_sync_send"))[0].click()
    assert asked[-1] == tr("hs_adm_sync_q_title")
    done = tr("hs_adm_sync_done", n=0).split(":")[0]
    settle(lambda: any(l.text().startswith(done) for l in page.findChildren(QLabel)),
           secs=30, what="joined")
    dlg.hide()
    return 0

QDialog.exec = admin_page
w.open_settings(at_page="home_server")
print("HOME_ADMIN_UI_OK", flush=True)
os._exit(0)
"""


def test_the_admin_s_cards_revoke_save_ask_first_and_send_the_sync_code(joining, monkeypatch):  # noqa: F811
    _home, api, settings, _c, rounds = joining
    monkeypatch.setattr(st, "join_refusal", lambda _api: "")
    offer = api.new_pairing(("admin",), False, by="a test")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", _CHILD, str(api.port), offer.code, CODE],
                         cwd=_REPO_ROOT, env=env, capture_output=True, text=True, timeout=240)
    assert "HOME_ADMIN_UI_OK" in out.stdout, out.stdout[-2000:] + out.stderr[-4000:]
    printed = out.stdout + out.stderr
    assert offer.code not in printed
    for spelling in (CODE, CODE.lower(), CODE.replace("-", "")):
        assert spelling not in printed, "the sync code is never printed"
    assert [r["raw"] for r in rounds] == [bytes(range(32))]
    assert settings.values.get("nerd_server_tuners") == "3"


# -- the cards on their own: answers that come late, a save's answer, what it says --------------

def _cards(monkeypatch):
    from PyQt6.QtGui import QPixmap
    from PyQt6.QtWidgets import QApplication, QDialog

    from dopeiptv import i18n
    from dopeiptv.core import server_link as sl
    from dopeiptv.ui import message_box
    from dopeiptv.ui import mw_home_admin as ha
    from dopeiptv.ui.settings_ui import SettingsPage, SettingsShell, page_icon
    _cards.app = QApplication.instance() or QApplication([])
    i18n.set_language("en")
    pending, asked = [], []
    # The server's answers handed in by the test, when it chooses: nothing
    # goes over the network.
    monkeypatch.setattr(ha, "run_async",
                        lambda _pool, fn, done, _err=None: pending.append(done))
    monkeypatch.setattr(message_box, "confirm",
                        lambda _p, title, *_a, **_k: asked.append(title) or asked_answer[0])
    asked_answer = [True]
    paired = sl.Paired("0" * 32, "Home", "192.168.1.20", 3676, b"\0" * 32, "d_" + "0" * 16,
                       ("admin",), False, token="dpt1_x")
    shell = SettingsShell("Search", "none")
    page = shell.add_page(SettingsPage("home_server", "Home server", ""),
                          page_icon("nerd", lambda k, sz, c: QPixmap(sz, sz)))
    dialog = QDialog()
    win = type("Win", (), {"pool": None})()
    cards = ha.AdminCards(win, page, dialog, lambda: paired, page.card("Devices"), lambda: None,
                          reached=lambda: _cards.reached)
    cards._keep = (shell, dialog)
    return cards, pending, asked, asked_answer


_cards.reached = True


def _answer(**values):
    from dopeiptv.core import server_admin as sa
    from tests.test_fuzz_server_settings import SETTINGS
    rows = [{**r, "value": values[r["key"]]} if r["key"] in values else r
            for r in SETTINGS["settings"]]
    return sa.read_settings({**SETTINGS, "settings": rows, "warnings": []})


def test_a_late_answer_never_goes_over_an_edit_and_a_save_keeps_what_was_changed_after(
        monkeypatch):
    cards, pending, _asked, _a = _cards(monkeypatch)
    cards.ask()
    cards.ask()
    assert len(pending) == 1, "one ask at a time"
    pending.pop()(("ok", _answer(tuners=2)))
    assert cards.tuners.value() == 2 and not cards.edited()
    # Asked again (the page shown again); the person changes the card first.
    cards.ask()
    cards.tuners.setValue(5)
    assert cards.edited()
    pending.pop()(("ok", _answer(tuners=7)))
    assert cards.tuners.value() == 5, "the late answer is dropped: Save brings it anew"
    assert cards.now.value("tuners") == 2 and cards.edited()
    # Saved; changed again while the save is on its way.
    cards.do_save()
    assert len(pending) == 1 and cards.busy
    cards.tuners.setValue(6)
    pending.pop()(("ok", _answer(tuners=5)))
    assert cards.tuners.value() == 6, "what was changed after the save stays"
    assert cards.now.value("tuners") == 5 and cards.edited(), "the next Save sends 6"
    # Nothing changed meanwhile: the card is the server's answer.
    cards.do_save()
    pending.pop()(("ok", _answer(tuners=6)))
    assert cards.tuners.value() == 6 and not cards.edited()


def test_what_the_computer_may_do_learnt_meanwhile_never_leaves_the_card_asking(monkeypatch):
    cards, pending, _asked, _a = _cards(monkeypatch)
    cards.ask()
    learnt = dataclasses.replace(cards.paired_now(), scopes=("admin", "record"))
    cards.paired_now = lambda: learnt
    pending.pop()(("ok", _answer(tuners=2)))
    assert cards.now is None and len(pending) == 1, "asked again as what it is now"
    pending.pop()(("ok", _answer(tuners=3)))
    assert cards.tuners.value() == 3 and not pending


def test_a_save_answered_by_the_server_paired_before_fills_nothing(monkeypatch):
    cards, pending, _asked, _a = _cards(monkeypatch)
    cards.ask()
    pending.pop()(("ok", _answer(tuners=2)))
    cards.tuners.setValue(5)
    cards.do_save()
    cards.now = None                    # the card emptied for the server paired now
    other = dataclasses.replace(cards.paired_now(), sid="1" * 32)
    cards.paired_now = lambda: other
    pending.pop()(("ok", _answer(tuners=5)))
    assert cards.now is None and not cards.busy
    assert len(pending) == 1, "the server paired now is asked"


def test_the_xtream_output_and_metrics_are_each_asked_about_before_anything_is_sent(
        monkeypatch):
    from dopeiptv.i18n import tr
    cards, pending, asked, answer = _cards(monkeypatch)
    cards.ask()
    pending.pop()(("ok", _answer(xtream=False, metrics=False)))
    cards.xtream.setChecked(True)
    cards.metrics.setChecked(True)
    answer[0] = False
    cards.do_save()
    assert asked == [tr("hs_adm_xtream_q_title")] and pending == [], "No sends nothing"
    answer[0] = True
    asked.clear()
    cards.do_save()
    assert asked == [tr("hs_adm_xtream_q_title"), tr("hs_adm_metrics_q_title")]
    assert len(pending) == 1


def test_a_port_the_server_refuses_is_said_as_such(monkeypatch):
    from dopeiptv.i18n import tr
    cards, pending, _asked, _a = _cards(monkeypatch)
    cards.ask()
    pending.pop()(("ok", _answer()))
    for got, words in ((("err", "port_taken", "", 0, "port"), "hs_adm_port_taken"),
                       (("err", "invalid", "", 0, "port"), "hs_adm_port_refused"),
                       (("err", "invalid", "", 0, "tuners"), "hs_adm_invalid")):
        cards.port.setValue(cards.port.value() + 1)
        cards.do_save()
        pending.pop()(got)
        assert cards.save_says.text() == tr(words), got
        assert cards.save_btn.isEnabled() and not cards.busy


# -- control, given or taken away after pairing ---------------------------------------------------

def _dev(did: str, scopes: tuple, kids: bool = False, name: str = "Phone", kind: str = "phone"):
    from dopeiptv.core import server_link as sl
    return sl.Device("d_" + did * 16, name, kind, scopes, kids, "")


def test_control_has_a_switch_on_a_device_that_watches_and_is_no_child_s(monkeypatch):
    from dopeiptv.i18n import tr
    from dopeiptv.ui.settings_ui import ToggleSwitch
    cards, pending, _asked, _a = _cards(monkeypatch)
    paired = cards.paired_now()
    me = _dev("0", ("admin",), name="Desk", kind="desktop")
    watch = _dev("1", ("watch", "control"), name="Phone")
    record = _dev("2", ("record",), name="Tablet", kind="tablet")
    others = [_dev("3", ("admin",), name="iPad"), _dev("4", ("watch",), kids=True, name="Kid"),
              _dev("5", ("xtream",), name="TV app", kind="xtream"),
              _dev("6", ("metrics",), name="Prometheus", kind="metrics")]
    assert me.id == paired.device
    cards.devices_in([me, watch, record, *others], paired)
    switches = cards.dev_box.findChildren(ToggleSwitch)
    assert sorted(s.accessibleName() for s in switches) == [
        f"{tr('srv_pair_control')} Phone", f"{tr('srv_pair_control')} Tablet",
        f"{tr('hs_dev_record')} Phone", f"{tr('hs_dev_record')} Tablet",
        f"{tr('hs_dev_recordings')} Phone", f"{tr('hs_dev_recordings')} Tablet"]
    by = {s.accessibleName().rsplit(" ", 1)[1]: s for s in switches
          if s.accessibleName().startswith(tr("srv_pair_control"))}
    assert by["Phone"].isChecked() and not by["Tablet"].isChecked()
    # Given: the switch held while the server answers; a refusal puts it back.
    asked: list[tuple] = []
    from dopeiptv.core import server_admin as sa
    monkeypatch.setattr(sa, "set_control", lambda p, did, on: asked.append((did, on)))
    by["Tablet"].setChecked(True)
    assert not by["Tablet"].isEnabled() and len(pending) == 1
    pending.pop()(("err", "invalid"))
    assert not by["Tablet"].isChecked() and by["Tablet"].isEnabled()
    assert cards.dev_says.text() and not cards.dev_says.isHidden()
    by["Tablet"].setChecked(True)
    pending.pop()(("ok", None))
    assert by["Tablet"].isChecked() and by["Tablet"].isEnabled()
    # Asked again with control on: the same switch, set where it stands.
    cards.devices_in([me, watch, _dev("2", ("record", "control"), name="Tablet",
                                      kind="tablet"), *others], paired)
    assert set(cards.dev_box.findChildren(ToggleSwitch)) == set(switches)
    assert by["Tablet"].isChecked()
    # Taken away elsewhere (dopeiptvctl): the switch follows.
    cards.devices_in([me, _dev("1", ("watch",), name="Phone"),
                      _dev("2", ("record", "control"), name="Tablet", kind="tablet"),
                      *others], paired)
    assert not by["Phone"].isChecked()
    # Recording: as the server keeps it, given with a word of its own.
    rec = cards.dev_box.rec_switches
    assert not rec[watch.id].isChecked() and rec[record.id].isChecked()
    gave: list[tuple] = []
    monkeypatch.setattr(sa, "set_record", lambda p, did, on: gave.append((did, on)))
    rec[watch.id].setChecked(True)
    pending.pop()(("err", "invalid"))
    assert not rec[watch.id].isChecked() and rec[watch.id].isEnabled()


def test_set_control_asks_the_server_and_never_for_this_computer(monkeypatch):
    import pytest

    from dopeiptv.core import server_admin as sa
    from dopeiptv.core import server_link as sl
    paired = sl.Paired("0" * 32, "Home", "192.168.1.20", 3676, b"\0" * 32, "d_" + "0" * 16,
                       ("admin",), False, token="dpt1_x")
    sent: list[tuple] = []
    other = "d_" + "1" * 16

    def request(p, method, path, body=None, **_k):
        sent.append((method, path, body))
        return {"id": other, "name": "Phone", "kind": "phone", "scopes": ["watch", "control"],
                "kids": False}
    monkeypatch.setattr(sl, "request", request)
    got = sa.set_control(paired, other, True)
    assert sent == [("PATCH", f"/api/v1/devices/{other}", {"control": True})]
    assert got.scopes == ("watch", "control")
    sa.set_record(paired, other, True)
    assert sent.pop() == ("PATCH", f"/api/v1/devices/{other}", {"record": True})
    with pytest.raises(sl.LinkError) as e:
        sa.set_control(paired, paired.device, False)
    assert e.value.code == sl.SCOPE
    with pytest.raises(sl.LinkError) as e:
        sa.set_control(paired, "../settings", False)
    assert e.value.code == sl.NOT_FOUND
    monkeypatch.setattr(sl, "request", lambda *_a, **_k: {"id": "d_" + "2" * 16})
    with pytest.raises(sl.LinkError) as e:
        sa.set_control(paired, other, False)
    assert e.value.code == sl.BAD_ANSWER, "an answer about another device"
    assert len(sent) == 1


def test_a_server_that_never_answered_shows_no_empty_card(monkeypatch):
    """The devices card waits for the server's list - an empty box said
    nothing - and the settings card, never read, does not say again what
    the page's status says: the server does not answer."""
    from dopeiptv.i18n import tr
    monkeypatch.setattr(_cards, "reached", None)
    cards, pending, _asked, _a = _cards(monkeypatch)
    page = cards.page
    page.show()
    _cards.app.processEvents()

    def shown(w):
        return w.isVisibleTo(page)
    assert not shown(cards.dev_row) and not shown(cards.dev_card), "no empty box"
    cards.ask()
    assert shown(cards.says_row) and cards.says.text() == tr("hs_adm_asking")
    pending.pop()(("err", "unreachable"))
    _cards.reached = False
    cards.refresh()
    assert not shown(cards.card), "said once, by the status"
    # It answers again: the card asks anew, not showing the last error meanwhile.
    _cards.reached = True
    cards.ask()
    cards.refresh()
    assert shown(cards.says_row) and cards.says.text() == tr("hs_adm_asking")
    pending.pop()(("ok", _answer(tuners=2)))
    assert shown(cards.card) and cards.tuners.value() == 2
    # Read once, it stays as it was while the server is away.
    _cards.reached = False
    cards.refresh()
    assert shown(cards.card) and shown(cards.save_row)
    cards.devices_in([_dev("0", ("admin",), name="This Mac")], cards.paired_now())
    assert shown(cards.dev_row) and shown(cards.dev_card)
    # Forgotten, or another server paired: nothing of this one's kept.
    cards.reset()
    cards.refresh()
    assert not shown(cards.dev_row) and cards.now is None
    page.hide()


_AWAY_CHILD = r"""
import os, sys, tempfile, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings, QTimer
from PyQt6.QtWidgets import QApplication, QDialog, QLabel, QPushButton

port, code = int(sys.argv[1]), sys.argv[2]
_tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, _tmp)
from dopeiptv.core._lazy_requests import requests as rq
def offline(*_a, **_k):
    raise OSError("offline in the test")
rq.get = offline
from dopeiptv.core import server_admin
from dopeiptv.core import server_link as sl
from dopeiptv.i18n import tr
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui import main_window as mw_mod
from dopeiptv.ui.main_window import MainWindow
from dopeiptv.ui.settings_ui import SettingsShell

app = QApplication.instance() or QApplication([])
settings = QSettings(os.path.join(_tmp, "s.ini"), QSettings.Format.IniFormat)
settings.setValue("home_enabled", "false")
mw_mod.launch_window = lambda *a, **k: None
p = sl.pair(f"127.0.0.1:{port}", code, "Desk", "desktop", rounds=1000)
sl.save(settings, p)
# The server away, then back: every ask the page makes answers as it would.
down = [True]
def gate(fn):
    def call(*a, **k):
        if down[0]:
            raise sl.LinkError(sl.UNREACHABLE)
        return fn(*a, **k)
    return call
sl.watching = gate(sl.watching)
sl.devices = gate(sl.devices)
server_admin.get = gate(server_admin.get)
w = MainWindow(DemoClient(), settings)
w.cover.resolver = None
w.resize(1300, 860)
w.show()

def settle(cond, secs=20, what=""):
    end = time.time() + secs
    while not cond() and time.time() < end:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()
    if not cond():
        raise AssertionError("timed out: " + what + " | " + " / ".join(
            l.text() for l in page.findChildren(QLabel) if l.isVisible() and l.text()))

def run(dlg):
    global page
    dlg.show()
    shell = dlg.findChild(SettingsShell)
    page = next(x for x in shell.pages if x.key == "home_server")
    shell.show_page("home_server")
    settle(lambda: page.isVisible(), what="the page")
    title = next(l for l in page.findChildren(QLabel, "HomeHeadTitle") if l.isVisible())

    def card_title(words):
        return any(l.objectName() == "SettingsCardTitle" and l.text() == words and l.isVisible()
                   for l in page.findChildren(QLabel))
    away = tr("hs_head_away", name=p.name)
    settle(lambda: title.text() == away, what="said away")
    assert tr("hs_head_paired", name=p.name) not in title.text()
    assert any(l.isVisible() and l.text().startswith(tr("hs_err_unreachable"))
               for l in page.findChildren(QLabel)), "the status says why"
    assert not card_title(tr("hs_card_devices")), "no empty devices card"
    assert not card_title(tr("hs_adm_card")), "not said a second time"
    down[0] = False
    page.findChild(QTimer, "hs_status_timer").setInterval(100)
    settle(lambda: title.text() == tr("hs_head_paired", name=p.name), what="back")
    settle(lambda: card_title(tr("hs_card_devices")), what="the devices")
    settle(lambda: any(b.text() == tr("common_save") and b.isVisible()
                       for b in page.findChildren(QPushButton)), what="the settings, asked anew")
    dlg.hide()
    return 0

QDialog.exec = run
w.open_settings(at_page="home_server")
print("HOME_AWAY_OK", flush=True)
os._exit(0)
"""


def test_the_heading_says_the_server_does_not_answer_and_the_cards_come_back_with_it(
        admin):  # noqa: F811
    _home, api, _settings, _saving, _c, _did = admin
    offer = api.new_pairing(("admin",), False, by="a test")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", _AWAY_CHILD, str(api.port), offer.code],
                         cwd=_REPO_ROOT, env=env, capture_output=True, text=True, timeout=240)
    assert "HOME_AWAY_OK" in out.stdout, out.stdout[-2000:] + out.stderr[-4000:]
