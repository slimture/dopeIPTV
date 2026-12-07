"""The window's guide keeps in memory only the programmes of the source's
own channels (providers/epg.XmltvGuide.trim): one xmltv.php is read as
before and kept whole on disk, and a provider's guide of tens of thousands
of channels no longer sits in memory for the few thousand the source lists.
Which channels are the source's: every channel of its whole list as the
provider sent it - hidden categories' too, so a favourite there keeps its
programme - and Nerd's guide channels chosen by hand (the clients'
guide_keys). One wanted later is read back from the copy on disk."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from dopeiptv.providers.client import guide_keys_of
from dopeiptv.providers.epg import XmltvGuide


def _stamp(dt: datetime) -> str:
    return dt.strftime("%Y%m%d%H%M%S +0000")


def _guide(channels: dict[str, str]) -> bytes:
    """An XMLTV guide: per channel id its display name and two programmes."""
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    out = ['<?xml version="1.0" encoding="UTF-8"?>', "<tv>"]
    for cid, name in channels.items():
        out.append(f'<channel id="{cid}"><display-name>{name}</display-name></channel>')
    for cid in channels:
        for i in range(2):
            start, stop = now + timedelta(hours=i), now + timedelta(hours=i + 1)
            out.append(f'<programme channel="{cid}" start="{_stamp(start)}" '
                       f'stop="{_stamp(stop)}"><title>{cid} {i}</title></programme>')
    out.append("</tv>")
    return "\n".join(out).encode()


CHANNELS = {"a.se": "Kanal A", "b.se": "Kanal B", "c.se": "Kanal C", "far.us": "Far Away"}


def _on_disk(tmp_path, keys, trim=True, cache=True):
    path = tmp_path / "guide.xml"
    path.write_bytes(_guide(CHANNELS))
    client = SimpleNamespace(server="http://h:8080", guide_keys=lambda: keys["now"])
    return XmltvGuide(client, cache_path=str(path) if cache else None, trim=trim)


def test_guide_keys_of_reads_every_row():
    rows = [{"epg_channel_id": " A.SE ", "name": "Kanal A"}, {"name": "Kanal B"}, "junk"]
    assert guide_keys_of(rows) == {("a.se", "Kanal A"), ("", "Kanal B")}


def test_the_guide_keeps_the_sources_own_channels(tmp_path):
    keys = {"now": frozenset({("a.se", "Kanal A"), ("", "Kanal B")})}   # B by its name
    g = _on_disk(tmp_path, keys)
    assert g.load_cached()
    assert set(g._by_id) == {"a.se", "b.se"}
    # Every channel the guide holds is still there to choose by hand.
    assert g.channel_ids() == sorted(CHANNELS)
    assert g.schedule({"epg_channel_id": "a.se", "name": "Kanal A"}) is not None
    assert g.schedule({"name": "Kanal B"}) is not None
    assert g.schedule({"epg_channel_id": "far.us", "name": "Far Away"}) is None


@pytest.mark.parametrize("why", ["unknown", "no trim", "no copy on disk"])
def test_every_channel_is_kept_when_it_cannot_be_read_back(tmp_path, why):
    keys = {"now": None if why == "unknown" else frozenset({("a.se", "")})}
    g = _on_disk(tmp_path, keys, trim=why != "no trim")
    if why == "no copy on disk":
        # A guide read straight in, never from a copy: none to read back from.
        g = XmltvGuide(g.client, cache_path=None, trim=True)
        g._parse(_guide(CHANNELS))
        g._loaded = True
        g._settle()
    else:
        assert g.load_cached()
    assert set(g._by_id) == set(CHANNELS)


def test_a_channel_wanted_later_is_read_back_from_the_disk(tmp_path):
    keys = {"now": frozenset({("a.se", "")})}
    g = _on_disk(tmp_path, keys)
    assert g.load_cached() and set(g._by_id) == {"a.se"}
    # The source lists one more, or one was chosen by hand: read back.
    keys["now"] = frozenset({("a.se", ""), ("c.se", "")})
    assert g.keep_channels()
    assert set(g._by_id) == {"a.se", "c.se"}
    assert g.schedule({"epg_channel_id": "c.se"}) is not None
    # And one no longer listed is let go again.
    keys["now"] = frozenset({("c.se", "")})
    assert g.keep_channels()
    assert set(g._by_id) == {"c.se"}


def test_hidden_categories_channels_are_the_sources_own(tmp_path, monkeypatch):
    """A's rows of hidden categories are kept nowhere in memory, but they
    are the source's channels all the same: their programmes stay."""
    from dopeiptv.providers import client as client_mod
    rows = [{"stream_id": 1, "name": "Kanal A", "epg_channel_id": "a.se", "category_id": "1"},
            {"stream_id": 2, "name": "Kanal B", "epg_channel_id": "b.se", "category_id": "2"}]
    monkeypatch.setattr(client_mod.XtreamClient, "_api", lambda self, **p: [dict(r) for r in rows])
    c = client_mod.XtreamClient("http://h.tv", "u", "p", cache_path=str(tmp_path / "c.json"))
    c.hidden_of = lambda mode: frozenset({"2"}) if mode == "live" else frozenset()
    assert [r["name"] for r in c.live_streams()] == ["Kanal A"]
    assert c.guide_keys() == {("a.se", "Kanal A"), ("b.se", "Kanal B")}
    # Read from the disk at a later start, the same.
    again = client_mod.XtreamClient("http://h.tv", "u", "p", cache_path=str(tmp_path / "c.json"))
    assert again.guide_keys() is None                     # not read yet
    again.live_streams()
    assert again.guide_keys() == {("a.se", "Kanal A"), ("b.se", "Kanal B")}


def test_a_playlists_hidden_groups_channels_are_its_own(monkeypatch):
    from dopeiptv.providers.client import M3UClient
    c = M3UClient("http://h/list.m3u", stable=True)
    monkeypatch.setattr(c, "_fetch", lambda: (
        '#EXTM3U\n#EXTINF:-1 tvg-id="a.se" group-title="A",Kanal A\nhttp://h/a\n'
        '#EXTINF:-1 tvg-id="b.se" group-title="B",Kanal B\nhttp://h/b\n'))
    c.hidden_of = lambda mode: frozenset({"B"})
    assert c.guide_keys() is None                          # not read yet
    assert [r["name"] for r in c.live_streams()] == ["Kanal A"]
    assert c.guide_keys() == {("a.se", "Kanal A"), ("b.se", "Kanal B")}


def test_nerds_guide_channels_chosen_by_hand_are_kept(tmp_path, monkeypatch):
    from PyQt6.QtCore import QSettings

    from dopeiptv.core import nerd
    from dopeiptv.providers.client import make_client
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    s.setValue("nerd_enabled", "true")
    s.setValue("nerd_epg_map_ab12cd34", '{"1": "Far.US"}')
    nerd.install(s)
    try:
        from dopeiptv.providers import client as client_mod
        monkeypatch.setattr(client_mod.XtreamClient, "_api", lambda self, **p: [
            {"stream_id": 1, "name": "Kanal A", "epg_channel_id": "a.se", "category_id": "1"}])
        c = make_client({"id": "ab12cd34", "kind": "xtream", "server": "http://h:8080",
                         "username": "u", "password": "p"})
        c.live_streams()
        assert ("far.us", "") in c.guide_keys()
        assert ("a.se", "Kanal A") in c.guide_keys()
    finally:
        nerd.install(None)


def test_a_match_kept_is_kept_by_the_guide_with_nerd_off(tmp_path, monkeypatch):
    from PyQt6.QtCore import QSettings

    from dopeiptv.core import guide_match, nerd
    from dopeiptv.providers.client import make_client
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    s.setValue("nerd_enabled", "false")
    s.setValue("nerd_epg_map_ab12cd34", '{"1": "Hand.US"}')        # Nerd's, off: not used
    guide_match.keep(s, "ab12cd34", {"1": "Match.SE"})
    nerd.install(s)
    try:
        from dopeiptv.providers import client as client_mod
        monkeypatch.setattr(client_mod.XtreamClient, "_api", lambda self, **p: [
            {"stream_id": 1, "name": "Kanal A", "epg_channel_id": "a.se", "category_id": "1"}])
        c = make_client({"id": "ab12cd34", "kind": "xtream", "server": "http://h:8080",
                         "username": "u", "password": "p"})
        rows = c.live_streams()
        assert rows[0]["epg_channel_id"] == "match.se"
        assert ("match.se", "") in c.guide_keys() and ("hand.us", "") not in c.guide_keys()
    finally:
        nerd.install(None)


def test_the_window_trims_its_own_guide_alone():
    """Only the window's guide keeps the source's channels alone: the guides
    the search and server mode read are whole (trim off by default)."""
    from pathlib import Path
    src = Path(__file__).resolve().parent.parent / "dopeiptv" / "ui" / "main_window.py"
    text = src.read_text(encoding="utf-8")
    assert text.count("trim=True") == 2
    assert XmltvGuide(SimpleNamespace(server="")).trim is False
