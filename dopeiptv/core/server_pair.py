"""Pairing a device with the home server by a code (docs/design/server-api.md,
sections 7.1 and 7.2). No Qt.

The person carries a code from the server - its page opened on the server's
own computer, ``dopeiptvctl pair new``, or a paired app with ``admin`` - to
the device. The device proves it knows the code over the TLS connection it
has, bound to the key it sees, and the server proves it knows it too.
Someone in between, with a key of their own, can do neither.

* **The code** (``new_code``): ten characters of core/together.ALPHABET
  (no 0/O, no 1/I/L), about 49.5 bits, shown as two groups of five
  (``K7PQM-2XDH9``). **One at a time** (``Pairing.new`` replaces the one
  before), it lives TTL seconds, opens one pairing and is gone after
  WRONG_MAX wrong proofs - kept in memory only, never logged (the log's mask
  and core/site_out.never have it).
* **The keys** (``keys``)::

      seed     = PBKDF2-HMAC-SHA256(code, salt = SALT || sid, ROUNDS, 32)
      k_device = HKDF-SHA256(seed, salt = SALT, info = "device", 32)
      k_server = HKDF-SHA256(seed, salt = SALT, info = "server", 32)

  The salt carries the server id, so no work against one server's codes
  helps against another's. The server works them out once, as the code is
  made; each proof after that is an HMAC.
* **The proofs**, F being SHA-256 of the SubjectPublicKeyInfo of the
  certificate on this connection (the device: the one it sees; the server:
  its own - core/server_identity.pin_of)::

      p_d = HMAC-SHA256(k_device, "pair-request" || F || sid || n_d || SHA-256(canonical JSON of device))
      p_s = HMAC-SHA256(k_server, "pair-answer" || F || sid || n_d || n_s || device id)

  ``canonical`` is docs/SYNC_PROTOCOL.md 6.3's canonical JSON of the
  ``device`` object as it was sent; nonces and proofs travel as base64
  (RFC 4648's standard alphabet with padding), each exactly 32 bytes.

* **The QR** (section 7.3, ``qr_text``) the server shows beside the code -
  its page opened on loopback, ``dopeiptvctl pair new`` - holds, as plain
  text and no URL scheme a system hands to an app::

      dopeiptv-server:<server id>:<F>:<code>:<address:port>[,<address:port>...]

  the server id as 32 lower-case hex digits, F as base64url without
  padding (43 characters), the code's ten characters without the dash, and
  the home addresses the server answers on (an IPv6 one in brackets), at
  most QR_ADDRESSES. ``read_qr`` is a device's reading of it - every part
  checked, an address only an IP address at home - for the app's own
  client and for anyone writing one: before sending anything a device
  checks the certificate it is shown has the key F.

* **A web browser** (the web player, services/web_player.py) pairs with
  the same code over the home server's plain http, where there is no
  certificate to bind to: F is then ``F_WEB``, SHA-256 of a label of its
  own, so a proof made for one way is no proof for the other. Its key
  never crosses the network - both sides derive it once the server's
  proof checked out (``web_key``)::

      K_web = HMAC-SHA256(k_server, "web-key" || sid || n_d || n_s)

  and the browser signs every request with its 64 hex digits as the phone
  remote signs (core/phone_remote.signature). Someone who reads the
  pairing on the network learns n_d and n_s but not k_server, which comes
  from the code alone.

The primitives are those sync's pair code uses (core/sync_pair.py: PBKDF2,
core/sync.hkdf, HMAC - hashlib, hmac and secrets alone), under labels of
their own; tests/test_server_pair.py holds the test vectors (AGENTS.md
rule 9), and docs/design/server-api.md 7.2 gives them to anyone writing a
client - tests/test_server_api_doc.py holds that block to this code. ``device_request`` and ``answer_ok`` are a device's side, for the
app's own client and for anyone writing one.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from . import home_net, site_out, sync, together
from .log import register_secrets

SALT = b"dopeIPTV server pair v1"
ROUNDS = 600_000
#: Seconds a code lives, and how many wrong proofs end it.
TTL = 600
WRONG_MAX = 3
NONCE_LEN = 32
PROOF_LEN = 32
ALPHABET = together.ALPHABET
CODE_LEN = together.CODE_LEN
#: A device object in a pairing request: at most this many keys, and this
#: long as canonical JSON.
DEVICE_KEYS_MAX = 16
DEVICE_JSON_MAX = 2048


class PairError(ValueError):
    """A pairing request that does not read."""


def new_code() -> str:
    """A pairing code in its shown form: two groups of five."""
    return together.format_code("".join(secrets.choice(ALPHABET) for _ in range(CODE_LEN)))


def raw_code(text: str) -> str:
    """A code as typed (any case, any separators) as the ten characters the
    keys are made of; PairError for anything that is not one."""
    shown = together.parse_code(str(text or ""))
    if shown is None:
        raise PairError("not a pairing code")
    return shown.replace("-", "")


def keys(code: str, sid: bytes, rounds: int = ROUNDS) -> tuple[bytes, bytes]:
    """(k_device, k_server) for *code* (as typed or shown) and the server id
    *sid* (16 bytes)."""
    raw = raw_code(code)
    shown = together.format_code(raw)
    # Whoever has it may pair, for a few minutes: never in a log, never sent.
    register_secrets(shown, raw, shown.lower(), raw.lower())
    site_out.never(shown, raw, shown.lower(), raw.lower())
    seed = hashlib.pbkdf2_hmac("sha256", raw.encode("ascii"), SALT + sid, rounds, 32)
    return sync.hkdf(seed, SALT, b"device", 32), sync.hkdf(seed, SALT, b"server", 32)


def canonical(obj: Any) -> bytes:
    """docs/SYNC_PROTOCOL.md 6.3's canonical JSON, UTF-8."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8", "surrogatepass")


def device_proof(k_device: bytes, f: bytes, sid: bytes, n_d: bytes, device: Any) -> bytes:
    msg = b"pair-request" + f + sid + n_d + hashlib.sha256(canonical(device)).digest()
    return hmac.new(k_device, msg, hashlib.sha256).digest()


def server_proof(k_server: bytes, f: bytes, sid: bytes, n_d: bytes, n_s: bytes,
                 device_id: str) -> bytes:
    msg = b"pair-answer" + f + sid + n_d + n_s + device_id.encode("ascii")
    return hmac.new(k_server, msg, hashlib.sha256).digest()


def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def unb64(text: Any, length: int) -> bytes:
    """Strict base64 of exactly *length* bytes; PairError otherwise."""
    if not isinstance(text, str) or len(text) > 4 * ((length + 2) // 3):
        raise PairError("not base64 of the right length")
    try:
        raw = base64.b64decode(text.encode("ascii"), validate=True)
    except (binascii.Error, ValueError, UnicodeEncodeError) as e:
        raise PairError("not base64") from e
    if len(raw) != length:
        raise PairError("not base64 of the right length")
    return raw


def read_request(body: Any) -> tuple[bytes, dict, bytes]:
    """(n_d, device, p_d) of a pairing request's body, every part checked:
    PairError for anything else."""
    if not isinstance(body, dict):
        raise PairError("the body is a JSON object")
    n_d = unb64(body.get("nonce"), NONCE_LEN)
    proof = unb64(body.get("proof"), PROOF_LEN)
    device = body.get("device")
    if not isinstance(device, dict) or len(device) > DEVICE_KEYS_MAX:
        raise PairError('"device" is an object')
    if not isinstance(device.get("name", ""), str) or not isinstance(device.get("kind", ""), str):
        raise PairError('a device\'s "name" and "kind" are text')
    try:
        if len(canonical(device)) > DEVICE_JSON_MAX:
            raise PairError('"device" is too large')
    except (TypeError, ValueError) as e:
        raise PairError('"device" does not read') from e
    return n_d, device, proof


@dataclass
class Offer:
    """A code handed out, as the server keeps it (in memory alone)."""
    code: str
    scopes: tuple[str, ...]
    kids: bool
    #: When it ends (seconds since 1970).
    expires: float
    k_device: bytes
    k_server: bytes
    wrong: int = 0
    #: A kids device's kids profile (its id).
    profile: str = ""
    #: Reach from away turned on once a device pairs with it - the person
    #: ticked "Also from away" where the code was made.
    away: bool = False

    def left(self, now: float) -> int:
        return max(0, int(self.expires - now))

    def __repr__(self) -> str:
        return f"Offer(scopes={self.scopes}, kids={self.kids}, away={self.away}, wrong={self.wrong})"


#: F for a web browser's pairing (no certificate on plain http).
F_WEB = hashlib.sha256(b"dopeIPTV web player v1").digest()


def web_key(k_server: bytes, sid: bytes, n_d: bytes, n_s: bytes) -> bytes:
    """The key a browser paired with the web player signs its requests
    with (the module's docstring) - worked out on both sides, never sent."""
    return hmac.new(k_server, b"web-key" + sid + n_d + n_s, hashlib.sha256).digest()


#: What ``Pairing.take`` says.
OK = "ok"
WRONG = "wrong"
NONE = "none"
NO_ROOM = "no_room"


class Pairing:
    """The one code a server has at a time, for server id *sid* (16 bytes)."""

    def __init__(self, sid: bytes, clock: Callable[[], float] = time.time,
                 rounds: int = ROUNDS, ttl: float = TTL) -> None:
        if len(sid) != 16:
            raise ValueError("a server id is 16 bytes")
        self.sid, self.clock, self.rounds, self.ttl = sid, clock, rounds, ttl
        self._lock = threading.Lock()
        self._offer: Offer | None = None

    def new(self, scopes: tuple[str, ...], kids: bool = False, profile: str = "",
            away: bool = False) -> Offer:
        """A new code for a device with *scopes* (and *kids*, of the kids
        *profile*) - the one before ends. Slow (ROUNDS of PBKDF2): never the
        window's thread."""
        code = new_code()
        k_device, k_server = keys(code, self.sid, self.rounds)
        offer = Offer(code, tuple(scopes), bool(kids), self.clock() + self.ttl, k_device, k_server,
                      profile=profile if kids else "", away=bool(away))
        with self._lock:
            self._offer = offer
        return offer

    def end(self) -> bool:
        """The live code ended; whether there was one."""
        with self._lock:
            had, self._offer = self._offer is not None, None
            return had

    def live(self) -> Offer | None:
        with self._lock:
            return self._live()

    def _live(self) -> Offer | None:
        o = self._offer
        if o is not None and self.clock() >= o.expires:
            self._offer = o = None
        return o

    def take(self, f: bytes, n_d: bytes, device: dict, proof: bytes,
             room: Callable[[], bool] | None = None) -> tuple[str, Offer | None]:
        """A device's proof, checked over the server's own key *f*: (OK, the
        offer - spent, gone from here), (WRONG, None) - the code ends at its
        WRONG_MAX-th -, or (NONE, None) for no live code. *room*, asked only
        for a right proof: no room for a device more is (NO_ROOM, None), the
        code left as it was."""
        with self._lock:
            o = self._live()
            if o is None:
                return NONE, None
            want = device_proof(o.k_device, f, self.sid, n_d, device)
            if hmac.compare_digest(want, proof):
                if room is not None and not room():
                    return NO_ROOM, None
                self._offer = None
                return OK, o
            o.wrong += 1
            if o.wrong >= WRONG_MAX:
                self._offer = None
            return WRONG, None


# -- a device's side ------------------------------------------------------------------------

def device_request(code: str, sid: bytes, f: bytes, device: dict,
                   rounds: int = ROUNDS, nonce: bytes | None = None) -> tuple[dict, bytes, bytes]:
    """What a device sends to ``POST /api/v1/pair`` for *code*, *f* the pin
    of the certificate it sees: (the body, k_server, n_d) - the last two to
    check the answer with (``answer_ok``)."""
    k_device, k_server = keys(code, sid, rounds)
    n_d = nonce if nonce is not None else secrets.token_bytes(NONCE_LEN)
    body = {"nonce": b64(n_d), "device": device,
            "proof": b64(device_proof(k_device, f, sid, n_d, device))}
    return body, k_server, n_d


def answer_ok(k_server: bytes, f: bytes, sid: bytes, n_d: bytes, answer: Any) -> bool:
    """Whether the server's answer proves it knows the code over the key *f*
    the device sees. Nothing in the answer - not even its token - is to be
    kept before this says True."""
    if not isinstance(answer, dict) or not isinstance(answer.get("device_id"), str):
        return False
    try:
        n_s = unb64(answer.get("nonce"), NONCE_LEN)
        p_s = unb64(answer.get("proof"), PROOF_LEN)
        did = answer["device_id"]
        did.encode("ascii")
    except (PairError, UnicodeEncodeError):
        return False
    return hmac.compare_digest(server_proof(k_server, f, sid, n_d, n_s, did), p_s)


# -- the QR (section 7.3) -------------------------------------------------------------------

QR_PREFIX = "dopeiptv-server"
#: The addresses a QR names at most, and the most its text may be.
QR_ADDRESSES = 3
QR_TEXT_MAX = 512
_QR_SID = re.compile(r"[0-9a-f]{32}")
_QR_PIN = re.compile(r"[A-Za-z0-9_-]{43}")
_QR_CODE = re.compile(f"[{ALPHABET}]{{{CODE_LEN}}}")
_QR_PORT = re.compile(r"[1-9][0-9]{0,4}")


def b64url(raw: bytes) -> str:
    """RFC 4648's URL-safe base64 without its padding."""
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def qr_address(host: str, port: int) -> str:
    """One of a QR's addresses: an IPv6 one in brackets."""
    return f"[{host}]:{int(port)}" if ":" in host else f"{host}:{int(port)}"


def qr_text(sid: str, f: bytes, code: str, addresses: list[tuple[str, int]]) -> str:
    """The QR's text for server id *sid* (32 hex), its key's pin *f* (32
    bytes), *code* (as shown or typed) and the (address, port) pairs it
    answers on - at most QR_ADDRESSES of them. PairError for a part that is
    not one, or none."""
    if not _QR_SID.fullmatch(str(sid or "")) or len(f) != 32:
        raise PairError("not a server id and key")
    picked = [qr_address(h, p) for h, p in addresses[:QR_ADDRESSES]]
    if not picked:
        raise PairError("no address to name")
    text = ":".join((QR_PREFIX, sid, b64url(f), raw_code(code), ",".join(picked)))
    if read_qr(text) is None:
        raise PairError("an address that is not one at home")
    return text


@dataclass(frozen=True)
class QrPairing:
    """A QR's text as a device reads it: the server id, the pin F (32
    bytes) of the key the certificate must have, the code in its shown
    form and the (address, port) pairs to try."""
    sid: str
    pin: bytes
    code: str
    addresses: tuple[tuple[str, int], ...]


def _qr_host(text: str) -> tuple[str, int] | None:
    if text.startswith("["):
        host, sep, port = text[1:].partition("]:")
        if not sep or ":" not in host:
            return None
    else:
        host, sep, port = text.partition(":")
        if not sep or ":" in host:
            return None
    if not _QR_PORT.fullmatch(port) or not 1 <= int(port) <= 65535:
        return None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return None                      # a name: never - an address at home alone
    if ip.is_loopback or ip.is_unspecified or ip.is_multicast \
            or not home_net.is_home_client(str(ip)):
        return None
    return str(ip), int(port)


def read_qr(text: Any) -> QrPairing | None:
    """A QR's text as a device takes it (section 7.3): every part checked -
    the prefix, a server id, a pin of 32 bytes, a code, one to QR_ADDRESSES
    IP addresses at home (never a name, loopback, a public address) with
    their ports. None for anything else. Never raises."""
    if not isinstance(text, str) or not 0 < len(text) <= QR_TEXT_MAX or not text.isascii() \
            or not text.isprintable():
        return None
    parts = text.split(":", 4)
    if len(parts) != 5 or parts[0] != QR_PREFIX:
        return None
    _p, sid, pin, code, where = parts
    if not (_QR_SID.fullmatch(sid) and _QR_PIN.fullmatch(pin) and _QR_CODE.fullmatch(code)):
        return None
    try:
        raw = base64.urlsafe_b64decode(pin + "=")
    except (binascii.Error, ValueError):
        return None
    if len(raw) != 32 or b64url(raw) != pin:
        return None
    entries = where.split(",")
    if not 0 < len(entries) <= QR_ADDRESSES:
        return None
    hosts = [_qr_host(e) for e in entries]
    if any(h is None for h in hosts):
        return None
    return QrPairing(sid, raw, together.format_code(code),
                     tuple(h for h in hosts if h is not None))
