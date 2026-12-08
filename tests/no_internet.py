"""Tests only: no test reaches the internet. A connection to a global
address is refused at once - as a server that is not there would refuse
it - in the test process (tests/conftest.py) and in the programs it starts
(tests/netguard/sitecustomize.py); this computer, the home network's
ranges and a socket of its own (AF_UNIX) as before. A test run once asked
dopeiptv.org, GitHub, Trakt, Simkl and radio-browser.info for real, as a
window starting in a test checked for updates and filled its places.
Python's sockets alone: what a C library opens itself (libmpv, Qt's
network) is not seen."""
from __future__ import annotations

import errno
import ipaddress
import socket

_REAL = {"connect": socket.socket.connect, "connect_ex": socket.socket.connect_ex}


def outside(sock: socket.socket, address: object) -> bool:
    """Whether *address* for *sock* is a host on the internet."""
    if sock.family not in (socket.AF_INET, socket.AF_INET6) or sock.type != socket.SOCK_STREAM:
        return False
    if not isinstance(address, tuple) or not address:
        return False
    try:
        ip = ipaddress.ip_address(str(address[0]).split("%", 1)[0])
    except ValueError:
        return False                    # a name: create_connection hands addresses
    mapped = getattr(ip, "ipv4_mapped", None)
    return bool((mapped or ip).is_global)


def _connect(self, address):
    if outside(self, address):
        raise ConnectionRefusedError(errno.ECONNREFUSED, "tests never reach the internet")
    return _REAL["connect"](self, address)


def _connect_ex(self, address):
    if outside(self, address):
        return errno.ECONNREFUSED
    return _REAL["connect_ex"](self, address)


def install() -> None:
    socket.socket.connect = _connect            # type: ignore[method-assign]
    socket.socket.connect_ex = _connect_ex      # type: ignore[method-assign]
