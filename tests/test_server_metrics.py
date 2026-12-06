"""The home server's /metrics (services/server_metrics.py, step 6 of
docs/design/server-api.md, section 11.3): off until turned on; a metrics
token alone opens it, from Authorization alone, on server mode's port and
on the API's; counts and opaque ids, never a title, a channel's or a
device's name or an address; the gate's checks and lock-out on 3675."""
from __future__ import annotations

import urllib.error
import urllib.request

import pytest

from dopeiptv.core import home_gate
from dopeiptv.core import server_devices as sd
from dopeiptv.services import server_metrics as sm
from tests.test_server_api import OPENER, Client, _Conn, _pair, served  # noqa: F401 - the fixture


def _plain(home, path="/metrics", headers=None, method="GET"):
    req = urllib.request.Request(f"http://127.0.0.1:{home.port}{path}", headers=headers or {},
                                 method=method)
    try:
        r = OPENER.open(req, timeout=10)
        return r.status, dict(r.headers), r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode()


def _api(api, token):
    """/metrics on the API's port: (status, headers, text)."""
    from dopeiptv.core import server_identity
    conn = _Conn(api.port, server_identity.client_context(api.identity.cert_pem),
                 server_identity.server_name(api.sid))
    try:
        conn.request("GET", "/metrics", headers={"Authorization": f"Bearer {token}"})
        r = conn.getresponse()
        return r.status, dict(r.getheaders()), r.read().decode()
    finally:
        conn.close()


def _token(api):
    made = api.new_credential("metrics", "Prometheus", by="a test")
    return made["token"], made["device"]["id"]


def test_metrics_are_off_until_turned_on(served):  # noqa: F811
    home, api, _host, _s = served
    token, _d = _token(api)
    assert _plain(home, headers={"Authorization": f"Bearer {token}"})[0] == 404
    status, _h, err = _api(api, token)
    assert status == 404 and '"not_found"' in err
    home.config.metrics = True
    assert _plain(home, headers={"Authorization": f"Bearer {token}"})[0] == 200
    assert _api(api, token)[0] == 200


def test_a_metrics_token_alone_opens_them_on_both_ports(served):  # noqa: F811
    home, api, _host, _s = served
    home.config.metrics = True
    token, _d = _token(api)
    assert sd.token_form(token)
    watch, _w = _pair(api, "watch")
    admin, _a = _pair(api, "admin", kind="desktop")
    status, h, _t = _plain(home)
    assert status == 401 and h["WWW-Authenticate"].startswith("Bearer")
    for other in (watch, admin):
        assert _plain(home, headers={"Authorization": f"Bearer {other}"})[0] == 403
        status, _h, err = _api(api, other)
        assert status == 403 and '"scope"' in err
    status, h, text = _plain(home, headers={"Authorization": f"Bearer {token}"})
    assert status == 200 and h["Content-Type"] == sm.CONTENT_TYPE
    assert h["Cache-Control"] == "no-store" and h["X-Content-Type-Options"] == "nosniff"
    for name in ("dopeiptv_tuners ", "dopeiptv_tuners_in_use 0", "dopeiptv_viewers 0",
                 'dopeiptv_source_limit{source="p1"}', 'dopeiptv_source_connections{source="p1"} 0',
                 "dopeiptv_devices_paired 2", "dopeiptv_metrics_tokens 1",
                 "dopeiptv_recordings_failed_total 0", "dopeiptv_build_info{version="):
        assert name in text, name
    assert "# TYPE dopeiptv_recordings_failed_total counter" in text
    c = Client(api, token)
    assert c.call("GET", "/api/v1/status")[0] == 403, "it opens nothing else"
    status, h, same = _api(api, token)
    assert status == 200 and h["Content-Type"] == sm.CONTENT_TYPE and "dopeiptv_tuners" in same
    assert _plain(home, f"/metrics?token={token}")[0] == 401, "never from a query"
    assert _plain(home, headers={"X-Dopeiptv-Token": token})[0] == 401
    assert _plain(home, headers={"Authorization": f"Bearer {token}"}, method="HEAD")[0] == 200


def test_they_name_no_title_channel_device_or_address(served, monkeypatch):  # noqa: F811
    home, api, host, _s = served
    home.config.metrics = True
    token, _d = _token(api)
    _pair(api, "watch", name="Living room TV")
    monkeypatch.setattr(home.restream, "status", lambda: {
        "in_use": 2, "tuners": 2, "channels": [
            {"source": "p1", "stream": "12", "name": "Channel One HD", "private": False,
             "state": "streaming", "viewers": [{"client": "192.168.1.31"}, {"client": "x"}]},
            {"source": "p1", "stream": "", "name": "", "private": True, "state": "streaming",
             "viewers": [{"client": "192.168.1.40"}]}]})

    class Rec:
        jobs = [{"id": "j1", "status": "recording", "title": "News at Nine"},
                {"id": "j2", "status": "failed", "title": "Film"},
                {"id": "j3", "status": "scheduled", "title": "Later"}]
    host.recorder = type("R", (), {"rec": Rec()})()
    text = _plain(home, headers={"Authorization": f"Bearer {token}"})[2]
    for secret in ("Channel One", "192.168.1", "Living room", "News at Nine", "Film", "Home",
                   "user", "pass", token):
        assert secret not in text, secret
    assert "dopeiptv_viewers 3" in text and 'dopeiptv_source_connections{source="p1"} 2' in text
    assert "dopeiptv_recordings_active 1" in text and "dopeiptv_recordings_scheduled 1" in text
    assert "dopeiptv_recordings_failed_total 1" in text
    Rec.jobs = [{"id": "j4", "status": "failed"}]
    text = _plain(home, headers={"Authorization": f"Bearer {token}"})[2]
    assert "dopeiptv_recordings_failed_total 2" in text, "a counter: it never goes down"


def test_a_revoked_token_opens_nothing(served):  # noqa: F811
    home, api, _host, _s = served
    home.config.metrics = True
    token, did = _token(api)
    admin, _a = _pair(api, "admin", kind="desktop")
    assert Client(api, admin).call("DELETE", f"/api/v1/devices/{did}")[0] == 204
    assert _plain(home, headers={"Authorization": f"Bearer {token}"})[0] == 401


def test_a_web_page_a_foreign_host_and_wrong_tokens_on_3675(served, monkeypatch):  # noqa: F811
    home, api, _host, _s = served
    home.config.metrics = True
    token, _d = _token(api)
    auth = {"Authorization": f"Bearer {token}"}
    assert _plain(home, headers={**auth, "Origin": "http://evil.example"})[0] == 403
    assert _plain(home, headers={**auth, "Sec-Fetch-Site": "cross-site"})[0] == 403
    assert _plain(home, headers={**auth, "Host": "evil.example.com"})[0] == 403
    assert _plain(home, headers=auth, method="POST")[0] == 405
    monkeypatch.setattr(home_gate, "this_computer", lambda _w: False)
    monkeypatch.setattr(sm.time, "sleep", lambda _s: None)
    for _ in range(10):
        assert _plain(home, headers={"Authorization": f"Bearer {sd.new_token()}"})[0] == 401
    assert _plain(home, headers=auth)[0] == 429, "the address is shut out, its right token too"


def test_without_the_api_there_are_no_tokens(served):  # noqa: F811
    home, api, _host, _s = served
    home.config.metrics = True
    home.api = None
    assert _plain(home, headers={"Authorization": f"Bearer {sd.new_token()}"})[0] == 503


def test_a_label_is_escaped_as_prometheus_reads_it():
    assert sm.label('a"b\\c\nd') == 'a\\"b\\\\c\\nd'
    assert sm.label("x\x00\x1by") == "xy"
    assert len(sm.label("x" * 500)) == sm.LABEL_MAX


def test_a_failed_job_is_counted_once():
    f = sm.Failed()
    jobs = [{"id": "a", "status": "failed"}, {"id": "a", "status": "failed"},
            {"id": "b", "status": "done"}, {"status": "failed"}, "x"]
    assert f.count(jobs) == 1 and f.count(jobs) == 1
    assert f.count([{"id": "c", "status": "failed"}]) == 2


def test_the_settings_page_turns_them_on():
    from dopeiptv.services import home_server as hs
    assert hs.changes_from_page({"metrics": True, "xtream": False}, []) == {
        hs.K_METRICS: "true", hs.K_XTREAM: "false"}
    for bad in ({"metrics": "yes"}, {"xtream": 1}):
        with pytest.raises(ValueError):
            hs.changes_from_page(bad, [])


def test_scrapes_share_a_small_budget_on_both_ports(served):  # noqa: F811
    home, api, _host, _s = served
    home.config.metrics = True
    token, _d = _token(api)
    auth = {"Authorization": f"Bearer {token}"}
    assert sm.rate_of(home) is sm.rate_of(home), "one budget for the server"
    home._metrics_rate = home_gate.RateLimiter(rate=0.001, burst=2)
    assert [_plain(home, headers=auth)[0] for _ in range(2)] == [200, 200]
    status, h, _t = _plain(home, headers=auth)
    assert status == 429 and h["Retry-After"] == "5"
    status, _h, err = _api(api, token)
    assert status == 429 and '"too_many"' in err, "the API's port draws on the same"
    status, _h, _t = _plain(home, headers={"Authorization": f"Bearer {sd.new_token()}"})
    assert status == 429, "over the budget before any token is looked at"
