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


# -- the rows of hidden categories -----------------------------------------------------


def test_the_category_settings_say_which_rows_are_kept_nowhere(tmp_path):
    from PyQt6.QtCore import QSettings

    from dopeiptv.core.stores import CategoryOverrides
    assert source_load.hidden("p1", "live") is None           # never read: all kept
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    ov = CategoryOverrides(s, "category_overrides_p1")
    assert source_load.hidden("p1", "live") == frozenset()
    ov.update_many("live", ["2", "3"], hidden=True)
    ov.update("live", "3", locked=True)                       # locked: its rows stay
    ov.update("vod", "9", hidden=True)
    assert source_load.hidden("p1", "live") == {"2"}
    assert source_load.hidden("p1", "vod") == {"9"}
    assert source_load.hidden("p1", "series") == frozenset()
    ov.update("live", "2", hidden=False)
    assert source_load.hidden("p1", "live") == frozenset()
    # Read again from the settings (another window, a later start).
    ov.update("live", "4", hidden=True)
    source_load.forget()
    CategoryOverrides(s, "category_overrides_p1")
    assert source_load.hidden("p1", "live") == {"4"}
    # The key of no source is no source's.
    CategoryOverrides(s, "category_overrides")
    assert source_load.hidden("", "live") is None


def test_without_hidden_takes_out_only_those_rows():
    rows = [{"stream_id": 1, "category_id": "1"}, {"stream_id": 2, "category_id": 2},
            {"stream_id": 3, "category_id": None}, "junk"]
    assert source_load.without_hidden(rows, frozenset({"2"})) == [rows[0], rows[2], "junk"]
    assert source_load.without_hidden(rows, frozenset()) is rows
    keyed = {"a": {"category_id": "2"}, "b": {"category_id": "5"}}
    assert source_load.without_hidden(keyed, frozenset({"2"})) == [{"category_id": "5"}]
    refused = {"user_info": {"auth": 0}}
    assert source_load.without_hidden(refused, frozenset({"2"})) is refused


ROWS = [{"stream_id": i, "name": f"C{i}", "category_id": str(i % 3)} for i in range(9)]


def _xtream(tmp_path, monkeypatch, hide):
    """An Xtream client whose panel answers ROWS (each request counted) and
    whose source hides what *hide* holds (a set to change)."""
    from dopeiptv.providers import client as client_mod
    asked: list[str] = []

    def api(self, **params):
        asked.append(params.get("action"))
        return [dict(r) for r in ROWS]
    monkeypatch.setattr(client_mod.XtreamClient, "_api", api)
    c = client_mod.XtreamClient("http://h.tv", "u", "p", cache_path=str(tmp_path / "c.json"))
    c.hidden_of = lambda mode: frozenset(hide) if mode == "live" else frozenset()
    return c, asked


def _kept(rows):
    return sorted(r["stream_id"] for r in rows)


def test_a_hidden_categorys_rows_are_kept_nowhere_in_memory(tmp_path, monkeypatch):
    import json
    hide = {"2"}
    c, asked = _xtream(tmp_path, monkeypatch, hide)
    assert _kept(c.live_streams()) == [0, 1, 3, 4, 6, 7]
    assert asked == ["get_live_streams"]
    assert _kept(c._list_cache[("get_live_streams", None)][1]) == [0, 1, 3, 4, 6, 7]
    # The disk keeps the reply whole.
    disk = c._list_file(("get_live_streams", None))
    assert _kept(json.loads(open(disk, encoding="utf-8").read())) == list(range(9))
    # A category hidden since: let go of, nothing asked.
    hide.add("1")
    assert _kept(c.live_streams()) == [0, 3, 6]
    assert _kept(c._list_cache[("get_live_streams", None)][1]) == [0, 3, 6]
    # One shown again: read from the disk's whole copy, nothing asked.
    hide.discard("2")
    assert _kept(c.live_streams()) == [0, 2, 3, 5, 6, 8]
    assert asked == ["get_live_streams"]
    # Films and series are not touched by TV's hidden categories.
    assert len(c.vod_streams()) == 9


def test_a_category_shown_again_without_a_fresh_copy_is_asked_once(tmp_path, monkeypatch):
    import os
    hide = {"2"}
    c, asked = _xtream(tmp_path, monkeypatch, hide)
    c.live_streams()
    os.unlink(c._list_file(("get_live_streams", None)))       # no copy on the disk
    hide.clear()
    assert _kept(c.live_streams()) == list(range(9))
    assert asked == ["get_live_streams", "get_live_streams"]
    assert _kept(c.live_streams()) == list(range(9))          # and kept so
    assert len(asked) == 2


def test_a_copy_from_the_disk_is_read_as_hidden_says(tmp_path, monkeypatch):
    hide = {"0"}
    c, asked = _xtream(tmp_path, monkeypatch, set())
    c.live_streams()                                          # the disk: every row
    again, _ = _xtream(tmp_path, monkeypatch, hide)           # a later start
    assert _kept(again.live_streams()) == [1, 2, 4, 5, 7, 8]
    assert asked == ["get_live_streams"]                      # read from the disk


def test_unknown_hidden_categories_keep_every_row(tmp_path, monkeypatch):
    c, _ = _xtream(tmp_path, monkeypatch, set())
    c.hidden_of = lambda mode: None
    assert len(c.live_streams()) == 9
    c.hidden_of = None
    assert len(c.live_streams()) == 9


def test_a_provider_down_serves_its_copy_as_hidden_says(tmp_path, monkeypatch):
    from dopeiptv.core._lazy_requests import requests
    from dopeiptv.providers import client as client_mod
    hide = {"2"}
    c, asked = _xtream(tmp_path, monkeypatch, hide)
    c.live_streams()

    def down(self, **params):
        raise requests.ConnectionError("down")
    monkeypatch.setattr(client_mod.XtreamClient, "_api", down)
    c.clear_list_cache()
    hide.add("1")
    assert _kept(c.live_streams()) == [0, 3, 6]
    hide.clear()                                              # shown again, the disk's copy
    assert _kept(c.live_streams()) == list(range(9))


PLAYLIST = """#EXTM3U
#EXTINF:-1 tvg-id="a1" group-title="A",A one
http://h/a1
#EXTINF:-1 tvg-id="b1" group-title="B" catchup="shift",B one
http://h/b1
#EXTINF:-1 tvg-id="b2" group-title="B",B two
http://h/b2
#EXTINF:-1 tvg-id="c1" group-title="C",C one
http://h/c1
"""


def _m3u(monkeypatch, hide, stable=True):
    from dopeiptv.providers.client import M3UClient
    fetched: list[int] = []
    c = M3UClient("http://h/list.m3u", stable=stable)

    def fetch():
        fetched.append(1)
        return PLAYLIST
    monkeypatch.setattr(c, "_fetch", fetch)
    c.hidden_of = lambda mode: frozenset(hide)
    return c, fetched


def test_a_playlists_hidden_group_keeps_only_what_plays(monkeypatch):
    from datetime import datetime, timedelta
    hide = {"B"}
    c, fetched = _m3u(monkeypatch, hide)
    names = [r["name"] for r in c.live_streams()]
    assert names == ["A one", "C one"]
    # Every group still listed: Manage categories shows a hidden one again.
    assert [g["category_id"] for g in c.live_categories()] == ["A", "B", "C"]
    # A channel of the hidden group still plays, records and goes back.
    b1 = next(k for k, v in c._by_stream_id.items() if v.get("_url") == "http://h/b1")
    assert c.live_url(b1) == "http://h/b1"
    assert c.timeshift_urls(b1, datetime.now() - timedelta(hours=1), 30)
    slim = c._by_stream_id[b1]
    assert "name" not in slim and "stream_icon" not in slim
    assert fetched == [1]
    # A group hidden since: let go of, nothing fetched.
    hide.add("C")
    assert [r["name"] for r in c.live_streams()] == ["A one"]
    c1 = next(k for k, v in c._by_stream_id.items() if v.get("_url") == "http://h/c1")
    assert c.live_url(c1) == "http://h/c1"
    assert fetched == [1]
    # One shown again: the playlist read once more.
    hide.clear()
    assert [r["name"] for r in c.live_streams()] == ["A one", "B one", "B two", "C one"]
    assert fetched == [1, 1]
    assert c.live_streams() and fetched == [1, 1]


def test_a_playlist_with_every_group_hidden_is_no_empty_playlist(monkeypatch):
    c, _ = _m3u(monkeypatch, {"A", "B", "C"}, stable=False)
    assert c.live_streams() == []
    assert c._loaded and len(c.live_categories()) == 3
    assert c.live_url(1) == "http://h/a1"                     # by place too


def test_make_client_gives_its_clients_the_sources_hidden_categories(tmp_path):
    from PyQt6.QtCore import QSettings

    from dopeiptv.core.stores import CategoryOverrides
    from dopeiptv.providers.client import make_client
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    CategoryOverrides(s, "category_overrides_ab12cd34").update("live", "7", hidden=True)
    c = make_client({"id": "ab12cd34", "kind": "xtream", "server": "http://h:8080",
                     "username": "u", "password": "p"})
    assert c.hidden_of("live") == {"7"} and c._drop_for(("get_live_streams", None)) == {"7"}
    assert c._drop_for(("get_live_categories",)) is None       # no rows of categories
    m = make_client({"id": "ab12cd34", "kind": "m3u", "server": "http://h/list.m3u"})
    assert m.hidden_of("live") == {"7"}
