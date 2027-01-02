"""A library file's text subtitles on a device (services/server_subtitles.py;
docs/design/server-api.md section 19.6): the files beside it - by their
names' words, never through a link -, the tracks inside it for HLS, read as
from outside and written as WebVTT, a master playlist naming each track's
playlist, one segment for each of the picture's, cue time 0 where the play
really begins."""
from __future__ import annotations

import os
import shutil
import subprocess
import time

import pytest

from dopeiptv.core import subtitle_files
from dopeiptv.services import server_subtitles as ss
from dopeiptv.services import server_transcode as st
from tests.test_server_api import Client, _pair
from tests.test_server_library import _share, _walked
from tests.own_player import Job, found, needs_player, track
from tests.test_server_transcode import APPLE, _raw
from tests import test_server_api as base

served = base.served
needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="no ffmpeg here")

SRT = """1
00:00:01,000 --> 00:00:03,000
Hello <i>there</i>

2
00:00:20,000 --> 00:00:22,500
<font color="#ffff00">Second</font> line & more
"""


# -- reading -----------------------------------------------------------------------------------

def test_srt_vtt_and_ass_cues_are_read_with_their_times_and_plain_words():
    srt = ss.parse(SRT, "srt")
    assert [(c.start, c.end) for c in srt] == [(1.0, 3.0), (20.0, 22.5)]
    assert ss.whole(srt).splitlines()[3] == "Hello <i>there</i>"
    assert "Second line &amp; more" in ss.whole(srt), "a font tag dropped, & written as an entity"
    vtt = ss.parse("WEBVTT\n\nNOTE a note\n\n00:01.500 --> 00:02.000 line:0\n"
                   "<v Bob>a &lt;b&gt; c</v> <00:01.700>d\n\n", "vtt")
    assert vtt == (ss.Cue(1.5, 2.0, "a <b> c d"),)
    assert "a &lt;b&gt; c d" in ss.whole(vtt), "WebVTT's entities read, then written again"
    ass = ss.parse("[Script Info]\nTitle: x\n\n[V4+ Styles]\nFormat: Name, Fontname\n\n"
                   "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, "
                   "Effect, Text\nDialogue: 0,0:00:05.10,0:00:07.00,Default,,0,0,0,,{\\an8}"
                   "{\\i1}Top{\\i0}, line\\Nnext\n"
                   "Dialogue: 0,0:00:08.00,0:00:09.00,Default,,0,0,0,,{\\p1}m 0 0 l 100 0{\\p0}\n",
                   "ass")
    assert ass == (ss.Cue(5.1, 7.0, "\ue000Top\ue003, line\nnext"),), "a drawing is no words"
    assert "<i>Top</i>, line\nnext" in ss.whole(ass)


def test_what_a_cue_cannot_hold_is_left_out():
    text = ss.parse("1\n00:00:05,000 --> 00:00:04,000\nbackwards\n\n"
                    "2\n00:00:01,000 --> 00:00:02,000\n\x1b[31mred\u2028and \ue000 not ours\n\n"
                    "3\n00:00:03,000 --> 00:00:04,000\n<b>bold <i>both</b> end\n\n"
                    "4\n99:99:99,000 --> 99:99:99,500\nout of range\n", "srt")
    assert [c.text for c in text] == ["[31mred\nand not ours", "\ue001bold \ue000both\ue003\ue004 end"]
    assert "<b>bold <i>both</i></b> end" in ss.whole(text), "nested as WebVTT wants"
    long = ss.parse("1\n00:00:01,000 --> 00:00:02,000\n" + "x" * 5000 + "\n", "srt")
    assert len(long[0].text) == ss.TEXT_MAX - 3
    many = "".join(f"{i}\n00:00:{i % 60:02d},000 --> 00:00:{i % 60:02d},500\nx\n\n"
                   for i in range(ss.CUES_MAX + 50))
    assert len(ss.parse(many, "srt")) == ss.CUES_MAX
    assert ss.whole(ss.parse("1\n00:00:01,000 --> 00:00:02,000\na --> b\n", "srt")).count("-->") == 1


def test_a_file_is_read_as_utf8_utf16_or_windows_1252():
    assert ss.decode("Smörgås".encode("utf-8")) == "Smörgås"
    assert ss.decode(b"\xef\xbb\xbfhej") == "hej"
    assert ss.decode("Smörgås".encode("utf-16")) == "Smörgås"
    assert ss.decode("Smörgås".encode("cp1252")) == "Smörgås"


def test_a_file_beside_is_read_only_as_a_plain_file_and_never_too_big(tmp_path):
    ok = tmp_path / "a.srt"
    ok.write_text(SRT)
    assert ss.read_file(str(ok)) == SRT.encode()
    big = tmp_path / "big.srt"
    big.write_bytes(b"x" * (ss.FILE_MAX + 1))
    assert ss.read_file(str(big)) is None
    if hasattr(os, "symlink"):
        link = tmp_path / "link.srt"
        os.symlink(ok, link)
        assert ss.read_file(str(link)) is None


# -- which files -------------------------------------------------------------------------------

def test_a_subtitle_file_s_words_say_its_language_and_kind():
    assert subtitle_files.words_of(["sv"]) == subtitle_files.Words("sv")
    assert subtitle_files.words_of(["swe", "forced"]) == subtitle_files.Words("sv", forced=True)
    assert subtitle_files.words_of(["English", "sdh"]) == subtitle_files.Words("en", sdh=True)
    assert subtitle_files.words_of(["en", "hi"]) == subtitle_files.Words("en", sdh=True)
    assert subtitle_files.words_of(["hi"]) == subtitle_files.Words("hi"), "alone it is Hindi"
    assert subtitle_files.words_of(["pt-BR"]).lang == "pt-BR"
    assert subtitle_files.words_of(["Director", "comments"]) == subtitle_files.Words(title="Director comments")
    assert ss.lang_of("xx") == "" and ss.lang_of("dvd") == ""
    assert ss.name_of("pt-BR") == "Portuguese (BR)" and ss.name_of("sv") == "Swedish"


def test_the_files_beside_a_video_are_those_named_as_it_is(tmp_path):
    film = tmp_path / "Heat (1995).mkv"
    film.write_bytes(b"v")
    for name in ("Heat (1995).srt", "Heat (1995).sv.srt", "Heat (1995).en.forced.ass",
                 "heat (1995).EN.SDH.vtt", "Heat (1995)-trailer.srt", "Other.srt",
                 "Heat (1995).sv.txt"):
        (tmp_path / name).write_text(SRT)
    (tmp_path / "Heat (1995).empty.srt").write_bytes(b"")
    subs = tmp_path / "Subs"
    subs.mkdir()
    (subs / "2_English.srt").write_text(SRT)
    (subs / "3_Swedish.srt").write_text(SRT)
    found = ss.beside(str(film))
    names = [os.path.basename(f.path) for f in found]
    assert names == ["Heat (1995).en.forced.ass", "heat (1995).EN.SDH.vtt", "Heat (1995).srt",
                     "Heat (1995).sv.srt", "2_English.srt", "3_Swedish.srt"], names
    tracks = ss.tracks_for(str(film))
    assert [(t.id, t.lang, t.name, t.forced, t.sdh) for t in tracks] == [
        ("s0", "en", "English (forced)", True, False), ("s1", "en", "English (SDH)", False, True),
        ("s2", "", "Subtitles", False, False), ("s3", "sv", "Swedish", False, False),
        ("s4", "en", "English", False, False), ("s5", "sv", "Swedish 2", False, False)]
    (tmp_path / "Second.mkv").write_bytes(b"v")
    assert len(ss.beside(str(film))) == 4, "a Subs folder of two videos is no one's"


def test_an_episode_s_own_subs_folder_and_never_a_link(tmp_path):
    show = tmp_path / "Show"
    show.mkdir()
    ep = show / "Show.S01E02.mkv"
    ep.write_bytes(b"v")
    (show / "Show.S01E03.mkv").write_bytes(b"v")
    own = show / "Subs" / "Show.S01E02"
    own.mkdir(parents=True)
    (own / "2_English.srt").write_text(SRT)
    (show / "Subs" / "3_Swedish.srt").write_text(SRT)
    assert [os.path.basename(f.path) for f in ss.beside(str(ep))] == ["2_English.srt"]
    if hasattr(os, "symlink"):
        outside = tmp_path / "secret.srt"
        outside.write_text(SRT)
        os.symlink(outside, show / "Show.S01E02.sv.srt")
        assert [os.path.basename(f.path) for f in ss.beside(str(ep))] == ["2_English.srt"]


OWN = ("#EXTM3U\n#EXT-X-VERSION:7\n"
       '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="eng",DEFAULT=YES,URI="audio1.m3u8"\n'
       '#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="text",NAME="x",URI="text1.m3u8"\n'
       "#EXT-X-STREAM-INF:BANDWIDTH=300,AVERAGE-BANDWIDTH=200,CODECS=\"avc1.4d401e,mp4a.40.2\","
       'RESOLUTION=320x240,AUDIO="audio",SUBTITLES="text"\nindex.m3u8\n')


def test_the_tracks_inside_a_file_are_its_text_ones_by_their_place():
    held = found("Matroska", 7800.0, track("video", "Hevc"), track("audio", "Dts", language="eng"),
                 track("text", "Pgs", language="eng"),
                 track("text", "SRT", text_number=0, language="swe", name='Svenska "riktiga"',
                       is_default=1),
                 track("text", "Ass", text_number=1, language="und", forced=1, hearing_impaired=1),
                 track("text", "SRT", text_number=2, language='x"\n#EXT', name="a\nb"))
    inside = ss.inside_of(held[1])
    assert inside == (ss.Inside(0, "SRT", "sv", 'Svenska "riktiga"', default=True),
                      ss.Inside(1, "Ass", "", "", forced=True, sdh=True),
                      ss.Inside(2, "SRT", "", "a b"))
    assert st.media_from(held).subtitles == inside
    master = ss.master(OWN, ss.tracks_for("/nowhere/x.mkv", inside), 9_000_000)
    assert 'NAME="Svenska \'riktiga\'",LANGUAGE="sv"' in master, "no quote inside a name"


def test_a_track_inside_is_put_together_from_the_segments_it_came_in():
    got = ss.Growing()
    got.add("WEBVTT\nX-TIMESTAMP-MAP=MPEGTS:90000,LOCAL:00:00:00.000\n\n"
            "00:01.000 --> 00:02.000\nOne\n\n00:05.000 --> 00:08.000\nOver\n\n"
            "00:05.500 --> 00:06.000\nOpen\n\n")
    got.add("WEBVTT\n\n00:05.000 --> 00:08.000\nOver\n\n00:06.000 --> 00:07.000\nOpen\n\n"
            "00:09.000 --> 00:10.000\nOne\n\n")
    assert [(c.start, c.end, c.text) for c in got.cues()] == [
        (1.0, 2.0, "One"), (5.0, 8.0, "Over"), (5.5, 7.0, "Open"), (9.0, 10.0, "One")]


# -- writing -----------------------------------------------------------------------------------

def test_a_segment_holds_every_cue_showing_in_it_from_where_the_play_begins():
    cues = ss.parse(SRT, "srt") + (ss.Cue(4.0, 30.0, "long"),)
    cues = tuple(sorted(cues, key=lambda c: (c.start, c.end)))
    seg = ss.segment(cues, 12.0, 6.0, 12.0)
    lines = seg.splitlines()
    assert lines[:2] == ["WEBVTT", ss.TIMESTAMP_MAP]
    assert "00:00:00.000 --> 00:00:18.000\nlong" in seg, "began before the play: from 0"
    assert "00:00:08.000 --> 00:00:10.500\nSecond line &amp; more" in seg
    assert "Hello" not in seg
    assert ss.segment(cues, 0.0, 100.0, 106.0) == "WEBVTT\n" + ss.TIMESTAMP_MAP + "\n\n"


def test_a_track_s_playlist_follows_the_picture_s():
    picture = ss.segments_of("#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-TARGETDURATION:6\n"
                             "#EXT-X-MEDIA-SEQUENCE:0\n#EXT-X-PLAYLIST-TYPE:EVENT\n"
                             '#EXT-X-MAP:URI="init.mp4"\n#EXTINF:6.000000,\nseg00000.m4s\n'
                             "#EXTINF:4.500000,\nseg00001.m4s\n")
    assert picture == ss.Segments(6, (6.0, 4.5), False)
    assert picture.window(1) == (6.0, 10.5) and picture.window(2) is None
    t = ss.tracks_for("/nowhere/x.mkv", (ss.Inside(0, "subrip", "sv"),))[0]
    text = ss.track_playlist(t, picture)
    assert "#EXT-X-TARGETDURATION:6" in text and "s0-00001.vtt" in text
    assert "#EXT-X-ENDLIST" not in text
    assert "#EXT-X-ENDLIST" in ss.track_playlist(t, ss.Segments(6, (6.0,), True))
    master = ss.master(OWN, [t], 4_000_000)
    assert ('#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="Swedish",LANGUAGE="sv",'
            'DEFAULT=NO,AUTOSELECT=YES,FORCED=NO,URI="s0.m3u8"') in master
    assert master.endswith("#EXT-X-STREAM-INF:BANDWIDTH=4000000,AVERAGE-BANDWIDTH=200,"
                           'CODECS="avc1.4d401e,mp4a.40.2",RESOLUTION=320x240,AUDIO="audio",'
                           'SUBTITLES="subs"\nindex.m3u8\n')
    assert master.count("TYPE=SUBTITLES") == 1 and "text1.m3u8" not in master
    assert "SUBTITLES" not in ss.master(OWN, [], 0)
    # The play's 0 is the picture's second 1, which the player's HLS begins at.
    assert ss.TIMESTAMP_MAP == "X-TIMESTAMP-MAP=MPEGTS:90000,LOCAL:00:00:00.000"


# -- through the server ------------------------------------------------------------------------

def _clip_with_subs(path, seconds=40):
    srt = path.parent / "in-track.srt"
    srt.write_text(SRT)
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", f"testsrc=size=320x240:rate=25:duration={seconds}",
                    "-f", "lavfi", "-i", f"sine=duration={seconds}", "-i", str(srt),
                    "-map", "0", "-map", "1", "-map", "2", "-c:v", "libx264", "-g", "50",
                    "-c:a", "aac", "-c:s", "srt", "-metadata:s:s:0", "language=swe",
                    str(path)], check=True, timeout=120)
    srt.unlink()


@pytest.fixture
def subs_library(served, tmp_path):
    _home, api, _host, settings = served
    films = tmp_path / "films"
    films.mkdir()
    if shutil.which("ffmpeg"):
        _clip_with_subs(films / "Clip.2020.mkv")
    else:
        (films / "Clip.2020.mkv").write_bytes(b"c" * 4000)
    (films / "Clip.2020.en.srt").write_text(SRT)
    (films / "Plain.2021.mp4").write_bytes(b"p" * 4000)
    (films / "Plain.2021.sv.srt").write_text(SRT)
    _share(settings, (films, False))
    _walked(api, lambda snap: len(snap.films) == 2)
    work = tmp_path / "cache"
    api.library_plays = st.Plays(api, base=str(work))
    return api, films


def _film(api, token, name):
    _s, _h, films = Client(api, token).call("GET", "/api/v1/library/films?sort=name")
    return next(f for f in films["items"] if f["name"] == name)


def test_a_file_as_it_is_lists_the_files_beside_it_each_whole(subs_library):
    api, _films = subs_library
    token, _d = _pair(api, "watch")
    c = Client(api, token)
    status, _h, info = c.call("GET", "/api/v1/info")
    assert status == 200 and "library_subtitles" in info["capabilities"]
    plain = _film(api, token, "Plain")
    status, _h, play = c.call("POST", f"/api/v1/library/items/{plain['id']}/play", {})
    assert status == 201 and play["how"] == "file"
    assert [{k: v for k, v in s.items() if k != "url"} for s in play["subtitles"]] == [
        {"id": "s0", "lang": "sv", "name": "Swedish", "forced": False, "sdh": False,
         "from": "beside"}]
    url = play["subtitles"][0]["url"]
    assert url == play["url"].replace("/file", "/s0.vtt"), "by the play's key, no path"
    status, headers, data = _raw(api, "GET", url)
    assert status == 200 and headers["Content-Type"] == ss.VTT_TYPE
    assert data.decode().startswith("WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nHello <i>there</i>")
    status, _h, _b = _raw(api, "GET", url.replace("s0.vtt", "s1.vtt"))
    assert status == 404
    status, _h, _b = _raw(api, "GET", url.replace(url.split("/")[-2], "A" * 22))
    assert status == 401, "the key opens the subtitles as it opens the file"
    status, _h, _b = _raw(api, "GET", url.replace("s0.vtt", "master.m3u8"))
    assert status == 404


@needs_ffmpeg
@needs_player
def test_hls_names_the_tracks_beside_and_inside_in_a_master_playlist(subs_library):
    api, _films = subs_library
    token, _d = _pair(api, "watch")
    c = Client(api, token)
    clip = _film(api, token, "Clip")
    status, _h, play = c.call("POST", f"/api/v1/library/items/{clip['id']}/play",
                              {"can": sorted(APPLE)})
    assert status == 201 and play["how"] == "hls", play
    assert [(s["id"], s["lang"], s["from"]) for s in play["subtitles"]] == [
        ("s0", "en", "beside"), ("s1", "sv", "inside")]
    assert all("url" not in s for s in play["subtitles"])
    url = play["url"]
    assert url.endswith("/master.m3u8")
    status, headers, master = _raw(api, "GET", url)
    assert status == 200 and headers["Content-Type"] == ss.PLAYLIST_TYPE
    assert master.decode().count("#EXT-X-MEDIA:TYPE=SUBTITLES") == 2
    assert master.decode().endswith("index.m3u8\n")
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        _s, _h, now = c.call("GET", f"/api/v1/library/play/{play['play']}")
        if now["done"] or now["failed"]:
            break
        time.sleep(0.2)
    assert now["done"], now
    _s, _h, index = _raw(api, "GET", url.replace("master.m3u8", "index.m3u8"))
    status, _h, s1 = _raw(api, "GET", url.replace("master.m3u8", "s1.m3u8"))
    assert status == 200
    assert index.decode().count("#EXTINF") == s1.decode().count("#EXTINF") > 2
    assert "#EXT-X-ENDLIST" in s1.decode()
    picture = ss.segments_of(index.decode())
    k = next(i for i in range(len(picture.lengths))
             if picture.window(i)[0] <= 20.0 < picture.window(i)[1])
    for sub in ("s0", "s1"):
        status, headers, seg = _raw(api, "GET", url.replace("master.m3u8", f"{sub}-{k:05d}.vtt"))
        assert status == 200 and headers["Content-Type"] == ss.VTT_TYPE
        assert "Second line &amp; more" in seg.decode(), (sub, seg)
        assert abs(_first_start(seg.decode()) - 20.0) < 0.1, seg
    status, _h, _b = _raw(api, "GET", url.replace("master.m3u8", "s1-09999.vtt"))
    assert status == 404, "no segment the picture has not"
    status, _h, _b = _raw(api, "GET", url.replace("master.m3u8", "text1.m3u8"))
    assert status == 404


@needs_ffmpeg
@needs_player
def test_from_a_moment_in_the_middle_cues_count_from_where_the_play_begins(subs_library):
    api, _films = subs_library
    token, _d = _pair(api, "watch")
    c = Client(api, token)
    clip = _film(api, token, "Clip")
    status, _h, play = c.call("POST", f"/api/v1/library/items/{clip['id']}/play",
                              {"can": sorted(APPLE), "start": 13})
    assert status == 201 and play["work"] == "remux", play
    assert play["start"] == pytest.approx(12.0, abs=0.05), "the key frame before 13 s"
    url = play["url"]
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        _s, _h, now = c.call("GET", f"/api/v1/library/play/{play['play']}")
        if now["done"] or now["failed"]:
            break
        time.sleep(0.2)
    _s, _h, index = _raw(api, "GET", url.replace("master.m3u8", "index.m3u8"))
    picture = ss.segments_of(index.decode())
    k = next(i for i in range(len(picture.lengths))
             if picture.window(i)[0] <= 8.0 < picture.window(i)[1])
    for sub in ("s0", "s1"):
        _s, _h, seg = _raw(api, "GET", url.replace("master.m3u8", f"{sub}-{k:05d}.vtt"))
        assert abs(_first_start(seg.decode()) - 8.0) < 0.1, (sub, seg)
        assert "Second line" in seg.decode()


def _first_start(vtt: str) -> float:
    line = next(ln for ln in vtt.splitlines() if "-->" in ln)
    h, m, s = line.split(" --> ")[0].split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def test_the_master_playlist_says_starting_while_the_play_starts(subs_library, tmp_path, monkeypatch):
    from dopeiptv.core import own_convert
    api, _films = subs_library
    monkeypatch.setattr(own_convert, "available", lambda: True)
    api.library_plays = st.Plays(api, base=str(tmp_path / "work"), convert=Job,
                                 look=lambda _p: found("Matroska", 9.0, track("video", "H264")))
    monkeypatch.setattr(st, "FIRST_WAIT_S", 0.3)
    token, _d = _pair(api, "watch")
    c = Client(api, token)
    clip = _film(api, token, "Clip")
    status, _h, play = c.call("POST", f"/api/v1/library/items/{clip['id']}/play",
                              {"can": sorted(APPLE)})
    assert status == 201 and play["url"].endswith("/master.m3u8"), play
    assert [s["from"] for s in play["subtitles"]] == ["beside"], "the file has none inside"
    for name in ("master.m3u8", "s0.m3u8"):
        status, headers, body = _raw(api, "GET", play["url"].replace("master.m3u8", name))
        assert status == 503 and headers["Retry-After"] == str(st.STARTING_RETRY_S), (name, body)
    c.call("DELETE", f"/api/v1/library/play/{play['play']}")


def test_the_master_of_sounds_of_two_formats_names_each_track_once():
    own = ('#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1,CODECS="avc1.4d401e,ec-3",AUDIO="audio"\nindex.m3u8\n'
           '#EXT-X-STREAM-INF:BANDWIDTH=1,CODECS="avc1.4d401e,mp4a.40.2",AUDIO="audio-2"\nindex.m3u8\n')
    said = ss.master(own, [ss.Track("s0", "sv", "Swedish", False, False, False, ss.BESIDE)], 5)
    assert said.count("TYPE=SUBTITLES") == 1 and said.count(f'SUBTITLES="{ss.GROUP}"') == 2


def test_the_files_beside_are_had_without_a_play_for_a_device_that_keeps_the_film(
        subs_library, tmp_path):
    api, films = subs_library
    token, _d = _pair(api, "watch")
    c = Client(api, token)
    here = f"/api/v1/library/items/{_film(api, token, 'Plain')['id']}/subtitles"
    status, _h, got = c.call("GET", here)
    assert status == 200 and got == {"items": [
        {"id": "s0", "lang": "sv", "name": "Swedish", "forced": False, "sdh": False,
         "from": "beside", "url": f"{here}/s0.vtt"}]}
    mine = {"Authorization": f"Bearer {token}"}
    status, headers, data = _raw(api, "GET", f"{here}/s0.vtt", mine)
    assert status == 200 and headers["Content-Type"] == ss.VTT_TYPE
    assert data.decode().startswith("WEBVTT\n\n00:00:01.000 --> 00:00:03.000\n")
    assert _raw(api, "HEAD", f"{here}/s0.vtt", mine)[0] == 200
    assert _raw(api, "GET", f"{here}/s0.vtt")[0] == 401, "never without the token"
    for bad in ("s1.vtt", "s0.srt", "Plain.2021.sv.srt", "..%2fx.vtt", "s0.vtt/x"):
        assert _raw(api, "GET", f"{here}/{bad}", mine)[0] == 404, bad
    # A file swapped for a link out of the folder is never read.
    secret = tmp_path / "secret.srt"
    secret.write_text(SRT)
    beside = films / "Plain.2021.sv.srt"
    beside.unlink()
    beside.symlink_to(secret)
    assert _raw(api, "GET", f"{here}/s0.vtt", mine)[0] == 404
    beside.unlink()
    assert c.call("GET", here)[2] == {"items": []}
