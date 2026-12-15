"""The home server's music for music apps (services/server_subsonic.py,
docs/design/server-api.md 21): the Subsonic API under /rest/ for an API key
made on the server's page - shown once, kept only as its hash, revoked on
its own -, never the old password or token login; a wrong key counted
towards the address's lock-out; the shared songs browsed as Subsonic lists
them and played whole or a byte range, found by their ids alone - never a
path, never through a link -; the words from their tags plain text in XML
and JSON; nothing while no music is shared, nothing for a web page."""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from urllib.parse import urlencode

import pytest

from dopeiptv.core import home_gate
from dopeiptv.core import server_devices as sd
from dopeiptv.core.log import redact_text
from dopeiptv.services import server_library as sl
from dopeiptv.services import server_metrics as sm
from dopeiptv.services import server_subsonic as ss
from tests import test_server_xtream_vod as base
from tests.test_server_api import ADMIN, OPENER
from tests.test_server_library import PNG, _share, _walked
from tests.test_server_xtream_vod import _get

xt = base.xt
NS = "{http://subsonic.org/restapi}"
ARTIST, ALBUM = "Ané & <Friends>", 'Live "at" <Home>'
TAGS = {
    "01 First.flac": {"artist": ARTIST, "album": ALBUM, "title": "First <one>", "track": "1",
                      "date": "1999"},
    "02 Second.flac": {"artist": ARTIST, "album": ALBUM, "title": "Second", "track": "2",
                       "date": "1999"},
    "Solo.mp3": {"artist": "Zed", "album": "Solo", "title": "Solo", "date": "2010"},
}


@pytest.fixture
def sub(xt, tmp_path, monkeypatch):
    from dopeiptv.core import audiotags
    home, api, *_rest = xt
    music = tmp_path / "Music"
    album = music / "Band" / "Album"
    album.mkdir(parents=True)
    (album / "01 First.flac").write_bytes(b"fLaC" + bytes(range(100)))
    (album / "02 Second.flac").write_bytes(b"fLaC" + b"\x02" * 50)
    (album / "cover.png").write_bytes(PNG)
    solo = music / "Solo.mp3"
    solo.write_bytes(b"ID3" + b"\x03" * 60)
    then = time.time() - 86400 * 30
    for f in album.glob("*.flac"):
        os.utime(f, (then, then))
    outside = tmp_path / "Private.flac"
    outside.write_bytes(b"private")
    os.symlink(outside, album / "Secret.flac")

    def probe(path, want_cover=False):
        return audiotags.Probe(dict(TAGS.get(os.path.basename(path), {})), length=180.5)
    monkeypatch.setattr(audiotags, "probe", probe)
    monkeypatch.setattr(ss.time, "sleep", lambda _s: None)
    settings = api.store.settings
    _share(settings, (music, False))
    settings.values[sl.K_MUSIC] = "true"
    _walked(api, lambda s: s.music is not None and len(s.music.files) == 3)
    made = api.new_credential("subsonic", "Phone music", by="a test")
    return home, api, made["key"], made, tmp_path


def _rest(home, method, key=None, headers=None, http="GET", **params):
    q = {"f": "json", **params}
    if key is not None:
        q["apiKey"] = key
    return _get(home, f"/rest/{method}.view?" + urlencode(q), headers, http)


def _answer(home, method, key=None, **params):
    status, _h, body = _rest(home, method, key, **params)
    assert status == 200, body
    return json.loads(body)["subsonic-response"]


def _ok(home, key, method, **params):
    got = _answer(home, method, key, **params)
    assert got["status"] == "ok", got
    assert got["openSubsonic"] is True and got["version"] == ss.VERSION
    return got


def _code(home, method, key=None, **params):
    got = _answer(home, method, key, **params)
    assert got["status"] == "failed", got
    return got["error"]["code"]


def _songs(home, key):
    found = _ok(home, key, "search3", query="", songCount=50)["searchResult3"]["song"]
    return {s["title"]: s for s in found}


# -- the key ------------------------------------------------------------------------------------

def test_a_key_is_made_once_kept_as_its_hash_and_read_as_typed(sub):
    home, api, key, made, _t = sub
    plain = key.replace("-", "")
    assert len(plain) == sd.KEY_LEN and set(plain) <= set(sd.LOGIN_ALPHABET)
    assert key == "-".join(plain[i:i + 4] for i in range(0, sd.KEY_LEN, 4))
    assert made["on"] is True and made["port"] == home.port
    stored = json.dumps(api.store.settings.values)
    assert key not in stored and plain not in stored and sd.token_hash(plain) in stored
    dev = api.store.get(made["device"]["id"])
    assert dev.kind == "subsonic" and dev.scopes == ("subsonic",) and not dev.kids
    assert not dev.may("watch") and not dev.may("xtream") and not dev.may("metrics")
    for typed in (key, plain, plain.lower(), f" {key.lower()} ", key.replace("-", " ")):
        assert api.store.by_key(typed).id == dev.id, typed
    other = "3" if plain.endswith("2") else "2"
    for wrong in (plain[:-1] + other, plain[:-1], plain + "2", "", None, 12, "x" * 500):
        assert api.store.by_key(wrong) is None, wrong
    assert api.store.by_token(key) is None and api.store.by_login("phone-music", key) is None
    with pytest.raises(ValueError):
        api.new_credential("subsonic", "Kid", True, "")
    assert sd.key_form("1" * sd.KEY_LEN) is None, "never a character of the look-alikes"
    assert "dopeiptv_subsonic_keys 1" in sm.text(home, api)
    assert "dopeiptv_devices_paired 0" in sm.text(home, api)


def test_a_key_never_reaches_the_log(sub):
    _h, _a, key, _m, _t = sub
    plain = key.replace("-", "")
    for line in (f"GET /rest/stream.view?id=t_1&apiKey={plain}&f=json",
                 f"the key is {key}", f"apikey={plain.lower()}"):
        masked = redact_text(line)
        assert plain not in masked and key not in masked and plain.lower() not in masked, masked


# -- signing in -----------------------------------------------------------------------------

def test_only_an_api_key_signs_in(sub):
    home, _api, key, _m, _t = sub
    assert _ok(home, key, "ping") is not None
    assert _ok(home, key.replace("-", "").lower(), "ping") is not None
    assert _code(home, "ping", u="admin", p="secret") == ss.MECHANISM
    assert _code(home, "ping", u="admin", t="26719a1196d2a940705a59634eb18eab",
                 s="c19b2d") == ss.MECHANISM
    assert _code(home, "ping", key, p="secret") == ss.CONFLICT
    assert _code(home, "ping", key, u="admin") == ss.CONFLICT
    assert _code(home, "ping") == ss.MISSING
    assert _code(home, "ping", "A" * sd.KEY_LEN) == ss.BAD_KEY
    assert _code(home, "ping", "not a key") == ss.BAD_KEY
    ext = _ok(home, None, "getOpenSubsonicExtensions")["openSubsonicExtensions"]
    assert {"name": "apiKeyAuthentication", "versions": [1]} in ext
    # XML unless JSON is asked, the envelope OpenSubsonic's.
    status, head, body = _get(home, "/rest/ping?" + urlencode({"apiKey": key}))
    assert status == 200 and head["Content-Type"].startswith("text/xml")
    root = ET.fromstring(body)
    assert root.tag == NS + "subsonic-response" and root.get("status") == "ok"
    assert root.get("type") == "dopeIPTV" and root.get("openSubsonic") == "true"
    status, _h, body = _get(home, "/rest/ping.view?u=a&p=enc:6162")
    err = ET.fromstring(body).find(NS + "error")
    assert status == 200 and err is not None and err.get("code") == str(ss.MECHANISM)


def test_wrong_keys_shut_an_address_out(sub, monkeypatch):
    home, _api, key, _m, _t = sub
    monkeypatch.setattr(home_gate, "this_computer", lambda _w: False)
    for _ in range(10):
        assert _code(home, "ping", "B" * sd.KEY_LEN) == ss.BAD_KEY
    status, _h, _b = _rest(home, "ping", key)
    assert status == 429, "shut out - its right key too"


def test_a_revoked_key_opens_nothing_and_no_music_shared_is_nothing(sub):
    home, api, key, made, _t = sub
    other = api.new_credential("subsonic", "Laptop", by="a test")["key"]
    api.store.revoke(made["device"]["id"])
    assert _code(home, "ping", key) == ss.BAD_KEY
    assert _ok(home, other, "ping") is not None, "the other key goes on"
    api.store.settings.values[sl.K_MUSIC] = "false"
    assert _rest(home, "ping", other)[0] == 404
    assert _rest(home, "getOpenSubsonicExtensions")[0] == 404
    api.store.settings.values[sl.K_MUSIC] = "true"
    saved, home.api = home.api, None
    try:
        assert _rest(home, "ping", other)[0] == 503
    finally:
        home.api = saved


# -- the gate -----------------------------------------------------------------------------------

def test_a_web_page_another_name_and_odd_requests_are_refused(sub):
    home, _api, key, _m, _t = sub
    assert _rest(home, "ping", key, {"Sec-Fetch-Site": "cross-site"})[0] == 403
    assert _rest(home, "ping", key, {"Origin": "http://example.com"})[0] == 403
    assert _rest(home, "ping", key, {"Host": "music.example.com"})[0] == 403
    assert _rest(home, "ping", key, http="PUT")[0] == 405
    assert _get(home, "/rest/ping/again?apiKey=" + key)[0] == 404
    assert _get(home, "/rest/../etc/passwd")[0] in (400, 404)
    assert _get(home, "/rest/ping?f=json&apiKey=" + key + "&q=" + "x" * 5000)[0] == 414
    many = "&".join(f"a{n}=1" for n in range(40))
    assert _get(home, f"/rest/ping?{many}&apiKey={key}")[0] == 400


def test_a_form_body_signs_in_as_the_query_does(sub):
    home, _api, key, _m, _t = sub

    def post(body, ctype="application/x-www-form-urlencoded"):
        req = urllib.request.Request(f"http://127.0.0.1:{home.port}/rest/getAlbumList2",
                                     data=body.encode(), method="POST",
                                     headers={"Content-Type": ctype})
        try:
            r = OPENER.open(req, timeout=10)
            return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()
    status, body = post(urlencode({"apiKey": key, "f": "json", "type": "alphabeticalByName"}))
    got = json.loads(body)["subsonic-response"]
    assert status == 200 and got["status"] == "ok" and len(got["albumList2"]["album"]) == 2
    assert post("apiKey=" + key, "application/json")[0] == 415
    assert post("apiKey=" + key + "&x=" + "y" * 5000)[0] == 413


# -- the catalogue ------------------------------------------------------------------------------

def test_music_is_browsed_as_subsonic_lists_it(sub):
    home, _api, key, _m, tmp_path = sub
    folders = _ok(home, key, "getMusicFolders")["musicFolders"]["musicFolder"]
    assert folders == [{"id": ss.FOLDER_ID, "name": "Music"}]
    index = _ok(home, key, "getArtists")["artists"]["index"]
    artists = {a["name"]: a for group in index for a in group["artist"]}
    assert set(artists) == {ARTIST, "Zed"}
    assert [g["name"] for g in index] == ["A", "Z"] and artists[ARTIST]["albumCount"] == 1
    assert _ok(home, key, "getIndexes")["indexes"]["index"][0]["artist"][0]["name"] == ARTIST
    assert _ok(home, key, "getArtists", musicFolderId="7")["artists"]["index"] == []
    band = _ok(home, key, "getArtist", id=artists[ARTIST]["id"])["artist"]
    assert [a["name"] for a in band["album"]] == [ALBUM]
    album = _ok(home, key, "getAlbum", id=band["album"][0]["id"])["album"]
    assert album["songCount"] == 2 and album["year"] == 1999 and album["artist"] == ARTIST
    assert [s["title"] for s in album["song"]] == ["First <one>", "Second"]
    first = album["song"][0]
    assert first["track"] == 1 and first["suffix"] == "flac" and first["size"] == 104
    assert first["contentType"] == "audio/flac" and first["duration"] == 180
    assert first["albumId"] == album["id"] and first["coverArt"] == album["id"]
    assert "path" not in first and str(tmp_path) not in json.dumps(album)
    assert _ok(home, key, "getSong", id=first["id"])["song"] == first
    songs = _songs(home, key)
    assert set(songs) == {t["title"] for t in TAGS.values()}, "never the link out"
    assert "track" not in songs["Solo"], "a value it has none of is left out"
    hits = _ok(home, key, "search3", query="FIRST")["searchResult3"]
    assert [s["title"] for s in hits["song"]] == ["First <one>"] and not hits["artist"]
    assert _ok(home, key, "search3", query="ane")["searchResult3"]["artist"][0]["name"] == ARTIST
    assert len(_ok(home, key, "search3", query="", songCount=1, songOffset=2)
               ["searchResult3"]["song"]) == 1

    def albums(**q):
        return [a["name"] for a in _ok(home, key, "getAlbumList2", **q)["albumList2"]["album"]]
    assert albums(type="alphabeticalByName") == [ALBUM, "Solo"]
    assert albums(type="newest") == ["Solo", ALBUM], "the newest file first"
    assert sorted(albums(type="random", size=50)) == [ALBUM, "Solo"]
    assert albums(type="byYear", fromYear=2000, toYear=2020) == ["Solo"]
    assert albums(type="starred") == [] and albums(type="newest", offset=1) == [ALBUM]
    assert albums(type="newest", size="99999999999999999") == ["Solo", ALBUM]
    assert _code(home, "getAlbumList2", key) == ss.MISSING
    assert _code(home, "getAlbumList2", key, type="everything") == ss.GENERIC
    assert len(_ok(home, key, "getRandomSongs", size=2)["randomSongs"]["song"]) == 2
    folder = _ok(home, key, "getMusicDirectory", id=artists[ARTIST]["id"])["directory"]
    assert folder["child"][0]["isDir"] is True and folder["child"][0]["title"] == ALBUM
    inside = _ok(home, key, "getMusicDirectory", id=album["id"])["directory"]
    assert [c["title"] for c in inside["child"]] == ["First <one>", "Second"]
    assert _ok(home, key, "getLicense")["license"]["valid"] is True
    assert _ok(home, key, "getUser")["user"]["username"] == "Phone music"
    assert _ok(home, key, "getScanStatus")["scanStatus"]["count"] == 3
    assert _ok(home, key, "getPlaylists")["playlists"] == {}
    assert _ok(home, key, "scrobble", id=first["id"]) is not None
    assert _code(home, "createUser", key, username="x") == ss.GENERIC
    assert _code(home, "getAlbum", key, id="al_nothing") == ss.NOT_FOUND
    assert _code(home, "getSong", key) == ss.MISSING


# -- playing ------------------------------------------------------------------------------------

def test_a_song_plays_whole_or_a_range(sub):
    home, _api, key, _m, tmp_path = sub
    first = _songs(home, key)["First <one>"]
    data = (tmp_path / "Music" / "Band" / "Album" / "01 First.flac").read_bytes()
    status, head, body = _rest(home, "stream", key, id=first["id"])
    assert status == 200 and body == data and head["Content-Type"] == "audio/flac"
    assert head["Accept-Ranges"] == "bytes"
    status, head, body = _rest(home, "download", key, {"Range": "bytes=4-9"}, id=first["id"])
    assert status == 206 and body == data[4:10]
    assert head["Content-Range"] == f"bytes 4-9/{len(data)}"
    status, head, body = _rest(home, "stream", key, http="HEAD", id=first["id"])
    assert status == 200 and body == b"" and head["Content-Length"] == str(len(data))
    assert _code(home, "stream", "C" * sd.KEY_LEN, id=first["id"]) == ss.BAD_KEY


def test_no_path_reaches_a_file(sub):
    home, _api, key, _m, tmp_path = sub
    songs = _songs(home, key)
    album = songs["Second"]["albumId"]
    for ident in ("../../../etc/passwd", "/etc/passwd", str(tmp_path / "Private.flac"),
                  album, "t_" + "0" * 16, ""):
        status, _h, body = _rest(home, "stream", key, id=ident)
        assert status == 200 and json.loads(body)["subsonic-response"]["status"] == "failed"
    second = tmp_path / "Music" / "Band" / "Album" / "02 Second.flac"
    second.unlink()
    os.symlink(tmp_path / "Private.flac", second)
    status, _h, body = _rest(home, "stream", key, id=songs["Second"]["id"])
    assert status == 200 and b"private" not in body
    assert json.loads(body)["subsonic-response"]["error"]["code"] == ss.NOT_FOUND


# -- words and pictures -------------------------------------------------------------------------

def test_words_from_tags_are_text_in_xml(sub):
    home, _api, key, _m, _t = sub
    album = _songs(home, key)["Second"]["albumId"]
    status, _h, body = _get(home, "/rest/getAlbum?" + urlencode({"apiKey": key, "id": album}))
    assert status == 200 and b"<Friends>" not in body and b"<one>" not in body
    assert b"&lt;Friends&gt;" in body and b"&quot;at&quot;" in body
    got = ET.fromstring(body).find(NS + "album")
    assert got.get("name") == ALBUM and got.get("artist") == ARTIST
    assert [s.get("title") for s in got.findall(NS + "song")] == ["First <one>", "Second"]
    assert ss._xml("a\x00b\x1bc\ud800d\n'") == "abcd&#10;&apos;"
    body, _ctype = ss.render(ss.envelope({"x": {"v": "\ud800<\x01>", "n": [1, "a&b"]}}), "xml")
    x = ET.fromstring(body).find(NS + "x")
    assert x.get("v") == "<>" and [n.text for n in x.findall(NS + "n")] == ["1", "a&b"]
    body, _ctype = ss.render(ss.envelope({"x": {"v": "\ud800", "none": None}}), "json")
    assert json.loads(body)["subsonic-response"]["x"] == {"v": "?"}


def test_a_cover_from_the_album_s_folder_at_the_size_asked(sub):
    from PyQt6.QtCore import QBuffer, QIODevice
    from PyQt6.QtGui import QColor, QImage
    home, _api, key, _m, tmp_path = sub
    img = QImage(300, 200, QImage.Format.Format_RGB32)
    img.fill(QColor(200, 40, 40))
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    (tmp_path / "Music" / "Band" / "Album" / "cover.png").write_bytes(bytes(buf.data()))
    songs = _songs(home, key)
    album = songs["Second"]["albumId"]
    status, head, full = _rest(home, "getCoverArt", key, id=album)
    assert status == 200 and head["Content-Type"] == "image/jpeg" and full[:2] == b"\xff\xd8"
    assert QImage.fromData(full).width() == 300
    status, _h, small = _rest(home, "getCoverArt", key, id=songs["First <one>"]["id"], size=60)
    assert status == 200 and QImage.fromData(small).width() == 64, "the next size up"
    status, _h, body = _rest(home, "getCoverArt", key, id="al_nothing")
    assert status == 200 and json.loads(body)["subsonic-response"]["error"]["code"] == 70


# -- the server's page --------------------------------------------------------------------------

def test_the_server_s_page_makes_lists_and_revokes_a_music_app_s_key(sub, monkeypatch):
    home, api, _key, _m, _t = sub
    import dopeiptv.services.home_server as hs_mod
    monkeypatch.setattr(hs_mod, "lan_addresses", lambda: ["192.168.1.20"])
    head = {"X-Dopeiptv-Token": ADMIN, "Content-Type": "application/json"}

    def page(body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{home.port}/api/logins", data=data,
                                     headers=head, method="POST" if data else "GET")
        return json.loads(OPENER.open(req, timeout=10).read())
    got = page()
    assert got["music"] is True and [d["kind"] for d in got["logins"]] == ["subsonic"]
    got = page({"kind": "subsonic", "name": "Car stereo"})
    made = got["made"]
    assert api.store.by_key(made["key"]).name == "Car stereo"
    assert _ok(home, made["key"], "ping") is not None
    assert "made" not in page() and made["key"] not in json.dumps(page())
    got = page({"revoke": made["device"]["id"]})
    assert [d["name"] for d in got["logins"]] == ["Phone music"]
    assert _code(home, "ping", made["key"]) == ss.BAD_KEY


def test_the_query_is_read_bounded():
    assert ss.read_params("a=1&a=2&b=&c") == {"a": "1", "b": "", "c": ""}
    assert ss.read_params("x=" + "y" * 300)["x"] == "y" * ss.VALUE_MAX
    assert list(ss.read_params("n" * 50 + "=1")) == ["n" * 32]
    for bad in ("x=" + "y" * 5000, "&".join(["a=1"] * 40), "a=%ff"):
        with pytest.raises(ss.Refused):
            ss.read_params(bad)
    assert ss.method_of("/rest/getAlbum.view") == "getAlbum"
    assert ss.method_of("/rest/getAlbum") == "getAlbum"
    for path in ("/rest/", "/rest/a/b", "/rest/../x", "/rest/a.json", "/api/ping"):
        assert ss.method_of(path) is None, path
    assert ss.count({"size": "-5"}, "size", 10) == 10 and ss.count({"size": "1e9"}, "size", 1) == 500
