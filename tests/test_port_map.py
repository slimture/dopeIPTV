"""The router asked to let the home server's API in from away
(providers/port_map.py): PCP, NAT-PMP and UPnP against routers of the
test's own on this computer, the order they are tried in, what a router's
no is said as, renewing and taking away, the gateway as each system tells
it, a kept mapping read as from outside, and the keeper."""
from __future__ import annotations

import socket
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from dopeiptv.providers import port_map as pm


class FakeRouter:
    """A router of PCP and NAT-PMP on 127.0.0.1: *pcp* None for one that
    does not hear version 2 (it answers version 0), *results* what it
    answers in turn (0 for success)."""

    def __init__(self, pcp: bool = True, pmp: bool = True, result: int = 0,
                 external: int = 0, outside: str = "81.2.69.160", lifetime: int = 7200,
                 silent: bool = False, wrong_nonce: bool = False) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.pcp, self.pmp, self.result = pcp, pmp, result
        self.external, self.outside, self.lifetime = external, outside, lifetime
        self.silent, self.wrong_nonce = silent, wrong_nonce
        self.heard: list[bytes] = []
        self.maps: dict[int, tuple[int, int]] = {}
        self._stop = False
        self._t = threading.Thread(target=self._serve, daemon=True)
        self._t.start()

    def _serve(self) -> None:
        self.sock.settimeout(0.1)
        while not self._stop:
            try:
                data, who = self.sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                return
            self.heard.append(data)
            if self.silent:
                continue
            answer = self._answer(data)
            if answer:
                self.sock.sendto(answer, who)

    def _answer(self, data: bytes) -> bytes:
        if data[0] == 2:
            if not self.pcp:
                return struct.pack("!BBHI", 0, 128 + 1, 1, 0) + b"\0" * 4
            lifetime = struct.unpack("!I", data[4:8])[0]
            nonce = data[24:36]
            if self.wrong_nonce:
                nonce = bytes(12)
            internal, suggested = struct.unpack("!HH", data[40:44])
            external = self.external or suggested
            if lifetime == 0:
                self.maps.pop(internal, None)
            elif self.result == 0:
                self.maps[internal] = (external, lifetime)
            head = struct.pack("!BBBBII", 2, 0x81, 0, self.result,
                               min(lifetime, self.lifetime), 1234) + bytes(12)
            return head + nonce + struct.pack("!B3xHH", data[36], internal, external) + \
                pm._ip16(self.outside)
        if not self.pmp:
            return b""
        if data == b"\0\0":
            return struct.pack("!BBHI", 0, 128, 0, 1) + socket.inet_aton(self.outside)
        if len(data) == 12 and data[1] in (1, 2):
            _v, _op, _r, internal, suggested, lifetime = struct.unpack("!BBHHHI", data)
            external = self.external or suggested
            if lifetime == 0:
                self.maps.pop(internal, None)
            elif self.result == 0:
                self.maps[internal] = (external, lifetime)
            return struct.pack("!BBHIHHI", 0, 128 + data[1], self.result, 1, internal,
                               0 if lifetime == 0 else external, min(lifetime, self.lifetime))
        return b""

    def close(self) -> None:
        self._stop = True
        self.sock.close()


@pytest.fixture()
def router():
    made: list[FakeRouter] = []

    def make(**kw) -> FakeRouter:
        r = FakeRouter(**kw)
        made.append(r)
        return r
    yield make
    for r in made:
        r.close()


def test_pcp_forwards_the_port_and_says_the_router_s_outside_address(router):
    r = router()
    m = pm.open_v4(3676, 3676, router="127.0.0.1", port=r.port, ways=("pcp", "natpmp"))
    assert (m.way, m.family, m.internal, m.external) == ("pcp", 4, 3676, 3676)
    assert m.outside == "81.2.69.160" and m.lifetime == 7200 and len(m.nonce) == 24
    assert r.maps == {3676: (3676, 7200)}
    sent = r.heard[0]
    assert len(sent) == 60 and sent[0] == 2 and sent[1] == 1, "a 60-byte MAP, version 2"
    assert sent[8:24] == pm._ip16("127.0.0.1"), "the client's own address in it"
    assert pm.kind_of(m.outside) == "public"

    again = pm.renew(m, port=r.port)
    assert again.nonce == m.nonce, "renewed with its nonce: the router knows it as the same"
    assert r.heard[-1][24:36] == bytes.fromhex(m.nonce)
    pm.close(again, port=r.port)
    assert r.maps == {} and struct.unpack("!I", r.heard[-1][4:8])[0] == 0


def test_wireguard_s_port_is_asked_for_over_udp_every_way(router, igd):
    """PCP's protocol 17, NAT-PMP's opcode 1, UPnP's "UDP" and pinhole 17 -
    renewed and taken away as UDP too, and kept as such."""
    r = router()
    m = pm.open_v4(51820, 51820, router="127.0.0.1", port=r.port, ways=("pcp",),
                   protocol="udp")
    assert m.protocol == "udp" and r.heard[0][36] == 17, "PCP: UDP's number"
    assert pm.renew(m, port=r.port).protocol == "udp" and r.heard[-1][36] == 17
    pm.close(m, port=r.port)
    assert r.heard[-1][36] == 17 and r.maps == {}
    assert pm.Mapping.from_dict(m.to_dict()) == m
    r = router(pcp=False)
    m = pm.open_v4(51820, 51820, router="127.0.0.1", port=r.port, ways=("pcp", "natpmp"),
                   protocol="udp")
    assert (m.way, m.protocol) == ("natpmp", "udp")
    assert any(len(h) == 12 and h[1] == 1 for h in r.heard), "NAT-PMP: the UDP opcode"
    pm.close(m, port=r.port)
    assert r.heard[-1][1] == 1 and r.maps == {}
    g = igd()
    found = pm.describe_igd(g.location)
    m = pm.open_v4(51820, 51820, router="", ways=("upnp",), igd=lambda _r: found,
                   protocol="udp")
    assert m.protocol == "udp" and "<NewProtocol>UDP<" in dict(g.calls)["AddPortMapping"]
    pm.close(m)
    assert "<NewProtocol>UDP<" in g.calls[-1][1]
    hole = pm.open_v6(51820, "2001:db8::2", router="", ways=("upnp",), igd=lambda _r: found,
                      protocol="udp")
    assert hole.protocol == "udp" and "<Protocol>17<" in dict(g.calls)["AddPinhole"]
    # What a run before kept: TCP's when it says nothing, never another word.
    d = {k: v for k, v in m.to_dict().items() if k != "protocol"}
    assert pm.Mapping.from_dict(d).protocol == "tcp"
    assert pm.Mapping.from_dict({**d, "protocol": "sctp"}) is None
    # A keeper of UDP takes no TCP mapping a run before kept for the API.
    tcp = pm.Mapping("pcp", 4, 51820, 51820, "81.2.69.160", 7200, "192.168.1.1",
                     nonce="ab" * 12)
    asked: list[dict] = []
    keeper = pm.RouterPort(51820, 51820, {"v4": tcp.to_dict()}, None, v6=lambda: [],
                           opener=lambda *a, **k: asked.append(k) or m, protocol="udp")
    keeper.start()
    until = time.monotonic() + 3
    while time.monotonic() < until and not asked:
        time.sleep(0.02)
    keeper.stop()
    assert asked and asked[0]["protocol"] == "udp" and asked[0]["nonce"] == ""


def test_a_router_that_hears_nat_pmp_alone_is_asked_so(router):
    r = router(pcp=False)
    m = pm.open_v4(3676, 40000, router="127.0.0.1", port=r.port, ways=("pcp", "natpmp"))
    assert (m.way, m.external, m.outside) == ("natpmp", 40000, "81.2.69.160")
    assert r.maps == {3676: (40000, 7200)}
    pm.close(m, port=r.port)
    assert r.maps == {}


def test_the_router_s_port_and_its_no(router):
    r = router(external=41000)
    m = pm.open_v4(3676, 3676, router="127.0.0.1", port=r.port, ways=("pcp",))
    assert m.external == 41000, "the port the router gave, not the one asked for"
    for result, why in ((2, pm.REFUSED), (8, pm.TAKEN), (11, pm.TAKEN), (7, pm.FAILED),
                        (99, pm.FAILED)):
        no = router(result=result)
        with pytest.raises(pm.PortMapError) as e:
            pm.open_v4(3676, 3676, router="127.0.0.1", port=no.port, ways=("pcp",))
        assert e.value.why == why and no.maps == {}
    pmp_no = router(pcp=False, result=2)
    with pytest.raises(pm.PortMapError) as e:
        pm.open_v4(3676, 3676, router="127.0.0.1", port=pmp_no.port, ways=("pcp", "natpmp"))
    assert e.value.why == pm.REFUSED


def test_an_answer_that_is_not_the_router_s_to_this_request_is_not_taken(router):
    r = router(wrong_nonce=True)
    t = time.monotonic()
    with pytest.raises(pm.PortMapError) as e:
        pm.open_v4(3676, 3676, router="127.0.0.1", port=r.port, ways=("pcp",))
    assert e.value.why == pm.NONE and len(r.heard) == pm.TRIES
    assert time.monotonic() - t < 3, "the tries are short: a person waits"
    quiet = router(silent=True)
    with pytest.raises(pm.PortMapError) as e:
        pm.open_v4(3676, 3676, router="127.0.0.1", port=quiet.port, ways=("pcp", "natpmp"))
    assert e.value.why == pm.NONE
    assert all(d[0] == 2 for d in quiet.heard), "PCP unanswered: no NAT-PMP after it"


def test_nothing_there_is_said_at_once():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    t = time.monotonic()
    with pytest.raises(pm.PortMapError) as e:
        pm.open_v4(3676, 3676, router="127.0.0.1", port=port, ways=("pcp", "natpmp"))
    assert e.value.why == pm.NONE and time.monotonic() - t < 2


def test_the_packets_are_read_by_their_exact_form():
    nonce = bytes(range(12))
    good = struct.pack("!BBBBII", 2, 0x81, 0, 0, 60, 1) + bytes(12) + nonce + \
        struct.pack("!B3xHH", 6, 3676, 3676) + pm._ip16("81.2.69.160")
    got = pm.parse_pcp(good)
    assert isinstance(got, pm.PcpAnswer) and got.address == "81.2.69.160"
    assert pm.parse_pcp(good + b"\0" * 4) is not None, "an option after it passed over"
    for bad in (good[:-1], good + b"\0", good[:59], b"", bytes([2, 0x01]) + good[2:],
                bytes([1]) + good[1:], good + b"\0" * 1100):
        assert pm.parse_pcp(bad) is None, bad[:4]
    assert pm.parse_pcp(b"\0\x81\0\x01") == pm.OLDER
    assert pm.parse_pmp(struct.pack("!BBHIHHI", 0, 130, 0, 1, 3676, 4000, 60)) == \
        (0, 3676, 4000, 60)
    assert pm.parse_pmp(struct.pack("!BBHIHHI", 0, 129, 0, 1, 3676, 4000, 60)) is None
    assert pm.parse_pmp_outside(struct.pack("!BBHI", 0, 128, 0, 1) + bytes([1, 2, 3, 4])) == \
        "1.2.3.4"
    assert pm.parse_pmp_outside(struct.pack("!BBHI", 0, 128, 3, 1) + bytes(4)) is None


def test_what_the_router_s_outside_address_says():
    assert pm.kind_of("81.2.69.160") == "public"
    assert pm.kind_of("100.64.1.2") == "cgnat" and pm.kind_of("100.127.255.1") == "cgnat"
    assert pm.kind_of("192.168.0.2") == "private" and pm.kind_of("10.0.0.1") == "private"
    for unknown in ("", "0.0.0.0", "2001:db8::1", "nonsense"):
        assert pm.kind_of(unknown) == "unknown"


def test_the_gateway_as_each_system_tells_it():
    linux = ("Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\n"
             "wg0\t00000000\t0100000A\t0003\t0\t0\t50\t00000000\n"
             "eth0\t00000000\t0101A8C0\t0003\t0\t0\t100\t00000000\n"
             "eth0\t0001A8C0\t00000000\t0001\t0\t0\t100\t00FFFFFF\n")
    assert pm.parse_route(linux) == "10.0.0.1", "the lowest metric"
    assert pm.parse_route(linux.replace("0100000A\t0003", "0100000A\t0001")) == "192.168.1.1"
    public = "x\neth0\t00000000\t08080808\t0003\t0\t0\t1\t00000000\n"
    assert pm.parse_route(public) == "", "never a gateway on the internet"
    v6 = ("00000000000000000000000000000000 00 00000000000000000000000000000000 00 "
          "fe800000000000000000000000000001 00000400 00000001 00000000 00000003 eth0\n")
    assert pm.parse_route6(v6) == ("fe80::1", "eth0")
    assert pm.parse_route_get("   route to: default\ngateway: 192.168.1.1\n") == \
        ("192.168.1.1", "")
    assert pm.parse_route_get("gateway: fe80::1%en0\n") == ("fe80::1", "en0")
    assert pm.parse_route_get("gateway: 8.8.8.8\n") == ("", "")
    win4 = ("Network Destination        Netmask          Gateway       Interface  Metric\n"
            "          0.0.0.0          0.0.0.0      192.168.1.1    192.168.1.23     25\n"
            "          0.0.0.0          0.0.0.0         10.8.0.1        10.8.0.5    281\n")
    assert pm.parse_route_print(win4) == ("192.168.1.1", "")
    win6 = (" If Metric Network Destination      Gateway\n"
            " 13    281 ::/0                     fe80::1\n")
    assert pm.parse_route_print(win6, 6) == ("fe80::1", "13")


def test_a_kept_mapping_is_read_as_from_outside():
    m = pm.Mapping("pcp", 4, 3676, 3676, "81.2.69.160", 7200, "192.168.1.1",
                   nonce="ab" * 12, client="192.168.1.20")
    assert pm.Mapping.from_dict(m.to_dict()) == m
    up = pm.Mapping("upnp", 6, 3676, 3676, "2001:db8::2", 3600, "http://192.168.1.1:49000/ctl",
                    service="urn:schemas-upnp-org:service:WANIPv6FirewallControl:1",
                    client="2001:db8::2", pinhole="17")
    assert pm.Mapping.from_dict(up.to_dict()) == up
    d = m.to_dict()
    for change in ({"way": "x"}, {"family": 5}, {"internal": 0}, {"external": 70000},
                   {"router": "8.8.8.8"}, {"nonce": "zz"}, {"outside": 5},
                   {"way": "natpmp", "family": 6}, {"router": "x" * 600}):
        assert pm.Mapping.from_dict({**d, **change}) is None, change
    assert pm.Mapping.from_dict({**up.to_dict(), "router": "file:///x"}) is None
    assert pm.Mapping.from_dict({**up.to_dict(), "pinhole": "1; drop"}) is None
    assert pm.Mapping.from_dict(None) is None and pm.Mapping.from_dict([]) is None


IGD_XML = """<?xml version="1.0"?>
<root xmlns="urn:schemas-upnp-org:device-1-0">
 <device><deviceType>urn:schemas-upnp-org:device:InternetGatewayDevice:2</deviceType>
  <deviceList><device><deviceList><device>
   <serviceList>
    <service><serviceType>urn:schemas-upnp-org:service:WANIPConnection:2</serviceType>
     <controlURL>/ctl/ip</controlURL></service>
    <service><serviceType>urn:schemas-upnp-org:service:WANIPv6FirewallControl:1</serviceType>
     <controlURL>/ctl/fw</controlURL></service>
   </serviceList>
  </device></deviceList></device></deviceList>
 </device>
</root>"""


class FakeIgd:
    """A router of UPnP's: its description and its two services."""

    def __init__(self, error: str = "", permanent_only: bool = False) -> None:
        self.calls: list[tuple[str, str]] = []
        self.error = error
        self.permanent_only = permanent_only
        igd = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a):
                pass

            def do_GET(self):
                body = IGD_XML.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/xml")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                text = self.rfile.read(n).decode()
                action = self.headers.get("SOAPAction", "").strip('"').split("#")[-1]
                igd.calls.append((action, text))
                fail = igd.error if action in ("AddPortMapping", "AddPinhole") else ""
                if action == "AddPortMapping" and igd.permanent_only and \
                        "<NewLeaseDuration>0<" not in text:
                    fail = "725"
                if fail:
                    body = (f"<s:Envelope xmlns:s='http://schemas.xmlsoap.org/soap/envelope/'>"
                            f"<s:Body><s:Fault><detail><UPnPError><errorCode>{fail}</errorCode>"
                            f"</UPnPError></detail></s:Fault></s:Body></s:Envelope>").encode()
                    self.send_response(500)
                else:
                    inner = {"GetExternalIPAddress": "<NewExternalIPAddress>100.70.1.2"
                                                     "</NewExternalIPAddress>",
                             "AddPinhole": "<UniqueID>42</UniqueID>"}.get(action, "")
                    body = (f"<s:Envelope xmlns:s='http://schemas.xmlsoap.org/soap/envelope/'>"
                            f"<s:Body><u:{action}Response xmlns:u='x'>{inner}"
                            f"</u:{action}Response></s:Body></s:Envelope>").encode()
                    self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.location = f"http://127.0.0.1:{self.httpd.server_port}/desc.xml"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture()
def igd():
    made: list[FakeIgd] = []

    def make(**kw) -> FakeIgd:
        g = FakeIgd(**kw)
        made.append(g)
        return g
    yield make
    for g in made:
        g.close()


def test_upnp_forwards_the_port_and_opens_the_ipv6_firewall(igd):
    g = igd()
    found = pm.describe_igd(g.location)
    assert found is not None and found.wan_url.endswith("/ctl/ip")
    assert found.fw_type.endswith("WANIPv6FirewallControl:1")
    m = pm.open_v4(3676, 3676, router="", ways=("upnp",), igd=lambda _r: found)
    assert (m.way, m.external, m.outside) == ("upnp", 3676, "100.70.1.2")
    assert pm.kind_of(m.outside) == "cgnat", "the provider's shared address: said so"
    add = dict(g.calls)["AddPortMapping"]
    assert "<NewInternalClient>127.0.0.1<" in add and "<NewProtocol>TCP<" in add
    assert "<NewPortMappingDescription>dopeIPTV<" in add
    pm.close(m)
    assert g.calls[-1][0] == "DeletePortMapping"

    hole = pm.open_v6(3676, "2001:db8::2", router="", ways=("upnp",), igd=lambda _r: found)
    assert (hole.family, hole.pinhole, hole.outside) == (6, "42", "2001:db8::2")
    assert "<InternalClient>2001:db8::2<" in dict(g.calls)["AddPinhole"]
    assert pm.renew(hole) == hole and g.calls[-1][0] == "UpdatePinhole"
    pm.close(hole)
    assert g.calls[-1][0] == "DeletePinhole" and "<UniqueID>42<" in g.calls[-1][1]


def test_upnp_s_no_and_a_router_that_keeps_only_permanent_forwards(igd):
    g = igd(permanent_only=True)
    found = pm.describe_igd(g.location)
    m = pm.open_v4(3676, 3676, router="", ways=("upnp",), igd=lambda _r: found)
    assert m.lifetime == 0, "asked again for a permanent one"
    assert pm.renew(m) == m, "a permanent one is not asked for again"
    for code, why in (("718", pm.TAKEN), ("606", pm.REFUSED), ("501", pm.FAILED)):
        no = igd(error=code)
        f = pm.describe_igd(no.location)
        with pytest.raises(pm.PortMapError) as e:
            pm.open_v4(3676, 3676, router="", ways=("upnp",), igd=lambda _r, f=f: f)
        assert e.value.why == why
    with pytest.raises(pm.PortMapError) as e:
        pm.open_v4(3676, 3676, router="", ways=("upnp",), igd=lambda _r: None)
    assert e.value.why == pm.NONE


def test_an_igd_s_control_address_is_only_on_the_device_that_answered():
    from dopeiptv.core import safe_xml
    xml = IGD_XML.replace("/ctl/ip", "http://10.9.9.9/ctl").replace("/ctl/fw", "file:///x")
    root = safe_xml.fromstring(xml.encode(), "test")
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    assert pm.parse_igd(root, "http://192.168.1.1:49000/desc.xml") is None


def test_find_igd_takes_the_gateway_s_own_and_never_one_off_the_home_network():
    asked: list[str] = []

    def describe(loc: str):
        asked.append(loc)
        return pm.Igd(loc, wan_url=loc + "/ctl", wan_type=pm._WAN[0] + "1")
    found = ["http://192.168.1.50:5000/d.xml", "http://8.8.8.8/d.xml",
             "http://192.168.1.1:49000/d.xml", "http://127.0.0.1/d.xml"]
    got = pm.find_igd("192.168.1.1", search=lambda **_k: found, describe=describe)
    assert got is not None and got.location == "http://192.168.1.1:49000/d.xml"
    asked.clear()
    pm.find_igd("", search=lambda **_k: ["http://8.8.8.8/d.xml", "http://127.0.0.1/d.xml"],
                describe=describe)
    assert asked == []


def test_the_keeper_renews_what_was_kept_tries_again_and_takes_away():
    events: list[tuple[str, int]] = []
    opened: list[tuple] = []
    told: list[tuple[dict, int]] = []
    m4 = pm.Mapping("pcp", 4, 3676, 3676, "81.2.69.160", 2, "192.168.1.1", nonce="cd" * 12)
    m6 = pm.Mapping("pcp", 6, 3676, 3676, "2001:db8::2", 2, "fe80::1", nonce="ef" * 12,
                    client="2001:db8::2", scope=2)
    kept = {**m4.to_dict(), "nonce": "aa" * 12}
    misses = [pm.PortMapError(pm.NONE)]

    def open4(internal, external, nonce=""):
        opened.append(("4", internal, external, nonce))
        return m4

    def open6(internal, address, nonce=""):
        opened.append(("6", internal, address, nonce))
        return m6

    def renewer(m):
        events.append(("renew", m.family))
        if m.family == 4 and misses:
            raise misses.pop()
        return m

    def closer(m):
        events.append(("close", m.family))

    keeper = pm.RouterPort(3676, 3676, {"v4": kept},
                           lambda k, port: told.append((k, port)),
                           v6=lambda: ["2001:db8::2"], opener=open4, opener6=open6,
                           renewer=renewer, closer=closer)
    old_least = pm.RENEW_LEAST
    pm.RENEW_LEAST = 0
    try:
        keeper.start()
        until = time.monotonic() + 6
        while time.monotonic() < until and events.count(("renew", 4)) < 2:
            time.sleep(0.05)
    finally:
        pm.RENEW_LEAST = old_least
    assert events[0] == ("renew", 4), "what a run before kept is renewed first"
    assert ("4", 3676, 3676, "aa" * 12) in opened, "after a miss, opened with its nonce"
    assert events.count(("renew", 4)) >= 2, "and renewed once open again"
    st = keeper.state()
    assert st["v4"] == {"way": "pcp", "port": 3676, "outside": "81.2.69.160"}
    assert st["v6"] == {"way": "pcp", "port": 3676, "address": "2001:db8::2"}
    assert st["kind"] == "public" and st["why4"] == ""
    assert any(port == 3676 for _k, port in told)
    keeper.stop()
    assert ("close", 4) in events and ("close", 6) in events
    assert told[-1] == ({"v4": None, "v6": None}, 0)
    assert keeper.state()["v4"] is None


def test_a_kept_forward_of_another_port_is_taken_away_first():
    events: list[str] = []
    old = pm.Mapping("upnp", 4, 3000, 3000, "81.2.69.160", 0, "http://192.168.1.1/ctl",
                     service=pm._WAN[0] + "1", client="192.168.1.20")
    new = pm.Mapping("pcp", 4, 3676, 3676, "81.2.69.160", 7200, "192.168.1.1", nonce="cd" * 12)
    keeper = pm.RouterPort(3676, 3676, {"v4": old.to_dict()}, None, v6=lambda: [],
                           opener=lambda *_a, **_k: events.append("open") or new,
                           closer=lambda m: events.append(f"close {m.internal}"))
    keeper.start()
    until = time.monotonic() + 3
    while time.monotonic() < until and keeper.state()["v4"] is None:
        time.sleep(0.02)
    keeper.stop()
    assert events[:2] == ["close 3000", "open"]


def test_the_keeper_says_a_miss_and_tells_no_port():
    told: list[int] = []

    def open4(*_a, **_k):
        raise pm.PortMapError(pm.REFUSED, "PCP 2")
    keeper = pm.RouterPort(3676, 3676, None, lambda _k, port: told.append(port),
                           v6=lambda: [], opener=open4)
    keeper.start()
    until = time.monotonic() + 3
    while time.monotonic() < until and keeper.state()["why4"] != pm.REFUSED:
        time.sleep(0.02)
    st = keeper.state()
    assert st["why4"] == pm.REFUSED and st["v4"] is None and st["v6"] is None
    keeper.stop()
    assert told and set(told) == {0}


def _taken_until(free: set[int], asked: list[int]):
    def open4(internal, external, nonce="", protocol="tcp"):
        asked.append(external)
        if external not in free:
            raise pm.PortMapError(pm.TAKEN, "UPnP 718")
        return pm.Mapping("upnp", 4, internal, external, "81.2.69.160", 3600,
                          "http://192.168.1.1/ctl", service=pm._WAN[0] + "1",
                          client="192.168.1.20")
    return open4


def _settled(keeper, until_s: float = 3.0) -> dict:
    until = time.monotonic() + until_s
    while time.monotonic() < until:
        st = keeper.state()
        if st["v4"] is not None or st["why4"]:
            return st
        time.sleep(0.02)
    return keeper.state()


def test_a_port_another_device_has_moves_the_api_s_to_the_next_free_one():
    asked: list[int] = []
    told: list[int] = []
    keeper = pm.RouterPort(3676, 3676, None, lambda _k, port: told.append(port),
                           v6=lambda: [], opener=_taken_until({3678}, asked),
                           move=pm.MOVE_TRIES)
    keeper.start()
    st = _settled(keeper)
    keeper.stop()
    assert asked[:3] == [3676, 3677, 3678]
    assert st["v4"]["port"] == 3678 and st["moved_from"] == 3676 and st["why4"] == ""
    assert 3678 in told, "the port devices away ask at is the one it got"


def test_a_moved_port_is_asked_first_again_and_kept_from_a_run_before():
    m = pm.Mapping("upnp", 4, 3676, 3679, "81.2.69.160", 3600, "http://192.168.1.1/ctl",
                   service=pm._WAN[0] + "1", client="192.168.1.20")
    asked: list[int] = []

    def renewer(_m):
        raise pm.PortMapError(pm.NONE)      # the router forgot it: opened again
    # The opener records the requested port before it returns. Only the
    # callback sees a published mapping after the failed renewal.
    reopened = threading.Event()

    def changed(_state, port):
        if port:
            reopened.set()

    keeper = pm.RouterPort(3676, 3676, {"v4": m.to_dict()}, changed, v6=lambda: [],
                           opener=_taken_until({3679}, asked), renewer=renewer,
                           closer=lambda _m: None, move=pm.MOVE_TRIES)
    assert keeper.state()["moved_from"] == 3676, "a kept move is one"
    old_least = pm.RENEW_LEAST
    pm.RENEW_LEAST = 0
    try:
        keeper.start()
        assert reopened.wait(3)
        st = keeper.state()
    finally:
        pm.RENEW_LEAST = old_least
        keeper.stop()
    assert asked[0] == 3679, "the port it got before, first"
    assert st["v4"]["port"] == 3679 and st["moved_from"] == 3676


def test_every_port_taken_is_said_and_without_move_none_other_is_asked():
    asked: list[int] = []
    keeper = pm.RouterPort(3676, 3676, None, None, v6=lambda: [],
                           opener=_taken_until(set(), asked), move=pm.MOVE_TRIES)
    keeper.start()
    st = _settled(keeper)
    keeper.stop()
    assert st["why4"] == pm.TAKEN and st["v4"] is None and st["moved_from"] == 0
    assert asked == list(range(3676, 3677 + pm.MOVE_TRIES))
    # WireGuard's keeper never moves: a phone's tunnel names its port.
    asked.clear()
    keeper = pm.RouterPort(51820, 51820, None, None, v6=lambda: [],
                           opener=_taken_until({51821}, asked), protocol="udp")
    keeper.start()
    st = _settled(keeper)
    keeper.stop()
    assert asked == [51820] and st["why4"] == pm.TAKEN


def test_a_port_the_router_chose_itself_is_no_move():
    def open4(internal, external, nonce=""):
        return pm.Mapping("pcp", 4, internal, 40000, "81.2.69.160", 7200, "192.168.1.1",
                          nonce="cd" * 12)
    keeper = pm.RouterPort(3676, 3676, None, None, v6=lambda: [], opener=open4,
                           move=pm.MOVE_TRIES)
    keeper.start()
    st = _settled(keeper)
    keeper.stop()
    assert st["v4"]["port"] == 40000 and st["moved_from"] == 0
