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
hash and of what they opened: every exported file stops working until the
next export writes a new key.

What each export wrote (``TITLES``, a file of the app's own beside its
settings, 0600): per export id, per source, its films' ids and its
episodes' (series id, episode id) - exactly the titles its files point at,
written again by the export each time its folder's manifest is
(``keep_titles``). A /vod/ address opens a title only when the export its
key belongs to wrote it (``Served.wrote``): a guessed id of another title
is no title, and one a later export no longer holds is none either. Read
as from outside (``read_titles``: bounded, no link followed, each id of a
provider id's form).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
import threading
from typing import Any

from .log import log

#: Settings: export id -> the SHA-256 (hex) of its key.
KEYS = "nerd_server_strm_keys"
KEYS_MAX = 16
_EXPORT_ID = re.compile(r"[0-9a-f]{16}")
_HASH = re.compile(r"[0-9a-f]{64}")
_KEY = re.compile(r"[A-Za-z0-9_-]{32,128}")
_ID = re.compile(r"[0-9A-Za-z_-]{1,40}")
#: What the exports wrote, beside the settings.
TITLES = "strm-titles.json"
TITLES_MAX = 64 << 20
#: At most this many titles an export (a big provider's whole catalogue).
TITLES_PER_EXPORT = 400_000

#: An export's titles: source id -> ("m", film id) / ("e", series id, episode id).
Titles = dict[str, set[tuple[str, ...]]]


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


def path_for(settings: Any) -> str:
    """Where TITLES lives for *settings*: beside its file, or - a macOS
    plist, Windows' registry - beside the app's own resume file; "" where
    there is no such folder (then no title is opened)."""
    from .rec_claims import ClaimsUnavailable, folder_for
    try:
        return os.path.join(os.path.dirname(folder_for(settings)), TITLES)
    except (ClaimsUnavailable, OSError):
        return ""


_LOCK = threading.Lock()


def read_titles(path: str) -> dict[str, Titles]:
    """Every export's titles in *path* (export id -> source -> titles) -
    read as from outside: bounded, no link followed, each id checked; {}
    for none or one damaged."""
    from . import safe_json
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    except OSError:
        return {}
    try:
        with os.fdopen(fd, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                return {}
            raw = fh.read(TITLES_MAX + 1)
    except OSError:
        return {}
    if len(raw) > TITLES_MAX:
        return {}
    try:
        data = safe_json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return {}
    exports = data.get("exports") if isinstance(data, dict) else None
    out: dict[str, Titles] = {}
    for eid, sources in (exports.items() if isinstance(exports, dict) else ()):
        if not (isinstance(eid, str) and _EXPORT_ID.fullmatch(eid)) or not isinstance(sources, dict):
            continue
        got: Titles = {}
        count = 0
        for pid, entry in sources.items():
            if not isinstance(pid, str) or not 0 < len(pid) <= 128 or not isinstance(entry, dict):
                continue
            titles: set[tuple[str, ...]] = set()
            films = entry.get("m")
            for fid in films if isinstance(films, list) else []:
                if isinstance(fid, str) and _ID.fullmatch(fid):
                    titles.add(("m", fid))
            series = entry.get("e")
            for sid, eps in (series.items() if isinstance(series, dict) else ()):
                if not (isinstance(sid, str) and _ID.fullmatch(sid)) or not isinstance(eps, list):
                    continue
                for ep in eps:
                    if isinstance(ep, str) and _ID.fullmatch(ep):
                        titles.add(("e", sid, ep))
            count += len(titles)
            if count > TITLES_PER_EXPORT:
                break
            got[pid] = titles
        out[eid] = got
    return out


def _encoded(exports: dict[str, Titles]) -> bytes:
    data: dict[str, Any] = {}
    for eid, sources in exports.items():
        d: dict[str, Any] = {}
        for pid, titles in sources.items():
            films = sorted(t[1] for t in titles if t[0] == "m")
            series: dict[str, list[str]] = {}
            for t in titles:
                if t[0] == "e":
                    series.setdefault(t[1], []).append(t[2])
            d[pid] = {"m": films, "e": {s: sorted(e) for s, e in sorted(series.items())}}
        data[eid] = d
    return json.dumps({"version": 1, "exports": data}, separators=(",", ":")).encode("utf-8")


def _write(path: str, exports: dict[str, Titles]) -> None:
    tmp = f"{path}.{secrets.token_hex(4)}.part"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_BINARY", 0), 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(_encoded(exports))
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def keep_titles(path: str, export_id: str, titles: Titles, kept: set[str] | None = None) -> None:
    """Export *export_id* wrote exactly *titles* now (its other exports'
    left as they are; with *kept*, an export whose key is no longer kept let
    go)."""
    if not path:
        return
    with _LOCK:
        exports = read_titles(path)
        if kept is not None:
            exports = {k: v for k, v in exports.items() if k in kept}
        exports[export_id] = {pid: set(t) for pid, t in titles.items() if t}
        _write(path, exports)


def forget(settings: Any, path: str | None = None) -> None:
    """Every key and what it opened let go: every exported file stops
    working until the next export writes a new key."""
    settings.setValue(KEYS, "{}")
    try:
        settings.remove(KEYS)
    except Exception:
        pass
    try:
        p = path if path is not None else path_for(settings)
        if p:
            with _LOCK:
                os.unlink(p)
    except FileNotFoundError:
        pass
    except Exception as e:
        log.info("strm: what the exports wrote not removed (%s)", type(e).__name__)
    log.info("strm: the .strm files' keys forgotten - every exported file stops working")


class Served:
    """What the server opens, read again only when the file changed."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._stamp: tuple[int, int] | None = None
        self._exports: dict[str, Titles] = {}
        self._lock = threading.Lock()

    def wrote(self, export_id: str, pid: str, title: tuple[str, ...]) -> bool:
        """Whether export *export_id* wrote *title* of source *pid*."""
        try:
            st = os.stat(self.path)
            stamp: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = None
        with self._lock:
            if stamp != self._stamp:
                self._exports = read_titles(self.path) if stamp is not None else {}
                self._stamp = stamp
            return title in self._exports.get(export_id, {}).get(pid, set())
