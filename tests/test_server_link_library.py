"""The server's library from the desktop (core/server_link.library, core/
server_relay.py, ui/mw_home_library.py): what it shares read as from
outside, a file played through the app's own relay with Range - the key in
no address it hands on, nothing of the request but its range -, a poster
fetched once into the app's cache."""
from __future__ import annotations

import urllib.error
import urllib.request

import pytest

from dopeiptv.core import server_link as sl
from dopeiptv.core.server_relay import Relay
from tests import test_server_api as base
from tests.test_server_library import PNG, _share, _walked

served = base.served
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _paired(api, scope="watch", name="Desk", kids=False):
    offer = api.new_pairing((scope,), kids, by="a test")
    return sl.pair(f"127.0.0.1:{api.port}", offer.code, name, rounds=1000)


@pytest.fixture
def shelf(served, tmp_path):
    _home, api, _host, settings = served
    media = tmp_path / "media"
    (media / "Heat (1995)").mkdir(parents=True)
    film = media / "Heat (1995)" / "Heat.1995.mkv"
    film.write_bytes(bytes(range(256)) * 64)
    (media / "Heat (1995)" / "poster.png").write_bytes(PNG)
    show = media / "Bluey" / "Season 1"
    show.mkdir(parents=True)
    (show / "Bluey.S01E02.Hospital.mp4").write_bytes(b"e" * 300)
    (show / "Bluey.S01E01.Magic.Xylophone.mp4").write_bytes(b"e" * 300)
    (media / "beach.mp4").write_bytes(b"b" * 300)
    _share(settings, (media, False))
    _walked(api, lambda snap: len(snap.films) == 1 and len(snap.series) == 1)
    return api, film


def test_the_library_as_this_computer_sees_it(shelf):
    api, _film = shelf
    p = _paired(api)
    on, films, series, videos = sl.library(p)
    assert on and [f.name for f in films] == ["Heat"] and films[0].year == "1995"
    assert films[0].format == "mkv" and films[0].poster and films[0].size == 256 * 64
    assert [s.name for s in series] == ["Bluey"] and series[0].episodes == 2
    assert [v.name for v in videos] == ["beach"]
    eps = sl.library_episodes(p, series[0].id)
    assert [(e.season, e.episode, e.name) for e in eps] == \
        [(1, 1, "Magic Xylophone"), (1, 2, "Hospital")]
    with pytest.raises(sl.LinkError):
        sl.library_episodes(p, "../x")


def test_nothing_shared_is_said_as_such(served):
    _home, api, _host, settings = served
    p = _paired(api)
    assert sl.library(p) == (False, [], [], [])


def test_the_relay_plays_a_library_file_with_range_and_nothing_else(shelf):
    api, film = shelf
    data = film.read_bytes()
    p = _paired(api)
    lid = sl.library(p)[1][0].id
    relay = Relay(p)
    try:
        url = relay.library_url(lid, "mkv")
        assert p.token not in url and url.endswith(f"/{lid}.mkv")
        with OPENER.open(url, timeout=10) as r:
            assert r.read() == data and r.headers["Content-Type"] == "video/x-matroska"
        req = urllib.request.Request(url, headers={"Range": "bytes=10-19"})
        with OPENER.open(req, timeout=10) as r:
            assert r.status == 206 and r.read() == data[10:20]
        for bad in (url.replace(relay.key, "x" * 32), url.replace(lid, "l_" + "0" * 20),
                    url.replace(".mkv", ".exe")):
            with pytest.raises(urllib.error.HTTPError) as e:
                OPENER.open(bad, timeout=10)
            assert e.value.code == 404
    finally:
        relay.close()


def test_a_poster_is_a_jpeg_of_its_own(shelf):
    api, _film = shelf
    p = _paired(api)
    heat = sl.library(p)[1][0]
    data = sl.library_poster(p, "items", heat.id)
    assert data and data[:3] == b"\xff\xd8\xff"
    assert sl.library_poster(p, "items", "l_" + "0" * 20) is None
    assert sl.library_poster(p, "../etc", heat.id) is None


def test_what_the_server_says_of_its_library_is_read_as_from_outside():
    rows, cursor = sl.read_lib_items({"items": [
        {"id": "l_" + "a" * 20, "kind": "film", "name": "X‮" + "y" * 500, "year": "19955",
         "format": "mkv", "size": -4, "poster": "yes"},
        {"id": "../../etc/passwd", "format": "mkv"},
        {"id": "l_" + "b" * 20, "format": "exe"},
        "not a row"], "next": "<script>"})
    assert len(rows) == 1 and rows[0].year == "" and rows[0].size == 0
    assert len(rows[0].name) <= sl.TEXT_MAX and "‮" not in rows[0].name
    assert cursor is None
    with pytest.raises(sl.LinkError):
        sl.read_lib_items([])
    assert sl.read_lib_episodes({"seasons_list": "x"}) == []
