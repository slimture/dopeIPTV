"""Nerd's advanced network options: own DNS (DNS over HTTPS), low latency
for live, an IP version per source and a pinned certificate - each off by
default and changing nothing while off. Fake servers on this computer
stand in for the DNS server, the provider (http) and a home server (https,
a certificate made for the test by the openssl command); where ffmpeg and
libmpv are installed, the real player and recorder go through the bridge."""
from __future__ import annotations

import json
import shutil
import socket
import ssl
import struct
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from dopeiptv.core import cert_pin, dest_guard, doh, live_latency, nerd, net_adapter, net_bridge, net_route
from dopeiptv.core.net_route import Route

TS = (Path(__file__).parent / "data" / "tiny.ts").read_bytes()


class S(dict):
    def value(self, key, default=None):
        return self.get(key, default)

    def setValue(self, key, value):
        self[key] = value


def on(**kw) -> nerd.Nerd:
    return nerd.Nerd(S(nerd_enabled="true", **kw))


_PEER_REFUSAL = dest_guard.peer_refusal


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    # The test machine's own proxy would take the requests made here.
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(k, raising=False)
    # The servers here are on this computer under names own DNS gives them
    # (provider.example -> 127.0.0.1): exactly what core/dest_guard.py
    # refuses a real source, so it is set aside for these tests -
    # test_own_dns_that_answers_this_computer_is_refused checks it here.
    monkeypatch.setattr(dest_guard, "peer_refusal", lambda host, peer: "")
    doh.clear_cache()
    yield
    nerd.install(None)
    doh.clear_cache()


# -- fake servers ---------------------------------------------------------------

def _answer(query: bytes, names: dict[str, list[str]], ttl: int = 300) -> bytes:
    qid = struct.unpack("!H", query[:2])[0]
    off, labels = 12, []
    while query[off]:
        n = query[off]
        labels.append(query[off + 1:off + 1 + n].decode())
        off += 1 + n
    qtype = struct.unpack("!H", query[off + 1:off + 3])[0]
    question = query[12:off + 5]
    name = ".".join(labels).lower()
    if name not in names:
        return struct.pack("!HHHHHH", qid, 0x8183, 1, 0, 0, 0) + question
    fam = socket.AF_INET if qtype == doh.A else socket.AF_INET6
    ips = [ip for ip in names[name] if (":" in ip) == (fam == socket.AF_INET6)]
    # A CNAME first, then the addresses - as a recursive server answers.
    body = struct.pack("!HHHIH", 0xC00C, doh.CNAME, 1, ttl, 2) + b"\xc0\x0c"
    for ip in ips:
        raw = socket.inet_pton(fam, ip)
        body += struct.pack("!HHHIH", 0xC00C, qtype, 1, ttl, len(raw)) + raw
    return struct.pack("!HHHHHH", qid, 0x8180, 1, 1 + len(ips), 0, 0) + question + body


class FakeDoh:
    """A DNS-over-HTTPS server (plain http here) that knows *names*."""

    def __init__(self, names: dict[str, list[str]], down: bool = False, ttl: int = 300):
        self.names, self.asked, self.down, self.ttl = names, [], down, ttl
        me = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                from urllib.parse import parse_qs, urlsplit
                u = urlsplit(self.path)
                q = parse_qs(u.query)
                if me.down:
                    self.send_response(503)
                    self.end_headers()
                    return
                if u.path.endswith("/resolve"):
                    name, kind = q["name"][0], q["type"][0]
                    me.asked.append((name, kind))
                    qtype = doh.A if kind == "A" else doh.AAAA
                    ips = [ip for ip in me.names.get(name, []) if (":" in ip) == (qtype == doh.AAAA)]
                    body = json.dumps({"Status": 0 if name in me.names else 3,
                                       "Answer": [{"name": name, "type": qtype, "TTL": me.ttl, "data": ip}
                                                  for ip in ips]}).encode()
                    kind_hdr = "application/dns-json"
                else:
                    import base64
                    raw = base64.urlsafe_b64decode(q["dns"][0] + "==")
                    body = _answer(raw, me.names, me.ttl)
                    me.asked.append(("wire", raw))
                    kind_hdr = "application/dns-message"
                self.send_response(200)
                self.send_header("Content-Type", kind_hdr)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/dns-query"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class Origin:
    """Serves the test clip over http, or https with *cert*; records each
    request's Host header and the TLS server name it came with. *redirect*:
    sends every request on there (a panel to its load balancer)."""

    def __init__(self, cert: tuple[str, str] | None = None, redirect: str | None = None):
        self.requests: list[dict] = []
        self.sni: list[str | None] = []
        self.redirect = redirect
        me = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                me.requests.append({"path": self.path, "host": self.headers.get("Host")})
                if me.redirect:
                    self.send_response(302)
                    self.send_header("Location", me.redirect + self.path)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "video/mp2t")
                self.send_header("Content-Length", str(len(TS)))
                self.end_headers()
                try:
                    self.wfile.write(TS)
                except OSError:
                    pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        if cert is not None:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(*cert)

            def sni(_sock, name, _ctx):
                me.sni.append(name)
            ctx.sni_callback = sni
            self.httpd.socket = ctx.wrap_socket(self.httpd.socket, server_side=True)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def servers():
    made = []

    def make(kind, *a, **kw):
        s = kind(*a, **kw)
        made.append(s)
        return s
    yield make
    for s in made:
        s.close()


@pytest.fixture
def at_home(monkeypatch):
    """The test's servers, all on 127.0.0.1 under names the fake DNS gives,
    stand for servers of the home network: the bridge's guard
    (core/net_bridge.Policy) never lets a public name reach this computer."""
    from dopeiptv.core import dest_guard

    def place(address):
        return dest_guard.HOME if address == "127.0.0.1" else dest_guard.ip_kind(address)
    monkeypatch.setattr(net_bridge, "place_of", place)


def _make_cert(tmp: Path, name: str, tag: str) -> tuple[str, str]:
    if shutil.which("openssl") is None:
        pytest.skip("no openssl command to make a test certificate")
    cert, key = tmp / f"{tag}.pem", tmp / f"{tag}.key"
    r = subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                        "-nodes", "-keyout", str(key), "-out", str(cert), "-days", "3",
                        "-subj", f"/CN={name}/O=Home server {tag}",
                        "-addext", f"subjectAltName=DNS:{name},IP:127.0.0.1"],
                       capture_output=True, timeout=30)
    if r.returncode:
        pytest.skip(f"openssl could not make a certificate: {r.stderr[-200:]!r}")
    return str(cert), str(key)


def _make_ca(tmp: Path) -> tuple[str, str]:
    """A certificate authority of the test's own (its certificate, its key)."""
    if shutil.which("openssl") is None:
        pytest.skip("no openssl command to make a test authority")
    cnf, pem, key = tmp / "ca.cnf", tmp / "ca.pem", tmp / "ca.key"
    cnf.write_text("[req]\ndistinguished_name = dn\nprompt = no\nx509_extensions = v3_ca\n"
                   "[dn]\nCN = dopeIPTV test authority\n"
                   "[v3_ca]\nbasicConstraints = critical,CA:TRUE\n"
                   "keyUsage = critical,keyCertSign,cRLSign\nsubjectKeyIdentifier = hash\n"
                   "authorityKeyIdentifier = keyid:always\n", encoding="utf-8")
    r = subprocess.run(["openssl", "req", "-x509", "-new", "-newkey", "ec", "-pkeyopt",
                        "ec_paramgen_curve:prime256v1", "-nodes", "-keyout", str(key), "-out", str(pem),
                        "-days", "3", "-config", str(cnf)], capture_output=True, timeout=30)
    if r.returncode:
        pytest.skip(f"openssl could not make a test authority: {r.stderr[-200:]!r}")
    return str(pem), str(key)


def _make_signed(tmp: Path, ca: tuple[str, str], name: str, tag: str) -> tuple[str, str]:
    """A certificate for *name* signed by the test's authority *ca*."""
    cert, key, csr, ext = (tmp / f"{tag}.pem", tmp / f"{tag}.key", tmp / f"{tag}.csr",
                           tmp / f"{tag}.ext")
    ext.write_text("basicConstraints = critical,CA:FALSE\nkeyUsage = critical,digitalSignature\n"
                   f"extendedKeyUsage = serverAuth\nsubjectAltName = DNS:{name}\n"
                   "subjectKeyIdentifier = hash\nauthorityKeyIdentifier = keyid,issuer\n",
                   encoding="utf-8")
    for cmd in (["openssl", "req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                 "-nodes", "-keyout", str(key), "-out", str(csr), "-subj", f"/CN={name}"],
                ["openssl", "x509", "-req", "-in", str(csr), "-CA", ca[0], "-CAkey", ca[1],
                 "-CAcreateserial", "-out", str(cert), "-days", "3", "-extfile", str(ext)]):
        r = subprocess.run(cmd, capture_output=True, timeout=30)
        if r.returncode:
            pytest.skip(f"openssl could not sign a test certificate: {r.stderr[-200:]!r}")
    return str(cert), str(key)


def _fp(cert: tuple[str, str]) -> str:
    return cert_pin.fingerprint(ssl.PEM_cert_to_DER_cert(Path(cert[0]).read_text(encoding="utf-8")))


# -- DNS over HTTPS -------------------------------------------------------------------

def test_wire_query_and_answer_with_a_cname_and_compression():
    q = doh.build_query("Provider.Example", doh.A)
    assert q[:4] == b"\x00\x00\x01\x00" and b"\x08Provider\x07Example\x00" in q
    ans = _answer(doh.build_query("provider.example", doh.A), {"provider.example": ["198.51.100.7", "2001:db8::7"]})
    assert doh.parse_response(ans, doh.A) == (["198.51.100.7"], 300, 0)
    ans6 = _answer(doh.build_query("provider.example", doh.AAAA), {"provider.example": ["2001:db8::7"]})
    assert doh.parse_response(ans6, doh.AAAA)[0] == ["2001:db8::7"]
    nx = _answer(doh.build_query("gone.example", doh.A), {})
    assert doh.parse_response(nx, doh.A) == ([], doh.MAX_TTL, doh.NXDOMAIN)
    with pytest.raises(ValueError):
        doh.parse_response(ans[:20], doh.A)
    with pytest.raises(ValueError):
        doh.build_query("a..b", doh.A)


def test_json_answers():
    obj = {"Status": 0, "Answer": [{"type": 5, "data": "cdn.example."},
                                   {"type": 1, "TTL": 42, "data": "203.0.113.9"},
                                   {"type": 1, "TTL": 99, "data": "not an ip"}]}
    assert doh.parse_json(obj, doh.A) == (["203.0.113.9"], 42, 0)
    assert doh.parse_json({"Status": 3}, doh.A) == ([], doh.MAX_TTL, 3)


def test_presets_are_addressed_by_ip_and_a_custom_one_must_be_a_web_address():
    for servers in doh.PRESETS.values():
        assert all(net_route.is_ip(s.split("/")[2]) and s.startswith("https://") for s in servers)
    assert doh.servers_for("custom", "https://dns.example/dns-query") == ("https://dns.example/dns-query",)
    assert doh.servers_for("custom", "dns.example") == ()
    assert doh.servers_for("off") == () and doh.servers_for("") == ()
    assert doh.label("quad9") == "Quad9" and doh.label("custom", "https://dns.example/q") == "dns.example"


def test_answers_are_kept_for_their_ttl_and_the_next_server_is_asked(servers, monkeypatch):
    dead = servers(FakeDoh, {}, down=True)
    good = servers(FakeDoh, {"provider.example": ["192.0.2.10"]}, ttl=120)
    r = doh.Resolver((dead.url, good.url))
    assert r.query("provider.example", doh.A) == ["192.0.2.10"]
    assert r.query("provider.example", doh.A) == ["192.0.2.10"]
    assert len(good.asked) == 1                         # the second came from the cache
    clock = [time.monotonic() + 121]
    monkeypatch.setattr(doh.time, "monotonic", lambda: clock[0])
    r.query("provider.example", doh.A)
    assert len(good.asked) == 2                         # its TTL ran out
    assert r.query("nothing.example", doh.A) == []      # no such name: none, not an error
    dead2 = servers(FakeDoh, {}, down=True)
    with pytest.raises(doh.DohError) as e:
        doh.Resolver((dead2.url,)).query("provider.example", doh.A)
    assert "HTTP 503" in str(e.value)


def test_the_json_api_is_asked_by_name(servers):
    srv = servers(FakeDoh, {"provider.example": ["192.0.2.11"]})
    url = srv.url.replace("/dns-query", "/resolve")
    assert doh.Resolver((url,)).query("provider.example", doh.A) == ["192.0.2.11"]
    assert srv.asked == [("provider.example", "A")]


# -- the route ----------------------------------------------------------------------

def test_nothing_changes_while_nerd_is_off_or_nothing_is_set():
    off = nerd.Nerd(S(nerd_enabled="false", nerd_dns="cloudflare"))
    assert net_route.route_for({"dns": "google", "ip_family": "ipv6"}, off) is net_route.INACTIVE
    assert not net_route.route_for({}, on()).active
    assert net_adapter.getter(net_route.route_for({}, on())) is not None
    import requests
    s = requests.Session()
    before = dict(s.adapters)
    assert net_adapter.mount(s, net_route.route_for({}, on())) is False
    assert s.adapters == before


def test_a_sources_own_choice_wins_over_the_nerd_page():
    n = on(nerd_dns="cloudflare", nerd_dns_fallback="true", nerd_ip_family="ipv4")
    r = net_route.route_for({}, n)
    assert r.servers == doh.PRESETS["cloudflare"] and r.dns_label == "Cloudflare" and r.fallback
    assert net_route.route_for({"dns": "off"}, n).servers == ()
    assert net_route.route_for({"dns": "quad9"}, n).servers == doh.PRESETS["quad9"]
    own = net_route.route_for({"dns": "custom", "dns_url": "https://dns.example/dns-query"}, n)
    assert own.servers == ("https://dns.example/dns-query",) and own.dns_label == "dns.example"
    assert net_route.route_for({"ip_family": "prefer6"}, n).family == "prefer6"
    assert net_route.route_for({"ip_family": "bogus"}, n).family == ""
    pin = cert_pin.pin_options("NAS.example", 8443, "AB" * 32)
    assert net_route.route_for(pin, n).pin("nas.example", 8443) == "ab" * 32
    assert net_route.route_for(pin, n).pin("nas.example", 443) is None


def test_ip_versions_in_order():
    assert Route(family="ipv4").families() == [socket.AF_INET]
    if socket.has_ipv6:
        assert Route(family="ipv6").families() == [socket.AF_INET6]
        assert Route(family="prefer6").families() == [socket.AF_INET6, socket.AF_INET]
        assert Route(servers=("x",)).families() == [socket.AF_INET, socket.AF_INET6]
        assert Route(servers=("x",), default_family="ipv6").families() == [socket.AF_INET6]


def test_which_hosts_a_route_changes():
    dns = Route(servers=("https://1.1.1.1/dns-query",))
    assert dns.changes("provider.example", 80)
    assert not dns.changes("nas.local", 80) and not dns.changes("vuduo2", 80)    # the home network's names
    assert not dns.changes("93.184.215.14", 80) and not dns.changes("localhost", 80)
    assert dns.bridges("http", "93.184.215.14", 80)       # it may send the player on to names
    assert not dns.bridges("http", "127.0.0.1", 80) and not dns.bridges("http", "192.168.1.5", 80)
    fam = Route(family="ipv4")
    assert fam.changes("nas.local", 80) and fam.bridges("http", "192.168.1.5", 80)
    pinned = Route(pins=(("nas.example", 8443, "ab" * 32),))
    assert pinned.changes("nas.example", 8443, "https") and not pinned.changes("nas.example", 8443, "http")
    assert pinned.bridges("https", "nas.example", 8443) and not pinned.bridges("https", "other.example", 443)


def test_own_dns_fails_clearly_and_the_system_only_takes_over_when_allowed(servers, monkeypatch):
    dead = servers(FakeDoh, {}, down=True)
    asked = []
    monkeypatch.setattr(net_route.socket, "getaddrinfo",
                        lambda h, p, f, t: asked.append(h) or [(f, t, 6, "", ("127.0.0.1", p))])
    strict = Route(servers=(dead.url,), dns_label="Mine")
    with pytest.raises(doh.DohError) as e:
        net_route.open_connection(strict, "provider.example", 9, 2)
    assert "Mine did not answer" in str(e.value) and "system's DNS is not used" in str(e.value)
    assert "provider.example" not in asked              # nothing leaked to the system
    srv = servers(Origin)
    lenient = Route(servers=(dead.url,), fallback=True)
    sock = net_route.open_connection(lenient, "provider.example", srv.port, 2)
    sock.close()
    assert "provider.example" in asked


def test_a_name_the_server_does_not_know(servers):
    srv = servers(FakeDoh, {})
    with pytest.raises(doh.DohError) as e:
        net_route.open_connection(Route(servers=(srv.url,), dns_label="Mine"), "gone.example", 80, 2)
    assert e.value.missing and "Mine knows no address" in str(e.value)


# -- the app's own requests -----------------------------------------------------------

def test_requests_connect_to_the_address_own_dns_gives_and_keep_the_name(servers):
    import requests
    dns = servers(FakeDoh, {"provider.example": ["127.0.0.1"]})
    origin = servers(Origin)
    s = requests.Session()
    assert net_adapter.mount(s, Route(servers=(dns.url,)))
    r = s.get(f"http://provider.example:{origin.port}/player_api.php", timeout=5)
    assert r.status_code == 200 and r.content == TS
    assert origin.requests[0]["host"] == f"provider.example:{origin.port}"
    assert any(a[0] == "wire" for a in dns.asked)


def test_own_dns_that_answers_this_computer_is_refused(servers, monkeypatch):
    """A name of the internet that own DNS answers with this computer's
    address (DNS rebinding, by the provider's own DNS) is not connected to:
    not a byte reaches the service there."""
    import requests
    monkeypatch.setattr(dest_guard, "peer_refusal", _PEER_REFUSAL)
    dns = servers(FakeDoh, {"provider.example": ["127.0.0.1"]})
    origin = servers(Origin)
    s = requests.Session()
    assert net_adapter.mount(s, Route(servers=(dns.url,)))
    with pytest.raises(requests.exceptions.ConnectionError):
        s.get(f"http://provider.example:{origin.port}/player_api.php", timeout=5)
    assert origin.requests == []


def test_a_pinned_certificate_and_only_that_one(servers, tmp_path):
    import requests
    cert = _make_cert(tmp_path, "nas.example", "a")
    other = _make_cert(tmp_path, "nas.example", "b")
    dns = servers(FakeDoh, {"nas.example": ["127.0.0.1"]})
    home = servers(Origin, cert)
    url = f"https://nas.example:{home.port}/api/serverinfo"
    plain = requests.Session()
    net_adapter.mount(plain, Route(servers=(dns.url,)))
    with pytest.raises(requests.exceptions.SSLError):   # not trusted, and not switched off
        plain.get(url, timeout=5)
    good = requests.Session()
    net_adapter.mount(good, Route(servers=(dns.url,), pins=(("nas.example", home.port, _fp(cert)),)))
    assert good.get(url, timeout=5).content == TS
    assert home.sni[-1] == "nas.example"                # the name went in the handshake
    wrong = requests.Session()
    net_adapter.mount(wrong, Route(servers=(dns.url,), pins=(("nas.example", home.port, _fp(other)),)))
    cert_pin.clear_mismatch("nas.example", home.port)
    with pytest.raises(requests.exceptions.SSLError):
        wrong.get(url, timeout=5)
    assert cert_pin.mismatch("nas.example", home.port) == _fp(cert)


def test_a_pin_holds_through_a_proxy_too(servers, tmp_path):
    import requests
    cert = _make_cert(tmp_path, "127.0.0.1", "p")
    home = servers(Origin, cert)
    proxy = net_bridge.Bridge(Route())                 # a plain CONNECT proxy
    try:
        s = requests.Session()
        net_adapter.mount(s, Route(pins=(("127.0.0.1", home.port, _fp(cert)),)))
        r = s.get(f"https://127.0.0.1:{home.port}/x", timeout=5,
                  proxies={"https": proxy.address, "http": proxy.address})
        assert r.content == TS and proxy.served == 1
    finally:
        proxy.close()


@pytest.mark.parametrize("whose", ["nerd", "source"])
def test_the_player_compares_a_pin_behind_the_persons_proxy_too(servers, tmp_path, at_home,
                                                               monkeypatch, whose):
    """A pinned source behind Nerd's proxy or its own: the player reads the
    pinned host through an alias of the route's bridge, which goes on
    through that proxy and compares the pin on the stream's connection, as
    a recording does (core/nerd.py player_route, net_bridge.route_bridge's
    *upstream*) - the proxy no longer takes the pin out of it."""
    monkeypatch.setattr(net_bridge, "_bridges", type(net_bridge._bridges)())
    cert = _make_cert(tmp_path, "nas.example", "pp")
    other = _make_cert(tmp_path, "nas.example", "po")
    home = servers(Origin, cert)
    dns = servers(FakeDoh, {"nas.example": ["127.0.0.1"]})
    # The person's proxy: CONNECT, finding the name as a proxy does.
    proxy = net_bridge.Bridge(Route(servers=(dns.url,)))
    url = f"https://nas.example:{home.port}/live/u/p/1.ts"
    try:
        for fp, ok in ((_fp(cert), True), (_fp(other), False)):
            source = {**cert_pin.pin_options("nas.example", home.port, fp)}
            n = on(nerd_proxy=proxy.address) if whose == "nerd" else on()
            if whose == "source":
                source["proxy"] = proxy.address
            px, pinned = n.player_route(source, url)
            bridge = net_bridge.bridge_at(px)
            assert pinned and bridge is not None and bridge.route.pin("nas.example", home.port)
            assert bridge._up is not None and bridge._up.port == proxy.port
            core = object.__new__(type("Core", (), {}))
            nerd._alias_for(core, source, url, pinned, px)
            alias = nerd.opened_for(core, url)
            assert urlsplit_host(alias).endswith(".stream.invalid")
            served = proxy.served
            answer = _through(bridge, alias)
            assert answer.startswith("HTTP/1.0 200" if ok else "HTTP/1.1 502") \
                or (ok and answer.startswith("HTTP/1.1 200")), answer
            assert proxy.served > served                # through the person's proxy
            nerd._forget_alias(id(core))
    finally:
        proxy.close()


def test_an_ip_version_of_the_sources_own(servers, monkeypatch):
    import requests
    origin = servers(Origin)
    families = []
    real = net_route._system

    def system(host, port, fam):
        families.append(fam)
        return real("127.0.0.1", port, fam) if fam == socket.AF_INET else []
    monkeypatch.setattr(net_route, "_system", system)
    s = requests.Session()
    net_adapter.mount(s, Route(family="prefer6"))
    assert s.get(f"http://provider.example:{origin.port}/", timeout=5).status_code == 200
    expected = [socket.AF_INET6, socket.AF_INET] if socket.has_ipv6 else [socket.AF_INET]
    assert families == expected                         # IPv6 asked first, IPv4 then


def test_make_client_mounts_the_route_and_hands_it_to_the_guide():
    from dopeiptv.providers.client import make_client
    nerd.install(S(nerd_enabled="true", nerd_dns="quad9"))
    c = make_client({"kind": "m3u", "server": "http://provider.example/list.m3u"})
    assert c.net_route.servers == doh.PRESETS["quad9"]
    assert type(c.session.get_adapter("https://provider.example/")).__name__ == "NetAdapter"
    nerd.install(S(nerd_enabled="false", nerd_dns="quad9"))
    c = make_client({"kind": "m3u", "server": "http://provider.example/list.m3u"})
    assert not c.net_route.active
    # The app's own adapter on requests' (core/_lazy_requests.py): no route.
    assert type(c.session.get_adapter("https://provider.example/")).__name__ == "CappedAdapter"


def test_a_settings_change_reaches_the_clients_session():
    import requests
    s = requests.Session()
    net_adapter.remount(s, Route())                     # nothing there: nothing done
    assert type(s.get_adapter("https://x/")).__name__ == "HTTPAdapter"
    net_adapter.remount(s, Route(family="ipv4"))
    assert type(s.get_adapter("https://x/")).__name__ == "NetAdapter"
    net_adapter.remount(s, Route())                     # off again: no route's adapter
    assert type(s.get_adapter("http://x/")).__name__ == "CappedAdapter"


def test_a_restore_shows_a_trusted_certificate_and_an_own_dns_server():
    from dopeiptv.core import backup
    b = backup.Backup(kind="full", sources=[{"name": "NAS", "options": {"dns_url": "https://dns.example/q",
                                                          **cert_pin.pin_options("nas.example", 443, "ab" * 32)}}])
    assert backup.risky_sources(b) == [("NAS", ["dns_url", "cert_pin"])]


def test_the_rewind_buffers_connection_takes_the_route(monkeypatch):
    from dopeiptv.core import dvr_ingest, http_login
    seen = {}

    def fake(url, getter=None, **kw):
        seen["getter"] = getter
        return None
    monkeypatch.setattr(http_login, "get_with_login", fake)
    nerd.install(S(nerd_enabled="true"))
    nerd.set_source({"kind": "xtream", "options": {"ip_family": "ipv4"}})
    dvr_ingest.Ingest._default_open("http://provider.example/live/1.ts")
    assert seen["getter"] is not None and seen["getter"].__self__ is net_adapter.session_for(
        net_route.route_for(nerd.source()))
    nerd.set_source({"kind": "xtream", "options": {}})
    dvr_ingest.Ingest._default_open("http://provider.example/live/1.ts")
    assert seen["getter"] is None                       # as before: requests.get
    nerd.set_source(None)


# -- the certificate --------------------------------------------------------------------

def test_reading_a_certificate(tmp_path):
    cert, _key = _make_cert(tmp_path, "nas.example", "r")
    info = cert_pin.parse(ssl.PEM_cert_to_DER_cert(Path(cert).read_text(encoding="utf-8")))
    assert info.subject == {"CN": "nas.example", "O": "Home server r"} and info.self_signed
    assert info.names == ["nas.example", "127.0.0.1"]
    assert info.not_before is not None and info.not_after is not None
    assert 2 * 86400 < (info.not_after - info.not_before).total_seconds() <= 3 * 86400 + 60
    assert not info.expired()
    assert cert_pin.read(b"\x30\x03\x02\x01\x00").sha256 == cert_pin.fingerprint(b"\x30\x03\x02\x01\x00")


def test_fingerprints_written_any_way_and_the_pin_in_a_sources_options():
    fp = "ab" * 32
    assert cert_pin.normal(cert_pin.pretty(fp)) == fp == cert_pin.normal(fp.upper())
    assert cert_pin.normal("AB:CD") == "" and cert_pin.normal("zz" * 32) == ""
    opts = cert_pin.pin_options("nas.example", 8443, cert_pin.pretty(fp))
    assert opts == {"cert_pin": fp, "cert_pin_for": "nas.example:8443"}
    assert cert_pin.pin_of(opts) == ("nas.example", 8443, fp)
    assert cert_pin.pin_of(cert_pin.pin_options("::1", 443, fp)) == ("::1", 443, fp)
    assert cert_pin.pin_of({"cert_pin": fp}) is None
    assert cert_pin.host_port("https://NAS.example/x") == ("nas.example", 443)
    assert cert_pin.host_port("http://nas.example/") is None


def test_the_check_says_matches_changed_or_not_trusted(servers, tmp_path):
    cert = _make_cert(tmp_path, "127.0.0.1", "c")
    home = servers(Origin, cert)
    url = f"https://127.0.0.1:{home.port}/"
    ok = cert_pin.check(url, ("127.0.0.1", home.port, _fp(cert)))
    assert ok.state == "ok" and ok.key == "nerd_ck_pin_ok" and "SHA-256" in ok.detail
    changed = cert_pin.check(url, ("127.0.0.1", home.port, "00" * 32))
    assert changed.state == "fail" and changed.key == "nerd_ck_pin_changed"
    untrusted = cert_pin.check(url, None)
    assert untrusted.state == "warn" and untrusted.key == "nerd_ck_pin_untrusted"
    assert cert_pin.check("http://127.0.0.1/", None).key == "nerd_ck_pin_plain"


# -- the bridge: the player and recordings -----------------------------------------------

def test_a_proxys_request_goes_on_as_the_server_takes_it():
    host, port, head = net_bridge.origin_head(
        "GET", "http://provider.example:8080/live/1.ts?x=1", "HTTP/1.1",
        b"User-Agent: Lavf\r\nHost: provider.example:8080\r\nProxy-Connection: keep-alive\r\nConnection: keep-alive")
    assert (host, port) == ("provider.example", 8080)
    assert head == (b"GET /live/1.ts?x=1 HTTP/1.1\r\nUser-Agent: Lavf\r\nHost: provider.example:8080\r\n"
                    b"Connection: close\r\n\r\n")
    with pytest.raises(net_bridge.Refused):
        net_bridge.origin_head("GET", "/", "HTTP/1.1", b"Host: 127.0.0.1")
    assert net_bridge.split_target("[::1]:8443", 443) == ("::1", 8443)


def _is_the_bridge(px: str) -> bool:
    """A bridge's address as the player is handed it: on this computer,
    with the bridge's key as the proxy's login."""
    from urllib.parse import urlsplit
    u = urlsplit(px)
    return (u.scheme == "http" and u.hostname == "127.0.0.1" and bool(u.port)
            and u.username == net_bridge.USER and len(u.password or "") >= 24)


def _bridge_at(px: str) -> net_bridge.Bridge:
    found = [b for b in net_bridge._bridges.values() if b.address == px]
    assert len(found) == 1, px
    return found[0]


def test_the_player_is_pointed_at_the_bridge_only_where_the_route_changes_something():
    """The route's bridge where the route changes something; for any other
    stream of a source on the internet the guard's bridge (no route of its
    own), Nerd or not - through Nerd's proxy where it takes the stream; for
    this computer's servers, a source at home and what is no http none."""
    n = on(nerd_dns="cloudflare")
    nerd.install(n.s)
    px = n.stream_options({}, "http://provider.example/live/1.ts")["http-proxy"]
    assert _is_the_bridge(px) and _bridge_at(px).route.servers
    assert n.stream_options({}, "http://127.0.0.1:5000/dvr/abc")["http-proxy"] == ""
    assert n.stream_options({}, "http://provider.example/1.ts", opened="http://127.0.0.1:9/x")["http-proxy"] == ""
    assert n.stream_options({}, "http://192.168.1.20:8001/1:0:1")["http-proxy"] == ""
    guard = n.stream_options({"dns": "off"}, "http://provider.example/1.ts")["http-proxy"]
    assert _is_the_bridge(guard) and not _bridge_at(guard).route.active
    assert _bridge_at(guard).policy.internet
    assert n.stream_options({}, "rtmp://provider.example/live")["http-proxy"] == ""
    proxied = on(nerd_dns="cloudflare", nerd_proxy="http://10.0.0.1:3128")
    chained = proxied.stream_options({}, "http://provider.example/1.ts")["http-proxy"]
    assert _is_the_bridge(chained)
    assert _bridge_at(chained)._up == net_bridge.Upstream("10.0.0.1", 3128, None)
    # A source at home goes to Nerd's proxy as it always did.
    home = {"_kind": "m3u", "_server": "http://192.168.1.20/list.m3u"}
    assert proxied.stream_options(home, "http://192.168.1.20/1.ts")["http-proxy"] == (
        "http://10.0.0.1:3128")
    off = nerd.Nerd(S(nerd_dns="cloudflare")).stream_options({}, "http://provider.example/1.ts")
    assert _is_the_bridge(off["http-proxy"]) and not _bridge_at(off["http-proxy"]).route.active
    # A web page through yt-dlp: never the bridge (mpv hands it to yt-dlp).
    web = nerd.Nerd(S()).stream_options({}, "https://www.example/watch", guard=False)
    assert web["http-proxy"] == ""


def test_the_rewind_buffer_on_this_computer_is_never_asked_through_the_proxy():
    """The app-kept rewind buffer: its ingest takes the provider through
    the proxy, the player reads the buffer's own server here. mpv sends any
    address to its http-proxy (loopback too), so the proxy given for that
    stream got the loopback address and its token - and a proxy elsewhere
    cannot reach it: the channel never played."""
    proxied = on(nerd_proxy="http://10.0.0.1:3128")
    nerd.install(proxied.s)
    opts = proxied.stream_options({}, "http://provider.example/live/1.ts",
                                  opened="http://127.0.0.1:41234/tok/live.ts")
    assert opts["http-proxy"] == ""
    # The provider's own address still goes through it - by the guard's
    # bridge, which goes on through the proxy.
    px = proxied.stream_options({}, "http://provider.example/live/1.ts")["http-proxy"]
    assert _bridge_at(px)._up == net_bridge.Upstream("10.0.0.1", 3128, None)


def _bridge_case(servers, tmp_path, pin_right=True):
    """The bridge, the provider (http), the home server (https, its own
    certificate) and the source whose options give that route: own DNS and
    the home server's certificate pinned."""
    cert = _make_cert(tmp_path, "nas.example", "s")
    dns = servers(FakeDoh, {"provider.example": ["127.0.0.1"], "nas.example": ["127.0.0.1"]})
    plain = servers(Origin)
    home = servers(Origin, cert)
    fp = _fp(cert) if pin_right else "00" * 32
    source = {"dns": "custom", "dns_url": dns.url, **cert_pin.pin_options("nas.example", home.port, fp)}
    route = net_route.route_for(source, on())
    assert route.servers == (dns.url,) and route.pins == (("nas.example", home.port, fp),)
    return net_bridge.Bridge(route), plain, home, source


def _recorder(bridge, source, url):
    """ffmpeg as the recorder runs it through the bridge: an alias in its
    command (core/recording.py), the bridge's address in its environment,
    no TLS option - the bridge makes the TLS connection to the stream's own
    server, by the pin where the source pins it."""
    import os
    env = {**os.environ, **net_bridge.recorder_env(bridge.address)}
    return (["ffmpeg", "-loglevel", "error", "-i", bridge.alias(url, source),
             "-c", "copy", "-f", "null", "-"], env)


def test_what_the_recorder_is_told_for_the_bridge():
    pin = cert_pin.pin_options("nas.example", 8443, "ab" * 32)
    assert net_bridge.checks_pin(pin, "https://nas.example:8443/s/2.ts", on())
    assert not net_bridge.checks_pin(pin, "https://nas.example/s/2.ts", on())       # another port
    assert not net_bridge.checks_pin(pin, "http://nas.example:8443/s/2.ts", on())
    assert not net_bridge.checks_pin({}, "https://nas.example:8443/s/2.ts", on())
    assert not net_bridge.checks_pin(pin, "https://nas.example:8443/s/2.ts",
                                     nerd.Nerd(S(nerd_enabled="false")))
    px = "http://dopeiptv:key@127.0.0.1:5"
    # The bridge's address - its key in it - never in the command line.
    assert net_bridge.recorder_env(px) == {"http_proxy": px, "no_proxy": ""}
    assert net_bridge.recorder_env("") == {}
    # mpv reads the pinned host through an alias and checks every other
    # host it reaches itself - never told not to (an outside review of
    # 1.7.3: the bridge's own check of the pin vouched for nothing else).
    nerd.install(S(nerd_enabled="true"))
    assert nerd.strict_tls_recorder("mpv", "https://nas.example:8443/s/2.ts", pin,
                                    pinned=True)[0] == "--tls-verify=yes"
    loose = {**pin, nerd.TLS_UNCHECKED: "true"}
    assert nerd.strict_tls_recorder("mpv", "https://nas.example:8443/s/2.ts", loose,
                                    pinned=True) == ["--tls-verify=no"]


def test_ffmpeg_through_the_bridge_http_and_https_with_the_name_kept(servers, tmp_path, at_home):
    """The home server's certificate is its own: the bridge's check of the
    pin is the trust (a newer ffmpeg checks the chain by default)."""
    if shutil.which("ffmpeg") is None:
        pytest.skip("no ffmpeg here")
    bridge, plain, home, source = _bridge_case(servers, tmp_path)
    try:
        for url in (f"http://provider.example:{plain.port}/live/1.ts", f"https://nas.example:{home.port}/s/2.ts"):
            cmd, env = _recorder(bridge, source, url)
            r = subprocess.run(cmd, capture_output=True, timeout=60, env=env)
            assert r.returncode == 0, r.stderr[-400:]
        assert plain.requests[0] == {"path": "/live/1.ts", "host": f"provider.example:{plain.port}"}
        assert home.requests[0]["host"] == f"nas.example:{home.port}" and "nas.example" in home.sni
    finally:
        bridge.close()


def test_a_changed_certificate_stops_the_bridge(servers, tmp_path, at_home):
    if shutil.which("ffmpeg") is None:
        pytest.skip("no ffmpeg here")
    bridge, _plain, home, source = _bridge_case(servers, tmp_path, pin_right=False)
    try:
        cmd, env = _recorder(bridge, source, f"https://nas.example:{home.port}/s/2.ts")
        r = subprocess.run(cmd, capture_output=True, timeout=60, env=env)
        assert r.returncode != 0 and home.requests == []
        assert any("changed" in f for f in bridge.failures)
        assert cert_pin.mismatch("nas.example", home.port) is not None
    finally:
        bridge.close()


def _pinned_and_others(servers, tmp_path, redirect_to: str | None = None):
    """A route with own DNS and the home server's certificate pinned; beside
    the home server another host with a certificate of its own (trusted by
    nobody) and a CDN whose certificate the test's authority signed."""
    ca = _make_ca(tmp_path)
    dns = servers(FakeDoh, {n: ["127.0.0.1"] for n in ("nas.example", "other.example", "cdn.example")})
    other = servers(Origin, _make_cert(tmp_path, "other.example", "o"))
    cdn = servers(Origin, _make_signed(tmp_path, ca, "cdn.example", "c"))
    to = {"other": f"https://other.example:{other.port}", "cdn": f"https://cdn.example:{cdn.port}"}
    nas_cert = _make_cert(tmp_path, "nas.example", "n")
    home = servers(Origin, nas_cert, redirect=to.get(redirect_to or ""))
    source = {"dns": "custom", "dns_url": dns.url, **cert_pin.pin_options("nas.example", home.port, _fp(nas_cert))}
    route = net_route.route_for(source, on())
    return ca, route, source, home, other, cdn


def _login(bridge) -> str:
    """The bridge's key as a proxy's login, as a player sends it."""
    import base64
    word = base64.b64encode(f"{net_bridge.USER}:{bridge.secret}".encode()).decode()
    return f"Proxy-Authorization: Basic {word}\r\n"


def _connect(bridge, target: str, login: str | None = None) -> str:
    """The bridge's answer to CONNECT *target*: its status line. With the
    bridge's key, as the app's own player sends it (*login*: another)."""
    login = _login(bridge) if login is None else login
    with socket.create_connection(("127.0.0.1", bridge.port), timeout=15) as s:
        s.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n{login}\r\n".encode())
        return s.recv(4096).split(b"\r\n", 1)[0].decode()


def test_a_pinned_host_is_never_tunnelled_to_and_other_hosts_are_the_clients(
        servers, tmp_path, at_home):
    """The TLS inside a tunnel is the client's: the bridge cannot see the
    certificate there, and a check of its own on another connection says
    nothing of it. So a pinned host and port is refused a tunnel - its alias
    is read, the pin compared on that very connection - and every other
    host is a tunnel whose certificate the client checks itself (an outside
    review of 1.7.3: the bridge used to probe it once and pass the tunnel)."""
    ca, route, _source, home, other, cdn = _pinned_and_others(servers, tmp_path)
    bridge = net_bridge.Bridge(route, cafile=ca[0])
    try:
        assert _connect(bridge, f"nas.example:{home.port}").startswith("HTTP/1.1 502")
        assert any("pinned" in f for f in bridge.failures)
        # Nothing of the bridge's own reached the server: no probe of it.
        assert home.sni == [] and home.requests == []
        assert _connect(bridge, f"other.example:{other.port}").startswith("HTTP/1.1 200")
        assert _connect(bridge, f"cdn.example:{cdn.port}").startswith("HTTP/1.1 200")
        assert other.sni == [] and cdn.sni == []           # the client's TLS, not the bridge's
        # The pinned host on another port is another host.
        assert _connect(bridge, f"nas.example:{other.port}").startswith("HTTP/1.1 200")
    finally:
        bridge.close()


class _Path:
    """Someone on the way to a pinned server: the first connection goes on
    to the real one, every later one gets a certificate of their own -
    what a check of the bridge's own before the tunnel cannot see."""

    def __init__(self, real_port: int, theirs: tuple[str, str]):
        self.real_port = real_port
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(*theirs)
        self.read: list[bytes] = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.n = 0
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            self.n += 1
            threading.Thread(target=self._one, args=(c, self.n), daemon=True).start()

    def _one(self, c, n):
        try:
            if n == 1:
                up = socket.create_connection(("127.0.0.1", self.real_port))
                net_bridge.pipe(c, up)
                up.close()
                return
            tls = self.ctx.wrap_socket(c, server_side=True)
            tls.settimeout(5)
            self.read.append(tls.recv(4096))
            tls.close()
        except OSError:
            pass
        finally:
            c.close()

    def close(self):
        self.sock.close()


def test_the_pin_is_compared_on_every_connection_its_stream_comes_over(servers, tmp_path, at_home):
    """Each request to a pinned host's alias is a TLS connection the bridge
    makes and compares the pin on - the first one passed through to the
    real server says nothing of the next (an outside review of 1.7.3)."""
    nas_cert = _make_cert(tmp_path, "nas.example", "n")
    theirs = _make_cert(tmp_path, "nas.example", "x")
    home = servers(Origin, nas_cert)
    path = _Path(home.port, theirs)
    dns = servers(FakeDoh, {"nas.example": ["127.0.0.1"]})
    source = {"dns": "custom", "dns_url": dns.url,
              **cert_pin.pin_options("nas.example", path.port, _fp(nas_cert))}
    route = net_route.route_for(source, on())
    bridge = net_bridge.Bridge(route)
    try:
        alias = bridge.alias(f"https://nas.example:{path.port}/live/USER/PASS/1.ts", source)
        assert urlsplit_host(alias).endswith(".stream.invalid")
        answers = [_through(bridge, alias) for _ in range(3)]
        assert answers[0].startswith("HTTP/1.0 200") or answers[0].startswith("HTTP/1.1 200")
        assert all(a.startswith("HTTP/1.1 502") for a in answers[1:]), answers
        assert not any(path.read)                          # no request reached them
        assert home.requests[0]["path"] == "/live/USER/PASS/1.ts"
    finally:
        bridge.close()
        path.close()


def urlsplit_host(url: str) -> str:
    from urllib.parse import urlsplit
    return urlsplit(url).hostname or ""


def _through(bridge, url: str) -> str:
    """A player's GET of *url* through the bridge: the answer's status line."""
    with socket.create_connection(("127.0.0.1", bridge.port), timeout=15) as s:
        s.sendall(f"GET {url} HTTP/1.1\r\nHost: {urlsplit_host(url)}\r\n{_login(bridge)}\r\n".encode())
        return s.recv(4096).split(b"\r\n", 1)[0].decode()


@pytest.mark.parametrize("to, plays", [("other", False), ("cdn", True)])
def test_a_redirect_from_the_pinned_host_goes_no_further_unchecked(
        servers, tmp_path, at_home, monkeypatch, to, plays):
    """The player reads the pinned host through its alias and the server
    sends it on to another https host, which it reaches through a tunnel
    and checks itself: one whose certificate nobody signed is refused, one
    an authority it trusts signed plays."""
    try:
        import mpv
        m = mpv.MPV(vo="null", ao="null", terminal=False, keep_open="yes")
    except Exception as e:
        pytest.skip(f"libmpv not available: {e}")
    ca, route, source, home, other, cdn = _pinned_and_others(servers, tmp_path, redirect_to=to)
    # The test's servers are all on this computer, standing for the home
    # network (at_home): the source lets its addresses lead there.
    source = {**source, "home_addresses": True}
    monkeypatch.setattr(nerd, "ca_file", lambda: ca[0])
    nerd.install(S(nerd_enabled="true"))
    try:
        url = f"https://nas.example:{home.port}/live/5.ts"
        nerd.apply_stream(m, source, False, url=url)
        assert m["tls-verify"] is True and m["tls-ca-file"] == ca[0]
        opened = nerd.opened_for(m, url)
        assert urlsplit_host(opened).endswith(".stream.invalid")
        m.command("loadfile", opened)
        end = time.monotonic() + 20
        reached = cdn if plays else other
        while time.monotonic() < end and not (home.requests and (reached.requests or other.sni)):
            time.sleep(0.1)
        assert home.requests and home.requests[0]["path"] == "/live/5.ts"
        time.sleep(1)
        if plays:
            assert cdn.requests and cdn.requests[0]["path"] == "/live/5.ts"
        else:
            assert other.requests == []                   # the TLS failed in mpv
    finally:
        m.terminate()
        for b in list(net_bridge._bridges.values()):
            b.close()
        net_bridge._bridges.clear()


def test_real_mpv_plays_through_the_bridge(servers, tmp_path, at_home):
    try:
        import mpv
        m = mpv.MPV(vo="null", ao="null", terminal=False, keep_open="yes")
    except Exception as e:
        pytest.skip(f"libmpv not available: {e}")
    own = m["tls-verify"]                       # no on 0.37, yes on a newer mpv
    bridge, _plain, home, source = _bridge_case(servers, tmp_path)
    bridge.close()                              # the player's own comes from the app's path
    nerd.install(S(nerd_enabled="true"))
    try:
        url = f"https://nas.example:{home.port}/live/3.ts"
        assert nerd.apply_stream(m, source, False, url=url)
        # The pinned host through the bridge's alias, the pin compared on
        # that connection; mpv checks whatever else it reaches itself.
        assert _is_the_bridge(m["http-proxy"]) and m["tls-verify"] is True
        opened = nerd.opened_for(m, url)
        assert opened != url and urlsplit_host(opened).endswith(".stream.invalid")
        assert "live" not in opened and str(home.port) not in opened
        m.command("loadfile", opened)
        end = time.monotonic() + 20
        while time.monotonic() < end and not home.requests:
            time.sleep(0.1)
        assert home.requests and "nas.example" in home.sni
        assert home.requests[0] == {"path": "/live/3.ts", "host": f"nas.example:{home.port}"}
        # The next stream is not to the pinned host: one on the internet is
        # checked (core/nerd.checks_certificate), one at home as the core does.
        bridge_now = _bridge_at(m["http-proxy"])
        nerd.apply_stream(m, source, True, url="https://provider.example/live/4.ts")
        assert nerd.opened_for(m, "https://provider.example/live/4.ts").startswith("https://provider")
        assert bridge_now.aliases == 0                     # the last one forgotten
        assert m["tls-verify"] is True
        nerd.apply_stream(m, source, True, url="https://192.168.1.5/live/4.ts")
        assert m["tls-verify"] == own
        nerd.apply_stream(m, source, True, url=url)
        nerd.install(S(nerd_enabled="false"))
        nerd.apply_stream(m, source, True, url=url)
        # Nerd off: no route and no pin, but a stream on the internet goes
        # through the guard's bridge all the same.
        assert m["tls-verify"] is True and _is_the_bridge(m["http-proxy"])
        assert not _bridge_at(m["http-proxy"]).route.active
        nerd.apply_stream(m, source, False, url="https://192.168.1.5/live/4.ts")
        assert m["http-proxy"] == ""                    # a home stream: none again
    finally:
        m.terminate()
        for b in list(net_bridge._bridges.values()):
            b.close()
        net_bridge._bridges.clear()


def test_a_recording_goes_through_the_bridge(monkeypatch, tmp_path):
    from urllib.parse import urlsplit

    from PyQt6.QtCore import QSettings

    from dopeiptv.core import recording
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path))
    qs = QSettings(str(tmp_path / "rec.ini"), QSettings.Format.IniFormat)
    qs.setValue("recordings_dir", str(tmp_path))
    nerd.install(S(nerd_enabled="true", nerd_dns="google"))
    nerd.set_source({"kind": "xtream", "options": {}})
    mgr = recording.RecordingManager(qs)
    calls, envs = [], []

    class P:
        def __init__(self, cmd, **kw):
            calls.append(cmd)
            envs.append(kw.get("env") or {})

        def poll(self):
            return None
    monkeypatch.setattr(recording.RecordingManager, "recorder", staticmethod(lambda: ("ffmpeg", "/usr/bin/ffmpeg")))
    monkeypatch.setattr(recording.subprocess, "Popen", P)
    # The old way, the recorder reading the address itself (an HLS playlist,
    # or what the app could not read): through the bridge, its key in the
    # environment alone.
    job = {"id": "1", "url": "http://provider.example/live/u/p/1.ts", "title": "News",
           "stop": time.time() + 60, "status": "scheduled", "_classic": True}
    mgr._spawn(job)
    cmd = calls[-1]
    assert "-http_proxy" not in cmd and _is_the_bridge(envs[-1]["http_proxy"])
    assert not any(envs[-1]["http_proxy"] in a for a in cmd)
    assert "-tls_verify" not in cmd                     # the stream's own check
    assert ".stream.invalid/" in cmd[cmd.index("-i") + 1]   # an alias, nothing of the address
    assert job["_alias"][0].route.servers               # the source's own DNS
    # A pinned home server: the bridge makes the TLS connection to it and
    # checks the pin; ffmpeg reads the alias over plain http to the bridge.
    nerd.set_source({"kind": "xtream", "options": cert_pin.pin_options("nas.example", 8443, "ab" * 32)})
    pinned = dict(job, id="p", url="https://nas.example:8443/live/u/p/1.ts")
    mgr._spawn(pinned)
    cmd = calls[-1]
    assert "-tls_verify" not in cmd and _is_the_bridge(envs[-1]["http_proxy"])
    bridge, alias = pinned["_alias"]
    made = bridge._alias_of(urlsplit(alias).hostname[:-len(net_bridge.ALIAS_HOST)])
    assert made.trust == net_bridge.PINNED and made.pin == "ab" * 32
    monkeypatch.setattr(recording.RecordingManager, "recorder", staticmethod(lambda: ("mpv", "/usr/bin/mpv")))
    mgr._spawn(dict(pinned, id="m"))
    # What else mpv opens (a segment on another host, through the tunnel)
    # mpv checks itself: the bridge checks only what it makes the TLS of.
    assert "--tls-verify=yes" in calls[-1] and "--tls-verify=no" not in calls[-1]
    assert not any(a.startswith("--http-proxy=") for a in calls[-1])
    assert _is_the_bridge(envs[-1]["http_proxy"])
    mgr._spawn(dict(job, id="n"))
    assert "--tls-verify=no" not in calls[-1]
    monkeypatch.setattr(recording.RecordingManager, "recorder", staticmethod(lambda: ("ffmpeg", "/usr/bin/ffmpeg")))
    nerd.set_source({"kind": "xtream", "options": {}})
    nerd.install(S(nerd_enabled="false", nerd_dns="google"))
    plain = dict(job, id="2")
    mgr._spawn(plain)
    # Nerd off: no route, but the bridge all the same - its guard, its alias.
    assert _is_the_bridge(envs[-1]["http_proxy"]) and not plain["_alias"][0].route.active
    nerd.set_source(None)


# -- low latency ---------------------------------------------------------------------------

class FakeMpv(dict):
    """An mpv core as these options see it: refuses what *refuse* names."""

    def __init__(self, refuse=(), **kw):
        super().__init__({"cache-secs": 10.0, "demuxer-readahead-secs": 1.0, "cache-pause-wait": 1.0,
                          "demuxer-lavf-analyzeduration": 0.0, "demuxer-lavf-probesize": 0,
                          "video-latency-hacks": False, "demuxer-lavf-o": {}, **kw})
        self.refuse = set(refuse)

    def __setitem__(self, key, value):
        if key in self.refuse or (key == "demuxer-lavf-probesize" and value == 0):
            raise ValueError(f"refused {key}")
        super().__setitem__(key, value)


def test_low_latency_for_a_live_channel_and_back_for_the_next_film():
    m = FakeMpv()
    nerd.install(S(nerd_enabled="true", nerd_low_latency="true"))
    took = live_latency.apply(m, live=True)
    assert set(took) == {k for k, _v in live_latency.options()}
    assert m["cache-secs"] == "2" and m["cache-pause-wait"] == "0.5" and m["video-latency-hacks"] == "yes"
    assert m["demuxer-lavf-o"] == "fflags=+nobuffer,live_start_index=-1"
    m["cache-secs"] = 10.0                              # the player's own, for the next stream
    assert live_latency.apply(m, live=False) == []
    assert m["cache-secs"] == 10.0 and m["cache-pause-wait"] == 1.0 and m["demuxer-readahead-secs"] == 1.0
    assert m["video-latency-hacks"] is False and m["demuxer-lavf-o"] == {}
    assert m["demuxer-lavf-probesize"] == "5000000"     # mpv's 0 ("not set") is not taken back


def test_low_latency_keeps_nerds_own_options_and_goes_when_the_switch_does():
    m = FakeMpv()
    nerd.install(S(nerd_enabled="true", nerd_low_latency="true", nerd_probe="thorough", nerd_reconnect_max="5"))
    nerd.apply_core(m)
    live_latency.apply(m, live=True)
    assert m["demuxer-lavf-o"].startswith("reconnect=1,") and m["demuxer-lavf-o"].endswith(
        "fflags=+nobuffer,live_start_index=-1")
    assert m["demuxer-lavf-analyzeduration"] == "0.5"
    nerd.install(S(nerd_enabled="true", nerd_low_latency="false", nerd_probe="thorough", nerd_reconnect_max="5"))
    live_latency.apply(m, live=True)                    # switched off: a live channel as before
    assert m["demuxer-lavf-analyzeduration"] == "5"      # the Channel start choice, not mpv's default
    assert "nobuffer" not in m["demuxer-lavf-o"] and m["demuxer-lavf-o"].startswith("reconnect=1")
    nerd.install(S(nerd_enabled="false"))
    assert live_latency.apply(m, live=True) == []


def test_low_latency_never_touches_anything_while_off():
    m = FakeMpv()
    snapshot = dict(m)
    nerd.install(S(nerd_enabled="true"))
    assert live_latency.apply(m, live=True) == [] and dict(m) == snapshot
    nerd.install(S(nerd_enabled="false", nerd_low_latency="true"))
    assert live_latency.apply(m, live=True) == [] and dict(m) == snapshot


def test_an_option_this_mpv_refuses_is_skipped():
    m = FakeMpv(refuse={"video-latency-hacks"})
    nerd.install(S(nerd_enabled="true", nerd_low_latency="true"))
    took = live_latency.apply(m, live=True)
    assert "video-latency-hacks" not in took and "cache-pause-wait" in took
    live_latency.apply(m, live=False)
    assert m["cache-pause-wait"] == 1.0


def test_low_latency_on_a_real_mpv():
    try:
        import mpv
        m = mpv.MPV(vo="null", ao="null", terminal=False)
    except Exception as e:
        pytest.skip(f"libmpv not available: {e}")
    try:
        nerd.install(S(nerd_enabled="true", nerd_low_latency="true"))
        before = {k: m[k] for k in ("cache-pause-wait", "demuxer-readahead-secs", "video-latency-hacks",
                                    "demuxer-lavf-o")}
        took = live_latency.apply(m, live=True)
        assert len(took) == len(live_latency.options())
        assert m["demuxer-lavf-o"] == {"fflags": "+nobuffer", "live_start_index": "-1"}
        assert m["cache-pause-wait"] == 0.5 and m["video-latency-hacks"] is True
        live_latency.apply(m, live=False)
        assert {k: m[k] for k in before} == before
        check = live_latency.check(lambda: mpv.MPV(vo="null", ao="null", terminal=False))
        assert check.state == "ok" and check.key == "nerd_ck_latency_ok"
    finally:
        m.terminate()


# -- a playlist's absolute addresses, read by the bridge ----------------------------------

class HlsOrigin:
    """An HLS stream: /live/list.m3u8 names its segments in full on *base*
    (set after the servers are up) - or, with *relative*, by their names;
    each segment the test clip. Records each request's path and Host, the
    TLS server name and the headers asked for."""

    def __init__(self, cert: tuple[str, str] | None = None, segments: int = 3,
                 redirect: str | None = None):
        self.base = ""
        self.segments = segments
        self.redirect = redirect
        self.requests: list[dict] = []
        self.sni: list[str | None] = []
        me = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                me.requests.append({"path": self.path, "host": self.headers.get("Host"),
                                    "headers": {k.lower(): v for k, v in self.headers.items()}})
                if me.redirect and self.path.endswith(".m3u8"):
                    self.send_response(302)
                    self.send_header("Location", me.redirect)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if self.path.endswith(".m3u8"):
                    body = ("#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:4\n"
                            + "".join(f"#EXTINF:3.0,\n{me.base}/live/seg{i}.ts\n"
                                      for i in range(me.segments))
                            + "#EXT-X-ENDLIST\n").encode()
                    kind = "application/vnd.apple.mpegurl"
                else:
                    body, kind = TS, "video/mp2t"
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        if cert is not None:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(*cert)

            def sni(_sock, name, _ctx):
                me.sni.append(name)
            ctx.sni_callback = sni
            self.httpd.socket = ctx.wrap_socket(self.httpd.socket, server_side=True)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def segs(self) -> list[str]:
        return [r["path"] for r in self.requests if r["path"].endswith(".ts")]

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def _fetch(bridge, url: str, extra: str = "") -> tuple[bytes, bytes]:
    """A client's GET of *url* through the bridge, read to its end."""
    with socket.create_connection(("127.0.0.1", bridge.port), timeout=20) as s:
        s.sendall(f"GET {url} HTTP/1.1\r\nHost: {urlsplit_host(url)}\r\n{_login(bridge)}"
                  f"{extra}\r\n".encode())
        got = b""
        while True:
            data = s.recv(65536)
            if not data:
                break
            got += data
    head, _sep, body = got.partition(b"\r\n\r\n")
    return head, body


def _pinned_hls(servers, tmp_path, path_port: int | None = None):
    """A home server's HLS whose list names its segments in full on itself,
    its certificate pinned; *path_port*: the port the source knows it by
    (someone on the way there)."""
    cert = _make_cert(tmp_path, "nas.example", "n")
    home = servers(HlsOrigin, cert)
    port = path_port or home.port
    home.base = f"https://nas.example:{port}"
    dns = servers(FakeDoh, {"nas.example": ["127.0.0.1"]})
    source = {"dns": "custom", "dns_url": dns.url, "home_addresses": True,
              **cert_pin.pin_options("nas.example", port, _fp(cert))}
    return home, source, cert


def test_a_pinned_streams_playlist_names_its_segments_in_full_and_they_are_read_by_pin(
        servers, tmp_path, at_home):
    """An HLS list that names its segments in full on the pinned server:
    a tunnel there is refused (nobody could check the pin in it), so the
    bridge hands the list on with each address in a form it reads itself -
    one alias for the host, however many segments - and makes each of
    those connections, comparing the pin on it."""
    home, source, _cert = _pinned_hls(servers, tmp_path)
    route = net_route.route_for(source, on())
    bridge = net_bridge.Bridge(route)
    try:
        alias = bridge.alias(f"https://nas.example:{home.port}/live/list.m3u8", source)
        head, body = _fetch(bridge, alias)
        assert head.startswith(b"HTTP/1.1 200")
        lines = [ln for ln in body.decode().splitlines() if ln and not ln.startswith("#")]
        assert len(lines) == 3 and all(urlsplit_host(ln).endswith(".stream.invalid") for ln in lines)
        assert all(ln.startswith("http://") and ln.endswith(f"/live/seg{i}.ts")
                   for i, ln in enumerate(lines))
        assert "nas.example" not in body.decode()
        assert bridge.aliases == 2                              # the stream's and the host's
        for ln in lines:
            h, b = _fetch(bridge, ln)
            assert h.startswith(b"HTTP/1.") and b" 200 " in h.split(b"\r\n", 1)[0] and b == TS
        assert home.segs() == [f"/live/seg{i}.ts" for i in range(3)]
        assert set(home.sni) == {"nas.example"}
        assert all(r["host"] == f"nas.example:{home.port}" for r in home.requests)
        assert bridge.aliases == 2
        bridge.forget(alias)
        assert bridge.aliases == 0                              # its host's goes with it
    finally:
        bridge.close()


def test_a_scheme_relative_address_takes_the_real_addresss_scheme(servers, tmp_path, at_home):
    """A playlist or a redirect of an https stream naming "//host/x": the
    client resolves it against the alias it reads (plain http) - plain http
    to that host, the pin nowhere. The bridge puts it on the real
    address's scheme instead (core/hls_rewrite.absolute's *scheme*)."""
    home, source, _cert = _pinned_hls(servers, tmp_path)
    home.base = f"//nas.example:{home.port}"
    panel_cert = _make_cert(tmp_path, "nas.example", "r")
    panel = servers(HlsOrigin, panel_cert, redirect=f"//nas.example:{home.port}/live/seg1.ts")
    bridge = net_bridge.Bridge(net_route.route_for(source, on()))
    panels = {**source, **cert_pin.pin_options("nas.example", panel.port, _fp(panel_cert))}
    by_panel = net_bridge.Bridge(net_route.route_for(panels, on()))
    try:
        alias = bridge.alias(f"https://nas.example:{home.port}/live/list.m3u8", source)
        head, body = _fetch(bridge, alias)
        lines = [ln for ln in body.decode().splitlines() if ln and not ln.startswith("#")]
        assert len(lines) == 3 and "nas.example" not in body.decode()
        assert all(ln.startswith("http://") and urlsplit_host(ln).endswith(".stream.invalid")
                   for ln in lines)
        h, b = _fetch(bridge, lines[0])
        assert b" 200 " in h.split(b"\r\n", 1)[0] and b == TS
        assert home.segs() == ["/live/seg0.ts"] and set(home.sni) == {"nas.example"}
        # A redirect's Location the same: on https, read by the bridge.
        head, _b = _fetch(by_panel, by_panel.alias(
            f"https://nas.example:{panel.port}/live/x.m3u8", panels))
        assert head.startswith(b"HTTP/1.1 302")
        where = next(ln.split(b":", 1)[1].strip().decode() for ln in head.split(b"\r\n")
                     if ln.lower().startswith(b"location:"))
        assert urlsplit_host(where).endswith(".stream.invalid") and where.endswith("/live/seg1.ts")
        token = urlsplit_host(where).split(".", 1)[0]
        made = by_panel._aliases[token]
        assert (made.scheme, made.host, made.port) == ("https", "nas.example", home.port)
    finally:
        bridge.close()
        by_panel.close()


def test_someone_who_swaps_the_certificate_on_a_later_segment_is_refused_there(
        servers, tmp_path, at_home):
    """The list comes through the real server; every later connection gets
    a certificate of someone else's - each segment's connection is the
    bridge's, the pin compared on it: refused, nothing sent to them."""
    nas = _make_cert(tmp_path, "nas.example", "n")
    theirs = _make_cert(tmp_path, "nas.example", "x")
    home = servers(HlsOrigin, nas)
    path = _Path(home.port, theirs)
    home.base = f"https://nas.example:{path.port}"
    dns = servers(FakeDoh, {"nas.example": ["127.0.0.1"]})
    source = {"dns": "custom", "dns_url": dns.url, "home_addresses": True,
              **cert_pin.pin_options("nas.example", path.port, _fp(nas))}
    bridge = net_bridge.Bridge(net_route.route_for(source, on()))
    try:
        alias = bridge.alias(f"https://nas.example:{path.port}/live/list.m3u8", source)
        head, body = _fetch(bridge, alias)
        assert head.startswith(b"HTTP/1.1 200")
        seg = next(ln for ln in body.decode().splitlines() if ln.endswith("seg0.ts"))
        h, b = _fetch(bridge, seg)
        assert h.startswith(b"HTTP/1.1 502") and TS not in b
        assert not any(path.read)                            # no request reached them
        assert any("changed" in f for f in bridge.failures)
        assert home.segs() == []
    finally:
        bridge.close()
        path.close()


def test_a_pinned_hls_stream_naming_its_segments_in_full_plays_in_mpv(servers, tmp_path, at_home):
    try:
        import mpv
        m = mpv.MPV(vo="null", ao="null", terminal=False, keep_open="yes")
    except Exception as e:
        pytest.skip(f"libmpv not available: {e}")
    home, source, _cert = _pinned_hls(servers, tmp_path)
    nerd.install(S(nerd_enabled="true"))
    try:
        url = f"https://nas.example:{home.port}/live/list.m3u8"
        nerd.apply_stream(m, source, False, url=url)
        assert m["tls-verify"] is True
        m.command("loadfile", nerd.opened_for(m, url))
        end = time.monotonic() + 30
        while time.monotonic() < end and len(home.segs()) < 3:
            time.sleep(0.1)
        assert home.segs() == [f"/live/seg{i}.ts" for i in range(3)], home.requests
        assert set(home.sni) == {"nas.example"}
    finally:
        m.terminate()
        for b in list(net_bridge._bridges.values()):
            b.close()
        net_bridge._bridges.clear()


@pytest.mark.parametrize("to, plays", [("cdn", True), ("other", False)])
def test_the_recorder_reads_segments_on_another_https_host_with_the_bridges_checked_tls(
        servers, tmp_path, at_home, to, plays):
    """ffmpeg reads an alias over plain http and takes no TLS option: a
    segment on another https host it once reached through a tunnel and
    checked as its own default said (FFmpeg 6: not at all). Now the bridge
    reads it - one an authority signed plays, one nobody signed is refused
    (no route of its own needed: a source with no pin the same)."""
    if shutil.which("ffmpeg") is None:
        pytest.skip("no ffmpeg here")
    ca = _make_ca(tmp_path)
    other = servers(Origin, _make_cert(tmp_path, "other.example", "o"))
    cdn = servers(Origin, _make_signed(tmp_path, ca, "cdn.example", "c"))
    dns = servers(FakeDoh, {n: ["127.0.0.1"] for n in ("provider.example", "other.example",
                                                       "cdn.example")})
    lst = servers(HlsOrigin, segments=2)
    lst.base = (f"https://cdn.example:{cdn.port}" if to == "cdn"
                else f"https://other.example:{other.port}")
    source = {"dns": "custom", "dns_url": dns.url}
    bridge = net_bridge.Bridge(net_route.route_for(source, on()), cafile=ca[0])
    try:
        cmd, env = _recorder(bridge, source, f"http://provider.example:{lst.port}/live/list.m3u8")
        r = subprocess.run(cmd, capture_output=True, timeout=60, env=env)
        reached = cdn if plays else other
        if plays:
            assert r.returncode == 0, r.stderr[-400:]
            assert [q["path"] for q in cdn.requests] == ["/live/seg0.ts", "/live/seg1.ts"]
        else:
            assert r.returncode != 0 and other.requests == []
            assert any("certificate verify failed" in f for f in bridge.failures), bridge.failures
        assert all(q["host"].startswith(urlsplit_host(lst.base)) for q in reached.requests)
    finally:
        bridge.close()


class FileOrigin:
    """Serves the files of *folder* by name at /dash/<name> - over https with
    *cert* -, or *mpd* at any address ending .mpd; records each request's
    path and the TLS server name."""

    def __init__(self, folder: Path, cert: tuple[str, str] | None = None, mpd: bytes = b""):
        self.requests: list[str] = []
        self.sni: list[str | None] = []
        self.mpd = mpd
        me = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                me.requests.append(self.path)
                name = self.path.split("?", 1)[0].rsplit("/", 1)[-1]
                if name.endswith(".mpd") and me.mpd:
                    body, kind = me.mpd, "application/dash+xml"
                elif self.path.startswith("/dash/") and (folder / name).is_file():
                    body, kind = (folder / name).read_bytes(), "video/mp4"
                else:
                    body, kind = b"no", "text/plain"
                    self.send_response(404)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        if cert is not None:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(*cert)

            def sni(_sock, name, _ctx):
                me.sni.append(name)
            ctx.sni_callback = sni
            self.httpd.socket = ctx.wrap_socket(self.httpd.socket, server_side=True)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def _dash_segments(folder: Path) -> list[str]:
    """A two-second DASH clip's init and media segments, made by ffmpeg."""
    r = subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi",
                        "-i", "testsrc=d=2:s=64x48:r=10", "-c:v", "mpeg4", "-f", "dash",
                        "-seg_duration", "1", "-use_template", "1", "-use_timeline", "0",
                        "-init_seg_name", "init.m4s", "-media_seg_name", "chunk-$Number%05d$.m4s",
                        str(folder / "made.mpd")], capture_output=True, timeout=60)
    if r.returncode or not (folder / "init.m4s").is_file():
        pytest.skip(f"ffmpeg made no DASH clip here: {r.stderr[-200:]!r}")
    return sorted(p.name for p in folder.iterdir() if p.name.startswith("chunk-"))


@pytest.mark.parametrize("case", ["cdn", "other", "unread"])
def test_the_recorder_reads_a_dash_streams_segments_on_another_https_host_through_the_bridge(
        servers, tmp_path, at_home, case):
    """A DASH stream whose manifest names another https host in full - its
    BaseURL and its init segment's address: the bridge reads it
    (core/dash_rewrite.py), so ffmpeg - which checks no certificate - gets
    that host through a host's alias the bridge connects to with the
    authorities' check, its bridge sealed as hand_over's is: a host an
    authority signed plays, one a certificate nobody signed stands in for is
    refused, no request reaching it. A manifest it does not rewrite (in
    another encoding) is refused for ffmpeg: no tunnel to that host."""
    plays = case == "cdn"
    if shutil.which("ffmpeg") is None:
        pytest.skip("no ffmpeg here")
    clip = tmp_path / "clip"
    clip.mkdir()
    chunks = _dash_segments(clip)
    ca = _make_ca(tmp_path)
    cert = (_make_cert(tmp_path, "cdn.example", "o") if case == "other"
            else _make_signed(tmp_path, ca, "cdn.example", "c"))
    cdn = servers(FileOrigin, clip, cert)
    base = f"https://cdn.example:{cdn.port}/dash/"
    encoding = "ISO-8859-1" if case == "unread" else "utf-8"
    mpd = f"""<?xml version="1.0" encoding="{encoding}"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" profiles="urn:mpeg:dash:profile:isoff-live:2011"
  type="static" mediaPresentationDuration="PT2.0S" minBufferTime="PT2.0S">
 <BaseURL>{base}</BaseURL>
 <Period id="0" start="PT0.0S">
  <AdaptationSet id="0" contentType="video" segmentAlignment="true">
   <Representation id="0" mimeType="video/mp4" codecs="mp4v.20" bandwidth="200000" width="64" height="48">
    <SegmentTemplate timescale="1000000" duration="1000000" initialization="{base}init.m4s"
      media="chunk-$Number%05d$.m4s" startNumber="1"/>
   </Representation>
  </AdaptationSet>
 </Period>
</MPD>""".encode()
    provider = servers(FileOrigin, clip, None, mpd)
    dns = servers(FakeDoh, {"provider.example": ["127.0.0.1"], "cdn.example": ["127.0.0.1"]})
    source = {"dns": "custom", "dns_url": dns.url}
    bridge = net_bridge.Bridge(net_route.route_for(source, on()), cafile=ca[0], sealed=True)
    try:
        cmd, env = _recorder(bridge, source, f"http://provider.example:{provider.port}/live/chan.mpd")
        r = subprocess.run(cmd, capture_output=True, timeout=90, env=env)
        if plays:
            assert r.returncode == 0, r.stderr[-400:]
            assert cdn.requests[:1] == ["/dash/init.m4s"]
            asked = [p for p in cdn.requests if "chunk" in p]
            assert asked[:len(chunks)] == [f"/dash/{c}" for c in chunks]   # one past the end, maybe
            assert set(cdn.sni) == {"cdn.example"}
        else:
            assert r.returncode != 0 and cdn.requests == []
            why = "certificate verify failed" if case == "other" else "no tunnel"
            assert any(why in f for f in bridge.failures), bridge.failures
    finally:
        bridge.close()


def test_a_redirects_address_is_read_by_the_bridge_too(servers, tmp_path, at_home):
    ca = _make_ca(tmp_path)
    cdn = servers(Origin, _make_signed(tmp_path, ca, "cdn.example", "c"))
    dns = servers(FakeDoh, {"provider.example": ["127.0.0.1"], "cdn.example": ["127.0.0.1"]})
    panel = servers(HlsOrigin, redirect=f"https://cdn.example:{cdn.port}/live/5.ts?t=1")
    source = {"dns": "custom", "dns_url": dns.url}
    bridge = net_bridge.Bridge(net_route.route_for(source, on()), cafile=ca[0])
    try:
        head, _body = _fetch(bridge, bridge.alias(
            f"http://provider.example:{panel.port}/live/list.m3u8", source))
        assert head.startswith(b"HTTP/1.1 302")
        where = next(ln.split(b":", 1)[1].strip().decode() for ln in head.split(b"\r\n")
                     if ln.lower().startswith(b"location:"))
        assert urlsplit_host(where).endswith(".stream.invalid") and where.endswith("/live/5.ts?t=1")
        h, b = _fetch(bridge, where)
        assert b" 200 " in h.split(b"\r\n", 1)[0] and b == TS
        assert cdn.requests[0]["path"] == "/live/5.ts?t=1" and cdn.sni == ["cdn.example"]
    finally:
        bridge.close()


def test_another_host_is_foreign_however_deep_it_is_named(servers, tmp_path, at_home):
    """A master playlist naming the stream's own server in full, its variant
    naming another host: that host is as foreign as one the stream's own
    playlist names - foreign against the stream's server, never against
    the alias it was named through - and the stream's own server named by
    the other host's playlist is its own again."""
    other = servers(HlsOrigin, segments=1)
    lst = servers(HlsOrigin, segments=1)
    own = f"http://127.0.0.1:{lst.port}"
    lst.base = f"http://127.0.0.1:{other.port}"     # another port: another server
    bridge = net_bridge.Bridge(Route(), headers=(("Authorization", "Bearer s3cr3t"),
                                                 ("Referer", "https://provider.example/")))
    try:
        # The stream's own list read through a host alias of its own server
        # (as its master playlist names it in full) ...
        root = bridge.alias(f"{own}/live/master.m3u8")
        parent = bridge._aliases[urlsplit_host(root).split(".", 1)[0]]
        via = bridge._host_alias(parent, f"{own}/live/list.m3u8")
        _h, body = _fetch(bridge, via)
        seg = next(ln for ln in body.decode().splitlines() if ln.endswith("seg0.ts"))
        _fetch(bridge, seg)
        assert lst.requests[0]["headers"].get("authorization") == "Bearer s3cr3t"
        got = other.requests[0]["headers"]
        assert "authorization" not in got and got.get("referer") == "https://provider.example/"
        # ... and its own server named again by the other host's list: its own.
        far = bridge._aliases[urlsplit_host(seg).split(".", 1)[0]]
        assert far.foreign and far.home == ("127.0.0.1", lst.port)
        again = bridge._host_alias(far, f"http://u:p@127.0.0.1:{lst.port}/x.ts")
        assert not bridge._aliases[urlsplit_host(again).split(".", 1)[0]].foreign
    finally:
        bridge.close()


def test_a_stream_that_moves_from_host_to_host_for_hours_plays_on(monkeypatch):
    """Two hosts at most, ten named one after another as a CDN moves a live
    stream: one no playlist names any more gives its place up, one still
    named or read keeps it - and a stream that names too many at once is
    held to the cap as before."""
    now = [1000.0]
    monkeypatch.setattr(net_bridge, "HOSTS_MAX", 2)
    monkeypatch.setattr(net_bridge.time, "monotonic", lambda: now[0])
    bridge = net_bridge.Bridge(net_route.INACTIVE)
    try:
        token = bridge.alias("https://tv.example/live.m3u8").split("//")[1].split(".")[0]
        stream = bridge._alias_of(token)
        for i in range(10):
            first = bridge._host_alias(stream, "https://stays.example/1.ts")
            assert first and bridge._host_alias(stream, f"https://edge{i}.example/1.ts"), i
            assert bridge._host_alias(stream, "https://too-many.example/1.ts") is None
            now[0] += net_bridge.HOST_IDLE_S + 1
            assert bridge._alias_of(first.split("//")[1].split(".")[0]) is not None  # read
        assert bridge.aliases == 3 and len(bridge._host_at) == 2
    finally:
        bridge.close()


def test_a_hosts_alias_pushed_out_counts_no_more(monkeypatch):
    """HOSTS_MAX counts the hosts' aliases of a stream that still answer:
    one pushed out past MAX_ALIASES made room for the next host at once,
    not only once the books were cleaned at twice MAX_ALIASES."""
    monkeypatch.setattr(net_bridge, "HOSTS_MAX", 2)
    monkeypatch.setattr(net_bridge, "MAX_ALIASES", 3)
    bridge = net_bridge.Bridge(Route())
    try:
        root = bridge.alias("http://provider.example/live/list.m3u8")
        stream = bridge._aliases[urlsplit_host(root).split(".", 1)[0]]
        assert bridge._host_alias(stream, "https://a.example/1.ts")
        assert bridge._host_alias(stream, "https://b.example/1.ts")
        assert bridge._host_alias(stream, "https://c.example/1.ts") is None   # the cap
        bridge._aliases.move_to_end(stream.token)          # the stream read again ...
        bridge.alias("http://provider.example/live/other.m3u8")   # ... a.example's pushed out
        assert bridge.aliases == 3 and stream.token in bridge._aliases
        assert bridge._host_alias(stream, "https://c.example/1.ts")
    finally:
        bridge.close()


def test_a_plain_request_to_another_host_carries_only_what_opens_nothing(servers, at_home):
    """A plain http request through the bridge - an address a manifest
    names that the bridge did not rewrite - takes the source's headers
    that may hold a token to the stream's own server alone (the policy's
    entry); to another host only those that open nothing, as a tunnel
    there or a foreign host's alias has them."""
    own = servers(HlsOrigin, segments=1)
    other = servers(HlsOrigin, segments=1)
    policy = net_bridge.Policy(entry=("127.0.0.1", own.port))
    bridge = net_bridge.Bridge(Route(), policy=policy,
                               headers=(("Authorization", "Bearer s3cr3t"), ("X-Token", "t0k"),
                                        ("Cookie", "sid=c00k1e"),
                                        ("Referer", "https://provider.example/")))
    try:
        for srv in (own, other):
            h, b = _fetch(bridge, f"http://127.0.0.1:{srv.port}/live/seg0.ts")
            assert b" 200 " in h.split(b"\r\n", 1)[0] and b == TS
        mine, theirs = own.requests[0]["headers"], other.requests[0]["headers"]
        assert mine.get("authorization") == "Bearer s3cr3t" and mine.get("x-token") == "t0k"
        assert mine.get("cookie") == "sid=c00k1e"
        assert not {"authorization", "x-token", "cookie"} & set(theirs)
        assert theirs.get("referer") == "https://provider.example/"
    finally:
        bridge.close()


def test_the_sources_own_headers_go_to_its_own_server_alone(servers, tmp_path, at_home):
    """What may hold a token (Authorization, a provider's own header) goes
    with a request to the stream's own server; to another host the bridge
    now reads, only what opens nothing - as a tunnel there had it."""
    other = servers(HlsOrigin)
    lst = servers(HlsOrigin, segments=1)
    lst.base = f"http://127.0.0.1:{other.port}"              # another server than the stream's
    bridge = net_bridge.Bridge(Route(), headers=(("Authorization", "Bearer s3cr3t"),
                                                 ("Referer", "https://provider.example/")))
    try:
        _h, body = _fetch(bridge, bridge.alias(f"http://127.0.0.1:{lst.port}/live/list.m3u8"))
        seg = next(ln for ln in body.decode().splitlines() if ln.endswith("seg0.ts"))
        _fetch(bridge, seg)
        assert lst.requests[0]["headers"].get("authorization") == "Bearer s3cr3t"
        got = other.requests[0]["headers"]
        assert "authorization" not in got and got.get("referer") == "https://provider.example/"
    finally:
        bridge.close()
