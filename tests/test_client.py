"""Unit tests for dopeiptv.providers.client utilities."""

import time

import pytest

from dopeiptv.providers.client import (
    b64, detect_provider_link, mac_in, parse_xtream_url,
)


def test_b64_decodes_valid():
    assert b64("aGVsbG8=") == "hello"


def test_b64_empty():
    assert b64("") == ""
    assert b64(None) == ""


def test_b64_invalid_returns_empty():
    assert b64("!!!") == ""


def test_parse_xtream_url_get_php():
    assert parse_xtream_url(
        "http://host.tv:8080/get.php?username=abc&password=xyz"
        "&type=m3u_plus&output=ts") == ("http://host.tv:8080", "abc", "xyz")


def test_parse_xtream_url_player_api():
    assert parse_xtream_url(
        "https://host.tv/player_api.php?username=u1&password=p1"
    ) == ("https://host.tv", "u1", "p1")


def test_parse_xtream_url_stream_path():
    # /live/USER/PASS/ID.ext and the bare /USER/PASS/ID form both work.
    assert parse_xtream_url(
        "http://host.tv:8080/live/abc/xyz/1234.ts"
    ) == ("http://host.tv:8080", "abc", "xyz")
    assert parse_xtream_url(
        "http://host.tv:8080/abc/xyz/1234"
    ) == ("http://host.tv:8080", "abc", "xyz")


def test_parse_xtream_url_rejects_non_links():
    # No credentials, not a URL, empty, or a plain M3U link -> None, so a
    # manually-typed host/username/password is never disturbed.
    for bad in ("", "   ", "host.tv:8080", "http://host.tv:8080",
                "https://example.com/playlist.m3u",
                "https://raw.githubusercontent.com/josxha/german-tv-m3u/main/german-tv.m3u",
                "not a url at all"):
        assert parse_xtream_url(bad) is None


def test_detect_provider_link_prefers_xtream():
    # A link carrying credentials always classifies as Xtream (even a get.php
    # M3U export URL), because the API also serves movies/series/EPG.
    assert detect_provider_link(
        "http://h.tv:8080/get.php?username=u&password=p&type=m3u_plus"
    ) == ("xtream", "http://h.tv:8080", "u", "p")
    assert detect_provider_link(
        "http://h.tv:8080/player_api.php?username=u&password=p"
    ) == ("xtream", "http://h.tv:8080", "u", "p")


def test_detect_provider_link_plain_m3u():
    # A credential-less playlist URL classifies as M3U.
    assert detect_provider_link(
        "https://example.com/list.m3u8") == ("m3u", "https://example.com/list.m3u8", "", "")
    assert detect_provider_link(
        "https://example.com/playlist.m3u") == ("m3u", "https://example.com/playlist.m3u", "", "")
    # Deep paths ending in .m3u must not be mistaken for Xtream stream URLs.
    gh = "https://raw.githubusercontent.com/josxha/german-tv-m3u/main/german-tv.m3u"
    assert detect_provider_link(gh) == ("m3u", gh, "", "")


def test_parse_xtream_url_timeshift_path():
    assert parse_xtream_url(
        "http://host.tv:8080/timeshift/abc/xyz/120/2026-09-27:20-00/1234.ts"
    ) == ("http://host.tv:8080", "abc", "xyz")


def test_a_playlist_path_without_a_stream_id_is_not_credentials():
    # Issue #17, second report: an M3U served from a path with no .m3u
    # extension (Dispatcharr: /output/m3u) was read as Xtream user "output",
    # password "m3u", and pasting it flipped the form to Xtream. A stream url
    # ends in a numeric stream id; these do not.
    for url in ("http://192.168.1.111:9191/output/m3u",
                "http://192.168.1.111:9191/output/m3u?direct=true",
                "https://example.com/lists/all",
                "https://example.com/a/b/c",
                "http://host.tv:8080/live/abc/xyz"):
        assert parse_xtream_url(url) is None, url
        assert detect_provider_link(url) is None, url


def test_detect_provider_link_rejects_bare_input():
    for bad in ("", "host.tv:8080", "http://host.tv:8080", "just text"):
        assert detect_provider_link(bad) is None


def test_detect_provider_link_rescues_paste_into_prefilled_field():
    # Pasting into a server field that already held text concatenates the old
    # content and the link; urlparse "parses" that into a garbage host
    # ("old:1234http:"). The pasted link is the LAST url-shaped run - it must
    # be found and returned clean, for both Xtream and M3U shapes.
    assert detect_provider_link(
        "http://old-server:1234"
        "http://h.tv:8080/get.php?username=u&password=p&type=m3u_plus"
    ) == ("xtream", "http://h.tv:8080", "u", "p")
    assert detect_provider_link(
        "http://old-server:1234https://example.com/list.m3u8"
    ) == ("m3u", "https://example.com/list.m3u8", "", "")
    # Leading junk that isn't even a URL start.
    assert detect_provider_link(
        "mina uppgifter: http://h.tv:8080/get.php?username=u&password=p"
    ) == ("xtream", "http://h.tv:8080", "u", "p")


def test_a_pasted_portal_address_is_a_stalker_portal():
    # Issue #79: a provider hands out a Stalker portal as its address and a
    # MAC; pasted into the address field, the form becomes a portal's.
    for path in ("/c/", "/c", "/c/index.html", "/stalker_portal/c/", "/stalker_portal",
                 "/stalker_portal/", "/stalker_portal/server/load.php", "/portal.php"):
        url = "http://portal.example.com:8080" + path
        assert detect_provider_link(url) == ("stalker", url, "", ""), url
    # The provider's message pasted whole: the address found in it, a
    # sentence's full stop not the address's.
    paste = "Portal: http://portal.example.com:8080/c/\r\nMAC: 00:1a:79:12:34:56\r\n"
    assert detect_provider_link(paste) == (
        "stalker", "http://portal.example.com:8080/c/", "", "")
    assert detect_provider_link("Your portal is http://portal.example.com/c/.") == (
        "stalker", "http://portal.example.com/c/", "", "")
    # Pasted onto what the field held.
    assert detect_provider_link("http://old.example:1234http://portal.example.com/c/") == (
        "stalker", "http://portal.example.com/c/", "", "")


def test_only_a_portal_s_own_address_is_taken_for_one():
    # A login in its query is Xtream's, whatever the path.
    assert detect_provider_link(
        "http://h.example:8080/c/?username=u&password=p")[0] == "xtream"
    for url in ("http://portal.example.com/stalker_portal/misc/x.ts",
                "http://h.example/web/c/stuff", "http://h.example/cc/",
                "http://portal.example.com", "portal.example.com/c/"):
        assert detect_provider_link(url) is None, url


def test_with_a_mac_beside_it_a_bare_address_is_a_portal():
    # Issue #79 again: many providers send "Portal: http://host:8080" and the
    # MAC, no path - and some a portal under a folder of its own. Only a box's
    # portal comes with a MAC, so with one in the paste those are portals.
    mac = "00:1a:79:12:34:56"
    for link in ("http://portal.example.com:8080", "http://portal.example.com:8080/",
                 "http://portal.example.com/portal/c/", "http://portal.example.com/ministra/c",
                 "http://portal.example.com/iptv/c/index.html",
                 "http://portal.example.com/mw/portal.php",
                 "http://portal.example.com/x/stalker_portal/server/load.php"):
        for paste in (f"{link} {mac}", f"Portal URL: {link}\nMAC: {mac}",
                      f"MAC: {mac.replace(':', '-')}\r\nPortal: {link}\r\n"):
            assert detect_provider_link(paste) == ("stalker", link, "", ""), paste
        # Without one, a bare address may be any server's: left alone.
        if link.rstrip("/").count("/") == 2 or "/portal/" in link or "/ministra/" in link:
            assert detect_provider_link(link) is None, link
    # A MAC does not make a portal of what is plainly something else.
    for paste in (f"http://h.example/web/c/stuff {mac}", f"http://h.example/get.php {mac}",
                  f"http://h.example/list.m3u\n{mac}", f"http://h.example/live/u/p/1.ts {mac}"):
        assert (detect_provider_link(paste) or ("",))[0] != "stalker", paste
    assert detect_provider_link(
        f"http://h.example:8080/c/?username=u&password=p {mac}")[0] == "xtream"


def test_the_mac_pasted_with_a_portal_is_read():
    assert mac_in("Portal: http://p.example/c/ MAC: 00:1a:79:12:34:56") == "00:1A:79:12:34:56"
    assert mac_in("mac 00-1a-79-ab-cd-ef.") == "00:1A:79:AB:CD:EF"
    assert mac_in("first 00:1A:79:00:00:01, then 00:1A:79:00:00:02") == "00:1A:79:00:00:01"
    # Bare hex is a token as often as a MAC; an IPv6 address or seven pairs
    # are none.
    for text in ("", "001a79123456", "fe80::1a:79:12:34:56",
                 "00:1a:79:12:34:56:78", "00:1a:79:12:34", "http://h.example:8080/c/"):
        assert mac_in(text) == "", text


def test_detect_provider_link_embedded_url_in_query_stays_whole():
    # A second http:// INSIDE the query (an epg= parameter) must not trick the
    # rescue into classifying just the embedded URL - the full link parses
    # cleanly as Xtream and wins.
    assert detect_provider_link(
        "http://h.tv:8080/get.php?username=u&password=p"
        "&epg=http://h.tv/epg.xml"
    ) == ("xtream", "http://h.tv:8080", "u", "p")


def test_refresh_forces_refetch_even_with_a_fresh_cache(tmp_path):
    # clear_list_cache() (the Refresh button + auto-refresh timer) must force a
    # real re-fetch. The bug: it cleared memory and set _disk_loaded=False, so
    # the next call re-merged the just-written disk copy and served it as a
    # "fresh" hit (under the 5-min TTL) - Refresh never reached the provider,
    # so a lineup that changed upstream never updated.
    from dopeiptv.providers.client import XtreamClient

    path = tmp_path / "lists.json"
    c = XtreamClient("http://h.tv", "u", "p", cache_path=str(path))
    calls = {"n": 0}

    def fetch():
        calls["n"] += 1
        return [{"stream_id": calls["n"]}]

    key = ("live", None)
    assert c._cached_list(key, fetch) == [{"stream_id": 1}]   # first: fetch
    assert calls["n"] == 1
    assert c._cached_list(key, fetch) == [{"stream_id": 1}]   # fresh: no fetch
    assert calls["n"] == 1
    c.clear_list_cache()                                      # Refresh
    assert c._cached_list(key, fetch) == [{"stream_id": 2}]   # must re-fetch
    assert calls["n"] == 2


def test_concurrent_disk_cache_saves_do_not_race(tmp_path):
    # Several fetches of the same list can finish at once on the worker
    # pool and each keeps it on disk. With one shared ".part" temp name,
    # writer A's os.replace consumed the file and writer B's hit "No such
    # file or directory" (the log spam the user reported). Unique
    # per-thread temps must leave a whole file and no .part crumbs.
    import json
    import os
    import threading
    import time

    from dopeiptv.providers.client import XtreamClient

    path = tmp_path / "sub" / "lists_test.json"   # dir created on demand
    c = XtreamClient("http://h.tv", "u", "p", cache_path=str(path))
    key = ("live", None)

    def hammer():
        for _ in range(25):
            c._save_list(key, time.time(), b'[{"stream_id": 1}]')

    threads = [threading.Thread(target=hammer) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    with open(c._list_file(key), encoding="utf-8") as fh:
        assert json.load(fh) == [{"stream_id": 1}]   # valid, complete
    crumbs = [p for p in os.listdir(os.path.dirname(c._list_file(key)))
              if p.endswith(".part")]
    assert crumbs == [], crumbs


def test_epg_listings_survive_a_list_answer():
    from dopeiptv.providers.client import XtreamClient

    c = XtreamClient("http://h.tv", "u", "p")
    for answer, want in (([], []), (None, []), ({}, []),
                         ({"epg_listings": None}, []),
                         ({"epg_listings": [{"title": "x"}]}, [{"title": "x"}])):
        c._api = lambda _a=answer, **_k: _a
        assert c.short_epg(1) == want
        assert c.epg_table(1) == want


@pytest.mark.skipif(not hasattr(time, "tzset"),
                    reason="TZ is applied with time.tzset(), POSIX only")
def test_timeshift_urls_carry_a_local_and_a_utc_stamp():
    import os
    import time as _time
    from datetime import datetime

    from dopeiptv.providers.client import XtreamClient

    old = os.environ.get("TZ")
    os.environ["TZ"] = "Europe/Stockholm"
    _time.tzset()
    try:
        c = XtreamClient("http://h.tv", "u", "p")
        urls = c.timeshift_urls(7, datetime(2026, 9, 27, 20, 0), 60)
    finally:
        if old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old
        _time.tzset()
    assert urls[0] == "http://h.tv/timeshift/u/p/60/2026-09-27:20-00/7.ts"
    assert "http://h.tv/timeshift/u/p/60/2026-09-27:18-00/7.ts" in urls


def test_xtream_credentials_round_trip_as_distinct_url_components():
    from datetime import datetime, timezone
    from urllib.parse import parse_qs, urlsplit

    from dopeiptv.providers.client import XtreamClient

    src = "https://panel.invalid/live/a%2Fb%3F/alpha%23beta%26x/77.ts"
    panel, user, password = parse_xtream_url(src)
    assert (user, password) == ("a/b?", "alpha#beta&x")
    c = XtreamClient(panel, user, password)
    assert c.live_url("77") == src
    assert c.vod_url(77, "ts") == src.replace("/live/", "/movie/")
    assert c.episode_url(77, "ts") == src.replace("/live/", "/series/")
    for url in c.timeshift_urls("77", datetime(2026, 1, 1, tzinfo=timezone.utc), 30):
        parts = urlsplit(url)
        assert not parts.fragment
        if parts.query:
            q = parse_qs(parts.query)
            assert q["username"] == [user] and q["password"] == [password]
            assert q["stream"] == ["77"]
        else:
            assert parts.path.startswith("/timeshift/a%2Fb%3F/alpha%23beta%26x/30/")
