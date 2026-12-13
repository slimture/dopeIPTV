"""A profile's ordered Music lists. Keep file references local to this machine."""
from __future__ import annotations

import hashlib
import json
import os
import threading
from typing import Any

LISTS = "music_lists"
LOCK = threading.RLock()


def song_id(path: str) -> str:
    return hashlib.blake2b(os.fsencode(os.path.normcase(path)), digest_size=16).hexdigest()


def read(raw: Any) -> dict[str, list[str]]:
    try:
        data = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {name: rows for name, rows in data.items()
            if isinstance(rows, list) and 0 < len(name) <= 100
            and all(isinstance(v, str) and len(v) == 32 for v in rows)}
