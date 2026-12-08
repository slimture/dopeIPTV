"""Devices away (docs/design/remote-access.md, way A): the API answers an
address on the internet only while the person let devices away in, only
under a paired device's hidden name - a handshake without it closed before
the certificate is sent -, never pairing or /metrics from there, on a budget
of its own; /info hands a device its find secret and its addresses."""
from __future__ import annotations

import socket
import ssl
import threading

import pytest

from dopeiptv.core import home_gate, remote_find, server_identity, tls_hello
from tests.test_server_api import _Conn, _pair, served  # noqa: F401 - the fixture

pytest.importorskip("cryptography")


# -- the ClientHello's name ----------------------------------------------------------------

def _hello(name: str | None) -> bytes:
    """A real ClientHello from Python's TLS, asking for *name* (None: no SNI)."""
    a, b = socket.socketpair()
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    def go():
        try:
            ctx.wrap_socket(a, server_hostname=name).do_handshake()
        except (OSError, ssl.SSLError):
            pass
    t = threading.Thread(target=go, daemon=True)
    t.start()
    b.settimeout(5)
    data = b""
    while True:
        try:
            data += b.recv(65536)
        except TimeoutError:
            break
        try:
            tls_hello.server_name(data)
            break
        except tls_hello.Incomplete:
            continue
    a.close()
    b.close()
    t.join(5)
    return data


def test_the_name_a_client_hello_asks_for():
    data = _hello("0123456789abcdef.dopeiptv.invalid")
    assert tls_hello.server_name(data) == "0123456789abcdef.dopeiptv.invalid"
    assert tls_hello.server_name(_hello("UPPER.Example")) == "upper.example"
    # Cut short anywhere: more to come, never a wrong answer.
    for cut in (0, 1, 4, 5, 9, len(data) // 2, len(data) - 1):
        with pytest.raises(tls_hello.Incomplete):
            tls_hello.server_name(data[:cut])
    # No name, not TLS, not a ClientHello: none.
    assert tls_hello.server_name(_hello(None)) is None
    assert tls_hello.server_name(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n") is None
    assert tls_hello.server_name(b"\x16\x03\x01\x00\x05\x02\x00\x00\x01\x00") is None
    # A length that claims more than there may ever be: none, never a wait.
    assert tls_hello.server_name(b"\x16\x03\x01\x00\x10\x01\xff\xff\xff" + b"\0" * 12) is None


def test_a_device_s_find_secret_and_hidden_name():
    m = bytes(range(32))
    f = remote_find.find_secret(m, "d_0011223344556677", "a" * 64)
    assert len(f) == 32
    assert f != remote_find.find_secret(m, "d_0011223344556677", "b" * 64), "a new token"
    assert f != remote_find.find_secret(m, "d_0011223344556678", "a" * 64)
    name = remote_find.hidden_name(f)
    assert len(name) == 16 + len(remote_find.NAME_SUFFIX) and name.endswith(".dopeiptv.invalid")
    assert remote_find.name_known(name, ["x.dopeiptv.invalid", name])
    assert not remote_find.name_known(name, []) and not remote_find.name_known(None, [name])
    for who, out in (("8.8.8.8", True), ("2a00:1450:4001::1", True), ("192.168.1.2", False),
                     ("100.64.1.5", False), ("127.0.0.1", False), ("fd00::1", False),
                     ("fe80::1%eth0", False), ("::ffff:8.8.4.4", True), ("nas", False)):
        assert remote_find.outside_address(who) is out, who


class _Settings:
    def __init__(self, values=None):
        self.values = dict(values or {})

    def value(self, key, default=None):
        return self.values.get(key, default)

    def setValue(self, key, value):  # noqa: N802 - QSettings' own
        self.values[key] = value


def test_the_switch_and_the_master_are_this_computer_s():
    s = _Settings()
    assert not remote_find.remote_on(s)
    m = remote_find.master(s)
    assert len(m) == 32 and remote_find.master(s) == m, "made once, then kept"
    s.values[remote_find.K_REMOTE] = "true"
    assert remote_find.remote_on(s)
    assert remote_find.outside_port(s, 3676) == 3676
    s.values[remote_find.K_REMOTE_PORT] = "40123"
    assert remote_find.outside_port(s, 3676) == 40123
    s.values[remote_find.K_REMOTE_PORT] = "99999"
    assert remote_find.outside_port(s, 3676) == 3676
    from dopeiptv.core import backup, sync
    for key in (remote_find.K_REMOTE, remote_find.K_FIND, remote_find.K_REMOTE_PORT):
        assert not sync.syncable(key), key
        assert key in backup._LEFT_OUT, key


# -- the API from outside --------------------------------------------------------------------

def _from_outside(monkeypatch):
    """Loopback taken for an address on the internet."""
    monkeypatch.setattr(home_gate, "at_home", lambda who, own="": False)
    monkeypatch.setattr(remote_find, "outside_address", lambda who: True)


def _away(api, token, name, path="/api/v1/info", method="GET"):
    """A device away: its hidden name in TLS, the server's key by its pin."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    conn = _Conn(api.port, ctx, name)
    try:
        conn.request(method, path, headers={"Authorization": f"Bearer {token}"} if token else {})
        assert server_identity.pinned(conn.sock, api.identity.pin)
        r = conn.getresponse()
        import json
        text = r.read()
        return r.status, json.loads(text) if text else None
    finally:
        conn.close()


def _closed_before_certificate(api, name):
    """Whether a handshake asking for *name* gets no certificate at all."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with socket.create_connection(("127.0.0.1", api.port), timeout=10) as raw:
        try:
            tls = ctx.wrap_socket(raw, server_hostname=name)
        except (OSError, ssl.SSLError):
            return True
        return tls.getpeercert(binary_form=True) is None


def test_a_device_away_needs_the_switch_and_its_hidden_name(served, monkeypatch):  # noqa: F811
    _home, api, _host, settings = served
    token, did = _pair(api)
    master = remote_find.master(settings)
    # At home /info tells the device its find secret and name, the switch off.
    api.set_remote(False, master)
    status, info = _away(api, token, server_identity.server_name(api.sid))
    assert status == 200 and info["remote"]["on"] is False
    find = bytes.fromhex(info["remote"]["find"])
    name = info["remote"]["name"]
    assert name == remote_find.hidden_name(find)
    assert all(a["kind"] == "home" for a in info["remote"]["addresses"]), "no outside one while off"
    _from_outside(monkeypatch)
    # Off: an address on the internet is closed without a word.
    assert _closed_before_certificate(api, name)
    api.set_remote(True, master)
    # On: without the hidden name - none, the server's own, another's - nothing.
    for wrong in (None, server_identity.server_name(api.sid), "0" * 16 + ".dopeiptv.invalid"):
        assert _closed_before_certificate(api, wrong), wrong
    # With it, the device's own routes; never pairing nor /metrics.
    status, info = _away(api, token, name)
    assert status == 200 and info["device"]["id"] == did and info["remote"]["on"] is True
    assert _away(api, token, name, "/api/v1/pair", "POST")[0] == 403
    assert _away(api, token, name, "/metrics")[0] == 404
    assert _away(api, token, name, "/api/v1/channels")[0] == 200
    # A wrong token from outside: the internet's budget, not the home's.
    assert _away(api, "dpt1_" + "x" * 43, name)[0] == 401
    assert api.outside_limiter._failures and not api.limiter._failures
    # Revoked: its name opens nothing more.
    api.store.revoke(did)
    assert _closed_before_certificate(api, name)


def test_the_switch_off_closes_the_ipv6_door_and_a_standby_never_opens_it(served):  # noqa: F811
    _home, api, _host, settings = served
    master = remote_find.master(settings)
    api.set_remote(True, master)
    assert api.remote and api._v6 is None, "an API on loopback alone has no IPv6 door"
    api.set_remote(False, master)
    assert not api.remote


def test_a_pairing_also_from_away_turns_reaching_from_away_on(served, monkeypatch):  # noqa: F811
    import json
    import os
    import time

    from dopeiptv.core import server_pair as sp
    from dopeiptv.services import server_api as sa
    from tests.test_server_api import Client
    _home, api, _host, settings = served
    # An API on loopback alone (a standby's) is never offered it.
    assert not api.away_offered()
    assert api.new_pairing(("watch",), False, by="a test", away=True).away is False
    monkeypatch.setattr(api, "away_offered", lambda: True)
    # A code made with it that runs out turns nothing on.
    offer = api.new_pairing(("watch",), False, by="a test", away=True)
    assert offer.away is True and "away" in repr(offer)
    api.pairing.end()
    assert not remote_find.remote_on(settings) and not api.remote
    # Made with it and paired: on, as the Settings switch stores it.
    offer = api.new_pairing(("watch",), False, by="a test", away=True)
    c = Client(api)
    c.call("GET", "/api/v1/info")
    body, k_server, n_d = sp.device_request(offer.code, bytes.fromhex(api.sid), c.last_pin,
                                            {"name": "Phone", "kind": "iphone"}, rounds=1000)
    status, _h, answer = c.call("POST", "/api/v1/pair", body)
    assert status == 201, answer
    assert remote_find.remote_on(settings) and api.remote
    # A pairing without it never turns it off again.
    _pair(api, name="TV")
    assert api.remote and remote_find.remote_on(settings)
    # Asked of the API: by dopeiptvctl on the server's own computer alone,
    # never by a paired device - an admin one neither.
    doc = json.loads(open(os.path.join(api.folder, sa.LOCAL_FILE), encoding="utf-8").read())
    local = Client(api, doc["token"])
    status, _h, made = local.call("POST", "/api/v1/pairings", {"scopes": ["watch"], "away": True})
    assert status == 201 and made["away"] is True and made["expires"] > time.time()
    status, _h, err = local.call("POST", "/api/v1/pairings", {"scopes": ["watch"], "away": 1})
    assert status == 422 and err["error"]["field"] == "away"
    admin, _ = _pair(api, "admin", name="MacBook", kind="desktop")
    status, _h, err = Client(api, admin).call("POST", "/api/v1/pairings",
                                              {"scopes": ["watch"], "away": True})
    assert status == 422 and err["error"]["field"] == "away", "chosen on the server alone"
    status, _h, made = Client(api, admin).call("POST", "/api/v1/pairings", {"scopes": ["watch"]})
    assert status == 201 and made["away"] is False


def test_strangers_from_outside_never_take_the_home_s_room(served, monkeypatch):  # noqa: F811
    import time

    from dopeiptv.services import server_api as sa
    _home, api, _host, settings = served
    monkeypatch.setattr(sa, "OUTSIDE_PER_ADDRESS", 2)
    monkeypatch.setattr(sa, "HELLO_S", 3.0)
    api.set_remote(True, remote_find.master(settings))
    _from_outside(monkeypatch)
    listener = api._httpd
    held = [socket.create_connection(("127.0.0.1", api.port), timeout=5) for _ in range(2)]
    try:
        end = time.monotonic() + 5
        while listener._outside_by.get("127.0.0.1", 0) < 2 and time.monotonic() < end:
            time.sleep(0.02)
        assert listener._outside_by.get("127.0.0.1") == 2
        away = listener.turned_away
        with socket.create_connection(("127.0.0.1", api.port), timeout=5) as third:
            assert third.recv(1) == b"", "turned away unanswered"
        assert listener.turned_away == away + 1
    finally:
        for s in held:
            s.close()
    end = time.monotonic() + 5
    while listener._outside_by and time.monotonic() < end:
        time.sleep(0.02)
    assert not listener._outside_by, "each one's end counted"


def test_the_ipv6_door_answers_as_the_api_does(served):  # noqa: F811
    from dopeiptv.services import server_api as sa
    try:
        socket.socket(socket.AF_INET6).close()
        probe = socket.socket(socket.AF_INET6)
        probe.bind(("::1", 0))
        probe.close()
    except OSError:
        pytest.skip("no IPv6 here")
    _home, api, _host, _settings = served
    token, _did = _pair(api)
    v6 = sa._Listener6(("::1", 0), sa._Handler, api)
    t = threading.Thread(target=v6.serve_forever, daemon=True)
    t.start()
    try:
        assert v6.socket.getsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY) == 1
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        port = v6.server_address[1]
        with socket.create_connection(("::1", port), timeout=10) as raw:
            with ctx.wrap_socket(raw, server_hostname=server_identity.server_name(api.sid)) as tls:
                assert server_identity.pinned(tls, api.identity.pin)
                tls.sendall(b"GET /api/v1/info HTTP/1.1\r\nHost: [::1]\r\nAuthorization: Bearer "
                            + token.encode() + b"\r\nConnection: close\r\n\r\n")
                got = b""
                while chunk := tls.recv(65536):
                    got += chunk
        assert got.startswith(b"HTTP/1.1 200"), got[:80]
    finally:
        v6.shutdown()
        v6.server_close()


def test_test_away_takes_a_device_at_home_for_one_away(served, monkeypatch):  # noqa: F811
    """``--test-away``: a device at home needs its hidden name and cannot
    pair - only stricter; this computer stays home."""
    _home, api, _host, settings = served
    token, did = _pair(api)
    master = remote_find.master(settings)
    api.set_remote(False, master)
    status, info = _away(api, token, server_identity.server_name(api.sid))
    name = info["remote"]["name"]
    api.test_away = True
    api.set_remote(True, master)
    # Loopback is this computer: still home, so dopeiptvctl and the page work.
    assert api.where("127.0.0.1", "127.0.0.1") == "home"
    assert api.where("192.168.1.20", "192.168.1.10") == "outside"
    assert api.where("8.8.8.8", "192.168.1.10") == "outside"
    # A device at home taken for one away, end to end.
    monkeypatch.setattr(home_gate, "this_computer", lambda who: False)
    assert _closed_before_certificate(api, None)
    assert _closed_before_certificate(api, server_identity.server_name(api.sid))
    status, info = _away(api, token, name)
    assert status == 200 and info["device"]["id"] == did
    assert _away(api, token, name, "/api/v1/pair", "POST")[0] == 403
    # Off again: home as before.
    api.test_away = False
    assert api.where("192.168.1.20", "192.168.1.10") == "home"


def test_logos_have_a_budget_of_their_own(served, monkeypatch):  # noqa: F811
    """An app opening a few hundred channels asks for every logo at once:
    logos draw on their own budget, never the requests' nor the device's -
    and a wrong token still counts towards the lock-out."""
    from dopeiptv.services import server_api as sa
    _home, api, _host, settings = served
    token, _did = _pair(api)
    api.set_remote(True, remote_find.master(settings))
    seen = {"bucket": [], "device": 0}
    real_front = home_gate.front

    def front(*a, **k):
        seen["bucket"].append(k.get("bucket"))
        return real_front(*a, **k)
    monkeypatch.setattr(home_gate, "front", front)
    real_allow = api.devices_rate.allow

    def allow(key):
        seen["device"] += 1
        return real_allow(key)
    monkeypatch.setattr(api.devices_rate, "allow", allow)
    name = server_identity.server_name(api.sid)
    assert _away(api, token, name, "/api/v1/logos/" + "0" * 32)[0] in (404, 200)
    assert seen["bucket"][-1] is api.logo_limiter and seen["device"] == 0
    assert _away(api, token, name, "/api/v1/channels")[0] == 200
    assert seen["bucket"][-1] is None and seen["device"] == 1
    # From outside the internet's logo budget.
    status, info = _away(api, token, name)
    _from_outside(monkeypatch)
    _away(api, token, info["remote"]["name"], "/api/v1/logos/" + "0" * 32)
    assert seen["bucket"][-1] is api.outside_logo_limiter
    assert api.outside_logo_limiter.total_rate < api.logo_limiter.total_rate
    assert sa.LOGO_BURST >= 400, "a list of a few hundred channels' logos at once"
    # A wrong token on a logo: counted where the lock-out is.
    _away(api, "dpt1_" + "y" * 43, info["remote"]["name"], "/api/v1/logos/" + "0" * 32)
    assert api.outside_limiter._failures
