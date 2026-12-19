"""Clearing the desktop guide during a slow read, or beside a chosen file."""
from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from dopeiptv.core import guide_files
from dopeiptv.providers import epg

pytest.importorskip("PyQt6.QtWidgets")
from PyQt6.QtCore import QThreadPool  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from dopeiptv.core.stores import PassingSettings  # noqa: E402
from dopeiptv.ui.mw_guide import _GuideMixin  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _window(guide, playlists=()):
    refreshed = []
    return SimpleNamespace(
        xmltv=guide, settings=PassingSettings(), pool=QThreadPool(),
        playlist_store=SimpleNamespace(items=playlists) if playlists else None,
        _flash_status=lambda note: None, refreshed=refreshed,
        _refresh_epg_now=lambda: refreshed.append(threading.current_thread()))


@pytest.mark.parametrize("switch", [False, True])
def test_clear_waits_off_the_gui_thread_and_refreshes_only_the_same_source(
        app, tmp_path, monkeypatch, switch):
    guide = epg.XmltvGuide(None, cache_path=str(tmp_path / "cache.xml"),
                           local_file=str(tmp_path / "guide.xml"))
    win = _window(guide)
    reading, release, clearing = threading.Event(), threading.Event(), threading.Event()
    threads = []
    clear = guide.clear_cache

    def read(path, limit):
        reading.set()
        if not release.wait(5):
            raise TimeoutError("the GUI did not return")
        return b'<tv><channel id="one"><display-name>One</display-name></channel></tv>'

    def clear_cache(**kw):
        threads.append(threading.current_thread())
        clearing.set()
        return clear(**kw)

    monkeypatch.setattr(guide_files, "read", read)
    monkeypatch.setattr(guide, "clear_cache", clear_cache)
    loaded = []
    writer = threading.Thread(target=lambda: loaded.append(guide.ensure_loaded()), daemon=True)
    writer.start()
    try:
        assert reading.wait(3)
        _GuideMixin._clear_epg_cache(win)
        _GuideMixin._clear_epg_cache(win)
        assert clearing.wait(3) and threads[0] is not threading.current_thread()
        assert writer.is_alive() and not win.refreshed
        if switch:
            win.xmltv = epg.XmltvGuide(None)
    finally:
        release.set()
        writer.join(5)
        assert win.pool.waitForDone(5000)
        app.processEvents()
    assert loaded == [True] and len(threads) == 1
    assert not guide.is_loaded() and not guide.cache_path.exists()
    assert not guide._index_path().exists()
    assert win.refreshed == ([] if switch else [threading.current_thread()])


@pytest.mark.parametrize("name", ["epg_orphan.xml", "localguide_" + "a" * 64 + ".xml",
                                  "lists_orphan.d/guide.xml"])
def test_selected_file_survives_startup_and_manual_pruning(app, tmp_path, monkeypatch, name):
    monkeypatch.setattr(epg, "_epg_cache_dir", lambda: tmp_path)
    chosen = tmp_path / name
    chosen.parent.mkdir(exist_ok=True)
    chosen.write_bytes(b"<tv></tv>")
    keep = {"one": str(chosen)}
    assert epg.prune_epg_caches(["one"], keep) == 0
    assert chosen.exists()
    guide = epg.XmltvGuide(None, cache_path=epg.epg_cache_path("one"), local_file=str(chosen))
    guide.cache_path.write_bytes(b"cache")
    orphan = tmp_path / "epg_other.xml"
    orphan.write_bytes(b"orphan")
    pl = {"id": "one", "server": "https://example.invalid"}
    win = _window(guide, [pl])
    assert guide_files.choose(win.settings, pl, str(chosen))
    _GuideMixin._clear_epg_cache(win)
    assert win.pool.waitForDone(5000)
    app.processEvents()
    assert chosen.read_bytes() == b"<tv></tv>"
    assert not orphan.exists() and not guide.cache_path.exists()
    assert win.refreshed == [threading.current_thread()]


def test_another_sources_selected_file_cannot_be_cleared_or_overwritten(app, tmp_path, monkeypatch):
    monkeypatch.setattr(epg, "_epg_cache_dir", lambda: tmp_path)
    guide = epg.XmltvGuide(None, cache_path=epg.epg_cache_path("active"))
    guide.cache_path.write_bytes(b"<tv></tv>")
    other = {"id": "other", "server": "https://other.invalid"}
    win = _window(guide, [{"id": "active"}, other])
    assert guide_files.choose(win.settings, other, str(guide.cache_path))
    _GuideMixin._clear_epg_cache(win)
    assert win.pool.waitForDone(5000)
    app.processEvents()
    assert guide.cache_path.read_bytes() == b"<tv></tv>"
    assert not win.refreshed
