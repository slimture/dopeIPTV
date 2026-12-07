"""Podcasts in the phone remote, as Radio's list in the app: the Radio
section opens on Podcasts (never for a kids profile), the profile's
podcasts, a search of Apple's directory for the words typed alone - not
kept while viewing privately -, a podcast's episodes read from its feed off
the window's thread (the window's own copy first) and kept a while, each
episode's place marked per page, played through the window's own path from
where it got to; offline nothing is asked; the page says what its search
asks and keeps its own hashes."""
from __future__ import annotations

import threading

import pytest

from dopeiptv.core import phone_page
from dopeiptv.core import podcasts as store_mod
from dopeiptv.providers import podcasts as pc
from tests.test_phone_series import Bridge, _page, _sha, _window

FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
<channel><title>Good Show</title><itunes:author>Ann</itunes:author>
<itunes:image href="https://cdn.example/show.jpg"/>
<item><title>Old one</title><guid>ep1</guid><pubDate>Mon, 01 Jan 2024 10:00:00 +0000</pubDate>
<enclosure url="https://cdn.example/1.mp3" type="audio/mpeg"/>
<itunes:duration>59:30</itunes:duration></item>
<item><title>New one</title><guid>ep2</guid><pubDate>Tue, 02 Jan 2024 10:00:00 +0000</pubDate>
<enclosure url="https://cdn.example/2.mp3" type="audio/mpeg"/>
<itunes:duration>1:02:03</itunes:duration></item>
</channel></rss>"""
SHOW = "https://feeds.example/good.rss"


class _Settings(dict):
    def value(self, k, d=None):
        return self.get(k, d)

    def setValue(self, k, v):
        self[k] = v


def _with_podcasts(kids=False):
    from dopeiptv.ui.mw_podcasts import _PodcastsMixin
    w = _window(kids=kids)
    store = store_mod.PodcastStore(_Settings())
    store.subscribe({"feed": SHOW, "name": "Good Show", "author": "Ann",
                     "stream_icon": "https://cdn.example/show.jpg"})
    w._podcasts = lambda: store
    w._podcast_feeds = None
    w.settings = _Settings()
    w._podcast_country = _PodcastsMixin._podcast_country.__get__(w)
    w._kids_may_play = lambda kind, it: not w.kids
    w._podcast_play = _PodcastsMixin._podcast_play.__get__(w)
    # The path as it notes a playback that really starts (main_window's
    # _play_note); one turned back notes nothing.
    w.declines = False
    record = w._start_playback

    def start(url, title, icon, key, kind, record_=True, item=None, **kw):
        if w.declines:
            return
        record(url, title, icon, key, kind, item=item, **kw)
        w._last_playback = {"url": url, "title": title, "key": key, "kind": kind}
    w._start_playback = start
    w.bridge = Bridge(w._phone_do_now)
    return w, store


def _browse(w, path, q=""):
    return w._phone_browse(w.bridge, {"p": path, "q": q})


@pytest.fixture
def feeds(monkeypatch):
    read = []

    def fetch(url, home_ok=False):
        read.append((url, home_ok, threading.current_thread() is threading.main_thread()))
        return pc.parse_feed(FEED, url, home_ok)
    monkeypatch.setattr(pc, "fetch_feed", fetch)
    from dopeiptv.core import offline, privacy
    monkeypatch.setattr(offline, "on", lambda: False)
    privacy.set_private(False)
    yield read
    privacy.set_private(False)


def test_radio_opens_on_podcasts_the_profiles_own(feeds):
    w, _store = _with_podcasts()
    w._radio = lambda: None
    top = _browse(w, "radio")
    assert top["items"][0] == {"k": "dir", "p": "radio/pod", "name": "Podcasts"}
    got = _browse(w, "radio/pod")
    assert got["title"] == "Podcasts" and len(got["items"]) == 1
    show = got["items"][0]
    assert show["k"] == "dir" and show["name"] == "Good Show" and show["sub"] == "Ann"
    assert show["p"].startswith("radio/pod/") and show["img"] == 1
    assert not feeds                                    # nothing read for the list


def test_a_podcasts_episodes_read_off_the_windows_thread_kept_and_marked(feeds):
    w, store = _with_podcasts()
    show = _browse(w, "radio/pod")["items"][0]
    eps = _browse(w, show["p"])
    assert eps["title"] == "Good Show"
    assert [e["name"] for e in eps["items"]] == ["New one", "Old one"]       # the newest first
    assert feeds == [(SHOW, False, True)]           # (the test calls from the main thread)
    from dopeiptv.i18n import tr
    from dopeiptv.ui.mw_podcasts import _date_words
    newest = pc.parse_feed(FEED, SHOW).episodes[0]
    assert eps["items"][0]["sub"] == f"{_date_words(newest.published)} · {tr('opt_minutes', n=62)}"
    assert all(e["k"] == "play" and e["ref"] and "mark" not in e for e in eps["items"])
    # Kept a while: a page more, a search in it, nothing read again.
    _browse(w, show["p"])
    assert [e["name"] for e in _browse(w, show["p"], "old")["items"]] == ["Old one"]
    assert len(feeds) == 1
    # Each episode's place, as the store has it.
    feed = pc.parse_feed(FEED, SHOW)
    new, old = feed.episodes
    store.record(new.key, 600, new.duration)
    store.mark(old.key, True)
    marks = {e["name"]: e for e in _browse(w, show["p"])["items"]}
    assert marks["New one"]["pct"] == 16 and marks["New one"]["w"] == 0
    assert marks["Old one"]["w"] == 1 and marks["Old one"]["pct"] == 0


def test_the_windows_own_copy_of_a_feed_is_read_first(feeds):
    import time
    w, _store = _with_podcasts()
    w._podcast_feeds = {SHOW: (time.monotonic(), pc.parse_feed(FEED, SHOW))}
    show = _browse(w, "radio/pod")["items"][0]
    assert len(_browse(w, show["p"])["items"]) == 2
    assert not feeds


def test_an_episode_plays_through_the_windows_path_from_where_it_got_to(feeds):
    w, store = _with_podcasts()
    show = _browse(w, "radio/pod")["items"][0]
    first = _browse(w, show["p"])["items"][0]
    key = pc.parse_feed(FEED, SHOW).episodes[0].key
    store.record(key, 300, 3723)
    got = w._phone_play_ref(w.bridge, {"ref": first["ref"]})
    assert got == {"ok": True}
    played = w.played[-1]
    assert played["kind"] == "podcast" and played["key"] == key
    assert played["url"] == "https://cdn.example/2.mp3" and played["start"] == (key, 300.0)
    # Only what was listed plays.
    with pytest.raises(ValueError):
        w._phone_play_ref(w.bridge, {"ref": "p" + "0" * 15})
    # A play the path turned back (a question answered no): not ok.
    w.declines = True
    assert w._phone_play_ref(w.bridge, {"ref": first["ref"]}) == {"ok": False}
    w.declines = False
    assert w._phone_play_ref(w.bridge, {"ref": first["ref"]}) == {"ok": True}


def test_the_search_sends_the_words_alone_and_keeps_them_only_when_not_private(feeds, monkeypatch):
    from dopeiptv.core import privacy
    w, _store = _with_podcasts()
    asked = []

    def search(words, country=""):
        asked.append(words)
        return [pc.Podcast("https://feeds.example/other.rss", "Other", "Bo")]
    monkeypatch.setattr(pc, "search", search)
    from dopeiptv.core.podcasts import COUNTRY_KEY
    w.settings.setValue(COUNTRY_KEY, "SE")
    countries = []
    real = search

    def search(words, country=""):          # noqa: F811 - the country it is asked in
        countries.append(country)
        return real(words, country)
    monkeypatch.setattr(pc, "search", search)
    rows = _browse(w, "radio/pod", "other show")["items"]
    assert asked == ["other show"] and [r["name"] for r in rows] == ["Other"]
    assert countries == ["SE"]                           # the household's, as the app's box
    _browse(w, "radio/pod", "other show")
    assert asked == ["other show"]                       # kept a while
    privacy.set_private(True)
    _browse(w, "radio/pod", "secret words")
    _browse(w, "radio/pod", "secret words")
    assert asked.count("secret words") == 2              # never kept while private
    lists = w._pb()[0]
    assert not any("secret words" in repr(k) for k in lists._kept)


def test_offline_nothing_is_asked(feeds, monkeypatch):
    from dopeiptv.core import offline
    monkeypatch.setattr(offline, "on", lambda: True)
    monkeypatch.setattr(pc, "search", lambda words, country="": pytest.fail("asked offline"))
    w, _store = _with_podcasts()
    assert _browse(w, "radio/pod", "words")["items"] == []
    show = _browse(w, "radio/pod")["items"][0]
    assert _browse(w, show["p"])["items"] == [] and not feeds


def test_a_kids_profile_has_no_podcasts_on_the_phone(feeds):
    w, _store = _with_podcasts(kids=True)
    w._radio = lambda: None
    assert all(r.get("p") != "radio/pod" for r in _browse(w, "radio")["items"])
    assert _browse(w, "radio/pod")["items"] == []
    # An id handed out before (another profile's page) plays nothing either.
    adult, _s = _with_podcasts()
    show = _browse(adult, "radio/pod")["items"][0]
    first = _browse(adult, show["p"])["items"][0]
    adult.kids = True
    with pytest.raises(ValueError):
        adult._phone_play_ref(adult.bridge, {"ref": first["ref"]})
    assert not adult.played


def test_the_page_says_what_its_search_asks_and_keeps_its_hashes():
    html, csp, script, style = _page()
    assert f"script-src {_sha(script)};" in csp and f"style-src {_sha(style)};" in csp
    assert "search_podcasts" in phone_page.WORDS
    assert 'at === "radio/pod" ? W.search_podcasts' in script
    from dopeiptv.ui.mw_phone import page_words
    assert page_words()["search_podcasts"]


def test_a_failed_read_or_search_is_not_kept_as_empty(feeds, monkeypatch):
    w, _store = _with_podcasts()
    show = _browse(w, "radio/pod")["items"][0]
    fails = {"feed": 1, "search": 1}
    real_fetch = pc.fetch_feed

    def fetch(url, home_ok=False):
        if fails["feed"]:
            fails["feed"] -= 1
            raise pc.PodcastError("no answer (ConnectionError)")
        return real_fetch(url, home_ok)
    monkeypatch.setattr(pc, "fetch_feed", fetch)
    assert _browse(w, show["p"])["items"] == []
    assert len(_browse(w, show["p"])["items"]) == 2           # read again, not an empty list kept
    asked = []

    def search(words, country=""):
        asked.append(words)
        if fails["search"]:
            fails["search"] -= 1
            raise pc.PodcastError("HTTP 503")
        return [pc.Podcast("https://feeds.example/other.rss", "Other")]
    monkeypatch.setattr(pc, "search", search)
    assert _browse(w, "radio/pod", "other")["items"] == []
    assert [r["name"] for r in _browse(w, "radio/pod", "other")["items"]] == ["Other"]
    assert asked == ["other", "other"]


def test_the_episodes_built_again_by_what_the_feed_holds_not_its_copy(feeds):
    import time
    w, _store = _with_podcasts()
    lists = w._pb()[0]
    show = _browse(w, "radio/pod")["items"][0]
    w._podcast_feeds = {SHOW: (time.monotonic(), pc.parse_feed(FEED, SHOW))}
    _browse(w, show["p"])
    built = lists.builds
    # Another copy of the same feed: nothing built again.
    w._podcast_feeds = {SHOW: (time.monotonic(), pc.parse_feed(FEED, SHOW))}
    _browse(w, show["p"])
    assert lists.builds == built
    # A new episode: built again, and listed.
    newer = FEED.replace(b"<item><title>Old one", b"<item><title>Newest</title><guid>ep9</guid>"
                         b"<pubDate>Wed, 03 Jan 2024 10:00:00 +0000</pubDate>"
                         b"<enclosure url='https://cdn.example/9.mp3'/></item><item><title>Old one")
    w._podcast_feeds = {SHOW: (time.monotonic(), pc.parse_feed(newer, SHOW))}
    names = [e["name"] for e in _browse(w, show["p"])["items"]]
    assert names[0] == "Newest" and lists.builds > built
