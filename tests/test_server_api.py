"""The home server's API (services/server_api.py): TLS only on its own port,
the gate of section 8.2 in its order, pairing by a code end to end, tokens
only in Authorization, scopes, revocation, what is served - the tuner's
lineup, less for a kids device -, the status as decision 4 has it, the
limits on what a request may be, dopeiptvctl's credential, and the server's
page's Pair a device shown only on this computer."""
from __future__ import annotations

import base64
import dataclasses
import http.client
import json
import os
import re
import socket
import stat
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

import pytest

from dopeiptv.core import hdhr, home_gate, server_identity, standby
from dopeiptv.core import server_devices as sd
from dopeiptv.core import server_pair as sp
from dopeiptv.core.dvr_pool import DvrPool
from dopeiptv.services import home_server as hs
from dopeiptv.services import server_api as sa

SID = "3f9c0b5e8d2a41c7b6e0f1a2d3c4b5a6"
TOKEN = "tok-" + "x" * 20
#: The household's profiles: a grown-up's and a kids profile.
KIDS_ID = "k1d5a0b1"
PROFILES = [{"id": "me", "name": "Me"}, {"id": KIDS_ID, "name": "Lisa", "kids": True}]
ADMIN = "adm-" + "y" * 20
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class FakeSettings:
    def __init__(self):
        self.values = {}

    def value(self, key, default=None):
        return self.values.get(key, default)

    def setValue(self, key, value):  # noqa: N802
        self.values[key] = value

    def remove(self, key):
        self.values.pop(key, None)

    def sync(self):
        pass


class FakeClient:
    max_connections = 2

    def live_categories(self):
        return [{"category_id": "1", "category_name": "News"},
                {"category_id": "2", "category_name": "Hidden"},
                {"category_id": "3", "category_name": "XXX Adult"},
                {"category_id": "4", "category_name": "Locked"}]

    def live_streams(self, _cat=None):
        return [{"stream_id": 1, "name": "One", "category_id": "1", "num": 5,
                 "epg_channel_id": "one.tv", "stream_icon": "http://logos.example/1.png",
                 "tv_archive": 1},
                {"stream_id": 2, "name": "Two", "category_id": "1", "num": 6},
                {"stream_id": 3, "name": "Three", "category_id": "1"},
                {"stream_id": 4, "name": "Secret", "category_id": "2", "num": 9},
                {"stream_id": 5, "name": "Night", "category_id": "3", "num": 10},
                {"stream_id": 6, "name": "Kid lock", "category_id": "4", "num": 11},
                {"stream_id": 7, "name": "Marked", "category_id": "1", "num": 12, "is_adult": "1"},
                {"stream_id": 8, "name": "By hand", "category_id": "1", "num": 13},
                {"stream_id": 9, "name": "Loose", "num": 14}]

    def live_url(self, sid, fmt="ts"):
        return f"http://provider.invalid/live/{sid}.ts"


class Host:
    kind = "headless"

    def __init__(self, pool):
        self._pool = pool
        self.recs = None

    def sources(self):
        return [{"id": "p1", "name": "Home\x1b[31m", "kind": "xtream",
                 "server": "http://user:pass@x.invalid", "username": "user", "password": "pass"}]

    def filters(self, pid):
        return {"2", "4"}, {"8"}, {"3": 1}

    def app_use(self, pid):
        return 0, []

    def app_session(self, pid, sid):
        return None

    def pool(self):
        return self._pool

    def save(self, changes):
        return hs.Config(port=0, token=TOKEN, admin=ADMIN, device_id="1234567F")

    def page(self):
        from dopeiptv.core import server_page
        return server_page.render({"bg": "#101010"}, {"bg": "#ffffff"}, {})

    def recordings(self):
        return self.recs


@pytest.fixture
def served(tmp_path):
    pool = DvrPool(tmp_path / "dvr", 60.0, 10 ** 9, min_free=0)
    host = Host(pool)
    cfg = hs.Config(port=0, token=TOKEN, admin=ADMIN, device_id=hdhr.new_device_id())
    home = hs.HomeServer(host, cfg, bind="127.0.0.1", discovery_port=0,
                         make_client=lambda _pl: FakeClient(),
                         guide_path=lambda pid: str(tmp_path / f"epg_{pid}.xml"))
    home.start()
    settings = FakeSettings()
    settings.values["profiles_list"] = json.dumps(PROFILES)
    store = sd.DeviceStore(settings)
    api = sa.ApiServer(home, store, SID, str(tmp_path / "server-tls"), port=0, bind="127.0.0.1",
                       rounds=1000)
    api.start()
    home.api = api
    yield home, api, host, settings
    home.stop()
    pool.close_all(wait=2.0)


class _Conn(http.client.HTTPSConnection):
    def __init__(self, port, ctx, name):
        super().__init__("127.0.0.1", port, timeout=10, context=ctx)
        self._name = name

    def connect(self):
        sock = socket.create_connection((self.host, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self._name)


class Client:
    def __init__(self, api, token=None):
        self.api, self.token = api, token
        self.ctx = server_identity.client_context(api.identity.cert_pem)
        self.name = server_identity.server_name(api.sid)
        self.last_pin = b""

    def call(self, method, path, body=None, token=None, headers=None, raw=None):
        conn = _Conn(self.api.port, self.ctx, self.name)
        try:
            h = dict(headers or {})
            tok = token if token is not None else self.token
            if tok:
                h["Authorization"] = f"Bearer {tok}"
            data = raw
            if body is not None:
                data = json.dumps(body).encode()
                h.setdefault("Content-Type", "application/json")
            conn.request(method, path, body=data, headers=h)
            self.last_pin = server_identity.pin_of(conn.sock.getpeercert(binary_form=True))
            r = conn.getresponse()
            text = r.read()
            got = json.loads(text) if text else None
            return r.status, dict(r.getheaders()), got
        finally:
            conn.close()


def _pair(api, scope="watch", kids=False, name="TV", kind="apple-tv", profile=""):
    offer = api.new_pairing(scope if isinstance(scope, tuple) else (scope,), kids, by="a test",
                            profile=profile or (KIDS_ID if kids else ""))
    c = Client(api)
    c.call("GET", "/api/v1/info")
    body, k_server, n_d = sp.device_request(offer.code, bytes.fromhex(api.sid), c.last_pin,
                                            {"name": name, "kind": kind}, rounds=1000)
    status, _h, answer = c.call("POST", "/api/v1/pair", body)
    assert status == 201, answer
    assert sp.answer_ok(k_server, c.last_pin, bytes.fromhex(api.sid), n_d, answer)
    me = c.call("GET", "/api/v1/info", token=answer["token"])[2]["device"]
    assert answer["scopes"] == me["scopes"], "the same words at pairing and after"
    return answer["token"], answer["device_id"]


# -- TLS only ------------------------------------------------------------------------------

def test_the_api_speaks_tls_alone_and_info_needs_no_token(served):
    _home, api, _host, _s = served
    with socket.create_connection(("127.0.0.1", api.port), timeout=5) as s:
        s.sendall(b"GET /api/v1/info HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        s.settimeout(5)
        try:
            got = s.recv(100)
        except (ConnectionResetError, TimeoutError):
            got = b""
        assert not got.startswith(b"HTTP/"), "no plain http answer"
    status, h, info = Client(api).call("GET", "/api/v1/info")
    assert status == 200
    assert info == {"server": {"id": SID, "name": api.name}, "api": ["v1"],
                    "pairing": {"code": True, "request": False}}
    for k, v in (("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                 ("Referrer-Policy", "no-referrer"), ("X-Frame-Options", "DENY"),
                 ("X-dopeIPTV-Server", "headless")):
        assert h.get(k) == v, k
    assert "ETag" in h


def test_a_handshake_that_never_comes_is_let_go(served, monkeypatch):
    _home, api, _host, _s = served
    monkeypatch.setattr(sa, "HANDSHAKE_S", 0.3)
    with socket.create_connection(("127.0.0.1", api.port), timeout=5) as s:
        t0 = time.monotonic()
        s.settimeout(5)
        assert s.recv(10) == b""
        assert time.monotonic() - t0 < 3
    assert Client(api).call("GET", "/api/v1/info")[0] == 200


def test_an_address_outside_the_home_is_closed_without_a_word(served):
    _home, api, _host, _s = served

    class Sock:
        def getsockname(self):
            return ("192.168.1.20", 3676)
    assert not api._httpd.verify_request(Sock(), ("8.8.8.8", 4000))
    assert not api._httpd.verify_request(Sock(), ("2001:db8::1", 4000))
    assert api._httpd.verify_request(Sock(), ("192.168.1.31", 4000))
    api._httpd._conn_done(("192.168.1.31", 4000))


# -- pairing ----------------------------------------------------------------------------------

def test_compare_live_accounts_only_returns_matching_source_ids(served):
    from dopeiptv.core.connections import account_tag
    _, api, host, settings = served
    token, _ = _pair(api, "watch")
    other, _ = _pair(api, "watch")
    path = "/api/v1/sources/match"
    client = Client(api, token)
    pl = host.sources()[0]
    same = dict(pl, id="different", server="http://X.invalid:80/", password="rotated")
    tag = account_tag(same, token)
    assert tag and tag == account_tag(pl, token) and tag != account_tag(pl, other)
    assert client.call("POST", path, {"account": tag})[2] == {"known": ["p1"], "matches": ["p1"]}
    for different in (dict(pl, username="other"), dict(pl, server="http://other.invalid")):
        body = {"account": account_tag(different, token)}
        assert client.call("POST", path, body)[2] == {"known": ["p1"], "matches": []}
    assert Client(api, other).call("POST", path, {"account": tag})[2]["matches"] == []
    assert Client(api).call("POST", path, {"account": tag})[0] == 401
    assert client.call("POST", path, {"account": ""})[0] == 422
    assert tag not in json.dumps(settings.values)


def test_a_device_pairs_by_the_code_and_its_token_opens_the_api(served):
    _home, api, _host, settings = served
    token, did = _pair(api, "watch", name="Living room‮ TV")
    assert token not in json.dumps(settings.values) and sd.token_hash(token) in json.dumps(settings.values)
    c = Client(api, token)
    status, _h, me = c.call("GET", "/api/v1/devices/self")
    assert status == 200 and me["id"] == did and me["name"] == "Living room TV"
    assert "token_sha256" not in me and me["scopes"] == ["watch"]
    status, _h, info = c.call("GET", "/api/v1/info")
    assert info["device"]["id"] == did and info["server"]["kind"] == "headless"
    assert info["server"]["version"] and info["capabilities"]
    assert api.pairing.live() is None, "the code is spent"


def test_no_code_wrong_proofs_and_the_code_s_end(served):
    _home, api, _host, _s = served
    c = Client(api)
    c.call("GET", "/api/v1/info")
    body, _k, _n = sp.device_request("22222-22222", bytes.fromhex(SID), c.last_pin,
                                     {"name": "x"}, rounds=1000)
    status, _h, err = c.call("POST", "/api/v1/pair", body)
    assert status == 410 and err["error"]["code"] == "pairing_expired"
    offer = api.new_pairing(("admin",), False, by="a test")
    wrong = "33333-33333" if offer.code != "33333-33333" else "44444-44444"
    for _ in range(sp.WRONG_MAX):
        body, _k, _n = sp.device_request(wrong, bytes.fromhex(SID), c.last_pin, {"name": "x"},
                                         rounds=1000)
        status, _h, err = c.call("POST", "/api/v1/pair", body)
        assert status == 401 and err["error"]["code"] == "pair_refused"
    body, _k, _n = sp.device_request(offer.code, bytes.fromhex(SID), c.last_pin, {"name": "x"},
                                     rounds=1000)
    assert c.call("POST", "/api/v1/pair", body)[0] == 410, "three wrong proofs ended it"
    for bad in ({}, {"nonce": "x"}, [1]):
        assert c.call("POST", "/api/v1/pair", bad)[0] == 400


def test_a_proof_over_another_key_is_refused(served):
    _home, api, _host, _s = served
    offer = api.new_pairing(("watch",), False, by="a test")
    c = Client(api)
    body, _k, _n = sp.device_request(offer.code, bytes.fromhex(SID), b"\x01" * 32, {"name": "x"},
                                     rounds=1000)
    assert c.call("POST", "/api/v1/pair", body)[0] == 401
    assert api.pairing.live() is not None


# -- tokens and scopes -------------------------------------------------------------------------

def test_a_token_is_taken_only_from_authorization(served):
    _home, api, _host, _s = served
    token, _did = _pair(api)
    c = Client(api)
    for headers, path in (({}, f"/api/v1/status?token={token}"),
                          ({"Cookie": f"token={token}"}, "/api/v1/status"),
                          ({"X-Dopeiptv-Token": token}, "/api/v1/status")):
        status, h, err = c.call("GET", path, headers=headers)
        assert status == 401 and err["error"]["code"] == "unauthorized"
        assert h["WWW-Authenticate"].startswith("Bearer")
    assert c.call("GET", "/api/v1/status", token=token)[0] == 200
    status, h, _e = c.call("GET", "/api/v1/status", token=sd.new_token())
    assert status == 401 and "invalid_token" in h["WWW-Authenticate"]


def test_scopes_on_every_endpoint(served):
    _home, api, _host, _s = served
    watch, _w = _pair(api, "watch")
    admin, _a = _pair(api, "admin", kind="desktop")
    w, a = Client(api, watch), Client(api, admin)
    for path in ("/api/v1/status", "/api/v1/sources", "/api/v1/channels",
                 "/api/v1/categories?source=p1", "/api/v1/devices/self"):
        assert w.call("GET", path)[0] == 200, path
    status, _h, err = w.call("GET", "/api/v1/devices")
    assert status == 403 and err["error"]["code"] == "scope"
    assert w.call("POST", "/api/v1/pairings", {"scopes": ["watch"]})[0] == 403
    status, _h, made = a.call("POST", "/api/v1/pairings", {"scopes": ["record"], "kids": False})
    assert status == 201 and len(made["code"]) == 11 and made["scopes"] == ["record"]
    assert made["expires"] > time.time() + 500
    assert a.call("DELETE", "/api/v1/pairings")[0] == 204 and api.pairing.live() is None
    for bad in ({"scopes": ["metrics"]}, {"scopes": "admin"}, {"scopes": ["watch"], "kids": 1},
                {"scopes": ["watch", "admin"]}):
        status, _h, err = a.call("POST", "/api/v1/pairings", bad)
        assert status == 422 and err["error"]["field"] in ("scopes", "kids"), bad
    status, _h, devs = a.call("GET", "/api/v1/devices")
    assert status == 200 and devs["total"] == 2 and devs["next"] is None
    assert all("token_sha256" not in d for d in devs["items"])


def test_revocation_and_a_new_token(served):
    _home, api, _host, _s = served
    t1, d1 = _pair(api, "watch")
    t2, d2 = _pair(api, "watch")
    admin, _a = _pair(api, "admin")
    w1 = Client(api, t1)
    assert w1.call("DELETE", f"/api/v1/devices/{d2}")[0] == 403, "not another's"
    status, _h, got = w1.call("POST", "/api/v1/devices/self/token")
    assert status == 200 and sd.token_form(got["token"])
    assert w1.call("GET", "/api/v1/status")[0] == 401, "the old token stops at once"
    new = Client(api, got["token"])
    assert new.call("GET", "/api/v1/status")[0] == 200
    assert new.call("DELETE", f"/api/v1/devices/{d1}")[0] == 204, "a device may leave itself"
    assert new.call("GET", "/api/v1/status")[0] == 401
    a = Client(api, admin)
    assert a.call("DELETE", f"/api/v1/devices/{d2}")[0] == 204
    assert Client(api, t2).call("GET", "/api/v1/status")[0] == 401
    assert a.call("DELETE", f"/api/v1/devices/{d2}")[0] == 404


def test_a_device_s_own_budget(served):
    _home, api, _host, _s = served
    token, _d = _pair(api)
    api.devices_rate = home_gate.RateLimiter(rate=0.001, burst=2)
    c = Client(api, token)
    assert [c.call("GET", "/api/v1/devices/self")[0] for _ in range(3)] == [200, 200, 429]


def test_wrong_tokens_shut_an_address_out_but_never_this_computer(served, monkeypatch):
    home, api, _host, _s = served
    c = Client(api)
    for _ in range(12):
        assert c.call("GET", "/api/v1/status", token=sd.new_token())[0] == 401
    assert c.call("GET", "/api/v1/info")[0] == 200, "this computer is never shut out"
    monkeypatch.setattr(home_gate, "this_computer", lambda _w: False)
    api.limiter = home_gate.RateLimiter(total_rate=60, total_burst=360)
    monkeypatch.setattr(sa.time, "sleep", lambda _s: None)
    for _ in range(10):
        c.call("GET", "/api/v1/status", token=sd.new_token())
    status, h, err = c.call("GET", "/api/v1/info")
    assert status == 429 and err["error"]["code"] == "too_many" and h["Retry-After"] == "60"


# -- the gate's order ------------------------------------------------------------------------

def test_a_request_that_says_it_was_forwarded_is_refused(served):
    _home, api, _host, _s = served
    c = Client(api)
    for h in ({"Forwarded": "for=8.8.8.8"}, {"X-Forwarded-For": "8.8.8.8"},
              {"X-Real-IP": "8.8.8.8"}, {"Via": "1.1 proxy"}, {"X-Forwarded-Proto": "https"}):
        status, _h, err = c.call("GET", "/api/v1/info", headers=h)
        assert status == 403 and err["error"]["code"] == "proxied", h


def test_a_foreign_host_and_a_web_page_are_refused(served):
    _home, api, _host, _s = served
    c = Client(api)
    status, _h, err = c.call("GET", "/api/v1/info", headers={"Host": "evil.example.com"})
    assert status == 421 and err["error"]["code"] == "misdirected"
    for host in ("192.168.1.20:3676", "nas.local", "[::1]:3676"):
        assert c.call("GET", "/api/v1/info", headers={"Host": host})[0] == 200, host
    for h in ({"Origin": "https://192.168.1.20:3676"}, {"Origin": "http://evil.example"},
              {"Sec-Fetch-Site": "cross-site"}):
        status, _h, err = c.call("GET", "/api/v1/info", headers=h)
        assert status == 403 and err["error"]["code"] == "cross_site", h


def test_what_a_request_may_be(served):
    _home, api, _host, _s = served
    token, _d = _pair(api, "admin")
    c = Client(api, token)
    status, _h, err = c.call("POST", "/api/v1/pairings", raw=b"x" * (sa.MAX_BODY + 1),
                             headers={"Content-Type": "application/json"})
    assert status == 413 and err["error"]["code"] == "too_large"
    status, _h, err = c.call("POST", "/api/v1/pairings", raw=b'{"scopes":["watch"]}',
                             headers={"Content-Type": "text/plain"})
    assert status == 415 and err["error"]["code"] == "media_type"
    for raw in (b"[1]", b"{", b"[" * 400 + b"]" * 400, b'"x"', b"\xff\xfe"):
        status, _h, err = c.call("POST", "/api/v1/pairings", raw=raw,
                                 headers={"Content-Type": "application/json"})
        assert status == 400, raw[:20]
    status, _h, _e = c.call("GET", "/api/v1/status", headers={"X-Big": "x" * (sa.HEADERS_MAX + 1)})
    assert status == 431
    status, _h, _e = c.call("GET", "/api/v1/channels?" + "&".join(f"a{i}=1" for i in range(40)))
    assert status == 400
    assert c.call("HEAD", "/api/v1/status")[0] == 405
    assert c.call("PUT", "/api/v1/status")[0] == 405
    assert c.call("GET", "/api/v1/nothing")[0] == 404
    assert c.call("GET", "/other")[0] == 404


def test_an_address_that_does_not_read_is_a_400_and_no_line_in_the_log(served, caplog):
    """urlsplit raises for an unclosed bracket: without a token, any device
    could have the server answer 500 and write a warning for each try."""
    _home, api, _host, _s = served
    ctx = server_identity.client_context(api.identity.cert_pem)
    name = server_identity.server_name(api.sid)
    with caplog.at_level("DEBUG"):
        for target in (b"http://[::1/api/v1/info", b"//[/api/v1/info?x=1", b"https://[v1.x]/"):
            with ctx.wrap_socket(socket.create_connection(("127.0.0.1", api.port), 10),
                                 server_hostname=name) as s:
                s.sendall(b"GET " + target + b" HTTP/1.1\r\nConnection: close\r\n\r\n")
                answer = b""
                while chunk := s.recv(65536):
                    answer += chunk
            assert answer.split(b"\r\n", 1)[0].split()[1] in (b"400", b"404"), answer[:80]
    assert not [r for r in caplog.records if "request failed" in r.getMessage()]


def test_a_kept_alive_connection_serves_several_requests(served):
    _home, api, _host, _s = served
    token, _d = _pair(api)
    client = Client(api, token)
    conn = _Conn(api.port, client.ctx, client.name)
    try:
        for _ in range(3):
            conn.request("GET", "/api/v1/devices/self", headers={"Authorization": f"Bearer {token}"})
            r = conn.getresponse()
            assert r.status == 200 and json.loads(r.read())["kind"] == "apple-tv"
    finally:
        conn.close()


# -- what is served --------------------------------------------------------------------------

def test_channels_are_the_tuner_s_lineup_paged(served):
    home, api, _host, _s = served
    token, _d = _pair(api)
    c = Client(api, token)
    status, h, page = c.call("GET", "/api/v1/channels")
    assert status == 200
    names = [ch["name"] for ch in page["items"]]
    assert names == [ch.name for ch in home.lineup()]
    assert set(names) == {"One", "Two", "Three", "Loose"}, "hidden, locked, adult, by hand: out"
    one = next(ch for ch in page["items"] if ch["name"] == "One")
    logo = one.pop("logo")
    assert one == {"source": "p1", "stream": "1", "number": "5", "name": "One", "category": "1",
                   "guide_id": "one.tv", "archive": True}
    assert re.fullmatch(r"/api/v1/logos/[0-9a-f]{20}", logo), "the server's own, never the provider's"
    assert next(ch for ch in page["items"] if ch["name"] == "Three")["number"] == "1"
    assert page["total"] == 4 and page["next"] is None
    status, _h, _p = c.call("GET", "/api/v1/channels", headers={"If-None-Match": h["ETag"]})
    assert status == 304
    status, _h, first = c.call("GET", "/api/v1/channels?limit=3")
    assert len(first["items"]) == 3 and first["next"]
    status, _h, rest = c.call("GET", f"/api/v1/channels?limit=3&cursor={first['next']}")
    assert [x["name"] for x in first["items"] + rest["items"]] == names and rest["next"] is None
    assert c.call("GET", "/api/v1/channels?source=p1&category=1")[2]["total"] == 3
    assert c.call("GET", "/api/v1/channels?source=nope")[0] == 404
    for q in ("limit=0", "limit=501", "limit=x", "limit=-1"):
        status, _h, err = c.call("GET", f"/api/v1/channels?{q}")
        assert status == 422 and err["error"]["field"] == "limit", q
    for cur in ("x", "!!", base64.urlsafe_b64encode(b'{"v":1,"o":1}').decode(), "A" * 200,
                base64.urlsafe_b64encode(b'{"v":"a","o":1e9}').decode()):
        assert c.call("GET", f"/api/v1/channels?cursor={cur}")[0] == 400, cur
    old = sa.make_cursor("0" * 16, 3)
    status, _h, err = c.call("GET", f"/api/v1/channels?cursor={old}")
    assert status == 410 and err["error"]["code"] == "cursor_expired"


def test_a_kids_device_gets_less_than_the_tuner(served):
    home, api, host, _s = served
    home.config.adult = True
    home.refresh()
    assert {"Night", "Marked"} <= {c.name for c in home.lineup()}, "the tuner lets them out"
    kids, _k = _pair(api, "admin", kids=True)
    c = Client(api, kids)
    assert c.call("GET", "/api/v1/devices/self")[2]["scopes"] == ["watch"]
    names = {ch["name"] for ch in c.call("GET", "/api/v1/channels")[2]["items"]}
    assert names == {"One", "Two", "Three"}, "nothing for adults, nothing of no category"
    cats = c.call("GET", "/api/v1/categories?source=p1")[2]["items"]
    assert cats == [{"id": "1", "name": "News"}]
    host.recs = {"now": [{"title": "News", "state": "recording"}], "next": [], "more": 0}
    assert "recordings" not in c.call("GET", "/api/v1/status")[2]
    grown, _g = _pair(api, "record")
    assert Client(api, grown).call("GET", "/api/v1/status")[2]["recordings"]["now"][0]["title"] == "News"


def test_a_kids_device_gets_no_channel_of_a_category_the_source_does_not_list(served,
                                                                              monkeypatch):
    """As no such row is a kids profile's (ui/mw_profiles.KidsFilter: a
    category the source does not name is not taken to be for children) -
    and with no categories to read at all, nothing."""
    home, api, _host, _s = served
    rows = FakeClient().live_streams()
    monkeypatch.setattr(FakeClient, "live_streams", lambda self, _c=None: rows + [
        {"stream_id": 20, "name": "Unlabelled", "category_id": "77", "num": 20}])
    home.refresh()
    kids, _k = _pair(api, "watch", kids=True)
    c = Client(api, kids)
    assert "Unlabelled" in {ch.name for ch in home.lineup()}, "the tuner serves it"
    names = {ch["name"] for ch in c.call("GET", "/api/v1/channels")[2]["items"]}
    assert names == {"One", "Two", "Three"}
    cats = c.call("GET", "/api/v1/categories?source=p1")[2]["items"]
    assert cats == [{"id": "1", "name": "News"}]
    grown, _g = _pair(api, "watch")
    assert "Unlabelled" in {ch["name"] for ch in
                            Client(api, grown).call("GET", "/api/v1/channels")[2]["items"]}

    def no_categories(self):
        raise OSError("the provider does not answer")
    monkeypatch.setattr(FakeClient, "live_categories", no_categories)
    home.share._lists.clear()
    home.refresh()
    assert home.lineup(), "the tuner still serves"
    assert c.call("GET", "/api/v1/channels")[2]["items"] == []


def test_sources_say_no_address_or_login(served):
    _home, api, _host, _s = served
    token, _d = _pair(api)
    status, _h, got = Client(api, token).call("GET", "/api/v1/sources")
    assert status == 200
    assert got == {"items": [{"id": "p1", "name": "Home[31m", "kind": "xtream", "limit": 2,
                              "in_use": 0, "films": True, "series": True}]}
    text = json.dumps(got)
    assert "x.invalid" not in text and "pass" not in text and "user" not in text
    cats = Client(api, token).call("GET", "/api/v1/categories?source=p1")[2]
    assert cats["items"] == [{"id": "1", "name": "News"}, {"id": "~none", "name": ""}]
    assert Client(api, token).call("GET", "/api/v1/categories")[0] == 422
    assert Client(api, token).call("GET", "/api/v1/categories?source=zz")[0] == 404


def test_sources_that_share_an_account_say_which(served, monkeypatch):
    """The window's use is counted once, on the first source of the account:
    without a word of who shares it, the second one's 0 of 1 read as room."""
    home, api, host, _s = served
    account = {"server": "http://p.example.com", "username": "u-secret"}
    shared = [{"id": "p1", "name": "One", **account},
              {"id": "box", "name": "Box", "server": "http://box.local"},
              {"id": "p2", "name": "Two", **account}]
    monkeypatch.setattr(home, "served", lambda: shared)
    monkeypatch.setattr(home, "limit", lambda _pid: 1)
    monkeypatch.setattr(host, "app_use", lambda pid: (0 if pid == "box" else 1, []))
    token, _d = _pair(api, "watch")
    got = Client(api, token).call("GET", "/api/v1/status")[2]
    assert got["tuners"]["sources"] == [
        {"source": "p1", "limit": 1, "in_use": 1, "idle": 0, "account": "p1"},
        {"source": "box", "limit": 1, "in_use": 0, "idle": 0},
        {"source": "p2", "limit": 1, "in_use": 0, "idle": 0, "account": "p1"}]
    listed = Client(api, token).call("GET", "/api/v1/sources")[2]
    assert [i.get("account") for i in listed["items"]] == ["p1", None, "p1"]
    assert "u-secret" not in json.dumps([got, listed]) and "example.com" not in json.dumps([got, listed])


def test_paired_adults_see_live_channels_but_never_private_viewing(served, monkeypatch):
    home, api, host, _s = served
    # The server's own channel, and one the hosting window's player reads
    # too: counted once, in the app's own (its app_use).
    monkeypatch.setattr(host, "app_use", lambda pid: (1, []))
    monkeypatch.setattr(home.restream, "status", lambda: {
        "in_use": 1, "tuners": 3,
        "channels": [{"source": "p1", "stream": "1", "name": "One", "private": False,
                      "state": "streaming", "connections": 1, "shared": False, "since": 60,
                      "viewers": [{"client": "192.168.1.31", "since": 50, "mb": 1.0}]},
                     {"source": "p1", "stream": "", "name": "", "private": True,
                      "state": "streaming", "connections": 1, "shared": True, "since": 9,
                      "viewers": []}]})
    host.recs = {"now": [{"title": "Secret", "channel": "Ch", "private": True, "state": "recording",
                          "start": 1, "stop": 2, "by": "server", "source_name": "Home",
                          "path": "/rec/x.ts"}], "next": [], "more": "x"}
    watch, _w = _pair(api, "watch")
    record, _r = _pair(api, "record")
    admin, _a = _pair(api, "admin")
    st = Client(api, watch).call("GET", "/api/v1/status")[2]
    expected = [{"source": "p1", "stream": "1", "name": "One", "viewers": 1,
                 "since": 60, "private": False, "shared": False}, {"private": True}]
    assert st["channels"] == expected
    kid, _k = _pair(api, "watch", kids=True)
    assert "channels" not in Client(api, kid).call("GET", "/api/v1/status")[2]
    assert st["tuners"] == {"total": 3, "in_use": 2,
                            "sources": [{"source": "p1", "limit": 2, "in_use": 2, "idle": 0}]}
    assert st["server"]["id"] == SID and st["server"]["uptime"] >= 0
    assert "recordings" not in st and "disk" not in st, "a watch device hears no word of them"
    st = Client(api, record).call("GET", "/api/v1/status")[2]
    assert st["channels"] == expected
    rec = st["recordings"]["now"][0]
    assert rec["title"] == "" and rec["channel"] == "" and "path" not in rec
    assert st["recordings"]["more"] == 0
    full = Client(api, admin).call("GET", "/api/v1/status")[2]
    assert full["channels"][0] == {"source": "p1", "stream": "1", "name": "One", "viewers": 1,
                                   "since": 60, "private": False, "shared": False}
    assert full["channels"][1] == {"private": True}
    assert "192.168.1.31" not in json.dumps(full), "no device's address"


# -- dopeiptvctl's credential ------------------------------------------------------------------

def test_dopeiptvctl_s_credential_opens_admin_from_this_computer_alone(served, monkeypatch):
    home, api, _host, _s = served
    path = os.path.join(api.folder, sa.LOCAL_FILE)
    doc = json.loads(open(path, encoding="utf-8").read())
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert doc["port"] == api.port and doc["server"] == SID and doc["pin"] == api.identity.pin_text
    assert doc["token"].startswith("dpl1_")
    c = Client(api, doc["token"])
    assert c.call("GET", "/api/v1/devices")[0] == 200
    me = c.call("GET", "/api/v1/devices/self")[2]
    assert me["id"] == "local" and me["scopes"] == ["admin"]
    assert c.call("POST", "/api/v1/devices/self/token")[0] == 409
    assert c.call("DELETE", "/api/v1/devices/local")[0] == 404
    monkeypatch.setattr(home_gate, "this_computer", lambda _w: False)
    assert c.call("GET", "/api/v1/devices")[0] == 401, "never from the network"
    monkeypatch.undo()
    home.stop()
    assert not os.path.exists(path), "gone with its run"


def test_another_run_s_credential_is_left_where_it_is(served):
    _home, api, _host, _s = served
    path = os.path.join(api.folder, sa.LOCAL_FILE)
    server_identity.write_private(path, json.dumps({"token": "dpl1_other"}).encode())
    api.stop()
    assert os.path.exists(path)


# -- the certificate made again ----------------------------------------------------------------

def test_the_certificate_is_looked_at_and_made_again_before_its_end(served):
    _home, api, _host, _s = served
    calls = []
    real = api._load

    def load(sid, folder):
        calls.append(sid)
        return real(sid, folder)
    api._load = load
    api.tls_context()
    assert calls == [], "within the hour: not looked at"
    api._looked -= sa.RENEW_LOOK_S + 1
    api.tls_context()
    assert calls == [], "not due: nothing made"
    api.identity = dataclasses.replace(api.identity,
                                       not_after=datetime.now(timezone.utc) + timedelta(days=3))
    api._looked -= sa.RENEW_LOOK_S + 1
    api.tls_context()
    assert calls == [SID]
    assert Client(api).call("GET", "/api/v1/info")[0] == 200


# -- started by a host ------------------------------------------------------------------------

def test_start_api_says_why_it_does_not_start_and_the_rest_goes_on(served, tmp_path, monkeypatch):
    home, api, _host, _s = served
    s = FakeSettings()
    taken = sa.start_api(home, s, port=api.port, folder=str(tmp_path / "x"))
    assert taken is None, "its port taken"
    assert len(s.values[server_identity.K_ID]) == 32
    import sys
    for mod in ("cryptography", "cryptography.hazmat", "cryptography.hazmat.primitives"):
        monkeypatch.setitem(sys.modules, mod, None)
    assert sa.start_api(home, FakeSettings(), port=0, folder=str(tmp_path / "y")) is None
    assert hs.HomeServer.running.fget(home)
    s.values[sa.K_API_PORT] = "99999"
    assert sa.api_port(s) == sa.DEFAULT_PORT
    s.values[sa.K_API_PORT] = "4000"
    assert sa.api_port(s) == 4000


def test_the_existing_server_s_addresses_answer_as_before(served):
    home, _api, _host, _s = served
    with OPENER.open(f"http://127.0.0.1:{home.port}/t/{TOKEN}/discover.json", timeout=10) as r:
        assert r.status == 200 and json.loads(r.read())["DeviceID"] == home.config.device_id


# -- the server's page ------------------------------------------------------------------------

def _page(home, method, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{home.port}/api/pair",
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"X-Dopeiptv-Token": ADMIN,
                                          "Content-Type": "application/json"}, method=method)
    try:
        with OPENER.open(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_the_page_shows_a_code_only_on_this_computer(served, monkeypatch):
    home, api, _host, _s = served
    status, state = _page(home, "GET")
    assert status == 200 and state["running"] and state["here"] and "code" not in state
    assert "pair new" in state["command"]
    status, state = _page(home, "POST", {"scope": "record", "kids": False})
    assert status == 200 and len(state["code"]) == 11 and 590 <= state["left"] <= 600
    assert state["scope"] == "record" and api.pairing.live().code == state["code"]
    assert _page(home, "POST", {"scope": "root"})[0] == 400
    status, state = _page(home, "POST", {"end": True})
    assert status == 200 and "code" not in state and api.pairing.live() is None
    _page(home, "POST", {"scope": "watch"})
    monkeypatch.setattr(hs, "_loopback", lambda _w: False)
    monkeypatch.setattr(hs, "_own", lambda _h: "192.168.1.20")
    status, state = _page(home, "GET")
    assert status == 200 and not state["here"] and "code" not in state, "never over the network"
    assert _page(home, "POST", {"scope": "watch"})[0] == 403
    # The computer's own address on the network is not loopback either: a
    # rootless container's port forwarder makes every client look like it.
    monkeypatch.setattr(hs, "_own", lambda _h: "127.0.0.1")
    status, state = _page(home, "GET")
    assert not state["here"] and "code" not in state
    assert _page(home, "POST", {"scope": "watch"})[0] == 403
    # The playlist's token never opens it.
    req = urllib.request.Request(f"http://127.0.0.1:{home.port}/api/pair",
                                 headers={"X-Dopeiptv-Token": TOKEN})
    with pytest.raises(urllib.error.HTTPError) as e:
        OPENER.open(req, timeout=10)
    assert e.value.code == 401


def _svg_modules(image):
    """The page's QR picture (a data: address of an SVG) back into its
    modules, the quiet zone included."""
    import base64
    import re
    head = "data:image/svg+xml;base64,"
    assert image.startswith(head)
    svg = base64.b64decode(image[len(head):]).decode("ascii")
    n = int(re.search(r'viewBox="0 0 (\d+) \1"', svg).group(1))
    assert "<script" not in svg and "href" not in svg
    grid = [[False] * n for _ in range(n)]
    dark = re.search(r'<path fill="#000000" d="([^"]*)"', svg).group(1)
    for x, y, w in re.findall(r"M(\d+) (\d+)h(\d+)v1h-\3z", dark):
        for i in range(int(w)):
            grid[int(y)][int(x) + i] = True
    assert re.sub(r"M\d+ \d+h\d+v1h-\d+z", "", dark) == "", "nothing but its runs"
    return grid


def test_the_qr_names_the_default_route_s_address_first_and_no_bridge(served, monkeypatch):
    """7.3: the addresses a device tries - the default route's interface
    first, never a container's or virtual machine's bridge or a tunnel,
    at most three."""
    from ipaddress import ip_interface

    from dopeiptv.core import home_net, remote_api
    _home, api, _host, _s = served
    monkeypatch.setattr(api, "bind", "0.0.0.0")
    own = [("docker0", "172.17.0.1/16"), ("br-1a2b3c4d5e6f", "172.18.0.1/16"),
           ("virbr0", "192.168.122.1/24"), ("veth12ab", "169.254.3.3/16"),
           ("tun0", "10.8.0.6/24"), ("wg0", "10.6.0.2/24"), ("eth0", "192.168.1.20/24"),
           ("eth0", "fe80::20/64"), ("wlan0", "10.0.5.7/24"), ("br0", "192.168.50.2/24"),
           ("eth0", "fd00::20/64"), ("lo", "127.0.0.1/8")]
    monkeypatch.setattr(home_net, "own_addresses", lambda: [
        home_net.OwnAddress(n, ip_interface(a)) for n, a in own])
    monkeypatch.setattr(remote_api, "lan_addresses", lambda: ["10.0.5.7"])
    port = api.port
    assert api.pair_addresses() == [("10.0.5.7", port), ("192.168.1.20", port),
                                    ("192.168.50.2", port)]
    monkeypatch.setattr(remote_api, "lan_addresses", lambda: [])
    assert api.pair_addresses()[0] == ("192.168.1.20", port)
    monkeypatch.setattr(home_net, "own_addresses", lambda: [
        home_net.OwnAddress("docker0", ip_interface("172.17.0.1/16")),
        home_net.OwnAddress("eth0", ip_interface("fd00::20/64"))])
    assert api.pair_addresses() == [("fd00::20", port)]


def test_the_page_shows_the_qr_beside_the_code_only_on_this_computer(served, monkeypatch):
    """7.3: Pair a device's QR - the server id, its key's pin, the code and
    the home addresses it answers on - shown with the code, to the page
    opened on loopback alone, as a picture made on the server."""
    from ipaddress import ip_interface

    from dopeiptv.core import home_net, qr
    home, api, _host, _s = served
    monkeypatch.setattr(api, "bind", "0.0.0.0")
    monkeypatch.setattr(home_net, "own_addresses", lambda: [
        home_net.OwnAddress("eth0", ip_interface("192.168.1.20/24"))])
    status, state = _page(home, "POST", {"scope": "watch", "kids": False})
    assert status == 200
    got = sp.read_qr(state["qr"])
    assert got is not None and got.code == state["code"] and got.sid == api.sid
    assert got.pin == api.identity.pin and got.addresses == (("192.168.1.20", api.port),)
    made = qr.encode(state["qr"], "M")
    assert _svg_modules(state["qr_image"]) == [[made.dark(x, y) for x in range(-4, made.size + 4)]
                                               for y in range(-4, made.size + 4)]
    monkeypatch.setattr(hs, "_loopback", lambda _w: False)
    status, state = _page(home, "GET")
    assert "qr" not in state and "qr_image" not in state and "code" not in state


@pytest.mark.parametrize("header", ["X-Forwarded-For", "Forwarded", "Via", "X-Real-IP",
                                    "X-Forwarded-Proto"])
def test_the_page_behind_a_proxy_on_this_computer_shows_no_code(served, header):
    """A reverse proxy on the server's computer asks from loopback for every
    device on the network: a request that says it was forwarded is not this
    computer's own, and gets no code over plain http (7.5)."""
    home, api, _host, _s = served

    def ask(method, body=None):
        req = urllib.request.Request(
            f"http://127.0.0.1:{home.port}/api/pair",
            data=None if body is None else json.dumps(body).encode(), method=method,
            headers={"X-Dopeiptv-Token": ADMIN, "Content-Type": "application/json",
                     header: "203.0.113.9"})
        try:
            with OPENER.open(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    assert ask("POST", {"scope": "admin"})[0] == 403
    assert api.pairing.live() is None, "none was made"
    live = _page(home, "POST", {"scope": "watch"})[1]["code"]
    status, state = ask("GET")
    assert status == 200 and state["here"] is False and "code" not in state
    assert "pair new" in state["command"]
    assert ask("POST", {"end": True})[0] == 403
    assert api.pairing.live().code == live, "nor ended from there"


def test_the_page_says_when_there_is_no_api(served):
    home, api, _host, _s = served
    home.api = None
    status, state = _page(home, "GET")
    assert status == 200 and state["running"] is False
    assert _page(home, "POST", {"scope": "watch"})[0] == 503
    home.api = api


def test_the_page_has_its_pair_section_in_plain_words():
    from dopeiptv.core import server_page
    from dopeiptv.i18n import tr
    for k in server_page.WORDS:
        assert tr(k) != k, k
    html, csp = server_page.render({"bg": "#101010"}, {"bg": "#ffffff"},
                                   {k: tr(k) for k in server_page.WORDS})
    text = html.decode()
    assert 'id="sPair" hidden' in text and 'id="pairCode"' in text
    assert "innerHTML" not in text and "script-src 'sha256-" in csp
    # The QR an <img> of a data: address alone - the policy's own hashes
    # for the script and style, nothing else let in.
    assert 'id="pairQr"' in text and "img-src data:;" in csp and "unsafe" not in csp
    assert 'indexOf("data:image/svg+xml;base64,") === 0' in text


def test_a_kept_alive_connection_asks_nothing_once_the_api_stopped(served):
    _home, api, _host, _s = served
    token, _d = _pair(api)
    client = Client(api, token)
    conn = _Conn(api.port, client.ctx, client.name)
    try:
        conn.request("GET", "/api/v1/devices/self", headers={"Authorization": f"Bearer {token}"})
        r = conn.getresponse()
        assert r.status == 200
        r.read()
        api.stop()
        conn.request("GET", "/api/v1/devices/self", headers={"Authorization": f"Bearer {token}"})
        r = conn.getresponse()
        assert r.status == 503 and r.getheader("Connection") == "close"
    finally:
        conn.close()


def _from_the_appimage(monkeypatch, mount: str = "/tmp/.mount_dopeIPTVtest") -> None:
    """This process runs from the AppImage APPIMAGE names: frozen, its
    program inside the mount APPDIR names (core/standby.this_appimage)."""
    monkeypatch.setenv("APPDIR", mount)
    monkeypatch.setattr(standby, "_this_process",
                        lambda: (True, f"{mount}/usr/dopeiptv/dopeiptv"))


def test_dopeiptvctl_s_command_as_this_copy_runs_it(monkeypatch):
    import shutil
    monkeypatch.setattr(hs, "in_container", lambda: False)
    monkeypatch.delenv("APPIMAGE", raising=False)
    monkeypatch.delenv("FLATPAK_ID", raising=False)
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    assert hs.ctl_command("pair new") == "dopeiptvctl pair new"
    monkeypatch.setenv("APPIMAGE", "/home/me/dopeIPTV.AppImage")
    # Only inherited from another AppImage's terminal: still the computer's own.
    assert hs.ctl_command("pair new") == "dopeiptvctl pair new"
    assert "dopeIPTV.AppImage" not in hs.launch_command()
    _from_the_appimage(monkeypatch)
    assert hs.ctl_command("pair new") == '"/home/me/dopeIPTV.AppImage" --ctl pair new'
    monkeypatch.delenv("APPIMAGE")
    monkeypatch.setenv("FLATPAK_ID", "io.github.slimture.dopeIPTV")
    assert hs.ctl_command("pair new") == "flatpak run io.github.slimture.dopeIPTV --ctl pair new"


def test_a_body_an_answer_did_not_need_is_not_read_as_the_next_request(served):
    _home, api, _host, _s = served
    token, _d = _pair(api, "admin")
    client = Client(api, token)
    conn = _Conn(api.port, client.ctx, client.name)
    sneaked = b"GET /api/v1/devices HTTP/1.1\r\nHost: x\r\n\r\n"
    try:
        conn.request("DELETE", "/api/v1/pairings", body=sneaked,
                     headers={"Authorization": f"Bearer {token}", "Content-Type": "text/plain"})
        r = conn.getresponse()
        assert r.status == 204
        r.read()
        conn.request("GET", "/api/v1/devices/self", headers={"Authorization": f"Bearer {token}"})
        r = conn.getresponse()
        assert r.status == 200 and json.loads(r.read())["id"] == _d
    finally:
        conn.close()


def test_the_server_is_never_named_by_the_computer(served, monkeypatch):
    """The maintainer's answer to step 1: what a device without a token learns is the name the
    HDHomeRun discover.json gives already - never the computer's own name,
    which often holds a person's."""
    import socket as sk
    monkeypatch.setattr(sk, "gethostname", lambda: "annas-macbook")
    _home, api, _host, _s = served
    assert sa.server_name() == hdhr.FRIENDLY_NAME == "dopeIPTV"
    info = Client(api).call("GET", "/api/v1/info")[2]
    assert info["server"]["name"] == "dopeIPTV" and "anna" not in json.dumps(info)


def test_in_a_container_the_page_names_dopeiptvctl_through_docker_exec(served, monkeypatch):
    import os
    home, _api, _host, _s = served
    real = os.path.exists
    monkeypatch.setattr(os.path, "exists", lambda p: p == "/run/.containerenv"
                        or (p not in hs.CONTAINER_MARKS and real(p)))
    assert hs.in_container()
    assert hs.ctl_command("pair new") == "docker exec dopeiptv dopeiptvctl pair new"
    assert hs.ctl_command("page") == "docker exec -it dopeiptv dopeiptvctl page", \
        "page asks y/N: a terminal for it"
    monkeypatch.setattr(hs, "_loopback", lambda _w: False)
    status, state = _page(home, "GET")
    assert status == 200 and not state["here"] and "code" not in state
    assert state["command"] == "docker exec dopeiptv dopeiptvctl pair new"


# -- a kids device belongs to a kids profile ---------------------------------------------------

def _profiles(settings, **lisa):
    settings.values["profiles_list"] = json.dumps(
        [{"id": "me", "name": "Me"}, {"id": KIDS_ID, "name": "Lisa", "kids": True, **lisa}])


def test_a_kids_device_takes_its_kids_profile_s_allowed_list(served):
    home, api, _host, settings = served
    kids, did = _pair(api, "watch", kids=True)
    c = Client(api, kids)
    assert api.store.get(did).profile == KIDS_ID
    assert c.call("GET", "/api/v1/devices/self")[2]["profile"] == KIDS_ID
    assert {ch["name"] for ch in c.call("GET", "/api/v1/channels")[2]["items"]} == \
        {"One", "Two", "Three"}
    # "Only what a grown-up allows": nothing of the source chosen - nothing.
    _profiles(settings, only_allowed=True, allowed={"p1": {"vod": ["1"]}})
    assert c.call("GET", "/api/v1/channels")[2]["items"] == []
    assert c.call("GET", "/api/v1/categories?source=p1")[2]["items"] == []
    _profiles(settings, only_allowed=True, allowed={"p1": {"live": ["1", "3"]}})
    assert {ch["name"] for ch in c.call("GET", "/api/v1/channels")[2]["items"]} == \
        {"One", "Two", "Three"}, "category 3 is for adults: the kids rules still hold"
    _profiles(settings, only_allowed=False, allowed={"p1": {"live": []}})
    assert len(c.call("GET", "/api/v1/channels")[2]["items"]) == 3
    grown, _g = _pair(api, "watch")
    assert len(Client(api, grown).call("GET", "/api/v1/channels")[2]["items"]) == 4


def test_a_kids_device_whose_profile_is_gone_gets_nothing(served):
    home, api, _host, settings = served
    kids, _did = _pair(api, "watch", kids=True)
    c = Client(api, kids)
    assert c.call("GET", "/api/v1/channels")[2]["items"]
    settings.values["profiles_list"] = json.dumps([{"id": KIDS_ID, "name": "Lisa"}])
    assert c.call("GET", "/api/v1/channels")[2]["items"] == [], "no longer a kid's: nothing"
    settings.values["profiles_list"] = json.dumps([{"id": "me", "name": "Me"}])
    assert c.call("GET", "/api/v1/channels")[2]["items"] == []
    assert c.call("GET", "/api/v1/categories?source=p1")[2]["items"] == []
    # A kids device kept from before a profile was named: nothing either.
    raw = json.loads(settings.values[sd.K_DEVICES])
    for d in raw:
        d["profile"] = ""
    settings.values[sd.K_DEVICES] = json.dumps(raw)
    _profiles(settings)
    assert c.call("GET", "/api/v1/channels")[2]["items"] == []


def test_pairing_a_kids_device_names_a_kids_profile(served):
    _home, api, _host, settings = served
    admin, _a = _pair(api, "admin")
    a = Client(api, admin)
    assert a.call("GET", "/api/v1/profiles")[2] == {"items": [{"id": KIDS_ID, "name": "Lisa"}]}
    watch, _w = _pair(api, "watch")
    assert Client(api, watch).call("GET", "/api/v1/profiles")[0] == 403
    for bad in ({"scopes": ["watch"], "kids": True}, {"scopes": ["watch"], "kids": True,
                                                       "profile": "me"},
                {"scopes": ["watch"], "kids": True, "profile": "nope"},
                {"scopes": ["watch"], "kids": True, "profile": 5}):
        status, _h, err = a.call("POST", "/api/v1/pairings", bad)
        assert status == 422 and err["error"]["field"] == "profile", bad
    status, _h, made = a.call("POST", "/api/v1/pairings",
                              {"scopes": ["admin"], "kids": True, "profile": KIDS_ID})
    assert status == 201 and made["profile"] == KIDS_ID and made["scopes"] == ["watch"]
    assert api.pairing.live().profile == KIDS_ID
    with pytest.raises(ValueError):
        api.new_pairing(("watch",), True, by="a test", profile="me")
    # The page, on loopback: the household's kids profiles, and a kids code
    # names one.
    status, state = _page(_home, "GET")
    assert state["profiles"] == [{"id": KIDS_ID, "name": "Lisa"}]
    assert _page(_home, "POST", {"scope": "watch", "kids": True})[0] == 400
    status, state = _page(_home, "POST", {"scope": "watch", "kids": True, "profile": KIDS_ID})
    assert status == 200 and state["kids"] and api.pairing.live().profile == KIDS_ID


# -- a category renamed in the app ---------------------------------------------------------

def test_a_category_renamed_to_an_adult_name_is_kept_from_kids_devices(served, monkeypatch):
    """The kids rule judges by the provider's name or the one given in the
    app ("News" renamed "XXX late"); the tuner's lineup is as it was."""
    home, api, host, _s = served
    before = [c.name for c in home.lineup()]
    monkeypatch.setattr(Host, "category_names", lambda self, pid: {"1": "XXX late"},
                        raising=False)
    home.refresh()
    assert [c.name for c in home.lineup()] == before, "the tuner's lineup unchanged"
    kids, _k = _pair(api, "watch", kids=True)
    assert Client(api, kids).call("GET", "/api/v1/channels")[2]["items"] == []
    grown, _g = _pair(api, "watch")
    assert len(Client(api, grown).call("GET", "/api/v1/channels")[2]["items"]) == 4


def test_the_hosts_hand_over_the_categories_own_names():
    from dopeiptv.core.stores import CategoryOverrides
    s = FakeSettings()
    over = CategoryOverrides(s, "category_overrides_p1")
    over.update("live", "1", name="XXX late")
    over.update("live", "2", hidden=True)
    over.update("vod", "9", name="Films")
    from dopeiptv.headless import HeadlessHost
    assert HeadlessHost(s).category_names("p1") == {"1": "XXX late"}
    import types

    from dopeiptv.ui.mw_server import _ServerMixin
    win = types.SimpleNamespace(settings=s)
    assert _ServerMixin._server_do(win, "names", {"pid": "p1"}) == {"1": "XXX late"}


# -- the page: a browser allowed by the person ---------------------------------------------------

def _ask(home, path, headers=None, method="GET", body=None):
    """One request to the server's plain http port: (status, headers, body)."""
    conn = http.client.HTTPConnection("127.0.0.1", home.port, timeout=10)
    try:
        conn.request(method, path, body=body, headers=dict(headers or {}))
        r = conn.getresponse()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    finally:
        conn.close()


def _browser_asks(home, headers=None):
    status, _h, body = _ask(home, "/api/page/ask", {"Content-Type": "application/json",
                                                     **(headers or {})}, "POST", b"{}")
    return status, json.loads(body) if body else None


def _allowed(home):
    """A browser that asked and was allowed: the headers its page then sends."""
    status, asked = _browser_asks(home)
    assert status == 200, status
    assert home.page_keys.decide(asked["code"], True)
    status, _h, body = _ask(home, "/api/page/wait", {hs.REQUEST_HEADER: asked["request"]})
    got = json.loads(body)
    assert status == 200 and got["state"] == "allowed"
    return {hs.SESSION_HEADER: got["session"]}


def test_the_page_opens_with_no_secret_and_a_browser_is_allowed_by_its_code(served, caplog):
    home, _api, _host, _s = served
    caplog.set_level("DEBUG")
    status, h, page = _ask(home, "/")
    assert status == 200 and b"<html" in page and "script-src" in h["content-security-policy"]
    assert ADMIN.encode() not in page and TOKEN.encode() not in page, "no secret in the page"
    assert _ask(home, "/api/status")[0] == 401
    status, asked = _browser_asks(home)
    assert status == 200 and asked["seconds"] == hs.ASK_S and "page" in asked["command"]
    code, request = asked["code"], asked["request"]
    assert len(code) == hs.CODE_LEN and set(code) <= set(hs.CODE_ALPHABET)
    assert not set(code) & set("01OIL"), "no look-alikes"
    assert len(request) == 32
    wait = {hs.REQUEST_HEADER: request}
    status, _h, body = _ask(home, "/api/page/wait", wait)
    assert status == 200 and json.loads(body) == {"state": "waiting"}
    assert _ask(home, "/api/status", wait)[0] == 401, "a request is no session"
    assert [(a.code, a.who) for a in home.page_keys.pending()] == [(code, "127.0.0.1")]
    assert home.page_keys.decide(code, True)
    assert home.page_keys.pending() == [], "allowed: no longer waiting to be"
    status, _h, body = _ask(home, "/api/page/wait", wait)
    got = json.loads(body)
    assert status == 200 and got["state"] == "allowed" and len(got["session"]) == 43
    session = {hs.SESSION_HEADER: got["session"]}
    status, _h, body = _ask(home, "/api/pair", session)
    assert status == 200 and json.loads(body)["here"] is True
    assert _ask(home, "/api/page/wait", wait)[0] == 410, "its request is spent"
    # The session opens the page's api/ alone: never the playlist, the guide
    # or a stream, which take the playlist's token.
    assert _ask(home, "/playlist.m3u", session)[0] == 401
    assert _ask(home, "/xmltv.xml", session)[0] == 401
    text = caplog.text
    assert "asks to open the page" in text
    assert code not in text and request not in text and got["session"] not in text


def test_a_browser_on_the_network_is_not_told_where_the_app_is_kept(served, monkeypatch):
    """Asking needs no token: the command the answer names would tell any
    device at home the folder the app runs from - often the person's own
    name (/home/<name>/...). Only this computer's browser gets it whole."""
    home, _api, _host, _s = served
    monkeypatch.setattr(hs, "in_container", lambda: False)
    monkeypatch.setenv("APPIMAGE", "/home/alice.smith/Apps/dopeIPTV-x86_64.AppImage")
    _from_the_appimage(monkeypatch)
    status, asked = _browser_asks(home)
    assert status == 200
    assert asked["command"] == '"/home/alice.smith/Apps/dopeIPTV-x86_64.AppImage" --ctl page'
    monkeypatch.setattr(hs, "_loopback", lambda _w: False)
    status, asked = _browser_asks(home)
    assert status == 200 and "alice" not in json.dumps(asked) and "/home" not in json.dumps(asked)
    assert asked["command"] == "dopeIPTV-x86_64.AppImage --ctl page"
    # Through a proxy on this computer every device asks from loopback.
    monkeypatch.undo()
    monkeypatch.setattr(hs, "in_container", lambda: False)
    monkeypatch.setenv("APPIMAGE", "/home/alice.smith/Apps/dopeIPTV-x86_64.AppImage")
    _from_the_appimage(monkeypatch)
    home.ask_rate = hs.RateLimiter()
    status, asked = _browser_asks(home, {"X-Forwarded-For": "192.168.1.9"})
    assert status == 200 and "alice" not in json.dumps(asked)
    assert hs.without_folders('"C:\\Users\\Alice\\dopeiptv.exe" --ctl page') == \
        "dopeiptv.exe --ctl page"
    assert hs.without_folders('"/usr/bin/python3" "/home/a b/src/dopeiptv.py" --ctl page') == \
        "python3 dopeiptv.py --ctl page"
    assert hs.without_folders("docker exec -it dopeiptv dopeiptvctl page") == \
        "docker exec -it dopeiptv dopeiptvctl page"


def test_a_denied_or_run_out_browser_is_gone(served):
    home, _api, _host, _s = served
    now = [1000.0]
    home.page_keys = hs.PageKeys(clock=lambda: now[0])
    keys = home.page_keys
    request, code = keys.ask("192.168.1.20")
    assert keys.decide(code, False)
    assert keys.wait(request) is None and keys.pending() == []
    assert not keys.decide(code, True), "a denied one is gone"
    request, code = keys.ask("192.168.1.20")
    now[0] += hs.ASK_S + 1
    assert keys.wait(request) is None and keys.pending() == [] and not keys.decide(code, True)
    request, code = keys.ask("192.168.1.20")
    assert keys.decide(code, True)
    now[0] += hs.ASK_S + hs.GRANT_S + 1
    assert keys.wait(request) is None, "an allowed one not taken in time is gone too"
    request, code = keys.ask("192.168.1.20")
    keys.decide(code, True)
    session = keys.wait(request)
    assert keys.session_ok(session)
    now[0] += hs.SESSION_S + 1
    assert not keys.session_ok(session), "a session for twelve hours, no more"


def test_asks_are_few_one_per_address_and_paced(served, monkeypatch):
    home, _api, _host, _s = served
    keys = home.page_keys
    first, _c = keys.ask("192.168.1.20")
    second, _c = keys.ask("192.168.1.20")
    assert keys.wait(first) is None and keys.wait(second) == "", "one at a time per address"
    for i in range(hs.ASKS_MAX - 1):
        assert keys.ask(f"192.168.1.{30 + i}") is not None
    assert keys.ask("192.168.1.99") is None, "a few at most"
    codes = [a.code for a in keys.pending()]
    assert len(codes) == hs.ASKS_MAX and len(set(codes)) == len(codes)
    monkeypatch.setattr(hs, "_loopback", lambda _w: False)     # a device on the network
    assert _browser_asks(home)[0] == 503
    monkeypatch.undo()
    home.page_keys = hs.PageKeys()
    home.ask_rate = hs.RateLimiter(rate=hs.ASK_RATE, burst=hs.ASK_BURST)
    statuses = [_browser_asks(home)[0] for _ in range(int(hs.ASK_BURST) + 1)]
    assert statuses[:-1] == [200] * int(hs.ASK_BURST) and statuses[-1] == 429, statuses


def test_devices_that_fill_the_queue_never_keep_this_computer_s_browser_out(served):
    """Four addresses at home asking in turn held every place and used up
    every address's budget together: the person's own browser, on the
    server's computer, got 503 or 429 for as long as they went on."""
    home, _api, _host, _s = served
    keys = home.page_keys
    for i in range(hs.ASKS_MAX):
        assert keys.ask(f"192.168.1.{30 + i}") is not None
    assert keys.ask("192.168.1.99") is None, "full for the network"
    # Every address's budget together spent by the network too.
    while home.ask_rate.allow("192.168.1.30") or home.ask_rate.allow("192.168.1.31") \
            or home.ask_rate.allow("192.168.1.32") or home.ask_rate.allow("192.168.1.33"):
        pass
    status, asked = _browser_asks(home)
    assert status == 200, status
    assert ("127.0.0.1", asked["code"]) in [(a.who, a.code) for a in keys.pending()]
    assert len(keys.pending()) == hs.ASKS_MAX + 1
    # Through a proxy on this computer it is no browser of this computer's.
    assert _browser_asks(home, {"X-Forwarded-For": "192.168.1.9"})[0] == 503
    # Its own pace still holds: one per address, a few at once.
    statuses = [_browser_asks(home)[0] for _ in range(int(hs.ASK_BURST) + 1)]
    assert 429 in statuses


@pytest.mark.parametrize("extra, refused", [
    ({"Host": "evil.example.com"}, (401, 403, 421)),
    ({"Origin": "http://evil.example"}, (401, 403)),
    ({"Sec-Fetch-Site": "cross-site"}, (401, 403)),
    ({"Sec-Fetch-Site": "same-site"}, (401, 403)),
])
def test_asking_and_the_session_hold_only_under_a_home_name_never_for_a_web_page(served, extra,
                                                                                 refused):
    """A rebinding page's name or a web page of another site neither asks,
    nor looks again, nor gets anything with a session."""
    home, _api, _host, _s = served
    session = _allowed(home)
    assert _ask(home, "/api/pair", {**session, **extra})[0] in refused
    assert _ask(home, "/api/pair", session)[0] == 200, "the session itself still good"
    assert _browser_asks(home, extra)[0] == 403
    request, code = home.page_keys.ask("127.0.0.1")
    home.page_keys.decide(code, True)
    assert _ask(home, "/api/page/wait", {hs.REQUEST_HEADER: request, **extra})[0] == 403
    assert _ask(home, "/api/page/wait", {hs.REQUEST_HEADER: request})[0] == 200, "not spent"


def test_the_admin_token_typed_still_opens_the_page(served):
    home, _api, _host, _s = served
    assert _ask(home, "/api/pair", {"X-Dopeiptv-Token": ADMIN})[0] == 200
    assert _ask(home, f"/api/pair?token={ADMIN}")[0] == 200
    assert _ask(home, "/api/pair", {"X-Dopeiptv-Token": TOKEN})[0] == 401


def test_the_window_asks_allow_or_deny_deny_the_default(served, monkeypatch):
    """The window's question: "Allow the browser that shows 7K3F?" through
    ui/message_box.py, Deny the default and Escape's; never in a kids
    profile; a browser that asks while the person did not open the page
    from here is a card that asks on a click."""
    import types

    from dopeiptv.i18n import tr
    from dopeiptv.ui import message_box, mw_server
    home, _api, _host, _s = served
    asked, cards = [], []

    def confirm(parent, title, text, **kw):
        asked.append((title, text, kw))
        return answer[0]
    monkeypatch.setattr(message_box, "confirm", confirm)
    answer = [True]
    win = types.SimpleNamespace(_home=home, _page_asking=False, _page_armed=0.0,
                                _profile_kids=lambda: False,
                                _show_action_toast=lambda *a, **k: cards.append((a, k)))
    for name in ("_server_page_asked", "_server_page_review"):
        setattr(win, name, types.MethodType(getattr(mw_server._ServerMixin, name), win))
    request, code = home.page_keys.ask("192.168.1.20")
    win._server_page_asked()
    assert asked == [] and len(cards) == 1, "not opened from here: a card, nothing modal"
    assert "192.168.1.20" in cards[0][0][0] and code not in cards[0][0][0]
    import time
    # Opened from here: still no question by itself for a browser on the
    # network (tests/test_server_page_ask.py) - on a click of its card.
    home.page_keys.expect(60)
    win._page_armed = time.monotonic() + 60
    win._server_page_asked()
    assert asked == [] and len(cards) == 2
    win._server_page_review()
    title, text, kw = asked[0]
    assert title == tr("srv_allow_title", code=code) and "192.168.1.20" in text
    assert kw == {"default_yes": False, "yes": tr("srv_allow"), "no": tr("srv_deny")}
    assert home.page_keys.wait(request), "allowed: its session"
    # The browser opened from here: asked about at once.
    home.page_keys.expect(60)
    win._page_armed = time.monotonic() + 60
    request, code = home.page_keys.ask("127.0.0.1", here=True)
    win._server_page_asked()
    assert asked[-1][0] == tr("srv_allow_title", code=code) and len(asked) == 2
    assert home.page_keys.wait(request)
    answer[0] = False
    request, code = home.page_keys.ask("127.0.0.1")
    win._server_page_review()
    assert "localhost (127.0.0.1)" in asked[-1][1]
    assert home.page_keys.wait(request) is None, "denied: gone"
    request, code = home.page_keys.ask("192.168.1.21")
    win._profile_kids = lambda: True
    before = len(asked)
    win._server_page_review()
    win._page_armed = time.monotonic() + 60
    win._server_page_asked()
    assert len(asked) == before and home.page_keys.wait(request) == "", "never a kids profile"


def test_dopeiptvctl_s_api_lists_and_answers_the_waiting_browsers(served, monkeypatch):
    home, api, _host, _s = served
    doc = json.loads(open(os.path.join(api.folder, sa.LOCAL_FILE), encoding="utf-8").read())
    local = Client(api, doc["token"])
    request, code = home.page_keys.ask("192.168.1.20")
    status, _h, got = local.call("GET", "/api/v1/page_requests")
    assert status == 200 and got["items"] == [{"code": code, "from": "192.168.1.20",
                                               "seconds": got["items"][0]["seconds"]}]
    assert got["page"] == [f"http://127.0.0.1:{home.port}/"]
    assert ADMIN not in json.dumps(got)
    assert local.call("POST", "/api/v1/page_requests", {"code": code})[0] == 422
    assert local.call("POST", "/api/v1/page_requests", {"code": "ZZZZ", "allow": True})[0] == 404
    status, _h, got = local.call("POST", "/api/v1/page_requests", {"code": code, "allow": True})
    assert status == 200 and got == {"allowed": True} and home.page_keys.wait(request)
    admin, _d = _pair(api, "admin")
    assert Client(api, admin).call("GET", "/api/v1/page_requests")[0] == 403, \
        "a paired device, admin or not, never: only dopeiptvctl on this computer"
    monkeypatch.setattr(home, "bind", "0.0.0.0")
    import dopeiptv.core.remote_api as ra
    monkeypatch.setattr(ra, "lan_addresses", lambda: ["192.168.1.20"])
    got = local.call("GET", "/api/v1/page_requests")[2]
    assert got["page"] == [f"http://127.0.0.1:{home.port}/", f"http://192.168.1.20:{home.port}/"]


def test_the_session_is_kept_per_port_never_a_cookie(served):
    """A cookie goes to every port of the computer; the session goes in a
    header of its own, kept by the page in its origin's - its port's -
    sessionStorage. A web page of another origin (another port too) cannot
    send that header: its preflight is never granted."""
    from dopeiptv.core import server_page
    home, _api, _host, _s = served
    status, asked = _browser_asks(home)
    home.page_keys.decide(asked["code"], True)
    status, h, body = _ask(home, "/api/page/wait", {hs.REQUEST_HEADER: asked["request"]})
    session = json.loads(body)["session"]
    assert "set-cookie" not in h and h["cache-control"] == "no-store"
    assert _ask(home, "/api/pair", {"Cookie": f"dopeiptv_page={session}"})[0] == 401, \
        "a cookie opens nothing"
    assert _ask(home, "/api/pair", {hs.SESSION_HEADER: session})[0] == 200
    status, h, _b = _ask(home, "/api/status", {
        "Origin": "http://192.168.1.20:8080", "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": hs.SESSION_HEADER.lower()}, "OPTIONS")
    assert status >= 400 and not any(k.startswith("access-control-allow") for k in h), (status, h)
    other = hs.PageKeys()
    request, code = other.ask("127.0.0.1")
    other.decide(code, True)
    assert _ask(home, "/api/pair", {hs.SESSION_HEADER: other.wait(request)})[0] == 401, \
        "another server's - another port's - session opens nothing here"
    html = server_page.render({"bg": "#101010"}, {"bg": "#ffffff"}, {})[0].decode()
    assert "sessionStorage" in html and '"X-Dopeiptv-Session"' in html
    assert "document.cookie" not in html and 'credentials: "same-origin"' not in html


def test_a_browser_s_request_and_session_are_read_as_from_outside():
    keys = hs.PageKeys()
    assert keys.wait("") is None and keys.wait(None) is None and keys.wait("a" * 32) is None
    assert keys.session_ok("") is False and keys.session_ok(["x"]) is False
    assert keys.decide(None, True) is False and keys.decide("ABCDE", True) is False


def test_nothing_secret_goes_on_a_command_line_or_in_the_log():
    """The window opens the bare address; the server's log and terminal say
    the address and the command that allows a browser - no token, no code."""
    import inspect

    from dopeiptv import headless
    from dopeiptv.ui import mw_server, nerd_settings
    src = inspect.getsource(headless.main)
    assert "page_link" not in src and '"page"]' not in src and "admin" not in src.lower()
    opener = inspect.getsource(mw_server._ServerMixin._server_open_page)
    assert 'open_url(f"http://127.0.0.1:{srv.port}/")' in opener
    assert "token" not in inspect.getsource(nerd_settings._server_card).split("def open_page")[1] \
        .split("open_btn.clicked")[0]
