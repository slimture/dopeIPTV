"""The router asked to let the home server's API in from away
(docs/design/remote-access.md, sections 4 and 6; decision 2) - over TCP -
and WireGuard's port (section 8.2) over UDP (``protocol``). No Qt.

Only after the person said yes in Settings > Home server > Reach from away;
renewed while devices away are let in, taken away when that is turned off
or the server stops. Asked of the router this computer reaches the internet
through, and of nothing else:

* **IPv4**, a port forwarded to this computer: PCP (RFC 6887) ``MAP`` to the
  default gateway's UDP 5351; NAT-PMP (RFC 6886) on the same port for a
  router that answers PCP in version 0; else UPnP IGD - an SSDP search for an
  InternetGatewayDevice at home, its WANIPConnection's or WANPPPConnection's
  ``AddPortMapping`` (providers/dlna.py's search, description and SOAP).
* **IPv6**, a hole in the router's firewall for this computer's stable
  address (nothing is translated): PCP ``MAP`` from that address to the
  IPv6 gateway, else UPnP's WANIPv6FirewallControl ``AddPinhole``.

The router's outside IPv4 comes with its answer: one not on the internet -
carrier NAT's 100.64.0.0/10, or a private one behind another router - is
said as such (``kind_of``), since no forward makes the server reachable then.

Read as from outside: a router's packet by its exact form, from the
gateway's address and port alone (a connected socket), its nonce and ports
matched, numbers in range; a description and answers through dlna's capped
readers and core/safe_xml.py, a control address only on the device that
answered, no redirect followed. The gateway is one of the home's addresses,
never one on the internet. Nothing here is a secret: a PCP mapping's nonce,
kept to renew it after a restart, guards against an off-path guess only.
"""
from __future__ import annotations

import ipaddress
import re
import secrets
import socket
import struct
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass, replace
from typing import Any, Callable, TypeVar

from ..core import home_net, num
from ..core.log import log

#: Where a router hears PCP and NAT-PMP.
PCP_PORT = 5351
#: How long a mapping is asked for (s); renewed at half of what is granted.
LIFETIME = 7200
#: The shortest wait before a renewal, and before trying again after a miss.
RENEW_LEAST = 60
#: The longest wait before a renewal: a router that grants a day still hears
#: from the server now and then, so a restarted router gets it back.
RENEW_MOST = 3600
#: Tries per request, the first waiting WAIT_S and each next twice as long.
TRIES = 3
WAIT_S = 0.25
#: The largest PCP message (RFC 6887 section 7).
ANSWER_MAX = 1100
#: What a forward is called in the router's list.
DESCRIPTION = "dopeIPTV"
#: The ways, in the order they are tried.
WAYS = ("pcp", "natpmp", "upnp")
#: How many outer ports after the one asked the API's keeper tries when the
#: router says that one is another device's (RouterPort's *move*).
MOVE_TRIES = 8

#: Why the router did not open it: none answered, it said no, the port is
#: another device's, something else.
NONE, REFUSED, TAKEN, FAILED = "none", "refused", "taken", "failed"
#: Which is the more telling when several ways missed.
_TELLING = {FAILED: 0, NONE: 1, REFUSED: 2, TAKEN: 3}

_PCP_VERSION = 2
_OP_MAP = 1
_TCP = 6
#: The protocols a port is opened for, and their numbers (IANA's: PCP's
#: protocol field, UPnP's pinhole).
PROTOCOLS = ("tcp", "udp")
_NUMBER = {"tcp": _TCP, "udp": 17}
#: NAT-PMP's mapping opcodes (RFC 6886 section 3.3).
_PMP_OP = {"udp": 1, "tcp": 2}
#: PCP's results, as the person is told them.
_PCP_WHY = {2: REFUSED, 7: FAILED, 8: TAKEN, 10: REFUSED, 11: TAKEN, 12: FAILED}
#: NAT-PMP's.
_PMP_WHY = {2: REFUSED, 3: FAILED, 4: TAKEN}

_IGD_TARGETS = ("urn:schemas-upnp-org:device:InternetGatewayDevice:2",
                "urn:schemas-upnp-org:device:InternetGatewayDevice:1")
_WAN = ("urn:schemas-upnp-org:service:WANIPConnection:",
        "urn:schemas-upnp-org:service:WANPPPConnection:")
_FW6 = "urn:schemas-upnp-org:service:WANIPv6FirewallControl:"
#: UPnP's errors (IGD's WANIPConnection and WANIPv6FirewallControl).
_UPNP_WHY = {"606": REFUSED, "401": REFUSED, "701": REFUSED, "702": REFUSED,
             "718": TAKEN, "729": TAKEN, "728": TAKEN, "704": REFUSED}
_HEX24 = re.compile(r"[0-9a-f]{24}")
_PINHOLE = re.compile(r"[0-9]{1,10}")
#: A number as a routing table prints it: ASCII digits alone ("²" is a
#: digit to str.isdigit, and no number to int).
_DIGITS = re.compile(r"[0-9]{1,9}")
#: The longest a router's routing table, as a command prints it, is read.
_ROUTES_MAX = 256 * 1024

T = TypeVar("T")


class PortMapError(Exception):
    """The router did not open it; ``why`` one of NONE, REFUSED, TAKEN,
    FAILED, ``detail`` what it said (its code), never the person's words."""

    def __init__(self, why: str, detail: str = "") -> None:
        super().__init__(f"{why}: {detail}" if detail else why)
        self.why = why
        self.detail = detail


@dataclass(frozen=True)
class Mapping:
    """What a router opened: the way, the address family (4 or 6), the
    port here and outside, the outside address (IPv4: the router's own;
    IPv6: this computer's), the lifetime granted (0: until taken away), the
    router (its address, or the control address for UPnP) and what renews or
    takes it away again."""
    way: str
    family: int
    internal: int
    external: int
    outside: str = ""
    lifetime: int = 0
    router: str = ""
    service: str = ""
    nonce: str = ""
    client: str = ""
    pinhole: str = ""
    scope: int = 0
    protocol: str = "tcp"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Any) -> "Mapping | None":
        """A mapping as kept in the settings - which a person, or a backup
        from before, may have written: read as from outside."""
        if not isinstance(d, dict):
            return None
        way, family = d.get("way"), d.get("family")
        if way not in WAYS or family not in (4, 6) or (way == "natpmp" and family == 6):
            return None
        protocol = d.get("protocol", "tcp")        # kept before UDP: TCP's
        if protocol not in PROTOCOLS:
            return None
        ports = [num.whole(d.get(k), 0, lo=0, hi=65535) for k in ("internal", "external")]
        if not all(1 <= p <= 65535 for p in ports):
            return None
        texts = {k: d.get(k, "") for k in ("outside", "router", "service", "nonce", "client",
                                           "pinhole")}
        if not all(isinstance(v, str) and len(v) <= 512 for v in texts.values()):
            return None
        if texts["nonce"] and not _HEX24.fullmatch(texts["nonce"]):
            return None
        if texts["pinhole"] and not _PINHOLE.fullmatch(texts["pinhole"]):
            return None
        if way == "upnp":
            if not texts["router"].startswith("http://") or not texts["service"].startswith(
                    (*_WAN, _FW6)):
                return None
        elif not home_net.is_home_client(texts["router"].split("%", 1)[0]):
            return None
        return cls(way, int(family), ports[0], ports[1],
                   _address(texts["outside"]), num.whole(d.get("lifetime"), 0, lo=0, hi=2**32 - 1),
                   texts["router"], texts["service"], texts["nonce"],
                   _address(texts["client"]), texts["pinhole"],
                   num.whole(d.get("scope"), 0, lo=0, hi=2**32 - 1), str(protocol))


def _address(text: str) -> str:
    try:
        return str(ipaddress.ip_address(text.split("%", 1)[0])) if text else ""
    except ValueError:
        return ""


def kind_of(outside: str) -> str:
    """What the router's outside IPv4 says of the way in: ``public`` (a
    forward reaches this computer), ``cgnat`` (the provider's shared address:
    100.64.0.0/10 - no forward helps), ``private`` (the router is behind
    another router, which must forward it too), ``unknown``."""
    try:
        ip = ipaddress.ip_address(outside)
    except ValueError:
        return "unknown"
    if not isinstance(ip, ipaddress.IPv4Address) or ip.is_unspecified:
        return "unknown"
    if ip in ipaddress.ip_network("100.64.0.0/10"):
        return "cgnat"
    if ip.is_global:
        return "public"
    return "private"


# -- the router's address -------------------------------------------------------------------------

def _home_router(text: str) -> str:
    """*text* as a router's address when it is one of the home's, else ""."""
    host = text.split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return ""
    if ip.is_loopback or ip.is_unspecified or ip.is_multicast:
        return ""
    return str(ip) if home_net.is_home_client(str(ip)) else ""


def parse_route(text: str) -> str:
    """The default IPv4 gateway in Linux's /proc/net/route, the one of the
    lowest metric; "" for none."""
    best: tuple[int, str] | None = None
    for line in text.splitlines()[1:4096]:
        f = line.split()
        if len(f) < 7 or f[1] != "00000000" or not re.fullmatch(r"[0-9A-Fa-f]{8}", f[2]):
            continue
        try:
            flags, metric = int(f[3], 16), int(f[6])
        except ValueError:
            continue
        if flags & 0x3 != 0x3:          # RTF_UP | RTF_GATEWAY
            continue
        gw = _home_router(socket.inet_ntoa(struct.pack("<L", int(f[2], 16))))
        if gw and (best is None or metric < best[0]):
            best = (metric, gw)
    return best[1] if best else ""


def parse_route6(text: str) -> tuple[str, str]:
    """The default IPv6 gateway in Linux's /proc/net/ipv6_route and the
    interface it is on, the one of the lowest metric; ("", "") for none."""
    best: tuple[int, str, str] | None = None
    for line in text.splitlines()[:4096]:
        f = line.split()
        if len(f) < 10 or f[0] != "0" * 32 or f[1] != "00" or not re.fullmatch(r"[0-9a-f]{32}",
                                                                              f[4]):
            continue
        try:
            metric, flags = int(f[5], 16), int(f[8], 16)
        except ValueError:
            continue
        if flags & 0x3 != 0x3 or not re.fullmatch(r"[A-Za-z0-9_.:@-]{1,15}", f[9]):
            continue
        gw = str(ipaddress.IPv6Address(bytes.fromhex(f[4])))
        if _home_router(gw) and (best is None or metric < best[0]):
            best = (metric, gw, f[9])
    return (best[1], best[2]) if best else ("", "")


def parse_route_get(text: str) -> tuple[str, str]:
    """macOS's and the BSDs' ``route -n get default``: the gateway and, for
    a link-local one, its interface ("fe80::1%en0"); ("", "") for none."""
    for line in text.splitlines()[:512]:
        key, _, value = line.strip().partition(":")
        if key.strip() == "gateway":
            host, _, iface = value.strip().partition("%")
            gw = _home_router(host)
            if gw and (not iface or re.fullmatch(r"[A-Za-z0-9_.-]{1,15}", iface)):
                return gw, iface
    return "", ""


def parse_route_print(text: str, family: int = 4) -> tuple[str, str]:
    """Windows' ``route print``: the default gateway of the lowest metric -
    IPv4's "0.0.0.0 0.0.0.0 <gateway> <interface> <metric>", IPv6's
    "<if> <metric> ::/0 <gateway>" with the interface's index -; ("", "")."""
    best: tuple[int, str, str] | None = None
    for line in text.splitlines()[:8192]:
        f = line.split()
        if family == 4 and len(f) >= 5 and f[0] == "0.0.0.0" and f[1] == "0.0.0.0":
            gw, iface, metric = f[2], "", f[4]
        elif family == 6 and len(f) >= 4 and f[2] == "::/0" and _DIGITS.fullmatch(f[0]):
            gw, iface, metric = f[3], f[0], f[1]
        else:
            continue
        if not _DIGITS.fullmatch(metric):
            continue
        gw = _home_router(gw)
        if gw and (best is None or int(metric) < best[0]):
            best = (int(metric), gw, iface)
    return (best[1], best[2]) if best else ("", "")


def _run(argv: list[str]) -> str:
    """A system program's output, read no further than _ROUTES_MAX; "" when
    it is not there or fails."""
    from ..core.player_exec import NO_WINDOW
    try:
        done = subprocess.run(argv, capture_output=True, timeout=4, check=False,
                              stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""
    return done.stdout[:_ROUTES_MAX].decode("utf-8", "replace")


def _scope(iface: str) -> int:
    if not iface:
        return 0
    if _DIGITS.fullmatch(iface):
        return int(iface)
    try:
        return socket.if_nametoindex(iface)
    except (OSError, ValueError):
        return 0


def gateway4() -> str:
    """This computer's default IPv4 gateway when it is one of the home's
    addresses, else "" (nothing is sent to find it)."""
    if sys.platform.startswith("linux"):
        try:
            with open("/proc/net/route", encoding="ascii", errors="replace") as fh:
                return parse_route(fh.read(_ROUTES_MAX))
        except OSError:
            return ""
    if sys.platform == "win32":
        from ..core.player_exec import system_program
        return parse_route_print(_run([system_program("route.exe"), "print", "-4"]))[0]
    return parse_route_get(_run(["/sbin/route", "-n", "get", "default"]))[0]


def gateway6() -> tuple[str, int]:
    """This computer's default IPv6 gateway (a home address, mostly
    link-local) and its interface's index for the socket's scope; ("", 0)."""
    if sys.platform.startswith("linux"):
        try:
            with open("/proc/net/ipv6_route", encoding="ascii", errors="replace") as fh:
                gw, iface = parse_route6(fh.read(_ROUTES_MAX))
        except OSError:
            return "", 0
    elif sys.platform == "win32":
        from ..core.player_exec import system_program
        gw, iface = parse_route_print(_run([system_program("route.exe"), "print", "-6"]), 6)
    else:
        gw, iface = parse_route_get(_run(["/sbin/route", "-n", "get", "-inet6", "default"]))
    if not gw:
        return "", 0
    scope = _scope(iface)
    if ipaddress.IPv6Address(gw).is_link_local and not scope:
        return "", 0
    return gw, scope


# -- PCP and NAT-PMP --------------------------------------------------------------------------------

def _ip16(address: str) -> bytes:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv4Address):
        return b"\0" * 10 + b"\xff\xff" + ip.packed
    return ip.packed


def _from16(raw: bytes) -> str:
    ip = ipaddress.IPv6Address(raw)
    return str(ip.ipv4_mapped) if ip.ipv4_mapped is not None else str(ip)


def pcp_request(lifetime: int, client: str, nonce: bytes, internal: int, external: int,
                family: int = 4, protocol: str = "tcp") -> bytes:
    """A PCP MAP request for TCP or UDP (RFC 6887 sections 7.1 and 11.1): 60
    bytes, no option, any outside address."""
    head = struct.pack("!BBHI", _PCP_VERSION, _OP_MAP, 0, lifetime) + _ip16(client)
    anywhere = _ip16("0.0.0.0" if family == 4 else "::")
    return head + nonce + struct.pack("!B3xHH", _NUMBER[protocol], internal, external) + anywhere


@dataclass(frozen=True)
class PcpAnswer:
    result: int
    lifetime: int
    nonce: bytes
    protocol: int
    internal: int
    external: int
    address: str


#: A router that speaks NAT-PMP alone answered PCP in version 0.
OLDER = "older"


def parse_pcp(data: bytes) -> PcpAnswer | str | None:
    """A PCP MAP answer (RFC 6887 sections 7.2 and 11.1), OLDER for a
    version 0 answer (NAT-PMP's), None for anything else. Options after the
    MAP part are passed over (none is asked for)."""
    if data[:1] == b"\0" and len(data) >= 4:
        return OLDER
    if not 60 <= len(data) <= ANSWER_MAX or len(data) % 4:
        return None
    if data[0] != _PCP_VERSION or data[1] != (0x80 | _OP_MAP):
        return None
    result = data[3]
    (lifetime,) = struct.unpack("!I", data[4:8])
    internal, external = struct.unpack("!HH", data[40:44])
    return PcpAnswer(result, lifetime, bytes(data[24:36]), data[36], internal, external,
                     _from16(bytes(data[44:60])))


def pmp_request(internal: int, external: int, lifetime: int, protocol: str = "tcp") -> bytes:
    """A NAT-PMP mapping request for TCP or UDP (RFC 6886 section 3.3): 12
    bytes."""
    return struct.pack("!BBHHHI", 0, _PMP_OP[protocol], 0, internal, external, lifetime)


def parse_pmp(data: bytes, protocol: str = "tcp") -> tuple[int, int, int, int] | None:
    """A NAT-PMP mapping answer for *protocol*: (result, internal, external,
    lifetime); None for anything else."""
    if len(data) != 16 or data[0] != 0 or data[1] != 128 + _PMP_OP[protocol]:
        return None
    _v, _op, result, _epoch, internal, external, lifetime = struct.unpack("!BBHIHHI", data)
    return result, internal, external, lifetime


def parse_pmp_outside(data: bytes) -> str | None:
    """A NAT-PMP answer with the router's outside address (RFC 6886 section
    3.2), or None - also for a result other than success."""
    if len(data) != 12 or data[0] != 0 or data[1] != 128:
        return None
    _v, _op, result, _epoch, raw = struct.unpack("!BBHI4s", data)
    return socket.inet_ntoa(raw) if result == 0 else None


def _exchange(sock: socket.socket, request: bytes, read: Callable[[bytes], T | None],
              tries: int = TRIES, wait: float = WAIT_S) -> T | None:
    """*request* sent on connected socket *sock* until *read* takes an
    answer (its value) or the tries are spent (None); nothing there (an
    ICMP refusal) None at once."""
    for i in range(tries):
        try:
            sock.send(request)
        except OSError:
            return None
        until = time.monotonic() + wait * (2 ** i)
        while (left := until - time.monotonic()) > 0:
            sock.settimeout(left)
            try:
                data = sock.recv(ANSWER_MAX + 1)
            except socket.timeout:
                break
            except OSError:
                return None
            got = read(data)
            if got is not None:
                return got
    return None


def _socket(router: str, port: int, scope: int = 0, bind: str = "") -> socket.socket:
    family = socket.AF_INET6 if ":" in router else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_DGRAM)
    try:
        if bind:
            sock.bind((bind, 0))
        sock.connect((router, port, 0, scope) if family == socket.AF_INET6 else (router, port))
    except OSError:
        sock.close()
        raise
    return sock


def pcp_map(router: str, internal: int, external: int, lifetime: int = LIFETIME, *,
            nonce: str = "", port: int = PCP_PORT, scope: int = 0, bind: str = "",
            tries: int = TRIES, wait: float = WAIT_S, protocol: str = "tcp") -> Mapping:
    """A PCP MAP of *protocol* *internal* (to *external* where it can) asked of
    *router*; lifetime 0 takes it away. IPv6 (*router* an IPv6 address,
    *bind* this computer's stable one): a hole in the firewall for it.
    PortMapError NONE for no answer, OLDER's fall-back as ``failed`` with
    detail "older"."""
    family = 6 if ":" in router else 4
    raw = bytes.fromhex(nonce) if _HEX24.fullmatch(nonce) else secrets.token_bytes(12)
    try:
        sock = _socket(router, port, scope, bind)
    except OSError as e:
        raise PortMapError(NONE, type(e).__name__) from e
    with sock:
        client = sock.getsockname()[0].split("%", 1)[0]
        request = pcp_request(lifetime, client, raw, internal, external, family, protocol)

        def read(data: bytes) -> PcpAnswer | str | None:
            got = parse_pcp(data)
            if isinstance(got, PcpAnswer) and (got.nonce != raw
                                               or got.protocol != _NUMBER[protocol]
                                               or got.internal != internal):
                return None
            return got
        got = _exchange(sock, request, read, tries, wait)
    if got is None:
        raise PortMapError(NONE)
    if got == OLDER or (isinstance(got, PcpAnswer) and got.result == 1):
        raise PortMapError(FAILED, OLDER)
    assert isinstance(got, PcpAnswer)
    if got.result != 0:
        raise PortMapError(_PCP_WHY.get(got.result, FAILED), f"PCP {got.result}")
    if lifetime and not 1 <= got.external <= 65535:
        raise PortMapError(FAILED, "PCP port 0")
    outside = _address(got.address)
    return Mapping("pcp", family, internal, got.external or external,
                   outside if family == 4 else client, got.lifetime, router,
                   nonce=raw.hex(), client=client, scope=scope, protocol=protocol)


def pmp_map(router: str, internal: int, external: int, lifetime: int = LIFETIME, *,
            port: int = PCP_PORT, tries: int = TRIES, wait: float = WAIT_S,
            protocol: str = "tcp") -> Mapping:
    """A NAT-PMP mapping of *protocol* *internal* asked of *router*, and the
    router's outside address; lifetime 0 takes it away."""
    try:
        sock = _socket(router, port)
    except OSError as e:
        raise PortMapError(NONE, type(e).__name__) from e
    with sock:
        def read(data: bytes) -> tuple[int, int, int, int] | None:
            got = parse_pmp(data, protocol)
            return got if got is not None and got[1] == internal else None
        got = _exchange(sock, pmp_request(internal, external, lifetime, protocol), read,
                        tries, wait)
        if got is None:
            raise PortMapError(NONE)
        result, _internal, mapped, granted = got
        if result:
            raise PortMapError(_PMP_WHY.get(result, FAILED), f"NAT-PMP {result}")
        outside = ""
        if lifetime:
            outside = _exchange(sock, b"\0\0", parse_pmp_outside, tries, wait) or ""
    if lifetime and not 1 <= mapped <= 65535:
        raise PortMapError(FAILED, "NAT-PMP port 0")
    return Mapping("natpmp", 4, internal, mapped or external, outside, granted, router,
                   client=client_toward(router), protocol=protocol)


def client_toward(router: str, scope: int = 0) -> str:
    """This computer's address toward *router* (nothing is sent)."""
    family = socket.AF_INET6 if ":" in router else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as s:
            s.connect((router, 9, 0, scope) if family == socket.AF_INET6 else (router, 9))
            return s.getsockname()[0].split("%", 1)[0]
    except OSError:
        return ""


# -- UPnP IGD ---------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Igd:
    """An InternetGatewayDevice: where it described itself, its WAN
    connection's control address and service type, and its IPv6 firewall's
    ("" where it has none)."""
    location: str
    wan_url: str = ""
    wan_type: str = ""
    fw_url: str = ""
    fw_type: str = ""


def parse_igd(root: Any, location: str) -> Igd | None:
    """The services an IGD's description names - control addresses only on
    the device that answered, over plain http as UPnP has them; None
    without one."""
    from urllib.parse import urljoin
    from . import dlna
    base = (root.findtext("URLBase") or "").strip() or location
    wan = fw = ("", "")
    for n, svc in enumerate(root.iter("service")):
        if n >= 64:
            break
        stype = (svc.findtext("serviceType") or "").strip()
        ctrl = (svc.findtext("controlURL") or "").strip()
        if not ctrl or not dlna._SERVICE.fullmatch(stype):
            continue
        try:
            url = urljoin(base, ctrl)
        except ValueError:
            continue
        if not url.startswith("http://") or dlna.host_of(url) != dlna.host_of(location):
            continue
        if stype.startswith(_WAN) and not wan[0]:
            wan = (url, stype)
        elif stype.startswith(_FW6) and not fw[0]:
            fw = (url, stype)
    if not wan[0] and not fw[0]:
        return None
    return Igd(location, wan[0], wan[1], fw[0], fw[1])


def describe_igd(location: str, session: Any = None) -> Igd | None:
    """The IGD behind *location*, or None."""
    from . import dlna
    http = session or dlna.requests
    try:
        r = http.get(location, timeout=4, headers={"User-Agent": dlna.UA},
                     allow_redirects=False, stream=True)
        if r.status_code != 200:
            return None
        return parse_igd(dlna._parse_xml(dlna._read_body(r)), location)
    except Exception as e:  # noqa: BLE001 - a router that answers nonsense is none
        log.info("router: no description from %s (%s)", dlna.host_of(location),
                 type(e).__name__)
        return None


def find_igd(router: str = "", timeout: float = 2.5,
             search: Callable[..., list[str]] | None = None,
             describe: Callable[[str], Igd | None] = describe_igd) -> Igd | None:
    """The home's InternetGatewayDevice - the gateway's own first, where it
    is known - or None."""
    from . import dlna
    found = (search or dlna.ssdp_search)(timeout=timeout, targets=_IGD_TARGETS)
    found = sorted(found, key=lambda loc: dlna.host_of(loc) != router)[:8]
    for loc in found:
        if not _home_router(dlna.host_of(loc).strip("[]")):
            continue
        igd = describe(loc)
        if igd is not None:
            return igd
    return None


def _soap(url: str, service: str, action: str, args: list[tuple[str, Any]]) -> dict[str, str]:
    from . import dlna
    try:
        return dlna.soap(url, service, action, args, timeout=6.0)
    except dlna.SoapError as e:
        code = re.sub(r"[^0-9]", "", e.code)[:4]
        raise PortMapError(_UPNP_WHY.get(code, FAILED), f"UPnP {code}") from e
    except Exception as e:  # noqa: BLE001 - the router's network, its answer
        raise PortMapError(NONE, type(e).__name__) from e


def upnp_map(igd: Igd, internal: int, external: int, lifetime: int = LIFETIME,
             client: str = "", protocol: str = "tcp") -> Mapping:
    """IGD's AddPortMapping of *protocol* *external* to *internal* on this
    computer, and its outside address. A router that keeps only permanent
    forwards (725) is asked for one, taken away again when it is no longer
    wanted; one that wants the same port inside and out (724) is asked so."""
    from . import dlna
    if not igd.wan_url:
        raise PortMapError(FAILED, "no WAN service")
    client = client or client_toward(dlna.host_of(igd.wan_url))
    if not client:
        raise PortMapError(NONE, "no address toward the router")
    lease = lifetime
    for _ in range(3):
        try:
            _soap(igd.wan_url, igd.wan_type, "AddPortMapping", [
                ("NewRemoteHost", ""), ("NewExternalPort", external),
                ("NewProtocol", protocol.upper()),
                ("NewInternalPort", internal), ("NewInternalClient", client),
                ("NewEnabled", 1), ("NewPortMappingDescription", DESCRIPTION),
                ("NewLeaseDuration", lease)])
            break
        except PortMapError as e:
            if e.detail == "UPnP 725" and lease:
                lease = 0
                continue
            if e.detail == "UPnP 724" and external != internal:
                external = internal
                continue
            raise
    outside = ""
    try:
        outside = _address(_soap(igd.wan_url, igd.wan_type, "GetExternalIPAddress", [])
                           .get("NewExternalIPAddress", "").strip()[:64])
    except PortMapError:
        pass
    return Mapping("upnp", 4, internal, external, outside, lease, igd.wan_url,
                   service=igd.wan_type, client=client, protocol=protocol)


def upnp_pinhole(igd: Igd, internal: int, address: str, lifetime: int = LIFETIME,
                 protocol: str = "tcp") -> Mapping:
    """WANIPv6FirewallControl's AddPinhole: *protocol* *internal* on this
    computer's stable IPv6 *address* let in from anywhere."""
    if not igd.fw_url:
        raise PortMapError(FAILED, "no IPv6 firewall service")
    lease = max(1, min(lifetime, 86400))
    got = _soap(igd.fw_url, igd.fw_type, "AddPinhole", [
        ("RemoteHost", ""), ("RemotePort", 0), ("InternalClient", address),
        ("InternalPort", internal), ("Protocol", _NUMBER[protocol]), ("LeaseTime", lease)])
    hole = (got.get("UniqueID") or "").strip()
    if not _PINHOLE.fullmatch(hole):
        raise PortMapError(FAILED, "UPnP no UniqueID")
    return Mapping("upnp", 6, internal, internal, address, lease, igd.fw_url,
                   service=igd.fw_type, client=address, pinhole=hole, protocol=protocol)


# -- open, renew, take away -------------------------------------------------------------------------

def _worst(misses: list[PortMapError]) -> PortMapError:
    return max(misses, key=lambda e: _TELLING.get(e.why, 0)) if misses else PortMapError(NONE)


def open_v4(internal: int, external: int, *, router: str | None = None, nonce: str = "",
            lifetime: int = LIFETIME, ways: tuple[str, ...] = WAYS, port: int = PCP_PORT,
            igd: Callable[[str], Igd | None] | None = None, protocol: str = "tcp") -> Mapping:
    """*protocol* (TCP or UDP) *external* on the router forwarded to
    *internal* here: PCP, NAT-PMP, UPnP in turn; PortMapError with the most
    telling miss."""
    router = gateway4() if router is None else router
    misses: list[PortMapError] = []
    older = False
    if router and "pcp" in ways:
        try:
            return pcp_map(router, internal, external, lifetime, nonce=nonce, port=port,
                           protocol=protocol)
        except PortMapError as e:
            older = e.detail == OLDER
            if not older:
                misses.append(e)
    if router and "natpmp" in ways and (older or "pcp" not in ways):
        try:
            return pmp_map(router, internal, external, lifetime, port=port, protocol=protocol)
        except PortMapError as e:
            misses.append(e)
    if "upnp" in ways:
        found = (igd or (lambda r: find_igd(r)))(router)
        if found is None or not found.wan_url:
            misses.append(PortMapError(NONE, "no IGD"))
        else:
            try:
                return upnp_map(found, internal, external, lifetime, protocol=protocol)
            except PortMapError as e:
                misses.append(e)
    raise _worst(misses)


def open_v6(internal: int, address: str, *, router: str | None = None, scope: int = 0,
            nonce: str = "", lifetime: int = LIFETIME, ways: tuple[str, ...] = WAYS,
            port: int = PCP_PORT, igd: Callable[[str], Igd | None] | None = None,
            igd_router: str = "", protocol: str = "tcp") -> Mapping:
    """A hole in the router's firewall for *protocol* *internal* on this
    computer's stable IPv6 *address*: PCP from that address, else UPnP's
    pinhole."""
    if router is None:
        router, scope = gateway6()
    misses: list[PortMapError] = []
    if router and "pcp" in ways:
        try:
            return pcp_map(router, internal, internal, lifetime, nonce=nonce, port=port,
                           scope=scope, bind=address, protocol=protocol)
        except PortMapError as e:
            if e.detail != OLDER:
                misses.append(e)
    if "upnp" in ways:
        found = (igd or (lambda r: find_igd(r)))(igd_router)
        if found is None or not found.fw_url:
            misses.append(PortMapError(NONE, "no IPv6 firewall service"))
        else:
            try:
                return upnp_pinhole(found, internal, address, lifetime, protocol)
            except PortMapError as e:
                misses.append(e)
    raise _worst(misses)


def renew(m: Mapping, lifetime: int = LIFETIME, port: int = PCP_PORT) -> Mapping:
    """*m* asked for again, the same way and - for PCP - with its nonce."""
    if m.way == "pcp":
        got = pcp_map(m.router, m.internal, m.external, lifetime, nonce=m.nonce, port=port,
                      scope=m.scope, bind=m.client if m.family == 6 else "",
                      protocol=m.protocol)
        return got if m.family == 6 or got.outside else replace(got, outside=m.outside)
    if m.way == "natpmp":
        got = pmp_map(m.router, m.internal, m.external, lifetime, port=port,
                      protocol=m.protocol)
        return got if got.outside else replace(got, outside=m.outside)
    igd = Igd("", m.router, m.service) if m.family == 4 else Igd("", fw_url=m.router,
                                                                   fw_type=m.service)
    if m.family == 6:
        _soap(m.router, m.service, "UpdatePinhole", [("UniqueID", m.pinhole),
                                                     ("NewLeaseTime", max(1, min(lifetime, 86400)))])
        return m
    if m.lifetime == 0:
        return m                        # kept until taken away
    return upnp_map(igd, m.internal, m.external, lifetime, m.client, m.protocol)


def close(m: Mapping, port: int = PCP_PORT) -> None:
    """*m* taken away; a router that does not answer keeps it until its
    lifetime runs out. Never raises."""
    try:
        if m.way == "pcp":
            pcp_map(m.router, m.internal, 0, 0, nonce=m.nonce, port=port, scope=m.scope,
                    bind=m.client if m.family == 6 else "", tries=2, protocol=m.protocol)
        elif m.way == "natpmp":
            pmp_map(m.router, m.internal, 0, 0, port=port, tries=2, protocol=m.protocol)
        elif m.family == 6:
            _soap(m.router, m.service, "DeletePinhole", [("UniqueID", m.pinhole)])
        else:
            _soap(m.router, m.service, "DeletePortMapping", [
                ("NewRemoteHost", ""), ("NewExternalPort", m.external),
                ("NewProtocol", m.protocol.upper())])
    except PortMapError as e:
        log.info("router: a forward not taken away (%s)", e)
    except Exception as e:  # noqa: BLE001 - never in the way of stopping
        log.info("router: a forward not taken away (%s)", type(e).__name__)


# -- kept open --------------------------------------------------------------------------------------

def renew_in(m: Mapping) -> float:
    """Seconds until *m* is asked for again: half its lifetime, within
    RENEW_LEAST and RENEW_MOST (a permanent one too: a router that restarts
    forgets it)."""
    if m.lifetime <= 0:
        return float(RENEW_MOST)
    return float(max(RENEW_LEAST, min(RENEW_MOST, m.lifetime // 2)))


class RouterPort:
    """The router's port kept open - the API's while devices away are let
    in, WireGuard's (*protocol* "udp") while it runs: opened on a thread of
    its own, renewed, opened again after a miss a minute later, taken away
    by ``stop``. ``state`` says how it stands for Settings; *on_change* is
    told the mappings to keep (``to_dict``s) and the outside port devices
    ask at, from the keeper's thread.

    *move*: when the router says the outer port asked is another device's
    (TAKEN), the next *move* ports after it are asked in turn - the one it
    got asked first again after a miss, said in ``state``'s ``moved_from``
    (the port asked). Only for what devices find through the server
    (the API: its address and the meeting point carry the port it got);
    never WireGuard's, whose port a phone's tunnel names."""

    def __init__(self, internal: int, external: int, kept: dict | None = None,
                 on_change: Callable[[dict[str, Any], int], None] | None = None, *,
                 v6: Callable[[], list[str]] | None = None,
                 opener: Callable[..., Mapping] = open_v4,
                 opener6: Callable[..., Mapping] = open_v6,
                 renewer: Callable[[Mapping], Mapping] = renew,
                 closer: Callable[[Mapping], None] = close, protocol: str = "tcp",
                 move: int = 0) -> None:
        self.internal = int(internal)
        self.external = int(external) or self.internal
        self.protocol = protocol if protocol in PROTOCOLS else "tcp"
        self._move = max(0, min(int(move), 64))
        kept = kept if isinstance(kept, dict) else {}
        # What a run before kept, of this protocol alone.
        self._m4 = Mapping.from_dict(kept.get("v4"))
        self._m6 = Mapping.from_dict(kept.get("v6"))
        if self._m4 is not None and self._m4.protocol != self.protocol:
            self._m4 = None
        if self._m6 is not None and self._m6.protocol != self.protocol:
            self._m6 = None
        # The outer port a move got (0: none) - a kept one in the ports a
        # move asks is one.
        self._moved_to = 0
        m4 = self._m4
        if self._move and m4 is not None and \
                self.external < m4.external <= self.external + self._move:
            self._moved_to = m4.external
        self._on_change = on_change
        self._v6 = v6
        self._open4, self._open6, self._renew, self._close = opener, opener6, renewer, closer
        self._lock = threading.Lock()
        self._why4 = self._why6 = ""
        self._busy = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def state(self) -> dict[str, Any]:
        """``busy``, ``v4`` and ``v6`` (each the mapping's way, port, outside
        address or None), ``why4`` / ``why6`` (a miss: NONE, REFUSED, TAKEN,
        FAILED, or ""), ``kind`` (kind_of the router's outside IPv4)."""
        with self._lock:
            m4, m6 = self._m4 if self._why4 == "" else None, self._m6 if self._why6 == "" else None
            return {"busy": self._busy,
                    "v4": None if m4 is None else {"way": m4.way, "port": m4.external,
                                                   "outside": m4.outside},
                    "v6": None if m6 is None else {"way": m6.way, "port": m6.external,
                                                   "address": m6.outside},
                    "why4": self._why4, "why6": self._why6,
                    "kind": kind_of(m4.outside) if m4 is not None else "unknown",
                    "moved_from": self.external if m4 is not None and self._moved_to
                    and m4.external == self._moved_to else 0}

    def alive(self) -> bool:
        """Whether its thread still runs (taking away, perhaps)."""
        t = self._thread
        return t is not None and t.is_alive()

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="router-port", daemon=True)
        self._thread.start()

    def stop(self, wait: float = 6.0) -> None:
        """Taken away, on the keeper's thread (it never holds a caller)."""
        self._stop.set()
        t = self._thread
        if t is not None and wait > 0:
            t.join(wait)

    def _udp(self) -> dict[str, str]:
        """The opener's *protocol* - only for UDP: TCP is every opener's own."""
        return {"protocol": self.protocol} if self.protocol != "tcp" else {}

    def _tell(self) -> None:
        if self._on_change is None:
            return
        with self._lock:
            kept = {"v4": self._m4.to_dict() if self._m4 else None,
                    "v6": self._m6.to_dict() if self._m6 else None}
            port = self._m4.external if self._m4 and not self._why4 else 0
        try:
            self._on_change(kept, port)
        except Exception as e:  # noqa: BLE001 - the keeper goes on
            log.info("router: its state not kept (%s)", type(e).__name__)

    def _step4(self) -> float:
        m = self._m4
        if m is not None and m.internal != self.internal:
            self._close(m)              # a run before forwarded another port
            with self._lock:
                self._m4 = m = None
        try:
            if m is not None and m.internal == self.internal and not self._why4:
                got = self._renew(m)
            else:
                got = self._open_moving(m.nonce if m is not None and m.way == "pcp" else "")
                log.info("router: %s port %s forwarded by %s", self.protocol.upper(),
                         got.external, got.way)
            with self._lock:
                self._m4, self._why4 = got, ""
            return renew_in(got)
        except PortMapError as e:
            with self._lock:
                first = self._why4 != e.why
                self._why4 = e.why
            if first:
                log.info("router: %s port %d not forwarded (%s)", self.protocol.upper(),
                         self.internal, e)
            return float(RENEW_LEAST)

    def _open_moving(self, nonce: str) -> Mapping:
        """The outer port asked opened - or, with *move*, where the router
        says it is another device's, the next ones in turn (the one a move
        got before first). Raises the router's miss, TAKEN when every one
        was taken."""
        tries = [self.external]
        if self._move:
            moved = self._moved_to
            ahead = [p for p in range(self.external + 1, self.external + 1 + self._move)
                     if p <= 65535 and p != moved]
            tries = ([moved] if moved else []) + [self.external] + ahead
        taken: PortMapError | None = None
        for port in tries:
            if self._stop.is_set():
                break
            try:
                got = self._open4(self.internal, port, nonce=nonce, **self._udp())
            except PortMapError as e:
                if e.why != TAKEN or not self._move:
                    raise
                taken = taken or e
                continue
            moved_to = got.external if port != self.external else 0
            if moved_to and moved_to != self._moved_to:
                log.info("router: %s port %d is another device's - %d forwarded instead",
                         self.protocol.upper(), self.external, moved_to)
            with self._lock:
                self._moved_to = moved_to
            return got
        raise taken or PortMapError(TAKEN)

    def _step6(self) -> float:
        addresses = self._v6() if self._v6 is not None else []
        if not addresses:
            with self._lock:
                self._why6 = ""
            return float(RENEW_MOST)
        m = self._m6
        if m is not None and (m.internal != self.internal or m.client != addresses[0]):
            self._close(m)              # another port, or the address is another now
            with self._lock:
                self._m6 = m = None
        try:
            if m is not None and not self._why6:
                got = self._renew(m)
            else:
                got = self._open6(self.internal, addresses[0],
                                  nonce=m.nonce if m is not None and m.way == "pcp" else "",
                                  **self._udp())
                log.info("router: %s port %d let in over IPv6 by %s", self.protocol.upper(),
                         self.internal, got.way)
            with self._lock:
                self._m6, self._why6 = got, ""
            return renew_in(got)
        except PortMapError as e:
            with self._lock:
                first = self._why6 != e.why
                self._why6 = e.why
            if first:
                log.info("router: %s port %d not let in over IPv6 (%s)",
                         self.protocol.upper(), self.internal, e)
            return float(RENEW_LEAST)

    def _run(self) -> None:
        due4 = due6 = 0.0
        while not self._stop.is_set():
            now = time.monotonic()
            if now >= due4 or now >= due6:
                with self._lock:
                    self._busy = True
                if now >= due4:
                    due4 = time.monotonic() + self._step4()
                if now >= due6 and not self._stop.is_set():
                    due6 = time.monotonic() + self._step6()
                with self._lock:
                    self._busy = False
                self._tell()
            self._stop.wait(max(0.5, min(due4, due6) - time.monotonic()))
        for m in (self._m4, self._m6):
            if m is not None:
                self._close(m)
        with self._lock:
            self._m4 = self._m6 = None
            self._why4 = self._why6 = ""
        self._tell()
