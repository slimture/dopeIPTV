"""Subtitles to an Apple TV: what the bridge (providers/airplay_bridge.py)
makes of a real clip with the app's own player - the text at its times, also
from a position, a picture drawn in - and what the macOS side
(services/airplay_macos.py) does with the one chosen, through the stand-ins
of test_airplay.py."""
import re
import shutil
import struct
import subprocess
import threading
import time
import types
import urllib.error
import urllib.request

import pytest

from dopeiptv.i18n import LocalizedError
from dopeiptv.providers import airplay_bridge as ab, cast_player
from tests import test_airplay as ta
from tests.stand_in_player import hls, stand_in

player = pytest.fixture(stand_in)
macos, qapp = ta.macos, ta.qapp

SRT = """1
00:00:01,000 --> 00:00:03,000
{0} one

2
00:00:05,000 --> 00:00:08,500
{0} two

3
00:00:13,000 --> 00:00:14,000
{0} three

4
00:00:21,000 --> 00:00:22,000
{0} four
"""


# -- a real clip through the app's own player --------------------------------------

def _pgs(shows):
    """A PGS subtitle: a white 160x40 block at (80, 60) of a 320x180 picture
    from and to each pair of seconds in *shows*."""
    out = b""

    def add(at, kind, data=b""):
        nonlocal out
        out += b"PG" + struct.pack(">IIBH", int(at * 90000), 0, kind, len(data)) + data
    window = struct.pack(">BBHHHH", 1, 0, 80, 60, 160, 40)
    # Nothing, at zero: ffmpeg counts a file's times from its first one.
    add(0, 0x16, struct.pack(">HHB", 320, 180, 0x10) + struct.pack(">HBBBB", 99, 0x80, 0, 0, 0))
    add(0, 0x80)
    pixels = (b"\x00\xc0\xa0\x01" + b"\x00\x00") * 40
    for n, (start, end) in enumerate(shows):
        size = struct.pack(">HHB", 320, 180, 0x10)
        add(start, 0x16, size + struct.pack(">HBBBB", 2 * n, 0x80, 0, 0, 1) + struct.pack(">HBBHH", 0, 0, 0, 80, 60))
        add(start, 0x17, window)
        add(start, 0x14, b"\x00\x00" + bytes((1, 235, 128, 128, 255)))
        add(start, 0x15, struct.pack(">HBB", 0, 0, 0xC0) + (len(pixels) + 4).to_bytes(3, "big")
            + struct.pack(">HH", 160, 40) + pixels)
        add(start, 0x80)
        add(end, 0x16, size + struct.pack(">HBBBB", 2 * n + 1, 0, 0, 0, 0))
        add(end, 0x17, window)
        add(end, 0x80)
    return out


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    """24 s of black with a tone: English and Swedish text, the second one
    marked as forced, and a subtitle that is a picture."""
    if not shutil.which("ffmpeg"):
        pytest.skip("no ffmpeg to make a clip with")
    if not cast_player.available():
        pytest.skip("the player is not built here")
    at = tmp_path_factory.mktemp("clip")
    for lang in ("eng", "swe"):
        (at / f"{lang}.srt").write_text(SRT.format(lang), encoding="utf-8")
    (at / "p.sup").write_bytes(_pgs([(2, 4), (14, 16)]))
    made = subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=black:s=320x180:r=25:d=24",
         "-f", "lavfi", "-i", "sine=d=24", "-i", at / "eng.srt", "-i", at / "swe.srt", "-i", at / "p.sup",
         "-map", "0", "-map", "1", "-map", "2", "-map", "3", "-map", "4", "-c:v", "libx264", "-g", "50",
         "-c:a", "aac", "-c:s:0", "srt", "-c:s:1", "ass", "-c:s:2", "copy",
         "-metadata:s:s:0", "language=eng", "-metadata:s:s:1", "language=swe",
         "-metadata:s:s:1", "title=Svenska", "-disposition:s:1", "forced", at / "clip.mkv"],
        capture_output=True, timeout=120)
    if made.returncode:
        pytest.skip(f"ffmpeg could not make the clip: {made.stderr[-300:]!r}")
    return str(at / "clip.mkv")


@pytest.fixture
def bridge():
    b = ab.AirPlayBridge()
    yield b
    b.stop()


def _start(b, clip, sub, start=0.0):
    """The bridge serving *clip* with its subtitle number *sub*, all of it
    made; the subtitle as it was listed."""
    held = ab.probe(clip)
    subs = None if sub is None else held["tracks"]["subtitle"][sub]
    p = ab.refine(ab.plan("", clip, ["h264", "aac"], subs=subs), held)
    b.start(p, start, subs=subs)
    assert b.wait_ready(30), b.error
    assert b._proc.wait(60) == 0, b.error
    return subs


def _get(b, name):
    with urllib.request.urlopen(b.url.replace(ab.PLAYLIST, name), timeout=10) as r:
        return r.headers["Content-Type"], r.read()


def _seconds(stamp):
    h, m, s = stamp.split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def _cues(b, listed):
    """What a player shows of the subtitle's playlist: (from, to, text), in
    seconds from the picture's first moment. The map says which MPEG time the
    text's own zero is; the picture's first time is in its first segment."""
    first = _first_picture(b)
    got = set()
    for name in [line for line in listed.splitlines() if line and not line.startswith("#")]:
        kind, body = _get(b, name)
        assert kind == "text/vtt"
        text = body.decode()
        head = re.match(r"WEBVTT\nX-TIMESTAMP-MAP=MPEGTS:(\d+),LOCAL:([\d:.]+)\n\n", text)
        zero = int(head[1]) / 90000 - _seconds(head[2]) - first
        for a, z, words in re.findall(r"([\d:.]+) --> ([\d:.]+)[^\n]*\n(.+)", text):
            got.add((round(zero + _seconds(a), 2), round(zero + _seconds(z), 2), words))
    return sorted(got)


def _first_picture(b):
    """The time of the picture's first frame, as its segments carry it."""
    data = _get(b, "main-init.mp4")[1] + _get(b, "main-00000.m4s")[1]
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "packet=pts_time",
                          "-of", "csv=p=0", "-"], input=data, capture_output=True, timeout=60).stdout
    return min(float(line.strip(",")) for line in out.decode().split())


@pytest.mark.skipif(not shutil.which("ffprobe"), reason="no ffprobe")
@pytest.mark.parametrize("start,shown", [
    (0.0, [(1.0, 3.0, "one"), (5.0, 8.5, "two"), (13.0, 14.0, "three"), (21.0, 22.0, "four")]),
    # From a position: the picture begins at the key frame at 10 s.
    (11.0, [(3.0, 4.0, "three"), (11.0, 12.0, "four")])])
def test_the_text_comes_at_its_time_from_the_start_and_from_a_position(clip, bridge, start, shown):
    _start(bridge, clip, 1, start)
    kind, body = _get(bridge, ab.PLAYLIST)
    assert kind == "application/vnd.apple.mpegurl"
    entry = [line for line in body.decode().splitlines() if "TYPE=SUBTITLES" in line]
    # The one chosen alone, asked to be shown; its language as HLS says it,
    # and never as a forced one, which the Apple TV's menu leaves out.
    assert len(entry) == 1, entry
    for part in ('NAME="Svenska"', 'LANGUAGE="sv"', "DEFAULT=YES", "AUTOSELECT=YES", "FORCED=NO", 'URI="text2.m3u8"'):
        assert part in entry[0], entry
    assert "FORCED=YES" not in entry[0]
    assert re.search(r'#EXT-X-STREAM-INF:.*SUBTITLES="text"', body.decode())
    picture, text = (_get(bridge, n)[1].decode() for n in ("main.m3u8", "text2.m3u8"))
    assert _cues(bridge, text) == [(a, z, f"swe {words}") for a, z, words in shown]
    # Piece for piece as long as the picture's, under the same longest.
    for line in (r"#EXTINF:.*", r"#EXT-X-TARGETDURATION:.*", r"#EXT-X-MEDIA-SEQUENCE:.*", r"#EXT-X-ENDLIST"):
        assert re.findall(line, picture) == re.findall(line, text) != []
    # Nothing of the one not chosen is kept, nor served.
    with pytest.raises(urllib.error.HTTPError):
        _get(bridge, "text1.m3u8")


def test_without_a_subtitle_the_playlist_names_none(clip, bridge):
    _start(bridge, clip, None)
    body = _get(bridge, ab.PLAYLIST)[1]
    assert b"SUBTITLES" not in body and b"main.m3u8" in body
    assert bridge.plan.video == "copy" and bridge.plan.picture is None


@pytest.mark.skipif(not shutil.which("ffprobe"), reason="no ffprobe")
def test_a_subtitle_that_is_a_picture_is_drawn_in(clip, bridge):
    subs = _start(bridge, clip, 2)
    assert ab.is_picture(subs) and bridge.plan.burn == 2 and bridge.plan.picture.always
    assert b"SUBTITLES" not in _get(bridge, ab.PLAYLIST)[1]
    names = re.findall(r"^main-\d+\.m4s$", _get(bridge, "main.m3u8")[1].decode(), re.M)
    data = _get(bridge, "main-init.mp4")[1] + b"".join(_get(bridge, n)[1] for n in names)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", "-", "-vf", "fps=2,crop=2:2:160:80", "-pix_fmt", "gray",
                          "-f", "rawvideo", "-"], input=data, capture_output=True, timeout=60).stdout
    bright = [n / 2 for n in range(len(raw) // 4) if raw[n * 4] > 128]
    assert bright and all(1.5 <= t <= 4.5 or 13.5 <= t <= 16.5 for t in bright), bright
    assert any(2.5 <= t <= 3.5 for t in bright) and any(14.5 <= t <= 15.5 for t in bright), bright


# -- the plan --------------------------------------------------------------------------

TEXT = {"index": 1, "number": 1, "codec": "subrip", "lang": "eng"}
PICTURE = {"index": 0, "number": -1, "codec": "dvb_subtitle", "lang": "swe"}


def test_a_subtitle_takes_even_a_direct_stream_through_the_bridge():
    for url in ("http://p/live/u/pw/1.m3u8", "http://p/movie/u/pw/7.mp4"):
        assert ab.plan(url, url, ["h264", "aac"]).direct
        p = ab.plan(url, url, ["h264", "aac"], subs=TEXT)
        assert not p.direct and (p.video, p.audio, p.burn) == ("copy", "copy", None) and p.picture is None
        p = ab.plan(url, url, ["h264", "aac"], subs=PICTURE)
        assert not p.direct and p.video == "h264" and p.picture.burn == 0
        p = ab.refine(p, {"video": "h264", "audio": ["aac"]})
        assert p.video == "h264" and p.picture.burn == 0


def test_no_subtitle_rides_along_a_feed(player):
    from dopeiptv.providers import cast_feed
    player.make = [hls(texts=2, then=60, end=False)]
    b = ab.AirPlayBridge()
    try:
        feed = cast_feed.Feed(lambda m: ("http://127.0.0.1:9/t/1.ts", 0.0, m), 100.0, clock=lambda: 0.0)
        b.start(ab.plan("", "http://p/live/u/pw/1.ts", ["h264", "aac"], live=True), feed=feed, subs=TEXT)
        assert b.wait_ready(5)
        assert b"SUBTITLES" not in _get(b, ab.PLAYLIST)[1]
    finally:
        b.stop()


# -- the macOS side -------------------------------------------------------------------

@pytest.fixture
def tv(qapp, macos, player, monkeypatch):
    """An Apple TV that plays, and what happened in what order."""
    am, _center = macos
    player.make = [hls(texts=2, then=60, end=False)]
    monkeypatch.setattr(am, "SETTLE_S", 0.002)
    monkeypatch.setattr(am, "ZAP_SETTLE_S", 0.001)
    order = []
    monkeypatch.setattr(am, "time", types.SimpleNamespace(
        monotonic=time.monotonic, time=time.time,
        sleep=lambda s: (order.append("wait" if s == am.ZAP_SETTLE_S else "rest"), time.sleep(s))))
    monkeypatch.setattr(ta._Player, "pause", lambda self: (order.append("pause"), setattr(self, "_rate", 0.0)))
    swap = ta._Player.replaceCurrentItemWithPlayerItem_
    monkeypatch.setattr(ta._Player, "replaceCurrentItemWithPlayerItem_", lambda self, item: (
        order.append("taken out" if item is None else "opened"), swap(self, item)))
    found = {"video": "h264", "audio": ["aac"], "duration": 5400.0,
             "tracks": {"audio": [{"index": 0, "codec": "aac"}], "subtitle": [PICTURE, dict(TEXT)]}}
    monkeypatch.setattr(am.ab, "probe", lambda *a, **k: (order.append("probe"), found)[1])
    rx = am.AirPlayReceiver()
    kind = {"kind": "movie"}
    rx.context = lambda: kind
    real = rx.bridge.start
    monkeypatch.setattr(rx.bridge, "start", lambda *a, **k: (order.append("bridge"), real(*a, **k))[1])

    def cast(url, codecs=("h264", "aac"), **more):
        out = {}

        def run():
            try:
                rx.cast(am.NAME, url, "Film", list(codecs), **more)
            except Exception as e:
                out["error"] = e
        order.clear()
        t = threading.Thread(target=run)
        t.start()
        while t.is_alive():
            ta._pump(qapp, 0.02)
        if "error" in out:
            raise out["error"]
        return rx

    yield types.SimpleNamespace(am=am, rx=rx, cast=cast, order=order, kind=kind, found=found)
    rx.stop()
    ta._pump(qapp)


FILM = "http://p/movie/u/pw/7.mp4"


def test_on_and_off_while_casting_with_one_connection_at_a_time(tv, player):
    rx = tv.cast(FILM)
    p = ta._Player.made[-1]
    assert not rx.bridged() and p.item.url == FILM and tv.order.count("bridge") == 0
    # On: the TV's own reading of the file ends, the provider has its moment,
    # and only then the converter asks - from where the TV was.
    tv.cast(FILM, subs=dict(TEXT), start=600.0)
    assert tv.order.index("taken out") < tv.order.index("wait") < tv.order.index("bridge") < tv.order.index("opened")
    assert rx.bridged() and p.item.url == rx.bridge.url and player.runs[-1].start == 600.0
    master = _get(rx.bridge, ab.PLAYLIST)[1].decode()
    assert master.count("TYPE=SUBTITLES") == 1 and 'LANGUAGE="en"' in master and "DEFAULT=YES" in master
    # The other one: the converter goes first.
    first = rx.bridge._proc
    tv.cast(FILM, subs=dict(PICTURE), start=700.0)
    assert first.poll() is not None and tv.order.index("wait") < tv.order.index("bridge")
    assert rx.plan.burn == 0 and player.runs[-1].options["record-burn-text"] == 0
    # Off: as it was without one - the file itself, once the converter let go.
    last = rx.bridge._proc
    tv.cast(FILM, start=800.0)
    assert last.poll() is not None and "bridge" not in tv.order
    assert tv.order.index("wait") < tv.order.index("opened")
    assert not rx.bridged() and p.item.url == FILM and not rx.bridge.hls
    assert len(ta._Player.made) == 1 and len(ta._NSPanel.made) == 1


def test_a_channel_is_paused_not_taken_out(tv):
    tv.kind["kind"] = "live"
    url = "http://p/live/u/pw/1.m3u8"
    tv.cast(url)
    rx = tv.cast(url, subs=dict(TEXT))
    assert "taken out" not in tv.order
    assert tv.order.index("pause") < tv.order.index("wait") < tv.order.index("bridge")
    assert rx.bridged() and rx.plan.live


def test_a_remembered_subtitle_is_looked_up_in_the_stream(tv):
    rx = tv.cast(FILM, codecs=(), subs={"index": 1})
    assert tv.order.count("probe") == 1 and rx.bridged() and rx.plan.burn is None
    assert rx.carried() == {"tracks": tv.found["tracks"], "subs": TEXT, "audio": None}
    # One the film does not have: the film goes as it would without.
    other = FILM.replace("7", "8")
    rx = tv.cast(other, codecs=(), subs={"index": 5})
    assert not rx.bridged() and rx.carried()["subs"] is None
    assert rx.carried()["tracks"]["subtitle"][1] == TEXT
    # What a seek sends again keeps the subtitle.
    tv.cast(FILM, codecs=(), subs={"index": 1}, start=600.0)
    assert rx._req["subs"] == TEXT


def test_a_jump_in_the_film_on_the_tv_asks_the_provider_for_the_film_alone(tv, player):
    """Every jump looked the whole film over anew, beside the converter still
    reading it, and gave the provider two seconds it did not need."""
    rx = tv.cast(FILM, codecs=(), subs={"index": 1})
    for at, subs in ((600.0, dict(TEXT)), (900.0, dict(PICTURE)), (1200.0, {"index": 1})):
        last = rx.bridge._proc
        tv.cast(FILM, codecs=(), subs=subs, start=at)
        assert last.poll() is not None and "probe" not in tv.order and "rest" not in tv.order
        assert rx.bridged() and player.runs[-1].start == at
        assert rx.plan.video == ("copy" if subs != PICTURE else rx.plan.video)
        assert rx.carried()["tracks"] == tv.found["tracks"]
    # Another film is looked into.
    tv.cast(FILM.replace("7", "8"), codecs=(), subs={"index": 1})
    assert tv.order.count("probe") == 1


def test_the_next_film_begins_in_the_person_s_language(tv):
    """A film or an episode started while the Apple TV plays another: its
    subtitle is chosen from what is in it, in one look."""
    rx, asked = tv.cast(FILM.replace("7", "6")), []

    def choose(found):
        asked.append([t["lang"] for t in found.get("subtitle") or []])
        return {"index": 1, "codec": "aac"}, TEXT

    tv.cast(FILM, codecs=(), subs={"index": None, "choose": choose}, settle=True)
    assert asked == [["swe", "eng"]] and tv.order.count("probe") == 1 and rx.bridged()
    assert tv.order.index("wait") < tv.order.index("probe") < tv.order.index("bridge")
    assert rx.carried()["subs"] == TEXT and rx.carried()["audio"]["index"] == 1 and rx._req["track"] == 1
    # None in the language: the film as it is.
    tv.cast(FILM.replace("7", "8"), codecs=(), subs={"index": None, "choose": lambda f: (None, None)})
    assert not rx.bridged() and rx.carried()["subs"] is None and tv.order.count("probe") == 1


def test_a_picture_nothing_can_draw_in(tv, player):
    """Asked for: refused with why, and what the TV shows goes on. Only
    remembered: the film goes without it."""
    rx = tv.cast(FILM)
    player.coder = False
    with pytest.raises(LocalizedError) as said:
        tv.cast(FILM, subs=dict(PICTURE))
    assert said.value.key == "cast_err_picture_subs"
    assert tv.order == [] and ta._Player.made[-1].item.url == FILM and not rx.bridge.hls
    rx = tv.cast(FILM, codecs=(), subs={"index": 0})
    assert not rx.bridged() and rx.carried()["subs"] is None


class _Asset:
    """An item's subtitles as AVFoundation offers them."""

    def __init__(self, kinds):
        self.offered = [types.SimpleNamespace(mediaType=lambda k=k: k) for k in kinds]

    def mediaSelectionGroupForMediaCharacteristic_(self, what):
        assert what == "legible"
        return types.SimpleNamespace(options=lambda: self.offered)


def test_the_subtitle_is_picked_in_the_player_once(tv, monkeypatch):
    import sys
    monkeypatch.setattr(sys.modules["AVFoundation"], "AVMediaCharacteristicLegible", "legible", raising=False)
    picked, asset = [], _Asset(["clcp", "sbtl"])
    monkeypatch.setattr(ta._Item, "asset", lambda self: asset, raising=False)
    monkeypatch.setattr(ta._Item, "selectMediaOption_inMediaSelectionGroup_",
                        lambda self, option, _group: picked.append(option.mediaType()), raising=False)
    rx = tv.cast(FILM, subs=dict(TEXT))
    item = ta._Player.made[-1].item
    item._status = 0
    picked.clear()
    rx._to_show = True
    rx._sync()
    assert picked == []                     # not loaded yet
    item._status = 1
    rx._sync()
    rx._sync()                              # turned off on the TV, it stays off
    assert picked == ["sbtl"]
    # No subtitle, or one drawn in: nothing is picked.
    for subs in (None, dict(PICTURE)):
        picked.clear()
        tv.cast(FILM, subs=subs)
        rx._sync()
        assert picked == [], subs


def test_where_avfoundation_cannot_be_asked_the_cast_goes_on(tv):
    rx = tv.cast(FILM, subs=dict(TEXT))
    rx._to_show = True
    rx._sync()                              # the stand-in item has no asset at all
    assert rx.bridged() and rx.active == tv.am.NAME and not rx._to_show
