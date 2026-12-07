"""The desktop running the home server it is paired with as admin
(core/server_admin.py): the server's answer read as outside data, only what
changed sent - a source by its id and whether it is served, never its
categories -, what opens the server to more said before it is sent, this
computer's own device never revoked, and the sync code in a join's body
alone, waited for longer than the server's own bound. The end of the file
drives it through the real link (TLS to the pin) against the real API."""
from __future__ import annotations

import ssl

import pytest

from dopeiptv.core import server_admin as sa
from dopeiptv.core import server_identity
from dopeiptv.core import server_link as sl
from dopeiptv.core import sync
from dopeiptv.services import home_server as hs
from dopeiptv.services import server_settings as st
from tests.test_fuzz_server_settings import SETTINGS
from tests.test_server_api import _pair, served  # noqa: F401 - the fixture
from tests.test_server_settings import Saving

PAIRED = sl.Paired("0" * 32, "Home", "192.168.1.20", 3676, b"\0" * 32, "d_" + "0" * 16,
                   ("admin",), False, token="dpt1_x")


def _now() -> sa.ServerSettings:
    return sa.read_settings(SETTINGS)


# -- reading -------------------------------------------------------------------------------------

def test_the_server_s_answer_is_read_row_by_row():
    now = _now()
    assert set(now.rows) == set(sa.KNOWN)
    assert now.value("tuners") == 0 and now.rows["tuners"].auto == 2
    assert now.rows["name"].read_only and not now.rows["port"].read_only
    assert [s.id for s in now.value("sources")] == ["a1b2c3d4", "b2c3d4e5"]
    assert now.value("vpn_networks") == ("192.168.77.0/24",)
    assert now.why == "window_runs" and not now.can_join
    assert [w.code for w in now.warnings] == ["open_devices", "open_home"]


@pytest.mark.parametrize("row", [
    {"key": "tuners", "group": "watching", "type": "integer", "value": 65},
    {"key": "tuners", "group": "watching", "type": "integer", "value": "3"},
    {"key": "tuners", "group": "watching", "type": "integer", "value": True},
    {"key": "tuners", "group": "watching", "type": "integer", "value": 5, "max": 4},
    {"key": "tuners", "group": "elsewhere", "type": "integer", "value": 1},
    {"key": "tuners", "group": "watching", "type": "boolean", "value": True},
    {"key": "open", "group": "outputs", "type": "choice", "value": "everyone"},
    {"key": "adult", "group": "watching", "type": "boolean", "value": "true"},
    {"key": "secret", "group": "system", "type": "text", "value": "x"},
])
def test_a_row_that_does_not_read_is_left_out_and_the_rest_kept(row):
    xtream = next(r for r in SETTINGS["settings"] if r["key"] == "xtream")
    got = sa.read_settings({"settings": [row, xtream]})
    assert row["key"] not in got.rows
    assert got.value("xtream") is True


def test_a_server_never_widens_the_app_s_own_bounds_and_its_words_are_plain():
    got = sa.read_settings({"settings": [
        {"key": "padding_after", "group": "recording", "type": "integer", "value": 9,
         "min": -5, "max": 10 ** 9},
        {"key": "name", "group": "system", "type": "text", "value": "<b>Basement</b>\x1b‮"},
        {"key": "open_hosts", "group": "outputs", "type": "addresses",
         "value": ["192.168.1.30", "not one", "192.168.1.30", "10.0.0.1"]}]})
    pad = got.rows["padding_after"]
    assert (pad.lo, pad.hi) == sa.LIMITS["padding_after"]
    assert "\x1b" not in got.value("name") and "‮" not in got.value("name")
    assert got.value("open_hosts") == ("192.168.1.30", "10.0.0.1")
    with pytest.raises(sl.LinkError):
        sa.read_settings(["settings"])


# -- what is sent --------------------------------------------------------------------------------

def test_only_what_changed_is_sent_and_never_a_read_only_one():
    now = _now()
    assert sa.changes(now, {"tuners": 0, "adult": False, "xtream": True}) == {}
    sent = sa.changes(now, {"tuners": 3, "adult": False, "name": "Mine", "api_port": 1,
                            "port": 5004, "padding_after": 10, "open_hosts": ["192.168.1.30"]})
    assert sent == {"tuners": 3, "padding_after": 10}


def test_a_source_is_sent_by_its_id_and_served_alone_so_its_categories_stay():
    sent = sa.changes(_now(), {"sources": {"a1b2c3d4": True, "b2c3d4e5": True,
                                           "gone0000": True}})
    assert sent == {"sources": [{"id": "b2c3d4e5", "served": True}]}
    assert "categories" not in sent["sources"][0]


@pytest.mark.parametrize("sent,wider", [
    ({"open": "home"}, ["open"]),
    ({"open_hosts": ["192.168.1.30", "192.168.1.31"]}, ["open"]),
    ({"open": "off"}, []),
    ({"open_hosts": []}, []),
    ({"adult": True}, ["adult"]),
    ({"open": "home", "adult": True}, ["open", "adult"]),
    ({"tuners": 4}, []),
    ({"metrics": True}, ["metrics"]),
    ({"xtream": True}, []),
    ({"open": "home", "adult": True, "metrics": True}, ["open", "adult", "metrics"]),
])
def test_what_opens_the_server_to_more_is_asked_about_first(sent, wider):
    assert sa.widens(_now(), sent) == wider


def test_the_xtream_output_and_metrics_turned_on_are_doors_asked_about_and_warned_back():
    off = {**SETTINGS, "settings": [{**r, "value": False} if r["key"] in ("xtream", "metrics")
                                    else r for r in SETTINGS["settings"]],
           "warnings": [{"code": "xtream", "message": "x"}, {"code": "metrics", "message": "m"},
                        {"code": "made_up", "message": "?"}]}
    now = sa.read_settings(off)
    assert sa.widens(now, {"xtream": True, "metrics": True}) == ["xtream", "metrics"]
    assert sa.widens(now, {"xtream": False, "metrics": False}) == []
    assert [w.code for w in now.warnings] == ["xtream", "metrics"], "an unknown code left out"
    assert sa.warning_words(now.warnings[0]) == ("hs_adm_xtream_on", {})
    assert sa.warning_words(now.warnings[1]) == ("hs_adm_metrics_on", {})
    from dopeiptv import i18n
    from dopeiptv.core import backup
    for door in sa.WIDER:
        for key in (f"hs_adm_{door}_q", f"hs_adm_{door}_q_title"):
            assert key in i18n._STRINGS, f"the window asks about {door} in words of its own"
    for key in (hs.K_XTREAM, hs.K_METRICS):
        assert key in backup._SERVER_DOORS, "the same doors a backup keeps apart"


def test_a_warning_is_said_in_server_mode_s_own_words():
    now = _now()
    assert sa.warning_words(now.warnings[0]) == ("srv_open_now_devices", {"hosts": "192.168.1.30"})
    assert sa.warning_words(now.warnings[1]) == ("srv_open_now_home", {"nets": "192.168.1.0/24"})
    assert sa.warning_words(sa.Warn("open_home"))[0] == "srv_open_home_warn"
    assert sa.warning_words(sa.Warn("adult"))[0] == "hs_adm_adult_on"


def test_a_refusal_s_code_and_why_a_join_failed():
    e = sl.LinkError(sl.CONFLICT, 409, error={"code": "busy"})
    assert sa.error_code(e) == "busy"
    assert sa.error_code(sl.LinkError(sl.CONFLICT, 409, error={"code": "made_up"})) == sl.CONFLICT
    e = sl.LinkError(sl.CONFLICT, 409, error={"code": "sync_stale", "days": 45})
    assert sa.stale_days(e) == 45
    assert sa.stale_days(sl.LinkError(sl.CONFLICT, 409, error={"days": "45"})) == 0
    assert sa.sync_kind(sl.LinkError(sl.BAD_ANSWER, 502, error={"kind": "net"})) == "net"
    assert sa.sync_kind(sl.LinkError(sl.BAD_ANSWER, 502, error={"kind": "<b>"})) == ""


def test_this_computer_s_own_device_is_never_revoked(monkeypatch):
    asked = []
    monkeypatch.setattr(sl, "request", lambda *a, **k: asked.append((a, k)))
    with pytest.raises(sl.LinkError) as e:
        sa.revoke(PAIRED, PAIRED.device)
    assert e.value.code == sl.SCOPE and not asked, "Forget is the way to leave"
    with pytest.raises(sl.LinkError):
        sa.revoke(PAIRED, "d_../../x")
    assert not asked
    sa.revoke(PAIRED, "d_7f3a9c2e1b4d5a60")
    (args, kw), = asked
    assert args[1:3] == ("DELETE", "/api/v1/devices/d_7f3a9c2e1b4d5a60")
    assert kw["expected"] == (204,)


def test_the_sync_code_goes_in_the_body_alone_and_the_wait_outlasts_the_server(monkeypatch):
    asked = []

    def request(paired, method, path, body=None, expected=(200,), timeout=sl.TIMEOUT,
                connect_timeout=None):
        asked.append((method, path, body, timeout, connect_timeout))
        return {"joined": True, "sources": 3}
    monkeypatch.setattr(sl, "request", request)
    raw = bytes(range(32))
    assert sa.join(PAIRED, raw) == 3
    method, path, body, timeout, connect = asked[0]
    assert connect == sl.CONNECT_TIMEOUT, "a server away is said in seconds, not in minutes"
    code = sync.format_code(raw)
    assert (method, path) == ("POST", "/api/v1/sync/join") and code not in path
    assert body == {"code": code}
    assert timeout == sa.JOIN_TIMEOUT > st.JOIN_S
    sa.join(PAIRED, raw, stale_ok=True)
    assert asked[1][2] == {"code": code, "stale_ok": True}


# -- through the real link -----------------------------------------------------------------------

@pytest.fixture
def linked(served):  # noqa: F811
    home, api, _host, settings = served
    saving = Saving(home, settings)
    home.refresh(hs.read_config(settings))
    token, did = _pair(api, "admin", name="MacBook", kind="desktop")
    pin = server_identity.pin_of(ssl.PEM_cert_to_DER_cert(api.identity.cert_pem))
    paired = sl.Paired(api.sid, api.name, "127.0.0.1", api.port, pin, did, ("admin",), False,
                       token=token)
    return home, api, settings, saving, paired


def test_the_desktop_reads_and_changes_the_server_s_settings(linked):
    _home, _api, settings, saving, paired = linked
    now = sa.get(paired)
    assert {"tuners", "sources", "open", "port", "name"} <= set(now.rows)
    sent = sa.changes(now, {"tuners": 2, "padding_before": 3, "port": now.value("port")})
    assert sent == {"tuners": 2, "padding_before": 3}
    after = sa.save(paired, sent)
    assert after.value("tuners") == 2 and after.value("padding_before") == 3
    assert settings.values[hs.K_TUNERS] == "2"
    assert saving.calls and hs.K_PORT not in saving.calls[-1], "only what changed is stored"


def test_the_desktop_revokes_another_device_never_its_own(linked):
    _home, api, _settings, _saving, paired = linked
    _token, tv = _pair(api, "watch", name="TV")
    sa.revoke(paired, tv)
    assert tv not in {d.id for d in api.store.devices()}
    with pytest.raises(sl.LinkError) as e:
        sa.revoke(paired, paired.device)
    assert e.value.code == sl.SCOPE
    assert paired.device in {d.id for d in api.store.devices()}


def test_a_join_refused_comes_back_with_its_own_code(linked, monkeypatch):
    _home, api, _settings, _saving, paired = linked
    monkeypatch.setattr(st, "join_refusal", lambda _api: "window_runs")
    with pytest.raises(sl.LinkError) as e:
        sa.join(paired, bytes(range(32)))
    assert e.value.status == 409 and sa.error_code(e.value) == "window_runs"


def test_one_pairing_code_at_a_time_a_new_one_voids_the_one_before(linked):
    """Section 7.1: whoever makes it - the page, a paired admin, dopeiptvctl
    pair new - all go through the API's one pairing."""
    from dopeiptv.core import server_pair as sp
    from tests.test_server_api import Client
    _home, api, _settings, _saving, _paired = linked
    first = api.new_pairing(("watch",), False, by="the page")
    second = api.new_pairing(("watch",), False, by="dopeiptvctl")
    c = Client(api)
    c.call("GET", "/api/v1/info")
    body, _k, _n = sp.device_request(first.code, bytes.fromhex(api.sid), c.last_pin,
                                     {"name": "TV", "kind": "apple-tv"}, rounds=1000)
    status, _h, _a = c.call("POST", "/api/v1/pair", body)
    assert status != 201, "the first code is gone"
    body, _k, _n = sp.device_request(second.code, bytes.fromhex(api.sid), c.last_pin,
                                     {"name": "TV", "kind": "apple-tv"}, rounds=1000)
    assert c.call("POST", "/api/v1/pair", body)[0] == 201
