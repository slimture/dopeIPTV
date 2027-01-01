"""Many devices asking the home server at once (services/home_server.lineup,
services/server_lineup.Logos): the lineup and the logos' ids are made once,
by one asker, whatever number of them waits - on a long list each made its
own, threw the others' away and made it again, until no channel started -,
and a stream whose channel was let go while it waited for its first bytes
ends at once (core/restream)."""
from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from dopeiptv.core import log as app_log
from dopeiptv.services import home_server as hs
from dopeiptv.services import server_lineup as sl
from tests.test_server_mode import provider  # noqa: F401 - the fixture
from tests.test_server_sessions import _start


def _all_at_once(n, fn):
    go, out = threading.Barrier(n), []

    def run():
        go.wait()
        out.append(fn())
    ts = [threading.Thread(target=run) for _ in range(n)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(20)
    assert len(out) == n
    return out


def _slow_lineup(home, monkeypatch, secs=0.2):
    made = []
    real = home._selected

    def selected(pl, *a, **k):
        made.append(1)
        time.sleep(secs)
        return iter(list(real(pl, *a, **k)))
    monkeypatch.setattr(home, "_selected", selected)
    return made


def test_one_lineup_is_made_for_everybody_who_asks_at_once(tmp_path, provider, monkeypatch):  # noqa: F811
    home, api, _host, pool = _start(tmp_path, provider)
    try:
        made = _slow_lineup(home, monkeypatch)
        home.refresh()
        got = _all_at_once(8, home.lineup)
        assert len(made) == 1 and all(g is got[0] for g in got)
        # It ran out: one makes the next, the others go on with the one before.
        with home._lineup_lock:
            home._lineup = (time.monotonic() - hs.LINEUP_TTL - 1, got[0])
        again = _all_at_once(8, home.lineup)
        assert len(made) == 2 and sum(g is got[0] for g in again) == 7
    finally:
        api.stop()
        home.stop()
        pool.close_all(wait=2.0)


def test_a_lineup_begun_before_a_change_is_not_kept(tmp_path, provider, monkeypatch):  # noqa: F811
    home, api, _host, pool = _start(tmp_path, provider)
    try:
        made = _slow_lineup(home, monkeypatch, 0.4)
        home.refresh()
        t = threading.Thread(target=home.lineup)
        t.start()
        time.sleep(0.1)
        home.refresh()                      # a category hidden meanwhile
        t.join(10)
        assert home.lineup_held() is None
        home.lineup()
        assert len(made) == 2 and home.lineup_held()
    finally:
        api.stop()
        home.stop()
        pool.close_all(wait=2.0)


class _Home:
    """A home whose lineup is another list each time it ran out."""

    def __init__(self, n=60):
        self.n, self.now = n, self.fresh(n)

    @staticmethod
    def fresh(n):
        return [SimpleNamespace(source="p1", stream=str(i), logo=f"http://logos.example/{i}.png")
                for i in range(n)]

    def lineup(self):
        return self.now

    def lineup_held(self):
        return self.now


def _logos(home, tmp_path):
    return sl.Logos(SimpleNamespace(home=home), b"k" * 32, str(tmp_path / "logos"))


def test_askers_with_an_older_lineup_never_throw_the_newer_map_away(tmp_path, monkeypatch):
    home = _Home()
    logos = _logos(home, tmp_path)
    built = []
    real = logos._build

    def build(lineup, whole):
        built.append(lineup)
        time.sleep(0.05)
        return real(lineup, whole)
    monkeypatch.setattr(logos, "_build", build)
    old, new = home.fresh(home.n), home.now
    turn = iter([old, new] * 40)
    lock = threading.Lock()

    def lineup():
        with lock:
            return next(turn)
    monkeypatch.setattr(home, "lineup", lineup)
    for by_id, by_ch in _all_at_once(16, logos._map):
        assert len(by_id) == len(by_ch) == home.n
    assert built == [new], "made once, for the lineup the server has"


def test_a_new_lineup_of_the_same_channels_reads_no_logo_again(tmp_path, monkeypatch):
    home = _Home()
    logos = _logos(home, tmp_path)
    read = []
    real = sl.holds_login
    monkeypatch.setattr(sl, "holds_login", lambda u: (read.append(u), real(u))[1])
    first = logos._map()[1]
    assert len(read) == home.n
    home.now = home.fresh(home.n + 1)
    assert len(logos._map()[1]) == home.n + 1 and len(read) == home.n + 1
    assert first.items() <= logos._map()[1].items()
    # A login learnt since: each logo is looked at again, and one that
    # holds it is named no more.
    app_log.register_secrets("logos-example-7")
    home.now = [*home.fresh(3), SimpleNamespace(source="p1", stream="x",
                                                logo="http://logos.example/logos-example-7/a.png")]
    assert set(logos._map()[1]) == {("p1", "0"), ("p1", "1"), ("p1", "2")}


def test_a_read_whose_channel_was_let_go_ends_at_once(tmp_path, provider, monkeypatch):  # noqa: F811
    home, api, _host, pool = _start(tmp_path, provider)
    try:
        r = home.restream
        v = r.watch("p1", "1", f"http://127.0.0.1:{provider.server_address[1]}/live/1.ts",
                    "a phone", "One", kept=True, device_id="d1")
        assert r.first_data(v, 5.0)
        r.leave(v, at_once=True)            # it changed channel again
        assert v.channel.closed and not v.channel.session.store.closed, "its history is kept"
        began = time.monotonic()
        assert list(r.stream(v)) == []
        assert time.monotonic() - began < 2.0
    finally:
        api.stop()
        home.stop()
        pool.close_all(wait=2.0)


def test_a_logo_server_that_does_not_answer_holds_few_requests(tmp_path, monkeypatch):
    home = _Home(sl.WAITING_MAX + 8)
    logos = _logos(home, tmp_path)
    let = threading.Event()
    monkeypatch.setattr(sl.Logos, "fetch", staticmethod(lambda _pl, _url: let.wait(20) and None))
    monkeypatch.setattr(home, "source", lambda _pid: {"id": "p1"}, raising=False)
    out = []

    def ask(ch):
        try:
            out.append(logos.png(ch, logos.id_of(ch)))
        except sl.LogoBusy:
            out.append("busy")
    ts = [threading.Thread(target=ask, args=(ch,)) for ch in home.now]
    for t in ts:
        t.start()
    until = time.monotonic() + 5
    while len(out) < 8 and time.monotonic() < until:
        time.sleep(0.02)
    assert out == ["busy"] * 8, "told to come back at once, their connections free"
    let.set()
    for t in ts:
        t.join(20)
    assert out.count(None) == sl.WAITING_MAX and out.count("busy") == 8


def test_a_burst_of_connections_is_taken():
    from dopeiptv.core.exclusive_bind import ACCEPT_QUEUE
    from dopeiptv.services import server_api
    assert ACCEPT_QUEUE >= 64
    for server in (server_api._Listener, server_api._Listener6, hs._Server):
        assert server.request_queue_size == ACCEPT_QUEUE


def test_a_logo_not_here_yet_is_answered_soon_and_there_the_next_time(tmp_path, monkeypatch):
    """A phone asks for six logos over some six connections: none is held
    until the logo's own server answers."""
    home = _Home(1)
    logos = _logos(home, tmp_path)
    let = threading.Event()
    monkeypatch.setattr(sl.Logos, "fetch", staticmethod(lambda _pl, _url: let.wait(20) and b"raw"))
    monkeypatch.setattr(sl.Logos, "convert", staticmethod(lambda raw: sl.MAGIC["PNG"] + raw))
    monkeypatch.setattr(home, "source", lambda _pid: {"id": "p1"}, raising=False)
    ch = home.now[0]
    began = time.monotonic()
    with pytest.raises(sl.LogoBusy):
        logos.png(ch, logos.id_of(ch))
    assert time.monotonic() - began < 2.5
    let.set()
    assert logos.png(ch, logos.id_of(ch)) == sl.MAGIC["PNG"] + b"raw"


def test_a_picture_that_failed_in_passing_is_asked_for_again(tmp_path, monkeypatch):
    """The provider busy for a moment as a phone opened its films: every
    poster stayed away for an hour."""
    class Busy(BaseHTTPRequestHandler):
        answers: list = []

        def log_message(self, *a):
            pass

        def do_GET(self):  # noqa: N802
            status = self.answers.pop(0)
            self.send_response(status)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", "3")
            self.end_headers()
            self.wfile.write(b"raw")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Busy)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        home = _Home(3)
        for i, ch in enumerate(home.now):
            ch.logo = f"{base}/{i}.png"
        logos = _logos(home, tmp_path)
        monkeypatch.setattr(sl.Logos, "convert", staticmethod(lambda raw: sl.MAGIC["PNG"] + raw))
        monkeypatch.setattr(home, "source", lambda _pid: {
            "id": "p1", "kind": "tvheadend", "server": base}, raising=False)
        first, second, third = home.now

        def ask(ch):
            return logos.png(ch, logos.id_of(ch))
        Busy.answers = [503, 200]
        with pytest.raises(sl.LogoBusy):
            ask(first)
        with pytest.raises(sl.LogoBusy):
            ask(first)
        assert Busy.answers == [200], "its host is left alone for a moment"
        monkeypatch.setattr(sl, "PASSING_REST_S", 0.0)
        assert ask(first) == sl.MAGIC["PNG"] + b"raw"
        # One that keeps failing could not be had, and one that is not there never.
        Busy.answers = [500] * sl.PASSING_TRIES + [404, 200]
        for _ in range(sl.PASSING_TRIES - 1):
            with pytest.raises(sl.LogoBusy):
                ask(second)
        assert ask(second) is None and ask(second) is None
        missed = logos._missed[logos.id_of(second)]
        assert time.monotonic() - missed >= sl.MISS_S - sl.DOWN_S, "its host may be back soon"
        assert ask(third) is None and ask(third) is None
        assert Busy.answers == [200]
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_a_host_that_does_not_answer_is_left_alone(tmp_path, monkeypatch):
    home = _Home(12)
    logos = _logos(home, tmp_path)
    asked = []

    def slow(_pl, url):
        asked.append(url)
        time.sleep(0.05)
    monkeypatch.setattr(sl, "HOST_SLOW_S", 0.04)
    monkeypatch.setattr(sl, "FETCHING_MAX", 1)
    monkeypatch.setattr(sl.Logos, "fetch", staticmethod(slow))
    monkeypatch.setattr(home, "source", lambda _pid: {"id": "p1"}, raising=False)
    for ch in home.now:
        try:
            assert logos.png(ch, logos.id_of(ch)) is None
        except sl.LogoBusy:
            pass
    assert len(asked) == sl.HOST_FAILS


def test_lists_and_guides_never_use_up_a_channel_change():
    from dopeiptv.services import server_api as sa
    for route in ("sessions", "sessions/ab/stream.ts", "library/play/ab/key/file.mkv"):
        assert sa.watches(route)
    for route in ("channels", "guide/now", "library", "sessionsx", "logos/ab", ""):
        assert not sa.watches(route)
    # An app opening: some three hundred pages as fast as they are answered.
    assert sa.HOME_BURST >= 300 and sa.DEVICE_BURST >= 300
    assert sa.HOME_TOTAL_BURST >= 4 * sa.HOME_BURST
