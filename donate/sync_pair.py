"""A one-time pair code's package: the sealed sync code one of a person's
computers hands another, kept in this service's memory for a few minutes
and given once.

The app (dopeiptv/core/sync_pair.py on the testing branch): a computer that
syncs makes a short pair code, stretches it as a watch-together room code
is stretched (600 000 rounds of PBKDF2, then HKDF), seals its sync code
with a key from it and hands the result here under a *pair slot* (64 hex,
another value from the same code) with the code's credential (X-Sync-Auth,
64 hex, a third). The other computer, given the pair code by the person,
takes the package with the same slot and credential, opens it and syncs.
This service never sees the pair code, the key or the sync code; it cannot
open a package.

    every request          X-Sync-Auth (64 hex); a slot answers only to the
                           credential its PUT came with - to any other, as
                           to a slot it does not keep: 404, nothing said
    PUT    /sync/pair/<slot>         {"blob": base64}
                                     -> 201 {"ttl"} | 409 the slot is kept
                                     already | 413 | 400 | 503 MAX_PAIRS kept
    GET    /sync/pair/<slot>         -> 200 {"blob"} - once: the package is
                                     gone after it | 404 none
    GET    /sync/pair/<slot>/state   -> 200 {"state": "waiting" | "taken"}
                                     | 404 none (run out, taken back)
    DELETE /sync/pair/<slot>         -> 200 {"deleted": true | false}

What is kept, per slot, in memory alone: the package (MIN_BLOB to MAX_BLOB
bytes), the SHA-256 of its credential and when it goes; once taken, only
that it was taken, until then. Nothing is written to disk and nothing is
logged; a restart forgets every one. A slot answers to nothing TTL seconds
after its PUT, taken or not, and is gone from memory within a minute of
it: every request sweeps, and donate.py's loop sweeps (``sweep``) when
none comes. Anyone may hand one over, so there are limits: MAX_PAIRS
at once (503), and per address (donate.py, in memory only).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
import threading
import time

SLOT = re.compile(r"^[0-9a-f]{64}$")
AUTH = re.compile(r"^[0-9a-f]{64}$")
#: How long a package is kept, taken or not (seconds): the code's life.
TTL = 600
#: A package as the app seals it: a format byte, a nonce, the 32 bytes of
#: the sync code and a tag (61 bytes); a little room above for a later one.
MIN_BLOB = 1 + 12 + 16
MAX_BLOB = 256
#: A PUT's body: the package in base64 and a little JSON around it.
MAX_BODY = 1024
#: Packages kept at once, every address together - a few MB at most; one
#: who fills it from many addresses makes new short codes wait (503), the
#: long sync code works as ever.
MAX_PAIRS = 10_000


class Pairs:
    """The packages, in memory. Thread-safe; *clock* is the tests'."""

    def __init__(self, clock=time.monotonic, ttl: float = TTL, most: int = MAX_PAIRS) -> None:
        self._clock = clock
        self._ttl = ttl
        self._most = most
        self._lock = threading.Lock()
        #: slot -> [the credential's SHA-256, the package or None once taken, when it goes]
        self._kept: dict[str, list] = {}

    def _sweep(self, now: float) -> None:
        for slot in [s for s, v in self._kept.items() if v[2] <= now]:
            del self._kept[slot]

    @staticmethod
    def _hash(auth: str) -> str:
        return hashlib.sha256(auth.encode("ascii")).hexdigest()

    def _entry(self, slot: str, auth: str) -> list | None:
        """The slot's entry, only for the credential it was handed over with."""
        kept = self._kept.get(slot)
        if kept is None or not hmac.compare_digest(kept[0], self._hash(auth)):
            return None
        return kept

    def put(self, slot: str, auth: str, blob: object) -> tuple[int, dict]:
        try:
            raw = base64.b64decode(str(blob), validate=True) if isinstance(blob, str) else b""
        except (binascii.Error, ValueError):
            raw = b""
        if not MIN_BLOB <= len(raw) <= MAX_BLOB:
            return 400, {"error": "blob"}
        with self._lock:
            now = self._clock()
            self._sweep(now)
            if slot in self._kept:
                return 409, {"error": "taken"}
            if len(self._kept) >= self._most:
                return 503, {"error": "full"}
            self._kept[slot] = [self._hash(auth), raw, now + self._ttl]
        return 201, {"ttl": int(self._ttl)}

    def take(self, slot: str, auth: str) -> bytes | None:
        """The package, once: after it the slot keeps only that it was taken."""
        with self._lock:
            self._sweep(self._clock())
            kept = self._entry(slot, auth)
            if kept is None or kept[1] is None:
                return None
            blob, kept[1] = kept[1], None
            return blob

    def state(self, slot: str, auth: str) -> str | None:
        with self._lock:
            self._sweep(self._clock())
            kept = self._entry(slot, auth)
            if kept is None:
                return None
            return "waiting" if kept[1] is not None else "taken"

    def delete(self, slot: str, auth: str) -> bool:
        with self._lock:
            self._sweep(self._clock())
            if self._entry(slot, auth) is None:
                return False
            del self._kept[slot]
            return True

    def sweep(self) -> int:
        """What has run out let go now, requests or none (donate.py's
        loop, every minute): how many are left."""
        with self._lock:
            self._sweep(self._clock())
            return len(self._kept)

    def count(self) -> int:
        with self._lock:
            self._sweep(self._clock())
            return len(self._kept)


#: The service's own, for every request.
PAIRS = Pairs()
