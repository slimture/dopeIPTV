"""A big provider's lists without stalling the window: parsed with a Python
call per object (the interpreter is free between objects), kept on disk a
file per list - the reply's own bytes, nothing re-encoded - and read back
only when one is going to be used."""
import json
import os
import sys
import threading
import time

import pytest

from dopeiptv.core._lazy_requests import requests
from dopeiptv.providers import client as client_mod
from dopeiptv.providers.client import XtreamClient, json_object

ROWS = [{"stream_id": i, "name": f"Kanal {i} – ÅÄÖ \"x\"", "rating": 7.5,
         "tv_archive": i % 2 == 0, "icon": None, "ids": [i, i + 1]}
        for i in range(50)]


class _Reply:
    status_code = 200
    headers: dict = {}

    def __init__(self, body: bytes, encoding: str | None = "utf-8"):
        self.content = body
        self.encoding = encoding

    @property
    def text(self) -> str:
        return self.content.decode(self.encoding or "utf-8", "replace")

    def raise_for_status(self):
        pass

    def json(self, **kw):
        return json.loads(self.text, **kw)


def _client(tmp_path, body: bytes | None = None, encoding="utf-8"):
    c = XtreamClient("http://h.tv", "u", "p",
                     cache_path=str(tmp_path / "lists_p1.json"))
    calls = []

    def get(*a, **k):
        calls.append(k.get("params", {}).get("action"))
        if body is None:
            raise requests.ConnectionError("down")
        return _Reply(body, encoding)
    c.session.get = get
    return c, calls


def _down():
    raise requests.ConnectionError("down")


def test_parsing_with_the_hook_gives_what_json_gives():
    text = json.dumps({"a": ROWS, "b": [[{"x": {"y": 1}}]], "c": {}})
    got = json.loads(text, object_pairs_hook=json_object)
    assert got == json.loads(text)
    rows = got["a"]
    # One key object for all rows, as json.loads() keeps them.
    assert next(iter(rows[0])) is next(iter(rows[1]))


def test_provider_answers_go_through_the_hook(tmp_path, monkeypatch):
    calls = []

    def counting(pairs):
        calls.append(1)
        return dict(pairs)
    monkeypatch.setattr(client_mod, "json_object", counting)
    c, _ = _client(tmp_path, json.dumps(ROWS).encode())
    assert c._api(action="get_live_streams") == ROWS
    assert len(calls) == len(ROWS)


def test_a_name_sent_as_a_number_is_text(tmp_path):
    """The film "1917" sent as 1917: .lower() on it stopped the filter and
    the A-Z order of the whole list - from the panel and from the disk."""
    body = b'[{"stream_id": 1, "num": 5, "name": 1917}, {"stream_id": 2, "name": "B"}]'
    c, _ = _client(tmp_path, body)
    rows = c.vod_streams()
    assert [r["name"] for r in rows] == ["1917", "B"]
    assert rows[0]["num"] == 5 and rows[0]["stream_id"] == 1        # ids and numbers as sent
    again, _ = _client(tmp_path, None)                              # the panel down: the copy
    assert [r["name"] for r in again.vod_streams()] == ["1917", "B"]


def test_a_guide_id_sent_as_a_number_finds_its_programmes(tmp_path):
    """"epg_channel_id": 1234 raised where the guide was asked of the row:
    the command palette, Sport and the guide's grid showed nothing of the
    whole list, and the row could not be drawn."""
    from dopeiptv.providers import epg
    c, _ = _client(tmp_path, b'[{"stream_id": 1, "name": "A", "epg_channel_id": 1234},'
                             b' {"stream_id": 2, "name": "B", "epg_channel_id": null}]')
    rows = c.live_streams()
    assert [r["epg_channel_id"] for r in rows] == ["1234", None]
    g = epg.XmltvGuide(c)
    g._by_id, g._by_name, g._meta = epg.parse_xmltv_full(
        b'<tv><channel id="1234"/><programme channel="1234" start="20200101000000 +0000" '
        b'stop="20200101010000 +0000"><title>Old news</title></programme></tv>', 10 ** 5)
    g._loaded = True
    assert [e["title"] for e in g._entries_for(rows[0])] == ["Old news"]
    assert g._entries_for(rows[1]) == []


def test_a_list_is_kept_as_the_provider_sent_it(tmp_path):
    body = (b'[ {"stream_id": 1, "name": "Kanal \xc3\x85"},\n'
            b'  {"stream_id": 2,"name":"B"} ]')
    c, _ = _client(tmp_path, body)
    assert c.live_streams()[0]["name"] == "Kanal Å"
    path = c._list_file(("get_live_streams", None))
    with open(path, "rb") as fh:
        assert fh.read() == body                   # not re-encoded
    assert not [p for p in os.listdir(os.path.dirname(path))
                if p.endswith(".part")]


def test_a_reply_read_in_another_charset_is_kept_as_it_was_read(tmp_path):
    body = '[{"stream_id": 1, "name": "Caf\xe9"}]'.encode("latin-1")
    c, _ = _client(tmp_path, body, encoding="ISO-8859-1")
    first = c.live_streams()
    again, _ = _client(tmp_path)                  # provider down
    assert again.live_streams() == first == [{"stream_id": 1, "name": "Café"}]


def test_a_new_start_within_minutes_uses_the_copy_on_disk(tmp_path,
                                                         monkeypatch):
    c, calls = _client(tmp_path, json.dumps(ROWS).encode())
    assert c.live_streams() == ROWS
    assert calls == ["get_live_streams"]
    again, calls2 = _client(tmp_path, b"[]")
    assert again.live_streams() == ROWS
    assert calls2 == []                           # fresh: no request
    # Older than the cache time: fetched, and the old copy left unread.
    path = again._list_file(("get_live_streams", None))
    old = time.time() - XtreamClient.LIST_CACHE_SECS - 60
    os.utime(path, (old, old))
    third, calls3 = _client(tmp_path, json.dumps(ROWS[:2]).encode())
    reads = []

    def spy(file, mode="r", *a, **k):
        if "r" in mode:
            reads.append(file)
        return open(file, mode, *a, **k)
    monkeypatch.setattr(client_mod, "open", spy, raising=False)
    assert third.live_streams() == ROWS[:2]
    assert reads == []
    assert calls3 == ["get_live_streams"]


def test_a_provider_that_is_down_gets_the_copy_on_disk(tmp_path):
    c, _ = _client(tmp_path, json.dumps(ROWS).encode())
    c.live_streams("7")
    path = c._list_file(("get_live_streams", "7"))
    old = time.time() - 3 * 86400
    os.utime(path, (old, old))
    down, _ = _client(tmp_path)
    assert down.live_streams("7") == ROWS
    with pytest.raises(requests.ConnectionError):
        down.vod_streams()                        # never kept: nothing


def test_only_the_list_asked_for_is_read(tmp_path):
    c, _ = _client(tmp_path, json.dumps(ROWS).encode())
    c.live_streams()
    c.vod_streams()
    c.series_list()
    again, _ = _client(tmp_path, b"[]")
    again.live_streams()
    assert list(again._list_cache) == [("get_live_streams", None)]


def test_the_single_file_of_older_versions_still_stands_in(tmp_path):
    legacy = tmp_path / "lists_p1.json"
    legacy.write_text(json.dumps(
        {"get_live_streams\x1f": [time.time() - 86400, ROWS]}))
    down, _ = _client(tmp_path)
    assert down.live_streams() == ROWS


def test_the_single_file_goes_once_it_is_old(tmp_path):
    legacy = tmp_path / "lists_p1.json"
    legacy.write_text("{}")
    c, _ = _client(tmp_path, b"[]")
    c.live_categories()
    assert legacy.exists()                        # recent: still a fallback
    old = time.time() - XtreamClient.SINGLE_FILE_KEEP_SECS - 60
    os.utime(legacy, (old, old))
    c2, _ = _client(tmp_path, b"[]")
    c2.vod_categories()
    assert not legacy.exists()


def test_a_refresh_keeps_the_lists_without_reading_the_disk(tmp_path):
    c, calls = _client(tmp_path, json.dumps(ROWS).encode())
    key = ("get_live_streams", None)
    assert c._cached_list(key, lambda: ROWS) == ROWS
    c.clear_list_cache()
    fetched = []
    assert c._cached_list(key, lambda: fetched.append(1) or ROWS[:2]) \
        == ROWS[:2]
    assert fetched == [1]       # a refresh re-fetches
    c.clear_list_cache()
    os.unlink(c._list_file(key))
    # The provider down: the list in memory stands in.
    assert c._cached_list(key, _down) == ROWS[:2]


def test_lists_of_a_removed_playlist_are_pruned(tmp_path, monkeypatch):
    from dopeiptv.providers import epg
    monkeypatch.setattr(epg, "_epg_cache_dir", lambda: tmp_path)
    for pid in ("keep", "gone"):
        (tmp_path / f"lists_{pid}.json").write_text("{}")
        (tmp_path / f"lists_{pid}.d").mkdir()
        (tmp_path / f"lists_{pid}.d" / "a.json").write_text("[]")
    assert epg.prune_epg_caches(["keep"]) == 2
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "lists_keep.d", "lists_keep.json"]


def test_the_series_as_held_never_ask_the_provider(tmp_path):
    """held_series (the command palette's): the series list and its
    categories from memory or the disk copy, whatever its age - else None,
    and never a request."""
    shows = [{"series_id": i, "name": f"Show {i}", "category_id": "2"} for i in range(5)]
    c, calls = _client(tmp_path)
    assert c.held_series() is None and calls == []
    c, calls = _client(tmp_path, json.dumps(shows).encode())
    assert c.series_list() == shows and calls == ["get_series"]
    assert c.held_series() == (shows, []) and calls == ["get_series"]
    # A new start, the copy on disk days old: held, still no request.
    path = c._list_file(("get_series", None))
    old = time.time() - 3 * 86400
    os.utime(path, (old, old))
    again, calls2 = _client(tmp_path)
    assert again.held_series() == (shows, []) and calls2 == []


# -- one list asked for by several at once ------------------------------------------------

def _together(c, calls, answer, n=4, during=None):
    """*n* workers asking for every film at once; the provider answers once
    all of them are in. What each got, or its error."""
    inside, go = threading.Event(), threading.Event()

    def get(*a, **k):
        calls.append(k.get("params", {}).get("action"))
        inside.set()
        assert go.wait(20)
        return answer(len(calls))
    c.session.get = get
    got = []

    def ask():
        try:
            got.append(c.vod_streams(None))
        except Exception as e:
            got.append(e)
    asking = [threading.Thread(target=ask) for _ in range(n)]
    asking[0].start()
    assert inside.wait(20)
    for t in asking[1:]:
        t.start()
    if during is not None:
        during()
    end = time.monotonic() + 20
    while time.monotonic() < end and not _all_wait(c, asking):
        time.sleep(0.005)
    go.set()
    for t in asking:
        t.join(20)
        assert not t.is_alive()
    return got


def _all_wait(c, threads) -> bool:
    """Every thread waits: in the provider's answer, or for another's."""
    frames = sys._current_frames()
    for t in threads:
        f, names = frames.get(t.ident), []
        while f is not None:
            names.append(f.f_code.co_name)
            f = f.f_back
        if "wait" not in names:
            return False
    return True


def test_a_list_asked_for_by_several_at_once_is_fetched_once(tmp_path):
    c, calls = _client(tmp_path)
    got = _together(c, calls, lambda n: _Reply(json.dumps(ROWS).encode()))
    assert got == [ROWS] * 4 and len(calls) == 1
    assert c._flights == {}


def test_a_failed_fetch_is_every_waiting_ones_failure_and_the_next_asks_anew(tmp_path):
    c, calls = _client(tmp_path)
    got = _together(c, calls, lambda n: _down())
    assert len(calls) == 1 and all(isinstance(e, requests.ConnectionError) for e in got)
    c._net_down_until = 0.0
    c.session.get = lambda *a, **k: _Reply(json.dumps(ROWS).encode())
    assert c.vod_streams(None) == ROWS and c._flights == {}


def test_a_refresh_meanwhile_does_not_take_the_answer_from_before_it(tmp_path):
    c, calls = _client(tmp_path)

    def during():
        time.sleep(0.01)            # a clock that moved on
        c.clear_list_cache()
        t = threading.Thread(target=lambda: after.append(c.vod_streams(None)))
        after_threads.append(t)
        t.start()
    after, after_threads = [], []
    _together(c, calls, lambda n: _Reply(json.dumps(ROWS).encode()), n=1, during=during)
    after_threads[0].join(20)
    assert after == [ROWS] and len(calls) == 2


def test_the_windows_thread_and_a_list_within_a_list_never_wait(tmp_path, monkeypatch):
    c, _calls = _client(tmp_path)
    monkeypatch.setattr(client_mod._Flight, "__init__", _no_wait(client_mod._Flight.__init__))
    held, go = threading.Event(), threading.Event()

    def slow():
        held.set()
        assert go.wait(20)
        return [{"a": 1}]
    t = threading.Thread(target=c._cached_list, args=(("one",), slow))
    t.start()
    assert held.wait(20)
    try:
        assert c._cached_list(("one",), lambda: [{"b": 2}]) == [{"b": 2}]
        inner = []
        u = threading.Thread(target=lambda: inner.append(c._cached_list(
            ("two",), lambda: c._cached_list(("three",), lambda: c._cached_list(("two",), lambda: [{"c": 3}])))))
        u.start()
        u.join(20)
        assert inner == [[{"c": 3}]]
    finally:
        go.set()
        t.join(20)


def _no_wait(real):
    def init(self, started):
        real(self, started)
        self.done = _NeverWaited()
    return init


class _NeverWaited:
    def set(self):
        pass

    def wait(self, timeout=None):
        raise AssertionError("waited")
