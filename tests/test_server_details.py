"""What a shared title's page shows beside its plot: genre, director, cast,
rating, length and a wide picture, from the files beside it, else TMDB."""
from __future__ import annotations

import json

import pytest

from dopeiptv.core import local_art, offline, own_convert, privacy, workers
from dopeiptv.providers import metadata
from dopeiptv.services import server_art, server_library
from tests import test_server_library as lib

served = lib.served
shared = lib.shared

RECORD = {"id": 949, "overview": "Thieves.", "runtime": 171, "vote_average": 7.94,
          "genres": [{"name": "Crime"}, {"name": "<b>Drama</b>"}, 7],
          "poster_path": "/p.jpg", "backdrop_path": "/wide.jpg",
          "credits": {"cast": [{"name": f"Actor {i}"} for i in range(40)],
                      "crew": [{"name": "Michael Mann", "job": "Director"},
                               {"name": "Somebody", "job": "Producer"}]}}
NEW = ("genre", "director", "cast", "rating", "minutes", "backdrop")


class Reply:
    headers: dict = {}

    def __init__(self, body=b"", status=200):
        self.body, self.status_code = body, status

    def json(self):
        return json.loads(self.body)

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
def home(shared, monkeypatch, tmp_path):
    api, settings, media, _kids = shared
    settings.values.update(metadata_source="custom", tmdb_api_key="test-key")
    monkeypatch.setattr(workers, "default_image_cache_dir", lambda *a: tmp_path / "images")
    monkeypatch.setattr(own_convert, "available", lambda: False)
    calls = []

    def get(url, **kw):
        calls.append((url, kw))
        assert not kw["allow_redirects"]
        if url.startswith("https://image.tmdb.org/"):
            return Reply(lib.PNG)
        if "/search/" in url:
            return Reply(json.dumps({"results": [
                {"id": 949, "poster_path": "/p.jpg", "overview": "Thieves.",
                 "release_date": "1995-12-15"}]}).encode())
        return Reply(json.dumps(RECORD).encode())
    monkeypatch.setattr(metadata.requests, "get", get)
    token, _ = lib._pair(api, "watch", name="Phone")
    return api, settings, media, lib.Client(api, token), token, calls


def _film(c):
    return c.call("GET", "/api/v1/library/films")[2]["items"][0]


def _page(c, entry):
    kind = "series" if entry["kind"] == "series" else "items"
    return c.call("GET", f"/api/v1/library/{kind}/{entry['id']}")[2]


def _asked(calls):
    return [u.rsplit("/3/", 1)[-1] for u, _ in calls if "/3/" in u]


def test_what_the_nfo_leaves_out_is_tmdbs_and_asked_once(home):
    api, _, _, c, token, calls = home
    film = _film(c)
    assert not calls and not set(NEW) & set(film)
    page = _page(c, film)
    assert page["plot"] == "A crew of thieves."
    assert page["genre"] == "Crime, Drama" and page["director"] == "Michael Mann"
    assert page["cast"].split(", ") == [f"Actor {i}" for i in range(12)]
    assert page["rating"] == 7.9 and page["minutes"] == 171
    assert page["backdrop"] == f"/api/v1/library/items/{film['id']}/backdrop"
    assert _page(c, film) == page and _asked(calls) == ["search/movie", "movie/949"]
    assert calls[-1][1]["params"] == {"api_key": "test-key", "append_to_response": "credits"}
    status, headers, image = lib._get(api, token, page["backdrop"])
    assert status == 200 and image.startswith(b"\xff\xd8") and headers["Content-Type"] == "image/jpeg"
    assert calls[-1][0] == metadata.TmdbClient.BACKDROP_IMG_BASE + "/wide.jpg"
    for secret in ("tmdb.org", "test-key", "wide.jpg"):
        assert secret not in json.dumps(page)


def test_a_full_nfo_and_its_fanart_ask_nobody(home):
    api, _, media, c, token, calls = home
    path = api.library.snapshot().films[0].path
    beside = path.rsplit(".", 1)[0]
    with open(beside + ".nfo", "w") as f:
        f.write("<movie><title>Heat</title><plot>P.</plot><genre>Crime</genre><runtime>170</runtime>"
                "<director>M M</director><actor><name>Al P</name></actor><rating>8.1</rating></movie>")
    with open(beside + "-fanart.png", "wb") as f:
        f.write(lib.PNG)
    page = _page(c, _film(c))
    assert [page[k] for k in NEW[:5]] == ["Crime", "M M", "Al P", 8.1, 170]
    assert lib._get(api, token, page["backdrop"])[0] == 200
    assert not calls


def test_a_series_and_its_episodes(home):
    api, _, _, c, token, calls = home
    show = c.call("GET", "/api/v1/library/series?sort=name")[2]["items"][0]
    first = api.library.snapshot().series[show["id"]].episodes[0]
    first.nfo = first.path.rsplit(".", 1)[0] + ".nfo"
    with open(first.nfo, "w") as f:
        f.write("<episodedetails><title>Pilot</title><plot>Liz.</plot><runtime>22</runtime></episodedetails>")
    page = _page(c, show)
    assert page["cast"] and page["rating"] == 7.9
    assert page["backdrop"] == f"/api/v1/library/series/{show['id']}/backdrop"
    episodes = [e for s in page["seasons_list"] for e in s["episodes"]]
    assert (episodes[0]["plot"], episodes[0]["minutes"]) == ("Liz.", 22)
    assert all(e["plot"] is None and e["minutes"] is None for e in episodes[1:])
    before = len(calls)
    one = _page(c, episodes[0])
    assert one["backdrop"] == page["backdrop"] and one["minutes"] == 22 and one["cast"] is None
    assert len(calls) == before
    assert lib._get(api, token, f"/api/v1/library/items/{first.iid}/backdrop")[0] == 200


def test_kids_see_no_wide_picture_of_what_is_not_theirs(home):
    api, _, _, c, _, _calls = home
    page = _page(c, _film(c))
    kids, _ = lib._pair(api, "watch", kids=True)
    assert lib._get(api, kids, page["backdrop"])[0] == 404


@pytest.mark.parametrize("how", ["offline", "private", "off"])
def test_nobody_is_asked(home, monkeypatch, how):
    _, settings, _, c, _, calls = home
    if how == "offline":
        monkeypatch.setattr(offline, "on", lambda: True)
    elif how == "private":
        monkeypatch.setattr(privacy, "title_private", lambda name: name == "Heat")
    else:
        settings.values["metadata_source"] = "off"
    page = _page(c, _film(c))
    assert page["cast"] is None and page["backdrop"] is None and not calls


def test_a_video_of_ones_own_is_never_asked_about_but_says_how_long_it_is(home, monkeypatch):
    _, _, _, c, _, calls = home

    class Seen:
        seconds = 754.0
    asked = []
    monkeypatch.setattr(own_convert, "available", lambda: True)
    monkeypatch.setattr(own_convert, "look", lambda path, t: asked.append(path) or (Seen, []))
    video = c.call("GET", "/api/v1/library/videos")[2]["items"][0]
    page = _page(c, video)
    assert page["minutes"] == 13 and page["backdrop"] is None and not calls
    _page(c, video)
    assert len(asked) == 1


def test_a_silent_tmdb_leaves_the_page_whole(home, monkeypatch):
    _, _, _, c, _, _ = home

    def down(url, **kw):
        raise ConnectionError("no")
    monkeypatch.setattr(metadata.requests, "get", down)
    page = _page(c, _film(c))
    assert page["plot"] == "A crew of thieves." and page["cast"] is None


@pytest.mark.parametrize("data", [
    {}, {"credits": 3, "genres": {"a": 1}, "runtime": "x", "vote_average": "nan"},
    {"credits": {"cast": ["a", {"name": 5}], "crew": None}, "episode_run_time": []},
    {"backdrop_path": "/../x.jpg", "overview": 4, "runtime": -3, "vote_average": 1e400}])
def test_a_strange_record_says_nothing(data):
    assert server_art.about_of(data) == server_art.About()


def test_which_wide_picture_is_whose():
    names = local_art.Names(["Heat.mkv", "Heat-trailer.mkv", "fanart.jpg"])
    assert names.wide("Heat.mkv", (".mkv",)) == "fanart.jpg"
    two = local_art.Names(["Heat.mkv", "Ronin.mkv", "fanart.jpg", "ronin-Fanart.PNG"])
    assert two.wide("Heat.mkv", (".mkv",)) is None
    assert two.wide("Ronin.mkv", (".mkv",)) == "ronin-Fanart.PNG"
    assert local_art.Names(["tvshow.nfo", "backdrop.png"]).wide() == "backdrop.png"


def test_episodes_nfos_are_read_for_a_bounded_time(home, monkeypatch):
    _, _, _, c, _, _ = home
    monkeypatch.setattr(server_library, "EPISODE_NFO_S", -1.0)
    show = c.call("GET", "/api/v1/library/series?sort=name")[2]["items"][0]
    assert _page(c, show)["seasons_list"]


def test_what_changed_beside_a_film_shows_after_a_rescan(home, monkeypatch):
    """An NFO's words and a poster were kept as first read until the server
    was started again."""
    from PyQt6.QtCore import QBuffer
    from PyQt6.QtGui import QImage

    from dopeiptv.core import nfo
    api, _, media, c, token, _calls = home
    it = api.library.snapshot().films[0]

    def tell(plot):
        with open(it.nfo, "w") as f:
            f.write(f"<movie><title>Heat</title><plot>{plot}</plot></movie>")

    def read_again():
        before = api.library.snapshot().version
        lib._walked(api, lambda s: s.version != before)
    film = _film(c)
    assert _page(c, film)["plot"] == "A crew of thieves."
    old = lib._get(api, token, film["poster"])[2]
    tell("Other words.")
    image = QImage(32, 32, QImage.Format.Format_RGB32)
    image.fill(0x00FF00)
    buffer = QBuffer()
    buffer.open(QBuffer.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    with open(it.picture, "wb") as f:
        f.write(bytes(buffer.data()))
    read_again()
    assert _page(c, film)["plot"] == "Other words."
    assert lib._get(api, token, film["poster"])[2] != old
    # A share that does not answer for a moment: asked again.
    read_again()
    look = nfo.look
    monkeypatch.setattr(nfo, "look", lambda _p: (nfo.AWAY, None))
    assert _page(c, film)["plot"] != "Other words."
    monkeypatch.setattr(nfo, "look", look)
    assert _page(c, film)["plot"] == "Other words."
