"""The router asked to let the home server's API in (providers/port_map.py
through services/server_api.py): only while devices away are let in and the
person said yes - never for --test-away alone or an API on loopback -,
asked again for another outside port, taken away when turned off and as the
server stops, what it opened kept for the next run, the router's outside
IPv4 handed to a device in /info only where it is on the internet, the keys
this computer's alone, and the words Settings shows."""
from __future__ import annotations

import json

import pytest

from dopeiptv.core import home_gate, remote_find
from dopeiptv.providers import port_map as pm
from tests.test_server_api import _pair, served  # noqa: F401 - the fixture

pytest.importorskip("cryptography")


class FakeKeeper:
    made: list["FakeKeeper"] = []

    def __init__(self, internal, external, kept=None, on_change=None, *, v6=None, **_kw):
        self.internal, self.external, self.kept = internal, external, kept
        self.on_change, self.v6 = on_change, v6
        self.started = False
        self.stopped: list[float] = []
        self.st = {"busy": False, "v4": None, "v6": None, "why4": "", "why6": "",
                   "kind": "unknown"}
        FakeKeeper.made.append(self)

    def start(self):
        self.started = True

    def stop(self, wait=6.0):
        self.stopped.append(wait)

    def alive(self):
        return False

    def state(self):
        return dict(self.st)


@pytest.fixture()
def wired(served, monkeypatch):  # noqa: F811
    home, api, host, settings = served
    FakeKeeper.made = []
    monkeypatch.setattr(pm, "RouterPort", FakeKeeper)
    # As an API bound to every address would be - without its IPv6 door.
    real = home_gate.this_computer
    monkeypatch.setattr(home_gate, "this_computer",
                        lambda who: False if who == api.bind else real(who))
    monkeypatch.setattr(api, "_start_v6", lambda: None)
    return api, settings


def test_the_router_is_asked_only_while_away_is_on_and_the_person_said_yes(wired):
    api, settings = wired
    master = remote_find.master(settings)
    api.set_remote(True, master, router=False)
    assert FakeKeeper.made == [] and api.router is None
    api.set_remote(False, master, router=True)
    assert FakeKeeper.made == [], "devices away not let in: no router"

    api.set_remote(True, master, router=True)
    keeper = FakeKeeper.made[-1]
    assert keeper.started and api.router is keeper
    assert (keeper.internal, keeper.external) == (api.port, api.port)
    assert keeper.v6() == [], "no IPv6 door: no hole asked for it"
    api.set_remote(True, master, router=True)
    assert len(FakeKeeper.made) == 1, "asked once, not again for the same"

    api.set_remote(True, master, 40123, router=True)
    again = FakeKeeper.made[-1]
    assert keeper.stopped == [0] and again is not keeper and again.started
    assert again.external == 40123, "another outside port: asked anew, the old taken away"

    api.set_remote(False, master, router=True)
    assert again.stopped == [0] and api.router is None


def test_the_settings_decide_when_nobody_says(wired):
    api, settings = wired
    master = remote_find.master(settings)
    settings.values[remote_find.K_ROUTER] = "true"
    api.set_remote(True, master)            # --test-away alone: the switch is off
    assert FakeKeeper.made == []
    settings.values[remote_find.K_REMOTE] = "true"
    api.set_remote(True, master)
    assert FakeKeeper.made and FakeKeeper.made[-1].started
    settings.values[remote_find.K_ROUTER] = "false"
    api.set_remote(True, master)
    assert api.router is None and FakeKeeper.made[-1].stopped


def test_never_for_an_api_on_loopback_alone(served, monkeypatch):  # noqa: F811
    _home, api, _host, settings = served
    FakeKeeper.made = []
    monkeypatch.setattr(pm, "RouterPort", FakeKeeper)
    api.set_remote(True, remote_find.master(settings), router=True)
    assert FakeKeeper.made == [] and api.router is None


def test_what_the_router_opened_is_kept_and_taken_away_as_the_server_stops(wired):
    api, settings = wired
    master = remote_find.master(settings)
    settings.values[remote_find.K_ROUTER_KEPT] = json.dumps({"v4": {"way": "pcp"}})
    api.set_remote(True, master, router=True)
    keeper = FakeKeeper.made[-1]
    assert keeper.kept == {"v4": {"way": "pcp"}}, "a run before's handed on to renew it"
    m = pm.Mapping("pcp", 4, api.port, api.port, "81.2.69.160", 7200, "192.168.1.1",
                   nonce="ab" * 12)
    keeper.on_change({"v4": m.to_dict(), "v6": None}, api.port)
    kept = remote_find.router_kept(settings)
    assert pm.Mapping.from_dict(kept["v4"]) == m and kept["v6"] is None
    keeper.on_change({"v4": None, "v6": None}, 0)
    assert settings.values[remote_find.K_ROUTER_KEPT] == ""
    api.stop()
    assert keeper.stopped == [3.0] and api.router is None


def test_a_device_is_told_the_router_s_outside_address_only_on_the_internet(wired):
    api, settings = wired
    _token, did = _pair(api)
    dev = api.store.get(did)
    api.set_remote(True, remote_find.master(settings), router=True)
    keeper = FakeKeeper.made[-1]

    def kinds():
        return [a for a in api.remote_view(dev)["addresses"] if a["kind"] == "ipv4"]
    assert kinds() == []
    keeper.st.update(v4={"way": "upnp", "port": 40000, "outside": "81.2.69.160"}, kind="public")
    assert kinds() == [{"kind": "ipv4", "host": "81.2.69.160", "port": 40000}]
    for kind, outside in (("cgnat", "100.64.0.9"), ("private", "192.168.0.2")):
        keeper.st.update(v4={"way": "upnp", "port": 40000, "outside": outside}, kind=kind)
        assert kinds() == [], kind
    api.set_remote(False, remote_find.master(settings))
    assert kinds() == []


def test_the_router_keys_are_this_computer_s_alone():
    from dopeiptv.core import backup, sync
    from dopeiptv.ui import mw_settings
    for key in (remote_find.K_ROUTER, remote_find.K_ROUTER_KEPT):
        assert not sync.syncable(key), key
        assert key in backup._LEFT_OUT, key
    assert remote_find.K_ROUTER in mw_settings._SERVER_AWAY, "never from a kids profile"


class _S:
    def __init__(self, **v):
        self.values = v

    def value(self, key, default=None):
        return self.values.get(key, default)


def test_the_yes_and_what_was_kept_as_read():
    assert not remote_find.router_on(_S())
    assert remote_find.router_on(_S(**{remote_find.K_ROUTER: "true"}))
    assert remote_find.router_on(_S(**{remote_find.K_ROUTER: True}))
    assert not remote_find.router_on(_S(**{remote_find.K_ROUTER: "nej"}))
    k = remote_find.K_ROUTER_KEPT
    assert remote_find.router_kept(_S(**{k: '{"v4": null}'})) == {"v4": None}
    for bad in ("", "[1]", "{", "x" * (remote_find.KEPT_MAX + 1), 5, None):
        assert remote_find.router_kept(_S(**{k: bad})) == {}, bad


def test_the_words_settings_shows():
    from dopeiptv.i18n import tr
    from dopeiptv.ui.set_home_run import router_text
    assert router_text(None, 3676) == tr("srv_router_wait")
    base = {"busy": True, "v4": None, "v6": None, "why4": "", "why6": "", "kind": "unknown"}
    assert router_text(base, 3676) == tr("srv_router_busy")
    ok = {**base, "busy": False, "v4": {"way": "upnp", "port": 40000, "outside": "81.2.69.160"},
          "kind": "public", "v6": {"way": "pcp", "port": 3676, "address": "2001:db8::2"}}
    text = router_text(ok, 3676)
    assert "40000" in text and "UPnP" in text and "81.2.69.160" in text and "PCP" in text
    cgnat = {**ok, "kind": "cgnat", "v6": None, "why6": "none"}
    assert tr("srv_router_cgnat") in router_text(cgnat, 3676)
    assert tr("srv_router_v6_no") in router_text(cgnat, 3676)
    for why, key in (("none", "srv_router_none"), ("refused", "srv_router_refused"),
                     ("taken", "srv_router_taken"), ("failed", "srv_router_failed")):
        got = router_text({**base, "busy": False, "why4": why}, 3676)
        assert got == tr(key, port=3676), why
    # The port asked was another device's: the one it got said, and which.
    moved = {**ok, "v4": {"way": "upnp", "port": 3678, "outside": "81.2.69.160"},
             "moved_from": 3676}
    assert router_text(moved, 3676).startswith(
        tr("srv_router_moved", asked=3676, port=3678, way="UPnP"))
    assert tr("srv_router_v4", port=3678, way="UPnP") not in router_text(moved, 3676)
