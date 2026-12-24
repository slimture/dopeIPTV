"""The Xtream output's films and series (services/server_xtream_vod.py,
docs/design/server-api.md 12.2): a player logged in lists what the API's
devices may list - never a hidden, locked or adult category, nor a title
hidden by hand; a kids login its kids rules -, reads a title's details,
sees its pictures from the server's own copy and plays it through a file
session: one counted connection, its byte ranges passed on, the next title
taking the one before's connection, a full account a 503. Numbers stay the
same while the lists do - an episode's packed, so it plays after a restart
with nothing kept - and no provider address or login reaches a player."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from urllib.parse import quote, urlsplit

import pytest

from dopeiptv.core import hdhr
from dopeiptv.core import server_devices as sd
from dopeiptv.core.dvr_pool import DvrPool
from dopeiptv.services import home_server as hs
from dopeiptv.services import server_api as sa
from dopeiptv.services import server_lineup as sl
from dopeiptv.services import server_sessions as ss
from dopeiptv.services import server_xtream_vod as xv
from tests.test_server_api import ADMIN, KIDS_ID, OPENER, PROFILES, SID, TOKEN, FakeSettings
from tests.test_server_sessions import PNG
from tests.test_server_vod import BODY, FakeClient, Files, Host


@pytest.fixture
def xt(tmp_path, monkeypatch):
    files = Files()
    threading.Thread(target=files.serve_forever, daemon=True).start()
    pool = DvrPool(tmp_path / "dvr", 60.0, 10 ** 9, min_free=0)
    host = Host(pool)
    client = FakeClient(f"http://127.0.0.1:{files.server_address[1]}")
    cfg = hs.Config(port=0, token=TOKEN, admin=ADMIN, device_id=hdhr.new_device_id(),
                    sources={"p1": [], "p2": []}, xtream=True)
    home = hs.HomeServer(host, cfg, bind="127.0.0.1", discovery_port=0,
                         make_client=lambda _pl: client,
                         guide_path=lambda pid: str(tmp_path / f"epg_{pid}.xml"))
    home.start()
    settings = FakeSettings()
    settings.values["profiles_list"] = json.dumps(PROFILES)
    api = sa.ApiServer(home, sd.DeviceStore(settings), SID, str(tmp_path / "server-tls"),
                       port=0, bind="127.0.0.1", rounds=1000)
    api.logo_folder = str(tmp_path / "logos")
    api.poster_folder = str(tmp_path / "posters")
    api.start()
    home.api = api
    fetched: list[str] = []

    def fetch(pl, url, clock=None, most=sl.LOGO_MAX, **_k):
        fetched.append(url)
        return PNG
    monkeypatch.setattr(sl, "fetch", fetch)
    yield home, api, host, client, files, fetched
    files.hold.set()
    api.stop()
    home.stop()
    pool.close_all(wait=2.0)
    files.shutdown()
    files.server_close()


def _get(home, path, headers=None, method="GET", n=None):
    req = urllib.request.Request(f"http://127.0.0.1:{home.port}{path}", headers=headers or {},
                                 method=method)
    try:
        r = OPENER.open(req, timeout=10)
        data = r.read(n) if n is not None else r.read()
        return r.status, dict(r.headers), data
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def _login(api, kids=False, name="Living room TiviMate"):
    made = api.new_credential("xtream", name, kids, KIDS_ID if kids else "", by="a test")
    return made["username"], made["password"]


def _api(home, login, **params):
    q = "&".join([f"username={quote(login[0])}", f"password={quote(login[1])}",
                  *(f"{k}={quote(str(v))}" for k, v in params.items())])
    status, _h, body = _get(home, f"/player_api.php?{q}")
    assert status == 200, body
    return json.loads(body)


# -- the numbers -------------------------------------------------------------------------

def test_an_episode_s_number_packs_its_series_season_and_place():
    for series, season, place in ((1, 0, 0), (xv.SERIES_MAX, xv.SEASON_NONE, xv.PLACE_MAX),
                                  (4711, 3, 17)):
        n = xv.pack(series, season, place)
        assert xv.EPISODE_MARK <= n <= 2 ** 31 - 1
        assert xv.unpack(n) == (series, season, place)
    assert xv.unpack(5) is None and xv.unpack(xv.EPISODE_MARK) is None, "no series 0"
    assert xv.season_slot(None) == xv.SEASON_NONE and xv.season_slot(0) == 0
    assert xv.season_slot(xv.SEASON_TOP) == xv.SEASON_TOP and xv.season_slot(31) is None
    got = xv.numbered_in([f"k{i}" for i in range(50)], 40)
    assert len(got) == 40 and set(got.values()) == set(range(1, 41)), "past the most: none"
    assert xv.numbered_in(["a", "b"], 10) == xv.numbered_in(["b", "a", "a"], 10)


def test_episodes_outside_the_shape_are_kept_in_memory_alone():
    loose = xv.Loose()
    n = loose.number(("p1", "10", "999"))
    assert 1 <= n < xv.EPISODE_MARK and loose.number(("p1", "10", "999")) == n
    assert loose.get(n) == ("p1", "10", "999")
    for i in range(xv.LOOSE_MAX + 5):
        loose.number(("p1", "s", str(i)))
    assert loose.get(n) is None and len(loose._by_n) == xv.LOOSE_MAX, "the newest kept"


# -- what a player lists -----------------------------------------------------------------

def test_films_are_listed_as_the_api_lists_them(xt):
    home, api, _host, _client, _files, _f = xt
    login = _login(api)
    cats = _api(home, login, action="get_vod_categories")
    assert [c["category_name"] for c in cats] == ["Drama", "Uncategorized"], \
        "no hidden or adult category; Uncategorized a category of its own"
    films = _api(home, login, action="get_vod_streams")
    names = [f["name"] for f in films]
    assert names == ["Dune (2021)", "Amélie", "Loose", "Held"], \
        "none hidden by hand, none of an id a provider could not name"
    ids = [f["stream_id"] for f in films]
    assert len(set(ids)) == len(ids) and all(1 <= i <= 2 ** 31 - 1 for i in ids)
    dune = films[0]
    assert dune["stream_type"] == "movie" and dune["container_extension"] == "mkv"
    assert dune["rating"] == "7.9" and dune["year"] == "2021" and dune["added"] == "1767225600"
    user, password = sd.login_form(*login) or ("", "")
    assert dune["stream_icon"].endswith(f"/images/{user}/{password}/f/{dune['stream_id']}.jpg"), \
        "the picture's address carries the login as the server keeps it"
    assert _get(home, f"/images/{login[0]}/{login[1]}/f/{dune['stream_id']}.jpg")[0] == 200, \
        "and as it was shown, with its dash"
    assert _get(home, urlsplit(dune["stream_icon"]).path)[0] == 200
    assert films[2]["stream_icon"] == "", "no picture named: none"
    assert _api(home, login, action="get_vod_streams") == films, "the same numbers again"
    drama = cats[0]["category_id"]
    assert [f["name"] for f in _api(home, login, action="get_vod_streams",
                                    category_id=drama)] == ["Dune (2021)", "Amélie", "Held"]
    everything = json.dumps([cats, films])
    for leak in ("img.example", "127.0.0.1:%d" % _files_port(xt), "secret1234", "x.invalid"):
        assert leak not in everything, leak


def _files_port(xt):
    return xt[4].server_address[1]


def test_a_film_s_details_and_its_series_episodes(xt):
    home, api, _host, _client, _files, _f = xt
    login = _login(api)
    dune = _api(home, login, action="get_vod_streams")[0]
    info = _api(home, login, action="get_vod_info", vod_id=dune["stream_id"])
    assert info["info"]["plot"] == "Sand & spice", "plain text, no tags"
    assert info["info"]["genre"] == "Sci-fi" and info["info"]["duration_secs"] == 9300 // 60 * 60
    assert "\x00" not in info["info"]["cast"]
    assert info["info"]["backdrop_path"][0].endswith(f"/fb/{dune['stream_id']}.jpg")
    assert info["movie_data"]["stream_id"] == dune["stream_id"]
    assert info["movie_data"]["container_extension"] == "mkv"
    assert _api(home, login, action="get_vod_info", vod_id=4) == {}, "never one it may not see"
    assert _api(home, login, action="get_vod_info", vod_id="nope") == {}

    cats = _api(home, login, action="get_series_categories")
    assert [c["category_name"] for c in cats] == ["Shows"]
    show = _api(home, login, action="get_series")[0]
    assert show["name"] == "Show" and 1 <= show["series_id"] <= xv.SERIES_MAX
    assert show["cover"].endswith(f"/s/{show['series_id']}.jpg")
    got = _api(home, login, action="get_series_info", series_id=show["series_id"])
    assert [s["season_number"] for s in got["seasons"]] == [1, 0], "Specials last"
    eps = got["episodes"]["1"]
    assert [e["title"] for e in eps] == ["Pilot", "Second"]
    pilot = eps[0]
    assert xv.unpack(int(pilot["id"])) == (show["series_id"], 1, 0)
    assert pilot["container_extension"] == "mp4" and pilot["info"]["duration_secs"] == 2700
    assert pilot["info"]["movie_image"].endswith(f"/e/{pilot['id']}.jpg")
    assert eps[1]["info"]["movie_image"] == ""
    assert xv.unpack(int(got["episodes"]["0"][0]["id"])) == (show["series_id"], 0, 0)
    assert "img.example" not in json.dumps(got)


def test_a_kids_login_gets_the_kids_rules(xt):
    home, api, _host, _client, _files, _f = xt
    login = _login(api, kids=True, name="Lisa's tablet")
    names = {f["name"] for f in _api(home, login, action="get_vod_streams")}
    assert "Loose" not in names, "none of no category for a kids device"
    grown = _login(api)
    loose = next(f for f in _api(home, grown, action="get_vod_streams") if f["name"] == "Loose")
    assert _api(home, login, action="get_vod_info", vod_id=loose["stream_id"]) == {}
    assert _get(home, f"/movie/{login[0]}/{login[1]}/{loose['stream_id']}.mp4")[0] == 404


# -- playing -----------------------------------------------------------------------------

def test_a_film_plays_through_one_counted_connection_with_its_ranges(xt):
    home, api, _host, _client, files, _f = xt
    login = _login(api)
    dune = _api(home, login, action="get_vod_streams")[0]
    path = f"/movie/{login[0]}/{login[1]}/{dune['stream_id']}.mkv"
    status, headers, data = _get(home, path)
    assert status == 200 and data == BODY and headers["Content-Type"] == "video/mp4"
    status, headers, data = _get(home, path, headers={"Range": "bytes=1000-"})
    assert status == 206 and data == BODY[1000:]
    assert headers["Content-Range"] == f"bytes 1000-{len(BODY) - 1}/{len(BODY)}"
    assert files.ranges[-1] == "bytes=1000-"
    assert files.opened[-1].endswith("/movie/1.mkv")
    sessions = ss.sessions_of(api).all()
    assert len([s for s in sessions if s.file is not None]) == 1, "the same session for a seek"
    status, headers, data = _get(home, path, method="HEAD")
    assert status == 200 and data == b"" and len(files.opened) == 2, "HEAD asks nothing"


def test_the_next_title_takes_the_connection_and_a_full_account_is_503(xt):
    home, api, host, _client, _files, _f = xt
    login = _login(api)
    films = _api(home, login, action="get_vod_streams")
    show = _api(home, login, action="get_series")[0]
    pilot = _api(home, login, action="get_series_info",
                 series_id=show["series_id"])["episodes"]["1"][0]
    assert _get(home, f"/movie/{login[0]}/{login[1]}/{films[0]['stream_id']}.mkv")[0] == 200
    status, _h, data = _get(home, f"/series/{login[0]}/{login[1]}/{pilot['id']}.mp4")
    assert status == 200 and data == BODY
    live = [s for s in ss.sessions_of(api).all() if s.file is not None and not s.ended]
    assert len(live) == 1 and live[0].file.kind == "episode", "one connection, not two"
    for s in live:
        ss.sessions_of(api).end(s, "a test", at_once=True)
    host.app = 1                          # the account's one connection is the app's own
    status, headers, _d = _get(home, f"/movie/{login[0]}/{login[1]}/{films[1]['stream_id']}.mp4")
    assert status == 503 and headers.get("Retry-After")


def test_a_packed_episode_plays_with_nothing_kept(xt):
    """A player that kept an episode's address plays it though the server
    never listed that series this run: its number says where it is."""
    home, api, _host, _client, files, _f = xt
    login = _login(api)
    show = _api(home, login, action="get_series")[0]
    n = xv.pack(show["series_id"], 1, 1)
    home._xtream = None                   # a server started again: nothing in memory
    status, _h, data = _get(home, f"/series/{login[0]}/{login[1]}/{n}.mp4")
    assert status == 200 and data == BODY and files.opened[-1].endswith("/series/101.mp4")
    assert _get(home, f"/series/{login[0]}/{login[1]}/{xv.pack(show['series_id'], 1, 9)}.mp4"
                )[0] == 404
    assert _get(home, f"/series/{login[0]}/{login[1]}/12345.mp4")[0] == 404
    assert _get(home, f"/series/{login[0]}/{login[1]}/1.mp4/x")[0] == 404


def test_a_wrong_login_plays_nothing_and_is_counted(xt):
    home, api, _host, _client, files, _f = xt
    login = _login(api)
    dune = _api(home, login, action="get_vod_streams")[0]
    before = len(files.opened)
    assert _get(home, f"/movie/{login[0]}/{'2' * 20}/{dune['stream_id']}.mkv")[0] == 401
    assert _get(home, f"/images/{login[0]}/{'2' * 20}/f/{dune['stream_id']}.jpg")[0] == 401
    assert len(files.opened) == before
    home.config.xtream = False
    assert _get(home, f"/movie/{login[0]}/{login[1]}/{dune['stream_id']}.mkv")[0] == 404


# -- the pictures ------------------------------------------------------------------------

def test_pictures_come_from_the_server_s_own_copy(xt):
    home, api, _host, _client, _files, fetched = xt
    login = _login(api)
    films = _api(home, login, action="get_vod_streams")
    dune, amelie = films[0], films[1]
    status, headers, data = _get(home, dune["stream_icon"].split(str(home.port), 1)[1])
    assert status == 200 and headers["Content-Type"] == "image/jpeg" and data
    assert fetched == ["http://img.example/dune.jpg"]
    tag = headers["ETag"]
    assert _get(home, f"/images/{login[0]}/{login[1]}/f/{dune['stream_id']}.jpg",
                headers={"If-None-Match": tag})[0] == 304
    assert _get(home, f"/images/{login[0]}/{login[1]}/f/{amelie['stream_id']}.jpg")[0] == 404, \
        "a picture whose address holds a login is never fetched"
    assert len(fetched) == 1
    show = _api(home, login, action="get_series")[0]
    pilot = _api(home, login, action="get_series_info",
                 series_id=show["series_id"])["episodes"]["1"][0]
    assert _get(home, f"/images/{login[0]}/{login[1]}/e/{pilot['id']}.jpg")[0] == 200
    assert fetched[-1] == "http://img.example/e1.jpg"
    assert _get(home, f"/images/{login[0]}/{login[1]}/x/1.jpg")[0] == 404


def test_a_film_s_and_a_picture_s_address_take_the_short_login():
    assert xv.read_play("/movie/living-room-tv/K7MP-4RXT/12.mkv") == (
        "movie", "living-room-tv", "K7MP-4RXT", 12)
    assert xv.read_image("/images/living-room-tv/K7MP-4RXT/sb/12.jpg") == (
        "living-room-tv", "K7MP-4RXT", "sb", 12)
    assert xv.read_play("/movie/living room/K7MP-4RXT/12.mkv") is None
