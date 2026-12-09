"""Fuzzing what the home server's library reads of a file's subtitles
(tests/fuzz_util.py; services/server_subtitles.py): a subtitle file - SRT,
WebVTT, ASS - beside a video (``parse``, ``decode``) and what it writes of
it (``whole``, ``segment``), the words of its name (``words_of``,
``lang_of``), ffmpeg's words of the tracks inside a file (``inside_of``),
the picture's playlist the subtitles follow (``segments_of``) and where a
copied picture begins (``parse_keyframe``). Each gives values of its type
and in range - cues in order, in time, their words plain and nested, no
cue's words ending it early -, never another exception, a hang or time that
grows faster than its input."""
from __future__ import annotations

import random
import re
import unicodedata

from dopeiptv.services import server_subtitles as ss
from tests import fuzz_util as fz

SRT = ("1\n00:00:01,000 --> 00:00:03,000\nHello <i>there</i>\n\n"
       "2\n00:00:20,000 --> 00:00:22,500\n<font color=\"#ff0\">Second</font> & {\\an8}line\n\n")
VTT = ("WEBVTT\n\nNOTE x\n\nSTYLE\n::cue { color: red }\n\n"
       "00:01.500 --> 00:02.000 line:0\n<v Bob>a &lt;b&gt; <c.y>c</c> <00:01.700>d\n\n"
       "intro\n00:00:03.000 --> 00:00:04.000\n<b><i>x</b></i>\n")
ASS = ("[Script Info]\nTitle: x\n\n[V4+ Styles]\nFormat: Name, Fontname\nStyle: Default,Arial\n\n"
       "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
       "Dialogue: 0,0:00:05.10,0:00:07.00,Default,,0,0,0,,{\\an8}{\\i1}Top{\\i0}, line\\Nnext\n"
       "Comment: 0,0:00:06.00,0:00:07.00,Default,,0,0,0,,no\n"
       "Dialogue: 0,0:00:08.00,0:00:09.00,Default,,0,0,0,,{\\p1}m 0 0 l 100 0{\\p0}\n")
PROBE = """Input #0, matroska,webm, from 'file:/x/in.mkv':
  Duration: 02:10:00.00, start: 0.000000, bitrate: 20000 kb/s
  Stream #0:0: Video: hevc (Main 10), yuv420p10le(tv), 3840x2160, 23.98 fps (default)
  Stream #0:1(eng): Audio: dts (DTS-HD MA), 48000 Hz, 5.1(side), s32p (24 bit) (default)
  Stream #0:2[0x1200](eng): Subtitle: hdmv_pgs_subtitle ([144][0][0][0] / 0x0090), 1920x1080
  Stream #0:3(swe): Subtitle: subrip (default)
      Metadata:
        title           : Svenska
  Stream #0:4(und): Subtitle: ass (forced) (hearing impaired)
"""
INDEX = ("#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-TARGETDURATION:6\n#EXT-X-MEDIA-SEQUENCE:0\n"
         "#EXT-X-PLAYLIST-TYPE:EVENT\n#EXT-X-MAP:URI=\"init.mp4\"\n#EXTINF:6.000000,\nseg00000.m4s\n"
         "#EXTINF:4.500000,\nseg00001.m4s\n#EXT-X-ENDLIST\n")
TOKENS = ("-->", " --> ", "00:00:01,000", "00:01.500", "1:02:03:50", "99:99:99,999", "\n", "\n\n",
          "<i>", "</i>", "<b>", "</u>", "<", ">", "&", "&amp;", "&lt;", "{\\i1}", "{\\p1}", "\\N",
          "[Events]", "Format:", "Dialogue:", ",", "WEBVTT", "\ue000", "\ue003", "\u2028", "\x00",
          "\r", "\r\n", "\ufeff")
_LANG = re.compile(r"[a-z]{2,3}(-[A-Za-z0-9]{2,8})?")
_MARKS = "\ue000\ue001\ue002\ue003\ue004\ue005"


def _nested(text: str) -> bool:
    stack: list[str] = []
    for ch in text:
        if ch in _MARKS[:3]:
            stack.append(ch)
        elif ch in _MARKS[3:]:
            if not stack or ord(stack.pop()) != ord(ch) - 3:
                return False
    return not stack


def _check_cues(cues: object) -> None:
    assert isinstance(cues, tuple) and len(cues) <= ss.CUES_MAX
    last = -1.0
    for c in cues:
        assert isinstance(c, ss.Cue)
        assert 0 <= c.start < c.end <= ss.TIME_MAX + 1 and c.start >= last
        last = c.start
        assert c.text and len(c.text) <= ss.TEXT_MAX
        assert _nested(c.text), repr(c.text)
        assert all(ch == "\n" or unicodedata.category(ch) not in ("Cc", "Zl", "Zp")
                   for ch in c.text), repr(c.text)
        assert "\n\n" not in c.text and not c.text.startswith("\n")


def _check_vtt(text: str, cues: tuple[ss.Cue, ...]) -> None:
    blocks = text.split("\n\n")
    assert blocks[0].startswith("WEBVTT")
    timed = [b for b in blocks[1:] if b.strip()]
    assert len(timed) == len(cues), "a cue's words never end it early"
    for b in timed:
        first, _, words = b.partition("\n")
        assert first.count("-->") == 1 and "-->" not in words
        assert not set(_MARKS) & set(words)


def test_fuzz_a_subtitle_file():
    def target(data: bytes) -> object:
        text = ss.decode(data)
        for kind in ("srt", "vtt", "ass"):
            cues = ss.parse(text, kind)
            _check_cues(cues)
            _check_vtt(ss.whole(cues), cues)
            seg = ss.segment(cues, 3.0, 0.0, 6.0)
            assert seg.startswith("WEBVTT\n" + ss.TIMESTAMP_MAP + "\n")
            _check_vtt(seg, tuple(ss.showing(cues, 3.0, 9.0)))
        return None

    def make(rng: random.Random) -> bytes:
        base = rng.choice((SRT, VTT, ASS))
        return fz.mutate_bytes(rng, fz.mutate_text(rng, base, tokens=TOKENS).encode("utf-8", "surrogatepass"))
    fz.fuzz("server-subtitles-file", target, make,
            seeds=[SRT.encode(), VTT.encode(), ASS.encode(), b"", b"\xff\xfe", b"-->" * 50])
    fz.linear(lambda t: ss.parse(t, "srt"), lambda n: "1\n00:00:01,000 --> 00:00:02,000\n<i>x\n\n" * n,
              2000)
    fz.linear(lambda t: ss.parse(t, "srt"), lambda n: "<a" * n + "{\\" * n + "-->" * n, 20_000)
    fz.linear(lambda t: ss.parse(t, "ass"),
              lambda n: "[Events]\n" + "Dialogue: 0,0:00:01.00,0:00:02.00,D,,0,0,0,,{\\i1" * n, 2000)


def test_fuzz_a_subtitle_file_s_name():
    def target(words: object) -> object:
        got = ss.words_of(words if isinstance(words, list) else [])
        assert got.lang == "" or _LANG.fullmatch(got.lang)
        assert len(got.title) <= ss.NAME_MAX and "\n" not in got.title
        tracks = ss.tracks_for("/nowhere/x.mkv", tuple(
            ss.Inside(i, "subrip", got.lang, got.title) for i in range(40)))
        assert len(tracks) <= ss.TRACKS_MAX
        assert len({t.name.lower() for t in tracks}) == len(tracks)
        master = ss.master(tracks, 1)
        assert all(line.count('"') % 2 == 0 for line in master.splitlines())
        return got

    def make(rng: random.Random) -> list[str]:
        return [fz.mutate_text(rng, rng.choice(("sv", "en", "forced", "sdh", "hi", "pt-BR",
                                               "English", "Svenska", "x")))
                for _ in range(rng.randint(0, 6))]
    fz.fuzz("server-subtitles-name", target, make, seeds=[["hi"], ["en", "hi"], ['"'], [""]])


def test_fuzz_ffmpeg_s_words_of_the_tracks_inside():
    def target(text: str) -> object:
        got = ss.inside_of(text)
        assert len(got) <= ss.TRACKS_MAX
        places = [t.index for t in got]
        assert places == sorted(set(places))
        for t in got:
            assert t.codec in ss.TEXT_CODECS
            assert len(t.title) <= ss.NAME_MAX and "\n" not in t.title
        return got

    def make(rng: random.Random) -> str:
        return fz.mutate_text(rng, PROBE)
    fz.fuzz("server-subtitles-inside", target, make, seeds=[PROBE, ""])
    fz.linear(ss.inside_of, lambda n: "  Stream #0:1(swe): Subtitle: subrip\n" * n, 2000)


def test_fuzz_the_picture_s_playlist_and_where_it_begins():
    def target(text: str) -> object:
        got = ss.segments_of(text)
        assert got.target >= 1 and all(0 <= x <= 3600 for x in got.lengths)
        for k in range(min(len(got.lengths), 5)):
            w = got.window(k)
            assert w is not None and w[0] <= w[1]
        start = ss.parse_keyframe(text, 13.0)
        assert 0.0 <= start <= 13.0
        return got

    def make(rng: random.Random) -> str:
        return fz.mutate_text(rng, rng.choice((INDEX, "#tb 0: 1/1000\n0,  -1057,  -977,  40,  3329, 0xa9\n")))
    fz.fuzz("server-subtitles-index", target, make, seeds=[INDEX, ""])
    fz.linear(ss.segments_of, lambda n: "#EXTINF:6.0,\nseg.m4s\n" * n, 5000)
