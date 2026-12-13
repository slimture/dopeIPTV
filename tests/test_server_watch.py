"""Watching through the home server, the desktop's side (core/server_watch.py,
core/server_link.py, core/server_relay.py; docs/design/server-api.md 9, step
4 of its build order), against the real API on 127.0.0.1: a session opened
and read through the relay's alias over TLS to the server's pin, the alias
pointed at the session asked for again, the full account's holders read as
from outside, the counts, a direct hold renewed and ended, and a server that
does not answer said within the connect timeout."""
from __future__ import annotations

import socket
import time
import urllib.error
import urllib.request

import pytest

from dopeiptv.core import server_link as sl
from dopeiptv.core import server_watch as sw
from dopeiptv.core.server_relay import WATCH_MAX, Relay
from tests.test_server_sessions import watching  # noqa: F401 - the fixture
from tests.test_server_mode import provider  # noqa: F401 - the fixture

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _paired(api, scope="watch", name="Desk", kids=False):
    offer = api.new_pairing((scope,), kids, by="a test")
    return sl.pair(f"127.0.0.1:{api.port}", offer.code, name, rounds=1000)


def _first(url, n=188 * 10):
    with OPENER.open(url, timeout=10) as r:
        assert r.status == 200 and r.headers["Content-Type"] == "video/mp2t"
        return r.read(n)


def test_a_session_is_read_through_the_relay_s_alias(watching):  # noqa: F811
    home, api, _host, prov = watching
    p = _paired(api)
    s = sw.open_session(p, "p1", "1")
    assert s.session.startswith("s_") and not s.direct
    assert not hasattr(s, "key"), "the stream key is not kept: the relay sends the token"
    # The same channel asked for again answers its session without a stream
    # key (D1): read, the same session, nothing replaced.
    again = sw.open_session(p, "p1", "1", replaces=s.session)
    assert again.session == s.session and not again.direct
    relay = Relay(p, idle_s=0.2)
    try:
        alias = relay.watch(s.session)
        url = relay.watch_url(alias)
        assert s.session not in url and p.token not in url
        assert _first(url)[:1] == b"\x47"
        assert prov.connections == {"/live/1.ts": 1}
        time.sleep(0.4)
        assert relay.running, "a channel watched keeps the relay however idle"
        # A wrong key or an alias it does not know is nothing.
        for bad in (url.replace(relay.key, "x" * 32), relay.watch_url("w_" + "0" * 20)):
            with pytest.raises(urllib.error.HTTPError) as e:
                OPENER.open(bad, timeout=10)
            assert e.value.code == 404
        with pytest.raises(urllib.error.HTTPError) as e:
            OPENER.open(urllib.request.Request(url, headers={"Origin": "http://evil.example"}),
                        timeout=10)
        assert e.value.code == 403
        # Asked for again (another channel replacing it), the same address
        # reads the new session.
        s2 = sw.open_session(p, "p1", "2", replaces=s.session)
        assert s2.replaced == s.session
        assert relay.point(alias, s2.session) and relay.session_of(alias) == s2.session
        assert _first(url)[:1] == b"\x47"
        assert "/live/2.ts" in prov.connections
        # The session gone on the server: the alias reads nothing.
        assert sw.end(p, s2.session)
        with pytest.raises(urllib.error.HTTPError) as e:
            OPENER.open(url, timeout=10)
        assert e.value.code == 404
        relay.forget(alias)
        assert not relay.watching()
    finally:
        relay.close()


def test_the_relay_keeps_at_most_watch_max_aliases_and_close_forgets_them():
    relay = Relay(None, idle_s=60)
    try:
        aliases = [relay.watch("s_" + f"{i:020x}") for i in range(WATCH_MAX + 2)]
        assert relay.session_of(aliases[0]) == "" and relay.session_of(aliases[1]) == ""
        assert relay.session_of(aliases[-1]) == "s_" + f"{WATCH_MAX + 1:020x}"
        assert not relay.point(aliases[0], "s_" + "1" * 20), "a gone alias is not pointed"
        assert relay.watching()
    finally:
        relay.close()
    assert not relay.watching(), "a channel read through it ends with it"


def test_desktops_join_and_read_after_a_zap_over_the_paired_link(watching):  # noqa: F811
    home, api, _host, prov = watching
    desk = _paired(api, "watch", name="Desk")
    mac = _paired(api, "record", name="MacBook")
    first = sw.open_session(desk, "p1", "1")
    row, = sl.watching(mac).channels
    assert row.devices == ("Desk",) and row.follow
    joined = sw.open_session(mac, row.source, row.stream, follow=row.follow)
    relay = Relay(mac)
    try:
        assert _first(relay.watch_url(relay.watch(joined.session)))[:1] == b"\x47"
        sw.open_session(desk, "p1", "2", replaces=first.session)
        new, = sl.watching(mac).channels
        assert new.follow == row.follow and new.stream == "2"
        try:
            more = sw.open_session(mac, new.source, new.stream, replaces=joined.session, follow=new.follow)
        except sl.LinkError as err:
            assert err.code == sl.NOT_FOUND
            more = sw.open_session(mac, new.source, new.stream, follow=new.follow)
        assert _first(relay.watch_url(relay.watch(more.session)))[:1] == b"\x47"
        assert home.restream.in_use() == 1
        assert prov.connections == {"/live/1.ts": 1, "/live/2.ts": 1}
    finally:
        relay.close()


def test_activity_and_join_do_not_load_unrelated_lists_or_disk_status(watching, monkeypatch):  # noqa: F811
    from tests.test_server_host import _live, _window
    home, api, host, prov = watching
    _window(host, _live("1"))
    desk, mac = _paired(api), _paired(api, name="MacBook")
    p1 = host.sources()[0]
    monkeypatch.setattr(host, "sources", lambda: [p1, dict(p1, id="p2")])
    home.config.sources = {"p1": [], "p2": []}
    called = []
    channels = home.share.channels

    def lists(pl):
        called.append(pl["id"])
        return channels(pl)

    monkeypatch.setattr(home.share, "channels", lists)
    monkeypatch.setattr(api, "status", lambda dev: pytest.fail("the full status was requested"))
    row, = sl.activity(mac).channels
    assert row.follow == "host" and row.name == "One" and row.joinable
    assert not prov.connections
    sw.open_session(desk, "p1", "1")
    sw.open_session(mac, "p1", "1", follow="live")
    row, = sl.activity(mac).channels
    assert row.follow == "host" and set(row.devices) == {"Desk", "MacBook"}
    assert prov.connections == {"/live/1.ts": 1} and set(called) == {"p1"}


def test_lost_join_reply_reuses_only_that_devices_session(watching, monkeypatch):  # noqa: F811
    home, api, _host, prov = watching
    desk, mac = _paired(api), _paired(api, name="MacBook")
    sw.open_session(desk, "p1", "1")
    row, = sl.watching(mac).channels
    request, attempts = sl.request, []

    def drop_one_reply(p, method, path, body=None, **kw):
        got = request(p, method, path, body, **kw)
        if path.endswith("/join"):
            attempts.append((dict(body), got["session"]))
            if len(attempts) == 1:
                raise sl.LinkError(sl.UNREACHABLE)
        return got

    monkeypatch.setattr(sl, "request", drop_one_reply)
    joined = sw.open_session(mac, "p1", "1", follow=row.follow)
    first, second = attempts
    assert first == second and joined.session == first[1]
    assert sw.own_sessions(mac) == [(joined.session, "p1")]
    assert home.restream.in_use() == 1 and prov.connections == {"/live/1.ts": 1}
    path = "/api/v1/sessions/join"
    with pytest.raises(sl.LinkError) as changed:
        request(mac, "POST", path, dict(first[0], follow="live"))
    assert changed.value.code == sl.CONFLICT
    with pytest.raises(sl.LinkError) as invalid:
        request(mac, "POST", path, dict(first[0], attempt="invalid"))
    assert invalid.value.code == sl.INVALID
    other = _paired(api, name="Other")
    theirs = request(other, "POST", path, first[0], expected=(201,))
    assert theirs["session"] != joined.session
    assert prov.connections == {"/live/1.ts": 1}


def test_join_retry_is_bounded_and_never_retries_denials_or_ordinary_opens(monkeypatch):
    seen = []

    def unavailable(p, method, path, body, **kw):
        seen.append((path, dict(body)))
        raise sl.LinkError(code)

    monkeypatch.setattr(sl, "request", unavailable)
    monkeypatch.setattr(sl, "host_channel", lambda p: sl.Watching("One", source="p1", stream="1"))
    for code, follow, n in [(sl.UNREACHABLE, "host", 2), (sl.UNREACHABLE, "", 1),
                            (sl.SCOPE, "host", 1), (sl.CONFLICT, "host", 1),
                            (sl.NOT_FOUND, "host", 1), (sl.NO_DATA, "host", 2),
                            (sl.NO_DATA, "live", 1), (sl.NO_DATA, "", 1)]:
        seen.clear()
        with pytest.raises(sl.LinkError) as err:
            sw.open_session(None, "p1", "1", follow=follow)
        assert err.value.code == code and len(seen) == n
        assert all(item == seen[0] for item in seen)
        assert seen[0][0].endswith("/join") == bool(follow)
    for row in (None, sl.Watching("Two", source="p1", stream="2"),
                sl.Watching("One", source="p1", stream="1", joinable=False)):
        monkeypatch.setattr(sl, "host_channel", lambda p, row=row: row)
        seen.clear()
        with pytest.raises(sl.LinkError):
            sw.open_session(None, "p1", "1", follow="host")
        assert len(seen) == 1


def test_a_full_account_s_holders_and_the_counts(watching):  # noqa: F811
    home, api, _host, _prov = watching
    tv = _paired(api, "watch", name="Living room TV")
    me = _paired(api, "admin", name="MacBook")
    watcher = _paired(api, "watch", name="Kitchen")
    held = sw.open_session(tv, "p1", "1")
    with pytest.raises(sl.LinkError) as e:
        sw.open_session(me, "p1", "2")
    assert e.value.code == sl.FULL and e.value.status == 409
    [h] = sw.read_holders(e.value.error)
    assert h.device == "Living room TV" and h.channel == "One"
    assert (h.source, h.stream, h.sessions) == ("p1", "1", (held.session,))
    with pytest.raises(sl.LinkError) as e:
        sw.open_session(watcher, "p1", "2")
    assert sw.read_holders(e.value.error) == [
        sw.Holder(taken=True, channel="One", source="p1", stream="1")]
    c = sw.counts(me)
    one = c.of("p1")
    assert c.fresh() and one == sw.SourceCount("p1", 1, 1, 0)
    assert sw.room(one, None) is False and sw.room(one, 2) is True
    assert sw.room(None, 5) is None and sw.room(sw.SourceCount("p1", 0, None), None) is None


def test_a_direct_hold_renewed_and_ended(watching):  # noqa: F811
    home, api, _host, _prov = watching
    p = _paired(api)
    sid = sw.hold_direct(p, "p1", title="A film (2021)")
    assert sid.startswith("s_") and home.restream.in_use() == 1
    got = sw.renew(p, sid)
    assert got and got.shared is None, "a direct hold shares nothing"
    again = sw.hold_direct(p, "p1")
    assert again != sid and home.restream.in_use() == 1, "one per device, the older replaced"
    assert sw.renew(p, sid) is False, "the older one is gone: a 404"
    one = sw.counts(p).of("p1")
    assert sw.room(one, None, own_direct=1) is True, \
        "this computer's own hold is not another's: the next play takes its place"
    assert sw.room(one, None) is False and sw.room(one, None, own_direct=1, here=1) is False
    assert sw.end(p, again) and home.restream.in_use() == 0
    assert sw.renew(p, "not a session") is False and sw.end(p, "") is False


def test_renew_says_whether_another_device_watches_and_the_own_sessions_are_listed(
        watching, monkeypatch):  # noqa: F811
    home, api, _host, _prov = watching
    monkeypatch.setattr(home, "limit", lambda _pid: 2)  # the desktop's two holds on one source
    desk, tv = _paired(api, name="Desk"), _paired(api, name="TV")
    mine = sw.open_session(desk, "p1", "1")
    assert sw.renew(desk, mine.session).shared is False
    theirs = sw.open_session(tv, "p1", "1")
    assert sw.renew(desk, mine.session).shared is True, "the TV watches it too"
    ext = sw.hold_direct(desk, "p1", external=True)
    own = sw.hold_direct(desk, "p1")
    assert home.restream.in_use() == 3, "the channel, and both holds beside each other"
    assert sw.own_sessions(desk) == [(mine.session, "p1")], "no hold, no other device's"
    assert sw.own_sessions(tv) == [(theirs.session, "p1")]
    admin = _paired(api, "admin", name="Laptop")
    assert sw.own_sessions(admin) == [], "an admin is listed every device's: none its own"
    adm = sw.open_session(admin, "p1", "1")
    assert sw.own_sessions(admin) == [(adm.session, "p1")]
    assert sw.end(admin, adm.session)
    for sid in (mine.session, theirs.session, ext, own):
        assert sw.end(desk if sid != theirs.session else tv, sid)
    assert sw.own_sessions(desk) == []


def test_a_private_session_without_memory_is_said_as_such(watching):  # noqa: F811
    home, api, _host, prov = watching
    p = _paired(api)
    with pytest.raises(sl.LinkError) as e:
        sw.open_session(p, "p1", "1", private=True)
    assert e.value.code == sl.PRIVATE and prov.connections == {}
    with pytest.raises(sl.LinkError) as e:
        sw.open_session(p, "p1", "9")
    assert e.value.code == sl.NO_DATA


def test_a_server_that_does_not_answer_is_said_within_the_connect_timeout(monkeypatch):
    seen = []

    class Sock:
        def __init__(self, *a, **k):
            pass

        def settimeout(self, t):
            seen.append(("timeout", t))

        def connect(self, addr):
            seen.append(("connect", addr))
            raise socket.timeout()

        def close(self):
            pass

    monkeypatch.setattr(sl.socket, "getaddrinfo",
                        lambda host, port, type=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                                                     ("192.168.1.20", port))])
    monkeypatch.setattr(sl.socket, "socket", Sock)
    p = sl.Paired("0" * 32, "Home", "192.168.1.20", 3676, b"\0" * 32, "d_" + "0" * 16,
                  ("watch",), False, token="dpt1_x")
    with pytest.raises(sl.LinkError) as e:
        sw.counts(p)
    assert e.value.code == sl.UNREACHABLE
    assert seen[0] == ("timeout", sl.CONNECT_TIMEOUT), "connecting waits two seconds at most"
    reach = sw.Reach(clock=lambda: now[0])
    now = [100.0]
    reach.note(False)
    assert reach.down()
    now[0] += sw.UNREACHABLE_S + 1
    assert not reach.down(), "remembered about a minute"
    reach.note(False)
    reach.note(True)
    assert not reach.down()


def test_what_the_server_says_of_a_full_account_is_read_as_from_outside():
    err = {"holders": [
        {"device": "the server"},
        {"device": "the server", "recording": "News‮ at \x1b[31mNine"},
        {"device": "the server", "recording": "", "private": True},
        {"device": "TV ", "private": True, "channel": "secret"},
        {"device": "Mac", "direct": True, "session": "s_" + "a" * 20, "title": "x" * 500},
        {"device": "Box", "channel": "One", "source": "../p1", "stream": True,
         "sessions": ["s_" + "b" * 20, "bad", 5]},
        {"taken": True}, {"device": 5}, "nothing", None, {"device": ""}]
        + [{"taken": True}] * 200}
    got = sw.read_holders(err)
    assert len(got) == sw.HOLDERS_MAX - 4, "HOLDERS_MAX rows read, those that do not read out"
    assert got[0] == sw.Holder(server=True)
    assert got[1].server and got[1].recording == "News at [31mNine", "no control character"
    assert got[2] == sw.Holder(server=True, private=True)
    assert got[3] == sw.Holder(device="TV", private=True), "a private one names no channel"
    assert got[4].direct and len(got[4].title) == 120 and got[4].session == "s_" + "a" * 20
    assert got[5].source == "" and got[5].stream == "" and got[5].sessions == ("s_" + "b" * 20,)
    assert got[6] == sw.Holder(taken=True)
    assert sw.read_holders(None) == [] and sw.read_holders({"holders": "x"}) == []
    for bad in (None, [], {"session": "s_1"}, {"session": "s_" + "a" * 21},
                {"session": 5}, {"stream_key": "K" * 22}):
        with pytest.raises(sl.LinkError):
            sw.read_opened(bad)
    d = sw.read_opened({"session": "s_" + "c" * 20, "direct": True, "viewers": 10 ** 9})
    assert d.direct and d.viewers == 1
    # The answer to the channel already playing has no stream_key (D1).
    same = sw.read_opened({"session": "s_" + "a" * 20, "stream": "1", "viewers": 2,
                           "shared": True})
    assert same.session == "s_" + "a" * 20 and same.shared and same.viewers == 2
    c = sw.read_counts({"tuners": {"sources": [
        {"source": "p1", "in_use": 3, "limit": 2, "idle": 9},
        {"source": "p 2", "in_use": 1}, {"source": "p3", "in_use": -1, "limit": 0, "idle": True},
        {"source": "p4", "in_use": 1.5, "limit": "2"}]}}, at=5.0)
    assert c.sources == (sw.SourceCount("p1", 3, 2, 3), sw.SourceCount("p3", 0, None, 0),
                         sw.SourceCount("p4", 0, None, 0))
    assert not c.fresh(now=5.0 + sw.COUNTS_FRESH_S + 1) and c.fresh(now=6.0)
    assert not c.fresh(now=1.0), "counts from a clock that went back are none"
    with pytest.raises(sl.LinkError):
        sw.read_counts([], at=0.0)


def test_the_api_s_codes_for_watching():
    err = {"error": {"code": "connection_limit", "holders": [{"taken": True}]}}
    e = sl.error_of(409, err)
    assert e.code == sl.FULL and e.error["holders"] == [{"taken": True}]
    assert sl.error_of(409, {"error": {"code": "private_unavailable"}}).code == sl.PRIVATE
    assert sl.error_of(503, {"error": {"code": "no_data"}}).code == sl.NO_DATA
    assert sl.error_of(409, {"error": {"code": "too_many_sessions"}}).code == sl.CONFLICT
    assert sl.error_of(409, {"error": "x"}).error == {}
    with pytest.raises(sl.LinkError):
        sl.open_session_stream(_fake_paired(), "s_../../x")


def _fake_paired():
    return sl.Paired("0" * 32, "Home", "127.0.0.1", 1, b"\0" * 32, "d_" + "0" * 16,
                     ("watch",), False, token="dpt1_x")


def test_only_watching_connects_within_two_seconds_a_recording_s_file_as_before(monkeypatch):
    """server_link's CONNECT_TIMEOUT for a session's stream alone; step 3's
    recordings relay (open_file) connects within STREAM_TIMEOUT, as before."""
    made = []

    class Conn:
        def __init__(self, host, port, pin, timeout, connect_timeout=None, sni=None,
                     away=False):
            made.append((timeout, connect_timeout))

        def connect(self):
            raise sl.LinkError(sl.UNREACHABLE)

        def request(self, *a, **k):
            raise sl.LinkError(sl.UNREACHABLE)

        def close(self):
            pass

    monkeypatch.setattr(sl, "_Conn", Conn)
    p = sl.Paired("0" * 32, "Home", "192.168.1.20", 3676, b"\0" * 32, "d_" + "0" * 16,
                  ("watch",), False, token="dpt1_x")
    with pytest.raises(sl.LinkError):
        sl.open_session_stream(p, "s_" + "a" * 20)
    with pytest.raises(sl.LinkError):
        sl.open_file(p, "r_" + "a" * 20)
    assert made[0] == (sl.STREAM_TIMEOUT, sl.CONNECT_TIMEOUT)
    assert made[1] == (sl.STREAM_TIMEOUT, None), "a recording's file keeps its old timeout"


def test_the_counts_are_stamped_with_the_ask_s_start_not_its_answer(monkeypatch):
    # The window compares that stamp with this computer's own ends, sessions
    # and holds: an answer stamped late would be taken to know of an end made
    # while it was on its way.
    order: list = []
    clock = iter([10.0, 20.0, 30.0])

    def tick():
        t = next(clock)
        order.append(("clock", t))
        return t

    def request(paired, method, path, **kw):
        order.append(("asked", path))
        return {"tuners": {"sources": [{"source": "p1", "in_use": 1, "limit": 2}]}}
    monkeypatch.setattr(sl, "request", request)
    c = sw.counts(object(), clock=tick)
    assert order == [("clock", 10.0), ("asked", "/api/v1/status")]
    assert c.at == 10.0 and c.of("p1").in_use == 1


def test_an_end_at_once_lets_the_channel_go_there_now(watching):  # noqa: F811
    """D2: this computer hands the stream to a connection of its own (a cast,
    a multiview cell, a recording): its session ended with ``at_once`` lets
    the channel's connection go now - a plain end keeps the server's grace."""
    home, api, _host, _prov = watching
    home.restream.grace = 30.0
    p = _paired(api)
    s = sw.open_session(p, "p1", "1")
    assert sw.end(p, s.session) and home.restream.in_use() == 1, "its grace"
    s = sw.open_session(p, "p1", "1")
    assert sw.end(p, s.session, at_once=True) and home.restream.in_use() == 0


def test_a_hold_s_title_never_carries_a_login(monkeypatch):
    # D-M2: the one body that asks the server for a hold (every hold of the
    # window's - a film, an episode, an external player, the tick's - goes
    # through sw.hold_direct): whatever its title was made of, an address
    # goes as its host alone and no login, a source's own password neither.
    import pathlib
    import re

    from dopeiptv.core import log
    sent = []

    def request(_paired, _method, _path, body=None, **_k):
        sent.append(body)
        return {"session": "s_" + "1" * 20, "direct": True}
    monkeypatch.setattr(sl, "request", request)
    log.register_secrets("hunter22xyz")
    for title in ("http://alice:s3cret@203.0.113.9:8080/", "alice:s3cret@203.0.113.9:8080",
                  "rtsp://admin:s3cret@10.0.0.5:554/live", "News hunter22xyz",
                  "http://h.example/get.php?username=alice&password=s3cret",
                  "x.ts?token=s3cretTOKEN1"):
        sw.hold_direct(object(), "p1", title=title)
        said = sent[-1].get("title", "")
        assert "s3cret" not in said and "hunter22xyz" not in said, (title, said)
        assert not re.search(r"[^\s/:@]+:[^\s/@]+@", said), (title, said)
    assert sent[0]["title"] == "http://203.0.113.9:8080"
    assert sw.hold_direct(object(), "p1", title="Film 9001") and sent[-1]["title"] == "Film 9001"
    root = pathlib.Path(sw.__file__).resolve().parents[1]
    asks = [str(p.relative_to(root)) for p in root.rglob("*.py")
            if re.search(r'["\']direct["\']:\s*True', p.read_text(encoding="utf-8"))]
    assert sorted(asks) == ["core/server_watch.py", "services/server_sessions.py"], asks
