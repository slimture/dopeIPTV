"""The home server found by name on the home network (services/server_mdns.py,
docs/design/server-api.md 7.6 and decision 12): DNS-SD over mDNS for
``_dopeiptv._tcp.local`` alone - its own names, never the computer's; only
its own questions; only from the home network, paced; the questions read
as from outside; announced and said goodbye to; off with the API and with
``--no-discovery``."""
from __future__ import annotations

import socket
import struct
from ipaddress import ip_interface

import pytest

from dopeiptv.core.home_net import OwnAddress
from dopeiptv.providers import mdns
from dopeiptv.services import server_mdns as sm

SID = "3f9c0b5e8d2a41c7b6e0f1a2d3c4b5a6"
SERVICE = "_dopeiptv._tcp.local"
OWN = [OwnAddress("eth0", ip_interface("192.168.1.20/24")),
       OwnAddress("eth0", ip_interface("fd00::20/64")),
       OwnAddress("eth0", ip_interface("fe80::20/64")),
       OwnAddress("wlan0", ip_interface("10.0.5.7/24")),
       OwnAddress("lo", ip_interface("127.0.0.1/8")),
       OwnAddress("eth1", ip_interface("203.0.113.5/24")),
       OwnAddress("eth2", ip_interface("100.64.3.3/24"))]


class FakeSock:
    def __init__(self):
        self.sent: list[tuple[bytes, tuple]] = []
        self.opts: list[tuple] = []

    def sendto(self, data, dest):
        self.sent.append((bytes(data), dest))

    def setsockopt(self, *a):
        self.opts.append(a)


def responder(clock=None, who=(SID, 3676), allowed=None, bind=""):
    t = [1000.0]
    r = sm.Responder(lambda: who, bind=bind, addresses=lambda: list(OWN),
                     allowed=allowed, clock=clock or (lambda: t[0]))
    r._read_own(force=True)
    return r, t


def ask(name=SERVICE, qtype=mdns.T_PTR, ident=0, qu=False):
    pkt = mdns.query([(mdns.labels(name), qtype)], ident)
    if qu:
        pkt = pkt[:-2] + struct.pack("!H", mdns.CLASS_IN | sm.TOP_BIT)
    return pkt


def records(pkt):
    return mdns.parse(pkt)


def test_the_records_name_the_server_by_its_id_alone():
    r, _t = responder()
    s = FakeSock()
    assert r.one(s, ask(), ("192.168.1.31", 5353))
    (pkt, dest), = s.sent
    assert dest == (sm.GROUP4, 5353), "a full querier's answer goes to the group"
    found = mdns.instances([(pkt, "192.168.1.20")], SERVICE)
    assert [(i.name, i.host, i.port, i.target, i.txt) for i in found] == [
        ("dopeIPTV 3f9c0b5e", "192.168.1.20", 3676, "dopeiptv-3f9c0b5e.local",
         {"id": SID, "api": "3676"})]
    # Its TXT holds the id and the API's port - nothing else, never the
    # computer's own name.
    txt = [v for n, t, v in records(pkt) if t == mdns.T_TXT]
    assert txt == [{"id": SID, "api": "3676"}]
    host = socket.gethostname().split(".")[0].encode()
    assert len(host) < 3 or host.lower() not in pkt.lower()
    # The interface it was asked on: the group, sent from 192.168.1.20.
    assert (socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton("192.168.1.20")) in s.opts


def test_its_addresses_are_its_home_ones_on_the_asker_s_network():
    own = sm.own_home(OWN)
    assert [str(a.address.ip) for a in own] == ["192.168.1.20", "fd00::20", "fe80::20",
                                                "10.0.5.7"], \
        "never loopback, a public address or carrier NAT's"
    assert sm.addresses_for(own, "192.168.1.31") == (("192.168.1.20",), ("fd00::20",))
    assert sm.addresses_for(own, "10.0.5.99") == (("10.0.5.7",), ("fd00::20",))
    assert sm.addresses_for(own, "172.16.0.9") == (("192.168.1.20", "10.0.5.7"), ("fd00::20",))
    # A link-local IPv6 address only of the interface asked on.
    idx = socket.if_nametoindex("lo") if hasattr(socket, "if_nametoindex") else 0
    lo = [OwnAddress("lo", ip_interface("fe80::99/64"))]
    if idx:
        assert sm.addresses_for(lo, "fe80::5", idx) == ((), ("fe80::99",))
    assert sm.addresses_for(lo, "fe80::5", 0) == ((), ())
    assert [str(a.address.ip) for a in sm.own_home(OWN, "10.0.5.7")] == ["10.0.5.7"], \
        "an API on one address tells that one alone"


def test_only_its_own_questions_are_answered():
    r, _t = responder()
    s = FakeSock()
    for name, qtype in (("_http._tcp.local", mdns.T_PTR), ("_services._dns-sd._udp.local",
                                                         mdns.T_PTR),
                        ("dopeIPTV 3f9c0b5f._dopeiptv._tcp.local", mdns.T_SRV),
                        ("dopeiptv-3f9c0b5e.local", mdns.T_PTR),
                        (SERVICE, mdns.T_TXT),
                        (socket.gethostname() + ".local", mdns.T_A)):
        assert not r.one(s, ask(name, qtype), ("192.168.1.31", 5353)), name
    assert not s.sent
    # Its instance's SRV, its host's A - any case, as DNS compares names.
    assert r.one(s, ask("DOPEIPTV 3F9C0B5E._dopeiptv._TCP.local", mdns.T_SRV),
                 ("192.168.1.31", 5353))
    assert r.one(s, ask("dopeiptv-3f9c0b5e.local", mdns.T_A), ("192.168.1.32", 5353))
    kinds = [{t for _n, t, _v in records(p)} for p, _d in s.sent]
    assert kinds == [{mdns.T_SRV, mdns.T_A}, {mdns.T_A}]


def test_only_the_home_network_is_answered():
    r, _t = responder()
    s = FakeSock()
    for who in ("203.0.113.9", "8.8.8.8", "127.0.0.1", "::1", "2001:db8::1", "0.0.0.0"):
        assert not r.one(s, ask(), (who, 5353)), who
    assert not s.sent
    for who in ("192.168.1.31", "10.1.2.3", "169.254.7.7", "fd12::5"):
        assert r.one(s, ask(qu=True), (who, 5353) if ":" not in who else (who, 5353, 0, 0)), who


def test_a_unicast_question_and_a_legacy_resolver_get_their_own_answers():
    r, _t = responder()
    s = FakeSock()
    assert r.one(s, ask(qu=True), ("192.168.1.31", 5353))
    assert s.sent[-1][1] == ("192.168.1.31", 5353), "the QU bit: answered to its sender"
    # A resolver asking from a port of its own (RFC 6762, 6.7): its id and
    # question back, TTLs of ten seconds at most, no cache-flush bit.
    assert r.one(s, ask(ident=0x4242), ("192.168.1.31", 40000))
    pkt, dest = s.sent[-1]
    assert dest == ("192.168.1.31", 40000)
    ident, flags, qd, an, _ns, ar = struct.unpack("!HHHHHH", pkt[:12])
    assert ident == 0x4242 and flags & 0x8000 and qd == 1 and an == 1
    assert len(pkt) <= sm.LEGACY_MAX
    at = 12
    _q, at = sm._read_name(pkt, at)
    at += 4
    for _ in range(an + ar):
        _n, at = sm._read_name(pkt, at)
        _t2, cls, ttl, size = struct.unpack("!HHIH", pkt[at:at + 10])
        assert ttl <= sm.TTL_LEGACY and not cls & sm.TOP_BIT
        at += 10 + size
    # The app's own reader finds it that way (providers/mdns.browse asks so).
    found = mdns.instances([(pkt, "192.168.1.20")], SERVICE)
    assert [i.port for i in found] == [3676]


def test_answers_are_paced():
    r, t = responder()
    s = FakeSock()
    assert r.one(s, ask(), ("192.168.1.31", 5353))
    assert not r.one(s, ask(), ("192.168.1.32", 5353)), "a record set multicast once a second"
    t[0] += sm.MULTICAST_GAP_S
    assert r.one(s, ask(), ("192.168.1.32", 5353))
    # One sender's budget, and every sender's together.
    many = sum(r.one(s, ask(qu=True), ("192.168.1.40", 5353)) for _ in range(100))
    assert many == sm.BURST
    total = sum(r.one(s, ask(qu=True), (f"10.9.{i // 200}.{i % 200 + 1}", 5353))
                for i in range(400))
    assert total <= sm.TOTAL_BURST


def test_the_questions_are_read_as_from_outside():
    assert sm.read_query(b"") is None and sm.read_query(b"\x00" * 11) is None
    assert sm.read_query(b"\x00" * (sm.PACKET_MAX + 1)) is None
    response = bytearray(ask())
    response[2] |= 0x80
    assert sm.read_query(bytes(response)) is None, "a response is no question"
    opcode = bytearray(ask())
    opcode[2] |= 0x08
    assert sm.read_query(bytes(opcode)) is None
    rcode = bytearray(ask())
    rcode[3] |= 0x01
    assert sm.read_query(bytes(rcode)) is None
    head = struct.pack("!HHHHHH", 0, 0, 2, 0, 0, 0)
    # A pointer to itself, forward, into the header, a loop: none read.
    for body in (b"\xc0\x0c" + b"\x00\x0c\x00\x01",
                 b"\xc0\x20" + b"\x00\x0c\x00\x01",
                 b"\xc0\x02" + b"\x00\x0c\x00\x01",
                 b"\x01a\xc0\x0c\x00\x0c\x00\x01"):
        assert sm.read_query(head + body) is None, body
    # A name longer than 255 octets.
    long_name = b"".join(b"\x3f" + b"a" * 63 for _ in range(4)) + b"\x00"
    assert sm.read_query(head[:4] + b"\x00\x01" + head[6:] + long_name + b"\x00\x01\x00\x01") \
        is None
    # A second question compressed against the first, as mDNSResponder sends.
    first = mdns.encode_name(mdns.labels(SERVICE)) + b"\x00\x0c\x00\x01"
    second = b"\x11dopeIPTV 3f9c0b5e\xc0\x0c" + b"\x00\x21\x80\x01"
    q = sm.read_query(head + first + second)
    assert q is not None and len(q.questions) == 2
    assert q.questions[1].name == (b"dopeiptv 3f9c0b5e", b"_dopeiptv", b"_tcp", b"local")
    assert q.questions[1].unicast and q.questions[1].qtype == sm.T_SRV
    # No more questions read than QUESTIONS_MAX, whatever the count says.
    many = struct.pack("!HHHHHH", 0, 0, 0xFFFF, 0, 0, 0) + first * 40
    assert len(sm.read_query(many).questions) == sm.QUESTIONS_MAX


def test_an_answer_holds_a_bounded_number_of_addresses():
    own = [OwnAddress("eth0", ip_interface(f"10.0.{i}.1/24")) for i in range(40)]
    v4, v6 = sm.addresses_for(own, "172.16.0.1")
    assert len(v4) == sm.ADDRESSES_MAX
    pkt = sm.response(sm.Records(sm.Names(SID), 3676, v4 * 5, v6), sm.KINDS)
    assert sum(1 for _n, t, _v in records(pkt) if t == mdns.T_A) == sm.ADDRESSES_MAX
    assert len(pkt) < 1024


def test_it_is_announced_as_it_starts_and_says_goodbye_as_it_stops(monkeypatch):
    sent: list[tuple[bool, object, bytes]] = []
    r = sm.Responder(lambda: (SID, 3676), port=0, addresses=lambda: list(OWN),
                     allowed=lambda ip: True)
    monkeypatch.setattr(r, "_multicast", lambda sock, pkt, six, where: sent.append((six, where,
                                                                                     pkt)))
    if not r.start():
        pytest.skip("no UDP socket here")
    try:
        import time
        deadline = time.monotonic() + 5
        while sum(1 for six, _w, _p in sent if not six) < 4 and time.monotonic() < deadline:
            time.sleep(0.05)
        v4 = [(w, p) for six, w, p in sent if not six]
        assert {w for w, _p in v4} == {"192.168.1.20", "10.0.5.7"}, "on each home interface"
        assert len(v4) >= 4, "twice, a second apart"
        first = records(v4[0][1])
        assert {t for _n, t, _v in first} >= {mdns.T_PTR, mdns.T_SRV, mdns.T_TXT, mdns.T_A}
        # Asked by a resolver over loopback (allowed here for the test).
        found = mdns.browse(SERVICE, timeout=1.0, addr=("127.0.0.1", r._s4.getsockname()[1]))
        assert [(i.name, i.port, i.txt) for i in found] == [
            ("dopeIPTV 3f9c0b5e", 3676, {"id": SID, "api": "3676"})]
    finally:
        sent.clear()
        r.stop()
    goodbye = [p for six, _w, p in sent if not six]
    assert goodbye, "a goodbye as it stops"
    for pkt in goodbye:
        at = 12
        _ident, _f, _qd, an, _ns, ar = struct.unpack("!HHHHHH", pkt[:12])
        for _ in range(an + ar):
            _n, at = sm._read_name(pkt, at)
            ttl = struct.unpack("!I", pkt[at + 4:at + 8])[0]
            assert ttl == 0
            at += 10 + struct.unpack("!H", pkt[at + 8:at + 10])[0]
    assert not r.running


def test_the_goodbye_is_said_once_the_api_has_stopped():
    alive = [True]
    r = sm.Responder(lambda: (SID, 3676) if alive[0] else None, addresses=lambda: list(OWN))
    r._read_own(force=True)
    assert r.announcements()
    alive[0] = False
    assert not r.announcements(), "nothing announced for an API that does not run"
    assert r.announcements(ttl=0), "its goodbye still said, by the names it had"


def test_it_stays_quiet_while_the_api_does_not_run():
    r, _t = responder(who=None)
    s = FakeSock()
    assert not r.one(s, ask(), ("192.168.1.31", 5353)) and not s.sent


def test_the_api_starts_and_stops_it_with_discovery(monkeypatch, tmp_path):
    from dopeiptv.services import server_api as sa

    made = []

    class Fake:
        def __init__(self, who, bind="", port=0):
            self.who, self.bind, self.port = who, bind, port
            self.stopped = False
            made.append(self)

        def start(self):
            return True

        def stop(self):
            self.stopped = True

    monkeypatch.setattr(sm, "Responder", Fake)

    class Api:
        bind, sid, port, running = "0.0.0.0", SID, 3676, True
    got = sa.start_announcer(Api())
    assert got is made[0] and got.who() == (SID, 3676) and got.bind == "0.0.0.0"
    Api.bind = "127.0.0.1"
    assert sa.start_announcer(Api()) is None, "a standby's API on loopback alone: none"
    import inspect
    src = inspect.getsource(sa.start_api)
    assert "api.announcer = start_announcer(api) if discovery else None" in src
    stop = inspect.getsource(sa.ApiServer.stop)
    assert "announcer.stop()" in stop
