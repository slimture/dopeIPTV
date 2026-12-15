"""Casting through the home server (services/server_sessions.py's ``cast``,
the tuner's ``/cast/<token>.<ext>`` in services/home_server.py; docs/design/
server-api.md 9.5): a session asked with ``"cast"`` is read by its receiver
on the tuner's port over plain http, on the channel's one connection
whoever else watches it - by its token alone, from the addresses it is for,
never a web page's, never once it ended (a 404 a TV may ask again, not a
guess), its device revoked or its receiver an address off the home
network; a change of channel on the TV is a change of the same session's
connection."""
from __future__ import annotations

import http.client
import re

import pytest

from dopeiptv.core import hdhr
from dopeiptv.services import server_sessions as ss
from tests.test_server_api import Client, _pair
from tests.test_server_mode import provider  # noqa: F401 - the fixture
from tests.test_server_sessions import _open, watching  # noqa: F401 - the fixture

TV = "192.168.1.50"


@pytest.fixture(autouse=True)
def _here(monkeypatch):
    """The test's tuner listens on loopback: the cast's address names it."""
    monkeypatch.setattr(hdhr, "address_towards", lambda _ip: "127.0.0.1")


def _get(url, headers=None, n=188 * 20, method="GET"):
    m = re.fullmatch(r"http://([^/:]+):(\d+)(/.*)", url)
    assert m, url
    conn = http.client.HTTPConnection(m.group(1), int(m.group(2)), timeout=10)
    try:
        conn.request(method, m.group(3), headers={"Host": f"{m.group(1)}:{m.group(2)}",
                                                  **(headers or {})})
        r = conn.getresponse()
        data = r.read(n) if r.status == 200 and method == "GET" else r.read()
        return r.status, dict(r.getheaders()), data
    finally:
        conn.close()


def _cast(api, token, stream="1", **more):
    return _open(api, token, {"source": "p1", "stream": stream, "cast": TV, **more})


def test_a_cast_is_its_session_read_on_the_tuner_s_port(watching):  # noqa: F811
    home, api, _host, prov = watching
    token, _d = _pair(api, "watch", name="MacBook", kind="desktop")
    status, _h, s = _cast(api, token)
    assert status == 201, s
    url = s["cast_url"]
    assert re.fullmatch(rf"http://127\.0\.0\.1:{home.port}/cast/[A-Za-z0-9_-]{{43}}\.ts", url)
    assert s["cast"] is True and s["expires_idle"] == int(ss.CAST_IDLE_S)
    status, h, data = _get(url)
    assert status == 200 and h["Content-Type"] == "video/mp2t" and data[:1] == b"\x47"
    status, h, _d = _get(url, method="HEAD")
    assert status == 200 and h["Content-Type"] == "video/mp2t"
    assert prov.connections == {"/live/1.ts": 1}
    token_part = url.rsplit("/", 1)[1].split(".")[0]
    listed = Client(api, token).call("GET", "/api/v1/sessions")[2]
    assert token_part not in repr(listed), "the cast's address is said once, when it is made"


def test_a_cast_shares_the_channel_its_device_watched_and_outlives_it(watching):  # noqa: F811
    home, api, _host, prov = watching
    token, _d = _pair(api, "watch", name="MacBook", kind="desktop")
    status, _h, own = _open(api, token, {"source": "p1", "stream": "1"})
    assert status == 201, own
    status, _h, cast = _cast(api, token)
    assert status == 201, cast
    assert cast["viewers"] == 2 and cast["shared"] is True
    # The desktop hands the picture to the TV: its own session ends.
    assert Client(api, token).call("DELETE", f"/api/v1/sessions/{own['session']}")[0] == 204
    status, _h, data = _get(cast["cast_url"])
    assert status == 200 and data[:1] == b"\x47"
    assert prov.connections == {"/live/1.ts": 1}, "one connection all along"


def test_the_receiver_is_an_address_of_the_home_network(watching):  # noqa: F811
    _home, api, _host, _prov = watching
    token, _d = _pair(api, "watch")
    for bad in ("127.0.0.1", "::1", "8.8.8.8", "0.0.0.0", "224.0.0.1", "tv.local",
                "fe80::1%eth0", "", 192168150, None, ["192.168.1.50"]):
        status, _h, err = _open(api, token, {"source": "p1", "stream": "1", "cast": bad})
        assert status == 422 and err["error"]["field"] == "cast", (bad, err)
    status, _h, err = _open(api, token, {"source": "p1", "direct": True, "cast": TV})
    assert status == 422 and err["error"]["field"] == "cast"
    assert ss.receiver_of("::ffff:192.168.1.50") == "192.168.1.50"
    assert ss.receiver_of("fd00::5") == "fd00::5"
    assert ss.receiver_of("here") == ss.HERE


class _H:
    def __init__(self):
        self.headers = {}


def test_another_address_a_guess_and_an_ended_cast_are_told_apart(watching):  # noqa: F811
    home, api, _host, _prov = watching
    token, _d = _pair(api, "watch", name="MacBook", kind="desktop")
    status, _h, s = _cast(api, token)
    assert status == 201, s
    url = s["cast_url"]
    good = url.rsplit("/", 1)[1].split(".")[0]
    said = ss.serve_cast(api, _H(), good, "192.168.1.77", "GET", home.limiter)
    assert said is not None and said[0] == 403, "another device on the network"
    status, _h, _d = _get(url.replace(good, "B" * 43))
    assert status == 401
    assert Client(api, token).call("DELETE", f"/api/v1/sessions/{s['session']}")[0] == 204
    for _ in range(12):
        status, _h, _d = _get(url)
        assert status == 404, "a TV trying an ended cast again is no guess"
    assert not home.limiter.blocked("127.0.0.1")


def test_a_web_page_and_a_name_not_the_home_s_are_refused(watching):  # noqa: F811
    _home, api, _host, _prov = watching
    token, _d = _pair(api, "watch")
    status, _h, s = _cast(api, token)
    assert status == 201, s
    assert _get(s["cast_url"], {"Origin": "https://example.com"})[0] == 403
    assert _get(s["cast_url"], {"Sec-Fetch-Site": "cross-site"})[0] == 403
    assert _get(s["cast_url"], {"Host": "rebound.example.com"})[0] == 403


def test_a_revoked_device_s_cast_ends(watching):  # noqa: F811
    _home, api, _host, _prov = watching
    token, did = _pair(api, "watch")
    status, _h, s = _cast(api, token)
    assert status == 201, s
    api.revoke(did, api.store.get(did))
    assert _get(s["cast_url"])[0] == 404


def test_the_tv_changes_channel_on_the_same_connection(watching):  # noqa: F811
    _home, api, _host, prov = watching
    token, _d = _pair(api, "watch", name="MacBook", kind="desktop")
    status, _h, one = _cast(api, token)
    assert status == 201, one
    assert _get(one["cast_url"])[0] == 200
    status, _h, two = _cast(api, token, stream="2", replaces=one["session"])
    assert status == 201, two
    assert two["replaced"] == one["session"] and two["cast_url"] != one["cast_url"]
    assert _get(one["cast_url"])[0] == 404
    status, _h, data = _get(two["cast_url"])
    assert status == 200 and data[:1] == b"\x47"
    assert prov.connections.get("/live/2.ts") == 1


def test_a_cast_waits_longer_for_its_tv_than_a_session_for_its_reader(watching):  # noqa: F811
    _home, api, _host, _prov = watching
    token, _d = _pair(api, "watch", name="MacBook", kind="desktop")
    status, _h, s = _cast(api, token)
    assert status == 201, s
    sessions = ss.sessions_of(api)
    got = next(x for x in sessions.all() if x.id == s["session"])
    got.seen -= ss.SESSION_IDLE_S + 5
    sessions.look()
    assert not got.ended, "a TV paused a while"
    got.seen -= ss.CAST_IDLE_S
    sessions.look()
    assert got.ended


def test_a_cast_is_asked_on_the_home_network(watching):  # noqa: F811
    _home, api, _host, _prov = watching
    token, _d = _pair(api, "watch")
    dev = api.store.by_token(token)

    class Away:
        _outside = True
        _token_now = token
        client_address = ("203.0.113.9", 1)
        headers = {}

        def __init__(self):
            self.api = api

        def _need(self, d, scope):
            pass

        def _only(self, method, *allowed):
            pass

        def _read_body(self):
            return {"source": "p1", "stream": "1", "cast": TV}

    with pytest.raises(Exception) as got:
        ss.answer(Away(), "sessions", "POST", dev, {})
    assert getattr(got.value, "status", None) == 403


def test_here_is_read_by_the_asking_device_s_own_converter(watching):  # noqa: F811
    _home, api, _host, prov = watching
    token, _d = _pair(api, "watch", name="MacBook", kind="desktop")
    status, _h, s = _open(api, token, {"source": "p1", "stream": "1", "cast": "here"})
    assert status == 201, s
    got = next(x for x in ss.sessions_of(api).all() if x.id == s["session"])
    assert got.cast_receiver == ss.HERE and got.cast_to == frozenset({"127.0.0.1"})
    status, _h, data = _get(s["cast_url"])
    assert status == 200 and data[:1] == b"\x47"
