"""Server mode's switch on Settings > Home server (ui/set_home_run.py, out
of Nerd since 1.7.4): what it costs said in the question before it runs,
Reach from away in one line with the rest under Advanced; an upgrade starts
nothing (services/home_server.settle_switch); never for a kids profile -
hidden, and refused through Settings' commit and a backup put back; Nerd's
card a way to it; the door stored with a first switch-on."""
from __future__ import annotations

import time

from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QLabel, QPushButton

from dopeiptv import i18n
from dopeiptv.services import home_server as hs


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _yes(monkeypatch):
    """The questions the card asks answered yes, unless a test answers."""
    from dopeiptv.ui import message_box
    monkeypatch.setattr(message_box, "confirm", lambda *_a, **_k: True)


class _S(dict):
    def value(self, k, d=None):
        return self.get(k, d)

    def setValue(self, k, v):  # noqa: N802 - Qt's name
        self[k] = v

    def allKeys(self):  # noqa: N802
        return list(self)

    def remove(self, k):
        self.pop(k, None)

    def contains(self, k):
        return k in self

    def sync(self):
        pass


# -- the upgrade: nothing starts that did not run ------------------------------------------

@pytest.mark.parametrize("before, after", [
    ({hs.K_ON: "true", hs.K_NERD: "true"}, True),       # on, and ran: stays on
    ({hs.K_ON: "true", hs.K_NERD: "false"}, False),     # on behind Nerd off: never ran
    ({hs.K_ON: "true"}, False),                         # Nerd never turned on
    ({hs.K_ON: "false", hs.K_NERD: "true"}, False),     # off stays off
    ({}, False),                                        # a fresh copy
])
def test_the_switch_settles_once_as_it_ran_before(before, after):
    s = _S(before)
    hs.settle_switch(s)
    assert hs.switched_on(s) is after and s[hs.K_ON_MOVED] == "true"
    assert s.get(hs.K_ON) in (None, "true" if after else "false", "false")
    # From here on the switch alone decides, Nerd on or off, and once only.
    s[hs.K_NERD] = "false"
    assert hs.switched_on(s) is after
    s[hs.K_ON] = "true"
    assert not hs.settle_switch(s) and hs.switched_on(s)


def test_server_wanted_and_a_standby_read_the_settled_switch():
    from dopeiptv import headless
    from dopeiptv.ui.mw_server import server_wanted
    old = _S({hs.K_ON: "true"})                         # behind Nerd off
    assert not server_wanted(old) and old[hs.K_ON] == "false"
    assert headless.standby_bind(["--standby"], _S({hs.K_ON: "true"}))
    moved = _S({hs.K_ON: "true", hs.K_ON_MOVED: "true"})  # Nerd off: no matter now
    assert server_wanted(moved)
    assert not headless.standby_bind(["--standby"], moved)
    assert hs.switch_on(moved) and not hs.switch_on(_S({hs.K_ON: "true"}))


def test_a_backup_from_before_never_starts_a_server_that_did_not_run():
    """A backup from before the move brings its switch without the mark:
    this computer's mark goes with it, and the next start reads the switch
    as the backup's Nerd had it. One made since keeps its switch."""
    from dopeiptv.core import backup
    assert backup._SERVER_MOVED == hs.K_ON_MOVED
    for nerd_on, runs in (("false", False), ("true", True)):
        doc = {backup.MAGIC: 1, "app_version": "1.7.3", "created": "",
               "stores": {"main": {hs.K_ON: "true", hs.K_NERD: nerd_on, "theme": "dark"}}}
        here = _S({hs.K_ON: "false", hs.K_ON_MOVED: "true", hs.K_NERD: "true"})
        b = backup.parse(doc)
        backup.restore(backup.without(b, ["nerd_server"]), {"main": here})
        assert hs.K_ON_MOVED not in here
        assert hs.switched_on(here) is runs, nerd_on
    doc["stores"]["main"].update({hs.K_NERD: "false", hs.K_ON_MOVED: "true"})
    here = _S({hs.K_ON: "false", hs.K_ON_MOVED: "true"})
    backup.restore(backup.without(backup.parse(doc), ["nerd_server"]), {"main": here})
    assert hs.switched_on(here)
    # Server mode not ticked: the switch and its mark stay as here - a
    # server running here since the move, Nerd off in the old backup, runs on.
    old = {backup.MAGIC: 1, "app_version": "1.7.3", "created": "",
           "stores": {"main": {hs.K_ON: "true", hs.K_NERD: "false", "theme": "dark"}}}
    here = _S({hs.K_ON: "true", hs.K_ON_MOVED: "true", hs.K_NERD: "false"})
    backup.restore(backup.without(backup.parse(old), []), {"main": here})
    assert here[hs.K_ON] == "true" and here[hs.K_ON_MOVED] == "true"
    assert hs.switched_on(here)


def test_a_kids_profile_puts_back_no_server_mode():
    from dopeiptv.core import backup
    doc = {backup.MAGIC: 1, "app_version": "1.7.4", "created": "",
           "stores": {"main": {hs.K_ON: "true", hs.K_ON_MOVED: "true",
                               "nerd_proxy": "http://10.0.0.1:3128", "theme": "dark"}}}
    b = backup.parse(doc)
    assert "nerd_server" in backup.risky_choices(b)
    kept = backup.without_server(b)
    assert "nerd_server" not in backup.risky_choices(kept)
    assert "nerd_proxy" in backup.risky_choices(kept), "the rest still the person's to tick"
    here = _S({hs.K_ON: "false", hs.K_ON_MOVED: "true"})
    backup.restore(backup.without(kept, backup.risky_choices(kept)), {"main": here})
    assert here[hs.K_ON] == "false"
    assert backup.without_server(backup.parse({**doc, "stores": {"main": {"theme": "x"}}})) \
        .stores["main"] == {"theme": "x"}


# -- the card ------------------------------------------------------------------------------

def _card(settings, kids=False, follows=None, opener=None, win_extra=None):
    from PyQt6.QtGui import QPixmap

    from dopeiptv.ui import set_home_run
    from dopeiptv.ui.settings_ui import SettingsPage, SettingsShell, page_icon
    i18n.set_language("en")
    shell = SettingsShell("Search", "none")
    page = shell.add_page(SettingsPage("home_server", "Home server", ""),
                          page_icon("box", lambda k, sz, c: QPixmap(sz, sz)))
    links: list = []
    win = SimpleNamespace(settings=settings, _profile_kids=lambda: kids,
                          _server_open_page=opener or (lambda: False), **(win_extra or {}))
    ctx = SimpleNamespace(win=win, dialog=None, pages={"home_server": page},
                          page_follows=follows or {},
                          nerd_link=lambda card, key, names, part: links.append((key, names, part)))
    return page, set_home_run.build(ctx), links, shell


def _ini(tmp_path, name="s.ini", **values):
    s = QSettings(str(tmp_path / name), QSettings.Format.IniFormat)
    for k, v in values.items():
        s.setValue(k, v)
    return s


def test_the_card_asks_what_it_costs_and_leads_to_nerd_s_details(app, tmp_path, monkeypatch):
    """Turned on, the switch asks first - what it does and what it costs,
    No the default: no, and it stays off. The card says little itself."""
    from dopeiptv.ui import message_box, set_home_run
    settings = _ini(tmp_path)
    page, commit, links, shell = _card(settings)
    shell.show()
    app.processEvents()
    words = " ".join(lbl.text() for lbl in page.findChildren(QLabel))
    assert i18n.tr("nerd_ck_server_off") in words and i18n.tr("srv_connect_device") in words
    assert i18n.tr("srv_run_cost") not in words
    cost = i18n.tr("srv_run_cost")
    for said in ("one more connection", "never more than your account allows", "a server",
                 "home network", "token"):
        assert said in cost, said
    assert links == [("set_link_server", [i18n.tr(k) for k in
                                          ("srv_tuners", "nerd_remote_port", "nerd_server_sources",
                                           "srv_adult", "srv_xtream", "srv_metrics", "srv_open")],
                      "serve")]
    open_btn = next(b for b in page.findChildren(QPushButton)
                    if b.text() == i18n.tr("srv_page_btn"))
    assert not open_btn.isVisibleTo(page), "its page only while the switch is on"
    asked: list = []
    answer = [False]
    monkeypatch.setattr(message_box, "confirm",
                        lambda _w, title, text, **k: asked.append((title, text, k)) or answer[0])
    commit.switch.setChecked(True)
    assert not commit.switch.isChecked() and len(asked) == 1
    title, text, k = asked[0]
    assert title == i18n.tr("srv_run_q") and text == set_home_run.run_question()
    assert cost in text and k.get("default_yes") is False, "No the default"
    wrote: list = []
    commit(lambda key, v: wrote.append(key) or True, set(), False)
    assert hs.K_ON not in wrote, "no: nothing written"
    answer[0] = True
    commit.switch.setChecked(True)
    app.processEvents()
    assert commit.switch.isChecked() and open_btn.isVisibleTo(page)
    open_btn.click()
    assert open_btn.text() == i18n.tr("nerd_ck_server_off")
    shell.close()
    # On as stored: turning it on again after a moment off asks nothing.
    on = _ini(tmp_path, "on.ini", **{hs.K_ON: "true", hs.K_ON_MOVED: "true"})
    _page, commit, _links, _shell = _card(on)
    asked.clear()
    commit.switch.setChecked(False)
    commit.switch.setChecked(True)
    assert asked == []


def test_server_sections_follow_switch_and_search(app, tmp_path, monkeypatch):
    from dopeiptv.ui import message_box

    settings = _ini(tmp_path)
    page, commit, _, shell = _card(settings)
    shell.resize(630, 400)
    shell.show_page("home_server")
    shell.show()
    app.processEvents()
    names = [i18n.tr(k) for k in ("srv_connect_device", "srv_lib_card", "srv_away_card",
                                 "nerd_card_lan")]
    titles = {t.text(): t for t in page.findChildren(QLabel, "SettingsCardTitle")}
    assert not page.tabs.isVisible() and commit.nets.fold.isVisible()
    # Few homes are split: folded until it is opened.
    assert not commit.nets.box.isVisible()
    commit.nets.fold.click()
    assert commit.nets.box.isVisible()
    prompts = []
    monkeypatch.setattr(message_box, "confirm", lambda *a, **k: prompts.append(a) or True)
    commit.switch.setChecked(True)
    app.processEvents()
    assert page.tabs.isVisible() and page.tabs.count() == len(names)
    assert page.active_section() == 1
    for i, name in enumerate(names, 1):
        page.select_section(i)
        app.processEvents()
        assert [n for n in names if titles[n].isVisible()] == [name]
        assert commit.switch.isVisible() and commit.nets.box.isVisible() == (i == 4)
    assert len(prompts) == 1 and not settings.allKeys()
    page.select_section(1)
    for query in ("VLAN", page.title, i18n.tr("srv_run_card")):
        assert page.apply_filter(query)
        assert not page.tabs.isVisible()
        if query == "VLAN":
            assert commit.nets.box.isVisible(), "search spans every tab"
    page.apply_filter("")
    assert page.tabs.isVisible() and not commit.nets.box.isVisible()
    commit.switch.setChecked(False)
    assert not page.tabs.isVisible() and commit.nets.box.isVisible()
    shell.close()


def test_server_mode_turned_on_for_the_first_time_keeps_the_tuner_closed(app, tmp_path):
    """Server mode never on before, turned on on Home server's card with
    Nerd off: the door - nobody - is stored with the switch, so the server's
    first start never takes the switch for one from before 1.6.9 and opens
    the tuner to every device unasked (security rule 7); Nerd's card, while
    built, is told what was stored."""
    settings = _ini(tmp_path)
    followed: list = []
    _page, commit, _links, _shell = _card(settings, follows={"nerd": followed.append})
    on = commit.switch
    assert not on.isChecked() and settings.value(hs.K_OPEN) is None
    commit(lambda k, v: settings.setValue(k, v) or True, set(), False)
    assert settings.value(hs.K_ON) is not True and settings.value(hs.K_OPEN) is None, \
        "only looked at: nothing written"
    on.setChecked(True)
    commit(lambda k, v: settings.setValue(k, v) or True, set(), False)
    assert hs.read_flag(settings.value(hs.K_ON))
    assert settings.value(hs.K_OPEN) == hs.OPEN_OFF
    assert hs.read_config(settings).open == hs.OPEN_OFF and not hs.open_untold(settings)
    assert followed == [{hs.K_ON, hs.K_OPEN}]
    on.setChecked(False)
    commit(lambda k, v: settings.setValue(k, v) or True, set(), False)
    assert not hs.switched_on(settings) and followed[-1] == {hs.K_ON}


def test_an_open_settings_never_turns_off_what_a_pairing_turned_on(app, tmp_path):
    """A pairing "also from away" turns reaching from away on while Settings
    is open with the switch off: Settings' next commit shows it on and
    writes nothing back; the person's own change is written."""
    from dopeiptv.core import remote_find
    settings = _ini(tmp_path)
    _page, commit, _links, _shell = _card(settings)
    away = commit.away
    assert not away.isChecked()
    settings.setValue(remote_find.K_REMOTE, "true")      # the pairing, on the API's thread
    wrote: list = []

    def put(k, v):
        wrote.append((k, v))
        settings.setValue(k, v)
        return True
    commit(put, set(), False)
    assert wrote == [] and away.isChecked() and remote_find.remote_on(settings)
    away.blockSignals(True)
    away.setChecked(False)              # the person's own change
    away.blockSignals(False)
    commit(put, set(), False)
    assert (remote_find.K_REMOTE, "false") in wrote and not remote_find.remote_on(settings)


def test_a_device_id_without_a_door_keeps_the_tuner_closed(app, tmp_path):
    """A device id with no door stored - a server that ran here, or a
    restore of a backup without server mode, which leaves the id and takes
    no door: the switch turned on stores nobody. Never every device by
    inference: the window fails closed."""
    settings = _ini(tmp_path, **{hs.K_DEVICE: "1234ABCD"})
    _page, commit, _links, _shell = _card(settings)
    commit.switch.setChecked(True)
    commit(lambda k, v: settings.setValue(k, v) or True, set(), False)
    assert settings.value(hs.K_OPEN) == hs.OPEN_OFF
    assert hs.read_config(settings).open == hs.OPEN_OFF


def test_a_door_chosen_before_is_kept_as_the_switch_comes_on(app, tmp_path):
    settings = _ini(tmp_path, **{hs.K_OPEN: hs.OPEN_DEVICES})
    _page, commit, _links, _shell = _card(settings)
    commit.switch.setChecked(True)
    commit(lambda k, v: settings.setValue(k, v) or True, set(), False)
    assert settings.value(hs.K_OPEN) == hs.OPEN_DEVICES


def test_an_upgrade_shows_the_switch_as_it_ran(app, tmp_path):
    """On behind Nerd off - a server that never ran: the card shows it off,
    and nothing is written by a card only looked at."""
    settings = _ini(tmp_path, **{hs.K_ON: "true", hs.K_NERD: "false"})
    _page, commit, _links, _shell = _card(settings)
    assert not commit.switch.isChecked()
    wrote: list = []
    commit(lambda k, v: wrote.append(k) or True, set(), False)
    assert wrote == [] and settings.value(hs.K_ON_MOVED) is None, "a look writes nothing"

    # Turned on there, as Settings' own put stores it - only what changed:
    # the switch from before, already "true", settled first, so it runs.
    def put(k, v):
        if settings.value(k) != v:
            settings.setValue(k, v)
        return True
    commit.switch.setChecked(True)
    commit(put, set(), False)
    assert hs.switch_on(settings) and hs.switched_on(settings)
    settings = _ini(tmp_path, "b.ini", **{hs.K_ON: "true", hs.K_NERD: "true"})
    card = _card(settings)              # its shell kept: the switch lives in it
    assert card[1].switch.isChecked()


# -- never for a kids profile ----------------------------------------------------------------

def test_a_kids_profile_has_no_card(app, tmp_path):
    settings = _ini(tmp_path)
    page, commit, links, _shell = _card(settings, kids=True)
    assert commit is None and links == [] and page.cards == []


def test_settings_commit_refuses_the_switch_from_a_kids_profile(app, tmp_path):
    from dopeiptv.ui.mw_settings import _SERVER_SWITCH, _SettingsMixin
    assert _SERVER_SWITCH == hs.K_ON
    settings = _ini(tmp_path)
    answers: list = []

    def page_commit(put, changed, final):
        answers.append(put(hs.K_ON, "true"))
        answers.append(put("theme", "nord"))
    win = SimpleNamespace(settings=settings, _resetting=False, kids=True)
    win._profile_kids = lambda: win.kids
    shell = SimpleNamespace(pages=[SimpleNamespace(key="home_server")])
    from dopeiptv.core import profiles
    _SettingsMixin._settings_commit(win, shell, {"home_server": page_commit},
                                    profiles.active_id(), set())
    assert answers == [False, True]
    assert settings.value(hs.K_ON) is None and settings.value("theme") == "nord"
    win.kids = False
    answers.clear()
    win._server_apply = lambda: None
    for name in ("_nerd_to_player", "_dfps_sync", "_nerd_route_to_client"):
        setattr(win, name, lambda: None)
    from dopeiptv.core import nerd
    try:
        _SettingsMixin._settings_commit(win, shell, {"home_server": page_commit},
                                        profiles.active_id(), set())
    finally:
        nerd.install(None)
    assert answers[0] is True and hs.read_flag(settings.value(hs.K_ON))


# -- Nerd's card: a way to the switch, its details its own ----------------------------------

def test_nerd_s_server_card_leads_to_home_server_and_keeps_its_details(app, tmp_path):
    from PyQt6.QtGui import QPixmap
    from PyQt6.QtWidgets import QDialog

    from dopeiptv.core import nerd
    from dopeiptv.ui import nerd_settings
    from dopeiptv.ui.settings_ui import SettingsPage, SettingsShell, ToggleSwitch, page_icon
    i18n.set_language("en")
    settings = _ini(tmp_path, nerd_enabled="true", **{hs.K_ON: "true", hs.K_ON_MOVED: "true"})
    shell = SettingsShell("Search", "none")
    page = shell.add_page(SettingsPage("nerd", "Nerd", ""),
                          page_icon("nerd", lambda k, sz, c: QPixmap(sz, sz)))
    shown: list = []
    d = QDialog()
    try:
        commit = nerd_settings.build(page, settings, d, open_page=shown.append)
        names = {s.accessibleName() for s in page.findChildren(ToggleSwitch)}
        assert i18n.tr("nerd_server") not in names, "the switch is Home server's alone"
        assert {i18n.tr("srv_adult"), i18n.tr("srv_xtream"), i18n.tr("srv_metrics")} <= names
        link = next(b for b in page.findChildren(QPushButton)
                    if b.accessibleName() == i18n.tr("hs_title"))
        link.click()
        assert shown == ["home_server"]
        stored: dict = {}
        commit(lambda k, v: stored.__setitem__(k, v))
        assert hs.K_ON not in stored, "Nerd's card never writes the switch"
        assert "nerd_server" not in nerd_settings.PART_KEYS["serve"]
    finally:
        nerd.install(None)


@pytest.mark.parametrize("where", ["settings", "welcome"])
def test_a_backup_put_back_from_a_kids_profile_never_offers_server_mode(app, monkeypatch, where):
    """Settings' restore and the welcome's Bring step, from a kids profile
    (each behind a grown-up's PIN): the restore window never shows server
    mode to tick; from a grown-up's profile it does."""
    from dopeiptv.core import backup
    from dopeiptv.ui import dialogs
    from dopeiptv.ui.mw_onboarding import _OnboardingMixin
    from dopeiptv.ui.mw_settings import _SettingsMixin
    doc = {backup.MAGIC: 1, "app_version": "1.7.4", "created": "",
           "stores": {"main": {hs.K_ON: "true", hs.K_ON_MOVED: "true", "theme": "dark"}}}
    offered: list = []

    class Dialog:
        def __init__(self, _parent, b, *_a, **_k):
            offered.append(backup.risky_choices(b))

        def exec(self):
            return False
    monkeypatch.setattr(dialogs, "pick_backup", lambda _p: (backup.parse(doc), ""))
    monkeypatch.setattr(dialogs, "RestoreBackupDialog", Dialog)
    for kids in (True, False):
        win = SimpleNamespace(playlist_store=None, _profile_kids=lambda k=kids: k,
                              _wizard_view=lambda: None)
        if where == "settings":
            _SettingsMixin._backup_restore(win, None, lambda: None)
        else:
            _OnboardingMixin._wizard_restore(win)
    assert offered == [[], ["nerd_server"]]



def test_the_router_is_asked_only_after_a_yes_and_its_state_is_said(app, tmp_path, monkeypatch):
    """Reach from away's "Open the port on my router": shown with the
    switch and devices away on, asked first - no, and nothing changes -,
    written and put on the running server; the router's answer said under
    it as the server's keeper has it (providers/port_map.py)."""
    from dopeiptv.core import remote_find
    from dopeiptv.ui import message_box
    settings = _ini(tmp_path, **{hs.K_ON: "true", hs.K_ON_MOVED: "true",
                                 remote_find.K_REMOTE: "true"})
    state: dict = {"busy": True, "why4": "", "why6": "", "kind": "unknown", "v4": None,
                   "v6": None}
    applied: list = []
    api = SimpleNamespace(router_state=lambda: dict(state))
    page, commit, _links, shell = _card(settings, win_extra={
        "_home": SimpleNamespace(api=api), "_server_remote_apply": lambda: applied.append(1)})
    shell.show()
    app.processEvents()
    router = commit.router
    assert not router.isChecked() and not router.isVisibleTo(page), "under Advanced"
    page.select_section(3)
    assert commit.more.isVisibleTo(page) and not commit.more.isChecked()
    assert not router.isVisibleTo(page)
    page.select_section(4)
    app.processEvents()
    assert router.isVisibleTo(page) and commit.port.isVisibleTo(page)
    notes = [lbl for lbl in page.findChildren(QLabel) if lbl.text() == i18n.tr("srv_router_busy")]
    assert notes and not notes[0].isVisibleTo(page), "its state only once it is asked"
    asked: list = []
    monkeypatch.setattr(message_box, "confirm",
                        lambda _w, _title, text, **_k: asked.append(text) or False)
    router.setChecked(True)
    assert not router.isChecked() and asked, "no: nothing changes"
    assert "3676" in asked[0] and "UPnP" in asked[0]
    monkeypatch.setattr(message_box, "confirm", lambda *_a, **_k: True)
    router.setChecked(True)
    app.processEvents()
    assert router.isChecked() and notes[0].isVisibleTo(page)
    wrote: list = []

    def put(k, v):
        wrote.append((k, v))
        settings.setValue(k, v)
        return True
    commit(put, set(), False)
    assert (remote_find.K_ROUTER, "true") in wrote and remote_find.router_on(settings)
    assert applied == [1], "put on the running server at once"
    commit(put, set(), False)
    assert applied == [1], "nothing written twice"
    state.update(busy=False, kind="public",
                 v4={"way": "upnp", "port": 3676, "outside": "81.2.69.160"})
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and "81.2.69.160" not in notes[0].text():
        app.processEvents()
        time.sleep(0.05)
    assert notes[0].text().startswith(i18n.tr("srv_router_v4", port=3676, way="UPnP"))
    router.setChecked(False)
    commit(put, set(), False)
    assert (remote_find.K_ROUTER, "false") in wrote and applied == [1, 1]
    shell.close()


def test_the_check_from_the_internet_is_asked_only_on_a_press_and_said_plainly(
        app, tmp_path, monkeypatch):
    """Reach from away's "Check now" (core/meet.check through ServerApi.
    reach_check): with the switch and devices away on; nothing asked before
    the press, nor while the server does not let devices away in; asked on
    a worker, its outcome in the person's words; the IPv4 address the
    internet sees named beside the IPv6 one; the meeting point said, never
    from a modified build."""
    from PyQt6.QtCore import QThreadPool

    from dopeiptv.core import build_check, remote_find, sync
    from dopeiptv.ui import set_home_run
    settings = _ini(tmp_path, **{hs.K_ON: "true", hs.K_ON_MOVED: "true",
                                 remote_find.K_REMOTE: "true"})
    monkeypatch.setattr(remote_find, "global_ipv6", lambda: [])
    asked: list = []
    outcome: list = [(("81.2.69.160", True, 3676))]

    def reach_check():
        asked.append(1)
        got = outcome[0]
        if isinstance(got, Exception):
            raise got
        return got
    api = SimpleNamespace(router_state=lambda: None, running=True, remote=False,
                          outside_v4=None, reach_check=reach_check)
    page, commit, _links, shell = _card(settings, win_extra={
        "_home": SimpleNamespace(api=api), "pool": QThreadPool.globalInstance()})
    shell.show()
    app.processEvents()
    page.select_section(3)
    assert not asked, "nothing asked by itself"
    assert not commit.check.isVisibleTo(page), "under More settings"
    commit.more.click()
    app.processEvents()
    assert commit.check.isVisibleTo(page)
    assert commit.check_row.label.text() == i18n.tr("srv_reach_unknown")
    assert commit.check_said.text() == i18n.tr("srv_check_hint")
    assert commit.where.text() == i18n.tr("srv_away_no_v6")
    assert not commit.where.isVisibleTo(page), "where it is found: under Advanced"
    assert "later version" not in commit.where.text()
    assert (i18n.tr("srv_away_meet") in set_home_run.away_question()) == build_check.allowed()

    commit.check.click()
    app.processEvents()
    assert not asked and commit.check_said.text() == i18n.tr("srv_check_wait"), \
        "devices away not let in yet: the site cannot get in"
    assert commit.check_said.isVisibleTo(page)

    def press():
        commit.check.click()
        assert commit.check_said.text() == i18n.tr("srv_check_busy")
        assert not commit.check.isEnabled(), "one check at a time"
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not commit.check.isEnabled():
            app.processEvents()
            time.sleep(0.02)
        return commit.check_said.text()
    api.remote = True
    assert press() == i18n.tr("srv_check_reached", address="81.2.69.160", port=3676)
    assert commit.check_row.label.text() == "\u2713 " + i18n.tr("srv_reach_ok")
    outcome[0] = ("81.2.69.160", False, 3676)
    assert press() == i18n.tr("srv_check_not_reached", address="81.2.69.160", port=3676)
    assert commit.check_row.label.text() == i18n.tr("srv_reach_no")
    outcome[0] = sync.SyncError("inside")
    assert press() == i18n.tr("srv_check_inside")
    assert commit.check_row.label.text() == i18n.tr("srv_reach_unknown")
    outcome[0] = sync.SyncError("off")
    assert press() == i18n.tr("srv_check_failed")
    outcome[0] = OSError("boom")
    assert press() == i18n.tr("srv_check_failed"), "anything else said as not checked now"
    assert len(asked) == 5

    api.outside_v4 = "81.2.69.160"
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and "81.2.69.160" not in commit.where.text():
        app.processEvents()
        time.sleep(0.05)
    assert commit.where.text() == " ".join([i18n.tr("srv_away_no_v6"),
                                            i18n.tr("srv_away_v4", address="81.2.69.160")])
    assert set_home_run.where_text(["2001:db8::5"], None) == \
        i18n.tr("srv_away_v6", address="2001:db8::5")
    assert set_home_run.check_text(("error", "modified", "", 0)) == i18n.tr("srv_check_modified")
    monkeypatch.setattr(build_check, "allowed", lambda: False)
    assert i18n.tr("srv_away_meet") not in set_home_run.away_question(), \
        "a modified build uses no meeting point"
    shell.close()


def test_a_web_browser_s_tile_opens_its_window_and_turns_the_web_player_on(app, tmp_path,
                                                                           monkeypatch):
    """Connect a device's tile for a web browser: its window, the browsers'
    card held while it is open, and its Turn on the web player as Nerd's
    switch does - stored, the server told at once, Nerd's page following."""
    from dopeiptv.ui import home_connect, web_asks_ui
    from dopeiptv.ui.home_tiles import Tile
    settings = _ini(tmp_path, "web.ini", **{hs.K_ON: "true", hs.K_ON_MOVED: "true"})
    applied: list = []
    followed: list = []
    held: list = []
    seen: dict = {}

    class _Dialog:
        def __init__(self, _parent, _api_of, _pool, web_on, turn_on, *_rest):
            seen["web_on"], seen["turn_on"] = web_on, turn_on

        def exec(self):
            seen["before"] = seen["web_on"]()
            seen["turn_on"]()
            seen["after"] = seen["web_on"]()

        def deleteLater(self):  # noqa: N802 - Qt's name
            seen["gone"] = True
    monkeypatch.setattr(home_connect, "WebDialog", _Dialog)
    monkeypatch.setattr(web_asks_ui, "hold", lambda _w, on: held.append(on))
    page, _commit, _links, shell = _card(
        settings, follows={"nerd": followed.append},
        win_extra={"pool": None, "_server_apply": lambda: applied.append(1)})
    titles = {t.title.text(): t for t in page.findChildren(Tile)}
    assert list(titles)[:2] == [i18n.tr("srv_app"), i18n.tr("srv_web_tile")], \
        "the web browser right after the app"
    web = titles[i18n.tr("srv_web_tile")]
    assert web.button.objectName() == "Primary"
    web.button.click()
    assert seen["before"] is False and seen["after"] is True and seen.get("gone")
    assert settings.value(hs.K_WEB) in ("true", True)
    assert applied == [1] and followed == [{hs.K_WEB}]
    assert held == [True, False], "no card while the window answers the browsers"
    shell.close()


def test_the_other_networks_are_home_server_s_and_nerd_leads_there(app, tmp_path):
    """A home split in VLANs: its other networks typed under Home server,
    Nerd on or off; Nerd > Network leads there and writes none of it."""
    from PyQt6.QtGui import QPixmap
    from PyQt6.QtWidgets import QDialog, QPlainTextEdit

    from dopeiptv.core import home_net, nerd
    from dopeiptv.ui import nerd_settings
    from dopeiptv.ui.settings_ui import SettingsPage, SettingsShell, page_icon
    settings = _ini(tmp_path, nerd_enabled="false", **{home_net.KEY: "192.168.20.0/24"})
    page, commit, _links, _shell = _card(settings)
    box = commit.nets.box
    assert box.toPlainText() == "192.168.20.0/24"
    assert commit.nets.fold.isChecked(), "a list that is kept is shown"
    assert box.accessibleName() == i18n.tr("srv_nets_label")
    wrote: list = []

    def put(k, v):
        wrote.append((k, v))
        settings.setValue(k, v)
        return True
    commit(put, set(), False)
    assert (home_net.KEY, "192.168.20.0/24") not in wrote, "unchanged: nothing written"
    box.setPlainText("192.168.20.0/24\n10.0.40.5")
    commit(put, set(), False)
    assert settings.value(home_net.KEY) == "192.168.20.0/24\n10.0.40.5"
    assert home_net.configured(settings) == home_net.addresses("192.168.20.0/24\n10.0.40.5")

    nerd_settings_ini = _ini(tmp_path, "n.ini", nerd_enabled="true",
                             **{home_net.KEY: "10.9.9.0/30"})
    shell = SettingsShell("Search", "none")
    npage = shell.add_page(SettingsPage("nerd", "Nerd", ""),
                           page_icon("nerd", lambda k, sz, c: QPixmap(sz, sz)))
    shown: list = []
    d = QDialog()
    try:
        ncommit = nerd_settings.build(npage, nerd_settings_ini, d, open_page=shown.append)
        assert not any(b.accessibleName() == i18n.tr("srv_nets_label")
                       for b in d.findChildren(QPlainTextEdit)), "no second box under Nerd"
        stored: dict = {}
        ncommit(lambda k, v: stored.__setitem__(k, v))
        assert home_net.KEY not in stored, "Nerd's commit never writes the list"
        assert home_net.KEY not in nerd_settings.PART_KEYS["net"]
    finally:
        nerd.install(None)
