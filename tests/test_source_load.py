"""What a source loads (core/source_load.py): its TV, Movies and Series each
on or off on its own page, never all off; a kind that is off is never asked
of the provider - whoever asks the client (providers/client._load_spar) -,
no guide without TV (providers/epg.py), and what the stores kept of it left
out of History, Continue watching, favourites and Home while it is off
(ui/mw_lists.py, core/mitt.loaded) - nothing deleted."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from dopeiptv.core import mitt, source_load


# -- the option ------------------------------------------------------------------------


def test_off_reads_only_kinds_and_never_all():
    assert source_load.off({}) == frozenset()
    assert source_load.off(None) == frozenset()
    assert source_load.off({"load_off": ["vod", "series"]}) == {"vod", "series"}
    assert source_load.off({"load_off": ["vod", "nonsense", 3, None]}) == {"vod"}
    # One is always loaded: every kind off reads as none.
    assert source_load.off({"load_off": ["live", "vod", "series"]}) == frozenset()
    # Anything but a list - a word, a set of options from elsewhere - is none.
    assert source_load.off({"load_off": "vod"}) == frozenset()
    assert source_load.off({"load_off": {"vod": 1}}) == frozenset()


def test_offered_only_for_a_providers_whole_lists():
    opts = {"load_off": ["vod"]}
    assert source_load.of_playlist({"kind": "xtream", "options": opts}) == {"vod"}
    assert source_load.of_playlist({"kind": "stalker", "options": opts}) == {"vod"}
    assert source_load.of_playlist({"options": opts}) == {"vod"}      # xtream by default
    for kind in ("m3u", "enigma2", "jellyfin", "plex", "satip", "tvheadend"):
        assert source_load.of_playlist({"kind": kind, "options": opts}) == frozenset()
    assert source_load.of_playlist(None) == frozenset()
    assert source_load.of_playlist({"kind": "xtream", "options": "x"}) == frozenset()


def test_with_off_keeps_the_key_only_when_it_says_something():
    assert source_load.with_off({"a": 1}, ["series", "vod"]) == {
        "a": 1, "load_off": ["vod", "series"]}
    assert source_load.with_off({"a": 1, "load_off": ["vod"]}, []) == {"a": 1}
    assert source_load.with_off({"load_off": ["vod"]}, ["live", "vod", "series"]) == {}
    assert source_load.with_off(None, ["x"]) == {}


def test_kept_rows_of_a_kind_that_is_off_are_not_shown():
    off = frozenset({"vod", "series"})
    live = {"_kind": "live", "stream_id": 1}
    film = {"_kind": "movie", "stream_id": 2}
    episode = {"_kind": "episode", "series_id": 3}
    station = {"_kind": "radio", "stationuuid": "x"}
    assert source_load.row_shown(live, off)
    assert not source_load.row_shown(film, off)
    assert not source_load.row_shown(episode, off)
    assert source_load.row_shown(station, off)             # no catalogue's
    assert source_load.row_shown(film, frozenset())


# -- the client --------------------------------------------------------------------------


class _Fake:
    """A client's list calls, each counted when it reaches 'the provider'."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def _ask(self, name, value):
        self.asked.append(name)
        return value

    def live_categories(self):
        return self._ask("live_categories", [{"category_id": "1"}])

    def live_streams(self, category_id=None):
        return self._ask("live_streams", [{"stream_id": 1}])

    def short_epg(self, sid, limit=8):
        return self._ask("short_epg", [{"title": "x"}])

    def epg_table(self, sid):
        return self._ask("epg_table", [{"title": "x"}])

    def vod_categories(self):
        return self._ask("vod_categories", [{"category_id": "2"}])

    def vod_streams(self, category_id=None):
        return self._ask("vod_streams", [{"stream_id": 2}])

    def vod_info(self, vid):
        return self._ask("vod_info", {"info": {}})

    def series_categories(self):
        return self._ask("series_categories", [{"category_id": "3"}])

    def series_list(self, category_id=None):
        return self._ask("series_list", [{"series_id": 3}])

    def series_info(self, sid):
        return self._ask("series_info", {"episodes": {}})

    def xmltv(self):
        return self._ask("xmltv", b"<tv/>")

    def loaded(self, kind):
        return self._ask(f"loaded:{kind}", ([{"category_id": "x"}], [{"stream_id": 9}], True))


def _spared(off: list[str], kind: str = "xtream") -> _Fake:
    from dopeiptv.providers.client import _load_spar
    c = _Fake()
    _load_spar(c, {"kind": kind, "options": {"load_off": off}})
    return c


def test_a_kind_that_is_off_is_never_asked():
    c = _spared(["vod", "series"])
    assert c.load_off == {"vod", "series"}
    assert c.vod_categories() == [] and c.vod_streams() == [] and c.vod_streams("2") == []
    assert c.vod_info(2) == {}
    assert c.series_categories() == [] and c.series_list() == [] and c.series_info(3) == {}
    assert c.asked == []
    # TV is still asked as before.
    assert c.live_streams() == [{"stream_id": 1}] and c.xmltv() == b"<tv/>"
    assert c.asked == ["live_streams", "xmltv"]


def test_without_tv_no_channel_and_no_guide_is_asked():
    c = _spared(["live"])
    assert c.live_categories() == [] and c.live_streams() == [] and c.live_streams("1") == []
    assert c.short_epg(1) == [] and c.epg_table(1) == []
    with pytest.raises(RuntimeError):
        c.xmltv()
    assert c.asked == []
    assert c.vod_streams() == [{"stream_id": 2}]


def test_a_portals_lists_as_loaded_leave_the_kind_out():
    c = _spared(["series"], kind="stalker")
    assert c.loaded("series") == ([], [], True)
    assert c.loaded("vod")[1] == [{"stream_id": 9}]
    assert c.asked == ["loaded:vod"]


def test_another_kind_of_source_loads_everything():
    c = _spared(["vod"], kind="m3u")
    assert c.load_off == frozenset()
    assert c.vod_streams() == [{"stream_id": 2}]
    assert c.asked == ["vod_streams"]


def test_make_client_asks_the_panel_nothing_of_a_kind_that_is_off(monkeypatch):
    from dopeiptv.providers import client as client_mod
    asked: list[str] = []

    def api(self, **params):
        asked.append(params.get("action"))
        return []
    monkeypatch.setattr(client_mod.XtreamClient, "_api", api)
    c = client_mod.make_client({"id": "ab12cd34", "kind": "xtream", "server": "http://h:8080",
                                "username": "u", "password": "p",
                                "options": {"load_off": ["vod"]}})
    assert c.load_off == {"vod"}
    assert c.vod_categories() == [] and c.vod_streams() == []
    assert "get_vod_categories" not in asked and "get_vod_streams" not in asked
    plain = client_mod.make_client({"id": "ab12cd35", "kind": "xtream",
                                    "server": "http://h:8080", "username": "u",
                                    "password": "p"})
    assert plain.load_off == frozenset()


# -- the guide -------------------------------------------------------------------------


def test_no_guide_is_downloaded_or_read_without_tv(tmp_path):
    from dopeiptv.providers.epg import NoGuideSource, XmltvGuide
    cache = tmp_path / "g.xml"
    cache.write_bytes(b'<?xml version="1.0"?><tv><channel id="a"/></tv>')
    client = SimpleNamespace(server="http://h:8080", load_off=frozenset({"live"}))
    g = XmltvGuide(client=client, cache_path=str(cache))
    assert g.live_unloaded()
    assert not g.has_source() and not g.can_load()
    with pytest.raises(NoGuideSource):
        g._download()
    # A copy from before stays on the disk, unread.
    assert not g.load_cached() and cache.exists()
    assert not g.ensure_loaded()
    loaded = SimpleNamespace(server="http://h:8080", load_off=frozenset({"vod"}))
    assert not XmltvGuide(client=loaded, cache_path=str(cache)).live_unloaded()


# -- Home ------------------------------------------------------------------------------


def test_home_leaves_out_what_its_source_does_not_load():
    unloaded = {"a": frozenset({"vod", "series"})}
    film = mitt.Entry(mitt.FILM, "2", "Film", {}, "a")
    show = mitt.Entry(mitt.SERIES, "3", "Show", {}, "a")
    episode = mitt.Entry(mitt.EPISODE, "4", "Ep", {}, "a")
    channel = mitt.Entry(mitt.CHANNEL, "1", "Ch", {}, "a")
    other_film = mitt.Entry(mitt.FILM, "2", "Film", {}, "b")
    station = mitt.Entry(mitt.RADIO, "radio:x", "Station", {})
    assert not mitt.loaded(film, unloaded)
    assert not mitt.loaded(show, unloaded)
    assert not mitt.loaded(episode, unloaded)
    assert mitt.loaded(channel, unloaded)
    assert mitt.loaded(other_film, unloaded)      # another source loads it
    assert mitt.loaded(station, unloaded)          # no source's
    assert mitt.loaded(film, {})


# -- the lists -------------------------------------------------------------------------


def test_history_and_continue_leave_out_a_kind_that_is_off():
    from dopeiptv.ui.mw_lists import _ListsMixin

    class Window(_ListsMixin):
        def __init__(self, off):
            self.client = SimpleNamespace(load_off=off)

        def _lock_shut(self):
            return {}
    rows = [{"_kind": "live", "stream_id": 1}, {"_kind": "movie", "stream_id": 2},
            {"_kind": "episode", "series_id": 3}, {"_kind": "file", "path": "/x.mkv"}]
    assert Window(frozenset({"vod", "series"}))._lock_filter(rows) == [rows[0], rows[3]]
    assert Window(frozenset())._lock_filter(rows) == rows
    # A client from before (no load_off) loads everything.
    w = Window(frozenset())
    w.client = SimpleNamespace()
    assert w._lock_filter(rows) == rows
