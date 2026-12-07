"""The home server found by name on the home network: DNS-SD over multicast
DNS (RFC 6762, RFC 6763) for ``_dopeiptv._tcp.local`` alone -
docs/design/server-api.md, section 7.6 and decision 12. No Qt, no new
dependency: a small responder of the app's own beside providers/mdns.py's
reader.

The Apple apps browse Bonjour with the local network permission alone (a
broadcast needs an entitlement Apple grants on request), so while the API
runs the server answers mDNS questions for its own service and nothing
else. What it says, for server id ``3f9c0b5e…`` and the API on 3676::

    _dopeiptv._tcp.local.                   PTR   dopeIPTV 3f9c0b5e._dopeiptv._tcp.local.
    dopeIPTV 3f9c0b5e._dopeiptv._tcp.local. SRV   0 0 3676 dopeiptv-3f9c0b5e.local.
    dopeIPTV 3f9c0b5e._dopeiptv._tcp.local. TXT   "id=3f9c0b5e…" "api=3676"
    dopeiptv-3f9c0b5e.local.                A     its home IPv4 addresses
    dopeiptv-3f9c0b5e.local.                AAAA  its unique local and link-local IPv6 ones

- **Names of its own**, made from the server id's first eight digits
  (``instance``, ``host``): never the computer's name - a device without a
  token learns only "dopeIPTV" and the id, as from the UDP answer
  (core/server_find.py) and ``info``. The TXT record holds ``id`` and
  ``api`` and nothing else. Nothing in any of it is trusted: pairing proves
  the server (core/server_pair.py).
- **Only its own questions** (``plan``): PTR (or ANY) for the service, SRV
  and TXT for its instance, A and AAAA for its host - class IN or ANY;
  every other question, the service enumeration
  (``_services._dns-sd._udp``) among them, is left to the computer's own
  responder (avahi, Bonjour).
- **Only from the home network** (*allowed*: providers/mdns.at_home - a
  private, link-local or unique local sender, never a public one or
  loopback), and paced: RATE answers a second per sender, TOTAL_RATE for
  every sender together (core/home_gate.RateLimiter); a record set is
  multicast on an interface at most once a second (RFC 6762, 6), a
  question that asks for a unicast answer (the QU bit) answered to its
  sender's port 5353, one from another port (a "legacy" resolver, 6.7)
  answered to that port with its id and question, TTLs of ten seconds and
  no cache-flush bit.
- **Outside data**: a packet is read no further than its header and its
  questions (``read_query``: at most PACKET_MAX bytes, QUESTIONS_MAX
  questions, a name of at most NAME_MAX octets, a compression pointer only
  backwards and at most JUMPS_MAX of them) - never its answers: no
  known-answer suppression, an answer at most once a second instead; at
  most ADDRESSES_MAX addresses of each family in an answer.
- **Bound beside avahi and Bonjour** on UDP 5353 (SO_REUSEADDR, and
  SO_REUSEPORT where the system has it - what macOS's mDNSResponder asks
  of a second socket), the groups 224.0.0.251 and ff02::fb joined on this
  computer's own home interfaces (core/home_net.own_addresses: a tunnel's
  never), read again every ADDRESSES_S. A port that cannot be shared is
  said in the log and the server goes on: the UDP search and a typed
  address still find it.
- **Announced** as it starts (twice, a second apart: RFC 6762, 8.3) and
  **said goodbye to** as it stops (every record with a TTL of 0, 10.1).
  No probing for its names first: a name made from 32 random bits of the
  server id is its own; two servers with one id (a copied settings folder)
  are the person's to tell apart by their key.

Started by services/server_api.start_announcer with the API, beside the UDP
answer - off with ``--no-discovery`` and with the API.
"""
from __future__ import annotations

import ipaddress
import select
import socket
import struct
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from ..core import home_gate, home_net
from ..core.log import log
from ..providers import mdns

PORT = 5353
GROUP4 = "224.0.0.251"
GROUP6 = "ff02::fb"
SERVICE = ("_dopeiptv", "_tcp", "local")
T_A, T_PTR, T_TXT, T_AAAA, T_SRV, T_ANY = 1, 12, 16, 28, 33, 255
CLASS_IN, CLASS_ANY = 1, 255
#: The top bit of a question's class asks for a unicast answer (QU); of a
#: record's, it says the record is this responder's alone (cache-flush).
TOP_BIT = 0x8000
#: TTLs: a host's address records and SRV, the rest (RFC 6762, 10); a
#: legacy resolver's at most (6.7).
TTL_HOST = 120
TTL_OTHER = 4500
TTL_LEGACY = 10
#: What a packet may be, and what of it is read.
PACKET_MAX = 9000
QUESTIONS_MAX = 16
NAME_MAX = 255
JUMPS_MAX = 16
#: Addresses of each family in an answer.
ADDRESSES_MAX = 8
#: A legacy resolver reads 512 bytes: the additional records go first.
LEGACY_MAX = 512
#: Answers per sender a second (and at once), and for every sender together.
RATE, BURST = 4.0, 8.0
TOTAL_RATE, TOTAL_BURST = 20.0, 40.0
#: A record set multicast on an interface at most this often.
MULTICAST_GAP_S = 1.0
#: This computer's own addresses read again (and the groups joined on a new
#: interface) this often.
ADDRESSES_S = 30.0
#: The announcement is sent again this long after the first (RFC 6762, 8.3).
ANNOUNCE_AGAIN_S = 1.0

Address = ipaddress.IPv4Address | ipaddress.IPv6Address
#: What an answer may hold.
KINDS = ("ptr", "srv", "txt", "a", "aaaa")


class _Bad(Exception):
    """A packet that does not read as far as it needs to."""


# -- the names ------------------------------------------------------------------------------

@dataclass(frozen=True)
class Names:
    """The service's, the instance's and the host's names for server *sid*."""
    sid: str

    @property
    def short(self) -> str:
        return self.sid[:8]

    @property
    def service(self) -> tuple[str, ...]:
        return SERVICE

    @property
    def instance(self) -> tuple[str, ...]:
        return (f"dopeIPTV {self.short}",) + SERVICE

    @property
    def host(self) -> tuple[str, ...]:
        return (f"dopeiptv-{self.short}", "local")


def _key(name: Iterable[str]) -> tuple[bytes, ...]:
    return tuple(p.encode("utf-8").lower() for p in name)


# -- what a question is ---------------------------------------------------------------------

@dataclass(frozen=True)
class Question:
    #: Its labels, ASCII letters in lower case.
    name: tuple[bytes, ...]
    qtype: int
    qclass: int
    #: Whether it asks for a unicast answer (the QU bit).
    unicast: bool


@dataclass(frozen=True)
class Query:
    ident: int
    questions: tuple[Question, ...]


def _read_name(data: bytes, at: int) -> tuple[tuple[bytes, ...], int]:
    """The name at *at* and where the packet goes on after it. A compression
    pointer only to before where this name (or the last one jumped to)
    began, at most JUMPS_MAX of them, the whole at most NAME_MAX octets."""
    labels: list[bytes] = []
    size = 1                            # the root's own octet
    jumps = 0
    end = -1
    lowest = at
    pos = at
    while True:
        if pos >= len(data):
            raise _Bad("a name past the end")
        n = data[pos]
        if n == 0:
            pos += 1
            break
        if n & 0xC0 == 0xC0:
            if pos + 1 >= len(data):
                raise _Bad("a pointer past the end")
            target = ((n & 0x3F) << 8) | data[pos + 1]
            if end < 0:
                end = pos + 2
            if not 12 <= target < lowest:
                raise _Bad("a pointer that does not go back")
            jumps += 1
            if jumps > JUMPS_MAX:
                raise _Bad("too many pointers")
            lowest = pos = target
            continue
        if n & 0xC0:
            raise _Bad("an unknown label type")
        label = data[pos + 1:pos + 1 + n]
        if len(label) != n:
            raise _Bad("a label past the end")
        size += 1 + n
        if size > NAME_MAX:
            raise _Bad("a name longer than a name is")
        labels.append(label.lower())
        pos += 1 + n
    return tuple(labels), (end if end >= 0 else pos)


def read_query(data: Any) -> Query | None:
    """A packet as a query: its id and its questions (at most QUESTIONS_MAX
    of them) - nothing past them is read. None for anything else: a
    response, another opcode, a non-zero RCODE, a packet larger than
    PACKET_MAX or one that does not read. Never raises."""
    if not isinstance(data, (bytes, bytearray)) or not 12 <= len(data) <= PACKET_MAX:
        return None
    raw = bytes(data)
    ident, flags, qd = struct.unpack("!HHH", raw[:6])
    if flags & 0x8000 or flags & 0x7800 or flags & 0x000F:
        return None                     # a response, another opcode or an RCODE: ignored
    out: list[Question] = []
    at = 12
    try:
        for _ in range(min(qd, QUESTIONS_MAX)):
            name, at = _read_name(raw, at)
            if at + 4 > len(raw):
                raise _Bad("a question past the end")
            qtype, qclass = struct.unpack("!HH", raw[at:at + 4])
            at += 4
            out.append(Question(name, qtype, qclass & ~TOP_BIT, bool(qclass & TOP_BIT)))
    except _Bad:
        return None
    return Query(ident, tuple(out)) if out else None


# -- what is answered -------------------------------------------------------------------------

@dataclass(frozen=True)
class Plan:
    """What a query asks of this server: the records for the answer section
    and the additional one, the questions it asked them with, and whether
    every one of those wants a unicast answer."""
    answers: tuple[str, ...]
    extra: tuple[str, ...]
    questions: tuple[Question, ...]
    unicast: bool


def plan(query: Query, names: Names) -> Plan | None:
    """What of *query* is this server's to answer; None for nothing."""
    service, instance, host = _key(names.service), _key(names.instance), _key(names.host)
    answers: list[str] = []
    asked: list[Question] = []
    for q in query.questions:
        if q.qclass not in (CLASS_IN, CLASS_ANY):
            continue
        got: tuple[str, ...] = ()
        if q.name == service and q.qtype in (T_PTR, T_ANY):
            got = ("ptr",)
        elif q.name == instance:
            got = {T_SRV: ("srv",), T_TXT: ("txt",), T_ANY: ("srv", "txt")}.get(q.qtype, ())
        elif q.name == host:
            got = {T_A: ("a",), T_AAAA: ("aaaa",), T_ANY: ("a", "aaaa")}.get(q.qtype, ())
        if got:
            asked.append(q)
            answers += [k for k in got if k not in answers]
    if not answers:
        return None
    # What goes with them (RFC 6763, 12): the instance's SRV, TXT and
    # addresses with its PTR, the addresses with its SRV, the other family
    # with an address.
    extra: list[str] = []
    for k in answers:
        more = {"ptr": ("srv", "txt", "a", "aaaa"), "srv": ("a", "aaaa"), "a": ("aaaa",),
                "aaaa": ("a",)}.get(k, ())
        extra += [m for m in more if m not in answers and m not in extra]
    return Plan(tuple(a for a in KINDS if a in answers), tuple(e for e in KINDS if e in extra),
                tuple(asked), all(q.unicast for q in asked))


@dataclass(frozen=True)
class Records:
    """The server's records: its names, its API's port, its addresses."""
    names: Names
    port: int
    v4: tuple[str, ...] = ()
    v6: tuple[str, ...] = ()


def _txt(records: Records) -> bytes:
    out = b""
    for item in (f"id={records.names.sid}", f"api={records.port}"):
        raw = item.encode("ascii")
        out += bytes([len(raw)]) + raw
    return out


def _record(name: tuple[str, ...], rtype: int, ttl: int, flush: bool, rdata: bytes) -> bytes:
    cls = CLASS_IN | (TOP_BIT if flush else 0)
    return mdns.encode_name(name) + struct.pack("!HHIH", rtype, cls, ttl, len(rdata)) + rdata


def _records_of(kind: str, records: Records, ttl: int | None, legacy: bool) -> list[bytes]:
    """The records of *kind*, each as it goes in a packet. *ttl*: every
    record's (a goodbye's 0), else each its own; *legacy*: no cache-flush
    bit, at most TTL_LEGACY."""
    n = records.names

    def life(own: int) -> int:
        t = own if ttl is None else ttl
        return min(t, TTL_LEGACY) if legacy else t
    flush = not legacy
    if kind == "ptr":
        return [_record(n.service, T_PTR, life(TTL_OTHER), False, mdns.encode_name(n.instance))]
    if kind == "srv":
        rdata = struct.pack("!HHH", 0, 0, records.port) + mdns.encode_name(n.host)
        return [_record(n.instance, T_SRV, life(TTL_HOST), flush, rdata)]
    if kind == "txt":
        return [_record(n.instance, T_TXT, life(TTL_OTHER), flush, _txt(records))]
    if kind == "a":
        return [_record(n.host, T_A, life(TTL_HOST), flush, socket.inet_aton(a))
                for a in records.v4[:ADDRESSES_MAX]]
    if kind == "aaaa":
        return [_record(n.host, T_AAAA, life(TTL_HOST), flush,
                        socket.inet_pton(socket.AF_INET6, a))
                for a in records.v6[:ADDRESSES_MAX]]
    return []


def _question(q: Question) -> bytes:
    name = b"".join(bytes([len(p)]) + p for p in q.name) + b"\x00"
    return name + struct.pack("!HH", q.qtype, q.qclass)


def response(records: Records, answers: Iterable[str], extra: Iterable[str] = (),
             ttl: int | None = None, query: Query | None = None,
             asked: Iterable[Question] = ()) -> bytes | None:
    """A response packet: *answers* and *extra* as their records. With
    *query*, a legacy resolver's - its id and the questions *asked*
    repeated, at most LEGACY_MAX bytes (the additional records left out
    first). None when it would answer nothing."""
    legacy = query is not None
    ans = [r for k in answers for r in _records_of(k, records, ttl, legacy)]
    if not ans:
        return None
    more = [r for k in extra for r in _records_of(k, records, ttl, legacy)]
    qs = [_question(q) for q in asked] if legacy else []
    ident = query.ident if query is not None else 0

    def packet(add: list[bytes]) -> bytes:
        head = struct.pack("!HHHHHH", ident, 0x8400, len(qs), len(ans), 0, len(add))
        return head + b"".join(qs) + b"".join(ans) + b"".join(add)
    out = packet(more)
    if legacy and len(out) > LEGACY_MAX:
        out = packet([])
    return out


# -- this computer's addresses ----------------------------------------------------------------

def home_address(ip: Address) -> bool:
    """Whether *ip* is one to tell a device of the home: RFC 1918,
    link-local, IPv6's unique local and link-local (core/home_net.LAN_NETS)
    - never loopback, a public address or carrier NAT's."""
    return any(ip.version == net.version and ip in net for net in home_net.LAN_NETS)


def own_home(found: Iterable[home_net.OwnAddress], bind: str = "") -> list[home_net.OwnAddress]:
    """This computer's own home addresses (``home_address``), only *bind*
    when the API listens on one address alone."""
    want: Address | None = None
    if bind and bind not in ("0.0.0.0", "::"):
        try:
            want = ipaddress.ip_address(bind.split("%", 1)[0])
        except ValueError:
            return []
    return [a for a in found if home_address(a.address.ip)
            and (want is None or a.address.ip == want)]


def _ip(text: str) -> Address | None:
    try:
        return ipaddress.ip_address(str(text).split("%", 1)[0])
    except ValueError:
        return None


def _index(name: str) -> int:
    if not name:
        return 0
    try:
        return socket.if_nametoindex(name)
    except (OSError, ValueError, AttributeError):
        return 0


def addresses_for(own: list[home_net.OwnAddress], sender: str = "",
                  scope: int = 0) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(IPv4, IPv6) addresses to tell *sender* (asking from interface index
    *scope*, IPv6's): those on its network where there are any, else all of
    that family; a link-local IPv6 address only of the interface it asked
    on."""
    ip = _ip(sender) if sender else None
    v4 = [a for a in own if a.address.version == 4]
    near = [a for a in v4 if ip is not None and ip.version == 4 and ip in a.address.network]
    v6_all = [a for a in own if a.address.version == 6]
    ula = [a for a in v6_all if not a.address.ip.is_link_local]
    near6 = [a for a in ula if ip is not None and ip.version == 6 and ip in a.address.network]
    local = [a for a in v6_all if a.address.ip.is_link_local and scope and _index(a.name) == scope]
    four = tuple(dict.fromkeys(str(a.address.ip) for a in (near or v4)))
    six = tuple(dict.fromkeys(str(a.address.ip) for a in (near6 or ula) + local))
    return four[:ADDRESSES_MAX], six[:ADDRESSES_MAX]


# -- the responder ----------------------------------------------------------------------------

class Responder:
    """Answers mDNS questions for the server's own service while it runs.
    *who()* gives (server id, API port), or None to stay quiet; *bind* is
    where the API listens (its addresses alone are told when it is one);
    *addresses* this computer's own (core/home_net.own_addresses); only a
    sender *allowed* says (providers/mdns.at_home) is answered."""

    ERRORS_MOST = 20

    def __init__(self, who: Callable[[], tuple[str, int] | None], bind: str = "",
                 port: int = PORT,
                 addresses: Callable[[], list[home_net.OwnAddress]] | None = None,
                 allowed: Callable[[str], bool] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._who = who
        self.bind, self.port = bind, port
        self._addresses = addresses or home_net.own_addresses
        self._allowed = allowed or mdns.at_home
        self._clock = clock
        self._rate = home_gate.RateLimiter(rate=RATE, burst=BURST, total_rate=TOTAL_RATE,
                                           total_burst=TOTAL_BURST, clock=clock)
        self._sent: dict[tuple[Any, ...], float] = {}
        self._own: list[home_net.OwnAddress] = []
        self._own_at = -1e18
        self._joined: set[tuple[int, Any]] = set()
        self._s4: socket.socket | None = None
        self._s6: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        #: The last (server id, API port) *who* gave: the goodbye's, said as
        #: the API has stopped already.
        self._last: tuple[str, int] | None = None

    @property
    def running(self) -> bool:
        return self._s4 is not None or self._s6 is not None

    # -- the sockets -------------------------------------------------------------------------
    def _v4_wanted(self) -> bool:
        return self.bind in ("", "0.0.0.0", "::") or ":" not in self.bind

    def _v6_wanted(self) -> bool:
        return self.bind in ("", "0.0.0.0", "::") or ":" in self.bind

    def _socket(self, family: int) -> socket.socket | None:
        """A socket on UDP 5353 shared with the computer's own responder;
        None - said in the log - when it cannot be had."""
        try:
            s = socket.socket(family, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        except OSError as e:
            log.debug("server: no %s socket for mDNS (%s)",
                      "IPv6" if family == socket.AF_INET6 else "IPv4", e)
            return None
        try:
            # 5353 is the computer's own responder's too: shared, as mDNS
            # asks of every responder on one computer (RFC 6762, 15.1).
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            reuse_port = getattr(socket, "SO_REUSEPORT", None)
            if reuse_port is not None:
                try:
                    s.setsockopt(socket.SOL_SOCKET, reuse_port, 1)
                except OSError:
                    pass
            if family == socket.AF_INET6:
                s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_HOPS, 255)
                s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_LOOP, 1)
                s.bind(("::", self.port))
            else:
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
                s.bind(("", self.port))
            s.setblocking(False)
        except OSError as e:
            s.close()
            if family == socket.AF_INET:
                log.info("server: its API is not announced by mDNS (UDP %d: %s) - a device finds "
                         "it by the search or its address", self.port, e)
            else:
                log.debug("server: no IPv6 mDNS (%s)", e)
            return None
        return s

    def _join(self) -> None:
        """The groups joined on every own home interface not joined yet."""
        own = self._own
        s4, s6 = self._s4, self._s6
        if s4 is not None:
            for a in own:
                if a.address.version != 4:
                    continue
                key = (4, str(a.address.ip))
                if key in self._joined:
                    continue
                mreq = socket.inet_aton(GROUP4) + socket.inet_aton(str(a.address.ip))
                try:
                    s4.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
                except OSError as e:
                    log.debug("server: mDNS group not joined on %s (%s)", a.address.ip, e)
                self._joined.add(key)
            if not any(k[0] == 4 for k in self._joined):
                try:
                    s4.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                                  socket.inet_aton(GROUP4) + socket.inet_aton("0.0.0.0"))
                    self._joined.add((4, ""))
                except OSError as e:
                    log.debug("server: mDNS group not joined (%s)", e)
        if s6 is not None:
            for index in sorted({_index(a.name) for a in own if a.address.version == 6} - {0}):
                key6 = (6, index)
                if key6 in self._joined:
                    continue
                mreq6 = socket.inet_pton(socket.AF_INET6, GROUP6) + struct.pack("@I", index)
                try:
                    s6.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_JOIN_GROUP, mreq6)
                except OSError as e:
                    log.debug("server: mDNS group not joined on interface %d (%s)", index, e)
                self._joined.add(key6)

    def _read_own(self, force: bool = False) -> list[home_net.OwnAddress]:
        now = self._clock()
        if force or now - self._own_at >= ADDRESSES_S:
            self._own_at = now
            try:
                self._own = own_home(self._addresses(), self.bind)
            except Exception as e:  # noqa: BLE001 - the system's lists: never the responder
                log.debug("server: own addresses not read for mDNS (%s)", e)
            if self.running:
                self._join()
        return self._own

    # -- on and off --------------------------------------------------------------------------
    def start(self) -> bool:
        """Listen and announce; False - said in the log - when UDP 5353
        cannot be shared."""
        s4 = self._socket(socket.AF_INET) if self._v4_wanted() else None
        s6 = self._socket(socket.AF_INET6) if self._v6_wanted() and socket.has_ipv6 else None
        if s4 is None and s6 is None:
            return False
        self._s4, self._s6 = s4, s6
        self._read_own(force=True)
        self._thread = threading.Thread(target=self._run, name="server-mdns", daemon=True)
        self._thread.start()
        got = self._identity()
        if got is not None:
            log.info("server: announced on the home network as %r (mDNS, _dopeiptv._tcp)",
                     Names(got[0]).instance[0])
        return True

    def _identity(self, goodbye: bool = False) -> tuple[str, int] | None:
        """(server id, API port) now - or, for a goodbye, as last known."""
        got = self._who()
        if got is not None:
            self._last = got
            return got
        return self._last if goodbye else None

    def stop(self) -> None:
        """Goodbye said (every record with a TTL of 0), then closed."""
        self._stop.set()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(2.0)
        try:
            self.announce(ttl=0)
        except Exception as e:  # noqa: BLE001 - a goodbye that cannot go: the cache's TTL ends it
            log.debug("server: no mDNS goodbye (%s)", e)
        with self._lock:
            socks, self._s4, self._s6 = (self._s4, self._s6), None, None
        for s in socks:
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass

    def _run(self) -> None:
        errors = 0
        again = self._clock() + ANNOUNCE_AGAIN_S
        self.announce()
        while not self._stop.is_set():
            socks = [s for s in (self._s4, self._s6) if s is not None]
            if not socks:
                break
            if again and self._clock() >= again:
                again = 0.0
                self.announce()
            self._read_own()
            try:
                ready, _w, _x = select.select(socks, [], [], 0.25)
            except (OSError, ValueError):
                if self._stop.is_set():
                    break
                errors += 1
                if errors >= self.ERRORS_MOST:
                    break
                self._stop.wait(0.25)
                continue
            for s in ready:
                try:
                    data, addr = s.recvfrom(PACKET_MAX + 1)
                except (BlockingIOError, InterruptedError):
                    continue
                except OSError:
                    errors += 1
                    continue
                errors = 0
                try:
                    self.one(s, data, addr)
                except Exception as e:  # noqa: BLE001 - one packet, never the responder
                    log.debug("server: an mDNS question not answered: %s", e)
            if errors >= self.ERRORS_MOST:
                break

    # -- answering ---------------------------------------------------------------------------
    def one(self, sock: Any, data: bytes, addr: tuple[Any, ...]) -> bool:
        """One packet from *addr*: answered when it is a query for this
        server's own names from a home address, within the budgets. Whether
        it was."""
        ip = str(addr[0]).split("%", 1)[0]
        port = int(addr[1])
        scope = int(addr[3]) if len(addr) >= 4 else 0
        if not self._allowed(ip):
            return False
        if len(data) > PACKET_MAX:
            return False
        query = read_query(data)
        if query is None:
            return False
        got = self._identity()
        if got is None:
            return False
        names = Names(got[0])
        asked = plan(query, names)
        if asked is None or not self._rate.allow(ip):
            return False
        v4, v6 = addresses_for(self._read_own(), ip, scope)
        records = Records(names, got[1], v4, v6)
        six = ":" in ip
        if port != PORT:
            packet = response(records, asked.answers, asked.extra, query=query,
                              asked=asked.questions)
            if packet is None:
                return False
            self._send(sock, packet, addr[:2] if not six else (ip, port, 0, scope))
            return True
        packet = response(records, asked.answers, asked.extra)
        if packet is None:
            return False
        if asked.unicast:
            self._send(sock, packet, (ip, PORT) if not six else (ip, PORT, 0, scope))
            return True
        where = self._interface_of(ip, scope)
        key = (six, where, asked.answers)
        now = self._clock()
        with self._lock:
            if now - self._sent.get(key, -1e18) < MULTICAST_GAP_S:
                return False
            self._sent[key] = now
            if len(self._sent) > 256:
                self._sent.clear()
        self._multicast(sock, packet, six, where)
        return True

    def _interface_of(self, ip: str, scope: int) -> Any:
        """The interface a sender asked on: IPv6's index, else the own IPv4
        address on its network ("" for none known)."""
        if ":" in ip:
            return scope
        sender = _ip(ip)
        for a in self._own:
            if a.address.version == 4 and sender is not None and sender in a.address.network:
                return str(a.address.ip)
        return ""

    def _send(self, sock: Any, packet: bytes, dest: tuple[Any, ...]) -> None:
        sock.sendto(packet, dest)

    def _multicast(self, sock: Any, packet: bytes, six: bool, where: Any) -> None:
        """*packet* to the group on interface *where* (an own IPv4 address,
        an IPv6 index; the system's choice for none)."""
        if six:
            if where:
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_IF,
                                struct.pack("@I", int(where)))
            self._send(sock, packet, (GROUP6, PORT, 0, int(where or 0)))
        else:
            if where:
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF,
                                socket.inet_aton(str(where)))
            self._send(sock, packet, (GROUP4, PORT))

    def announcements(self, ttl: int | None = None) -> list[tuple[bool, Any, bytes]]:
        """What an announcement (*ttl* None) or a goodbye (0) sends: (IPv6,
        the interface, the packet) for each own home interface."""
        got = self._identity(goodbye=ttl == 0)
        if got is None:
            return []
        names = Names(got[0])
        own = self._own
        out: list[tuple[bool, Any, bytes]] = []
        for a in own:
            if a.address.version != 4:
                continue
            v4, v6 = addresses_for(own, str(a.address.ip))
            pkt = response(Records(names, got[1], v4, v6), KINDS, ttl=ttl)
            if pkt is not None:
                out.append((False, str(a.address.ip), pkt))
        for index in sorted({_index(a.name) for a in own if a.address.version == 6} - {0}):
            v4, v6 = addresses_for(own, "", index)
            pkt = response(Records(names, got[1], v4, v6), KINDS, ttl=ttl)
            if pkt is not None:
                out.append((True, index, pkt))
        return out

    def announce(self, ttl: int | None = None) -> int:
        """Every record told on every own home interface (a goodbye with
        *ttl* 0); how many packets went."""
        sent = 0
        for six, where, pkt in self.announcements(ttl):
            sock = self._s6 if six else self._s4
            if sock is None:
                continue
            try:
                self._multicast(sock, pkt, six, where)
                sent += 1
            except OSError as e:
                log.debug("server: an mDNS announcement not sent on %s (%s)", where or "-", e)
        if ttl == 0 and sent:
            log.info("server: its mDNS announcement withdrawn")
        return sent
