"""A cast's archive and rewind buffer in pieces, read here into ONE converter
run (providers/cast_feed.py): the TV is handed one growing playlist, a
piece's end is not the stream's end, one connection at a time, and the
buffer's loopback address stays on this computer. The player is a stand-in;
the same with the real one and generated streams is prov/cast.py."""
from __future__ import annotations

import http.server
import threading
import time
import urllib.request

import pytest

from dopeiptv.core import net_bridge
from dopeiptv.providers import airplay_bridge as ab
from dopeiptv.providers import cast_bridge as cb
from dopeiptv.providers import cast_feed, cast_player
from tests.stand_in_player import hls, pieces, stand_in

player = pytest.fixture(stand_in)


@pytest.fixture
def panel():
    """A provider: what it was asked for, and how many at once at the most."""
    class Panel(http.server.ThreadingHTTPServer):
        daemon_threads = True
        now = most = 0
        hold = 0.0

        def handle_error(self, *_):
            pass

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            p = self.server
            p.asked.append((self.path, dict(self.headers)))
            p.now += 1
            p.most = max(p.most, p.now)
            try:
                if self.path.startswith("/moved"):
                    self.send_response(302)
                    self.send_header("Location", "/there.ts")
                    self.end_headers()
                    return
                body = p.answers.get(len(p.asked), b"PIECE " + self.path.encode())
                self.send_response(200 if body else 403)
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
                threading.Event().wait(p.hold)
            except OSError:
                pass
            finally:
                p.now -= 1

    server = Panel(("127.0.0.1", 0), Handler)
    server.asked, server.answers = [], {}
    threading.Thread(target=server.serve_forever, daemon=True).start()
    server.base = f"http://127.0.0.1:{server.server_address[1]}"
    yield server
    server.shutdown()
    server.server_close()


def _archive(panel, n: int = 2, start: float = 1000.0, **more):
    """n stretches of the archive, then no more."""
    asked: list[float] = []

    def url_at(moment):
        asked.append(moment)
        if len(asked) > n:
            raise EOFError("the end of the test")
        return f"{panel.base}/timeshift/u/pw/60/{len(asked)}/1.ts", 0.0, moment
    return cast_feed.Feed(url_at, start, kind="archive", clock=lambda: 10**7, **more), asked


def _wait(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def _get(url):
    with urllib.request.urlopen(url, timeout=10) as r:
        return r.read()


# -- one piece ------------------------------------------------------------------------

def _packet(pid: int, clock: float | None = None, mark: int = 0) -> bytes:
    if clock is None:
        return bytes([0x47, pid >> 8, pid & 255, 0x10, mark]).ljust(188, b"\xff")
    ticks = int(clock * 90000) % (1 << 33)
    return (bytes([0x47, pid >> 8, pid & 255, 0x30, 7, 0x10]) + (ticks << 7).to_bytes(5, "big") + b"\0"
            + bytes([mark])).ljust(188, b"\xff")


def test_a_piece_starts_at_its_second_by_the_streams_own_clock():
    """A panel gives an archive from the whole minute and cannot be sought
    in: what comes before the second asked for is dropped, over a clock that
    turns round or jumps too, whatever the reads are cut at."""
    turn = (1 << 33) / 90000
    for first, jump in ((100.0, 0.0), (turn - 5.0, 0.0), (100.0, 5000.0)):
        stream = b"".join(_packet(256, first + i * 0.5 + (jump if i >= 10 else 0), i) + _packet(300, None, i)
                          for i in range(60))
        for size in (188, 1000, 65536):
            skip, out = cast_feed.Skip(12.0), b""
            for at in range(0, len(stream), size):
                out += skip(stream[at:at + size])
            # The jump itself is no time passed: one step later there, and
            # a step rounded down to whole ticks may take one more.
            dropped = (len(stream) - len(out)) // 376
            assert (len(stream) - len(out)) % 376 == 0 and 0 <= dropped - (25 if jump else 24) <= 1, (first, size)
            assert out[0] == 0x47
    assert cast_feed.Skip(0.0)(b"anything") == b"anything"
    # Something else than a transport stream goes on as it is.
    other = b"\0" * 100_000
    assert cast_feed.Skip(12.0)(other) == other


def test_a_piece_is_read_once_and_let_go_at_once(panel):
    """The panel closing is the END of the stretch: never asked again. The
    address, a redirect of it too, goes through the app's bridge."""
    way = net_bridge.hand_over(None, panel.base + "/moved/1.ts")
    body = cast_feed.Body(way, "VLC/3")
    assert b"".join(iter(lambda: body.read(7), b"")) == b"PIECE /there.ts"
    assert [p for p, _h in panel.asked] == ["/moved/1.ts", "/there.ts"]
    assert panel.asked[1][1]["User-Agent"] == "VLC/3"
    assert not [h for _p, heads in panel.asked for h in heads if h.lower().startswith("proxy")]
    body.close()
    panel.hold, panel.answers = 30.0, {4: b"\x47" * 500_000}
    body = cast_feed.Body(way, "VLC/3")
    left = 500_000
    while left:
        left -= len(body.read(left))
    threading.Timer(0.2, body.let_go).start()
    began = time.monotonic()
    assert body.read(100) == b"" and time.monotonic() - began < 2
    body.close()
    way.close()
    panel.answers = dict.fromkeys(range(9), b"")
    way = net_bridge.hand_over(None, panel.base + "/x.ts")
    with pytest.raises(OSError, match="403"):
        cast_feed.Body(way)
    way.close()


def test_the_pieces_wait_for_the_converter_and_it_for_them(monkeypatch):
    monkeypatch.setattr(cast_feed, "PIPE_BYTES", 10)
    pipe, stop, wrote = cast_feed.Pipe(), threading.Event(), []
    t = threading.Thread(target=lambda: [wrote.append(pipe.write(b"12345", stop)) for _ in range(4)], daemon=True)
    t.start()
    t.join(0.3)
    assert wrote == [True, True]
    assert pipe.read(3) == b"123" and pipe.read(9) == b"45"
    assert pipe.read(9) == b"12345" and pipe.read(9) == b"12345"
    t.join(2)
    pipe.end()
    assert pipe.read(9) == b"12345" and pipe.read(9) == b"" and wrote == [True] * 4
    pipe.let_go()
    assert pipe.write(b"x", stop) is False


def test_a_playlist_of_pieces_is_played_from_its_first():
    body = b"#EXTM3U\n#EXT-X-VERSION:7\n#EXTINF:6.0,\ns0.m4s\n"
    out = cast_player.start_at_beginning(body)
    assert out.startswith(b"#EXTM3U\n#EXT-X-START:TIME-OFFSET=0,PRECISE=YES\n") and out.endswith(b"s0.m4s\n")
    assert cast_player.start_at_beginning(out) == out
    assert cast_player.written(body + b"#EXTINF:5.5,\ns1.m4s\n") == 11.5


# -- all of them ------------------------------------------------------------------------

@pytest.mark.parametrize("airplay", [False, True])
def test_the_pieces_go_on_one_playlist_without_a_restart(player, panel, airplay, caplog):
    """The end of a stretch is not the end of the title: the next goes into
    the same converter, on the same playlist, and the provider has one
    connection at a time."""
    player.make = [pieces()]
    feed, asked = _archive(panel, 3)
    b = ab.AirPlayBridge() if airplay else cb.CastBridge()
    try:
        with caplog.at_level("INFO"):
            if airplay:
                url = b.start(ab.Plan(False, feed.first_url, live=True), feed=feed)
                assert b.wait_ready(10)
            else:
                url = b.start(feed.first_url, feed=feed)
                assert not panel.asked, "nothing is read before the TV asks"
            assert b"main.m3u8" in _get(url)
        assert _wait(lambda: feed.pieces == 3 and not feed.running() and b.written() == 90.0)
        body = _get(url.replace("master", "main"))
        assert body.count(b".m4s") == 3 and b"#EXT-X-START" in body and b"#EXT-X-ENDLIST" in body
        made = [r for r in player.runs if r.options["record-format"] == "hls"]
        assert len(made) == 1 and made[0].options["record-window"] == 0
        assert asked == [1000.0, 1030.0, 1060.0, 1090.0] and panel.most == 1
        assert "u/pw" not in caplog.text
    finally:
        b.stop()
    assert feed.closed and not player.going


def test_a_bridge_closes_a_feed_another_stream_replaced(player, panel):
    player.make = [pieces()]
    gone = []
    feed, _asked = _archive(panel, 1, on_close=lambda: gone.append(1))
    b = ab.AirPlayBridge()
    try:
        b.start(ab.Plan(False, feed.first_url, live=True), feed=feed)
        # The same one again (a second try) goes on; another ends it.
        b.start(ab.Plan(False, feed.first_url, live=True), feed=feed)
        assert not feed.closed
        player.make = [hls()]
        b.start(ab.Plan(False, panel.base + "/film.mkv"))
        assert feed.closed and gone == [1]
    finally:
        b.stop()


def test_a_piece_that_gives_nothing_is_asked_again(player, panel, monkeypatch):
    """The panel refusing one stretch (still counting the last connection)
    is a retry from the same moment, not the end of the cast."""
    monkeypatch.setattr(cast_feed, "RETRIES", 2)
    player.make = [pieces()]
    panel.answers = {1: b""}
    feed, asked = _archive(panel, 3)
    pipe = feed.attach()
    got = b"".join(iter(lambda: pipe.read(9999), b""))
    assert feed.pieces == 2 and len(panel.asked) == 3 and got.count(b"PIECE") == 2
    assert asked[:3] == [1000.0, 1000.0, 1030.0]    # the same moment again
    feed.close()


def test_a_feed_lets_go_at_once(player, panel):
    player.make = [pieces()]
    panel.hold = 30.0
    feed, _asked = _archive(panel, 3)
    feed.attach()
    assert _wait(lambda: panel.now == 1)
    began = time.monotonic()
    feed.close()
    assert time.monotonic() - began < 1.5 and not feed.running() and not player.going


def test_the_sources_own_headers_go_with_the_providers_pieces(monkeypatch):
    handed = []
    monkeypatch.setattr(net_bridge, "hand_over", lambda source, url, headers=None: handed.append((url, headers)))
    cast_feed._hand_over("http://p/1.ts", {"X-Key": "secret"})
    cast_feed._hand_over("http://127.0.0.1:9/t/1.ts", {"X-Key": "secret"})
    assert handed == [("http://p/1.ts", {"X-Key": "secret"}), ("http://127.0.0.1:9/t/1.ts", None)]


def test_closing_a_feed_lets_the_rewind_buffer_go_once():
    gone = []
    feed = cast_feed.Feed(lambda m: ("http://127.0.0.1:9/t/s/1.ts", 0.0, m - 5),
                          100.0, lag=0.0, kind="rewind buffer",
                          on_close=lambda: gone.append(1))
    assert feed.first_wall == 95.0 and cast_feed.is_loopback(feed.first_url)
    feed.close()
    feed.close()
    assert gone == [1]
    with pytest.raises(RuntimeError):
        feed.attach()
