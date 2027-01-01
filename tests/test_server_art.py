"""The posters an Apple client reads over the real paired library API."""
from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from dopeiptv.core import offline, privacy, workers
from dopeiptv.providers import metadata
from dopeiptv.services import server_art
from tests import test_server_library as lib

served = lib.served
shared = lib.shared


class Reply:
    status_code = 200
    headers: dict = {}

    def __init__(self, value=None):
        self.value = value

    def json(self):
        return self.value

    def raise_for_status(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def iter_content(self, size):
        yield lib.PNG


@pytest.fixture
def home(shared, monkeypatch, tmp_path):
    api, settings, media, _kids = shared
    settings.values.update(metadata_source="custom", tmdb_api_key="test-key")
    monkeypatch.setattr(workers, "default_image_cache_dir", lambda *a: tmp_path / "images")
    calls = []

    def get(url, **kwargs):
        calls.append((url, kwargs))
        if url.startswith(metadata.TmdbClient.IMG_BASE):
            return Reply()
        hit = {"poster_path": "/picture.jpg", "overview": "<b>A plot.</b>",
               "release_date": "1999-03-31"}
        return Reply({"results": [hit]} if "/search/" in url else hit)

    monkeypatch.setattr(metadata.requests, "get", get)
    token, _ = lib._pair(api, "watch", name="Phone")
    return api, settings, media, lib.Client(api, token), token, calls


def _rock(client):
    return client.call("GET", "/api/v1/library/series?sort=name")[2]["items"][0]


def test_shared_show_and_episodes_use_one_picture_and_never_tell_a_key(home):
    api, settings, _, c, token, calls = home
    show = _rock(c)
    assert show["poster"] == f"/api/v1/library/series/{show['id']}/poster"
    assert not calls
    kids, _ = lib._pair(api, "watch", kids=True)
    assert lib._get(api, kids, show["poster"])[0] == 404
    assert not calls
    status, headers, image = lib._get(api, token, show["poster"])
    assert status == 200 and image.startswith(b"\xff\xd8") and headers["Content-Type"] == "image/jpeg"
    whole = c.call("GET", f"/api/v1/library/series/{show['id']}")[2]
    assert whole["plot"] == "A plot."
    episodes = whole["seasons_list"][0]["episodes"]
    assert all(e["poster"] == show["poster"] for e in episodes)
    episode = c.call("GET", "/api/v1/library/items/" + episodes[0]["id"])[2]
    assert episode["poster"] == show["poster"] and episode["plot"] is None
    assert lib._get(api, token, episode["poster"])[2] == image
    assert lib._get(api, token, "/api/v1/library/items/" + episode["id"] + "/poster")[2] == image
    assert lib._get(api, kids, show["poster"])[0] == 404
    assert len(calls) == 2 and calls[0][0].endswith("/search/tv")
    assert calls[0][1]["params"] == {"api_key": "test-key", "query": "30 Rock",
                                     "include_adult": "false"}
    assert calls[1][0] == metadata.TmdbClient.IMG_BASE + "/picture.jpg"
    assert all(not kw["allow_redirects"] for _, kw in calls)
    for secret in ("tmdb.org", "test-key", "picture.jpg"):
        assert secret not in json.dumps([show, whole, episode, headers])
    settings.values["metadata_source"] = "off"
    assert _rock(c)["poster"] is None
    assert lib._get(api, token, show["poster"])[0] == 404
    assert len(calls) == 2


def test_local_episode_on_the_host_uses_only_the_shared_library_id(home):
    from dopeiptv.core import server_link as sl
    api, _, _, c, _, calls = home
    show = _rock(c)
    item = api.library.snapshot().series[show["id"]].episodes[0]
    api.home.host.host_now = lambda: {"window": True, "playing": {
        "kind": "episode", "library": item.iid, "position": 23, "private": False}}
    got = c.call("GET", "/api/v1/host?activity=1")[2]
    assert item.path not in json.dumps(got) and not calls
    row = sl._host_item(got)
    assert row.media == "episode" and row.stream == item.iid and row.fmt == "mkv"
    assert row.name == show["name"] and row.position == 23 and row.joinable
    assert sl._host_channel(got) is None


def test_local_poster_and_plot_win_and_home_videos_never_leave(home):
    api, _, _media, c, token, calls = home
    film = c.call("GET", "/api/v1/library/films")[2]["items"][0]
    assert lib._get(api, token, film["poster"])[0] == 200
    assert c.call("GET", "/api/v1/library/items/" + film["id"])[2]["plot"] == "A crew of thieves."
    for video in c.call("GET", "/api/v1/library/videos")[2]["items"]:
        assert not video["poster"]
        path = "/api/v1/library/items/" + video["id"]
        assert lib._get(api, token, path + "/poster")[0] == 404
        assert c.call("GET", path)[2]["plot"] is None
    # The film's NFO names no cast: its title alone is asked about.
    assert [kw["params"]["query"] for _, kw in calls] == ["Heat"]


def test_movie_id_and_strict_year_search_and_concurrent_reads(home, monkeypatch):
    api, _, media, c, token, calls = home
    (media / "The.Matrix.1999.mkv").touch()
    (media / "The.Matrix.1999.nfo").write_text("<movie><tmdbid>603</tmdbid></movie>")
    (media / "Magnolia.1999.mkv").touch()
    (media / "Another.2008.mkv").touch()
    lib._walked(api, lambda snap: len(snap.films) == 4)
    films = {f["name"]: f for f in c.call("GET", "/api/v1/library/films")[2]["items"]}
    assert not calls
    path = films["The Matrix"]["poster"]
    gate, entered = threading.Event(), threading.Event()
    real = metadata.requests.get

    def wait(url, **kwargs):
        if url.endswith("/movie/603"):
            entered.set()
            gate.wait(5)
        return real(url, **kwargs)

    monkeypatch.setattr(metadata.requests, "get", wait)
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(lib._get, api, token, path) for _ in range(3)]
        try:
            assert entered.wait(4)
            assert c.call("GET", "/api/v1/library/films")[0] == 200
            assert c.call("GET", "/api/v1/info")[0] == 200
        finally:
            gate.set()
        assert all(f.result()[0] == 200 for f in futures)
    assert len(calls) == 2 and calls[0][0].endswith("/movie/603")
    assert calls[0][1]["params"] == {"api_key": "test-key"}
    assert lib._get(api, token, films["Magnolia"]["poster"])[0] == 200
    assert calls[-1][0].endswith("/search/movie")
    assert calls[-1][1]["params"]["query"] == "Magnolia" and calls[-1][1]["params"]["year"] == 1999
    assert lib._get(api, token, films["Another"]["poster"])[0] == 404


def test_desktop_cache_offline_without_an_api_key(home, monkeypatch):
    api, settings, _, c, token, calls = home
    url = metadata.TmdbClient.IMG_BASE + "/cached.jpg"
    settings.values.update(tmdb_api_key="", local_tmdb_posters_v3=json.dumps({"tv:30 Rock|": url}))
    path = workers.image_cache_path(workers.default_image_cache_dir(), url)
    path.parent.mkdir(parents=True)
    path.write_bytes(lib.PNG)
    monkeypatch.setattr(offline, "on", lambda: True)
    poster = _rock(c)["poster"]
    assert lib._get(api, token, poster)[2].startswith(b"\xff\xd8")
    assert not calls


def test_private_or_offline_never_asks_tmdb(home, monkeypatch):
    api, _, _, c, token, calls = home
    path = _rock(c)["poster"]
    with monkeypatch.context() as patch:
        patch.setattr(privacy, "title_private", lambda name: name == "30 Rock")
        assert lib._get(api, token, path)[0] == 404
    with monkeypatch.context() as patch:
        patch.setattr(offline, "on", lambda: True)
        assert lib._get(api, token, path)[0] == 404
    assert not calls
    assert lib._get(api, token, path)[0] == 200


@pytest.mark.parametrize("suffix", ["/../x.jpg", "/x.jpg?secret", "/x#y.jpg", "//evil/x.jpg",
                                    "%2fabc.jpg", "/x.svg", "/a\\b.jpg", "/x.jpg\n"])
def test_only_tmdb_pictures(suffix):
    assert not server_art._poster(metadata.TmdbClient.IMG_BASE + suffix)
    assert not server_art._poster("https://example.com/image.jpg")


def _known(settings, **more):
    url = metadata.TmdbClient.IMG_BASE + "/cached.jpg"
    settings.values.update(local_tmdb_posters_v3=json.dumps({"tv:30 Rock|": url}), **more)
    return url


def test_a_picture_whose_address_is_known_needs_no_key(home):
    api, settings, _, c, token, calls = home
    url = _known(settings, tmdb_api_key="")
    assert lib._get(api, token, _rock(c)["poster"])[0] == 200
    assert [u for u, _ in calls] == [url]


def test_a_title_none_was_found_for_names_no_poster(home):
    import time
    api, settings, _, c, _, calls = home
    settings.values["local_tmdb_posters_v3"] = json.dumps({"tv:30 Rock|": int(time.time() // 86400)})
    assert _rock(c)["poster"] is None and not calls


def test_a_host_that_does_not_answer_is_asked_again_and_never_said_to_lack_it(home, monkeypatch):
    api, settings, _, c, token, _ = home
    _known(settings)
    path, real = _rock(c)["poster"], metadata.requests.get

    def down(url, **kw):
        raise ConnectionError("no answer")
    with monkeypatch.context() as patch:
        patch.setattr(metadata.requests, "get", down)
        status, headers, _b = lib._get(api, token, path)
        assert status == 503 and headers["Retry-After"] == "10"
    assert metadata.requests.get is real
    assert lib._get(api, token, path)[0] == 200


def test_a_host_that_stays_silent_is_given_up_for_a_while(home, monkeypatch):
    api, settings, _, c, token, _ = home
    _known(settings)
    path = _rock(c)["poster"]

    def down(url, **kw):
        raise ConnectionError("no answer")
    monkeypatch.setattr(metadata.requests, "get", down)
    assert [lib._get(api, token, path)[0] for _ in range(3)] == [503, 503, 404]


def test_a_picture_beside_a_film_comes_back_with_its_folder(home):
    api, _, media, c, token, calls = home
    film = c.call("GET", "/api/v1/library/films")[2]["items"][0]
    away = media.with_name("asleep")
    media.rename(away)
    try:
        assert lib._get(api, token, film["poster"])[0] == 503
    finally:
        away.rename(media)
    assert lib._get(api, token, film["poster"])[0] == 200
