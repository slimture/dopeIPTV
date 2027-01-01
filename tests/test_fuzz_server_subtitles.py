"""Fuzzing what the home server's library reads of a file's subtitles
(tests/fuzz_util.py; services/server_subtitles.py): a subtitle file - SRT,
WebVTT, ASS - beside a video (``parse``, ``decode``) and what it writes of
it (``whole``, ``segment``), the words of its name (``words_of``,
``lang_of``), what the player says of the tracks inside a file
(``inside_of``) and hands over of them (``Growing``), the picture's playlist
the subtitles follow (``segments_of``) and the player's master playlist
(``master``). Each gives values of its type
and in range - cues in order, in time, their words plain and nested, no
cue's words ending it early -, never another exception, a hang or time that
grows faster than its input."""
from __future__ import annotations

import random
import re
import unicodedata

from dopeiptv.core import subtitle_files
from dopeiptv.services import server_subtitles as ss
from tests import fuzz_util as fz
from tests.own_player import track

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
NAMES = "Svenska\nund\nswe\npt-BR\nforced \"x\"\n<i>\x00\ue000\n#EXT-X-ENDLIST\n"
MASTER = ('#EXTM3U\n#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="text",NAME="x",URI="text1.m3u8"\n'
          '#EXT-X-STREAM-INF:BANDWIDTH=300,CODECS="avc1.4d401e",SUBTITLES="text"\nindex.m3u8\n')
INDEX = ("#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-TARGETDURATION:6\n#EXT-X-MEDIA-SEQUENCE:0\n"
         "#EXT-X-PLAYLIST-TYPE:EVENT\n#EXT-X-MAP:URI=\"init.mp4\"\n#EXTINF:6.000000,\nseg00000.m4s\n"
         "#EXTINF:4.500000,\nseg00001.m4s\n#EXT-X-ENDLIST\n")
TOKENS = ("-->", " --> ", "00:00:01,000", "00:01.500", "1:02:03:50", "99:99:99,999", "\n", "\n\n",
          "<i>", "</i>", "<b>", "</u>", "<", ">", "&", "&amp;", "&lt;", "{\\i1}", "{\\p1}", "\\N",
          "[Events]", "Format:", "Dialogue:", ",", "WEBVTT", "\ue000", "\ue003", "\u2028", "\x00",
          "\r", "\r\n", "\ufeff")
#: A language, and at most a script and a region after it (zh-hant-tw).
_LANG = re.compile(r"[a-z]{2,3}(-[A-Za-z0-9]{2,8}){0,2}")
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
        got = subtitle_files.words_of(words if isinstance(words, list) else [])
        assert got.lang == "" or _LANG.fullmatch(got.lang)
        assert len(got.title) <= ss.NAME_MAX and "\n" not in got.title
        tracks = ss.tracks_for("/nowhere/x.mkv", tuple(
            ss.Inside(i, "subrip", got.lang, got.title) for i in range(40)))
        assert len(tracks) <= ss.TRACKS_MAX
        assert len({t.name.lower() for t in tracks}) == len(tracks)
        master = ss.master(MASTER, tracks, 1)
        assert all(line.count('"') % 2 == 0 for line in master.splitlines())
        return got

    def make(rng: random.Random) -> list[str]:
        return [fz.mutate_text(rng, rng.choice(("sv", "en", "forced", "sdh", "hi", "pt-BR",
                                               "English", "Svenska", "x")))
                for _ in range(rng.randint(0, 6))]
    fz.fuzz("server-subtitles-name", target, make, seeds=[["hi"], ["en", "hi"], ['"'], [""]])


def test_fuzz_the_tracks_inside_as_the_player_says_them():
    def target(text: str) -> object:
        words = text.split("\n")[:60]
        got = ss.inside_of([track("text", "SRT", text_number=i, language=w[:20], name=w[:128])
                            for i, w in enumerate(words)])
        assert len(got) <= ss.TRACKS_MAX
        assert [t.index for t in got] == list(range(len(got)))
        for t in got:
            assert len(t.title) <= ss.NAME_MAX and "\n" not in t.title
            assert t.lang == "" or _LANG.fullmatch(t.lang), t.lang
        own = ss.master(MASTER, ss.tracks_for("/nowhere/x.mkv", got), 1)
        assert own.count("\n") == 3 + len(got) and own.endswith("\nindex.m3u8\n")
        return got

    def make(rng: random.Random) -> str:
        return fz.mutate_text(rng, NAMES)
    fz.fuzz("server-subtitles-inside", target, make, seeds=[NAMES, ""])


def test_fuzz_a_track_inside_as_it_is_handed_over():
    def target(text: str) -> object:
        g = ss.Growing()
        for part in text.split("\n\n\n")[:20]:
            g.add(part)
            g.add(part)
        got = g.cues()
        assert len(got) <= ss.CUES_MAX and all(c.end > c.start >= 0 for c in got)
        assert [c.start for c in got] == sorted(c.start for c in got)
        ss.master(text, [], 5)
        return got

    def make(rng: random.Random) -> str:
        return fz.mutate_text(rng, rng.choice((VTT, MASTER)))
    fz.fuzz("server-subtitles-growing", target, make, seeds=[VTT, MASTER, ""])


def test_fuzz_the_picture_s_playlist():
    def target(text: str) -> object:
        got = ss.segments_of(text)
        assert got.target >= 1 and all(0 <= x <= 3600 for x in got.lengths)
        for k in range(min(len(got.lengths), 5)):
            w = got.window(k)
            assert w is not None and w[0] <= w[1]
        return got

    def make(rng: random.Random) -> str:
        return fz.mutate_text(rng, INDEX)
    fz.fuzz("server-subtitles-index", target, make, seeds=[INDEX, ""])
    fz.linear(ss.segments_of, lambda n: "#EXTINF:6.0,\nseg.m4s\n" * n, 5000)
