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


def test_a_program_a_test_starts_is_guarded_too():
    assert "netguard" in os.environ.get("PYTHONPATH", "")
    code = ("import socket\n"
            "try:\n"
            "    socket.create_connection(('1.1.1.1', 443), timeout=5)\n"
            "    print('reached')\n"
            "except ConnectionRefusedError:\n"
            "    print('refused')\n")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert r.stdout.strip() == "refused", (r.stdout, r.stderr[-1500:])
