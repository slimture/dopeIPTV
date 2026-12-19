"""Local XMLTV files are a desktop choice, never a provider's or a server's."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import gzip
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from dopeiptv.core import backup, guide_files, offline, sync
from dopeiptv.providers import epg


def _xml(title: str) -> bytes:
    now = datetime.now(timezone.utc)
    start = now - timedelta(minutes=5)
    stop = now + timedelta(hours=6)
    return (f'<tv><channel id="station"><display-name>TV</display-name></channel>'
            f'<programme start="{start:%Y%m%d%H%M%S} +0000" stop="{stop:%Y%m%d%H%M%S} +0000" '
            f'channel="station"><title>{title}</title></programme></tv>').encode()


def _title(guide):
    return guide.listings_for({"epg_channel_id": "station"})[0]["title"]


def test_desktop_choice_does_not_travel_or_authorise_another_source(tmp_path):
    pytest.importorskip("PyQt6.QtCore")
    from dopeiptv.core.stores import PassingSettings, PlaylistStore

    settings = PassingSettings()
    store = PlaylistStore(settings)
    pl = store.add({"kind": "m3u", "server": "https://example.invalid/list.m3u"})
    path = str(tmp_path / "My guide.xml")
    assert guide_files.choose(settings, pl, path)
    assert guide_files.chosen(settings, pl) == path
    assert guide_files.chosen(settings, dict(pl, name="new")) == path
    assert not guide_files.chosen(settings, dict(pl, id="other"))
    assert not guide_files.chosen(settings, dict(pl, server="https://example.invalid/List.m3u"))
    assert not guide_files.chosen(settings, dict(pl, server="https://other.invalid/new"))
    assert not guide_files.choose(settings, pl, "file:///private.xml")
    assert guide_files.chosen(settings, pl) == path
    snapshot = sync.collect(sync.Context(settings, playlists=store), ["settings", "sources"])
    doc = backup.collect({"main": settings}, "test")
    for data in (snapshot.values, doc, store.export_data()):
        assert "My guide" not in json.dumps(data)
    assert not sync.syncable(guide_files.KEY)
    # Even a modified restore cannot provide its own desktop file grant.
    doc["stores"]["main"][guide_files.KEY] = settings.value(guide_files.KEY)
    other = PassingSettings()
    backup.restore(backup.parse(doc), {"main": other})
    assert not guide_files.chosen(other, pl)
    assert guide_files.choose(settings, pl, "") and not guide_files.chosen(settings, pl)
    assert guide_files.choose(settings, pl, path)
    store.remove(pl["id"])
    assert not guide_files.chosen(settings, pl)


def test_mapped_drive_choice_does_not_touch_the_drive(monkeypatch):
    def touched(*_a, **_kw):
        pytest.fail("the GUI must not wait for a drive")

    with monkeypatch.context() as patch:
        patch.setattr(os, "stat", touched)
        patch.setattr(os, "lstat", touched)
        for path in (r"J:\TV\My programme.xml", "J:/TV/guide.XMLTV.gz"):
            assert guide_files.valid(path)
        for path in ("relative.xml", "J:relative.xml", "J:/TV/a.zip", "J:/alt:x.xml",
                     "file:///bad.xml", "http://example.invalid/guide.xml", r"\\host\a.xml"):
            assert not guide_files.valid(path)


@pytest.mark.parametrize("ext", [".xml", ".xmltv", ".xml.gz", ".xmltv.gz", ".gz"])
def test_file_wins_without_network_and_keeps_a_private_cache(tmp_path, monkeypatch, ext):
    monkeypatch.setattr(epg, "_epg_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(offline, "on", lambda: True)
    monkeypatch.setattr(epg.XmltvGuide, "_get", lambda *a, **kw: pytest.fail("unexpected URL"))
    provider = epg.epg_cache_path("one")
    served = epg.XmltvGuide(None, cache_path=provider)
    served._download = lambda: _xml("Provider")
    assert served.ensure_loaded()
    original = Path(provider).read_bytes()
    path = tmp_path / ("Local schedule" + ext)
    data = _xml("Local")
    path.write_bytes(gzip.compress(data) if ext.endswith(".gz") else data)
    guide = epg.XmltvGuide(SimpleNamespace(epg_url="https://example.invalid/guide"),
                           "https://example.invalid/custom", cache_path=provider,
                           local_file=str(path), extra=lambda cb: pytest.fail("offline"))
    assert guide.has_source() and guide.ensure_loaded() and _title(guide) == "Local"
    assert guide.cache_path != Path(provider)
    assert "Local schedule" not in guide.cache_path.name
    assert epg.prune_epg_caches(["one"], {"one": str(path)}) == 0
    assert guide.cache_path.exists()
    path.write_bytes(_xml("Replacement"))
    changed = guide.cache_path.stat().st_mtime + 10
    os.utime(path, (changed, changed))
    guide = epg.XmltvGuide(None, cache_path=provider, local_file=str(path))
    assert guide.ensure_loaded() and _title(guide) == "Replacement"
    path.write_bytes(b"<tv>unfinished")
    assert guide.ensure_loaded(force=True) and _title(guide) == "Replacement"
    assert Path(provider).read_bytes() == original
    assert _title(epg.XmltvGuide(None, cache_path=provider)) == "Provider"
    # Switching files cannot return the last file's listings.
    other = epg.XmltvGuide(None, cache_path=provider, local_file=str(tmp_path / "missing.xml"))
    assert not other.ensure_loaded()
    assert epg.prune_epg_caches(["one"], {}) >= 1
    assert not guide.cache_path.exists() and Path(provider).exists() and path.exists()


def test_untrusted_guide_urls_never_become_files(tmp_path, monkeypatch):
    path = tmp_path / "schedule.xml"
    path.write_bytes(_xml("private"))
    monkeypatch.setattr(guide_files, "read", lambda *a: pytest.fail("untrusted file read"))
    for url in (path.as_uri(), str(path)):
        for guide in (epg.XmltvGuide(None, url), epg.XmltvGuide(SimpleNamespace(epg_url=url))):
            with pytest.raises(ValueError) as err:
                guide._download_own()
            assert path.name not in str(err.value)
            assert not guide.ensure_loaded()


def test_missing_device_links_and_size_limits(tmp_path, monkeypatch):
    path = tmp_path / "Never logged.xml"
    with pytest.raises(ValueError) as err:
        guide_files.read(str(path), 100)
    assert path.name not in str(err.value)
    path.write_bytes(gzip.compress(_xml("too big")))
    with pytest.raises(ValueError):
        guide_files.read(str(path), path.stat().st_size - 1)
    monkeypatch.setattr(epg, "GUIDE_UNPACKED_MAX", 8)
    assert not epg.XmltvGuide(None, local_file=str(path)).ensure_loaded()
    if os.name == "posix":
        link = tmp_path / "replaced.xml"
        link.symlink_to(path)
        with pytest.raises(ValueError):
            guide_files.read(str(link), 1024)
        fifo = tmp_path / "pipe.xml"
        os.mkfifo(fifo)
        with pytest.raises(ValueError):
            guide_files.read(str(fifo), 1024)
