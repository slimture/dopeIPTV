"""Watching through the home server over its API (services/server_sessions.py,
services/server_lineup.py; docs/design/server-api.md sections 8.4 and 9,
step 4 of its build order): a session on the restream's channel read as
plain MPEG-TS with the device's token or the session's own key, devices on
one channel sharing its one connection, the full account said by scope -
the server's own connections never named as recordings to a watch-only
device, a private one named to nobody -, a private session in memory or
not at all, a change of channel that never stops the old one, direct
holds counted and never let go, the sessions' ends, a watch-only device
told no word of recording, and the lineup's logos and guide."""
from __future__ import annotations

import json
import socket
import time

import pytest

from dopeiptv.core import dvr_pool as dp
from dopeiptv.core import dvr_store, hdhr, server_identity
from dopeiptv.core import server_devices as sd
from dopeiptv.core.dvr_pool import DvrPool
from dopeiptv.services import home_server as hs
from dopeiptv.services import server_api as sa
from dopeiptv.services import server_lineup as sl
from dopeiptv.services import server_sessions as ss
from tests.test_server_api import ADMIN, PROFILES, SID, TOKEN, Client, FakeSettings, _Conn, _pair
from tests.test_server_mode import provider  # noqa: F401 - the fixture

@pytest.fixture(autouse=True)
def _names_forgotten():
    """The logos fetched here note an internet source's names (core/
    dest_guard.note_outside): none of them outlives its test."""
    from dopeiptv.core import dest_guard
    dest_guard.forget_names()
    yield
    dest_guard.forget_names()


PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00"
       b"\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\xff\xff?\x03\x00\x08\xfc\x02\xfe"
       b"\xa7\x9a\xa0\xa0\x00\x00\x00\x00IEND\xaeB`\x82")


class FakeClient:
    max_connections = 1

    def __init__(self, base):
        self.base = base

    def live_categories(self):
        return [{"category_id": "1", "category_name": "News"},
                {"category_id": "3", "category_name": "XXX Adult"}]

    def live_streams(self, _cat=None):
        return [{"stream_id": 1, "name": "One", "category_id": "1", "num": 5,
                 "stream_icon": "http://logos.example/one.png?u=me&password=secret1234"},
                {"stream_id": 2, "name": "Two", "category_id": "1", "num": 6,
                 "stream_icon": "http://logos.example/two.png"},
                {"stream_id": 3, "name": "Three", "category_id": "1", "num": 7},
                {"stream_id": 5, "name": "Unlabelled", "category_id": None, "num": 10,
                 "stream_icon": "http://logos.example/night.png"},
                {"stream_id": 9, "name": "Refused", "category_id": "1", "num": 11}]

    def live_url(self, sid, fmt="ts"):
        if str(sid) == "9":
            return f"{self.base}/page/9.ts"
        return f"{self.base}/live/{sid}.ts"


class Host:
    kind = "headless"

    def __init__(self, pool):
        self._pool = pool
        self.app = 0
        self.recs = None

    def sources(self):
        return [{"id": "p1", "name": "Home", "kind": "xtream", "server": "http://x.invalid"}]

    def filters(self, pid):
        return set(), set(), {}

    def category_names(self, pid):
        return {}

    def app_use(self, pid):
        return self.app, []

    def app_session(self, pid, sid):
        return None

    def app_playing(self, pid):
        return list(getattr(self, "playing", []))

    def pool(self):
        return self._pool

    def save(self, changes):
        return hs.Config(port=0, token=TOKEN, admin=ADMIN, device_id="1234567F")

    def page(self):
        from dopeiptv.core import server_page
        return server_page.render({"bg": "#101010"}, {"bg": "#ffffff"}, {})

    def recordings(self):
        return self.recs


@pytest.fixture
def memory(tmp_path, monkeypatch):
    mem = tmp_path / "memory"
    monkeypatch.setattr(dp, "memory_budget", lambda base, cap: 300 << 20)
    monkeypatch.setattr(dvr_store, "memory_folder",
                        lambda p, mounts=None, swaps=None: str(p).startswith(str(mem)))
    return mem


def _start(tmp_path, provider, memory_dir=None):  # noqa: F811 - the fixture's value
    pool = DvrPool(tmp_path / "dvr", 60.0, 10 ** 9, min_free=0, memory=memory_dir)
    host = Host(pool)
    client = FakeClient(f"http://127.0.0.1:{provider.server_address[1]}")
    cfg = hs.Config(port=0, token=TOKEN, admin=ADMIN, device_id=hdhr.new_device_id())
    home = hs.HomeServer(host, cfg, bind="127.0.0.1", discovery_port=0,
                         make_client=lambda _pl: client,
                         guide_path=lambda pid: str(tmp_path / f"epg_{pid}.xml"))
    home.start()
    home.restream.grace = 0.3
    settings = FakeSettings()
    settings.values["profiles_list"] = json.dumps(PROFILES)
    store = sd.DeviceStore(settings)
    api = sa.ApiServer(home, store, SID, str(tmp_path / "server-tls"), port=0, bind="127.0.0.1",
                       rounds=1000)
    api.logo_folder = str(tmp_path / "logos")
    api.start()
    home.api = api
    return home, api, host, pool


@pytest.fixture
def watching(tmp_path, provider):  # noqa: F811
    home, api, host, pool = _start(tmp_path, provider)
    yield home, api, host, provider
    api.stop()
    home.stop()
    pool.close_all(wait=2.0)


@pytest.fixture
def watching_private(tmp_path, provider, memory):  # noqa: F811
    home, api, host, pool = _start(tmp_path, provider, memory)
    yield home, api, host, provider, memory
    api.stop()
    home.stop()
    pool.close_all(wait=2.0)


def _read(api, path, token=None, n=188 * 20):
    """The first *n* bytes of a stream (status, headers, bytes)."""
    c = Client(api)
    conn = _Conn(api.port, c.ctx, c.name)
    try:
        h = {"Authorization": f"Bearer {token}"} if token else {}
        conn.request("GET", path, headers=h)
        r = conn.getresponse()
        data = r.read(n) if r.status == 200 else r.read()
        return r.status, dict(r.getheaders()), data
    finally:
        conn.close()


def _open(api, token, body):
    return Client(api, token).call("POST", "/api/v1/sessions", body)


def _read_ended(api, token, sid, wait=10.0):
    """Wait until the server noticed a closed read of session *sid*: it
    learns the player went only once a write fails."""
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        status, _h, view = Client(api, token).call("GET", f"/api/v1/sessions/{sid}")
        if status != 200 or not view.get("reading"):
            return
        time.sleep(0.02)
    raise AssertionError(f"{sid} still read after {wait} s")


def test_a_session_is_plain_mpegts_with_the_device_s_token_or_its_own_key(watching):
    home, api, _host, prov = watching
    token, _d = _pair(api, "watch")
    status, _h, s = _open(api, token, {"source": "p1", "stream": "1"})
    assert status == 201, s
    assert s["session"].startswith("s_") and len(s["stream_key"]) == 22
    assert s["expires_idle"] == 30 and s["stream_url"].endswith(f"/{s['session']}/stream.ts")
    path = f"/api/v1/sessions/{s['session']}/stream.ts"
    status, h, data = _read(api, path, token)
    assert status == 200 and h["Content-Type"] == "video/mp2t" and data[:1] == b"\x47"
    status, h, data = _read(api, f"{path}?key={s['stream_key']}")
    assert status == 200 and data[:1] == b"\x47", "a player that cannot send a header"
    status, _h, _d = _read(api, f"{path}?key={'A' * 22}")
    assert status == 401
    other, _o = _pair(api, "watch", name="Kitchen")
    assert _read(api, path, other)[0] == 404, "another device's session is none to it"
    assert prov.connections == {"/live/1.ts": 1}
    assert s["stream_key"] not in json.dumps(api.sessions.listing(api.store.by_token(token)))


def test_devices_on_one_channel_share_its_one_connection(watching):
    home, api, _host, prov = watching
    a, _ = _pair(api, "watch", name="TV")
    b, _ = _pair(api, "watch", name="MacBook", kind="desktop")
    sa_ = _open(api, a, {"source": "p1", "stream": "1"})[2]
    sb = _open(api, b, {"source": "p1", "stream": "1"})[2]
    assert sb["shared"] is True and sb["viewers"] == 2
    from dopeiptv.core import server_link
    admin, _ = _pair(api, "admin", name="Desktop")
    status = Client(api, admin).call("GET", "/api/v1/status")[2]
    channel, = server_link.read_status(status).channels
    assert (channel.source, channel.stream, channel.name) == ("p1", "1", "One")
    assert set(channel.devices) == {"TV", "MacBook"}
    assert server_link.read_status(Client(api, a).call("GET", "/api/v1/status")[2]).channels == (channel,)
    _read(api, f"/api/v1/sessions/{sa_['session']}/stream.ts", a)
    _read(api, f"/api/v1/sessions/{sb['session']}/stream.ts", b)
    assert prov.connections == {"/live/1.ts": 1} and home.restream.in_use() == 1


def test_phone_rejoins_the_window_on_one_tuner_before_the_session_sweep(watching, monkeypatch):
    from tests.test_server_host import _live, _window
    home, api, host, prov = watching
    phone, _ = _pair(api, "watch", name="Phone", kind="phone")
    client = Client(api, phone)
    monkeypatch.setattr(home, "total", lambda: 1)
    first = {"source": "p1", "stream": "1", "private": False}
    second = dict(first, stream="2")
    # The window needs the slot. Its viewer has gone, but the session
    # sweep has not run. The phone asks without 'replaces' or 'follow'.
    sessions = ss.sessions_of(api)
    monkeypatch.setattr(sessions, "look", lambda: None)
    assert _open(api, phone, first)[0] == 201
    assert home.restream.make_room("p1", 1) == 1
    assert len(sessions.all()) == 1
    box = _window(host, _live("2"))
    host.app = 1
    buf = host.pool().acquire(f"http://127.0.0.1:{prov.server_address[1]}/live/2.ts",
                              "on-screen", "player", source="p1")
    monkeypatch.setattr(home.restream, "_app_session", lambda pid, sid: buf if sid == "2" else None)
    status, _, shared = _open(api, phone, second)
    assert status == 201 and shared["host"], shared
    status, _, again = _open(api, phone, second)
    assert status == 200 and again["session"] == shared["session"] and "stream_key" not in again
    assert _read(api, f"/api/v1/sessions/{again['session']}/stream.ts", phone)[0] == 200
    assert len(sessions.all()) == 1 and prov.connections == {"/live/1.ts": 1, "/live/2.ts": 1}
    # Changing to another channel is still refused. Only a public window
    # handover gives the phone its recoverable connection_limit response.
    assert _open(api, phone, first)[2]["error"]["code"] == "too_many_sessions"
    box["state"] = _live("1", private=True)
    assert _open(api, phone, first)[2]["error"]["code"] == "too_many_sessions"
    box["state"] = _live("1")
    assert _open(api, phone, first)[2]["error"]["code"] == "connection_limit"
    assert client.call("GET", "/api/v1/sessions/" + again["session"])[0] == 200


def test_phone_rejoins_its_channel_after_the_player_adopted_the_same_buffer(watching, monkeypatch):
    from tests.test_server_host import _live, _window
    home, api, host, prov = watching
    monkeypatch.setattr(home, "total", lambda: 1)
    phone, _ = _pair(api, "watch", name="Phone", kind="phone")
    body = {"source": "p1", "stream": "1", "private": False}
    status, _, first = _open(api, phone, body)
    assert status == 201
    # The window is watching the phone's stream, not the other way round.
    # A phone that lost its answer now presses Watch here too.
    window = _window(host, _live("1"))
    # No shared buffer in the player yet: its own session nobody reads gives
    # way to a new one, on the channel's one connection.
    status, _, lost = _open(api, phone, body)
    assert status == 201 and lost["replaced"] == first["session"], lost
    host.pool().adopt(home.restream.session_of("p1", "1"))
    host.app = 1
    assert Client(api, phone).call("GET", "/api/v1/host")[2]["playing"]["shared"]
    status, _, again = _open(api, phone, body)
    assert status == 200 and again["session"] == lost["session"] and "stream_key" not in again
    assert again["host"] and _read(api, f"/api/v1/sessions/{again['session']}/stream.ts", phone)[0] == 200
    assert prov.connections == {"/live/1.ts": 1}
    window["state"] = _live("1", private=True)
    assert _open(api, phone, body)[0] == 409


def test_a_channel_the_window_plays_privately_is_never_said_to_be_the_server_s(watching,
                                                                              monkeypatch):
    """A device that may control the window is not turned away from the
    account it plays on - and joins the window's own connection of the
    channel it asks for. That the server's own computer reads that channel
    is said only while its viewing is not private: status and /host hide
    it, and so does the session ("host")."""
    from dopeiptv.core import privacy
    from tests.test_server_host import _device, _live, _window
    home, api, host, prov = watching
    phone, _dev = _device(api, ("watch", sd.CONTROL))
    _window(host, _live("1", private=True))
    host.app = 1
    buf = host.pool().acquire(f"http://127.0.0.1:{prov.server_address[1]}/live/1.ts",
                              "on-screen", "player", source="p1")
    monkeypatch.setattr(home.restream, "_app_session", lambda pid, sid: buf if sid == "1" else None)
    body = {"source": "p1", "stream": "1", "private": False}
    privacy.set_private(True)
    try:
        privacy.playback_started("live", "1")
        status, _, out = _open(api, phone, body)
        assert status == 201 and out["host"] is False, out
        assert out["channel"]["name"] == "One", "its own channel, as it asked for it"
        client = Client(api, phone)
        assert client.call("GET", f"/api/v1/sessions/{out['session']}")[2]["host"] is False
        assert client.call("GET", "/api/v1/status")[2]["channels"] == [{"private": True}]
        assert prov.connections == {"/live/1.ts": 1}
    finally:
        privacy.set_private(False)
        privacy.playback_stopped()
    # Private viewing over, and that playback: said as before.
    assert Client(api, phone).call("GET", f"/api/v1/sessions/{out['session']}")[2]["host"] is True


def test_repeated_phone_open_while_the_host_buffer_starts_gets_one_session(watching, monkeypatch):
    import threading

    from tests.test_server_host import _live, _window
    home, api, host, prov = watching
    monkeypatch.setattr(home, "total", lambda: 1)
    phone, did = _pair(api, "watch", name="Phone", kind="phone")
    body = {"source": "p1", "stream": "1", "private": False}
    _window(host, _live("1"))
    host.app = 1
    buf = host.pool().acquire(f"http://127.0.0.1:{prov.server_address[1]}/live/1.ts",
                              "on-screen", "player", source="p1")
    monkeypatch.setattr(home.restream, "_app_session", lambda pid, sid: buf if sid == "1" else None)
    opening, resume = threading.Event(), threading.Event()
    real = home.restream.first_data

    def wait(v):
        opening.set()
        return resume.wait(5) and real(v)

    monkeypatch.setattr(home.restream, "first_data", wait)
    first = []
    worker = threading.Thread(target=lambda: first.append(_open(api, phone, body)), daemon=True)
    worker.start()
    try:
        assert opening.wait(5)
        assert _open(api, phone, dict(body, stream="2"))[0] == 409
        assert _open(api, phone, dict(body, private=True))[0] == 409
        sessions = ss.sessions_of(api)
        # Release the first POST only when the duplicate is actually waiting.
        event = sessions._opening_live[(did, ss.read_ask(body))]
        original = event.wait

        def release(timeout):
            resume.set()
            return original(timeout)

        monkeypatch.setattr(event, "wait", release)
        status, _, again = _open(api, phone, body)
    finally:
        resume.set()
        worker.join(6)
    assert first[0][0] == 201 and status == 200
    assert again["session"] == first[0][2]["session"] and "stream_key" not in again
    assert not sessions._opening_live and len(sessions.all()) == 1
    assert prov.connections == {"/live/1.ts": 1}


def test_join_cannot_open_an_idle_tuner_or_move_an_independent_viewer(watching):
    home, api, _host, prov = watching
    leader, _ = _pair(api, "watch", name="TV", kind="desktop")
    other, _ = _pair(api, "watch", name="MacBook", kind="desktop")
    kid, _ = _pair(api, "watch", kids=True)
    path = "/api/v1/sessions/join"
    channel = {"source": "p1", "stream": "1"}
    join = dict(channel, follow="live")
    assert Client(api, other).call("POST", path, join)[0] == 503
    assert Client(api, kid).call("POST", path, join)[0] == 403
    assert not prov.connections and home.restream.in_use() == 0
    first = _open(api, leader, channel)[2]
    second = _open(api, other, channel)[2]
    change = dict(channel, stream="2", replaces=first["session"])
    assert _open(api, leader, change)[0] == 409
    assert _read(api, f"/api/v1/sessions/{second['session']}/stream.ts", other)[0] == 200
    assert prov.connections == {"/live/1.ts": 1}


def test_join_tracks_the_first_desktop_on_one_connection_even_after_a_refused_zap(watching):
    home, api, _host, prov = watching
    leader, _ = _pair(api, "watch", name="TV", kind="desktop")
    mac, _ = _pair(api, "record", name="MacBook", kind="desktop")
    client = Client(api, mac)
    first = _open(api, leader, {"source": "p1", "stream": "1"})[2]
    row, = client.call("GET", "/api/v1/status")[2]["channels"]
    assert row["devices"] == ["TV"] and first["session"] not in json.dumps(row)
    join = {"source": "p1", "stream": "1", "follow": row["follow"]}
    path = "/api/v1/sessions/join"
    assert client.call("POST", path, dict(join, follow="bad"))[0] == 422
    assert client.call("POST", path, dict(join, stream="2"))[0] != 201
    assert prov.connections == {"/live/1.ts": 1}
    status, _, shared = client.call("POST", path, join)
    assert status == 201 and shared["shared"] and home.restream.in_use() == 1
    change = {"source": "p1", "stream": "9", "replaces": first["session"]}
    assert _open(api, leader, change)[0] == 503
    assert _read(api, f"/api/v1/sessions/{shared['session']}/stream.ts", mac)[0] == 200
    status, _, second = _open(api, leader, dict(change, stream="2"))
    assert status == 201, second
    now, = client.call("GET", "/api/v1/status")[2]["channels"]
    assert now["stream"] == "2" and now["follow"] == row["follow"]
    assert client.call("POST", path, join)[0] != 201
    status, _, again = client.call("POST", path, dict(join, stream="2", replaces=shared["session"]))
    if status == 404:
        status, _, again = client.call("POST", path, dict(join, stream="2"))
    assert status == 201 and again["shared"] and home.restream.in_use() == 1
    assert prov.connections["/live/2.ts"] == 1


def test_the_full_account_is_said_by_scope(watching):
    home, api, host, _provider = watching
    tv, _ = _pair(api, "watch", name="Living room TV")
    rec, _ = _pair(api, "record", name="Tablet")
    admin, _ = _pair(api, "admin", name="MacBook", kind="desktop")
    held = _open(api, tv, {"source": "p1", "stream": "1"})[2]
    status, _h, err = _open(api, rec, {"source": "p1", "stream": "2"})
    assert status == 409 and err["error"]["code"] == "connection_limit"
    assert err["error"]["holders"] == [{"taken": True, "channel": "One", "source": "p1",
                                        "stream": "1"}], "the channel, never the device"
    status, _h, err = _open(api, admin, {"source": "p1", "stream": "2"})
    assert status == 409
    assert err["error"]["holders"] == [{"device": "Living room TV", "channel": "One",
                                        "source": "p1", "stream": "1",
                                        "sessions": [held["session"]]}]
    # The server's own: a watch device never hears of a recording.
    assert Client(api, tv).call("DELETE", f"/api/v1/sessions/{held['session']}")[0] == 204
    home.restream.grace = 0.0
    home.restream.housekeep()
    host.app = 1
    host.recs = {"now": [{"title": "News at Nine", "channel": "One", "state": "recording",
                          "private": False, "source_name": "Home"}], "next": [], "more": 0}
    status, _h, err = _open(api, tv, {"source": "p1", "stream": "2"})
    assert status == 409 and err["error"]["holders"] == [{"device": "the server"}]
    assert "recording" not in json.dumps(err).lower() and "News" not in json.dumps(err)
    err = _open(api, rec, {"source": "p1", "stream": "2"})[2]
    assert err["error"]["holders"] == [{"device": "the server", "recording": "News at Nine"}]


def test_the_full_account_names_the_channel_the_server_s_window_plays(watching):
    home, api, host, _provider = watching
    tv, _ = _pair(api, "watch", name="Living room TV")
    kid, _ = _pair(api, "watch", kids=True, name="Tablet")
    host.app = 1
    host.playing = [{"stream": "1", "private": False}]
    status, _h, err = _open(api, tv, {"source": "p1", "stream": "2"})
    assert status == 409 and err["error"]["holders"] == [
        {"device": "the server", "channel": "One", "source": "p1", "stream": "1"}]
    # Not in a kids device's lineup: the channel goes unnamed to it.
    host.playing = [{"stream": "5", "private": False}]
    assert _open(api, kid, {"source": "p1", "stream": "2"})[2]["error"]["holders"] == [
        {"device": "the server"}]
    # Private: as before, nothing of what.
    host.playing = [{"stream": "1", "private": True}]
    assert _open(api, tv, {"source": "p1", "stream": "2"})[2]["error"]["holders"] == [
        {"device": "the server"}]
    # What the host says is read as from outside.
    host.playing = [{"stream": "1/../x", "private": False}, "nonsense"]
    assert home.app_playing("p1") == []
    host.playing = [{"stream": "1"}]
    assert home.app_playing("p1") == [{"stream": "1", "private": True}], \
        "not said to be shown is private"


def test_a_watch_that_could_not_count_is_told_to_ask_again_not_that_it_is_full(watching):
    # N2: every try met the app taking or letting go a connection between its
    # two looks - nothing was counted, so it is no full account (no
    # connection_limit, no holders); a full one is still said as one.
    home, api, _host, prov = watching
    tv, _ = _pair(api, "watch", name="TV")
    r = home.restream
    real, bump = r._others, [True]

    def others(source: str) -> int:
        if bump[0]:
            with r._lock:
                r._epoch += 1
        return real(source)
    r._others = others
    status, h, err = _open(api, tv, {"source": "p1", "stream": "1"})
    assert status == 503 and err["error"]["code"] == "unavailable", err
    assert err["error"]["message"] == "its connections could not be counted"
    assert "holders" not in err["error"] and h.get("Retry-After") == "10"
    assert prov.connections == {}
    bump[0] = False
    assert _open(api, tv, {"source": "p1", "stream": "1"})[0] == 201
    kitchen, _ = _pair(api, "watch", name="Kitchen")
    status, _h, err = _open(api, kitchen, {"source": "p1", "stream": "2"})
    assert status == 409 and err["error"]["code"] == "connection_limit"


def test_a_session_ended_at_once_lets_its_unshared_channel_go_now(watching):
    """D2: ``DELETE ...?at_once=1`` - the device hands its stream to a
    connection of its own - lets the channel's connection go at once, never
    while another device watches it, and never for a session of another
    device's; a plain end keeps the grace."""
    home, api, _host, prov = watching
    home.restream.grace = 30.0
    mac, _ = _pair(api, "admin", name="MacBook", kind="desktop")
    tv, _ = _pair(api, "watch", name="TV")
    s = _open(api, mac, {"source": "p1", "stream": "1"})[2]
    assert Client(api, mac).call("DELETE", f"/api/v1/sessions/{s['session']}")[0] == 204
    assert home.restream.in_use() == 1, "a plain end keeps the grace"
    s = _open(api, mac, {"source": "p1", "stream": "1"})[2]
    path = f"/api/v1/sessions/{s['session']}?at_once=1"
    assert Client(api, mac).call("DELETE", path)[0] == 204
    assert home.restream.in_use() == 0, "handed to its own connection: gone at once"
    a = _open(api, mac, {"source": "p1", "stream": "1"})[2]
    b = _open(api, tv, {"source": "p1", "stream": "1"})[2]
    assert b["shared"] is True
    assert Client(api, mac).call("DELETE", f"/api/v1/sessions/{a['session']}?at_once=1")[0] == 204
    assert home.restream.in_use() == 1, "another device watches it still"
    # Another device's session stopped by an admin keeps its grace.
    assert Client(api, mac).call("DELETE", f"/api/v1/sessions/{b['session']}?at_once=1")[0] == 204
    assert home.restream.in_use() == 1, "at_once is a device's own word alone"


def test_a_device_s_unread_session_gives_way_to_its_new_one(watching, monkeypatch):
    """An app swiped away or crashed cannot say goodbye: on one tuner its
    next session takes the place of its own that nobody reads, as
    ``replaces`` would - a new session with a key of its own, on the
    channel's one connection - instead of a 409 for SESSION_IDLE_S."""
    home, api, _host, prov = watching
    monkeypatch.setattr(home, "total", lambda: 1)
    phone, _ = _pair(api, "watch", name="Phone", kind="phone")
    first = _open(api, phone, {"source": "p1", "stream": "1"})[2]
    assert _read(api, f"/api/v1/sessions/{first['session']}/stream.ts", phone)[0] == 200
    _read_ended(api, phone, first["session"])
    # The same channel again, knowing neither the id nor the key.
    status, _h, again = _open(api, phone, {"source": "p1", "stream": "1"})
    assert status == 201 and again["replaced"] == first["session"], again
    assert again["session"] != first["session"] and len(again["stream_key"]) == 22
    assert Client(api, phone).call("GET", f"/api/v1/sessions/{first['session']}")[0] == 404
    path = f"/api/v1/sessions/{again['session']}/stream.ts?key={again['stream_key']}"
    assert _read(api, path)[0] == 200
    _read_ended(api, phone, again["session"])
    assert prov.connections == {"/live/1.ts": 1}, "the channel's one connection, never opened again"
    # Another channel: its connection handed over, one session left.
    status, _h, other = _open(api, phone, {"source": "p1", "stream": "2"})
    assert status == 201 and other["replaced"] == again["session"], other
    assert [s.id for s in api.sessions.all()] == [other["session"]]
    assert home.restream.in_use() == 1


def _one_connection(home, monkeypatch, limit=1):
    """Several sources, each account with *limit* connections: the server
    has more tuners in all than the account asked for has."""
    monkeypatch.setattr(home, "total", lambda: 3)
    monkeypatch.setattr(home, "limit", lambda pid: limit)
    monkeypatch.setattr(home.restream, "_total", lambda: 3)
    monkeypatch.setattr(home.restream, "_limit", lambda pid: limit)


def test_a_lost_answer_never_keeps_a_device_out_of_its_own_account(watching, monkeypatch):
    """The answer to a channel's POST was lost (a phone going from 5G to
    Wi-Fi): the app knows no session to replace or end, and its own unread
    one held the account's only connection for 30 s - other sources with
    room beside it. It gives way; another device's never does."""
    home, api, _host, _prov = watching
    _one_connection(home, monkeypatch)
    phone, _ = _pair(api, "watch", name="Phone", kind="phone")
    tv, _ = _pair(api, "watch", name="TV")
    lost = _open(api, phone, {"source": "p1", "stream": "1"})[2]
    status, _h, err = _open(api, tv, {"source": "p1", "stream": "2"})
    assert status == 409 and err["error"]["code"] == "connection_limit", err
    status, _h, new = _open(api, phone, {"source": "p1", "stream": "2"})
    assert status == 201 and new["replaced"] == lost["session"], new
    assert [s.id for s in api.sessions.all()] == [new["session"]]
    assert home.restream.in_use() == 1


def test_a_picture_only_just_opened_is_left_alone_where_there_are_more(watching, monkeypatch):
    """Two connections, a grid of pictures on one device: the third is
    refused, never put in the place of one about to be read."""
    home, api, _host, _prov = watching
    _one_connection(home, monkeypatch, limit=2)
    mac, _ = _pair(api, "watch", name="MacBook", kind="desktop")
    a, b = (_open(api, mac, {"source": "p1", "stream": n})[2]["session"] for n in "12")
    status, _h, err = _open(api, mac, {"source": "p1", "stream": "3"})
    assert status == 409 and err["error"]["code"] == "connection_limit", err
    monkeypatch.setattr(ss, "UNREAD_LEAST_S", 0.0)
    status, _h, c = _open(api, mac, {"source": "p1", "stream": "3"})
    assert status == 201 and c["replaced"] == a, c
    assert {s.id for s in api.sessions.all()} == {b, c["session"]}


def test_one_channel_tapped_many_times_leaves_room_for_the_next(watching, monkeypatch):
    """The same channel asked for again and again while it opens is one
    channel: it never takes up the device's tuners for the one after it."""
    import threading
    home, api, _host, _prov = watching
    _one_connection(home, monkeypatch)
    phone, _ = _pair(api, "watch", name="Phone", kind="phone")
    waits, go = home.restream.first_data, threading.Event()

    def slow(v, timeout=None):
        if v.channel.stream == "1":
            while not go.is_set() and not home.restream.viewer_gone(v):
                time.sleep(0.01)
            return False
        return waits(v, timeout)
    monkeypatch.setattr(home.restream, "first_data", slow)
    got: list = []
    taps = [threading.Thread(target=lambda: got.append(
        _open(api, phone, {"source": "p1", "stream": "1"})[0]), daemon=True) for _ in range(5)]
    for t in taps:
        t.start()
    _until(lambda: len(ss.sessions_of(api)._zaps.get(next(iter(ss.sessions_of(api)._zaps), ""), ())) == 5)
    status, _h, new = _open(api, phone, {"source": "p1", "stream": "2"})
    go.set()
    for t in taps:
        t.join(10)
    assert status == 201, new
    assert got == [409] * 5 and home.restream.in_use() == 1


@pytest.mark.parametrize("slow", [0.0, 0.05])
@pytest.mark.parametrize("seed", range(4))
def test_whatever_is_tapped_the_last_channel_picked_plays(watching, monkeypatch, seed, slow):
    """A beginner tapping here and there: channels asked for on top of each
    other, with and without the session to replace, answers lost, sessions
    ended twice, a window slow to answer (*slow*). Never two connections,
    and the channel picked last plays."""
    import random
    import threading
    home, api, host, _prov = watching
    _one_connection(home, monkeypatch)
    use = host.app_use
    monkeypatch.setattr(host, "app_use", lambda pid: (time.sleep(slow), use(pid))[1])
    rng = random.Random(seed)
    phone, _ = _pair(api, "watch", name="Phone", kind="phone")
    known: list[str] = []
    newest: list = [None]
    most, stop = [0], threading.Event()

    def watch():
        while not stop.wait(0.002):
            most[0] = max(most[0], home.restream.in_use())
    threading.Thread(target=watch, daemon=True).start()

    def tap(stream, lost, name):
        body = {"source": "p1", "stream": stream}
        if name and known:
            body["replaces"] = known[-1]
        mine = newest[0] = object()
        status, _h, got = _open(api, phone, body)
        if status == 404 and newest[0] is mine:     # an older tap is let be
            status, _h, got = _open(api, phone, {"source": "p1", "stream": stream})
        if status in (200, 201) and not lost:
            known.append(got["session"])
        return status, got
    taps = []
    for _ in range(14):
        args = rng.choice("123"), rng.random() < 0.3, rng.random() < 0.6
        if rng.random() < 0.2 and known:
            for _n in range(2):
                Client(api, phone).call("DELETE", f"/api/v1/sessions/{known[-1]}?at_once=1")
        t = threading.Thread(target=tap, args=args, daemon=True)
        t.start()
        taps.append(t)
        time.sleep(rng.choice((0.0, 0.01, 0.1, 0.3)))
    time.sleep(0.03)                # the last tap is sent last
    want = rng.choice("123")
    began = time.monotonic()
    status, got = tap(want, False, bool(seed % 2))
    took = time.monotonic() - began
    for t in taps:
        t.join(20)
    assert status in (200, 201), got
    assert took < 5, took
    status, _h, data = _read(api, f"/api/v1/sessions/{got['session']}/stream.ts", phone)
    stop.set()
    assert status == 200 and data[:1] == b"\x47"
    # The last channel tapped twice may leave another session on it.
    assert {s.stream for s in api.sessions.all()} == {want}
    assert most[0] <= 1 and home.restream.in_use() == 1


def test_a_session_being_read_or_cast_never_gives_way(watching, monkeypatch):
    """A session read now - a player playing - and a cast (a TV paused)
    keep their place: the device's new one is refused as before."""
    home, api, _host, _prov = watching
    monkeypatch.setattr(home, "total", lambda: 1)
    phone, _ = _pair(api, "watch", name="Phone", kind="phone")
    s = _open(api, phone, {"source": "p1", "stream": "1"})[2]
    c = Client(api)
    conn = _Conn(api.port, c.ctx, c.name)
    try:
        conn.request("GET", f"/api/v1/sessions/{s['session']}/stream.ts",
                     headers={"Authorization": f"Bearer {phone}"})
        r = conn.getresponse()
        assert r.status == 200 and r.read(188)[:1] == b"\x47"
        status, _h, err = _open(api, phone, {"source": "p1", "stream": "2"})
        assert status == 409 and err["error"]["code"] == "too_many_sessions", err
        assert Client(api, phone).call("GET", f"/api/v1/sessions/{s['session']}")[0] == 200
    finally:
        conn.close()
    assert Client(api, phone).call("DELETE", f"/api/v1/sessions/{s['session']}?at_once=1")[0] == 204
    cast = _open(api, phone, {"source": "p1", "stream": "1", "cast": "here"})
    assert cast[0] == 201, cast
    status, _h, err = _open(api, phone, {"source": "p1", "stream": "2"})
    assert status == 409 and err["error"]["code"] == "too_many_sessions", err
    assert Client(api, phone).call("GET", f"/api/v1/sessions/{cast[2]['session']}")[0] == 200


def test_a_private_session_is_named_to_nobody(watching_private):
    home, api, _host, prov, memory = watching_private
    mac, _ = _pair(api, "watch", name="MacBook", kind="desktop")
    admin, _ = _pair(api, "admin", name="Admin")
    tv, _ = _pair(api, "watch", name="TV")
    s = _open(api, mac, {"source": "p1", "stream": "1", "private": True})[2]
    assert s["private"] is True
    assert home.restream.session_of("p1", "1").store.root.parent == memory
    st = Client(api, admin).call("GET", "/api/v1/status")[2]
    assert st["channels"] == [{"private": True}]
    assert Client(api, tv).call("GET", "/api/v1/status")[2]["channels"] == [{"private": True}]
    join = {"source": "p1", "stream": "1", "follow": "live"}
    assert Client(api, tv).call("POST", "/api/v1/sessions/join", join)[0] == 503
    err = _open(api, admin, {"source": "p1", "stream": "2"})[2]
    assert err["error"]["holders"] == [{"device": "MacBook", "private": True}]
    err = _open(api, tv, {"source": "p1", "stream": "2"})[2]
    assert err["error"]["holders"] == [{"taken": True}]
    listed = Client(api, admin).call("GET", "/api/v1/sessions")[2]["items"]
    assert listed == [{"session": s["session"], "direct": False, "private": True,
                       "expires_idle": 30, "device": "MacBook"}]
    # Its session ends: during the grace the channel is named nowhere still.
    assert Client(api, mac).call("DELETE", f"/api/v1/sessions/{s['session']}")[0] == 204
    st = Client(api, admin).call("GET", "/api/v1/status")[2]
    assert st["channels"] == [{"private": True}]


def test_a_private_session_without_memory_opens_nothing(watching):
    home, api, _host, prov = watching
    mac, _ = _pair(api, "watch", name="MacBook", kind="desktop")
    status, _h, err = _open(api, mac, {"source": "p1", "stream": "1", "private": True})
    assert status == 409 and err["error"]["code"] == "private_unavailable"
    assert prov.connections == {} and home.restream.in_use() == 0


def test_a_refused_change_of_channel_leaves_the_old_one_playing(watching):
    home, api, _host, prov = watching
    mac, _ = _pair(api, "watch", name="MacBook", kind="desktop")
    s = _open(api, mac, {"source": "p1", "stream": "1"})[2]
    _read(api, f"/api/v1/sessions/{s['session']}/stream.ts", mac)
    status, _h, err = _open(api, mac, {"source": "p1", "stream": "9", "replaces": s["session"]})
    assert status == 503 and err["error"]["code"] == "no_data"
    st = Client(api, mac).call("GET", f"/api/v1/sessions/{s['session']}")
    assert st[0] == 200 and st[2]["stream"] == "1"
    status, _h, data = _read(api, f"/api/v1/sessions/{s['session']}/stream.ts", mac)
    assert status == 200 and data[:1] == b"\x47", "the old channel plays on"
    assert home.restream.in_use() == 1
    status, _h, new = _open(api, mac, {"source": "p1", "stream": "2", "replaces": s["session"]})
    assert status == 201 and new["replaced"] == s["session"]
    assert Client(api, mac).call("GET", f"/api/v1/sessions/{s['session']}")[0] == 404
    assert home.restream.in_use() == 1, "one connection on an account of one"


def test_a_direct_hold_is_counted_renewed_replaced_and_never_refused(watching, monkeypatch):
    home, api, host, _provider = watching
    mac, _ = _pair(api, "watch", name="MacBook", kind="desktop")
    kid, _ = _pair(api, "watch", kids=True, name="Kid's tablet")
    admin, _ = _pair(api, "admin", name="Admin")
    tv, _ = _pair(api, "watch", name="TV")
    status, _h, d = _open(api, mac, {"source": "p1", "direct": True,
                                     "title": "A film\u202e\x1b[31m " + "x" * 300})
    assert status == 201 and d["direct"] and d["expires_idle"] == 120
    assert home.restream.in_use() == 1
    err = _open(api, tv, {"source": "p1", "stream": "1"})[2]
    assert err["error"]["holders"] == [{"taken": True}]
    err = _open(api, admin, {"source": "p1", "stream": "1"})[2]
    [h] = err["error"]["holders"]
    assert h["device"] == "MacBook" and h["direct"] and h["session"] == d["session"]
    assert h["title"].startswith("A film") and len(h["title"]) <= 120 and "\x1b" not in h["title"]
    status, _h, d2 = _open(api, mac, {"source": "p1", "direct": True})
    assert status == 201 and d2["replaced"] == d["session"] and home.restream.in_use() == 1
    assert home.restream.make_room("p1", 1) == 0, "never let go by the server"
    status, _h, k = _open(api, kid, {"source": "p1", "direct": True, "title": "Cartoons"})
    assert status == 201
    assert api.sessions.find(api.store.by_token(kid), k["session"]).title == ""
    # Renewed, it lasts; not renewed, it ends.
    monkeypatch.setattr(ss, "DIRECT_IDLE_S", 0.2)
    time.sleep(0.3)
    assert Client(api, mac).call("GET", f"/api/v1/sessions/{d2['session']}")[0] == 200
    api.sessions.look()
    assert Client(api, mac).call("GET", f"/api/v1/sessions/{d2['session']}")[0] == 200
    time.sleep(0.3)
    api.sessions.look()
    assert Client(api, mac).call("GET", f"/api/v1/sessions/{d2['session']}")[0] == 404


def test_a_direct_hold_if_room_is_held_only_with_room_and_never_counts_twice(watching):
    """``"if_room": true``: the room counted and the hold made under the one
    lock - a full account is 409 connection_limit with its holders and
    nothing held; the device's own hold it replaces is no connection more."""
    home, api, host, prov = watching
    mac, _ = _pair(api, "admin", name="MacBook", kind="desktop")
    tv, _ = _pair(api, "watch", name="Living room TV")
    status, _h, d = _open(api, mac, {"source": "p1", "direct": True, "if_room": True,
                                     "title": "Film A"})
    assert status == 201 and home.restream.in_use() == 1, d
    # Replacing its own: the same one connection, so there is room.
    status, _h, d2 = _open(api, mac, {"source": "p1", "direct": True, "if_room": True,
                                      "title": "Film B"})
    assert status == 201 and d2["replaced"] == d["session"] and home.restream.in_use() == 1
    assert Client(api, mac).call("DELETE", f"/api/v1/sessions/{d2['session']}")[0] == 204
    assert home.restream.in_use() == 0
    # Another device took the account's one connection: refused, nothing held.
    s = _open(api, tv, {"source": "p1", "stream": "1"})[2]
    _read(api, f"/api/v1/sessions/{s['session']}/stream.ts", tv)
    status, _h, err = _open(api, mac, {"source": "p1", "direct": True, "if_room": True})
    assert status == 409 and err["error"]["code"] == "connection_limit", err
    [h] = err["error"]["holders"]
    assert h["device"] == "Living room TV"
    assert home.restream.in_use() == 1 and not [x for x in api.sessions.all() if x.direct]
    # Without if_room it is held all the same - the person was asked first.
    status, _h, d3 = _open(api, mac, {"source": "p1", "direct": True})
    assert status == 201 and home.restream.in_use() == 2
    for bad in ({"source": "p1", "direct": True, "if_room": "yes"},
                {"source": "p1", "stream": "1", "if_room": True}):
        status, _h, err = _open(api, mac, bad)
        assert status == 422 and err["error"]["field"] == "if_room", err


def test_two_devices_asking_if_room_at_once_get_one_connection(watching):
    """The race the desktop's counts left open: two asks at the same moment
    for the account's last connection - one is held, the other refused."""
    import threading
    home, api, host, _prov = watching
    a, _ = _pair(api, "watch", name="Phone")
    b, _ = _pair(api, "watch", name="Tablet")
    got: list = []
    go = threading.Barrier(2)

    def ask(token):
        go.wait()
        got.append(_open(api, token, {"source": "p1", "direct": True, "if_room": True})[0])
    ts = [threading.Thread(target=ask, args=(t,)) for t in (a, b)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    assert sorted(got) == [201, 409], got
    assert home.restream.in_use() == 1


def test_an_external_player_s_hold_is_kept_beside_the_device_s_own(watching, monkeypatch):
    # F5: one hold per device and kind - a film played in the app never
    # replaces the external player's, nor the reverse; each is counted (on
    # an account of two: never more on one source than it allows).
    home, api, _host, _provider = watching
    monkeypatch.setattr(home, "limit", lambda _pid: 2)
    mac, _ = _pair(api, "watch", name="MacBook", kind="desktop")
    status, _h, ext = _open(api, mac, {"source": "p1", "direct": True, "external": True})
    assert status == 201 and ext["external"] is True and home.restream.in_use() == 1
    status, _h, own = _open(api, mac, {"source": "p1", "direct": True, "title": "Film"})
    assert status == 201 and "replaced" not in own and "external" not in own
    assert home.restream.in_use() == 2, "both counted"
    status, _h, own2 = _open(api, mac, {"source": "p1", "direct": True})
    assert own2["replaced"] == own["session"] and home.restream.in_use() == 2
    status, _h, ext2 = _open(api, mac, {"source": "p1", "direct": True, "external": True})
    assert ext2["replaced"] == ext["session"] and home.restream.in_use() == 2
    items = Client(api, mac).call("GET", "/api/v1/sessions")[2]["items"]
    assert sorted(bool(i.get("external")) for i in items) == [False, True]
    status, _h, err = _open(api, mac, {"source": "p1", "stream": "1", "external": True})
    assert status == 422 and err["error"]["field"] == "external"
    status, _h, err = _open(api, mac, {"source": "p1", "direct": True, "external": "yes"})
    assert status == 422 and err["error"]["field"] == "external"


def test_an_external_player_s_hold_is_the_desktop_app_s_alone(watching):
    # A phone or a TV plays only in itself: an external hold from one would
    # be a second connection counted with nothing read.
    home, api, _host, _provider = watching
    tv, _ = _pair(api, "watch", name="TV", kind="android-tv")
    status, _h, err = _open(api, tv, {"source": "p1", "direct": True, "external": True})
    assert status == 422 and err["error"]["field"] == "external"
    assert home.restream.in_use() == 0
    status, _h, own = _open(api, tv, {"source": "p1", "direct": True})
    assert status == 201 and home.restream.in_use() == 1, "its own player's as ever"


def _one_ask_at_a_time(home, api, monkeypatch, n, body, token):
    """*n* asks of *body* at once, the first held in the restream until the
    rest wait for it: (statuses, answers, hold_direct's calls, the most
    holds counted on its source meanwhile)."""
    import threading

    Client(api, token).call("GET", "/api/v1/sessions")      # the sessions made
    sessions = api.sessions
    gate, inside = threading.Event(), threading.Event()
    real = home.restream.hold_direct
    calls, most = [0], [0]

    def hold_direct(*a, **k):
        calls[0] += 1
        inside.set()
        gate.wait(10)
        h = real(*a, **k)
        most[0] = max(most[0], home.restream.in_use(body["source"]))
        return h
    monkeypatch.setattr(home.restream, "hold_direct", hold_direct)
    waiting = [0]
    real_wait = sessions._hold_done.wait_for

    def wait_for(pred, timeout=None):
        waiting[0] += 1
        return real_wait(pred, timeout)
    monkeypatch.setattr(sessions._hold_done, "wait_for", wait_for)
    out: list = []
    ts = [threading.Thread(target=lambda: out.append(_open(api, token, dict(body))))
          for _ in range(n)]
    for t in ts:
        t.start()
    assert inside.wait(10)
    deadline = time.monotonic() + 10
    while waiting[0] < n - 1 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert waiting[0] == n - 1, "the others wait for the one on its way"
    gate.set()
    for t in ts:
        t.join(10)
    monkeypatch.setattr(home.restream, "hold_direct", real)
    monkeypatch.setattr(sessions._hold_done, "wait_for", real_wait)
    return [o[0] for o in out], [o[2] for o in out], calls[0], most[0]


def test_holds_asked_at_once_leave_one_per_kind_and_a_flood_is_capped(watching, monkeypatch):
    # A device sending many holds of one kind at once - a race, or a device
    # meaning to pin the account - asks the restream once: the one ask of
    # the kind on its way, the rest wait and take its answer, so nothing is
    # counted past it meanwhile. A flood past its tuners and the two kinds
    # is refused.
    from dopeiptv.services import server_sessions as ss
    home, api, _host, _provider = watching
    monkeypatch.setattr(home, "limit", lambda _pid: 2)
    mac, mac_id = _pair(api, "watch", name="Mac", kind="desktop")
    for kind in (False, True, False):
        before = home.restream.in_use("p1")
        status, answers, calls, most = _one_ask_at_a_time(
            home, api, monkeypatch, 12, {"source": "p1", "direct": True, "external": kind}, mac)
        assert status == [201] * 12, status
        assert calls == 1 and len({a["session"] for a in answers}) == 1, answers
        assert most <= before + 1, "one new hold counted at a time, never twelve"
        items = Client(api, mac).call("GET", "/api/v1/sessions")[2]["items"]
        assert sorted(bool(i.get("external")) for i in items).count(kind) == 1, items
    assert home.restream.in_use() == 2, "one hold per kind, each counted"
    assert not api.sessions._asking and not api.sessions._asking_hold
    # The server's sessions in all: SESSIONS_MAX - here the rest of them
    # asked for at this moment by other devices.
    sessions = api.sessions
    with sessions._lock:
        sessions._asking["d_others"] = ss.SESSIONS_MAX - len(sessions._by_id)
    status, _h, _own = _open(api, mac, {"source": "p1", "direct": True})
    assert status == 201, "its own older hold replaced: not counted"
    tv, _ = _pair(api, "watch", name="TV")
    status, _h, err = _open(api, tv, {"source": "p1", "direct": True})
    assert status == 409 and err["error"]["code"] == "too_many_sessions", err
    with sessions._lock:
        sessions._asking.pop("d_others")
    # A device's own: its tuners and the two kinds of hold - one more asked
    # while as many of its are on their way is refused.
    with sessions._lock:
        held = sum(1 for x in sessions._by_id.values() if x.device_id == mac_id)
        sessions._asking[mac_id] = max(1, int(home.total())) + ss.HOLD_KINDS - held + 1
    status, _h, err = _open(api, mac, {"source": "p1", "direct": True})
    assert status == 409 and err["error"]["code"] == "too_many_sessions", err
    with sessions._lock:
        sessions._asking.pop(mac_id)


def test_an_ask_unlike_the_one_on_its_way_waits_and_replaces_it(watching, monkeypatch):
    # Of one kind but not the same ask (private, or another title): it waits
    # for the one on its way and replaces it - never takes its answer, which
    # would keep another title, or a title on a private play.
    home, api, _host, _provider = watching
    mac, _ = _pair(api, "watch", name="Mac", kind="desktop")
    import threading
    gate = threading.Event()
    real = home.restream.hold_direct
    calls = [0]

    def hold_direct(*a, **k):
        calls[0] += 1
        if calls[0] == 1:
            gate.wait(10)
        return real(*a, **k)
    monkeypatch.setattr(home.restream, "hold_direct", hold_direct)
    first: list = []
    t = threading.Thread(target=lambda: first.append(
        _open(api, mac, {"source": "p1", "direct": True, "title": "Film A"})))
    t.start()
    deadline = time.monotonic() + 10
    while calls[0] < 1 and time.monotonic() < deadline:
        time.sleep(0.01)
    second: list = []
    t2 = threading.Thread(target=lambda: second.append(
        _open(api, mac, {"source": "p1", "direct": True, "private": True})))
    t2.start()
    time.sleep(0.2)
    assert calls[0] == 1, "it waits for the one on its way"
    gate.set()
    t.join(10)
    t2.join(10)
    assert first[0][0] == 201 and second[0][0] == 201
    assert second[0][2]["session"] != first[0][2]["session"]
    assert second[0][2]["replaced"] == first[0][2]["session"] and calls[0] == 2
    items = Client(api, mac).call("GET", "/api/v1/sessions")[2]["items"]
    assert [i["session"] for i in items] == [second[0][2]["session"]]
    assert items[0]["private"] is True and home.restream.in_use() == 1


def test_one_on_its_way_that_fails_leaves_the_next_to_ask_itself(watching, monkeypatch):
    # The ask on its way refused (the server stopping): those waiting for it
    # ask themselves - no answer of its taken.
    from dopeiptv.core import restream as rs
    home, api, _host, _provider = watching
    mac, _ = _pair(api, "watch", name="Mac", kind="desktop")
    import threading
    gate = threading.Event()
    real = home.restream.hold_direct
    calls = [0]

    def hold_direct(*a, **k):
        calls[0] += 1
        if calls[0] == 1:
            gate.wait(10)
            raise rs.Busy(rs.STOPPING, "the server is stopping")
        return real(*a, **k)
    monkeypatch.setattr(home.restream, "hold_direct", hold_direct)
    out: list = []
    ts = [threading.Thread(target=lambda: out.append(_open(api, mac, {"source": "p1",
                                                                       "direct": True})))
          for _ in range(2)]
    for th in ts:
        th.start()
    deadline = time.monotonic() + 10
    while calls[0] < 1 and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.2)
    gate.set()
    for th in ts:
        th.join(10)
    assert sorted(o[0] for o in out) == [201, 503] and calls[0] == 2
    assert home.restream.in_use() == 1


def test_an_ask_that_waits_too_long_for_the_one_on_its_way_is_told_so(watching, monkeypatch):
    from dopeiptv.services import server_sessions as ss
    home, api, _host, _provider = watching
    mac, _ = _pair(api, "watch", name="Mac", kind="desktop")
    import threading
    gate = threading.Event()
    real = home.restream.hold_direct
    calls = [0]

    def hold_direct(*a, **k):
        calls[0] += 1
        gate.wait(10)
        return real(*a, **k)
    monkeypatch.setattr(home.restream, "hold_direct", hold_direct)
    monkeypatch.setattr(ss, "WRITE_S", 0.2)
    first: list = []
    t = threading.Thread(target=lambda: first.append(_open(api, mac, {"source": "p1",
                                                                        "direct": True})))
    t.start()
    deadline = time.monotonic() + 10
    while calls[0] < 1 and time.monotonic() < deadline:
        time.sleep(0.01)
    try:
        status, h, err = _open(api, mac, {"source": "p1", "direct": True})
        assert status == 503 and err["error"]["code"] == "unavailable", err
        assert calls[0] == 1
    finally:
        gate.set()
        t.join(10)
    assert first[0][0] == 201


def test_a_device_at_its_cap_asking_again_for_a_hold_it_has_is_not_refused(watching):
    # T2: a hold that replaces the device's own of its kind is no new hold -
    # a device at its full cap renewing its play this way keeps it.
    from dopeiptv.services import server_sessions as ss
    home, api, _host, _provider = watching
    mac, mac_id = _pair(api, "watch", name="Mac", kind="desktop")
    _s, _h, held = _open(api, mac, {"source": "p1", "direct": True})
    sessions = api.sessions
    most = max(1, int(home.total())) + ss.HOLD_KINDS
    with sessions._lock:
        sessions._asking[mac_id] = most - 1     # with its hold: at its cap
    try:
        status, _h, again = _open(api, mac, {"source": "p1", "direct": True})
        assert status == 201 and again["replaced"] == held["session"], again
        status, _h, err = _open(api, mac, {"source": "p1", "stream": "1"})
        assert status == 409 and err["error"]["code"] == "too_many_sessions", \
            "a session is a new one"
    finally:
        with sessions._lock:
            sessions._asking.pop(mac_id)
    assert home.restream.in_use() == 1


def test_a_device_at_its_cap_asking_for_one_hold_at_once_is_not_refused(watching, monkeypatch):
    # The same hold asked several times at once by a device at its cap: the
    # first replaces its own, the rest take its answer - none refused (a
    # client refused so might stop renewing the hold it meant to keep).
    from dopeiptv.services import server_sessions as ss
    home, api, _host, _provider = watching
    mac, mac_id = _pair(api, "watch", name="Mac", kind="desktop")
    _open(api, mac, {"source": "p1", "direct": True})
    sessions = api.sessions
    with sessions._lock:
        sessions._asking[mac_id] = max(1, int(home.total())) + ss.HOLD_KINDS - 1
    try:
        status, answers, calls, _most = _one_ask_at_a_time(
            home, api, monkeypatch, 4, {"source": "p1", "direct": True}, mac)
    finally:
        with sessions._lock:
            sessions._asking.pop(mac_id)
    assert status == [201] * 4 and calls == 1 and len({a["session"] for a in answers}) == 1
    assert home.restream.in_use() == 1


def test_the_desktop_holds_no_more_on_a_source_than_its_account_allows(watching, monkeypatch):
    # M1: on an account of one, the desktop's player and an external player
    # are one connection there: the second hold on that source is refused -
    # also while the first is still on its way - and its own kind replaces.
    import threading
    home, api, _host, _provider = watching
    mac, _ = _pair(api, "watch", name="Mac", kind="desktop")
    assert home.limit("p1") == 1
    _s, _h, own = _open(api, mac, {"source": "p1", "direct": True})
    status, _h, err = _open(api, mac, {"source": "p1", "direct": True, "external": True})
    assert status == 409 and err["error"]["code"] == "too_many_sessions", err
    assert "source" in err["error"]["message"]
    status, _h, again = _open(api, mac, {"source": "p1", "direct": True})
    assert status == 201 and again["replaced"] == own["session"]
    assert home.restream.in_use("p1") == 1
    # One on its way counts there too.
    Client(api, mac).call("DELETE", f"/api/v1/sessions/{again['session']}")
    gate, inside = threading.Event(), threading.Event()
    real = home.restream.hold_direct

    def hold_direct(*a, **k):
        inside.set()
        gate.wait(10)
        return real(*a, **k)
    monkeypatch.setattr(home.restream, "hold_direct", hold_direct)
    first: list = []
    t = threading.Thread(target=lambda: first.append(_open(api, mac, {"source": "p1",
                                                                        "direct": True})))
    t.start()
    try:
        assert inside.wait(10)
        status, _h, err = _open(api, mac, {"source": "p1", "direct": True, "external": True})
        assert status == 409 and err["error"]["code"] == "too_many_sessions", err
    finally:
        gate.set()
        t.join(10)
    assert first[0][0] == 201 and home.restream.in_use("p1") == 1


def _sources_two(home, host, monkeypatch):
    two = [{"id": "p1", "name": "Home", "kind": "xtream", "server": "http://x.invalid"},
           {"id": "p2", "name": "Away", "kind": "xtream", "server": "http://y.invalid"}]
    monkeypatch.setattr(host, "sources", lambda: two)
    home.config.sources = {"p1": [], "p2": []}


def test_a_device_that_is_not_the_desktop_holds_one_hold_in_all(watching, monkeypatch):
    # M1: a TV that plays nothing cannot pin every served account - its hold
    # of one source replaces its hold of another, as before the desktop's
    # were per source; the account it left is another device's to use.
    home, api, host, _provider = watching
    _sources_two(home, host, monkeypatch)
    tv, _ = _pair(api, "watch", name="TV")
    kitchen, _ = _pair(api, "watch", name="Kitchen")
    _s, _h, a = _open(api, tv, {"source": "p1", "direct": True})
    status, _h, b = _open(api, tv, {"source": "p2", "direct": True})
    assert status == 201 and b["replaced"] == a["session"]
    assert home.restream.in_use("p1") == 0 and home.restream.in_use("p2") == 1
    status, _h, s = _open(api, kitchen, {"source": "p1", "stream": "1"})
    assert status == 201, s
    items = Client(api, tv).call("GET", "/api/v1/sessions")[2]["items"]
    assert [(i["source"], i["session"]) for i in items] == [("p2", b["session"])]


def test_a_kids_device_holds_only_a_source_its_lineup_has(watching, monkeypatch):
    # M1 and N3: a kids device's profile is served only p1 here: a hold on
    # p2 is no source to it; a hold whose source is no longer served ends at
    # its renewal, for any device.
    home, api, host, _provider = watching
    _sources_two(home, host, monkeypatch)
    profiles = [{"id": "me", "name": "Me"},
                {"id": "k1d5a0b1", "name": "Lisa", "kids": True, "only_allowed": True,
                 "allowed": {"p1": {"live": ["1"]}}}]
    api.store.settings.values["profiles_list"] = json.dumps(profiles)
    kid, _ = _pair(api, "watch", kids=True, name="Kid")
    status, _h, err = _open(api, kid, {"source": "p2", "direct": True})
    assert status == 404 and err["error"]["code"] == "not_found", err
    assert home.restream.in_use("p2") == 0
    status, _h, held = _open(api, kid, {"source": "p1", "direct": True})
    assert status == 201
    assert Client(api, kid).call("GET", f"/api/v1/sessions/{held['session']}")[0] == 200
    # Its profile no longer allows p1: the renewal ends it.
    profiles[1]["allowed"] = {"p2": {"live": ["1"]}}
    api.store.settings.values["profiles_list"] = json.dumps(profiles)
    assert Client(api, kid).call("GET", f"/api/v1/sessions/{held['session']}")[0] == 404
    assert home.restream.in_use("p1") == 0
    # Any device: the source taken out of server mode.
    mac, _ = _pair(api, "watch", name="Mac", kind="desktop")
    _s, _h, m = _open(api, mac, {"source": "p2", "direct": True})
    assert home.restream.in_use("p2") == 1
    home.config.sources = {"p1": []}
    assert Client(api, mac).call("GET", f"/api/v1/sessions/{m['session']}")[0] == 404
    assert home.restream.in_use("p2") == 0
    home.config.sources = {"p1": [], "p2": []}
    _s, _h, m2 = _open(api, mac, {"source": "p2", "direct": True})
    assert Client(api, mac).call("GET", f"/api/v1/sessions/{m2['session']}")[0] == 200


def test_holds_are_one_per_kind_and_source(watching, monkeypatch):
    # Two external players on two accounts: both held, each counted on its
    # own source - one on another source never replaces the other's (the
    # desktop's; accounts of two each, so a source holds two).
    home, api, host, _provider = watching
    _sources_two(home, host, monkeypatch)
    monkeypatch.setattr(home, "limit", lambda _pid: 2)
    mac, mac_id = _pair(api, "watch", name="Mac", kind="desktop")
    _s, _h, a = _open(api, mac, {"source": "p2", "direct": True, "external": True})
    _s, _h, b = _open(api, mac, {"source": "p1", "direct": True, "external": True})
    assert "replaced" not in b
    assert home.restream.in_use("p1") == 1 and home.restream.in_use("p2") == 1
    _s, _h, c = _open(api, mac, {"source": "p1", "direct": True, "external": True})
    assert c["replaced"] == b["session"], "its own kind and source replaced"
    _s, _h, d = _open(api, mac, {"source": "p1", "direct": True})
    assert "replaced" not in d, "the player's own beside the external one"
    items = Client(api, mac).call("GET", "/api/v1/sessions")[2]["items"]
    held = sorted((i["source"], bool(i.get("external"))) for i in items)
    assert held == [("p1", False), ("p1", True), ("p2", True)], items
    assert a["session"] in {i["session"] for i in items}
    assert home.restream.in_use("p1") == 2 and home.restream.in_use("p2") == 1
    # Its room: its tuners and the two kinds in all, whatever the sources -
    # with one session on its way the fourth hold is past it (M1: the cap
    # binds; per source served it never did).
    sessions = api.sessions
    most = max(1, int(home.total())) + 2
    assert most == 6
    with sessions._lock:
        sessions._asking[mac_id] = most - 3
    try:
        status, _h, e = _open(api, mac, {"source": "p2", "direct": True})
        assert status == 409 and e["error"]["code"] == "too_many_sessions", e
        with sessions._lock:
            sessions._asking[mac_id] = most - 4
        status, _h, e = _open(api, mac, {"source": "p2", "direct": True})
        assert status == 201, e
    finally:
        with sessions._lock:
            sessions._asking.pop(mac_id)


def test_a_session_ends_unread_revoked_or_with_its_token_replaced(watching, monkeypatch):
    home, api, _host, _provider = watching
    a, da = _pair(api, "watch", name="TV")
    s = _open(api, a, {"source": "p1", "stream": "1"})[2]
    monkeypatch.setattr(ss, "SESSION_IDLE_S", 0.1)
    time.sleep(0.2)
    api.sessions.look()
    assert Client(api, a).call("GET", f"/api/v1/sessions/{s['session']}")[0] == 404
    monkeypatch.setattr(ss, "SESSION_IDLE_S", 30.0)
    s = _open(api, a, {"source": "p1", "stream": "1"})[2]
    got = Client(api, a).call("POST", "/api/v1/devices/self/token")[2]
    assert api.sessions.all() == [], "its token replaced: its sessions end"
    new = got["token"]
    s = _open(api, new, {"source": "p1", "stream": "1"})[2]
    assert Client(api, new).call("DELETE", f"/api/v1/devices/{da}")[0] == 204
    assert api.sessions.all() == [] and s


def test_a_watch_only_device_hears_no_word_of_recording(watching):
    home, api, host, _provider = watching
    host.recs = {"now": [], "next": [], "more": 0}
    watch, _ = _pair(api, "watch")
    rec, _ = _pair(api, "record")
    info = Client(api, watch).call("GET", "/api/v1/info")[2]
    assert not {"events", "recordings", "rules"} & set(info["capabilities"])
    assert {"watch", "sessions", "logos", "guide"} <= set(info["capabilities"])
    st = Client(api, watch).call("GET", "/api/v1/status")[2]
    assert "recordings" not in st and "disk" not in st
    info = Client(api, rec).call("GET", "/api/v1/info")[2]
    assert {"events", "recordings", "rules"} <= set(info["capabilities"])
    assert "recordings" in Client(api, rec).call("GET", "/api/v1/status")[2]


def test_logos_are_the_server_s_own_addresses_and_png(watching, monkeypatch):
    home, api, _host, _provider = watching
    fetched = []

    def fetch(pl, url, clock=None, **_k):
        fetched.append(url)
        return PNG
    monkeypatch.setattr(sl, "fetch", fetch)
    token, _ = _pair(api, "watch")
    items = Client(api, token).call("GET", "/api/v1/channels")[2]["items"]
    by = {c["stream"]: c for c in items}
    assert by["3"]["logo"] is None
    assert by["1"]["logo"] is None, "a logo with a login is none"
    logo = by["2"]["logo"]
    assert logo.startswith("/api/v1/logos/") and len(logo) == len("/api/v1/logos/") + 20
    assert "logos.example" not in json.dumps(items) and "secret1234" not in json.dumps(items)
    status, h, data = _read(api, logo, token, n=10 ** 6)
    assert status == 200 and h["Content-Type"] == "image/png" and data.startswith(b"\x89PNG")
    assert fetched == ["http://logos.example/two.png"]
    status, _h, _d = _read(api, logo, token, n=10 ** 6)
    assert status == 200 and len(fetched) == 1, "served from the server's cache"
    assert _read(api, "/api/v1/logos/" + "0" * 20, token)[0] == 404
    # Asked again a day later with its tag: the same picture is a 304, no body.
    import hashlib
    tag = h["ETag"]
    assert tag == '"' + hashlib.sha256(data).hexdigest()[:32] + '"'
    assert h["Cache-Control"] == "private, max-age=86400"
    status, h2, body = _read_with(api, logo, token, {"If-None-Match": f'"{"0" * 32}", {tag}'})
    assert status == 304 and body == b"" and h2["ETag"] == tag
    assert h2["Cache-Control"] == "private, max-age=86400" and "Content-Type" not in h2
    assert _read_with(api, logo, token, {"If-None-Match": "W/" + tag})[0] == 200, "exact only"
    assert _read_with(api, logo, token, {"If-None-Match": "*"})[0] == 200
    assert len(fetched) == 1


@pytest.mark.parametrize("user", ["logos", "logos.example", "two.png"])
def test_a_channel_s_logo_reaches_a_device_though_a_login_is_a_word_of_its_host(
        watching, monkeypatch, user):
    """The demo source: its films' posters came through, its channels' logos
    did not - a second check of the same kind read the host's name."""
    from dopeiptv.core import site_out
    home, api, _host, _provider = watching
    monkeypatch.setattr(sl, "fetch", lambda pl, url, clock=None, **_k: PNG)
    site_out.forget_for_tests()
    try:
        site_out.learn([{"kind": "xtream", "server": "http://logos.example",
                         "username": user, "password": "hemligt-7"}])
        home.refresh()
        token, _ = _pair(api, "watch")
        items = Client(api, token).call("GET", "/api/v1/channels")[2]["items"]
        logo = {c["stream"]: c for c in items}["2"]["logo"]
        if user == "two.png":
            assert logo is None, "a login in the rest of the address is still one"
        else:
            assert logo and _read(api, logo, token, n=10 ** 6)[0] == 200
    finally:
        site_out.forget_for_tests()


def _read_with(api, path, token, extra):
    """(status, headers, the whole body) of a GET with *extra* headers."""
    c = Client(api)
    conn = _Conn(api.port, c.ctx, c.name)
    try:
        conn.request("GET", path, headers={"Authorization": f"Bearer {token}", **extra})
        r = conn.getresponse()
        return r.status, dict(r.getheaders()), r.read()
    finally:
        conn.close()


def test_a_kids_device_gets_only_its_own_lineup_s_logos(watching, monkeypatch):
    home, api, _host, _provider = watching
    monkeypatch.setattr(sl, "fetch", lambda pl, url, clock=None, **_k: PNG)
    grown, _ = _pair(api, "watch")
    kid, _ = _pair(api, "watch", kids=True, name="Tablet")
    items = Client(api, grown).call("GET", "/api/v1/channels")[2]["items"]
    night = next(c["logo"] for c in items if c["stream"] == "5")
    assert _read(api, night, grown, n=10 ** 6)[0] == 200
    assert _read(api, night, kid, n=10 ** 6)[0] == 404, "a channel not in a kids lineup"
    kids_items = Client(api, kid).call("GET", "/api/v1/channels")[2]["items"]
    assert "5" not in {c["stream"] for c in kids_items}


def test_an_svg_logo_is_never_decoded_and_answers_404(watching, monkeypatch):
    home, api, _host, _provider = watching
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><text>One</text></svg>'
    monkeypatch.setattr(sl, "fetch", lambda pl, url, clock=None, **_k: svg)
    token, _ = _pair(api, "watch")
    items = Client(api, token).call("GET", "/api/v1/channels")[2]["items"]
    logo = next(c["logo"] for c in items if c["stream"] == "2")
    assert _read(api, logo, token)[0] == 404


def test_the_guide_says_pending_until_its_texts_are_on_disk(watching, tmp_path):
    home, api, _host, _provider = watching
    token, _ = _pair(api, "watch")
    got = Client(api, token).call("GET", "/api/v1/guide?source=p1&streams=1,2")[2]
    assert got["pending"] is False and all(i["programmes"] == [] for i in got["items"])
    now = int(time.time())

    def stamp(t):
        return time.strftime("%Y%m%d%H%M%S +0000", time.gmtime(t))
    (tmp_path / "epg_p1.xml").write_text(
        '<?xml version="1.0"?><tv><channel id="one.tv"><display-name>One</display-name>'
        f'</channel><programme channel="one.tv" start="{stamp(now - 600)}" '
        f'stop="{stamp(now + 1800)}"><title>News at Nine</title><desc>Today.</desc>'
        '</programme></tv>', encoding="utf-8")
    got = Client(api, token).call("GET", "/api/v1/guide?source=p1&streams=1")[2]
    assert got["pending"] is True and got["items"][0]["programmes"] == []
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and got["pending"]:
        time.sleep(0.2)
        got = Client(api, token).call("GET", "/api/v1/guide?source=p1&streams=1")[2]
    assert got["pending"] is False
    for bad in ("from=x", "from=100&to=99", f"from=0&to={25 * 3600}",
                "streams=" + ",".join(str(i) for i in range(101))):
        status, _h, err = Client(api, token).call("GET", f"/api/v1/guide?source=p1&{bad}")
        assert status in (414, 422), bad


def test_a_session_names_its_channel_and_what_is_on(watching, tmp_path):
    home, api, _host, _provider = watching
    token, _ = _pair(api, "watch")
    now = int(time.time())

    def stamp(t):
        return time.strftime("%Y%m%d%H%M%S +0000", time.gmtime(t))
    (tmp_path / "epg_p1.xml").write_text(
        '<?xml version="1.0"?><tv><channel id="one.tv"><display-name>One</display-name>'
        f'</channel><programme channel="one.tv" start="{stamp(now - 600)}" '
        f'stop="{stamp(now + 1800)}"><title>News at Nine</title><desc>Today.</desc>'
        f'</programme><programme channel="one.tv" start="{stamp(now + 1800)}" '
        f'stop="{stamp(now + 3600)}"><title>Weather</title></programme></tv>',
        encoding="utf-8")
    s = _open(api, token, {"source": "p1", "stream": "1"})[2]
    assert s["channel"]["name"] == "One" and s["channel"]["number"]
    assert "logo" in s["channel"] and s["channel"]["logo"] is None, \
        "its provider's logo holds a login: never handed on"
    assert s["host"] is False, "the server's own computer plays nothing of it"
    deadline = time.monotonic() + 15
    got = s
    while time.monotonic() < deadline and "now" not in got:
        time.sleep(0.2)
        got = Client(api, token).call("GET", f"/api/v1/sessions/{s['session']}")[2]
    assert got["now"] == {"start": now - 600, "stop": now + 1800, "title": "News at Nine"}
    assert got["next"]["title"] == "Weather" and "desc" not in got["now"]


def test_the_guide_reads_every_id_asked_and_never_one_cut_short(watching):
    """``streams=`` is read whole (server_api.WHOLE_FIELDS): cut to 128
    characters as other values are, a long list lost its last ids - or
    named a channel never asked for, "29" read as "2"."""
    _home, api, _host, _provider = watching
    token, _ = _pair(api, "watch")
    pad = ["a" * 9] * 12 + ["zzzzzz"]          # 127 characters with their commas
    assert len(",".join(pad) + ",") == 127

    def asked(ids):
        status, _h, got = Client(api, token).call(
            "GET", "/api/v1/guide?source=p1&streams=" + ",".join(ids))
        assert status == 200, got
        return {i["stream"] for i in got["items"]}
    assert asked(pad + ["29"]) == set(), "29 is no channel: never channel 2"
    assert asked(pad + ["a", "2"]) == {"2"}, "the last id asked is answered"
    assert asked(["2"] + pad + ["1"]) == {"1", "2"}


def test_logos_under_dopeiptv_server_never_abort_on_an_svg_and_survive_no_qtgui(tmp_path):
    import subprocess
    import sys
    code = (
        "import sys\n"
        "from PyQt6.QtCore import QCoreApplication\n"
        "app = QCoreApplication(sys.argv)\n"
        "from dopeiptv.services import server_lineup as sl\n"
        "svg = b'<svg xmlns=\"http://www.w3.org/2000/svg\"><text>Hi</text></svg>'\n"
        "assert sl.to_png(svg) is None\n"
        f"png = {PNG!r}\n"
        "out = sl.to_png(png)\n"
        "assert out and out.startswith(b'\\x89PNG')\n"
        "import builtins\n"
        "real = builtins.__import__\n"
        "def no_gui(name, *a, **k):\n"
        "    if name.startswith('PyQt6.QtGui'):\n"
        "        raise ImportError(name)\n"
        "    return real(name, *a, **k)\n"
        "builtins.__import__ = no_gui\n"
        "sys.modules.pop('PyQt6.QtGui', None)\n"
        "assert sl.to_png(png) is None\n"
        "class Api:\n"
        "    home = None\n"
        "lg = sl.Logos(Api(), b'k')\n"
        "def boom():\n"
        "    raise OSError('no cache')\n"
        "lg._dir = boom\n"
        "assert lg.png(object(), '0' * 20) is None\n"
        "print('ok')\n")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                       env={**__import__("os").environ, "QT_QPA_PLATFORM": "offscreen"})
    assert r.returncode == 0 and "ok" in r.stdout, r.stderr


def test_a_logo_s_raster_kind_is_told_by_its_first_bytes():
    assert sl.raster_kind(PNG) == "png"
    assert sl.raster_kind(b"\xff\xd8\xff\xe0") == "jpeg"
    assert sl.raster_kind(b"GIF89a....") == "gif"
    assert sl.raster_kind(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "webp"
    assert sl.raster_kind(b"BM" + b"\x00" * 30) == "bmp"
    assert sl.raster_kind(b"<svg") == "" and sl.raster_kind(b"\x1f\x8b") == ""


def test_a_logo_is_never_fetched_with_a_login_or_from_home_for_an_internet_source():
    assert sl.refusal("http://user:pw@logos.example/a.png", True)
    assert sl.refusal("http://logos.example/a.png?password=hunter22x", True)
    assert sl.refusal("http://127.0.0.1/a.png", True)
    assert sl.refusal("http://192.168.1.5/a.png", True)
    assert sl.refusal("http://169.254.169.254/a.png", False)
    assert sl.refusal("file:///etc/passwd", False)
    assert not sl.refusal("http://192.168.1.5/a.png", False), "a box at home's own logo"
    assert not sl.refusal("https://logos.example/a.png", True)


class _LogoServer:
    """A server at home with a logo behind a redirect, noting what it was
    sent."""

    def __init__(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        seen = self.seen = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):  # noqa: N802
                seen.append((self.path, dict(self.headers)))
                if self.path in ("/hop", "/meta"):
                    self.send_response(302)
                    self.send_header("Location", "/logo.png" if self.path == "/hop"
                                     else "http://169.254.169.254/latest.png")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if self.path == "/big.png":
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.end_headers()
                    self.wfile.write(PNG + b"\x00" * (sl.LOGO_MAX + 10))
                    return
                if self.path == "/page":
                    body = b"<html></html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(PNG)))
                self.end_headers()
                self.wfile.write(PNG)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def test_a_logo_s_redirect_is_followed_by_hand_with_the_source_s_headers_only_on_its_host(
        monkeypatch):
    from dopeiptv.core import nerd
    settings = FakeSettings()
    settings.values.update({"nerd_enabled": "true", "nerd_headers": "X-Token: abc123secret"})
    monkeypatch.setattr(nerd, "current", lambda: nerd.Nerd(settings))
    srv = _LogoServer()
    try:
        base = f"http://127.0.0.1:{srv.port}"
        pl = {"id": "p1", "kind": "tvheadend", "server": base}
        assert sl.fetch(pl, f"{base}/hop") == PNG
        assert [p for p, _h in srv.seen] == ["/hop", "/logo.png"]
        assert all(h.get("X-Token") == "abc123secret" for _p, h in srv.seen), "its own host"
        srv.seen.clear()
        other = {"id": "p2", "kind": "tvheadend", "server": "http://box.lan:9981"}
        assert sl.fetch(other, f"{base}/logo.png") == PNG
        assert "X-Token" not in srv.seen[0][1], "never to a host the list names"
        assert sl.fetch(pl, f"{base}/big.png") is None, "at most LOGO_MAX"
        assert sl.fetch(pl, f"{base}/page") is None, "image types alone"
        srv.seen.clear()
        assert sl.fetch(pl, f"{base}/meta") is None, "a hop to a metadata service"
        assert [p for p, _h in srv.seen] == ["/meta"]
        # An internet source's logo that leads home: refused before a byte.
        srv.seen.clear()
        web = {"id": "p3", "kind": "xtream", "server": "http://provider.example"}
        assert sl.fetch(web, f"{base}/logo.png") is None and srv.seen == []
    finally:
        srv.close()


def test_a_logo_takes_the_source_s_headers_only_on_its_scheme_host_and_port(monkeypatch):
    from dopeiptv.core import nerd
    settings = FakeSettings()
    settings.values.update({"nerd_enabled": "true", "nerd_headers": "X-Token: abc123secret"})
    monkeypatch.setattr(nerd, "current", lambda: nerd.Nerd(settings))
    own, other = _LogoServer(), _LogoServer()
    try:
        pl = {"id": "p1", "kind": "tvheadend", "server": f"http://127.0.0.1:{own.port}"}
        assert sl.fetch(pl, f"http://127.0.0.1:{other.port}/logo.png") == PNG
        assert "X-Token" not in other.seen[0][1], "the same host on another port is not its own"
        assert sl.fetch(pl, f"http://127.0.0.1:{own.port}/logo.png") == PNG
        assert own.seen[0][1].get("X-Token") == "abc123secret"
    finally:
        own.close()
        other.close()


def test_a_playlist_file_s_logos_are_judged_as_the_window_judges_its_pictures():
    assert sl.source_internet({"kind": "m3u", "server": "/home/me/tv.m3u"})[0] is False
    assert sl.source_internet({"kind": "m3u", "server": ""})[0] is False
    assert sl.source_internet({"kind": "m3u", "server": "https://provider.example/tv.m3u"})[0]
    assert sl.source_internet({"kind": "xtream", "server": "http://provider.example"})[0]
    assert not sl.source_internet({"kind": "tvheadend", "server": "http://192.168.1.4:9981"})[0]
    web = {"kind": "xtream", "server": "http://provider.example",
           "options": {"home_addresses": True}}
    assert sl.source_internet(web) == (True, True)
    srv = _LogoServer()
    try:
        base = f"http://127.0.0.1:{srv.port}"
        mine = {"id": "p4", "kind": "m3u", "server": "/home/me/tv.m3u"}
        assert sl.fetch(mine, f"{base}/logo.png") == PNG, "a playlist on this computer"
    finally:
        srv.close()


class _Lineup:
    def __init__(self, chans):
        from types import SimpleNamespace
        self.chans = [SimpleNamespace(source="p1", stream=str(i), logo=u)
                      for i, u in enumerate(chans, 1)]
        self.home = self

    def lineup(self):
        return self.chans


def test_a_logo_that_holds_a_login_is_never_named(tmp_path):
    api = _Lineup(["http://logos.example/a.png?token=abcdef123456",
                   "http://me:pw@logos.example/b.png", "http://logos.example/c.png"])
    logos = sl.Logos(api, b"k" * 32, str(tmp_path / "logos"))
    a, b, c = api.chans
    assert logos.address(a) is None and logos.address(b) is None
    assert logos.address(c).startswith("/api/v1/logos/")


def test_a_lineup_built_prunes_the_logos_of_no_channel_in_it(tmp_path):
    folder = tmp_path / "logos"
    folder.mkdir()
    api = _Lineup(["http://logos.example/a.png"])
    logos = sl.Logos(api, b"k" * 32, str(folder))
    kept = logos.id_of(api.chans[0])
    for name in (kept + ".png", "b" * 20 + ".png", "c" * 20 + ".png.7.part",
                 "d" * 20 + ".png.8.part", "notes.txt"):
        (folder / name).write_bytes(PNG)
    old = time.time() - sl.PART_AGE_S - 60
    import os
    os.utime(folder / ("c" * 20 + ".png.7.part"), (old, old))
    day = time.time() - sl.PRUNE_AGE_S - 60
    os.utime(folder / ("b" * 20 + ".png"), (day, day))
    os.utime(folder / (kept + ".png"), (day, day))
    assert logos.address(api.chans[0])
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and (folder / ("b" * 20 + ".png")).exists():
        time.sleep(0.05)
    left = sorted(p.name for p in folder.iterdir())
    assert left == sorted([kept + ".png", "d" * 20 + ".png.8.part", "notes.txt"])
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and logos._pruning:
        time.sleep(0.05)
    assert not logos._pruning


def test_a_logo_that_waited_for_its_turn_is_asked_again_later_never_a_404(watching,
                                                                            monkeypatch):
    home, api, _host, _provider = watching
    import threading
    let = threading.Event()
    monkeypatch.setattr(sl, "fetch", lambda pl, url, clock=None, **_k: PNG if let.wait(10) else None)
    monkeypatch.setattr(sl, "LOGO_WAIT_S", 0.2)
    token, _ = _pair(api, "watch")
    items = Client(api, token).call("GET", "/api/v1/channels")[2]["items"]
    logo = next(c["logo"] for c in items if c["stream"] == "2")
    try:
        status, h, _d = _read(api, logo, token)
        assert status == 503 and h.get("Retry-After") == "10"
    finally:
        let.set()
    monkeypatch.setattr(sl, "LOGO_WAIT_S", 5.0)
    assert _read(api, logo, token, n=10 ** 6)[0] == 200, "fetched meanwhile"


def test_a_logo_that_trickles_is_cut_off_at_its_deadline(monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Slow(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.end_headers()
            try:
                for b in PNG:
                    self.wfile.write(bytes([b]))
                    self.wfile.flush()
                    time.sleep(0.2)
            except OSError:
                pass
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setattr(sl, "LOGO_DEADLINE_S", 1.0)
    try:
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        t0 = time.monotonic()
        assert sl.fetch({"id": "p1", "kind": "tvheadend", "server": base}, f"{base}/x.png") is None
        assert time.monotonic() - t0 < 3.0
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_the_session_routes_never_take_a_token_in_the_address(watching):
    _home, api, _host, _provider = watching
    token, _ = _pair(api, "watch")
    s = _open(api, token, {"source": "p1", "stream": "1"})[2]
    status, _h, _d = _read(api, f"/api/v1/sessions/{s['session']}/stream.ts?token={token}")
    assert status == 401
    for bad in ({"source": "p1"}, {"source": "p1", "stream": "1", "private": "yes"},
                {"source": "p1", "stream": "1", "title": "x"},
                {"source": "p1", "direct": True, "replaces": s["session"]},
                {"source": "zz", "stream": "1"}, {"source": "p1", "stream": "404"}):
        status, _h, err = _open(api, token, bad)
        assert status in (404, 422), (bad, status, err)


def test_server_identity_pins_the_session_s_stream_too(watching):
    _home, api, _host, _provider = watching
    token, _ = _pair(api, "watch")
    s = _open(api, token, {"source": "p1", "stream": "1"})[2]
    with socket.create_connection(("127.0.0.1", api.port), timeout=5) as raw:
        raw.sendall(f"GET /api/v1/sessions/{s['session']}/stream.ts HTTP/1.1\r\n"
                    f"Host: 127.0.0.1\r\nAuthorization: Bearer {token}\r\n\r\n".encode())
        raw.settimeout(5)
        try:
            got = raw.recv(100)
        except (ConnectionResetError, TimeoutError):
            got = b""
        assert not got.startswith(b"HTTP/"), "TLS alone"
    assert server_identity.server_name(api.sid)


def test_dopeiptv_server_s_pool_keeps_a_private_session_in_memory(tmp_path, monkeypatch):
    from PyQt6.QtCore import QSettings

    from dopeiptv import headless
    monkeypatch.setattr(headless, "dvr_base", lambda: tmp_path / "dvr")
    monkeypatch.setattr(dvr_store, "memory_base", lambda: tmp_path / "memory")
    host = headless.HeadlessHost(QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat))
    pool = host.pool()
    try:
        assert pool.memory == tmp_path / "memory"
    finally:
        pool.close_all(wait=1.0)

    def broken():
        raise OSError("no runtime folder")
    monkeypatch.setattr(dvr_store, "memory_base", broken)
    host = headless.HeadlessHost(QSettings(str(tmp_path / "t.ini"), QSettings.Format.IniFormat))
    pool = host.pool()
    try:
        assert pool.memory is None, "none: a private session is refused, never on the disk"
    finally:
        pool.close_all(wait=1.0)


def test_dopeiptv_server_s_buffer_files_are_gone_before_it_ends(tmp_path, monkeypatch):
    """The threads that delete them end with the process: what was watched
    lay on the disk until the next start."""
    import time

    from dopeiptv import headless

    class Closing:
        gone = False

        def join(self, timeout):
            assert 0 < timeout <= headless.HeadlessHost.FILES_WAIT_S
            time.sleep(0.05)
            self.gone = True

    class Pool:
        def __init__(self):
            self.sessions = [Closing(), Closing()]

        def close_all(self, wait):
            self.sessions = []      # as the pool: forgotten once told to close

    host = headless.HeadlessHost(None)
    pool = host._pool = Pool()
    sessions = list(pool.sessions)
    host.close()
    assert [s.gone for s in sessions] == [True, True]


# -- the review's server findings ---------------------------------------------------------------

def test_the_counts_say_the_server_s_own_connections_as_a_session_does(watching):
    home, api, host, _prov = watching
    host.app = 1        # a --server recording over a connection of its own, the window's player
    token, _d = _pair(api, "watch")
    st = Client(api, token).call("GET", "/api/v1/status")[2]
    assert st["tuners"]["sources"] == [{"source": "p1", "limit": 1, "in_use": 1, "idle": 0}]
    assert st["tuners"]["in_use"] == 1
    assert Client(api, token).call("GET", "/api/v1/sources")[2]["items"][0]["in_use"] == 1
    status, _h, err = _open(api, token, {"source": "p1", "stream": "1"})
    assert status == 409 and err["error"]["code"] == "connection_limit", \
        "the counts and a session agree: no room"


def test_a_session_s_key_is_never_handed_to_the_log_s_mask(watching):
    from dopeiptv.core import log as core_log
    home, api, _host, _prov = watching
    token, _d = _pair(api, "watch")
    s = _open(api, token, {"source": "p1", "stream": "1"})[2]
    before = len(core_log._secrets)
    for _ in range(6):
        Client(api, token).call("DELETE", f"/api/v1/sessions/{s['session']}")
        s = _open(api, token, {"source": "p1", "stream": "1"})[2]
        assert s.get("stream_key")
    assert len(core_log._secrets) == before, "a device cycling sessions grows nothing"


def test_a_device_revoked_during_its_own_post_keeps_no_session(watching, monkeypatch):
    home, api, _host, _prov = watching
    token, did = _pair(api, "watch", name="TV")
    first = home.restream.first_data

    def revoked_meanwhile(v, timeout=None):
        api.store.revoke(did)           # its sessions ended before this one was there
        return first(v, timeout)
    monkeypatch.setattr(home.restream, "first_data", revoked_meanwhile)
    status, _h, err = _open(api, token, {"source": "p1", "stream": "1"})
    assert status == 401 and api.sessions.all() == []
    home.restream.grace = 0.0
    home.restream.housekeep()
    assert home.restream.in_use() == 0


def test_a_session_s_own_key_opens_nothing_once_its_device_is_gone(watching):
    home, api, _host, _prov = watching
    token, did = _pair(api, "watch", name="TV")
    s = _open(api, token, {"source": "p1", "stream": "1"})[2]
    path = f"/api/v1/sessions/{s['session']}/stream.ts?key={s['stream_key']}"
    assert _read(api, path)[0] == 200
    api.store.revoke(did)               # the store first; its sessions a moment later
    assert _read(api, path)[0] == 401


def test_a_device_s_session_slots_are_taken_before_its_channel_is_asked_for(watching,
                                                                          monkeypatch):
    import threading
    home, api, _host, _prov = watching
    token, _d = _pair(api, "watch", name="TV")
    dev = api.store.by_token(token)
    sessions = ss.sessions_of(api)
    monkeypatch.setattr(home, "total", lambda: 2)
    # An account of two: on one of a single connection the newest wins.
    monkeypatch.setattr(home, "limit", lambda pid: 2)
    asking, go_on = threading.Semaphore(0), threading.Event()

    def slow(dev, ch, asked, *a, **k):
        asking.release()
        go_on.wait(5)
        raise sa.ApiError(503, "no_data", "x")
    monkeypatch.setattr(sessions, "_open_channel", slow)
    got: list = []

    def post(n) -> None:
        try:
            got.append(sessions.open(dev, {"source": "p1", "stream": n}, "c", ""))
        except sa.ApiError as e:
            got.append(e.code)
    ts = [threading.Thread(target=post, args=(n,), daemon=True) for n in "12"]
    for t in ts:
        t.start()
    assert asking.acquire(timeout=5) and asking.acquire(timeout=5), got
    with pytest.raises(sa.ApiError) as e:
        sessions.open(dev, {"source": "p1", "stream": "3"}, "c", "")
    assert e.value.code == "too_many_sessions", "its slots were taken under the lock"
    go_on.set()
    for t in ts:
        t.join(5)
    assert got == ["no_data", "no_data"]


@pytest.mark.parametrize("first", [False, True])
@pytest.mark.parametrize("last", ["1", "2"])
def test_the_newest_change_of_channel_wins_and_the_one_before_is_given_up(
        watching, monkeypatch, first, last):
    """Two quick zaps: the second is asked for while the first still waits
    for its provider. The first is given up at once - answered "superseded",
    its connection closed -, the second opens, one connection all along,
    whether or not a channel plays already (*first*), back on that very
    channel too (*last* "1")."""
    import threading
    home, api, _host, _prov = watching
    mac, _ = _pair(api, "watch", name="MacBook", kind="desktop")
    # ... and the server says so: a client need not wait for the one before
    assert "channel_supersede" in api.capabilities()
    body = {"source": "p1"}
    if first:
        s = _open(api, mac, {"source": "p1", "stream": "1"})[2]
        _read(api, f"/api/v1/sessions/{s['session']}/stream.ts", mac)
        body["replaces"] = s["session"]
    waits = home.restream.first_data
    asking = threading.Event()

    def slow(v, timeout=None):
        if v.channel.stream != "3":
            return waits(v, timeout)
        asking.set()                    # its provider never sends a byte
        while not home.restream.viewer_gone(v):
            time.sleep(0.01)
        return False
    monkeypatch.setattr(home.restream, "first_data", slow)
    got: list = []
    t = threading.Thread(target=lambda: got.append(_open(api, mac, {**body, "stream": "3"})),
                         daemon=True)
    t.start()
    assert asking.wait(5)
    began = time.monotonic()
    status, _h, new = _open(api, mac, {**body, "stream": last})
    assert time.monotonic() - began < 3
    t.join(5)
    assert got[0][0] == 409 and got[0][2]["error"]["code"] == "superseded"
    assert status in (200, 201), new
    status, _h, data = _read(api, f"/api/v1/sessions/{new['session']}/stream.ts", mac)
    assert status == 200 and data[:1] == b"\x47"
    assert home.restream.in_use() == 1
    assert len(ss.sessions_of(api).all()) == 1 and not ss.sessions_of(api)._zaps


def test_a_window_busy_for_a_moment_never_throws_away_a_channel_that_opened(watching,
                                                                            monkeypatch):
    """The window is asked once more just before a session is handed out;
    busy then, the channel - open, its connection counted - was ended and
    the device told of a failure, though its zap was done. Kept, and the
    window asked again on the maintenance thread."""
    from dopeiptv.services import server_host
    _home, api, _host, _prov = watching
    tv, _ = _pair(api, "watch", name="TV")
    asked = []

    def window(_home):
        asked.append(1)
        if len(asked) == 2:
            raise TimeoutError
        return {"playing": None}
    monkeypatch.setattr(server_host, "read_window", window)
    sessions = ss.sessions_of(api)
    looked = []
    monkeypatch.setattr(sessions, "_check_viewers", lambda s: looked.append(len(s)))
    status, _h, s = _open(api, tv, {"source": "p1", "stream": "1"})
    assert status == 201 and len(asked) >= 2
    _until(lambda: looked)          # the window is asked again
    assert _read(api, f"/api/v1/sessions/{s['session']}/stream.ts", tv)[0] == 200


def test_a_busy_tuner_a_stopping_server_and_full_tuners_are_said_as_they_are(watching,
                                                                           monkeypatch):
    from dopeiptv.core import restream as rs
    home, api, host, _prov = watching
    watch, _ = _pair(api, "watch", name="TV")
    rec, _ = _pair(api, "record", name="Tablet")
    admin, _ = _pair(api, "admin", name="MacBook")
    real_watch = home.restream.watch
    monkeypatch.setattr(home.restream, "watch", lambda *a, **k: (_ for _ in ()).throw(
        rs.Busy(rs.BOX, "it would cut off a recording")))
    err = _open(api, watch, {"source": "p1", "stream": "1"})[2]["error"]
    assert err["code"] == "busy_tuner" and "record" not in err["message"].lower()
    err = _open(api, rec, {"source": "p1", "stream": "1"})[2]["error"]
    assert "recording" in err["message"]
    monkeypatch.setattr(home.restream, "watch", lambda *a, **k: (_ for _ in ()).throw(
        rs.Busy(rs.STOPPING, "the server is stopping")))
    status, h, err = _open(api, watch, {"source": "p1", "stream": "1"})
    assert status == 503 and err["error"]["code"] == "unavailable"
    monkeypatch.setattr(home.restream, "watch", real_watch)
    held = _open(api, watch, {"source": "p1", "stream": "1"})[2]
    host.app = 1                        # the server's own: no tuner of its
    monkeypatch.setattr(home.restream, "watch", lambda *a, **k: (_ for _ in ()).throw(
        rs.Busy(rs.TUNERS, "all tuners in use", account=True, whole=True)))
    err = _open(api, admin, {"source": "p1", "stream": "2"})[2]["error"]
    assert err["code"] == "connection_limit" and "tuner" in err["message"]
    assert err["holders"] == [{"device": "TV", "channel": "One", "source": "p1", "stream": "1",
                               "sessions": [held["session"]]}], "the server's tuners in all"


def test_a_private_viewer_is_left_out_of_another_device_s_viewers(watching_private):
    home, api, _host, _prov, _memory = watching_private
    mac, _ = _pair(api, "watch", name="MacBook", kind="desktop")
    tv, _ = _pair(api, "watch", name="TV")
    admin, _ = _pair(api, "admin", name="Admin")
    _open(api, mac, {"source": "p1", "stream": "1", "private": True})
    s = _open(api, tv, {"source": "p1", "stream": "1"})[2]
    assert s["viewers"] == 1 and s["shared"] is False, "no private viewer by inference"
    a = _open(api, admin, {"source": "p1", "stream": "1"})[2]
    assert a["viewers"] == 3 and a["shared"] is True


def test_a_refused_change_that_cannot_take_the_old_one_back_says_it_ended(watching, monkeypatch):
    home, api, _host, _prov = watching
    mac, _ = _pair(api, "watch", name="MacBook", kind="desktop")
    s = _open(api, mac, {"source": "p1", "stream": "1"})[2]

    def no_room(v):
        v.gone = True
        return False
    monkeypatch.setattr(home.restream, "take_back", no_room)
    status, _h, err = _open(api, mac, {"source": "p1", "stream": "9", "replaces": s["session"]})
    assert status == 503 and err["error"]["ended"] == s["session"]
    assert Client(api, mac).call("GET", f"/api/v1/sessions/{s['session']}")[0] == 404


def test_a_session_taken_back_after_a_refused_change_is_not_ended_as_unread(watching,
                                                                            monkeypatch):
    home, api, _host, _prov = watching
    mac, _ = _pair(api, "watch", name="MacBook", kind="desktop")
    s = _open(api, mac, {"source": "p1", "stream": "1"})[2]
    old = api.sessions.find(api.store.by_token(mac), s["session"])
    old.seen = time.monotonic() - 3600       # its read ended meanwhile, long ago
    status, _h, _err = _open(api, mac, {"source": "p1", "stream": "9", "replaces": s["session"]})
    assert status == 503
    assert time.monotonic() - old.seen < 30
    api.sessions.look()
    assert Client(api, mac).call("GET", f"/api/v1/sessions/{s['session']}")[0] == 200


def test_a_change_refused_after_its_old_channel_went_first_says_it_ended(watching, monkeypatch):
    """The new channel refused before its first bytes (a disk's error, the
    provider) with the old one's connection gone first and not had back:
    the old session ended and the refusal names it."""
    home, api, _host, _prov = watching
    mac, _ = _pair(api, "watch", name="MacBook", kind="desktop")
    s = _open(api, mac, {"source": "p1", "stream": "1"})[2]
    from dopeiptv.core import restream as rs

    def refused(*_a, replacing=None, **_k):
        if replacing is not None:
            replacing.gone = True       # its channel let go and not opened again
        raise rs.Busy(rs.NO_DATA, "the channel could not be opened on the server")
    monkeypatch.setattr(home.restream, "watch", refused)
    status, _h, err = _open(api, mac, {"source": "p1", "stream": "9", "replaces": s["session"]})
    assert status == 503 and err["error"]["code"] == "no_data"
    assert err["error"]["ended"] == s["session"]
    assert Client(api, mac).call("GET", f"/api/v1/sessions/{s['session']}")[0] == 404


def test_a_private_change_refused_after_its_old_channel_went_first_says_it_ended(
        watching, monkeypatch):
    """No memory for the private channel asked for, and the old one's
    connection gone first and not had back: the old session ended and the
    refusal names it, as every other refusal does."""
    home, api, _host, _prov = watching
    mac, _ = _pair(api, "watch", name="MacBook", kind="desktop")
    s = _open(api, mac, {"source": "p1", "stream": "1"})[2]
    from dopeiptv.core import restream as rs

    def refused(*_a, replacing=None, **_k):
        if replacing is not None:
            replacing.gone = True       # its channel let go and not opened again
        raise rs.PrivateUnavailable()
    monkeypatch.setattr(home.restream, "watch", refused)
    status, _h, err = _open(api, mac, {"source": "p1", "stream": "9", "private": True,
                                       "replaces": s["session"]})
    assert status == 409 and err["error"]["code"] == "private_unavailable"
    assert err["error"]["ended"] == s["session"]
    assert Client(api, mac).call("GET", f"/api/v1/sessions/{s['session']}")[0] == 404


def test_logos_of_a_source_left_out_of_a_lineup_or_of_late_are_kept(tmp_path):
    """A served source whose list was not read for this build keeps its
    logos; one of no channel a moment ago (younger than PRUNE_AGE_S) too."""
    import os
    folder = tmp_path / "logos"
    folder.mkdir()
    api = _Lineup(["http://logos.example/a.png"])
    served = [{"id": "p1"}, {"id": "p2"}]
    api.served = lambda: served
    logos = sl.Logos(api, b"k" * 32, str(folder))
    day = time.time() - sl.PRUNE_AGE_S - 60
    gone, young = folder / ("b" * 20 + ".png"), folder / ("e" * 20 + ".png")
    gone.write_bytes(PNG)
    young.write_bytes(PNG)
    os.utime(gone, (day, day))
    assert logos.address(api.chans[0])
    time.sleep(0.3)
    assert gone.exists() and not logos._pruning, "p2 left out of that build: nothing pruned"
    served.pop()                        # p2 no longer served: the lineup is whole
    api.chans = list(api.chans)         # a new build
    assert logos.address(api.chans[0])
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and gone.exists():
        time.sleep(0.05)
    assert not gone.exists() and young.exists(), "only one of no channel for a day goes"


def test_logos_of_a_source_never_in_the_lineup_go_after_a_week(tmp_path):
    """A served source with no channel in the lineup (its list never read
    again) keeps the logos of no channel a week - not for good."""
    import os
    folder = tmp_path / "logos"
    folder.mkdir()
    api = _Lineup(["http://logos.example/a.png"])
    api.served = lambda: [{"id": "p1"}, {"id": "p2"}]       # p2 never in it
    logos = sl.Logos(api, b"k" * 32, str(folder))
    week = time.time() - sl.PRUNE_PARTIAL_S - 60
    day = time.time() - sl.PRUNE_AGE_S - 60
    old, recent = folder / ("b" * 20 + ".png"), folder / ("e" * 20 + ".png")
    for f, t in ((old, week), (recent, day)):
        f.write_bytes(PNG)
        os.utime(f, (t, t))
    assert logos.address(api.chans[0])
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and (old.exists() or logos._pruning):
        time.sleep(0.05)
    assert not old.exists(), "a week old: gone though the lineup is not whole"
    assert recent.exists(), "a day old: kept while a source is left out"


def test_one_logo_asked_for_at_once_is_fetched_once(tmp_path, monkeypatch):
    import threading
    api = _Lineup(["http://logos.example/a.png"])
    api.source = lambda pid: {"id": pid}
    logos = sl.Logos(api, b"k" * 32, str(tmp_path / "logos"))
    ch = api.chans[0]
    lid = logos.id_of(ch)
    fetched: list = []
    gate = threading.Event()

    def slow(pl, url, clock=None, **_k):
        fetched.append(url)
        gate.wait(2.0)
        return PNG
    monkeypatch.setattr(sl, "fetch", slow)
    monkeypatch.setattr(sl, "to_png", lambda raw: raw)
    got: list = []
    threads = [threading.Thread(target=lambda: got.append(logos.png(ch, lid)))
               for _ in range(5)]
    for th in threads:
        th.start()
    time.sleep(0.3)
    gate.set()
    for th in threads:
        th.join(5)
    assert fetched == ["http://logos.example/a.png"], "fetched once, read by the rest"
    assert got == [PNG] * 5


def test_a_demo_server_s_logos_stay_in_the_demo_s_folder(tmp_path, monkeypatch):
    """dopeiptv --server --demo: the logos' cache is the demo's (core/
    app_folders.cache), never Qt's CacheLocation of this computer's own."""
    from PyQt6.QtCore import QStandardPaths

    from dopeiptv.core import demo_folder
    f = demo_folder.make(str(tmp_path / "d"))
    demo_folder.point(f, {})            # its parts made, nothing else changed
    monkeypatch.setattr(demo_folder, "ACTIVE", f)
    own = tmp_path / "own-cache"
    monkeypatch.setattr(QStandardPaths, "writableLocation", staticmethod(lambda loc: str(own)))
    api = _Lineup(["http://logos.example/a.png"])
    api.source = lambda pid: {"id": pid}
    monkeypatch.setattr(sl, "fetch", lambda pl, url, clock=None, **_k: PNG)
    monkeypatch.setattr(sl, "to_png", lambda raw: raw)
    logos = sl.Logos(api, b"k" * 32)          # no folder of its own: the app's cache
    ch = api.chans[0]
    lid = logos.id_of(ch)
    assert logos.png(ch, lid) == PNG
    kept = list(tmp_path.rglob("*.png"))
    assert [p.name for p in kept] == [lid + ".png"]
    assert str(kept[0]).startswith(f.part("cache") + "/"), kept
    assert not own.exists(), "this computer's own cache untouched"


def test_the_server_s_own_connections_are_asked_of_its_host_once_a_moment(watching,
                                                                          monkeypatch):
    home, api, host, _prov = watching
    asked: list = []
    real = host.app_use
    monkeypatch.setattr(host, "app_use", lambda pid: (asked.append(pid), real(pid))[1])
    token, _d = _pair(api, "watch")
    for _ in range(3):
        assert Client(api, token).call("GET", "/api/v1/status")[0] == 200
        assert Client(api, token).call("GET", "/api/v1/sources")[0] == 200
    assert asked == ["p1"], "one call to the window's thread for six answers"


def test_tuners_changed_counts_the_server_s_own_connections_as_status_does(watching,
                                                                           monkeypatch):
    home, api, host, _prov = watching
    told: list = []
    monkeypatch.setattr(api.events, "from_restream",
                        lambda kind, what: told.append((kind, dict(what))))
    host.app = 1
    token, _d = _pair(api, "watch")
    st = Client(api, token).call("GET", "/api/v1/status")[2]
    assert st["tuners"]["in_use"] == 1
    host.app = 0                        # the window's player let go: room for one
    monkeypatch.setattr(sa, "OWN_FRESH_S", 0.0)
    assert _open(api, token, {"source": "p1", "stream": "1"})[0] == 201
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and len([k for k, _w in told
                                               if k == "tuners.changed"]) < 2:
        time.sleep(0.05)
    changed = [w for k, w in told if k == "tuners.changed"]
    assert changed and all(w["in_use"] == 1 for w in changed), \
        "told once asked anew - never with the connections as last asked (2)"
    monkeypatch.setattr(sa, "OWN_FRESH_S", 60.0)
    assert Client(api, token).call("GET", "/api/v1/status")[2]["tuners"]["in_use"] == 1


def test_the_server_s_own_connections_are_asked_once_at_a_time_and_a_failure_is_not_kept(
        watching, monkeypatch):
    import threading
    home, api, host, _prov = watching
    asked: list = []
    gate = threading.Event()
    fail = [False]

    def app_use(pid):
        asked.append(pid)
        gate.wait(2.0)
        if fail[0]:
            raise TimeoutError("the window did not answer")
        return (host.app, [])
    monkeypatch.setattr(host, "app_use", app_use)
    host.app = 1
    monkeypatch.setattr(sa, "OWN_FRESH_S", 0.5)
    got: list = []
    threads = [threading.Thread(target=lambda: got.append(api._own())) for _ in range(4)]
    for th in threads:
        th.start()
    time.sleep(0.3)
    gate.set()
    for th in threads:
        th.join(5)
    assert asked == ["p1"] and got == [{"p1": 1}] * 4, "one ask, its answer for all"
    time.sleep(0.6)                     # stale now
    fail[0] = True
    assert api._own() == {"p1": 1}, "a failed count keeps the one before - never 0"
    assert api._own() == {"p1": 1} and asked == ["p1"] * 2, \
        "a failure is not asked again by every request meanwhile"
    monkeypatch.setattr(sa, "OWN_RETRY_S", 0.0)
    time.sleep(0.01)
    assert api._own() == {"p1": 1} and asked == ["p1"] * 3, "asked again after its back-off"


def test_x4_a_failed_count_of_the_server_s_own_waits_its_back_off(watching, monkeypatch):
    # A failure is asked again once OWN_RETRY_S went by - not before, by
    # any request meanwhile (they take the count before), and not never.
    _home, api, host, _prov = watching
    asked: list = []
    fail = [True]

    def app_use(pid):
        asked.append(pid)
        if fail[0]:
            raise TimeoutError("the window did not answer")
        return (2, [])
    monkeypatch.setattr(host, "app_use", app_use)
    monkeypatch.setattr(sa, "OWN_FRESH_S", 0.0)
    monkeypatch.setattr(sa, "OWN_RETRY_S", 0.4)
    with api._own_lock:
        api._own_held, api._own_failed = (float("-inf"), {"p1": 1}), float("-inf")
    assert api._own() == {"p1": 1} and asked == ["p1"]
    for _ in range(5):
        assert api._own() == {"p1": 1}, "within its back-off: the count before"
    assert asked == ["p1"], "not asked again within OWN_RETRY_S"
    fail[0] = False
    time.sleep(0.5)
    assert api._own() == {"p1": 2} and asked == ["p1", "p1"], "asked again after it"


def _until(test, secs=5.0):
    deadline = time.monotonic() + secs
    while not test() and time.monotonic() < deadline:
        time.sleep(0.02)


def test_tuners_changed_waits_for_fresh_counts_and_those_meanwhile_come_together(
        watching, monkeypatch):
    import threading
    home, api, host, _prov = watching
    told: list = []
    monkeypatch.setattr(api.events, "from_restream",
                        lambda kind, what: told.append((kind, dict(what))))
    gate = threading.Event()
    asked: list = []

    def app_use(pid):
        asked.append(pid)
        gate.wait(5.0)
        return (host.app, [])
    monkeypatch.setattr(host, "app_use", app_use)
    host.app = 1
    monkeypatch.setattr(sa, "OWN_FRESH_S", 60.0)
    with api._own_lock:
        api._own_held = None            # never asked: not fresh
    for n in range(5):
        api._from_restream("tuners.changed", {"in_use": n, "total": 4})
    _until(lambda: asked, 2.0)
    time.sleep(0.2)
    assert told == [], "held back until counted anew - never with counts as last asked"
    assert asked == ["p1"], "one ask for all five"
    gate.set()
    _until(lambda: told and not api._own_asking)
    changed = [w for k, w in told if k == "tuners.changed"]
    assert 1 <= len(changed) <= 2 and asked == ["p1"], (changed, asked)
    assert all(w["in_use"] == 1 for w in changed), "the restream's none and the window's one"


def test_tuners_changed_whose_thread_cannot_start_is_asked_by_the_next(watching, monkeypatch):
    import threading
    home, api, host, _prov = watching
    told: list = []
    monkeypatch.setattr(api.events, "from_restream",
                        lambda kind, what: told.append((kind, dict(what))))
    monkeypatch.setattr(sa, "OWN_FRESH_S", 60.0)
    with api._own_lock:
        api._own_held = None
    real_start = threading.Thread.start

    def no_start(self):
        if self.name == "server-api-own":
            raise RuntimeError("can't start new thread")
        return real_start(self)
    monkeypatch.setattr(threading.Thread, "start", no_start)
    api._from_restream("tuners.changed", {"in_use": 0, "total": 4})
    assert api._own_asking is False, "never left asking for good"
    monkeypatch.setattr(threading.Thread, "start", real_start)
    api._from_restream("tuners.changed", {"in_use": 0, "total": 4})
    _until(lambda: told)
    assert [k for k, _w in told] == ["tuners.changed"]


# -- the narrow check after the ninth round ----------------------------------------------------
def test_a_device_s_hold_of_another_source_never_takes_the_answer_on_its_way(watching,
                                                                              monkeypatch):
    """Any device but the desktop has one kind for every source: an ask of
    p2 made while one of p1 is on its way waits for it, then holds p2 -
    never handed p1's session (privacy and titles alike: a kids device's
    and a private one's are always "")."""
    import threading
    home, api, host, _p = watching
    _sources_two(home, host, monkeypatch)
    tv, _ = _pair(api, "watch", name="TV")
    gate = threading.Event()
    real = home.restream.hold_direct
    calls = [0]

    def hold_direct(*a, **k):
        calls[0] += 1
        if calls[0] == 1:
            gate.wait(10)
        return real(*a, **k)
    monkeypatch.setattr(home.restream, "hold_direct", hold_direct)
    first: list = []
    second: list = []
    t1 = threading.Thread(target=lambda: first.append(
        _open(api, tv, {"source": "p1", "direct": True, "private": True})))
    t1.start()
    deadline = time.monotonic() + 10
    while calls[0] < 1 and time.monotonic() < deadline:
        time.sleep(0.01)
    t2 = threading.Thread(target=lambda: second.append(
        _open(api, tv, {"source": "p2", "direct": True, "private": True})))
    t2.start()
    time.sleep(0.2)
    gate.set()
    t1.join(10)
    t2.join(10)
    assert second[0][0] == 201 and second[0][2]["source"] == "p2"
    assert second[0][2]["session"] != first[0][2]["session"], "never p1's hold"
    assert calls[0] == 2
    assert home.restream.in_use("p2") == 1 and home.restream.in_use("p1") == 0, \
        "one hold in all: p2's replaced p1's"


def test_a_kids_desktop_s_hold_counts_on_any_source_the_server_serves(watching, monkeypatch):
    """A desktop paired as a kids device is told every served source
    (`/api/v1/sources`); its hold of one its lineup has no channel of is
    taken, so the film it plays there from its own login is counted and a
    TV is not opened past the account's one connection."""
    home, api, host, _p = watching
    _sources_two(home, host, monkeypatch)
    monkeypatch.setattr(home, "limit", lambda _pid: 1)
    profiles = [{"id": "me", "name": "Me"},
                {"id": "k1d5a0b1", "name": "Lisa", "kids": True, "only_allowed": True,
                 "allowed": {"p1": {"live": ["1"]}, "p2": {"vod": ["7"]}}}]
    api.store.settings.values["profiles_list"] = json.dumps(profiles)
    mac, _ = _pair(api, "watch", kids=True, name="Kid's Mac", kind="desktop")
    answer = Client(api, mac).call("GET", "/api/v1/sources")[2]
    told = {x["id"] for x in answer["items"]}
    assert "p2" in told
    st, _h, held = _open(api, mac, {"source": "p2", "direct": True})
    assert st == 201 and held["source"] == "p2"
    assert home.restream.in_use("p2") == 1
    tv, _ = _pair(api, "watch", name="TV")
    st2, _h, _s = _open(api, tv, {"source": "p2", "stream": "1"})
    assert st2 != 201, "p2's one connection is the kids desktop's film"
    # A kids device that is no desktop still holds only where its lineup has a channel.
    kid_tv, _ = _pair(api, "watch", kids=True, name="Kid's TV")
    st3, _h, _e = _open(api, kid_tv, {"source": "p2", "direct": True})
    assert st3 == 404


def test_a_session_gone_is_404_by_its_key_never_a_wrong_try(watching, monkeypatch):
    """A device that opens again a session that ended - idle, deleted, its
    channel gone - is told it is gone (404), never 401: a device away stops
    at a 401 until it pairs again. A wrong key for a session there is still
    a 401 counted as a wrong try."""
    from dopeiptv.core import home_gate
    home, api, _host, _prov = watching
    token, _did = _pair(api, "watch", name="Phone")
    s = _open(api, token, {"source": "p1", "stream": "1"})[2]
    path = f"/api/v1/sessions/{s['session']}/stream.ts"
    tries: list[str] = []
    real = home_gate.wrong_token
    monkeypatch.setattr(home_gate, "wrong_token",
                        lambda *a, **k: (tries.append(a[1]), real(*a, **k))[1])
    assert _read(api, f"{path}?key={'B' * 22}")[0] == 401
    assert len(tries) == 1, "a wrong key for a session there is counted"
    assert Client(api, token).call("DELETE", f"/api/v1/sessions/{s['session']}?at_once=1")[0] == 204
    assert _read(api, f"{path}?key={s['stream_key']}")[0] == 404
    assert _read(api, f"/api/v1/sessions/s_{'0' * 20}/stream.ts?key={'C' * 22}")[0] == 404
    assert len(tries) == 1, "a session gone is no guess"


# -- the guide as the Apple apps ask it: half days, gzip, now and next ------------------------

def _guide_file(path, now, hours_before=30, hours_after=100):
    """A guide whose channel one.tv has a programme every hour around *now*."""
    def stamp(t):
        return time.strftime("%Y%m%d%H%M%S +0000", time.gmtime(t))
    start = now - now % 3600 - hours_before * 3600
    rows = []
    for k in range(hours_before + hours_after):
        t = start + k * 3600
        rows.append(f'<programme channel="one.tv" start="{stamp(t)}" stop="{stamp(t + 3600)}">'
                    f'<title>Show {t}</title><desc>{"What happens in it. " * 8}</desc>'
                    '</programme>')
    path.write_text('<?xml version="1.0"?><tv><channel id="one.tv"><display-name>One'
                    '</display-name></channel>' + "".join(rows) + "</tv>", encoding="utf-8")


def _ready(client, path, wait=15.0):
    status, headers, got = client.call("GET", path)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline and got.get("pending"):
        assert headers.get("Retry-After") == str(sl.PENDING_RETRY_S), "a pending guide says when"
        time.sleep(0.2)
        status, headers, got = client.call("GET", path)
    assert status == 200 and got["pending"] is False, got
    return headers, got


def test_any_half_day_is_answered_and_none_stays_pending(watching, tmp_path):
    """The Apple apps ask fixed half days (00:00 and 12:00 UTC): one earlier
    today, tomorrow's and the day after's are answered from the texts the
    server keeps for the real time - one past them answers nothing, never
    "pending" for ever (it did: the texts held an hour back and a day on,
    and a part outside them was asked again until the next download)."""
    _home, api, _host, _provider = watching
    token, _ = _pair(api, "watch")
    c = Client(api, token)
    now = int(time.time())
    _guide_file(tmp_path / "epg_p1.xml", now)
    half = 43_200
    here = now - now % half
    for frm in (here - half, here, here + half, here + 4 * half):
        _h, got = _ready(c, f"/api/v1/guide?source=p1&streams=1&from={frm}&to={frm + half}")
        progs = got["items"][0]["programmes"]
        assert progs, frm - here
        assert all(p["stop"] > frm and p["start"] < frm + half for p in progs)
    far = here + 10 * half
    _h, got = _ready(c, f"/api/v1/guide?source=p1&streams=1&from={far}&to={far + half}")
    assert got["items"][0]["programmes"] == [], "past what is kept: nothing, and not pending"


def test_descriptions_left_out_and_now_and_next_on_their_own(watching, tmp_path):
    _home, api, _host, _provider = watching
    token, _ = _pair(api, "watch")
    c = Client(api, token)
    now = int(time.time())
    _guide_file(tmp_path / "epg_p1.xml", now)
    frm = now - now % 3600
    _h, got = _ready(c, f"/api/v1/guide?source=p1&streams=1&from={frm}&to={frm + 7200}&desc=0")
    assert got["items"][0]["programmes"]
    assert all(set(p) == {"start", "stop", "title"} for p in got["items"][0]["programmes"])
    _h, got = _ready(c, f"/api/v1/guide?source=p1&streams=1&from={frm}&to={frm + 7200}")
    assert all(p["desc"] for p in got["items"][0]["programmes"])
    assert c.call("GET", "/api/v1/guide?source=p1&desc=yes")[0] == 422
    _h, got = _ready(c, "/api/v1/guide/now?source=p1&limit=500")
    one = next(i for i in got["items"] if i["stream"] == "1")
    assert one["now"] == {"title": f"Show {frm}", "start": frm, "stop": frm + 3600}
    assert one["next"] == {"title": f"Show {frm + 3600}", "start": frm + 3600,
                           "stop": frm + 7200}
    two = next(i for i in got["items"] if i["stream"] == "2")
    assert two["now"] is None and two["next"] is None, "a channel the guide does not know"
    assert got["total"] == len(got["items"]) and got["next"] is None
    assert c.call("GET", "/api/v1/guide/now?source=p1&limit=501")[0] == 422
    assert c.call("GET", "/api/v1/guide/now")[0] == 422
    info = c.call("GET", "/api/v1/info")[2]
    assert {"guide_now", "gzip"} <= set(info["capabilities"])


def _raw(api, token, path, headers):
    import gzip as gz
    cl = Client(api)
    conn = _Conn(api.port, cl.ctx, cl.name)
    try:
        conn.request("GET", path, headers={"Authorization": f"Bearer {token}", **headers})
        r = conn.getresponse()
        data = r.read()
        h = {k.lower(): v for k, v in r.getheaders()}
        if h.get("content-encoding") == "gzip":
            data = gz.decompress(data)
        return r.status, h, data
    finally:
        conn.close()


def test_gzip_when_taken_and_one_tag_either_way_and_never_for_info(watching, tmp_path):
    _home, api, _host, _provider = watching
    token, _ = _pair(api, "watch")
    c = Client(api, token)
    now = int(time.time())
    _guide_file(tmp_path / "epg_p1.xml", now)
    frm = now - now % 43_200
    path = f"/api/v1/guide?source=p1&streams=1&from={frm}&to={frm + 43_200}"
    _ready(c, path)
    plain = _raw(api, token, path, {})
    packed = _raw(api, token, path, {"Accept-Encoding": "br;q=1, gzip;q=0.8"})
    assert "content-encoding" not in plain[1] and packed[1]["content-encoding"] == "gzip"
    assert int(packed[1]["content-length"]) < len(plain[2]) // 2
    assert packed[2] == plain[2], "the same bytes, unpacked"
    assert packed[1]["etag"] == plain[1]["etag"] == sa.etag_of(plain[2])
    assert packed[1]["vary"] == "Accept-Encoding"
    refused = _raw(api, token, path, {"Accept-Encoding": "gzip;q=0"})
    assert "content-encoding" not in refused[1]
    info = _raw(api, token, "/api/v1/info", {"Accept-Encoding": "gzip"})
    assert "content-encoding" not in info[1], "what holds a secret is never compressed"
    small = _raw(api, token, "/api/v1/categories?source=p1", {"Accept-Encoding": "gzip"})
    assert small[0] == 200 and "content-encoding" not in small[1], "under 1 KB: as it is"


def test_an_unchanged_guide_answers_304_without_its_body_made(watching, tmp_path, monkeypatch):
    _home, api, _host, _provider = watching
    token, _ = _pair(api, "watch")
    c = Client(api, token)
    now = int(time.time())
    _guide_file(tmp_path / "epg_p1.xml", now)
    frm = now - now % 43_200
    path = f"/api/v1/guide?source=p1&streams=1&from={frm}&to={frm + 43_200}"
    headers, _got = _ready(c, path)
    tag = headers["ETag"]
    assert c.call("GET", path)[1]["ETag"] == tag, "the same question, the same bytes"
    made = []
    real = sl.guide
    monkeypatch.setattr(sl, "guide", lambda *a, **k: made.append(1) or real(*a, **k))
    status, h, _ = c.call("GET", path, headers={"If-None-Match": tag})
    assert status == 304 and h["ETag"] == tag and not made, "decided before the body"
    status, _h, _ = c.call("GET", path + "&desc=0", headers={"If-None-Match": tag})
    assert status == 200 and made, "another question is made"
    made.clear()
    _guide_file(tmp_path / "epg_p1.xml", now + 3600)       # a new copy downloaded
    os = __import__("os")
    st = os.stat(tmp_path / "epg_p1.xml")
    os.utime(tmp_path / "epg_p1.xml", ns=(st.st_atime_ns, st.st_mtime_ns + 10 ** 9))
    status, _h, got = c.call("GET", path, headers={"If-None-Match": tag})
    assert made, "a new copy: made again, never a 304 from the old one"


def test_the_texts_follow_the_real_time_and_one_writer_serves_the_server(tmp_path):
    from dopeiptv.services import server_xtream as sx
    clock = [float(int(time.time()))]
    now = int(clock[0])
    _guide_file(tmp_path / "epg_p1.xml", now, hours_after=200)
    progs = sx.Programmes(lambda pid: str(tmp_path / f"epg_{pid}.xml"), clock=lambda: clock[0])
    ch = type("Ch", (), {"epg_id": "one.tv", "name": "One"})()

    def settled(at, until=None):
        deadline = time.monotonic() + 15
        state, rows = progs.read("p1", ch, at, 5, until)
        while state == sx.PENDING and time.monotonic() < deadline:
            time.sleep(0.1)
            state, rows = progs.read("p1", ch, at, 5, until)
        return state, rows
    state, rows = settled(clock[0])
    assert state == sx.READY and rows
    first = progs.held("p1")
    assert first.until >= now + sx.TEXTS_AHEAD - 5
    clock[0] += 3 * 86_400                                  # three days on, no new copy
    state, rows = settled(clock[0])
    assert state == sx.READY and rows and rows[0][1] > clock[0], "written again for now"
    assert progs.held("p1") is not first and progs.held("p1").since > first.since
    holder = type("Home", (), {})()
    one = sx.Programmes.shared(holder, None)
    assert sx.Programmes.shared(holder, None) is one, "one writer per server"


def test_source_aliases_share_an_allowance_but_not_channel_keys(watching, monkeypatch):
    home, api, host, prov = watching
    pl = dict(host.sources()[0], username="one")
    sources = [pl, dict(pl, id="copy"), dict(pl, id="other", username="two")]
    monkeypatch.setattr(host, "sources", lambda: sources)
    home.config.sources = {p["id"]: [] for p in sources}
    assert home.auto_tuners() == home.total() == 2
    assert home.limit("copy") == 1
    token, _ = _pair(api, "watch")
    second, _ = _pair(api, "watch")
    assert _open(api, token, {"source": "p1", "stream": "1"})[0] == 201
    for request in ({"stream": "2"}, {"direct": True, "if_room": True}):
        status, _, got = _open(api, second, {"source": "copy", **request})
        assert status == 409 and got["error"]["code"] == "connection_limit", got
    assert prov.connections == {"/live/1.ts": 1}
    from dopeiptv.core.restream import Busy
    with pytest.raises(Busy) as err:
        home.restream.hold("copy", "Title", "phone", lambda: None)
    assert err.value.account and not err.value.whole
    assert _open(api, second, {"source": "other", "stream": "2"})[0] == 201
    assert home.restream.account_in_use("copy") == home.restream.in_use("p1") == 1
    assert home.restream.in_use("copy") == 0
    assert home.restream.make_room("copy", 1) == 1
    assert home.restream.in_use("other") == 1


def test_window_counts_each_account_only_once(watching, monkeypatch):
    home, api, host, _ = watching
    pl = dict(host.sources()[0], username="one")
    monkeypatch.setattr(host, "sources", lambda: [pl, dict(pl, id="copy")])
    home.config.sources = {"p1": [], "copy": []}
    host.app = 1
    assert api._in_use()[0]["in_use"] == 1


@pytest.mark.parametrize("scope", ["watch", "record"])
def test_a_window_start_during_first_data_cannot_be_missed(watching, monkeypatch, scope):
    home, api, host, _ = watching
    home.config.tuners = 3
    home._client_of("p1").max_connections = 3
    token, _ = _pair(api, scope)
    other, _ = _pair(api, "watch")
    assert _open(api, other, {"source": "p1", "stream": "1"})[0] == 201

    def first_data(viewer):
        host.host_now = lambda: {"window": True, "playing": {
            "kind": "live", "source": "p1", "stream": "3", "private": False, "shared": True}}
        api.sessions.host_changed.set()
        api.sessions.look()
        return True

    monkeypatch.setattr(home.restream, "first_data", first_data)
    status, _, got = _open(api, token, {"source": "p1", "stream": "2"})
    assert status == 409 and got["error"]["code"] == "host_playing"
    assert not api.sessions.all() and home.restream.in_use() == 0


def test_no_session_published_after_shutdown_during_first_data(watching, monkeypatch):
    home, api, _, _provider = watching
    token, _ = _pair(api, "watch")

    def first_data(viewer):
        api.sessions.close()
        return True

    monkeypatch.setattr(home.restream, "first_data", first_data)
    assert _open(api, token, {"source": "p1", "stream": "1"})[0] == 503
    assert not api.sessions.all() and home.restream.in_use() == 0


def test_an_independent_viewer_can_follow_on_the_same_channel(watching):
    home, api, _, prov = watching
    leader, _ = _pair(api, "watch", kind="desktop")
    other, _ = _pair(api, "watch", kind="desktop")
    channel = {"source": "p1", "stream": "1"}
    first = _open(api, leader, channel)[2]
    old = _open(api, other, channel)[2]
    client = Client(api, other)
    follow = client.call("GET", "/api/v1/status")[2]["channels"][0]["follow"]
    join = dict(channel, follow=follow, replaces=old["session"], attempt="a" * 32)
    path = "/api/v1/sessions/join"
    assert client.call("POST", path, dict(join, follow="0" * 24))[0] == 503
    status, _, reply = client.call("POST", path, join)
    assert status == 201 and reply["replaced"] == old["session"]
    again = client.call("POST", path, join)
    assert again[0] == 200 and again[2]["session"] == reply["session"]
    assert prov.connections == {"/live/1.ts": 1}
    assert _open(api, leader, dict(channel, stream="2", replaces=first["session"]))[0] == 201
    assert home.restream.in_use() == 1
