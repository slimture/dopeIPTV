"""What a cast's converter may take: how far it runs ahead of the TV, a
private cast's room in memory, the spools it leaves - and one start at a time
(providers/cast_bridge.py, cast_player.Folder, airplay_bridge.py)."""
import re
import threading
import time
import types
import urllib.request
from pathlib import Path

import pytest

from dopeiptv.core import privacy, recording
from dopeiptv.providers import airplay_bridge as ab
from dopeiptv.providers import cast_bridge as cb
from dopeiptv.providers import cast_player, casting
from dopeiptv.providers.cast_bridge import CastBridge, _Spool, folder_bytes
from tests.stand_in_player import MOOV, hls, mp4, stand_in
from tests.test_cast_beside import INIT, MASTER, SWE, _samples, _segment

player = pytest.fixture(stand_in)
MB = 1 << 20

TWO = ('#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="snd",NAME="Svenska",LANGUAGE="swe",DEFAULT=YES,URI="audio1.m3u8"\n'
       '#EXT-X-STREAM-INF:BANDWIDTH=1,CODECS="avc1.4d401e,mp4a.40.2",AUDIO="snd"\nmain.m3u8\n')


@pytest.fixture
def private(monkeypatch, tmp_path):
    """Everything plays privately, in *tmp_path*, with the room given."""
    def use(room):
        monkeypatch.setattr(privacy, "playing_private", lambda: True)
        for module in (cb, ab):
            monkeypatch.setattr(module, "private_cast_dir", lambda: str(tmp_path))
            monkeypatch.setattr(module, "private_cap", lambda _folder, _cap: room)
            monkeypatch.setattr(module, "WATCH_EVERY", 0.02)
        return tmp_path
    return use


def _until(cond, seconds=10.0):
    end = time.monotonic() + seconds
    while not cond() and time.monotonic() < end:
        time.sleep(0.01)
    return cond()


def _film(count, size, sound=0):
    """A film of *count* segments of *size* bytes, its sound of *sound*."""
    names = ["main"] + (["audio1"] if sound else [])

    def make(run):
        for name in names:
            run.give(f"{name}-init.mp4", MOOV)
        for n in range(count):
            for name in names:
                run.give(f"{name}-{n:05d}.m4s", b"m" * (size if name == "main" else sound))
                run.give(f"{name}.m3u8", ("#EXTM3U\n#EXT-X-TARGETDURATION:6\n" + "".join(
                    f"#EXTINF:6.0,\n{name}-{i:05d}.m4s\n" for i in range(n + 1))
                    + ("#EXT-X-ENDLIST\n" if n + 1 == count else "")).encode())
            if n == 0:
                run.give("master.m3u8", (TWO if sound else "#EXTM3U\n#EXT-X-STREAM-INF:CODECS=\"avc1,mp4a.40.2\"\nmain.m3u8\n").encode())
    return make


def _get(url):
    with urllib.request.urlopen(url, timeout=20) as r:
        return r.read()


def _watch_film(url, names, seconds=30.0):
    """A TV: every segment of the playlists, in their order. How many. Only
    what each of its playlists lists is asked for: the picture's segment is
    there a moment before the sound beside it."""
    base, seen, end = url.rsplit("/", 1)[0], 0, time.monotonic() + seconds
    _get(url)
    while time.monotonic() < end:
        lists = {name: _get(f"{base}/{name}.m3u8").decode() for name in names}
        got = {name: re.findall(rf"^{name}-\d+\.m4s$", text, re.M) for name, text in lists.items()}
        ready = min(len(segments) for segments in got.values())
        for n in range(seen, ready):
            for name in names:
                assert _get(f"{base}/{got[name][n]}")
        seen = max(seen, ready)
        if all("ENDLIST" in text for text in lists.values()):
            return seen
        time.sleep(0.01)
    return seen


# -- a private cast's room ----------------------------------------------------------

@pytest.mark.parametrize("size, sound", [(MB // 2, 40_000), (3 * MB, 200_000)], ids=["small", "larger than a third"])
def test_a_private_film_larger_than_its_room_is_seen_to_its_end(player, private, size, sound):
    """Its converter waits for the TV, and what the TV is past goes: it was
    stopped as the room filled, and the film ended there."""
    folder = private(8 * MB)
    player.make = [_film(40, size, sound)]
    b, most = CastBridge(), [0]
    b.HLS_WAIT = 10.0  # a busy runner took over a second; a segment that never comes still fails
    try:
        url = b.start("http://p/movie/u/pw/5.mkv", audio={"index": 1, "number": 0, "lang": "swe"}, subs=SWE)
        done = threading.Event()

        def look():
            while not done.wait(0.005):
                most[0] = max(most[0], folder_bytes(str(folder)))
        threading.Thread(target=look, daemon=True).start()
        try:
            assert _watch_film(url, ["audio1", "main"]) == 40
        finally:
            done.set()
        assert not b.fatal and not b.broke_off() and 3 * MB < most[0] <= 8 * MB
        assert b.folder.gone() > 0
    finally:
        b.stop()


def test_a_private_film_on_an_apple_tv_is_seen_to_its_end(player, private):
    private(8 * MB)
    player.make = [_film(40, MB // 2)]
    b = ab.AirPlayBridge()
    try:
        url = b.start(ab.plan("http://p/movie/u/pw/5.mkv", "http://p/movie/u/pw/5.mkv", ["h264", "aac"], False, 0, True))
        assert b.wait_ready(10.0)
        assert _watch_film(url, ["main"]) == 40 and not b.error and b.made.gone() > 0
    finally:
        b.stop()


def test_a_private_film_as_one_mp4_is_seen_to_its_end(player, private):
    size = len(_segment(0))
    private(12 * size)

    def make(run):
        run.give("main-init.mp4", INIT)
        run.give(cast_player.MASTER, MASTER.encode())
        rows = ""
        for n in range(60):
            run.give(f"main-{n:05d}.m4s", _segment(2 * n))
            rows += f"#EXTINF:2.0,\nmain-{n:05d}.m4s\n"
            run.give("main.m3u8", ("#EXTM3U\n" + rows + ("#EXT-X-ENDLIST\n" if n == 59 else "")).encode())
    player.make = [make]
    b = CastBridge()
    try:
        body = _get(b.start("http://p/movie/u/pw/5.mkv", ["h264"], newer=True, subs=SWE, beside=True))
        assert len(_samples(body)[1]) == 60 * 50 and not b.fatal
    finally:
        b.stop()


def test_a_private_pause_waits_below_the_line_where_the_cast_is_ended(tmp_path):
    room = 4 * MB
    spool, stopping = _Spool(str(tmp_path / "s"), 10 ** 9, room), threading.Event()
    reader = spool.reader()
    run = threading.Thread(target=lambda: spool.write(b"x" * (3 * room), stopping), daemon=True)
    run.start()
    assert _until(lambda: spool.full)
    assert room // 2 < folder_bytes(str(tmp_path)) < room
    got, most = 0, 0
    while got < 3 * room:
        got += len(reader.read(65536))
        most = max(most, folder_bytes(str(tmp_path)))
    run.join(5)
    assert not run.is_alive() and most < room


# -- the setting --------------------------------------------------------------------

def test_the_room_for_a_pause_holds_from_the_start_and_for_the_cast_that_runs(player):
    hub = casting.CastHub()
    apple = types.SimpleNamespace(bridge=ab.AirPlayBridge(), active=None, knows=lambda _n: False)
    hub.add_receiver(apple)
    film, wanted = "http://p/movie/u/pw/5.mkv", ab.plan("http://p/a.mkv", "http://p/a.mkv", ["h264", "aac"], False, 0, True)
    for bridge, start in ((hub.chromecast.bridge, lambda b: _get(b.start(film, subs=SWE))),
                          (apple.bridge, lambda b: b.start(wanted))):
        assert bridge.cap == 4_500_000_000
        hub.set_room("0.1")
        assert bridge.cap == 100_000_000
        player.make = [_film(60, 5 * MB)]
        try:
            start(bridge)
            assert _until(lambda b=bridge: _made(b).count >= 19)
            time.sleep(0.3)
            assert _made(bridge).count <= 21, "it waits for the TV"
            hub.set_room(0.2)
            assert _until(lambda b=bridge: _made(b).count >= 38)
        finally:
            bridge.stop()
        hub.set_room("nonsense")
        assert bridge.cap == 4_500_000_000


def _made(bridge):
    return bridge.folder if isinstance(bridge, CastBridge) else bridge.made


# -- the spools ---------------------------------------------------------------------

def _spools(b):
    return sorted(Path(b._tmp or "/nowhere").glob("spool*"))


def _channel(player):
    """A live channel: something more all the time. A TV that left is noticed
    as the next of it is sent; what is given at once can lie whole in the
    network's buffers, with nothing left to send."""
    mp4(2_000_000)(player)
    for _ in range(3000):
        player.hold(0.02)
        player.give(None, b"x" * 4096)


def test_a_tv_that_connects_again_leaves_no_spool_behind(player):
    player.make = [_channel]
    b = CastBridge()
    b.SETTLE_AFTER_STOP = 0.0
    try:
        url = b.start("http://p/live/u/pw/1.ts")
        for _ in range(3):
            with urllib.request.urlopen(url, timeout=20) as r:
                assert r.read(100_000)
                assert len(_spools(b)) == 1
            assert _until(lambda: not player.going and not _spools(b))
    finally:
        b.stop()


def test_a_full_disk_stops_a_channel_too_and_the_tv_plays_what_was_made(player, monkeypatch):
    monkeypatch.setattr(cb, "WATCH_EVERY", 0.02)
    player.make = [mp4(3_000_000, then=60)]
    b = CastBridge()
    try:
        with urllib.request.urlopen(b.start("http://p/live/u/pw/1.ts"), timeout=20) as r:
            got = len(r.read(100_000))
            monkeypatch.setattr(cb.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=recording.DISK_FLOOR - 1))
            assert _until(lambda: b.fatal and not player.going)
            assert _spools(b), "somebody reads it"
            got += len(r.read())
        assert got == 3_000_000 + len(MOOV) and b.broke_off() == "the disk is nearly full"
        assert _until(lambda: not _spools(b))
    finally:
        b.stop()


# -- one start at a time ------------------------------------------------------------

def test_a_tv_that_asks_twice_at_once_gets_one_converter(player):
    player.make = [mp4(2_000_000, then=60)]
    b, got = CastBridge(), []
    all_there = threading.Barrier(3)
    try:
        url = b.start("http://p/live/u/pw/1.ts")

        def ask():
            with urllib.request.urlopen(url, timeout=20) as r:
                got.append(len(r.read(100_000)))
                # Nobody leaves before all have come: the last reader's leaving ends the converter.
                all_there.wait(20)
        asks = [threading.Thread(target=ask) for _ in range(3)]
        for t in asks:
            t.start()
        for t in asks:
            t.join(20)
        assert got == [100_000] * 3 and len(player.runs) == 1
    finally:
        b.stop()


def test_a_newer_cast_does_not_wait_for_the_tries_of_the_one_before(player, monkeypatch):
    b = CastBridge()
    b.SETTLE_AFTER_STOP = 0.0
    held, stuck = threading.Event(), threading.Event()
    real = b._first_frames

    def slow(mine):
        if mine == 1:
            stuck.set()
            held.wait(20)
            return None, None
        return real(mine)
    monkeypatch.setattr(b, "_first_frames", slow)
    try:
        b.start("http://p/live/u/pw/1.ts")
        threading.Thread(target=b.first_frames, daemon=True).start()
        assert stuck.wait(5)
        url = b.start("http://p/live/u/pw/2.ts")
        with urllib.request.urlopen(url, timeout=8) as r:
            assert r.read(1000)
    finally:
        held.set()
        b.stop()


def test_a_run_that_broke_off_says_so_and_one_that_ended_does_not(player):
    from tests.stand_in_player import fails
    for make, broke in ((fails("the connection was lost", after=200_000), True), (mp4(200_000), False)):
        player.make = [make]
        b = CastBridge()
        b.SETTLE = 0.0
        try:
            b.start("http://p/movie/u/pw/5.mkv")
            proc = b.spawn()
            proc.wait(5)
            assert bool(b.broke_off()) is broke
        finally:
            b.stop()


def _done(reason, missing):
    """An HLS film that ends as if all of it were made."""
    def make(run):
        hls(3)(run)
        run.reason, run.missing = reason, missing
    return make


@pytest.mark.parametrize("reason, missing, cut", [(4, 15, True), (10, 15, True), (10, 0, False), (0, 0, False)],
                         ids=["pieces were gone", "and a track had no place", "a track had no place", "whole"])
def test_a_run_that_is_done_without_all_of_the_stream_says_so(player, monkeypatch, tmp_path, reason, missing, cut):
    """The player leaves out what the server no longer has and says it is
    done: the next episode would begin in the middle of this one."""
    player.make = [_done(reason, missing)]
    b = CastBridge()
    b.SETTLE = 0.0
    try:
        b.start("http://p/movie/u/pw/5.mkv")
        assert b.spawn().wait(5) == 0
        assert bool(b.broke_off()) is cut and not b.fatal
    finally:
        b.stop()
    apple = ab.AirPlayBridge()
    try:
        apple.start(ab.plan("http://p/movie/u/pw/5.mkv", "http://p/movie/u/pw/5.mkv", ["h264", "aac"], False, 0, True))
        assert apple.wait_ready(5) and apple._proc.wait(5) == 0
        assert bool(apple.broke_off()) is cut and not apple.error
    finally:
        apple.stop()
