"""WireGuard on Settings > Home server (ui/set_wireguard.py, ui/wg_devices.py):
only where dopeiptv-wg is part of the build and while server mode is on -
Reach from away or not, folded under More at first; asked before it is turned on; a name of one's own kept only
when it is one on the internet; a device's configuration shown once as a QR
code - never its key in what a screen reader is told - saved only on the
person's word, this user's alone, and forgotten as the window closes."""
from __future__ import annotations

import os
import stat
import time

import pytest
from PyQt6.QtCore import QThreadPool
from PyQt6.QtWidgets import QApplication

from dopeiptv import i18n
from dopeiptv.core import remote_find
from dopeiptv.core import wireguard as wg
from dopeiptv.services import home_server as hs
from tests.test_home_run import _card, _ini

KEY = "YJpWJ6hNCSZ7sPrJSXQHkKtx1EIRpsvu+3Ifdq6EyGI="
CONFIG = ("[Interface]\nPrivateKey = " + KEY + "\nAddress = 10.77.5.2/32\n\n[Peer]\n"
          "PublicKey = " + KEY + "\nAllowedIPs = 10.77.5.1/32\nEndpoint = h.org:51820\n"
          "PersistentKeepalive = 25\n")


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _settings(tmp_path, name="s.ini", **more):
    return _ini(tmp_path, name, **{hs.K_ON: "true", hs.K_ON_MOVED: "true",
                             remote_find.K_REMOTE: "true", **more})


def _wait(app, cond, s=5.0):
    deadline = time.monotonic() + s
    while time.monotonic() < deadline and not cond():
        app.processEvents()
        time.sleep(0.02)
    return cond()


def test_the_rows_only_where_it_is_built_and_while_server_mode_is_on(
        app, tmp_path, monkeypatch):
    monkeypatch.setattr(wg, "program", lambda: None)
    page, commit, _l, shell = _card(_settings(tmp_path))
    shell.show()
    page.select_section(3)
    commit.more.click()
    app.processEvents()
    assert not commit.wg.switch.isVisibleTo(page), "not part of this build: not offered"
    shell.close()
    monkeypatch.setattr(wg, "program", lambda: "/x/dopeiptv-wg")
    page, commit, _l, shell = _card(_settings(tmp_path, "b.ini"))
    shell.show()
    page.select_section(3)
    app.processEvents()
    assert not commit.wg.switch.isVisibleTo(page), "folded under More at first"
    commit.more.click()
    app.processEvents()
    assert commit.wg.switch.isVisibleTo(page)
    assert not commit.wg.devices.isVisibleTo(page), "its devices once it is on"
    commit.away.setChecked(False)
    app.processEvents()
    assert commit.wg.switch.isVisibleTo(page), "it needs nothing of Reach from away"
    commit.switch.setChecked(False)
    app.processEvents()
    assert not commit.wg.switch.isVisibleTo(page), "only while server mode is on"
    shell.close()


def test_turned_on_only_after_a_yes_and_a_name_kept_only_when_it_is_one(
        app, tmp_path, monkeypatch):
    from dopeiptv.ui import message_box
    monkeypatch.setattr(wg, "program", lambda: "/x/dopeiptv-wg")
    settings = _settings(tmp_path)
    page, commit, _l, shell = _card(settings)
    shell.show()
    page.select_section(3)
    commit.more.click()
    asked: list = []
    answer = [False]
    monkeypatch.setattr(message_box, "confirm",
                        lambda *a, **k: asked.append((a, k)) or answer[0])
    wrote: dict = {}

    def put(k, v):
        wrote[k] = v
        settings.setValue(k, v)
    commit.wg.switch.setChecked(True)
    assert len(asked) == 1 and asked[0][1].get("default_yes") is False, "No the default"
    assert asked[0][0][2].startswith(i18n.tr("srv_wg_what"))
    assert not commit.wg.switch.isChecked()
    commit.wg(put)
    assert wg.K_ON not in wrote
    answer[0] = True
    commit.wg.switch.setChecked(True)
    commit.wg(put)
    assert wrote[wg.K_ON] == "true"
    app.processEvents()
    assert commit.wg.devices.isVisibleTo(page) and not commit.wg.host.isVisibleTo(page)
    commit.advanced.click()
    app.processEvents()
    assert commit.wg.host.isVisibleTo(page), "its optional host name under WireGuard"
    commit.wg.switch.setChecked(False)
    commit.wg.switch.setChecked(True)
    assert len(asked) == 2, "once it is on, turning it on again asks nothing new"

    wrote.clear()
    commit.wg.host.setText("nas.local")
    app.processEvents()
    bad = [lbl for lbl in page.findChildren(type(commit.wg.state))
           if lbl.text() == i18n.tr("srv_wg_host_bad")]
    assert bad and bad[0].isVisibleTo(page), "a home name is no name on the internet"
    commit.wg(put)
    assert wg.K_HOST not in wrote
    commit.wg.host.setText("Home.DuckDNS.org.")
    app.processEvents()
    assert not bad[0].isVisibleTo(page)
    commit.wg(put)
    assert wrote[wg.K_HOST] == "home.duckdns.org"
    shell.close()


def test_what_it_runs_as_in_plain_words():
    from dopeiptv.ui.set_wireguard import state_text
    i18n.set_language("en")
    assert state_text(None) == i18n.tr("srv_wg_starting")
    on = {"running": True, "port": 51820, "endpoint": "h.org"}
    assert state_text(on) == i18n.tr("srv_wg_running", port=51820, address="h.org")
    assert state_text({**on, "endpoint": ""}) == i18n.tr("srv_wg_no_address", port=51820)
    assert state_text({"running": False, "port": 51820, "why": wg.PORT_IN_USE}) == \
        i18n.tr("srv_wg_port_taken", port=51820)
    assert state_text({"running": False, "port": 1, "why": "boom"}) == i18n.tr("srv_wg_failed")


class Api:
    def __init__(self, endpoint="h.org"):
        self.endpoint = endpoint
        self.devices = [{"name": "Laptop", "address": "10.77.5.3", "added": 1,
                         "public": "P1", "handshake": 0}]
        self.added: list = []
        self.removed: list = []

    def wg_state(self):
        return {"available": True, "running": True, "port": 51820, "why": "",
                "endpoint": self.endpoint, "endpoint_kind": "name",
                "devices": list(self.devices)}

    def wg_add(self, name):
        self.added.append(name)
        self.devices.append({"name": name, "address": "10.77.5.4", "added": 2,
                             "public": "P2", "handshake": int(time.time())})
        return CONFIG, "name"

    def wg_remove(self, public):
        self.removed.append(public)
        self.devices = [d for d in self.devices if d["public"] != public]
        return True


def test_a_device_added_is_shown_once_and_its_key_is_never_read_out(
        app, tmp_path, monkeypatch):
    from dopeiptv.ui import file_pick, message_box, wg_devices
    i18n.set_language("en")
    api = Api()
    dlg = wg_devices.WgDevicesDialog(None, lambda: api, QThreadPool.globalInstance())
    assert dlg.list.count() == 1 and i18n.tr("srv_wg_never") in dlg.list.item(0).text()
    shown: list = []

    def code_exec(self):
        shown.append(self)
        assert KEY not in self.code.accessibleName(), "the key never read out"
        assert self.code.accessibleName() == i18n.tr("srv_wg_code_name", name="Åsa's phone")
        target = tmp_path / "picked"
        monkeypatch.setattr(file_pick, "save_file", lambda *a, **k: str(target))
        self.save_btn.click()
        saved = tmp_path / "picked.conf"
        assert saved.read_text(encoding="utf-8") == CONFIG
        if os.name == "posix":
            assert stat.S_IMODE(saved.stat().st_mode) == 0o600, "this user's alone"
        self.accept()
        assert self._text == "" and self.code.code is None, "forgotten as it closes"
        return 1
    monkeypatch.setattr(wg_devices.WgCodeDialog, "exec", code_exec)
    monkeypatch.setattr(message_box, "get_text", lambda *a, **k: ("  Åsa's   phone ", True))
    dlg.add_btn.click()
    assert _wait(app, lambda: bool(shown)), "the code shown"
    assert api.added == ["Åsa's phone"]
    _wait(app, lambda: dlg.list.count() == 2)
    assert dlg.list.count() == 2

    monkeypatch.setattr(message_box, "confirm", lambda *a, **k: False)
    dlg.list.setCurrentRow(0)
    dlg.list.item(0).setSelected(True)
    dlg.remove_btn.click()
    assert api.removed == [], "asked first, No kept it"
    monkeypatch.setattr(message_box, "confirm", lambda *a, **k: True)
    dlg.remove_btn.click()
    assert _wait(app, lambda: api.removed == ["P1"])
    dlg.close()


def test_no_address_on_the_internet_adds_nothing(app, monkeypatch):
    from dopeiptv.ui import message_box, wg_devices
    api = Api(endpoint="")
    said: list = []
    monkeypatch.setattr(message_box, "warning", lambda *a: said.append(a[2]))
    monkeypatch.setattr(message_box, "get_text",
                        lambda *a, **k: pytest.fail("no name asked for"))
    dlg = wg_devices.WgDevicesDialog(None, lambda: api, QThreadPool.globalInstance())
    dlg.add_btn.click()
    assert said == [i18n.tr("srv_wg_need_address")] and api.added == []
    gone = wg_devices.WgDevicesDialog(None, lambda: None, QThreadPool.globalInstance())
    assert not gone.add_btn.isEnabled()
    assert gone.state.text() == i18n.tr("srv_wg_not_running", server=i18n.tr("nerd_server"))
    dlg.close()
    gone.close()


@pytest.mark.parametrize("name, file", [
    ("Åsa's phone", "sa-s-phone.conf"), ("Laptop", "Laptop.conf"), ("", "dopeiptv.conf"),
    ("ÅÄÖ", "dopeiptv.conf"), ("a very long name for a device", "a-very-long-nam.conf"),
])
def test_a_saved_configuration_is_named_as_the_apps_take_a_tunnel(name, file):
    from dopeiptv.ui.wg_devices import file_name
    assert file_name(name) == file
