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
