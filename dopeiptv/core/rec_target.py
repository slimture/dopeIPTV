"""Revalidate a moved recording against the actual source at start time."""
from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable, Iterable
from functools import partial
from typing import Any
from urllib.parse import urlsplit

from . import connections, source_load

ARCHIVE_UNAVAILABLE = "catch-up unavailable or expired"


def stamp(playlist: dict | None) -> str:
    """Bind the move to a source and login. Password changes need no rebooking."""
    pl = playlist or {}
    if (not pl.get("id") or pl.get("disabled") or (pl.get("kind") or "xtream") != "xtream"
            or "live" in source_load.of_playlist(pl) or not pl.get("username")):
        return ""
    account = connections.account_of(pl)
    if not account or not account.startswith(("http://", "https://")):
        return ""
    value = f"{pl['id']}\0{account}\0{str(pl['server']).rstrip('/')}"
    return hashlib.sha256(value.encode()).hexdigest()


def is_archive(job: dict) -> bool:
    later = job.get("url_later")
    return isinstance(later, dict) and "archive" in later


def guarded(job: dict) -> bool:
    return "auto_target" in job or is_archive(job)


def archive_unavailable(job: dict, now: float) -> bool:
    if not is_archive(job):
        return False
    from . import rec_archive
    return not rec_archive.ready(job, now)


def matches(job: dict, playlist: dict | None) -> bool:
    later = job.get("url_later")
    if (not playlist or not playlist.get("password") or not job.get("auto_target")
            or job.get("auto_target") != stamp(playlist)
            or job.get("source_kind") != "xtream" or job.get("source") != playlist["id"]
            or not isinstance(later, dict) or later.get("source") != job["source"]):
        return False
    sid = str(job.get("stream_key") or "")
    if not sid or not sid.isascii() or not sid.isdigit() or len(sid) > 20:
        return False
    if "archive" in later:
        return isinstance(later["archive"], dict) and "stream_id" not in later
    return str(later.get("stream_id")) == sid


def _resolve(job: dict, playlist: dict, delay: Any, make_client: Callable[[dict], Any]) -> str:
    client = make_client(playlist)
    if "archive" in job["url_later"]:
        from . import rec_archive
        return rec_archive.address(job, client, delay)
    return str(client.live_url(job["stream_key"], "ts") or "")


def address_for(job: dict, playlist: dict | None, settings: Any,
                make_client: Callable[[dict], Any]) -> Callable[[], str] | None:
    if playlist is None or not matches(job, playlist):
        return None
    return partial(_resolve, job, dict(playlist), settings.value("replay_delay_min", 0), make_client)


def accounts(playlists: Iterable[dict]) -> dict[str, str]:
    """Two ports of the same host may be different doors to one login."""
    out: dict[str, str] = {}
    seen: dict[tuple[str, str], str] = {}
    for pl in playlists:
        pid = str(pl.get("id") or "")
        if not pid:
            continue
        if pid in out:
            return {}
        account = connections.account_of(pl)
        if account:
            url, user = account.split("|", 1)
            key = ((urlsplit(url).hostname or "").casefold(), user.casefold())
            out[pid] = seen.setdefault(key, pid)
        else:
            out[pid] = pid
    return out


def reserved(jobs: Iterable[dict]) -> set[str]:
    """Count a moved job against the same aliases even after it started."""
    return {str(j["source"]) for j in jobs if j.get("source") and guarded(j)
            and (j.get("status") == "recording" or j.get("status") == "scheduled"
                 and (j.get("_opening") or j.get("_asking") is not None))}


def with_reservations(playlists: list[dict], normal: dict[str, str], sources: set[str]) -> dict[str, str]:
    if not sources:
        return normal
    strict = accounts(playlists)
    held = {strict[p] for p in sources if p in strict}
    return {p: strict[p] if strict.get(p) in held else key for p, key in normal.items()}


def idle(job: dict, accounts: dict[str, str], jobs: Iterable[dict], sessions: Iterable[Any]) -> bool:
    """An evicted ingest or cancelled feed can outlive its entry in the ledger.
    Only discount reader threads still owned by an identified other account.
    """
    target = accounts.get(job.get("source", ""))
    if not target or job.get("_yielding"):
        return False
    other = set()
    for item in jobs:
        if item is job:
            continue
        if item.get("status") != "recording" and not (
                item.get("status") == "scheduled" and
                (item.get("_opening") or item.get("_asking") is not None)):
            continue
        if accounts.get(str(item.get("source") or ""), target) == target:
            return False
        feed = item.get("_feed")
        if feed is not None:
            other.add(feed._thread)
            other.add(feed.ingest._thread)
    for session in sessions:
        if accounts.get(getattr(session, "source", ""), target) != target:
            other.add(session.ingest._thread)
    return not any(isinstance(t, connections.StreamReader) and t not in other
                   for t in threading.enumerate())
