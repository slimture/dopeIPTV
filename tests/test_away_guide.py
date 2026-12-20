"""The guide "Watch on your phone away from home" (services/away_guide.py,
ui/away_guide.py): one question turns on server mode, WireGuard and the
Xtream output - never Reach from away -, then each part said as it stands in
plain words, a phone added in one go, its code and password shown once and
forgotten as the window closes, and the phone's arrival said."""
from __future__ import annotations

import time

import pytest
from PyQt6.QtCore import QThreadPool
from PyQt6.QtWidgets import QApplication

from dopeiptv import i18n
from dopeiptv.core import remote_find
from dopeiptv.core import wireguard as wg
from dopeiptv.services import away_guide as guide
from dopeiptv.services import home_server as hs
from tests.test_home_run import _S, _card, _ini

KEY = "YJpWJ6hNCSZ7sPrJSXQHkKtx1EIRpsvu+3Ifdq6EyGI="
CONFIG = ("[Interface]\nPrivateKey = " + KEY + "\nAddress = 10.77.5.2/32\n\n[Peer]\n"
          "PublicKey = " + KEY + "\nAllowedIPs = 10.77.5.1/32\nEndpoint = h.org:51820\n")


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _wait(app, cond, s=5.0):
    deadline = time.monotonic() + s
    while time.monotonic() < deadline and not cond():
        app.processEvents()
        time.sleep(0.02)
    return cond()


def _st(running=True, why="", router=None, endpoint="81.2.69.160", devices=()):
    return {"running": running, "why": why, "port": 51900, "endpoint": endpoint,
            "router": router, "devices": list(devices), "server_ip": "10.77.5.1",
            "home_port": 3675}


PUBLIC = {"busy": False, "v4": {"way": "upnp", "port": 51900, "outside": "81.2.69.160"},
          "v6": None, "why4": "", "why6": "", "kind": "public"}


# -- what it turns on -------------------------------------------------------------------------

def test_it_turns_on_the_server_wireguard_and_the_logins_never_reach_from_away():
    s = _S()
    assert guide.missing(s) == [guide.SERVER, guide.WG, guide.XTREAM]
    wrote = guide.turn_on(s, lambda k, v: s.setValue(k, v))
    assert hs.switch_on(s) and wg.is_on(s) and hs.read_flag(s.value(hs.K_XTREAM))
    assert s.value(hs.K_OPEN) == hs.OPEN_OFF, "the tuner's door shut, as Settings turns it on"
    assert not remote_find.remote_on(s), "Reach from away is not needed for a phone"
    assert wrote == {hs.K_ON, hs.K_OPEN, wg.K_ON, hs.K_XTREAM}
    assert guide.missing(s) == [] and guide.turn_on(s, lambda k, v: s.setValue(k, v)) == set()


def test_a_refusal_stops_the_rest():
    s = _S()
    assert guide.turn_on(s, lambda k, v: False) == set()
    assert guide.missing(s) == [guide.SERVER, guide.WG, guide.XTREAM]


def test_a_door_chosen_before_is_kept():
    s = _S({hs.K_OPEN: hs.OPEN_HOME})
    guide.turn_on(s, lambda k, v: s.setValue(k, v))
    assert s.value(hs.K_OPEN) == hs.OPEN_HOME


# -- how it stands --------------------------------------------------------------------------

def _states(lines):
    return [(c.part, c.state, c.key) for c in lines]


def test_each_part_as_it_stands():
    assert _states(guide.checks(False, False, None, False)) == [
        (guide.SERVER, guide.WAIT, "guide_away_server_wait")]
    assert _states(guide.checks(False, True, None, False)) == [
        (guide.SERVER, guide.BAD, "guide_away_server_bad")]
    assert _states(guide.checks(True, False, None, False))[0][1] == guide.WAIT, \
        "running without its API yet: still starting"
    assert _states(guide.checks(True, False, None))[1] == (guide.WG, guide.WAIT, "srv_wg_starting")
    taken = guide.checks(True, False, _st(running=False, why=wg.PORT_IN_USE))
    assert _states(taken)[1] == (guide.WG, guide.BAD, "srv_wg_port_taken")
    assert taken[1].values == {"port": 51900}
    assert _states(guide.checks(True, False, _st(running=False, why="boom")))[1][2] == \
        "srv_wg_failed"
    ok = guide.checks(True, False, _st(router=PUBLIC))
    assert _states(ok) == [(guide.SERVER, guide.OK, "guide_away_server_ok"),
                           (guide.WG, guide.OK, "guide_away_wg_ok"),
                           (guide.REACH, guide.OK, "guide_away_reach_ok")]
    assert guide.ready(ok) and not guide.ready(taken)


@pytest.mark.parametrize("router, endpoint, state, key", [
    (None, "81.2.69.160", guide.WAIT, "guide_away_router_wait"),
    ({"busy": True, "v4": None, "v6": None, "why4": "", "kind": "unknown"}, "",
     guide.WAIT, "guide_away_router_wait"),
    ({"busy": False, "v4": None, "v6": {"way": "pcp", "port": 51900, "address": "2001:db8::5"},
      "why4": "none", "kind": "unknown"}, "2001:db8::5", guide.OK, "guide_away_reach_ok"),
    ({"busy": False, "v4": {"way": "pcp", "port": 51900, "outside": "100.64.0.9"}, "v6": None,
      "why4": "", "kind": "cgnat"}, "", guide.BAD, "guide_away_cgnat"),
    ({"busy": False, "v4": {"way": "upnp", "port": 51900, "outside": "192.168.0.2"},
      "v6": None, "why4": "", "kind": "private"}, "", guide.BAD, "guide_away_double"),
    ({"busy": False, "v4": None, "v6": None, "why4": "none", "kind": "unknown"},
     "myhome.duckdns.org", guide.BAD, "guide_away_router_no"),
    ({"busy": False, "v4": None, "v6": None, "why4": "refused", "kind": "unknown"}, "",
     guide.BAD, "srv_wg_need_address"),
])
def test_whether_a_phone_outside_reaches_it(router, endpoint, state, key):
    line = guide.checks(True, False, _st(router=router, endpoint=endpoint))[-1]
    assert (line.part, line.state, line.key) == (guide.REACH, state, key)
    assert set(line.values) <= {"port"}
    i18n.set_language("en")
    assert "{" not in i18n.tr(line.key, **line.values)


def test_a_phone_counts_as_come_in_from_its_last_handshake():
    now = time.time()
    st = _st(devices=[{"public": "P1", "handshake": int(now) - 20},
                      {"public": "P2", "handshake": int(now) - 3600}])
    assert guide.connected(st, "P1", now) and not guide.connected(st, "P2", now)
    assert not guide.connected(st, "P3", now) and not guide.connected(None, "P1", now)
    assert not guide.connected(_st(devices=[{"public": "P1", "handshake": True}]), "P1", now)


# -- the window -----------------------------------------------------------------------------

class Api:
    def __init__(self):
        self.asked: list[str] = []
        self.fail = False

    def away_phone(self, name):
        self.asked.append(name)
        if self.fail:
            raise wg.WgError("no")
        return {"config": CONFIG, "public": "P9", "how": "ipv4",
                "server": "http://10.77.5.1:3675", "username": "asa-s-phone",
                "password": "K7MP-4RXT", "device": "d_1"}


def test_the_guide_from_one_question_to_the_phone_come_in(app):
    from dopeiptv.ui.away_guide import ASK, CHECK, NAME, PHONE, AwayGuide
    i18n.set_language("en")
    s = _S()
    api = Api()
    state = {"running": False, "st": None, "api": False}
    turned: list = []

    def turn_on():
        turned.append(1)
        return guide.turn_on(s, lambda k, v: s.setValue(k, v))
    dlg = AwayGuide(None, s, turn_on,
                    lambda: (state["running"], False, state["st"], state["api"]),
                    lambda: api if state["api"] else None, QThreadPool.globalInstance())
    assert dlg.pages.currentIndex() == ASK and turned == []
    assert all(not item.isHidden() for item in dlg.items.values()), "each part it turns on named"
    assert dlg.next_btn.text() == i18n.tr("guide_away_on")
    dlg.next_btn.click()
    assert turned == [1] and dlg.pages.currentIndex() == CHECK
    assert dlg.wrote == {hs.K_ON, hs.K_OPEN, wg.K_ON, hs.K_XTREAM}
    assert dlg.lines[0].words.text() == i18n.tr("guide_away_server_wait")
    assert not dlg.next_btn.isEnabled(), "a phone added only once WireGuard runs"
    state.update(running=True, api=True,
                 st=_st(router={"busy": False, "v4": None, "v6": None, "why4": "none",
                                "kind": "unknown"}))
    dlg._tick()
    assert dlg.lines[2].words.text() == i18n.tr("guide_away_router_no", port=51900)
    assert dlg.lines[2].mark.state == guide.BAD and not dlg.anyway.isHidden()
    assert dlg.next_btn.isEnabled(), "added anyway: the way in may still work"
    dlg.show()
    checking = dlg.height()
    dlg.next_btn.click()
    assert dlg.pages.currentIndex() == NAME and not dlg.next_btn.isEnabled()
    assert dlg.height() < checking, "as tall as the page it shows, no empty room"
    dlg.back_btn.click()
    assert dlg.pages.currentIndex() == CHECK
    dlg.next_btn.click()
    api.fail = True
    dlg.name.setText("  Åsa's   phone ")
    dlg.next_btn.click()
    assert _wait(app, lambda: not dlg.add_failed.isHidden())
    assert dlg.pages.currentIndex() == NAME and api.asked == ["Åsa's phone"]
    api.fail = False
    dlg.next_btn.click()
    assert _wait(app, lambda: dlg.pages.currentIndex() == PHONE)
    assert dlg.width() >= dlg.WIDE and dlg.height() > checking, "the phone's two columns"
    assert dlg.values["login_server"].text() == "http://10.77.5.1:3675"
    assert dlg.values["login_username"].text() == "asa-s-phone"
    assert dlg.values["login_password"].text() == "K7MP-4RXT"
    assert KEY not in dlg.code.accessibleName(), "the key never read out"
    assert dlg.phone_line.words.text() == i18n.tr("guide_away_waiting")
    # To be tried away from the home's Wi-Fi: from it the phone goes out to
    # the home's address and many routers do not let it back in.
    from PyQt6.QtWidgets import QLabel
    tried = [lb for lb in dlg.findChildren(QLabel) if lb.text() == i18n.tr("guide_away_try_away")]
    assert len(tried) == 1 and tried[0].isVisible(), "said on the phone's step"
    state["st"] = _st(router=PUBLIC, devices=[{"public": "P9", "handshake": int(time.time())}])
    dlg._tick()
    assert dlg.phone_line.words.text() == i18n.tr("guide_away_connected")
    assert dlg.phone_line.mark.state == guide.OK
    dlg.next_btn.click()
    assert dlg.code.code is None and dlg.values["login_password"].text() == "", \
        "forgotten as it closes"


def test_with_everything_on_it_starts_at_how_it_stands(app):
    from dopeiptv.ui.away_guide import CHECK, AwayGuide
    s = _S()
    guide.turn_on(s, lambda k, v: s.setValue(k, v))
    dlg = AwayGuide(None, s, lambda: pytest.fail("nothing to turn on"),
                    lambda: (True, False, _st(router=PUBLIC), True), lambda: None,
                    QThreadPool.globalInstance())
    assert dlg.pages.currentIndex() == CHECK
    assert [line.mark.state for line in dlg.lines] == [guide.OK] * 3
    dlg.close()


def test_the_page_offers_it_where_wireguard_is_built_and_follows_what_it_turned_on(
        app, tmp_path, monkeypatch):
    from dopeiptv.ui import away_guide as ui_guide
    from dopeiptv.ui import set_home_run
    monkeypatch.setattr(wg, "program", lambda: None)
    page, commit, _l, shell = _card(_ini(tmp_path))
    shell.show()
    app.processEvents()
    assert not commit.guide.isVisibleTo(page), "not part of this build: not offered"
    shell.close()
    monkeypatch.setattr(wg, "program", lambda: "/x/dopeiptv-wg")
    settings = _ini(tmp_path, "b.ini")
    applied: list = []
    followed: list = []
    page, commit, _l, shell = _card(settings, follows={"nerd": followed.append}, win_extra={
        "_server_apply": lambda: applied.append("server"),
        "_server_remote_apply": lambda: applied.append("remote"), "pool": None})
    shell.show()
    app.processEvents()
    assert not commit.guide.isVisibleTo(page), "away from home once this computer serves"
    from dopeiptv.ui import message_box
    monkeypatch.setattr(message_box, "confirm", lambda *_a, **_k: True)
    commit.switch.setChecked(True)
    page.select_section(3)
    app.processEvents()
    assert commit.guide.isVisibleTo(page) and not commit.wg.switch.isChecked()
    settings.remove(hs.K_ON)            # as stored: the page's commit has not run

    def run(self):
        self.next_btn.click()           # Turn on
        return 0
    monkeypatch.setattr(ui_guide.AwayGuide, "exec", run)
    commit.guide.click()
    assert applied == ["server", "remote"]
    assert commit.switch.isChecked() and commit.wg.switch.isChecked(), \
        "the page shows what the guide turned on"
    assert followed and hs.K_XTREAM in followed[0]
    wrote: dict = {}
    commit(lambda k, v: wrote.__setitem__(k, v), set(), True)
    assert hs.K_ON not in wrote and wg.K_ON not in wrote, "never written back off"
    assert set_home_run.guide_state(object()) == (False, False, None, False)
    shell.close()
