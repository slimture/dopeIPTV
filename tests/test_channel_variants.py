"""Reviewing the visible TV list and applying a person's explicit choices."""
from __future__ import annotations

import json

import pytest

from dopeiptv.core import channel_variants as variants


def channel(sid, name="SVT1 HD SE", **fields):
    return {"stream_id": sid, "name": name, "category_id": "1",
            "epg_channel_id": "svt1.se", **fields}


def test_only_quality_and_backup_words_are_removed():
    rows = [channel(1), channel("2", "SVT1 FHD SE"), channel(3, "SVT1 SE"),
            channel(4, "SVT1 [HEVC] SE Backup"), channel(5, "  svt1   SE (H.265)")]
    group, = variants.candidates(rows)
    assert group.name == "SVT1 SE"
    assert not group.manual_only
    assert all(a is b for a, b in zip(group.rows, rows, strict=True))
    assert variants.candidates(rows[::-1])[0].key == group.key
    assert variants.candidates(rows[1:])[0].key != group.key


@pytest.mark.parametrize("a,b", [
    ("SE: Sport+1 HD", "UK: Sport1 FHD"), ("Sport+ HD", "Sport HD"),
    ("Sport +1 HD", "Sport 1 HD"), ("Sport UK HD", "Sport SE HD"),
    ("TV Stockholm HD", "TV Göteborg HD"), ("TV 1 HD", "TV 2 HD"),
    ("TV -1 HD", "TV 1 HD"), ("TV 720 HD", "TV HD"),
    ("TV Kamera A", "TV Kamera B"), ("TV HD Extra", "TV Extra"),
    ("--- Sport ---", "--- Sport ---"), ("--- Sport --- HD", "--- Sport --- FHD"),
    ("HD", "FHD"), ("", ""), ("x" * 250 + " HD", "x" * 250 + " FHD"),
])
def test_keep_distinct_or_ambiguous_names_separate(a, b):
    assert not variants.candidates([channel(1, a), channel(2, b)])


@pytest.mark.parametrize("change", [
    {"_xs": "another"}, {"source_id": "another"}, {"category_id": 2},
    {"category_name": "News"}, {"epg_channel_id": ""}, {"epg_channel_id": "other"},
    {"_epg_own": "another"}, {"_epg_own": ""}, {"language": "sv"},
    {"tvg_language": "en"}, {"region": "south"}, {"tvg_shift": 3600},
    {"tvg_shift": "invalid"}, {"_header": True}, {"name": []}, {"stream_type": "movie"},
])
def test_incompatible_identity_not_suggested(change):
    assert not variants.candidates([channel(1), channel(2, **change)])


@pytest.mark.parametrize("tag,first,other", [
    ("tvg-language", "Swedish", "Finnish"), ("tvg-country", "SE", "FI"),
    ("region", "north", "south"), ("tvg-region", "north", "south"),
])
def test_m3u_keeps_different_feeds_separate(tag, first, other):
    from dopeiptv.providers.client import M3UClient

    client = M3UClient("http://example.invalid/list.m3u")
    playlist = ["#EXTM3U"]
    for i, (value, quality) in enumerate(((first, "HD"), (other, "FHD"), (first, "SD")), 1):
        playlist += [
            f'#EXTINF:-1 tvg-id="news" group-title="Channels" {tag}="{value}",Daily News {quality}',
            f"http://example.invalid/{i}.ts",
        ]
    client._parse("\n".join(playlist))
    client._loaded = True
    rows = client.live_streams()
    group, = variants.candidates(rows)
    assert group.rows == (rows[0], rows[2])
    assert variants.collapse(rows, {}, mode=variants.PICTURE) == rows[:2]


def test_two_missing_original_guides_are_manual_only():
    rows = [channel(1, epg_channel_id=None), channel(2, epg_channel_id="")]
    group, = variants.candidates(rows)
    assert group.manual_only
    for row in rows:
        row.update(_epg_own="", epg_channel_id="same_manual_guide")
    mapped, = variants.candidates(rows)
    assert mapped.manual_only and mapped.key != group.key


def test_skip_duplicate_and_unusable_stream_ids():
    rows = [channel(2), channel("2", "Another"), channel(1), channel(True),
            channel(None), channel([]), channel("https://example.org/user/password")]
    assert not variants.candidates(rows)


def test_collapse_replaces_first_member_and_never_mutates_actual_rows():
    rows = [channel(1), channel(2, "TV4"), channel("3", "SVT1 SE", _url="local"),
            channel(4, "TV4 HD"), channel(5, "SVT1 SE Backup")]
    original = [dict(row) for row in rows]
    group, other = variants.candidates(rows)
    assert variants.collapse(rows, {}) is rows
    assert variants.collapse(rows, {group.key: "2"}) == rows
    choices = {group.key: "3"}
    grouped = {}
    shown = variants.collapse(rows, choices, grouped, groups=[group, other])
    assert grouped == {"3": group}
    assert shown == [rows[2], rows[1], rows[3]]
    assert shown[0] is rows[2]
    assert shown[1] is rows[1] and shown[2] is rows[3]
    assert rows == original
    choices[other.key] = "4"
    assert [r["stream_id"] for r in variants.collapse(rows, choices)] == ["3", 4]


@pytest.mark.parametrize("change", [
    {"category_id": 9}, {"tvg_shift": 3600}, {"epg_channel_id": "other"},
    {"name": "SVT2 HD"}, {"name": "SVT1 UHD SE"},
])
def test_approval_is_specific_to_exact_group_reviewed(change):
    rows = [channel(1), channel(2)]
    group, = variants.candidates(rows)
    choices = {group.key: "2"}
    fresh = [{**row, **change} for row in rows]
    assert variants.collapse(fresh, choices) == fresh
    rows.append(channel(3))
    assert variants.collapse(rows, choices) == rows


class Settings(dict):
    value = dict.get
    setValue = dict.__setitem__


def test_local_source_and_profile_settings_keep_only_ids_and_digests():
    pytest.importorskip("PyQt6.QtCore")
    from dopeiptv.core import backup, profiles, sync

    raw = Settings()
    first = profiles.PinnedSettings(raw, "one")
    second = profiles.PinnedSettings(raw, "two")
    source = "https://example.org/private/secret"
    group, = variants.candidates([channel(1, _url=source), channel(2)])
    choices = {group.key: "2"}
    variants.save(first, source, choices)
    assert variants.load(first, source) == choices
    assert not variants.load(first, "another")
    assert not variants.load(second, source)
    variants.save(second, source, {group.key: "1"})
    assert len(raw) == 2
    assert variants.load(first, source) == choices
    assert variants.load(second, source) == {group.key: "1"}
    assert not any(backup.covered("main", key) for key in raw)
    assert not any(sync.syncable(key) for key in raw)
    assert "secret" not in repr(raw) and "SVT" not in repr(raw)
    variants.save(first, source, {})
    assert not variants.load(first, source)
    assert variants.load(second, source) == {group.key: "1"}


def test_malformed_settings_and_unsafe_ids():
    settings = Settings()
    key = "a" * 64
    variants.save(settings, "one", {key: "1", "bad": "1", "b" * 64: "https://private/path"})
    assert variants.load(settings, "one") == {key: "1"}
    assert "private" not in repr(settings)
    stored, = settings
    for bad in (None, "{", [], "[]" * 300_000, "[", json.dumps({key: ["1"]})):
        settings[stored] = bad
        assert not variants.load(settings, "one")


def test_reusing_review_cannot_reintroduce_filtered_rows():
    rows = [channel(1), channel(2), channel(3)]
    groups = variants.candidates(rows)
    group, = groups
    output = {"2": group}
    assert variants.collapse(rows[::2], {group.key: "2"}, output, groups=groups) == rows[::2]
    assert not output
    assert variants.collapse(rows, {}, output, groups=groups) is rows
    assert not output


def test_bounded_settings_do_not_grow_with_playlist_churn():
    settings = Settings()
    choices = {f"{i:064x}": str(i) for i in range(variants.MAX_CHOICES + 1)}
    variants.save(settings, "one", choices)
    assert len(variants.load(settings, "one")) == variants.MAX_CHOICES
    variants.save(settings, "", choices)
    assert not variants.load(settings, "")


def test_same_station_in_multiple_regions_and_categories():
    rows = [channel(1), channel(2, region="north"), channel(3, category_id=2),
            channel(4, region="north"), channel(5, category_id="2"), channel(6)]
    assert [g.rows for g in variants.candidates(rows)] == [
        (rows[0], rows[5]), (rows[1], rows[3]), (rows[2], rows[4]),
    ]


def test_auto_selection_is_opt_in_and_explicit_choice_or_split_always_wins():
    rows = [channel(1, "SVT1 HD"), channel(2, "SVT1 FHD Backup"),
            channel(3, "SVT1 Full HD"), channel(4, "SVT1 HEVC")]
    before = [dict(r) for r in rows]
    group, = variants.candidates(rows)
    assert variants.collapse(rows, {}) is rows
    assert variants.collapse(rows, {}, mode=variants.PICTURE) == [rows[2]]
    assert variants.collapse(rows, {}, mode=variants.ORDER) == [rows[0]]
    assert variants.collapse(rows, {group.key: "4"}, mode=variants.PICTURE) == [rows[3]]
    assert variants.collapse(rows, {group.key: variants.SEPARATE}, mode=variants.PICTURE) is rows
    assert rows == before
    for guide in (None, "", "-", "0", "None", "n/a"):
        for r in rows:
            r["epg_channel_id"] = guide
        assert variants.collapse(rows, {}, mode=variants.PICTURE) is rows


def test_local_evidence_is_bounded_recent_and_not_a_single_failed_start():
    now = 1_800_000_000
    hd = variants.observation({}, {"at": now, "starts": 4, "ttff_n": 4}, now)
    data = {"at": now, "starts": 2, "fails": 1}
    fhd = variants.observation({}, data, now)
    rows = [channel(1), channel(2, "SVT1 FHD SE")]
    group, = variants.candidates(rows)
    evidence = variants.Evidence({"1": hd, "2": fhd})
    assert variants.recommend(group, variants.STABLE, evidence) == "1"
    assert variants.recommend(group, variants.PICTURE, evidence) == "2"
    assert not variants.checks(rows, [group], evidence)["playback"]
    evidence.observations["2"] = variants.observation({}, dict(data, fails=2), now)
    assert variants.recommend(group, variants.PICTURE, evidence) == "1"
    assert variants.checks(rows, [group], evidence)["playback"] == [rows[1]]
    for at in (0, now + 1, now - 31 * 86400, float("inf"), True, []):
        assert not variants.observation({}, dict(data, at=at, fails=2), now).starts
    assert not variants.observation({"height": 70000, "width": 20}, {}, now).height
    assert not variants.observation({}, dict(data, fails=6), now).starts


def test_checks_distinguish_unequal_logos_and_resolution_from_labels():
    rows = [channel(1, "SVT1 HD", stream_icon="https://icons/one.png"),
            channel(2, "SVT1 FHD", stream_icon="https://icons/two.png"),
            channel(3, "SVT1 HEVC", stream_icon=" "),
            channel(4, "Other", stream_icon="not an address")]
    groups = variants.candidates(rows)
    evidence = variants.Evidence({"2": variants.Observation(1280, 720),
                                  "3": variants.Observation(1920, 1080)})
    result = variants.checks(rows, groups, evidence)
    assert result == {"logo_none": [rows[2]], "logo_check": [rows[0], rows[1], rows[3]],
                      "size": [rows[1]], "playback": []}
    assert variants.recommend(groups[0], variants.PICTURE, evidence) == "3"
    rows[1]["stream_icon"] = "https://icons/one.png?session=secret"
    assert variants.checks(rows, groups, evidence)["logo_check"] == [rows[3]]


def test_auto_settings_keep_profile_source_and_backup_isolation():
    from dopeiptv.core import backup, profiles, sync

    raw = Settings()
    first, second = (profiles.PinnedSettings(raw, pid) for pid in ("one", "two"))
    key = "a" * 64
    variants.save_mode(first, "one", variants.STABLE)
    variants.save(first, "one", {key: variants.SEPARATE})
    assert variants.load(first, "one") == {key: variants.SEPARATE}
    assert variants.load_mode(first, "one") == variants.STABLE
    assert variants.load_mode(first, "other") == variants.MANUAL
    assert variants.load_mode(second, "one") == variants.MANUAL
    assert not any(backup.covered("main", key) or sync.syncable(key) for key in raw)


def test_compare_matches_across_local_ids_returns_only_real_visible_objects():
    a, b = channel(7, "SVT1 HD", category_id=17), channel(7, "SVT1 FHD", category_id=26)
    wrapped = {"_xs": "B", "_key": "failover:B:7", "name": b["name"]}

    def compare(other, category="News", delay=15):
        return variants.compare([variants.SourceRow(1, "B", category, other, wrapped, delay),
                                 variants.SourceRow(0, "A", "News", a, a, 15)])

    groups, evidence, actual = compare(b)
    group, = groups
    assert actual[variants.recommend(group, variants.ORDER, evidence)] is a
    assert actual[variants.recommend(group, variants.PICTURE, evidence)] is wrapped
    assert not compare(b, "Regional news")[0]
    assert not compare(b, delay=0)[0]
    assert not compare(b, delay=None)[0]
    assert not compare(dict(b, tvg_shift=3600), delay=-45)[0]
    # One provider repeats the category on the row, the other only has
    # it in the catalogue. A contradiction on the same row is ambiguous.
    assert compare(dict(b, category_name="NEWS"))[0]
    assert compare(dict(b, category_name="News"), category="")[0]
    assert not compare(dict(b, category_name="Regional news"))[0]
    assert not compare(b, category="")[0]
    for fields in ({"tvg_shift": 3600}, {"language": "en"}, {"region": "south"},
                   {"epg_channel_id": ""}, {"name": "SVT1 +1 HD"}, {"_epg_own": "another"}):
        assert not compare(dict(b, **fields))[0]
