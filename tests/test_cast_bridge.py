"""The local bridge that makes a refused channel castable.

Some channels are ordinary H.264 video with Dolby Digital Plus audio: the
player plays them without blinking, and a Chromecast that is not an Ultra or a
Google TV has no E-AC-3 decoder at all and answers IDLE/ERROR without saying
why. No address and no MIME type changes that - the only way such a channel
reaches the TV is to hand it something it can decode.

These checks run the real HTTP server with a stand-in for the app's player,
so the streaming path is exercised without needing a provider or a TV. The
player itself, with real streams and a receiver that follows the playlist, is
prov/cast.py.
"""
import os
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

from dopeiptv.i18n import LocalizedError
from dopeiptv.providers import cast_bridge as cb
from dopeiptv.providers import cast_picture, cast_player
from dopeiptv.providers.cast_bridge import CastBridge, lan_address
from tests.stand_in_player import MOOV, fails, hls, mp4, stand_in

player = pytest.fixture(stand_in)

SWE = {"index": 0, "number": 0, "lang": "swe", "codec": "subrip"}


def _get(url):
    with urllib.request.urlopen(url, timeout=20) as r:
        return r.headers, r.read()


# -- what is copied, and what is refused --------------------------------------------

def test_the_picture_is_copied_and_the_sound_made_aac(player):
    b = CastBridge()
    try:
        _get(b.start("http://p/live/u/pw/5.ts", ["h264", "eac3"]))
        run, = player.runs
        assert run.options["record-format"] == "mp4" and run.options["record-audio"] == "aac"
        assert b.picture is None
        # Read as an alias through the app's bridge: nothing names the address.
        assert "u/pw" not in run.source and ".invalid/" in run.source
        assert run.options["proxy"].startswith("http://") and run.options["user-agent"]
    finally:
        b.stop()


@pytest.mark.parametrize("codecs, quality, subs, newer, key", [
    (["hevc", "aac"], "original", None, False, "cast_err_picture_codec"),
    (["mpeg2video"], "original", None, True, "cast_err_picture_codec"),
    ([], "oldest", None, True, "cast_err_picture_size"),
    ([], "original", {"index": 2, "codec": "hdmv_pgs_subtitle"}, True, "cast_err_picture_subs"),
])
def test_a_player_without_an_encoder_refuses_with_why(player, codecs, quality, subs, newer, key):
    """One place knows whether the picture can be encoded (cast_picture) -
    asked before the cast that is running is stopped."""
    player.coder = False
    b = CastBridge()
    try:
        running = b.start("http://p/first.mkv")
        with pytest.raises(LocalizedError) as e:
            b.start("http://p/x.mkv", codecs, quality=quality, subs=subs, newer=newer)
        assert e.value.key == key
        assert b.path and running.endswith(b.path), "the running one goes on"
        assert not player.runs
    finally:
        b.stop()


def test_the_encoder_goes_in_at_one_place(player, monkeypatch):
    """With an encoder there, every reason above reaches it as a Picture."""
    asked = []
    monkeypatch.setattr(cast_picture, "ready", lambda: True)
    monkeypatch.setattr(cast_picture, "ask", lambda p, picture, live=None: asked.append(picture))
    b = CastBridge()
    try:
        _get(b.start("http://p/x.mkv", ["hevc"], quality="oldest", subs={"index": 2, "codec": "dvb_subtitle"}))
        assert asked == [cast_picture.Picture("hevc", 1080, 30, 2)]
        assert not b.hls, "a subtitle in the picture needs no playlist"
    finally:
        b.stop()


@pytest.mark.parametrize("codecs, quality, subs, newer, want", [
    ([], "original", None, True, ("copy", "", "", "")),
    (["hevc"], "original", None, False, ("h264", 1080, 60, "")),
    ([], "oldest", None, True, ("fit", 1080, 30, "")),
    ([], "hd", None, True, ("fit", 1080, 60, "")),
    ([], "original", {"index": 2, "codec": "dvb_subtitle"}, True, ("h264", 1080, 60, 2)),
])
def test_what_the_encoder_is_asked_for(player, codecs, quality, subs, newer, want):
    """"fit" where only the size or the rate may be the matter: a picture
    within them is copied all the same."""
    b = CastBridge()
    try:
        _get(b.start("http://p/x.mkv", codecs, quality=quality, subs=subs, newer=newer))
        options = player.runs[0].options
        assert tuple(options[f"record-{n}"] for n in ("video", "video-height", "video-rate", "burn-text")) == want
        assert options["record-live"] == ("" if want[0] == "copy" else "no"), "a film skips no picture"
    finally:
        b.stop()


@pytest.mark.parametrize("audio, subs, video, burn", [
    (None, {"index": 1, "codec": "subrip"}, "h264", 1),
    ({"index": 1, "codec": "aac"}, None, "copy", ""),
])
def test_a_receiver_that_refuses_playlists_gets_one_mp4(player, audio, subs, video, burn):
    """The chosen sound alone in it, the text subtitle drawn into the picture."""
    b = CastBridge()
    try:
        url = b.start("http://p/x.mkv", [], audio=audio, subs=subs, newer=True, whole=True)
        assert url.endswith("/stream.mp4") and not b.hls
        _get(url)
        options = player.runs[0].options
        assert (options["record-format"], options["record-video"], options["record-burn-text"]) == ("mp4", video, burn)
        assert options.get("record-audio-track") == (1 if audio else None)
    finally:
        b.stop()


def test_nothing_is_left_of_the_run_before_on_the_same_player(player):
    p = player.Player()
    cast_picture.ask(p, cast_picture.Picture("hevc", 720, 25, 3))
    cast_picture.ask(p, None)
    assert p.options.pop("record-video") == "copy" and not any(p.options.values()), p.options


@pytest.mark.parametrize("surround, codecs, audio, sound", [
    (False, ["h264", "eac3"], None, "aac"),
    (True, ["h264", "eac3"], None, "eac3"),
    (True, ["h264", "aac"], None, "aac"),
    (True, ["h264", "eac3"], {"index": 1, "codec": "aac", "channels": 2}, "aac"),
    (True, ["h264"], {"index": 1, "codec": "dts", "channels": 6}, "eac3"),
])
def test_dolby_sound_is_left_to_a_receiver_that_takes_it(player, surround, codecs, audio, sound):
    player.make = [hls() if audio else mp4()]
    b = CastBridge()
    try:
        _get(b.start("http://p/x.mkv", codecs, audio=audio, newer=True, surround=surround))
        options = player.runs[0].options
        assert options["record-audio"] == sound
        assert options.get("record-audio-track") == (1 if audio else None)
    finally:
        b.stop()


def test_a_sound_that_is_not_there_leaves_the_cast_its_first_one(player, monkeypatch):
    monkeypatch.setattr(CastBridge, "SETTLE_AFTER_STOP", 0.0)

    def silent(p):
        p.give("main-init.mp4", MOOV)
        p.give("master.m3u8", b'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1,CODECS="avc1.4d401e"\nmain.m3u8\n')
    player.make = [silent, hls()]
    b = CastBridge()
    try:
        assert b"mp4a" in _get(b.start("http://p/x.mkv", audio={"index": 7}))[1]
        assert [r.options.get("record-audio-track") for r in player.runs] == [7, None]
    finally:
        b.stop()


def test_why_a_stream_did_not_come_is_the_app_s_words(player, monkeypatch):
    player.make = [fails("the account is already in use", reason=1)]
    b = CastBridge()
    monkeypatch.setattr(cb.time, "sleep", lambda s, real=time.sleep: real(min(s, 0.05)))
    try:
        with pytest.raises(urllib.error.HTTPError):
            _get(b.start("http://p/x.mkv"))
        assert b.why() == "own_why_full"
    finally:
        b.stop()


def test_a_newer_receiver_gets_hevc_as_it_is(player):
    b = CastBridge()
    try:
        player.make = [hls()]
        url = b.start("http://p/x.mkv", ["hevc"], newer=True, subs=SWE)
        _get(url)
        assert b.picture is None and not b.unfit
    finally:
        b.stop()


@pytest.mark.parametrize("entry, codec", [(b"hvc1", "hevc"), (b"mp4v", "mpeg2video")])
def test_a_picture_nobody_had_looked_into_is_found_out(player, monkeypatch, entry, codec):
    """What is in a stream is often not known before it is read: the
    receiver is never handed a picture it has no decoder for."""
    def make(p):
        p.give(None, b"\0\0\0\x40moov" + b"stsd" + b"\0" * 12 + entry + b"\0" * 40)
        p.give(None, b"x" * 200_000)
    monkeypatch.setattr(CastBridge, "SETTLE_AFTER_STOP", 0.0)
    player.make = [make, mp4()]
    b = CastBridge()
    try:
        assert len(_get(b.start("http://p/live/u/pw/5.ts"))[1]) > 200_000
        assert [r.options["record-video"] for r in player.runs] == ["copy", "h264"] and not b.unfit
        _get(b.start("http://p/live/u/pw/5.ts", subs=None))
        assert player.runs[-1].options["record-video"] == "h264", "known the next time"
    finally:
        b.stop()
    player.make, player.coder, player.runs = [make], False, []
    monkeypatch.setattr(cb.own_convert, "_makes", (None, False))
    b = CastBridge()
    try:
        url = b.start("http://p/live/u/pw/5.ts")
        with pytest.raises(urllib.error.HTTPError) as e:
            _get(url)
        assert e.value.code == 503 and b.unfit == codec and len(player.runs) == 1
    finally:
        b.stop()


def test_a_failure_that_cannot_change_is_not_tried_twice_more(player):
    """The retry is for a provider still counting a connection; a picture
    the format has no room for says the same thing next time."""
    player.make, player.coder = [fails("Mpeg2Video can't be saved in HLS")], False
    b = CastBridge()
    try:
        url = b.start("http://p/live/u/pw/5.ts", subs=SWE)
        began = time.monotonic()
        with pytest.raises(urllib.error.HTTPError):
            _get(url)
        assert len(player.runs) == 1 and b.unfit == "mpeg2video" and time.monotonic() - began < 3
    finally:
        b.stop()


# -- one MP4, or a playlist ------------------------------------------------------------

def test_a_playlist_only_for_what_an_mp4_cannot_carry(player):
    b = CastBridge()
    try:
        for more, listed in (({}, False), ({"audio": {"index": 0}}, False), ({"audio": {"index": 1}}, True),
                             ({"subs": SWE}, True)):
            url = b.start("http://p/movie/u/pw/5.mkv", **more)
            assert b.hls is listed and url.endswith("/master.m3u8" if listed else "/stream.mp4"), more
    finally:
        b.stop()


def test_a_broadcast_rolls_its_window_and_a_film_keeps_everything(player):
    player.make = [hls(texts=1)]
    b = CastBridge()
    try:
        for source, window in (("http://p/live/u/pw/5.ts", cb.HLS_WINDOW), ("http://p/movie/u/pw/5.mkv", 0)):
            b.stopped_at = 0.0
            _get(b.start(source, subs=SWE, start_at=12.0))
            run = player.runs[-1]
            assert run.options["record-window"] == window and run.start == 12.0, source
        # A film's playlist without its end reads as live: it says where to begin.
        assert b"#EXT-X-START:TIME-OFFSET=0" in open(os.path.join(b.hls_dir, "main.m3u8"), "rb").read()
    finally:
        b.stop()


MASTER = """#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="English",LANGUAGE="eng",DEFAULT=YES,AUTOSELECT=YES,URI="audio1.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="Svenska",LANGUAGE="swe",DEFAULT=NO,AUTOSELECT=YES,URI="audio2.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="Syntolkat",LANGUAGE="swe",DEFAULT=NO,AUTOSELECT=YES,CHARACTERISTICS="public.accessibility.describes-video",URI="audio3.m3u8"
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="text",NAME="199",LANGUAGE="swe",DEFAULT=NO,AUTOSELECT=YES,URI="text1.m3u8"
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="text",NAME="299",LANGUAGE="fin",DEFAULT=NO,AUTOSELECT=YES,URI="text2.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=1,CODECS="avc1.4d401e,mp4a.40.2,ec-3",AUDIO="audio",SUBTITLES="text"
main.m3u8
"""


def _chosen(audio=None, subs=None, **more):
    text, lists, met = cast_player.choose(MASTER, cast_player.Wanted.of(audio), cast_player.Wanted.of(subs), **more)
    return text, sorted(lists), met


def test_sounds_of_two_formats_leave_one_line_for_the_picture():
    """Each format is a group of its own (RFC 8216 4.3.4.2): a line that
    names a group that is gone makes the whole list wrong."""
    sound = '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="{}",NAME="{}",LANGUAGE="{}",DEFAULT={},AUTOSELECT=YES,URI="{}.m3u8"\n'
    line = '#EXT-X-STREAM-INF:BANDWIDTH=1,CODECS="avc1.4d401e,{}",AUDIO="{}"\nmain.m3u8\n'
    master = ("#EXTM3U\n" + sound.format("audio", "eng", "eng", "YES", "audio1")
              + sound.format("audio-2", "swe", "swe", "NO", "audio2")
              + line.format("ec-3", "audio") + line.format("mp4a.40.2", "audio-2"))
    for want, group, codec in ((None, "audio", "ec-3"), ({"index": 1, "lang": "swe"}, "audio-2", "mp4a.40.2")):
        text, lists, met = cast_player.choose(master, cast_player.Wanted.of(want), None)
        assert met and text.count("#EXT-X-STREAM-INF") == text.count("main.m3u8") == text.count("TYPE=AUDIO") == 1, text
        assert text.count(f'"{group}"') == 2 and codec in text and len(lists) == 2


def test_the_playlist_holds_the_chosen_tracks_alone():
    """One of each kind: a receiver has nothing to choose wrongly from, and
    is asked to show the subtitle, not merely to have it."""
    text, lists, met = _chosen({"index": 1, "lang": "swe"}, {"index": 2, "number": 1, "lang": "fin"},
                               sound=lambda uri: {"audio2.m3u8": "ec-3"}[uri])
    assert lists == ["audio2.m3u8", "main.m3u8", "text2.m3u8"] and met
    assert text.count("#EXT-X-MEDIA") == 2 and "DEFAULT=NO" not in text and "FORCED=NO" in text
    assert 'CODECS="avc1.4d401e,ec-3"' in text
    # Nothing chosen: the stream's own sound and no subtitle at all.
    text, lists, met = _chosen()
    assert lists == ["audio1.m3u8", "main.m3u8"] and "SUBTITLES" not in text and met


@pytest.mark.parametrize("subs", [None, {"index": 0, "number": 0}])
def test_the_playlist_names_its_picture_on_a_line_of_its_own(tmp_path, subs):
    """Apple reads HDR without VIDEO-RANGE as SDR and refuses it, and a line
    run into the one before it is a playlist with nothing in it: every cast
    over AirPlay ended at once (-12927, -12642)."""
    master = MASTER.replace("CODECS=", "RESOLUTION=3840x2160,CODECS=")
    master = re.sub(r"(#EXT-X-STREAM-INF:.*)", r"\1,FRAME-RATE=23.976,VIDEO-RANGE=PQ", master)
    folder = cast_player.Folder(str(tmp_path), None, subs)
    lines = folder._chosen(master.encode()).decode().splitlines()
    at = next(n for n, line in enumerate(lines) if line.startswith("#EXT-X-STREAM-INF:"))
    assert "main.m3u8" in lines[at + 1:]
    assert "main.m3u8" not in lines[at] and "VIDEO-RANGE=PQ" in lines[at] and "RESOLUTION=3840x2160" in lines[at]


def test_a_playlist_is_ready_by_its_seconds_too(tmp_path):
    """A segment ends at a key frame: with ten seconds between them three
    segments were half a minute of film to wait for."""
    folder = cast_player.Folder(str(tmp_path))
    folder._lists = {"main.m3u8"}
    (tmp_path / cast_player.MASTER).write_text("#EXTM3U\n")
    assert not folder.ready(3, 6)
    folder._read(b"#EXTM3U\n#EXTINF:2.0,\nmain-00000.m4s\n")
    assert not folder.ready(3, 6) and folder.ready(1)
    folder._read(b"#EXTM3U\n#EXTINF:10.0,\nmain-00000.m4s\n")
    assert folder.ready(3, 6) and not folder.ready(3)


def test_the_wrong_subtitle_is_never_sent():
    """Teletext is one track a page, and a subtitle that is a picture has no
    place in the playlist: numbers count among the texts alone, and a
    number that no longer fits is not taken on trust."""
    subs = [{"index": 0, "codec": "dvb_subtitle", "lang": "swe"}, {"index": 1, "codec": "dvb_teletext", "lang": "swe"},
            {"index": 2, "codec": "dvb_teletext", "lang": "fin"}]
    cast_player.number_texts(subs)
    assert [t["number"] for t in subs] == [-1, 0, 1]
    assert _chosen(subs=subs[1])[1][-1] == "text1.m3u8" and _chosen(subs=subs[2])[1][-1] == "text2.m3u8"
    # A silent sound before it moved the numbers: found by its language.
    assert _chosen(audio={"index": 3, "lang": "eng"})[1][0] == "audio1.m3u8"
    # The described one is another track of the same language.
    assert _chosen(audio={"index": 1, "lang": "swe", "described": True})[1][0] == "audio3.m3u8"
    # Gone: no subtitle rather than another.
    text, _lists, met = _chosen(subs={"index": 0, "number": 0, "lang": "nor"})
    assert "SUBTITLES" not in text and not met


def test_only_the_chosen_tracks_files_are_kept(player):
    player.make = [hls(texts=3)]
    b = CastBridge()
    try:
        _get(b.start("http://p/movie/u/pw/5.mkv", subs={"index": 1, "number": 1, "lang": "eng"}))
        names = os.listdir(b.hls_dir)
        assert "text2.m3u8" in names and not [n for n in names if n.startswith(("text1", "text3"))], names
    finally:
        b.stop()


# -- serving ------------------------------------------------------------------------------

def test_the_address_is_one_the_chromecast_can_reach():
    addr = lan_address()
    assert addr and not addr.startswith("0."), addr


def test_with_a_vpn_on_the_receiver_gets_the_address_it_can_reach(monkeypatch, tmp_path):
    """The way out is the tunnel's then: its address was handed to the TV,
    and the searches for TVs went out there alone."""
    from dopeiptv.providers import castv2, dlna, kodi
    ways = {"8.8.8.8": "10.8.0.2", "192.168.1.20": "192.168.1.10", "127.0.0.1": "127.0.0.1"}
    monkeypatch.setattr(cb, "_way_to", lambda address, _port: ways.get(address, ""))
    monkeypatch.setattr(castv2, "_own_addresses", lambda: ["192.168.1.10", "10.8.0.2"])
    assert lan_address(["192.168.1.20"]) == "192.168.1.10"
    # Not known, no way there, or this computer itself: as it always was.
    for unknown in ((), ["192.0.2.9"], ["127.0.0.1"]):
        assert lan_address(unknown) == "10.8.0.2"
    b = CastBridge()
    try:
        assert b.start("http://p/x.m3u8", ["h264"], receiver="192.168.1.20").startswith("http://192.168.1.10:")
        assert b.slot_url(1).startswith("http://192.168.1.10:")
    finally:
        b.stop()
    film = tmp_path / "film.mp4"
    film.write_bytes(b"x")
    share = dlna.FileShare()
    try:
        assert share.start(str(film), "192.168.1.20").startswith("http://192.168.1.10:")
        assert share.start(str(film)).startswith("http://10.8.0.2:")
    finally:
        share.stop()
    # The searches: out the way they always went, and at home.
    asked: list = []
    monkeypatch.setattr(kodi.mdns, "browse", lambda *_a, **k: asked.append(list(k["ifaces"])) or [])
    kodi.KodiManager().scan(0.1)
    assert asked == [["10.8.0.2", "192.168.1.10"]]
    sent: list = []

    class Sock:
        out = b""

        def setsockopt(self, _level, name, value):
            if name == socket.IP_MULTICAST_IF:
                self.out = value

        def sendto(self, _msg, _addr):
            if self.out == socket.inet_aton("10.8.0.2"):
                raise OSError("no multicast in a tunnel")
            sent.append(self.out)

        def settimeout(self, _s):
            pass

        def recvfrom(self, _n):
            raise socket.timeout

        def close(self):
            pass
    monkeypatch.setattr(dlna.socket, "socket", lambda *_a: Sock())
    dlna.ssdp_search(0.0)
    assert sent and set(sent) == {socket.inet_aton("192.168.1.10")}
    # A router is looked for where the way out is, as before.
    sent.clear()
    dlna.ssdp_search(0.0, targets=("urn:x",))
    assert sent == []


def test_the_stream_is_served_over_http(player):
    """End to end through the real server: the receiver connects, the
    converter starts, and the bytes come out the other side."""
    b = CastBridge()
    try:
        url = b.start("http://p/x.m3u8", ["h264", "eac3"])
        assert not player.runs, "a receiver that never connects costs nothing"
        headers, body = _get(url)
        assert headers["Content-Type"] == "video/mp4" and body == MOOV + b"x" * 2_000_000
    finally:
        b.stop()


def test_a_wrong_address_gets_nothing(player):
    """The path carries a random token: nothing else on the LAN is served."""
    b = CastBridge()
    url = b.start("http://p/x.m3u8", ["h264"])
    try:
        base = url.rsplit("/", 2)[0]
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(f"{base}/nope/stream.mp4", timeout=10)
        assert e.value.code == 404
    finally:
        b.stop()


def test_stopping_takes_the_server_down(player):
    b = CastBridge()
    url = b.start("http://p/x.m3u8", ["h264"])
    b.stop()
    assert b.path is None and b.source is None
    with pytest.raises(OSError):        # URLError is an OSError
        urllib.request.urlopen(url, timeout=5)


def test_a_stream_that_dies_at_once_never_reaches_the_receiver(player, monkeypatch):
    """These panels refuse a stream while they are still counting a connection
    that has just been dropped - and on the pause-and-resume path one always
    is, because the receiver only lets go of the live stream when the archive
    replaces it. Those few bytes used to go straight to the TV, which played
    them and reported IDLE/FINISHED. Nothing is handed over until there is
    enough of it to be sure."""
    monkeypatch.setattr(cb.time, "sleep", lambda s: threading.Event().wait(min(s, 0.01)))
    player.make = [fails("There is nothing to save", after=20_000), mp4()]
    b = CastBridge()
    try:
        _headers, body = _get(b.start("http://p/film.mkv", ["h264"]))
        assert len(player.runs) == 2 and b"yyy" not in body, "not a byte of the failed run"
        # A stream that never starts is refused rather than half-served.
        player.make = [fails("There is nothing to save", after=1)]
        with pytest.raises(urllib.error.HTTPError) as e:
            _get(b.start("http://p/film.mkv", ["h264"]))
        assert e.value.code == 503 and len(player.runs) == 5
        # The same for a playlist, tried once more.
        player.make = [fails("There is nothing to save"), hls(texts=1)]
        _get(b.start("http://p/film.mkv", subs=SWE))
        assert len(player.runs) == 7
    finally:
        b.stop()


def test_a_request_never_spawns_into_a_stream_that_replaced_it(player, monkeypatch):
    """A request that is still retrying belongs to the run it began in: its
    retry would be a second converter on the account's one connection."""
    player.make = [fails("There is nothing to save", after=10)]
    b = CastBridge()
    b.start("http://p/film.mkv", ["h264"])
    swapped = []

    def wait(seconds):
        if seconds >= 6 and not swapped:        # between the attempts, another cast
            swapped.append(1)
            b.start("http://p/other.mkv", ["h264"])
    monkeypatch.setattr(cb.time, "sleep", wait)
    try:
        assert b.first_frames() == (None, None)
        assert swapped and len(player.runs) == 1
    finally:
        b.stop()


def test_a_slow_receiver_never_stalls_the_panel(player):
    """A television takes its stream at the speed it plays it. Passed back up
    the chain, the panel closed a connection nobody was reading. The
    converter writes at its own speed; the receiver still gets everything."""
    took = []

    def make(p):
        for _ in range(16):
            t = time.monotonic()
            p.give(None, b"z" * 65536)
            took.append(time.monotonic() - t)
    player.make = [make]
    b = CastBridge()
    try:
        got = 0
        with urllib.request.urlopen(b.start("http://p/film.mkv"), timeout=30) as r:
            while part := r.read(16384):
                got += len(part)
                time.sleep(0.01)
        assert got == 16 * 65536 and max(took) < 1.0
    finally:
        b.stop()


def test_a_reconnecting_receiver_does_not_start_a_second_converter(player):
    """A Chromecast opens, probes and reopens connections as a matter of
    course: one converter per run of the bridge, everyone reads its spool."""
    player.make = [mp4(200_000, then=30)]
    b = CastBridge()
    try:
        url = b.start("http://p/film.mkv", ["h264"])
        first = urllib.request.urlopen(url, timeout=30)
        assert first.read(4096)
        second = urllib.request.urlopen(url, timeout=30)
        assert second.read(4096) and len(player.runs) == 1
        first.close()               # one leaving does not take the stream with it
        time.sleep(0.4)
        assert second.read(4096) and player.going
        second.close()
    finally:
        b.stop()
    assert not player.going, "the connection is let go with the cast"


def test_a_paused_television_does_not_stop_the_recording(player):
    """A pause is the television stopping reading; play carries on at the
    very next frame, because the converter never stopped."""
    def make(p):
        for i in range(60):
            p.give(None, bytes([i]) * 65536)
            time.sleep(0.02)
    player.make = [make]
    b = CastBridge()
    try:
        r = urllib.request.urlopen(b.start("http://p/film.mkv"), timeout=30)
        spool = b._current[1]
        assert set(r.read(65536)) == {0}
        was = spool.total
        time.sleep(0.8)
        assert spool.total > was + 65536 * 8
        assert set(r.read(65536)) == {1}, "the frame straight after the paused one"
        r.close()
    finally:
        b.stop()


def test_the_recording_costs_a_pause_not_an_evening(tmp_path):
    """What has to be kept is the stretch between the slowest reader and the
    write head - seconds of it while the television plays, and exactly the
    length of a pause while it does not. One growing file answered the wrong
    question: it grew for the whole sending, so a football match would have
    hit the limit around half time without anyone pausing at all.
    """
    from dopeiptv.providers.cast_bridge import _Spool

    sp = _Spool(str(tmp_path / "rec"), cap=10 * _Spool.PIECE)
    rdr, stopping = sp.reader(), threading.Event()

    def keep() -> int:
        return sum(1 for n in os.listdir(tmp_path / "rec"))

    # An evening's watching: written and read, over and over.
    for _ in range(40):
        assert sp.write(b"x" * _Spool.PIECE, stopping)
        while rdr.read(1_000_000):
            pass
    assert sp.total == 40 * _Spool.PIECE, "everything was recorded"
    assert keep() <= 3, f"but only the live end is kept ({keep()} pieces)"

    # A pause: the television stops reading and the recording runs ahead.
    for _ in range(6):
        assert sp.write(b"y" * _Spool.PIECE, stopping)
    assert keep() >= 6, "a pause is what actually takes room"

    # Play again, and it comes back on the very next byte.
    assert set(rdr.read(1_000_000)) == {ord("y")}

    # A pause nobody ever ends waits at the cap rather than filling the disk,
    # and goes on when the television does.
    done = threading.Event()

    def run():
        for _ in range(40):
            assert sp.write(b"z" * _Spool.PIECE, stopping)
        done.set()
    threading.Thread(target=run, daemon=True).start()
    assert not done.wait(1.0) and sp.full and keep() <= 13
    while not done.is_set():
        while rdr.read(4_000_000):
            pass
        time.sleep(0.01)
    # Stopped while it waits, it lets go at once.
    threading.Timer(0.3, stopping.set).start()
    assert not all(sp.write(b"z" * _Spool.PIECE, stopping) for _ in range(40))
    sp.close()


def test_a_pause_is_written_to_disk_and_never_left_behind(tmp_path, monkeypatch, player):
    """Not the system temp folder: on many Linux systems /tmp is tmpfs, which
    is RAM, and a paused broadcast runs to gigabytes. Not the recordings
    folder either - nothing here is a recording anyone asked to keep.

    And nothing survives. It goes when the cast ends, and anything a crash
    left behind goes on the way in: four gigabytes of a fortnight-old pause
    is not a thing to discover.
    """
    monkeypatch.setattr(cb, "default_image_cache_dir", None, raising=False)
    monkeypatch.setattr(cb.Path, "home", staticmethod(lambda: tmp_path))
    monkeypatch.setitem(sys.modules, "dopeiptv.core.workers", None)

    # Something a previous run was killed in the middle of.
    stale = tmp_path / ".cache" / "dopeiptv" / "cast" / "cast-oldrun"
    stale.mkdir(parents=True)
    (stale / "piece00000").write_bytes(b"x" * 1000)
    os.utime(stale, (time.time() - 3600,) * 2)

    folder = cb.cast_cache_dir()
    assert not stale.exists(), "a killed run's leftovers are swept on the way in"
    assert "cache" in folder.lower() or ".cache" in folder
    assert "recording" not in folder.lower()

    player.make = [mp4(200_000, then=20)]
    b = CastBridge()
    try:
        with urllib.request.urlopen(b.start("http://p/film.mkv", ["h264"]), timeout=30) as r:
            assert r.read(4096)
        run = b._tmp
        assert os.path.isdir(run)
        b.stop()
        assert not os.path.exists(run), "the recording goes with the cast"
    finally:
        b.stop()


def test_a_television_that_dropped_out_rejoins_the_recording(tmp_path):
    """Pause a minute, play, pause again - and nothing happened.

    A receiver that lets its connection go during a pause opens a new one on
    play, and every new reader started at the beginning of the recording.
    By then the beginning had been thrown away as watched, so it waited for a
    file that no longer existed, for ever. It has to pick up at the oldest
    piece still on disk - with the fragmented MP4's opening in front of it,
    and skipped forward to where a fragment actually starts.
    """
    from dopeiptv.providers.cast_bridge import _Spool

    go = threading.Event()
    sp = _Spool(str(tmp_path / "rec"), cap=100 * _Spool.PIECE)
    # An opening, then fragments - the shape a fragmented MP4 has.
    sp.write(b"\x00\x00\x00\x18ftypiso5" + b"MOOV" * 100, go)
    for i in range(6):
        sp.write(b"\x00\x00\x00\x10moof" + bytes([65 + i]) * (_Spool.PIECE - 8), go)
    assert sp.init.startswith(b"\x00\x00\x00\x18ftyp")
    assert b"moof" not in sp.init, "the opening stops at the first fragment"

    # Watch most of it, so the early pieces are thrown away.
    first = sp.reader()
    while first.read(1_000_000):
        pass
    sp.write(b"\x00\x00\x00\x10moof" + b"Z" * (_Spool.PIECE - 8), go)
    assert sp.first_kept() > 0, "the watched beginning is gone"

    # The television comes back. It must get the opening and then a fragment
    # boundary - not silence, and not the middle of a fragment.
    again = sp.reader()
    got = b""
    for _ in range(40):
        part = again.read(1_000_000)
        if not part:
            break
        got += part
    assert got.startswith(b"\x00\x00\x00\x18ftyp"), "the opening comes first"
    body = got[len(sp.init):]
    assert body[:8].endswith(b"moof"), "then a fragment, from its start"
    first.close()
    again.close()
    sp.close()


def test_the_hls_files_are_served_with_the_types_the_receiver_needs(player):
    """A Cast receiver fetches the WebVTT rendition cross-origin and drops it
    silently without the CORS header, which looks exactly like a stream that
    has no subtitles at all. And a playlist served as video/mp4 plays
    nothing."""
    player.make = [hls(texts=1)]
    b = CastBridge()
    try:
        url = b.start("http://p/movie/u/pw/5.mkv", subs=SWE)
        base = url.rsplit("/", 1)[0]
        for name, ctype in (("master.m3u8", "application/vnd.apple.mpegurl"), ("main-init.mp4", "video/mp4"),
                            ("main-00000.m4s", "video/iso.segment"), ("text1-00000.vtt", "text/vtt")):
            headers, body = _get(f"{base}/{name}")
            assert headers["Content-Type"] == ctype and headers["Access-Control-Allow-Origin"] == "*" and body, name
        # Only a plain name inside our own folder is ever answered: the
        # bridge listens on the LAN, and anything there can ask it.
        for bad in ("../secret", "sub/dir.ts", ".hidden", "..\\..\\secret", "a\\..\\..\\secret",
                    "master.m3u8%00.ts", "~/.ssh/id_rsa", "a" * 4096 + ".ts"):
            with pytest.raises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(f"{base}/{bad}", timeout=5)
            assert e.value.code == 404, bad
    finally:
        b.stop()


def test_a_requested_name_is_never_joined_onto_a_path(tmp_path):
    """The guard that matters is the lookup, not the pattern.

    A name off the network is compared against a listing of our own folder
    and the entry's own path is what gets opened, so there is no join for a
    separator - "/", "\\", or whatever the next platform invents - to escape
    from. This pins the property directly rather than through the server,
    because it is the property, not the 404, that makes the server safe.
    """
    from dopeiptv.providers.cast_bridge import _hls_file

    (tmp_path / "hls").mkdir()
    folder = str(tmp_path / "hls")
    (tmp_path / "hls" / "v0.ts").write_bytes(b"\x47" * 188)
    (tmp_path / "secret").write_text("not yours")

    assert _hls_file(folder, "v0.ts") == os.path.join(folder, "v0.ts")

    # Nothing that is not a plain entry of that folder resolves at all, and
    # a directory is not a file to be served either.
    for bad in ("../secret", "..\\secret", "secret", "", ".", "..",
                "v0.ts/", os.path.join(folder, "v0.ts")):
        assert _hls_file(folder, bad) is None, bad

    # No folder yet, or one that has gone away, is a miss and not a crash -
    # a cast can be stopped while a segment request is still in flight.
    assert _hls_file(None, "v0.ts") is None
    assert _hls_file(str(tmp_path / "gone"), "v0.ts") is None


def test_the_subtitle_log_says_it_once(player, caplog):
    """That the receiver reads the subtitles at all is worth a line, since
    nothing else on this side can tell; one per segment is not."""
    player.make = [hls(texts=1)]
    b = CastBridge()
    with caplog.at_level("INFO"):
        try:
            base = b.start("http://p/movie/u/pw/5.mkv", subs=SWE).rsplit("/", 1)[0]
            _get(f"{base}/master.m3u8")
            for n in range(4):
                _get(f"{base}/text1-{n:05d}.vtt")
        finally:
            b.stop()
    said = [r.getMessage() for r in caplog.records if "reading the subtitles" in r.getMessage()]
    assert len(said) == 1 and "text1-00000.vtt" in said[0]
    assert b.said_subs is False, "a new cast is a new question"
    assert "u/pw" not in caplog.text


def test_a_new_run_waits_for_the_provider_to_forget_the_last_one(player):
    """A panel counts a session for a moment after the socket closes, and
    this account allows one. A first cast waits for nothing: no connection
    was ever opened."""
    b = CastBridge()
    try:
        b.start("http://p/movie/u/pw/5.mkv")
        began = time.monotonic()
        assert b.spawn() is not None and time.monotonic() - began < 0.5
        b.start("http://p/movie/u/pw/5.mkv")
        began = time.monotonic()
        assert b.spawn() is not None
        assert 1.0 < time.monotonic() - began < b.SETTLE_AFTER_STOP + 1
    finally:
        b.stop()


def test_a_converter_started_during_the_handover_is_not_left_behind(player):
    """A receiver request can land between one run being torn down and the
    next being set up: it holds the account's connection, and counted as
    "this run already has a converter"."""
    b = CastBridge()
    killed = []
    b.kill = killed.append
    try:
        b.start("http://p/movie/u/pw/5.mkv", subs=SWE)
        stray = object()
        b._procs.append(stray)
        b.start("http://p/movie/u/pw/5.mkv", subs=SWE)
        assert killed == [stray] and b._procs == []
    finally:
        b.stop()


def test_the_television_is_given_a_head_start(player, monkeypatch):
    """Handing the playlist over at the first segment starts the receiver at
    the very edge of what has been made, and it then races the converter."""
    gate = threading.Event()

    def make(p):
        give, seen = p.give, []

        def slow(name, data):
            if name == "main-00001.m4s":
                gate.wait(10)
            seen.append(name)
            give(name, data)
        p.give = slow
        hls(4, texts=1)(p)
    player.make = [make]
    b = CastBridge()
    try:
        url = b.start("http://p/movie/u/pw/5.mkv", subs=SWE)
        got = []
        t = threading.Thread(target=lambda: got.append(_get(url)), daemon=True)
        t.start()
        t.join(0.6)
        assert not got, "one segment is not enough to start on"
        gate.set()
        t.join(5)
        # Three segments, or as many seconds as three are: these are longer.
        assert got and b.hls_started and b.folder.count > 1
        assert b.folder.count >= b.HLS_LEAD or b.folder.seconds >= b.HLS_LEAD * cb.HLS_SEGMENT
        assert b.hls_ready("main-00000.m4s") is True and b.hls_ready("main-00099.m4s") is False
        # Out of time: hand over what there is. A short lead is a stutter,
        # no playlist at all is a dead cast.
        gate.clear()
        monkeypatch.setattr(CastBridge, "HLS_WAIT", 0.4)
        monkeypatch.setattr(CastBridge, "SETTLE_AFTER_STOP", 0.0)
        assert _get(b.start("http://p/movie/u/pw/5.mkv", subs=SWE))[1].startswith(b"#EXTM3U")
    finally:
        gate.set()
        b.stop()


def test_a_film_is_not_made_faster_than_somebody_might_see_it(player):
    """The converter waits while the cap's worth lies ahead of the TV."""
    player.make = [hls(40, texts=1)]
    b = CastBridge()
    b.cap = 1000                                # five of the stand-in's segments
    try:
        url = b.start("http://p/movie/u/pw/5.mkv", subs=SWE)
        _get(url)
        time.sleep(0.3)
        held = b.folder.count
        assert held <= 6 and not b.folder.ended
        _get(url.rsplit("/", 1)[0] + f"/main-{held - 1:05d}.m4s")
        time.sleep(0.5)
        assert held < b.folder.count <= 2 * held + 1
    finally:
        began = time.monotonic()
        b.stop()
        assert time.monotonic() - began < 1.5, "a run that waits is stopped at once"


def test_what_a_stream_holds_comes_from_the_player(player, caplog):
    from types import SimpleNamespace as Row

    def row(kind, codec, lang=b"", text=-1, name=b"", described=0):
        return Row(kind=kind, codec=codec, language=lang, name=name, text_number=text, is_default=0, described=described,
                   channels=2, width=0, height=1080 if kind == 0 else 0, rate=25.0)
    player.contents.seconds = 5400.0
    player.rows = [row(0, b"H264"), row(1, b"E-AC-3", b"eng"), row(1, b"AAC", b"swe", described=1),
                   row(2, b"DVB", b"swe"), row(2, b"Teletext", b"swe", 0, b"199"), row(2, b"SRT", b"fin", 1)]
    with caplog.at_level("INFO"):
        found = cb.probe_tracks("http://p/movie/u/pw/5.mkv")
    assert (found["video"], found["height"], found["fps"], found["duration"]) == ("h264", 1080, 25.0, 5400.0)
    assert [(t["index"], t["codec"], t["lang"], t["described"]) for t in found["audio"]] == [
        (0, "eac3", "eng", False), (1, "aac", "swe", True)]
    assert [(t["index"], t["number"], t["codec"]) for t in found["subtitle"]] == [
        (0, -1, "dvb_subtitle"), (1, 0, "dvb_teletext"), (2, 1, "subrip")]
    address, options = player.looked[0]
    assert "u/pw" not in address and options["proxy"] and "u/pw" not in caplog.text


def test_without_the_player_there_is_no_converter_and_no_choice(monkeypatch):
    monkeypatch.setitem(sys.modules, "dopeplayer", None)
    assert CastBridge.available() is False
    assert cb.probe_tracks("http://p/x.mkv") == cast_player.empty()


def test_only_the_receiver_is_served(player):
    """The stream's address travels to the TV over plain http: anyone else
    on the network who saw it gets nothing - no stream, no converter."""
    import http.client
    from dopeiptv.providers import cast_bridge
    from dopeiptv.providers.cast_bridge import receiver_addresses
    assert receiver_addresses("") == frozenset()
    assert receiver_addresses("192.168.1.40") == {"192.168.1.40"}
    assert receiver_addresses("[fe80::1%eth0]") == {"fe80::1"}
    assert receiver_addresses("::ffff:192.168.1.40") == {"192.168.1.40"}
    assert receiver_addresses("no-such-name.invalid") == frozenset()
    b = CastBridge()
    try:
        b.start("http://p/x.m3u8", ["h264"], receiver="192.168.1.40")
        assert b.peers == {"192.168.1.40"}
        port = b._server.server_address[1]
        for method in ("GET", "HEAD"):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c.request(method, b.path)
            r = c.getresponse()
            r.read()
            c.close()
            assert r.status == 403, method
        assert not b._procs, "no converter for a stranger"
        # The receiver itself (here: this computer) gets past the door.
        b.start("http://p/x.m3u8", ["h264"], receiver="127.0.0.1")
        port = b._server.server_address[1]
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.request("HEAD", b.path)
        r = c.getresponse()
        r.read()
        c.close()
        assert r.status == 200
        # Not known: the token alone, as before.
        b.start("http://p/x.m3u8", ["h264"])
        assert b.peers == frozenset()
    finally:
        b.stop()
    assert "receiver=_host_of(self.active)" in open(cast_bridge.__file__.replace("cast_bridge", "chromecast")).read()


def test_without_the_receivers_address_the_first_that_asks_is_the_one(player):
    import http.client
    b = CastBridge()
    try:
        b.start("http://p/x.m3u8", ["h264"])
        assert b.peers == frozenset()
        port = b._server.server_address[1]

        def head(path, source=None):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5, source_address=source)
            c.request("HEAD", path)
            r = c.getresponse()
            r.read()
            c.close()
            return r.status
        assert head("/other") == 404 and b.peers == frozenset(), "a wrong address binds nothing"
        assert head(b.path) == 200 and b.peers == {"127.0.0.1"}
        try:
            other = head(b.path, ("127.0.0.2", 0))
        except OSError:
            pytest.skip("no second loopback address here")
        assert other == 403, "anyone else who saw the address gets nothing"
    finally:
        b.stop()


def test_the_players_words_name_no_address():
    from dopeiptv.providers.cast_player import _no_address
    assert _no_address("rtsp://u:pw@cam.example/x?t=1: the server answered 404") == "the stream: the server answered 404"
    assert _no_address("Mpeg2Video can't be saved in HLS") == "Mpeg2Video can't be saved in HLS"
def test_a_running_casts_files_are_never_swept(tmp_path, monkeypatch):
    """Another copy of the app, or an AirPlay start in this one, swept the
    files a Chromecast was playing from."""
    import subprocess

    from dopeiptv.core import run_folder, workers
    from dopeiptv.providers import airplay_bridge as ab
    from dopeiptv.providers import cast_bridge as cb

    monkeypatch.setattr(workers, "default_image_cache_dir", lambda _name: tmp_path)
    other = subprocess.Popen(
        [sys.executable, "-c", "import sys, time; from dopeiptv.core import run_folder; "
         "print(run_folder.make(sys.argv[1], 'cast-'), flush=True); time.sleep(60)", str(tmp_path)],
        stdout=subprocess.PIPE, text=True, cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    try:
        theirs = tmp_path / os.path.basename(other.stdout.readline().strip())
        mine = cb.CastBridge()._tmpdir()
        old = tmp_path / "cast-q1w2e3r4"          # a version before the folder was locked
        old.mkdir()
        past = time.time() - 3600.0
        for path in (theirs / run_folder.LOCK, theirs, old):
            os.utime(path, (past, past))
        cb.cast_cache_dir()
        ab._cache_dir()
        assert os.path.isdir(mine) and theirs.is_dir() and not old.exists()
    finally:
        other.kill()
        other.wait()
    for path in (theirs / run_folder.LOCK, theirs):
        os.utime(path, (past, past))
    cb.cast_cache_dir()
    assert not theirs.exists(), "a copy that is gone leaves nothing behind"
