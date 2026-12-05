"""A short one-time code that adds a computer to sync: Settings > Sync >
Add another computer on one that syncs already, and on the new one the
code typed where the sync code goes (Settings > Sync's Join, the first-run
guide's Bring step).

The sync code is 256 random bits, 52 characters to copy by hand. The *pair
code* is ten characters from Watch together's alphabet (no 0/O, no 1/I/L),
about 50 bits, shown as two groups of five (``K7PQM-2XDH9``), and it lives
for TTL seconds. It is stretched as a room code is (core/together.py:
STRETCH rounds of PBKDF2, then HKDF-SHA256 as core/sync.py derives its
key), under labels of its own: the *pair slot* the site keeps the package
under (64 hex), the *key* it is sealed with (ChaCha20-Poly1305,
core/chacha20poly1305.py) and the *credential* every request carries
(core/sync.AUTH_HEADER; the site keeps only its SHA-256, bound by the
first request), asked through core/sync.SiteCall as sync asks. The computer that syncs seals its sync code with that key
and hands it to the site (``offer``); the new computer, given the pair
code, takes it with the same slot and credential (``take``), opens it and
joins with the sync code as if it had been typed - every question a join
asks (an old copy) as before.

What dopeiptv.org gets: the pair slot, the credential and the sealed
package - never the pair code, the key or the sync code. It keeps the
package in its memory alone, nothing on disk, at most TTL seconds, and
gives it once: the first read with the credential takes it away
(donate/sync_pair.py on the website branch). The computer that made the
code looks whether it was taken (``state``) and takes it back when the
person closes the window before (``cancel``).

The honest limit: while the package waits, the sync code in it is guarded
by the pair code's 50 bits and the stretching, not by its own 256 bits. A
site that broke its word and kept the package could try codes against it
- against its slot alone, which a guess's slot is checked against, the
package then opened with the code found. Each try costs STRETCH rounds,
on the order of a thousand years of one of today's graphics cards for one
package (a year for a thousand of them), but a cost one can pay, where
against the sync code there is none.
Whoever sees the pair code within those minutes can join, as whoever sees
the sync code can at any time.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
from dataclasses import dataclass
from typing import Any

from . import chacha20poly1305 as aead
from . import site_out, sync, together
from .log import log, register_secrets

ENDPOINT = sync.ENDPOINT + "pair/"
#: How long the site keeps a package (seconds) - the code's whole life.
TTL = 600
ALPHABET = together.ALPHABET
CODE_LEN = together.CODE_LEN
STRETCH = together.STRETCH
FORMAT = 1
_SALT = b"dopeIPTV sync pair v1"
_AAD = b"dopeIPTV sync pair v1"
#: A sealed package: the format byte, the nonce, the 32 bytes and the tag.
BLOB_LEN = 1 + 12 + 32 + 16
#: How often the computer that made a code looks whether it was taken.
LOOK_EVERY = 5.0
#: New codes tried when the site already keeps one under a slot (it never
#: happens by chance; a site that says so every time is not believed).
_TRIES = 3


def new_code() -> str:
    """A pair code in its shown form: two groups of five."""
    return together.format_code("".join(secrets.choice(ALPHABET) for _ in range(CODE_LEN)))


def parse_code(text: str) -> str | None:
    """A pair code as typed or pasted (any case, any separators) in its
    shown form, or None for anything that is not one - a sync code is not."""
    return together.parse_code(text)


def _stretched(code: str) -> bytes:
    shown = parse_code(code)
    if shown is None:
        raise ValueError("not a pair code")
    raw = shown.replace("-", "")
    # Whoever has it may join, for a few minutes: never in a log, never sent.
    register_secrets(shown, raw, shown.lower())
    site_out.never(shown, raw, shown.lower())
    return hashlib.pbkdf2_hmac("sha256", raw.encode("ascii"), _SALT, STRETCH, 32)


def derive(code: str) -> tuple[str, bytes, str]:
    """(pair slot, key, credential) for a pair code, each from its own HKDF
    label of the stretched code - one says nothing about the others. Worked
    out each time, never kept: a code given up leaves nothing of it behind
    but what the log's mask holds to keep it out of a line."""
    seed = _stretched(code)
    auth = sync.hkdf(seed, _SALT, b"auth", 32).hex()
    register_secrets(auth)
    return (sync.hkdf(seed, _SALT, b"slot", 32).hex(), sync.hkdf(seed, _SALT, b"key", 32), auth)


def seal(key: bytes, slot: str, raw: bytes) -> bytes:
    """The sync code *raw* (32 bytes) sealed for the site to keep: bound to
    its slot, so a package moved under another slot does not open."""
    if len(raw) != 32:
        raise ValueError("a sync code is 32 bytes")
    nonce = secrets.token_bytes(12)
    head = bytes([FORMAT])
    return head + nonce + aead.encrypt(key, nonce, raw, _AAD + head + slot.encode("ascii"))


def unseal(key: bytes, slot: str, blob: bytes) -> bytes:
    """The sync code in a package, or SyncError("read") for anything that
    is not one sealed with *key* under *slot*."""
    if len(blob) != BLOB_LEN or blob[0] != FORMAT:
        raise sync.SyncError("read")
    try:
        raw = aead.decrypt(key, blob[1:13], blob[13:], _AAD + blob[:1] + slot.encode("ascii"))
    except ValueError as e:
        raise sync.SyncError("read") from e
    if len(raw) != 32 or sync.parse_code(sync.format_code(raw)) != raw:
        raise sync.SyncError("read")
    return raw


class _Remote(sync.SiteCall):
    """The site's side of one pair slot: sync's own way out (https to
    dopeiptv.org alone, no redirect, never from a modified build), its own
    answers."""

    def offer(self, blob: bytes) -> bool:
        """The package handed over; False when the site keeps one there
        already (a new code is made)."""
        sealed = site_out.sealed(base64.b64encode(blob).decode("ascii"))
        r = self._call("PUT", {"blob": sealed})
        if r.status_code in (200, 201):
            return True
        if r.status_code == 409:
            return False
        raise self._fail(r.status_code)

    def take(self) -> bytes | None:
        """The package, once; None for none (a code mistyped, used or run out)."""
        r = self._call("GET")
        if r.status_code in (404, 410):
            return None
        if r.status_code != 200:
            raise self._fail(r.status_code)
        try:
            blob = base64.b64decode(str(r.json().get("blob") or ""), validate=True)
        except (ValueError, TypeError, AttributeError) as e:
            raise sync.SyncError("read") from e
        return blob or None

    def state(self) -> str:
        """"waiting", "taken" - or "gone" (run out, taken back, a restart)."""
        r = self._call("GET")
        if r.status_code in (404, 410):
            return "gone"
        if r.status_code != 200:
            raise self._fail(r.status_code)
        try:
            state = r.json().get("state")
        except (ValueError, AttributeError) as e:
            raise sync.SyncError("read") from e
        return state if state in ("waiting", "taken") else "gone"

    def cancel(self) -> None:
        self._call("DELETE")


def _remote(slot: str, auth: str, endpoint: str | None, tail: str = "") -> _Remote:
    return _Remote((endpoint or ENDPOINT) + slot + tail, auth=auth)


@dataclass
class Offer:
    """A pair code handed out: what the window shows and asks about."""
    code: str
    slot: str
    auth: str
    #: time.monotonic() when the site lets it go.
    until: float

    def left(self, now: float | None = None) -> int:
        """Whole seconds the code still works."""
        return max(0, int(self.until - (time.monotonic() if now is None else now)))

    def __repr__(self) -> str:
        return f"Offer(left={self.left()})"


def offer(raw: bytes, endpoint: str | None = None) -> Offer:
    """A new pair code for the sync code *raw*, its package handed to the
    site. Blocking - a worker's. SyncError as core/sync.Remote raises it."""
    for _ in range(_TRIES):
        code = new_code()
        slot, key, auth = derive(code)
        if _remote(slot, auth, endpoint).offer(seal(key, slot, raw)):
            log.info("sync: a pair code handed out, %d min", TTL // 60)
            return Offer(code, slot, auth, time.monotonic() + TTL)
    raise sync.SyncError("busy")


def state(made: Offer, endpoint: str | None = None) -> str:
    """Whether the other computer took it: "waiting", "taken" or "gone"."""
    return _remote(made.slot, made.auth, endpoint, "/state").state()


def cancel(made: Offer, endpoint: str | None = None) -> None:
    """The package taken back (the window closed before it was taken)."""
    try:
        _remote(made.slot, made.auth, endpoint).cancel()
    except sync.SyncError as e:
        log.info("sync: a pair code not taken back (%s) - the site lets it go itself", e.kind)


def take(code: str, endpoint: str | None = None) -> bytes:
    """The sync code a pair code stands for, its package taken from the
    site. SyncError("pair") when the site has none under it (mistyped,
    used, or run out); "read" when what came does not open."""
    slot, key, auth = derive(code)
    blob = _remote(slot, auth, endpoint).take()
    if blob is None:
        raise sync.SyncError("pair")
    raw = unseal(key, slot, blob)
    log.info("sync: a pair code taken - joining")
    return raw


def code_kind(text: Any) -> str:
    """What the person typed where a sync code goes: "sync", "pair" or ""."""
    if sync.parse_code(str(text or "")) is not None:
        return "sync"
    if parse_code(str(text or "")) is not None:
        return "pair"
    return ""
