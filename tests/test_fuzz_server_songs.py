"""Fuzzing what the Music place reads of the paired home server's music
(tests/fuzz_util.py; core/server_songs.py): how its scan stands
(``read_state``), a page of its albums and of its songs (``read_albums``,
``read_tracks``), the two laid out as the place's tracks (``tracks_of``,
then core/music.Library), a song's name in the app (``parse``), what is its
viewer's own there - their playlists, a playlist's songs, their starred
songs (``read_lists``, ``read_ids``, ``read_stars``) - and who this
computer is there (core/server_viewer.py: ``read_viewers``, ``kept``, and
``pick``, which never picks a profile the answer did not hold nor one with
a PIN that is not chosen already). The
server is another computer: each gives values of their type and in range -
ids in their own form, a format the app plays as music, plain words no
longer than their most, every song once under a name that is no path - and
never another exception than LinkError for an answer that is no object, a
hang or a RecursionError."""
from __future__ import annotations

import random
import unicodedata

from dopeiptv.core import music
from dopeiptv.core import server_link as sl
from dopeiptv.core import server_songs as ss
from dopeiptv.core import server_viewer as sv
from dopeiptv.core.profiles import COLOURS
from tests import fuzz_util as fz

SID = "c" * 32
AL = "al_" + "a" * 20
STATE = {"walking": True, "ready": False, "failed": False, "limited": False, "folder": "Music",
         "folders": ["Music"], "read": 10, "total": 40, "artists": 3, "albums": 4, "tracks": 30}
ALBUMS = {"items": [{"id": AL, "title": "Honey", "artist": "Robyn", "artist_id": "ar_" + "1" * 20,
                     "year": 2018, "tracks": 2, "duration": 440.5,
                     "cover": "/api/v1/music/tracks/t_" + "1" * 20 + "/cover"},
                    {"id": "al_" + "b" * 20, "title": "Mix", "artist": "", "artist_id": None,
                     "year": None, "tracks": 1, "duration": 0, "cover": None}],
          "total": 2, "next": "c_abc", "walking": False, "scan": STATE}
TRACKS = {"items": [{"id": "t_" + "1" * 20, "title": "Honey", "artist": "Robyn",
                     "artist_id": "ar_" + "1" * 20, "album": "Honey", "album_id": AL, "disc": 1,
                     "track": 1, "year": 2018, "duration": 240.0, "format": "flac",
                     "cover": "http://evil.example/cover.jpg"},
                    {"id": "t_" + "2" * 20, "title": "Missing U", "artist": "Robyn feat. X",
                     "artist_id": "ar_" + "2" * 20, "album": "Honey", "album_id": AL, "disc": 1,
                     "track": 2, "year": 2018, "duration": 200, "format": "mp3", "cover": None},
                    {"id": "t_" + "3" * 20, "title": "", "artist": "", "artist_id": None,
                     "album": "", "album_id": "al_" + "b" * 20, "disc": 0, "track": 0,
                     "year": None, "duration": None, "format": "ogg", "cover": None}],
          "total": 3, "next": None, "walking": False, "scan": STATE}


def _plain(text: object, most: int = ss.TEXT_MAX) -> bool:
    return isinstance(text, str) and len(text) <= most and text == text.strip() \
        and "  " not in text and all(
            unicodedata.category(c)[0] not in "CZ" or c == " " for c in text)


def _cursor_ok(nxt: object) -> bool:
    return nxt is None or (isinstance(nxt, str) and sl._CURSOR.fullmatch(nxt) is not None)


def _check_songs(rows: list) -> None:
    assert len(rows) <= ss.PAGE
    for r in rows:
        assert ss._TID.fullmatch(r.id) and ss._ALID.fullmatch(r.album_id)
        assert r.fmt in ss.FORMATS
        assert _plain(r.title) and r.title and _plain(r.artist) and _plain(r.album)
        assert type(r.disc) is int and 0 <= r.disc <= 999
        assert type(r.track) is int and 0 <= r.track <= 9999
        assert r.year == "" or (r.year.isdigit() and len(r.year) == 4)
        assert r.seconds is None or (type(r.seconds) is float and 0 < r.seconds < 10 ** 6)


def test_fuzz_the_server_s_music_scan():
    def target(answer: object) -> None:
        got = ss.read_state(answer)
        assert type(got.walking) is bool and type(got.failed) is bool and type(got.limited) is bool
        for n in (got.albums, got.artists, got.tracks):
            assert type(n) is int and 0 <= n <= 10 ** 7

    def make(rng: random.Random) -> object:
        return fz.json_value(rng, STATE)
    fz.fuzz("server-songs-state", target, make, allowed=(sl.LinkError,),
            seeds=[STATE, {}, [], None, {"albums": True, "tracks": 1e308}])


def test_fuzz_a_page_of_albums_and_of_songs():
    def target(answers: tuple) -> None:
        albums, songs = answers
        try:
            rows, nxt = ss.read_albums(albums)
        except sl.LinkError:
            rows, nxt = [], None
        assert len(rows) <= ss.PAGE and _cursor_ok(nxt)
        for a in rows:
            assert ss._ALID.fullmatch(a.id) and _plain(a.artist)
        try:
            got, nxt = ss.read_tracks(songs)
        except sl.LinkError:
            got, nxt = [], None
        assert _cursor_ok(nxt)
        _check_songs(got)

    def make(rng: random.Random) -> tuple:
        return fz.json_value(rng, ALBUMS), fz.json_value(rng, TRACKS)
    fz.fuzz("server-songs-pages", target, make,
            seeds=[(ALBUMS, TRACKS), ({}, {}), ([], None), ({"items": {}}, {"items": [[]]})])


def test_fuzz_the_songs_laid_out_as_the_place_s_tracks():
    def target(answers: tuple) -> None:
        albums, songs, sid = answers
        try:
            rows = ss.read_albums(albums)[0]
            got = ss.read_tracks(songs)[0]
        except sl.LinkError:
            return
        tracks = ss.tracks_of(sid, rows, got)
        if not (isinstance(sid, str) and sl._SID.fullmatch(sid)):
            assert tracks == []
            return
        assert len({t.path for t in tracks}) == len(tracks) <= len(got)
        for t in tracks:
            song = ss.parse(t.path)
            assert song is not None and song.sid == sid, t.path
            assert "\\" not in t.path and ".." not in t.path and not t.path.startswith("/")
            assert _plain(t.albumartist)
        lib = music.Library(tracks)
        assert sum(len(a.tracks) for a in lib.albums) == len(tracks)
        # An album is the server's own: no two of its ids in one album.
        for a in lib.albums:
            assert len({ss.parse(t.path).album for t in a.tracks}) == 1

    def make(rng: random.Random) -> tuple:
        sid = SID if rng.random() < 0.9 else fz.odd_value(rng)
        return fz.json_value(rng, ALBUMS), fz.json_value(rng, TRACKS), sid
    fz.fuzz("server-songs-tracks", target, make,
            seeds=[(ALBUMS, TRACKS, SID), (ALBUMS, TRACKS, ""), ({}, TRACKS, SID),
                   (ALBUMS, {"items": TRACKS["items"] * 3}, SID)])


def test_fuzz_a_song_s_name_in_the_app():
    good = ss.name_of(SID, AL, "t_" + "1" * 20, "flac")
    tokens = (ss.PREFIX, "/", "..", "al_", "t_", ".flac", ".exe", "\x00", "%2f", "file://", SID)

    def target(name: object) -> None:
        song = ss.parse(name)
        assert ss.is_song(name) is (song is not None)
        if song is None:
            return
        assert isinstance(name, str)
        assert sl._SID.fullmatch(song.sid) and ss._ALID.fullmatch(song.album)
        assert ss._TID.fullmatch(song.tid) and song.fmt in ss.FORMATS
        assert ss.name_of(song.sid, song.album, song.tid, song.fmt) == name

    def make(rng: random.Random) -> object:
        if rng.random() < 0.1:
            return fz.odd_value(rng)
        return fz.mutate_text(rng, good, tokens=tokens)
    fz.fuzz("server-songs-name", target, make,
            seeds=[good, good + "\n", good.replace(".flac", ".exe"), "", None, 7,
                   good.replace(SID, "../" + SID[3:])])


LISTS = {"items": [{"id": "ml_" + "1" * 20, "name": "Morgon", "tracks": 2, "revision": "a" * 16,
                    "cover": "/api/v1/music/tracks/t_" + "1" * 20 + "/cover"},
                   {"id": "ml_" + "2" * 20, "name": "Star", "tracks": 0, "revision": "b" * 16,
                    "cover": None}],
         "total": 2, "next": "c_abc"}
IDS = {"items": [{"id": "t_" + "1" * 20, "title": "Honey"}, {"id": "t_" + "2" * 20},
                 {"id": "t_" + "1" * 20}], "total": 3, "next": None}
STARS = {"tracks": ["t_" + "2" * 20, "t_" + "1" * 20, "t_" + "2" * 20]}
VIEWERS = {"items": [{"id": "me", "name": "Me", "initials": "ME", "colour": "teal", "emoji": None,
                      "kids": False, "pin": True},
                     {"id": "p_9f", "name": "Lisa", "initials": "L", "colour": "pink",
                      "emoji": "🦊", "kids": True, "pin": False},
                     {"id": "bo", "name": "Bo", "initials": "B", "colour": "green",
                      "emoji": "", "kids": False, "pin": False}],
           "chosen": "bo"}


def test_fuzz_the_viewer_s_playlists_and_stars():
    def target(answers: tuple) -> None:
        lists, ids, stars = answers
        try:
            rows, nxt = ss.read_lists(lists)
        except sl.LinkError:
            rows, nxt = [], None
        assert len(rows) <= ss.PAGE and _cursor_ok(nxt)
        for r in rows:
            assert ss._LID.fullmatch(r.id) and ss._REV.fullmatch(r.revision)
            assert r.name and _plain(r.name, ss.LIST_NAME_MAX)
            assert type(r.count) is int and 0 <= r.count <= ss.LIST_SONGS_MAX
        try:
            got, nxt = ss.read_ids(ids)
        except sl.LinkError:
            got, nxt = [], None
        assert len(got) <= ss.PAGE and _cursor_ok(nxt)
        assert all(ss._TID.fullmatch(t) for t in got)
        try:
            starred = ss.read_stars(stars)
        except sl.LinkError:
            starred = ()
        assert len(starred) <= ss.STARS_MAX and len(set(starred)) == len(starred)
        assert all(ss._TID.fullmatch(t) for t in starred)

    def make(rng: random.Random) -> tuple:
        return fz.json_value(rng, LISTS), fz.json_value(rng, IDS), fz.json_value(rng, STARS)
    fz.fuzz("server-songs-own", target, make,
            seeds=[(LISTS, IDS, STARS), ({}, {}, {}), ([], None, []),
                   ({"items": [LISTS["items"][0]] * 3}, {"items": [[]]}, {"tracks": {}}),
                   ({"items": [{**LISTS["items"][0], "name": "x" * 101}]}, IDS,
                    {"tracks": ["t_" + "1" * 20] * 5 + [None, 7, "../t"]})])


def test_fuzz_who_this_computer_is_on_the_server():
    def target(given: tuple) -> None:
        answer, mine, name, alone = given
        try:
            have = sv.read_viewers(answer)
        except sl.LinkError:
            return
        assert len(have.items) <= sv.MOST and len({v.id for v in have.items}) == len(have.items)
        for v in have.items:
            assert sv._ID.fullmatch(v.id) and v.name and _plain(v.name, sv.NAME_MAX)
            assert v.colour in COLOURS and len(v.emoji) <= sv.EMOJI_MAX
            assert not any(c.isascii() for c in v.emoji)
            assert type(v.kids) is bool and type(v.pin) is bool
            assert isinstance(v.initials(), str)
        assert have.chosen == "" or have.of(have.chosen) is not None
        kept = sv.kept(mine, SID)
        assert kept == "" or sv._ID.fullmatch(kept)
        pid, put = sv.pick(have, kept, name if isinstance(name, str) else "", alone is True)
        assert type(put) is bool
        if not pid:
            assert not put
            return
        who = have.of(pid)
        assert who is not None, "never a profile the server did not name"
        # Chosen there already, or to be chosen - and then never one with a PIN.
        assert put is (pid != have.chosen)
        assert not (put and who.pin)

    def make(rng: random.Random) -> tuple:
        mine = rng.choice(["", f"{SID}:me", f"{SID}:bo", f"{SID}:p_9f", f"{'d' * 32}:bo",
                           f"{SID}:../x"]) if rng.random() < 0.8 else fz.odd_value(rng)
        name = rng.choice(["", "Me", "bo", " BO ", "Lisa", "Ｂｏ"]) \
            if rng.random() < 0.8 else fz.odd_value(rng)
        return fz.json_value(rng, VIEWERS), mine, name, rng.random() < 0.5
    fz.fuzz("server-viewer", target, make, allowed=(),
            seeds=[(VIEWERS, "", "Me", False), (VIEWERS, f"{SID}:me", "", True),
                   ({"items": VIEWERS["items"] * 40, "chosen": "me"}, "", "Bo", False),
                   ({}, "", "", True), ([], None, None, None),
                   ({"items": [{"id": "a", "name": "A", "pin": True}], "chosen": None},
                    f"{SID}:a", "A", True)])
