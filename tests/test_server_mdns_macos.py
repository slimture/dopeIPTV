"""The home server's mDNS answer on a Mac (services/server_mdns.py), as
written: its interfaces read through Qt's QtNetwork (core/home_net), only
the home's joined, answered and announced on - never AWDL's (awdl, llw), a
VPN's utun, a VM's or Internet Sharing's bridge, the link to the Mac's own
processors (anpi) or its access point (ap) -, and its sockets set up as
macOS asks: SO_REUSEADDR with SO_REUSEPORT beside mDNSResponder, none of
Linux's own options, a group joined per interface address (IPv4) and by
index (IPv6), the interface to send on as an in_addr (IPv4) and an index
(IPv6)."""
from __future__ import annotations

import socket
import struct
import sys

import pytest

from dopeiptv.core import home_net
from dopeiptv.providers import mdns
from dopeiptv.services import server_mdns as sm
from tests.test_home_net_macos import MAC_INDEX, fake_qt_network

SID = "3f9c0b5e8d2a41c7b6e0f1a2d3c4b5a6"
SERVICE = "_dopeiptv._tcp.local"
EN0 = MAC_INDEX["en0"]


@pytest.fixture
def mac(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setitem(sys.modules, "PyQt6.QtNetwork", fake_qt_network())
    monkeypatch.setattr(sm, "_index", lambda name: MAC_INDEX.get(name, 0))


class FakeSock:
    def __init__(self):
        self.sent: list[tuple[bytes, tuple]] = []
        self.opts: list[tuple] = []

    def sendto(self, data, dest):
        self.sent.append((bytes(data), dest))

    def setsockopt(self, *a):
        self.opts.append(a)


def responder():
    """A Responder reading this computer's own addresses itself
    (core/home_net.own_addresses: the fake Mac's), Nerd off."""
    r = sm.Responder(lambda: (SID, 3676), others=lambda: [])
    r._read_own(force=True)
    return r


def ask(qu=False):
    pkt = mdns.query([(mdns.labels(SERVICE), mdns.T_PTR)], 0)
    if qu:
        pkt = pkt[:-2] + struct.pack("!H", mdns.CLASS_IN | sm.TOP_BIT)
    return pkt


def test_only_the_home_s_interface_is_the_responder_s(mac):
    r = responder()
    assert {a.name for a in r._own} == {"en0"}
    assert [str(a.address.ip) for a in r._own] == [
        "192.168.1.40", "fe80::1c2b:3d4e:5f60:7182", "fd00::40"]


def test_its_groups_are_joined_on_the_home_s_interface_alone(mac):
    r = responder()
    r._s4, r._s6 = FakeSock(), FakeSock()
    r._join()
    joins4 = [o for o in r._s4.opts if o[1] == socket.IP_ADD_MEMBERSHIP]
    assert joins4 == [(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                       socket.inet_aton(sm.GROUP4) + socket.inet_aton("192.168.1.40"))], \
        "ip_mreq: the group and the interface's address"
    joins6 = [o for o in r._s6.opts if o[1] == socket.IPV6_JOIN_GROUP]
    assert joins6 == [(socket.IPPROTO_IPV6, socket.IPV6_JOIN_GROUP,
                       socket.inet_pton(socket.AF_INET6, sm.GROUP6) + struct.pack("@I", EN0))], \
        "ipv6_mreq: the group and the interface's index - never awdl0's, llw0's or utun0's"


def test_only_the_home_s_devices_are_answered(mac):
    r = responder()
    for who, scope in (("192.168.1.31", 0), ("fd00::77", 0), ("fe80::5", EN0)):
        assert r.admits(who, scope), who
    for who, scope in (("192.168.64.2", 0), ("192.168.65.3", 0), ("192.168.2.9", 0),
                       ("169.254.20.9", 0), ("10.211.55.3", 0),
                       ("fe80::5", MAC_INDEX["awdl0"]), ("fe80::5", MAC_INDEX["llw0"]),
                       ("fe80::5", MAC_INDEX["utun0"]), ("fe80::5", MAC_INDEX["bridge100"]),
                       ("fe80::5", MAC_INDEX["anpi0"]), ("fe80::5", MAC_INDEX["ap1"])):
        assert not r.admits(who, scope), (who, scope)
        assert not r.one(FakeSock(), ask(qu=True), (who, 5353, 0, scope) if ":" in who
                         else (who, 5353)), (who, scope)
    s = FakeSock()
    assert r.one(s, ask(), ("192.168.1.31", 5353))
    (pkt, dest), = s.sent
    assert dest == (sm.GROUP4, 5353)
    assert (socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton("192.168.1.40")) in s.opts, \
        "IP_MULTICAST_IF: an in_addr, as macOS takes it"
    found = mdns.instances([(pkt, "192.168.1.40")], SERVICE)
    assert [(i.host, i.port) for i in found] == [("192.168.1.40", 3676)], \
        "its address on the home's interface alone"
    s6 = FakeSock()
    assert r.one(s6, ask(), ("fe80::5", 5353, 0, EN0))
    assert s6.sent[0][1] == (sm.GROUP6, 5353, 0, EN0)
    assert (socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_IF, struct.pack("@I", EN0)) in s6.opts, \
        "IPV6_MULTICAST_IF: an interface index (u_int), as macOS takes it"


def test_it_is_announced_on_the_home_s_interface_alone(mac):
    r = responder()
    sent = r.announcements()
    assert [(six, where) for six, where, _pkt in sent] == [(False, "192.168.1.40"), (True, EN0)]
    six = [socket.inet_pton(socket.AF_INET6, a) for a in ("fe80::1c2b:3d4e:5f60:7182", "fd00::40")]
    never = [socket.inet_pton(socket.AF_INET6, a) for a in (
        "fe80::1", "fe80::a4b1:c2ff:fed3:e4f5", "fe80::a4b1:c2ff:fed3:e4f6", "fe80::f0:1",
        "fe80::ac:1", "fe80::ab:1", "fd66::1")] + [socket.inet_aton(a) for a in (
            "192.168.64.1", "192.168.65.1", "169.254.20.1", "192.168.2.1", "10.211.55.2")]
    for _six, _where, pkt in sent:
        assert sorted(v for _n, t, v in mdns.parse(pkt) if t == mdns.T_A) == ["192.168.1.40"]
        assert all(a in pkt for a in six), "en0's own IPv6 addresses"
        assert not any(a in pkt for a in never), "no other interface's"


class FakeSocket:
    """socket.socket as the responder makes it: every option and the bind
    kept."""
    made: list = []

    def __init__(self, family, kind, proto=0):
        self.family, self.opts, self.bound = family, [], None
        FakeSocket.made.append(self)

    def setsockopt(self, level, option, value):
        self.opts.append((level, option, value))

    def bind(self, where):
        self.bound = where

    def setblocking(self, flag):
        pass

    def close(self):
        pass


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_its_sockets_are_set_up_as_the_system_asks(monkeypatch, platform):
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(FakeSocket, "made", [])
    monkeypatch.setattr(socket, "socket", FakeSocket)
    reuse_port = getattr(socket, "SO_REUSEPORT", None)
    r = sm.Responder(lambda: (SID, 3676))
    s4 = r._socket(socket.AF_INET)
    s6 = r._socket(socket.AF_INET6)
    assert s4.bound == ("", sm.PORT) and s6.bound == ("::", sm.PORT)
    for s in (s4, s6):
        assert (socket.SOL_SOCKET, socket.SO_REUSEADDR, 1) in s.opts, \
            "5353 shared with mDNSResponder (avahi on Linux)"
        if reuse_port is not None:
            assert (socket.SOL_SOCKET, reuse_port, 1) in s.opts, \
                "SO_REUSEPORT: what mDNSResponder's socket asks of every other on macOS"
    assert (socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255) in s4.opts
    assert (socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1) in s4.opts
    assert (socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1) in s6.opts
    assert (socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_HOPS, 255) in s6.opts
    assert (socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_LOOP, 1) in s6.opts
    linux_own = {(socket.IPPROTO_IP, sm._IP_MULTICAST_ALL, 0),
                 (socket.IPPROTO_IPV6, sm._IPV6_MULTICAST_ALL, 0)}
    asked = set(s4.opts) | set(s6.opts)
    if platform == "darwin":
        assert not asked & linux_own, \
            "Linux's IP_MULTICAST_ALL is another option's number on macOS: never asked"
    else:
        assert linux_own <= asked


def test_home_net_s_reading_reaches_the_responder_only_through_qt_on_a_mac(mac, monkeypatch):
    """What the responder reads is home_net's own_addresses: on a Mac Qt's
    list, never Linux's ioctl."""
    monkeypatch.setattr(home_net, "_linux_addresses",
                        lambda: pytest.fail("Linux's lists asked on a Mac"))
    assert {a.name for a in responder()._own} == {"en0"}


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_a_loopback_interface_is_left_out_on_macos_alone(monkeypatch, platform):
    """macOS's lo0 holds fe80::1, a link-local address: never the home's.
    On Linux an interface with a home address beside a loopback alias keeps
    it, as it did."""
    from ipaddress import ip_interface

    monkeypatch.setattr(sys, "platform", platform)
    found = [home_net.OwnAddress("lo0", ip_interface("127.0.0.1/8")),
             home_net.OwnAddress("lo0", ip_interface("fe80::1/64")),
             home_net.OwnAddress("eth0", ip_interface("192.168.1.20/24")),
             home_net.OwnAddress("eth0", ip_interface("127.0.0.2/8")),
             home_net.OwnAddress("en0", ip_interface("192.168.5.20/24"))]
    kept = [(a.name, str(a.address.ip)) for a in sm.own_home(found)]
    if platform == "darwin":
        assert kept == [("en0", "192.168.5.20")]
    else:
        assert kept == [("lo0", "fe80::1"), ("eth0", "192.168.1.20"), ("en0", "192.168.5.20")], \
            "Linux unchanged"
