"""Music over real paired TLS, including authenticated range and keyed HLS."""
import json
import os
import re
import shutil
import subprocess
import threading
from urllib.parse import urljoin

import pytest

from dopeiptv.core import music_lists, profiles, sync
from dopeiptv.services import server_library as sl
from tests import test_server_api as base
from tests.own_player import needs_player
from tests.test_server_api import Client, _pair
from tests.test_server_library import PNG, _get, _share, _walked

served = base.served
ROOT = "/api/v1/music/"


def test_new_shelf_reuses_tags_only_for_files_still_in_the_share(tmp_path, monkeypatch):
    from dopeiptv.core import app_folders, audiotags
    from dopeiptv.services import server_music

    monkeypatch.setattr(app_folders, "cache", lambda: str(tmp_path / "cache"))
    folder = tmp_path / "Music"
    folder.mkdir()
    files = [folder / f"{n}.flac" for n in range(10)]
    for path in files:
        path.write_bytes(b"song")
    reads = []

    def probe(path):
        reads.append(path)
        return audiotags.Probe({"title": f"Title {len(reads)}"})

    monkeypatch.setattr(audiotags, "probe", probe)

    def restart():
        shelf = sl.Shelf(None, sl.LibIds(b"test"))
        share = shelf._folder_of(sl.Shared(str(folder), False))
        return [t for t, _ in server_music.scan(shelf, share, {"audio_paths": list(map(str, files))})]

    original = restart()
    assert len(original) == len(reads) == 10
    reads.clear()
    assert restart() == original and not reads
    files[0].unlink()
    files[1].write_bytes(b"new metadata")
    modified = restart()
    assert reads == [str(files[1])]
    assert modified[0].title == "Title 1" and modified[1:] == original[2:]
    assert len(modified) == 9


def test_enable_music_in_an_existing_share_while_reading_tags(served, tmp_path, monkeypatch):
    """A phone can open Music as soon as the server advertises it."""
    from dopeiptv.core import audiotags
    home, api, host, settings = served
    folder = tmp_path / "Already shared"
    folder.mkdir()
    (folder / "video.mkv").write_bytes(b"movie")
    for i in range(3):
        (folder / f"{i}.flac").write_bytes(b"fLaC")
    _share(settings, (folder, False))
    _walked(api)
    phone = Client(api, _pair(api)[0])
    reading = threading.Event()
    release = threading.Event()

    def probe(path):
        if path.endswith("1.flac"):
            reading.set()
            assert release.wait(10)
        return audiotags.Probe({"artist": "Test"})

    monkeypatch.setattr(audiotags, "probe", probe)
    settings.setValue(sl.K_MUSIC, "true")
    api.library.look()
    try:
        assert reading.wait(5)
        assert "music" in phone.call("GET", "/api/v1/info")[2]["capabilities"]
        status, _, page = phone.call("GET", ROOT + "albums")
        assert status == 200 and page["walking"], page
        assert page["scan"]["read"] == 1 and page["scan"]["total"] == 3
        assert page["scan"] == phone.call("GET", ROOT + "status")[2]
        assert page["scan"] == home.status("http://127.0.0.1:3675")["library"]["music"]
        assert str(tmp_path) not in str(page)
    finally:
        release.set()
    _walked(api, lambda s: s.music and len(s.music.files) == 3)
    page = phone.call("GET", ROOT + "tracks")[2]
    assert not page["walking"] and page["total"] == 3
    assert page["scan"]["ready"] and page["scan"]["albums"] == page["scan"]["artists"] == 1
    assert page["scan"]["tracks"] == 3
    before = api.library.snapshot().version
    folder.rename(tmp_path / "Offline")
    _walked(api, lambda s: s.version != before)
    missing = phone.call("GET", ROOT + "status")[2]
    assert missing["failed"] and not missing["walking"] and not missing["ready"]
    assert not missing["tracks"]
    folder.mkdir()
    before = api.library.snapshot().version
    _walked(api, lambda s: s.version != before)
    empty = phone.call("GET", ROOT + "status")[2]
    assert empty["ready"] and not empty["tracks"] and not empty["failed"]


def test_music_scan_cut_short_is_not_an_empty_or_complete_library(served, tmp_path):
    _, api, _, settings = served
    root = tmp_path / "Collection"
    album = root / "Album"
    album.mkdir(parents=True)
    (root / "First.flac").write_bytes(b"fLaC")
    (album / "Second.flac").write_bytes(b"fLaC")
    settings.setValue(sl.K_TRACK_LIMIT, "1")
    settings.setValue(sl.K_VIDEO_LIMIT, "1")
    (root / "First.mp4").write_bytes(b"movie")
    (root / "Second.mp4").write_bytes(b"movie")
    settings.setValue(sl.K_MUSIC, "true")
    _share(settings, (root, False))
    _walked(api, lambda s: s.music and len(s.music.files) == 1)
    phone = Client(api, _pair(api)[0])
    scan = phone.call("GET", ROOT + "albums")[2]["scan"]
    assert scan["failed"] and scan["limited"] and not scan["ready"] and not scan["walking"]
    assert scan["tracks"] == 1
    assert api.library.summary()["video_limited"]
    settings.setValue(sl.K_TRACK_LIMIT, "10")
    _walked(api, lambda s: s.music and len(s.music.files) == 2)
    scan = phone.call("GET", ROOT + "status")[2]
    assert scan["ready"] and not scan["limited"] and not scan["failed"]
    assert api.library.summary()["video_limited"]
    settings.setValue(sl.K_VIDEO_LIMIT, "2")
    _walked(api, lambda s: s.music and not api.library.summary().get("video_limited"))
    assert not api.library.summary().get("video_limited")


def test_server_walk_counts_songs_and_videos_separately_even_in_one_large_folder(tmp_path):
    from dopeiptv.core import library
    state = library.new_walk(str(tmp_path))
    state["audio_paths"] = []
    names = [f"song{i}.flac" for i in range(100_001)] + ["video.mp4", "video2.mp4"]
    state["walker"] = iter([(str(tmp_path), [], names)])
    assert library.walk_slice(state, clock=lambda: 0, server_limits=(2, 100_000)) == (True, False)
    assert state["files"] == 100_002 and len(state["audio_paths"]) == 100_000
    assert state["music_limited"] and not state.get("video_limited")


@pytest.fixture
def songs(served, tmp_path):
    home, api, host, settings = served
    folder = tmp_path / "Record"
    folder.mkdir()
    for i, name in enumerate(("One", "Two", "Three"), 1):
        (folder / f"0{i} {name}.flac").write_bytes(b"fLaC" + bytes([i]) * 128)
    (folder / "cover.png").write_bytes(PNG)
    private = tmp_path / "Hidden.flac"
    private.write_bytes(b"private")
    os.symlink(private, folder / "Secret.flac")
    _share(settings, (folder, True))
    _walked(api, lambda s: bool(s.folders))
    token, _ = _pair(api)
    c = Client(api, token)
    assert "music" not in c.call("GET", "/api/v1/info")[2]["capabilities"]
    assert c.call("GET", ROOT + "tracks")[0] == 404
    settings.setValue(sl.K_MUSIC, "true")
    _walked(api, lambda s: s.music is not None)
    return api, c, settings, folder


def test_album_cover_on_paired_tls_prefers_local_then_tags_then_server_search(songs, monkeypatch):
    from dopeiptv.core import audiotags
    from dopeiptv.providers import album_art
    from dopeiptv.services import server_art, server_lineup

    api, c, settings, folder = songs
    cover = c.call("GET", ROOT + "albums")[2]["items"][0]["cover"]
    assert cover.startswith(ROOT + "tracks/")
    lookups, images = [], []
    tags = {"artist": "A", "album": "Record"}
    url = "https://is2-ssl.mzstatic.com/image/thumb/Music1/ab/600x600bb.jpg"

    def search(path, fields):
        lookups.append((path, fields))
        return url

    def jpeg(address, side, online):
        images.append(address)
        return server_lineup.to_picture(PNG, side, "JPEG")

    monkeypatch.setattr(album_art, "lookup", search)
    monkeypatch.setattr(server_art, "_jpeg", jpeg)
    assert _get(api, c.token, cover)[0] == 200
    (folder / "cover.png").unlink()
    _walked(api, lambda s: s.music and all(not it.picture for it in s.music.files.values()))
    monkeypatch.setattr(audiotags, "read_tags", lambda path, want_cover: (tags, PNG))
    assert _get(api, c.token, cover)[0] == 200
    monkeypatch.setattr(audiotags, "read_tags", lambda path, want_cover: (tags, None))
    settings.setValue("music_art_online", "false")
    assert _get(api, c.token, cover)[0] == 404
    assert not lookups and not images
    settings.setValue("music_art_online", "true")
    for _ in range(2):
        status, headers, data = _get(api, c.token, cover)
        assert status == 200 and headers["Content-Type"] == "image/jpeg" and data.startswith(b"\xff\xd8")
    assert lookups[0][1] == tags and images == [url]
    settings.setValue("music_art_online", "false")
    assert _get(api, c.token, cover)[0] == 404


def test_an_artist_of_signs_alone_is_found_where_it_is(songs, monkeypatch):
    from dopeiptv.core import audiotags

    api, c, settings, folder = songs
    names = {"01 One.flac": "¥$", "02 Two.flac": "!!!"}
    monkeypatch.setattr(audiotags, "probe", lambda path: audiotags.Probe(
        {k: names.get(os.path.basename(path), "") for k in ("artist", "albumartist")}))
    for path in folder.glob("*.flac"):
        os.utime(path, (1, 1))
    _walked(api, lambda s: s.music is not None and any(
        r["name"] == "¥$" for r in s.music.rows["artists"].values()))
    q = "?q=%C2%A5%24"
    assert [r["name"] for r in c.call("GET", ROOT + "artists")[2]["items"]] == ["", "!!!", "¥$"]
    assert [r["name"] for r in c.call("GET", ROOT + "artists" + q)[2]["items"]] == ["¥$"]
    assert [r["artist"] for r in c.call("GET", ROOT + "tracks" + q)[2]["items"]] == ["¥$"]
    # The music apps' own search (services/server_subsonic.py) the same.
    from dopeiptv.services import server_subsonic as ss
    assert [ss._matches([], "¥$", n) for n in ("¥$, Ye", "!!!", "")] == [True, False, False]
    assert ss._matches([], "", "anything")


def test_music_catalogue_and_private_folders(songs):
    api, c, settings, folder = songs
    assert "music" in c.call("GET", "/api/v1/info")[2]["capabilities"]
    assert c.call("GET", ROOT + "tracks", token="")[0] == 401
    kids = Client(api, _pair(api, kids=True)[0])
    assert "music" not in kids.call("GET", "/api/v1/info")[2]["capabilities"]
    assert kids.call("GET", ROOT + "tracks")[0] == 404
    assert kids.call("GET", ROOT + "status")[0] == 404
    assert c.call("GET", ROOT + "status", token="")[0] == 401
    one = c.call("GET", ROOT + "artists")[2]["items"][0]
    album = c.call("GET", ROOT + "albums?artist=" + one["id"])[2]["items"][0]
    assert album["tracks"] == 3 and album["title"] == "Record"
    query = ROOT + "tracks?album=" + album["id"] + "&limit=2"
    page = c.call("GET", query)[2]
    assert page["total"] == 3 and not page["walking"]
    assert str(folder) not in json.dumps(page)
    assert c.call("GET", query + "&cursor=" + page["next"])[2]["items"][0]["title"] == "Three"
    assert c.call("GET", ROOT + "tracks?q=TWÓ".replace("Ó", "%C3%93"))[2]["total"] == 1
    assert c.call("GET", ROOT + "tracks?sort=name_desc")[2]["items"][0]["title"] == "Two"
    assert c.call("GET", ROOT + "tracks?sort=no")[0] == 422
    assert c.call("GET", ROOT + "tracks?album=missing")[0] == 404
    assert c.call("GET", ROOT + "tracks?cursor=" + page["next"])[0] == 410
    # (the files are 132 bytes each)
    assert [t["size"] for t in page["items"]] == [132, 132] and album["size"] == 396
    first = page["items"][0]
    status, headers, data = _get(api, c.token, first["cover"])
    assert status == 200 and headers["Content-Type"] == "image/jpeg" and data.startswith(b"\xff\xd8")
    path = ROOT + "tracks/" + first["id"]
    status, headers, data = _get(api, c.token, path + "/file", {"Range": "bytes=0-3"})
    assert status == 206 and data == b"fLaC" and headers["Content-Type"] == "audio/flac"
    assert _get(api, c.token, path + "/file", {"Range": "bytes=900-"})[0] == 416
    status, _, play = c.call("POST", path + "/play", {"can": ["flac"]})
    assert status == 201 and play["how"] == "file" and play["subtitles"] == []
    assert _get(api, c.token, play["url"])[2].startswith(b"fLaC")
    local = folder / "01 One.flac"
    local.unlink()
    os.symlink(folder.parent / "Hidden.flac", local)
    assert _get(api, c.token, path + "/file")[0] == 404
    assert _get(api, c.token, play["url"])[0] == 404
    settings.setValue(sl.K_MUSIC, "false")
    assert c.call("GET", ROOT + "albums")[0] == 404
    assert c.call("GET", ROOT + "status")[0] == 404


def test_an_album_with_a_song_of_unknown_size_says_none():
    from types import SimpleNamespace

    from dopeiptv.core import music
    from dopeiptv.services import server_music

    def index(*sizes):
        songs = [(music.Track(f"/m/{i}.flac", f"T{i}", "A", "A", "B", track=i, size=n),
                  SimpleNamespace(iid=f"t_{i}", path=f"/m/{i}.flac", title=f"T{i}", ext=".flac"))
                 for i, n in enumerate(sizes, 1)]
        rows = server_music.Index(sl.LibIds(b"test"), songs).rows
        (album,) = rows["albums"].values()
        return album["size"], [t["size"] for t in rows["tracks"].values()]

    assert index(10, 20) == (30, [10, 20])
    assert index(10, 0) == (0, [10, 0])


def test_a_song_s_download_goes_on_only_while_the_song_is_the_same(songs):
    api, c, settings, folder = songs
    assert "music_downloads" in c.call("GET", "/api/v1/info")[2]["capabilities"]
    kids = Client(api, _pair(api, kids=True)[0])
    assert "music_downloads" not in kids.call("GET", "/api/v1/info")[2]["capabilities"]
    song = c.call("GET", ROOT + "tracks?q=one")[2]["items"][0]
    at = ROOT + f"tracks/{song['id']}/file"
    status, headers, whole = _get(api, c.token, at)
    tag = headers["ETag"]
    assert status == 200 and re.fullmatch(r'"[0-9a-f]{20}"', tag) and len(whole) == song["size"]
    status, headers, _b = c.call("HEAD", at)
    assert (status, headers["ETag"], headers["Content-Length"]) == (200, tag, "132")
    part = {"Range": "bytes=100-"}
    status, headers, body = _get(api, c.token, at, {**part, "If-Range": tag})
    assert (status, headers["ETag"], whole[:100] + body) == (206, tag, whole)
    path = folder / "01 One.flac"
    path.write_bytes(b"fLaC" + b"J" * 128)
    os.utime(path, (1_700_000_000, 1_700_000_000))
    status, headers, body = _get(api, c.token, at, {**part, "If-Range": tag})
    assert (status, body) == (200, b"fLaC" + b"J" * 128) and headers["ETag"] != tag
    settings.setValue(sl.K_MUSIC, "false")
    assert "music_downloads" not in c.call("GET", "/api/v1/info")[2]["capabilities"]


def test_stars_share_only_visible_songs_with_the_chosen_profile(songs):
    api, c, settings, folder = songs
    path = ROOT + "favorites"
    assert "music_favorites" in c.call("GET", "/api/v1/info")[2]["capabilities"]
    assert c.call("GET", path, token="")[0] == 401
    assert c.call("GET", path)[0] == 409
    kids = Client(api, _pair(api, kids=True)[0])
    assert "music_favorites" not in kids.call("GET", "/api/v1/info")[2]["capabilities"]
    assert kids.call("GET", path)[0] == 404
    assert c.call("PUT", "/api/v1/viewer", {"profile": "me"})[0] == 200
    key = profiles.stored_key(music_lists.STARS, "me")
    assert not sync.syncable(key)
    local = music_lists.song_id(str(folder / "01 One.flac"))
    settings.setValue(key, json.dumps([local, "f" * 32]))
    ids = {r["title"]: r["id"] for r in c.call("GET", ROOT + "tracks")[2]["items"]}
    assert c.call("GET", path)[2] == {"tracks": [ids["One"]]}
    second = path + "/" + ids["Two"]
    assert kids.call("PUT", second)[0] == 404
    assert c.call("PUT", path + "/unknown")[0] == 404
    for _ in range(2):
        assert c.call("PUT", second)[2] == {"id": ids["Two"], "favorite": True}
    assert c.call("GET", path)[2]["tracks"] == [ids["Two"], ids["One"]]
    for _ in range(2):
        assert c.call("DELETE", second)[2] == {"id": ids["Two"], "favorite": False}
    assert json.loads(settings.value(key)) == [local, "f" * 32]
    settings.setValue(sl.K_MUSIC, "false")
    assert c.call("GET", path)[0] == 404


def test_legacy_phone_stars_and_desktop_favorites_share_a_single_profile(songs):
    _, c, settings, folder = songs
    assert c.call("PUT", "/api/v1/viewer", {"profile": "me"})[0] == 200
    stars = profiles.stored_key(music_lists.STARS, "me")
    lists = profiles.stored_key(music_lists.LISTS, "me")
    one = music_lists.song_id(str(folder / "01 One.flac"))
    ids = {r["title"]: r["id"] for r in c.call("GET", ROOT + "tracks")[2]["items"]}
    hidden = "f" * 32
    settings.setValue(stars, json.dumps([hidden]))
    path = ROOT + "playlists"
    spec = {"name": "Star", "tracks": [ids["Two"]]}
    status, _, row = c.call("POST", path, spec)
    assert status == 201
    assert c.call("GET", ROOT + "favorites")[2]["tracks"] == [ids["Two"]]
    assert music_lists.set_star(settings, stars, one, True, lists)
    assert c.call("GET", ROOT + "favorites")[2]["tracks"] == [ids["One"], ids["Two"]]
    put = path + "/" + row["id"]
    assert c.call("PUT", put, dict(spec, revision=row["revision"]))[0] == 409
    row = c.call("GET", path)[2]["items"][0]
    assert row["tracks"] == 2
    assert c.call("PUT", put, dict(spec, revision=row["revision"]))[0] == 200
    assert c.call("DELETE", ROOT + "favorites/" + ids["Two"])[0] == 200
    assert c.call("GET", ROOT + "favorites")[2]["tracks"] == []
    assert json.loads(settings.value(stars)) == [hidden]
    assert json.loads(settings.value(lists)) == {"Star": []}


def test_music_lists_belong_to_the_chosen_server_viewer(songs):
    api, c, settings, folder = songs
    path = ROOT + "playlists"
    assert c.call("GET", path)[0] == 409
    assert c.call("PUT", "/api/v1/viewer", {"profile": "me"})[0] == 200
    key = profiles.stored_key(music_lists.LISTS, "me")
    assert not sync.syncable(key)
    a = music_lists.song_id(str(folder / "01 One.flac"))
    settings.setValue(key, json.dumps({"Desktop": [a], "Private": [a, "f" * 32]}))
    got = c.call("GET", path)[2]
    assert [r["name"] for r in got["items"]] == ["Desktop"]
    ids = [r["id"] for r in c.call("GET", ROOT + "tracks")[2]["items"]]
    spec = {"name": "Phone", "tracks": ids[::-1]}
    status, _, row = c.call("POST", path, spec)
    assert status == 201
    assert c.call("POST", path, spec)[0] == 409
    assert c.call("POST", path, {"name": "X", "tracks": ["unknown"]})[0] == 404
    assert c.call("POST", path, {"name": "X", "tracks": ids * 2})[0] == 422
    assert json.loads(settings.value(key))["Phone"][-1] == a
    assert [r["id"] for r in c.call("GET", ROOT + "tracks?playlist=" + row["id"])[2]["items"]] == ids[::-1]
    put = path + "/" + row["id"]
    update = dict(spec, tracks=ids[:1], revision=row["revision"])
    saved = c.call("PUT", put, update)[2]
    assert c.call("PUT", put, update)[0] == 409
    assert c.call("DELETE", put + "?revision=" + row["revision"])[0] == 409
    assert c.call("DELETE", put + "?revision=" + saved["revision"])[0] == 200
    assert set(json.loads(settings.value(key))) == {"Desktop", "Private"}


def test_playlist_can_be_sorted_by_track_artist_without_reordering_it(songs, monkeypatch):
    from dopeiptv.core import audiotags
    api, c, _settings, folder = songs
    artists = {"01": "Zoe", "02": "Anna", "03": "Kim"}
    monkeypatch.setattr(audiotags, "probe", lambda path: audiotags.Probe(
        {"artist": artists[os.path.basename(path)[:2]], "albumartist": "Collection"}))
    for track in folder.glob("*.flac"):
        track.write_bytes(track.read_bytes() + b"changed tags")
    _walked(api, lambda s: s.music and any(t["artist"] == "Zoe" for t in s.music.rows["tracks"].values()))
    assert c.call("PUT", "/api/v1/viewer", {"profile": "me"})[0] == 200
    ids = [r["id"] for r in c.call("GET", ROOT + "tracks?sort=track")[2]["items"]]
    saved = c.call("POST", ROOT + "playlists", {"name": "Mix", "tracks": ids})[2]
    url = ROOT + "tracks?playlist=" + saved["id"]
    assert [r["artist"] for r in c.call("GET", url + "&sort=artist")[2]["items"]] == [
        "Anna", "Kim", "Zoe"]
    assert [r["id"] for r in c.call("GET", url)[2]["items"]] == ids


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg needed for a real HLS conversion")
@needs_player
@pytest.mark.parametrize("name, codec", [("01 One.flac", "flac"), ("01 One.m4a", "alac")])
def test_a_song_can_also_be_converted_to_audio_only_hls_and_sought(songs, name, codec):
    from dopeiptv.core import own_convert
    api, c, settings, folder = songs
    src = folder / name
    (folder / "01 One.flac").unlink()       # the made-up one of the same title
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=11",
                    "-metadata", "artist=Test", "-c:a", codec, "-y", str(src)], check=True)
    if own_convert.look(str(src)) is None:
        pytest.skip(f"this build of the player does not read a {codec} file by itself yet")
    _walked(api, lambda s: s.music and any(t["artist"] == "Test" for t in s.music.rows["tracks"].values()))
    row = c.call("GET", ROOT + "tracks?q=Test")[2]["items"][0]
    status, _, play = c.call("POST", ROOT + "tracks/" + row["id"] + "/play",
                             {"can": ["mp3"], "start": 2})
    assert status == 201 and play["how"] == "hls" and play["work"] == "convert"
    assert play["start"] == 2 and play["duration"] >= 10
    # Native player requests the keyed media without the bearer token.
    def read(name):
        conn = base._Conn(api.port, c.ctx, c.name)
        try:
            conn.request("GET", urljoin(play["url"], name))
            r = conn.getresponse()
            data = r.read()
            return r.status, data
        finally:
            conn.close()
    status, playlist = read("index.m3u8")
    assert status == 200 and b"seg00000.m4s" in playlist
    assert b"mp4a" in read("init.mp4")[1]
    assert read("seg00000.m4s")[0] == 200
    settings.setValue(sl.K_MUSIC, "false")
    assert read("seg00000.m4s")[0] == 404


def test_music_away_uses_the_same_pinned_server_and_supports_ranges(songs, monkeypatch):
    from dopeiptv.core import remote_find, server_identity
    from tests.test_server_remote import _away, _from_outside
    api, c, settings, _ = songs
    api.set_remote(True, remote_find.master(settings))
    info = c.call("GET", "/api/v1/info")[2]
    name = info["remote"]["name"]
    _from_outside(monkeypatch)
    status, info = _away(api, c.token, name)
    assert status == 200 and "music" in info["capabilities"]
    status, page = _away(api, c.token, name, ROOT + "tracks")
    assert status == 200 and page["total"] == 3
    c.ctx.check_hostname = False  # the hidden name is different, still verify the certificate and pin
    conn = base._Conn(api.port, c.ctx, name)
    try:
        path = ROOT + "tracks/" + page["items"][0]["id"] + "/file"
        conn.request("GET", path, headers={"Authorization": "Bearer " + c.token,
                                          "Range": "bytes=4-9"})
        assert server_identity.pinned(conn.sock, api.identity.pin)
        reply = conn.getresponse()
        assert reply.status == 206 and reply.read() == bytes([1]) * 6
    finally:
        conn.close()


def test_a_song_s_read_ends_once_the_device_is_revoked(songs, monkeypatch):
    """An audiobook of hours is one answer: it ends with the pairing, as a
    library file's read does."""
    import http.client

    from dopeiptv.services import server_rec
    api, c, _settings, folder = songs
    monkeypatch.setattr(server_rec, "ALIVE_S", 0.0)      # looked at with every piece
    size = 256 * 1024 * 1024
    with open(folder / "04 Long.flac", "wb") as fh:
        fh.write(b"fLaC" + bytes(128))
        fh.truncate(size)
    _walked(api, lambda s: s.music is not None and len(s.music.files) == 4)
    rows = c.call("GET", ROOT + "tracks")[2]["items"]
    iid = next(r["id"] for r in rows if "Long" in r["title"])
    did = api.store.by_token(c.token).id
    conn = base._Conn(api.port, c.ctx, c.name)
    got = 0
    try:
        conn.request("GET", f"{ROOT}tracks/{iid}/file",
                     headers={"Authorization": "Bearer " + c.token})
        r = conn.getresponse()
        assert r.status == 200 and int(r.getheader("Content-Length")) == size
        got += len(r.read(64 * 1024))
        api.store.revoke(did)
        while True:
            try:
                chunk = r.read(256 * 1024)
            except (http.client.IncompleteRead, OSError):
                break
            if not chunk:
                break
            got += len(chunk)
    finally:
        conn.close()
    assert got < 64 * 1024 * 1024, "the read ended with the pairing, not at the song's end"
