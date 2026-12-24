"""A library file played on a device (services/server_transcode.py; docs/
design/server-api.md section 19.3): as it is where the device plays it, else
HLS made by ffmpeg reading that file alone - its picture and sound copied
where the device plays them, else converted -, each play opened by a key of
its own in its path, ended when idle, by its device or with the server, its
folder gone with it; a kids device never a folder not for kids."""
from __future__ import annotations

import os
import shutil
import subprocess
import time

import pytest

from dopeiptv.services import server_transcode as st
from tests.test_server_api import Client, _Conn, _pair
from tests.test_server_library import _share, _walked
from tests import test_server_api as base

served = base.served

MKV_MPEG2 = """Input #0, matroska,webm, from 'file:/x/in.mkv':
  Duration: 01:32:14.04, start: -0.011000, bitrate: 712 kb/s
  Stream #0:0: Video: mpeg2video (Main), yuv420p(tv, progressive), 720x576 [SAR 16:15 DAR 4:3], 25 fps
  Stream #0:1(swe): Audio: mp2, 48000 Hz, stereo, s16p, 256 kb/s
"""
MP4_H264 = """Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'file:/x/in.mp4':
  Duration: 00:42:00.50, start: 0.000000, bitrate: 4000 kb/s
  Stream #0:0[0x1](und): Video: h264 (High) (avc1 / 0x31637661), yuv420p(progressive), 1920x1080, 23.98 fps (default)
  Stream #0:1[0x2](eng): Audio: aac (LC) (mp4a / 0x6134706D), 48000 Hz, stereo, fltp, 128 kb/s (default)
  Stream #0:2: Video: mjpeg (Baseline), yuvj420p(pc), 600x900, 90k tbn (attached pic)
"""
MKV_HEVC_DTS = """Input #0, matroska,webm, from 'file:/x/in.mkv':
  Duration: 02:10:00.00, start: 0.000000, bitrate: 20000 kb/s
  Stream #0:0: Video: hevc (Main 10), yuv420p10le(tv), 3840x2160, 23.98 fps (default)
  Stream #0:1(eng): Audio: dts (DTS-HD MA), 48000 Hz, 5.1(side), s32p (24 bit) (default)
  Stream #0:2(eng): Subtitle: subrip
"""
APPLE = frozenset({"mp4", "mov", "h264", "hevc", "aac", "ac3", "eac3", "mp3", "alac", "flac"})


def test_what_a_file_holds_read_from_ffmpeg_s_words():
    m = st.parse_probe(MKV_MPEG2)
    assert m.containers == {"mkv"} and m.video == "mpeg2" and m.audio == "other:mp2"
    assert m.channels == 2 and (m.width, m.height) == (720, 576)
    assert abs(m.duration - 5534.04) < 0.01
    m = st.parse_probe(MP4_H264)
    assert m.containers == {"mp4", "mov"} and m.video == "h264" and m.audio == "aac"
    assert (m.width, m.height) == (1920, 1080), "the attached poster is no picture"
    m = st.parse_probe(MKV_HEVC_DTS)
    assert m.video == "hevc" and m.audio == "dts" and m.channels == 6
    assert st.parse_probe("") == st.Media()
    assert st.parse_probe("Stream #0:0: Video: h264" + "x" * 10_000_000).video in ("", "h264")


def test_what_a_device_plays_read_as_from_outside():
    assert st.can_of(["MP4", "h264", "aac", "dts", "<script>", 7, "x" * 40]) == \
        {"mp4", "h264", "aac", "dts"}
    assert st.can_of("mp4,h264") == frozenset()
    assert st.can_of(["mp4"] * (st.CAN_MAX + 1)) == frozenset()


def test_the_file_as_it_is_else_what_the_device_plays_copied_and_the_rest_converted():
    mp4, mkv2, hevc = (st.parse_probe(t) for t in (MP4_H264, MKV_MPEG2, MKV_HEVC_DTS))
    assert st.plan(mkv2, frozenset()) == st.Plan(st.FILE), "a device that plays anything"
    assert st.plan(mp4, APPLE) == st.Plan(st.FILE)
    assert st.plan(hevc, APPLE) == st.Plan(st.REMUX, "copy", "eac3"), "5.1 kept as E-AC-3"
    assert st.plan(hevc, APPLE - {"eac3", "ac3"}) == st.Plan(st.REMUX, "copy", "aac")
    assert st.plan(mkv2, APPLE) == st.Plan(st.CONVERT, "h264", "aac")
    with pytest.raises(st.CannotPlay):
        st.plan(mkv2, frozenset({"mp4", "hevc", "aac"}))
    with pytest.raises(st.CannotPlay):
        st.plan(st.Media(), APPLE)


def test_ffmpeg_reads_the_file_alone_and_writes_into_the_play_s_folder():
    hevc = st.parse_probe(MKV_HEVC_DTS)
    argv = st.hls_args("/ff", "/films/-rf name.mkv", "/c/p_1", st.Plan(st.REMUX, "copy", "eac3"),
                       hevc, start=90.5)
    i = argv.index("-i")
    assert argv[i + 1] == "file:/films/-rf name.mkv", "no name reads as an option"
    assert argv[argv.index("-protocol_whitelist") + 1] == "file"
    assert argv.index("-protocol_whitelist") < i and argv.index("-ss") < i
    assert argv[argv.index("-ss") + 1] == "90.500"
    assert argv[argv.index("-tag:v") + 1] == "hvc1"
    assert argv[-1] == os.path.join("/c/p_1", "index.m3u8")
    conv = st.hls_args("/ff", "/a.mkv", "/c/p_2", st.Plan(st.CONVERT, "h264", "aac"),
                       st.parse_probe(MKV_MPEG2))
    assert "libx264" in conv and "-force_key_frames" in conv and "-ss" not in conv


def test_a_play_ends_when_idle_or_its_device_is_gone(tmp_path):
    now = [100.0]
    devices = {"d1": object()}

    class Store:
        def get(self, did):
            return devices.get(did)
    api = type("Api", (), {"store": Store()})()
    plays = st.Plays(api, base=str(tmp_path), clock=lambda: now[0])
    dev = type("Dev", (), {"id": "d1"})()
    play, key = plays.begin(dev, "l_1", str(tmp_path / "a.mkv"), frozenset())
    assert play.how == st.FILE and plays.by_key(play.id, key) is play
    assert plays.by_key(play.id, key[:-1] + ("A" if key[-1] != "A" else "B")) is None
    second, _k = plays.begin(dev, "l_2", str(tmp_path / "b.mkv"), frozenset())
    assert plays.get(play.id) is None, "one play per device: the one before ended"
    now[0] += st.IDLE_S + 1
    plays.look()
    assert plays.get(second.id) is None, "idle"
    third, k3 = plays.begin(dev, "l_3", str(tmp_path / "c.mkv"), frozenset())
    del devices["d1"]
    assert plays.by_key(third.id, k3) is None
    plays.look()
    assert plays.get(third.id) is None, "its device revoked"
    plays.stop()


def test_independent_job_limits_are_live_and_atomic_and_direct_files_never_wait(tmp_path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace

    from dopeiptv.services.server_api import ApiError

    settings = base.FakeSettings()
    store = SimpleNamespace(settings=settings, lock=threading.Lock(), get=lambda _id: True)
    plays = st.Plays(SimpleNamespace(store=store), base=str(tmp_path), ffmpeg=lambda: "ffmpeg",
                     encoder=lambda: "libx264")
    monkeypatch.setattr(plays, "media_of", lambda path: st.parse_probe(
        MKV_HEVC_DTS if path.endswith("mux") else MKV_MPEG2))
    monkeypatch.setattr(st, "DISK_FLOOR", 0)

    class Process:
        code = None

        def __init__(self, *a, **k):
            time.sleep(0.02)  # let the other requests reach admission while this starts

        def poll(self):
            return self.code

        def kill(self):
            self.code = 0

        def wait(self, _timeout):
            return self.code

    monkeypatch.setattr(st.subprocess, "Popen", Process)

    def open_one(name):
        try:
            return plays.begin(SimpleNamespace(id=name), name, str(tmp_path / name), APPLE)[0].how
        except ApiError as e:
            assert e.status == 503 and e.code == "busy"
            return "busy"

    try:
        assert open_one("a") == st.CONVERT and open_one("b") == "busy"
        assert open_one("a-mux") == open_one("b-mux") == st.REMUX
        assert open_one("c-mux") == "busy"
        assert plays.begin(SimpleNamespace(id="direct"), "f", "movie", frozenset())[0].how == st.FILE
        settings.values.update({st.K_CONVERT: "3", st.K_REMUX: "4"})
        with ThreadPoolExecutor(max_workers=8) as pool:
            answers = list(pool.map(open_one, [str(i) for i in range(8)]))
        assert answers.count(st.CONVERT) == 2 and answers.count("busy") == 6
        assert open_one("c-mux") == open_one("d-mux") == st.REMUX
        settings.values.update({st.K_CONVERT: "-1", st.K_REMUX: str(st.MAX_JOBS + 1)})
        assert st.job_limit(settings, st.K_CONVERT) == 1
        assert st.job_limit(settings, st.K_REMUX) == 2
        assert open_one("another") == "busy" and sum(p.making for p in plays.all()) == 7
    finally:
        plays.stop()


def test_what_a_crash_left_is_swept_and_nothing_else(tmp_path):
    left = tmp_path / ("p_" + "0" * 20)
    left.mkdir()
    (left / "seg00000.m4s").write_bytes(b"x")
    mine = tmp_path / "notes"
    mine.mkdir()
    plays = st.Plays(object(), base=str(tmp_path))
    plays._sweep()
    assert not left.exists() and mine.exists()


needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="no ffmpeg here")


def _clip(path, vcodec="mpeg2video", acodec="mp2", seconds=8):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25",
                    "-f", "lavfi", "-i", "sine=frequency=440", "-t", str(seconds),
                    "-c:v", vcodec, "-c:a", acodec, str(path)], check=True, timeout=60)


def _raw(api, method, path, headers=None, body=None):
    c = Client(api)
    conn = _Conn(api.port, c.ctx, c.name)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        r = conn.getresponse()
        return r.status, dict(r.getheaders()), r.read()
    finally:
        conn.close()


@pytest.fixture
def library(served, tmp_path):
    home, api, _host, settings = served
    films = tmp_path / "films"
    kids = tmp_path / "kids"
    films.mkdir()
    kids.mkdir()
    if shutil.which("ffmpeg"):
        _clip(films / "Clip.2020.mkv")
    else:
        (films / "Clip.2020.mkv").write_bytes(b"c" * 4000)
    (kids / "Bluey.2018.mp4").write_bytes(b"k" * 4000)
    _share(settings, (films, False), (kids, True))
    _walked(api, lambda snap: len(snap.films) == 2)
    work = tmp_path / "cache"
    api.library_plays = st.Plays(api, base=str(work), ffmpeg=lambda: shutil.which("ffmpeg"))
    return api, work


def _film(api, token, name):
    _s, _h, films = Client(api, token).call("GET", "/api/v1/library/films?sort=name")
    return next(f for f in films["items"] if f["name"] == name)


def test_a_device_that_plays_anything_gets_the_file_by_its_key_alone(library):
    api, _work = library
    token, _d = _pair(api, "watch")
    c = Client(api, token)
    clip = _film(api, token, "Clip")
    status, _h, play = c.call("POST", f"/api/v1/library/items/{clip['id']}/play", {})
    assert status == 201 and play["how"] == "file", play
    url = play["url"]
    assert url.startswith("/api/v1/library/play/") and url.endswith("/file")
    status, headers, data = _raw(api, "GET", url, {"Range": "bytes=0-9"})
    assert status == 206 and len(data) == 10, "no token: the key in its path opens it"
    wrong = url.replace(url.split("/")[-2], "A" * 22)
    status, _h, _b = _raw(api, "GET", wrong)
    assert status == 401
    status, _h, _b = c.call("DELETE", f"/api/v1/library/play/{play['play']}")
    assert status == 200
    status, _h, _b = _raw(api, "GET", url)
    assert status == 404, "ended"


def test_a_kids_device_plays_nothing_outside_the_folders_for_kids(library):
    api, _work = library
    adult, _d = _pair(api, "watch")
    clip = _film(api, adult, "Clip")
    token, _d = _pair(api, "watch", kids=True, name="Kids tablet")
    status, _h, _b = Client(api, token).call("POST", f"/api/v1/library/items/{clip['id']}/play", {})
    assert status == 404
    bluey = _film(api, token, "Bluey")
    status, _h, play = Client(api, token).call("POST", f"/api/v1/library/items/{bluey['id']}/play",
                                               {})
    assert status == 201


@needs_ffmpeg
def test_a_file_the_device_cannot_play_becomes_hls_and_goes_with_its_play(library):
    api, work = library
    token, _d = _pair(api, "watch")
    c = Client(api, token)
    clip = _film(api, token, "Clip")
    status, _h, play = c.call("POST", f"/api/v1/library/items/{clip['id']}/play",
                              {"can": sorted(APPLE)})
    assert status == 201 and play["how"] == "hls" and play["work"] == "convert", play
    assert play["duration"] and abs(play["duration"] - 8) < 1
    url = play["url"]
    status, headers, text = _raw(api, "GET", url)
    assert status == 200 and headers["Content-Type"] == "application/vnd.apple.mpegurl"
    assert b"#EXT-X-MAP:URI=\"init.mp4\"" in text
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        _s, _h, now = c.call("GET", f"/api/v1/library/play/{play['play']}")
        if now["done"] or now["failed"]:
            break
        time.sleep(0.2)
    assert now["done"] and not now["failed"], now
    status, headers, init = _raw(api, "GET", url.replace("index.m3u8", "init.mp4"))
    assert status == 200 and headers["Content-Type"] == "video/mp4" and init[4:8] == b"ftyp"
    status, headers, seg = _raw(api, "GET", url.replace("index.m3u8", "seg00000.m4s"))
    assert status == 200 and headers["Content-Type"] == st.SEGMENT_TYPE and seg
    status, _h, _b = _raw(api, "GET", url.replace("index.m3u8", "ffmpeg.log"))
    assert status == 404, "only the HLS's own files"
    status, _h, _b = _raw(api, "GET", url.replace("index.m3u8", "..%2Fx"))
    assert status == 404
    folder = os.path.join(str(work), play["play"])
    assert os.path.isdir(folder) and oct(os.stat(folder).st_mode & 0o777) == "0o700"
    c.call("DELETE", f"/api/v1/library/play/{play['play']}")
    assert not os.path.exists(folder), "its folder gone with it"


@needs_ffmpeg
def test_a_device_that_plays_none_of_it_is_told_so(library):
    api, _work = library
    token, _d = _pair(api, "watch")
    clip = _film(api, token, "Clip")
    status, _h, body = Client(api, token).call("POST", f"/api/v1/library/items/{clip['id']}/play",
                                               {"can": ["mp4", "hevc", "aac"]})
    assert status == 415 and body["error"]["code"] == "cannot_play"


@pytest.mark.skipif(os.name == "nt", reason="a shell script for ffmpeg")
def test_a_play_still_starting_says_so_and_never_looks_missing(library, tmp_path, monkeypatch):
    api, work = library
    slow = tmp_path / "slow-ffmpeg"
    slow.write_text("#!/bin/sh\nexec sleep 30\n")
    slow.chmod(0o755)
    api.library_plays = st.Plays(api, base=str(work), ffmpeg=lambda: str(slow),
                                 probe=lambda _f, _p: MKV_MPEG2, encoder=lambda: "libx264")
    monkeypatch.setattr(st, "FIRST_WAIT_S", 0.3)
    token, _d = _pair(api, "watch")
    c = Client(api, token)
    clip = _film(api, token, "Clip")
    status, _h, play = c.call("POST", f"/api/v1/library/items/{clip['id']}/play",
                              {"can": sorted(APPLE)})
    assert status == 201 and play["how"] == "hls" and play["making"] is True
    assert play["done"] is False, "making and done are true or false"
    url = play["url"]
    assert url.startswith(f"/api/v1/library/play/{play['play']}/") and url.endswith("/index.m3u8")
    started = time.monotonic()
    status, headers, body = _raw(api, "GET", url)
    assert status == 503 and headers["Retry-After"] == str(st.STARTING_RETRY_S), body
    assert b'"starting"' in body and time.monotonic() - started < 5, "a short wait, then said"
    status, headers, _b = _raw(api, "GET", url.replace("index.m3u8", "init.mp4"))
    assert status == 503 and headers["Retry-After"] == "2"
    status, _h, _b = _raw(api, "GET", url.replace("index.m3u8", "seg00000.m4s"))
    assert status == 404, "a segment not made yet is no start to wait for"
    c.call("DELETE", f"/api/v1/library/play/{play['play']}")
    status, _h, _b = _raw(api, "GET", url)
    assert status == 404, "a play that is gone is gone"


def test_a_play_that_comes_as_the_plays_thread_gives_up_is_still_looked_at(tmp_path, monkeypatch):
    """The thread ends when no play is left. A play that began between its
    last look and its end found it alive and started none: nobody ended that
    play when it went idle. Here one begins at exactly that moment."""
    import threading
    import time

    monkeypatch.setattr(st, "LOOK_S", 0.01)
    api = type("Api", (), {"store": None})()
    plays = st.Plays(api, base=str(tmp_path))
    dev = type("Dev", (), {"id": "d1"})()
    first, _k = plays.begin(dev, "l_1", str(tmp_path / "a.mkv"), frozenset())
    watcher = plays._thread
    assert watcher is not None
    came: list = []
    real_all, real_look = plays.all, plays.look
    looking = [False]

    def look():
        looking[0] = True
        try:
            real_look()
        finally:
            looking[0] = False

    def all_then_a_play():
        found = real_all()
        if (not found and not looking[0] and not came
                and threading.current_thread() is watcher):
            came.append(plays.begin(dev, "l_2", str(tmp_path / "b.mkv"), frozenset())[0])
        return found
    monkeypatch.setattr(plays, "look", look)
    monkeypatch.setattr(plays, "all", all_then_a_play)
    plays.end(first)
    deadline = time.monotonic() + 5
    while not came and time.monotonic() < deadline:
        time.sleep(0.01)
    assert came, "the thread saw no play left"
    came[0].seen -= st.IDLE_S + 1                    # it went idle
    while plays.get(came[0].id) is not None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert plays.get(came[0].id) is None, "nobody looked at the play that came"
    plays.stop()


def test_a_new_token_ends_the_plays_the_old_one_began(library):
    """A play's files open by the key in their path, no token: replacing a
    token that leaked ended its sessions and left its plays readable."""
    api, _work = library
    token, _d = _pair(api, "watch")
    c = Client(api, token)
    clip = _film(api, token, "Clip")
    status, _h, play = c.call("POST", f"/api/v1/library/items/{clip['id']}/play", {})
    assert status == 201
    assert _raw(api, "GET", play["url"], {"Range": "bytes=0-9"})[0] == 206
    status, _h, got = c.call("POST", "/api/v1/devices/self/token")
    assert status == 200 and got["token"] != token
    assert _raw(api, "GET", play["url"], {"Range": "bytes=0-9"})[0] == 404, "ended with the token"


def test_a_thread_that_could_not_be_had_is_asked_for_again(tmp_path, monkeypatch):
    """No thread to be had as a play began: the next play starts one, and
    both are looked at."""
    import threading

    api = type("Api", (), {"store": None})()
    plays = st.Plays(api, base=str(tmp_path))
    dev, other = (type("Dev", (), {"id": i})() for i in ("d1", "d2"))
    real = threading.Thread.start

    def none(self):
        raise RuntimeError("can't start new thread")
    monkeypatch.setattr(threading.Thread, "start", none)
    with pytest.raises(RuntimeError):
        plays.begin(dev, "l_1", str(tmp_path / "a.mkv"), frozenset())
    monkeypatch.setattr(threading.Thread, "start", real)
    plays.begin(other, "l_2", str(tmp_path / "b.mkv"), frozenset())
    try:
        assert plays._thread is not None and plays._thread.is_alive()
    finally:
        plays.stop()
