"""TMDB's lookups while a long list is scrolled (providers/metadata.py
PosterResolver): the title on screen now is asked first, one drawn again
moves up, those left behind long ago are let go - told so, never kept as
"no match" - and what more than a row waits for never is."""
import os
import threading
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def app():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


class Tmdb:
    """TMDB, holding its first answer until ``go`` is set."""

    def __init__(self):
        self.go = threading.Event()
        self.asked = []

    def fetch_details(self, title, kind, year=None, go_on=None):
        self.asked.append(title)
        assert self.go.wait(20)
        return {"poster_url": f"https://image.tmdb.org/{title}.jpg", "tmdb_id": 1}

    def person_credits(self, pid):
        self.asked.append(f"person {pid}")
        return ["A Film"]


@pytest.fixture
def resolver(app, tmp_path):
    from PyQt6.QtCore import QSettings, QThreadPool
    from dopeiptv.providers.metadata import PosterResolver
    pool = QThreadPool()
    pool.setMaxThreadCount(1)
    client = Tmdb()
    r = PosterResolver(pool, QSettings(str(tmp_path / "c.ini"), QSettings.Format.IniFormat), client)
    yield r
    client.go.set()
    pool.waitForDone(20000)
    for _ in range(5):
        app.processEvents()


def _settle(app, cond):
    end = time.monotonic() + 20
    while not cond():
        assert time.monotonic() < end, "timed out"
        app.processEvents()
        time.sleep(0.005)


def _hold(app, r):
    """The pool's one thread busy: what is asked now waits."""
    r.get("first", "vod", lambda _u: None)
    _settle(app, lambda: r.client.asked == ["first"])


def test_the_title_on_screen_now_is_asked_first(app, resolver):
    _hold(app, resolver)
    for t in ("a", "b", "c"):
        resolver.get(t, "vod", lambda _u: None)
    resolver.get("a", "vod", lambda _u: None)          # drawn again: on screen still
    resolver.client.go.set()
    _settle(app, lambda: not resolver._pending)
    assert resolver.client.asked == ["first", "a", "c", "b"]


def test_what_was_scrolled_past_is_let_go_and_asked_again(app, resolver):
    resolver.MAX_QUEUED = 3
    _hold(app, resolver)
    told = []
    resolver.get("past", "vod", told.append)
    for t in ("a", "b", "c"):
        resolver.get(t, "vod", lambda _u: None)
    assert told == [None]                               # the list draws, and asks if it shows
    assert not resolver.is_resolved("past", "vod")      # let go, not answered
    resolver.get("past", "vod", told.append)
    resolver.client.go.set()
    _settle(app, lambda: not resolver._pending)
    assert told[-1] == "https://image.tmdb.org/past.jpg"
    assert resolver.client.asked.count("past") == 1
    assert not resolver._queued and not resolver._waiting


def test_what_the_column_waits_for_is_never_let_go(app, resolver):
    resolver.MAX_QUEUED = 2
    _hold(app, resolver)
    details = []
    assert resolver.get_full("picked", "vod", details.append) is None
    for i in range(10):
        resolver.get(f"row {i}", "vod", lambda _u: None)
    assert not details
    resolver.client.go.set()
    _settle(app, lambda: not resolver._pending)
    assert details == [{"poster_url": "https://image.tmdb.org/picked.jpg", "tmdb_id": 1}]
    assert not resolver._held


def test_a_persons_page_does_not_wait_for_the_lists_posters(app, resolver):
    _hold(app, resolver)
    for i in range(20):
        resolver.get(f"row {i}", "vod", lambda _u: None)
    got = []
    assert resolver.get_person_credits(7, got.append) is None
    resolver.client.go.set()
    _settle(app, lambda: not resolver._pending)
    assert got == [["A Film"]]
    assert resolver.client.asked[1] == "person 7"


def test_a_person_tmdb_does_not_have_is_said_every_time(app, resolver):
    """None means "being asked, wait for the callback" - the cast member's
    page waited for ever on the second click."""
    resolver.client.search_person = lambda name: None
    resolver.client.go.set()
    told = []
    assert resolver.resolve_person_id("Nils Nilsson", told.append) is None
    _settle(app, lambda: told == [None])
    assert resolver.resolve_person_id("Nils Nilsson", told.append) == 0


def test_a_persons_titles_offline_are_none_not_awaited(app, resolver, monkeypatch):
    from dopeiptv.core import offline
    monkeypatch.setattr(offline, "on", lambda: True)
    assert resolver.get_person_credits(7, lambda _t: None) == []


def test_a_match_picked_by_hand_outlives_a_full_cache(app, resolver):
    resolver.MAX_POSTER = 10
    resolver.client.fetch_details_by_id = lambda tid, kind: None
    resolver.set_manual_match("mine", "vod", 5, lambda _d: None, {"title": "Mine"})
    for i in range(30):
        resolver._cache[f"vod:film {i}"] = {"tmdb_id": i}
    resolver._save()
    resolver.flush()
    assert len(resolver._cache) == 10
    assert resolver._cache["vod:mine"]["tmdb_id"] == 5
    assert "vod:film 29" in resolver._cache and "vod:film 0" not in resolver._cache


def test_the_last_match_picked_by_hand_stands(app, resolver):
    """Two picks in a row: the first one's details came after the second and
    put it back."""
    hold = threading.Event()

    def details(tid, _kind):
        assert hold.wait(20)
        return {"title": f"Film {tid}", "tmdb_id": tid, "poster_url": f"/{tid}"}
    resolver.client.fetch_details_by_id = details
    told = []
    resolver.set_manual_match("mine", "vod", 5, told.append)
    resolver.set_manual_match("mine", "vod", 6, told.append)
    resolver.set_manual_match("other", "vod", 7, told.append)
    resolver.clear_manual_match("other", "vod")
    hold.set()
    assert resolver.pool.waitForDone(20000)
    _settle(app, lambda: resolver._cache["vod:mine"].get("title"))
    for _ in range(5):
        app.processEvents()
    assert resolver._cache["vod:mine"]["tmdb_id"] == 6
    assert resolver._cache["vod:mine"]["title"] == "Film 6" and "vod:other" not in resolver._cache
