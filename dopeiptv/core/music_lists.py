"""A profile's ordered Music lists. Keep file references local to this machine."""
from __future__ import annotations

import hashlib
import json
import os
import threading
from typing import Any

LISTS = "music_lists"
STARS = "music_stars"
LEGACY_STARS = "Star"  # Earlier phone builds starred songs in this playlist.
STARS_MAX = 20_000
LOCK = threading.RLock()


def song_id(path: str) -> str:
    return hashlib.blake2b(os.fsencode(os.path.normcase(path)), digest_size=16).hexdigest()


def stars(raw: Any) -> list[str]:
    """Newest first. Local references survive a temporarily missing disk."""
    if not isinstance(raw, str) or len(raw) > 1 << 20:
        return []
    try:
        keys = json.loads(raw)
    except (ValueError, RecursionError):
        return []
    if not isinstance(keys, list):
        return []
    return list(dict.fromkeys(k for k in keys[:STARS_MAX] if isinstance(k, str) and len(k) == 32))


def favorites(raw: Any, lists: dict[str, list[str]]) -> list[str]:
    """Keep both sources in order, even while a disk is disconnected."""
    return list(dict.fromkeys([*stars(raw), *lists.get(LEGACY_STARS, [])]))


def set_star(settings: Any, key: str, song: str, want: bool, lists_key: str = LISTS) -> bool:
    """Change one song under the same lock for desktop and paired writers."""
    with LOCK:
        ids = stars(settings.value(key, "[]"))
        lists = read(settings.value(lists_key, "{}"))
        merged = favorites(settings.value(key, "[]"), lists)
        if (song in merged) == want:
            return True
        if want:
            if len(merged) >= STARS_MAX:
                return False
            ids.insert(0, song)
        else:
            if song in ids:
                ids.remove(song)
            if song in lists.get(LEGACY_STARS, []):
                lists[LEGACY_STARS] = [ref for ref in lists[LEGACY_STARS] if ref != song]
                settings.setValue(lists_key, json.dumps(lists, ensure_ascii=False))
        settings.setValue(key, json.dumps(ids))
        settings.sync()
        return True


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
