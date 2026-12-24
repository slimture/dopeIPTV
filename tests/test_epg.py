"""Unit tests for dopeiptv.providers.epg utilities and the guide index."""

import time
from datetime import datetime, timedelta, timezone

from dopeiptv.providers.epg import XmltvGuide, normalize_name, parse_xmltv_time


def test_normalize_name():
    assert normalize_name("  CNN HD  ") == "cnnhd"
    assert normalize_name("BBC One") == "bbcone"


def test_normalize_name_empty():
    assert normalize_name("") == ""
    assert normalize_name(None) == ""


def test_parse_xmltv_time_with_offset():
    dt = parse_xmltv_time("20250101120000 +0000")
    assert dt is not None
    assert dt.hour == 12 or dt.utcoffset() is not None


def test_parse_xmltv_time_no_offset():
    dt = parse_xmltv_time("20250615180000")
    assert dt is not None


def test_parse_xmltv_time_invalid():
    assert parse_xmltv_time("not-a-date") is None
    assert parse_xmltv_time("") is None
    assert parse_xmltv_time(None) is None


# -- guide index (compact column storage) -----------------------------------

def _xml_ts(dt: datetime) -> str:
    return dt.strftime("%Y%m%d%H%M%S +0000")


def _make_guide(cache_path=None) -> XmltvGuide:
    """A guide around 'now': one finished, one airing, two upcoming."""
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    h = timedelta(hours=1)
    xml = ['<tv><channel id="c1"><display-name>Alpha TV</display-name>'
           '</channel>']
    slots = [(now - 2 * h, now - h, "Earlier Show", "was on before"),
             (now - h, now + h, "Airing Now", "currently on"),
             (now + h, now + 2 * h, "Up Next", "coming up"),
             (now + 2 * h, now + 3 * h, "Later On", "after that")]
    for start, stop, title, desc in slots:
        xml.append(f'<programme channel="C1" start="{_xml_ts(start)}" '
                   f'stop="{_xml_ts(stop)}"><title>{title}</title>'
                   f'<desc>{desc}</desc></programme>')
    xml.append("</tv>")
    g = XmltvGuide(client=None,
                   cache_path=str(cache_path) if cache_path else None)
    g._parse("".join(xml).encode())
    g._loaded = True
    return g


def test_guide_entries_shape():
    g = _make_guide()
    item = {"epg_channel_id": "c1"}
    entries = g._entries_for(item)
    assert [e["title"] for e in entries] == [
        "Earlier Show", "Airing Now", "Up Next", "Later On"]
    e = entries[1]
    assert e["_plain"] is True
    assert e["description"] == "currently on"
    assert isinstance(e["start_timestamp"], int)
    assert e["start_timestamp"] < e["stop_timestamp"]


def test_guide_queries():
    g = _make_guide()
    item = {"epg_channel_id": "c1"}
    cur = g.current_programme(item)
    assert cur and cur["title"] == "Airing Now"
    title, pct = g.now_for(item)
    assert title == "Airing Now" and 0 <= pct <= 100
    listings = g.listings_for(item)
    assert [e["title"] for e in listings] == [
        "Airing Now", "Up Next", "Later On"]
    past = g.past_programmes(item, days=1)
    assert [e["title"] for e in past] == ["Earlier Show"]


def _programmes(g, items, query):
    """What the Search page finds in guide *g* (core/search_all.py over
    the guide's schedule), from now on."""
    from dopeiptv.core import search_all as sa
    now = datetime.now(timezone.utc).timestamp()
    src = sa.Source("p", "Pirat")
    table = sa.GuideTable(src, items, g.schedule, now)
    res = sa.search(query, [sa.Catalogue(src)], [table], now)
    return res.hits["programmes"]


def test_guide_search():
    g = _make_guide()
    items = [{"epg_channel_id": "c1", "name": "Alpha TV", "stream_id": 1}]
    # title match, carries the channel item, only the one hit
    res = _programmes(g, items, "up next")
    assert [h.title for h in res] == ["Up Next"]
    assert res[0].row is items[0] and res[0].category == "Alpha TV"
    # description match, case-insensitive
    res2 = _programmes(g, items, "CURRENTLY")
    assert [h.title for h in res2] == ["Airing Now"]
    # the one on now first, then by start; the one that ended is not there
    res3 = _programmes(g, items, "o")
    assert res3 == []                               # one letter finds nothing
    res3 = _programmes(g, items, "on")
    assert [h.title for h in res3] == ["Later On", "Airing Now"]
    assert all(h.programme["stop_timestamp"] > time.time() for h in res3)
    # empty query and no match return nothing
    assert _programmes(g, items, "  ") == []
    assert _programmes(g, items, "cricket") == []


def test_guide_search_dedupes_duplicate_channels():
    g = _make_guide()
    # The same channel listed twice (common in real line-ups) must not double
    # up the same airing.
    items = [{"epg_channel_id": "c1", "name": "Alpha TV"},
             {"epg_channel_id": "c1", "name": "Alpha TV"}]
    assert len(_programmes(g, items, "up next")) == 1


def test_guide_name_fallback():
    """No epg_channel_id: resolve through the normalized display name."""
    g = _make_guide()
    cur = g.current_programme({"name": " ALPHA tv "})
    assert cur and cur["title"] == "Airing Now"


def test_guide_index_roundtrip(tmp_path):
    """The pickled index reloads into an identical, queryable guide."""
    cache = tmp_path / "epg_test.xml"
    cache.write_bytes(b"<tv/>")  # only mtime matters for the check
    g = _make_guide(cache_path=cache)
    g._write_index()
    g2 = XmltvGuide(client=None, cache_path=str(cache))
    assert g2._load_index() is True
    g2._loaded = True
    item = {"epg_channel_id": "c1"}
    assert g2._entries_for(item) == g._entries_for(item)
    assert g2.current_programme(item) == g.current_programme(item)


def test_guide_index_rejects_old_version(tmp_path):
    """An older app's index (a pickle, v1 to v3) is never read, where it
    was kept or in the new index's place: the guide is parsed again."""
    import pickle
    cache = tmp_path / "epg_test.xml"
    cache.write_bytes(b"<tv/>")
    pkl = tmp_path / "epg_test.xml.pkl"
    old = pickle.dumps({"v": 1, "by_id": {"c1": [{"title": "old"}]}, "by_name": {}})
    pkl.write_bytes(old)
    g = XmltvGuide(client=None, cache_path=str(cache))
    assert g._load_index() is False
    assert g._by_id == {} and not pkl.exists()
    g._index_path().write_bytes(old)
    assert g._load_index() is False
    assert g._by_id == {}


def test_effective_url_prefers_custom_then_m3u_header():
    from dopeiptv.providers.client import M3UClient
    # explicit per-playlist URL always wins
    m = M3UClient("http://x")
    m.epg_url = "http://from-header/epg.xml"
    g = XmltvGuide(m, custom_url="http://explicit/epg.xml")
    assert g._effective_url() == "http://explicit/epg.xml"
    # no explicit URL -> ensure the M3U parses and its header URL is used
    m2 = M3UClient("http://x")
    m2._fetch = lambda: ('#EXTM3U url-tvg="http://hdr/epg.xml.gz"\n'
                         '#EXTINF:-1,Ch\nhttp://s/ch\n')
    g2 = XmltvGuide(m2, custom_url=None)
    assert g2._effective_url() == "http://hdr/epg.xml.gz"


def test_download_no_epg_source_raises_for_m3u():
    import pytest
    from dopeiptv.providers.client import M3UClient
    m = M3UClient("http://x")
    m._fetch = lambda: "#EXTM3U\n#EXTINF:-1,Ch\nhttp://s/ch\n"  # no url-tvg
    g = XmltvGuide(m, custom_url=None)
    with pytest.raises(RuntimeError):
        g._download()


# -- the guide load must end the busy indicator it drives --------------------

def test_ensure_xmltv_loaded_ends_the_progress_indicator(monkeypatch):
    """The guide download drives the "Loading programme guide" strip via
    epg_progress. The load kicked off by _ensure_xmltv_loaded (the first
    session's path: channel list done, guide not in yet) never ended that
    indicator - its callback only refreshed the list, so the strip lingered
    until the watchdog or a category switch happened to hide it. Both the
    success and the failure callback must finish the progress indicator."""
    import dopeiptv.ui.main_window as mw
    import dopeiptv.ui.mw_guide as mw_guide
    from dopeiptv.ui.mw_busy import _BusyMixin

    class _Stub(_BusyMixin):
        _ensure_xmltv_loaded = mw.MainWindow._ensure_xmltv_loaded
        _load_guide = mw.MainWindow._load_guide

        def __init__(self):
            self.finished = 0
            self.refreshed = 0
            self.pool = None
            self.xmltv = type("G", (), {"_loaded": False, "_failed": False,
                                        "ensure_loaded": lambda force=False: True})
            self.list_model = type("M", (), {})()
            self.list_model.refresh_all = lambda: self._bump("refreshed")

        def _bump(self, what):
            setattr(self, what, getattr(self, what) + 1)

        def _guide_progress(self, token):
            return None

        def _guide_busy_end(self, token, note=None):
            ended = super()._guide_busy_end(token, note)
            self.finished += ended
            return ended

    def run_now(_pool, fn, done, err=None):
        try:
            done(fn())
        except Exception as e:
            if err:
                err(e)

    monkeypatch.setattr(mw_guide, "run_async", run_now)

    # Success: indicator finished AND the list refreshed.
    w = _Stub()
    w.xmltv.ensure_loaded = lambda force=False: True
    w._ensure_xmltv_loaded()
    assert w.finished == 1
    assert w.refreshed == 1

    # The guide answered "no data" (ok=False): still finished, no refresh.
    w = _Stub()
    w.xmltv.ensure_loaded = lambda force=False: False
    w._ensure_xmltv_loaded()
    assert w.finished == 1
    assert w.refreshed == 0

    # The load raised: the error path must finish the indicator too.
    def boom(force=False):
        raise RuntimeError("download exploded")
    w = _Stub()
    w.xmltv.ensure_loaded = boom
    w._ensure_xmltv_loaded()
    assert w.finished == 1
    assert w.refreshed == 0

    # Already loaded: nothing dispatched, nothing touched.
    w = _Stub()
    w.xmltv._loaded = True
    w._ensure_xmltv_loaded()
    assert w.finished == 0


def test_parse_xmltv_time_offset_without_a_space():
    # Common in real guides; the strict "%Y%m%d%H%M%S %z" read it as None and
    # a guide written this way came out empty.
    for s in ("20260927200000+0200", "20260927200000 +0200",
              "20260927200000  +02:00"):
        dt = parse_xmltv_time(s)
        assert dt is not None, s
        assert dt.astimezone(timezone.utc) == datetime(
            2026, 9, 27, 18, 0, tzinfo=timezone.utc), s
    for s in ("20260927180000Z", "20260927180000 GMT", "20260927180000 UTC"):
        assert parse_xmltv_time(s).astimezone(timezone.utc) == datetime(
            2026, 9, 27, 18, 0, tzinfo=timezone.utc), s
    assert parse_xmltv_time("20260927200000 junk") is None


def _tiny_guide() -> bytes:
    """One channel with a programme on now. Relative to the clock, not a
    fixed date: the guide drops programmes that ended more than
    KEEP_PAST_DAYS ago, so a dated sample silently empties a week after the
    test is written (this one did, on 2026-10-04)."""
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    fmt = "%Y%m%d%H%M%S +0000"
    start = (now - timedelta(hours=1)).strftime(fmt)
    stop = (now + timedelta(hours=1)).strftime(fmt)
    return ('<tv><channel id="c1"><display-name>One</display-name></channel>'
            f'<programme start="{start}" stop="{stop}" channel="c1">'
            '<title>Show</title></programme></tv>').encode()


def test_a_forced_refresh_that_fails_keeps_the_guide_on_disk(tmp_path):
    # Refresh while offline: force=True skipped the cache entirely, the
    # download failed, and the guide was gone for the rest of the session.
    import gzip
    import os
    import time

    cache = tmp_path / "epg_x.xml"
    cache.write_bytes(gzip.compress(_tiny_guide()))
    old = time.time() - 30 * 86400                     # far past any TTL
    os.utime(cache, (old, old))
    g = XmltvGuide(client=None, cache_path=str(cache))

    def offline():
        raise OSError("offline")
    g._download = offline
    assert g.ensure_loaded(force=True) is True
    assert g._entries_for({"epg_channel_id": "c1"})


def test_a_forced_refresh_with_no_cache_and_no_network_fails(tmp_path):
    g = XmltvGuide(client=None, cache_path=str(tmp_path / "none.xml"))

    def offline():
        raise OSError("offline")
    g._download = offline
    assert g.ensure_loaded(force=True) is False


def test_a_damaged_cache_is_replaced_by_a_download(tmp_path):
    # Valid gzip magic, broken deflate data: zlib.error is no OSError, so it
    # escaped _read_cache before the download could replace the file.
    import gzip

    cache = tmp_path / "epg_x.xml"
    good = gzip.compress(_tiny_guide())
    cache.write_bytes(good[:10] + b"\xff" * 40 + good[50:])
    g = XmltvGuide(client=None, cache_path=str(cache))
    g._download = _tiny_guide
    assert g.ensure_loaded() is True
    assert g._entries_for({"epg_channel_id": "c1"})


def test_a_damaged_index_falls_back_to_the_xml(tmp_path):
    import gzip
    import os
    import time

    cache = tmp_path / "epg_x.xml"
    cache.write_bytes(gzip.compress(_tiny_guide()))
    g = XmltvGuide(client=None, cache_path=str(cache))
    idx = g._index_path()
    bad = gzip.compress(b"\x80\x05" + b"x" * 200)
    idx.write_bytes(bad[:10] + b"\xff" * 30 + bad[40:])   # zlib.error
    later = time.time() + 5
    os.utime(idx, (later, later))
    assert g.ensure_loaded() is True
    assert g._entries_for({"epg_channel_id": "c1"})
    # ...and the index was written again, whole.
    g2 = XmltvGuide(client=None, cache_path=str(cache))
    assert g2._load_index() is True
    assert not list(tmp_path.glob("*.part"))


# -- a guide's times read without strptime (docs/PERFORMANCE.md) ----------------------

def _moment(s):
    dt = parse_xmltv_time(s)
    return None if dt is None else dt.timestamp()


def test_a_guide_time_is_read_the_same_without_strptime():
    import random

    from dopeiptv.providers.epg import xmltv_moment
    rnd = random.Random(7)
    samples = ["", None, "   ", "2026", "20260927200000", "20260927200000 +0200",
               "20260927200000+0200", " 20260927200000  -0530 ", "20260927200000 +02:00",
               "20260927180000Z", "20260927180000 gmt", "20260927180000 utc", "20260927180000 Utc",
               "20260927200000 junk", "20260927200000 +2400", "20260927200000 +2359",
               "20260927200000 -2359", "20260927200000 +0060", "20260927200000 -0000",
               "20260927200000 +020", "20260927200000 +02000", "20260230120000 +0000",
               "20240229120000 +0000", "20230229120000 +0000", "20261301120000 +0000",
               "20260001120000 +0000", "20260100120000 +0000", "20260101240000 +0000",
               "20260101236000 +0000", "20260101235960 +0000", "20260101235959 +0000",
               "19700101000000 +0000", "19691231235959 +0000", "19710101000000 +0100",
               "28991231235959 -0100", "29000101000000 +0000", "00010101000000 +0100",
               "99991231235959 -0100", "２0260927200000 +0200", "20260927200000 +０200",
               "2026092720000 +0200", "202609272000000 +0200", "\t20260927200000\t+0100\n",
               "20260927200000 + 0200", "20260927200000 +0200 ", "abcd0927200000 +0200"]
    for _ in range(3000):
        y = rnd.choice([1969, 1970, 1971, 2000, 2024, 2025, 2026, 2100, 2899, 2900])
        mo, d = rnd.randint(0, 13), rnd.randint(0, 32)
        h, mi, se = rnd.randint(0, 25), rnd.randint(0, 61), rnd.randint(0, 61)
        sign = rnd.choice("+-")
        off = f"{sign}{rnd.randint(0, 25):02d}{rnd.randint(0, 61):02d}"
        sep = rnd.choice(["", " ", "  "])
        samples.append(f"{y:04d}{mo:02d}{d:02d}{h:02d}{mi:02d}{se:02d}{sep}{off}")
    for s in samples:
        assert xmltv_moment(s) == _moment(s), s


def test_a_guide_in_its_own_form_is_parsed_without_strptime(monkeypatch):
    # strptime took three quarters of a big guide's parse: the form nearly
    # every guide writes is read without it, and gives what it gave.
    from dopeiptv.providers import epg
    there = timezone(timedelta(hours=1))
    now = datetime.now(there).replace(minute=0, second=0, microsecond=0)
    times = [((now + timedelta(hours=i)).strftime(f), (now + timedelta(hours=i + 1)).strftime(f))
             for i in range(50) for f in ("%Y%m%d%H%M%S +0100", "%Y%m%d%H%M%S+0100")[i % 2:][:1]]
    progs = "".join(f'<programme start="{a}" stop="{b}" channel="a"><title>T{i}</title></programme>'
                    for i, (a, b) in enumerate(times))
    data = f'<tv><channel id="a"><display-name>A</display-name></channel>{progs}</tv>'.encode()
    asked = []
    real = epg.parse_xmltv_time
    monkeypatch.setattr(epg, "parse_xmltv_time", lambda s: asked.append(s) or real(s))
    starts, stops, titles, _descs = epg.parse_xmltv(data, 7)[0]["a"]
    assert asked == []
    assert list(starts) == [int(real(a).timestamp()) for a, _b in times]
    assert list(stops) == [int(real(b).timestamp()) for _a, b in times]
    assert titles == tuple(f"T{i}" for i in range(50))


def test_a_programme_without_a_stop_ends_as_the_next_begins():
    """A stop is optional in XMLTV, and a time may leave its seconds out:
    a guide written so showed nothing at all."""
    from dopeiptv.providers.epg import parse_xmltv
    rows = [("209901011000", None, "A"), ("209901011130", None, "B"), ("209901011130", None, "B too"),
            ("20990101120000", "20990101123000", "C"), ("20990103120000", None, "D"),
            ("20990109120000", None, "Last"), ("20000101100000", None, "Old")]
    data = "<tv>" + "".join(
        f'<programme start="{a} +0000"{f" stop={chr(34)}{b} +0000{chr(34)}" if b else ""} channel="x">'
        f"<title>{t}</title></programme>" for a, b, t in rows) + "</tv>"
    starts, stops, titles, _d = parse_xmltv(data.encode(), 1)[0]["x"]
    assert dict(zip(titles, ((b - a) / 3600 for a, b in zip(starts, stops, strict=True)), strict=True)) == {
        "A": 1.5, "B": 0.5, "B too": 0.5, "C": 0.5, "D": 24}


def test_a_time_without_seconds():
    from dopeiptv.providers.epg import parse_xmltv_time, xmltv_moment
    for short, whole in (("209901011130 +0100", "20990101113000 +0100"), ("209901011130Z", "20990101113000 +0000"),
                         ("209901011130", "20990101113000")):
        assert parse_xmltv_time(short) == parse_xmltv_time(whole) is not None
        assert xmltv_moment(short) == xmltv_moment(whole)
