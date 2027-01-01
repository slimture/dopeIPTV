"""TVmaze, asked about a shared series TMDB has nothing of (providers/tvmaze.py)."""
from __future__ import annotations

import json
import random

import pytest

from dopeiptv.core import nfo, offline, own_convert, privacy, sync, workers
from dopeiptv.providers import tvmaze
from dopeiptv.services import server_art
from tests import test_server_library as lib

served = lib.served
shared = lib.shared

PIC = "https://static.tvmaze.com/uploads/images/original_untouched/"
SHOW = {"id": 537, "name": "30 Rock", "genres": ["Comedy"], "averageRuntime": 30,
        "premiered": "2006-10-11", "rating": {"average": 8},
        "image": {"medium": PIC + "1/2.jpg", "original": PIC + "467/1167896.jpg"},
        "summary": "<p>A <b>show</b> in a show.</p>",
        "_embedded": {
            "cast": [{"person": {"name": "Tina Fey"}}, {"person": {"name": "Alec Baldwin"}}],
            "images": [{"type": "poster", "resolutions": {"original": {"url": PIC + "9/9.jpg"}}},
                       {"type": "background", "resolutions": {"original": {"url": PIC + "222/557050.jpg"}}}],
            "episodes": [{"season": s, "number": n, "runtime": 22, "summary": f"<p>S{s} E{n}.</p>"}
                         for s in range(1, 8) for n in range(1, 23)]}}


class Reply:
    def __init__(self, value=None, status=200, headers=None, body=None):
        self.body = json.dumps(value).encode() if body is None else body
        self.status_code, self.headers = status, headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise OSError(self.status_code)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def iter_content(self, size):
        yield self.body


@pytest.fixture
def net(monkeypatch):
    calls = []

    def get(url, **kw):
        calls.append((url, kw.get("params")))
        assert kw["allow_redirects"] is False and kw["timeout"]
        if url == tvmaze.BASE + "/search/shows":
            other = dict(SHOW, id=1, name="Rock 30 Times")
            return Reply([{"show": other}, {"show": SHOW}])
        if url == tvmaze.BASE + "/lookup/shows":
            return Reply(status=301, headers={"location": tvmaze.BASE + "/shows/537"})
        if url == tvmaze.BASE + "/shows/537":
            return Reply(SHOW)
        if url.startswith(PIC):
            return Reply(body=lib.PNG)
        raise AssertionError(url)
    monkeypatch.setattr(tvmaze.requests, "get", get)
    return calls


@pytest.fixture
def home(shared, net, monkeypatch, tmp_path):
    api, settings, media, _kids = shared
    settings.values.update(metadata_source="playlist", tmdb_api_key="", tvmaze_series="true")
    monkeypatch.setattr(workers, "default_image_cache_dir", lambda *a: tmp_path / "images")
    monkeypatch.setattr(own_convert, "available", lambda: False)
    token, _ = lib._pair(api, "watch", name="Phone")
    return api, settings, lib.Client(api, token), token, net


def _rock(c):
    return c.call("GET", "/api/v1/library/series?sort=name")[2]["items"][0]


def test_found_by_its_very_name_or_its_id(net):
    got = tvmaze.find("30 rock (2006)")
    assert (got.ident, got.cast, got.rating, got.minutes) == (537, "Tina Fey, Alec Baldwin", 8.0, 30)
    assert got.plot == "A show in a show." and got.link == "https://www.tvmaze.com/shows/537"
    assert got.poster == PIC + "467/1167896.jpg" and got.wide == PIC + "222/557050.jpg"
    assert got.episodes[2, 3].plot == "S2 E3."
    assert net[0][1] == {"q": "30 rock"}
    net.clear()
    assert tvmaze.find("Any", imdb="tt0496424").ident == 537
    assert net[0] == (tvmaze.BASE + "/lookup/shows", {"imdb": "tt0496424"})


def test_another_show_is_never_taken(net):
    assert not tvmaze.find("Thirty Rocks").ident
    assert not tvmaze.find("30 Rock", 1999).ident
    assert len(net) == 2


@pytest.mark.parametrize("where", ["https://evil.example/shows/537", "//evil/shows/1", "/shows/1/../2", ""])
def test_a_redirect_elsewhere_leads_nowhere(monkeypatch, where):
    asked = []

    def get(url, **kw):
        asked.append(url)
        return Reply(status=301, headers={"location": where}) if "lookup" in url else Reply([])
    monkeypatch.setattr(tvmaze.requests, "get", get)
    assert not tvmaze.find("X", tvdb=5).ident
    assert all(u.startswith(tvmaze.BASE + "/") for u in asked)


def test_a_private_title_stops_the_next_request(net):
    answers = iter([True, False])
    assert not tvmaze.find("30 Rock", go_on=lambda: next(answers)).ident
    assert len(net) == 1


@pytest.mark.parametrize("url", ["http://static.tvmaze.com/uploads/images/a/1/2.jpg",
                                 PIC + "1/2.svg", PIC + "../2.jpg", PIC + "1/2.jpg?x",
                                 "https://static.tvmaze.com.evil.example/uploads/images/a/1/2.jpg", None])
def test_only_tvmazes_pictures(url):
    assert not tvmaze.picture_ok(url)


def test_a_phone_sees_poster_details_episodes_and_the_credit(home):
    api, _, c, token, calls = home
    show = _rock(c)
    assert show["poster"] and not calls
    status, _h, image = lib._get(api, token, show["poster"])
    assert status == 200 and image.startswith(b"\xff\xd8")
    page = c.call("GET", f"/api/v1/library/series/{show['id']}")[2]
    assert page["plot"] == "A show in a show." and page["cast"] == "Tina Fey, Alec Baldwin"
    assert page["credit"] == {"name": "TVmaze", "url": "https://www.tvmaze.com/shows/537"}
    episodes = [e for s in page["seasons_list"] for e in s["episodes"]]
    assert all(e["plot"].startswith("S") and e["minutes"] == 22 for e in episodes)
    one = c.call("GET", "/api/v1/library/items/" + episodes[0]["id"])[2]
    assert one["plot"] == episodes[0]["plot"] and one["credit"] == page["credit"]
    assert lib._get(api, token, page["backdrop"])[0] == 200
    assert [u for u, _ in calls if u.startswith(tvmaze.BASE)] == [
        tvmaze.BASE + "/search/shows", tvmaze.BASE + "/shows/537"]
    assert calls[0][1] == {"q": "30 Rock"}
    assert "static.tvmaze" not in json.dumps(page)


@pytest.mark.parametrize("how", ["switch", "source", "offline", "private"])
def test_nobody_is_asked(home, monkeypatch, how):
    api, settings, c, token, calls = home
    if how == "switch":
        settings.values["tvmaze_series"] = "false"
    elif how == "source":
        settings.values["metadata_source"] = "off"
    elif how == "offline":
        monkeypatch.setattr(offline, "on", lambda: True)
    else:
        monkeypatch.setattr(privacy, "title_private", lambda name: name == "30 Rock")
    show = _rock(c)
    page = c.call("GET", f"/api/v1/library/series/{show['id']}")[2]
    assert page["plot"] is None and page["credit"] is None and not calls
    if show["poster"]:
        assert lib._get(api, token, show["poster"])[0] == 404
    film = c.call("GET", "/api/v1/library/films")[2]["items"][0]
    c.call("GET", "/api/v1/library/items/" + film["id"])
    assert not calls


def test_a_film_is_never_asked_about(home):
    _, _, c, _, calls = home
    film = c.call("GET", "/api/v1/library/films")[2]["items"][0]
    page = c.call("GET", "/api/v1/library/items/" + film["id"])[2]
    assert page["credit"] is None and not calls


def test_a_show_it_has_not_offers_no_poster_again(home, monkeypatch):
    api, _, c, token, _ = home
    monkeypatch.setattr(tvmaze.requests, "get", lambda url, **kw: Reply([]))
    assert lib._get(api, token, _rock(c)["poster"])[0] == 404
    assert _rock(c)["poster"] is None


def test_the_switch_syncs():
    assert tvmaze.K_ON in sync.SETTINGS_ALLOW


def test_fuzz_a_shows_record():
    def read(data: bytes) -> None:
        try:
            got = tvmaze.show_of(json.loads(data))
        except (ValueError, RecursionError):
            return
        assert got.poster == "" or tvmaze.picture_ok(got.poster)
        assert got.wide == "" or tvmaze.picture_ok(got.wide)
        assert len(got.plot) <= nfo.PLOT_MAX and len(got.cast) <= nfo.CAST_MAX * (nfo.NAME_MAX + 2)
        assert got.rating is None or 0 < got.rating <= 10
        assert all(type(s) is int and type(n) is int for s, n in got.episodes)
    rng = random.Random(7)
    odd = [None, -1, 1e400, "x" * 300, [], {}, True, [[1]], {"url": 5}, "\u202e<b>"]
    for _ in range(400):
        data = json.loads(json.dumps(SHOW))
        for _n in range(rng.randint(1, 4)):
            at = rng.choice([data, data["_embedded"], data["image"] if isinstance(data.get("image"), dict) else data])
            if isinstance(at, dict) and at:
                at[rng.choice(list(at))] = rng.choice(odd)
            if not isinstance(data.get("_embedded"), dict):
                break
        read(json.dumps(data).encode())


def test_what_tmdb_has_is_kept():
    art = server_art.Artwork()
    art._tmdb_about = lambda *a: server_art.About(plot="T", genre="G", minutes=5)   # type: ignore
    art.show = lambda *a: tvmaze.Show(5, "M", "N", "C", 7.0, 30)                     # type: ignore
    got = art.about(server_art.Source(tvmaze=True), "tv", "X", "", None, "p", True, True)
    assert (got.plot, got.genre, got.cast, got.minutes) == ("T", "G", "C", 5)
    assert got.credit == "https://www.tvmaze.com/shows/5"
