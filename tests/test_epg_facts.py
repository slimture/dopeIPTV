"""A programme's facts in the guide (providers/epg_meta.py, providers/epg.py):
its categories, its episode in the xmltv_ns and onscreen systems, and
whether it is new, a premiere or shown before - read bounded, kept once per
text, carried in the index on disk, and an index from before them read as
none, so the guide is parsed again."""
from __future__ import annotations

import gzip
import os
import time
from datetime import datetime, timedelta, timezone

from dopeiptv.core import series_rules
from dopeiptv.providers import epg, epg_meta

FMT = "%Y%m%d%H%M%S +0000"


def _at(hours: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).strftime(FMT)


def _guide(extra: str = "", more: str = "") -> bytes:
    return (f'<tv><channel id="c1"><display-name>Chan</display-name></channel>'
            f'<programme start="{_at(-0.5)}" stop="{_at(0.5)}" channel="c1">'
            f'<title>Show</title><desc>About.</desc>{extra}</programme>'
            f'<programme start="{_at(0.5)}" stop="{_at(1.5)}" channel="c1">'
            f'<title>Plain</title>{more}</programme></tv>').encode()


def test_xmltv_ns_counts_from_zero_and_onscreen_is_read_when_it_is_not():
    assert epg_meta.episode_ns("1.4.0/1") == (2, 5, 1, 1)
    assert epg_meta.episode_ns(" . 11 . ") == (None, 12, None, None)
    assert epg_meta.episode_ns("2/5.10/22.") == (3, 11, None, None)
    assert epg_meta.episode_ns("0.0.1/2") == (1, 1, 2, 2)
    for bad in ("a.b.c", "1.2.3.4", "-1.2.", "99999.1.", "", None, "1.2.5/2"):
        got = epg_meta.episode_ns(bad)
        assert got[1] is None or bad == "1.2.5/2", bad
    assert epg_meta.episode_ns("1.2.5/2") == (2, 3, None, None)    # a part past its parts
    for text, want in (("S02E05", (2, 5)), ("s2 e5", (2, 5)), ("S02.E05", (2, 5)),
                       ("Season 2 Episode 5", (2, 5)), ("2x05", (2, 5)), ("E12", (None, 12)),
                       ("Ep. 3", (None, 3)), ("Pilot", (None, None)), ("S2", (None, None)),
                       ("S٢E٥", (None, None))):
        assert epg_meta.episode_onscreen(text) == want, text


def test_categories_are_plain_bounded_and_each_kept_once():
    long = "x" * 500
    got = epg_meta.categories(["Sport", "sport", " <b>News</b> ", "a\x07b", long, "Film", "Kids", "More"])
    assert got == ("Sport", "News", "ab", "x" * epg_meta.CATEGORY_MAX)
    assert len(epg_meta.categories(["c%d" % i for i in range(50)])) == epg_meta.CATEGORIES_MAX


def test_episode_title_round_trip_and_old_facts():
    packed = epg_meta.pack(("Series",), 10, 3, new=True, subtitle="Thin Ice")
    assert epg_meta.unpack(packed) == epg_meta.Meta(("Series",), 10, 3, new=True, subtitle="Thin Ice")
    assert epg_meta.unpack("Series\x1f10:3::\x1fn") == epg_meta.Meta(("Series",), 10, 3, new=True)
    assert epg_meta.entry_fields(epg_meta.pack(subtitle="Thin Ice")) == {"subtitle": "Thin Ice"}
    assert epg_meta.pack(subtitle=" \t\r\n") == ""


def test_episode_title_is_bounded_plain_one_line_and_cannot_change_other_fields():
    text = "<b>Thin</b>\r\n\x1f\x1e\u202eIce\x00"
    assert epg_meta.entry_fields(epg_meta.pack(subtitle=text)) == {"subtitle": "Thin Ice"}
    prefix = "Series\x1f:::\x1f\x1f"
    assert epg_meta.unpack(prefix + text) is epg_meta.EMPTY  # an extra separator
    assert epg_meta.unpack(prefix + text.replace("\x1f", "")).subtitle == "Thin Ice"
    assert epg_meta.unpack(epg_meta.pack(subtitle="å" * 10000)).subtitle == "å" * epg_meta.SUBTITLE_MAX


def test_first_episode_title_only_and_never_repeat_the_programme_title():
    for first in ("", "  ", "sH Ow", " Sh\now  "):
        data = _guide(f"<sub-title>{first}</sub-title><sub-title>Different</sub-title>")
        assert epg.parse_xmltv_full(data, 7)[2] == {}
    data = _guide("<sub-title>Thin Ice</sub-title>").replace(b"Show", b"Show: THIN  ICE!")
    assert epg.parse_xmltv_full(data, 7)[2] == {}


def test_a_guides_facts_reach_its_entries_and_only_where_it_says_them():
    data = _guide('<category lang="en">Series</category><category>Drama</category>'
                  '<sub-title>&lt;b&gt;Thin&lt;/b&gt;\nIce</sub-title><sub-title>Second</sub-title>'
                  '<episode-num system="xmltv_ns">1.4.0/1</episode-num>'
                  '<episode-num system="onscreen">S9E9</episode-num><new/><premiere/>',
                  '<episode-num system="onscreen">S03E07</episode-num><previously-shown/>')
    by_id, by_name, meta = epg.parse_xmltv_full(data, 7)
    assert epg.parse_xmltv(data, 7) == (by_id, by_name)
    assert len(meta["c1"]) == 2
    g = epg.XmltvGuide(client=None)
    g._by_id, g._by_name, g._meta, g._loaded = by_id, by_name, meta, True
    now = g.current_programme({"epg_channel_id": "c1"})
    assert now["subtitle"] == "Thin Ice"
    assert now["categories"] == ("Series", "Drama")
    assert (now["season"], now["episode"], now["new"], now["premiere"]) == (2, 5, True, True)
    assert "repeat" not in now and "part" not in now     # one part of one: no part said
    later = g.listings_for({"epg_channel_id": "c1"})[1]
    assert "subtitle" not in later
    assert (later["season"], later["episode"], later["repeat"]) == (3, 7, True)
    assert "categories" not in later and "new" not in later
    assert g.facts_of({"epg_channel_id": "c1"}, later["start_timestamp"])["episode"] == 7
    assert series_rules.episode_key(now) == "2:5" and series_rules.episode_key(later) == "3:7"
    # A guide that says none: its entries exactly as before.
    plain = epg.parse_xmltv_full(_guide(), 7)
    assert plain[2] == {}
    g._by_id, g._by_name, g._meta = plain
    assert set(g.current_programme({"epg_channel_id": "c1"})) == {
        "_plain", "title", "description", "start_timestamp", "stop_timestamp"}


def test_new_and_shown_before_together_is_new():
    m = epg_meta.unpack(epg_meta.facts([], None, None, new=True, repeat=True))
    assert m.new and not m.repeat


def test_facts_alike_are_one_text():
    rows = "".join(f'<programme start="{_at(h)}" stop="{_at(h + 1)}" channel="c1"><title>N{h}</title>'
                   f'<category>News</category><sub-title>Sport</sub-title></programme>' for h in range(6))
    _by_id, _by_name, meta = epg.parse_xmltv_full(f"<tv>{rows}</tv>".encode(), 7)
    assert len({id(f) for f in meta["c1"]}) == 1


def test_the_index_carries_the_facts_and_an_index_from_before_them_is_none():
    data = _guide("<category>Sport</category><episode-num system='onscreen'>S1E2</episode-num>")
    by_id, by_name, meta = epg.parse_xmltv_full(data, 7)
    blob = epg.index_blob(by_id, by_name, meta)
    assert epg.read_index_full(blob) == (by_id, by_name, meta)
    assert epg.read_index_blob(blob) == (by_id, by_name)
    # Facts that do not line up with their schedule are not written.
    assert epg.read_index_full(epg.index_blob(by_id, by_name, {"c1": ("x",)}))[2] == {}
    raw = bytearray(gzip.decompress(blob))
    head = list(epg._HEAD.unpack(raw[:epg._HEAD.size]))
    head[1] = 5
    raw[:epg._HEAD.size] = epg._HEAD.pack(*head)
    assert epg.read_index_full(bytes(raw)) is None


def test_a_guide_whose_index_is_from_before_episode_titles_is_parsed_again(tmp_path):
    cache = tmp_path / "epg_x.xml"
    data = _guide("<category>Sport</category><sub-title>Cup Final</sub-title>")
    cache.write_bytes(gzip.compress(data))
    by_id, by_name, _meta = epg.parse_xmltv_full(data, 7)
    old = bytearray(gzip.decompress(epg.index_blob(by_id, by_name)))
    head = list(epg._HEAD.unpack(old[:epg._HEAD.size]))
    head[1] = 6
    old[:epg._HEAD.size] = epg._HEAD.pack(*head)
    idx = tmp_path / "epg_x.xml.idx"
    idx.write_bytes(gzip.compress(bytes(old)))
    later = time.time() + 5
    os.utime(idx, (later, later))
    g = epg.XmltvGuide(client=None, cache_path=str(cache))
    assert g.load_cached() is True
    assert g.current_programme({"epg_channel_id": "c1"})["categories"] == ("Sport",)
    assert g.current_programme({"epg_channel_id": "c1"})["subtitle"] == "Cup Final"
    # Its index written anew, in the format of now.
    assert epg.read_index_full(idx.read_bytes())[2]["c1"][0]


def test_a_packed_text_of_any_shape_reads_as_nothing_or_facts():
    for text in ("", "x", "\x1f\x1f", "\x1f::::\x1f", "a\x1fb\x1fc\x1fd", "\x1fa:b:c:d\x1fz",
                 "\x1f1:99999:1:2\x1fn", "S" * 5000):
        m = epg_meta.unpack(text)
        assert isinstance(m, epg_meta.Meta)
    assert epg_meta.unpack("\x1f1:2:3:4\x1fnr") == epg_meta.Meta((), 1, 2, 3, 4, True, False, False)
    # No episode, no season either.
    assert epg_meta.unpack("Sport\x1f3:::\x1f").season is None
