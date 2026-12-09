"""Running the home server from the app (services/server_settings.py;
docs/design/server-api.md, sections 8.5 and 13.1 - step 5 of its build
order): its settings read and changed by a paired admin - every row with
its group, bounds and read-only mark, a PATCH checked as the server's page
checks it and stored only where it changed, a port of the app's other
servers or one in use refused, the port row where it listens, a source's
own categories kept, the tuner's door, adult channels, the Xtream output
and /metrics said back -, a device that opens the tuner named to the
window and never answering for the person (K_OPEN_TOLD, K_OPEN_BY; a
reorder names nobody, Nerd's own edit lets the name go), the household's
sync code handed over - only the long one, refused where the server is not
the one to sync, one round at a time, the round's lock never kept by a join
that failed, the real round run once behind the route -, and a revoked
device's streams ended within seconds."""
from __future__ import annotations

import json
import threading
import time

import pytest

from dopeiptv.core import backup, offline, sync
from dopeiptv.core.series_rules import PAD_AFTER_KEY, PAD_BEFORE_KEY
from dopeiptv.services import home_server as hs
from dopeiptv.services import server_settings as st
from dopeiptv.services import server_sync
from tests.test_server_api import Client, _pair, served  # noqa: F401 - the fixture
from tests.test_server_sessions import _open, watching  # noqa: F401 - the fixture
from tests.test_server_mode import _window_with_server, provider  # noqa: F401 - the fixture

CODE = sync.format_code(bytes(range(32)))


class Saving:
    """The test host's save: the changes stored in the API's settings, the
    settings read back as a host does."""

    def __init__(self, home, settings):
        self.home, self.settings, self.calls = home, settings, []
        home.move = lambda port: self.calls.append(("move", port))
        settings.values[hs.K_PORT] = str(home.port)
        home.host.save = self.save
        home.host.sources = lambda: [
            {"id": "p1", "name": "Home", "kind": "xtream", "server": "http://x.invalid"},
            {"id": "p2", "name": "Away", "kind": "m3u", "server": "http://y.invalid/list.m3u"},
            {"id": "f1", "name": "Files", "kind": "local"}]

    def save(self, changes):
        self.calls.append(dict(changes))
        for k, v in changes.items():
            if v == "":
                self.settings.values.pop(k, None)
            else:
                self.settings.values[k] = v
        return hs.read_config(self.settings)


@pytest.fixture
def admin(served):  # noqa: F811
    home, api, host, settings = served
    saving = Saving(home, settings)
    home.refresh(hs.read_config(settings))
    token, did = _pair(api, "admin", name="Anna's iPad", kind="ipad")
    return home, api, settings, saving, Client(api, token), did


def _row(view, key):
    return next(r for r in view["settings"] if r["key"] == key)


# -- reading -----------------------------------------------------------------------------------

def test_every_setting_has_its_group_bounds_and_read_only_mark(admin):
    _home, api, _settings, _saving, c, _did = admin
    status, _h, got = c.call("GET", "/api/v1/settings")
    assert status == 200
    keys = [r["key"] for r in got["settings"]]
    assert set(keys) == set(st.WRITABLE) | set(st.READ_ONLY) and len(keys) == len(set(keys))
    for r in got["settings"]:
        assert r["group"] in st.GROUPS, r
        assert r["type"] in ("integer", "boolean", "choice", "text", "addresses", "sources",
                             "networks"), r
        if r["type"] == "integer" and not r.get("read_only"):
            assert r["min"] <= r["value"] <= r["max"], r
    assert {r["key"] for r in got["settings"] if r.get("read_only")} == set(st.READ_ONLY)
    assert _row(got, "port")["min"] == 1024 and _row(got, "port")["max"] == 65535
    assert _row(got, "tuners")["max"] == hs.MAX_TUNERS
    assert _row(got, "open_hosts")["max_items"] == hs.OPEN_HOSTS_MAX
    assert _row(got, "api_port")["value"] == api.port
    assert {s["id"] for s in _row(got, "sources")["value"]} == {"p1", "p2"}, "no local files"
    assert got["warnings"] == [] and got["sync"]["can_join"] in (True, False)
    assert CODE not in json.dumps(got)


def test_only_an_admin_device_reads_or_changes_them(admin):
    _home, api, _settings, saving, _c, _did = admin
    for scope in ("watch", "record"):
        tok, _d = _pair(api, scope, name=scope)
        for method, body in (("GET", None), ("PATCH", {"tuners": 2})):
            status, _h, got = Client(api, tok).call(method, "/api/v1/settings", body)
            assert status == 403 and got["error"]["code"] == "scope", (scope, method)
        status, _h, _g = Client(api, tok).call("POST", "/api/v1/sync/join", {"code": CODE})
        assert status == 403
    assert saving.calls == []


# -- changing ----------------------------------------------------------------------------------

@pytest.mark.parametrize("body,field", [
    ({"port": 1023}, "port"), ({"port": 65536}, "port"), ({"port": "3675"}, "port"),
    ({"tuners": 65}, "tuners"), ({"tuners": -1}, "tuners"), ({"tuners": True}, "tuners"),
    ({"adult": "true"}, "adult"), ({"open": "everyone"}, "open"),
    ({"open_hosts": ["8.8.8.8"]}, "open_hosts"),
    ({"open_hosts": [f"192.168.1.{i}" for i in range(1, 34)]}, "open_hosts"),
    ({"open_hosts": ["10.0.0.1,10.0.0.2 10.0.0.3"]}, "open_hosts"),
    ({"open_hosts": ["192.168.1.7;192.168.1.8"]}, "open_hosts"),
    ({"open_hosts": ["192.168.1.7\t192.168.1.8"]}, "open_hosts"),
    ({"sources": [{"id": "nope"}]}, "sources"), ({"sources": [{"id": "f1"}]}, "sources"),
    ({"sources": [{"id": "p1", "served": False}]}, "sources"),
    ({"name": "mine"}, "name"), ({"api_port": 4000}, "api_port"),
    ({"vpn_networks": []}, "vpn_networks"), ({"token": "x"}, "token"),
    ({"padding_before": 31}, "padding_before"), ({"padding_after": 121}, "padding_after"),
])
def test_a_patch_is_checked_as_the_page_checks_and_never_half_taken(admin, body, field):
    _home, _api, settings, saving, c, _did = admin
    before = dict(settings.values)
    status, _h, got = c.call("PATCH", "/api/v1/settings", {"tuners": 3, **body})
    assert status == 422, got
    assert got["error"]["code"] == "invalid" and got["error"]["field"] == field
    assert saving.calls == [] and settings.values == before


def test_only_what_changed_is_stored(admin):
    _home, _api, settings, saving, c, _did = admin
    status, _h, got = c.call("PATCH", "/api/v1/settings",
                             {"tuners": 0, "adult": False, "open": "off", "metrics": False})
    assert status == 200 and saving.calls == [], "nothing differs: nothing written"
    status, _h, got = c.call("PATCH", "/api/v1/settings",
                             {"tuners": 4, "adult": False, "padding_after": 10})
    assert status == 200
    assert saving.calls == [{hs.K_TUNERS: "4", PAD_AFTER_KEY: "10"}]
    assert _row(got, "tuners")["value"] == 4 and _row(got, "padding_after")["value"] == 10
    assert settings.values.get(PAD_BEFORE_KEY) is None


def test_a_new_port_is_moved_to_and_the_api_port_never(admin):
    home, api, _settings, saving, c, _did = admin
    port = api.port
    # A port nobody holds now: a fixed one may be another test's connection
    # while the suite runs in parts at once.
    new = _free_port()
    status, _h, _g = c.call("PATCH", "/api/v1/settings", {"port": new})
    assert status == 200 and saving.calls[0] == {hs.K_PORT: str(new)}
    time.sleep(0.7)
    assert ("move", new) in saving.calls and api.port == port


def test_a_port_of_the_api_or_another_of_the_app_s_servers_is_refused(admin):
    from dopeiptv.core import phone_remote, remote_api
    _home, api, settings, saving, c, _did = admin
    settings.values[remote_api.PORT_KEY] = "40555"
    from dopeiptv.services.server_api import api_port
    for port in (api.port, api_port(settings), remote_api.DEFAULT_PORT,
                 phone_remote.DEFAULT_PORT, 40555):
        status, _h, got = c.call("PATCH", "/api/v1/settings", {"port": port})
        assert status == 422 and got["error"]["field"] == "port", (port, got)
    settings.values["nerd_server_api_port"] = "40600"
    status, _h, got = c.call("PATCH", "/api/v1/settings", {"port": 40600})
    assert status == 422 and got["error"]["field"] == "port", "the API's port as it will be"
    assert saving.calls == []


def test_a_port_in_use_on_the_server_s_computer_is_refused_and_nothing_stored(admin):
    import socket
    home, _api, settings, saving, c, _did = admin
    held = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        held.bind(("127.0.0.1", 0))
        held.listen(1)
        port = held.getsockname()[1]
        before = dict(settings.values)
        status, _h, got = c.call("PATCH", "/api/v1/settings", {"port": port, "tuners": 3})
        assert status == 409 and got["error"]["code"] == "port_taken", got
        assert got["error"]["field"] == "port"
        assert saving.calls == [] and settings.values == before, "never half taken"
        assert home.error == "" and not home.taken, "a change refused leaves the server as it was"
    finally:
        held.close()
    time.sleep(0.6)
    assert ("move", port) not in saving.calls


def test_the_port_row_says_where_the_server_really_listens(admin):
    home, _api, settings, _saving, c, _did = admin
    settings.values[hs.K_PORT] = "40999"            # stored, its move failed: never bound
    home.refresh(hs.read_config(settings))
    assert home.config.port == 40999
    _s, _h, got = c.call("GET", "/api/v1/settings")
    assert _row(got, "port")["value"] == home.port != 40999


def _free_port() -> int:
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _told(api) -> list:
    kinds: list = []
    real = api.events.publish

    def publish(kind, data=None):
        kinds.append(kind)
        real(kind, data)
    api.events.publish = publish
    return kinds


def _answers(port: int) -> bool:
    import socket
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def _until(cond, s: float = 3.0) -> bool:
    end = time.monotonic() + s
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def test_a_new_port_is_answered_where_the_server_moves_and_it_moves_there(admin):
    """The real move (the Saving host stubs it): the new port is bound
    before the answer, so the answer's port row is it; the move follows a
    moment later, and settings.changed is told once it has moved."""
    home, api, settings, _saving, c, _did = admin
    del home.move
    kinds = _told(api)
    old, new = home.port, _free_port()
    status, _h, got = c.call("PATCH", "/api/v1/settings", {"port": new})
    assert status == 200 and _row(got, "port")["value"] == new
    assert home.moving_to == new and _answers(new), "bound before the answer"
    assert kinds.count("settings.changed") == 1, "told as it is stored"
    assert _until(lambda: home.port == new and home.moving_to is None)
    assert _until(lambda: kinds.count("settings.changed") == 2), "told again once moved"
    assert not _answers(old)
    _s, _h, got = c.call("GET", "/api/v1/settings")
    assert _row(got, "port")["value"] == new


def test_a_move_that_fails_is_told_too(admin):
    import socket
    home, api, _settings, _saving, _c, _did = admin
    del home.move
    kinds = _told(api)
    held = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        held.bind(("127.0.0.1", 0))
        held.listen(1)
        port, before = held.getsockname()[1], home.port
        assert home.move(port) is False
        assert home.port == before and home.running
        assert kinds == ["settings.changed"], "the page and the app look again"
    finally:
        held.close()


def test_the_port_it_has_is_never_refused_though_another_server_took_it(admin):
    """A client that sends the whole object back: the port the server has
    is no change, so another of the app's servers set to it since refuses
    nothing - the rest is stored."""
    from dopeiptv.core import remote_api
    home, _api, settings, saving, c, _did = admin
    settings.values[remote_api.PORT_KEY] = str(home.port)
    status, _h, got = c.call("PATCH", "/api/v1/settings", {"port": home.port, "tuners": 3})
    assert status == 200, got
    assert saving.calls == [{hs.K_TUNERS: "3"}]
    time.sleep(0.6)
    assert not [x for x in saving.calls if isinstance(x, tuple)], "no move"


def test_the_port_stored_is_tried_again_where_the_server_still_listens_on_the_old(admin):
    home, _api, settings, saving, c, _did = admin
    p1 = _free_port()
    settings.values[hs.K_PORT] = str(p1)             # stored; its move failed
    home.refresh(hs.read_config(settings))
    status, _h, got = c.call("PATCH", "/api/v1/settings", {"port": p1})
    assert status == 200 and _row(got, "port")["value"] == p1
    assert saving.calls == [], "nothing new to store"
    assert _until(lambda: ("move", p1) in saving.calls)


def test_the_port_stored_tried_again_and_still_held_is_refused(admin):
    import socket
    home, _api, settings, saving, c, _did = admin
    held = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        held.bind(("127.0.0.1", 0))
        held.listen(1)
        p1 = held.getsockname()[1]
        settings.values[hs.K_PORT] = str(p1)
        home.refresh(hs.read_config(settings))
        status, _h, got = c.call("PATCH", "/api/v1/settings", {"port": p1})
        assert status == 409 and got["error"]["code"] == "port_taken"
        time.sleep(0.6)
        assert saving.calls == []
    finally:
        held.close()


def test_the_port_back_to_where_it_listens_is_stored_and_no_move(admin):
    home, _api, settings, saving, c, _did = admin
    here = home.port
    settings.values[hs.K_PORT] = str(_free_port())  # another stored; never bound
    home.refresh(hs.read_config(settings))
    status, _h, got = c.call("PATCH", "/api/v1/settings", {"port": here})
    assert status == 200 and _row(got, "port")["value"] == here
    assert saving.calls == [{hs.K_PORT: str(here)}]
    time.sleep(0.6)
    assert not [x for x in saving.calls if isinstance(x, tuple)], "no move"
    assert home.moving_to is None and home.port == here


def test_the_same_port_again_moves_nothing(admin):
    home, _api, _settings, saving, c, _did = admin
    status, _h, _g = c.call("PATCH", "/api/v1/settings", {"port": home.port})
    assert status == 200 and saving.calls == []
    time.sleep(0.6)
    assert saving.calls == [], "no move to where it is"


def test_a_change_back_before_the_move_cancels_it(admin):
    home, api, _settings, _saving, c, _did = admin
    del home.move
    here, new = home.port, _free_port()
    status, _h, got = c.call("PATCH", "/api/v1/settings", {"port": new})
    assert status == 200 and _row(got, "port")["value"] == new
    status, _h, got = c.call("PATCH", "/api/v1/settings", {"port": here})
    assert status == 200 and _row(got, "port")["value"] == here
    assert home.moving_to is None and not _answers(new), "the new listener let go"
    time.sleep(0.8)
    assert home.port == here and _answers(here)


def test_a_port_stored_without_being_bound_first_is_said_where_the_server_stands(admin):
    """A caller that stores a port without binding it first (neither the
    page nor the API does): the server stays where it is and says why, as a
    failed start does."""
    import socket
    home, _api, settings, _saving, _c, _did = admin
    del home.move
    held = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        held.bind(("127.0.0.1", 0))
        held.listen(1)
        port, before = held.getsockname()[1], home.port
        home.save({hs.K_PORT: str(port)})
        assert settings.values[hs.K_PORT] == str(port) and home.port == before
        assert home.error and home.taken
    finally:
        held.close()


def test_a_connection_taken_on_the_old_port_is_answered_after_the_move(admin):
    """A device that connected just before the move: the old listener
    takes no new connection once it moved, and the one it took is answered
    on - never cut off by the swap."""
    import socket
    home, _api, _settings, _saving, c, _did = admin
    del home.move
    old, new = home.port, _free_port()
    early = socket.create_connection(("127.0.0.1", old), timeout=5)
    try:
        time.sleep(0.2)                              # taken: its handler waits for a request
        status, _h, _g = c.call("PATCH", "/api/v1/settings", {"port": new})
        assert status == 200
        assert _until(lambda: home.port == new and home.moving_to is None)
        time.sleep(0.3)
        assert not _answers(old), "the old port takes nothing new"
        early.sendall(b"GET /discover.json HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n"
                      b"Connection: close\r\n\r\n" % old)
        assert early.recv(4096).startswith(b"HTTP/1."), "answered on after the swap"
    finally:
        early.close()


def test_a_second_port_within_the_moment_ends_there_with_nothing_else_open(admin):
    """Two moves inside the half second before the first swap: the server
    ends on the last port, and neither the first new port nor the old one
    is left listening."""
    home, _api, _settings, _saving, c, _did = admin
    del home.move
    old, p2, p3 = home.port, _free_port(), _free_port()
    assert c.call("PATCH", "/api/v1/settings", {"port": p2})[0] == 200
    status, _h, got = c.call("PATCH", "/api/v1/settings", {"port": p3})
    assert status == 200 and _row(got, "port")["value"] == p3
    assert home.moving_to == p3 and not _answers(p2), "the first new listener let go at once"
    assert _until(lambda: home.port == p3 and home.moving_to is None)
    time.sleep(0.8)                                  # the first timer's moment long past
    assert home.port == p3 and home.running and _answers(p3)
    assert not home.error, "the first timer's move found the server there already"
    assert not _answers(p2) and not _answers(old)


def test_a_run_s_own_port_is_kept_out_of_the_settings(admin):
    """``dopeiptv --server --port N`` (headless.HeadlessHost.run_port): a
    paired admin changing the tuners leaves the server's port N - the port
    row says N -, the whole object sent back with N stores no port, so the
    setting stays the next start's; a port the admin chose moves it."""
    from dataclasses import replace

    from dopeiptv.headless import HeadlessHost
    home, _api, settings, _saving, c, _did = admin
    del home.move
    run = home.port
    settings.values[hs.K_PORT] = "40500"             # the setting; --port chose another
    headless = HeadlessHost(settings)
    headless.run_port = lambda: home.config.port or home.port
    home.host.save = headless.save
    home.refresh(replace(hs.read_config(settings), port=run))
    status, _h, got = c.call("PATCH", "/api/v1/settings", {"tuners": 3})
    assert status == 200 and _row(got, "port")["value"] == run
    assert home.config.port == run and settings.values[hs.K_TUNERS] == "3"
    status, _h, got = c.call("PATCH", "/api/v1/settings", {"port": run, "tuners": 3})
    assert status == 200 and _row(got, "port")["value"] == run
    assert settings.values[hs.K_PORT] == "40500", "the run's port never the setting"
    time.sleep(0.6)
    assert home.port == run and home.moving_to is None
    new = _free_port()
    status, _h, got = c.call("PATCH", "/api/v1/settings", {"port": new})
    assert status == 200 and _row(got, "port")["value"] == new
    assert _until(lambda: home.port == new and home.moving_to is None)
    assert settings.values[hs.K_PORT] == str(new)
    assert c.call("PATCH", "/api/v1/settings", {"tuners": 2})[0] == 200
    assert home.config.port == new and home.port == new


def test_a_server_stopped_before_its_move_never_listens_again(admin):
    home, _api, _settings, _saving, c, _did = admin
    del home.move
    new = _free_port()
    status, _h, _g = c.call("PATCH", "/api/v1/settings", {"port": new})
    assert status == 200 and home.moving_to == new
    home.stop()                                      # server mode off within the moment
    assert home.moving_to is None and not _answers(new)
    time.sleep(0.8)
    assert not home.running and not _answers(new), "the move came to nothing"


def test_a_source_named_without_categories_keeps_its_own(admin):
    home, _api, settings, saving, c, _did = admin
    settings.values[hs.K_SOURCES] = json.dumps({"p1": ["1", "4"]})
    home.refresh(hs.read_config(settings))
    status, _h, _g = c.call("PATCH", "/api/v1/settings",
                            {"sources": [{"id": "p1", "served": True}, {"id": "p2"}]})
    assert status == 200 and saving.calls == [], "p2 named alone, not served: nothing changed"
    c.call("PATCH", "/api/v1/settings", {"sources": [{"id": "p2", "served": True}]})
    assert json.loads(settings.values[hs.K_SOURCES]) == {"p1": ["1", "4"], "p2": []}
    c.call("PATCH", "/api/v1/settings", {"sources": [{"id": "p1", "categories": None}]})
    assert json.loads(settings.values[hs.K_SOURCES]) == {"p1": [], "p2": []}


def test_none_chosen_reads_as_the_first_source_served():
    now = st.Now(port=3675, tuners=0, adult=False, open="off", open_hosts=(), metrics=False,
                 xtream=False, known=("p1", "p2"))
    assert st.read_changes({"sources": [{"id": "p1", "served": True}]}, now).changes == {}
    plan = st.read_changes({"sources": [{"id": "p2", "served": True}]}, now)
    assert json.loads(plan.changes[hs.K_SOURCES]) == {"p1": [], "p2": []}


def test_the_tuner_s_door_and_adult_channels_are_said_back(admin, monkeypatch):
    _home, _api, _settings, _saving, c, _did = admin
    monkeypatch.setattr(hs, "home_networks", lambda: ["192.168.1.0/24"])
    _s, _h, got = c.call("PATCH", "/api/v1/settings", {"open": "home", "adult": True})
    codes = {w["code"]: w for w in got["warnings"]}
    assert set(codes) == {"open_home", "adult"}
    assert codes["open_home"]["networks"] == ["192.168.1.0/24"]
    assert "192.168.1.0/24" in codes["open_home"]["message"]
    _s, _h, got = c.call("PATCH", "/api/v1/settings",
                         {"open": "devices", "open_hosts": ["192.168.1.7"], "adult": False})
    assert [w["code"] for w in got["warnings"]] == ["open_devices"]
    assert got["warnings"][0]["hosts"] == ["192.168.1.7"]


def test_the_xtream_output_and_metrics_turned_on_are_said_back(admin):
    _home, _api, _settings, saving, c, _did = admin
    status, _h, got = c.call("PATCH", "/api/v1/settings", {"xtream": True, "metrics": True})
    assert status == 200
    assert saving.calls[-1] == {hs.K_XTREAM: "true", hs.K_METRICS: "true"}
    codes = [w["code"] for w in got["warnings"]]
    assert codes == ["xtream", "metrics"] and all(w["message"] for w in got["warnings"])
    assert [w["code"] for w in c.call("GET", "/api/v1/settings")[2]["warnings"]] == codes
    _s, _h, got = c.call("PATCH", "/api/v1/settings", {"xtream": False, "metrics": False})
    assert got["warnings"] == []


# -- a device opening the tuner ----------------------------------------------------------------

def test_a_device_that_widens_the_door_is_named_and_never_answers_for_the_person(admin):
    _home, _api, settings, saving, c, _did = admin
    settings.values[hs.K_OPEN_TOLD] = "true"
    settings.values[hs.K_OPEN_RETOLD] = "true"          # told since 1.7.4 too
    c.call("PATCH", "/api/v1/settings", {"open": "home"})
    assert saving.calls[-1] == {hs.K_OPEN: "home", hs.K_OPEN_TOLD: "", hs.K_OPEN_RETOLD: "",
                                hs.K_OPEN_BY: "Anna's iPad"}
    assert hs.open_untold(settings), "the window's card says it again"
    # Narrowed: the device's name goes; the person's answer is never set.
    c.call("PATCH", "/api/v1/settings", {"open": "devices", "open_hosts": ["192.168.1.7"]})
    assert saving.calls[-1] == {hs.K_OPEN: "devices", hs.K_OPEN_HOSTS: "192.168.1.7",
                                hs.K_OPEN_BY: ""}
    assert hs.K_OPEN_TOLD not in settings.values and hs.K_OPEN_BY not in settings.values
    # More devices let in is wider too; told is not set on the way.
    c.call("PATCH", "/api/v1/settings", {"open_hosts": ["192.168.1.7", "192.168.1.8"]})
    assert settings.values[hs.K_OPEN_BY] == "Anna's iPad"
    for call in saving.calls:
        assert call.get(hs.K_OPEN_TOLD) in (None, ""), "a device never sets it"
        assert call.get(hs.K_OPEN_RETOLD) in (None, ""), "nor the mark since 1.7.4"


def test_read_changes_tells_wider_from_narrower():
    base = {"port": 3675, "tuners": 0, "adult": False, "metrics": False, "xtream": False,
            "known": ("p1",)}
    now = st.Now(open="devices", open_hosts=("192.168.1.7",), told=False, open_by="", **base)
    plan = st.read_changes({"open_hosts": ["192.168.1.7"]}, now, "TV")
    assert not plan.widened and not plan.narrowed and plan.changes == {}
    plan = st.read_changes({"open": "off"}, now, "TV")
    assert plan.narrowed and plan.changes == {hs.K_OPEN: "off"}, "no name to let go"
    plan = st.read_changes({"open_hosts": ["192.168.1.8"]}, now, "TV")
    assert plan.widened, "one device let in for another is one more let in"
    assert plan.changes[hs.K_OPEN_BY] == "TV" and hs.K_OPEN_TOLD not in plan.changes
    plan = st.read_changes({"open": "home"}, now, "  \x1b[31mLong " + "x" * 200)
    assert plan.widened and len(plan.changes[hs.K_OPEN_BY]) <= st.BY_MAX


def test_the_window_names_the_device_and_a_narrowing_closes_its_card():
    from dopeiptv.ui.notices import hub_of
    w = _window_with_server([])
    w.settings.remove = lambda k: w.settings.pop(k, None)
    w.settings[hs.K_OPEN_BY] = "Anna's iPad"
    w._server_open_changed()
    hub = hub_of(w)
    card = next(m for m in hub.messages() if m.key == w._OPEN_CARD)
    assert "Anna's iPad" in card.text and card.decide
    w.settings[hs.K_OPEN] = hs.OPEN_OFF
    w.settings.pop(hs.K_OPEN_BY)
    w._server_open_changed()
    assert not [m for m in hub.messages() if m.key == w._OPEN_CARD]
    assert not hs.open_told(w.settings), "closed by a narrowing: nobody answered it"
    # More devices let in by a device: said in a message naming it.
    w.settings.update({hs.K_OPEN: hs.OPEN_DEVICES, hs.K_OPEN_HOSTS: "192.168.1.7",
                       hs.K_OPEN_BY: "Anna's iPad"})
    w._server_open_changed()
    msg = next(m for m in hub.messages() if m.key == "server_open_by")
    assert "Anna's iPad" in msg.text and "192.168.1.7" in msg.text


def test_a_door_narrowed_and_opened_again_before_the_card_hears_names_the_new_opener():
    """Two saves with no event loop between: the card up names what opened
    it before (1.6.9) until it hears; it is said again naming the device
    that opened it now - unanswered, never marked told on the way."""
    from PyQt6.QtWidgets import QApplication

    from dopeiptv.i18n import tr
    from dopeiptv.ui.notices import hub_of
    w = _window_with_server([])
    w.settings.remove = lambda k: w.settings.pop(k, None)
    w._server_sources_now = lambda: None
    w._server_tell_open()                       # the tuner kept open from before 1.6.9
    hub = hub_of(w)

    def cards():
        return [m.text for m in hub.messages() if m.key == w._OPEN_CARD]
    assert len(cards()) == 1 and tr("srv_open_unasked") in cards()[0]
    w._server_do("save", {"changes": {hs.K_OPEN: hs.OPEN_OFF}})
    w._server_do("save", {"changes": {hs.K_OPEN: hs.OPEN_HOME, hs.K_OPEN_BY: "Tablet"}})
    QApplication.processEvents()
    texts = cards()
    assert len(texts) == 1 and "Tablet" in texts[0] and "1.6.9" not in texts[0]
    assert not hs.open_told(w.settings) and w.settings[hs.K_OPEN_BY] == "Tablet"
    # Its answer is the new card's: dismissed, the device's name goes.
    card = next(m for m in hub.messages() if m.key == w._OPEN_CARD)
    hub.dismiss(card.id)
    assert hs.K_OPEN_BY not in w.settings and hs.open_told(w.settings)


def test_the_card_s_answer_lets_the_device_s_name_go():
    from dopeiptv.ui.notices import hub_of
    w = _window_with_server([])
    w.settings.remove = lambda k: w.settings.pop(k, None)
    w.settings[hs.K_OPEN_BY] = "Anna's iPad"
    w._server_tell_open()
    card = next(m for m in hub_of(w).messages() if m.key == w._OPEN_CARD)
    hub_of(w).dismiss(card.id)
    assert hs.K_OPEN_BY not in w.settings and hs.open_told(w.settings)


def test_a_door_a_backup_opened_is_said_as_the_backup_s_and_its_answer_lets_the_mark_go():
    from dopeiptv.i18n import tr
    from dopeiptv.ui.notices import hub_of
    w = _window_with_server([])
    w.settings.remove = lambda k: w.settings.pop(k, None)
    w.settings[hs.K_OPEN_RESTORED] = "true"
    w._server_tell_open()
    card = next(m for m in hub_of(w).messages() if m.key == w._OPEN_CARD)
    assert tr("srv_open_restored") in card.text and "1.6.9" not in card.text
    hub_of(w).dismiss(card.id)
    assert hs.K_OPEN_RESTORED not in w.settings and hs.open_told(w.settings)
    # A device that opened it after the backup is the one named.
    w = _window_with_server([])
    w.settings.update({hs.K_OPEN_RESTORED: "true", hs.K_OPEN_BY: "Anna's iPad"})
    w._server_tell_open()
    card = next(m for m in hub_of(w).messages() if m.key == w._OPEN_CARD)
    assert "Anna's iPad" in card.text
    # Close it lets the mark go too.
    w = _window_with_server(["192.168.1.7"])
    w.settings.remove = lambda k: w.settings.pop(k, None)
    w.settings[hs.K_OPEN_RESTORED] = "true"
    w._server_close_open()
    assert hs.K_OPEN_RESTORED not in w.settings


@pytest.mark.parametrize("marks, says", [
    ({hs.K_OPEN_TOLD: "true"}, "srv_open_unasked"),           # told before 1.7.4: once more
    ({hs.K_OPEN_TOLD: "true", hs.K_OPEN_RESTORED: "true"}, "srv_open_restored"),
    ({hs.K_OPEN_TOLD: "true", hs.K_OPEN_RESTORED: "true", hs.K_OPEN_BY: "Tablet"}, "srv_open_by"),
])
def test_one_card_for_the_three_openers_and_one_answer_for_them_all(marks, says):
    """Who opened it now (a device), a backup's door said as the backup's,
    and since 1.7.4 a tuner told before said once more in honest words: one
    card, the newest opener's words; answered, it is told for good (both
    marks) and names nobody any more."""
    from dopeiptv.i18n import tr
    from dopeiptv.ui.notices import hub_of
    w = _window_with_server([])
    w.settings.remove = lambda k: w.settings.pop(k, None)
    w.settings.update(marks)
    assert hs.open_untold(w.settings), "not yet told since 1.7.4"
    w._server_tell_open()
    hub = hub_of(w)
    card = next(m for m in hub.messages() if m.key == w._OPEN_CARD)
    words = tr(says, device="Tablet") if says == "srv_open_by" else tr(says)
    assert words in card.text
    hub.dismiss(card.id)
    assert hs.open_told(w.settings) and hs.open_retold(w.settings)
    assert hs.K_OPEN_BY not in w.settings and hs.K_OPEN_RESTORED not in w.settings
    w._server_tell_open()
    assert not [m for m in hub.messages() if m.key == w._OPEN_CARD], "said once"


def test_the_door_chosen_again_lets_the_backup_s_mark_go():
    base = {"port": 3675, "tuners": 0, "adult": False, "metrics": False, "xtream": False,
            "known": ("p1",)}
    now = st.Now(open="home", open_hosts=(), told=False, open_by="", restored=True, **base)
    plan = st.read_changes({"open": "devices", "open_hosts": ["192.168.1.7"]}, now, "TV")
    assert plan.changes[hs.K_OPEN_RESTORED] == ""
    plan = st.read_changes({"tuners": 2}, now, "TV")
    assert hs.K_OPEN_RESTORED not in plan.changes, "the door untouched: the mark stays"


def test_which_device_opened_it_is_neither_synced_nor_backed_up():
    key = hs.K_OPEN_BY
    assert key == "nerd_server_open_by"
    assert backup.left_out(key) and not backup.covered("main", key)
    assert key in sync.SETTINGS_DENY and not sync.syncable(key)
    # Told goes with it: a backup put back elsewhere never says the door
    # was answered there while the device that opened it is forgotten.
    told = hs.K_OPEN_TOLD
    assert backup.left_out(told) and not backup.covered("main", told)
    assert not sync.syncable(told)


def test_the_same_devices_in_another_order_name_nobody_in_the_window():
    from PyQt6.QtWidgets import QApplication

    from dopeiptv.ui.notices import hub_of
    w = _window_with_server([])
    w.settings.remove = lambda k: w.settings.pop(k, None)
    w._server_sources_now = lambda: None
    w.open_settings = lambda at_page="": None
    w.settings.update({hs.K_OPEN: hs.OPEN_DEVICES, hs.K_OPEN_HOSTS: "192.168.1.7 192.168.1.8",
                       hs.K_OPEN_BY: "Anna's iPad"})        # from a widening before
    hub = hub_of(w)

    def said():
        QApplication.processEvents()
        return [m.text for m in hub.messages() if m.key == "server_open_by"]
    w._server_do("save", {"changes": {hs.K_OPEN_HOSTS: "192.168.1.8 192.168.1.7"}})
    assert said() == [], "nothing let in: no device to name"
    w._server_do("save", {"changes": {hs.K_OPEN_HOSTS: "192.168.1.8"}})
    assert said() == [], "narrowed"
    w._server_do("save", {"changes": {hs.K_OPEN_HOSTS: "192.168.1.8 192.168.1.9",
                                      hs.K_OPEN_BY: "Bob's phone"}})
    texts = said()
    assert len(texts) == 1 and "Bob's phone" in texts[0] and "Anna" not in texts[0]


def test_the_door_changed_on_nerd_s_card_names_no_device_any_more(tmp_path):
    from PyQt6.QtCore import QSettings
    from PyQt6.QtGui import QPixmap
    from PyQt6.QtWidgets import QApplication, QDialog, QLineEdit

    from dopeiptv import i18n
    from dopeiptv.core import nerd
    from dopeiptv.ui import nerd_settings
    from dopeiptv.ui.settings_ui import SettingsPage, SettingsShell, page_icon
    app = QApplication.instance() or QApplication([])
    i18n.set_language("en")
    settings = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    for k, v in (("nerd_enabled", "true"), (hs.K_ON, "true"), (hs.K_OPEN, hs.OPEN_DEVICES),
                 (hs.K_OPEN_HOSTS, "192.168.1.7"), (hs.K_OPEN_BY, "Anna's iPad")):
        settings.setValue(k, v)

    def committed(edit=None):
        shell = SettingsShell("Search", "none")
        page = shell.add_page(SettingsPage("nerd", "Nerd", ""),
                              page_icon("nerd", lambda k, sz, c: QPixmap(sz, sz)))
        d = QDialog()
        try:
            commit = nerd_settings.build(page, settings, d)
            hosts = next(e for e in page.findChildren(QLineEdit)
                         if e.placeholderText() == "192.168.1.20, 192.168.1.21")
            if edit is not None:
                hosts.setText(edit)
            stored: dict = {}
            commit(lambda k, v: stored.__setitem__(k, v))
            return stored
        finally:
            nerd.install(None)
    assert hs.K_OPEN_BY not in committed(), "only looked at: the name stays"
    assert committed("192.168.1.7, 192.168.1.8")[hs.K_OPEN_BY] == "", "a device added here"
    assert committed("")[hs.K_OPEN_BY] == "", "every device taken out here"
    del app


# -- joining sync ------------------------------------------------------------------------------

@pytest.fixture
def joining(admin, monkeypatch, tmp_path):
    home, api, settings, saving, c, did = admin
    monkeypatch.setattr(offline, "on", lambda: False)
    monkeypatch.setattr(st, "_window_runs", lambda _api: False)
    api.sync_path = tmp_path / "sync-state.json"
    rounds = []

    def run_round(s, lock, state, raw, endpoint=None, stale_ok=False, join=False):
        rounds.append({"raw": raw, "stale_ok": stale_ok, "join": join,
                       "fresh": state.fresh, "joining": state.joining})
        s.setValue(sync.K_CODE, sync.format_code(raw))
        return None, None
    monkeypatch.setattr(server_sync, "run_round", run_round)
    return home, api, settings, c, rounds


def test_the_sync_code_joins_the_server_and_is_never_logged(joining, caplog):
    _home, api, settings, c, rounds = joining
    assert c.call("GET", "/api/v1/settings")[2]["sync"] == {"can_join": True, "on": False}
    with caplog.at_level("DEBUG"):
        status, _h, got = c.call("POST", "/api/v1/sync/join", {"code": CODE.lower()})
    assert status == 200 and got["joined"] is True, got
    assert rounds == [{"raw": bytes(range(32)), "stale_ok": False, "join": True,
                       "fresh": True, "joining": True}]
    for spelling in (CODE, CODE.lower(), CODE.replace("-", "")):
        assert spelling not in caplog.text
    sync_now = c.call("GET", "/api/v1/settings")[2]["sync"]
    assert sync_now == {"can_join": False, "on": True, "why": "sync_on"}
    status, _h, got = c.call("POST", "/api/v1/sync/join", {"code": CODE})
    assert status == 409 and got["error"]["code"] == "sync_on" and len(rounds) == 1


def test_only_the_long_code_is_taken_never_in_the_address(joining):
    _home, _api, _settings, c, rounds = joining
    status, _h, got = c.call("POST", "/api/v1/sync/join", {"code": "K7PQM-2XDH9"})
    assert status == 422 and got["error"]["code"] == "pair_code"
    for body in ({"code": "nope"}, {"code": 5}, {"code": CODE, "stale_ok": "yes"},
                 {"code": CODE, "more": 1}, {"code": "A" * 300}):
        status, _h, got = c.call("POST", "/api/v1/sync/join", body)
        assert status == 422 and got["error"]["code"] == "invalid", body
    assert c.call("POST", "/api/v1/sync/join", ["x"])[0] == 400, "no object: no body"
    status, _h, _g = c.call("POST", f"/api/v1/sync/join?code={CODE}")
    assert status == 422
    assert rounds == []


@pytest.mark.parametrize("why", ["window_host", "standby", "demo", "offline", "window_runs"])
def test_a_join_is_refused_where_the_server_is_not_the_one_to_sync(joining, monkeypatch, why):
    home, _api, _settings, c, rounds = joining
    if why == "window_host":
        monkeypatch.setattr(type(home.host), "kind", "window")
    elif why in ("standby", "demo"):
        setattr(home.host, why, True)
    elif why == "offline":
        monkeypatch.setattr(offline, "on", lambda: True)
    else:
        monkeypatch.setattr(st, "_window_runs", lambda _api: True)
    status, _h, got = c.call("POST", "/api/v1/sync/join", {"code": CODE})
    assert status == 409 and got["error"]["code"] == why
    assert c.call("GET", "/api/v1/settings")[2]["sync"] == {"can_join": False, "on": False,
                                                            "why": why}
    assert rounds == []


def test_two_joins_or_a_join_and_the_server_s_round_never_run_at_once(joining, monkeypatch):
    _home, api, settings, c, rounds = joining
    assert server_sync.ROUND.acquire(blocking=False)
    try:
        status, _h, got = c.call("POST", "/api/v1/sync/join", {"code": CODE})
        assert status == 409 and got["error"]["code"] == "busy" and rounds == []
    finally:
        server_sync.ROUND.release()
    # The server's own round, due while a join holds it, waits.
    syncer = server_sync.ServerSync(settings, threading.RLock())
    assert server_sync.ROUND.acquire(blocking=False)
    try:
        syncer._run(bytes(range(32)), sync.State(api.sync_path, "slot"))
        assert rounds == [] and syncer._next > syncer._clock()
    finally:
        server_sync.ROUND.release()


def test_a_join_that_fails_before_its_round_starts_lets_the_round_go(joining, monkeypatch):
    _home, _api, _settings, c, rounds = joining

    def breaks(*_a, **_k):
        raise RuntimeError("the state file cannot be made")
    monkeypatch.setattr(sync, "State", breaks)
    status, _h, _g = c.call("POST", "/api/v1/sync/join", {"code": CODE})
    assert status >= 500 and rounds == []
    held = server_sync.ROUND.locked()
    if held:
        server_sync.ROUND.release()             # the tests after this one never wait on it
    assert not held, "never held for good: every later join busy"


def test_sync_turned_on_while_a_join_waited_is_seen_under_the_round(joining, monkeypatch):
    _home, api, settings, c, rounds = joining
    # The server's own round joined between the join's first look and its
    # turn: what the round's lock holds now is the answer.
    monkeypatch.setattr(st, "join_refusal", lambda _api: "")
    settings.values[sync.K_CODE] = CODE
    status, _h, got = c.call("POST", "/api/v1/sync/join", {"code": CODE})
    assert status == 409 and got["error"]["code"] == "sync_on", got
    assert rounds == [] and not server_sync.ROUND.locked()


def test_the_real_join_round_behind_the_route_state_first_then_the_code(admin, monkeypatch,
                                                                        tmp_path, caplog):
    """The round itself (server_sync.run_round), only the network a
    stand-in for dopeiptv.org's /sync/ on 127.0.0.1: the state file written
    first, then the code and the categories - and nothing of the code in
    the log or in what the site was sent beyond what it needs."""
    import os
    import stat

    from PyQt6.QtCore import QSettings

    from tests.test_sync import PROVIDER, Computer, Site
    for var in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY",
                "all_proxy"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(sync, "ENDPOINT", "http://127.0.0.1:9/never/")
    monkeypatch.setattr(offline, "on", lambda: False)
    monkeypatch.setattr(st, "_window_runs", lambda _api: False)
    _home, api, fake, _saving, c, _did = admin
    site = Site()
    try:
        # Another computer of the household syncs already, with a playlist.
        raw = os.urandom(32)
        other = Computer(tmp_path, "a", sync.derive(raw)[0])
        other.playlists.add(dict(PROVIDER, id="p1"))
        other.round(sync.Remote.of(raw, site.url), sync.derive(raw)[1])
        state_path = tmp_path / "server-sync.json"
        order = []

        class Watched(QSettings):
            def setValue(self, key, value):  # noqa: N802
                if key in (sync.K_CODE, sync.K_CATS):
                    order.append((key, state_path.exists()))
                super().setValue(key, value)
        real = Watched(str(tmp_path / "server.ini"), QSettings.Format.IniFormat)
        for k, v in fake.values.items():
            real.setValue(k, v)
        order.clear()
        monkeypatch.setattr(api.store, "settings", real)
        api.sync_path, api.sync_endpoint = state_path, site.url
        code = sync.format_code(raw)
        with caplog.at_level("DEBUG"):
            status, _h, got = c.call("POST", "/api/v1/sync/join", {"code": code})
        assert status == 200 and got == {"joined": True, "sources": 1}, got
        assert stat.S_IMODE(state_path.stat().st_mode) == 0o600
        kept = sync.State.load(state_path, sync.derive(raw)[0])
        assert kept.version == 2 and not kept.fresh and kept.bound
        assert order[0] == (sync.K_CODE, True), "the state before the code"
        assert (sync.K_CATS, True) in order and sync.code_of(real) == raw
        assert "sources" in sync.chosen(real)
        assert not server_sync.ROUND.locked()
        spellings = (code, code.lower(), code.replace("-", ""), raw.hex())
        for spelling in spellings:
            assert spelling not in caplog.text, "never in the log"
            assert spelling not in json.dumps([site.calls, site.headers]), "never sent"
    finally:
        site.close()


def test_a_copy_saved_long_ago_is_asked_about_first(joining, monkeypatch):
    _home, _api, _settings, c, rounds = joining

    def stale(s, lock, state, raw, endpoint=None, stale_ok=False, join=False):
        rounds.append(stale_ok)
        if not stale_ok:
            raise sync.SyncError("stale", saved=int(time.time()) - 45 * 86400)
        s.setValue(sync.K_CODE, sync.format_code(raw))
    monkeypatch.setattr(server_sync, "run_round", stale)
    status, _h, got = c.call("POST", "/api/v1/sync/join", {"code": CODE})
    assert status == 409 and got["error"]["code"] == "sync_stale"
    assert 44 <= got["error"]["days"] <= 46
    status, _h, got = c.call("POST", "/api/v1/sync/join", {"code": CODE, "stale_ok": True})
    assert status == 200 and rounds == [False, True]


def test_a_failed_or_slow_join_says_so_and_frees_the_round(joining, monkeypatch):
    _home, _api, _settings, c, _rounds = joining

    def fails(*_a, **_k):
        raise sync.SyncError("net")
    monkeypatch.setattr(server_sync, "run_round", fails)
    status, _h, got = c.call("POST", "/api/v1/sync/join", {"code": CODE})
    assert status == 502 and got["error"]["code"] == "sync_failed"
    assert got["error"]["kind"] == "net" and not server_sync.ROUND.locked()
    gate = threading.Event()
    monkeypatch.setattr(server_sync, "run_round", lambda *_a, **_k: gate.wait(5))
    monkeypatch.setattr(st, "JOIN_S", 0.3)
    status, _h, got = c.call("POST", "/api/v1/sync/join", {"code": CODE})
    assert status == 504 and got["error"]["code"] == "sync_timeout"
    assert server_sync.ROUND.locked(), "the round goes on, holding its turn"
    gate.set()
    for _ in range(50):
        if not server_sync.ROUND.locked():
            break
        time.sleep(0.05)
    assert not server_sync.ROUND.locked()


# -- revocation --------------------------------------------------------------------------------

def test_a_revoked_device_s_stream_and_events_end_within_seconds(watching):  # noqa: F811
    from tests.test_server_api import _Conn
    _home, api, _host, _provider = watching
    tv, did = _pair(api, "record", name="TV")
    adm, _ = _pair(api, "admin", name="Admin")
    s = _open(api, tv, {"source": "p1", "stream": "1"})[2]
    c = Client(api)
    conn = _Conn(api.port, c.ctx, c.name)
    conn.request("GET", f"/api/v1/sessions/{s['session']}/stream.ts",
                 headers={"Authorization": f"Bearer {tv}"})
    r = conn.getresponse()
    assert r.status == 200 and r.read(188)
    ev = _Conn(api.port, c.ctx, c.name)
    ev.request("GET", "/api/v1/events", headers={"Authorization": f"Bearer {tv}"})
    er = ev.getresponse()
    assert er.status == 200
    assert Client(api, adm).call("DELETE", f"/api/v1/devices/{did}")[0] == 204
    t0 = time.monotonic()
    try:
        while r.read(188 * 50):
            assert time.monotonic() - t0 < 8, "the stream goes on"
    except OSError:
        pass
    assert time.monotonic() - t0 < 8
    try:
        while er.read1(4096):
            assert time.monotonic() - t0 < 8, "the events go on"
    except OSError:
        pass
    assert time.monotonic() - t0 < 8 and api.sessions.all() == []
    conn.close()
    ev.close()


def test_a_replaced_token_s_stream_and_events_end_within_seconds(watching):  # noqa: F811
    """The device asked for a new token (POST devices/self/token): what the
    old token opened ends within seconds, as a revoked device's does."""
    from tests.test_server_api import _Conn
    _home, api, _host, _provider = watching
    tv, _did = _pair(api, "record", name="TV")
    s = _open(api, tv, {"source": "p1", "stream": "1"})[2]
    c = Client(api)
    conn = _Conn(api.port, c.ctx, c.name)
    conn.request("GET", f"/api/v1/sessions/{s['session']}/stream.ts",
                 headers={"Authorization": f"Bearer {tv}"})
    r = conn.getresponse()
    assert r.status == 200 and r.read(188)
    ev = _Conn(api.port, c.ctx, c.name)
    ev.request("GET", "/api/v1/events", headers={"Authorization": f"Bearer {tv}"})
    er = ev.getresponse()
    assert er.status == 200
    status, _h, got = Client(api, tv).call("POST", "/api/v1/devices/self/token")
    assert status == 200 and got["token"] != tv
    t0 = time.monotonic()
    try:
        while r.read(188 * 50):
            assert time.monotonic() - t0 < 8, "the stream goes on"
    except OSError:
        pass
    try:
        while er.read1(4096):
            assert time.monotonic() - t0 < 8, "the events go on"
    except OSError:
        pass
    assert time.monotonic() - t0 < 8 and api.sessions.all() == []
    assert Client(api, tv).call("GET", "/api/v1/devices/self")[0] == 401, "the old token opens nothing"
    assert Client(api, got["token"]).call("GET", "/api/v1/devices/self")[0] == 200
    conn.close()
    ev.close()
