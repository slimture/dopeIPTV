"""The desktop's link to a dopeIPTV server at home - the app as the server's
remote (docs/design/server-api.md, sections 7 and 13.1; steps 2 and 3 of
its build order). No Qt; everything here blocks, so the window calls it off
its thread (ui/mw_home_server.py).

**Pairing** (``pair``): by a typed address (``parse_address``: an address
or a home name - home_net.home_host - and the API's port, 3676 by default)
or one a search found (core/server_find.py), and the code the server shows.
The exchange is section 7.2's, core/server_pair's device side: the TLS
connection is made without trusting any certificate and its key noted (F,
the pin of its SubjectPublicKeyInfo), ``GET /api/v1/info`` names the server
id, the device's proof over F goes with ``POST /api/v1/pair`` on a
connection that must show that same key, and nothing of the answer - not
even its token - is kept before the server's proof checks out over F
(``server_pair.answer_ok``). Then F is the pin.

**Every later request** (``request``) goes over TLS to that pin alone: the
chain and the names are not looked at - no certificate authority is
trusted -, the key on the connection is compared with the pin right after
the handshake and before a byte is sent (``_tls``), a different one is
refused (``WRONG_KEY``). The connection itself lands only on a home address
(core/home_gate.at_home), and within core/dest_guard's and offline mode's
rules for where it landed (``_connect``) - offline mode lets the home
network be. No redirect is ever followed (http.client follows none, and a
3xx is an answer that does not read); the client never fetches an address
the server names - a recording is played by its id, through the app's own
relay on loopback (core/server_relay.py), from the pinned server itself.

**The token** (``dpt1_``) is a secret: kept in the settings file alone
(``K_TOKEN``; 0600 in a 0700 folder, core/settings_files.py), registered
with the log's mask as it is read (core/log.register_secrets), never synced
(core/sync.SETTINGS_DENY), never in a backup (core/backup's exclusions - the
maintainer's decision 9), never sent to dopeiptv.org (core/site_out's
logins, core/backup.LOGIN_SETTINGS). Sent only as ``Authorization: Bearer``
to the pinned server.

**From away** (docs/design/remote-access.md, way A): the server's
``/info`` tells a paired device how it is reached from away - while the
server's Reach from away is on - and that is kept with the pairing
(``Away``, ``read_away``, ``learn``): the hidden name it asks for in TLS
from outside and the server's addresses, the home's and those on the
internet (its stable IPv6, the router's outside IPv4). A request tries the
way that answered last, then the pairing's own address, then the others
(``_routes``): one on the internet only on the internet, with the hidden
name in the ClientHello, the same pin compared before a byte is sent, and
within dest_guard's and offline mode's rules - offline mode keeps it home.
A way that does not connect, or shows another key, is passed over before
anything is sent; the token goes only to the pinned key. ``where`` says
which way answered last: at home or from away. When none answers, the
meeting point on dopeiptv.org is asked for this device's slot - at most
every ``MEET_EVERY_S``, never from a modified build or offline - and the
addresses in its sealed blob are tried when they are newer than ``/info``'s
(``_meet``, core/meet.py): its find secret, kept with the pairing like the
hidden name, opens it, and never goes to the site.

**A revoked token** opens nothing (GONE): remembered (``dead``) and never
sent again - the server counts wrong tokens, and shuts out an address that
keeps sending one, a new pairing from it with them.

**A new address at home** (the router gave the server another one): when no
way reached it, one search at home (core/server_find.py) runs on a thread of
its own, at most every ``MOVED_EVERY_S`` (``_seek_moved``) - the call that
found nothing never waits for it. An answer is believed for nothing: only
one with this server's id is looked at, and only one that shows the stored
pin, compared before a byte is sent, and then names the same id is taken
(``_try_moved``; no token sent for it). From then on that address stands in
for the pairing's own (``_routes``, ``moved``), and the window keeps it.

**What the server answers is outside data** (``read_*``): read no further
than ``ANSWER_MAX``, JSON through core/safe_json, numbers through core/num
in range, text without control or format characters and bounded - shown by
the window as plain text alone.
"""
from __future__ import annotations

import hashlib
import hmac
import http.client
import ipaddress
import json
import math
import re
import socket
import ssl
import threading
import time
from dataclasses import dataclass, field, replace
from typing import Any

from . import home_gate, home_net, num, outside_text, remote_find, safe_json
from . import server_devices as sd
from . import server_pair as sp
from .log import log, register_secrets

#: The paired server (JSON: id, name, address, port, pin, device, scopes,
#: kids), its token, whether a served source's recordings go to it, the
#: sources it serves as last asked, and "true" once the person said not to
#: be asked again before a recording goes to it on an account of one
#: connection or an unknown number (the household's; ui/mw_home_server.py).
K_PAIRED = "home_server"
K_TOKEN = "home_server_token"
K_RECORD = "home_server_record"
K_SOURCES = "home_server_sources"
K_ONE_CONN = "home_server_one_conn"
#: Watch through the server: a served source's live channels through it
#: (core/server_watch.py) - on unless turned off.
K_WATCH = "home_server_watch"
#: Where Record now records while the server may record it: "server" (the
#: default), "here" or "both" (ui/mw_rec_now_server.py) - this computer's.
K_REC_NOW = "home_server_rec_now"
#: The server's network card as this computer learnt it at home, to wake it
#: (core/server_wake.py) - kept with the pairing: this computer's, never
#: synced or in a backup, forgotten with it.
K_WAKE = "home_server_wake"
KEYS = (K_PAIRED, K_TOKEN, K_RECORD, K_SOURCES, K_ONE_CONN, K_WATCH, K_REC_NOW, K_WAKE)
DEFAULT_PORT = 3676
#: An answer is read no further than this; the stored record neither.
ANSWER_MAX = 4 * 1024 * 1024
STORED_MAX = 8 * 1024
#: Seconds a request may take; pairing (the server's PBKDF2 is the
#: device's too); a recording's stream between two reads.
TIMEOUT = 10.0
PAIR_TIMEOUT = 60.0
#: A request's whole time at most - connecting, TLS, the answer however it
#: trickles in - is its timeout this many times over (``call``).
DEADLINE_TIMES = 3
STREAM_TIMEOUT = 30.0
#: How long connecting to the server may take where a person waits on it
#: (watching through it: core/server_watch.py) - at home it answers at once.
CONNECT_TIMEOUT = 2.0
#: How long the server's window may take to change what it plays: longer
#: than the server waits for a busy window (server_host.PATIENCE_S).
CHANGE_TIMEOUT = 30.0
TEXT_MAX = 200
#: Pages of a list read at most (each at most 500).
PAGES_MAX = 20
_SID = re.compile(r"[0-9a-f]{32}")
_DEV = re.compile(r"d_[0-9a-f]{16}")
_RID = re.compile(r"r_[0-9a-f]{20}")
_SESSION = re.compile(r"s_[0-9a-f]{20}")
_ID = re.compile(r"[0-9A-Za-z_-]{1,64}")
_PIN = re.compile(r"sha256/[A-Za-z0-9+/]{43}=")
_CURSOR = re.compile(r"[A-Za-z0-9_-]{1,96}")
FORMATS = ("mp4", "ts", "m2ts", "mkv", "webm", "avi", "mov")
#: A library's file and series (services/server_library.py), its formats.
_LID = re.compile(r"l_[0-9a-f]{20}")
_LSID = re.compile(r"s_[0-9a-f]{20}")
LIB_FORMATS = ("mkv", "mp4", "m4v", "avi", "mov", "webm", "ts", "m2ts", "mts", "mpg", "mpeg",
               "wmv", "flv", "ogv", "3gp", "vob")
#: A library poster read no further (a JPEG of at most 600 a side).
POSTER_MAX = 4 * 1024 * 1024
JOB_STATES = ("scheduled", "held", "recording", "done", "failed", "cancelled")

# What went wrong, as the window says it (LinkError.code).
ADDRESS = "address"          # not an address, or not one at home
UNREACHABLE = "unreachable"  # nothing answers there
NOT_SERVER = "not_server"    # something answers that is no dopeIPTV server
CODE = "code"                # not a pairing code
EXPIRED = "expired"          # no live code on the server
REFUSED = "refused"          # the code did not check out
WRONG_SERVER = "wrong_server"  # the answer did not prove the code: not the server
WRONG_KEY = "wrong_key"      # the server shows another key than the one paired
GONE = "gone"                # the token opens nothing: revoked
SCOPE = "scope"              # the device may not
KIDS = "kids"                # not for a kids device
BUSY = "busy"                # the server is busy or starting, or asked too often
DISK_FULL = "disk_full"
DEVICES_FULL = "devices_full"  # the server keeps as many devices as it may
NOT_FOUND = "not_found"
CONFLICT = "conflict"
INVALID = "invalid"
BAD_ANSWER = "bad_answer"    # an answer that does not read
FULL = "full"                # every connection of the account is in use (its holders)
PRIVATE = "private"          # no memory on the server for a private stream
NO_DATA = "no_data"          # the provider sent no stream for the channel


class LinkError(Exception):
    """What a call says instead of an answer: its ``code`` (above) and the
    HTTP status, when there was one; *error*, the API's own error object
    (read as from outside by whoever uses more of it than its code -
    core/server_watch.read_holders)."""

    def __init__(self, code: str, status: int = 0, detail: str = "",
                 error: Any = None) -> None:
        super().__init__(f"{code} ({status})" if status else code)
        self.code, self.status, self.detail = code, status, detail
        self.error: dict = error if isinstance(error, dict) else {}
        #: Nothing listens where the server is: its program is not running
        #: (its address at home refused the connection), so it holds none
        #: to a provider either.
        self.gone = False


def text(value: Any, most: int = TEXT_MAX) -> str:
    """Words from the server as the window shows them: control, format and
    separator characters out, runs of space one, at most *most*."""
    return outside_text.clean(value, most)


def _whole(value: Any, lo: int = 0, hi: int = 10 ** 15) -> int | None:
    if type(value) is not int:
        return None
    return num.whole(value, None, lo=lo, hi=hi)


@dataclass(frozen=True)
class Paired:
    """The server this computer paired with. Its *name* is what the server
    calls itself (its admin sets it on the server's page) - learnt again
    with the rest (``learn``), and no part of which pairing it is; nor is
    its address at home, which the router may change (``moved``)."""
    sid: str
    name: str = field(compare=False)
    host: str = field(compare=False)
    port: int = field(compare=False)
    pin: bytes
    device: str
    scopes: tuple[str, ...]
    kids: bool
    token: str = field(repr=False, default="")
    away: Away | None = field(default=None, compare=False, repr=False)

    def may(self, scope: str) -> bool:
        return sd.allows(self.scopes, scope)

    @property
    def address(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{self.port}"

    @property
    def pin_text(self) -> str:
        from .server_identity import pin_text
        return pin_text(self.pin)

    def stored(self) -> dict[str, Any]:
        doc = {"v": 1, "id": self.sid, "name": self.name, "host": self.host, "port": self.port,
               "pin": self.pin_text, "device": self.device, "scopes": list(self.scopes),
               "kids": self.kids}
        if self.away is not None:
            doc["away"] = self.away.stored()
        return doc


#: The kinds of address ``/info``'s ``remote`` names
#: (services/server_api.remote_view): the home's, and while the server's
#: Reach from away is on its stable global IPv6 and the router's outside IPv4.
HOME, IPV6, IPV4, TUNNEL = "home", "ipv6", "ipv4", "tunnel"
#: A tunnel's address: the server inside its own WireGuard (a home address,
#: reached once the device's WireGuard is up).
AWAY_KINDS = (HOME, IPV6, IPV4, TUNNEL)
#: At most so many of the server's addresses kept and tried.
AWAY_MAX = 8
#: How long a connection over the internet may take to be made; one at home
#: answers within CONNECT_TIMEOUT or not at all.
AWAY_CONNECT_TIMEOUT = 5.0
_NAME = re.compile(r"[0-9a-f]{16}" + re.escape(remote_find.NAME_SUFFIX))
_FIND = re.compile(r"[0-9a-f]{64}")
#: A LinkError's ``detail`` when no connection was made - nothing was sent:
#: the next way may be tried.
UNMADE = "unmade"
#: A LinkError's ``detail`` when something took the connection and then said
#: nothing: the server is there and busy (or its computer is) - nothing was
#: sent either, and the next way may be tried.
SILENT = "silent"


@dataclass(frozen=True)
class Away:
    """How this computer reaches the server from away, as its ``/info``
    said: the hidden name it asks for in TLS from outside, and the server's
    addresses - (kind, host, port), literal addresses alone."""
    name: str = field(repr=False)
    addresses: tuple[tuple[str, str, int], ...] = ()
    #: The device's find secret (core/remote_find.find_secret): what its slot
    #: at the meeting point and that slot's seal key come from (core/meet.py);
    #: b"" for a pairing kept before it was.
    find: bytes = field(default=b"", repr=False)
    #: The server's time when it said so (seconds): a meeting point's blob
    #: older than this is not taken. Not compared - a newer ``/info`` with
    #: the same addresses is the same way.
    t: int = field(default=0, compare=False)

    def stored(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "addresses": [{"kind": k, "host": h, "port": p} for k, h, p in self.addresses]}
        if self.find:
            out["find"] = self.find.hex()
            out["t"] = self.t
        return out

    @property
    def outside(self) -> bool:
        """Whether it names an address on the internet at all."""
        return any(k != HOME for k, _h, _p in self.addresses)


# -- the address --------------------------------------------------------------------------------

def literal(host: str) -> bool:
    """Whether *host* is an IP address, not a name."""
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def parse_address(given: Any) -> tuple[str, int]:
    """(host, port) of an address as typed: ``192.168.1.20``,
    ``nas.local:3676``, ``[fd00::5]:3676`` or either with ``https://`` or
    ``http://`` before it and no path (the scheme is dropped: always TLS).
    An IP address of the home network or a home name (home_net.home_host)
    alone; LinkError(ADDRESS) for anything else."""
    t = given.strip() if isinstance(given, str) else ""
    for scheme in ("https://", "http://"):
        if t.lower().startswith(scheme):
            t = t[len(scheme):]
            break
    t = t.rstrip("/")
    if not t or len(t) > 255 or any(c in t for c in "/?#@ \t\\"):
        raise LinkError(ADDRESS)
    port = DEFAULT_PORT
    if t.startswith("["):
        end = t.find("]")
        if end < 0:
            raise LinkError(ADDRESS)
        host, rest = t[1:end], t[end + 1:]
        if rest:
            if not rest.startswith(":"):
                raise LinkError(ADDRESS)
            port = _port(rest[1:])
    elif t.count(":") == 1:
        host, p = t.split(":")
        port = _port(p)
    else:
        host = t
    host = host.strip().lower().rstrip(".")
    if not host:
        raise LinkError(ADDRESS)
    if literal(host):
        if not home_gate.at_home(host):
            raise LinkError(ADDRESS)
    elif not home_net.home_host(host):
        raise LinkError(ADDRESS)
    return host, port


def _port(p: str) -> int:
    n = num.digits(p, 5) if p else None
    if n is None or not 1 <= n <= 65535:
        raise LinkError(ADDRESS)
    return n


# -- the connection -------------------------------------------------------------------------------

def _connect(host: str, port: int, timeout: float,
             connect_timeout: float | None = None, away: bool = False) -> socket.socket:
    """A connection to *host* that landed on a home address - with *away*,
    the address on the internet it names -, within dest_guard's and offline
    mode's rules for where it landed - checked before a byte is sent.
    LinkError(UNREACHABLE) when none does. *connect_timeout*: how long the
    connection itself may take (a server at home answers within it or not at
    all), else *timeout*."""
    from . import dest_guard, offline
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise LinkError(UNREACHABLE) from None
    refused = ""
    nobody = 0      # of its addresses, those where nothing listens
    for fam, kind, proto, _canon, addr in infos[:8]:
        try:
            sock = socket.socket(fam, kind, proto)
        except OSError:
            continue
        try:
            sock.settimeout(min(timeout, connect_timeout or timeout))
            sock.connect(addr)
            sock.settimeout(timeout)
            peer = str(sock.getpeername()[0])
            if away:
                landed = remote_find.outside_address(peer) and _same(peer, host)
            else:
                landed = home_gate.at_home(peer)
            why = ("" if landed else ("not where it was asked" if away else "not at home")) \
                or dest_guard.peer_refusal(host, peer) or offline.peer_refusal(peer)
            if not why:
                return sock
            refused = why
        except ConnectionRefusedError:
            nobody += 1
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass
    if refused:
        log.info("home server: a connection to %s refused - it landed %s", host[:64], refused)
        raise LinkError(ADDRESS)
    err = LinkError(UNREACHABLE)
    err.gone = bool(infos) and nobody == len(infos[:8]) and not away
    raise err


def _same(peer: str, host: str) -> bool:
    """Whether the peer a connection landed on is the literal *host*."""
    try:
        return ipaddress.ip_address(peer.split("%", 1)[0]) == ipaddress.ip_address(host)
    except ValueError:
        return False


def _context() -> ssl.SSLContext:
    """The TLS to the home server: no chain or name looked at - the key's
    pin, compared right after the handshake (``_tls``), is the trust; no
    certificate authority is."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def _tls(sock: socket.socket, host: str, pin: bytes | None,
         keep: Any = None, sni: str | None = None) -> tuple[ssl.SSLSocket, bytes]:
    """TLS on *sock*: (the connection, the pin of the key it shows). With
    *pin*, a different key is refused before anything is sent. *keep* is
    handed the TLS socket before its handshake (a deadline's way to it).
    *sni*: the name asked for in the ClientHello - the hidden name from
    away -, else the host's own when it is a name."""
    from .server_identity import pin_of
    name = sni or (None if literal(host) else host)
    try:
        tls = _context().wrap_socket(sock, server_hostname=name,
                                     do_handshake_on_connect=False)
    except (ssl.SSLError, OSError):
        sock.close()
        raise LinkError(UNREACHABLE) from None
    if keep is not None:
        keep(tls)
    try:
        tls.do_handshake()
    except (ssl.SSLError, OSError):
        tls.close()
        raise LinkError(UNREACHABLE) from None
    try:
        der = tls.getpeercert(binary_form=True)
        seen = pin_of(der) if der else b""
    except ValueError:
        seen = b""
    if not seen:
        tls.close()
        raise LinkError(NOT_SERVER)
    if pin is not None and not hmac.compare_digest(seen, pin):
        tls.close()
        raise LinkError(WRONG_KEY)
    return tls, seen


#: Where this thread's last connection at home to a pinned key landed (an
#: address), until ``_went`` takes it.
_LANDED = threading.local()


def _peer_of(sock: socket.socket) -> str:
    try:
        return str(sock.getpeername()[0]).split("%", 1)[0]
    except (OSError, IndexError):
        return ""


class _Conn(http.client.HTTPSConnection):
    """One connection to the home server: landed at home, then its key."""

    def __init__(self, host: str, port: int, pin: bytes | None, timeout: float,
                 connect_timeout: float | None = None, sni: str | None = None,
                 away: bool = False) -> None:
        super().__init__(host, port, timeout=timeout, context=_context())
        self._connect_timeout = connect_timeout
        self._sni, self._away = sni, away
        self._pin = pin
        self.seen = b""
        self._live: socket.socket | None = None
        self._cut = False

    def connect(self) -> None:
        """Connected and the key compared - nothing sent yet: every
        LinkError from here says so (``UNMADE``, ``SILENT``). Where a connection at home
        to the pinned key landed is noted for this thread (``_went``)."""
        _LANDED.peer = ""
        sock = None
        try:
            if self._cut:
                raise LinkError(UNREACHABLE)
            sock = _connect(self.host, self.port, float(self.timeout or TIMEOUT),
                            self._connect_timeout, self._away)
            self._live = sock
            if self._cut:
                sock.close()
                raise LinkError(UNREACHABLE)
            peer = _peer_of(sock)
            self.sock, self.seen = _tls(sock, self.host, self._pin, self._keep, self._sni)
        except LinkError as e:
            err = LinkError(e.code, e.status,
                            SILENT if sock is not None and e.code == UNREACHABLE else UNMADE, e.error)
            err.gone = e.gone
            raise err from None
        if self._pin is not None and not self._away:
            _LANDED.peer = peer

    def _keep(self, tls: ssl.SSLSocket) -> None:
        self._live = tls
        if self._cut:
            self.cut()

    @property
    def was_cut(self) -> bool:
        return self._cut

    def cut(self) -> None:
        """The deadline: whatever the connection waits for ends now (its
        socket shut down from the deadline's thread; one already closed is
        none of another's - a closed socket has no descriptor)."""
        self._cut = True
        live = self._live
        if live is not None:
            try:
                socket.socket.shutdown(live, socket.SHUT_RDWR)
            except OSError:
                pass


_CODES = {"scope": SCOPE, "kids": KIDS, "cursor_expired": CONFLICT, "conflict": CONFLICT,
          "connection_limit": FULL, "busy_tuner": CONFLICT, "not_found": NOT_FOUND, "recording_gone": NOT_FOUND,
         
          "invalid": INVALID, "disk_full": DISK_FULL, "devices_full": DEVICES_FULL, "pairing_expired": EXPIRED,
          "pair_refused": REFUSED, "too_many": BUSY, "starting": BUSY, "unavailable": BUSY,
          "no_data": NO_DATA, "private_unavailable": PRIVATE, "too_many_sessions": CONFLICT}


def error_of(status: int, answer: Any, token: bool = True) -> LinkError:
    """The LinkError a refused answer says: by its ``code`` when it is one
    of the API's, else by its status."""
    err = answer.get("error") if isinstance(answer, dict) else None
    code = err.get("code") if isinstance(err, dict) else None
    if status == 401 and code != "pair_refused":
        return LinkError(GONE if token else NOT_SERVER, status)
    if isinstance(code, str) and code in _CODES:
        return LinkError(_CODES[code], status, error=err)
    return LinkError({403: SCOPE, 404: NOT_FOUND, 409: CONFLICT, 410: EXPIRED, 422: INVALID,
                      429: BUSY, 503: BUSY, 507: DISK_FULL}.get(status, BAD_ANSWER), status,
                     error=err)


def call(host: str, port: int, pin: bytes | None, method: str, path: str, token: str = "",
         body: Any = None, timeout: float = TIMEOUT,
         connect_timeout: float | None = None, sni: str | None = None,
         away: bool = False) -> tuple[int, Any, bytes]:
    """One request: (its status, its answer read as JSON or None, the pin of
    the key the server showed). LinkError when it cannot be asked or the
    answer does not read; a refusal is the caller's to judge by its status.
    *connect_timeout*: how long connecting may take (``_connect``); *sni*
    and *away*: a way over the internet (``_routes``)."""
    if not path.startswith("/api/v1/") or len(path) > 2048:
        raise LinkError(BAD_ANSWER)
    conn = _Conn(host, port, pin, timeout, connect_timeout, sni, away)
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    deadline = threading.Timer(max(1.0, timeout) * DEADLINE_TIMES, conn.cut)
    deadline.daemon = True
    deadline.start()
    try:
        conn.request(method, path, body=data, headers=headers)
        r = conn.getresponse()
        raw = r.read(ANSWER_MAX + 1)
        status = int(r.status)
        if conn.was_cut:
            raise LinkError(UNREACHABLE)    # what came before the cut is no answer
    except LinkError:
        raise
    except (socket.timeout, TimeoutError):
        raise LinkError(UNREACHABLE) from None
    except ssl.SSLError:
        raise LinkError(UNREACHABLE) from None
    except (OSError, http.client.HTTPException):
        raise LinkError(UNREACHABLE) from None
    finally:
        deadline.cancel()
        seen = conn.seen
        conn.close()
    if len(raw) > ANSWER_MAX or 300 <= status < 400:
        raise LinkError(BAD_ANSWER, status)
    if not raw:
        return status, None, seen
    try:
        return status, safe_json.loads(raw.decode("utf-8")), seen
    except (ValueError, UnicodeDecodeError):
        raise LinkError(BAD_ANSWER, status) from None


@dataclass(frozen=True)
class _Route:
    """One way to the paired server: an address, its port, the name asked
    for in TLS (the hidden name over the internet) and whether it is one."""
    host: str
    port: int
    sni: str | None = None
    away: bool = False


#: The way that answered last, per server id, and whether it was from away.
_LAST: dict[str, _Route] = {}
_LAST_LOCK = threading.Lock()
#: Where the last request at home landed, per server id: its address and
#: when (``home_peer``) - none once a way from away answered.
_HOME_PEER: dict[str, tuple[str, float]] = {}
#: How long after a request at home its address is still the server's to
#: look up in this computer's neighbour table (core/server_wake.learn).
HOME_PEER_FRESH_S = 60.0
#: While requests go over the internet, how often the pairing's own address
#: is tried first again: back home, the way at home is the one to use.
HOME_AGAIN_S = 300.0
_HOME_TRIED: dict[str, float] = {}


def _routes(paired: Paired) -> list[_Route]:
    """The ways to try, in order: the one that answered last, the pairing's
    own address (the one it moved to at home in its place: ``moved``), then
    what the meeting point gave when it is newer than ``/info``, then what
    ``/info`` named - the home's, then the server's IPv6 and IPv4 on the
    internet with the hidden name."""
    home = _Route(*(moved(paired) or (paired.host, paired.port)))
    out = [home]
    away = paired.away
    if away is not None:
        for kind, host, port in _met_of(paired) + away.addresses:
            r = _Route(host, port) if kind in (HOME, TUNNEL) else _Route(host, port, away.name, True)
            if r not in out:
                out.append(r)
    with _LAST_LOCK:
        last = _LAST.get(paired.sid)
        if last is not None and last.away:
            now = time.monotonic()
            if now - _HOME_TRIED.get(paired.sid, 0.0) >= HOME_AGAIN_S:
                _HOME_TRIED[paired.sid] = now
                last = None             # this once the pairing's own address first
    if last is not None and last in out and out[0] != last:
        out.remove(last)
        out.insert(0, last)
    return out


def _went(paired: Paired, route: _Route) -> None:
    peer = "" if route.away else str(getattr(_LANDED, "peer", "") or "")
    _LANDED.peer = ""
    with _LAST_LOCK:
        if route.away:
            _HOME_PEER.pop(paired.sid, None)
        elif peer:
            _HOME_PEER[paired.sid] = (peer, time.monotonic())
        if _LAST.get(paired.sid) != route:
            _LAST[paired.sid] = route
            if route.away:
                _HOME_TRIED[paired.sid] = time.monotonic()
            log.info("home server: reached %s", "from away" if route.away else "at home")


def where(paired: Paired | None) -> str:
    """How the paired server answered last: ``"away"`` over the internet,
    ``"home"`` at home, ``""`` not yet."""
    if paired is None:
        return ""
    with _LAST_LOCK:
        last = _LAST.get(paired.sid)
    return "" if last is None else ("away" if last.away else "home")


def home_peer(paired: Paired | None, fresh: float = HOME_PEER_FRESH_S) -> str:
    """The address the last request to *paired* landed on at home - its own
    key on the connection -, while that was within *fresh* seconds and no way
    from away answered since; "" else (core/server_wake.learn)."""
    if paired is None:
        return ""
    with _LAST_LOCK:
        got = _HOME_PEER.get(paired.sid)
        last = _LAST.get(paired.sid)
    if got is None or last is None or last.away or time.monotonic() - got[1] > fresh:
        return ""
    return got[0]


def _forget_ways() -> None:
    """The ways learnt so far forgotten (the tests; a pairing forgotten)."""
    with _LAST_LOCK:
        _LAST.clear()
        _HOME_TRIED.clear()
        _HOME_PEER.clear()
    with _MET_LOCK:
        _MET.clear()
        _MET_ASKED.clear()
    with _MOVED_LOCK:
        _MOVED.clear()
        _MOVED_ASKED.clear()


# -- a token the server no longer takes -------------------------------------------------------

#: The tokens (their hashes) a server said it does not know, this run. A
#: revoked token never opens anything again: pairing anew gives another.
_DEAD: set[bytes] = set()


def _token_mark(paired: Paired) -> bytes:
    return hashlib.sha256(paired.token.encode("utf-8")).digest()


def dead(paired: Paired | None) -> bool:
    """Whether the server said it no longer takes this pairing's token
    (GONE): nothing is asked of it with that token again (``request``,
    ``_open``)."""
    return paired is not None and bool(_DEAD) and _token_mark(paired) in _DEAD


def _note_dead(paired: Paired) -> None:
    if not dead(paired):
        _DEAD.add(_token_mark(paired))
        log.info("home server: it no longer knows this computer - not asked again until it is "
                 "paired again")


# -- the server at another address at home (core/server_find.py) ------------------------------

#: At most once in so long the home network is searched for a server none of
#: whose ways answered; the other networks at home (a network split in
#: VLANs: an address at a time) at most every MOVED_ALL_EVERY_S.
MOVED_EVERY_S = 60.0
MOVED_ALL_EVERY_S = 600.0
#: The most answers with this server's id tried in one search.
MOVED_TRIES = 8
#: Where a server now answers, by the pairing's own address: (server id,
#: host, port) -> (host, port).
_MOVED: dict[tuple[str, str, int], tuple[str, int]] = {}
#: When a server was last searched for, and when the other networks too.
_MOVED_ASKED: dict[str, tuple[float, float]] = {}
_MOVED_LOCK = threading.Lock()


def moved(paired: Paired) -> tuple[str, int] | None:
    """The address at home (host, port) the server was found at, with its
    own pinned key, in place of the pairing's; None while it has not moved."""
    with _MOVED_LOCK:
        return _MOVED.get((paired.sid, paired.host, paired.port))


def _seek_moved(paired: Paired) -> threading.Thread | None:
    """No way reached the server: the home network searched for it on a
    thread of its own, never waited for - None when it was less than
    MOVED_EVERY_S ago."""
    now = time.monotonic()
    with _MOVED_LOCK:
        asked, wide = _MOVED_ASKED.get(paired.sid, (-math.inf, -math.inf))
        if now - asked < MOVED_EVERY_S:
            return None
        everywhere = now - wide >= MOVED_ALL_EVERY_S
        _MOVED_ASKED[paired.sid] = (now, now if everywhere else wide)
    t = threading.Thread(target=_look_moved, args=(paired, everywhere),
                         name="home-server-moved", daemon=True)
    try:
        t.start()
    except RuntimeError:                # no thread to be had, or the app is closing
        return None
    return t


def _answering(sid: str, everywhere: bool) -> list[tuple[str, int]]:
    """The home addresses that answer a search as server *sid* - every one
    of them: a stranger's answer hides nobody's."""
    from . import server_find
    others = home_net.configured() if everywhere else ()
    return [(f.host, f.port) for f in server_find.search(unicast=others, only=sid)]


def _look_moved(paired: Paired, everywhere: bool) -> None:
    try:
        tried = moved(paired) or (paired.host, paired.port)
        for host, port in _answering(paired.sid, everywhere)[:MOVED_TRIES]:
            if (host, port) != tried and _try_moved(paired, host, port):
                return
    except Exception as e:  # noqa: BLE001 - looked for again in a while
        log.debug("home server: not searched for at home (%s)", type(e).__name__)


def _try_moved(paired: Paired, host: str, port: int) -> bool:
    """Whether the paired server itself answers at *host*: its pinned key on
    the connection, compared before a byte is sent, then its id in ``/info``
    asked without the token. Only then is the address its new one."""
    try:
        status, answer, _seen = call(host, port, paired.pin, "GET", "/api/v1/info",
                                     connect_timeout=CONNECT_TIMEOUT)
        if status != 200 or read_info(answer)[0] != paired.sid:
            return False
    except LinkError as e:
        log.info("home server: an answer as it at another address not taken (%s)", e.code)
        return False
    with _MOVED_LOCK:
        _MOVED[(paired.sid, paired.host, paired.port)] = (host, port)
    log.info("home server: found at another address at home")
    return True


# -- the meeting point (core/meet.py) ---------------------------------------------------------

#: At most once in so long the meeting point is asked for a server none of
#: whose ways answered - a device at home with the server off asks no more
#: often than that.
MEET_EVERY_S = 600.0
#: What the meeting point gave per server id: the server's time, its addresses.
_MET: dict[str, tuple[int, tuple[tuple[str, str, int], ...]]] = {}
_MET_ASKED: dict[str, float] = {}
_MET_LOCK = threading.Lock()


def _met_of(paired: Paired) -> tuple[tuple[str, str, int], ...]:
    """The addresses the meeting point gave for *paired*, while they are
    newer than what ``/info`` said."""
    away = paired.away
    with _MET_LOCK:
        got = _MET.get(paired.sid)
    if got is None or away is None or got[0] <= away.t:
        return ()
    return got[1]


def _meet(paired: Paired) -> bool:
    """The meeting point asked for this device's slot, when none of the ways
    answered: True when it gave addresses newer than any known and not tried
    yet. Never more often than MEET_EVERY_S per server, never from a
    modified build or in offline mode, never for a pairing without its find
    secret; the blob is sealed for this device alone, and its addresses read
    as ``/info``'s."""
    away = paired.away
    if away is None or not away.find:
        return False
    from . import build_check, meet, offline, sync
    if not build_check.allowed() or offline.on():
        return False
    now = time.monotonic()
    with _MET_LOCK:
        asked = _MET_ASKED.get(paired.sid)
        if asked is not None and now - asked < MEET_EVERY_S:
            return False
        _MET_ASKED[paired.sid] = now
    meet.never_sent(away.find, away.name)
    try:
        blob = meet.get(away.find)
        if blob is None:
            log.info("home server: the meeting point holds nothing for it")
            return False
        t, rows = meet.unseal(away.find, blob)
    except (sync.SyncError, ValueError) as e:
        log.info("home server: the meeting point not read (%s)", getattr(e, "kind", type(e).__name__))
        return False
    addresses = _addresses_of(rows)
    with _MET_LOCK:
        kept = _MET.get(paired.sid)
        if not addresses or t <= max(away.t, kept[0] if kept else 0):
            return False
        _MET[paired.sid] = (t, addresses)
    log.info("home server: the meeting point gave %d of its addresses", len(addresses))
    return addresses != away.addresses and (kept is None or addresses != kept[1])


def _connect_within(route: _Route, many: bool, timeout: float,
                    connect_timeout: float | None) -> float | None:
    """How long connecting on *route* may take: as asked when it is the only
    way; else a home address CONNECT_TIMEOUT at most, the internet
    AWAY_CONNECT_TIMEOUT, so a way that does not answer gives way soon."""
    if not many:
        return connect_timeout
    if route.away:
        return min(timeout, AWAY_CONNECT_TIMEOUT)
    return min(connect_timeout or timeout, CONNECT_TIMEOUT)


def _each_way(paired: Paired, attempt: Any, timeout: float,
              connect_timeout: float | None) -> Any:
    """*attempt(route, connect_timeout)* on each way in turn until one
    connects: its result. A way that made no connection - nothing sent - is
    passed over; when none connected, the meeting point is asked (``_meet``)
    and the new ways it gave are tried too. Then the last's error raised, or
    one that says more than that nothing answered (another key, not a
    dopeIPTV server). ``gone`` - its program is not running - only when the
    home address it answered at last refused the connection, whatever the
    other ways did: one reached by several addresses is not waited for, and
    an address that is another device's by now (away from home, a server
    that got another address) does not say the server has ended."""
    tried: set[_Route] = set()
    said: LinkError | None = None
    last = LinkError(UNREACHABLE)
    silent: LinkError | None = None
    gone = False
    with _LAST_LOCK:
        answered = _LAST.get(paired.sid)    # where it answered last, this run
    for again in (False, True):
        routes = [r for r in _routes(paired) if r not in tried]
        many = len(routes) + len(tried) > 1
        for route in routes:
            tried.add(route)
            try:
                got = attempt(route, _connect_within(route, many, timeout, connect_timeout))
            except LinkError as e:
                if e.detail not in (UNMADE, SILENT):
                    raise
                # Its program is not running only when the address it
                # answered at last refuses (none yet: any at home) - another
                # address that refuses may be another device's.
                if e.gone and not route.away and (answered is None or route == answered):
                    gone = True
                if e.detail == SILENT:
                    silent = e
                if e.code != UNREACHABLE and said is None:
                    said = e
                last = e
                continue
            _went(paired, route)
            return got
        if not again and silent is None:
            _seek_moved(paired)         # on its own thread: this call ends as it would
        if again or not _meet(paired):
            break
    err = said or silent or last
    err.gone = gone and said is None and silent is None
    raise err from None


def request(paired: Paired, method: str, path: str, body: Any = None,
            expected: tuple[int, ...] = (200,), timeout: float = TIMEOUT,
            connect_timeout: float | None = None) -> Any:
    """A request to the paired server with its token, over TLS to its pin
    alone, on the first way that connects (``_routes``): the answer, or
    LinkError for one refused. A token it no longer takes is not sent again
    (``dead``)."""
    if dead(paired):
        raise LinkError(GONE, 401)
    def attempt(route: _Route, within: float | None) -> tuple[int, Any, bytes]:
        return call(route.host, route.port, paired.pin, method, path, paired.token, body,
                    timeout, within, route.sni, route.away)
    status, answer, _seen = _each_way(paired, attempt, timeout, connect_timeout)
    if status not in expected:
        err = error_of(status, answer)
        if err.code == GONE:
            _note_dead(paired)
        raise err
    return answer


# -- pairing --------------------------------------------------------------------------------------

def read_away(remote: Any) -> Away | None:
    """What ``/info``'s ``remote`` says of reaching the server from away,
    read as from outside: None while it is off on the server or names no
    hidden name; else its name and each address of a known kind - a literal
    address alone (nothing looked up), a home one only at home, one on the
    internet only on the internet and of its own family, its port in range -,
    at most AWAY_MAX."""
    d = _dict(remote)
    if d.get("on") is not True:
        return None
    return _away_of(d)


def _secret_away(away: Away) -> None:
    """The hidden name and the find secret kept from the log, and from
    dopeiptv.org readable (core/meet.never_sent)."""
    register_secrets(away.name, *([away.find.hex()] if away.find else []))
    if away.find:
        from . import meet
        meet.never_sent(away.find, away.name)


def _away_of(d: Any) -> Away | None:
    """An ``Away`` from a dict of ``name`` and ``addresses`` (``/info``'s
    or what was kept), every field checked; None for one without its name."""
    d = _dict(d)
    name = d.get("name")
    if not (isinstance(name, str) and _NAME.fullmatch(name)):
        return None
    find_hex, t = d.get("find"), _whole(d.get("t"), 1, 1 << 40)
    find = bytes.fromhex(find_hex) if isinstance(find_hex, str) and _FIND.fullmatch(find_hex) \
        else b""
    return Away(name, _addresses_of(d.get("addresses")), find, t or 0)


def _addresses_of(rows: Any) -> tuple[tuple[str, str, int], ...]:
    """The server's addresses of *rows* (``/info``'s, what was kept, a
    meeting point's blob), each read as from outside."""
    out: list[tuple[str, str, int]] = []
    for row in rows[:32] if isinstance(rows, list) else ():
        if len(out) >= AWAY_MAX:
            break
        if not isinstance(row, dict):
            continue
        kind, host, port = row.get("kind"), row.get("host"), _whole(row.get("port"), 1, 65535)
        if kind not in AWAY_KINDS or not isinstance(host, str) or port is None \
                or not 2 <= len(host) <= 45:
            continue
        host = host.strip().lower()
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            continue
        if kind in (HOME, TUNNEL):
            ok = home_gate.at_home(host)
        else:
            ok = ip.version == (6 if kind == IPV6 else 4) and remote_find.outside_address(host)
        if ok and (kind, str(ip), port) not in out:
            out.append((kind, str(ip), port))
    return tuple(out)


def learn(paired: Paired, timeout: float = TIMEOUT) -> Paired:
    """``GET /api/v1/info`` with the token: the pairing with what the server
    says now of reaching it from away (``read_away``), of what this
    computer may do there (``read_rights``: they are changed on the server,
    long after the pairing) and of its name (its admin renames it on the
    server's page) - the very pairing when nothing changed. LinkError as
    ``request``'s, WRONG_SERVER for an answer of another server's id."""
    answer = request(paired, "GET", "/api/v1/info", timeout=timeout)
    sid, name = read_info(answer)
    if sid != paired.sid:
        raise LinkError(WRONG_SERVER)
    away = read_away(_dict(answer).get("remote"))
    if away is not None:
        _secret_away(away)
    scopes, kids = read_rights(_dict(answer).get("device"), paired)
    if away == paired.away and (scopes, kids) == (paired.scopes, paired.kids) \
            and name == paired.name:
        return paired
    return replace(paired, name=name, away=away, scopes=scopes, kids=kids)


def read_rights(device: Any, paired: Paired) -> tuple[tuple[str, ...], bool]:
    """(scopes, kids) as ``/info``'s ``device`` says them of this pairing's
    own device, read as ``pair`` reads them - a child's device watches and
    no more. The pairing's own for an answer that names another device, no
    device, or no scope this computer could hold; a child's stays a child's
    unless the answer says otherwise in so many words."""
    doc = _dict(device)
    if doc.get("id") != paired.device:
        return paired.scopes, paired.kids
    scopes = sd.clean_scopes(doc.get("scopes"))
    kids = doc["kids"] if isinstance(doc.get("kids"), bool) else paired.kids
    if kids:
        scopes = ("watch",) if scopes else ()
    if not scopes:
        return paired.scopes, paired.kids
    return scopes, kids


def same_pairing(a: Paired, b: Paired) -> bool:
    """Whether *a* and *b* are one pairing - the same server, device, token,
    and key -, whatever each says this computer may do there, whatever the
    server is called and at whichever address."""
    return replace(a, scopes=b.scopes, kids=b.kids) == b


def read_info(answer: Any) -> tuple[str, str]:
    """(server id, name) of ``GET /api/v1/info``; LinkError(NOT_SERVER) for
    an answer that is no dopeIPTV server's."""
    srv = _dict(_dict(answer).get("server"))
    sid = srv.get("id")
    if not (isinstance(sid, str) and _SID.fullmatch(sid)):
        raise LinkError(NOT_SERVER)
    return sid, text(srv.get("name"), sd.NAME_MAX) or "dopeIPTV"


def pair(address: Any, code: Any, name: Any, kind: str = "desktop",
         rounds: int = sp.ROUNDS) -> Paired:
    """Pair this computer with the server at *address* by its *code*:
    section 7.2, the server's proof checked over the key this connection
    showed before anything of its answer is kept. The pairing, its pin and
    token; LinkError for every way it does not."""
    host, port = parse_address(address)
    try:
        sp.raw_code(str(code or ""))
    except sp.PairError:
        raise LinkError(CODE) from None
    status, info, seen = call(host, port, None, "GET", "/api/v1/info")
    if status in (429, 503):
        raise LinkError(BUSY, status)   # it asks to be left alone a while, or is starting
    if status != 200:
        raise LinkError(NOT_SERVER, status)
    sid, server_name = read_info(info)
    device = {"name": sd.clean_name(name, "dopeIPTV"), "kind": sd.clean_kind(kind)}
    sid_raw = bytes.fromhex(sid)
    body, k_server, n_d = sp.device_request(str(code), sid_raw, seen, device, rounds=rounds)
    status, answer, _again = call(host, port, seen, "POST", "/api/v1/pair", body=body,
                                  timeout=PAIR_TIMEOUT)
    if status != 201:
        raise error_of(status, answer, token=False)
    if not sp.answer_ok(k_server, seen, sid_raw, n_d, answer):
        log.warning("home server: the answer at %s did not prove the code - not paired", host)
        raise LinkError(WRONG_SERVER)
    token, did = answer.get("token"), answer.get("device_id")
    if not sd.token_form(token) or not (isinstance(did, str) and _DEV.fullmatch(did)):
        raise LinkError(BAD_ANSWER)
    register_secrets(token)
    scopes = sd.clean_scopes(answer.get("scopes"))
    kids = answer.get("kids") is True
    if kids:
        scopes = ("watch",) if scopes else ()
    if not scopes:
        raise LinkError(BAD_ANSWER)
    log.info("home server: paired with %s (%s)", host, ", ".join(scopes))
    with _MOVED_LOCK:
        _MOVED.pop((sid, host, port), None)     # it answers there itself
    return Paired(sid, server_name, host, port, seen, did, scopes, kids, token)


# -- kept in the settings -----------------------------------------------------------------------

def load(settings: Any) -> Paired | None:
    """The pairing the settings hold, every field checked; None for none
    or one that does not read (as if never paired)."""
    import base64
    raw = settings.value(K_PAIRED, "")
    token = settings.value(K_TOKEN, "")
    if not isinstance(raw, str) or not raw or len(raw) > STORED_MAX or not sd.token_form(token):
        return None
    try:
        doc = safe_json.loads(raw)
    except ValueError:
        return None
    if not isinstance(doc, dict):
        return None
    sid, pin, did = doc.get("id"), doc.get("pin"), doc.get("device")
    host, port = doc.get("host"), _whole(doc.get("port"), 1, 65535)
    if not (isinstance(sid, str) and _SID.fullmatch(sid) and isinstance(pin, str)
            and _PIN.fullmatch(pin) and isinstance(did, str) and _DEV.fullmatch(did)
            and isinstance(host, str) and port is not None):
        return None
    try:
        h, _p = parse_address(f"[{host}]" if ":" in host else host)
    except LinkError:
        return None
    scopes = sd.clean_scopes(doc.get("scopes"))
    kids = doc.get("kids") is True
    if kids:
        scopes = ("watch",) if scopes else ()
    if not scopes:
        return None
    register_secrets(token)
    away = _away_of(doc.get("away")) if doc.get("away") is not None else None
    if away is not None:
        _secret_away(away)
    return Paired(sid, text(doc.get("name"), sd.NAME_MAX) or "dopeIPTV", h, port,
                  base64.b64decode(pin[7:]), did, scopes, kids, str(token), away)


def save(settings: Any, paired: Paired) -> None:
    settings.setValue(K_PAIRED, json.dumps(paired.stored(), separators=(",", ":")))
    settings.setValue(K_TOKEN, paired.token)


def forget(settings: Any) -> None:
    for key in (K_PAIRED, K_TOKEN, K_SOURCES, K_WAKE):
        settings.remove(key)
    _forget_ways()


def record_here(settings: Any) -> bool:
    """Whether a served source's recordings go to the server (on unless
    turned off)."""
    return str(settings.value(K_RECORD, "true")).lower() not in ("false", "0")


def watch_here(settings: Any) -> bool:
    """Whether a served source's live channels play through the server (on
    unless turned off)."""
    return str(settings.value(K_WATCH, "true")).lower() not in ("false", "0")


# -- what the server answers, read as from outside --------------------------------------------

@dataclass(frozen=True)
class Watching:
    """One active channel. Devices are display names, never addresses."""
    name: str = ""
    viewers: int = 0
    private: bool = False
    devices: tuple[str, ...] = ()
    source: str = ""
    stream: str = ""
    shared: bool = False
    follow: str = ""
    joinable: bool = True
    programme: str = ""
    version: int = field(default=0, compare=False)
    media: str = ""
    fmt: str = ""
    position: float = field(default=0, compare=False)
    seek: int = field(default=0, compare=False)
    indexed: bool = field(default=False, compare=False)
    media_source: str = ""
    media_id: str = ""
    series_id: str = ""


@dataclass(frozen=True)
class Status:
    total: int = 0
    in_use: int = 0
    #: (title, channel, state, start, private) of what records and is to come.
    now: tuple[tuple[str, str, str, int, bool], ...] = ()
    next: tuple[tuple[str, str, str, int, bool], ...] = ()
    more: int = 0
    channels: tuple[Watching, ...] = ()
    free: int | None = None
    disk_total: int | None = None
    window_idle: bool = False
    #: The window's version as ``/host`` gave it (0: none said). It grows
    #: with every change there, one this device is told nothing of too.
    window_version: int = 0


def _dict(v: Any) -> dict:
    return v if isinstance(v, dict) else {}


def _rows(v: Any, most: int = 500) -> list[dict]:
    return [r for r in v[:most] if isinstance(r, dict)] if isinstance(v, list) else []


def read_status(answer: Any) -> Status:
    """``GET /api/v1/status``; LinkError(BAD_ANSWER) for no object."""
    if not isinstance(answer, dict):
        raise LinkError(BAD_ANSWER)
    tuners = _dict(answer.get("tuners"))
    recs = _dict(answer.get("recordings"))

    def rec_rows(v: Any) -> tuple[tuple[str, str, str, int, bool], ...]:
        out = []
        for r in _rows(v, 50):
            private = r.get("private") is True
            state = r.get("state") if r.get("state") in JOB_STATES else "scheduled"
            out.append(("" if private else text(r.get("title")),
                        "" if private else text(r.get("channel")), str(state),
                        _whole(r.get("start"), 0, 10 ** 11) or 0, private))
        return tuple(out)
    chans = []
    for c in _rows(answer.get("channels"), 100):
        if c.get("private") is True:
            chans.append(Watching(private=True))
            continue
        viewers = _whole(c.get("viewers"), 0, 10 ** 4) or 0
        names = c.get("devices")
        devices = tuple(name for v in names[:min(viewers, 32)]
                        if (name := text(v, sd.NAME_MAX))) if isinstance(names, list) else ()
        source, stream = c.get("source"), c.get("stream")
        follow = c.get("follow")
        if type(stream) is int:
            stream = str(stream)
        chans.append(Watching(
            text(c.get("name")), viewers, False, devices,
            source if isinstance(source, str) and _ID.fullmatch(source) else "",
            stream if isinstance(stream, str) and re.fullmatch(r"[0-9A-Za-z._:-]{1,64}", stream)
            else "", c.get("shared") is True,
            follow if isinstance(follow, str) and re.fullmatch(r"[a-f0-9]{24}", follow) else ""))
    disk = _dict(_dict(answer.get("disk")).get("recordings"))
    return Status(total=_whole(tuners.get("total"), 0, 10 ** 4) or 0,
                  in_use=_whole(tuners.get("in_use"), 0, 10 ** 4) or 0,
                  now=rec_rows(recs.get("now")), next=rec_rows(recs.get("next")),
                  more=_whole(recs.get("more"), 0, 10 ** 6) or 0, channels=tuple(chans),
                  free=_whole(disk.get("free")), disk_total=_whole(disk.get("total")))


@dataclass(frozen=True)
class Device:
    id: str
    name: str
    kind: str
    scopes: tuple[str, ...]
    kids: bool
    seen: str
    #: Whether its app may keep files; None from a server too old to say.
    download: bool | None = None


def read_devices(answer: Any) -> tuple[list[Device], str | None]:
    """A page of ``GET /api/v1/devices``: the devices and the next cursor."""
    if not isinstance(answer, dict):
        raise LinkError(BAD_ANSWER)
    out = []
    for d in _rows(answer.get("items")):
        did = d.get("id")
        if not (isinstance(did, str) and _DEV.fullmatch(did)):
            continue
        seen = d.get("seen")
        out.append(Device(did, text(d.get("name"), sd.NAME_MAX) or "Device",
                          sd.clean_kind(d.get("kind")), sd.clean_scopes(d.get("scopes")),
                          d.get("kids") is True,
                          seen if isinstance(seen, str) and re.fullmatch(r"\d{4}-\d\d-\d\d", seen)
                          else "",
                          d["download"] if isinstance(d.get("download"), bool) else None))
    return out, _cursor(answer)


def _cursor(answer: dict) -> str | None:
    nxt = answer.get("next")
    return nxt if isinstance(nxt, str) and _CURSOR.fullmatch(nxt) else None


def read_sources(answer: Any) -> list[tuple[str, str]]:
    """``GET /api/v1/sources``: (id, name) of each served source."""
    out = []
    for s in _rows(_dict(answer).get("items"), 200):
        sid = s.get("id")
        if isinstance(sid, str) and _ID.fullmatch(sid):
            out.append((sid, text(s.get("name"), sd.NAME_MAX)))
    return out


@dataclass(frozen=True)
class Recording:
    id: str
    title: str
    channel: str
    start: int
    length: int | None
    size: int
    format: str
    folder: str
    #: Hidden from the other devices: told an admin alone, None else.
    hidden: bool | None = None


def read_recordings(answer: Any) -> tuple[list[Recording], str | None]:
    """A page of ``GET /api/v1/recordings``: the recordings and the next cursor."""
    if not isinstance(answer, dict):
        raise LinkError(BAD_ANSWER)
    out = []
    for r in _rows(answer.get("items")):
        rid, fmt = r.get("id"), r.get("format")
        if not (isinstance(rid, str) and _RID.fullmatch(rid)) or fmt not in FORMATS:
            continue
        out.append(Recording(rid, text(r.get("title")) or rid, text(r.get("channel")),
                             _whole(r.get("start"), 0, 10 ** 11) or 0,
                             _whole(r.get("length"), 0, 10 ** 7), _whole(r.get("size")) or 0,
                             str(fmt), text(r.get("folder"), 255),
                             r["hidden"] if isinstance(r.get("hidden"), bool) else None))
    return out, _cursor(answer)


@dataclass(frozen=True)
class Job:
    id: str
    title: str
    channel: str
    start: int
    stop: int | None
    state: str
    private: bool
    #: Why it failed or was cancelled, the recorder's own word (the
    #: window says it in words: mw_recording.rec_reason); "" for none.
    error: str = ""


def read_job(answer: Any) -> Job:
    """A job as ``POST /api/v1/jobs`` answers it."""
    j = _dict(answer)
    jid = j.get("id")
    if not (isinstance(jid, str) and _ID.fullmatch(jid)):
        raise LinkError(BAD_ANSWER)
    private = j.get("private") is True
    state = j.get("state") if j.get("state") in JOB_STATES else "scheduled"
    return Job(jid, "" if private else text(j.get("title")),
               "" if private else text(j.get("channel")),
               _whole(j.get("start"), 0, 10 ** 11) or 0, _whole(j.get("stop"), 0, 10 ** 11),
               str(state), private, "" if private else text(j.get("error"), 64))


def read_jobs(answer: Any) -> list[Job]:
    """``GET /api/v1/jobs``: what the server records, waits for, is to
    come and has done, as it lets this device see them - a row it cannot
    read left out; LinkError(BAD_ANSWER) for no object."""
    if not isinstance(answer, dict):
        raise LinkError(BAD_ANSWER)
    out = []
    for r in _rows(answer.get("items")):
        try:
            out.append(read_job(r))
        except LinkError:
            continue
    return out


# -- what the window asks ------------------------------------------------------------------------

def status(paired: Paired) -> Status:
    return read_status(request(paired, "GET", "/api/v1/status"))


def host_channel(paired: Paired) -> Watching | None:
    """The hosting window may be playing before any device has joined it."""
    got = request(paired, "GET", "/api/v1/host", timeout=5, connect_timeout=CONNECT_TIMEOUT)
    return _host_channel(got)


def host_playback(paired: Paired) -> Watching | None:
    """The host player alone. A failed look must never mean Stop."""
    got = request(paired, "GET", "/api/v1/host", timeout=5, connect_timeout=CONNECT_TIMEOUT)
    if not isinstance(got, dict) or got.get("window") is not True or "playing" not in got:
        raise LinkError(UNREACHABLE)
    return _host_item(got)


def _host_channel(got: Any) -> Watching | None:
    if not isinstance(got, dict) or got.get("window") is not True:
        return None
    item = _dict(got.get("playing"))
    if item.get("private"):
        return None
    row, = read_status({"channels": [{"name": _dict(item.get("channel")).get("name"),
                                     "source": item.get("source"), "stream": item.get("stream"),
                                     "shared": True}]}).channels
    if not row.name or not row.stream or not row.source:
        return None
    return replace(row, follow="host", joinable=item.get("shared") is True,
                   version=_whole(got.get("version"), 1, 2 ** 53) or 0,
                   programme=text(_dict(item.get("now")).get("title")))


_MOVIE = re.compile(r"m_[0-9a-f]{24}")


def _host_item(got: Any) -> Watching | None:
    live = _host_channel(got)
    if live or not isinstance(got, dict) or got.get("window") is not True:
        return live
    item = _dict(got.get("media"))
    kind, fmt = item.get("kind"), str(item.get("format") or "")
    title = text(item.get("name"))
    if not title or kind not in ("film", "episode") or item.get("private"):
        return None
    key = str(item.get("id") or "")
    allowed = ((_MOVIE.fullmatch(key) and fmt in ("mp4", "mkv"))
               or (_LID.fullmatch(key) and isinstance(fmt, str) and fmt in LIB_FORMATS))
    position = item.get("position")
    seek = item.get("seek")
    if type(seek) is not int or not 0 <= seek <= 2**31 - 1:
        seek = 0
    if not isinstance(position, (int, float)) or isinstance(position, bool) or not 0 <= position <= 604800:
        position = seek = 0
    source, ident, series = (str(item.get(k) or "") for k in ("source", "stream", "series"))
    if not (allowed and _MOVIE.fullmatch(key) and _ID.fullmatch(source)
            and re.fullmatch("[0-9]{1,18}", ident)
            and (kind == "film" or re.fullmatch("[0-9]{1,18}", series))):
        source = ident = series = ""
    return Watching(name=title, stream=key if allowed else "media", shared=True,
                    version=_whole(got.get("version"), 1, 2 ** 53) or 0,
                    media_source=source, media_id=ident, series_id=series if kind == "episode" else "",
                    media=kind, fmt=fmt if allowed else "", position=float(position), seek=seek,
                    joinable=bool(allowed), programme=text(item.get("episode")),
                    indexed=item.get("indexed") is True)


def activity(paired: Paired) -> Status:
    """One read for the idle player, independent of recording and disk status."""
    if paired.kids:
        return Status()
    try:
        got = request(paired, "GET", "/api/v1/host?activity=1", timeout=5, connect_timeout=CONNECT_TIMEOUT)
    except LinkError as e:
        if e.code != NOT_FOUND:
            raise
        return status(paired)
    host = _host_item(got)
    if isinstance(got, dict) and isinstance(got.get("channels"), list):
        idle = (got.get("window") is True and "playing" in got and got["playing"] is None
                and got.get("media") is None)
        return replace(_with_host(read_status(got), host), window_idle=idle,
                       window_version=_whole(got.get("version"), 1, 2 ** 53) or 0)
    # Older servers ignore the query or have no window at all.
    return _with_host(status(paired), host)


def watching(paired: Paired) -> Status:
    """One row per broadcast, including the host's own player when available."""
    st = status(paired)
    if paired.kids:
        return replace(st, channels=())
    try:
        host = _host_item(request(paired, "GET", "/api/v1/host"))
    except LinkError:
        host = None                 # older servers may lack /host
    return _with_host(st, host)


def _with_host(st: Status, host: Watching | None) -> Status:
    if host is None:
        return st
    rows = []
    for row in st.channels:
        if (row.source, row.stream) == (host.source, host.stream):
            host = replace(host, devices=row.devices, viewers=row.viewers)
        else:
            rows.append(row)
    return replace(st, channels=(host, *rows))


def stop_host_channel(paired: Paired, expected: Watching) -> None:
    """A right click can outlive a channel change on another device."""
    if paired.kids or not paired.may("control"):
        raise LinkError(SCOPE)
    if expected.private or expected.follow != "host" or not expected.source or not expected.stream:
        raise LinkError(CONFLICT)
    now = host_channel(paired)
    if (not now or (now.source, now.stream) != (expected.source, expected.stream)
            or (expected.version and expected.version != now.version)):
        raise LinkError(CONFLICT)
    stop_on_host(paired, now.version)


def stop_host_media(paired: Paired, expected: Watching) -> None:
    """Recheck the joined buffer after the user confirmed, then compare and stop."""
    if paired.kids or not paired.may("control"):
        raise LinkError(SCOPE)
    if not expected.media or not expected.joinable or not expected.version:
        raise LinkError(CONFLICT)
    now = _host_item(request(paired, "GET", "/api/v1/host"))
    if (not now or not now.joinable or now.media != expected.media or now.stream != expected.stream
            or (expected.stream.startswith("l_") and now.version != expected.version)):
        raise LinkError(CONFLICT)
    stop_on_host(paired, now.version)


def stop_on_host(paired: Paired, version: int) -> None:
    """Stop only the hosting player's picture, leaving the server running."""
    if paired.kids or not paired.may("control"):
        raise LinkError(SCOPE)
    if version <= 0:
        raise LinkError(CONFLICT)
    got = request(paired, "POST", f"/api/v1/host/stop?if_version={version}")
    if (not isinstance(got, dict) or got.get("window") is not True
            or got.get("playing") is not None or got.get("media") is not None):
        raise LinkError(CONFLICT)


def seek_on_host(paired: Paired, ident: str, seconds: float) -> None:
    """Move the film or episode the hosting player plays from buffer
    *ident* - the one this device follows - to *seconds*. Everyone who
    follows it follows the player's own seek, this device too."""
    if paired.kids or not paired.may("control"):
        raise LinkError(SCOPE)
    if not _MOVIE.fullmatch(ident) or not 0 <= seconds <= 604800:
        raise LinkError(INVALID)
    request(paired, "POST", "/api/v1/host/seek", {"id": ident, "position": round(float(seconds), 1)},
            timeout=5, connect_timeout=CONNECT_TIMEOUT)


def play_on_host(paired: Paired, source: str, stream: str, answers: list[dict],
                 *, version: int = 0, idle: bool = False, media: str = "", series: str = "") -> Watching | None:
    """Change the hosting window's playback. Questions return as 409 with their choices."""
    if paired.kids or not paired.may("control"):
        raise LinkError(SCOPE)
    body: dict[str, Any] = {"source": source, "stream": stream}
    if media == "film":
        body = {"source": source, "film": stream}
    elif media == "episode":
        body = {"source": source, "series": series, "episode": stream}
    elif media:
        raise LinkError(INVALID)
    if answers:
        body["answers"] = answers
    guard = "?if_idle=1" if idle else (f"?if_version={version}" if version else "")
    return _host_item(request(paired, "POST", "/api/v1/host/play" + guard, body,
                              timeout=CHANGE_TIMEOUT))


def _pages(paired: Paired, path: str, read: Any, most: int = PAGES_MAX) -> list[Any]:
    """Every page of a list, at most *most* (PAGES_MAX; the music's own,
    core/server_songs.py); a list that changed while it was read (410, its
    cursor's version gone) read once more from its start."""
    for attempt in range(2):
        items: list[Any] = []
        cursor: str | None = ""
        try:
            for _ in range(max(1, most)):
                sep = "&" if "?" in path else "?"
                got, cursor = read(request(paired, "GET", f"{path}{sep}limit=500"
                                           + (f"&cursor={cursor}" if cursor else "")))
                items += got
                if not cursor:
                    break
            return items
        except LinkError as e:
            if e.status != 410 or attempt:
                raise
    return []


def devices(paired: Paired) -> list[Device]:
    return _pages(paired, "/api/v1/devices", read_devices)


def match_live_account(paired: Paired, tag: str) -> tuple[set[str], set[str]]:
    """Sources with identifiable accounts and the subset matching this device."""
    try:
        got = request(paired, "POST", "/api/v1/sources/match", {"account": tag},
                      timeout=5, connect_timeout=CONNECT_TIMEOUT)
    except LinkError as e:
        if e.code == NOT_FOUND:  # Older servers have no comparison endpoint.
            return set(), set()
        raise

    def ids(key: str) -> set[str]:
        values = _dict(got).get(key)
        if not isinstance(values, list) or len(values) > 200 or not all(
                isinstance(v, str) and _ID.fullmatch(v) for v in values):
            raise LinkError(BAD_ANSWER)
        return set(values)
    known, matches = ids("known"), ids("matches")
    if not matches <= known:
        raise LinkError(BAD_ANSWER)
    return known, matches


def sources(paired: Paired) -> list[tuple[str, str]]:
    return read_sources(request(paired, "GET", "/api/v1/sources"))


def recordings(paired: Paired) -> list[Recording]:
    return _pages(paired, "/api/v1/recordings", read_recordings)


@dataclass(frozen=True)
class VirtualSlot:
    """Local clock times for the guide. The relay uses the original server
    timestamp in ident, never an address or a file name from the guide."""
    ident: str
    title: str
    fmt: str
    start: float
    end: float


@dataclass(frozen=True)
class VirtualChannel:
    uid: str
    name: str
    slots: tuple[VirtualSlot, ...]

    def guide(self, now: float) -> list[VirtualSlot]:
        return [s for s in self.slots if s.end > now] if self.slots[0].start <= now else []


def read_virtual(answer: Any, sid: str, now: float) -> list[VirtualChannel]:
    """Read a small consecutive schedule, starting at the server's *now*.
    A bad clock, gap or overlap must never become an immediate replay loop."""
    from .virtual_channels import EXTENSIONS, MAX_CHANNELS

    def timestamp(value: Any) -> float | None:
        if type(value) not in (int, float):
            return None
        return num.number(value, lo=0, hi=32503680000)

    clock = timestamp(_dict(answer).get("now"))
    rows = _dict(answer).get("items")
    if clock is None or not isinstance(rows, list) or len(rows) > MAX_CHANNELS:
        raise LinkError(BAD_ANSWER)
    delta = now - clock
    result: list[VirtualChannel] = []
    seen: set[str] = set()
    for row in rows:
        ident, name = _dict(row).get("id"), text(_dict(row).get("name"), 60)
        guide = _dict(row).get("guide")
        if (not isinstance(ident, str) or not _SID.fullmatch(ident) or ident in seen
                or not name or not isinstance(guide, list) or not 1 <= len(guide) <= 12):
            raise LinkError(BAD_ANSWER)
        seen.add(ident)
        slots: list[VirtualSlot] = []
        previous = None
        for item in guide:
            slot = _dict(item)
            title, fmt = text(slot.get("title")), slot.get("fmt")
            start, end = timestamp(slot.get("start")), timestamp(slot.get("end"))
            if (not title or not isinstance(fmt, str) or "." + fmt not in EXTENSIONS
                    or start is None or end is None or not 1 <= end - start <= 7 * 86400
                    or (previous is None and not start <= clock < end)
                    or (previous is not None and previous != start)):
                raise LinkError(BAD_ANSWER)
            key = f"v_{ident}_{round(start * 1000)}"
            slots.append(VirtualSlot(key, title, fmt, start + delta, end + delta))
            previous = end
        result.append(VirtualChannel(f"server:{sid}:{ident}", name, tuple(slots)))
    return result


def virtual_channels(paired: Paired) -> list[VirtualChannel]:
    if paired.kids or not paired.may("watch"):
        raise LinkError(SCOPE)
    answer = request(paired, "GET", "/api/v1/virtual", connect_timeout=CONNECT_TIMEOUT)
    return read_virtual(answer, paired.sid, time.time())


def open_virtual(paired: Paired, ident: str, range_header: str = "",
                 method: str = "GET") -> tuple[int, dict[str, str], Any, Any]:
    if paired.kids or not paired.may("watch"):
        raise LinkError(SCOPE)
    if method not in ("GET", "HEAD") or not re.fullmatch(r"v_[0-9a-f]{32}_[0-9]{1,14}", ident):
        raise LinkError(NOT_FOUND)
    _, uid, start = ident.split("_")
    return _open(paired, f"/api/v1/virtual/{uid}/{start}", range_header, method,
                 connect_timeout=CONNECT_TIMEOUT)


@dataclass(frozen=True)
class LibItem:
    """A file of the server's library as it tells it: never a path."""
    id: str
    kind: str
    name: str
    year: str
    size: int
    format: str
    poster: bool
    added: int = 0
    series: str = ""
    season: int = 0
    episode: int = 0
    collection: str = ""


@dataclass(frozen=True)
class LibSeries:
    id: str
    name: str
    seasons: int
    episodes: int
    poster: bool
    added: int = 0


def _lib_item(r: dict) -> LibItem | None:
    lid, fmt = r.get("id"), r.get("format")
    if not (isinstance(lid, str) and _LID.fullmatch(lid)) or fmt not in LIB_FORMATS:
        return None
    kind = r.get("kind") if r.get("kind") in ("film", "episode", "video") else "video"
    year = r.get("year")
    sid = r.get("series")
    return LibItem(lid, str(kind), text(r.get("name")) or lid,
                   year if isinstance(year, str) and re.fullmatch(r"\d{4}", year) else "",
                   _whole(r.get("size")) or 0, str(fmt), bool(r.get("poster")),
                   _whole(r.get("added"), 0, 10 ** 11) or 0,
                   sid if isinstance(sid, str) and _LSID.fullmatch(sid) else "",
                   _whole(r.get("season"), 0, 9999) or 0, _whole(r.get("episode"), 0, 99999) or 0,
                   text(r.get("collection")))


def read_lib_items(answer: Any) -> tuple[list[LibItem], str | None]:
    """A page of ``GET /api/v1/library/films`` or ``videos``."""
    if not isinstance(answer, dict):
        raise LinkError(BAD_ANSWER)
    return [x for x in (_lib_item(r) for r in _rows(answer.get("items"))) if x], _cursor(answer)


def read_lib_series(answer: Any) -> tuple[list[LibSeries], str | None]:
    """A page of ``GET /api/v1/library/series``."""
    if not isinstance(answer, dict):
        raise LinkError(BAD_ANSWER)
    out = []
    for r in _rows(answer.get("items")):
        sid = r.get("id")
        if not (isinstance(sid, str) and _LSID.fullmatch(sid)):
            continue
        out.append(LibSeries(sid, text(r.get("name")) or sid, _whole(r.get("seasons"), 0, 9999) or 0,
                             _whole(r.get("episodes"), 0, 99999) or 0, bool(r.get("poster")),
                             _whole(r.get("added"), 0, 10 ** 11) or 0))
    return out, _cursor(answer)


def read_lib_episodes(answer: Any) -> list[LibItem]:
    """``GET /api/v1/library/series/<id>``'s episodes, in their seasons' order."""
    seasons = _dict(answer).get("seasons_list")
    out: list[LibItem] = []
    for season in _rows(seasons, most=200):
        for r in _rows(season.get("episodes"), most=2000):
            it = _lib_item(r)
            if it is not None:
                out.append(it)
    return out


def library(paired: Paired) -> tuple[bool, list[LibItem], list[LibSeries], list[LibItem]]:
    """The server's library as this device sees it: (whether anything is
    shared, its films, series and other videos, each by name)."""
    top = _dict(request(paired, "GET", "/api/v1/library"))
    if top.get("on") is not True:
        return False, [], [], []
    films = _pages(paired, "/api/v1/library/films?sort=name", read_lib_items)
    series = _pages(paired, "/api/v1/library/series?sort=name", read_lib_series)
    videos = _pages(paired, "/api/v1/library/videos?sort=name", read_lib_items)
    return True, films, series, videos


def library_episodes(paired: Paired, sid: str) -> list[LibItem]:
    if not _LSID.fullmatch(sid or ""):
        raise LinkError(NOT_FOUND)
    return read_lib_episodes(request(paired, "GET", f"/api/v1/library/series/{sid}"))


def hide_recording(paired: Paired, rid: str, hidden: bool) -> None:
    """A recording on the server hidden from every device but an admin's, or
    shown again (``admin``)."""
    request(paired, "PATCH", f"/api/v1/recordings/{rid}", {"hidden": bool(hidden)})


def delete_recording(paired: Paired, rid: str) -> None:
    if not _RID.fullmatch(rid or ""):
        raise LinkError(NOT_FOUND)
    request(paired, "DELETE", f"/api/v1/recordings/{rid}", expected=(204,))


def jobs(paired: Paired) -> list[Job]:
    """What the server records, waits for and is to come, and what it
    did (``watch``)."""
    return read_jobs(request(paired, "GET", "/api/v1/jobs"))


def cancel_job(paired: Paired, jid: str) -> None:
    """A job on the server cancelled - one that records stopped there, one
    done taken off its list (``record``)."""
    if not _ID.fullmatch(jid or ""):
        raise LinkError(NOT_FOUND)
    request(paired, "DELETE", f"/api/v1/jobs/{jid}", expected=(204,))


def change_job(paired: Paired, jid: str, start: int, stop: int) -> Job:
    """A recording still to come on the server given new times, as given
    (``record``)."""
    if not _ID.fullmatch(jid or ""):
        raise LinkError(NOT_FOUND)
    return read_job(request(paired, "PATCH", f"/api/v1/jobs/{jid}",
                            {"start": int(start), "stop": int(stop)}))


def add_job(paired: Paired, source: str, stream: str, title: str, start: int, stop: int,
            programme: bool = False, channel: str = "") -> Job:
    """A recording on the server: of a programme from *start* to *stop*
    (padded there, as its Settings > Recording says), else those times.
    *channel*, the channel's name here: the server refuses one it knows by
    another (a source's legacy "default" id may be another provider there)."""
    body: dict[str, Any] = {"source": source, "stream": str(stream), "title": title}
    if channel:
        body["channel_name"] = channel[:200]
    if programme:
        body["programme"] = {"start": int(start), "stop": int(stop)}
    else:
        body.update(start=int(start), stop=int(stop))
    return read_job(request(paired, "POST", "/api/v1/jobs", body, expected=(201,)))


def add_rule(paired: Paired, source: str, kind: str, words: str, stream: str | None,
             new_only: bool = False, channel: str = "", *, try_another: bool | None = None) -> str:
    """A series rule on the server (record): its id. *channel*, the channel's
    name here, as for add_job."""
    given: dict[str, Any] | None = None
    if stream:
        given = {"stream": str(stream)}
        if channel:
            given["name"] = channel[:200]
    body: dict[str, Any] = {"source": source, "kind": kind, "text": words, "action": "record",
                            "new_only": bool(new_only), "channel": given}
    if type(try_another) is bool and new_only is True:
        body["try_another"] = try_another
    got = _dict(request(paired, "POST", "/api/v1/rules", body, expected=(201,)))
    rid = got.get("id")
    if not (isinstance(rid, str) and _ID.fullmatch(rid)):
        raise LinkError(BAD_ANSWER)
    return rid


def revoke_self(paired: Paired) -> None:
    """This computer's device taken away on the server (Forget, Pair again)."""
    request(paired, "DELETE", f"/api/v1/devices/{paired.device}", expected=(204, 404))
    _DEAD.add(_token_mark(paired))      # an ask of it on its way sends it no more


def open_file(paired: Paired, rid: str, range_header: str = "",
              method: str = "GET") -> tuple[int, dict[str, str], Any, Any]:
    """A recording's file from the pinned server (the relay's way): (status,
    its headers, the response to read from, the connection to close)."""
    if not _RID.fullmatch(rid or "") or method not in ("GET", "HEAD"):
        raise LinkError(NOT_FOUND)
    return _open(paired, f"/api/v1/recordings/{rid}/file", range_header, method)


def open_movie(paired: Paired, ident: str, range_header: str = "",
               method: str = "GET") -> tuple[int, dict[str, str], Any, Any]:
    if paired.kids or not _MOVIE.fullmatch(ident or "") or method not in ("GET", "HEAD"):
        raise LinkError(NOT_FOUND)
    return _open(paired, f"/api/v1/host/media/{ident}", range_header, method)


def open_library_file(paired: Paired, lid: str, range_header: str = "",
                      method: str = "GET") -> tuple[int, dict[str, str], Any, Any]:
    """A library file from the pinned server (the relay's way, as
    ``open_file``)."""
    if not _LID.fullmatch(lid or "") or method not in ("GET", "HEAD"):
        raise LinkError(NOT_FOUND)
    return _open(paired, f"/api/v1/library/items/{lid}/file", range_header, method)


#: The most of a library file's plot kept (a download's sidecar).
LIB_PLOT_MAX = 4000


def read_lib_about(answer: Any) -> dict[str, str]:
    """``GET /api/v1/library/items/<id>``'s words a download keeps beside
    the file: its year and plot, plain."""
    a = _dict(answer)
    year = a.get("year")
    return {"year": year if isinstance(year, str) and re.fullmatch(r"[0-9]{4}", year) else "",
            "plot": text(a.get("plot"), LIB_PLOT_MAX)}


def library_about(paired: Paired, lid: str) -> dict[str, str]:
    if not _LID.fullmatch(lid or ""):
        raise LinkError(NOT_FOUND)
    return read_lib_about(request(paired, "GET", f"/api/v1/library/items/{lid}"))


def library_poster(paired: Paired, kind: str, ident: str) -> bytes | None:
    """A library file's or series' poster from the pinned server: its JPEG,
    at most POSTER_MAX, or None (none there)."""
    pattern = _LID if kind == "items" else _LSID if kind == "series" else None
    if pattern is None or not pattern.fullmatch(ident or ""):
        return None
    status, _head, resp, conn = _open(paired, f"/api/v1/library/{kind}/{ident}/poster", "", "GET")
    try:
        if status != 200:
            return None
        data = resp.read(POSTER_MAX + 1)
        return data if 0 < len(data) <= POSTER_MAX else None
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def open_session_file(paired: Paired, sid: str, range_header: str = "",
                      method: str = "GET") -> tuple[int, dict[str, str], Any, Any]:
    """A provider title, by session ID on the pinned server only."""
    if not _SESSION.fullmatch(sid or "") or method not in ("GET", "HEAD"):
        raise LinkError(NOT_FOUND)
    return _open(paired, f"/api/v1/sessions/{sid}/file", range_header, method,
                 connect_timeout=CONNECT_TIMEOUT)


def open_session_stream(paired: Paired, sid: str,
                        method: str = "GET") -> tuple[int, dict[str, str], Any, Any]:
    """A session's stream from the pinned server (the relay's way, as
    ``open_file``): plain MPEG-TS, opened with the device's token -
    connecting within CONNECT_TIMEOUT, as the rest of watching does."""
    if not _SESSION.fullmatch(sid or "") or method not in ("GET", "HEAD"):
        raise LinkError(NOT_FOUND)
    return _open(paired, f"/api/v1/sessions/{sid}/stream.ts", "", method,
                 connect_timeout=CONNECT_TIMEOUT)


def _open(paired: Paired, path: str, range_header: str, method: str,
          connect_timeout: float | None = None) -> tuple[int, dict[str, str], Any, Any]:
    """*connect_timeout*: watching's own (``open_session_stream``); a
    recording's file connects within STREAM_TIMEOUT, as before. On the first
    way that connects (``_routes``); GONE for a token it no longer takes."""
    if dead(paired):
        raise LinkError(GONE, 401)

    def attempt(route: _Route, within: float | None) -> _Conn:
        conn = _Conn(route.host, route.port, paired.pin, STREAM_TIMEOUT, within,
                     route.sni, route.away)
        try:
            conn.connect()
        except LinkError:
            conn.close()
            raise
        return conn
    conn = _each_way(paired, attempt, STREAM_TIMEOUT, connect_timeout)
    headers = {"Authorization": f"Bearer {paired.token}"}
    if range_header:
        headers["Range"] = range_header
    try:
        conn.request(method, path, headers=headers)
        r = conn.getresponse()
    except LinkError:
        conn.close()
        raise
    except (OSError, ssl.SSLError, http.client.HTTPException):
        conn.close()
        raise LinkError(UNREACHABLE) from None
    if int(r.status) == 401:
        _note_dead(paired)
    return int(r.status), {k.lower(): v for k, v in r.getheaders()[:64]}, r, conn
