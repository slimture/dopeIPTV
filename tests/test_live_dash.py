"""A YouTube live stream above 1080p (core/live_dash.py): which picture and
sound, what a piece's start says, the list, and the server that gives it."""
from __future__ import annotations

import json
import random
import subprocess
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

import pytest

from dopeiptv.core import live_dash as ld
from dopeiptv.core import ytdlp

PAGE = "https://www.youtube.com/watch?v=x"
HLS = "https://manifest.googlevideo.com/api/manifest/hls_playlist/id/x/index.m3u8"
AT = "https://rr1---sn-a.googlevideo.com/videoplayback?itag="


def fmt(itag, height=None, vcodec="none", acodec="none", box="webm_dash", **more):
    return {"format_id": str(itag), "url": f"{AT}{itag}&sig=A$b", "protocol": "https",
            "height": height, "width": height and height * 16 // 9, "vcodec": vcodec,
            "acodec": acodec, "container": box, "tbr": 100.0 + itag, "fps": 30 if height else None,
            "dynamic_range": "SDR" if height else None,
            "http_headers": {"User-Agent": "UA"}, **more}


SOUND = fmt(140, acodec="mp4a.40.2", box="m4a_dash")
INFO = {"is_live": True, "formats": [
    fmt(139, acodec="mp4a.40.5", box="m4a_dash"), SOUND,
    fmt(137, 1080, "avc1.640028", box="mp4_dash"), fmt(271, 1440, "vp9"), fmt(313, 2160, "vp9")]}

WEBM = (b"\x1a\x45\xdf\xa3" + b"\0" * 40 + b"Target-Duration-Us: 5000000\r\n" + b"\x1f\x43\xb6\x75"
        + b"\x01" + b"\xff" * 7 + b"\xe7\x88" + (25406700751).to_bytes(8, "big") + b"\xa3" * 90)
MP4 = (b"\0\0\0\x18ftypdash" + b"\0" * 20 + b"mdhd" + b"\0" * 12 + (44100).to_bytes(4, "big")
       + b"\0" * 30 + b"tfdt\x01\0\0\0" + round(25406700.7 * 44100).to_bytes(8, "big") + b"\0" * 40)


class Answer:
    status_code = 200

    def __init__(self, data, newest="1000"):
        self.data, self.headers = data, {"X-Head-Seqnum": newest}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def iter_content(self, n):
        yield self.data


def getting(asked=None, webm=WEBM, mp4=MP4, newest="1000"):
    def get(url, **kw):
        if asked is not None:
            asked.append(url)
        return Answer(mp4 if "itag=140" in url else webm, newest)
    return get


@pytest.fixture(autouse=True)
def nothing_kept(monkeypatch):
    for name in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    ld._kept.clear()
    yield
    ld._kept.clear()


def test_the_largest_picture_asked_for_and_the_best_sound():
    assert [f["format_id"] for f in ld.pick(INFO, 2160)] == ["313", "140"]
    assert ld.pick(INFO, 1440)[0]["format_id"] == "271"
    with pytest.raises(ld.NoList):
        ld.pick(INFO, 1080)
    hdr = fmt(337, 2160, "vp09.02.51.10", dynamic_range="HLG", fps=60)
    more = {"formats": [*INFO["formats"], hdr]}
    assert ld.pick(more, 2160)[0]["format_id"] == "313"
    assert ld.pick(more, 2160, hdr=True)[0]["format_id"] == "337"


@pytest.mark.parametrize("change", [
    {"url": "http://rr1---sn-a.googlevideo.com/videoplayback?a"}, {"url": "https://192.168.1.1/a"},
    {"url": "https://googlevideo.com.example/a"}, {"vcodec": 'vp9" x="'}, {"container": "mkv"},
    {"protocol": "m3u8_native"}, {"height": "2160"}, {"height": float("nan")}, {"url": None}])
def test_nothing_but_youtubes_own_pieces(change):
    with pytest.raises(ld.NoList):
        ld.pick({"formats": [SOUND, {**fmt(313, 2160, "vp9"), **change}]}, 2160)


def test_when_a_piece_begins():
    assert ld.begins(WEBM) == pytest.approx(25406700.751)
    assert ld.begins(MP4) == pytest.approx(25406700.7, abs=0.001)
    for bad in (b"", WEBM[:60], MP4[:60], b"<html>", b"\x1a\x45\xdf\xa3\x1f\x43\xb6\x75"):
        with pytest.raises(ld.NoList):
            ld.begins(bad)


def test_the_list_counts_on_from_a_few_pieces_back():
    asked: list = []
    text, lines = ld.write(INFO, 2160, get=getting(asked), now=lambda: 1_000_000.0)
    assert lines == 2160 and len(asked) == 3
    assert "&sq=" not in asked[0] and all(u.endswith("&sq=994") for u in asked[1:])
    ns = "{urn:mpeg:dash:schema:mpd:2011}"
    root = ET.fromstring(text)
    assert root.get("availabilityStartTime") == "1970-01-12T13:46:05Z"      # 7 pieces of 5 s back
    pieces = list(root.iter(f"{ns}SegmentTemplate"))
    assert [p.get("media") for p in pieces] == [
        f"{AT}313&sig=A$$b&sq=$Number$", f"{AT}140&sig=A$$b&sq=$Number$"]
    assert {(p.get("startNumber"), p.get("duration")) for p in pieces} == {("994", "5000")}
    assert [p.get("presentationTimeOffset") for p in pieces] == ["25406700751", "25406700700"]
    assert [r.get("codecs") for r in root.iter(f"{ns}Representation")] == ["vp9", "mp4a.40.2"]


@pytest.mark.parametrize("get", [
    getting(newest="x"), getting(webm=WEBM.replace(b"5000000", b"0000000")),
    getting(webm=WEBM.replace(b"Target", b"target")),
    getting(mp4=MP4.replace(b"tfdt\x01\0\0\0\0", b"tfdt\x01\0\0\0\1"))])
def test_no_list_of_pieces_that_do_not_add_up(get):
    with pytest.raises(ld.NoList):
        ld.write(INFO, 2160, get=get)


def fetched(url, **headers):
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            urllib.request.Request(url, headers=headers), timeout=5) as r:
        return r.read().decode()


def test_the_player_gets_the_list_and_nobody_else():
    assert ld.opened_for(HLS) == HLS
    ld.keep(HLS, "<MPD/>")
    url = ld.opened_for(HLS, clock=lambda: 100.0)
    assert url.startswith("http://127.0.0.1:") and fetched(url) == "<MPD/>"
    key = url.split("/")[3]
    assert len(key) == 32
    for bad, headers in ((url.replace(key, "x" * 32), {}), (url + "x", {}),
                         (url, {"Host": "evil.example"}), (url, {"Origin": "https://evil.example"}),
                         (url, {"Sec-Fetch-Site": "cross-site"})):
        with pytest.raises(urllib.error.HTTPError):
            fetched(bad, **headers)


def test_a_list_that_did_not_play_gives_way_to_the_1080p_stream():
    ld.keep(HLS, "<MPD/>")
    assert ld.opened_for(HLS, clock=lambda: 100.0) != HLS
    assert ld.opened_for(HLS, clock=lambda: 100.0 + ld.AGAIN_S) != HLS      # it played a while
    assert ld.opened_for(HLS, clock=lambda: 105.0 + ld.AGAIN_S) == HLS
    assert ld.opened_for(HLS, clock=lambda: 999.0) == HLS
    for n in range(ld.KEPT + 2):
        ld.keep(f"{HLS}?{n}", "<MPD/>")
    assert len(ld._kept) == ld.KEPT


def asking(info, asked, code=0):
    def run(cmd, **kw):
        asked.append(cmd)
        return subprocess.CompletedProcess(cmd, code, json.dumps(info), "")
    return run


def test_only_a_live_youtube_page_above_1080p_is_asked_again(monkeypatch):
    monkeypatch.setattr(ytdlp, "_may_run", lambda path: True)
    asked: list = []
    live = {"url": HLS, "live": True}

    def sharper(page=PAGE, answer=live, height=2160, info=INFO, code=0):
        return ld.sharper("yt-dlp", page, answer, height, run=asking(info, asked, code), get=getting())
    assert not sharper(height=1080) and not sharper(answer={"url": HLS, "live": False})
    assert not sharper(page="https://www.twitch.tv/a") and not sharper(page="https://youtube.com.example/")
    assert asked == []
    assert sharper() and asked[0][-2:] == ["--", PAGE]
    assert ld.opened_for(HLS) != HLS
    ld._kept.clear()
    assert not sharper(info={"formats": []}) and not sharper(info=[]) and not sharper(code=1)
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    assert not sharper()
    assert ld.opened_for(HLS) == HLS


def test_a_piece_and_an_answer_from_outside_are_read_safely():
    rnd = random.Random(7)
    for sample in (WEBM, MP4):
        for _ in range(3000):
            data = bytearray(sample[:rnd.randrange(len(sample) + 1)])
            for _n in range(rnd.randrange(6)):
                if data:
                    data[rnd.randrange(len(data))] = rnd.randrange(256)
            try:
                assert ld.begins(bytes(data)) >= 0
            except ld.NoList:
                pass
    for value in (None, 7, "x", [], {"formats": {}}, {"formats": [None, 1, [], {}]},
                  {"formats": [{**f, k: v} for f in INFO["formats"] for k in f
                               for v in (None, [], {}, -1, "", "\0", 1e400, True)]}):
        try:
            text, _lines = ld.write(value, 2160, get=getting())
            ET.fromstring(text)
        except ld.NoList:
            pass


def test_the_player_opens_the_list_without_a_second_sound(monkeypatch):
    """The list names its own sound: one yt-dlp picked apart is not added to
    it; the page's headers go with it (EmbeddedPlayer._play_load)."""
    from types import SimpleNamespace

    from dopeiptv.media import embedded
    loads: list = []

    class Stop(Exception):
        pass

    def load(m, url, options):
        loads.append((url, options))
        raise Stop
    monkeypatch.setattr(embedded, "load_with_options", load)
    monkeypatch.setattr(embedded, "_expect", lambda *a: None)

    class Player(SimpleNamespace):
        def __getattr__(self, name):
            return lambda *a, **k: None
    player = Player(_web_file=("https://a.example/sound", {"User-Agent": "UA"}), _settings=None)
    for kept in (True, False):
        ld._kept.clear()
        if kept:
            ld.keep(HLS, "<MPD/>")
        with pytest.raises(Stop):
            embedded.EmbeddedPlayer._play_load(player, {}, HLS, "t", 0, None, True, None)
    assert loads[0][0].endswith("/live.mpd") and loads[0][1] == {"user-agent": "UA"}
    assert loads[1] == (HLS, {"audio-files-append": "https://a.example/sound", "user-agent": "UA"})
