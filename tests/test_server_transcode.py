"""A library file played on a device (services/server_transcode.py; docs/
design/server-api.md section 19.3): as it is where the device plays it, else
HLS made by the app's own player reading that file alone - its picture copied,
its sound copied where the device plays it, else made AAC -, each play opened by a key of
its own in its path, ended when idle, by its device or with the server, its
folder gone with it; a kids device never a folder not for kids."""
from __future__ import annotations

import os
import shutil
import subprocess
import time

import pytest

from dopeiptv.core import own_convert
from dopeiptv.services import server_transcode as st
from tests.test_server_api import Client, _Conn, _pair
from tests.test_server_library import _share, _walked
from tests import test_server_api as base
from tests.own_player import Job, found, needs_player, no_program, track

served = base.served

MKV_MPEG2 = found("Matroska", 5534.04, track("video", "Mpeg2Video", width=720, height=576),
                  track("audio", "MPEG", channels=2, language="swe"))
MP4_H264 = found("MP4", 2520.5, track("video", "H264", width=1920, height=1080),
                 track("audio", "AAC", channels=2))
MKV_HEVC_DTS = found("Matroska", 7800.0, track("video", "Hevc", width=3840, height=2160),
                     track("audio", "Dts", channels=6), track("text", "SRT", text_number=0))
APPLE = frozenset({"mp4", "mov", "h264", "hevc", "aac", "ac3", "eac3", "mp3", "alac", "flac"})


def test_what_a_file_holds_as_the_player_says_it():
    m = st.media_from(MKV_MPEG2)
    assert m.containers == {"mkv"} and m.video == "mpeg2" and m.audio == "mp3"
    assert m.channels == 2 and (m.width, m.height) == (720, 576)
    assert abs(m.duration - 5534.04) < 0.01
    m = st.media_from(MP4_H264)
    assert m.containers == {"mp4", "mov"} and m.video == "h264" and m.audio == "aac"
    assert (m.width, m.height) == (1920, 1080)
    m = st.media_from(MKV_HEVC_DTS)
    assert m.video == "hevc" and m.audio == "dts" and m.channels == 6 and len(m.subtitles) == 1
    assert st.media_from(None) == st.media_from(found("", 0.0)) == st.Media()
    ts = st.media_from(found("MPEG-TS", 0.0, track("video", "H264"), track("audio", "MPEG"),
                             track("audio", "E-AC-3")))
    assert ts.audio == "other:mp2", "a channel's MPEG sound is layer 2, not MP3"
    assert ts.sounds == ("other:mp2", "eac3") and ts.duration is None
    webm = found("Matroska", 1.0, track("video", "Vp9"), track("audio", "Opus"))
    assert st.media_from(webm).containers == {"mkv", "webm"}


def test_what_a_device_plays_read_as_from_outside():
    assert st.can_of(["MP4", "h264", "aac", "dts", "<script>", 7, "x" * 40]) == \
        {"mp4", "h264", "aac", "dts"}
    assert st.can_of("mp4,h264") == frozenset()
    assert st.can_of(["mp4"] * (st.CAN_MAX + 1)) == frozenset()


def test_the_file_as_it_is_else_what_the_device_plays_copied_and_the_sound_made_aac():
    mp4, mkv2, hevc = (st.media_from(t) for t in (MP4_H264, MKV_MPEG2, MKV_HEVC_DTS))
    assert st.plan(mkv2, frozenset()) == st.Plan(st.FILE), "a device that plays anything"
    assert st.plan(mp4, APPLE) == st.Plan(st.FILE)
    assert st.plan(hevc, APPLE) == st.Plan(st.REMUX, "copy", "eac3"), "its six channels kept"
    assert st.plan(hevc, APPLE - {"eac3"}).audio == "ac3"
    assert st.plan(hevc, APPLE - {"eac3", "ac3"}).audio == "aac"
    assert st.plan(mkv2, APPLE) == st.Plan(st.CONVERT, "h264", "aac")
    with pytest.raises(st.CannotPlay):
        st.plan(mkv2, frozenset({"mp4", "hevc", "aac"}))
    with pytest.raises(st.CannotPlay):
        st.plan(st.Media(), APPLE)


def test_a_sound_the_device_plays_is_never_made_over():
    apple = APPLE - {"mp3"}
    assert st.sound_plan(("aac",), apple) == "copy"
    assert st.sound_plan(("eac3", "aac"), apple) == "copy"
    assert st.sound_plan(("ac3", "dts"), apple) == "copy", "the DTS alone is made AAC"
    assert st.sound_plan(("ac3",), frozenset({"aac"})) == "aac"
    assert st.sound_plan(("dts",), apple) == "aac" and st.sound_plan((), apple) == ""
    with pytest.raises(st.CannotPlay):
        st.sound_plan(("dts",), frozenset({"ac3"}))
    assert st.options_of(st.Plan(st.REMUX, "copy", "copy"))["record-audio"] == "fit"
    assert st.options_of(st.Plan(st.REMUX, "copy", "aac"))["record-audio"] == "aac"


def test_a_picture_that_must_be_made_over_is_refused_until_the_player_can(tmp_path, monkeypatch):
    """A library from before the encoder says so in words."""
    from types import SimpleNamespace

    from dopeiptv.core import own_convert
    from dopeiptv.services.server_api import ApiError
    jobs = []
    monkeypatch.setattr(own_convert, "available", lambda: True)
    monkeypatch.setattr(own_convert, "makes_pictures", lambda: False)
    monkeypatch.setattr(st, "DISK_FLOOR", 0)
    plays = st.Plays(SimpleNamespace(), base=str(tmp_path), look=lambda _p: MKV_MPEG2,
                     convert=lambda *a, **kw: jobs.append(Job(*a, **kw)) or jobs[-1])
    film = tmp_path / "a.mkv"
    film.write_bytes(b"x")
    dev = SimpleNamespace(id="d1")
    kept, _k = plays.begin(dev, "l_0", str(film), frozenset())
    with pytest.raises(ApiError) as e:
        plays.begin(dev, "l_1", str(film), APPLE)
    assert (e.value.status, e.value.code) == (501, "no_converter") and not jobs
    assert plays.get(kept.id) is kept, "a refusal ends nothing"
    monkeypatch.setattr(own_convert, "makes_pictures", lambda: True)
    plays.begin(dev, "l_1", str(film), APPLE)
    assert jobs[0].options["record-video"] == "h264" and jobs[0].form == "hls"
    plays.stop()


def _media(**more):
    return st.Media(**{"containers": frozenset({"mkv"}), "video": "h264", "audio": "aac", "channels": 2,
                       "duration": 100.0, "width": 1920, "height": 1080, **more})


def test_a_picture_is_made_over_for_what_the_device_asks_and_only_then():
    can = frozenset({"mkv", "h264", "aac"})
    assert st.plan(_media(), can, st.Wish(height=1080)).how == st.FILE
    p = st.plan(_media(), can, st.Wish(height=720))
    assert p == st.Plan(st.CONVERT, "h264", "copy", height=720)
    assert st.options_of(p)["record-video-height"] == 720 and st.options_of(p)["record-live"] == "no"
    assert st.options_of(p, live=True)["record-live"] == "yes"
    assert st.options_of(p)["record-video-hwdec"] == "auto"
    assert own_convert.picture_options()["record-video-hwdec"] == "", "a copy decodes nothing"
    assert st.plan(_media(), can, st.Wish(bitrate=4_000_000), 3e6).how == st.FILE
    p = st.plan(_media(), can, st.Wish(bitrate=3_000_000), 9e6)
    assert (p.how, p.height, p.bitrate) == (st.CONVERT, 720, 3_000_000 - st.SOUND_BITS)
    assert st.plan(_media(), can, st.Wish(bitrate=3_000_000)).how == st.CONVERT, "its bits not known"
    assert st.plan(_media(), frozenset(), st.Wish(height=480)).video == "h264", "one that plays anything"


def test_half_pictures_are_made_whole_for_a_device_that_says_so():
    half = _media(interlaced=True)
    can = frozenset({"mkv", "h264", "aac"})
    assert st.plan(half, can).how == st.FILE
    assert st.plan(half, can | {st.PROGRESSIVE}).video == "h264"
    assert st.plan(_media(), can | {st.PROGRESSIVE}).how == st.FILE


def test_a_subtitle_that_is_a_picture_is_told_of_and_drawn_in_when_asked_for():
    m = st.media_from(found("Matroska", 60.0, track("video", "H264", width=1920, height=1080),
                            track("audio", "AAC", channels=2), track("text", "SRT", text_number=0),
                            track("text", "PGS", language="swe")))
    assert [t.index for t in m.subtitles] == [0] and [(t.index, t.lang) for t in m.drawn] == [(1, "sv")]
    can = frozenset({"mkv", "h264", "aac"})
    p = st.plan(m, can, st.Wish(burn=1))
    assert p.burn == 1 and st.options_of(p)["record-burn-text"] == 1
    with pytest.raises(st.CannotPlay):
        st.plan(m, can, st.Wish(burn=0))


def test_what_a_device_asks_of_the_picture_is_read_as_from_outside():
    from dopeiptv.services.server_api import ApiError
    assert st.wish_of({}) == st.Wish() and not st.Wish()
    assert st.wish_of({"max_height": 720, "max_bitrate": 3_000_000, "burn": 0}) == st.Wish(720, 3_000_000, 0)
    for bad in ({"max_height": 5}, {"max_height": "720"}, {"max_bitrate": True}, {"burn": -1}, {"burn": 1.5}):
        with pytest.raises(ApiError) as e:
            st.wish_of(bad)
        assert e.value.status == 422 and e.value.more["field"] in bad


def test_a_picture_is_made_no_further_than_its_device_has_come(tmp_path):
    import threading
    hls = st._Hls(str(tmp_path), {}, ahead=2)
    n = [0]

    def make():
        while hls(f"main-{n[0]:05d}.m4s", b"x"):
            n[0] += 1
    t = threading.Thread(target=make, daemon=True)
    t.start()

    def stands(at):
        end = time.monotonic() + 5
        while n[0] != at and time.monotonic() < end:
            time.sleep(0.01)
        time.sleep(0.1)
        assert n[0] == at and t.is_alive()
    stands(2)
    hls.asked("seg00005.m4s")
    stands(7)
    hls.asked("index.m3u8")                 # one that waits for a moment further on
    stands(8)
    hls.close()
    t.join(5)
    assert not t.is_alive(), "its play over: let go of at once"


def test_a_picture_that_was_lost_is_a_failure_not_sound_alone(tmp_path):
    hls = st._Hls(str(tmp_path), {}, picture=True)
    assert hls("audio1-init.mp4", b"x") and hls("audio1.m3u8", b"audio1-00000.m4s\n")
    assert not hls("master.m3u8", b"#EXT-X-STREAM-INF:BANDWIDTH=1\naudio1.m3u8\n")
    play = st.Play("p_" + "0" * 20, b"", "d", "l_1", "/x", st.CONVERT, 0.0, job=Job(), folder=str(tmp_path), hls=hls)
    assert st.view(play)["failed"] == "convert_failed"
    whole = st._Hls(str(tmp_path), {}, picture=True)
    assert whole("master.m3u8", b"#EXT-X-STREAM-INF:BANDWIDTH=1\nmain.m3u8\n")


def test_why_it_failed_is_said_at_once_in_the_apps_words(tmp_path):
    job = Job()
    play = st.Play("p_" + "0" * 20, b"", "d", "l_1", "/x", st.CONVERT, 0.0, job=job, folder=str(tmp_path))
    job.code, job.reason = 1, 11
    assert st.view(play)["failed"] == "disk_full" and st.view(play)["why"] == "own_why_disk_full"
    play.failed, job.reason = "", 100
    assert st.wait_for(play, "index.m3u8") is None and play.failed == "convert_failed"


def test_as_many_pictures_at_once_as_the_cores_bear(monkeypatch):
    for n, most in ((1, 1), (4, 1), (8, 1), (12, 2), (24, 4), (64, 4)):
        monkeypatch.setattr(st, "cores", lambda n=n: float(n))
        assert st.conversions_here() == most


def test_the_players_files_get_the_servers_names_whole_and_its_own(tmp_path):
    from dopeiptv.services import server_subtitles as ss
    kept = {0: ss.Growing()}
    hls = st._Hls(str(tmp_path), kept)
    assert hls("main-init.mp4", b"ftyp") and hls("main-00000.m4s", b"one")
    hls("audio1-init.mp4", b"a") and hls("audio1-00000.m4s", b"b")
    hls("text1-00000.vtt", b"WEBVTT\n\n00:00:01.000 --> 00:00:09.000\nHi\n\n")
    hls("text2-00000.vtt", b"WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nNot asked for\n\n")
    hls("main.m3u8", b'#EXT-X-MAP:URI="main-init.mp4"\n#EXTINF:6.0,\nmain-00000.m4s\n')
    hls("audio1.m3u8", b'#EXT-X-MAP:URI="audio1-init.mp4"\naudio1-00000.m4s\n')
    hls("text1.m3u8", b"text1-00000.vtt\n")
    hls("master.m3u8", b'#EXT-X-MEDIA:TYPE=AUDIO,URI="audio1.m3u8"\nmain.m3u8\n')
    hls("main-init2.mp4", b"again")
    hls("../main.m3u8", b"no") and hls("/etc/x", b"no")
    names = sorted(os.listdir(tmp_path))
    assert names == ["audio1-init.mp4", "audio1-seg00000.m4s", "audio1.m3u8", "index.m3u8",
                     "init.mp4", "init2.mp4", "master.m3u8", "seg00000.m4s"]
    assert all(st.NAMES.fullmatch(n) for n in names)
    assert (tmp_path / "index.m3u8").read_text() == \
        '#EXT-X-MAP:URI="init.mp4"\n#EXTINF:6.0,\nseg00000.m4s\n'
    assert "audio1-seg00000.m4s" in (tmp_path / "audio1.m3u8").read_text()
    assert (tmp_path / "master.m3u8").read_text().endswith("\nindex.m3u8\n")
    if os.name != "nt":
        assert os.stat(tmp_path / "seg00000.m4s").st_mode & 0o777 == 0o600
    assert [c.text for c in kept[0].cues()] == ["Hi"]
    hls("main-00000.m4s", None)
    assert not (tmp_path / "seg00000.m4s").exists(), "one the playlist let go of"
    hls.close()
    assert hls("main-00001.m4s", b"late") is False
    assert not (tmp_path / "seg00001.m4s").exists()


def test_a_film_with_sound_alone_has_its_first_sound_as_the_playlist(tmp_path):
    hls = st._Hls(str(tmp_path), {})
    hls("audio1-init.mp4", b"i"), hls("audio1-00000.m4s", b"s"), hls("audio1.m3u8", b"audio1-00000.m4s\n")
    assert sorted(os.listdir(tmp_path)) == ["index.m3u8", "init.mp4", "seg00000.m4s"]


def test_a_pipe_holds_back_its_writer_and_lets_both_go():
    import threading
    pipe = st.Pipe()
    pipe.write(b"abc")
    assert pipe.read(2) == b"ab" and pipe.read(9) == b"c"
    pipe.write(bytes(st.PIPE_MAX))
    refused = []

    def more():
        try:
            pipe.write(b"x")
        except OSError:
            refused.append(True)
    t = threading.Thread(target=more, daemon=True)
    t.start()
    t.join(0.2)
    assert t.is_alive(), "full: the stream waits"
    pipe.close()
    t.join(5)
    assert refused == [True]
    assert len(pipe.read(st.PIPE_MAX)) == st.PIPE_MAX and pipe.read(1) == b""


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

    from dopeiptv.core import own_convert
    from dopeiptv.services.server_api import ApiError

    settings = base.FakeSettings()
    store = SimpleNamespace(settings=settings, lock=threading.Lock(), get=lambda _id: True)
    plays = st.Plays(SimpleNamespace(store=store), base=str(tmp_path),
                     convert=lambda *a, **kw: Process(*a, **kw))
    monkeypatch.setattr(own_convert, "makes_pictures", lambda: True)
    monkeypatch.setitem(st.DEFAULTS, st.K_CONVERT, 1)
    monkeypatch.setattr(own_convert, "available", lambda: True)
    monkeypatch.setattr(plays, "media_of", lambda path: st.media_from(
        MKV_HEVC_DTS if path.endswith("mux") else MKV_MPEG2))
    monkeypatch.setattr(st, "DISK_FLOOR", 0)

    class Process(Job):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            time.sleep(0.02)  # let the other requests reach admission while this starts

    def open_one(name):
        try:
            return plays.begin(SimpleNamespace(id=name), name, str(tmp_path / name), APPLE)[0].how
        except ApiError as e:
            assert e.status == 503 and e.code == "busy" and e.more["limit"] >= 1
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
    ago = time.time() - 3600
    os.utime(left, (ago, ago))
    new = tmp_path / ("p_" + "1" * 20)
    new.mkdir()
    mine = tmp_path / "notes"
    mine.mkdir()
    plays = st.Plays(object(), base=str(tmp_path))
    plays._sweep()
    assert not left.exists() and mine.exists()
    assert new.exists(), "made this moment: another copy of the app may be at it"


needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="no ffmpeg here")


def _clip(path, vcodec="libx264", acodec="ac3", seconds=8):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25",
                    "-f", "lavfi", "-i", "sine=frequency=440", "-t", str(seconds),
                    "-c:v", vcodec, "-g", "50", "-c:a", acodec, str(path)], check=True, timeout=60)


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
    api.library_plays = st.Plays(api, base=str(work))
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
@needs_player
def test_a_file_the_device_cannot_play_becomes_hls_and_goes_with_its_play(library, monkeypatch):
    api, work = library
    token, _d = _pair(api, "watch")
    c = Client(api, token)
    clip = _film(api, token, "Clip")
    started = no_program(monkeypatch)
    status, _h, play = c.call("POST", f"/api/v1/library/items/{clip['id']}/play",
                              {"can": sorted(APPLE)})
    assert status == 201 and play["how"] == "hls" and play["work"] == "remux", play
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
    status, _h, _b = _raw(api, "GET", url.replace("index.m3u8", "index.m3u8.part"))
    assert status == 404, "only the HLS's own files"
    status, _h, _b = _raw(api, "GET", url.replace("index.m3u8", "..%2Fx"))
    assert status == 404
    folder = os.path.join(str(work), play["play"])
    assert os.path.isdir(folder) and oct(os.stat(folder).st_mode & 0o777) == "0o700"
    c.call("DELETE", f"/api/v1/library/play/{play['play']}")
    assert not os.path.exists(folder), "its folder gone with it"
    assert started == [], "no program is started for it"


@needs_ffmpeg
@needs_player
def test_a_device_that_plays_none_of_it_is_told_so(library):
    api, _work = library
    token, _d = _pair(api, "watch")
    clip = _film(api, token, "Clip")
    status, _h, body = Client(api, token).call("POST", f"/api/v1/library/items/{clip['id']}/play",
                                               {"can": ["mp4", "hevc", "aac"]})
    assert status == 415 and body["error"]["code"] == "cannot_play"


def test_a_play_still_starting_says_so_and_never_looks_missing(library, monkeypatch):
    from dopeiptv.core import own_convert
    api, work = library
    monkeypatch.setattr(own_convert, "available", lambda: True)
    api.library_plays = st.Plays(api, base=str(work), look=lambda _p: MKV_HEVC_DTS, convert=Job)
    monkeypatch.setattr(st, "FIRST_WAIT_S", 0.3)
    token, _d = _pair(api, "watch")
    c = Client(api, token)
    clip = _film(api, token, "Clip")
    status, _h, play = c.call("POST", f"/api/v1/library/items/{clip['id']}/play",
                              {"can": sorted(APPLE)})
    assert status == 201 and play["how"] == "hls" and play["making"] is True
    assert play["done"] is False, "making and done are true or false"
    url = play["url"].replace("master.m3u8", "index.m3u8")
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


def test_a_file_there_was_no_time_to_look_into_is_looked_into_again(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from dopeiptv.core import own_convert
    film = tmp_path / "film.mkv"
    film.write_bytes(b"x")
    plays = st.Plays(SimpleNamespace(store=SimpleNamespace(settings=base.FakeSettings())), base=str(tmp_path))
    monkeypatch.setattr(own_convert, "available", lambda: True)
    answers = [None, MKV_MPEG2]
    monkeypatch.setattr(plays, "_look", lambda _path: answers.pop(0))
    plays.media_of(str(film))
    assert plays.media_of(str(film)) == st.media_from(MKV_MPEG2)
    assert plays.media_of(str(film)) == st.media_from(MKV_MPEG2) and not answers      # kept once known
