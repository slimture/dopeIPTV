"""Wake the paired home server (Wake-on-LAN), no Qt.

A server at home that sleeps answers nothing; its network card still
listens for a *magic packet* - six bytes of 0xFF, then its own hardware
address sixteen times - and wakes the computer. This module learns that
address and sends that packet, at home alone:

**Learnt at home.** Right after a request reached the paired server at
home over its pinned key (core/server_link.home_peer: the address that
connection landed on, within a minute), this computer's own neighbour
table is read for that address (``neighbour_mac``): Linux's
``/proc/net/arp``, macOS's ``arp -n <address>``, Windows' ``arp -a
<address>`` (System32's, ``player_exec.system_program``) - an argument
list, never a shell, the output read no further than ``OUTPUT_MAX`` and
each line parsed strictly (``parse_proc_arp``, ``parse_arp_bsd``,
``parse_arp_windows``: one complete entry of six hex bytes for that
address, never all zeros, broadcast or multicast - ``parse_mac``). Only
an address on one of this computer's own home networks counts
(``home_networks``: a network card of its own, not a tunnel's or a virtual
machine's, a home range - home_net.trusted); a server reached over a VPN
or from away teaches nothing. Asked at most every ``LOOK_EVERY_S`` once
found, ``MISS_EVERY_S`` while not (``learn``).

**Kept with the pairing** (``keep``, ``read``: core/server_link.K_WAKE,
its id, address and hardware address) in the settings file only - never
synced (core/sync.py's SETTINGS_DENY), never in a backup (core/backup.py's
``_LEFT_OUT``), forgotten with the pairing (server_link.forget). The
hardware address is never logged.

**Sent at home alone** (``send``): by UDP to port 9 on the broadcast
address of each of this computer's own home networks the server's address
is on, and to 255.255.255.255 from the same card (``targets``) - every
one a home address (dest_guard.ip_kind) that offline mode lets through
(offline.host_refusal); none when this computer is not on that network
now (``NOT_HOME``). The home network is told from another with the same
addresses (a friend's, a hotel's) by its router: the card of the gateway
this computer's routes name on the server's network, learnt beside the
server's (``gateway``: Linux's ``/proc/net/route``, macOS's ``netstat -rn
-f inet``, Windows' System32 ``route print -4``; ``parse_proc_route``,
``parse_netstat_bsd``, ``parse_route_windows``) - another router's card
there now is another network, and nothing is sent (``NOT_HOME``); no router
found now, the packet goes as before. Then the server is asked whether it answers (``answers``:
``/api/v1/info`` on its home address over its pinned key, no token), every
``LOOK_S`` for ``WAIT_S`` at most, until it does or the wait is stopped
(``wait_awake``).
"""
from __future__ import annotations

import ipaddress
import json
import re
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from . import dest_guard, home_net, offline, safe_json
from .log import log

#: The UDP port a magic packet goes to (the discard port: nothing listens).
PORT = 9
#: Every network's own broadcast, beside the network's directed one.
LIMITED = "255.255.255.255"
#: How many copies of the packet go to each address: UDP may drop one.
SENDS = 3
#: How long after the wake-up call the server is waited for, and how often
#: it is asked meanwhile.
WAIT_S = 120.0
LOOK_S = 5.0
#: How long one ask may take (it connects within server_link.CONNECT_TIMEOUT).
ASK_TIMEOUT = 5.0
#: How often the neighbour table is read for a server once its card is
#: known, and while it is not.
LOOK_EVERY_S = 600.0
MISS_EVERY_S = 60.0
#: The most of a neighbour table or a program's output read, and of a line.
TABLE_MAX = 256 * 1024
OUTPUT_MAX = 64 * 1024
LINE_MAX = 512
LINES_MAX = 4096
#: How long arp may run.
RUN_TIMEOUT_S = 4.0
#: The most a kept record may be.
RECORD_MAX = 256
#: Where each system keeps what is asked of it.
ARP_TABLE = "/proc/net/arp"
ROUTE_TABLE = "/proc/net/route"
MAC_ARP = "/usr/sbin/arp"
MAC_NETSTAT = "/usr/sbin/netstat"
#: What ``send`` says: sent, not on the server's home network now, or
#: nothing could be sent.
SENT, NOT_HOME, NOT_SENT = "sent", "not_home", "not_sent"

_HEX2 = re.compile(r"[0-9A-Fa-f]{2}")
_HEX12 = re.compile(r"[0-9A-Fa-f]{1,2}")
_FLAGS = re.compile(r"0x[0-9A-Fa-f]{1,8}")
_HEX8 = re.compile(r"[0-9A-Fa-f]{8}")
_HEX4 = re.compile(r"[0-9A-Fa-f]{4}")
_BSD_LINE = re.compile(r"\S{1,255} \(([0-9.]{7,15})\) at ([0-9A-Fa-f:]{11,17}) on (\S{1,64})")


@dataclass(frozen=True)
class Wake:
    """What wakes a paired server: its id (the pairing's), the address it
    was at at home, its network card's hardware address and - where it was
    found - the card of that network's router (*gate*), which tells the
    home network from another with the same addresses."""

    sid: str
    ip: str
    mac: bytes
    gate: bytes | None = None

    def __repr__(self) -> str:      # the hardware address kept out of what is printed
        return f"Wake(sid={self.sid!r})"


def usable(mac: Any) -> bool:
    """Whether *mac* is one network card's address: six bytes, not all
    zeros, not broadcast, not a multicast group's."""
    return (isinstance(mac, bytes) and len(mac) == 6 and mac != bytes(6)
            and mac != b"\xff" * 6 and not mac[0] & 1)


def parse_mac(text: Any, short: bool = False) -> bytes | None:
    """Six hex bytes as "aa:bb:cc:dd:ee:ff" or "aa-bb-cc-dd-ee-ff" - one
    separator throughout; with *short* a byte may be one digit (macOS's
    "0:11:2:33:44:55") - when ``usable``, else None."""
    if not isinstance(text, str) or len(text) > 17:
        return None
    t = text.strip()
    sep = ":" if ":" in t else "-"
    parts = t.split(sep)
    if len(parts) != 6:
        return None
    part = _HEX12 if short else _HEX2
    if not all(part.fullmatch(p) for p in parts):
        return None
    mac = bytes(int(p, 16) for p in parts)
    return mac if usable(mac) else None


def mac_text(mac: bytes) -> str:
    return ":".join(f"{b:02x}" for b in mac)


def _ipv4(text: Any) -> ipaddress.IPv4Address | None:
    """*text* as one home IPv4 address (no group, no broadcast), else None."""
    if not isinstance(text, str) or not 7 <= len(text) <= 15:
        return None
    try:
        ip = ipaddress.IPv4Address(text)
    except ValueError:
        return None
    if ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return None
    return ip if dest_guard.ip_kind(str(ip)) == dest_guard.HOME else None


def _lines(text: str) -> Iterable[str]:
    for n, line in enumerate(text.splitlines()):
        if n >= LINES_MAX:
            return
        if len(line) <= LINE_MAX:
            yield line


def _one(found: set[bytes]) -> bytes | None:
    """The one card an address is at - two cards for one address say nothing."""
    return next(iter(found)) if len(found) == 1 else None


def parse_proc_arp(text: Any, ip: str) -> bytes | None:
    """Linux's ``/proc/net/arp``: the hardware address of *ip*'s complete
    Ethernet entry (ATF_COM), not on a tunnel or a virtual machine's bridge."""
    if not isinstance(text, str) or _ipv4(ip) is None:
        return None
    found: set[bytes] = set()
    for line in _lines(text):
        fields = line.split()
        if len(fields) != 6 or fields[0] != ip or fields[1] != "0x1":
            continue
        if not _FLAGS.fullmatch(fields[2]) or not int(fields[2], 16) & 0x2:
            continue
        if home_net.is_virtual(fields[5], platform="linux"):
            continue
        mac = parse_mac(fields[3])
        if mac is not None:
            found.add(mac)
    return _one(found)


def parse_arp_bsd(text: Any, ip: str) -> bytes | None:
    """macOS's ``arp -n <ip>``: "? (192.168.1.20) at 0:11:22:33:44:55 on
    en0 ifscope [ethernet]"; "(incomplete)" and "no entry" are none."""
    if not isinstance(text, str) or _ipv4(ip) is None:
        return None
    found: set[bytes] = set()
    for line in _lines(text):
        m = _BSD_LINE.match(line)
        if m is None or m.group(1) != ip:
            continue
        if home_net.is_virtual(m.group(3), platform="darwin"):
            continue
        mac = parse_mac(m.group(2), short=True)
        if mac is not None:
            found.add(mac)
    return _one(found)


def parse_arp_windows(text: Any, ip: str) -> bytes | None:
    """Windows' ``arp -a <ip>``: "  192.168.1.20   00-11-22-33-44-55   dynamic"
    under its interface's line (the type's word is the system's language)."""
    if not isinstance(text, str) or _ipv4(ip) is None:
        return None
    found: set[bytes] = set()
    for line in _lines(text):
        fields = line.split()
        if len(fields) != 3 or fields[0] != ip:
            continue
        mac = parse_mac(fields[1])
        if mac is not None:
            found.add(mac)
    return _one(found)


def _read_table(path: str = ARP_TABLE) -> str:
    """A table of the system's, read no further than TABLE_MAX - a line cut
    there left out; "" when it cannot be read."""
    try:
        with open(path, "rb") as fh:
            raw = fh.read(TABLE_MAX + 1)
    except OSError:
        return ""
    if len(raw) > TABLE_MAX:
        raw = raw[:TABLE_MAX].rpartition(b"\n")[0]
    return raw.decode("latin-1")


def _run(argv: list[str]) -> str:
    """A system program's output, no further than OUTPUT_MAX and within
    RUN_TIMEOUT_S; "" when it is not there, fails or says more."""
    from . import player_exec, xdg
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env=xdg.system_env(),
                                creationflags=player_exec.NO_WINDOW)
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""
    timer = threading.Timer(RUN_TIMEOUT_S, proc.kill)
    timer.daemon = True
    timer.start()
    out = b""
    try:
        if proc.stdout is not None:
            out = proc.stdout.read(OUTPUT_MAX + 1)
    except (OSError, ValueError):
        out = b""
    finally:
        timer.cancel()
        if len(out) > OUTPUT_MAX:
            proc.kill()
        try:
            if proc.stdout is not None:
                proc.stdout.close()
            proc.wait(timeout=RUN_TIMEOUT_S)
        except (OSError, subprocess.SubprocessError):
            proc.kill()
    return "" if len(out) > OUTPUT_MAX else out.decode("latin-1")


def neighbour_mac(ip: str, platform: str | None = None) -> bytes | None:
    """The hardware address this computer's neighbour table holds for the
    home address *ip*, or None. Never raises."""
    addr = _ipv4(ip)
    if addr is None:
        return None
    text = str(addr)
    plat = sys.platform if platform is None else platform
    try:
        if plat.startswith("linux"):
            return parse_proc_arp(_read_table(), text)
        if plat == "darwin":
            return parse_arp_bsd(_run([MAC_ARP, "-n", text]), text)
        if plat == "win32":
            from .player_exec import system_program
            return parse_arp_windows(_run([system_program("arp.exe"), "-a", text]), text)
    except Exception as e:  # noqa: BLE001 - nothing learnt, nothing more
        log.debug("home server: the neighbour table not read (%s)", type(e).__name__)
    return None


def _route_ip(text: str) -> str:
    """A dotted IPv4 address as the tables print it, else ""."""
    if not 7 <= len(text) <= 15:
        return ""
    try:
        return str(ipaddress.IPv4Address(text))
    except ValueError:
        return ""


def parse_proc_route(text: Any) -> list[str]:
    """Linux's ``/proc/net/route``: the gateways of the routes that are up
    and go through one (RTF_UP | RTF_GATEWAY), the default route's first,
    none on a tunnel or a virtual machine's bridge. Its addresses are hex in
    the order the kernel keeps them (little-endian)."""
    if not isinstance(text, str):
        return []
    first: list[str] = []
    rest: list[str] = []
    for line in _lines(text):
        fields = line.split()
        if len(fields) != 11 or not all(_HEX8.fullmatch(f) for f in (fields[1], fields[2], fields[7])):
            continue
        if not _HEX4.fullmatch(fields[3]) or int(fields[3], 16) & 0x3 != 0x3:
            continue
        if home_net.is_virtual(fields[0], platform="linux"):
            continue
        gw = str(ipaddress.IPv4Address(bytes.fromhex(fields[2])[::-1]))
        out = first if fields[1] == "00000000" and fields[7] == "00000000" else rest
        if gw != "0.0.0.0" and gw not in out:
            out.append(gw)
    return first + [g for g in rest if g not in first]


def parse_netstat_bsd(text: Any) -> list[str]:
    """macOS's ``netstat -rn -f inet``: "default  192.168.1.1  UGScg  en0" -
    the gateways of the routes through one (the G flag), the default
    route's first, none on a tunnel or a virtual machine's bridge."""
    if not isinstance(text, str):
        return []
    first: list[str] = []
    rest: list[str] = []
    for line in _lines(text):
        fields = line.split()
        if len(fields) < 4 or "G" not in fields[2] or len(fields[2]) > 16:
            continue
        gw = _route_ip(fields[1])
        if not gw or home_net.is_virtual(fields[3], platform="darwin"):
            continue
        out = first if fields[0] == "default" else rest
        if gw not in out:
            out.append(gw)
    return first + [g for g in rest if g not in first]


def parse_route_windows(text: Any) -> list[str]:
    """Windows' ``route print -4``: "0.0.0.0  0.0.0.0  192.168.1.1
    192.168.1.10  25" - the gateways of the active routes (five columns, the
    last the metric; On-link is none), the default route's first."""
    if not isinstance(text, str):
        return []
    first: list[str] = []
    rest: list[str] = []
    for line in _lines(text):
        fields = line.split()
        if len(fields) != 5 or not fields[4].isdigit() or len(fields[4]) > 6:
            continue
        dest, mask, gw = _route_ip(fields[0]), _route_ip(fields[1]), _route_ip(fields[2])
        if not (dest and mask and gw and _route_ip(fields[3])) or gw == "0.0.0.0":
            continue
        out = first if dest == "0.0.0.0" and mask == "0.0.0.0" else rest
        if gw not in out:
            out.append(gw)
    return first + [g for g in rest if g not in first]


def gateway(ip: Any, addresses: Iterable[Any] | None = None,
            platform: str | None = None) -> str | None:
    """The router this computer's routes name on the home network *ip* is
    on (``home_networks``): the default route's when it is there, else any
    route's through one there - a VPN's default route aside. None when none
    is found. Never raises."""
    nets = [i.network for i in home_networks(ip, addresses)]
    if not nets:
        return None
    plat = sys.platform if platform is None else platform
    found: list[str] = []
    try:
        if plat.startswith("linux"):
            found = parse_proc_route(_read_table(ROUTE_TABLE))
        elif plat == "darwin":
            found = parse_netstat_bsd(_run([MAC_NETSTAT, "-rn", "-f", "inet"]))
        elif plat == "win32":
            from .player_exec import system_program
            found = parse_route_windows(_run([system_program("route.exe"), "print", "-4"]))
    except Exception as e:  # noqa: BLE001 - no router known: none
        log.debug("home server: the routes not read (%s)", type(e).__name__)
        return None
    for gw in found:
        addr = _ipv4(gw)
        if addr is not None and str(addr) != ip and any(addr in n for n in nets):
            return str(addr)
    return None


def router_card(ip: str, addresses: Iterable[Any] | None = None) -> bytes | None:
    """The card of the router on the home network *ip* is on, now; None
    when it is not found. Never raises."""
    gw = gateway(ip, addresses)
    if not gw:
        return None
    mac = neighbour_mac(gw)
    return mac if mac is not None and usable(mac) else None


def home_networks(ip: Any, addresses: Iterable[Any] | None = None) -> list[Any]:
    """This computer's own IPv4 addresses (with their networks) on a home
    network that *ip* is on - a card of its own, no tunnel's or virtual
    machine's, a home range (home_net.trusted), *ip* neither the network's
    own address, its broadcast nor this computer's. *addresses*: the tests'
    (home_net.OwnAddress), else this computer's own."""
    addr = _ipv4(ip) if isinstance(ip, str) else None
    if addr is None:
        return []
    out: list[Any] = []
    try:
        own = list(home_net.own_addresses() if addresses is None else addresses)
    except Exception:  # noqa: BLE001 - none known: none at home
        return []
    for a in own:
        iface = getattr(a, "address", None)
        if not isinstance(iface, ipaddress.IPv4Interface) or home_net.is_virtual(a.name):
            continue
        net = iface.network
        if not home_net.trusted(net) or net.prefixlen > 30 or addr not in net:
            continue
        if addr in (net.network_address, net.broadcast_address) or addr == iface.ip:
            continue
        if iface not in out:
            out.append(iface)
    return out


# -- learnt, kept ---------------------------------------------------------------------------

#: When the neighbour table was last read per server, and how long that stands.
_LOOKED: dict[str, tuple[float, float]] = {}
_LOOK_LOCK = threading.Lock()


def learn(paired: Any, look: Callable[[str], bytes | None] | None = None,
          addresses: Iterable[Any] | None = None,
          clock: Callable[[], float] = time.monotonic) -> Wake | None:
    """What wakes *paired*, read off this computer's neighbour table right
    after a request reached it at home (server_link.home_peer), or None -
    from away, over a VPN, asked too lately or too often, not found. Never
    raises; on a worker."""
    try:
        from . import server_link
        if paired is None:
            return None
        ip = server_link.home_peer(paired)
        if not ip or not home_networks(ip, addresses):
            return None
        now = clock()
        with _LOOK_LOCK:
            last = _LOOKED.get(paired.sid)
            if last is not None and now - last[0] < last[1]:
                return None
            _LOOKED[paired.sid] = (now, MISS_EVERY_S)
        seen = look or neighbour_mac
        mac = seen(ip)
        if mac is None or not usable(mac):
            return None
        with _LOOK_LOCK:
            _LOOKED[paired.sid] = (now, LOOK_EVERY_S)
        gate: bytes | None = None
        gw = gateway(ip, addresses)
        if gw:
            card = seen(gw)
            gate = card if card is not None and usable(card) and card != mac else None
        return Wake(paired.sid, ip, mac, gate)
    except Exception as e:  # noqa: BLE001 - nothing learnt this time
        log.debug("home server: its network card not learnt (%s)", type(e).__name__)
        return None


def forget_looks() -> None:
    """The times the table was read forgotten (a pairing forgotten; the tests)."""
    with _LOOK_LOCK:
        _LOOKED.clear()


def stored(wake: Wake) -> str:
    kept = {"id": wake.sid, "ip": wake.ip, "mac": mac_text(wake.mac)}
    if wake.gate is not None:
        kept["gate"] = mac_text(wake.gate)
    return json.dumps(kept, separators=(",", ":"))


def read(settings: Any, paired: Any) -> Wake | None:
    """What wakes *paired*, as the settings keep it - only its own (the
    same server id), every field checked; None else. Never raises."""
    from .server_link import K_WAKE
    try:
        raw = settings.value(K_WAKE, "")
    except Exception:  # noqa: BLE001 - settings that cannot be read: none
        return None
    if paired is None or not isinstance(raw, str) or not 0 < len(raw) <= RECORD_MAX:
        return None
    try:
        d = safe_json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        return None
    if not isinstance(d, dict) or d.get("id") != getattr(paired, "sid", None):
        return None
    ip, mac = _ipv4(d.get("ip")), parse_mac(d.get("mac"))
    if ip is None or mac is None:
        return None
    gate = parse_mac(d.get("gate")) if "gate" in d else None
    return Wake(str(d["id"]), str(ip), mac, gate if gate != mac else None)


def keep(settings: Any, wake: Wake) -> bool:
    """*wake* kept with the pairing - written only when it changed. Whether
    it was. On the window's thread."""
    from .server_link import K_WAKE
    text = stored(wake)
    if settings.value(K_WAKE, "") == text:
        return False
    settings.setValue(K_WAKE, text)
    log.info("home server: this computer can wake it now")
    return True


# -- sent ------------------------------------------------------------------------------------

def packet(mac: bytes) -> bytes:
    """The magic packet: six bytes of 0xFF, then *mac* sixteen times."""
    if not usable(mac):
        raise ValueError("not a network card's address")
    return b"\xff" * 6 + mac * 16


def targets(wake: Wake | None, addresses: Iterable[Any] | None = None) -> list[tuple[str, str]]:
    """(this computer's own address, where to) for each home network the
    server's address is on: its broadcast and 255.255.255.255 - each a home
    address offline mode lets through. [] when this computer is on none of
    them now."""
    if wake is None:
        return []
    out: list[tuple[str, str]] = []
    for iface in home_networks(wake.ip, addresses):
        src = str(iface.ip)
        for dest in (str(iface.network.broadcast_address), LIMITED):
            if dest_guard.ip_kind(dest) != dest_guard.HOME or offline.host_refusal(dest):
                continue
            if (src, dest) not in out:
                out.append((src, dest))
    return out


def send(wake: Wake | None, addresses: Iterable[Any] | None = None,
         make: Callable[..., Any] = socket.socket,
         router: Callable[[], bytes | None] | None = None) -> str:
    """The wake-up call: the magic packet SENDS times to each of ``targets``,
    from this computer's own address on that network. SENT, NOT_HOME (not on
    the server's home network now - another router there than the home's
    too: *router*, the tests', else ``router_card``) or NOT_SENT. Never
    raises."""
    if wake is None or not usable(wake.mac):
        return NOT_SENT
    pairs = targets(wake, addresses)
    if not pairs:
        log.info("home server: not woken - this computer is not on its home network now")
        return NOT_HOME
    if wake.gate is not None:
        try:
            now = router() if router is not None else router_card(wake.ip, addresses)
        except Exception:  # noqa: BLE001 - not known now: as before
            now = None
        if now is not None and now != wake.gate:
            log.info("home server: not woken - this network's router is not the home's")
            return NOT_HOME
    data = packet(wake.mac)
    by_source: dict[str, list[str]] = {}
    for src, dest in pairs:
        by_source.setdefault(src, []).append(dest)
    sent = 0
    for src, dests in by_source.items():
        try:
            with make(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                s.bind((src, 0))
                for _n in range(SENDS):
                    for dest in dests:
                        try:
                            s.sendto(data, (dest, PORT))
                            sent += 1
                        except OSError as e:
                            log.debug("home server: a wake-up packet not sent (%s)", e)
        except OSError as e:
            log.debug("home server: no socket for the wake-up call (%s)", e)
    log.info("home server: wake-up call %s (%d packets on %d network(s))",
             "sent" if sent else "not sent", sent, len(by_source))
    return SENT if sent else NOT_SENT


def answers(paired: Any, wake: Wake | None) -> bool:
    """Whether the server answers at home now: ``/api/v1/info`` over its
    pinned key on the address it was at (and the pairing's own address), its
    own id in the answer. No token sent. Never raises."""
    from . import server_link as sl
    hosts = [h for h in dict.fromkeys(((wake.ip if wake else ""), str(paired.host or "")))
             if h]
    for host in hosts:
        try:
            status, answer, _seen = sl.call(host, paired.port, paired.pin, "GET",
                                            "/api/v1/info", timeout=ASK_TIMEOUT,
                                            connect_timeout=sl.CONNECT_TIMEOUT)
            if status == 200 and sl.read_info(answer)[0] == paired.sid:
                return True
        except sl.LinkError:
            continue
        except Exception as e:  # noqa: BLE001 - not answered this time
            log.debug("home server: asked whether it is awake (%s)", type(e).__name__)
    return False


def wait_awake(paired: Any, wake: Wake | None, stop: threading.Event,
               until: float = WAIT_S, every: float = LOOK_S,
               ask: Callable[[], bool] | None = None,
               clock: Callable[[], float] = time.monotonic) -> bool:
    """The server asked every *every* seconds for *until* at most whether it
    answers (``answers``): True once it does, False when it did not or *stop*
    was set. On a thread of its own."""
    asking = ask or (lambda: answers(paired, wake))
    end = clock() + max(0.0, until)
    while not stop.is_set():
        if asking():
            return True
        left = end - clock()
        if left <= 0 or stop.is_set():
            return False
        stop.wait(min(every, left))
    return False

