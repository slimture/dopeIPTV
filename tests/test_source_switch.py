"""A retry may pick one exact channel that another loaded list already shows."""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest

from dopeiptv.core import channel_variants as variants
from dopeiptv.core import guide_match
from dopeiptv.providers.client import M3UClient, XtreamClient
from dopeiptv.services import search_sources as ss
from dopeiptv.services import source_switch
from dopeiptv.services.failover import Shown


class Settings(dict):
    setValue = dict.__setitem__

    def value(self, key, default=""):
        assert threading.current_thread() is threading.main_thread()
        return self.get(key, default)


def channel(sid=7, name="SVT1 HD", **extra):
    return {"stream_id": sid, "name": name, "category_id": "1",
            "epg_channel_id": "svt1.se", **extra}


def forbidden(*args, **kwargs):
    pytest.fail("A selection must never fetch a list, guide or media address")


def playlist(pid, kind):
    return {"id": pid, "kind": kind, "name": pid, "server": f"https://{pid}.invalid",
            "username": "sample-user", "password": "do-not-log"}


def create(pl):
    if pl["kind"] == "m3u":
        client = M3UClient(pl["server"])
        client._fetch = forbidden
    else:
        client = XtreamClient(pl["server"], pl["username"], pl["password"])
        client._api = forbidden
        client._disk_hit = forbidden
    return client


def load(store, pid, *rows, kind="xtream", full=False):
    pl = playlist(pid, kind)
    client = store.client(pl)
    if kind == "m3u":
        client._loaded = True
        client._channels = list(rows)
        client._by_stream_id = {int(row["stream_id"]): row for row in rows}
        for row in rows:
            row["_url"] = "https://example.invalid/stream"
    client.live_streams = lambda _category: rows
    client.vod_streams = client.series_list = lambda _category: []
    client.vod_categories = client.series_categories = lambda: []
    client.live_categories = lambda: [{"category_id": "1", "category_name": "Sweden"},
                                      {"category_id": "17", "category_name": "SWEDEN"}]
    plan = ss.Plan(ss.source_of(pl), pl, client=client, key=(pid, "viewer"))
    (store.catalogue if full else store.channels)(plan)
    plan.client.live_streams = plan.client.live_categories = forbidden
    plan.client.live_url = forbidden
    return plan


@pytest.fixture
def ready(monkeypatch):
    store = ss.Sources(make_client=create, guide_path=forbidden, open_guide=forbidden)
    a = load(store, "A", channel(), channel(8, "SVT1 UHD"), full=True)
    b = load(store, "B", channel("7", "SVT1 FHD", category_id=17), kind="m3u")
    b.client = None
    monkeypatch.setattr(ss, "play_address", forbidden)
    return store, [a, b], Settings()


def test_real_rows_of_playing_source_and_another_even_with_same_id(ready):
    store, (a, b), _ = ready
    result = source_switch.select(*ready, "A", 7)
    assert result.plan is b and result.item is store.channels_ready(b).channels[0]
    assert result.origin is store.channels_ready(a).channels[0]
    assert "do-not-log" not in repr(result)
    # B is playing from Every source while the window is still on A.
    reverse = source_switch.select(*ready, "B", "failover:B:7")
    assert reverse.plan is a and reverse.item is store.channels_ready(a).channels[1]
    assert reverse.origin is result.item
    assert not source_switch.select(*ready, "A", "failover:B:7")
    assert not source_switch.select(*ready, "missing", 7)
    assert not source_switch.select(*ready, "A", "missing")


def test_saved_picture_choice_for_playing_source_otherwise_source_order(ready):
    store, plans, settings = ready
    c = load(store, "C", channel(1, "SVT1 UHD"))
    plans.append(c)
    variants.save_mode(settings, "B", variants.PICTURE)
    assert source_switch.select(*ready, "A", "7").plan is plans[1]
    variants.save_mode(settings, "A", variants.PICTURE)
    assert source_switch.select(*ready, "A", 7).plan is c
    variants.save_mode(settings, "A", variants.ORDER)
    assert source_switch.select(*ready, "A", 7).plan is plans[1]
    plans.reverse()
    assert source_switch.select(*ready, "A", 7).plan is c


def test_origin_must_still_identify_the_channel_that_was_playing(ready):
    result = source_switch.select(*ready, "A", 7)
    assert result.matches_origin(result.origin)
    assert result.matches_origin(dict(result.origin, stream_id="7", stream_icon="another"))
    assert not result.matches_origin(None)
    assert not result.matches_origin({"stream_id": 7})
    for changed in ({"stream_id": 8}, {"name": "SVT2 HD"}, {"category_id": "17"},
                    {"tvg_shift": 3600}, {"epg_channel_id": "other"}, {"_epg_own": "another"},
                    {"region": "south"}, {"tvg-language": "English"}, {"_xs": "B"}):
        assert not result.matches_origin(dict(result.origin, **changed))
    result.origin["name"] = "Changed in place"
    assert not result.matches_origin(result.origin)
    other = source_switch.select(*ready, "B", "failover:B:7")
    assert not other.matches_origin(dict(other.origin, _url="https://example.invalid/another"))


@pytest.mark.parametrize("change", [
    {"name": "SVT1 Stockholm"}, {"name": "SVT1 +1 HD"}, {"name": "SVT1 SE"},
    {"region": "south"}, {"language": "sv"}, {"tvg-country": "SE"},
    {"category_name": "Sweden West"}, {"tvg_shift": 3600}, {"epg_channel_id": ""},
    {"epg_channel_id": "other"}, {"_epg_own": "another"}, {"_epg_own": ""},
    {"stream_type": "movie"}, {"stream_id": "https://example.invalid/"},
    {"_header": True}, {"_xs": "another"},
])
def test_no_name_or_guide_only_match(ready, change):
    store, (_, b), _ = ready
    store.channels_ready(b).channels[0].update(change)
    assert source_switch.select(*ready, "A", 7) is None


def test_both_guide_adjustments_must_agree_independently(ready):
    store, (a, b), _ = ready
    a.guide = type("Guide", (), {"delay_minutes": 60})()
    assert source_switch.select(*ready, "A", 7) is None
    other = store.channels_ready(b).channels[0]
    other["tvg_shift"] = 3600
    assert source_switch.select(*ready, "A", 7) is None
    b.delay_minutes = 60
    assert source_switch.select(*ready, "A", 7) is None
    other["tvg_shift"] = 0
    assert source_switch.select(*ready, "A", 7).plan is b


def test_category_rename_must_not_make_two_regions_match(ready):
    store, (_, b), _ = ready
    b.shown = {"live": Shown(names={"17": "Sweden"})}
    row = store.channels_ready(b).channels[0]
    assert source_switch.select(*ready, "A", 7) is None
    row["category_name"] = "Sweden West"
    assert source_switch.select(*ready, "A", 7) is None
    row["category_name"] = "Sweden"
    assert source_switch.select(*ready, "A", 7).item is row


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("why", [
    "disabled", "kids", "locked", "hidden", "changed login", "partial", "duplicate source",
    "duplicate stream", "gone", "portal", "box", "local",
])
def test_reject_ambiguous_stale_or_inaccessible_source_at_either_end(ready, index, why):
    store, plans, _ = ready
    plan = plans[index]
    cat = store.channels_ready(plan)
    if why == "disabled":
        plan.playlist["disabled"] = True
    elif why == "kids":
        plan.kids = True
    elif why == "locked":
        plan.shown = {"live": Shown(excluded=frozenset({"1", "17"}))}
    elif why == "hidden":
        plan.shown = {"live": Shown(hidden=frozenset({"7"}))}
    elif why == "changed login":
        plan.playlist["server"] = "https://changed.invalid"
    elif why == "partial":
        cat.partial = "failed"
    elif why == "duplicate source":
        plans.append(replace(plan))
    elif why == "duplicate stream":
        cat.channels.append(channel(7, "Other", epg_channel_id="other"))
    elif why == "gone":
        store.forget()
        plan.client = None
    else:
        kind = {"portal": "stalker", "box": "enigma2", "local": "local"}[why]
        plan.playlist["kind"] = kind
        cat.source = plan.source = ss.source_of(plan.playlist)
    assert source_switch.select(*ready, "A", 7) is None


def test_no_implicit_loading_of_an_additional_source(ready, monkeypatch):
    store, plans, _ = ready
    monkeypatch.setattr(store, "_make", forbidden)
    pl = {"id": "missing", "kind": "m3u"}
    plans.insert(0, ss.Plan(ss.source_of(pl), pl))
    assert source_switch.select(*ready, "A", 7).plan is plans[-1]
    assert source_switch.select(*ready, "missing", 7) is None


def test_worker_uses_settings_snapshot_and_callback_is_cheap(ready, monkeypatch):
    lookup = source_switch.prepare(*ready, "A", 7)
    with ThreadPoolExecutor(1) as pool:
        assert pool.submit(lookup).result().plan is ready[1][1]
    monkeypatch.setattr(variants, "compare", forbidden)
    assert lookup.current(*ready)
    store, plans, settings = ready
    assert lookup.current(store, [replace(plan) for plan in plans], settings)


def held():
    store = ss.Sources(make_client=create)
    a = playlist("A", "xtream")
    client = create(a)
    client._list_cache[("get_live_streams", None)] = (1, [channel()])
    client._list_cache[("get_live_categories",)] = (
        1, [{"category_id": "1", "category_name": "Sweden"}])
    b = playlist("B", "m3u")
    other = store.client(b)
    other._parse('#EXTM3U\n#EXTINF:-1 tvg-id="svt1.se" group-title="Sweden",SVT1 Full HD\n'
                 'https://example.invalid/1.ts')
    other._loaded = True
    for c in (client, other):
        c.live_streams = c.live_categories = forbidden
    plans = [ss.Plan(ss.source_of(a), a, client=client), ss.Plan(ss.source_of(b), b)]
    return store, plans, Settings()


def test_held_live_lists_only_and_the_selected_clients_own_address():
    store, plans, settings = held()
    a, b = plans
    assert store.channels_ready(a) is store.channels_ready(b) is None
    lookup = source_switch.prepare(store, plans, settings, "A", 7)
    with ThreadPoolExecutor(1) as pool:
        found = pool.submit(lookup).result()
        assert found.plan is b and lookup.current(store, plans, settings)
        assert pool.submit(found.address).result() == "https://example.invalid/1.ts"
    back = source_switch.select(store, plans, settings, "B", "failover:B:1")
    assert back.plan is a and back.address("m3u8").endswith("/7.m3u8")
    assert store.client_in(dict(b.playlist, server="changed")) is None
    assert store.client_in(a.playlist) is None
    assert store.channels_ready(a) is store.channels_ready(b) is None


@pytest.mark.parametrize("change", ["unloaded", "replaced", "refreshing", "moved", "changed id"])
def test_m3u_refresh_or_missing_playlist_never_fetches_on_address(change):
    store, plans, settings = held()
    lookup = source_switch.prepare(store, plans, settings, "A", 7)
    found = lookup()
    client = store.client_in(plans[1].playlist)
    if change == "unloaded":
        client._loaded = False
    elif change == "replaced":
        client._parse('#EXTM3U\n#EXTINF:-1,Other\nhttps://example.invalid/new')
    elif change == "refreshing":
        client.clear_list_cache()
    elif change == "moved":
        client.server = "https://changed.invalid"
    else:
        found.item["stream_id"] = 2
    assert not lookup.current(store, plans, settings)
    assert not found.address()
    assert not source_switch.select(store, plans, settings, "A", 7)


@pytest.mark.parametrize("change", ["locked", "mapped", "username", "missing", "no live", "password"])
def test_held_fallback_guarded_by_current_visibility_guide_and_login(change):
    store, plans, settings = held()
    a, b = plans
    lookup = source_switch.prepare(store, plans, settings, "A", 7)
    assert lookup() and lookup.current(store, plans, settings)
    if change == "locked":
        b.shown = {"live": Shown(excluded=frozenset({"Sweden"}))}
    elif change == "mapped":
        guide_match.keep(settings, "A", {"7": "other"})
    elif change == "missing":
        a.client._list_cache.clear()
    elif change == "no live":
        a.playlist["options"] = {"load_off": ["live"]}
    else:
        a.playlist[change] = "changed"
    assert not lookup.current(store, plans, settings)
    assert not source_switch.select(store, plans, settings, "A", 7)


@pytest.mark.parametrize("change", [
    "order", "guide", "rules", "cache", "origin", "target", "category", "settings", "source",
])
def test_late_result_rejected_if_decision_no_longer_valid(ready, change):
    store, plans, settings = ready
    a, b = plans
    lookup = source_switch.prepare(*ready, "A", 7)
    result = lookup()
    assert result.plan is b and lookup.current(*ready)
    if change == "order":
        plans.reverse()
    elif change == "guide":
        a.delay_minutes = 10
    elif change == "rules":
        b.shown = {"live": Shown(hidden=frozenset({"7"}))}
    elif change == "cache":
        store.drop("B")
    elif change == "origin":
        result.origin["name"] = "Another"
    elif change == "target":
        store.channels_ready(b).channels[0] = dict(result.item)
    elif change == "category":
        store.channels_ready(b).categories["live"]["17"] = "Sweden West"
    elif change == "settings":
        variants.save_mode(settings, "A", variants.PICTURE)
    elif change == "source":
        b.playlist["server"] = "changed"
    assert not lookup.current(*ready)
