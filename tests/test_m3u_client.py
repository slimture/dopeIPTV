"""M3U playlist provider: parsing, grouping, url lookup and the client
factory. No network - the sample text is parsed directly."""

import inspect

from dopeiptv.providers.client import (
    M3UClient, XtreamClient, make_client,
)
from dopeiptv.providers.epg import split_guide_urls

SAMPLE = """#EXTM3U
#EXTINF:-1 tvg-id="bbc1" tvg-logo="http://logo/bbc.png" group-title="UK",BBC One
http://stream/bbc1.m3u8
#EXTINF:-1 tvg-logo="http://logo/cnn.png" group-title="News",CNN
http://stream/cnn.ts
#EXTINF:-1 group-title="News",Al Jazeera
http://stream/aljazeera.m3u8
#EXTINF:-1,No Group Channel
http://stream/nogroup.ts
"""


def _parsed():
    c = M3UClient("http://example/list.m3u")
    c._parse(SAMPLE)
    c._loaded = True
    return c


def test_interface_parity_with_xtream():
    def pub(cls):
        return {n for n, _ in inspect.getmembers(cls, inspect.isfunction)
                if not n.startswith("_")}
    assert not (pub(XtreamClient) - pub(M3UClient))


def test_groups_become_categories_in_order():
    c = _parsed()
    assert [x["category_id"] for x in c.live_categories()] == [
        "UK", "News", "Uncategorized"]


def test_streams_filter_by_group_and_carry_metadata():
    c = _parsed()
    uk = c.live_streams("UK")
    news = c.live_streams("News")
    assert [s["name"] for s in uk] == ["BBC One"]
    assert [s["name"] for s in news] == ["CNN", "Al Jazeera"]
    assert len(c.live_streams(None)) == 4
    assert uk[0]["stream_icon"] == "http://logo/bbc.png"
    assert uk[0]["epg_channel_id"] == "bbc1"
    assert c.live_streams("Uncategorized")[0]["name"] == "No Group Channel"


def test_live_url_lookup():
    c = _parsed()
    sid = c.live_streams("UK")[0]["stream_id"]
    assert c.live_url(sid) == "http://stream/bbc1.m3u8"
    assert c.live_url(999) == ""
    assert c.live_url("bad") == ""


def test_no_vod_series_or_epg():
    c = _parsed()
    assert c.vod_categories() == []
    assert c.series_categories() == []
    assert c.xmltv() == b""


def test_authenticate_parses_and_empty_raises():
    c = M3UClient("http://x")
    c._fetch = lambda: SAMPLE
    auth = c.authenticate()
    assert auth["user_info"]["auth"] == 1
    assert len(c.live_streams(None)) == 4

    empty = M3UClient("http://x")
    empty._fetch = lambda: "#EXTM3U\n"
    try:
        empty.authenticate()
        raise AssertionError("empty playlist should raise")
    except RuntimeError:
        pass


def test_url_tvg_header_detected_as_epg_url():
    hdr = ('#EXTM3U url-tvg="http://guide/epg.xml.gz"\n'
           '#EXTINF:-1,Ch\nhttp://s/ch\n')
    c = M3UClient("http://x")
    c._parse(hdr)
    assert c.epg_url == "http://guide/epg.xml.gz"


def test_x_tvg_url_alias_and_every_guide_kept():
    # Several guides a playlist names are each downloaded and merged
    # (epg.split_guide_urls, XmltvGuide._download_many).
    hdr = ('#EXTM3U x-tvg-url="http://a/1.xml,http://b/2.xml"\n'
           '#EXTINF:-1,Ch\nhttp://s/ch\n')
    c = M3UClient("http://x")
    c._parse(hdr)
    assert split_guide_urls(c.epg_url) == ["http://a/1.xml", "http://b/2.xml"]


def test_no_tvg_header_leaves_epg_url_empty():
    c = _parsed()
    assert c.epg_url == ""


def test_make_client_factory():
    assert isinstance(
        make_client({"kind": "m3u", "server": "http://x"}), M3UClient)
    xt = make_client(
        {"kind": "xtream", "server": "http://x", "username": "u",
         "password": "p"})
    assert isinstance(xt, XtreamClient)
    # No kind defaults to Xtream (back-compat with old stored playlists).
    assert isinstance(
        make_client({"server": "http://x", "username": "u", "password": "p"}),
        XtreamClient)


def test_a_comma_inside_a_quoted_attribute_stays_in_the_attribute():
    c = M3UClient("http://x")
    c._parse('#EXTM3U\n'
             '#EXTINF:-1 tvg-id="a" group-title="News, Sports",Channel One\n'
             'http://stream/1.ts\n'
             '#EXTINF:0.000 tvg-name="Two",Channel Two\n'
             'http://stream/2.ts\n'
             '#EXTINF:-1 tvg-name="unbalanced,Channel Three\n'
             'http://stream/3.ts\n')
    one, two, three = c._channels
    assert (one["name"], one["category_name"]) == ("Channel One",
                                                   "News, Sports")
    assert two["name"] == "Channel Two"
    assert three["_url"] == "http://stream/3.ts"      # loose form still reads


def test_refresh_downloads_the_playlist_again():
    # The Refresh button and the auto-refresh timer call clear_list_cache();
    # the M3U client inherited a no-op, so its lineup never changed after
    # the first download.
    c = M3UClient("http://x")
    c._fetch = lambda: SAMPLE
    c.authenticate()
    assert len(c.live_streams(None)) == 4
    c._fetch = lambda: SAMPLE + "#EXTINF:-1,Fifth\nhttp://stream/5.ts\n"
    assert len(c.live_streams(None)) == 4             # no refresh asked yet
    c.clear_list_cache()
    assert len(c.live_streams(None)) == 5


def test_a_failed_refresh_keeps_the_channels_it_had():
    c = M3UClient("http://x")
    c._fetch = lambda: SAMPLE
    c.authenticate()

    def down():
        raise OSError("offline")
    c._fetch = down
    c.clear_list_cache()
    assert len(c.live_streams(None)) == 4
    c._fetch = lambda: "#EXTM3U\n"                    # empty answer
    c.clear_list_cache()
    assert len(c.live_streams(None)) == 4
    assert c.live_url(1) == "http://stream/bbc1.m3u8"


def test_a_failed_first_load_is_tried_again_later():
    # A failed first download used to mark the client loaded for good: the
    # list stayed empty until the app restarted.
    c = M3UClient("http://x")
    calls = {"n": 0}

    def down():
        calls["n"] += 1
        raise OSError("offline")
    c._fetch = down
    assert c.live_streams(None) == []
    assert c.live_categories() == []
    assert calls["n"] == 1                            # no retry storm
    c._failed_at -= M3UClient.RETRY_SECS + 1
    c._fetch = lambda: SAMPLE
    assert len(c.live_streams(None)) == 4


def test_a_url_lookup_never_waits_for_a_refresh():
    c = M3UClient("http://x")
    c._fetch = lambda: SAMPLE
    c.authenticate()

    def must_not_run():
        raise AssertionError("live_url downloaded the playlist")
    c._fetch = must_not_run
    c.clear_list_cache()
    assert c.live_url(2) == "http://stream/cnn.ts"


def _served(body: bytes, content_type: str):
    """A requests-like response, decoding .text the way requests does."""
    import requests

    r = requests.models.Response()
    r.status_code = 200
    r._content = body
    r.headers["Content-Type"] = content_type
    r.encoding = requests.utils.get_encoding_from_headers(r.headers)
    return r


def test_utf8_names_survive_a_server_that_names_no_charset():
    # requests reads text/* without a charset as ISO-8859-1: "SVT Barnkanalen
    # Å" became "Ã…". The playlist is UTF-8 whatever the header says.
    body = ("﻿#EXTM3U url-tvg=\"http://epg/x.xml\"\n"
            "#EXTINF:-1 group-title=\"Sverige\",Kanal Fem Ö\n"
            "http://s/1.ts\n").encode("utf-8")
    c = M3UClient("http://example/list.m3u")
    c.session.get = lambda *_a, **_k: _served(body, "text/plain")
    c._parse(c._fetch())
    assert c.live_streams(None)[0]["name"] == "Kanal Fem Ö"
    # The byte-order mark no longer hides the header and its guide address.
    assert c.epg_url == "http://epg/x.xml"


def test_a_declared_legacy_charset_is_still_honoured():
    body = ("#EXTM3U\n#EXTINF:-1,Первый канал\nhttp://s/1.ts\n"
            ).encode("cp1251")
    c = M3UClient("http://example/list.m3u")
    c.session.get = lambda *_a, **_k: _served(
        body, "audio/x-mpegurl; charset=windows-1251")
    c._parse(c._fetch())
    assert c.live_streams(None)[0]["name"] == "Первый канал"


def test_a_file_url_with_spaces_is_read(tmp_path):
    folder = tmp_path / "My Lists"
    folder.mkdir()
    f = folder / "tv ä.m3u"
    f.write_text("#EXTM3U\n#EXTINF:-1,Local\nhttp://s/1.ts\n",
                 encoding="utf-8")
    c = M3UClient(f.as_uri())               # file:///.../My%20Lists/tv%20%C3%A4.m3u
    c._parse(c._fetch())
    assert c.live_streams(None)[0]["name"] == "Local"


def test_what_a_drop_on_the_window_adds_as_a_playlist():
    from dopeiptv.providers.client import dropped_playlist
    assert dropped_playlist(["/home/u/My list.m3u"]) == (
        "m3u", "/home/u/My list.m3u", "", "")
    # A video beside it is not a playlist; the .M3U8 file after it is.
    assert dropped_playlist(["/v/film.mkv", "/v/tv.M3U8"])[0] == "m3u"
    assert dropped_playlist(
        ["https://iptv-org.github.io/iptv/index.m3u"])[0] == "m3u"
    # A provider link fills in the account, exactly like a paste.
    assert dropped_playlist(
        ["http://h.tv:8080/get.php?username=a&password=b&type=m3u_plus"]
    ) == ("xtream", "http://h.tv:8080", "a", "b")
    assert dropped_playlist(["https://example.com/page.html"]) is None
    assert dropped_playlist(["/home/u/notes.txt", ""]) is None
    assert dropped_playlist(["ftp://h/list.m3u"]) is None


def test_catchup_append_retains_the_original_query_and_uses_one_separator():
    from datetime import datetime, timezone
    when = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for prefix in ("?", "&"):
        for suffix in ("", "?lang=sv"):
            c = M3UClient("https://panel.invalid/list.m3u")
            c._fetch = lambda prefix=prefix, suffix=suffix: (
                f'#EXTM3U\n#EXTINF:-1 catchup="append" catchup-source="{prefix}from={{utc}}",One\n'
                f'https://panel.invalid/77.ts{suffix}\n')
            c.authenticate()
            url = c.timeshift_urls(1, when, 60)[0]
            query = "lang=sv&" if suffix else ""
            assert url == f"https://panel.invalid/77.ts?{query}from={int(when.timestamp())}"


def _archive(tags: str, live: str):
    from datetime import datetime, timezone
    c = M3UClient("https://panel.invalid/list.m3u")
    c._fetch = lambda: f'#EXTM3U\n#EXTINF:-1 {tags},One\n{live}\n'
    c.authenticate()
    return c, c.timeshift_urls(1, datetime.fromtimestamp(1700000000, timezone.utc), 60)


def test_every_known_placeholder_of_a_catchup_source_is_filled_in():
    _c, urls = _archive('catchup="default" catchup-id="77" catchup-source="https://a.invalid/{catchup-id}'
                        '/${start}-${utcend}-{duration:60}-{duration}.ts"', "https://panel.invalid/1.ts")
    assert urls[0] == "https://a.invalid/77/1700000000-1700003600-60-3600.ts"


def test_the_live_address_with_a_time_is_tried_last_and_is_a_guess():
    live = "https://panel.invalid/one/mpegts"
    c, urls = _archive('catchup="flussonic"', live)
    assert urls[0] == "https://panel.invalid/one/archive-1700000000-3600.ts"
    assert urls[-1].startswith(live + "?utc=") and c.archive_is_guess(1, urls[-1])
    assert not c.archive_is_guess(1, urls[0])
    c, urls = _archive('catchup="shift"', live)         # the channel says so: no guess
    assert urls[0].startswith(live + "?utc=") and not c.archive_is_guess(1, urls[0])


def test_a_channel_marked_by_days_alone_has_its_archive_there_and_is_no_guess():
    live = "https://panel.invalid/one/mpegts"
    for tags in ('tvg-rec="7"', 'timeshift="7"', 'catchup-days="7"', 'catchup="timeshift"',
                 'catchup="default"'):
        c, urls = _archive(tags, live)
        assert any(u.startswith(live + "?utc=") for u in urls), tags
        assert not any(c.archive_is_guess(1, u) for u in urls), tags


def test_a_guess_without_a_length_is_the_live_channel_and_not_kept():
    from types import SimpleNamespace as NS

    from dopeiptv.ui.main_window import MainWindow
    tried = []
    core = type("Core", (), {"unsure_of_archives": True, "seekable": False})()
    for guess, want in ((False, []), (True, [1])):
        h = NS(_catchup_verify_token=1, _playing_catchup=True, _last_playback={"item": {"stream_id": 1}},
               client=NS(archive_is_guess=lambda sid, url, guess=guess: guess),
               player=NS(current_url="https://x.invalid/1", video=NS(mpv=core)),
               _try_next_ts_candidate=lambda: tried.append(1) or True)
        MainWindow._verify_catchup(h, 1, recheck=True)
        assert tried == want


def test_a_successful_refresh_alone_can_clear_an_old_guide():
    import pytest
    from dopeiptv.i18n import LocalizedError

    c = M3UClient("https://panel.invalid/list.m3u")
    c._fetch = lambda: SAMPLE.replace("#EXTM3U", '#EXTM3U url-tvg="https://guide.invalid/old"')
    c.authenticate()
    c._fetch = lambda: "#EXTM3U\n"
    with pytest.raises(LocalizedError):
        c.authenticate()
    assert c.epg_url == "https://guide.invalid/old"
    c._fetch = lambda: SAMPLE
    c.authenticate()
    assert c.epg_url == ""


def _at_once(c, fetch):
    """The start's login and its first list, asked for at the same moment."""
    import threading
    import time
    c._fetch = fetch
    got = {}

    def login():
        try:
            got["login"] = c.authenticate()
        except Exception as e:
            got["login"] = e
    ts = [threading.Thread(target=login),
          threading.Thread(target=lambda: got.setdefault("rows", c.live_streams(None)))]
    for t in ts:
        t.start()
        time.sleep(0.05)
    for t in ts:
        t.join(10)
    return got


def test_the_login_and_the_first_list_share_one_download():
    import time
    for swap in (False, True):
        c, calls = M3UClient("http://x"), []

        def fetch(calls=calls):
            calls.append(1)
            time.sleep(0.2)
            return SAMPLE
        if swap:                       # the list first, the login after it
            c._fetch = fetch
            assert len(c.live_streams(None)) == 4 and c.authenticate()["user_info"]
        else:
            got = _at_once(c, fetch)
            assert len(got["rows"]) == 4 and got["login"]["user_info"]["auth"] == 1
        assert calls == [1]


def test_a_list_that_fails_is_asked_for_once_at_the_start_too():
    import time
    c, calls = M3UClient("http://x"), []

    def down():
        calls.append(1)
        time.sleep(0.2)
        raise OSError("offline")
    got = _at_once(c, down)
    assert isinstance(got["login"], OSError) and got["rows"] == [] and calls == [1]


def test_an_archive_of_no_days_is_none():
    """tvg-rec="0" says a channel has no archive; it was offered a day."""
    cases = {
        'tvg-rec="0"': (0, 0), 'catchup-days="0"': (0, 0), 'timeshift="00"': (0, 0),
        'catchup="none"': (0, 0), 'catchup="default" catchup-days="0"': (0, 0), 'tvg-rec="-1"': (0, 0),
        'catchup-days="0" tvg-rec="5"': (1, 5), 'tvg-rec="3"': (1, 3), 'timeshift="7"': (1, 7),
        'catchup="shift"': (1, 7), 'catchup-source="?utc={utc}"': (1, 7), 'tvg-rec="yes"': (1, 7), '': (0, 0)}
    c = M3UClient("http://example/list.m3u")
    c._parse("#EXTM3U\n" + "".join(
        f"#EXTINF:-1 {attrs},C{i}\nhttp://stream/{i}.ts\n" for i, attrs in enumerate(cases)))
    c._loaded = True
    got = [(r["tv_archive"], r["tv_archive_duration"]) for r in c.live_streams(None)]
    assert dict(zip(cases, got, strict=True)) == cases
