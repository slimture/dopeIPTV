"""Choose one alternative for a live retry from already loaded channels.

The window checks opt-in and playback permissions. It calls prepare on
its own thread, runs the lookup on a worker, then checks current before
using the result. Selection never creates a client or resolves an address.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import Any

from ..core import channel_variants as variants
from ..core import guide_match, nerd_lists, source_load
from ..core.every_source import play_key
from ..providers.client import M3UClient, XtreamClient
from .failover import Shown
from .search_sources import Plan, Sources, signature


def _bound(plan: Plan, client: Any) -> bool:
    """Source IDs can survive a change of login. Verify the actual client."""
    pl = plan.playlist
    server = str(pl.get("server") or "").strip()
    if not server or not isinstance(client, (M3UClient, XtreamClient)):
        return False
    primary = getattr(getattr(client, "picker", None), "primary", None) or client.server
    if plan.source.kind == "m3u":
        return (isinstance(client, M3UClient) and primary == server
                and client._loaded and not client._stale)
    if not server.startswith(("http://", "https://")):
        server = "http://" + server
    return (isinstance(client, XtreamClient) and primary == server.rstrip("/")
            and client.username == pl.get("username") and client.password == pl.get("password"))


class Candidate:
    """Target plan and its real, unwrapped channel. Origin is the playing row."""

    def __init__(self, first: _Row, target: _Row):
        self.plan = target.source.plan
        self.origin, self.item = first.item, target.item
        self._first, self._target = first, target
        self._playing, self._chosen = dict(first.item), dict(target.item)

    def matches_origin(self, row: dict | None) -> bool:
        """A list refresh may have reassigned the ID since playback began.
        Compare the actual playing row, ignoring display fields such as logos."""
        if (not isinstance(row, dict) or row.get("_xs") or row.get("_header")
                or type(row.get("stream_id")) not in (int, str)
                or str(row["stream_id"]) != str(self._playing["stream_id"])):
            return False
        return all(row.get(key) == self._playing.get(key) for key in (
            "name", "category_id", "category_name", "epg_channel_id", "_epg_own",
            "stream_type", "tvg_shift", "language", "lang", "audio_language",
            "tvg_language", "tvg-language", "country", "tvg_country", "tvg-country",
            "region", "source_id", "source", "playlist_id", "_url", "drm",
        ))

    def current(self) -> bool:
        return self._first.current(self._playing) and self._target.current(self._chosen)

    def address(self, fmt: str = "ts") -> str:
        """Worker, only after the retry is allowed. Use the same client's
        normal address rules. M3U.live_url could load an absent playlist."""
        client = self._target.source.client
        if not self.current():
            return ""
        url = client.live_url(self.item["stream_id"], fmt)
        return str(url or "") if self.current() else ""


@dataclass(frozen=True, repr=False)
class _Source:
    # Never compare whole catalogues or traverse a client on the UI thread.
    plan: Plan = field(compare=False)
    client: Any = field(compare=False)
    channels: list[dict] = field(compare=False)
    categories: Mapping[str, str] | list[dict] = field(compare=False)
    stamp: tuple
    shown: Shown
    delay: int
    mapped: dict[str, str]

    @cached_property
    def names(self) -> Mapping[str, str]:
        if not isinstance(self.categories, list):
            return self.categories
        return {str(c.get("category_id")): str(c.get("category_name") or "")
                for c in self.categories if isinstance(c, dict)}

    def category(self, row: dict) -> str:
        # A category renamed by the viewer could conceal a different region.
        # As in Every source, only the provider's raw name may then be used.
        cid = str(row.get("category_id"))
        return "" if cid in self.shown.names else self.names.get(cid, "")

    def allows(self, row: dict) -> bool:
        sid = str(row.get("stream_id"))
        if isinstance(self.client, M3UClient):
            if not row.get("_url") or self.client._channel(sid) is not row:
                return False
        # A held list may predate a manual guide mapping.
        mapped = self.mapped.get(sid, row.get("_epg_own", row.get("epg_channel_id")))
        return (not row.get("_xs") and not row.get("drm") and self.shown.keep(row)
                and sid not in self.shown.hidden and mapped == row.get("epg_channel_id"))

    def unique(self, sid: str) -> int | None:
        """Check the entire list, even rows with a different guide ID."""
        found = None
        for i, row in enumerate(self.channels):
            if isinstance(row, dict) and str(row.get("stream_id")) == sid:
                if found is not None:
                    return None
                found = i
        return found


def _held(client: Any) -> tuple[list[dict], list[dict]]:
    """Take references only. Xtream's held_live() may read a disk copy
    indexed just by playlist ID, possibly from a previous login."""
    if isinstance(client, M3UClient):
        return client._channels, []
    with client._list_lock:
        streams = client._list_cache.get(("get_live_streams", None))
        groups = client._list_cache.get(("get_live_categories",))
    return (streams[1] if streams and isinstance(streams[1], list) else [],
            groups[1] if groups and isinstance(groups[1], list) else [])


def _sources(store: Sources, plans: Iterable[Plan], settings: Any) -> tuple[_Source, ...]:
    plans = tuple(plans)
    if any(p.kids for p in plans):
        return ()
    counts = Counter(p.source.id for p in plans)
    entries = []
    for plan in plans:
        pid, kind = plan.source.id, plan.source.kind
        pl = plan.playlist
        if (not pid or pid == "-" or counts[pid] != 1 or pl.get("disabled")
                or str(pl.get("id") or "") != pid or kind not in ("xtream", "m3u")
                or (pl.get("kind") or "xtream") != kind or "live" in source_load.of_playlist(pl)):
            continue
        client = plan.client if plan.client is not None else store.client_in(pl)
        if client is None or not _bound(plan, client):
            continue
        cat = store.channels_ready(plan)
        categories: Mapping[str, str] | list[dict]
        if cat is None:
            rows, categories = _held(client)
        elif cat.source == plan.source and not cat.partial:
            rows, categories = cat.channels, cat.categories.get("live", {})
        else:
            continue
        delay = plan.guide_delay
        if not rows or type(delay) is not int:
            continue
        live = plan.shown.get("live") or Shown()
        mapped = guide_match.accepted(settings, pid)
        mapped.update(nerd_lists.epg_map(pid))
        stamp = (plan.source, plan.key, signature(pl), id(client), id(plan.client), id(cat),
                 id(rows), len(rows), id(categories) if categories else None, frozenset(live.names))
        entries.append(_Source(plan, client, rows, categories, stamp, live, delay, mapped))
    return tuple(entries)


@dataclass(frozen=True, repr=False)
class _Row:
    source: _Source
    index: int
    item: dict
    category: str

    def current(self, snapshot: dict) -> bool:
        rows = self.source.channels
        return (self.index < len(rows) and rows[self.index] is self.item
                and self.item == snapshot and self.source.category(self.item) == self.category
                and _bound(self.source.plan, self.source.client) and self.source.allows(self.item))


class Lookup:
    """A single retry. Settings and plans are read only on the window thread."""

    def __init__(self, sources: tuple[_Source, ...], source_id: str, sid: str, mode: str):
        self._sources = sources
        self._source_id = source_id
        self._sid = sid
        self._mode = mode
        self._picked: Candidate | None = None

    def current(self, store: Sources, plans: Iterable[Plan], settings: Any) -> bool:
        """Check source order, permissions, cache replacements and the two
        rows themselves. The caller also checks the profile and playback generation."""
        return (bool(self._sources)
                and self._mode == variants.load_mode(settings, self._source_id)
                and self._sources == _sources(store, plans, settings)
                and (self._picked is None or self._picked.current()))

    def _rows(self, origin: _Source, index: int) -> Iterator[variants.SourceRow]:
        playing = origin.channels[index]
        guide = str(playing.get("epg_channel_id") or "").strip()
        if not guide:
            return
        for priority, source in enumerate(self._sources):
            if source.delay != origin.delay:
                continue
            rows = ((index, playing),) if source is origin else enumerate(source.channels)
            for i, row in rows:
                # Only this guide can match. Leave the full identity check
                # (including manual remaps, region, language and shift) to compare.
                if (not isinstance(row, dict) or str(row.get("epg_channel_id") or "").strip() != guide
                        or not source.allows(row)):
                    continue
                member = _Row(source, i, row, source.category(row))
                yield variants.SourceRow(priority, source.plan.source.name, member.category,
                                         row, {"member": member}, source.delay)

    def __call__(self) -> Candidate | None:
        origin = next((s for s in self._sources if s.plan.source.id == self._source_id), None)
        if origin is None or len(self._sources) < 2:
            return None
        index = origin.unique(self._sid)
        if index is None:
            return None
        groups, evidence, actual = variants.compare(self._rows(origin, index))
        for group in groups:
            members = {r["stream_id"]: actual[r["stream_id"]]["member"] for r in group.rows}
            current = next((k for k, member in members.items() if member.source is origin), None)
            if current is None:
                continue
            others = tuple(r for r in group.rows if r["stream_id"] != current)
            mode = self._mode if self._mode in (variants.PICTURE, variants.STABLE) else variants.ORDER
            chosen = variants.recommend(replace(group, rows=others), mode, evidence)
            first, target = members[current], members[chosen]
            if target.source.unique(str(target.item["stream_id"])) != target.index:
                return None
            self._picked = Candidate(first, target)
            return self._picked
        return None


def prepare(store: Sources, plans: Iterable[Plan], settings: Any, source_id: str,
            stream_id: int | str) -> Lookup:
    """Use the playing source, even if the viewer now browses another."""
    if not source_id or type(stream_id) not in (int, str):
        return Lookup((), "", "", variants.MANUAL)
    sid = str(stream_id).removeprefix(play_key(source_id, ""))
    return Lookup(_sources(store, plans, settings), source_id, sid, variants.load_mode(settings, source_id))


def select(store: Sources, plans: Iterable[Plan], settings: Any, source_id: str,
           stream_id: int | str) -> Candidate | None:
    """Synchronous selection for callers with a local settings snapshot."""
    return prepare(store, plans, settings, source_id, stream_id)()
