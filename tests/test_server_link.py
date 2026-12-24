"""The desktop's link to the home server (core/server_link.py) and its relay
on loopback (core/server_relay.py), against the real API on 127.0.0.1:
pairing by the code with the exchange of section 7.2, the pin kept and every
later request over TLS to it alone, a server that shows another key or does
not prove the code refused, the token kept in the settings alone, and a
recording played through the relay with Range."""
from __future__ import annotations

import dataclasses
import json
import logging
import socket
import threading
import time
import urllib.error
import urllib.request

import pytest

from dopeiptv.core import server_devices as sd
from dopeiptv.core import server_link as sl
from dopeiptv.core import server_pair as sp
from dopeiptv.core.log import redact
from dopeiptv.core.series_rules import SeriesRuleStore
from dopeiptv.core.server_relay import Relay
from dopeiptv.services import server_rec as sr
from tests import test_server_api as base
from tests.test_server_api_rec import FakeRec, _old

served = base.served
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


@pytest.fixture
def server(served, tmp_path):
    home, api, host, settings = served
    root = tmp_path / "recordings"
    root.mkdir()
    fake = FakeRec(root, settings)
    host.rec_call = lambda fn: fn(sr.RecCtx(fake, settings,
                                            lambda pid: SeriesRuleStore(settings, pid)))
    return api, fake, root


def _paired(api, scope="record", name="Desk"):
    offer = api.new_pairing((scope,), False, by="a test")
    return sl.pair(f"127.0.0.1:{api.port}", offer.code, name, rounds=1000)


def test_pairing_pins_the_server_s_key_and_its_token_opens_the_api(server):
    api, _fake, _root = server
    p = _paired(api)
    assert p.sid == api.sid and p.pin == api.identity.pin and p.host == "127.0.0.1"
    assert p.port == api.port and p.scopes == ("record",) and not p.kids
    assert p.token.startswith("dpt1_") and p.token not in repr(p)
    st = sl.status(p)
    assert st.total >= 1 and st.in_use == 0
    assert sl.sources(p) == [("p1", "Home[31m")]
    assert api.store.get(p.device).name == "Desk"


def test_a_server_that_shows_another_key_is_never_asked(server):
    api, _fake, _root = server
    p = _paired(api)
    other = dataclasses.replace(p, pin=b"\x01" * 32)
    with pytest.raises(sl.LinkError) as e:
        sl.status(other)
    assert e.value.code == sl.WRONG_KEY


def test_a_wrong_code_and_no_code(server):
    api, _fake, _root = server
    with pytest.raises(sl.LinkError) as e:
        sl.pair(f"127.0.0.1:{api.port}", "22222-22222", "x", rounds=1000)
    assert e.value.code == sl.EXPIRED
    offer = api.new_pairing(("watch",), False, by="a test")
    wrong = "33333-33333" if offer.code != "33333-33333" else "44444-44444"
    with pytest.raises(sl.LinkError) as e:
        sl.pair(f"127.0.0.1:{api.port}", wrong, "x", rounds=1000)
    assert e.value.code == sl.REFUSED
    with pytest.raises(sl.LinkError) as e:
        sl.pair(f"127.0.0.1:{api.port}", "nope", "x", rounds=1000)
    assert e.value.code == sl.CODE


def test_an_answer_that_does_not_prove_the_code_is_never_kept(server, monkeypatch):
    api, _fake, _root = server
    monkeypatch.setattr(sp, "answer_ok", lambda *a: False)
    offer = api.new_pairing(("admin",), False, by="a test")
    with pytest.raises(sl.LinkError) as e:
        sl.pair(f"127.0.0.1:{api.port}", offer.code, "x", rounds=1000)
    assert e.value.code == sl.WRONG_SERVER


def test_a_revoked_device_is_told_so(server):
    api, _fake, _root = server
    p = _paired(api)
    sl.revoke_self(p)
    with pytest.raises(sl.LinkError) as e:
        sl.status(p)
    assert e.value.code == sl.GONE


def test_recordings_jobs_and_rules_from_the_app(server):
    api, fake, root = server
    _old(root / "a.mp4", info={"title": "News", "channel": "One", "start": 1767297420})
    p = _paired(api, "record")
    recs = sl.recordings(p)
    assert [(r.title, r.channel, r.format) for r in recs] == [("News", "One", "mp4")]
    start = int(time.time()) + 3600
    job = sl.add_job(p, "p1", "1", "News at Nine", start, start + 1800, programme=True)
    assert job.title == "News at Nine" and job.state == "scheduled"
    assert fake.jobs[0]["prog_start"] == start
    rid = sl.add_rule(p, "p1", "title", "News", "1")
    assert SeriesRuleStore(api.store.settings, "p1").get(rid)["text"] == "News"
    with pytest.raises(sl.LinkError) as e:
        sl.delete_recording(p, recs[0].id)
    assert e.value.code == sl.SCOPE, "deleting needs admin"
    admin = _paired(api, "admin")
    sl.delete_recording(admin, recs[0].id)
    assert not (root / "a.mp4").exists()


def test_the_relay_plays_a_recording_with_range_and_nothing_else(server):
    api, _fake, root = server
    data = bytes(range(256)) * 64
    _old(root / "a.ts", data)
    p = _paired(api, "watch")
    rid = sl.recordings(p)[0].id
    relay = Relay(p)
    try:
        url = relay.url(rid, "ts")
        assert url.startswith(f"http://127.0.0.1:{relay.port}/") and p.token not in url
        with OPENER.open(url, timeout=10) as r:
            assert r.read() == data and r.headers["Content-Type"] == "video/mp2t"
        req = urllib.request.Request(url, headers={"Range": "bytes=10-19"})
        with OPENER.open(req, timeout=10) as r:
            assert r.status == 206 and r.read() == data[10:20]
            assert r.headers["Content-Range"] == f"bytes 10-19/{len(data)}"
        for bad, code in ((url.replace(relay.key, "x" * 32), 404),
                          (url.replace(rid, "r_" + "0" * 20), 404)):
            with pytest.raises(urllib.error.HTTPError) as e:
                OPENER.open(bad, timeout=10)
            assert e.value.code == code
        for headers in ({"Host": "evil.example"}, {"Origin": "http://evil.example"}):
            with pytest.raises(urllib.error.HTTPError) as e:
                OPENER.open(urllib.request.Request(url, headers=headers), timeout=10)
            assert e.value.code == 403
    finally:
        relay.close()
    assert not relay.running


def test_the_relay_ends_by_itself_once_nothing_plays(server):
    api, _fake, _root = server
    relay = Relay(None, idle_s=0.2)
    end = time.monotonic() + 5
    while relay.running and time.monotonic() < end:
        time.sleep(0.1)
    assert not relay.running
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", relay.port), 1).close()


def test_a_held_relay_outlasts_a_long_pause_and_ends_once_let_go():
    relay = Relay(None, idle_s=0.2)
    try:
        relay.hold(True)
        time.sleep(1.2)
        assert relay.running and relay.held, "held: paused for longer than idle_s"
        assert relay.owns(relay.url("r_" + "0" * 20, "ts"))
        assert not relay.owns(f"http://127.0.0.1:{relay.port}/{'x' * 32}/r.ts")
        assert not relay.owns(None) and relay.idle()
        relay.hold(False)
        end = time.monotonic() + 5
        while relay.running and time.monotonic() < end:
            time.sleep(0.05)
        assert not relay.running, "let go, it ends once idle as before"
    finally:
        relay.close()


def test_the_pairing_is_kept_in_the_settings_alone_and_read_as_from_outside(server, caplog):
    api, _fake, _root = server
    p = _paired(api)
    settings = base.FakeSettings()
    sl.save(settings, p)
    assert sl.load(settings) == p
    assert settings.values[sl.K_TOKEN] == p.token and p.token not in settings.values[sl.K_PAIRED]
    with caplog.at_level(logging.INFO):
        logging.getLogger("dopeiptv").info("token %s", p.token)
    assert p.token not in redact(f"x {p.token} y")
    for broken in ("", "{", "[]", json.dumps({**p.stored(), "pin": "x"}),
                   json.dumps({**p.stored(), "host": "8.8.8.8"}),
                   json.dumps({**p.stored(), "scopes": []}), "x" * 10_000):
        settings.values[sl.K_PAIRED] = broken
        assert sl.load(settings) is None, broken
    settings.values[sl.K_PAIRED] = json.dumps(p.stored())
    settings.values[sl.K_TOKEN] = "nope"
    assert sl.load(settings) is None
    sl.forget(settings)
    assert not set(settings.values) & {sl.K_PAIRED, sl.K_TOKEN}


@pytest.mark.parametrize("given,want", [
    ("192.168.1.20", ("192.168.1.20", 3676)),
    ("192.168.1.20:4000", ("192.168.1.20", 4000)),
    ("https://nas.local:3676/", ("nas.local", 3676)),
    ("[fd00::5]:3676", ("fd00::5", 3676)),
    ("fd00::5", ("fd00::5", 3676)),
    ("http://10.77.0.1:3676/", ("10.77.0.1", 3676)),
    ("HTTP://nas.local", ("nas.local", 3676)),
    ("NAS.lan", ("nas.lan", 3676)),
])
def test_an_address_as_typed(given, want):
    assert sl.parse_address(given) == want


@pytest.mark.parametrize("given", ["", "8.8.8.8", "example.com", "nas.local:0", "nas.local:x",
                                   "a@nas.local", "nas.local/x", "[fd00::5", "1.2.3.4:5:6",
                                   "http://user:pw@10.0.0.1", "x" * 300, None, 5])
def test_an_address_that_is_not_one_at_home(given):
    with pytest.raises(sl.LinkError) as e:
        sl.parse_address(given)
    assert e.value.code == sl.ADDRESS


def test_nothing_secret_leaves_by_the_settings_a_backup_or_sync():
    from dopeiptv.core import backup, sync
    for key in sl.KEYS:
        assert key in backup._LEFT_OUT, key
        assert not sync.syncable(key), key
    assert sl.K_TOKEN in backup.LOGIN_SETTINGS


def test_what_the_server_answers_is_read_as_from_outside():
    st = sl.read_status({"tuners": {"total": 2, "in_use": "1"},
                         "recordings": {"now": [{"title": "A\x1b[2J", "state": "recording",
                                                 "private": False},
                                                {"title": "Secret", "private": True}],
                                        "more": -4},
                         "channels": [{"name": "One", "viewers": 2}, {"private": True}],
                         "disk": {"recordings": {"free": 5.5, "total": 10}}})
    assert st.total == 2 and st.in_use == 0 and st.more == 0
    assert st.now[0][0] == "A[2J" and st.now[1][:2] == ("", "")
    assert st.channels == (sl.Watching("One", 2), sl.Watching(private=True)) and st.free is None
    recs, nxt = sl.read_recordings({"items": [{"id": "r_" + "a" * 20, "format": "exe"},
                                              {"id": "../x", "format": "mp4"},
                                              {"id": "r_" + "b" * 20, "format": "mp4",
                                               "title": "<b>x</b>", "size": 10}],
                                    "next": "../evil"})
    assert [r.id for r in recs] == ["r_" + "b" * 20] and recs[0].title == "<b>x</b>"
    assert nxt is None
    with pytest.raises(sl.LinkError):
        sl.read_status([])
    with pytest.raises(sl.LinkError):
        sl.read_info({"server": {"id": "x"}})


def test_a_request_has_a_deadline_however_its_answer_trickles_in(server):
    import threading
    api, _fake, _root = server
    ctx = api.identity.context()
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    stop = threading.Event()

    def serve():
        raw, _a = srv.accept()
        try:
            c = ctx.wrap_socket(raw, server_side=True)
            c.recv(4096)                                # the request
            c.sendall(b"HTTP/1.1 200 OK\r\nX-Slow: ")
            while not stop.is_set():                    # a byte at a time, each in time
                c.sendall(b"a")
                time.sleep(0.1)
        except OSError:
            pass
        finally:
            raw.close()
    threading.Thread(target=serve, daemon=True).start()
    began = time.monotonic()
    try:
        with pytest.raises(sl.LinkError) as e:
            sl.call("127.0.0.1", port, None, "GET", "/api/v1/info", timeout=0.5)
    finally:
        stop.set()
        srv.close()
    took = time.monotonic() - began
    assert e.value.code == sl.UNREACHABLE
    assert 1.0 * sl.DEADLINE_TIMES - 0.5 < took < 1.0 * sl.DEADLINE_TIMES + 2, took


def test_the_relay_hands_on_no_header_of_the_client_s(server, monkeypatch):
    api, _fake, root = server
    _old(root / "a.ts", bytes(range(256)) * 8)
    p = _paired(api, "watch")
    rid = sl.recordings(p)[0].id
    reached = []
    serve = sr.serve_file

    def watch(h, item, head, **more):
        reached.append({k.lower(): v for k, v in h.headers.items()})
        return serve(h, item, head, **more)
    monkeypatch.setattr(sr, "serve_file", watch)
    relay = Relay(p)
    try:
        url = relay.url(rid, "ts")
        for rng, sent in (("bytes=0-9", "bytes=0-9"), ("bytes=0-1,4-5", None)):
            req = urllib.request.Request(url, headers={
                "Range": rng, "Cookie": "session=abc", "Authorization": "Basic dXNlcjpwdw==",
                "X-Forwarded-For": "8.8.8.8", "Referer": "http://evil.example/"})
            with OPENER.open(req, timeout=10) as r:
                r.read()
            got = reached.pop()
            assert got.get("range") == sent
            assert got["authorization"] == f"Bearer {p.token}", "the device's own, alone"
            assert not {"cookie", "x-forwarded-for", "referer"} & set(got)
        assert relay.key not in redact(f"mpv opened {url}"), "the relay's key masked in the log"
    finally:
        relay.close()


def test_watching_now_keeps_names_and_channel_ids_but_nothing_private():
    row = {"source": "p1", "stream": 42, "name": "News", "viewers": 2,
           "devices": ["T\nV", "Phone", "extra"], "shared": True}
    st = sl.read_status({"channels": [row, dict(row, private=True),
                                      dict(row, devices="TV", stream="../x", source=False)]})
    assert st.channels == (
        sl.Watching("News", 2, False, ("TV", "Phone"), "p1", "42", True),
        sl.Watching(private=True), sl.Watching("News", 2, shared=True))


def test_only_an_explicit_idle_window_allows_starting_the_server_picture(monkeypatch):
    p = sl.Paired("0" * 32, "Home", "127.0.0.1", 3676, bytes(32), "d_" + "1" * 16,
                  ("record", "control"), False)
    reply = {"window": True, "channels": []}
    monkeypatch.setattr(sl, "request", lambda *a, **k: reply)
    assert not sl.activity(p).window_idle
    reply["playing"] = None
    assert sl.activity(p).window_idle
    reply["window"] = False
    assert not sl.activity(p).window_idle
    reply.update(window=True, playing={"private": True})
    assert not sl.activity(p).window_idle


def test_only_stop_the_joined_movie_after_a_fresh_version_check(monkeypatch):
    p = sl.Paired("0" * 32, "Home", "127.0.0.1", 3676, bytes(32), "d_" + "1" * 16,
                  ("record", "control"), False)
    media = {"id": "m_" + "a" * 24, "format": "mkv", "name": "First", "kind": "film"}
    reply = {"window": True, "playing": None, "media": media, "version": 4}
    sent = []

    def request(paired, method, path, **kwargs):
        if method == "POST":
            sent.append(path)
            return {"window": True, "playing": None}
        return reply

    monkeypatch.setattr(sl, "request", request)
    joined = sl.host_playback(p)
    assert joined and joined.version == 4
    media["id"] = "m_" + "b" * 24
    with pytest.raises(sl.LinkError):
        sl.stop_host_media(p, joined)
    assert not sent
    media["id"] = joined.stream
    reply["version"] = 6
    sl.stop_host_media(p, joined)
    assert sent == ["/api/v1/host/stop?if_version=6"]


def test_channel_stop_is_guarded_by_account_channel_version_and_control(monkeypatch):
    from dataclasses import replace

    p = sl.Paired("0" * 32, "Home", "127.0.0.1", 3676, bytes(32), "d_" + "1" * 16,
                  ("record", "control"), False)
    target = sl.Watching("News", source="p1", stream="1", follow="host", version=4)
    sent = []
    monkeypatch.setattr(sl, "stop_on_host", lambda pair, version: sent.append(version))
    for now in (None, replace(target, source="p2"), replace(target, stream="2"), replace(target, version=5)):
        monkeypatch.setattr(sl, "host_channel", lambda pair, now=now: now)
        with pytest.raises(sl.LinkError):
            sl.stop_host_channel(p, target)
    monkeypatch.setattr(sl, "host_channel", lambda pair: target)
    with pytest.raises(sl.LinkError):
        sl.stop_host_channel(replace(p, scopes=("watch",)), target)
    assert not sent
    sl.stop_host_channel(p, target)
    assert sent == [4]


def test_the_host_is_visible_before_a_join_and_counted_only_once(monkeypatch):
    paired = sl.Paired("0" * 32, "Home", "127.0.0.1", 3676, bytes(32), "d_" + "1" * 16,
                       ("record", "control"), False)
    ch = {"source": "p1", "stream": "7", "channel": {"name": "News"}, "shared": True,
          "now": {"title": "Evening\n news"}}
    calls = []

    def request(p, method, path, body=None, **kw):
        calls.append((method, path, body))
        return {"window": True, "playing": ch}

    monkeypatch.setattr(sl, "request", request)
    monkeypatch.setattr(sl, "status", lambda p: sl.Status())
    host, = sl.watching(paired).channels
    assert host.follow == "host" and host.joinable and host.name == "News"
    assert host.programme == "Evening news"
    row = sl.Watching("News", 1, False, ("TV",), "p1", "7")
    monkeypatch.setattr(sl, "status", lambda p: sl.Status(channels=(row,)))
    combined, = sl.watching(paired).channels
    assert combined.follow == "host" and combined.devices == ("TV",)
    ch.update(shared=False)
    assert not sl.host_channel(paired).joinable
    ch.update(private=True)
    assert sl.host_channel(paired) is None
    sl.play_on_host(paired, "p1", "7", [])
    assert calls[-1] == ("POST", "/api/v1/host/play", {"source": "p1", "stream": "7"})


def test_try_another_is_forwarded_to_the_home_recorder_only_by_request(server):
    api, _fake, _root = server
    paired = _paired(api, "record")
    for choice, expected in ((None, False), (True, True), (None, True), (False, False)):
        rid = sl.add_rule(paired, "p1", "title", "Show", "1", new_only=True, try_another=choice)
        stored = SeriesRuleStore(api.store.settings, "p1").get(rid)
        assert stored.get("try_another", False) is expected


def _sent(monkeypatch):
    """Every call that leaves: (host, port, path, whether with a token)."""
    real, sent = sl.call, []

    def call(host, port, pin, method, path, token=None, *a, **k):
        sent.append((host, port, path, token is not None))
        return real(host, port, pin, method, path, token, *a, **k)
    monkeypatch.setattr(sl, "call", call)
    return sent


def test_a_token_the_server_no_longer_takes_is_sent_once_and_never_again(server, monkeypatch):
    """The card asks every second: ten dead tokens shut this address out for
    ten minutes, the pairing made anew with it."""
    api, _fake, _root = server
    p = _paired(api)
    api.revoke(p.device, api.store.get(p.device))
    sent = _sent(monkeypatch)
    for _ in range(12):
        with pytest.raises(sl.LinkError) as e:
            sl.activity(p)
        assert e.value.code == sl.GONE
    assert len(sent) == 1 and sl.dead(p)
    connected = []
    monkeypatch.setattr(sl, "_Conn", lambda *a: connected.append(a))
    with pytest.raises(sl.LinkError) as e:
        sl.open_session_stream(p, "s_" + "1" * 20)
    assert e.value.code == sl.GONE and not connected, "a stream's open neither"
    monkeypatch.undo()
    again = _paired(api)
    assert not sl.dead(again) and sl.status(again).total >= 1


@pytest.mark.parametrize("status", [429, 503])
def test_a_server_that_is_busy_as_it_is_paired_is_said_to_be(monkeypatch, status):
    monkeypatch.setattr(sl, "call", lambda *a, **k: (status, {"error": {"code": "too_many"}}, b""))
    with pytest.raises(sl.LinkError) as e:
        sl.pair("192.168.1.20", "33333-33333", "x", rounds=1000)
    assert e.value.code == sl.BUSY


def _closed_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _looked(paired):
    """One ask no way answers, and the search it began, to its end."""
    with pytest.raises(sl.LinkError) as e:
        sl.status(paired)
    assert e.value.code == sl.UNREACHABLE
    for t in threading.enumerate():
        if t.name == "home-server-moved":
            t.join(10)


def test_a_server_at_a_new_address_is_found_by_its_own_key(server, monkeypatch):
    api, _fake, _root = server
    p = _paired(api)
    old = dataclasses.replace(p, port=_closed_port())
    assert old == p, "at whichever address, the same pairing"
    looked = []
    monkeypatch.setattr(sl, "_answering", lambda sid, everywhere: (
        looked.append((sid, everywhere)), [("127.0.0.1", api.port)])[1])
    sent = _sent(monkeypatch)
    _looked(old)
    assert looked == [(api.sid, True)] and sl.moved(old) == ("127.0.0.1", api.port)
    assert sent[-1] == ("127.0.0.1", api.port, "/api/v1/info", False), "looked at without the token"
    ways = len(sl._routes(old))
    assert sl.status(old).total >= 1 and sent[-1][1] == api.port
    assert ways == 1, "in the old address's place: no way more to wait for"
    assert sl.moved(dataclasses.replace(old, port=api.port)) is None


def test_a_stranger_that_answers_with_our_server_s_id_is_never_trusted(server, monkeypatch):
    """Its id is no secret: another machine may answer with it. Its key is
    not the pinned one, so nothing is sent to it - and it does not hide the
    server's own answer beside it."""
    api, _fake, _root = server
    p = _paired(api)
    old = dataclasses.replace(p, pin=b"\x01" * 32, port=_closed_port())
    monkeypatch.setattr(sl, "_answering", lambda sid, everywhere: [("127.0.0.1", api.port)])
    _looked(old)
    assert sl.moved(old) is None and [r.port for r in sl._routes(old)] == [old.port]
    sent = []
    monkeypatch.setattr(sl, "call", lambda host, port, pin, *a, **k: (
        sent.append((host, pin, a)), (200, {"id": "f" * 32, "name": "x"}, b""))[1])
    assert not sl._try_moved(p, "10.0.0.9", 3676), "another id at that address"
    assert sent == [("10.0.0.9", p.pin, ("GET", "/api/v1/info"))]


def test_the_search_for_it_is_waited_for_by_nobody_and_once_a_minute(server, monkeypatch):
    api, _fake, _root = server
    old = dataclasses.replace(_paired(api), port=_closed_port())
    go, looked = threading.Event(), []
    monkeypatch.setattr(sl, "_answering", lambda sid, everywhere: (
        looked.append((everywhere, threading.current_thread())), go.wait(10), [])[2])
    began = time.monotonic()
    for _ in range(5):
        with pytest.raises(sl.LinkError):
            sl.status(old)
    assert time.monotonic() - began < 3 and not go.is_set()
    go.set()
    _looked(old)
    [(everywhere, thread)] = looked
    assert everywhere and thread is not threading.current_thread()
    with sl._MOVED_LOCK:
        asked, wide = sl._MOVED_ASKED[old.sid]
        sl._MOVED_ASKED[old.sid] = (asked - sl.MOVED_EVERY_S - 1, wide)
    _looked(old)
    assert [e for e, _t in looked] == [True, False], "the other networks more seldom"


def test_no_search_while_the_server_answers_or_takes_the_connection(server, monkeypatch):
    api, _fake, _root = server
    p = _paired(api)
    began = []
    monkeypatch.setattr(sl, "_seek_moved", began.append)
    sl.status(p)

    def silent(*_a, **_k):
        raise sl.LinkError(sl.UNREACHABLE, detail=sl.SILENT)
    monkeypatch.setattr(sl, "call", silent)
    with pytest.raises(sl.LinkError):
        sl.status(p)
    assert began == []


def test_no_room_for_a_device_more_leaves_the_code_good(server, monkeypatch):
    api, _fake, _root = server
    monkeypatch.setattr(sd, "MAX_DEVICES", len(api.store.devices()) + 1)
    first = _paired(api)
    offer = api.new_pairing(("watch",), False, by="a test")
    with pytest.raises(sl.LinkError) as e:
        sl.pair(f"127.0.0.1:{api.port}", offer.code, "x", rounds=1000)
    assert e.value.code == sl.DEVICES_FULL
    assert api.pairing.live() is offer and offer.wrong == 0
    sl.revoke_self(first)
    assert sl.pair(f"127.0.0.1:{api.port}", offer.code, "x", rounds=1000).scopes == ("watch",)


def _closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _no_answer(monkeypatch, *ports):
    """Connections to *ports* get no answer in time (as a timeout does)."""
    real = sl._connect

    def connect(host, port, *a, **k):
        if port in ports:
            raise sl.LinkError(sl.UNREACHABLE)
        return real(host, port, *a, **k)
    monkeypatch.setattr(sl, "_connect", connect)


def test_an_address_that_refuses_is_not_the_server_s_program_ended(server, monkeypatch):
    """Away from home the pairing's own address may be another device's,
    which refuses; the server answers elsewhere. One late answer there is
    not "its program is not running": it may hold the channel still."""
    api, _fake, _root = server
    monkeypatch.setattr(sl, "_seek_moved", lambda p: None)
    sl._forget_ways()
    p = _paired(api)
    elsewhere = dataclasses.replace(
        p, port=_closed_port(), away=sl.Away("0" * 16 + ".dopeiptv.invalid",
                                             ((sl.HOME, "127.0.0.1", api.port),)))
    assert sl.status(elsewhere).total >= 1          # answered at its other address
    _no_answer(monkeypatch, api.port)
    with pytest.raises(sl.LinkError) as e:
        sl.status(elsewhere)
    assert e.value.code == sl.UNREACHABLE and not e.value.gone


def test_the_address_it_answered_at_refusing_is_its_program_ended(server, monkeypatch):
    """... while a server whose own address refuses is gone at once, however
    many other addresses it has that only do not answer."""
    api, _fake, _root = server
    monkeypatch.setattr(sl, "_seek_moved", lambda p: None)
    sl._forget_ways()
    other = _closed_port()
    p = dataclasses.replace(_paired(api), away=sl.Away(
        "0" * 16 + ".dopeiptv.invalid", ((sl.HOME, "127.0.0.1", other),)))
    assert sl.status(p).total >= 1                  # answered at the pairing's own address
    ended = dataclasses.replace(p, port=_closed_port())
    with sl._LAST_LOCK:
        sl._LAST[p.sid] = sl._Route(ended.host, ended.port)     # it listened there
    _no_answer(monkeypatch, other)
    with pytest.raises(sl.LinkError) as e:
        sl.status(ended)
    assert e.value.code == sl.UNREACHABLE and e.value.gone
    # Not asked yet this run: the pairing's own address refusing says so too.
    sl._forget_ways()
    with pytest.raises(sl.LinkError) as e:
        sl.status(ended)
    assert e.value.gone
    sl._forget_ways()
