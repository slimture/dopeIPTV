"""Who asks, as the service's limits count them.

Every limit here holds an address in memory only, for as long as it needs
it (donate.py's _allowed, admin_auth.py's failed tries, together.py's
rooms), and each counts it through this file - one place, so no limit
counts differently from another.

    one(addr)      a limit's asker: an IPv6 address by its /64 (a whole /64
                   is what a connection is given, every address in it the
                   same asker's - counted alone, each of them had a limit of
                   its own), an IPv4 address written inside IPv6 as itself,
                   an IPv4 address as it is
    network(addr)  a daily budget's asker: an IPv4 address by its /24, an
                   IPv6 one by its /64 - a handful of neighbouring addresses
                   must not take a budget everyone shares between them

Anything that is not an address (a Unix socket's "local", nginx's empty
header) is kept as it is. Nothing here keeps or writes anything.
"""
from __future__ import annotations

import ipaddress


def _ip(addr: object) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        ip = ipaddress.ip_address(str(addr or "").strip())
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def one(addr: str) -> str:
    """*addr* as a limit counts its asker: IPv6 by its /64."""
    ip = _ip(addr)
    if ip is None:
        return addr
    if isinstance(ip, ipaddress.IPv6Address):
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


def network(addr: str, v6: int = 64) -> str:
    """*addr* as a daily budget counts its asker: IPv4 by its /24, IPv6 by
    its /64 - or by the wider network *v6* names, where one place may hold
    many /64s (a review: a /48). An IPv6 network as one() gives it is
    widened to *v6* the same way."""
    ip = _ip(addr)
    if ip is None:
        try:
            net = ipaddress.ip_network(addr, strict=False)
        except ValueError:
            return addr
        if isinstance(net, ipaddress.IPv6Network) and net.prefixlen > v6:
            return str(net.supernet(new_prefix=v6))
        return addr
    bits = v6 if isinstance(ip, ipaddress.IPv6Address) else 24
    return str(ipaddress.ip_network(f"{ip}/{bits}", strict=False))
