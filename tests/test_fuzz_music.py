"""Fuzzing what music reads from a person's own files (tests/fuzz_util.py):
a music file's header (core/audiotags.py: FLAC, ID3 and MPEG frames, MP4,
Ogg), a song's words (core/lyrics.py) and the music index kept in the
cache (core/music.py). Each is somebody else's - a NAS a tagger wrote to,
an album copied from anywhere - so the readers never raise, never hang,
never grow faster than their input, and give only fields of their type,
cut to their size."""
from __future__ import annotations

import json
import random

from dopeiptv.core import audiotags, lyrics, mp4_tracks, music, rec_mp4
from tests import fuzz_util as fz
from tests.test_music_core import _id3, _mp3_frame, _ogg_page


def _flac_bytes() -> bytes:
    def block(kind, data, last=False):
        return bytes([kind | (0x80 if last else 0)]) + len(data).to_bytes(3, "big") + data
    info = bytearray(34)
    info[10:18] = ((44100 << 44) | (1 << 41) | (15 << 36) | 44100 * 60).to_bytes(8, "big")
    fields = [b"TITLE=One", b"ARTIST=A", b"DISCNUMBER=1/2", b"LYRICS=la la"]
    body = (3).to_bytes(4, "little") + b"ref" + len(fields).to_bytes(4, "little")
    for f in fields:
        body += len(f).to_bytes(4, "little") + f
    pic = (b"\x00\x00\x00\x03" + (10).to_bytes(4, "big") + b"image/jpeg" + bytes(4) + bytes(16)
           + (4).to_bytes(4, "big") + b"JPEG")
    return b"fLaC" + block(0, bytes(info)) + block(4, body) + block(6, pic, last=True)


def _mp4_bytes() -> bytes:
    def box(name, data):
        return (8 + len(data)).to_bytes(4, "big") + name + data

    def atom(name, val):
        d = (16 + len(val)).to_bytes(4, "big") + b"data" + (1).to_bytes(4, "big") + bytes(4) + val
        return box(name, d)
    ilst = box(b"ilst", atom(b"\xa9nam", b"T") + atom(b"trkn", b"\x00\x00\x00\x03\x00\x09")
               + atom(b"\xa9lyr", b"words") + atom(b"covr", b"PNG"))
    mvhd = box(b"mvhd", bytes(12) + (1000).to_bytes(4, "big") + (90000).to_bytes(4, "big") + bytes(80))
    return box(b"ftyp", b"M4A \x00\x00\x00\x00") + box(b"moov", mvhd + ilst)


def _ogg_bytes() -> bytes:
    head = b"\x01vorbis" + bytes(4) + b"\x02" + (44100).to_bytes(4, "little") + bytes(16)
    tags = b"\x03vorbis" + (3).to_bytes(4, "little") + b"ref" + (1).to_bytes(4, "little") \
        + (9).to_bytes(4, "little") + b"TITLE=Hej"
    return _ogg_page(1, 0, 0, [head], 2) + _ogg_page(1, 1, 0, [tags]) + _ogg_page(1, 2, 44100 * 30, [bytes(9)], 4)


SEEDS = (
    ("a.flac", _flac_bytes()),
    ("a.mp3", _id3([(b"TIT2", b"\x03One"), (b"TPOS", b"\x031/2"), (b"USLT", b"\x03engD\x00words"),
                    (b"APIC", b"\x00image/jpeg\x00\x03\x00JPEG")]) + _mp3_frame(100) + _mp3_frame()),
    ("b.mp3", _mp3_frame() * 4),
    ("a.m4a", _mp4_bytes()),
    ("a.ogg", _ogg_bytes()),
    ("a.opus", _ogg_bytes().replace(b"\x01vorbis", b"OpusHead", 1)),
)
TOKENS = (b"fLaC", b"ID3", b"\xff\xfb", b"Xing", b"VBRI", b"ftyp", b"moov", b"mvhd", b"ilst",
          b"data", b"OggS", b"\x03vorbis", b"OpusTags", b"\xff\xff\xff\xff", b"\x00\x00\x00\x00")


def _probe_ok(got: object) -> str | None:
    if not isinstance(got, audiotags.Probe):
        return f"not a Probe: {type(got)}"
    for k, v in got.tags.items():
        if k not in audiotags._FIELDS or not isinstance(v, str) or len(v) > audiotags.FIELD_MAX:
            return f"field {k!r}: {v!r}"[:200]
    if got.length is not None and not (0 < got.length < 4 * 86400):
        return f"length {got.length!r}"
    if not isinstance(got.lyrics, str) or len(got.lyrics) > audiotags.LYRICS_MAX or "\x00" in got.lyrics:
        return "lyrics"
    return None


def test_fuzz_music_file_headers(tmp_path):
    def make(rng: random.Random):
        name, data = rng.choice(SEEDS)
        return name, fz.mutate_bytes(rng, data, tokens=TOKENS, others=[d for _n, d in SEEDS])

    def run(case):
        name, data = case
        path = tmp_path / name
        path.write_bytes(data)
        got = audiotags.probe(str(path), want_cover=True)
        track = music.track_of(str(path), got.tags, got.length, len(data), 0)
        assert isinstance(track.title, str) and len(track.title) <= music.TEXT_MAX * 2
        lyrics.parse(got.lyrics)
        return got

    fz.fuzz("music_headers", run, make, check=lambda _c, out: _probe_ok(out), seeds=list(SEEDS))


LRC = "[ti:x]\n[offset:-250]\n[00:01.00]a\n[00:02.50][01:00.00]b <00:03.00>c\nplain\n"


def _lyrics_ok(got: object) -> str | None:
    if not isinstance(got, lyrics.Lyrics) or len(got.lines) > lyrics.LINES_MAX:
        return "too many lines"
    for t, w in got.lines:
        if not isinstance(w, str) or len(w) > lyrics.LINE_MAX or any(ord(c) < 0x20 for c in w):
            return f"line {w!r}"[:200]
        if got.timed and not (isinstance(t, float) and t >= 0):
            return f"time {t!r}"
    return None


def test_fuzz_lyrics():
    fz.fuzz("lyrics", lyrics.parse,
            lambda rng: fz.mutate_text(rng, LRC, tokens=("[", "]", ":", ".", "<", ">", "\n", "[00:", "offset")),
            check=lambda _t, out: _lyrics_ok(out), seeds=[LRC, "", "[", "[99:99.999]x"])


def test_lyrics_take_linear_time():
    fz.linear(lyrics.parse, lambda n: "[00:01.00][00:02.00]" * n + "x\n" * n, 2000)
    fz.linear(lyrics.parse, lambda n: "[" + "0" * n, 4000)


INDEX = json.loads(music.dumps([music.Track(path="/m/a/1.flac", title="T", artist="A", album="B",
                                            track=1, disc=1, year="2000", length=12.5, size=3,
                                            mtime=4)],
                               {"/m/a": "/m/a/cover.jpg"}))


def _index_ok(got: object) -> str | None:
    tracks, covers = got  # type: ignore[misc]
    for t in tracks:
        if not isinstance(t, music.Track) or not t.path.startswith("/") \
                or len(t.title) > music.TEXT_MAX or not isinstance(t.track, int):
            return f"track {t!r}"[:200]
    for k, v in covers.items():
        if not (isinstance(k, str) and isinstance(v, str) and v.startswith(k)):
            return f"cover {k!r}: {v!r}"[:200]
    return None


def test_fuzz_music_index():
    def make(rng: random.Random):
        made = fz.to_json(fz.mutate_json(rng, INDEX))
        return made if rng.random() < 0.8 else fz.mutate_text(rng, made)

    def run(text):
        got = music.parse(text)
        music.Library(got[0], got[1])
        return got

    fz.fuzz("music_index", run, make, check=lambda _t, out: _index_ok(out),
            seeds=[json.dumps(INDEX), "", "{}", "[]"])


AWAY = json.loads(music.dumps_away({"/m/a/1.flac": (music.Track(
    path="/m/a/1.flac", title="T", artist="A", album="B", track=1, disc=1, year="2000",
    length=12.5, size=3, mtime=4), 100)}))


def _away_ok(got: object) -> str | None:
    if not isinstance(got, dict) or len(got) > music.TRACKS_MAX:
        return "not the songs that are away"
    for path, kept in got.items():
        t, day = kept
        if not isinstance(t, music.Track) or t.path != path or not path.startswith("/") \
                or len(t.title) > music.TEXT_MAX or not isinstance(day, int) \
                or isinstance(day, bool) or not 0 <= 120 - day <= music.AWAY_DAYS:
            return f"away {path!r}: {kept!r}"[:200]
    return None


def test_fuzz_music_away():
    """The songs a walk did not find, as the cache keeps them (music_away.json)."""
    def make(rng: random.Random):
        made = fz.to_json(fz.mutate_json(rng, AWAY))
        return made if rng.random() < 0.8 else fz.mutate_text(rng, made)

    def run(text):
        got = music.parse_away(text, 120)
        music.away_after([t for t, _ in got.values()], got, [], 121)
        return got

    fz.fuzz("music_away", run, make, check=lambda _t, out: _away_ok(out),
            seeds=[json.dumps(AWAY), "", "{}", "[]"])


def test_fuzz_what_a_finished_recording_is_judged_by(tmp_path):
    """A recording's own packets (rec_mp4._looks) and its MP4's index
    (mp4_tracks.tracks)."""
    from tests.test_rec_mp4 import _aac, _an_mp4, _clocked
    path = tmp_path / "x"

    def index(data: bytes) -> object:
        path.write_bytes(data)
        return mp4_tracks.tracks(str(path))

    def packets(data: bytes) -> object:
        path.write_bytes(data)
        clocks, sounds = rec_mp4._looks(str(path))
        assert rec_mp4._jumped(clocks) >= 0
        return len(sounds)
    whole = _an_mp4((b"vide", [(1500, 40)]), (b"soun", [(1500, 20), (1, 20000)]))
    fz.fuzz("mp4-tracks", index, lambda rng: fz.mutate_bytes(rng, whole), seeds=(whole, b""))
    stream = _clocked([0, 1])[:188 * 40] + _aac(2) * 40 + _aac(6) * 40
    fz.fuzz("recording-looks", packets, lambda rng: fz.mutate_ts(rng, stream), seeds=(stream, b"\x47" * 5000))
