"""Tests only: no test reaches the internet. A connection to a global
address is refused at once - as a server that is not there would refuse
it - in the test process (tests/conftest.py) and in the programs it starts
(tests/netguard/sitecustomize.py); this computer, the home network's
ranges and a socket of its own (AF_UNIX) as before. A test run once asked
dopeiptv.org, GitHub, Trakt, Simkl and radio-browser.info for real, as a
window starting in a test checked for updates and filled its places.
Nor does one ask a real router for anything: PCP and NAT-PMP (UDP 5351), a
UPnP search and the SOAP of an internet gateway's services are refused to
every address but this computer's own - a test once had the maintainer's
router open a port to the internet.
Python's sockets alone: what a C library opens itself (libmpv, Qt's
network) is not seen."""
from __future__ import annotations

import errno
import functools
import ipaddress
import socket

_REAL = {"connect": socket.socket.connect, "connect_ex": socket.socket.connect_ex}
#: PCP's and NAT-PMP's port, SSDP's, and the start of the name of every
#: service an internet gateway's SOAP is asked by.
ROUTER_PORT, SSDP_PORT = 5351, 1900
GATEWAY_SERVICE = b"urn:schemas-upnp-org:service:WAN"
_REFUSED = "tests never ask a real router for anything"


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


def _here(address: object) -> bool:
    """Whether *address* is this computer's own (loopback)."""
    if not isinstance(address, tuple) or not address:
        return True                     # AF_UNIX, or a call that fails by itself
    host = str(address[0]).split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host in ("", "localhost")
    return (getattr(ip, "ipv4_mapped", None) or ip).is_loopback


def asks_router(address: object, data: object = b"", stream: bool = False) -> bool:
    """Whether *data* sent to *address* asks a real router for something: a
    datagram to its PCP / NAT-PMP port, a UPnP search, or - on a *stream* -
    a request to an internet gateway's service."""
    if _here(address) or not isinstance(address, tuple) or len(address) < 2:
        return False
    head = bytes(memoryview(data).cast("B")[:8192]) if data else b""     # type: ignore[arg-type]
    if stream:
        return GATEWAY_SERVICE in head
    return address[1] == ROUTER_PORT or (address[1] == SSDP_PORT and head.startswith(b"M-SEARCH"))


def _connect(self, address):
    if outside(self, address):
        raise ConnectionRefusedError(errno.ECONNREFUSED, "tests never reach the internet")
    if self.type == socket.SOCK_DGRAM and asks_router(address):
        raise ConnectionRefusedError(errno.ECONNREFUSED, _REFUSED)
    return _REAL["connect"](self, address)


def _connect_ex(self, address):
    if outside(self, address) or (self.type == socket.SOCK_DGRAM and asks_router(address)):
        return errno.ECONNREFUSED
    return _REAL["connect_ex"](self, address)


def _sending(name: str, address_at: int | None):
    """socket's *name* with what asks a router refused before it is sent.
    Its address is the argument *address_at* after the data (-1: the last
    one), else the socket's peer."""
    real = getattr(socket.socket, name)

    @functools.wraps(real)
    def send(self, data, *args):
        if self.family in (socket.AF_INET, socket.AF_INET6):
            to = None
            if address_at is not None and len(args) > max(address_at, 0):
                to = args[address_at]
            if to is None:
                try:
                    to = self.getpeername()
                except OSError:
                    pass
            head = b"".join(bytes(p) for p in data) if name == "sendmsg" else data
            if to is not None and asks_router(to, head, self.type == socket.SOCK_STREAM):
                raise ConnectionRefusedError(errno.ECONNREFUSED, _REFUSED)
        return real(self, data, *args)
    return send


def install() -> None:
    if getattr(socket.socket, "_dopeiptv_guard", False):
        return
    socket.socket._dopeiptv_guard = True        # type: ignore[attr-defined]
    for name, at in (("send", None), ("sendall", None), ("sendto", -1), ("sendmsg", 2)):
        if hasattr(socket.socket, name):
            setattr(socket.socket, name, _sending(name, at))
    socket.socket.connect = _connect            # type: ignore[method-assign]
    socket.socket.connect_ex = _connect_ex      # type: ignore[method-assign]
