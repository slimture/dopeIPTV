"""A window film read by paired viewers, including real TLS and loopback relays."""
from __future__ import annotations

import http.client
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from urllib.parse import urlsplit

from dopeiptv.core import server_link as sl, server_relay
from dopeiptv.services import server_movie
from tests import test_server_vod as vod
from tests.test_server_link import _paired

served = vod.served


def test_upstream_rejection_is_identified_without_logging_proxy_credentials(monkeypatch):
    movie = server_movie.Movie({}, "http://invalid.invalid/secret", "mkv")
    statuses, logs = [], []
    try:
        response = SimpleNamespace(status_code=407, headers={"Proxy-Authenticate": "secret"},
                                   close=lambda: None)
        monkeypatch.setattr(movie, "_open", lambda want: response)
        monkeypatch.setattr(server_movie.log, "info", lambda text, *a: logs.append(text % a))
        movie.play(SimpleNamespace(_plain=statuses.append), "GET", "")
        assert statuses == [502]
        assert logs == ["server: movie upstream HTTP 407 (proxy authentication requested)"]
    finally:
        movie.close()


def _read(url, start, end="", *, origin=None):
    target = urlsplit(url)
    c = http.client.HTTPConnection(target.hostname, target.port, timeout=5)
    try:
        headers = {"Range": f"bytes={start}-{end}"}
        if origin:
            headers["Origin"] = origin
        c.request("GET", target.path, headers=headers)
        r = c.getresponse()
        return r.status, r.read()
    finally:
        c.close()


def test_host_film_and_episode_only_for_visible_titles(served):
    _home, api, host, client, files, _ = served
    paired = _paired(api, "watch")
    kids, _ = vod._pair(api, "watch", kids=True)
    state = {"kind": "film", "source": "p1", "stream": "1", "private": False,
             "url": "http://secret.invalid", "position": 60}
    host.host_now = lambda: {"window": True, "playing": state}
    before = vod._get(api, paired.token, "/api/v1/host")[2]
    assert before["playing"] is None
    assert before["media"] == {"kind": "film", "name": "Dune (2021)", "paused": False,
                               "position": 60}
    assert "media" not in vod._get(api, kids, "/api/v1/host")[2]
    state["position"] = 70
    assert vod._get(api, paired.token, "/api/v1/host")[2]["version"] == before["version"]
    st = sl.activity(paired)
    assert not st.window_idle and not st.channels[0].joinable
    assert sl.host_channel(paired) is None
    for changes in ({"private": True}, {"stream": "4"}, {"stream": "5"}, {"source": "unknown"}):
        old = state.copy()
        state.update(changes)
        assert not sl.activity(paired).channels
        state.update(old)
    state.update(kind="episode", series="10", stream="100")
    row, = sl.watching(paired).channels
    assert row.media == "episode" and row.name == "Show" and "Pilot" in row.programme
    assert not files.opened


def test_two_viewers_seek_without_any_provider_read(served, monkeypatch):
    _home, api, host, client, files, _ = served
    body = b"\x00\x00\x00\x18ftyp" + vod.BODY[8:]
    monkeypatch.setattr(vod, "BODY", body)
    movie = server_movie.Movie({}, client.vod_url(1, "mp4"), "mp4")
    host.win = SimpleNamespace(_server_movie=movie)
    state = {"kind": "film", "source": "p1", "stream": "1", "private": False,
             "buffer": movie.ident, "position": 42.5}
    host.host_now = lambda: {"window": True, "playing": state}
    first = _paired(api, "watch")
    second = _paired(api, "watch", "Second")
    relay = server_relay.Relay(first)
    other = server_relay.Relay(second)
    try:
        assert _read(movie.address, 0, origin="https://other.invalid")[0] == 403
        assert _read(movie.address.replace(movie.relay.key, "x" * 32), 0)[0] == 404
        assert not files.opened
        assert _read(movie.address, 0) == (206, body)
        assert len(files.opened) == 1
        row, = sl.activity(first).channels
        assert row.stream == movie.ident and row.position == 42.5 and row.fmt == "mp4"
        assert row.joinable and row.media == "film"
        assert row.seek == 0
        state.update(seek=2, position=91.0)
        jumped, = sl.activity(second).channels
        assert jumped.seek == 2 and jumped.position == 91 and jumped.stream == row.stream
        for invalid in (False, -1, 2**32, "1"):
            state["seek"] = invalid
            assert sl.activity(first).channels[0].seek == 0
        assert (row.media_source, row.media_id, row.series_id) == ("p1", "1", "")
        a, b = relay.url(row.stream, row.fmt), other.url(row.stream, row.fmt)
        with ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(_read, url, i, i+4000) for url, i in
                    ((a, 300000), (b, 100000), (a, 60000), (b, 500000))]
            assert [j.result() for j in jobs] == [(206, body[i:i+4001]) for i in
                                                   (300000, 100000, 60000, 500000)]
        assert _read(a, len(body))[0] == 416
        path = "/api/v1/host/media/" + movie.ident
        kids, _ = vod._pair(api, "watch", kids=True)
        assert vod._read(api, path, kids)[0] == 404
        assert vod._read(api, path, first.token, method="HEAD")[0] == 200
        assert vod._read(api, path)[0] == 401
        state["private"] = True
        assert _read(b, 0)[0] == 404
        state["private"] = False
        state["buffer"] = "m_" + "f" * 24
        assert _read(a, 0)[0] == 404
        assert files.most == 1 and len(files.opened) == 1
    finally:
        movie.close()
        relay.close(wait=False)
        other.close(wait=False)
    assert not movie.read(0) and not movie.size


def test_the_head_s_end_is_no_growing_edge_once_the_window_reads_elsewhere():
    """An episode opened at its resume point: the player read the head, the
    index at the file's end, then its place. A phone reading on from the head
    was held 25 s for bytes that never came there - the picture took "very
    long"."""
    movie = server_movie.Movie({}, "https://invalid.invalid/secret", "mkv")
    try:
        with movie._ready:
            movie._keep(0, b"\x1aE\xdf\xa3", 1000000)
        with ThreadPoolExecutor(1) as pool:
            began = time.monotonic()
            held = pool.submit(movie.read, 4, 25)       # where the window reads: waited for
            time.sleep(0.2)
            assert not held.done()
            with movie._ready:
                movie._keep(600000, b"x" * 1000, 1000000)
            assert held.result(3) == b""
        assert time.monotonic() - began < 3
        began = time.monotonic()
        assert movie.read(4, 25) == b"" and time.monotonic() - began < 1
        with ThreadPoolExecutor(1) as pool:
            more = pool.submit(movie.read, 601000, 5)
            time.sleep(0.1)
            with movie._ready:
                movie._keep(601000, b"y" * 10, 1000000)
            assert more.result(3) == b"y" * 10
    finally:
        movie.close()


def test_a_paused_window_holds_a_device_and_never_ends_its_film(monkeypatch):
    """The window's read-ahead full, or paused: a phone level with it was
    let go after 25 s and took the cut for the end of the film."""
    monkeypatch.setattr(server_movie, "GONE_S", 1.5)
    movie = server_movie.Movie({}, "https://invalid.invalid/secret", "mkv")
    ours, theirs = socket.socketpair()
    h = SimpleNamespace(connection=ours)
    ok = [True]

    def wait():
        return server_movie._next(h, movie, 4, lambda: ok[0])
    try:
        with movie._ready:
            movie._response = SimpleNamespace(close=lambda: None)
            movie._keep(0, b"\x1aE\xdf\xa3", 1000000)
        with ThreadPoolExecutor(1) as pool:
            held = pool.submit(wait)
            time.sleep(2.5)                         # past GONE_S: its read is still open
            assert not held.done()
            with movie._ready:
                movie._keep(4, b"more", 1000000)
            assert held.result(3) == b"more"
            with movie._ready:
                movie._index.pop(4)
                movie._edge = 4
            ok[0] = False                           # revoked while it is held
            assert pool.submit(wait).result(3) == b""
            ok[0] = True
            movie._response = None                  # dropped, and never opened again
            assert pool.submit(wait).result(5) == b""
            movie._response = SimpleNamespace(close=lambda: None)
            theirs.close()                          # the phone went
            assert pool.submit(wait).result(3) == b""
    finally:
        movie._response = None
        movie.close()
        ours.close()
        theirs.close()


def test_a_title_is_told_once_a_device_can_read_where_it_plays(monkeypatch):
    movie = server_movie.Movie({}, "https://invalid.invalid/secret", "mkv")
    try:
        assert not movie.settled(True)                  # nothing read yet
        with movie._ready:
            movie._keep(0, b"\x1aE\xdf\xa3", 1000000)
        assert not movie.settled(False) and movie.settled(True)
        # Paused as it opened, no picture ever counted: told all the same.
        monkeypatch.setattr(server_movie, "SETTLE_S", 0.0)
        assert movie.settled(False)
    finally:
        movie.close()
    assert not movie.settled(True)


def test_no_gap_or_eviction_can_initiate_an_upstream_seek(monkeypatch):
    monkeypatch.setattr(server_movie, "BLOCKS", 4)
    monkeypatch.setattr(server_movie, "INDEX", server_movie.CHUNK)
    movie = server_movie.Movie({}, "https://invalid.invalid/secret", "mkv")
    try:
        with movie._ready:
            movie._keep(0, b"\x1aE\xdf\xa3", 1000000)
            for i in range(1, 9):
                movie._keep(i * 100000, bytes([i]) * 1000, 1000000)
        assert movie.read(0) == b"\x1aE\xdf\xa3"
        assert not movie.read(100000) and not movie.read(702000)
        assert movie.read(700950) == bytes([7]) * 50
        assert movie.read(800000) == bytes([8]) * 1000
    finally:
        movie.close()
