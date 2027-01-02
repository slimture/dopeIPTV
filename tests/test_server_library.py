"""The home server's library (services/server_library.py; core/library.py;
docs/design/server-api.md section 19): the folders the person shares,
sorted as Local files sorts them, for the paired devices - by ids that say
nothing of a path, never a file outside its folder or through a link, a
kids device only the folders for kids, nothing at all while none is
shared."""
from __future__ import annotations

import json
import os
import re
import time

import pytest

from dopeiptv.core import library
from dopeiptv.services import server_library as sl
from tests import test_server_api as base
from tests.test_server_api import Client, _Conn, _pair

served = base.served

PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02"
       b"\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01"
       b"\x00\xc9\xfe\x92\xef\x00\x00\x00\x00IEND\xaeB`\x82")


def _tree(root):
    """A small library: a film with its poster and NFO, a show's episodes,
    a collection, a home video, an album and a link out of the folder."""
    (root / "Films" / "Heat (1995)").mkdir(parents=True)
    (root / "Films" / "Heat (1995)" / "Heat.1995.1080p.BluRay.mkv").write_bytes(b"H" * 4000)
    (root / "Films" / "Heat (1995)" / "poster.png").write_bytes(PNG)
    (root / "Films" / "Heat (1995)" / "Heat.1995.1080p.BluRay.nfo").write_text(
        "<movie><title>Heat</title><year>1995</year><plot>A crew of thieves.</plot></movie>")
    show = root / "Shows" / "30 Rock" / "Season 1"
    show.mkdir(parents=True)
    (show / "30.Rock.S01E01.Pilot.mkv").write_bytes(b"e" * 100)
    (show / "30.Rock.S01E02.The.Aftermath.mkv").write_bytes(b"e" * 100)
    (root / "Holiday").mkdir()
    (root / "Holiday" / "beach.mp4").write_bytes(b"b" * 100)
    (root / "birthday.mp4").write_bytes(b"d" * 100)
    (root / "Music" / "Album").mkdir(parents=True)
    (root / "Music" / "Album" / "01 Song.mp3").write_bytes(b"m" * 100)
    (root / ".hidden").mkdir()
    (root / ".hidden" / "Secret.2001.mkv").write_bytes(b"s" * 100)


def _walk(root):
    state = library.new_walk(str(root))
    while not library.walk_slice(state)[0]:
        pass
    return state


def test_the_walk_sorts_as_local_files_does(tmp_path):
    _tree(tmp_path)
    state = _walk(tmp_path)
    assert [r["_clean_title"] for r in state["movies"] if not r.get("_home")] == ["Heat"]
    assert [r["name"] for r in state["movies"] if r.get("_home")] == ["birthday"]
    assert set(state["series"]) == {"30 Rock"} and len(state["series"]["30 Rock"]) == 2
    assert list(state["collections"]) == ["Holiday"]
    assert list(state["albums"]) == [str(tmp_path / "Music" / "Album")]
    film = next(r for r in state["movies"] if not r.get("_home"))
    assert film["stream_icon"].endswith("poster.png") and film["_nfo"].endswith(".nfo")
    assert library.episode_words("30.Rock.S01E02.The.Aftermath") == \
        ("30 Rock · S1 E2 · The Aftermath", "30 Rock")


@pytest.mark.parametrize("stem, title, year", [
    ("Blade Runner 2049 (2017) 1080p", "Blade Runner 2049", "2017"),
    ("Blade.Runner.2049.2017.2160p.UHD.BluRay.x265", "Blade Runner 2049", "2017"),
    ("Blade.Runner.2049.1080p", "Blade Runner 2049", ""),
    ("Wonder Woman 1984 (2020)", "Wonder Woman 1984", "2020"),
    ("2001 A Space Odyssey (1968)", "2001 A Space Odyssey", "1968"),
    ("2001.A.Space.Odyssey.1080p", "2001 A Space Odyssey", ""),
    ("1917.2019.1080p", "1917", "2019"),
    ("1917", "1917", ""),
    # As before: a year that is the film's, wherever the tags stand.
    ("Movie.Name.2019.1080p.BluRay.x265-GRP", "Movie Name", "2019"),
    ("Dune 2021", "Dune", "2021"),
    ("Dune [2021]", "Dune", "2021"),
    ("Movie (1080p) (2019)", "Movie", "2019"),
    ("Alien.Extended.1979", "Alien", "1979"),
    ("(500) Days of Summer", "(500) Days of Summer", ""),
])
def test_a_year_in_a_films_title_is_the_titles_own(stem, title, year):
    assert library.clean_title(stem) == (title, year)


def test_a_film_named_by_a_year_alone_is_still_a_film(tmp_path):
    (tmp_path / "Films").mkdir()
    (tmp_path / "Films" / "2001 A Space Odyssey.mkv").write_bytes(b"x")
    state = _walk(tmp_path)
    assert [(r["name"], r.get("_home")) for r in state["movies"]] == [
        ("2001 A Space Odyssey", None)]


def _share(settings, *folders, on=True):
    settings.values[sl.K_ON] = "true" if on else "false"
    settings.values[sl.K_FOLDERS] = sl.folders_text([sl.Shared(str(p), kids)
                                                     for p, kids in folders])


def _walked(api, want=lambda snap: bool(snap.items)):
    api.library.rescan()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        snap = api.library.snapshot()
        if api.library.on and not snap.walking and want(snap):
            return snap
        time.sleep(0.05)
    raise AssertionError("the library was not walked")


@pytest.fixture
def shared(served, tmp_path):
    home, api, _host, settings = served
    settings.values["tvmaze_series"] = "false"      # tests/test_tvmaze.py's alone
    media = tmp_path / "media"
    kids = tmp_path / "kids"
    media.mkdir()
    kids.mkdir()
    _tree(media)
    (kids / "Bluey.S01E01.Magic.Xylophone.mkv").write_bytes(b"k" * 100)
    outside = tmp_path / "Private.2020.mkv"
    outside.write_bytes(b"p" * 100)
    os.symlink(outside, media / "Films" / "Link.2020.mkv")
    _share(settings, (media, False), (kids, True))
    _walked(api, lambda snap: len(snap.folders) == 2 and len(snap.series) == 2)
    return api, settings, media, kids


def _get(api, token, path, headers=None):
    conn = _Conn(api.port, Client(api).ctx, Client(api).name)
    try:
        conn.request("GET", path, headers={"Authorization": f"Bearer {token}", **(headers or {})})
        r = conn.getresponse()
        return r.status, dict(r.getheaders()), r.read()
    finally:
        conn.close()


def test_a_device_lists_the_shared_folders_by_ids_that_say_nothing_of_a_path(shared, tmp_path):
    api, _s, media, _k = shared
    token, _d = _pair(api, "watch")
    c = Client(api, token)
    status, _h, info = c.call("GET", "/api/v1/info")
    assert status == 200 and sl.CAPABILITY in info["capabilities"]
    status, _h, top = c.call("GET", "/api/v1/library")
    assert status == 200 and top["on"] is True
    assert sorted(f["name"] for f in top["folders"]) == ["kids", "media"]
    status, _h, films = c.call("GET", "/api/v1/library/films?sort=name")
    assert [f["name"] for f in films["items"]] == ["Heat"], films
    heat = films["items"][0]
    assert heat["year"] == "1995" and heat["format"] == "mkv" and heat["size"] == 4000
    assert heat["id"].startswith("l_") and heat["poster"]
    _st, _h, videos = c.call("GET", "/api/v1/library/videos")
    assert sorted(v["name"] for v in videos["items"]) == ["beach", "birthday"]
    assert next(v for v in videos["items"] if v["name"] == "beach")["collection"] == "Holiday"
    _st, _h, series = c.call("GET", "/api/v1/library/series?sort=name")
    assert [s["name"] for s in series["items"]] == ["30 Rock", "Bluey"]
    rock = series["items"][0]
    _st, _h, whole = c.call("GET", f"/api/v1/library/series/{rock['id']}")
    eps = whole["seasons_list"][0]["episodes"]
    assert [(e["season"], e["episode"], e["name"]) for e in eps] == \
        [(1, 1, "Pilot"), (1, 2, "The Aftermath")]
    _st, _h, found = c.call("GET", "/api/v1/library/films?q=hea")
    assert [f["name"] for f in found["items"]] == ["Heat"]
    everything = json.dumps([top, films, videos, series, whole])
    assert str(tmp_path) not in everything and "Films" not in everything, "no path told"
    assert "Secret" not in everything and "Song" not in everything and "Link" not in everything
    _st, _h, more = c.call("GET", f"/api/v1/library/items/{heat['id']}")
    assert more["plot"] == "A crew of thieves."


def test_the_file_is_served_with_a_range_and_its_picture_as_a_jpeg(shared):
    api, _s, _m, _k = shared
    token, _d = _pair(api, "watch")
    _st, _h, films = Client(api, token).call("GET", "/api/v1/library/films")
    heat = films["items"][0]
    status, headers, body = _get(api, token, f"/api/v1/library/items/{heat['id']}/file",
                                 {"Range": "bytes=10-19"})
    assert status == 206 and body == b"H" * 10
    assert headers["Content-Range"] == "bytes 10-19/4000"
    status, headers, body = _get(api, token, heat["poster"])
    assert status == 200 and headers["Content-Type"] == "image/jpeg" and body[:2] == b"\xff\xd8"


def test_a_file_swapped_for_a_link_is_never_served(shared, tmp_path):
    api, _s, media, _k = shared
    token, _d = _pair(api, "watch")
    _st, _h, films = Client(api, token).call("GET", "/api/v1/library/films")
    heat = films["items"][0]
    path = media / "Films" / "Heat (1995)" / "Heat.1995.1080p.BluRay.mkv"
    path.unlink()
    os.symlink(tmp_path / "Private.2020.mkv", path)
    status, _h, _b = _get(api, token, f"/api/v1/library/items/{heat['id']}/file")
    assert status == 404


def test_a_kids_device_sees_only_the_folders_for_kids(shared):
    api, _s, _m, _k = shared
    token, _d = _pair(api, "watch", kids=True)
    c = Client(api, token)
    _st, _h, top = c.call("GET", "/api/v1/library")
    assert [f["name"] for f in top["folders"]] == ["kids"]
    _st, _h, films = c.call("GET", "/api/v1/library/films")
    assert films["items"] == []
    _st, _h, series = c.call("GET", "/api/v1/library/series")
    assert [s["name"] for s in series["items"]] == ["Bluey"]
    grown, _d = _pair(api, "watch", name="Laptop")
    _st, _h, theirs = Client(api, grown).call("GET", "/api/v1/library/films")
    heat = theirs["items"][0]
    for path in (f"/api/v1/library/items/{heat['id']}", f"/api/v1/library/items/{heat['id']}/file",
                 heat["poster"]):
        status, _h, _b = _get(api, token, path)
        assert status == 404, path


def test_only_an_admin_rescans_and_nothing_is_listed_once_sharing_is_off(shared):
    api, settings, _m, _k = shared
    token, _d = _pair(api, "watch")
    c = Client(api, token)
    assert c.call("POST", "/api/v1/library/rescan")[0] == 403
    admin, _d = _pair(api, "admin", name="Desk")
    assert Client(api, admin).call("POST", "/api/v1/library/rescan")[0] == 202
    _share(settings, on=False)
    api.library.rescan()
    deadline = time.monotonic() + 10
    while api.library.on and time.monotonic() < deadline:
        time.sleep(0.05)
    _st, _h, top = c.call("GET", "/api/v1/library")
    assert top == {"on": False, "walking": False, "folders": []}
    assert c.call("GET", "/api/v1/library/films")[0] == 404
    _st, _h, info = c.call("GET", "/api/v1/info")
    assert sl.CAPABILITY not in info["capabilities"]


@pytest.mark.parametrize("raw, ok", [
    ("/media/films", True), ("relative/films", False), ("/", False), ("", False),
    ("/media/\nfilms", False), ("/" + "x" * 2000, False), (None, False), (5, False),
])
def test_a_shared_folder_is_read_as_from_outside(raw, ok):
    assert (sl.clean_path(raw) is not None) is ok


def test_the_kept_folders_are_read_as_from_outside():
    class S:
        def __init__(self, v):
            self.v = v

        def value(self, _k, _d=None):
            return self.v
    good = sl.folders_text([sl.Shared("/a", True), sl.Shared("/b")])
    assert sl.shared_of(S(good)) == [sl.Shared("/a", True), sl.Shared("/b", False)]
    for bad in ("", "nope", "{}", json.dumps([{"path": "/"}, {"path": "x"}, 3]),
                json.dumps([{"path": "/a", "kids": "yes"}] * 3), "[" * 5000):
        got = sl.shared_of(S(bad))
        assert all(isinstance(f, sl.Shared) and f.path == "/a" and f.kids is False for f in got)
    many = json.dumps([{"path": f"/f{i}"} for i in range(100)])
    assert len(sl.shared_of(S(many))) == sl.FOLDERS_MAX


def test_what_is_shared_is_this_computer_s_alone():
    from dopeiptv.core import backup, sync
    for key in sl.KEYS:
        assert not sync.syncable(key), key
        assert backup.left_out(key), key


def test_a_file_s_download_goes_on_only_while_the_file_is_the_same(shared):
    api, _s, media, _k = shared
    token, _d = _pair(api, "watch")
    c = Client(api, token)
    assert "downloads" in c.call("GET", "/api/v1/info")[2]["capabilities"]
    heat = c.call("GET", "/api/v1/library/films")[2]["items"][0]
    at = f"/api/v1/library/items/{heat['id']}/file"
    path = media / "Films" / "Heat (1995)" / "Heat.1995.1080p.BluRay.mkv"
    os.utime(path, (1_700_000_000, 1_700_000_000))
    status, headers, _b = _get(api, token, at)
    tag = headers["ETag"]
    assert status == 200 and re.fullmatch(r'"[0-9a-f]{20}"', tag)
    part = {"Range": "bytes=3990-"}
    status, headers, body = _get(api, token, at, {**part, "If-Range": tag})
    assert (status, len(body), headers["ETag"]) == (206, 10, tag)
    assert _get(api, token, at, part)[0] == 206, "without If-Range as before"
    for other in ('"' + "0" * 20 + '"', "W/" + tag, "Tue, 14 Nov 2023 22:13:20 GMT", ""):
        status, headers, body = _get(api, token, at, {**part, "If-Range": other})
        assert status == 200 and len(body) == 4000 and "Content-Range" not in headers, other
    # The same size, written again: another file.
    path.write_bytes(b"J" * 4000)
    status, headers, body = _get(api, token, at, {**part, "If-Range": tag})
    assert status == 200 and body == b"J" * 4000 and headers["ETag"] != tag
    status, headers, _b = _get(api, token, at, {"Range": "bytes=4000-",
                                               "If-Range": headers["ETag"]})
    assert status == 416


def test_a_recording_hidden_is_out_of_the_lists_before_a_walk_and_shown_again_after_one(
        shared, monkeypatch):
    from dopeiptv.core.recording import RecordingManager
    from dopeiptv.services.server_rec import hidden_changed
    api, _s, media, _k = shared
    c = Client(api, _pair(api, "watch")[0])
    keep = RecordingManager.__new__(RecordingManager)
    film = str(media / "Films" / "Heat (1995)" / "Heat.1995.1080p.BluRay.mkv")
    pilot = str(next(media.rglob("*Pilot.mkv")))
    walks = []
    monkeypatch.setattr(api.library, "rescan", lambda: walks.append(1))

    def said():
        names = [f["name"] for f in c.call("GET", "/api/v1/library/films")[2]["items"]]
        rock = next(s for s in c.call("GET", "/api/v1/library/series")[2]["items"]
                    if s["name"] == "30 Rock")
        top = next(f for f in c.call("GET", "/api/v1/library")[2]["folders"] if f["name"] == "media")
        return names, rock["episodes"], (top["films"], top["series"])
    assert said() == (["Heat"], 2, (1, 1))
    for p in (film, pilot):
        assert keep.set_hidden(p, True)
    hidden_changed(api, [film, pilot], True)
    assert walks == [1] and said() == ([], 1, (0, 1)), "no walk has been yet"
    # A list made of what a walk found before it was hidden does not bring it back.
    api.library._publish(api.library.snapshot().folders, walking=True)
    assert said() == ([], 1, (0, 1))
    monkeypatch.undo()
    _walked(api, lambda snap: not snap.films and not api.library._hid)
    for p in (film, pilot):
        assert keep.set_hidden(p, False)
    hidden_changed(api, [film, pilot], False)
    _walked(api, lambda snap: len(snap.films) == 1)
    assert said() == (["Heat"], 2, (1, 1))


def test_a_file_in_two_shared_folders_is_hidden_in_both(shared, tmp_path):
    api, settings, media, _kids = shared
    _share(settings, (media, False), (media / "Films", False))
    _walked(api, lambda snap: len(snap.films) == 2)
    api.library.rescan = lambda: None
    api.library.hide([str(media / "Films" / "Heat (1995)" / "Heat.1995.1080p.BluRay.mkv")], True)
    assert api.library.snapshot().films == []


def _big(folder, name):
    size = 256 * 1024 * 1024
    with open(folder / name, "wb") as fh:
        fh.write(b"fLaC" + bytes(128))
        fh.truncate(size)
    return size


def _read_play(api, url, meanwhile):
    """A play's file read by its key, *meanwhile* run after its first bytes."""
    import http.client
    conn = _Conn(api.port, Client(api).ctx, Client(api).name)
    got = 0
    try:
        conn.request("GET", url)
        r = conn.getresponse()
        assert r.status == 200
        got += len(r.read(64 * 1024))
        meanwhile()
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
    return got


@pytest.mark.parametrize("what, why", [
    *((w, y) for w in ("film", "song") for y in ("revoked", "token", "unshared")), ("film", "kids")])
def test_a_play_s_read_ends_once_its_device_may_not_have_it(served, tmp_path, monkeypatch, what, why):
    """By the play's own key as by the device's token: a film of hours ends
    with the pairing, not at its end."""
    from dopeiptv.services import server_rec
    _home, api, _host, settings = served
    settings.values["tvmaze_series"] = "false"
    monkeypatch.setattr(server_rec, "ALIVE_S", 0.0)
    folder = tmp_path / "Shared"
    folder.mkdir()
    size = _big(folder, "Long.2001.mkv" if what == "film" else "Long.flac")
    settings.values[sl.K_MUSIC] = "true"
    _share(settings, (folder, True))
    _walked(api, lambda s: s.films if what == "film" else s.music and s.music.files)
    token, did = _pair(api, "watch", kids=why == "kids")
    c = Client(api, token)
    root = "/api/v1/library/items/" if what == "film" else "/api/v1/music/tracks/"
    listed = "/api/v1/library/films" if what == "film" else "/api/v1/music/tracks"
    iid = c.call("GET", listed)[2]["items"][0]["id"]
    status, _h, play = c.call("POST", f"{root}{iid}/play", {"can": ["flac"]} if what == "song" else {})
    assert status == 201 and play["how"] == "file", play

    def ends():
        if why == "revoked":
            api.store.revoke(did)
        elif why == "token":
            assert c.call("POST", "/api/v1/devices/self/token")[0] == 200
        else:
            _share(settings, *([(folder, False)] if why == "kids" else []))
            api.library.look()
    assert _read_play(api, play["url"], ends) < size // 4


def test_a_play_paused_for_long_is_read_on(served, tmp_path, monkeypatch):
    """A player that reads nothing while it is paused: its play idles out,
    and what it had asked for still comes."""
    from dopeiptv.services import server_rec
    from dopeiptv.services import server_transcode as st
    _home, api, _host, settings = served
    monkeypatch.setattr(server_rec, "ALIVE_S", 0.0)
    folder = tmp_path / "Shared"
    folder.mkdir()
    size = _big(folder, "Long.2001.mkv")
    _share(settings, (folder, False))
    _walked(api)
    c = Client(api, _pair(api, "watch")[0])
    iid = c.call("GET", "/api/v1/library/films")[2]["items"][0]["id"]
    play = c.call("POST", f"/api/v1/library/items/{iid}/play", {})[2]
    plays = st.plays_of(api)

    def idle():
        for p in plays.all():
            p.seen -= 10 * st.IDLE_S
        plays.look()
        assert not plays.all()
    assert _read_play(api, play["url"], idle) == size
