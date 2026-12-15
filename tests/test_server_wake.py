"""Wake the paired home server (core/server_wake.py, ui/mw_home_wake.py):
the server's network card read off each system's neighbour table strictly,
learnt only right after a request reached the server at home, kept with
the pairing alone (never synced or in a backup, forgotten with it); the
magic packet's bytes, sent only to a home network's broadcast that this
computer is on now, nothing without a card or off that network; the wait
for its answer bounded and stoppable."""
from __future__ import annotations

import ipaddress
import json
import socket
import sys
import threading
import time
from dataclasses import replace

import pytest

from dopeiptv.core import home_net, offline
from dopeiptv.core import server_link as sl
from dopeiptv.core import server_wake as sw
from tests import test_server_api as base
from tests import test_server_link as link

served = base.served
server = link.server

MAC = bytes.fromhex("001122334455")
IP = "192.168.1.20"

LINUX = """IP address       HW type     Flags       HW address            Mask     Device
192.168.1.1      0x1         0x2         aa:bb:cc:dd:ee:01     *        wlan0
192.168.1.20     0x1         0x2         00:11:22:33:44:55     *        eth0
192.168.1.30     0x1         0x0         00:00:00:00:00:00     *        eth0
172.17.0.2       0x1         0x2         02:42:ac:11:00:02     *        docker0
"""
MACOS = ("? (192.168.1.20) at 0:11:22:33:44:55 on en0 ifscope [ethernet]\n")
WINDOWS = """
Interface: 192.168.1.10 --- 0xb
  Internet Address      Physical Address      Type
  192.168.1.20          00-11-22-33-44-55     dynamic
"""


def own(*pairs):
    return [home_net.OwnAddress(name, ipaddress.ip_interface(addr)) for name, addr in pairs]


HOME = own(("eth0", "192.168.1.10/24"), ("lo", "127.0.0.1/8"), ("lo", "::1/128"))


class Settings:
    def __init__(self):
        self.d = {}

    def value(self, key, default=None):
        return self.d.get(key, default)

    def setValue(self, key, value):  # noqa: N802 - QSettings' name
        self.d[key] = value

    def remove(self, key):
        self.d.pop(key, None)


#: The routes as this computer has them, kept before the fixture below
#: takes them away from every other test.
GATEWAY = sw.gateway
GATE = bytes.fromhex("0a0b0c0d0e0f")
OTHER_GATE = bytes.fromhex("1a1b1c1d1e1f")


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    sw.forget_looks()
    sl._forget_ways()
    # No router of the machine the tests run on: its own home network may
    # be the one the tests name.
    monkeypatch.setattr(sw, "gateway", lambda ip, addresses=None, platform=None: None)
    yield
    sw.forget_looks()
    sl._forget_ways()


def paired(sid="a" * 32, host=IP):
    return sl.Paired(sid=sid, name="Basement", host=host, port=3676, pin=b"\x02" * 32,
                     device="d1", scopes=("record",), kids=False, token="dpt1_x")


# -- a network card's address, read strictly --------------------------------------------

@pytest.mark.parametrize("text, short, want", [
    ("00:11:22:33:44:55", False, MAC), ("00-11-22-33-44-55", False, MAC),
    ("0:11:22:33:44:55", True, MAC), ("0:11:22:33:44:55", False, None),
    ("00:00:00:00:00:00", False, None), ("ff:ff:ff:ff:ff:ff", False, None),
    ("01:00:5e:00:00:01", False, None), ("00:11:22:33:44", False, None),
    ("00:11:22:33:44:55:66", False, None), ("00:11-22:33:44:55", False, None),
    ("00:11:22:33:44:5g", False, None), ("١٢:11:22:33:44:55", False, None),
    ("", False, None), (None, False, None), (5, False, None),
])
def test_a_network_card_s_address(text, short, want):
    assert sw.parse_mac(text, short=short) == want


def test_linux_s_table():
    assert sw.parse_proc_arp(LINUX, IP) == MAC
    assert sw.parse_proc_arp(LINUX, "192.168.1.30") is None        # incomplete, no card
    assert sw.parse_proc_arp(LINUX, "172.17.0.2") is None          # a container's bridge
    assert sw.parse_proc_arp(LINUX, "192.168.1.99") is None
    assert sw.parse_proc_arp(LINUX.replace("0x2         00:11", "0x0         00:11"), IP) is None
    assert sw.parse_proc_arp(LINUX.replace("0x1         0x2         00:11",
                                           "0x20        0x2         00:11"), IP) is None
    two = LINUX + "192.168.1.20     0x1         0x2         00:11:22:33:44:66     *        eth1\n"
    assert sw.parse_proc_arp(two, IP) is None                       # two cards: neither
    assert sw.parse_proc_arp(LINUX, "8.8.8.8") is None
    assert sw.parse_proc_arp(None, IP) is None


def test_macos_s_arp():
    assert sw.parse_arp_bsd(MACOS, IP) == MAC
    assert sw.parse_arp_bsd("? (192.168.1.20) at (incomplete) on en0 ifscope [ethernet]",
                            IP) is None
    assert sw.parse_arp_bsd("192.168.1.20 (192.168.1.20) -- no entry", IP) is None
    assert sw.parse_arp_bsd(MACOS.replace("192.168.1.20", "192.168.1.21"), IP) is None
    assert sw.parse_arp_bsd(MACOS.replace("en0", "bridge100"), IP) is None
    assert sw.parse_arp_bsd("x" * 5000 + MACOS, IP) is None


def test_windows_arp():
    assert sw.parse_arp_windows(WINDOWS, IP) == MAC
    assert sw.parse_arp_windows(WINDOWS.replace("dynamic", "dynamisch"), IP) == MAC
    assert sw.parse_arp_windows(WINDOWS.replace("00-11-22-33-44-55", "00-00-00-00-00-00"),
                                IP) is None
    assert sw.parse_arp_windows("  192.168.1.255   ff-ff-ff-ff-ff-ff   static", "192.168.1.255") \
        is None
    assert sw.parse_arp_windows(WINDOWS, "192.168.1.10") is None


def test_each_system_asked_by_an_argument_list(monkeypatch):
    ran = []
    monkeypatch.setattr(sw, "_run", lambda argv: ran.append(argv) or "")
    monkeypatch.setattr(sw, "_read_table", lambda path=sw.ARP_TABLE: LINUX)
    assert sw.neighbour_mac(IP, platform="linux") == MAC
    assert sw.neighbour_mac(IP, platform="darwin") is None
    assert sw.neighbour_mac(IP, platform="win32") is None
    assert ran[0] == ["/usr/sbin/arp", "-n", IP]
    assert ran[1][0].lower().endswith("arp.exe") and ran[1][1:] == ["-a", IP]
    for bad in ("-n", "8.8.8.8", "127.0.0.1", "192.168.1.255x", "224.0.0.1", ""):
        assert sw.neighbour_mac(bad, platform="darwin") is None
    assert len(ran) == 2, "nothing run for an address not at home"


def test_a_program_s_output_bounded():
    assert sw._run([sys.executable, "-c", "print('ok')"]).strip() == "ok"
    assert sw._run([sys.executable, "-c", f"print('x' * {sw.OUTPUT_MAX + 10})"]) == ""
    assert sw._run(["/nonexistent/arp", "-n", IP]) == ""


def test_a_program_that_hangs_is_ended(monkeypatch):
    monkeypatch.setattr(sw, "RUN_TIMEOUT_S", 0.5)
    t0 = time.monotonic()
    assert sw._run([sys.executable, "-c", "import time; time.sleep(30)"]) == ""
    assert time.monotonic() - t0 < 10


def test_a_long_table_read_no_further_than_its_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(sw, "TABLE_MAX", 200)
    f = tmp_path / "arp"
    f.write_text(LINUX * 10)
    got = sw._read_table(str(f))
    assert len(got) <= 200 and got.endswith("\n") is False and "\n" in got


# -- learnt at home alone ----------------------------------------------------------------

def test_the_home_networks_a_server_is_on():
    assert [str(i) for i in sw.home_networks(IP, HOME)] == ["192.168.1.10/24"]
    assert sw.home_networks("192.168.2.20", HOME) == []
    assert sw.home_networks("192.168.1.255", HOME) == []            # the broadcast itself
    assert sw.home_networks("192.168.1.10", HOME) == []             # this computer
    assert sw.home_networks(IP, own(("tun0", "192.168.1.10/24"))) == []
    assert sw.home_networks(IP, own(("docker0", "192.168.1.10/24"))) == []
    assert sw.home_networks("10.1.2.3", own(("eth0", "10.0.0.2/8"))) == []   # too wide
    assert sw.home_networks("8.8.8.20", own(("eth0", "8.8.8.10/24"))) == []  # not a home range
    assert sw.home_networks("fd00::20", own(("eth0", "fd00::10/64"))) == []


def test_learnt_only_right_after_a_request_reached_it_at_home(monkeypatch):
    p = paired()
    looked = []

    def look(ip):
        looked.append(ip)
        return MAC
    monkeypatch.setattr(sl, "home_peer", lambda pp: "")
    assert sw.learn(p, look, HOME) is None and looked == []        # not reached at home
    monkeypatch.setattr(sl, "home_peer", lambda pp: "192.168.7.20")
    assert sw.learn(p, look, HOME) is None and looked == []        # not on this network
    monkeypatch.setattr(sl, "home_peer", lambda pp: IP)
    got = sw.learn(p, look, HOME)
    assert got == sw.Wake(p.sid, IP, MAC) and looked == [IP]
    assert "00:11" not in repr(got)
    assert sw.learn(p, look, HOME) is None and looked == [IP], "not asked again so soon"


def test_a_miss_is_asked_again_sooner_than_a_find():
    clock = [1000.0]
    p = paired()
    sl_home = sl.home_peer
    try:
        sl.home_peer = lambda pp: IP
        assert sw.learn(p, lambda ip: None, HOME, clock=lambda: clock[0]) is None
        clock[0] += sw.MISS_EVERY_S - 1
        assert sw.learn(p, lambda ip: MAC, HOME, clock=lambda: clock[0]) is None
        clock[0] += 2
        assert sw.learn(p, lambda ip: MAC, HOME, clock=lambda: clock[0]) is not None
        clock[0] += sw.MISS_EVERY_S + 1
        assert sw.learn(p, lambda ip: MAC, HOME, clock=lambda: clock[0]) is None
    finally:
        sl.home_peer = sl_home


def test_learning_never_raises(monkeypatch):
    monkeypatch.setattr(sl, "home_peer", lambda pp: IP)

    def boom(_ip):
        raise RuntimeError("no")
    assert sw.learn(paired(), boom, HOME) is None
    assert sw.learn(None) is None


def test_where_a_request_at_home_landed(server):
    api, _fake, _root = server
    p = link._paired(api)
    assert sl.home_peer(p) == "", "the pairing's own request is no way learnt"
    sl.learn(p)
    assert sl.home_peer(p) == "127.0.0.1"
    assert sl.home_peer(p, fresh=-1) == "", "only just after it"
    sl._forget_ways()
    assert sl.home_peer(p) == ""
    assert sl.home_peer(None) == ""


def test_the_server_asked_whether_it_answers(server):
    api, _fake, _root = server
    p = link._paired(api)
    here = sw.Wake(p.sid, "127.0.0.1", MAC)
    assert sw.answers(p, here)
    assert not sw.answers(replace(p, sid="b" * 32), here)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        free = s.getsockname()[1]
    assert not sw.answers(replace(p, port=free), here)


# -- kept with the pairing ---------------------------------------------------------------

def test_kept_with_the_pairing_and_forgotten_with_it():
    s, p = Settings(), paired()
    w = sw.Wake(p.sid, IP, MAC)
    assert sw.keep(s, w) and not sw.keep(s, w), "written only when it changed"
    assert sw.read(s, p) == w
    assert sw.read(s, paired(sid="b" * 32)) is None, "another server's is not this one's"
    sl.forget(s)
    assert sl.K_WAKE not in s.d and sw.read(s, p) is None


@pytest.mark.parametrize("raw", [
    "", "null", "[]", "{}", '{"id": "' + "a" * 32 + '", "ip": "8.8.8.8", "mac": "00:11:22:33:44:55"}',
    '{"id": "' + "a" * 32 + '", "ip": "192.168.1.20", "mac": "ff:ff:ff:ff:ff:ff"}',
    '{"id": "' + "a" * 32 + '", "ip": "255.255.255.255", "mac": "00:11:22:33:44:55"}',
    '{"id": "' + "a" * 32 + '", "ip": 5, "mac": "00:11:22:33:44:55"}',
    "[" * 5000, "x" * 300, 5,
])
def test_a_kept_record_read_as_from_outside(raw):
    s = Settings()
    s.setValue(sl.K_WAKE, raw)
    assert sw.read(s, paired()) is None


def test_never_synced_or_in_a_backup():
    from dopeiptv.core import backup, sync
    assert sl.K_WAKE in sl.KEYS
    assert sl.K_WAKE in backup._LEFT_OUT and not sync.syncable(sl.K_WAKE)


# -- the wake-up call ----------------------------------------------------------------------

def test_the_magic_packet():
    data = sw.packet(MAC)
    assert len(data) == 102 and data[:6] == b"\xff" * 6 and data[6:] == MAC * 16
    for bad in (bytes(6), b"\xff" * 6, b"\x01" + MAC[1:], MAC[:5]):
        with pytest.raises(ValueError):
            sw.packet(bad)


def test_only_a_home_network_s_broadcast():
    w = sw.Wake("a" * 32, IP, MAC)
    assert sw.targets(w, HOME) == [("192.168.1.10", "192.168.1.255"),
                                   ("192.168.1.10", "255.255.255.255")]
    wide = own(("eth0", "192.168.0.10/16"))
    assert sw.targets(sw.Wake("a" * 32, "192.168.3.4", MAC), wide) == [
        ("192.168.0.10", "192.168.255.255"), ("192.168.0.10", "255.255.255.255")]
    assert sw.targets(w, own(("eth0", "192.168.2.10/24"))) == []
    assert sw.targets(None, HOME) == []
    for _src, dest in sw.targets(w, HOME):
        assert sw.dest_guard.ip_kind(dest) == sw.dest_guard.HOME


class FakeSocket:
    sent: list = []

    def __init__(self, family, kind):
        assert (family, kind) == (socket.AF_INET, socket.SOCK_DGRAM)
        self.opts, self.bound = {}, None

    def setsockopt(self, level, opt, value):
        self.opts[(level, opt)] = value

    def bind(self, where):
        self.bound = where

    def sendto(self, data, where):
        assert self.opts.get((socket.SOL_SOCKET, socket.SO_BROADCAST)) == 1
        FakeSocket.sent.append((self.bound, where, data))

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False


def test_sent_to_port_9_from_this_computer_s_own_card():
    FakeSocket.sent = []
    w = sw.Wake("a" * 32, IP, MAC)
    assert sw.send(w, HOME, make=FakeSocket) == sw.SENT
    assert len(FakeSocket.sent) == 2 * sw.SENDS
    assert {(b, d) for b, d, _x in FakeSocket.sent} == {
        (("192.168.1.10", 0), ("192.168.1.255", 9)), (("192.168.1.10", 0), ("255.255.255.255", 9))}
    assert all(x == sw.packet(MAC) for _b, _d, x in FakeSocket.sent)


def test_nothing_sent_without_a_card_or_off_its_home_network(monkeypatch):
    FakeSocket.sent = []
    assert sw.send(None, HOME, make=FakeSocket) == sw.NOT_SENT
    assert sw.send(sw.Wake("a" * 32, IP, bytes(6)), HOME, make=FakeSocket) == sw.NOT_SENT
    away = own(("wlan0", "10.20.30.40/24"), ("tun0", "192.168.1.10/24"))
    assert sw.send(sw.Wake("a" * 32, IP, MAC), away, make=FakeSocket) == sw.NOT_HOME
    monkeypatch.setattr(offline, "host_refusal", lambda host, port=0: "the internet")
    assert sw.send(sw.Wake("a" * 32, IP, MAC), HOME, make=FakeSocket) == sw.NOT_HOME
    assert FakeSocket.sent == []


def test_offline_mode_lets_a_home_broadcast_through():
    offline.set_mode(offline.HAND)
    try:
        assert sw.targets(sw.Wake("a" * 32, IP, MAC), HOME)
    finally:
        offline.set_mode(offline.OFF)


def test_a_socket_that_fails_sends_nothing():
    class Refused(FakeSocket):
        def bind(self, where):
            raise OSError("no")
    assert sw.send(sw.Wake("a" * 32, IP, MAC), HOME, make=Refused) == sw.NOT_SENT


def test_the_wait_for_its_answer_bounded_and_stoppable():
    clock, asked = [0.0], []

    class Stop(threading.Event):
        def wait(self, timeout=None):
            clock[0] += timeout
            return self.is_set()

    def ask_after(n):
        def ask():
            asked.append(clock[0])
            return len(asked) > n
        return ask
    assert sw.wait_awake(None, None, Stop(), until=60, every=5, ask=ask_after(3),
                         clock=lambda: clock[0])
    assert asked == [0.0, 5.0, 10.0, 15.0]
    asked.clear()
    clock[0] = 0.0
    assert not sw.wait_awake(None, None, Stop(), until=20, every=5, ask=ask_after(99),
                             clock=lambda: clock[0])
    assert len(asked) == 5 and clock[0] == 20.0
    stop = Stop()
    stop.set()
    assert not sw.wait_awake(None, None, stop, ask=lambda: True)


# -- in the window ------------------------------------------------------------------------

def test_the_window_wakes_it_once_at_a_time(monkeypatch):
    from PyQt6.QtWidgets import QApplication

    from dopeiptv.ui import mw_home_wake as mw
    app = QApplication.instance() or QApplication([])
    p = paired()

    class W(mw._HomeWakeMixin):
        def __init__(self):
            self.settings = Settings()
            self.asked = 0

        def _hs_paired(self):
            return p

        def _hs_sources_soon(self, force=False):
            self.asked += 1

    w = W()
    said = []
    w._hs_wake(p, said.append)
    assert said == [sw.NOT_SENT], "nothing known: nothing sent"
    sw.keep(w.settings, sw.Wake(p.sid, IP, MAC))
    go = threading.Event()
    monkeypatch.setattr(sw, "send", lambda wake: sw.SENT)
    monkeypatch.setattr(sw, "wait_awake", lambda pp, wake, stop: go.wait(10) and not stop.is_set())
    said.clear()
    w._hs_wake(p, said.append)
    w._hs_wake(p, said.append)
    assert said == [mw.BUSY]
    go.set()
    end = time.monotonic() + 10
    while len(said) < 2 and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    assert said == [mw.BUSY, mw.AWAKE] and w.asked == 1 and w._hs_waking is None
    assert mw.wake_words(mw.AWAKE, "Basement").count("Basement") == 1

    # The pairing forgotten meanwhile: the wait stops, nothing said of it.
    go.clear()
    said.clear()
    w._hs_wake(p, said.append)
    w._hs_wake_stop()
    go.set()
    end = time.monotonic() + 10
    while not said and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    assert said == [mw.STOPPED] and mw.wake_words(mw.STOPPED, "x") == ""


def test_the_window_keeps_only_the_pairing_s_own():
    from dopeiptv.ui import mw_home_wake as mw
    p = paired()

    class W(mw._HomeWakeMixin):
        settings = Settings()

        def _hs_paired(self):
            return p
    w = W()
    w._hs_wake_keep(p, sw.Wake("b" * 32, IP, MAC))
    w._hs_wake_keep(paired(sid="b" * 32), sw.Wake("b" * 32, IP, MAC))
    w._hs_wake_keep(p, None)
    assert not w._hs_wake_known(p) and sl.K_WAKE not in w.settings.d
    w._hs_wake_keep(p, sw.Wake(p.sid, IP, MAC))
    assert w._hs_wake_known(p) and not w._hs_wake_known(None)


# -- the home network told from another with the same addresses: its router --------

LINUX_ROUTES = (
    "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
    "tun0\t00000000\t0100080A\t0003\t0\t0\t50\t00000000\t0\t0\t0\n"
    "eth0\t0D0C0B0A\t0101A8C0\t0007\t0\t0\t100\tFFFFFFFF\t0\t0\t0\n"
    "eth0\t00000000\t0101A8C0\t0003\t0\t0\t100\t00000000\t0\t0\t0\n"
    "eth0\t0001A8C0\t00000000\t0001\t0\t0\t100\t00FFFFFF\t0\t0\t0\n"
    "docker0\t000011AC\t010011AC\t0003\t0\t0\t0\t0000FFFF\t0\t0\t0\n")
MACOS_ROUTES = (
    "Routing tables\n\nInternet:\n"
    "Destination        Gateway            Flags               Netif Expire\n"
    "default            192.168.1.1        UGScg                 en0\n"
    "default            link#22            UCSIg               utun3\n"
    "127                127.0.0.1          UCS                   lo0\n"
    "192.168.1          link#6             UCS                   en0      !\n"
    "192.168.1.1        aa:bb:cc:dd:ee:ff  UHLWIir               en0   1186\n")
WINDOWS_ROUTES = (
    "IPv4 Route Table\n" + "=" * 75 + "\nActive Routes:\n"
    "Network Destination        Netmask          Gateway       Interface  Metric\n"
    "          0.0.0.0          0.0.0.0      192.168.1.1    192.168.1.10     25\n"
    "        127.0.0.0        255.0.0.0         On-link         127.0.0.1    331\n"
    "      192.168.1.0    255.255.255.0         On-link      192.168.1.10    281\n"
    + "=" * 75 + "\nPersistent Routes:\n  None\n")


def test_the_routers_each_system_prints():
    assert sw.parse_proc_route(LINUX_ROUTES) == ["192.168.1.1"]          # tun0, docker0 left out
    assert sw.parse_netstat_bsd(MACOS_ROUTES) == ["192.168.1.1"]
    assert sw.parse_route_windows(WINDOWS_ROUTES) == ["192.168.1.1"]
    for parse in (sw.parse_proc_route, sw.parse_netstat_bsd, sw.parse_route_windows):
        assert parse("") == [] and parse(None) == [] and parse("x\n" * 9000) == []


def test_the_router_on_the_server_s_network(monkeypatch):
    monkeypatch.setattr(sw, "_read_table", lambda path=sw.ARP_TABLE: LINUX_ROUTES)
    assert GATEWAY(IP, HOME, platform="linux") == "192.168.1.1"
    assert GATEWAY(IP, own(("eth0", "10.0.0.2/24")), platform="linux") is None   # not here
    other = LINUX_ROUTES.replace("0101A8C0", "0102A8C0")                       # .2.1: another net
    monkeypatch.setattr(sw, "_read_table", lambda path=sw.ARP_TABLE: other)
    assert GATEWAY(IP, HOME, platform="linux") is None
    ran = []
    monkeypatch.setattr(sw, "_run", lambda argv: ran.append(argv) or MACOS_ROUTES)
    assert GATEWAY(IP, HOME, platform="darwin") == "192.168.1.1"
    assert ran == [[sw.MAC_NETSTAT, "-rn", "-f", "inet"]]
    monkeypatch.setattr(sw, "_run", lambda argv: ran.append(argv) or WINDOWS_ROUTES)
    assert GATEWAY(IP, HOME, platform="win32") == "192.168.1.1"
    assert ran[-1][1:] == ["print", "-4"] and ran[-1][0].lower().endswith("route.exe")
    assert GATEWAY(IP, HOME, platform="sunos") is None
    monkeypatch.setattr(sw, "_run", lambda argv: (_ for _ in ()).throw(OSError("no")))
    assert GATEWAY(IP, HOME, platform="darwin") is None                       # never raises


def test_its_router_learnt_beside_it(monkeypatch):
    monkeypatch.setattr(sl, "home_peer", lambda pp: IP)
    monkeypatch.setattr(sw, "gateway", lambda ip, addresses=None, platform=None: "192.168.1.1")
    cards = {IP: MAC, "192.168.1.1": GATE}
    got = sw.learn(paired(), cards.get, HOME)
    assert got == sw.Wake("a" * 32, IP, MAC, GATE)
    assert "0a:0b" not in repr(got)
    sw.forget_looks()
    assert sw.learn(paired(), {IP: MAC}.get, HOME) == sw.Wake("a" * 32, IP, MAC)   # none found


def test_its_router_kept_and_read_as_from_outside():
    s = Settings()
    w = sw.Wake("a" * 32, IP, MAC, GATE)
    assert sw.keep(s, w) and sw.read(s, paired()) == w
    assert len(sw.stored(w)) <= sw.RECORD_MAX
    for bad in ("ff:ff:ff:ff:ff:ff", "zz", 7, None, "00:11:22:33:44:55"):
        s.setValue(sl.K_WAKE, json.dumps({"id": "a" * 32, "ip": IP, "mac": "00:11:22:33:44:55",
                                          "gate": bad}))
        assert sw.read(s, paired()) == sw.Wake("a" * 32, IP, MAC)   # the server's card still


def test_another_network_with_the_same_addresses_is_sent_nothing():
    FakeSocket.sent = []
    w = sw.Wake("a" * 32, IP, MAC, GATE)
    assert sw.send(w, HOME, make=FakeSocket, router=lambda: OTHER_GATE) == sw.NOT_HOME
    assert FakeSocket.sent == []
    assert sw.send(w, HOME, make=FakeSocket, router=lambda: GATE) == sw.SENT
    FakeSocket.sent = []
    assert sw.send(w, HOME, make=FakeSocket, router=lambda: None) == sw.SENT   # not known: as before
    FakeSocket.sent = []

    def broken():
        raise OSError("no")
    assert sw.send(w, HOME, make=FakeSocket, router=broken) == sw.SENT
    # Without a router learnt, none is asked.
    assert sw.send(sw.Wake("a" * 32, IP, MAC), HOME, make=FakeSocket,
                   router=lambda: OTHER_GATE) == sw.SENT
