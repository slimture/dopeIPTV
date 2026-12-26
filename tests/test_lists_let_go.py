"""Big lists are let go when nothing uses them (#57): a list in a client's
memory that only a provider that does not answer would be served - fetched
more than LIST_CACHE_SECS ago, so the next call fetches it again anyway -
goes while its copy on disk holds the same and nothing else holds it, and is
read back from the disk if it comes to that. The actor lookup's catalogue
goes after CATALOG_KEEP_S unasked and is read back from what the source
holds, not asked of the provider again.

Before, every list fetched stayed in memory for the session: one actor
looked up on a provider of 216,000 films held about 390 MB to the end."""
from __future__ import annotations

import gc
import json
import os
import time
import weakref

import pytest

from dopeiptv.core._lazy_requests import requests
from dopeiptv.providers import client as client_mod
from dopeiptv.providers.client import Rows, XtreamClient, let_go_lists

FILMS = [{"stream_id": i, "name": f"Film {i}", "category_id": str(i % 3),
          "stream_icon": f"https://img.example/{i}.jpg"} for i in range(300)]


class _Reply:
    status_code = 200
    headers: dict = {}
    encoding = "utf-8"

    def __init__(self, body: bytes):
        self.content = body

    @property
    def text(self) -> str:
        return self.content.decode("utf-8")

    def raise_for_status(self):
        pass

    def json(self, **kw):
        return json.loads(self.text, **kw)


def _client(tmp_path, rows=FILMS, cls=XtreamClient):
    c = cls("http://h.tv", "u", "p", cache_path=str(tmp_path / "lists_p1.json"))
    calls: list[str] = []
    state = {"down": False}

    def get(*a, **k):
        calls.append(k.get("params", {}).get("action"))
        if state["down"]:
            raise requests.ConnectionError("down")
        return _Reply(json.dumps(rows).encode())
    c.session.get = get
    return c, calls, state


def _age(c, key, secs):
    """*key*'s list in memory and on disk as fetched *secs* ago."""
    t, data = c._list_cache[key]
    c._list_cache[key] = (t - secs, data)
    path = c._list_file(key)
    os.utime(path, (t - secs, t - secs))


KEY = ("get_vod_streams", None)


def test_a_stale_list_nothing_holds_is_let_go_and_read_back(tmp_path):
    c, calls, state = _client(tmp_path)
    got = c.vod_streams()
    assert isinstance(got, Rows) and len(got) == 300
    gone = weakref.ref(got)
    del got
    assert c.let_go() == 0                          # fresh: served from memory still
    _age(c, KEY, c.LIST_CACHE_SECS + 5)
    assert c.let_go() == 300
    assert KEY not in c._list_cache
    gc.collect()
    assert gone() is None                           # freed, not only out of the dict
    # The provider down: the disk's copy serves it, as memory did.
    state["down"] = True
    assert [r["stream_id"] for r in c.vod_streams()] == list(range(300))
    # held(): the disk's copy, no request.
    n = len(calls)
    assert len(c.held(KEY)) == 300 and len(calls) == n


def test_the_next_call_fetches_as_before(tmp_path):
    """A stale list is fetched again whether it was let go or not."""
    c, calls, _state = _client(tmp_path)
    c.vod_streams()
    _age(c, KEY, c.LIST_CACHE_SECS + 5)
    c.let_go()
    c.vod_streams()
    assert calls == ["get_vod_streams", "get_vod_streams"]


@pytest.mark.parametrize("holder", ["the list", "a row", "the entry"])
def test_a_list_something_holds_is_kept(tmp_path, holder):
    c, _calls, _state = _client(tmp_path)
    got = c.vod_streams()
    held = {"the list": got, "a row": got[0], "the entry": c._list_cache[KEY]}[holder]
    del got
    _age(c, KEY, c.LIST_CACHE_SECS + 5)
    assert c.let_go() == 0 and KEY in c._list_cache
    del held
    assert c.let_go() == 300


def test_a_rows_copy_holds_the_rows(tmp_path):
    """A window's filtered list holds the same rows: kept - letting go would
    free nothing and read the rows in a second time later."""
    c, _calls, _state = _client(tmp_path)
    shown = list(c.vod_streams())                    # a window's copy of the rows
    _age(c, KEY, c.LIST_CACHE_SECS + 5)
    assert c.let_go() == 0
    del shown
    assert c.let_go() == 300


def test_no_copy_on_disk_or_an_older_one_keeps_it(tmp_path):
    c, _calls, _state = _client(tmp_path)
    c.vod_streams()
    _age(c, KEY, c.LIST_CACHE_SECS + 5)
    path = c._list_file(KEY)
    t = c._list_cache[KEY][0]
    os.utime(path, (t - 600, t - 600))               # a write that failed: older
    assert c.let_go() == 0
    os.unlink(path)
    assert c.let_go() == 0 and KEY in c._list_cache
    # Without a disk copy at all, nothing is let go either.
    bare = XtreamClient("http://h.tv", "u", "p")
    assert bare.let_go() == 0


def test_a_refresh_makes_every_list_stale(tmp_path):
    c, _calls, _state = _client(tmp_path)
    c.vod_streams()
    assert c.let_go() == 0
    time.sleep(0.01)
    c.clear_list_cache()
    assert c.let_go() == 300


def test_a_portal_keeps_its_lists(tmp_path):
    """A portal's plays look their rows up in memory (create_link)."""
    from dopeiptv.providers.stalker import StalkerClient
    assert StalkerClient.LETS_GO is False and XtreamClient.LETS_GO is True
    c, _calls, _state = _client(tmp_path)
    c.LETS_GO = False
    c.vod_streams()
    _age(c, KEY, c.LIST_CACHE_SECS + 5)
    assert c.let_go() == 0


def test_every_client_is_swept(tmp_path):
    a, _c1, _s1 = _client(tmp_path / "a")
    b, _c2, _s2 = _client(tmp_path / "b")
    for c in (a, b):
        c.vod_streams()
        _age(c, KEY, c.LIST_CACHE_SECS + 5)
    assert let_go_lists() >= 600
    assert KEY not in a._list_cache and KEY not in b._list_cache


def test_the_picture_check_remembers_a_kept_list_weakly(tmp_path, monkeypatch):
    """make_client's picture check remembers what it looked at: a list the
    cache keeps, weakly - it goes once the cache let it go - and the copy
    read back from the disk, never looked at, is looked at again."""
    looked: list[int] = []
    real = client_mod._pictures_kept

    def counting(found, home=False):
        looked.append(len(found) if isinstance(found, list) else 0)
        return real(found, home)
    monkeypatch.setattr(client_mod, "_pictures_kept", counting)
    c, _calls, state = _client(tmp_path)
    client_mod._keep_pictures(c)
    got = c.vod_streams()
    assert c.vod_streams() is got and looked == [300]   # looked at once
    gone = weakref.ref(got)
    del got
    _age(c, KEY, c.LIST_CACHE_SECS + 5)
    assert c.let_go() == 300
    gc.collect()
    assert gone() is None
    state["down"] = True
    again = c.vod_streams()                            # read back from the disk
    assert len(again) == 300 and looked == [300, 300]


def test_a_plain_list_is_remembered_as_before():
    """An answer a weak reference cannot follow (a plain list, a dict) is
    remembered as it always was."""
    seen: list = []
    answer = [{"name": "x"}]

    def call():
        return answer
    wrapped = client_mod._picture_call(call)
    real = client_mod._pictures_kept
    try:
        client_mod._pictures_kept = lambda f, h=False: seen.append(1) or f
        assert wrapped() is answer and wrapped() is answer
    finally:
        client_mod._pictures_kept = real
    assert seen == [1]


# -- the actor lookup's catalogue ------------------------------------------------


class _Catalogue:
    """A source as the actor lookup asks it."""

    LETS_GO = True

    def __init__(self):
        self.asked: list[str] = []
        self.films = [{"stream_id": 1, "name": "Inception"}]
        self.shows = [{"series_id": 2, "name": "Dark"}]

    def vod_streams(self, cid=None):
        self.asked.append("vod_streams")
        return self.films

    def series_list(self, cid=None):
        self.asked.append("series_list")
        return self.shows

    def held_vod(self):
        self.asked.append("held_vod")
        return self.films, []

    def held_series(self):
        self.asked.append("held_series")
        return self.shows, []


@pytest.fixture
def window(qapp):
    from PyQt6.QtCore import QThreadPool

    from dopeiptv.ui.mw_detail import _DetailMixin

    class W(_DetailMixin):
        pass
    w = W()
    w.pool = QThreadPool()
    w.client = _Catalogue()
    w._full_catalog = None
    w._full_catalog_gone = None
    return w


@pytest.fixture
def qapp():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _lookup(app, w) -> list:
    got: list = []
    w._ensure_full_catalog(got.append)
    end = time.monotonic() + 5
    while not got and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)
    assert got
    return got[0]


def _settle(app, w):
    w.pool.waitForDone(5000)
    for _ in range(5):
        app.processEvents()


def test_the_actor_catalogue_is_let_go_and_read_back(qapp, window, monkeypatch):
    from dopeiptv.ui import mw_detail
    monkeypatch.setattr(mw_detail, "_let_go_work", lambda: 0)
    w = window
    first = _lookup(qapp, w)
    assert [t[2] for t in first] == ["inception", "dark"]
    assert w.client.asked == ["vod_streams", "series_list"]
    _lookup(qapp, w)
    assert w.client.asked == ["vod_streams", "series_list"]     # kept
    w._let_go_lists()
    assert w._full_catalog is not None                          # asked a moment ago
    w._full_catalog_used -= w.CATALOG_KEEP_S
    w._let_go_lists()
    _settle(qapp, w)
    assert w._full_catalog is None
    w.client.asked.clear()
    again = _lookup(qapp, w)
    assert [t[2] for t in again] == ["inception", "dark"]
    assert w.client.asked == ["held_vod", "held_series"]        # not asked of the provider
    # A Refresh forgets it: the next one is asked as the first was.
    w._full_catalog = w._full_catalog_gone = None
    w.client.asked.clear()
    _lookup(qapp, w)
    assert w.client.asked == ["vod_streams", "series_list"]


def test_nothing_held_asks_the_provider(qapp, window, monkeypatch):
    from dopeiptv.ui import mw_detail
    monkeypatch.setattr(mw_detail, "_let_go_work", lambda: 0)
    w = window
    _lookup(qapp, w)
    w._full_catalog_used -= w.CATALOG_KEEP_S
    w._let_go_lists()
    _settle(qapp, w)
    w.client.held_vod = lambda: None
    w.client.asked.clear()
    _lookup(qapp, w)
    assert w.client.asked == ["vod_streams", "held_series"]


def test_a_source_that_cannot_read_it_back_keeps_it(qapp, window, monkeypatch):
    """A portal would page through its catalogue again: kept as before."""
    from dopeiptv.ui import mw_detail
    monkeypatch.setattr(mw_detail, "_let_go_work", lambda: 0)
    w = window
    w.client.LETS_GO = False
    _lookup(qapp, w)
    w._full_catalog_used -= w.CATALOG_KEEP_S
    w._let_go_lists()
    assert w._full_catalog is not None


def test_another_source_meanwhile_keeps_nothing(qapp, window, monkeypatch):
    from dopeiptv.ui import mw_detail
    monkeypatch.setattr(mw_detail, "_let_go_work", lambda: 0)
    w = window
    got: list = []
    w._ensure_full_catalog(got.append)
    w.client = _Catalogue()
    end = time.monotonic() + 5
    while not got and time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.005)
    assert w._full_catalog is None


def test_the_tick_hands_back_what_malloc_held(monkeypatch):
    from dopeiptv.core import mem_report
    from dopeiptv.ui import mw_detail
    trims: list[int] = []
    monkeypatch.setattr(mem_report, "trim", lambda: trims.append(1) or True)
    monkeypatch.setattr(client_mod, "let_go_lists", lambda: 10)
    assert mw_detail._let_go_work() == 10 and trims == []
    monkeypatch.setattr(client_mod, "let_go_lists", lambda: mw_detail.TRIM_ROWS)
    assert mw_detail._let_go_work() == mw_detail.TRIM_ROWS and trims == [1]


def test_the_window_lets_go_on_its_minute():
    from pathlib import Path
    src = (Path(__file__).resolve().parent.parent / "dopeiptv" / "ui" / "mw_build.py").read_text()
    assert "self.tick.timeout.connect(self._let_go_lists)" in src
