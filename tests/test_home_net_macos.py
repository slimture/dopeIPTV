"""This computer's own networks as a Mac has them (core/home_net.py): its
interfaces read through Qt's QtNetwork - loaded by ``dopeiptv --server``'s
start on macOS alone, on the main thread (``network_module``), never on
Linux (issue #36) -, Apple Wireless Direct Link's peer to peer Wi-Fi (awdl,
llw) and its generic and 6to4 tunnels (gif, stf) tunnels, its own bridges
from bridge100 on, a VM's end of one, its internal link to its own
processors and its access point (bridge100..., vmenet, anpi, ap, feth)
virtual - never bridge0, the Thunderbolt Bridge - on macOS alone: on Linux
such names are the person's own interfaces, as they were."""
from __future__ import annotations

import builtins
import logging
import subprocess
import sys
import threading
from ipaddress import ip_interface, ip_network
from pathlib import Path
from types import SimpleNamespace

import pytest

from dopeiptv.core import home_net

ROOT = Path(__file__).resolve().parent.parent

UP, P2P = 1, 2
#: A MacBook's interfaces as Qt's QNetworkInterface lists them: its Wi-Fi
#: (en0) on the home network, AWDL and its low latency link, a VPN's utun,
#: Internet Sharing's or a VM's bridge with its VM's end of it, the link to
#: its own processors, the Mac as an access point, a fake Ethernet pair, a
#: generic tunnel, loopback.
MAC_IFACES = [
    ("lo0", "Loopback", UP, ["127.0.0.1/8", "::1/128", "fe80::1/64"]),
    ("en0", "Wifi", UP, ["192.168.1.40/24", "fe80::1c2b:3d4e:5f60:7182/64", "fd00::40/64"]),
    ("awdl0", "Wifi", UP, ["fe80::a4b1:c2ff:fed3:e4f5/64"]),
    ("llw0", "Ethernet", UP, ["fe80::a4b1:c2ff:fed3:e4f6/64"]),
    ("utun0", "Unknown", UP | P2P, ["fe80::ce81:b1c:bd2c:69e/64"]),
    ("bridge100", "Ethernet", UP, ["192.168.64.1/24", "fe80::f0:1/64"]),
    ("vmenet0", "Ethernet", UP, ["192.168.65.1/24"]),
    ("anpi0", "Ethernet", UP, ["169.254.20.1/16", "fe80::ac:1/64"]),
    ("ap1", "Wifi", UP, ["192.168.2.1/24", "fe80::ab:1/64"]),
    ("feth0", "Ethernet", UP, ["10.211.55.2/24"]),
    ("gif0", "Unknown", UP, ["10.66.0.1/30"]),
    ("stf0", "Unknown", UP, ["fd66::1/64"]),
]
#: Interface indexes as a Mac would give them.
MAC_INDEX = {"lo0": 1, "en0": 4, "anpi0": 5, "awdl0": 11, "llw0": 12, "utun0": 13,
             "bridge100": 14, "ap1": 15, "vmenet0": 16, "feth0": 17, "gif0": 2, "stf0": 3}


def fake_qt_network(ifaces=MAC_IFACES):
    """A stand-in for PyQt6.QtNetwork: QNetworkInterface listing *ifaces*
    (name, type, flags, addresses with their prefix)."""

    class Flag:
        IsUp, IsPointToPoint = UP, P2P

    class Kind:
        Loopback, Ethernet, Wifi, Ppp, Virtual, Unknown = (
            "loopback", "eth", "wifi", "ppp", "virtual", "unknown")

    def entry(text):
        ip, prefix = text.split("/")
        return SimpleNamespace(ip=lambda: SimpleNamespace(toString=lambda: ip),
                               prefixLength=lambda: int(prefix))

    def iface(name, kind, flags, addrs):
        return SimpleNamespace(name=lambda: name, type=lambda: getattr(Kind, kind),
                               flags=lambda: flags,
                               addressEntries=lambda: [entry(a) for a in addrs])

    class QNetworkInterface:
        InterfaceFlag, InterfaceType = Flag, Kind

        @staticmethod
        def allInterfaces():
            return [iface(*i) for i in ifaces]

    return SimpleNamespace(QNetworkInterface=QNetworkInterface)


@pytest.fixture
def mac_qt(monkeypatch):
    """The fake QtNetwork loaded (as the server's start loads it on macOS)."""
    qt = fake_qt_network()
    monkeypatch.setitem(sys.modules, "PyQt6.QtNetwork", qt)
    return qt


class Imports:
    """builtins.__import__ watched for PyQt6.QtNetwork: every try counted,
    answered by *answer* (a module, or an exception to raise)."""

    def __init__(self, monkeypatch, answer):
        self.tries = 0
        real = builtins.__import__

        def watched(name, *a, **kw):
            if name == "PyQt6.QtNetwork" or (name == "PyQt6" and a[2:3]
                                              and "QtNetwork" in (a[2] or ())):
                self.tries += 1
                if isinstance(answer, BaseException):
                    raise answer
                return SimpleNamespace(QtNetwork=answer)
            return real(name, *a, **kw)

        monkeypatch.delitem(sys.modules, "PyQt6.QtNetwork", raising=False)
        monkeypatch.setattr(builtins, "__import__", watched)


def test_mac_names_are_tunnels_and_virtual_on_macos_alone():
    for name in ("awdl0", "llw0", "gif0", "stf0", "AWDL0"):
        assert home_net.is_tunnel(name, platform="darwin"), name
        assert home_net.is_virtual(name, platform="darwin"), name
        assert not home_net.is_tunnel(name, platform="linux"), name
        assert not home_net.is_virtual(name, platform="linux"), name
    for name in ("bridge100", "vmenet0", "anpi0", "ap1", "feth0"):
        assert home_net.is_virtual(name, platform="darwin"), name
        assert not home_net.is_tunnel(name, platform="darwin"), name
        assert not home_net.is_virtual(name, platform="linux"), name
    for name in ("en0", "en1", "lo0", "bridge0", "bridge1", "bridge99", "bridge", "bridges"):
        assert not home_net.is_virtual(name, platform="darwin"), \
            f"{name}: bridge0 is the Thunderbolt Bridge, which may carry the home's network"
    for name in ("bridge100", "bridge101", "bridge255"):
        assert home_net.is_virtual(name, platform="darwin"), name
    # What was a tunnel or virtual on every system still is.
    for name in ("utun3", "tun0", "wg0", "ipsec0", "tailscale0"):
        assert home_net.is_tunnel(name, platform="linux"), name
        assert home_net.is_tunnel(name, platform="darwin"), name
    for name in ("docker0", "br-1a2b", "virbr0", "veth9", "vboxnet0", "vmnet8"):
        assert home_net.is_virtual(name, platform="linux"), name
        assert home_net.is_virtual(name, platform="darwin"), name


def test_a_mac_s_own_networks_are_its_home_s_alone(mac_qt, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    assert [a.name for a in home_net.own_addresses()] == [
        "lo0", "lo0", "lo0", "en0", "en0", "en0", "bridge100", "bridge100", "vmenet0",
        "anpi0", "anpi0", "ap1", "ap1", "feth0"], \
        "Qt's list, tunnels (utun, awdl, llw, gif, stf) left out as everywhere"
    assert home_net.own_networks() == [
        ip_network("127.0.0.0/8"), ip_network("::1/128"), ip_network("fe80::/64"),
        ip_network("192.168.1.0/24"), ip_network("fd00::/64")], \
        "never a VM's or container's bridge, the link to its processors or its access point"
    local = home_net.LocalNetworks(others=lambda: [])
    assert local.allows("192.168.1.77") and local.allows("fd00::77")
    for refused in ("192.168.64.2", "192.168.65.3", "169.254.20.9", "192.168.2.9",
                    "10.211.55.3", "10.66.0.2"):
        assert not local.allows(refused), refused


def test_on_linux_such_names_are_the_person_s_own_interfaces(monkeypatch):
    """gif0, llw0, bridge100, ap1... are no tunnels and no bridges of a VM's on
    Linux: their networks still count, as they did."""
    monkeypatch.setattr(sys, "platform", "linux")
    qt = fake_qt_network([("eth0", "Ethernet", UP, ["192.168.1.5/24"]),
                          ("gif0", "Ethernet", UP, ["192.168.7.1/24"]),
                          ("llw0", "Ethernet", UP, ["192.168.8.1/24"]),
                          ("bridge100", "Ethernet", UP, ["192.168.9.1/24"]),
                          ("ap1", "Wifi", UP, ["192.168.10.1/24"]),
                          ("utun0", "Unknown", UP, ["192.168.11.1/24"])])
    monkeypatch.setitem(sys.modules, "PyQt6.QtNetwork", qt)
    assert home_net.own_networks() == [ip_network(n) for n in (
        "192.168.1.0/24", "192.168.7.0/24", "192.168.8.0/24", "192.168.9.0/24",
        "192.168.10.0/24")], "utun a tunnel by name everywhere, as before"
    assert home_net.LocalNetworks(others=lambda: []).allows("192.168.8.20")


def test_qt_network_is_loaded_only_by_the_mac_server_s_start(monkeypatch):
    qt = fake_qt_network()
    seen = Imports(monkeypatch, qt)
    for platform in ("linux", "win32"):
        monkeypatch.setattr(sys, "platform", platform)
        assert home_net.network_module(load=True) is None
        assert home_net.network_module() is None
        home_net.own_addresses()
        home_net.own_networks()
    assert seen.tries == 0, "never imported on Linux or Windows (issue #36)"
    monkeypatch.setattr(sys, "platform", "darwin")
    assert home_net.network_module() is None, "only what is loaded, unless asked to load"
    home_net.own_addresses()
    assert seen.tries == 0
    got: list = []
    t = threading.Thread(target=lambda: got.append(home_net.network_module(load=True)))
    t.start()
    t.join(10)
    assert got == [None] and seen.tries == 0, "never from another thread"
    assert home_net.network_module(load=True) is qt and seen.tries == 1


class Said(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


def test_a_qt_network_that_does_not_load_is_said_once(monkeypatch):
    seen = Imports(monkeypatch, ImportError("libgssapi_krb5.so.2: cannot open shared object"))
    monkeypatch.setattr(home_net, "_no_qt_network", [])
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(home_net, "_routed_addresses",
                        lambda: [home_net.OwnAddress("", ip_interface("192.168.1.40/24"))])
    said = Said()
    home_net.log.addHandler(said)
    try:
        assert home_net.network_module(load=True) is None
        assert home_net.network_module(load=True) is None
    finally:
        home_net.log.removeHandler(said)
    assert seen.tries == 2
    assert len([s for s in said.lines if "network library did not load" in s]) == 1, said.lines
    assert home_net.own_networks() == [ip_network("192.168.1.0/24")], \
        "the address each route leaves from stands in"


def test_the_server_without_a_window_imports_no_qt_network_on_linux():
    code = ("import sys; sys.platform = 'linux'\n"
            "from dopeiptv.core import home_net\n"
            "from dopeiptv.services import server_mdns\n"
            "home_net.network_module(load=True); home_net.own_networks()\n"
            "r = server_mdns.Responder(lambda: None); r._read_own(force=True)\n"
            "print('PyQt6.QtNetwork' in sys.modules)")
    r = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), capture_output=True,
                       text=True, timeout=60)
    assert r.stdout.split() == ["False"], r.stdout + r.stderr


def test_a_mac_s_thunderbolt_bridge_is_its_own_network(monkeypatch):
    """bridge0 - the Thunderbolt Bridge - may carry the home's network and
    counts; Internet Sharing's and the VMs' bridges (bridge100 and on) do
    not."""
    from dopeiptv.services import server_mdns

    monkeypatch.setattr(sys, "platform", "darwin")
    qt = fake_qt_network([("en0", "Wifi", UP, ["192.168.1.40/24"]),
                          ("bridge0", "Ethernet", UP, ["192.168.3.2/24"]),
                          ("bridge100", "Ethernet", UP, ["192.168.64.1/24"]),
                          ("bridge101", "Ethernet", UP, ["192.168.65.1/24"])])
    monkeypatch.setitem(sys.modules, "PyQt6.QtNetwork", qt)
    assert home_net.own_networks() == [ip_network("192.168.1.0/24"),
                                       ip_network("192.168.3.0/24")]
    local = home_net.LocalNetworks(others=lambda: [])
    assert local.allows("192.168.3.9") and not local.allows("192.168.64.2")
    assert [a.name for a in server_mdns.own_home(home_net.own_addresses())] == ["en0", "bridge0"]
