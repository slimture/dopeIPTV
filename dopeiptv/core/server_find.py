"""Finding the home server on the home network - docs/design/server-api.md,
section 7.6's UDP question. No Qt.

A client asks, as the HDHomeRun search server mode answers on UDP 65001 is
asked, with one datagram to the broadcast address on UDP ``PORT`` (3676,
the API's own number), padded to ``DATAGRAM_MAX`` (``QUESTION``)::

    {"dopeiptv": "discover", "v": 1, "pad": "      …"}

and a server whose API runs answers, to a home address alone, at most a
few times a second (``Responder``: ``RATE`` per address, ``TOTAL_RATE`` for
every address together) and never with more bytes than the question had -
a forged sender's address gets no larger answer than it sent - ::

    {"dopeiptv": "server", "v": 1, "id": "<server id>", "name": "dopeIPTV", "api": 3676}

Nothing in it is secret, and nothing in it is trusted: the server is the
address the answer came from, and pairing (core/server_pair.py) proves it.
The name is the one server mode's HDHomeRun discover.json gives every
device already - the one its admin gave it on the server's page, else
"dopeIPTV"; never the computer's own (services/server_api.server_name) -,
cut where JSON's escapes would make the answer larger than the question.

``search``, the client's side, runs when the person asks (Settings > Home
server's Find - AGENTS.md rule 1) and, for a server already paired with that
no way reaches any more, by itself at most once a minute
(core/server_link._seek_moved: *only* its id, and its pinned key decides) -
always off the window's thread: one
datagram out, answers read for ``WAIT_S`` (cancelable), each read as from
outside (``read_answer``: at most ``DATAGRAM_MAX`` bytes, core/safe_json,
the id 32 hex digits, the name a device name's rules, the port a number in
range) and taken only from a home address (core/home_gate.at_home), at most
``FOUND_MAX`` servers. A typed address always works - over a VPN, where a
broadcast does not go.

**A network split in VLANs**: a broadcast stays on this computer's own
network, so ``search`` also asks every address of the other networks at
home (*unicast*: core/home_net.configured - the caller reads it) with the
same datagram, one to each: home addresses alone, each
once, at most ``UNICAST_MAX`` (home_net's own ``MAX_TOTAL``), ``BATCH`` at a
time with what came read for ``PACE_S`` between them, so a large list never
floods the network or this socket's buffer, and a cancel is heard between
batches. Answers are read as any other - from a home address alone. Bonjour
(services/server_mdns.py) does not cross a VLAN without the router's mDNS
reflector or repeater.
"""
from __future__ import annotations

import ipaddress
import json
import re
import socket
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from . import home_gate, num, safe_json
from .log import log

PORT = 3676
#: A question or an answer is never larger than this.
DATAGRAM_MAX = 512


def _question() -> bytes:
    """The question, padded to DATAGRAM_MAX: the answer is never larger."""
    head = json.dumps({"dopeiptv": "discover", "v": 1, "pad": ""},
                      separators=(",", ":")).encode("ascii")
    pad = DATAGRAM_MAX - len(head)
    return json.dumps({"dopeiptv": "discover", "v": 1, "pad": " " * pad},
                      separators=(",", ":")).encode("ascii")


QUESTION = _question()
#: How long a search reads answers, and how many servers it keeps.
WAIT_S = 1.5
FOUND_MAX = 32
#: Answers per asking address a second (and at once), and for every address.
RATE, BURST = 2.0, 4.0
TOTAL_RATE, TOTAL_BURST = 10.0, 20.0
NAME_MAX = 64
_SID = re.compile(r"[0-9a-f]{32}")
#: the other networks at home asked by unicast: at most this many addresses
#: (core/home_net.MAX_TOTAL), BATCH questions at once and PACE_S between.
UNICAST_MAX = 2048
BATCH = 64
PACE_S = 0.02
#: Errors in a row a pacing read gives up after; the last wait instead rests
#: BACKOFF_S and reads on, so an answer behind them is still heard.
ERRORS_MOST = 200
BACKOFF_S = 0.25


@dataclass(frozen=True)
class Found:
    """A server that answered: its id, name, address (the one the answer
    came from) and its API's port."""
    sid: str
    name: str
    host: str
    port: int

    @property
    def address(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{self.port}"


def _clean_name(text: Any) -> str:
    from .server_devices import clean_name
    return clean_name(text, "dopeIPTV")[:NAME_MAX]


def is_question(data: bytes) -> bool:
    """Whether *data* is the question a server answers."""
    if not isinstance(data, (bytes, bytearray)) or not 0 < len(data) <= DATAGRAM_MAX:
        return False
    try:
        obj = safe_json.loads(bytes(data).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return False
    return (isinstance(obj, dict) and obj.get("dopeiptv") == "discover"
            and type(obj.get("v")) is int and obj["v"] == 1)


def answer(sid: str, name: str, api_port: int) -> bytes:
    """A server's answer: its id, name and API port - nothing secret. Never
    larger than DATAGRAM_MAX, the question's size: a name its admin wrote in
    characters JSON escapes long (an emoji is twelve bytes) cut until it
    fits."""
    text = _clean_name(name)
    while True:
        out = json.dumps({"dopeiptv": "server", "v": 1, "id": sid, "name": text,
                          "api": int(api_port)}, ensure_ascii=True,
                         separators=(",", ":")).encode("ascii")
        if len(out) <= DATAGRAM_MAX or not text:
            return out
        text = text[:-1].rstrip()


def read_answer(data: bytes, ip: str) -> Found | None:
    """An answer from *ip* as a client takes it, every field checked; None
    for anything else - also for an address that is not at home."""
    if not isinstance(data, (bytes, bytearray)) or not 0 < len(data) <= DATAGRAM_MAX:
        return None
    if not home_gate.at_home(str(ip or "")):
        return None
    try:
        obj = safe_json.loads(bytes(data).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(obj, dict) or obj.get("dopeiptv") != "server" or obj.get("v") != 1:
        return None
    sid, port = obj.get("id"), obj.get("api")
    if not (isinstance(sid, str) and _SID.fullmatch(sid)):
        return None
    if type(port) is not int or num.whole(port, None, lo=1, hi=65535) is None:
        return None
    return Found(sid, _clean_name(obj.get("name")), str(ip).split("%", 1)[0], port)


# -- the server's side ----------------------------------------------------------------------

class Responder:
    """Answers the question on UDP *port* while it runs. *who()* gives (id,
    name, API port), or None to stay quiet; only a home address is
    answered (*allowed*: core/home_gate.at_home), and never more often than
    the budgets allow."""

    ERRORS_MOST = 20

    def __init__(self, who: Callable[[], tuple[str, str, int] | None], port: int = PORT,
                 host: str = "", allowed: Callable[[str], bool] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._who = who
        self.port, self.host = port, host
        self._allowed = allowed or (lambda ip: home_gate.at_home(ip))
        self._rate = home_gate.RateLimiter(
            rate=RATE, burst=BURST, total_rate=TOTAL_RATE, total_burst=TOTAL_BURST, clock=clock,
            full_note="the home server's answer to a search was asked more often than its whole "
                      "budget, from too many addresses - the rest went unanswered")
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    @property
    def running(self) -> bool:
        return self._sock is not None

    def start(self) -> bool:
        """Listen; False - said in the log - when the port is held."""
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            # The port is this server's alone (core/exclusive_bind.py's way):
            # no SO_REUSEADDR, and on Windows SO_EXCLUSIVEADDRUSE.
            excl = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
            if sys.platform == "win32" and excl is not None:
                s.setsockopt(socket.SOL_SOCKET, excl, 1)
            s.bind((self.host, self.port))
            s.settimeout(0.5)
        except OSError as e:
            s.close()
            log.info("server: its API is not found by a search (UDP %d: %s) - a device types "
                     "its address", self.port, e)
            return False
        self._sock = s
        self.port = s.getsockname()[1]
        self._thread = threading.Thread(target=self._run, name="server-find", daemon=True)
        self._thread.start()
        return True

    def _run(self) -> None:
        s = self._sock
        errors = 0
        while s is not None and not self._stop.is_set():
            try:
                data, addr = s.recvfrom(DATAGRAM_MAX + 1)
            except (socket.timeout, TimeoutError):
                continue
            except OSError:
                errors += 1
                if self._stop.is_set() or errors >= self.ERRORS_MOST:
                    break
                self._stop.wait(0.25)
                continue
            errors = 0
            try:
                self.one(s, data, str(addr[0]), int(addr[1]))
            except Exception as e:  # noqa: BLE001 - one datagram, never the search
                log.debug("server: a search not answered: %s", e)

    def one(self, s: Any, data: bytes, ip: str, port: int) -> bool:
        """One datagram from *ip*: answered when it is the question from a
        home address within the budgets, and the answer no larger than it.
        Whether it was."""
        if not self._allowed(ip) or not is_question(data):
            return False
        if not self._rate.allow(ip):
            return False
        got = self._who()
        if got is None:
            return False
        reply = answer(*got)
        if len(reply) > len(data):
            return False                # an unpadded question gets no larger answer
        s.sendto(reply, (ip, port))
        return True

    def stop(self) -> None:
        self._stop.set()
        s, self._sock = self._sock, None
        if s is not None:
            try:
                s.close()
            except OSError:
                pass
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(2.0)


# -- the client's side ----------------------------------------------------------------------

def unicast_targets(addresses: Iterable[str]) -> list[str]:
    """What of *addresses* a search asks by unicast: IPv4 home addresses
    alone (core/home_gate.at_home), each once, in order, at most
    UNICAST_MAX."""
    out: list[str] = []
    seen: set[str] = set()
    for a in addresses:
        if len(out) >= UNICAST_MAX:
            break
        try:
            ip = ipaddress.IPv4Address(str(a).strip())
        except (ipaddress.AddressValueError, ValueError):
            continue
        text = str(ip)
        if text in seen or ip.is_multicast or ip.is_unspecified or not home_gate.at_home(text):
            continue
        seen.add(text)
        out.append(text)
    return out


def _take(s: socket.socket, found: dict[str, Found], until: float,
          cancel: threading.Event | None, pacing: bool = False, only: str = "") -> None:
    """Answers read until *until* (time.monotonic), a cancel or FOUND_MAX.
    An address that said "unreachable" to a unicast question (Windows tells
    it on the next read) is passed over: ERRORS_MOST of them in a row end a
    *pacing* read (the next batch goes out), and make the last wait rest
    BACKOFF_S - never end it, so a server's answer behind them is heard.
    *only*: answers with that id alone, kept by address instead of by id."""
    errors = 0
    while len(found) < FOUND_MAX and not (cancel is not None and cancel.is_set()):
        left = until - time.monotonic()
        if left <= 0:
            return
        s.settimeout(min(left, 0.25))
        try:
            data, addr = s.recvfrom(DATAGRAM_MAX + 1)
        except (socket.timeout, TimeoutError):
            continue
        except OSError as e:
            errors += 1
            if errors >= ERRORS_MOST:
                log.debug("server search: %s", e)
                if pacing:
                    return
                errors = 0
                rest = min(BACKOFF_S, max(0.0, until - time.monotonic()))
                if cancel is not None:
                    cancel.wait(rest)
                else:
                    time.sleep(rest)
            continue
        errors = 0
        got = read_answer(data, str(addr[0]))
        if got is None:
            continue
        if only:
            if got.sid == only:
                found.setdefault(got.address, got)
            continue
        have = found.get(got.sid)
        if have is None or (home_gate.this_computer(have.host)
                            and not home_gate.this_computer(got.host)):
            found[got.sid] = got


def search(wait: float = WAIT_S, port: int = PORT,
           targets: Iterable[str] = ("255.255.255.255",),
           cancel: threading.Event | None = None,
           unicast: Iterable[str] = (), only: str = "") -> list[Found]:
    """The servers that answer the question within *wait* seconds, each once
    (by its id: an answer by another address than loopback kept first), at
    most FOUND_MAX. Asked of *targets* (the broadcast address by default),
    then of each of *unicast* (the other networks at home: ``unicast_targets``),
    BATCH at a time; *wait* counts from the last question. *only*: every
    address that answers as the server of that id, instead - nothing in an
    answer is proof, so one that is not it must not hide the one that is."""
    found: dict[str, Found] = {}
    one_by_one = unicast_targets(unicast)
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    except OSError:
        return []

    def stopped() -> bool:
        return cancel is not None and cancel.is_set()

    with s:
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            for target in targets:
                try:
                    s.sendto(QUESTION, (target, port))
                except OSError as e:
                    log.debug("server search: not asked of %s: %s", target, e)
            for at in range(0, len(one_by_one), BATCH):
                if stopped() or len(found) >= FOUND_MAX:
                    break
                for target in one_by_one[at:at + BATCH]:
                    try:
                        s.sendto(QUESTION, (target, port))
                    except OSError:
                        pass            # no route there: the next one
                _take(s, found, time.monotonic() + PACE_S, cancel, pacing=True, only=only)
            if one_by_one:
                log.debug("server search: %d addresses of the other networks asked",
                          len(one_by_one))
            _take(s, found, time.monotonic() + wait, cancel, only=only)
        except OSError as e:
            log.debug("server search: %s", e)
    return sorted(found.values(), key=lambda f: (f.name.casefold(), f.host))
