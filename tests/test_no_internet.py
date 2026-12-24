"""No test reaches the internet (tests/no_internet.py): a connection to a
global address refused at once, here and in a program a test starts; this
computer as before."""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time

import pytest

from tests import no_internet


def test_a_connection_to_the_internet_is_refused_at_once():
    started = time.monotonic()
    for host in ("1.1.1.1", "2606:4700:4700::1111", "::ffff:8.8.8.8"):
        family = socket.AF_INET6 if ":" in host else socket.AF_INET
        try:
            s = socket.socket(family, socket.SOCK_STREAM)
        except OSError:
            continue
        with s:
            with pytest.raises(ConnectionRefusedError):
                s.connect((host, 443))
            assert s.connect_ex((host, 443)) != 0
    with pytest.raises(OSError):
        socket.create_connection(("1.1.1.1", 443), timeout=5)
    assert time.monotonic() - started < 2


def test_this_computer_and_the_home_are_not_the_internet():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    with server, socket.create_connection(server.getsockname(), timeout=5):
        pass
    probe = socket.socket()
    with probe:
        for host in ("192.168.1.10", "10.0.0.1", "100.64.1.5", "fd00::1", "127.0.0.1"):
            assert not no_internet.outside(probe, (host, 80)), host
        assert no_internet.outside(probe, ("8.8.8.8", 53))
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    with udp:
        assert not no_internet.outside(udp, ("8.8.8.8", 53)), "a datagram socket sends nothing"


#: An address no network has (RFC 5737): were the guard gone, nobody hears it.
NOBODY = "192.0.2.1"
SEARCH = (b'M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: "ssdp:discover"\r\n'
          b"ST: urn:schemas-upnp-org:device:InternetGatewayDevice:1\r\n\r\n")


def test_no_test_asks_a_real_router_for_anything():
    """One once had the maintainer's router open a port to the internet."""
    from dopeiptv.providers import port_map
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        with pytest.raises(ConnectionRefusedError, match="router"):
            s.connect((NOBODY, 5351))
        assert s.connect_ex((NOBODY, 5351)) != 0
        for send in (lambda: s.sendto(b"\x00\x00", (NOBODY, 5351)),
                     lambda: s.sendto(b"\x00\x00", 0, (NOBODY, 5351)),
                     lambda: s.sendto(SEARCH, (NOBODY, 1900))):
            with pytest.raises(ConnectionRefusedError, match="router"):
                send()
        if hasattr(s, "sendmsg"):
            with pytest.raises(ConnectionRefusedError, match="router"):
                s.sendmsg([b"\x00", b"\x00"], [], 0, (NOBODY, 5351))
    started = time.monotonic()
    for ask in (port_map.pcp_map, port_map.pmp_map):
        with pytest.raises((port_map.PortMapError, OSError)):
            ask(NOBODY, 50000, 50000)
    assert time.monotonic() - started < 2, "refused at once, not waited for"


def test_what_asks_a_router_by_address_and_by_words():
    asks = no_internet.asks_router
    soap = b'POST /ctl HTTP/1.1\r\nSOAPAction: "urn:schemas-upnp-org:service:WANIPConnection:1#Add'
    for host in ("192.168.1.1", "10.0.0.1", "fe80::1%eth0", "239.255.255.250", "8.8.8.8"):
        assert asks((host, 5351)) and asks((host, 1900), SEARCH), host
        assert asks((host, 49152), soap, stream=True), host
        assert not asks((host, 1900), b"NOTIFY * HTTP/1.1\r\n"), "the app's own word of itself"
        assert not asks((host, 80), b"GET / HTTP/1.1\r\n", stream=True)
        assert not asks((host, 5353), b"\x00\x00")
    for host in ("127.0.0.1", "::1", "::ffff:127.0.0.1", "localhost"):
        assert not asks((host, 5351)) and not asks((host, 1900), SEARCH)
        assert not asks((host, 49152), soap, stream=True), "a test's own router"


def test_a_gateway_s_soap_is_refused_on_a_connection_it_has(monkeypatch):
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    with server, socket.create_connection(server.getsockname(), timeout=5) as s:
        s.sendall(b"POST / HTTP/1.1\r\nSOAPAction: " + no_internet.GATEWAY_SERVICE)
        monkeypatch.setattr(no_internet, "_here", lambda _address: False)
        for send in (s.sendall, s.send):
            with pytest.raises(ConnectionRefusedError, match="router"):
                send(b"POST / HTTP/1.1\r\nSOAPAction: " + no_internet.GATEWAY_SERVICE)
        s.sendall(b"GET / HTTP/1.1\r\n\r\n")


def test_a_program_a_test_starts_is_guarded_too():
    assert "netguard" in os.environ.get("PYTHONPATH", "")
    code = ("import socket\n"
            "try:\n"
            "    socket.create_connection(('1.1.1.1', 443), timeout=5)\n"
            "    print('reached')\n"
            "except ConnectionRefusedError:\n"
            "    print('refused')\n"
            "u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
            "for ask in (lambda: u.connect(('192.0.2.1', 5351)),\n"
            "            lambda: u.sendto(b'M-SEARCH * HTTP/1.1', ('192.0.2.1', 1900))):\n"
            "    try:\n"
            "        ask()\n"
            "        print('asked')\n"
            "    except ConnectionRefusedError:\n"
            "        print('refused')\n")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert r.stdout.split() == ["refused"] * 3, (r.stdout, r.stderr[-1500:])
