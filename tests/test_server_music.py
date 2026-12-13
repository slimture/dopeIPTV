"""Music over real paired TLS, including authenticated range and keyed HLS."""
import json
import os
import shutil
import subprocess
from urllib.parse import urljoin

import pytest

from dopeiptv.core import music_lists, profiles, sync
from dopeiptv.services import server_library as sl
from tests import test_server_api as base
from tests.test_server_api import Client, _pair
from tests.test_server_library import PNG, _get, _share, _walked

served = base.served
ROOT = "/api/v1/music/"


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


def test_music_catalogue_and_private_folders(songs):
    api, c, settings, folder = songs
    assert "music" in c.call("GET", "/api/v1/info")[2]["capabilities"]
    assert c.call("GET", ROOT + "tracks", token="")[0] == 401
    kids = Client(api, _pair(api, kids=True)[0])
    assert "music" not in kids.call("GET", "/api/v1/info")[2]["capabilities"]
    assert kids.call("GET", ROOT + "tracks")[0] == 404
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
    api, c, _settings, _folder = songs
    artists = {"01": "Zoe", "02": "Anna", "03": "Kim"}
    monkeypatch.setattr(audiotags, "probe", lambda path: audiotags.Probe(
        {"artist": artists[os.path.basename(path)[:2]], "albumartist": "Collection"}))
    _walked(api, lambda s: s.music and any(t["artist"] == "Zoe" for t in s.music.rows["tracks"].values()))
    assert c.call("PUT", "/api/v1/viewer", {"profile": "me"})[0] == 200
    ids = [r["id"] for r in c.call("GET", ROOT + "tracks?sort=track")[2]["items"]]
    saved = c.call("POST", ROOT + "playlists", {"name": "Mix", "tracks": ids})[2]
    url = ROOT + "tracks?playlist=" + saved["id"]
    assert [r["artist"] for r in c.call("GET", url + "&sort=artist")[2]["items"]] == [
        "Anna", "Kim", "Zoe"]
    assert [r["id"] for r in c.call("GET", url)[2]["items"]] == ids


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg needed for a real HLS conversion")
def test_flac_can_also_be_converted_to_audio_only_hls_and_sought(songs):
    api, c, settings, folder = songs
    src = folder / "01 One.flac"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=11",
                    "-metadata", "artist=Test", "-y", str(src)], check=True)
    _walked(api, lambda s: any(t["artist"] == "Test" for t in s.music.rows["tracks"].values()))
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
