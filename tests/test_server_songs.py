"""The paired server's music from the desktop (core/server_songs.py, core/
server_relay.py's song path): whether it is shared with this computer, its
catalogue read as from outside into the Music place's own tracks - each
album the server's, under names that are no paths -, a song played through
the app's relay with Range and the key in no address, a cover its JPEG."""
from __future__ import annotations

import urllib.error
import urllib.request
from dataclasses import replace

import pytest

from dopeiptv.core import music, server_songs as ss
from dopeiptv.core import server_link as link
from dopeiptv.core.server_relay import Relay
from dopeiptv.services import server_library as sl
from tests import test_server_api as base
from tests.test_server_library import PNG, _share, _walked
from tests.test_server_link_library import _paired

served = base.served
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
SID = "f" * 32


def _al(n: int) -> str:
    return "al_" + f"{n:020x}"


def _t(n: int) -> str:
    return "t_" + f"{n:020x}"


@pytest.fixture
def shared(served, tmp_path, monkeypatch):
    """A server sharing two albums: one of an artist's with a guest on a
    song (its album artist tagged), one a compilation."""
    from dopeiptv.core import audiotags
    _home, api, _host, settings = served
    root = tmp_path / "Music"
    one, two = root / "Portishead" / "Dummy", root / "Mix"
    one.mkdir(parents=True)
    two.mkdir(parents=True)
    tags = {}
    for n, (folder, title, artist, more) in enumerate((
            (one, "Mysterons", "Portishead", {"albumartist": "Portishead", "date": "1994"}),
            (one, "Sour Times", "Portishead feat. X", {"albumartist": "Portishead"}),
            (two, "Blue", "A", {"album": "Mix"}), (two, "Red", "B", {"album": "Mix"})), 1):
        path = folder / f"{n:02d} {title}.flac"
        path.write_bytes(b"fLaC" + bytes([n]) * 400)
        tags[str(path)] = {"title": title, "artist": artist, "track": str(n),
                           "album": more.get("album", "Dummy"), **more}
    (one / "cover.png").write_bytes(PNG)
    monkeypatch.setattr(audiotags, "probe", lambda p: audiotags.Probe(tags.get(p, {}), 187.5))
    _share(settings, (root, False))
    settings.setValue(sl.K_MUSIC, "true")
    _walked(api, lambda snap: snap.music is not None and len(snap.music.files) == 4)
    return api, one


def test_music_is_looked_for_only_where_this_computer_may_have_it(shared):
    api, _folder = shared
    p = _paired(api)
    # ... and that this server keeps starred songs (its ``music_favorites``).
    assert ss.look(p) == ss.State(albums=2, artists=2, tracks=4, stars=True)
    assert ss.look(replace(p, kids=True)) is None, "a child's device asks nothing"
    assert ss.look(replace(p, scopes=())) is None
    with pytest.raises(link.LinkError):
        ss.open_file(replace(p, kids=True), ss.parse(ss.catalogue(p)[0].path).tid)


def test_a_server_that_shares_no_music_says_so(served):
    _home, api, _host, _settings = served
    p = _paired(api)
    assert ss.look(p) is None
    with pytest.raises(link.LinkError):
        ss.catalogue(p)


def test_the_catalogue_is_the_servers_albums_under_names_that_are_no_paths(shared, tmp_path):
    api, _folder = shared
    p = _paired(api)
    tracks = ss.catalogue(p)
    assert len(tracks) == 4 and all(ss.is_song(t.path) for t in tracks)
    assert not any(str(tmp_path) in t.path for t in tracks), "no path of the server's"
    lib = music.Library(tracks)
    by_title = {a.title: a for a in lib.albums}
    assert set(by_title) == {"Dummy", "Mix"}
    dummy, mix = by_title["Dummy"], by_title["Mix"]
    assert dummy.artist == "Portishead", "a guest on a song leaves the album its artist's"
    assert [t.title for t in dummy.tracks] == ["Mysterons", "Sour Times"] and dummy.year == "1994"
    assert dummy.tracks[1].artist == "Portishead feat. X" and dummy.tracks[0].length == 187.5
    assert mix.artist == music.VARIOUS and [t.artist for t in mix.tracks] == ["A", "B"]
    song = ss.parse(dummy.tracks[0].path)
    assert song is not None and song.sid == p.sid and song.fmt == "flac"
    assert {ss.parse(t.path).album for t in dummy.tracks} == {song.album}


def test_a_song_plays_through_the_relay_with_range_and_nothing_else(shared):
    api, folder = shared
    data = (folder / "01 Mysterons.flac").read_bytes()
    p = _paired(api)
    first = next(t for t in ss.catalogue(p) if t.title == "Mysterons")
    song = ss.parse(first.path)
    relay = Relay(p)
    try:
        url = relay.music_url(song.tid, song.fmt)
        assert p.token not in url and url.endswith(f"/{song.tid}.flac") and relay.owns(url)
        with OPENER.open(url, timeout=10) as r:
            assert r.read() == data and r.headers["Content-Type"] == "audio/flac"
        req = urllib.request.Request(url, headers={"Range": "bytes=4-9"})
        with OPENER.open(req, timeout=10) as r:
            assert r.status == 206 and r.read() == data[4:10]
        for bad in (url.replace(relay.key, "x" * 32), url.replace(song.tid, _t(0)),
                    url.replace(".flac", ".exe")):
            with pytest.raises(urllib.error.HTTPError) as e:
                OPENER.open(bad, timeout=10)
            assert e.value.code == 404
    finally:
        relay.close()


def test_a_cover_is_a_jpeg_and_a_miss_is_none(shared):
    api, _folder = shared
    p = _paired(api)
    tracks = ss.catalogue(p)
    dummy = next(t for t in tracks if t.title == "Mysterons")
    data = ss.cover(p, ss.parse(dummy.path).tid)
    assert data and data[:3] == b"\xff\xd8\xff"
    assert ss.cover(p, _t(0)) is None and ss.cover(p, "../x") is None
    with pytest.raises(link.LinkError):
        ss.open_file(p, "t_../../etc")


def test_what_the_server_says_of_its_music_is_read_as_from_outside():
    rows, cursor = ss.read_tracks({"items": [
        {"id": _t(1), "album_id": _al(1), "title": "X‮" + "y" * 900, "artist": 7,
         "album": "A", "disc": -3, "track": 10 ** 9, "year": 19955, "duration": float("inf"),
         "format": "flac"},
        {"id": "../../etc/passwd", "album_id": _al(1), "format": "flac"},
        {"id": _t(2), "album_id": _al(1), "format": "exe"},
        {"id": _t(3), "album_id": "al_x", "format": "mp3"},
        {"id": _t(4), "album_id": _al(2), "title": "", "format": "mp3", "year": 1999,
         "duration": 61, "disc": 2, "track": 3},
        "not a row"], "next": "<script>"})
    assert [r.id for r in rows] == [_t(1), _t(4)] and cursor is None
    first, second = rows
    assert len(first.title) <= ss.TEXT_MAX and "‮" not in first.title
    assert (first.artist, first.disc, first.track, first.year, first.seconds) == ("", 0, 0, "", None)
    assert (second.title, second.year, second.seconds, second.disc, second.track) == \
        ("?", "1999", 61.0, 2, 3)
    assert ss.read_albums({"items": [{"id": _al(1), "artist": "A\x00B"}, {"id": "al_1"}, 4]}) == \
        ([ss.AlbumRow(_al(1), "AB")], None)
    for bad in (ss.read_tracks, ss.read_albums, ss.read_state):
        with pytest.raises(link.LinkError):
            bad([])
    assert ss.read_state({"walking": 1, "tracks": "9", "albums": 3}) == ss.State(albums=3)


def test_names_are_the_apps_own_and_nothing_else_is_one():
    name = ss.name_of(SID, _al(1), _t(2), "flac")
    assert ss.parse(name) == ss.Song(SID, _al(1), _t(2), "flac")
    for other in ("/home/me/a.flac", "http://127.0.0.1:1/k/" + _t(2) + ".flac", name + "/..",
                  name.replace(".flac", ".exe"), name.replace(SID, "../" + SID[3:]), "", None, 7):
        assert ss.parse(other) is None
    assert music.album_folder(name) == f"{ss.PREFIX}{SID}/{_al(1)}"


def test_albums_stay_the_servers_own():
    def song(n, album, artist, title="A"):
        return ss.SongRow(_t(n), _al(album), f"s{n}", artist, title, 1, n, "", None, "mp3")

    tracks = ss.tracks_of(SID, [ss.AlbumRow(_al(1), "X"), ss.AlbumRow(_al(2), "X"),
                                ss.AlbumRow(_al(3), ""), ss.AlbumRow(_al(4), "")],
                          [song(1, 1, "X"), song(2, 1, "X"), song(3, 2, "X"), song(4, 2, "X & Y"),
                           song(5, 3, "Z"), song(7, 3, "W"), song(6, 4, ""), song(1, 1, "X")])
    assert len(tracks) == 7, "a song named twice is one"
    lib = music.Library(tracks)
    assert len(lib.albums) == 4, "two albums of one title and artist stay two"
    said = {ss.parse(a.tracks[0].path).album: a.artist for a in lib.albums}
    assert said == {_al(1): "X", _al(2): "X", _al(3): music.VARIOUS, _al(4): ""}
    assert ss.tracks_of("not a server", [], [song(1, 1, "X")]) == []
