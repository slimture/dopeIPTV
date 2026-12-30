"""Music's core, no Qt: the length, disc and lyrics a file's header gives
(core/audiotags.py), a song's words (core/lyrics.py), and the tracks as
albums and artists, scanned and kept between runs (core/music.py)."""
from __future__ import annotations

import os
import struct
import threading
import time

from dopeiptv.core import audiotags, lyrics, music


# -- files made byte by byte ----------------------------------------------------------------------

def _flac(path, fields, rate=44100, samples=44100 * 185):
    def block(kind, data, last=False):
        return bytes([kind | (0x80 if last else 0)]) + len(data).to_bytes(3, "big") + data
    info = bytearray(34)
    bits = (rate << 44) | (1 << 41) | (15 << 36) | samples
    info[10:18] = bits.to_bytes(8, "big")
    vendor = b"ref"
    body = len(vendor).to_bytes(4, "little") + vendor + len(fields).to_bytes(4, "little")
    for f in fields:
        body += len(f).to_bytes(4, "little") + f
    path.write_bytes(b"fLaC" + block(0, bytes(info)) + block(4, body, last=True))


def _id3(frames: list[tuple[bytes, bytes]]) -> bytes:
    body = b""
    for fid, data in frames:
        body += fid + len(data).to_bytes(4, "big") + b"\x00\x00" + data
    n = len(body)
    sync = bytes([(n >> 21) & 0x7F, (n >> 14) & 0x7F, (n >> 7) & 0x7F, n & 0x7F])
    return b"ID3\x03\x00\x00" + sync + body


def _mp3_frame(xing_frames: int | None = None) -> bytes:
    # MPEG-1 layer III, 128 kbit/s, 44.1 kHz, stereo: 417 bytes a frame.
    head = b"\xff\xfb\x90\x00"
    body = bytearray(413)
    if xing_frames is not None:
        body[32:36] = b"Xing"
        body[36:40] = (1).to_bytes(4, "big")
        body[40:44] = xing_frames.to_bytes(4, "big")
    return head + bytes(body)


def _mp4(path, duration=200, scale=1000, ilst=b""):
    def box(name, data):
        return (8 + len(data)).to_bytes(4, "big") + name + data
    mvhd = box(b"mvhd", b"\x00\x00\x00\x00" + bytes(8) + scale.to_bytes(4, "big")
               + (duration * scale).to_bytes(4, "big") + bytes(80))
    path.write_bytes(box(b"ftyp", b"M4A \x00\x00\x00\x00") + box(b"moov", mvhd + ilst))


def _ogg_page(serial, seq, granule, packets, flags=0):
    table = b""
    data = b""
    for pk in packets:
        n = len(pk)
        table += b"\xff" * (n // 255) + bytes([n % 255])
        data += pk
    return (b"OggS\x00" + bytes([flags]) + struct.pack("<qII", granule, serial, seq)
            + b"\x00\x00\x00\x00" + bytes([len(table)]) + table + data)


def _opus(path, seconds=61.0):
    head = b"OpusHead\x01\x02" + (312).to_bytes(2, "little") + (48000).to_bytes(4, "little") + bytes(3)
    vendor = b"libopus"
    comments = [b"TITLE=Hej", b"ARTIST=Robyn", b"ALBUM=Honey", b"TRACKNUMBER=4",
                b"DISCNUMBER=1", b"LYRICS=Never gonna"]
    tags = b"OpusTags" + len(vendor).to_bytes(4, "little") + vendor + len(comments).to_bytes(4, "little")
    for c in comments:
        tags += len(c).to_bytes(4, "little") + c
    granule = int(seconds * 48000) + 312
    path.write_bytes(_ogg_page(7, 0, 0, [head], 2) + _ogg_page(7, 1, 0, [tags])
                     + _ogg_page(7, 2, granule, [b"\x00" * 50], 4))


# -- core/audiotags.py ----------------------------------------------------------------------------

def test_flac_gives_its_length_disc_and_lyrics(tmp_path):
    f = tmp_path / "a.flac"
    _flac(f, [b"TITLE=Jail", b"DISCNUMBER=2/2", b"ALBUMARTIST=Kanye West",
              b"UNSYNCEDLYRICS=Guess who's going to jail tonight"])
    got = audiotags.probe(str(f))
    assert got.length == 185.0
    assert got.tags["disc"] == "2/2" and audiotags.number(got.tags["disc"]) == 2
    assert got.tags["albumartist"] == "Kanye West"
    assert got.lyrics.startswith("Guess who")
    assert "unsyncedlyrics" not in got.tags


def test_an_mp3_s_length_from_its_xing_frame_else_its_bit_rate(tmp_path):
    vbr = tmp_path / "v.mp3"
    vbr.write_bytes(_id3([(b"TIT2", b"\x03One")]) + _mp3_frame(xing_frames=1000) + _mp3_frame() * 3)
    assert round(audiotags.probe(str(vbr)).length, 2) == round(1000 * 1152 / 44100, 2)
    cbr = tmp_path / "c.mp3"
    cbr.write_bytes(_id3([(b"TIT2", b"\x03Two")]) + _mp3_frame() * 300)
    assert round(audiotags.probe(str(cbr)).length, 1) == round(300 * 417 * 8 / 128000, 1)
    raw = tmp_path / "raw.mp3"
    raw.write_bytes(_mp3_frame() * 30)
    assert audiotags.probe(str(raw)).length is not None


def test_id3_disc_compilation_lyrics_and_an_album_artist_of_its_own(tmp_path):
    f = tmp_path / "t.mp3"
    uslt = b"\x03eng" + b"Verse\x00" + b"Line one\nLine two"
    txxx = b"\x03ALBUM ARTIST\x00Various"
    f.write_bytes(_id3([(b"TIT2", b"\x03Song"), (b"TPOS", b"\x031/2"), (b"TCMP", b"\x031"),
                        (b"USLT", uslt), (b"TXXX", txxx)]) + _mp3_frame() * 5)
    got = audiotags.probe(str(f))
    assert got.tags["disc"] == "1/2" and got.tags["compilation"] == "1"
    assert got.tags["albumartist"] == "Various"
    assert got.lyrics == "Line one\nLine two"


def test_an_id3_tag_s_several_artists_are_kept_apart(tmp_path):
    f = tmp_path / "t.mp3"
    f.write_bytes(_id3([(b"TIT2", b"\x03Stars"), (b"TRCK", b"\x031\x002"),
                        (b"TPE1", "\x03¥$\x00Ye\x00Ty Dolla $ign\x00".encode()),
                        (b"TPE2", b"\x01" + "Ye".encode("utf-16") + b"\x00\x00"
                         + "Ty Dolla $ign".encode("utf-16")),
                        (b"TXXX", b"\x03DISCNUMBER\x002")]) + _mp3_frame() * 5)
    tags = audiotags.probe(str(f)).tags
    assert tags["artist"] == "¥$, Ye, Ty Dolla $ign"
    assert tags["albumartist"] == "Ye, Ty Dolla $ign"
    assert tags["track"] == "1" and tags["disc"] == "2" and tags["title"] == "Stars"


def test_what_an_older_reader_got_wrong_is_read_again_and_nothing_else(tmp_path):
    def t(name, **kw):
        return music.Track(path="/m/" + name, title="x", size=1, mtime=9, **kw)
    kept = [t("a.mp3", artist="Robyn"), t("b.flac", artist="AyBee"), t("c.m4a", length=3.0)]
    wrong = [t("d.mp3", artist="YeTy Dolla $ign"), t("e.m4a"), t("f.opus")]
    text = music.dumps(kept + wrong)
    assert music.parse(text)[0] == kept + wrong
    old = text.replace('"r":%d,' % music.READER, "")
    assert old != text
    assert [x.path for x in music.parse(old)[0] if x.mtime == 0] == [x.path for x in wrong]
    away = music.dumps_away({x.path: (x, 5) for x in kept + wrong})
    assert all(x.mtime == 9 for x, _d in music.parse_away(away, 6).values())
    got = music.parse_away(away.replace('"r":%d,' % music.READER, ""), 6)
    assert [p for p, (x, _d) in got.items() if x.mtime == 0] == [x.path for x in wrong]


def test_mp4_length_disc_and_lyrics(tmp_path):
    def data(val, kind=1):
        return (16 + len(val)).to_bytes(4, "big") + b"data" + kind.to_bytes(4, "big") + bytes(4) + val

    def atom(name, val):
        d = data(val)
        return (8 + len(d)).to_bytes(4, "big") + name + d
    ilst_body = (atom(b"\xa9nam", b"Dancing") + atom(b"disk", b"\x00\x00\x00\x02\x00\x02")
                 + atom(b"\xa9lyr", b"On my own"))
    ilst = (8 + len(ilst_body)).to_bytes(4, "big") + b"ilst" + ilst_body
    f = tmp_path / "x.m4a"
    _mp4(f, duration=245, ilst=ilst)
    got = audiotags.probe(str(f))
    assert got.length == 245.0
    assert got.tags["title"] == "Dancing" and got.tags["disc"] == "2"
    assert got.lyrics == "On my own"


def test_an_mp4_header_behind_all_the_sound_is_found(tmp_path):
    first = tmp_path / "first.m4a"
    name = b"Dancing"
    data = (16 + len(name)).to_bytes(4, "big") + b"data" + (1).to_bytes(4, "big") + bytes(4) + name
    atom = (8 + len(data)).to_bytes(4, "big") + b"\xa9nam" + data
    _mp4(first, duration=245, ilst=(8 + len(atom)).to_bytes(4, "big") + b"ilst" + atom)
    raw = first.read_bytes()
    ftyp, moov = raw[:16], raw[16:]
    sound = 5 * 1024 * 1024
    for n, box in enumerate(((8 + sound).to_bytes(4, "big") + b"mdat",
                             (1).to_bytes(4, "big") + b"mdat" + (16 + sound).to_bytes(8, "big"))):
        last = tmp_path / f"last{n}.m4a"
        last.write_bytes(ftyp + box + bytes(sound) + moov)
        got = audiotags.probe(str(last))
        assert got.length == 245.0 and got.tags == {"title": "Dancing"}
    never = tmp_path / "never.m4a"
    never.write_bytes(ftyp + bytes(4) + b"mdat" + moov)        # to the file's end
    assert audiotags.probe(str(never)).tags == {}


def test_an_opus_file_s_tags_before_a_large_picture(tmp_path):
    f = tmp_path / "s.opus"
    fields = [b"TITLE=Hej", b"ARTIST=Robyn", b"METADATA_BLOCK_PICTURE=" + b"A" * 700_000]
    tags = b"OpusTags" + (0).to_bytes(4, "little") + len(fields).to_bytes(4, "little")
    for c in fields:
        tags += len(c).to_bytes(4, "little") + c
    head = b"OpusHead\x01\x02" + (312).to_bytes(2, "little") + (48000).to_bytes(4, "little") + bytes(3)
    pages = [_ogg_page(7, 0, 0, [head], 2)]
    laces = [255] * (len(tags) // 255) + [len(tags) % 255]
    at = 0
    for i in range(0, len(laces), 255):
        part = laces[i:i + 255]
        pages.append(b"OggS\x00" + bytes([1 if i else 0]) + struct.pack("<qII", 0, 7, 1 + i)
                     + bytes(4) + bytes([len(part)]) + bytes(part) + tags[at:at + sum(part)])
        at += sum(part)
    f.write_bytes(b"".join(pages) + _ogg_page(7, 9999, 48000 * 9 + 312, [bytes(50)], 4))
    got = audiotags.probe(str(f))
    assert got.tags == {"title": "Hej", "artist": "Robyn"} and got.length == 9.0


def test_an_opus_file_s_tags_and_length(tmp_path):
    f = tmp_path / "s.opus"
    _opus(f, 61.0)
    got = audiotags.probe(str(f))
    assert got.tags == {"title": "Hej", "artist": "Robyn", "album": "Honey", "track": "4",
                        "disc": "1"}
    assert got.length == 61.0
    assert got.lyrics == "Never gonna"


def test_a_number_in_another_script_or_too_long_is_none():
    assert audiotags.number("3/12") == 3 and audiotags.number("03") == 3
    assert audiotags.number("²") == 0 and audiotags.number("12345") == 0
    assert audiotags.number("") == 0 and audiotags.number("x") == 0


def test_a_wav_is_never_measured_as_mpeg(tmp_path):
    f = tmp_path / "a.wav"
    f.write_bytes(b"RIFF" + b"\xff\xfb\x90\x00" * 100)
    assert audiotags.probe(str(f)).length is None


# -- core/lyrics.py -------------------------------------------------------------------------------

LRC = """[ti:Song]
[ar:Someone]
[offset:+500]
[00:12.00]First line
[00:15.50][01:30.00]Chorus <00:16.00>word
[00:20]Third
"""


def test_an_lrc_follows_the_song():
    got = lyrics.parse(LRC)
    assert got.timed
    assert [w for _t, w in got.lines] == ["First line", "Chorus word", "Third", "Chorus word"]
    assert got.lines[0][0] == 11.5           # the offset moves the words earlier
    assert got.at(5.0) == -1
    assert got.lines[got.at(16.0)][1] == "Chorus word"
    assert got.lines[got.at(100.0)][1] == "Chorus word"


def test_words_without_times_are_kept_as_they_are():
    got = lyrics.parse("Line one\n\n\nLine two\x1b[31m\n")
    assert not got.timed and got.at(10) == -1
    assert [w for _t, w in got.lines] == ["Line one", "", "Line two[31m"]


def test_the_lrc_beside_the_song_comes_before_its_tags(tmp_path):
    song = tmp_path / "03 Jail.flac"
    song.write_bytes(b"")
    assert not lyrics.of(str(song), "")
    assert lyrics.of(str(song), "From the tags").lines == [(None, "From the tags")]
    (tmp_path / "03 jail.LRC").write_text("[00:01.00]From the file", encoding="utf-8")
    assert lyrics.of(str(song), "From the tags").lines == [(1.0, "From the file")]


def test_an_lrc_that_is_a_link_is_not_read(tmp_path):
    target = tmp_path / "secret.txt"
    target.write_text("[00:01.00]secret", encoding="utf-8")
    song = tmp_path / "a.mp3"
    song.write_bytes(b"")
    os.symlink(target, tmp_path / "a.lrc")
    assert lyrics.beside(str(song)) == ""


# -- core/music.py --------------------------------------------------------------------------------

def test_a_file_without_tags_is_named_by_its_name_and_folders():
    t = music.track_of("/m/Abba/Gold/CD2/1-03 - Dancing Queen.mp3")
    assert (t.title, t.track, t.disc, t.album) == ("Dancing Queen", 3, 1, "Gold")
    t = music.track_of("/m/Abba/Gold/CD2/04 Waterloo.mp3")
    assert (t.title, t.track, t.disc, t.album) == ("Waterloo", 4, 2, "Gold")
    t = music.track_of("/m/x/Hello.flac", {"title": "Hi", "track": "7/9", "date": "2001-02-03"})
    assert (t.title, t.track, t.year) == ("Hi", 7, "2001")


def _t(path, **kw):
    return music.Track(path=path, title=kw.pop("title", os.path.basename(path)), **kw)


def test_albums_artists_and_a_compilation():
    tracks = [
        _t("/m/a/1.flac", artist="The Knife", album="Silent Shout", track=2, year="2006"),
        _t("/m/a/0.flac", artist="The Knife", album="Silent Shout", track=1, year="2006"),
        _t("/m/b/1.flac", artist="ABBA", album="Gold", track=1, disc=2),
        _t("/m/b/2.flac", artist="ABBA", album="Gold", track=1, disc=1),
        _t("/m/c/1.flac", artist="Robyn", album="Hits 2020", track=1),
        _t("/m/c/2.flac", artist="Lykke Li", album="Hits 2020", track=2),
        _t("/m/d/1.flac", artist="Someone", album="Hits 2020", track=1),
        _t("/m/e/x.flac", albumartist="Kanye West", artist="Kanye West feat. Jay-Z",
           album="Donda", track=1),
        _t("/m/e/y.flac", albumartist="Kanye West", artist="Kanye West", album="Donda", track=2),
    ]
    lib = music.Library(tracks, covers={"/m/a": "/m/a/cover.jpg"})
    names = [(a.artist, a.title) for a in lib.albums]
    assert names == [("ABBA", "Gold"), ("Kanye West", "Donda"), ("The Knife", "Silent Shout"),
                     ("Someone", "Hits 2020"), (music.VARIOUS, "Hits 2020")]
    gold = lib.albums[0]
    assert [t.path for t in gold.tracks] == ["/m/b/2.flac", "/m/b/1.flac"] and gold.discs == 2
    knife = lib.albums[2]
    assert [t.track for t in knife.tracks] == [1, 2] and knife.cover == "/m/a/cover.jpg"
    assert [p.name for p in lib.artists] == ["ABBA", "Kanye West", "The Knife", "Someone",
                                             music.VARIOUS]       # "The" aside
    assert len(lib) == 9 and lib.album_of["/m/e/x.flac"].title == "Donda"
    artists, albums, songs = lib.matching("knife")
    assert [p.name for p in artists] == ["The Knife"]
    assert [a.title for a in albums] == ["Silent Shout"] and len(songs) == 2
    assert lib.matching("hits")[1][0].title == "Hits 2020"


def test_names_of_signs_alone_are_names_of_their_own():
    def one(n, artist, album, title="T"):
        return _t(f"/m/{n}/1.flac", artist=artist, albumartist=artist, album=album, title=title)
    tracks = [one(1, "¥$", "Vultures 1"), one(2, "¥＄", "Vultures 2"), one(3, "!!!", "Louden Up Now"),
              one(4, "Ed Sheeran", "+"), one(5, "Ed Sheeran", "÷"), one(6, "Ed Sheeran", "÷ (Deluxe)"),
              one(7, "Ed Sheeran", "= (Deluxe)"), one(8, "Ye", "Donda"), one(9, "ABBA", "Gold"),
              one(10, "$uicideboy$", "(What's) New"), _t("/m/none/a.mp3", album="Loose"),
              _t("/m/¥/b.flac", artist="¥$, Ye, Ty Dolla $ign", albumartist="¥$", album="Vultures 1",
                 track=2)]
    lib = music.Library(tracks)
    assert [(p.name, len(p.albums)) for p in lib.artists] == [
        ("!!!", 1), ("¥$", 2), ("ABBA", 1), ("Ed Sheeran", 4), ("$uicideboy$", 1), ("Ye", 1), ("", 1)]
    assert [len(a.tracks) for a in lib.artists[1].albums] == [2, 1]
    artists, albums, songs = lib.matching("¥$")
    assert [p.name for p in artists] == ["¥$"] and len(albums) == 2 and len(songs) == 3
    assert [a.title for a in lib.matching(" ÷ ")[1]] == ["÷", "÷ (Deluxe)"]
    assert lib.matching("★") == ([], [], [])
    assert len(lib.matching("  ")[2]) == len(tracks)
    # Every other album and artist keeps the key it had: the home server's
    # ids are made of them, and the music apps keep those.
    gold = lib.album_of["/m/9/1.flac"]
    assert gold.key == music._ident("abba", "gold", "") == "b9626e49ccaa6531"
    assert lib.album_of["/m/10/1.flac"].key == music._ident("uicideboy", "what s new", "")
    assert next(p for p in lib.artists if p.name == "Ye").key == music._ident("ye")


def test_the_index_is_kept_and_read_back_as_from_outside(tmp_path):
    t = _t("/m/a/1.flac", artist="A", album="B", track=3, disc=1, year="1999", length=200.5,
           size=10, mtime=20)
    kept = tmp_path / "music.json"
    assert music.save(str(kept), [t], {"/m/a": "/m/a/cover.jpg"})
    assert oct(kept.stat().st_mode & 0o777) == "0o600"
    assert music.load(str(kept)) == ([t], {"/m/a": "/m/a/cover.jpg"})
    bad = ('{"v":1,"tracks":[["rel.flac","x","","","",1,1,"",1,0,1,1],'
           '["/a.exe","x","","","",1,1,"",1,0,1,1],["/ok.mp3",5,"","","",-1,true,"19",'
           '"long",1,1,1]],"covers":{"/m":"/etc/passwd","/n":"/n/c.jpg"}}')
    tracks, covers = music.parse(bad)
    assert [x.path for x in tracks] == ["/ok.mp3"]
    assert tracks[0].title == "ok.mp3" and tracks[0].track == 0 and tracks[0].length is None
    assert covers == {"/n": "/n/c.jpg"}
    assert music.parse("[]") == ([], {}) and music.parse(b"\xff") == ([], {})


def test_a_scan_reads_only_what_changed(tmp_path):
    root = tmp_path / "Music"
    album = root / "Artist" / "Album"
    (album / "CD1").mkdir(parents=True)
    (album / "cover.jpg").write_bytes(b"x")
    (album / "CD1" / "01 One.flac").write_bytes(b"1")
    (album / "CD1" / "02 Two.mp3").write_bytes(b"2")
    (root / ".hidden").mkdir()
    (root / ".hidden" / "a.mp3").write_bytes(b"h")
    (root / "@eaDir").mkdir()
    (root / "@eaDir" / "b.mp3").write_bytes(b"h")
    (root / "Film").mkdir()
    (root / "Film" / "theme.mp3").write_bytes(b"t")
    (root / "Film" / "film.mkv").write_bytes(b"v")
    os.symlink(album, root / "link")
    read: list[str] = []

    def probe(path):
        read.append(os.path.basename(path))
        return audiotags.Probe({"artist": "A"}, 10.0)
    scan = music.Scan([str(root)], probe=probe)
    while not scan.step(0.5):
        pass
    assert sorted(read) == ["01 One.flac", "02 Two.mp3"]
    assert {t.title for t in scan.tracks} == {"One", "Two"}
    assert scan.covers == {str(album): str(album / "cover.jpg")}
    lib = music.Library(scan.tracks, scan.covers)
    assert len(lib.albums) == 1 and lib.albums[0].title == "Album"
    assert lib.albums[0].cover.endswith("cover.jpg")
    read.clear()
    (album / "CD1" / "02 Two.mp3").write_bytes(b"22")
    again = music.Scan([str(root)], known=scan.tracks, probe=probe)
    while not again.step(0.5):
        pass
    assert read == ["02 Two.mp3"] and len(again.tracks) == 2


def test_a_scan_stops_when_cancelled_and_at_its_limits(tmp_path, monkeypatch):
    for i in range(5):
        (tmp_path / f"{i}.mp3").write_bytes(b"x")
    monkeypatch.setattr(music, "TRACKS_MAX", 3)
    scan = music.Scan([str(tmp_path)], probe=lambda p: audiotags.Probe({}))
    while not scan.step(1.0):
        pass
    assert len(scan.tracks) == 3
    stop = music.Scan([str(tmp_path)], probe=lambda p: audiotags.Probe({}))
    stop.cancel()
    assert stop.step(1.0) and stop.tracks == []


def test_a_walk_under_way_shows_what_it_has_and_keeps_what_was_shown(tmp_path):
    names = [f"{n:02}.mp3" for n in range(40)]
    for name in names:
        (tmp_path / name).write_bytes(b"x")
    was = music.track_of(str(tmp_path / "39.mp3"), {"title": "Old"}, None, 1, 1)
    away = music.track_of(str(tmp_path / "away.mp3"), {"title": "Away"}, None, 1, 1)
    ticks = iter(range(1000))
    scan = music.Scan([str(tmp_path)], known=[was], clock=lambda: next(ticks))
    scan.showing([was], {"k": "cover"})
    scan.remember([away])
    assert not scan.step(3), "one folder of many songs does not hold the slice"
    tracks, covers = scan.so_far()
    assert [os.path.basename(t.path) for t in tracks] == [*names[:music.READERS], "39.mp3"]
    assert covers == {"k": "cover"}
    while not scan.step(3):
        pass
    assert [os.path.basename(t.path) for t in scan.tracks] == names


def test_a_slow_share_s_songs_and_folders_are_read_several_at_once(tmp_path, monkeypatch):
    """One at a time, a large share took as many round trips one after the other."""
    for d in range(4):
        (tmp_path / str(d)).mkdir()
        for n in range(8):
            (tmp_path / str(d) / f"{n}.mp3").write_bytes(b"x")
    lock, now, most = threading.Lock(), {"probe": 0, "list": 0}, {"probe": 0, "list": 0}

    def busy(kind):
        with lock:
            now[kind] += 1
            most[kind] = max(most[kind], now[kind])
        time.sleep(0.03)
        with lock:
            now[kind] -= 1
    real = music._entries
    monkeypatch.setattr(music, "_entries", lambda d: (busy("list"), real(d))[1])
    scan = music.Scan([str(tmp_path)], probe=lambda _p: (busy("probe"), audiotags.Probe({}))[1])
    while not scan.step():
        pass
    assert 1 < most["probe"] <= music.READERS and 1 < most["list"] <= music.READERS
    want = [os.path.join(str(tmp_path), str(d), f"{n}.mp3") for d in range(4) for n in range(8)]
    assert [t.path for t in scan.tracks] == want and scan.read == 32

    gone = music.Scan([str(tmp_path)])
    gone.cancel()
    assert gone.step() and not gone.tracks, "cancelled: no reader is asked for anything more"
