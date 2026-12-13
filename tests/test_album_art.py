"""Artwork uses tags alone and hands the client no third-party address."""
import json
import threading
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor

import pytest

from dopeiptv.providers import album_art

URL = "https://is1-ssl.mzstatic.com/image/thumb/Music211/a1/ab/cd/cover.jpg/100x100bb.jpg"
TAGS = {"albumartist": "Artist", "artist": "Guest", "album": "Record"}


@pytest.fixture(autouse=True)
def clear(monkeypatch):
    monkeypatch.setattr(album_art, "_cache", OrderedDict())
    monkeypatch.setattr(album_art, "_asked", deque())


def test_search_uses_tags_and_only_an_exact_album_on_the_image_host(monkeypatch):
    class Response:
        status_code = 200
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def iter_content(self, size):
            row = {"artistName": "ARTIST", "collectionName": "record", "artworkUrl100": URL}
            yield json.dumps({"results": [dict(row, collectionName="Other"),
                                          dict(row, artworkUrl100="https://example.org/a.jpg"),
                                          dict(row, artworkUrl100=URL.replace(".com", ".com.example")),
                                          row]}).encode()

    calls = []

    def get(url, **kw):
        calls.append((url, kw))
        return Response()

    monkeypatch.setattr(album_art.requests, "get", get)
    for path in ("/private/one.flac", "/private/two.flac"):
        assert album_art.lookup(path, TAGS) == URL.replace("100x100", "600x600")
    assert len(calls) == 1
    address, params = calls[0]
    assert address == "https://itunes.apple.com/search"
    assert params["params"] == {"term": "Artist Record", "limit": 5, "entity": "album"}
    assert not params["allow_redirects"] and params["stream"]


def test_private_incomplete_offline_and_pathlike_tags_never_call_apple(monkeypatch):
    asked = []
    monkeypatch.setattr(album_art, "_search", lambda *args: asked.append(args))
    for tags in ({}, {"artist": "A"}, {"album": "B"}, dict(TAGS, album="/private/record"),
                 dict(TAGS, album="https://example.org"), dict(TAGS, album="x" * 2048)):
        assert not album_art.lookup("song", tags)
    monkeypatch.setattr(album_art.privacy, "playing_private", lambda: True)
    assert not album_art.lookup("song", TAGS)
    monkeypatch.setattr(album_art.privacy, "playing_private", lambda: False)
    monkeypatch.setattr(album_art.offline, "on", lambda: True)
    assert not album_art.lookup("song", TAGS)
    assert not asked


def test_parallel_requests_share_the_same_search_and_throttle_a_large_library(monkeypatch):
    asked = []
    gate = threading.Event()

    def search(*args):
        asked.append(args)
        gate.wait(2)
        return URL

    monkeypatch.setattr(album_art, "_search", search)
    with ThreadPoolExecutor(max_workers=8) as pool:
        tasks = [pool.submit(album_art.lookup, str(i), TAGS) for i in range(8)]
        gate.set()
        assert all(t.result() == URL for t in tasks)
    assert len(asked) == 1
    for i in range(50):
        album_art.lookup("song", dict(TAGS, album=str(i)))
    assert len(asked) == 20


def test_desktop_music_searches_by_album_only_after_local_art_misses(monkeypatch):
    pytest.importorskip("PyQt6")
    from types import SimpleNamespace

    from dopeiptv.core import audiotags
    from dopeiptv.ui import mw_music

    view = mw_music._MusicMixin()
    view._mu_init()
    view.pool = None
    view._embedded_cover = lambda path: ""
    view.settings = SimpleNamespace(value=lambda key, default: "true")
    monkeypatch.setattr(mw_music, "run_async", lambda pool, job, done, failed: done(job()))
    first = SimpleNamespace(key="a", tracks=[SimpleNamespace(path="one.flac")], cover="")
    other = SimpleNamespace(key="b", tracks=[SimpleNamespace(path="two.flac")], cover="")
    asked = []
    monkeypatch.setattr(audiotags, "probe", lambda path: SimpleNamespace(tags=TAGS))
    monkeypatch.setattr(album_art, "lookup", lambda path, tags: asked.append((path, tags)) or URL)
    view._mu_ask_inner(first)
    assert view._mu_cover(first) == URL
    assert not view._mu_cover(other)
    view._embedded_cover = lambda path: "embedded.jpg"
    view._mu_ask_inner(other)
    assert view._mu_cover(other) == "embedded.jpg"
    view.settings = SimpleNamespace(value=lambda key, default: "false")
    assert not view._mu_cover(first)
    assert view._mu_cover(other) == "embedded.jpg"
    assert asked == [("one.flac", TAGS)]
