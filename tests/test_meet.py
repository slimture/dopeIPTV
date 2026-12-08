"""The meeting point on dopeiptv.org (core/meet.py; docs/design/remote-access.md,
section 5): what a device's find secret gives - slot, seal key - and the
server's write credential, the sealed blob, the site asked through a
stand-in for its /meet/ on 127.0.0.1 that does what the service does
(donate/meet.py on the website branch), the server keeping its slots there
(services/meet_keeper.py), the desktop reading its slot when no way answers
(core/server_link.py), and the reachability check with a name of the
server's own. No real network."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import socket
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from dopeiptv.core import build_check, home_gate, meet, offline, remote_find, site_out, sync
from dopeiptv.core import server_link as sl
from dopeiptv.services import meet_keeper as mk
from tests import test_server_api as base

served = base.served
FIND = bytes(range(32))
MASTER = bytes(range(32, 64))


class MeetSite:
    """dopeiptv.org's /meet/ on 127.0.0.1: what every request carried."""

    def __init__(self):
        #: slot -> [the credential's SHA-256, {"t", "blob"}]
        self.slots: dict[str, list] = {}
        self.seen: list[tuple[str, str, dict, bytes]] = []
        self.address = "81.2.69.160"
        self.check_on = True
        self.check_to = "127.0.0.1"
        #: The port the check connects to instead of the one asked (a test's).
        self.check_port: int | None = None
        self.check_address = "81.2.69.160"
        site = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, status, body=None):
                data = json.dumps(body or {}).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _go(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                site.seen.append((self.command, self.path,
                                  {k.lower(): v for k, v in self.headers.items()}, body))
                rest = self.path.split("/meet/", 1)[1]
                if rest == "whoami":
                    return self._send(200, {"address": site.address})
                if rest == "check":
                    if not site.check_on:
                        return self._send(503, {"error": "not here"})
                    if site.check_address is None:
                        return self._send(400, {"error": "address"})
                    d = json.loads(body)
                    return self._send(200, {"address": site.check_address,
                                            "reached": site.reach(int(d["port"]), d["name"])})
                auth = self.headers.get("X-Meet-Auth") or ""
                kept = site.slots.get(rest)
                mine = hashlib.sha256(auth.encode()).hexdigest()
                if self.command == "GET":
                    if kept is None:
                        return self._send(404, {"error": "none"})
                    return self._send(200, kept[1])
                if kept is not None and kept[0] != mine:
                    return self._send(403, {"error": "refused"})
                if self.command == "DELETE":
                    gone = site.slots.pop(rest, None) is not None
                    return self._send(200, {"deleted": gone})
                blob = json.loads(body)["blob"]
                site.slots[rest] = [mine, {"t": 1767225600, "blob": blob}]
                return self._send(200, {"t": 1767225600})

            do_GET = do_PUT = do_DELETE = do_POST = _go

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/meet/"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def reach(self, port: int, name: str) -> bool:
        """The check as the service makes it: a TLS handshake with *name*,
        no certificate looked at, nothing sent after it."""
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        try:
            with socket.create_connection((self.check_to, self.check_port or port),
                                          timeout=4) as raw:
                with ctx.wrap_socket(raw, server_hostname=name):
                    return True
        except (OSError, ssl.SSLError):
            return False

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def site(monkeypatch):
    s = MeetSite()
    monkeypatch.setattr(meet, "ENDPOINT", s.url)
    yield s
    s.close()


# -- what a find secret gives ----------------------------------------------------------------

def test_a_find_secret_gives_the_same_slot_and_key_in_every_version():
    # The Apple apps make the same: HKDF-SHA256, salt "dopeiptv remote v1".
    assert meet.slot_of(FIND) == sync.hkdf(FIND, b"dopeiptv remote v1", b"meet slot", 32).hex()
    assert meet.seal_key(FIND) == sync.hkdf(FIND, b"dopeiptv remote v1", b"meet seal", 32)
    # The vectors the Apple apps check against (find = bytes 0..31, master
    # = bytes 32..63).
    assert meet.slot_of(FIND) == "96d85c0a79edc1f41f756f60746bbf3938b661cfa74c12edc0875622b4f00dfd"
    assert meet.seal_key(FIND).hex() == \
        "84d5595b40a6a1e2fd425eba3ce18c675b4b63bcf7367892553bb98b022e7d65"
    slot = meet.slot_of(FIND)
    auth = meet.write_auth(MASTER, slot)
    assert auth == "a15a0cb015159d9bec75ba1657f9ca64a406d85c827819ff171b3db7caeb7dd0"
    assert auth != meet.write_auth(MASTER, meet.slot_of(bytes(32)))
    others = {meet.slot_of(FIND), meet.seal_key(FIND).hex(), remote_find.hidden_name(FIND)[:16],
              auth}
    assert len(others) == 4, "nothing one gives says anything of another"


def test_a_blob_opens_with_its_own_key_under_its_own_slot_and_nothing_else():
    rows = [{"kind": "ipv4", "host": "81.2.69.160", "port": 3676}]
    blob = meet.seal(FIND, 1767225600, rows)
    assert blob[0] == meet.FORMAT and len(blob) >= meet.MIN_BLOB
    assert meet.unseal(FIND, blob) == (1767225600, rows)
    assert meet.seal(FIND, 1767225600, rows) != blob, "a nonce of its own each time"
    with pytest.raises(sync.SyncError):
        meet.unseal(bytes(32), blob)        # another device's key and slot
    for i in (0, 5, len(blob) - 1):
        bad = bytearray(blob)
        bad[i] ^= 1
        with pytest.raises(sync.SyncError):
            meet.unseal(FIND, bytes(bad))
    with pytest.raises(sync.SyncError):
        meet.unseal(FIND, b"\x01" + b"\0" * 10)
    with pytest.raises(ValueError):
        meet.seal(FIND, 1, [{"kind": "ipv4", "host": "81.2.69.160", "port": 1}] * 200)


def test_what_is_inside_is_checked_too():
    def sealed(doc: bytes) -> bytes:
        from dopeiptv.core import chacha20poly1305 as aead
        nonce = b"\0" * 12
        head = bytes([meet.FORMAT])
        return head + nonce + aead.encrypt(meet.seal_key(FIND), nonce, doc,
                                           b"dopeiptv meet v1\0" + head
                                           + meet.slot_of(FIND).encode())
    for doc in (b'{"v":2,"t":1,"addresses":[]}', b'{"v":1,"t":true,"addresses":[]}',
                b'{"v":1,"t":1,"addresses":{}}', b'{"v":1,"t":0,"addresses":[]}',
                b"[1]", b"not json", b'{"v":1,"t":1,"addresses":' + b"[" * 300 + b"]" * 300 + b"}"):
        with pytest.raises(sync.SyncError):
            meet.unseal(FIND, sealed(doc))
    assert meet.unseal(FIND, sealed(b'{"v":1,"t":5,"addresses":[1,2]}')) == (5, [1, 2])


# -- the site --------------------------------------------------------------------------------

def test_the_server_writes_a_device_reads_and_another_credential_is_refused(site):
    slot = meet.slot_of(FIND)
    assert meet.get(FIND) is None
    blob = meet.seal(FIND, 10, [])
    meet.put(MASTER, slot, blob)
    assert meet.get(FIND) == blob
    with pytest.raises(sync.SyncError) as e:
        meet.put(bytes(32), slot, blob)
    assert e.value.kind == "refused"
    with pytest.raises(sync.SyncError):
        meet.delete(bytes(32), slot)
    assert meet.delete(MASTER, slot) and meet.get(FIND) is None


def test_what_the_site_gets_is_the_slot_the_credential_and_sealed_bytes(site):
    slot = meet.slot_of(FIND)
    meet.never_sent(FIND, remote_find.hidden_name(FIND))
    meet.put(MASTER, slot, meet.seal(FIND, 10, [{"kind": "home", "host": "192.168.1.2",
                                                 "port": 3676}]))
    meet.get(FIND)
    for method, path, headers, body in site.seen:
        assert path == "/meet/" + slot
        assert headers["user-agent"].startswith("dopeIPTV/")
        assert "x-dopeiptv-build" in headers
        everything = (path + json.dumps(headers)).encode() + body
        for secret in (FIND.hex(), meet.seal_key(FIND).hex(), remote_find.hidden_name(FIND),
                       MASTER.hex(), b"192.168.1.2".decode()):
            assert secret.encode() not in everything
        if method == "PUT":
            assert headers["x-meet-auth"] == meet.write_auth(MASTER, slot)
            assert set(json.loads(body)) == {"blob"}
        else:
            assert "x-meet-auth" not in headers, "a read carries no credential"


def test_whoami_and_what_it_answers_read_as_from_outside(site):
    assert meet.whoami() == "81.2.69.160"
    site.address = "2001:db8::1"
    assert meet.whoami() == "2001:db8::1"
    for said in ("example.com", "", "81.2.69.160; rm", 5):
        site.address = said
        with pytest.raises(sync.SyncError):
            meet.whoami()


def test_nothing_is_asked_from_a_modified_build_nor_anywhere_but_dopeiptv_org(site, monkeypatch):
    monkeypatch.setattr(build_check, "allowed", lambda: False)
    with pytest.raises(sync.SyncError) as e:
        meet.whoami()
    assert e.value.kind == "modified" and not site.seen
    monkeypatch.setattr(build_check, "allowed", lambda: True)
    monkeypatch.setattr(meet, "ENDPOINT", "http://dopeiptv.org/meet/")
    with pytest.raises(sync.SyncError) as e:
        meet.get(FIND)
    assert e.value.kind == "net" and not site.seen, "https alone"


def test_the_find_secret_is_never_sent_to_the_site(site, monkeypatch):
    monkeypatch.setattr(site_out, "HOSTS", {site_out.SERVICE_HOST, "127.0.0.1"})
    meet.never_sent(FIND, remote_find.hidden_name(FIND))
    with pytest.raises(sync.SyncError):
        meet._Site("x" + FIND.hex())._call("GET")
    assert not site.seen


# -- the server's slots ----------------------------------------------------------------------

def _paired(api):
    offer = api.new_pairing(("watch",), False, by="a test")
    return sl.pair(f"127.0.0.1:{api.port}", offer.code, "Laptop", rounds=1000)


def _keeper(api, settings):
    api.set_remote(True, remote_find.master(settings))
    return mk.MeetKeeper(api)


def test_the_server_keeps_each_devices_slot_up_to_date(served, site):
    _home, api, _host, settings = served
    p = _paired(api)
    keeper = _keeper(api, settings)
    assert keeper._tick() == mk.LOOK_S
    dev = api.store.get(p.device)
    find = api.find_of(dev)
    slot = meet.slot_of(find)
    assert list(site.slots) == [slot]
    t, rows = meet.unseal(find, meet.get(find))
    assert rows == api.remote_view(dev)["addresses"] and abs(t - api.clock()) < 5
    assert ("81.2.69.160" in json.dumps(rows)), "whoami's outside IPv4 named"
    writes = [s for s in site.seen if s[0] == "PUT"]
    keeper._tick()
    assert [s for s in site.seen if s[0] == "PUT"] == writes, "nothing changed: nothing written"
    api.set_remote(True, remote_find.master(settings), outside_port=40000)
    keeper._tick()
    assert len([s for s in site.seen if s[0] == "PUT"]) == len(writes) + 1, "changed: written"
    assert slot in mk.kept_slots(settings)


def test_whoami_from_inside_the_sites_network_is_no_outside_address(served, site):
    _home, api, _host, settings = served
    _paired(api)
    site.address = "192.168.20.5"
    _keeper(api, settings)._tick()
    assert api.outside_v4 is None
    assert all(r["kind"] != "ipv4" for d, _f in api.finding_devices()
               for r in api.remote_view(d)["addresses"])


def test_a_revoked_devices_slot_goes_and_turning_it_off_takes_every_slot_away(served, site):
    _home, api, _host, settings = served
    a, b = _paired(api), _paired(api)
    keeper = _keeper(api, settings)
    keeper._tick()
    assert len(site.slots) == 2
    api.revoke(a.device, api.store.get(b.device))
    keeper._tick()
    assert list(site.slots) == [meet.slot_of(api.find_of(api.store.get(b.device)))]
    clear = mk.MeetKeeper(api, clear=True)
    clear._take_all_away()
    assert not site.slots and mk.kept_slots(settings) == {}


def test_kept_slots_are_read_as_from_outside(served):
    _home, _api, _host, settings = served
    settings.values[mk.K_SLOTS] = json.dumps({"a" * 64: {"w": 5, "d": "0" * 16},
                                              "bad": {}, "b" * 64: {"w": True, "d": "x"},
                                              "c" * 64: "not a row"})
    got = mk.kept_slots(settings)
    assert got == {"a" * 64: {"w": 5, "d": "0" * 16}, "b" * 64: {"w": 0, "d": ""},
                   "c" * 64: {"w": 0, "d": ""}}
    for raw in ("[]", "not json", "x" * (mk.KEPT_MAX + 1), 5):
        settings.values[mk.K_SLOTS] = raw
        assert mk.kept_slots(settings) == {}


def test_nothing_is_kept_there_offline_or_from_a_modified_build(served, site, monkeypatch):
    _home, api, _host, settings = served
    _paired(api)
    keeper = _keeper(api, settings)
    offline.set_mode(offline.HAND)
    keeper._tick()
    offline.set_mode(offline.OFF)
    monkeypatch.setattr(build_check, "allowed", lambda: False)
    keeper._tick()
    assert not site.seen


def test_the_keeper_runs_only_while_devices_away_are_let_in_and_not_for_a_loopback_api(served):
    _home, api, _host, settings = served
    api.set_remote(True, remote_find.master(settings))
    assert api.meet is None, "an API on loopback alone keeps no slot"


# -- the desktop reads its slot when no way answers -------------------------------------------

def _from_outside(monkeypatch):
    monkeypatch.setattr(home_gate, "at_home", lambda who, own="": False)
    monkeypatch.setattr(remote_find, "outside_address", lambda who: True)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_away_with_every_address_stale_the_meeting_point_finds_the_server(served, site,
                                                                           monkeypatch):
    _home, api, _host, settings = served
    sl._forget_ways()
    p = _paired(api)
    api.set_remote(True, remote_find.master(settings))
    dev = api.store.get(p.device)
    find = api.find_of(dev)
    name = remote_find.hidden_name(find)
    stale = dataclasses.replace(p, port=_free_port(),
                                away=sl.Away(name, (("ipv4", "127.0.0.1", _free_port()),),
                                             find, t=1000))
    meet.put(api.meet_master(), meet.slot_of(find),
             meet.seal(find, 2000, [{"kind": "ipv4", "host": "127.0.0.1", "port": api.port}]))
    _from_outside(monkeypatch)
    assert sl.status(stale).total >= 1, "found through the meeting point"
    assert sl.where(stale) == "away"
    reads = [s for s in site.seen if s[0] == "GET"]
    assert len(reads) == 1
    sl._forget_ways()
    sl._MET_ASKED[stale.sid] = 1e18     # asked a moment ago
    with pytest.raises(sl.LinkError):
        sl.status(stale)
    assert len([s for s in site.seen if s[0] == "GET"]) == 1, "not asked again so soon"
    sl._forget_ways()


def test_an_older_blob_than_the_server_said_is_not_taken(served, site, monkeypatch):
    _home, api, _host, settings = served
    sl._forget_ways()
    p = _paired(api)
    api.set_remote(True, remote_find.master(settings))
    find = api.find_of(api.store.get(p.device))
    stale = dataclasses.replace(p, port=_free_port(),
                                away=sl.Away(remote_find.hidden_name(find), (), find, t=5000))
    meet.put(api.meet_master(), meet.slot_of(find),
             meet.seal(find, 4000, [{"kind": "ipv4", "host": "127.0.0.1", "port": api.port}]))
    _from_outside(monkeypatch)
    with pytest.raises(sl.LinkError):
        sl.status(stale)
    sl._forget_ways()


def test_offline_or_without_its_find_secret_the_meeting_point_is_not_asked(served, site,
                                                                          monkeypatch):
    _home, api, _host, settings = served
    sl._forget_ways()
    p = _paired(api)
    gone = dataclasses.replace(p, port=_free_port(),
                               away=sl.Away(remote_find.hidden_name(FIND), (), b"", t=1))
    with pytest.raises(sl.LinkError):
        sl.status(gone)
    offline.set_mode(offline.HAND)
    with pytest.raises(sl.LinkError):
        sl.status(dataclasses.replace(gone, away=dataclasses.replace(gone.away, find=FIND)))
    offline.set_mode(offline.OFF)
    assert not site.seen
    sl._forget_ways()


def test_the_find_secret_is_kept_with_the_pairing_and_read_back(served):
    _home, api, _host, settings = served
    p = _paired(api)
    api.set_remote(True, remote_find.master(settings))
    got = sl.learn(p)
    assert got.away is not None and got.away.find == api.find_of(api.store.get(p.device))
    assert got.away.t > 0 and FIND.hex() not in repr(got)
    sl.save(settings, got)
    back = sl.load(settings)
    assert back.away == got.away and back.away.find == got.away.find
    assert got.away.find.hex() in site_out._never, "kept from dopeiptv.org"


# -- the check ---------------------------------------------------------------------------------

def test_the_check_reaches_the_server_with_a_name_of_its_own_and_nothing_more(served, site,
                                                                             monkeypatch):
    _home, api, _host, settings = served
    api.set_remote(True, remote_find.master(settings))
    _from_outside(monkeypatch)
    address, reached, port = api.reach_check()
    assert reached and address == "81.2.69.160" and port == api.port
    assert not api.check_names(), "its name gone with it"
    assert not site.reach(api.port, meet.check_name()), "another name: closed"
    name = api.check_name()
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    with socket.create_connection(("127.0.0.1", api.port), timeout=4) as raw:
        with ctx.wrap_socket(raw, server_hostname=name) as tls:
            try:
                tls.sendall(b"GET /api/v1/info HTTP/1.1\r\nHost: x\r\n\r\n")
                answer = tls.recv(100)
            except (ConnectionError, ssl.SSLError):
                answer = b""
            assert answer == b"", "no request read on the check's name: closed"


def test_what_the_check_says(served, site, monkeypatch):
    _home, api, _host, settings = served
    api.set_remote(True, remote_find.master(settings))
    site.check_on = False
    with pytest.raises(sync.SyncError) as e:
        api.reach_check()
    assert e.value.kind == "off"
    site.check_on, site.check_address = True, None
    with pytest.raises(sync.SyncError) as e:
        api.reach_check()
    assert e.value.kind == "inside"
    site.check_address = "81.2.69.160"
    site.check_port = _free_port()      # nothing listens there: not reached
    _address, reached, _port = api.reach_check()
    assert not reached
    body = json.loads(next(s[3] for s in site.seen if s[1].endswith("/check")))
    assert set(body) == {"port", "name"} and body["name"].endswith(".dopeiptv.invalid")
    assert body["name"] not in api.hidden_names()
