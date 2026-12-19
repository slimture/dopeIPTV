"""Local XMLTV files selected on this desktop, outside the playlists.

A URL supplied by an account, playlist, backup or sync is never authority
to open a file. Only the file chooser records a path here. An id on its
own would also give a different source reusing that id the previous guide.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
from typing import Any


KEY = "epg_local_files"       # excluded by backup and sync in both directions


def _map(settings: Any) -> dict:
    if settings is not None:
        try:
            data = json.loads(settings.value(KEY, "") or "{}")
            if isinstance(data, dict):
                return data
        except (ValueError, TypeError, RecursionError):
            pass
    return {}


def valid(path: str) -> bool:
    """Only the name is checked here. A mapped drive may be asleep or
    away, so even a stat belongs on the worker, never in the chooser."""
    if (not isinstance(path, str) or "\x00" in path
            or not path.lower().endswith((".xml", ".xmltv", ".gz"))):
        return False
    # Qt uses either slash on Windows. Do not resolve a mapped drive to
    # its UNC name. A network URL or a raw UNC or device path is no choice.
    if len(path) >= 3 and path[0].isascii() and path[0].isalpha() and path[1:3] in (":/", ":\\"):
        return ":" not in path[3:]
    return os.name != "nt" and path.startswith("/") and not path.startswith("//")


def _source(pl: dict) -> str:
    # Preserve case in M3U paths and query strings. The cross-device sync
    # fingerprint intentionally normalises the address more aggressively.
    fields = [str(pl.get(key) or "") for key in ("kind", "server", "username", "mac")]
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def chosen(settings: Any, pl: dict | None) -> str:
    """The trusted path or "". Keep a missing file selected so its absence
    cannot silently turn on a provider's guide. No file I/O on startup."""
    if not pl or not pl.get("id"):
        return ""
    item = _map(settings).get(str(pl["id"]))
    if isinstance(item, dict) and valid(item.get("path", "")):
        if item.get("source") == _source(pl):
            return item["path"]
    return ""


def choose(settings: Any, pl: dict, path: str) -> bool:
    """Record an explicit selection or clear it with an empty string."""
    if settings is None or not pl.get("id"):
        return False
    pid = str(pl["id"])
    data = _map(settings)
    if path == "":
        if pid not in data:
            return True
        del data[pid]
    else:
        if not valid(path):
            return False
        data[pid] = {"source": _source(pl), "path": path}
    settings.setValue(KEY, json.dumps(data) if data else "")
    return True


def read(path: str, limit: int) -> bytes:
    """Read on a worker. Recheck a replaced file and never log its name."""
    try:
        if valid(path) and os.path.isabs(path) and stat.S_ISREG(os.lstat(path).st_mode):
            # A pipe or link substituted between the check and open must
            # neither hang the worker nor redirect it to another file.
            flags = (os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_BINARY", 0))
            with os.fdopen(os.open(path, flags), "rb") as f:
                info = os.fstat(f.fileno())
                if stat.S_ISREG(info.st_mode) and 0 < info.st_size <= limit:
                    data = f.read(info.st_size + 1)
                    if len(data) == info.st_size:
                        return data
    except (OSError, ValueError):
        pass
    raise ValueError("the local guide is missing, invalid, too large or changed while reading")
