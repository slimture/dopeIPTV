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

**What the server answers is outside data** (``read_*``): read no further
than ``ANSWER_MAX``, JSON through core/safe_json, numbers through core/num
in range, text without control or format characters and bounded - shown by
the window as plain text alone.
"""
from __future__ import annotations

import hmac
import http.client
import ipaddress
import json
import re
import socket
import ssl
import threading
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from . import home_gate, home_net, num, safe_json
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
KEYS = (K_PAIRED, K_TOKEN, K_RECORD, K_SOURCES, K_ONE_CONN, K_WATCH)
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


def text(value: Any, most: int = TEXT_MAX) -> str:
    """Words from the server as the window shows them: control, format and
    separator characters out, runs of space one, at most *most*."""
    if not isinstance(value, str):
        return ""
    kept = []
    for ch in value[:most * 4]:
        cat = unicodedata.category(ch)
        if cat in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"):
            continue
        kept.append(" " if cat == "Zs" else ch)
    return " ".join("".join(kept).split())[:most].strip()


def _whole(value: Any, lo: int = 0, hi: int = 10 ** 15) -> int | None:
    if type(value) is not int:
        return None
    return num.whole(value, None, lo=lo, hi=hi)


@dataclass(frozen=True)
class Paired:
    """The server this computer paired with."""
    sid: str
    name: str
    host: str
    port: int
    pin: bytes
    device: str
    scopes: tuple[str, ...]
    kids: bool
    token: str = field(repr=False, default="")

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
        return {"v": 1, "id": self.sid, "name": self.name, "host": self.host, "port": self.port,
                "pin": self.pin_text, "device": self.device, "scopes": list(self.scopes),
                "kids": self.kids}


# -- the address --------------------------------------------------------------------------------

def _literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def parse_address(given: Any) -> tuple[str, int]:
    """(host, port) of an address as typed: ``192.168.1.20``,
    ``nas.local:3676``, ``[fd00::5]:3676`` or ``https://...`` without a path.
    An IP address of the home network or a home name (home_net.home_host)
    alone; LinkError(ADDRESS) for anything else."""
    t = given.strip() if isinstance(given, str) else ""
    if t.lower().startswith("https://"):
        t = t[8:]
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
    if _literal(host):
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
             connect_timeout: float | None = None) -> socket.socket:
    """A connection to *host* that landed on a home address, within
    dest_guard's and offline mode's rules for where it landed - checked
    before a byte is sent. LinkError(UNREACHABLE) when none does.
    *connect_timeout*: how long the connection itself may take (a server
    at home answers within it or not at all), else *timeout*."""
    from . import dest_guard, offline
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise LinkError(UNREACHABLE) from None
    refused = ""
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
            why = ("" if home_gate.at_home(peer) else "not at home") \
                or dest_guard.peer_refusal(host, peer) or offline.peer_refusal(peer)
            if not why:
                return sock
            refused = why
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass
    if refused:
        log.info("home server: a connection to %s refused - it landed %s", host[:64], refused)
        raise LinkError(ADDRESS)
    raise LinkError(UNREACHABLE)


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
         keep: Any = None) -> tuple[ssl.SSLSocket, bytes]:
    """TLS on *sock*: (the connection, the pin of the key it shows). With
    *pin*, a different key is refused before anything is sent. *keep* is
    handed the TLS socket before its handshake (a deadline's way to it)."""
    from .server_identity import pin_of
    try:
        tls = _context().wrap_socket(sock, server_hostname=None if _literal(host) else host,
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


class _Conn(http.client.HTTPSConnection):
    """One connection to the home server: landed at home, then its key."""

    def __init__(self, host: str, port: int, pin: bytes | None, timeout: float,
                 connect_timeout: float | None = None) -> None:
        super().__init__(host, port, timeout=timeout, context=_context())
        self._connect_timeout = connect_timeout
        self._pin = pin
        self.seen = b""
        self._live: socket.socket | None = None
        self._cut = False

    def connect(self) -> None:
        if self._cut:
            raise LinkError(UNREACHABLE)
        sock = _connect(self.host, self.port, float(self.timeout or TIMEOUT),
                        self._connect_timeout)
        self._live = sock
        if self._cut:
            sock.close()
            raise LinkError(UNREACHABLE)
        self.sock, self.seen = _tls(sock, self.host, self._pin, self._keep)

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
          "connection_limit": FULL, "busy_tuner": CONFLICT, "not_found": NOT_FOUND,
          "invalid": INVALID, "disk_full": DISK_FULL, "pairing_expired": EXPIRED,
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
         connect_timeout: float | None = None) -> tuple[int, Any, bytes]:
    """One request: (its status, its answer read as JSON or None, the pin of
    the key the server showed). LinkError when it cannot be asked or the
    answer does not read; a refusal is the caller's to judge by its status.
    *connect_timeout*: how long connecting may take (``_connect``)."""
    if not path.startswith("/api/v1/") or len(path) > 2048:
        raise LinkError(BAD_ANSWER)
    conn = _Conn(host, port, pin, timeout, connect_timeout)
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


def request(paired: Paired, method: str, path: str, body: Any = None,
            expected: tuple[int, ...] = (200,), timeout: float = TIMEOUT,
            connect_timeout: float | None = None) -> Any:
    """A request to the paired server with its token, over TLS to its pin
    alone: the answer, or LinkError for one refused."""
    status, answer, _seen = call(paired.host, paired.port, paired.pin, method, path,
                                 paired.token, body, timeout, connect_timeout)
    if status not in expected:
        raise error_of(status, answer)
    return answer


# -- pairing --------------------------------------------------------------------------------------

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
    return Paired(sid, text(doc.get("name"), sd.NAME_MAX) or "dopeIPTV", h, port,
                  base64.b64decode(pin[7:]), did, scopes, kids, str(token))


def save(settings: Any, paired: Paired) -> None:
    settings.setValue(K_PAIRED, json.dumps(paired.stored(), separators=(",", ":")))
    settings.setValue(K_TOKEN, paired.token)


def forget(settings: Any) -> None:
    for key in (K_PAIRED, K_TOKEN, K_SOURCES):
        settings.remove(key)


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
class Status:
    total: int = 0
    in_use: int = 0
    #: (title, channel, state, start, private) of what records and is to come.
    now: tuple[tuple[str, str, str, int, bool], ...] = ()
    next: tuple[tuple[str, str, str, int, bool], ...] = ()
    more: int = 0
    #: Each channel watched (admin): (name, viewers, private).
    channels: tuple[tuple[str, int, bool], ...] = ()
    free: int | None = None
    disk_total: int | None = None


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
        private = c.get("private") is True
        chans.append(("" if private else text(c.get("name")),
                      _whole(c.get("viewers"), 0, 10 ** 4) or 0, private))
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
                          else ""))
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
                             str(fmt), text(r.get("folder"), 255)))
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
               str(state), private)


# -- what the window asks ------------------------------------------------------------------------

def status(paired: Paired) -> Status:
    return read_status(request(paired, "GET", "/api/v1/status"))


def _pages(paired: Paired, path: str, read: Any) -> list[Any]:
    """Every page of a list, at most PAGES_MAX; a list that changed while it
    was read (410, its cursor's version gone) read once more from its start."""
    for attempt in range(2):
        items: list[Any] = []
        cursor: str | None = ""
        try:
            for _ in range(PAGES_MAX):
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


def sources(paired: Paired) -> list[tuple[str, str]]:
    return read_sources(request(paired, "GET", "/api/v1/sources"))


def recordings(paired: Paired) -> list[Recording]:
    return _pages(paired, "/api/v1/recordings", read_recordings)


def delete_recording(paired: Paired, rid: str) -> None:
    if not _RID.fullmatch(rid or ""):
        raise LinkError(NOT_FOUND)
    request(paired, "DELETE", f"/api/v1/recordings/{rid}", expected=(204,))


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
             new_only: bool = False, channel: str = "") -> str:
    """A series rule on the server (record): its id. *channel*, the channel's
    name here, as for add_job."""
    given: dict[str, Any] | None = None
    if stream:
        given = {"stream": str(stream)}
        if channel:
            given["name"] = channel[:200]
    body: dict[str, Any] = {"source": source, "kind": kind, "text": words, "action": "record",
                            "new_only": bool(new_only), "channel": given}
    got = _dict(request(paired, "POST", "/api/v1/rules", body, expected=(201,)))
    rid = got.get("id")
    if not (isinstance(rid, str) and _ID.fullmatch(rid)):
        raise LinkError(BAD_ANSWER)
    return rid


def revoke_self(paired: Paired) -> None:
    """This computer's device taken away on the server (Forget, Pair again)."""
    request(paired, "DELETE", f"/api/v1/devices/{paired.device}", expected=(204, 404))


def open_file(paired: Paired, rid: str, range_header: str = "",
              method: str = "GET") -> tuple[int, dict[str, str], Any, Any]:
    """A recording's file from the pinned server (the relay's way): (status,
    its headers, the response to read from, the connection to close)."""
    if not _RID.fullmatch(rid or "") or method not in ("GET", "HEAD"):
        raise LinkError(NOT_FOUND)
    return _open(paired, f"/api/v1/recordings/{rid}/file", range_header, method)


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
    recording's file connects within STREAM_TIMEOUT, as before."""
    conn = _Conn(paired.host, paired.port, paired.pin, STREAM_TIMEOUT, connect_timeout)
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
    return int(r.status), {k.lower(): v for k, v in r.getheaders()[:64]}, r, conn
