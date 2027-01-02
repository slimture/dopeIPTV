"""The Xtream output's own files (services/server_xtream_lib.py,
docs/design/server-api.md 12.2 and 19): the folders shared with Share my
files listed to an Xtream login beside the sources' films and series - a
folder's films, its other videos and its series, each folder's categories
named after it and listed before the sources' - a kids login only the folders for kids, and nothing once
its kids profile is gone; a file played straight from its folder, whole
or a byte range, never through a link nor outside its folder, no
connection of the account taken; its picture from beside it; nothing of
a path told; nothing at all while nothing is shared."""
from __future__ import annotations

import os
import time
from http.client import IncompleteRead

import pytest

from dopeiptv.core.recording import RecordingManager
from dopeiptv.services import server_library as sl
from dopeiptv.services import server_rec
from dopeiptv.services import server_xtream_lib as xl
from dopeiptv.services import server_xtream_vod as xv
from tests.test_server_library import _share, _tree, _walked
from tests import test_server_xtream_vod as base
from tests.test_server_xtream_vod import _api, _get, _login

xt = base.xt


def _shared(api, tmp_path):
    media, kids = tmp_path / "media", tmp_path / "kids"
    media.mkdir()
    kids.mkdir()
    _tree(media)
    (kids / "Bluey.S01E01.Magic.Xylophone.mkv").write_bytes(b"k" * 100)
    outside = tmp_path / "Private.2020.mkv"
    outside.write_bytes(b"p" * 100)
    os.symlink(outside, media / "Films" / "Link.2020.mkv")
    _share(api.store.settings, (media, False), (kids, True))
    _walked(api, lambda snap: len(snap.folders) == 2 and len(snap.series) == 2)
    return media, kids


def _mine(rows):
    return [r for r in rows if r.get("category_name", "").startswith("My files")]


def _cat_of(cats, name):
    return next(c["category_id"] for c in cats if c["category_name"] == name)


def test_nothing_of_the_files_while_nothing_is_shared(xt):
    home, api, *_rest = xt
    login = _login(api)
    assert not _mine(_api(home, login, action="get_vod_categories"))
    assert not _mine(_api(home, login, action="get_series_categories"))
    names = [f["name"] for f in _api(home, login, action="get_vod_streams")]
    assert names == ["Dune (2021)", "Amélie", "Loose", "Held"], "the sources' alone, as before"


def test_each_shared_folder_is_its_own_categories(xt, tmp_path):
    home, api, *_rest = xt
    _shared(api, tmp_path)
    login = _login(api)
    vod = _api(home, login, action="get_vod_categories")
    assert [c["category_name"] for c in vod] == [
        "My files · media", "My files · media · Other videos", "Drama", "Uncategorized"], \
        "each folder's films and its other videos first, then the sources'"
    series = _api(home, login, action="get_series_categories")
    names = [c["category_name"] for c in series]
    assert names[:2] == ["My files · media", "My files · kids"] and len(names) > 2, \
        "the folders' series first, then the sources'"
    films = _api(home, login, action="get_vod_streams",
                 category_id=_cat_of(vod, "My files · media"))
    assert [f["name"] for f in films] == ["Heat"], "never the link out of the folder"
    heat = films[0]
    assert heat["stream_type"] == "movie" and heat["container_extension"] == "mkv"
    assert heat["year"] == "1995" and heat["stream_icon"].endswith(f"/f/{heat['stream_id']}.jpg")
    videos = _api(home, login, action="get_vod_streams",
                  category_id=_cat_of(vod, "My files · media · Other videos"))
    assert sorted(v["name"] for v in videos) == ["beach", "birthday"]
    every = _api(home, login, action="get_vod_streams")
    assert [f["name"] for f in every][:4] == ["Dune (2021)", "Amélie", "Loose", "Held"]
    assert [f["num"] for f in every] == list(range(1, len(every) + 1))
    ids = [f["stream_id"] for f in every]
    assert len(set(ids)) == len(ids) and all(1 <= i <= 2 ** 31 - 1 for i in ids)
    told = repr(every) + repr(vod) + repr(series)
    assert str(tmp_path) not in told and "Heat.1995" not in told, "nothing of a path"


def test_a_film_s_details_come_from_its_nfo(xt, tmp_path):
    home, api, *_rest = xt
    _shared(api, tmp_path)
    login = _login(api)
    heat = next(f for f in _api(home, login, action="get_vod_streams") if f["name"] == "Heat")
    info = _api(home, login, action="get_vod_info", vod_id=heat["stream_id"])
    assert info["info"]["name"] == "Heat" and info["info"]["year"] == "1995"
    assert info["info"]["plot"] == "A crew of thieves."
    assert info["movie_data"]["stream_id"] == heat["stream_id"]
    assert info["movie_data"]["category_id"] == heat["category_id"]


def test_a_shared_series_lists_its_seasons_and_plays_an_episode(xt, tmp_path):
    home, api, *_rest = xt
    _shared(api, tmp_path)
    login = _login(api)
    shows = _api(home, login, action="get_series")
    rock = next(s for s in shows if s["name"] == "30 Rock")
    info = _api(home, login, action="get_series_info", series_id=rock["series_id"])
    assert [s["season_number"] for s in info["seasons"]] == [1]
    eps = info["episodes"]["1"]
    assert [e["episode_num"] for e in eps] == [1, 2]
    assert [e["title"] for e in eps] == ["Pilot", "The Aftermath"]
    first = int(eps[0]["id"])
    assert xv.unpack(first) == (rock["series_id"], 1, 0), "packed as a source's episode"
    status, headers, body = _get(home, f"/series/{login[0]}/{login[1]}/{first}.mkv")
    assert status == 200 and body == b"e" * 100
    assert headers["Accept-Ranges"] == "bytes"


def test_a_shared_file_plays_whole_or_by_range_and_takes_no_connection(xt, tmp_path):
    home, api, _host, _client, files, _f = xt
    _shared(api, tmp_path)
    login = _login(api)
    heat = next(f for f in _api(home, login, action="get_vod_streams") if f["name"] == "Heat")
    path = f"/movie/{login[0]}/{login[1]}/{heat['stream_id']}.mkv"
    status, headers, body = _get(home, path)
    assert status == 200 and body == b"H" * 4000
    assert headers["Content-Type"] == "video/x-matroska"
    status, headers, body = _get(home, path, {"Range": "bytes=10-19"})
    assert status == 206 and body == b"H" * 10
    assert headers["Content-Range"] == "bytes 10-19/4000"
    status, headers, body = _get(home, path, method="HEAD")
    assert status == 200 and body == b"" and headers["Content-Length"] == "4000"
    from dopeiptv.services import server_sessions as ss
    assert not ss.sessions_of(api).all() and not files.opened, \
        "no session, nothing asked of a provider: no connection of the account"
    status, _h, _b = _get(home, f"/movie/{login[0]}/wrong/{heat['stream_id']}.mkv")
    assert status in (401, 403), "the login's password, as for a source's film"


def test_a_kids_login_sees_only_the_kids_folders(xt, tmp_path):
    home, api, *_rest = xt
    _shared(api, tmp_path)
    grown, kid = _login(api), _login(api, kids=True, name="Kids tablet")
    assert not _mine(_api(home, kid, action="get_vod_categories")), "no films for kids there"
    assert [c["category_name"] for c in _mine(_api(home, kid, action="get_series_categories"))] \
        == ["My files · kids"]
    shows = _api(home, kid, action="get_series")
    assert [s["name"] for s in shows if s["category_id"] in
            {c["category_id"] for c in _mine(_api(home, kid, action="get_series_categories"))}] \
        == ["Bluey"]
    heat = next(f for f in _api(home, grown, action="get_vod_streams") if f["name"] == "Heat")
    assert _api(home, kid, action="get_vod_info", vod_id=heat["stream_id"]) == {}
    status, _h, _b = _get(home, f"/movie/{kid[0]}/{kid[1]}/{heat['stream_id']}.mkv")
    assert status == 404, "a grown-up's file is no file for a kids login"
    status, _h, _b = _get(home, f"/images/{kid[0]}/{kid[1]}/f/{heat['stream_id']}.jpg")
    assert status == 404


def test_a_kids_login_whose_profile_is_gone_sees_none(xt, tmp_path, monkeypatch):
    home, api, *_rest = xt
    _shared(api, tmp_path)
    kid = _login(api, kids=True, name="Kids tablet")
    from dopeiptv.services import server_api
    monkeypatch.setattr(server_api, "kids_profiles", lambda _store: [])
    assert not _mine(_api(home, kid, action="get_series_categories"))
    assert not [s for s in _api(home, kid, action="get_series") if s["name"] == "Bluey"]


def test_a_shared_picture_is_made_from_the_one_beside_the_file(xt, tmp_path):
    home, api, *_rest = xt
    _shared(api, tmp_path)
    login = _login(api)
    heat = next(f for f in _api(home, login, action="get_vod_streams") if f["name"] == "Heat")
    status, headers, body = _get(home, f"/images/{login[0]}/{login[1]}/f/{heat['stream_id']}.jpg")
    assert status == 200 and headers["Content-Type"] == "image/jpeg"
    assert body[:2] == b"\xff\xd8"
    status, _h, _b = _get(home, f"/images/{login[0]}/{login[1]}/fb/{heat['stream_id']}.jpg")
    assert status == 404, "no backdrop of a shared film"


def test_a_folder_no_longer_shared_plays_nothing(xt, tmp_path):
    home, api, *_rest = xt
    media, _kids = _shared(api, tmp_path)
    login = _login(api)
    heat = next(f for f in _api(home, login, action="get_vod_streams") if f["name"] == "Heat")
    _share(api.store.settings, (tmp_path / "kids", True))
    _walked(api, lambda snap: len(snap.folders) == 1)
    status, _h, _b = _get(home, f"/movie/{login[0]}/{login[1]}/{heat['stream_id']}.mkv")
    assert status == 404
    assert not [f for f in _api(home, login, action="get_vod_streams") if f["name"] == "Heat"]
    _share(api.store.settings, (media, False), on=False)
    api.library.look()
    deadline = time.monotonic() + 10
    while sl.shelf_of(api) is not None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _mine(_api(home, login, action="get_series_categories")), "sharing off: none"


def test_a_file_outside_its_folder_is_never_handed_on(xt, tmp_path, monkeypatch):
    home, api, *_rest = xt
    _shared(api, tmp_path)
    login = _login(api)
    heat = next(f for f in _api(home, login, action="get_vod_streams") if f["name"] == "Heat")
    snap = api.library.snapshot()
    it = next(i for i in snap.films if i.title == "Heat")
    monkeypatch.setattr(it, "path", str(tmp_path / "Private.2020.mkv"))
    status, _h, body = _get(home, f"/movie/{login[0]}/{login[1]}/{heat['stream_id']}.mkv")
    assert status == 404 and b"p" * 100 not in body


def test_the_rows_numbered_are_every_shared_title_kept_per_version(xt, tmp_path):
    home, api, *_rest = xt
    assert xl.number_rows(home, xv.sv.FILM) is None, "nothing shared: no rows"
    _shared(api, tmp_path)
    version, films = xl.number_rows(home, xv.sv.FILM)
    snap = api.library.snapshot()
    assert version == snap.version
    assert set(films) == {it.iid for it in snap.films + snap.videos}
    assert xl.number_rows(home, xv.sv.FILM)[1] is films, "kept, not made again"
    _version, shows = xl.number_rows(home, xv.sv.SERIES)
    assert set(shows) == set(snap.series)
    assert all(r["category_id"].startswith("f_") for r in shows.values())
    assert sl.shelf_of(api) is api.library


def test_a_read_ends_once_its_alive_says_no(tmp_path, monkeypatch):
    import io

    from dopeiptv.services import server_rec

    class Handler:
        headers: dict = {}
        close_connection = False

        def __init__(self):
            self.wfile = io.BytesIO()
            self.status = 0

        def send_response(self, status):
            self.status = status

        def send_header(self, *_a):
            pass

        def end_headers(self):
            pass

        def _idle_limit(self, _s):
            pass

    path = tmp_path / "big.mkv"
    path.write_bytes(b"x" * (server_rec.CHUNK * 4))
    item = sl.Item("l_1", str(path), "f_1", sl.VIDEO, "big")
    monkeypatch.setattr(server_rec, "ALIVE_S", 0.0)
    asked = []

    def alive():
        asked.append(1)
        return len(asked) < 2
    h = Handler()
    server_rec.serve_file(h, item, False, mark="server", alive=alive)
    assert h.status == 200 and h.close_connection
    assert len(h.wfile.getvalue()) == server_rec.CHUNK, "one read, then it stopped"
    h = Handler()
    server_rec.serve_file(h, item, False, mark="server", alive=lambda: True)
    assert len(h.wfile.getvalue()) == server_rec.CHUNK * 4 and not h.close_connection


def test_a_server_with_no_source_offers_its_files_alone(xt, tmp_path, monkeypatch):
    """dopeIPTV with only its own files - no provider - as a media server for
    an IPTV app: the login works and lists My files, nothing else."""
    home, api, *_rest = xt
    monkeypatch.setattr(home, "served", lambda: [])
    _shared(api, tmp_path)
    login = _login(api)
    assert _api(home, login)["user_info"]["auth"] == 1
    vod = _api(home, login, action="get_vod_categories")
    assert [c["category_name"] for c in vod] == ["My files · media",
                                                 "My files · media · Other videos"]
    assert sorted(f["name"] for f in _api(home, login, action="get_vod_streams")) == \
        ["Heat", "beach", "birthday"]
    assert [s["name"] for s in _api(home, login, action="get_series")] == ["30 Rock", "Bluey"]
    heat = next(f for f in _api(home, login, action="get_vod_streams") if f["name"] == "Heat")
    status, _h, body = _get(home, f"/movie/{login[0]}/{login[1]}/{heat['stream_id']}.mkv")
    assert status == 200 and body == b"H" * 4000


def _cut_short(monkeypatch, change):
    """What a read has sent when *change* is done after its first KiB."""
    write, sent = server_rec.write_media, []
    monkeypatch.setattr(server_rec, "CHUNK", 1024)
    monkeypatch.setattr(server_rec, "ALIVE_S", 0.0)

    def one(h, chunk):
        write(h, chunk)
        sent.append(len(chunk))
        if len(sent) == 1:
            change()
    monkeypatch.setattr(server_rec, "write_media", one)
    return sent


def test_a_recording_hidden_while_it_plays_ends_and_is_not_played_anew(xt, tmp_path, monkeypatch):
    home, api, *_rest = xt
    media, _kids = _shared(api, tmp_path)
    login = _login(api)
    heat = next(f for f in _api(home, login, action="get_vod_streams") if f["name"] == "Heat")
    at = f"/movie/{login[0]}/{login[1]}/{heat['stream_id']}.mkv"
    film = str(media / "Films" / "Heat (1995)" / "Heat.1995.1080p.BluRay.mkv")
    keep = RecordingManager.__new__(RecordingManager)
    sent = _cut_short(monkeypatch, lambda: keep.set_hidden(film, True))     # no walk has seen it
    with pytest.raises(IncompleteRead):
        _get(home, at)
    assert sent == [1024]
    assert _get(home, at)[0] == 404
    keep.set_hidden(film, False)
    assert _get(home, at)[0] == 200
