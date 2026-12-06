"""The home server's paired devices (docs/design/server-api.md, section 6):
each with a token of its own, kept on the server only as its hash, and its
scopes. No Qt.

A device (``Device``, kept in ``nerd_server_devices`` as a JSON list - never
synced, never in a backup): ``id`` (``d_`` and 16 hex digits from
``secrets``), ``name`` (what the device said, at most NAME_MAX characters,
control and format characters taken out - always shown as plain text),
``kind`` (KINDS), ``scopes``, ``kids``, ``token_sha256``, ``created`` and
``seen`` - the *day* it last asked, nothing finer, and no address - and,
for a kids device, ``profile``: the kids profile it belongs to
(core/profiles.py), whose "Only what a grown-up allows" its lineup takes
(services/server_api.py); a kids device without one, or whose profile is
gone, gets nothing.

The token: 32 bytes from ``secrets``, handed to the device once as
``dpt1_<base64url>`` (48 characters: the prefix lets a secret scanner find
a leaked one). Only ``SHA-256(token text)`` is kept; a request's token is
hashed and compared with every device's hash with ``hmac.compare_digest``
(``DeviceStore.by_token``) - a stolen device list opens nothing.

Scopes (``allows``): ``watch`` within ``record`` within ``admin``;
``metrics`` and ``xtream`` open nothing else. A kids device is never more
than ``watch`` (``parse_one``), whatever its record says.

The stored list is read as from outside (``parse_devices``: a settings file
restored, edited by hand or planted): at most RAW_MAX characters, JSON held
to core/safe_json's depth, every field checked - a device with any field
wrong is left out, never half taken.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import threading
import time
import unicodedata
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Callable

from . import num, safe_json

K_DEVICES = "nerd_server_devices"
#: Every scope there is, and the ladder of the first three.
SCOPES = ("watch", "record", "admin", "metrics", "xtream")
LADDER = ("watch", "record", "admin")
KINDS = ("desktop", "phone", "tablet", "apple-tv", "android-tv", "web", "cli", "xtream",
         "metrics", "other")
TOKEN_PREFIX = "dpt1_"
TOKEN_BYTES = 32
_TOKEN = re.compile(r"dpt1_[A-Za-z0-9_-]{43}")
_ID = re.compile(r"d_[0-9a-f]{16}")
_HASH = re.compile(r"[0-9a-f]{64}")
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
#: A profile's id as core/profiles makes them (and "me").
_PROFILE = re.compile(r"[A-Za-z0-9_-]{1,32}")
NAME_MAX = 64
#: Devices a server keeps; one more is refused (``Full``).
MAX_DEVICES = 64
#: The stored list is read no further than this.
RAW_MAX = 256 * 1024
#: The earliest and latest ``created`` taken (seconds since 1970).
_TIME_MAX = 10 ** 11


class Full(ValueError):
    """The server keeps MAX_DEVICES devices already."""


def new_token() -> str:
    """A device's token: ``dpt1_`` and 32 bytes from ``secrets`` in base64url."""
    return TOKEN_PREFIX + secrets.token_urlsafe(TOKEN_BYTES)


def token_hash(token: str) -> str:
    """What the server keeps of a token: SHA-256 of its text, 64 hex."""
    return hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()


def token_form(text: Any) -> bool:
    """Whether *text* is written as a device's token is."""
    return isinstance(text, str) and _TOKEN.fullmatch(text) is not None


def clean_name(text: Any, default: str = "") -> str:
    """A device's name as it is kept and shown: control, format and
    separator characters taken out (a terminal's escape, a right-to-left
    override, a line's end), runs of space made one, at most NAME_MAX
    characters; *default* for none."""
    if not isinstance(text, str):
        return default
    kept = []
    for ch in text[:NAME_MAX * 4]:
        cat = unicodedata.category(ch)
        if cat in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"):
            continue
        kept.append(" " if cat == "Zs" else ch)
    name = " ".join("".join(kept).split())[:NAME_MAX].strip()
    return name or default


def clean_kind(text: Any) -> str:
    """A device's kind: one of KINDS, else "other"."""
    kind = text.strip().lower() if isinstance(text, str) else ""
    return kind if kind in KINDS else "other"


def clean_scopes(value: Any) -> tuple[str, ...]:
    """The scopes of *value* (a list) that there are, each once, in SCOPES'
    order."""
    if not isinstance(value, (list, tuple)):
        return ()
    given = {s for s in value[:16] if isinstance(s, str)}
    return tuple(s for s in SCOPES if s in given)


def allows(scopes: Any, need: str) -> bool:
    """Whether *scopes* open *need*: ``watch`` within ``record`` within
    ``admin``; ``metrics`` and ``xtream`` only themselves."""
    have = clean_scopes(scopes)
    if need in LADDER:
        ranks = [LADDER.index(s) for s in have if s in LADDER]
        return bool(ranks) and max(ranks) >= LADDER.index(need)
    return need in have


def today(clock: Callable[[], float] = time.time) -> str:
    """The day as ``seen`` keeps it (UTC)."""
    return datetime.fromtimestamp(clock(), timezone.utc).strftime("%Y-%m-%d")


@dataclass(frozen=True)
class Device:
    id: str
    name: str
    kind: str
    scopes: tuple[str, ...]
    kids: bool
    token_sha256: str
    created: int
    seen: str = ""
    #: A kids device's kids profile (its id); "" for any other device.
    profile: str = ""
    #: The one this computer's dopeiptvctl holds (services/server_api.py):
    #: never stored, never listed.
    local: bool = field(default=False, compare=False)

    def public(self) -> dict[str, Any]:
        """What a client is told of it - never its token's hash."""
        return {"id": self.id, "name": self.name, "kind": self.kind,
                "scopes": list(self.scopes), "kids": self.kids, "created": self.created,
                "seen": self.seen or None, "profile": self.profile or None}

    def stored(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "kind": self.kind,
                "scopes": list(self.scopes), "kids": self.kids,
                "token_sha256": self.token_sha256, "created": self.created, "seen": self.seen,
                "profile": self.profile}

    def may(self, need: str) -> bool:
        return allows(self.scopes, need)


def parse_one(obj: Any) -> Device | None:
    """One stored device, or None when any field is wrong."""
    if not isinstance(obj, dict):
        return None
    did, digest = obj.get("id"), obj.get("token_sha256")
    if not (isinstance(did, str) and _ID.fullmatch(did)):
        return None
    if not (isinstance(digest, str) and _HASH.fullmatch(digest)):
        return None
    name = clean_name(obj.get("name"))
    kids = obj.get("kids") is True
    scopes = clean_scopes(obj.get("scopes"))
    if kids:
        scopes = ("watch",) if any(s in LADDER for s in scopes) else ()
    if not scopes:
        return None
    created = num.whole(obj.get("created"), 0, lo=0, hi=_TIME_MAX)
    seen = obj.get("seen")
    seen = seen if isinstance(seen, str) and _DAY.fullmatch(seen) else ""
    profile = obj.get("profile")
    profile = profile if kids and isinstance(profile, str) and _PROFILE.fullmatch(profile) else ""
    return Device(did, name or "Device", clean_kind(obj.get("kind")), scopes, kids, digest,
                  created, seen, profile)


def parse_devices(raw: Any) -> list[Device]:
    """The stored list, as from outside: every device that reads, each id
    and token once, at most MAX_DEVICES; [] for anything that is no list."""
    if isinstance(raw, (list, tuple)):
        data: Any = list(raw)
    else:
        text = raw if isinstance(raw, str) else ""
        if not text.strip() or len(text) > RAW_MAX:
            return []
        try:
            data = safe_json.loads(text)
        except ValueError:
            return []
    if not isinstance(data, list):
        return []
    out: list[Device] = []
    ids: set[str] = set()
    digests: set[str] = set()
    for item in data[:MAX_DEVICES * 2]:
        d = parse_one(item)
        if d is None or d.id in ids or d.token_sha256 in digests:
            continue
        ids.add(d.id)
        digests.add(d.token_sha256)
        out.append(d)
        if len(out) >= MAX_DEVICES:
            break
    return out


class DeviceStore:
    """The paired devices in the server's settings (K_DEVICES), read and
    written under *lock* - the host's own where it has one (the headless
    server's settings are shared by its threads)."""

    def __init__(self, settings: Any, lock: Any = None,
                 clock: Callable[[], float] = time.time) -> None:
        self.settings = settings
        self.lock = lock if lock is not None else threading.RLock()
        self.clock = clock
        self._raw: Any = None
        self._list: list[Device] = []

    # -- reading ---------------------------------------------------------------------------
    def devices(self) -> list[Device]:
        with self.lock:
            raw = self.settings.value(K_DEVICES, "")
            if raw != self._raw:
                self._raw, self._list = raw, parse_devices(raw)
            return list(self._list)

    def get(self, did: str) -> Device | None:
        return next((d for d in self.devices() if d.id == did), None)

    def by_token(self, token: Any) -> Device | None:
        """The device whose token *token* is - its hash compared with every
        device's in constant time; None for none."""
        if not token_form(token):
            return None
        digest = token_hash(token).encode("ascii")
        found = None
        for d in self.devices():
            if hmac.compare_digest(digest, d.token_sha256.encode("ascii")):
                found = d
        return found

    # -- writing ---------------------------------------------------------------------------
    def _write(self, devices: list[Device]) -> None:
        raw = json.dumps([d.stored() for d in devices], ensure_ascii=False,
                         separators=(",", ":")) if devices else ""
        if raw:
            self.settings.setValue(K_DEVICES, raw)
        else:
            self.settings.remove(K_DEVICES)
        try:
            self.settings.sync()
        except Exception:  # a store of a test's has none  # noqa: BLE001
            pass
        self._raw, self._list = (raw if raw else self.settings.value(K_DEVICES, "")), list(devices)

    def add(self, name: Any, kind: Any, scopes: Any, kids: bool = False,
            profile: str = "") -> tuple[Device, str]:
        """A device paired: (its record, its token - handed out once). A kids
        device names its kids *profile*. ValueError for no scope, or a kids
        device without a profile; Full when the server keeps MAX_DEVICES."""
        sc = clean_scopes(scopes)
        if kids:
            sc = ("watch",) if any(s in LADDER for s in sc) else ()
            if not (isinstance(profile, str) and _PROFILE.fullmatch(profile)):
                raise ValueError("a kids device belongs to a kids profile")
        if not sc:
            raise ValueError("no scope")
        with self.lock:
            have = self.devices()
            if len(have) >= MAX_DEVICES:
                raise Full(f"the server keeps {MAX_DEVICES} devices")
            taken = {d.id for d in have}
            did = "d_" + secrets.token_hex(8)
            while did in taken:
                did = "d_" + secrets.token_hex(8)
            token = new_token()
            dev = Device(did, clean_name(name, "Device"), clean_kind(kind), sc, bool(kids),
                         token_hash(token), int(self.clock()), today(self.clock),
                         profile if kids else "")
            self._write(have + [dev])
        return dev, token

    def revoke(self, did: str) -> Device | None:
        """The device taken away: its token opens nothing from now on."""
        with self.lock:
            have = self.devices()
            gone = next((d for d in have if d.id == did), None)
            if gone is not None:
                self._write([d for d in have if d.id != did])
            return gone

    def new_token_for(self, did: str) -> str | None:
        """A new token for the device - the old one stops at once."""
        with self.lock:
            have = self.devices()
            for i, d in enumerate(have):
                if d.id == did:
                    token = new_token()
                    have[i] = replace(d, token_sha256=token_hash(token))
                    self._write(have)
                    return token
        return None

    def saw(self, did: str) -> None:
        """The device asked today: its day kept - written once a day at most."""
        day = today(self.clock)
        with self.lock:
            have = self.devices()
            for i, d in enumerate(have):
                if d.id == did and d.seen != day:
                    have[i] = replace(d, seen=day)
                    self._write(have)
                    return
