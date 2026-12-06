"""What the .strm files open on server mode, and only that
(services/vod_serve.py serves it, core/strm_export.py writes the files).

The files carry a key of their own - never server mode's playlist token:
each export folder one (``new_key``: 192 bits from ``secrets``), kept in
the folder's manifest beside the files that already hold it, and in the
settings only as its SHA-256 (``KEYS``: export id -> hash, at most
``KEYS_MAX``). A later export to the same folder takes the same key while
its hash is still kept, so the files go on working. The key opens the
/vod/ addresses alone (services/home_server.py compares it through
core/home_gate.py, a wrong one counted there) - never a stream, the tuner,
the playlist, the guide, the page or its API. ``forget`` - "Forget the
.strm files' key" in Settings and on server mode's page - lets go of every
hash: every exported file stops working until the next export writes a
new key.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
from typing import Any

from .log import log

#: Settings: export id -> the SHA-256 (hex) of its key.
KEYS = "nerd_server_strm_keys"
KEYS_MAX = 16
_EXPORT_ID = re.compile(r"[0-9a-f]{16}")
_HASH = re.compile(r"[0-9a-f]{64}")
_KEY = re.compile(r"[A-Za-z0-9_-]{32,128}")


def new_export_id() -> str:
    return secrets.token_hex(8)


def new_key() -> str:
    """A key for an export's files: 192 bits from ``secrets``."""
    return secrets.token_urlsafe(24)


def key_hash(key: str) -> str:
    return hashlib.sha256(str(key).encode("utf-8", "replace")).hexdigest()


def valid_key(key: Any) -> bool:
    return isinstance(key, str) and bool(_KEY.fullmatch(key))


def read_keys(settings: Any) -> dict[str, str]:
    """The kept keys' hashes (export id -> SHA-256 hex), as they read."""
    try:
        data = json.loads(str(settings.value(KEYS, "") or "{}"))
    except (TypeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in list(data.items())[:KEYS_MAX]
            if isinstance(k, str) and _EXPORT_ID.fullmatch(k)
            and isinstance(v, str) and _HASH.fullmatch(v)}


def keep_key(settings: Any, export_id: str, key: str) -> None:
    """Export *export_id*'s key kept - as its hash alone; the oldest let go
    past KEYS_MAX (its files then stop working)."""
    keys = read_keys(settings)
    keys.pop(export_id, None)
    keys[export_id] = key_hash(key)
    while len(keys) > KEYS_MAX:
        keys.pop(next(iter(keys)))
    settings.setValue(KEYS, json.dumps(keys))


def key_for(settings: Any, export_id: Any, key: Any) -> bool:
    """Whether *key* is export *export_id*'s, still kept."""
    if not (isinstance(export_id, str) and _EXPORT_ID.fullmatch(export_id) and valid_key(key)):
        return False
    import hmac
    want = read_keys(settings).get(export_id)
    return want is not None and hmac.compare_digest(want, key_hash(key))


def forget(settings: Any) -> None:
    """Every key let go: every exported file stops working until the next
    export writes a new key."""
    settings.setValue(KEYS, "{}")
    try:
        settings.remove(KEYS)
    except Exception:
        pass
    log.info("strm: the .strm files' keys forgotten - every exported file stops working")
