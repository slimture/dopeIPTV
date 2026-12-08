"""The meeting point on dopeiptv.org that finds a home server whose address
changed (docs/design/remote-access.md, section 5 - way A). No Qt.

A server whose person lets it be reached from away leaves, for each device
paired with it, a small sealed blob under a slot at
``https://dopeiptv.org/meet/``: the addresses it can be reached at and the
time it said so. A device away that reaches the server at none of the
addresses it had reads its slot and tries the ones in it. The site cannot
read a byte of it nor tell whose it is.

* **From the device's find secret** (core/remote_find.find_secret, which
  the device reads over the pinned TLS from ``/info``), by HKDF-SHA256 as
  core/sync.py uses it: the **slot** (``slot_of``, 64 hex) and the **seal
  key** (``seal_key``). The blob is ChaCha20-Poly1305 under that key with
  the slot as associated data (``seal``, ``unseal``): a meeting point
  cannot make one, nor move one under another slot, and an old one is told
  by its time - a device keeps the newest it saw.
* **The server alone writes**: the first write binds the slot to the hash
  of a write credential made from the server's find master and the slot
  (``write_auth``), which no device has; a device only reads.
* **What the site is asked**: ``whoami`` (the address a request came
  from - the server's outside IPv4), the slot's GET, PUT and DELETE, and
  the check (``check``: connect back to the asker at a port, with a name of
  the server's own for the check alone - never a device's hidden name).
  Sync's one way out (``sync.SiteCall``): https to dopeiptv.org alone, no
  redirect followed, never from a modified build, nothing about anyone -
  the app's name and version, the credential, the sealed bytes. The find
  secret, the seal key and the hidden names never go there (site_out.never).

Only what is here, as core/sync.py and core/sync_pair.py use it: HKDF-SHA256
(``sync.hkdf``), ``core/chacha20poly1305.py``, ``secrets`` (rule 9). Every
answer is read as from outside: sizes, the JSON's depth, the address of its
form, the seal, the time.
"""
from __future__ import annotations

import base64
import binascii
import ipaddress
import json
import re
import secrets
from typing import Any

from . import chacha20poly1305 as aead
from . import site_out, sync
from .safe_json import loads

ENDPOINT = "https://dopeiptv.org/meet/"
AUTH_HEADER = "X-Meet-Auth"
FORMAT = 1
#: The most ciphertext the site keeps for one slot (donate/meet.py MAX_BLOB).
MAX_BLOB = 2048
#: A format byte, a nonce and a tag: the smallest blob there is.
MIN_BLOB = 1 + 12 + 16
#: The longest answer read from the site.
ANSWER_MAX = 8 * 1024
#: How long a request to the site may take, and the check (it connects back).
TIMEOUT = 10.0
CHECK_TIMEOUT = 20.0
_SALT = b"dopeiptv remote v1"
_AAD = b"dopeiptv meet v1\0"
_SLOT = re.compile(r"[0-9a-f]{64}")
_NAME = re.compile(r"[0-9a-f]{16}\.dopeiptv\.invalid")


def slot_of(find: bytes) -> str:
    """A device's slot at the meeting point (64 hex)."""
    return sync.hkdf(find, _SALT, b"meet slot", 32).hex()


def seal_key(find: bytes) -> bytes:
    """The key a device's blob is sealed under."""
    return sync.hkdf(find, _SALT, b"meet seal", 32)


def write_auth(master: bytes, slot: str) -> str:
    """The server's write credential for *slot* (64 hex), made from its find
    master: the site keeps only its hash, and no device can make it."""
    return sync.hkdf(master, _SALT, b"meet write\0" + slot.encode("ascii"), 32).hex()


def _plain(t: int, addresses: list[dict[str, Any]]) -> bytes:
    doc = {"v": FORMAT, "t": int(t), "addresses": addresses}
    return json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("ascii")


def seal(find: bytes, t: int, addresses: list[dict[str, Any]]) -> bytes:
    """The addresses a device may reach the server at, as said at the
    server's time *t* (seconds), sealed for its slot. ValueError when they
    would not fit what the site keeps."""
    slot = slot_of(find)
    nonce = secrets.token_bytes(12)
    head = bytes([FORMAT])
    blob = head + nonce + aead.encrypt(seal_key(find), nonce, _plain(t, addresses),
                                       _AAD + head + slot.encode("ascii"))
    if len(blob) > MAX_BLOB:
        raise ValueError("too many addresses for the meeting point")
    return blob


def unseal(find: bytes, blob: bytes) -> tuple[int, list[Any]]:
    """(the server's time, its address rows) in a blob sealed for this
    device's slot - each row still to be read as from outside
    (core/server_link reads them as ``/info``'s); SyncError("read") for
    anything that is not one."""
    if not MIN_BLOB <= len(blob) <= MAX_BLOB or blob[0] != FORMAT:
        raise sync.SyncError("read")
    slot = slot_of(find)
    try:
        plain = aead.decrypt(seal_key(find), blob[1:13], blob[13:],
                             _AAD + blob[:1] + slot.encode("ascii"))
        doc = loads(plain.decode("ascii"))
    except (ValueError, UnicodeDecodeError) as e:
        raise sync.SyncError("read") from e
    if not isinstance(doc, dict) or doc.get("v") != FORMAT:
        raise sync.SyncError("read")
    t, rows = doc.get("t"), doc.get("addresses")
    if not isinstance(t, int) or isinstance(t, bool) or not 0 < t < 1 << 40 \
            or not isinstance(rows, list):
        raise sync.SyncError("read")
    return t, rows[:32]


# -- the site ---------------------------------------------------------------------------------

def _answer(r: Any) -> dict[str, Any]:
    """The site's JSON answer, read as from outside: at most ANSWER_MAX, an
    object; SyncError("read") for anything else."""
    body = r.content if isinstance(getattr(r, "content", None), bytes) else b""
    if len(body) > ANSWER_MAX:
        raise sync.SyncError("read")
    try:
        got = loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise sync.SyncError("read") from e
    if not isinstance(got, dict):
        raise sync.SyncError("read")
    return got


def _address(value: Any) -> str:
    """A literal IP address as the site said it, or "" for anything else."""
    if not isinstance(value, str) or not 2 <= len(value) <= 45:
        return ""
    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError:
        return ""


class _Site(sync.SiteCall):
    """One address of the meeting point, asked sync's way."""

    def __init__(self, path: str, endpoint: str | None = None, timeout: float = TIMEOUT,
                 auth: str = "") -> None:
        super().__init__((endpoint or ENDPOINT) + path, timeout)
        if auth:
            self.headers[AUTH_HEADER] = auth


def whoami(endpoint: str | None = None, timeout: float = TIMEOUT) -> str:
    """The address dopeiptv.org sees a request come from - over IPv4 today,
    the site having no IPv6 of its own yet: SyncError as sync's, or
    ("read") for an answer that names no address."""
    r = _Site("whoami", endpoint, timeout)._call("GET")
    if r.status_code != 200:
        raise sync.SiteCall._fail(r.status_code)
    got = _address(_answer(r).get("address"))
    if not got:
        raise sync.SyncError("read")
    return got


def get(find: bytes, endpoint: str | None = None, timeout: float = TIMEOUT) -> bytes | None:
    """The blob kept for this device's slot, or None for none there."""
    r = _Site(slot_of(find), endpoint, timeout)._call("GET")
    if r.status_code == 404:
        return None
    if r.status_code != 200:
        raise sync.SiteCall._fail(r.status_code)
    raw = _answer(r).get("blob")
    if not isinstance(raw, str) or len(raw) > 2 * MAX_BLOB:
        raise sync.SyncError("read")
    try:
        return base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as e:
        raise sync.SyncError("read") from e


def put(master: bytes, slot: str, blob: bytes, endpoint: str | None = None,
        timeout: float = TIMEOUT) -> None:
    """The server's blob for *slot* kept at the meeting point; SyncError as
    sync's ("refused" for a slot bound to another credential, "full")."""
    if not _SLOT.fullmatch(slot) or not MIN_BLOB <= len(blob) <= MAX_BLOB:
        raise ValueError("not a slot or a blob")
    sealed = site_out.sealed(base64.b64encode(blob).decode("ascii"))
    r = _Site(slot, endpoint, timeout, write_auth(master, slot))._call("PUT", {"blob": sealed})
    if r.status_code != 200:
        raise sync.SiteCall._fail(r.status_code)


def delete(master: bytes, slot: str, endpoint: str | None = None,
           timeout: float = TIMEOUT) -> bool:
    """The server's blob for *slot* taken away; True once it is gone there
    (or was never there)."""
    if not _SLOT.fullmatch(slot):
        return True
    r = _Site(slot, endpoint, timeout, write_auth(master, slot))._call("DELETE")
    if r.status_code in (200, 204, 404):
        return True
    raise sync.SiteCall._fail(r.status_code)


def check_name() -> str:
    """A name of the server's own for one check - never a device's."""
    return secrets.token_hex(8) + ".dopeiptv.invalid"


def check(port: int, name: str, endpoint: str | None = None,
          timeout: float = CHECK_TIMEOUT) -> tuple[str, bool]:
    """(the address the site connected back to, whether it got through) -
    the site begins a TLS handshake with *name* at *port* on the address the
    request came from, that one alone. SyncError("off") while the site does
    not check, "inside" when the request came from no address on the
    internet, "refused" for a port or name it does not take; else as
    sync's."""
    if not 1 <= int(port) <= 65535 or not _NAME.fullmatch(name):
        raise ValueError("not a port or a name for the check")
    r = _Site("check", endpoint, timeout)._call("POST", {"port": int(port), "name": name})
    if r.status_code == 503:
        try:
            said = _answer(r).get("error")
        except sync.SyncError:
            said = None
        raise sync.SyncError("off" if said == "not here" else "busy")
    if r.status_code == 400:
        try:
            said = _answer(r).get("error")
        except sync.SyncError:
            said = None
        # "address": the request came from no address on the internet - the
        # site sees this network from inside (it hosts the site).
        raise sync.SyncError("inside" if said == "address" else "refused")
    if r.status_code != 200:
        raise sync.SiteCall._fail(r.status_code)
    got = _answer(r)
    reached = got.get("reached")
    address = _address(got.get("address"))
    if not isinstance(reached, bool) or not address:
        raise sync.SyncError("read")
    return address, reached


def never_sent(find: bytes, *names: str) -> None:
    """What never goes to dopeiptv.org readable: a device's find secret, its
    seal key and its hidden name (core/site_out.never)."""
    site_out.never(find.hex(), seal_key(find).hex(), *names)
