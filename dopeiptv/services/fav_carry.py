"""Favourite channels carried to another source, no Qt.

Each source keeps its own favourites (core/stores.FavoriteStore under
``favorites_<source id>``). One the person adds - a new provider, a second
account - starts with none, so the window asks once, for that source: "Nordic
has 31 of your 34 favourite channels from Pirat - copy them?" (ui/
mw_fav_folders.py). This works out the answer:

- ``pick_source``: which other source to carry from - the one with the most
  favourite channels, the person's order deciding a tie;
- ``plan``: that source's favourites found among this source's channels, by
  failover's rule (services/failover.py: the same guide id, else the same name
  once case, punctuation, a country prefix and quality words are set aside),
  folder by folder - each channel once per folder, this source's own row,
  never one its lists leave out (the caller filters *rows*);
- ``offered`` / ``with_offered``: the sources asked about already, a
  profile's own (``KEY``), so nobody is asked twice.

Nothing leaves the computer: the lists are the sources' own, as read anyway.
"""
from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from ..core import safe_json
from .failover import name_key

#: The sources the person was asked about already (a profile's own).
KEY = "fav_carry_offered"
#: The most kept: a household does not add hundreds of sources.
OFFERED_MAX = 200


@dataclass(frozen=True)
class Plan:
    """What would be carried: *found* folder -> this source's rows (the
    default bucket under its own name), *matched* of *total* distinct
    favourite channels found."""
    found: Mapping[str, list[dict]] = field(default_factory=dict)
    matched: int = 0
    total: int = 0


def _epg(row: Mapping) -> str:
    return str(row.get("epg_channel_id") or row.get("_epg_own") or "").strip().casefold()


def _ident(row: Mapping) -> str:
    """A favourite's channel across folders: its guide id, else its name."""
    return _epg(row) or "n:" + name_key(str(row.get("name") or ""))


def plan(groups: Mapping[str, Sequence[Mapping]], rows: Iterable[Mapping]) -> Plan:
    """*groups* (another source's favourites, folder -> rows) found among
    *rows* (this source's channels, as its lists show them)."""
    by_epg: dict[str, dict] = {}
    by_name: dict[str, dict] = {}
    for r in rows:
        if not isinstance(r, Mapping) or r.get("stream_id") is None:
            continue
        e = _epg(r)
        if e and e not in by_epg:
            by_epg[e] = dict(r)
        n = name_key(str(r.get("name") or ""))
        if n and n not in by_name:
            by_name[n] = dict(r)
    found: dict[str, list[dict]] = {}
    seen: set[str] = set()
    hit: set[str] = set()
    for folder, items in groups.items():
        kept: list[dict] = []
        ids: set[str] = set()
        for item in items or ():
            if not isinstance(item, Mapping):
                continue
            ident = _ident(item)
            if ident in ("", "n:"):
                continue
            seen.add(ident)
            e = _epg(item)
            row = by_epg.get(e) if e else None
            if row is None:
                n = name_key(str(item.get("name") or ""))
                row = by_name.get(n) if n else None
            if row is None or str(row["stream_id"]) in ids:
                continue
            ids.add(str(row["stream_id"]))
            kept.append(dict(row))
            hit.add(ident)
        if kept:
            found[str(folder)] = kept
    return Plan(found, len(hit), len(seen))


def pick_source(counts: Sequence[tuple[str, int]]) -> str | None:
    """The source to carry from: of (source id, favourite channels) in the
    person's order, the one with the most - the first of those on a tie;
    None when none has any."""
    best: tuple[str, int] | None = None
    for pid, n in counts:
        if n > 0 and (best is None or n > best[1]):
            best = (pid, n)
    return best[0] if best else None


def offered(raw: object) -> set[str]:
    """The sources asked about already, as kept (read as from outside)."""
    try:
        data = safe_json.loads(raw) if isinstance(raw, str) and raw else []
    except ValueError:
        return set()
    if not isinstance(data, list):
        return set()
    return {str(x) for x in data[-OFFERED_MAX:] if isinstance(x, (str, int)) and str(x)}


def with_offered(raw: object, pid: str) -> str:
    """*raw* with source *pid* asked about too, as kept."""
    have = [p for p in sorted(offered(raw)) if p != pid]
    return json.dumps((have + [str(pid)])[-OFFERED_MAX:])
