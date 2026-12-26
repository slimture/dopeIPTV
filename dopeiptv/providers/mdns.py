"""Multicast DNS service discovery (RFC 6762 / 6763) - just enough of it to
find the instances of one service type on the home network: their name,
address and port. Only the standard library.

The question goes out from an ordinary port, which makes it a "legacy
unicast" query: every responder answers straight back to that port (RFC
6762, 6.7), so nothing here joins the multicast group or competes with the
system's own responder for port 5353 - unless *listen* asks for it (a
Chromecast's search): a firewall that lets only the group's own port in drops
the straight answers, so the same question goes out from port 5353 as well,
shared with whoever has it, for as long as the search takes.
"""
from __future__ import annotations

import ipaddress
import random
import selectors
import socket
import struct
import sys
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from ..core import home_net
from ..core.log import log

MDNS_ADDR = ("224.0.0.251", 5353)
T_A, T_PTR, T_TXT, T_SRV = 1, 12, 16, 33
CLASS_IN = 1
# What an answer can be. A packet bigger than this is not one.
MAX_PACKET = 9000
# The answers one question takes: whoever floods it fills no memory.
MAX_PACKETS = 512
# Pointers followed while reading one name, before it counts as a loop.
_MAX_JUMPS = 32
# The longest a name is (RFC 1035: 255 octets); one longer is no name.
_MAX_NAME = 255

Name = tuple[str, ...]


@dataclass
class Instance:
    """One instance of a service: "Kodi (Living room)" at 192.168.1.20:8080."""

    name: str
    host: str
    port: int
    target: str = ""
    txt: dict[str, str] = field(default_factory=dict)


def labels(name: str) -> Name:
    """"_x._tcp.local." as its labels."""
    return tuple(p for p in name.strip().rstrip(".").split(".") if p)


def _key(name: Name) -> Name:
    return tuple(p.lower() for p in name)


def encode_name(name: Name) -> bytes:
    out = b""
    for part in name:
        raw = part.encode("utf-8")
        if not 0 < len(raw) < 64:
            raise ValueError("a label is 1-63 bytes")
        out += bytes([len(raw)]) + raw
    return out + b"\x00"


def query(questions: list[tuple[Name, int]], ident: int = 0) -> bytes:
    """A query packet asking each (name, type) of *questions*."""
    head = struct.pack("!HHHHHH", ident & 0xFFFF, 0, len(questions), 0, 0, 0)
    body = b"".join(encode_name(n) + struct.pack("!HH", t, CLASS_IN)
                    for n, t in questions)
    return head + body


def _read_name(data: bytes, at: int) -> tuple[Name, int]:
    """The name at *at* and where the record goes on after it, following
    compression pointers (with a guard against a packet that loops, and
    against a name longer than a name may be)."""
    parts: list[str] = []
    end = -1
    jumps = 0
    size = 0
    while True:
        n = data[at]
        if n == 0:
            at += 1
            break
        if n & 0xC0 == 0xC0:
            if end < 0:
                end = at + 2
            jumps += 1
            if jumps > _MAX_JUMPS:
                raise ValueError("a name that loops")
            at = ((n & 0x3F) << 8) | data[at + 1]
            continue
        if n & 0xC0:
            raise ValueError("an unknown label type")
        chunk = data[at + 1:at + 1 + n]
        if len(chunk) != n:
            raise ValueError("a label past the end")
        size += 1 + n
        if size > _MAX_NAME:
            raise ValueError("a name longer than a name is")
        parts.append(chunk.decode("utf-8", "replace"))
        at += 1 + n
    return tuple(parts), (end if end >= 0 else at)


def _txt(rdata: bytes) -> dict[str, str]:
    out: dict[str, str] = {}
    i = 0
    while i < len(rdata):
        n = rdata[i]
        item = rdata[i + 1:i + 1 + n].decode("utf-8", "replace")
        i += 1 + n
        key, _, value = item.partition("=")
        if key:
            out[key.lower()] = value
    return out


def parse(data: bytes) -> list[tuple[Name, int, Any]]:
    """Every record of a response, as (name, type, value): a name for PTR,
    (port, target) for SRV, an IPv4 address for A, a dict for TXT. Other
    types are skipped. Raises ValueError on a packet that is not DNS."""
    if len(data) < 12 or len(data) > MAX_PACKET:
        raise ValueError("not a DNS packet")
    try:
        _id, flags, qd, an, ns, ar = struct.unpack("!HHHHHH", data[:12])
        if not flags & 0x8000:
            return []                   # a question, not an answer
        at = 12
        for _ in range(qd):
            _name, at = _read_name(data, at)
            at += 4
        out: list[tuple[Name, int, Any]] = []
        for _ in range(an + ns + ar):
            name, at = _read_name(data, at)
            rtype, _cls, _ttl, size = struct.unpack("!HHIH", data[at:at + 10])
            at += 10
            rdata = data[at:at + size]
            if len(rdata) != size:
                raise ValueError("a record past the end")
            if rtype == T_PTR:
                out.append((name, rtype, _read_name(data, at)[0]))
            elif rtype == T_SRV and size >= 7:
                port = struct.unpack("!H", rdata[4:6])[0]
                out.append((name, rtype, (port, _read_name(data, at + 6)[0])))
            elif rtype == T_A and size == 4:
                out.append((name, rtype, socket.inet_ntoa(rdata)))
            elif rtype == T_TXT:
                out.append((name, rtype, _txt(rdata)))
            at += size
        return out
    except (IndexError, struct.error) as e:
        raise ValueError(f"a damaged packet ({e})") from e


def at_home(address: str) -> bool:
    """Whether *address* is one a device of the home can have: a private,
    link-local or unique-local one (core/home_net.py) - never this
    computer's own loopback, a multicast or an unspecified one."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if ip.is_loopback or ip.is_unspecified or ip.is_multicast:
        return False
    return home_net.is_home_client(address)


def instances(packets: list[tuple[bytes, str]], service: str) -> list[Instance]:
    """The instances of *service* the (packet, sender) pairs describe. An
    instance whose host has no address record takes the sender's: that is
    who answered for it."""
    want = _key(labels(service))
    names: dict[Name, Name] = {}            # key -> the instance's own name
    srv: dict[Name, tuple[int, Name, str]] = {}
    # A host's address as the one who answered for it says it: nobody
    # else's word for where another's instance is.
    addrs: dict[tuple[str, Name], str] = {}
    txts: dict[Name, dict[str, str]] = {}
    for data, sender in packets:
        try:
            records = parse(data)
        except ValueError as e:
            log.debug("mdns: an answer from %s skipped (%s)", sender, e)
            continue
        for name, rtype, value in records:
            if rtype == T_PTR and _key(name) == want and value:
                names.setdefault(_key(value), value)
            elif rtype == T_SRV:
                srv[_key(name)] = (value[0], value[1], sender)
            elif rtype == T_A:
                addrs.setdefault((sender, _key(name)), value)
            elif rtype == T_TXT:
                txts[_key(name)] = value
    out: list[Instance] = []
    for key, full in names.items():
        if key not in srv:
            continue
        port, target, sender = srv[key]
        host = addrs.get((sender, _key(target))) or sender
        if host != sender and not at_home(host):
            # An answer may speak for a device elsewhere on the home network
            # (a reflector does) - not for this computer, nor for an address
            # out on the internet: that is where the stream's address would
            # be sent, not where a device of the home is.
            log.info("mdns: %s says an instance is at %s - left", sender, host)
            continue
        prefix = full[:len(full) - len(want)]
        label = ".".join(prefix or full)
        out.append(Instance(name=label, host=host, port=port,
                            target=".".join(target), txt=txts.get(key, {})))
    return out


def _missing_srv(packets: list[tuple[bytes, str]], service: str) -> list[Name]:
    return [n for n, t in _missing(packets, service) if t == T_SRV]


def _missing(packets: list[tuple[bytes, str]], service: str,
             txt: bool = False) -> list[tuple[Name, int]]:
    """What the answers left out of the instances they named: the SRV and,
    with *txt*, the TXT."""
    want = _key(labels(service))
    ptr: dict[Name, Name] = {}
    have: set[tuple[Name, int]] = set()
    for data, _sender in packets:
        try:
            records = parse(data)
        except ValueError:
            continue
        for name, rtype, value in records:
            if rtype == T_PTR and _key(name) == want and value:
                ptr.setdefault(_key(value), value)
            elif rtype in (T_SRV, T_TXT):
                have.add((_key(name), rtype))
    return [(full, t) for t in ((T_SRV, T_TXT) if txt else (T_SRV,))
            for key, full in ptr.items() if (key, t) not in have]


def _askable(name: Name) -> bool:
    """Whether a name an answer gave can be written in a question: one whose
    bytes were no text grew as it was read."""
    try:
        encode_name(name)
    except ValueError:
        return False
    return True


def _collect(socks: list[socket.socket], until: float,
             packets: list[tuple[bytes, str]]) -> None:
    with selectors.DefaultSelector() as sel:
        for s in socks:
            s.setblocking(False)
            sel.register(s, selectors.EVENT_READ)
        while sel.get_map():
            left = until - time.monotonic()
            if left <= 0:
                return
            for key, _events in sel.select(min(left, 0.3)):
                sock = key.fileobj
                assert isinstance(sock, socket.socket)
                try:
                    data, sender = sock.recvfrom(MAX_PACKET)
                except (BlockingIOError, InterruptedError):
                    continue
                except OSError as e:
                    log.debug("mdns: receiving stopped (%s)", e)
                    sel.unregister(sock)
                    continue
                if len(packets) >= MAX_PACKETS:
                    return              # a home's devices fit many times over
                packets.append((data, sender[0]))


#: Linux's IP_MULTICAST_ALL, which Python's socket does not name.
_IP_MULTICAST_ALL = 49


def _asking(iface: str | None, group: tuple[str, int] | None = None) -> socket.socket:
    """A socket that asks out of the interface at *iface*: from a port of
    its own or, with *group*, from the group's port and hearing the group."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
        if iface:
            try:
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF,
                                socket.inet_aton(iface))
            except OSError:
                pass
        if group is None:
            sock.bind(("", 0))
            return sock
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        if sys.platform.startswith("linux"):
            sock.setsockopt(socket.IPPROTO_IP, _IP_MULTICAST_ALL, 0)
        sock.bind(("", group[1]))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                        socket.inet_aton(group[0]) + socket.inet_aton(iface or "0.0.0.0"))
        return sock
    except OSError:
        sock.close()
        raise


def browse(service: str, timeout: float = 2.5,
           addr: tuple[str, int] = MDNS_ADDR,
           iface: str | None = None, ifaces: Iterable[str] = (),
           txt: bool = False, listen: bool = False) -> list[Instance]:
    """Ask the network for *service* ("_xbmc-jsonrpc-h._tcp.local") and
    return the instances that answer within *timeout* seconds. *iface*: the
    address of the interface to ask from (the LAN's, not a VPN's), *ifaces*:
    several, all asked at once. *txt*: an instance whose TXT record was left
    out is asked for it. *listen*: asked from the group's own port too."""
    ident = random.randrange(1, 0xFFFF)
    packets: list[tuple[bytes, str]] = []
    socks: list[socket.socket] = []
    #: The socket, and whether it is one on the group's port: its question
    #: carries no id there (RFC 6762, 18.1).
    ways: list[tuple[socket.socket, int]] = []

    def ask(questions: list[tuple[Name, int]]) -> None:
        for sock, own in ways:
            try:
                sock.sendto(query(questions, own), addr)
            except OSError as e:
                log.info("mdns: the question could not be sent (%s)", e)

    try:
        ours: list[str | None] = [*dict.fromkeys(ifaces)]
        for one in ours or [iface]:
            for group in ((None, addr) if listen else (None,)):
                try:
                    sock = _asking(one, group)
                except OSError as e:
                    if group is None:
                        log.info("mdns: the question could not be sent (%s)", e)
                    else:
                        log.debug("mdns: port %d is not shared (%s)", addr[1], e)
                    continue
                socks.append(sock)
                ways.append((sock, ident if group is None else 0))
        first = [(labels(service), T_PTR)]
        for _ in range(2):              # UDP: a question can simply get lost
            ask(first)
        end = time.monotonic() + timeout
        if timeout > 2.0 and listen:
            # And once more: a device asleep on Wi-Fi misses the first ones.
            _collect(socks, end - timeout + 1.2, packets)
            ask(first)
        _collect(socks, end, packets)
        # A responder that left the SRV out of its answer is asked for it.
        missing = [(n, t) for n, t in _missing(packets, service, txt) if _askable(n)]
        if missing:
            for i in range(0, min(len(missing), 32), 8):
                ask(missing[i:i + 8])
            _collect(socks, time.monotonic() + min(1.0, timeout), packets)
    finally:
        for sock in socks:
            sock.close()
    found = instances(packets, service)
    log.info("mdns: %d instance(s) of %s", len(found), service)
    return found
