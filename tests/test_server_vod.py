"""Films and series through the home server's API (services/server_vod.py,
services/server_sessions.py's file sessions; docs/design/server-api.md
section 9.5): what a device may list - as the source's lists show it, a
kids device by its own rules -, a title's details and pictures from the
server's own copy, and a film or an episode played through a session on
one counted connection: its byte ranges passed on, one read from the
provider at a time, a full account said as for a channel, the next episode
taking the one before's connection."""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from dopeiptv.core import hdhr
from dopeiptv.core import server_devices as sd
from dopeiptv.core.dvr_pool import DvrPool
from dopeiptv.core.restream import Busy
from dopeiptv.services import home_server as hs
from dopeiptv.services import server_api as sa
from dopeiptv.services import server_lineup as sl
from dopeiptv.services import server_sessions as ss
from dopeiptv.services import server_vod as sv
from tests.test_server_api import ADMIN, PROFILES, SID, TOKEN, Client, FakeSettings, _Conn, _pair
from tests.test_server_sessions import PNG

BODY = bytes(range(256)) * 4096          # a film of 1 MiB


class Files(ThreadingHTTPServer):
    """A provider's films: Range taken, how many reads are open at once
    kept, a read held while *hold* is clear for the paths that ask it."""

    daemon_threads = True

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.opened: list[str] = []
        self.ranges: list[str | None] = []
        self.agents: list[str | None] = []
        self.now = 0
        self.most = 0
        self.hold = threading.Event()
        self.hold.set()
        super().__init__(("127.0.0.1", 0), _Handler)


class _Handler(BaseHTTPRequestHandler):
    server: Files

    def log_message(self, *a) -> None:
        pass

    def do_GET(self) -> None:
        srv = self.server
        with srv.lock:
            srv.opened.append(self.path)
            srv.ranges.append(self.headers.get("Range"))
            srv.agents.append(self.headers.get("User-Agent"))
            srv.now += 1
            srv.most = max(srv.most, srv.now)
        try:
            body, code = BODY, 200
            rng = self.headers.get("Range")
            if rng:
                start = int(rng.split("=")[1].split("-")[0])
                body, code = BODY[start:], 206
            self.send_response(code)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(body)))
            if code == 206:
                self.send_header("Content-Range",
                                 f"bytes {len(BODY) - len(body)}-{len(BODY) - 1}/{len(BODY)}")
            self.end_headers()
            for i in range(0, len(body), 65536):
                if "/held/" in self.path:
                    srv.hold.wait(10)
                self.wfile.write(body[i:i + 65536])
                self.wfile.flush()
                if "/held/" in self.path:
                    time.sleep(0.05)
        except OSError:
            pass
        finally:
            with srv.lock:
                srv.now -= 1


class FakeClient:
    max_connections = 1

    def __init__(self, base: str) -> None:
        self.base = base
        self.info_asked = 0

    def live_categories(self):
        return [{"category_id": "1", "category_name": "News"}]

    def live_streams(self, _cat=None):
        return [{"stream_id": 1, "name": "One", "category_id": "1", "num": 1}]

    def live_url(self, sid, fmt="ts"):
        return f"{self.base}/live/{sid}.ts"

    def vod_categories(self):
        return [{"category_id": "7", "category_name": "Drama"},
                {"category_id": "8", "category_name": "XXX Adult"},
                {"category_id": "9", "category_name": "Hidden"}]

    def vod_streams(self, _cat=None):
        return [{"stream_id": 1, "name": "Dune (2021)", "category_id": "7", "added": "1767225600",
                 "rating": "7.9", "container_extension": "mkv",
                 "stream_icon": "http://img.example/dune.jpg"},
                {"stream_id": 2, "name": "Amélie", "category_id": "7", "added": "1767300000",
                 "stream_icon": "http://img.example/a.jpg?username=me&password=secret1234"},
                {"stream_id": 3, "name": "Night", "category_id": "8"},
                {"stream_id": 4, "name": "Secret", "category_id": "9"},
                {"stream_id": 5, "name": "By hand", "category_id": "7"},
                {"stream_id": 6, "name": "Loose", "category_id": None},
                {"stream_id": "a/b", "name": "No id", "category_id": "7"},
                {"stream_id": 12, "name": "Held", "category_id": "7"}]

    def series_categories(self):
        return [{"category_id": "20", "category_name": "Shows"}]

    def series_list(self, _cat=None):
        return [{"series_id": 10, "name": "Show", "category_id": "20",
                 "cover": "http://img.example/show.jpg", "last_modified": "1767000000"}]

    def vod_info(self, vid):
        self.info_asked += 1
        return {"info": {"plot": "<b>Sand</b> &amp; spice", "genre": "Sci-fi",
                         "director": "D. V.", "cast": "T. C.\x00, Z. Z.", "duration_secs": 9300,
                         "backdrop_path": ["http://img.example/back.jpg"]},
                "movie_data": {"container_extension": "mkv"}}

    def series_info(self, sid):
        self.info_asked += 1
        return {"info": {"plot": "A show", "backdrop_path": ["http://img.example/sback.jpg"]},
                "episodes": {"1": [{"id": "100", "episode_num": 1, "title": "Show - S01E01 - Pilot",
                                    "container_extension": "mp4",
                                    "info": {"duration_secs": 2700,
                                             "movie_image": "http://img.example/e1.jpg"}},
                                   {"id": "101", "episode_num": 2, "title": "Second",
                                    "container_extension": "mp4", "info": {}}],
                             "0": [{"id": "190", "episode_num": 1, "title": "Special"}]}}

    def vod_url(self, sid, ext=None):
        return f"{self.base}/{'held/' if str(sid) == '12' else ''}movie/{sid}.{ext}"

    def episode_url(self, eid, ext=None):
        return f"{self.base}/series/{eid}.{ext}"


class Host:
    kind = "headless"

    def __init__(self, pool):
        self._pool = pool
        self.app = 0

    def sources(self):
        return [{"id": "p1", "name": "Home", "kind": "xtream", "server": "http://x.invalid"},
                {"id": "p2", "name": "Portal", "kind": "stalker", "server": "http://y.invalid"}]

    def filters(self, pid):
        return set(), set(), {}

    def category_names(self, pid):
        return {}

    def catalogue_filters(self, pid, mode):
        return ({"9"}, {"5"})

    def app_use(self, pid):
        return self.app, []

    def app_session(self, pid, sid):
        return None

    def app_playing(self, pid):
        return []

    def pool(self):
        return self._pool

    def save(self, changes):
        return hs.Config(port=0, token=TOKEN, admin=ADMIN, device_id="1234567F")

    def recordings(self):
        return None


@pytest.fixture
def served(tmp_path, monkeypatch):
    files = Files()
    threading.Thread(target=files.serve_forever, daemon=True).start()
    pool = DvrPool(tmp_path / "dvr", 60.0, 10 ** 9, min_free=0)
    host = Host(pool)
    client = FakeClient(f"http://127.0.0.1:{files.server_address[1]}")
    cfg = hs.Config(port=0, token=TOKEN, admin=ADMIN, device_id=hdhr.new_device_id(),
                    sources={"p1": [], "p2": []})
    home = hs.HomeServer(host, cfg, bind="127.0.0.1", discovery_port=0,
                         make_client=lambda _pl: client,
                         guide_path=lambda pid: str(tmp_path / f"epg_{pid}.xml"))
    home.start()
    settings = FakeSettings()
    settings.values["profiles_list"] = json.dumps(PROFILES)
    store = sd.DeviceStore(settings)
    api = sa.ApiServer(home, store, SID, str(tmp_path / "server-tls"), port=0, bind="127.0.0.1",
                       rounds=1000)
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


def _get(api, token, path):
    return Client(api, token).call("GET", path)


def _read(api, path, token=None, headers=None, n=None, method="GET"):
    c = Client(api)
    conn = _Conn(api.port, c.ctx, c.name)
    try:
        h = dict(headers or {})
        if token:
            h["Authorization"] = f"Bearer {token}"
        conn.request(method, path, headers=h)
        r = conn.getresponse()
        data = r.read(n) if n is not None else r.read()
        return r.status, dict(r.getheaders()), data
    finally:
        conn.close()


# -- what may be listed ------------------------------------------------------------------

def test_films_are_listed_as_the_source_s_lists_show_them(served):
    _home, api, _host, _client, _files, _f = served
    token, _ = _pair(api, "watch")
    status, _h, got = _get(api, token, "/api/v1/films?source=p1")
    assert status == 200, got
    ids = [f["film"] for f in got["items"]]
    assert ids == ["1", "2", "6", "12"], "no hidden or adult category, none hidden by hand"
    dune = got["items"][0]
    assert dune == {"source": "p1", "film": "1", "name": "Dune (2021)", "year": "2021",
                    "category": "7", "poster": "/api/v1/posters/p1/film/1", "rating": 7.9,
                    "added": 1767225600, "format": "mkv"}
    assert got["items"][1]["poster"] is None, "a picture with a login in it is never fetched"
    assert "secret1234" not in json.dumps(got)
    cats = _get(api, token, "/api/v1/films/categories?source=p1")[2]
    assert cats == {"items": [{"id": "7", "name": "Drama"}]}
    newest = _get(api, token, "/api/v1/films?source=p1&sort=added")[2]["items"]
    assert [f["film"] for f in newest][:2] == ["2", "1"]
    found = _get(api, token, "/api/v1/films?source=p1&q=amelie")[2]["items"]
    assert [f["film"] for f in found] == ["2"], "folded as the palette folds"
    page = _get(api, token, "/api/v1/films?source=p1&limit=3")[2]
    assert len(page["items"]) == 3 and page["total"] == 4 and page["next"]
    rest = _get(api, token, f"/api/v1/films?source=p1&limit=3&cursor={page['next']}")[2]
    assert [f["film"] for f in rest["items"]] == ["12"] and rest["next"] is None
    assert _get(api, token, "/api/v1/films?source=p1&sort=rating")[0] == 422
    assert _get(api, token, "/api/v1/films")[0] == 422
    assert _get(api, token, "/api/v1/films?source=nope")[0] == 404
    portal = _get(api, token, "/api/v1/films?source=p2")[2]
    assert portal["items"] == [], "a portal's catalogue is never paged through"
    sources = {s["id"]: s for s in _get(api, token, "/api/v1/sources")[2]["items"]}
    assert sources["p1"]["films"] is True and sources["p2"]["films"] is False


def test_a_kids_device_sees_no_adult_title_nor_one_of_no_category(served):
    _home, api, _host, _client, _files, _f = served
    token, _ = _pair(api, "watch", kids=True)
    ids = [f["film"] for f in _get(api, token, "/api/v1/films?source=p1")[2]["items"]]
    assert ids == ["1", "2", "12"]
    api.home.vod.adult = lambda: True        # server mode lets adult titles out
    ids = [f["film"] for f in _get(api, token, "/api/v1/films?source=p1")[2]["items"]]
    assert "3" not in ids, "never to a kids device"
    assert _get(api, token, "/api/v1/films/p1/6")[0] == 404
    assert _get(api, token, "/api/v1/posters/p1/film/3")[0] == 404


def test_a_film_s_and_a_series_details_are_plain_and_name_the_server_s_pictures(served):
    _home, api, _host, client, _files, fetched = served
    token, _ = _pair(api, "watch")
    status, _h, film = _get(api, token, "/api/v1/films/p1/1")
    assert status == 200, film
    assert film["plot"] == "Sand & spice" and film["genre"] == "Sci-fi"
    assert film["cast"] == "T. C., Z. Z." and film["minutes"] == 155
    assert film["backdrop"] == "/api/v1/posters/p1/film/1/backdrop"
    _get(api, token, "/api/v1/films/p1/1")
    assert client.info_asked == 1, "details kept a while"
    assert _get(api, token, "/api/v1/films/p1/4")[0] == 404, "a hidden category's"
    assert _get(api, token, "/api/v1/films/p1/5")[0] == 404, "hidden by hand"
    status, _h, show = _get(api, token, "/api/v1/series/p1/10")
    assert status == 200, show
    assert [s["number"] for s in show["seasons"]] == [1, 0] and show["seasons"][1]["specials"]
    first = show["seasons"][0]["episodes"][0]
    assert first == {"episode": "100", "number": 1, "title": "Pilot", "plot": None,
                     "minutes": 45, "format": "mp4", "still": "/api/v1/posters/p1/series/10/100",
                     "resume": None}
    assert film["resume"] is None, "no profile chosen: where it got to is nobody's"
    assert show["seasons"][0]["episodes"][1]["still"] is None
    assert show["backdrop"] == "/api/v1/posters/p1/series/10/backdrop"
    status, h, data = _read(api, "/api/v1/posters/p1/film/1", token)
    assert status == 200 and h["Content-Type"] == "image/jpeg" and data[:3] == b"\xff\xd8\xff"
    assert fetched == ["http://img.example/dune.jpg"]
    assert _read(api, "/api/v1/posters/p1/film/1", token)[0] == 200
    assert fetched == ["http://img.example/dune.jpg"], "from the server's own copy"
    assert _read(api, "/api/v1/posters/p1/series/10/100", token)[0] == 200
    assert _read(api, "/api/v1/posters/p1/film/1/backdrop", token)[0] == 200
    assert fetched[-2:] == ["http://img.example/e1.jpg", "http://img.example/back.jpg"]
    for bad in ("/api/v1/posters/p1/film/2", "/api/v1/posters/p1/film/4",
                "/api/v1/posters/p1/film/1/100", "/api/v1/posters/p1/series/10/101",
                "/api/v1/posters/p1/film/1/image", "/api/v1/posters/p1/show/10"):
        assert _read(api, bad, token)[0] == 404, bad


# -- playing ---------------------------------------------------------------------------------

def _play(api, token, body):
    return Client(api, token).call("POST", "/api/v1/sessions", body)


def test_host_takes_priority_over_an_earlier_viewer_but_not_a_controller(served):
    home, api, host, _, _, _ = served
    home.config.tuners = 3
    home._client_of("p1").max_connections = 3
    guest, _ = _pair(api, "watch")
    admin, _ = _pair(api, "admin")
    a = _play(api, guest, {"source": "p1", "film": "1"})[2]["session"]
    b = _play(api, admin, {"source": "p1", "film": "2"})[2]["session"]
    host.host_now = lambda: {"window": True, "playing": {
        "kind": "live", "source": "p1", "stream": "1", "private": False, "shared": True}}
    api.sessions.host_changed.set()
    api.sessions.look()
    assert _get(api, guest, f"/api/v1/sessions/{a}")[0] == 404
    assert _get(api, admin, f"/api/v1/sessions/{b}")[0] == 200
    assert home.restream.in_use("p1") == 1


def test_host_play_uses_server_catalogue_and_requires_control(served):
    from dopeiptv.core import server_link as link
    from tests.test_server_watch import _paired

    _, api, host, _, files, _ = served
    host.host_now = lambda: {"window": True, "playing": None}
    sent = []

    def play(title, answers, expected=None):
        if title.kind == "episode":
            assert any(row["id"] == title.ident for season in title.seasons for row in season.episodes)
        sent.append((title.kind, title.ident, title.series, answers))
        return {"ok": True}

    host.host_title = play
    path = "/api/v1/host/play"
    viewer, _ = _pair(api, "watch")
    for body in ({"film": "1"}, {"series": "10", "episode": "100"}, {"stream": "1"}):
        assert Client(api, viewer).call("POST", path, {"source": "p1", **body})[0] == 403
    assert Client(api, viewer).call("POST", "/api/v1/host/stop", {})[0] == 403
    admin = _paired(api, scope="admin")
    for extra, code in (({"film": "1", "stream": "1"}, 422), ({"film": "1", "url": "x"}, 422),
                        ({"episode": "100"}, 422), ({"film": "4"}, 404)):
        with pytest.raises(link.LinkError) as err:
            link.request(admin, "POST", path, {"source": "p1", **extra})
        assert err.value.status == code
    assert not sent
    link.play_on_host(admin, "p1", "1", [], media="film")
    link.play_on_host(admin, "p1", "100", [], media="episode", series="10")
    assert sent == [("film", "1", "", None), ("episode", "100", "10", None)]
    assert not files.opened


@pytest.mark.parametrize("kind", ["live", "film", "episode"])
def test_viewer_cannot_compete_with_the_window_even_with_spare_slots(served, kind):
    home, api, host, _, files, _ = served
    home.config.tuners = 3
    home._client_of("p1").max_connections = 3
    token, _ = _pair(api, "watch")
    playing = {"kind": kind, "source": "p1", "stream": "2", "series": "10", "private": False, "shared": True}
    host.host_now = lambda: {"window": True, "playing": playing}
    for body in ({"film": "1"}, {"series": "10", "episode": "100"}, {"direct": True}, {"stream": "1"}):
        status, _, reply = _play(api, token, {"source": "p1", **body})
        assert status == 409 and reply["error"]["code"] == "host_playing", reply
    assert not files.opened and not home.restream.in_use("p1")
    admin, _ = _pair(api, "admin")
    assert _play(api, admin, {"source": "p1", "film": "1"})[0] == 201


def test_desktop_title_through_pinned_relay_and_replacement(served):
    import urllib.request

    from dopeiptv.core import server_link as link
    from dopeiptv.core import server_watch as sw
    from dopeiptv.core.server_relay import Relay
    from tests.test_server_watch import OPENER, _paired

    home, api, host, _, files, _ = served
    paired = _paired(api)
    relay = Relay(paired)
    try:
        host.app = 1
        with pytest.raises(link.LinkError) as occupied:
            sw.open_title(paired, "p1", "1")
        assert occupied.value.code == link.FULL and not files.opened
        host.app = 0
        sid = sw.open_title(paired, "p1", "1")
        assert not files.opened and home.restream.in_use("p1") == 1
        url = relay.url(sid, "mkv")
        host.host_now = lambda: {"window": True, "playing": {
            "kind": "live", "source": "p1", "stream": "1", "private": True}}
        with pytest.raises(link.LinkError) as occupied:
            link.request(paired, "GET", f"/api/v1/sessions/{sid}/file")
        assert occupied.value.status == 409 and not files.opened
        host.host_now = lambda: {"window": True, "playing": None}
        with OPENER.open(urllib.request.Request(url, method="HEAD"), timeout=10) as r:
            assert r.status == 200 and not r.read()
        with OPENER.open(urllib.request.Request(url, headers={"Range": "bytes=123-"}), timeout=10) as r:
            assert r.status == 206 and r.read() == BODY[123:]
        with pytest.raises(link.LinkError) as err:
            sw.open_title(_paired(api, name="Other"), "p1", "100", "10")
        assert err.value.code == link.FULL
        episode = sw.open_title(paired, "p1", "100", "10", replaces=sid)
        assert episode != sid and home.restream.in_use("p1") == 1
        with OPENER.open(relay.url(episode, "mp4"), timeout=10) as r:
            assert r.read() == BODY
        sw.end(paired, episode)
        assert home.restream.in_use("p1") == 0
    finally:
        relay.close()


def test_a_film_plays_through_a_session_with_its_ranges(served):
    home, api, _host, _client, files, _f = served
    token, _ = _pair(api, "watch")
    status, _h, s = _play(api, token, {"source": "p1", "film": "1"})
    assert status == 201, s
    assert s["kind"] == "film" and s["film"] == "1" and s["name"] == "Dune (2021)"
    assert s["file_url"].endswith(f"/sessions/{s['session']}/file") and len(s["stream_key"]) == 22
    assert s["expires_idle"] == ss.FILE_IDLE_S
    assert files.opened == [], "nothing asked of the provider before a read"
    assert home.restream.in_use("p1") == 1, "its connection counted as it opens"
    path = f"/api/v1/sessions/{s['session']}/file"
    status, h, data = _read(api, path, token, {"Range": "bytes=1000-"})
    assert status == 206 and data == BODY[1000:]
    assert h["Content-Range"] == f"bytes 1000-{len(BODY) - 1}/{len(BODY)}"
    assert h["Content-Type"] == "video/mp4" and h["Accept-Ranges"] == "bytes"
    assert files.opened[-1].endswith("/movie/1.mkv") and files.ranges[-1] == "bytes=1000-"
    status, _h, data = _read(api, f"{path}?key={s['stream_key']}")
    assert status == 200 and data == BODY, "a player that cannot send a header"
    status, h, data = _read(api, path, token, method="HEAD")
    assert status == 200 and data == b"" and h["Accept-Ranges"] == "bytes"
    assert _read(api, f"{path}?key={'A' * 22}")[0] == 401
    assert _read(api, f"/api/v1/sessions/{s['session']}/stream.ts", token)[0] == 404
    other, _ = _pair(api, "watch", name="Kitchen")
    assert _read(api, path, other)[0] == 404, "another device's session is none to it"
    assert Client(api, token).call("DELETE", f"/api/v1/sessions/{s['session']}")[0] == 204
    assert home.restream.in_use("p1") == 0


def test_a_newer_read_closes_the_one_before_first(served, monkeypatch):
    from dopeiptv.core import dvr_ingest
    _home, api, _host, _client, files, _f = served
    token, _ = _pair(api, "watch")
    # The provider's answers open in this process and not yet closed: never
    # more than one (the provider itself notices a close only as it writes).
    live: set[int] = set()
    most = [0]
    real_open, real_close = dvr_ingest.open_for, dvr_ingest._hard_close

    def open_for(*a, **k):
        r = real_open(*a, **k)
        live.add(id(r))
        most[0] = max(most[0], len(live))
        return r

    def hard_close(r):
        live.discard(id(r))
        real_close(r)
    monkeypatch.setattr(dvr_ingest, "open_for", open_for)
    monkeypatch.setattr(dvr_ingest, "_hard_close", hard_close)
    s = _play(api, token, {"source": "p1", "film": "12"})[2]
    path = f"/api/v1/sessions/{s['session']}/file"
    files.hold.clear()
    got: dict[str, object] = {}

    def first() -> None:
        try:
            got["first"] = _read(api, path, token)
        except Exception as e:  # noqa: BLE001 - cut short, as it should be
            got["first"] = (0, {}, repr(e).encode())
    t = threading.Thread(target=first, daemon=True)
    t.start()
    end = time.monotonic() + 10
    while files.now < 1 and time.monotonic() < end:
        time.sleep(0.02)
    files.hold.set()
    status, _h, data = _read(api, path, token, {"Range": "bytes=500000-"})
    assert status == 206 and data == BODY[500000:]
    t.join(10)
    assert most[0] == 1, "one read from the provider at a time"
    # The server closes the provider's answer once its last byte is written,
    # which the client may have read a moment before.
    end = time.monotonic() + 5
    while live and time.monotonic() < end:
        time.sleep(0.02)
    assert not live, "every answer closed"
    assert got["first"][0] != 200 or len(got["first"][2]) < len(BODY), "the read before ended"


def test_the_provider_sees_the_player_s_user_agent_never_a_library_s(served):
    """A seek through the server stalled where it played at once directly:
    the provider saw "python-requests/..." from the server, the player's
    own name from the player."""
    from dopeiptv.core.dvr_ingest import USER_AGENT
    from dopeiptv.core.nerd import DEFAULT_UA
    _home, api, _host, _client, files, _f = served
    token, _ = _pair(api, "watch")
    s = _play(api, token, {"source": "p1", "film": "1"})[2]
    path = f"/api/v1/sessions/{s['session']}/file"
    assert _read(api, path, token, {"Range": "bytes=1000-"})[0] == 206
    assert _read(api, path, token, {"Range": "bytes=9000-"})[0] == 206
    assert USER_AGENT == DEFAULT_UA, "the player's own"
    assert files.agents[-2:] == [USER_AGENT, USER_AGENT]


def test_the_read_that_plays_streams_on_until_a_newer_one_opens_in_its_place(served):
    """A seek's read waiting for the one before it to open cuts nothing yet:
    the read that plays goes on until the newer one opens in its place - a
    seek given up meanwhile left the player with no stream at all."""
    _home, api, _host, _client, files, _f = served
    token, _ = _pair(api, "watch")
    s = _play(api, token, {"source": "p1", "film": "12"})[2]
    path = f"/api/v1/sessions/{s['session']}/file"
    session = ss.sessions_of(api)._by_id[s["session"]]
    files.hold.clear()
    got: dict[str, object] = {}

    def read(name: str, headers: dict | None = None) -> None:
        try:
            got[name] = _read(api, path, token, headers)
        except Exception as e:  # noqa: BLE001 - said as no data
            got[name] = (0, {}, repr(e).encode())
    first = threading.Thread(target=read, args=("first",), daemon=True)
    first.start()
    end = time.monotonic() + 10
    while files.now < 1 and time.monotonic() < end:
        time.sleep(0.02)
    assert files.now == 1
    # A read before the seek still opening: the seek waits for it.
    assert session.file_opening.acquire(timeout=5)
    try:
        second = threading.Thread(target=read, args=("second", {"Range": "bytes=500000-"}),
                                  daemon=True)
        second.start()
        end = time.monotonic() + 10
        while session.file_gen < 2 and time.monotonic() < end:
            time.sleep(0.02)
        assert session.file_gen == 2, "the seek asked"
        files.hold.set()
        first.join(10)
        assert not first.is_alive()
        status, _h, data = got["first"]
        assert status == 200 and data == BODY, "the read that plays was not cut"
        end = time.monotonic() + 10
        while files.now and time.monotonic() < end:
            time.sleep(0.02)
        assert files.now == 0
    finally:
        session.file_opening.release()
    second.join(10)
    status, _h, data = got["second"]
    assert status == 206 and data == BODY[500000:]
    assert files.most == 1, "one read from the provider at a time"


def test_a_full_account_is_said_as_for_a_channel_and_the_next_episode_takes_its_place(served):
    home, api, _host, _client, _files, _f = served
    admin, _ = _pair(api, "admin", name="MacBook", kind="desktop")
    tv, _ = _pair(api, "watch", name="TV")
    status, _h, ep = _play(api, tv, {"source": "p1", "series": "10", "episode": "100"})
    assert status == 201, ep
    assert (ep["kind"], ep["series"], ep["episode"], ep["season"], ep["number"]) == \
        ("episode", "10", "100", 1, 1)
    assert ep["episode_title"] == "Pilot" and ep["name"] == "Show"
    status, _h, err = _play(api, admin, {"source": "p1", "film": "1"})
    assert status == 409 and err["error"]["code"] == "connection_limit"
    assert err["error"]["holders"] == [{"device": "TV", "session": ep["session"],
                                        "title": "Show"}]
    phone, _ = _pair(api, "watch", name="Phone")
    err = _play(api, phone, {"source": "p1", "stream": "1"})[2]
    assert err["error"]["holders"] == [{"taken": True}]
    status, _h, nxt = _play(api, tv, {"source": "p1", "series": "10", "episode": "101",
                                      "replaces": ep["session"]})
    assert status == 201, nxt
    assert nxt["replaced"] == ep["session"] and home.restream.in_use("p1") == 1
    assert _play(api, tv, {"source": "p1", "series": "10", "episode": "101",
                           "replaces": nxt["session"]})[0] == 200, "the same title again"
    status, _h, err = _play(api, tv, {"source": "p1", "stream": "1",
                                      "replaces": nxt["session"]})
    assert status == 404 and err["error"]["field"] == "replaces", "a session of its own kind"


def test_what_a_file_session_may_play(served):
    _home, api, _host, _client, _files, _f = served
    token, _ = _pair(api, "watch")
    for body, code in (({"source": "p1", "film": "4"}, 404),
                       ({"source": "p1", "film": "5"}, 404),
                       ({"source": "p1", "series": "10", "episode": "999"}, 404),
                       ({"source": "p2", "film": "1"}, 404),
                       ({"source": "p1", "film": "1", "stream": "1"}, 422),
                       ({"source": "p1", "series": "10"}, 422),
                       ({"source": "p1", "film": "1", "episode": "100"}, 422),
                       ({"source": "p1", "film": "a/b"}, 422)):
        status, _h, err = _play(api, token, body)
        assert status == code, (body, err)


def test_a_file_session_ends_when_neither_read_nor_renewed(served, monkeypatch):
    home, api, _host, _client, _files, _f = served
    token, _ = _pair(api, "watch")
    s = _play(api, token, {"source": "p1", "film": "1"})[2]
    sess = api.sessions._by_id[s["session"]]
    assert _get(api, token, f"/api/v1/sessions/{s['session']}")[0] == 200
    sess.seen -= ss.FILE_IDLE_S + 1
    api.sessions.look()
    assert sess.ended == "neither read nor renewed" and home.restream.in_use("p1") == 0


def test_the_server_s_own_viewing_takes_a_file_session_s_connection(served):
    home, api, _host, _client, _files, _f = served
    token, _ = _pair(api, "watch")
    s = _play(api, token, {"source": "p1", "film": "1"})[2]
    assert home.restream.make_room("p1", 1) == 1
    api.sessions.look()
    sess_gone = s["session"] not in api.sessions._by_id
    assert sess_gone and home.restream.in_use("p1") == 0


def test_a_hold_says_a_full_account_as_one_and_counts_a_replaced_one_as_its_own(served):
    home, _api, _host, _client, _files, _f = served
    r = home.restream
    first = r.hold("p1", "Dune", "1.2.3.4", lambda: None, device="TV", device_id="d1")
    with pytest.raises(Busy) as e:
        r.hold("p1", "Other", "1.2.3.5", lambda: None)
    assert e.value.account is True
    second = r.hold("p1", "Next", "1.2.3.4", lambda: None, replacing=first)
    r.let_go_of(first)
    assert r.in_use("p1") == 1
    files = [h for h in r.holders("p1") if h["kind"] == "file"]
    assert [h["viewers"] for h in files] == [[("", "", False)]], "the hold that took its place"
    r.let_go_of(second)
    private = r.hold("p1", "Secret film", "1.2.3.4", lambda: None, private=True)
    assert private.name == "" and r.holders("p1")[0]["private"] is True
    r.let_go_of(private)


def test_a_title_s_words_are_plain(served):
    assert sv.text("<i>Hi</i>\x1b[31m there‮  you") == "Hi[31m there you"
    assert sv.text(None) == "" and sv.text(7) == "7" and sv.text(["x"]) == ""
    assert len(sv.text("a" * 10000, 50)) == 50
    assert not sv.picture_ok("file:///etc/passwd") and not sv.picture_ok("http://u:p@h/x.jpg")
    assert sv.picture_ok("https://image.example/x.jpg")


def test_a_login_that_is_a_word_of_the_source_s_host_takes_no_picture_away():
    """The demo provider's user name was a word of its address: no poster and
    no logo of it was ever told to a paired device."""
    from dopeiptv.core import site_out
    site_out.forget_for_tests()
    try:
        site_out.learn([{"kind": "xtream", "server": "https://demo.example:8443",
                         "username": "demo", "password": "hemligt-7"}])
        base = "https://demo.example"
        assert sv.picture_ok(f"{base}/posters/a.jpg") and sv.picture_ok(f"{base}:8443/a.jpg")
        assert sv.item("p1", sv.FILM, "1", {"name": "A", "stream_icon": f"{base}/a.jpg"})["poster"]
        for held in ("/demo/a.jpg", "/a.jpg?u=demo", "/hemligt-7.jpg", "/movie/x/y/1.jpg"):
            assert not sv.picture_ok(base + held), held
        assert not sv.picture_ok("https://demo:x@demo.example/a.jpg")
        # Every other place that asks the same: a channel's logo in the lineup
        # and the shared list, a guide's icon, a recording's sidecar, the bus.
        from dopeiptv.core import recording
        from dopeiptv.services import media_session, share
        logo, held = f"{base}/logos/1.png", f"{base}/demo/1.png"
        assert share.public_logo(logo) == logo and share.public_logo(held) == ""
        assert not share._with_login(logo) and share._with_login(held)
        assert recording.kept_icon(logo) == logo and recording.kept_icon(held) == ""
        assert not media_session.carries_login(logo) and media_session.carries_login(held)
        # A host that is no source's could be told the login by its name.
        assert not sv.picture_ok("https://demo.elsewhere.example/a.jpg")
        assert not sv.picture_ok("https://hemligt-7.example/a.jpg")
    finally:
        site_out.forget_for_tests()


@pytest.mark.parametrize("stop_first", [False, True])
def test_opening_a_title_keeps_its_slot_until_the_answer_is_closed(served, monkeypatch, stop_first):
    from dopeiptv.core import dvr_ingest
    home, api, _, _client, _, _f = served
    token, _ = _pair(api, "watch")
    sid = _play(api, token, {"source": "p1", "film": "1"})[2]["session"]
    session = api.sessions._by_id[sid]
    pending, resume = threading.Event(), threading.Event()
    real = dvr_ingest.open_for
    active = set()
    peak = []

    class Gate:
        lock = threading.Lock()

        def acquire(self, timeout):
            if self.lock.locked():
                resume.set()
            return self.lock.acquire(timeout=timeout)

        def release(self):
            self.lock.release()

    session.file_opening = Gate()

    def opening(src, url, **kw):
        active.add(url)
        peak.append(len(active))
        if len(peak) == 1:
            pending.set()
            assert resume.wait(8)
        try:
            return real(src, url, **kw)
        except Exception:
            active.discard(url)     # cut off before the provider answered
            raise

    close = dvr_ingest._hard_close

    def closed(resp):
        close(resp)
        active.discard(resp.url)

    monkeypatch.setattr(dvr_ingest, "open_for", opening)
    monkeypatch.setattr(dvr_ingest, "_hard_close", closed)
    reader = threading.Thread(target=_read, args=(api, f"/api/v1/sessions/{sid}/file", token),
                              kwargs={"n": 1})
    reader.start()
    try:
        assert pending.wait(5)
        body = {"source": "p1", "film": "2"}
        if stop_first:
            api.sessions.end(session, "stopped")
            assert home.restream.in_use("p1") == 1
            assert _play(api, token, body)[0] == 409
            resume.set()
            reader.join(6)
        else:
            body["replaces"] = sid
        status, _, reply = _play(api, token, body)
        assert status == 201, reply
        assert _read(api, f"/api/v1/sessions/{reply['session']}/file", token)[0] == 200
        assert peak == [1, 1]
    finally:
        resume.set()
        reader.join(10)


def test_a_local_play_while_the_film_catalogue_loads_wins(served, monkeypatch):
    _, api, host, _, _files, _f = served
    token, _ = _pair(api, "admin")
    current = {"window": True, "playing": None}
    host.host_now = lambda: current
    sent = []
    host.host_title = lambda *args: sent.append(args)
    playable = sv.playable

    def change(*args, **kwargs):
        current["playing"] = {"kind": "live", "source": "p1", "stream": "1",
                              "private": False, "shared": True}
        return playable(*args, **kwargs)

    monkeypatch.setattr(sv, "playable", change)
    status, _, got = Client(api, token).call("POST", "/api/v1/host/play?if_idle=1",
                                            {"source": "p1", "film": "1"})
    assert status == 409 and got["error"]["code"] == "conflict" and not sent


def test_a_format_is_told_as_the_source_names_it_and_never_guessed():
    from dopeiptv.services import server_vod as sv
    for given, told in (("AVI ", "avi"), ("mkv", "mkv"), ("", None), (None, None),
                        ("../x", None), (7, "7"), ("<b>", None)):
        assert sv.item("p", sv.FILM, "1", {"name": "A", "container_extension": given})["format"] == told
    assert "format" not in sv.item("p", sv.SERIES, "1", {"name": "A"})
    assert sv.ext_of({}) == "mp4"
