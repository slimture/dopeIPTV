"""Unit tests for the stream-failure diagnosis.

Pure logic (account heuristics + URL probe) with the network stubbed, so it
turns an opaque "loading failed" into a specific human reason.
"""
import time

import pytest

from dopeiptv import i18n
from dopeiptv.i18n import tr
from dopeiptv.providers import diagnostics as diag


@pytest.fixture(autouse=True)
def english():
    i18n.set_language("en")
    yield


class _Client:
    def __init__(self, user_info):
        self._info = user_info

    def account_info(self):
        return {"user_info": self._info}


def test_expired_account_reported():
    past = str(int(time.time()) - 86400)
    r = diag._account_reason(_Client({"status": "Active", "exp_date": past}))
    assert r and "expired" in r.lower()


def test_status_not_active_reported():
    r = diag._account_reason(_Client({"status": "Disabled"}))
    assert r and "disabled" in r.lower()


def test_connection_limit_reported():
    r = diag._account_reason(
        _Client({"status": "Active", "active_cons": "1", "max_connections": "1"}))
    assert r and "1/1" in r


def test_healthy_account_gives_no_reason():
    future = str(int(time.time()) + 86400)
    r = diag._account_reason(
        _Client({"status": "Active", "exp_date": future,
                 "active_cons": "0", "max_connections": "2"}))
    assert r is None


def test_no_client_or_no_account_info():
    assert diag._account_reason(None) is None
    assert diag._account_reason(object()) is None


def _fake_get(status=None, exc=None):
    class _Resp:
        status_code = status

        def close(self):
            pass

    def _get(*a, **k):
        if exc is not None:
            raise exc
        return _Resp()
    return _get


def test_probe_forbidden(monkeypatch):
    monkeypatch.setattr(diag.requests, "get", _fake_get(status=403))
    assert "403" in diag._probe_url("http://x/live/1.ts")


def test_probe_not_found(monkeypatch):
    monkeypatch.setattr(diag.requests, "get", _fake_get(status=404))
    assert "404" in diag._probe_url("http://x/live/1.ts")


def test_probe_blocked_458(monkeypatch):
    monkeypatch.setattr(diag.requests, "get", _fake_get(status=458))
    msg = diag._probe_url("http://x/live/1.ts")
    assert "458" in msg and "block" in msg.lower()


def test_probe_ok_but_unplayable(monkeypatch):
    monkeypatch.setattr(diag.requests, "get", _fake_get(status=200))
    assert "format" in diag._probe_url("http://x/live/1.ts").lower()


def test_probe_timeout(monkeypatch):
    monkeypatch.setattr(diag.requests, "get",
                        _fake_get(exc=diag.requests.Timeout()))
    assert "timeout" in diag._probe_url("http://x/live/1.ts").lower()


def test_probe_unreachable(monkeypatch):
    monkeypatch.setattr(diag.requests, "get",
                        _fake_get(exc=diag.requests.ConnectionError()))
    assert diag._probe_url("http://x/live/1.ts")


def test_reason_for_code_and_definitive():
    assert "407" not in diag.reason_for_code(407)   # phrased as "not started"
    assert "started" in diag.reason_for_code(407).lower()
    assert "403" in diag.reason_for_code(403)
    assert 407 in diag.DEFINITIVE_CODES and 403 in diag.DEFINITIVE_CODES
    assert 200 not in diag.DEFINITIVE_CODES


def test_a_provider_s_own_no_is_told_from_a_server_in_trouble():
    # 512, 458 and the like are codes HTTP does not name: a panel turning
    # the app, a VPN or a network away. A CDN's 52x is the server behind it
    # down, and every code HTTP names keeps its own meaning.
    for code in (418, 456, 458, 461, 499, 509, 512, 513, 551, 599):
        assert diag.turned_away(code), code
        assert diag.reason_for_code(code) == tr("diag_blocked", code=code)
    for code in (200, 302, 400, 401, 403, 404, 407, 429, 451, 500, 502, 503,
                 504, 511, 520, 521, 522, 524, 526, 530, 600, 399, -1):
        assert not diag.turned_away(code), code
    for odd in (None, "512", 512.0, True):
        assert not diag.turned_away(odd)
    assert diag.reason_for_code(500) == tr("diag_http_error", code=500)


def test_a_provider_s_own_no_ends_the_reconnect_at_once():
    # 455 and its like: asked again, a provider that blocks the account only
    # holds the block longer - the reconnect stops and says why.
    for code in (455, 456, 458, 512, 401, 403, 404, 407):
        assert diag.definitive(code), code
    for code in (200, 429, 500, 502, 503, 504, 520, 522, None, "455"):
        assert not diag.definitive(code), code


def test_the_connect_step_says_a_provider_s_own_no_in_plain_words():
    from dopeiptv.providers.connect_check import reason

    def said(code):
        r = diag.requests.Response()
        r.status_code = code
        return reason(diag.requests.exceptions.HTTPError(response=r), "xtream")
    for code in (512, 458):
        assert said(code) == tr("onb_err_turned_away", code=code)
        assert "try again later" not in said(code)
    assert said(500) == tr("onb_err_http", code=500)
    assert said(522) == tr("onb_err_http", code=522)
    assert said(403) == tr("onb_err_refused", code=403)
    assert said(404) == tr("onb_err_404")


def test_stream_status_returns_code(monkeypatch):
    monkeypatch.setattr(diag.requests, "get", _fake_get(status=407))
    assert diag.stream_status("http://x/live/1.ts") == 407
    monkeypatch.setattr(diag.requests, "get",
                        _fake_get(exc=diag.requests.ConnectionError()))
    assert diag.stream_status("http://x/live/1.ts") is None


def test_account_reason_wins_over_probe(monkeypatch):
    # A definitive account problem should short-circuit before any URL probe.
    called = {"n": 0}

    def _get(*a, **k):
        called["n"] += 1
        raise AssertionError("probe should not run")
    monkeypatch.setattr(diag.requests, "get", _get)
    r = diag.diagnose_stream(
        "http://x/live/1.ts",
        _Client({"status": "Active", "active_cons": "2", "max_connections": "2"}))
    assert "2/2" in r
    assert called["n"] == 0
