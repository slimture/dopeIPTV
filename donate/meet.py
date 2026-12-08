"""The meeting point for a home server reached from away (the app's
docs/design/remote-access.md, section 5 - way A).

A dopeIPTV home server whose person lets it be reached from away leaves
here, for each device paired with it, a small sealed blob under a slot:
the addresses it can be reached at, encrypted in the app with a key only
that server and that device know (ChaCha20-Poly1305, the slot as
associated data). A device away that cannot reach the server at the
addresses it last had reads its slot here. This service cannot read a byte
of it nor tell whose it is: a slot is 64 hex characters made from a secret
only the server and the device share, and a request carries nothing about
anyone - no account, no name, no key.

The server alone writes: the first write binds the slot to the SHA-256 of
its write credential (X-Meet-Auth, 64 hex, made from a key the server
keeps and no device has), which is all that is kept of it; from then on a
PUT or DELETE without it is answered 403. A read needs none: the slot is
the secret, and the blob is sealed.

    GET    /meet/whoami      200 {"address"} - the address the request came
                             from, as the front proxy saw it; nothing kept
    GET    /meet/<slot>      200 {"t", "blob"} | 404
    PUT    /meet/<slot>      {"blob": base64}, X-Meet-Auth
                             -> 200 {"t"} | 400 | 403 | 413
                             | 507 a new slot while all of them keep MAX_TOTAL
    DELETE /meet/<slot>      X-Meet-Auth -> 200 {"deleted": true | false} | 403
    POST   /meet/check       {"port": n, "name": "<16 hex>.dopeiptv.invalid"}
                             -> 200 {"address", "reached": true | false}
                             | 400 a port or a name it does not take, or an
                               address that is not on the internet
                             | 503 not set up here, or too many at once

The check connects back to the address the request came from - that one
alone, never another, so it is nobody's scanner - at the port named, and
begins a TLS handshake with the name in its ClientHello (SNI). A home
server finishes a handshake only for a name it knows, and the app makes a
name of its own for the check that the server takes for a minute, so a
device's own name is never sent here. A finished handshake is "reached";
nothing is sent after it, nothing is kept, and nothing about the network is
said. Ports below 1024 are not checked, but 443's. Off unless MEET_CHECK=1
in the configuration: the jail's firewall must let it out (DEPLOY.md).

A slot is kept KEEP_DAYS after its last write - the server writes it every
six hours and when its addresses change - then cleanup (once a day)
removes it. Stored as <STATS_DIR>/meet/<slot>.json, mode 600, written whole
(a temporary file and a rename), one lock per slot (64 striped locks).

Nothing here logs a slot or an address; nginx does not log /meet/ at all,
and the limits (donate.py) hold an address in memory only.

    python3 meet.py --cleanup [stats dir]   removes the slots past KEEP_DAYS
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import socket
import ssl
import sys
import threading
import time

SLOT = re.compile(r"^[0-9a-f]{64}$")
#: A slot's write credential as a request carries it (X-Meet-Auth).
AUTH = re.compile(r"^[0-9a-f]{64}$")
AUTH_HEADER = "X-Meet-Auth"
#: The name a check puts in its ClientHello: the app's own form of one.
NAME = re.compile(r"^[0-9a-f]{16}\.dopeiptv\.invalid$")
#: The most ciphertext one slot keeps: a list of a few addresses, sealed.
MAX_BLOB = 2048
#: The smallest blob the app makes: a format byte, a nonce and a tag.
MIN_BLOB = 1 + 12 + 16
#: A PUT's or a check's body: the blob in base64 and a little JSON around it.
MAX_BODY = (MAX_BLOB + 2) // 3 * 4 + 256
#: A slot not written for this long goes (the privacy policy).
KEEP_DAYS = 14
#: All slots together, on disk: past it a new slot is refused (507) while
#: the slots there can still be written (each at most MAX_BLOB).
MAX_TOTAL = 256 * 1024 ** 2
#: How long a count of the folder holds before it is made again.
COUNT_SECS = 3600
#: How long a check waits to connect, and then for the handshake.
CHECK_TIMEOUT = 4.0
#: Checks running at once, everyone together; one more is answered 503.
CHECKS_AT_ONCE = 8
_CHECKS = threading.BoundedSemaphore(CHECKS_AT_ONCE)
_LOCKS = [threading.Lock() for _ in range(64)]
#: Per statistics folder: [bytes, slots, when counted].
_USAGE: dict[str, list] = {}
_USAGE_LOCK = threading.Lock()


class Refused(Exception):
    """The slot is bound to a credential and the request did not carry it."""


def _lock(slot: str) -> threading.Lock:
    return _LOCKS[int(slot[:4], 16) % len(_LOCKS)]


def folder(stats_dir: str) -> str:
    return os.path.join(stats_dir, "meet")


def _path(stats_dir: str, slot: str) -> str:
    if not SLOT.match(slot or ""):
        raise ValueError("not a slot")
    return os.path.join(folder(stats_dir), slot + ".json")


def _read(path: str) -> dict | None:
    try:
        with open(path, encoding="ascii") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("blob"), str) \
            or not isinstance(data.get("t"), int) or not isinstance(data.get("auth"), str):
        return None
    return data


def _write(path: str, data: dict) -> None:
    where = os.path.dirname(path)
    os.makedirs(where, mode=0o700, exist_ok=True)
    tmp = os.path.join(where, f".{os.path.basename(path)}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as fh:
            json.dump(data, fh, separators=(",", ":"))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def blob_size(blob: object) -> int:
    """The decoded size of a base64 blob; -1 for anything that is not one."""
    if not isinstance(blob, str):
        return -1
    if len(blob) > MAX_BODY:
        return MAX_BLOB + 1
    try:
        return len(base64.b64decode(blob.encode("ascii"), validate=True))
    except (binascii.Error, ValueError, UnicodeEncodeError):
        return -1


def _seal(auth: str) -> str:
    """What is kept of a credential: its SHA-256."""
    return hashlib.sha256(auth.encode("ascii")).hexdigest()


def _check_auth(data: dict | None, auth: str) -> None:
    """Refused unless the slot is unbound or *auth* is its credential."""
    kept = data.get("auth") if data else None
    if kept and not (auth and hmac.compare_digest(_seal(auth), str(kept))):
        raise Refused()


def _size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _count(stats_dir: str) -> list:
    total = slots = 0
    try:
        names = os.listdir(folder(stats_dir))
    except FileNotFoundError:
        names = []
    for name in names:
        if name.endswith(".json") and SLOT.match(name[:-5]):
            total += _size(os.path.join(folder(stats_dir), name))
            slots += 1
    return [total, slots]


def _changed(stats_dir: str, by_bytes: int, by_slots: int) -> None:
    with _USAGE_LOCK:
        known = _USAGE.get(stats_dir)
        if known is not None:
            known[0] = max(0, known[0] + by_bytes)
            known[1] = max(0, known[1] + by_slots)


def usage(stats_dir: str, recount: bool = False) -> dict:
    """What all the slots keep together: {"bytes", "slots", "most", "full"},
    counted from the folder at most every COUNT_SECS (or when *recount*)."""
    now = time.monotonic()
    with _USAGE_LOCK:
        known = _USAGE.get(stats_dir)
        fresh = known is not None and not recount and now - known[2] < COUNT_SECS
    if not fresh:
        total, slots = _count(stats_dir)
        with _USAGE_LOCK:
            known = _USAGE[stats_dir] = [total, slots, now]
    with _USAGE_LOCK:
        total, slots = known[0], known[1]
    return {"bytes": total, "slots": slots, "most": MAX_TOTAL, "full": total >= MAX_TOTAL}


def exists(stats_dir: str, slot: str) -> bool:
    return os.path.exists(_path(stats_dir, slot))


def get(stats_dir: str, slot: str) -> dict | None:
    """{"t", "blob"} kept under *slot*, or None."""
    path = _path(stats_dir, slot)
    with _lock(slot):
        data = _read(path)
    if data is None:
        return None
    return {"t": data["t"], "blob": data["blob"]}


def put(stats_dir: str, slot: str, blob: object, auth: str) -> tuple[int, dict]:
    """Keep *blob* under *slot*, in place of what was there. A write needs a
    credential: an unbound slot is bound to it, a bound one takes only its
    own (403, before anything of it is said). A new slot is refused while
    all the slots keep MAX_TOTAL. (status, body to answer)."""
    path = _path(stats_dir, slot)
    if not AUTH.match(auth or ""):
        return 403, {"error": "refused"}
    size = blob_size(blob)
    if size > MAX_BLOB:
        return 413, {"error": "too big", "most": MAX_BLOB}
    if size < MIN_BLOB:
        return 400, {"error": "blob"}
    with _lock(slot):
        cur = _read(path)
        try:
            _check_auth(cur, auth)
        except Refused:
            return 403, {"error": "refused"}
        if cur is None and usage(stats_dir)["bytes"] + size > MAX_TOTAL:
            return 507, {"error": "full"}
        before = _size(path) if cur else 0
        now = int(time.time())
        _write(path, {"t": now, "blob": blob, "auth": (cur or {}).get("auth") or _seal(auth)})
        _changed(stats_dir, _size(path) - before, 0 if cur else 1)
    return 200, {"t": now}


def delete(stats_dir: str, slot: str, auth: str) -> bool:
    """Remove *slot*. Refused when it is bound and *auth* is not its
    credential - and a slot here is always bound."""
    path = _path(stats_dir, slot)
    with _lock(slot):
        cur = _read(path)
        if cur is not None:
            _check_auth(cur, auth)
        size = _size(path)
        try:
            os.unlink(path)
        except FileNotFoundError:
            return False
        _changed(stats_dir, -size, -1)
        return True


def cleanup(stats_dir: str, now: float | None = None) -> int:
    """Remove the slots not written for KEEP_DAYS (and temporary files a
    crash left), then count what is left. Returns how many slots went."""
    now = time.time() if now is None else now
    where = folder(stats_dir)
    try:
        names = os.listdir(where)
    except FileNotFoundError:
        return 0
    gone = 0
    for name in names:
        path = os.path.join(where, name)
        slot = name[:-5] if name.endswith(".json") else ""
        try:
            if SLOT.match(slot):
                with _lock(slot):
                    data = _read(path)
                    written = data["t"] if data else os.path.getmtime(path)
                    if now - written > KEEP_DAYS * 86400:
                        os.unlink(path)
                        gone += 1
            elif name.endswith(".tmp") and now - os.path.getmtime(path) > 86400:
                os.unlink(path)
        except OSError:
            continue
    usage(stats_dir, recount=True)
    return gone


# -- whoami and the check ------------------------------------------------------

def _ip(addr: object) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        ip = ipaddress.ip_address(str(addr or "").strip())
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def whoami(addr: object) -> str | None:
    """The address a request came from, written the one way (an IPv4 one
    inside IPv6 as itself); None for anything that is not an address."""
    ip = _ip(addr)
    return str(ip) if ip is not None else None


def on_the_internet(addr: object) -> str | None:
    """*addr* as the check connects to it, or None for one it never does:
    not an address, or not on the internet - a private, shared (carrier
    NAT), loopback, link-local, multicast or reserved one."""
    ip = _ip(addr)
    if ip is None or not ip.is_global or ip.is_multicast:
        return None
    return str(ip)


def port_checked(port: object) -> int | None:
    """A port the check connects to: 443, or 1024 to 65535."""
    if not isinstance(port, int) or isinstance(port, bool):
        return None
    return port if port == 443 or 1024 <= port <= 65535 else None


def name_checked(name: object) -> str | None:
    return name if isinstance(name, str) and NAME.match(name) else None


def _context() -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    # Whether a TLS server answers to the name, nothing more: a home server's
    # certificate is its own, which its devices pin - nobody's to check here.
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def reach(addr: str, port: int, name: str, timeout: float = CHECK_TIMEOUT,
          connect=socket.create_connection) -> bool:
    """Whether a TLS handshake with *name* in its ClientHello finishes at
    *addr*, *port*: connected, the handshake, closed - not a byte after it.
    The caller has checked all three (on_the_internet, port_checked,
    name_checked); *addr* is a literal, so nothing is looked up."""
    try:
        raw = connect((addr, port), timeout=timeout)
    except OSError:
        return False
    try:
        raw.settimeout(timeout)
        tls = _context().wrap_socket(raw, server_hostname=name)
        try:
            return tls.version() is not None
        finally:
            tls.close()
    except (OSError, ValueError):
        return False
    finally:
        raw.close()


def check(addr: object, port: object, name: object, timeout: float = CHECK_TIMEOUT,
          connect=socket.create_connection) -> tuple[int, dict]:
    """The check for a request from *addr*: (status, body to answer)."""
    target = on_the_internet(addr)
    if target is None:
        return 400, {"error": "address"}
    if port_checked(port) is None:
        return 400, {"error": "port"}
    if name_checked(name) is None:
        return 400, {"error": "name"}
    if not _CHECKS.acquire(blocking=False):
        return 503, {"error": "busy"}
    try:
        reached = reach(target, port, name, timeout, connect)  # type: ignore[arg-type]
    finally:
        _CHECKS.release()
    return 200, {"address": target, "reached": reached}


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "--cleanup":
        target_dir = sys.argv[2] if len(sys.argv) > 2 else os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "stats")
        print(f"{cleanup(target_dir)} slot(s) removed")
        used = usage(target_dir)
        print(f"{used['slots']} slot(s) kept, {used['bytes']} bytes")
    else:
        print(__doc__)
