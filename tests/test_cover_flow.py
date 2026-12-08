"""End-to-end cover-loading flow tests.

Covers the whole 'movie row in the list gets a poster on it' pipeline
against mocked TmdbClient + network so regressions in the resolver /
delegate feedback loop stop shipping. Named scenarios match how the
user experiences failure modes:

  - 'has TMDB match' -> TMDB poster URL is used
  - 'no TMDB match'  -> provider stream_icon is used
  - 'TMDB errors'    -> same as 'no match' (row can't stay on placeholder)
  - 'pending'        -> row shows nothing (no premature fallback)
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest


class _Body:
    """What the loader reads of an answer: its headers, then its body a
    chunk at a time - never .content, an answer may not end."""
    headers: dict = {}
    content = b""

    def iter_content(self, _n):
        if self.content:
            yield self.content

    def close(self):
        pass


def _pool():
    """A real QThreadPool - single-worker so tests are deterministic."""
    from PyQt6.QtCore import QThreadPool
    p = QThreadPool()
    p.setMaxThreadCount(1)
    return p


def _valid_png_bytes() -> bytes:
    """A minimal but genuinely-decodeable 4x4 red PNG built through Qt
    itself so QImage.loadFromData accepts it in the tests."""
    from PyQt6.QtCore import QBuffer, QIODevice
    from PyQt6.QtGui import QImage
    img = QImage(4, 4, QImage.Format.Format_RGB32)
    img.fill(0xff0000)
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


def _drain_pool(pool, app, timeout_ms: int = 2000) -> None:
    """Run the Qt event loop until every pool worker has finished and
    every queued signal callback has been delivered on the main thread."""
    import time as _time
    deadline = _time.monotonic() + timeout_ms / 1000
    while _time.monotonic() < deadline:
        pool.waitForDone(50)
        app.processEvents()
        if pool.activeThreadCount() == 0:
            # Give queued signals one last chance to land on the main
            # thread even though the worker is done.
            for _ in range(5):
                app.processEvents()
            return
    raise RuntimeError("pool did not drain in time")


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    return app


@pytest.fixture
def settings(tmp_path):
    from PyQt6.QtCore import QSettings
    return QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)


# -- PosterResolver: happy / no-match / error paths --------------------------


def test_get_full_returns_none_while_pending(qapp, settings):
    """A first call for an unresolved title kicks the fetch and returns
    None; the callback runs once the fetch delivers."""
    from dopeiptv.providers.metadata import PosterResolver
    client = MagicMock()
    client.fetch_details.return_value = {
        "tmdb_id": 1, "poster_url": "https://tmdb/poster.jpg"}
    r = PosterResolver(_pool(), settings, client)

    got = []
    result = r.get_full("The Matrix", "vod", lambda d: got.append(d))
    assert result is None, "first call returns None while resolving"
    _drain_pool(r.pool, qapp)
    assert len(got) == 1
    assert got[0]["poster_url"] == "https://tmdb/poster.jpg"
    assert r.is_resolved("The Matrix", "vod") is True


def test_get_full_returns_cached_dict_second_call(qapp, settings):
    from dopeiptv.providers.metadata import PosterResolver
    client = MagicMock()
    client.fetch_details.return_value = {"tmdb_id": 42}
    r = PosterResolver(_pool(), settings, client)

    r.get_full("Foo", "vod", lambda d: None)
    _drain_pool(r.pool, qapp)
    result = r.get_full("Foo", "vod", lambda d: None)
    assert result == {"tmdb_id": 42}
    # We didn't re-fetch.
    assert client.fetch_details.call_count == 1


def test_get_full_no_match_still_resolves(qapp, settings):
    """A title with no TMDB match caches an empty dict and calls
    the pending callbacks with it. Without this, delegate stays on
    the placeholder forever."""
    from dopeiptv.providers.metadata import PosterResolver
    client = MagicMock()
    client.fetch_details.return_value = None  # no match
    r = PosterResolver(_pool(), settings, client)

    got = []
    r.get_full("Sport Rerun 2019", "vod", lambda d: got.append(d))
    _drain_pool(r.pool, qapp)
    assert len(got) == 1
    assert got[0] == {}
    assert r.is_resolved("Sport Rerun 2019", "vod") is True


def test_get_full_client_error_fires_callback(qapp, settings):
    """The regression that shipped in bcc7a05: a TMDB request that
    raised was clearing self._waiting without notifying anyone, so
    the delegate never learned to fall back to the provider cover.
    Fixed in 5bafc16 - stays fixed here."""
    from dopeiptv.providers.metadata import PosterResolver
    client = MagicMock()
    client.fetch_details.side_effect = RuntimeError("upstream 503")
    r = PosterResolver(_pool(), settings, client)

    got = []
    r.get_full("Failing Title", "vod", lambda d: got.append(d))
    _drain_pool(r.pool, qapp)
    assert len(got) == 1, "fail() must call waiting callbacks"
    assert got[0] == {}
    assert r.is_resolved("Failing Title", "vod") is True


def test_multiple_callers_all_notified(qapp, settings):
    """Two independent callers subscribe to the same title while the
    fetch is in flight; both fire once the fetch resolves."""
    from dopeiptv.providers.metadata import PosterResolver
    client = MagicMock()
    client.fetch_details.return_value = {"tmdb_id": 7}
    r = PosterResolver(_pool(), settings, client)

    got_a, got_b = [], []
    r.get_full("Dune", "vod", lambda d: got_a.append(d))
    r.get_full("Dune", "vod", lambda d: got_b.append(d))
    _drain_pool(r.pool, qapp)
    assert len(got_a) == 1 and len(got_b) == 1
    # Only one network call was made.
    assert client.fetch_details.call_count == 1


def test_get_returns_url_and_callback_wrapper(qapp, settings):
    """PosterResolver.get() is the delegate's entry point - it wraps
    the full-details callback so the delegate only sees the URL."""
    from dopeiptv.providers.metadata import PosterResolver
    client = MagicMock()
    client.fetch_details.return_value = {
        "tmdb_id": 1, "poster_url": "https://tmdb/x.jpg"}
    r = PosterResolver(_pool(), settings, client)

    got = []
    result = r.get("X", "vod", lambda url: got.append(url))
    assert result is None
    _drain_pool(r.pool, qapp)
    assert got == ["https://tmdb/x.jpg"]

    # Now cached - synchronous return.
    got.clear()
    result = r.get("X", "vod", lambda url: got.append(url))
    assert result == "https://tmdb/x.jpg"
    assert got == []  # cache hit doesn't invoke callback


def test_tmdb_id_for_and_is_resolved_reflect_cache(qapp, settings):
    from dopeiptv.providers.metadata import PosterResolver
    client = MagicMock()
    client.fetch_details.return_value = {
        "tmdb_id": 999, "poster_url": "https://x/y.jpg"}
    r = PosterResolver(_pool(), settings, client)

    assert r.is_resolved("Foo", "vod") is False
    assert r.tmdb_id_for("Foo", "vod") is None
    r.get_full("Foo", "vod", lambda d: None)
    _drain_pool(r.pool, qapp)
    assert r.is_resolved("Foo", "vod") is True
    assert r.tmdb_id_for("Foo", "vod") == 999


def test_is_resolved_true_after_error(qapp, settings):
    from dopeiptv.providers.metadata import PosterResolver
    client = MagicMock()
    client.fetch_details.side_effect = RuntimeError("nope")
    r = PosterResolver(_pool(), settings, client)

    assert r.is_resolved("Bad", "vod") is False
    r.get_full("Bad", "vod", lambda d: None)
    _drain_pool(r.pool, qapp)
    assert r.is_resolved("Bad", "vod") is True, (
        "errored fetches must mark the entry resolved-with-no-match "
        "so the delegate can fall back to stream_icon")


def test_an_error_is_not_saved_as_no_match(qapp, settings):
    """A timeout or 5xx was cached as {} - and _cache is persisted, so the
    next save wrote it to disk and that title never got a poster again,
    not even after a restart."""
    from dopeiptv.providers.metadata import PosterResolver
    client = MagicMock()
    client.fetch_details.side_effect = RuntimeError("timeout")
    r = PosterResolver(_pool(), settings, client)
    r.get_full("Flaky", "vod", lambda d: None)
    _drain_pool(r.pool, qapp)
    assert r.get_full("Flaky", "vod", lambda d: None) == {}
    assert client.fetch_details.call_count == 1       # no retry storm
    client.fetch_details.side_effect = None
    client.fetch_details.return_value = {"tmdb_id": 5, "poster_url": "p"}
    r.get_full("Other", "vod", lambda d: None)        # triggers a save
    _drain_pool(r.pool, qapp)
    r.flush()

    r2 = PosterResolver(_pool(), settings, client)
    assert r2.is_resolved("Flaky", "vod") is False
    got = []
    r2.get_full("Flaky", "vod", lambda d: got.append(d))
    _drain_pool(r2.pool, qapp)
    assert got == [{"tmdb_id": 5, "poster_url": "p"}]


def test_person_lookups_answer_waiting_panels_on_error(qapp, settings):
    from dopeiptv.providers.metadata import PosterResolver
    client = MagicMock()
    client.person_credits.side_effect = RuntimeError("offline")
    client.search_person.side_effect = RuntimeError("offline")
    r = PosterResolver(_pool(), settings, client)
    credits, pid = [], []
    assert r.get_person_credits(7, credits.append) is None
    assert r.resolve_person_id("Some One", pid.append) is None
    _drain_pool(r.pool, qapp)
    assert credits == [[]] and pid == [None]
    client.person_credits.side_effect = None
    client.person_credits.return_value = ["Film"]
    again = []
    assert r.get_person_credits(7, again.append) is None   # not cached
    _drain_pool(r.pool, qapp)
    assert again == [["Film"]]


# -- LogoLoader: disk cache, dead-URL blacklist ------------------------------


def test_logo_loader_disk_cache_roundtrip(qapp, tmp_path, monkeypatch):
    """A URL fetched once is written to disk, evicted from RAM, then
    served straight from disk on the next request - no second network
    call."""
    from dopeiptv.core.workers import LogoLoader

    red_png = _valid_png_bytes()

    calls = {"n": 0}

    class FakeResp(_Body):
        status_code = 200
        content = red_png
        def raise_for_status(self): pass

    def fake_get(url, headers=None, timeout=None, stream=False):
        calls["n"] += 1
        return FakeResp()

    monkeypatch.setattr("dopeiptv.core.workers.requests.get", fake_get)

    pool = _pool()
    loader = LogoLoader(pool, max_size=16, cache_dir=tmp_path)
    got = []
    loader.get("https://cdn/x.jpg", lambda pm: got.append(pm))
    _drain_pool(pool, qapp)
    assert len(got) == 1 and not got[0].isNull()
    assert calls["n"] == 1

    # Drop RAM cache to force disk hit.
    loader.cache.clear()
    got.clear()
    loader.get("https://cdn/x.jpg", lambda pm: got.append(pm))
    _drain_pool(pool, qapp)
    assert len(got) == 1 and not got[0].isNull()
    assert calls["n"] == 1, "second load served from disk, no network"


def test_logo_loader_corrupt_disk_file_recovers(qapp, tmp_path, monkeypatch):
    """A truncated cache file (previous crash mid-write) gets
    unlinked and refetched from the network instead of poisoning
    the loader with a broken pixmap forever."""
    from dopeiptv.core.workers import LogoLoader
    import hashlib

    red_png = _valid_png_bytes()

    class FakeResp(_Body):
        status_code = 200
        content = red_png
        def raise_for_status(self): pass

    monkeypatch.setattr(
        "dopeiptv.core.workers.requests.get", lambda u, headers=None, timeout=None, stream=False: FakeResp())

    pool = _pool()
    loader = LogoLoader(pool, max_size=16, cache_dir=tmp_path)
    # Pre-plant a corrupt file at the disk-cache location.
    url = "https://cdn/bad.jpg"
    h = hashlib.sha1(url.encode()).hexdigest()
    dp = tmp_path / h[:2] / h[2:]
    dp.parent.mkdir(parents=True, exist_ok=True)
    dp.write_bytes(b"not-a-png")

    got = []
    loader.get(url, lambda pm: got.append(pm))
    _drain_pool(pool, qapp)
    assert len(got) == 1 and not got[0].isNull()
    # Corrupt file was replaced with the freshly-fetched bytes.
    assert dp.exists()
    assert dp.read_bytes() == red_png


def test_logo_loader_a_non_image_200_is_not_fetched_on_every_paint(
        qapp, tmp_path, monkeypatch):
    """A panel answering 200 with an HTML page: the bytes went to disk,
    failed to decode, nobody was told, and the next paint deleted the file
    and fetched it again - forever."""
    from dopeiptv.core.workers import LogoLoader

    calls = {"n": 0}

    class Html(_Body):
        status_code = 200
        content = b"<html>login</html>"
        def raise_for_status(self): pass

    def fake_get(url, headers=None, timeout=None, stream=False):
        calls["n"] += 1
        return Html()

    monkeypatch.setattr("dopeiptv.core.workers.requests.get", fake_get)
    pool = _pool()
    loader = LogoLoader(pool, max_size=16, cache_dir=tmp_path)
    url = "https://cdn/html.jpg"
    got = []
    loader.get(url, got.append)
    _drain_pool(pool, qapp)
    assert len(got) == 1 and got[0].isNull()          # the waiter is told
    assert loader.is_dead(url)
    assert not any(p.is_file() for p in tmp_path.rglob("*"))
    assert calls["n"] == 1


def _picture_bytes(w: int, h: int, fmt: str, alpha: bool = False) -> bytes:
    """A picture with detail in it (gradients, shapes), encoded as *fmt*."""
    from PyQt6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt
    from PyQt6.QtGui import QColor, QImage, QLinearGradient, QPainter
    img = QImage(w, h, QImage.Format.Format_ARGB32 if alpha else QImage.Format.Format_RGB32)
    img.fill(QColor(0, 0, 0, 0) if alpha else QColor("#203040"))
    p = QPainter(img)
    if not alpha:
        g = QLinearGradient(QPointF(0, 0), QPointF(w, h))
        g.setColorAt(0, QColor("#123456"))
        g.setColorAt(1, QColor("#e0a040"))
        p.fillRect(img.rect(), g)
    p.setPen(Qt.PenStyle.NoPen)
    for i in range(40):
        p.setBrush(QColor((i * 53) % 256, (i * 97) % 256, (i * 31) % 256, 190))
        p.drawEllipse(QRectF((i * 37) % w, (i * 23) % h, w / 5, h / 4))
    p.end()
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, fmt)
    return bytes(buf.data())


def test_logo_loader_decodes_once_off_the_gui_thread_at_its_size(qapp, tmp_path, monkeypatch):
    """Each picture is decoded once, on the loader's pool - from the network,
    from the disk cache and from a local file - and handed to the GUI thread
    decoded and scaled already: the GUI thread only makes the pixmap. It
    decoded every picture a second time (and scaled it) there, about 5 ms
    for an episode's still, while the worker's own decode held the GIL."""
    import threading
    from PyQt6.QtGui import QImage
    from dopeiptv.core import workers
    from dopeiptv.core.workers import LogoLoader

    jpeg = _picture_bytes(640, 360, "JPEG")
    decodes: list[bool] = []
    real_decode = workers.decode_image

    def decode(data, fit=0, **kw):
        decodes.append(threading.current_thread() is threading.main_thread())
        return real_decode(data, fit, **kw)

    handed: list = []
    real_start = workers._start

    def start(pool, w, on_done, on_fail=None, priority=0):
        def done(result, _cb=on_done):
            handed.append(result)
            _cb(result)
        return real_start(pool, w, done, on_fail, priority)

    class FakeResp(_Body):
        status_code = 200
        content = jpeg
        def raise_for_status(self): pass

    monkeypatch.setattr(workers, "decode_image", decode)
    monkeypatch.setattr(workers, "_start", start)
    monkeypatch.setattr("dopeiptv.core.workers.requests.get",
                        lambda u, headers=None, timeout=None, stream=False: FakeResp())
    pool = _pool()
    loader = LogoLoader(pool, max_size=64, cache_dir=tmp_path / "cache", disk_budget=0)
    got = []
    loader.get("https://cdn/still.jpg", got.append)          # the network
    _drain_pool(pool, qapp)
    loader.cache.clear()
    loader.get("https://cdn/still.jpg", got.append)          # the disk cache
    _drain_pool(pool, qapp)
    # A frame the app made, where it keeps them: the loader reads a file
    # as a picture only from where its own are (core/picture_files.py).
    local = tmp_path / "cache" / "thumb.jpg"
    local.write_bytes(jpeg)
    loader.get(str(local), got.append)                       # a local file
    _drain_pool(pool, qapp)
    assert len(decodes) == 3, f"{len(decodes)} decodes for 3 pictures"
    assert not any(decodes), "a picture was decoded on the GUI thread"
    assert len(handed) == 3
    for _url, img in handed:
        assert isinstance(img, QImage) and (img.width(), img.height()) == (64, 36)
        assert img.format() in (QImage.Format.Format_RGB32,
                                QImage.Format.Format_ARGB32_Premultiplied)
    assert len(got) == 3 and all((pm.width(), pm.height()) == (64, 36) for pm in got)
    # Through the reader, which lets go of the GIL while it decodes - never
    # loadFromData, which PyQt runs holding it.
    src = Path(workers.__file__).read_text(encoding="utf-8")
    assert "loadFromData(" not in src


def test_decoded_pictures_have_the_pixels_the_gui_thread_made(qapp):
    """decode_image on a worker gives the very pixels QPixmap.loadFromData
    and scaled() gave on the GUI thread - JPEG and PNG, larger and smaller
    than the cache's size, with and without alpha, palette PNGs: the lists,
    Home, posters and the series page look exactly as they did. One smaller
    than the cache's size as it is: never made larger here (#75)."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QImage, QPixmap
    from dopeiptv.core.workers import decode_image, is_picture

    def before(data, fit):
        pm = QPixmap()
        assert pm.loadFromData(data)
        if pm.width() <= fit and pm.height() <= fit:
            return pm.toImage()
        return pm.scaled(fit, fit, Qt.AspectRatioMode.KeepAspectRatio,
                         Qt.TransformationMode.SmoothTransformation).toImage()

    from PyQt6.QtCore import QBuffer, QIODevice
    palette = QImage()
    assert palette.loadFromData(_picture_bytes(300, 200, "PNG"))
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    palette.convertToFormat(QImage.Format.Format_Indexed8).save(buf, "PNG")
    cases = [(_picture_bytes(1280, 720, "JPEG"), 320), (_picture_bytes(500, 281, "JPEG"), 320),
             (_picture_bytes(300, 450, "JPEG"), 320), (_picture_bytes(512, 512, "PNG", True), 320),
             (_picture_bytes(100, 60, "PNG", True), 320), (_picture_bytes(400, 400, "PNG"), 96),
             (bytes(buf.data()), 320), (_picture_bytes(320, 180, "JPEG"), 320)]
    for data, fit in cases:
        img = decode_image(data, fit)
        assert img is not None
        assert QPixmap.fromImage(img).toImage() == before(data, fit), (len(data), fit)
    assert decode_image(b"<html>login</html>", 64) is None
    assert decode_image(b"", 64) is None
    assert not is_picture(b"not-a-png") and is_picture(cases[0][0])


def test_logo_loader_trimming_keeps_a_shared_dead_map(qapp):
    from dopeiptv.core.workers import LogoLoader

    a = LogoLoader(_pool(), max_size=16)
    b = LogoLoader(_pool(), max_size=16)
    b.dead = a.dead                                   # as the window does
    a.DEAD_CAP = 3
    for i in range(6):
        a._mark_dead(f"https://x/{i}", 100 + i)
    assert b.dead is a.dead
    assert len(a.dead) == 3
    assert set(a.dead) == {"https://x/3", "https://x/4", "https://x/5"}


def test_logo_loader_marks_404_dead_long_ttl(qapp, tmp_path, monkeypatch):
    from dopeiptv.core.workers import LogoLoader

    class Resp404(_Body):
        status_code = 404
        content = b""
        def raise_for_status(self):
            raise RuntimeError("404")

    monkeypatch.setattr(
        "dopeiptv.core.workers.requests.get", lambda u, headers=None, timeout=None, stream=False: Resp404())

    pool = _pool()
    loader = LogoLoader(pool, max_size=16, cache_dir=tmp_path)
    loader.get("https://cdn/dead.jpg", lambda pm: None)
    _drain_pool(pool, qapp)
    assert loader.is_dead("https://cdn/dead.jpg") is True


def test_logo_loader_transient_error_short_ttl(qapp, tmp_path, monkeypatch):
    from dopeiptv.core.workers import LogoLoader

    monkeypatch.setattr(
        "dopeiptv.core.workers.requests.get",
        lambda u, headers=None, timeout=None, stream=False: (_ for _ in ()).throw(RuntimeError("timeout")))

    pool = _pool()
    loader = LogoLoader(pool, max_size=16, cache_dir=tmp_path)
    loader.get("https://cdn/flaky.jpg", lambda pm: None)
    _drain_pool(pool, qapp)
    # Was marked dead but with short TTL - the value in the map is
    # short compared to the permanent one.
    import time
    exp = loader.dead["https://cdn/flaky.jpg"]
    assert exp - time.monotonic() <= loader.dead_ttl_transient + 1
    assert exp - time.monotonic() < loader.dead_ttl_permanent


# -- Simulated delegate decision matrix --------------------------------------


class FakeDelegate:
    """The real ChannelDelegate.paint just calls window.cover_url and
    window.cover_should_fetch, so the fake is a thin passthrough - the
    interesting logic is tested on FakeWindow (which mirrors the real
    MainWindow methods) below."""

    def __init__(self, window):
        self.window = window

    def pick_url(self, it, kind):
        return self.window.cover_url(it, kind)

    def should_fetch(self, it, kind):
        return self.window.cover_should_fetch(
            self.window.cover_url(it, kind), it, kind)


class FakeWindow:
    """Mirrors MainWindow.cover_url / cover_should_fetch / poster_for /
    tmdb_resolved so the cover-selection logic is exercised without a
    full window. Kept byte-for-byte behaviourally aligned with the
    real methods."""

    def __init__(self, tmdb, logos):
        self.tmdb = tmdb
        self.logos = logos

    def poster_for(self, it, kind):
        if not self.tmdb or kind not in ("vod", "series"):
            return None
        title = it.get("name") or it.get("title") or ""
        if not title:
            return None
        return self.tmdb.get(title, kind, lambda url: None)

    def tmdb_resolved(self, it, kind):
        if not self.tmdb or kind not in ("vod", "series"):
            return True
        title = it.get("name") or it.get("title") or ""
        if not title:
            return True
        return self.tmdb.is_resolved(title, kind)

    def cover_url(self, it, kind):
        # Call the exact same pure function MainWindow.cover_url uses,
        # so this fake can't drift from production behaviour.
        from dopeiptv.core.workers import choose_cover_url
        raw = it.get("stream_icon") or it.get("cover") or None
        return choose_cover_url(
            self.poster_for(it, kind), raw, kind, self.logos.is_dead)

    def cover_should_fetch(self, url, it, kind):
        from dopeiptv.core.workers import is_tmdb_image_url
        if (not url or url in self.logos.waiting
                or self.logos.is_dead(url)):
            return False
        if is_tmdb_image_url(url):
            return True
        return self.tmdb_resolved(it, kind)


class _StubLogos:
    """LogoLoader stand-in exposing only what the delegate touches."""
    def __init__(self):
        self.dead = {}
        self.waiting = {}
    def is_dead(self, url):
        return url in self.dead


def test_delegate_prefers_tmdb_when_resolved(qapp, settings):
    """A resolved TMDB match wins over the provider icon - it's the
    same artwork the detail panel shows so the columns agree, and
    on providers whose image hosts are down it's the only URL that
    actually loads."""
    from dopeiptv.providers.metadata import PosterResolver
    client = MagicMock()
    client.fetch_details.return_value = {
        "tmdb_id": 1, "poster_url": "https://tmdb/great.jpg"}
    tmdb = PosterResolver(_pool(), settings, client)
    tmdb.get_full("Great Movie", "vod", lambda d: None)
    _drain_pool(tmdb.pool, qapp)

    win = FakeWindow(tmdb, _StubLogos())
    d = FakeDelegate(win)
    it = {"name": "Great Movie", "stream_icon": "https://provider/x.jpg"}
    assert d.pick_url(it, "vod") == "https://tmdb/great.jpg"


def test_delegate_uses_tmdb_when_provider_icon_missing(qapp, settings):
    from dopeiptv.providers.metadata import PosterResolver
    client = MagicMock()
    client.fetch_details.return_value = {
        "tmdb_id": 1, "poster_url": "https://tmdb/great.jpg"}
    tmdb = PosterResolver(_pool(), settings, client)
    tmdb.get_full("Great Movie", "vod", lambda d: None)
    _drain_pool(tmdb.pool, qapp)

    win = FakeWindow(tmdb, _StubLogos())
    d = FakeDelegate(win)
    it = {"name": "Great Movie"}  # provider gave no stream_icon
    assert d.pick_url(it, "vod") == "https://tmdb/great.jpg"


def test_delegate_uses_tmdb_when_provider_icon_dead(qapp, settings):
    """Provider icon 404s -> the TMDB poster steps in."""
    from dopeiptv.providers.metadata import PosterResolver
    client = MagicMock()
    client.fetch_details.return_value = {
        "tmdb_id": 1, "poster_url": "https://tmdb/great.jpg"}
    tmdb = PosterResolver(_pool(), settings, client)
    tmdb.get_full("Great Movie", "vod", lambda d: None)
    _drain_pool(tmdb.pool, qapp)

    import time
    logos = _StubLogos()
    logos.dead["https://provider/broken.jpg"] = time.monotonic() + 3600
    win = FakeWindow(tmdb, logos)
    d = FakeDelegate(win)
    it = {"name": "Great Movie",
          "stream_icon": "https://provider/broken.jpg"}
    assert d.pick_url(it, "vod") == "https://tmdb/great.jpg"


def test_delegate_falls_back_when_tmdb_has_no_match(qapp, settings):
    from dopeiptv.providers.metadata import PosterResolver
    client = MagicMock()
    client.fetch_details.return_value = None
    tmdb = PosterResolver(_pool(), settings, client)
    tmdb.get_full("Sport Rerun", "vod", lambda d: None)
    _drain_pool(tmdb.pool, qapp)

    win = FakeWindow(tmdb, _StubLogos())
    d = FakeDelegate(win)
    it = {"name": "Sport Rerun", "stream_icon": "https://provider/x.jpg"}
    assert d.pick_url(it, "vod") == "https://provider/x.jpg"


def test_delegate_falls_back_when_tmdb_errored(qapp, settings):
    from dopeiptv.providers.metadata import PosterResolver
    client = MagicMock()
    client.fetch_details.side_effect = RuntimeError("upstream 500")
    tmdb = PosterResolver(_pool(), settings, client)
    tmdb.get_full("Errored Movie", "vod", lambda d: None)
    _drain_pool(tmdb.pool, qapp)

    win = FakeWindow(tmdb, _StubLogos())
    d = FakeDelegate(win)
    it = {"name": "Errored Movie",
          "stream_icon": "https://provider/y.jpg"}
    # This is the scenario the user hit: TMDB fetch raised, delegate
    # was left with no URL and the placeholder stuck. Fixed now.
    assert d.pick_url(it, "vod") == "https://provider/y.jpg"


def test_delegate_uses_provider_url_while_tmdb_pending(qapp, settings):
    """While TMDB is still fetching we prefer the provider stream_icon
    over an empty placeholder. Yes, a fast TMDB response may swap
    the poster once - that's a brief cosmetic flicker; the previous
    'wait for TMDB' behaviour left users with no covers at all for
    every row TMDB couldn't answer for, which was much worse."""
    from dopeiptv.providers.metadata import PosterResolver
    client = MagicMock()
    # Leave fetch unresolved by not draining the pool.
    client.fetch_details.return_value = {"tmdb_id": 1, "poster_url": "u"}
    tmdb = PosterResolver(_pool(), settings, client)

    win = FakeWindow(tmdb, _StubLogos())
    d = FakeDelegate(win)
    it = {"name": "Pending Movie", "stream_icon": "https://provider/x.jpg"}
    url = d.pick_url(it, "vod")
    assert url == "https://provider/x.jpg"


def test_delegate_defers_provider_fetch_while_tmdb_pending(qapp, settings):
    """While TMDB is mid-lookup the provider URL may PAINT (if it's
    already cached) but must not be FETCHED - queueing it just burns
    a request on art that gets replaced seconds later, and on flaky
    panel hosts the burst gets us rate-limited."""
    from dopeiptv.providers.metadata import PosterResolver
    client = MagicMock()
    client.fetch_details.return_value = {
        "tmdb_id": 1, "poster_url": "https://tmdb/x.jpg"}
    tmdb = PosterResolver(_pool(), settings, client)

    win = FakeWindow(tmdb, _StubLogos())
    d = FakeDelegate(win)
    it = {"name": "Pending Movie", "stream_icon": "https://provider/x.jpg"}
    # Kicked but not drained: the lookup is in flight.
    assert d.pick_url(it, "vod") == "https://provider/x.jpg"
    assert d.should_fetch(it, "vod") is False

    _drain_pool(tmdb.pool, qapp)
    # Resolved with a match: now it's the TMDB URL and it fetches.
    assert d.pick_url(it, "vod") == "https://tmdb/x.jpg"
    assert d.should_fetch(it, "vod") is True


def test_delegate_fetches_provider_after_nomatch(qapp, settings):
    from dopeiptv.providers.metadata import PosterResolver
    client = MagicMock()
    client.fetch_details.return_value = None  # no TMDB match
    tmdb = PosterResolver(_pool(), settings, client)
    win = FakeWindow(tmdb, _StubLogos())
    d = FakeDelegate(win)
    it = {"name": "Sport Rerun", "stream_icon": "https://provider/x.jpg"}
    d.pick_url(it, "vod")  # kicks the lookup
    _drain_pool(tmdb.pool, qapp)
    assert d.pick_url(it, "vod") == "https://provider/x.jpg"
    assert d.should_fetch(it, "vod") is True


def test_delegate_uses_provider_url_when_tmdb_disabled(qapp, settings):
    """User selected 'IPTV provider' metadata mode: self.tmdb is None
    and every VOD/series row should paint the provider stream_icon.
    This is what the user hit when covers stopped loading after
    switching away from TMDB."""
    win = FakeWindow(tmdb=None, logos=_StubLogos())
    d = FakeDelegate(win)
    it = {"name": "Any Movie", "stream_icon": "https://provider/x.jpg"}
    assert d.pick_url(it, "vod") == "https://provider/x.jpg"


def test_delegate_uses_provider_url_for_live_kind(qapp, settings):
    """Live channels don't go through TMDB at all - the provider
    stream_icon is the canonical logo. tmdb_resolved returns True
    for kinds other than vod/series so the fallback fires
    immediately."""
    from dopeiptv.providers.metadata import PosterResolver
    client = MagicMock()
    tmdb = PosterResolver(_pool(), settings, client)
    win = FakeWindow(tmdb, _StubLogos())
    d = FakeDelegate(win)
    it = {"name": "SVT1", "stream_icon": "https://provider/svt1.png"}
    assert d.pick_url(it, "live") == "https://provider/svt1.png"


def test_logo_loader_host_circuit_breaker(qapp, tmp_path, monkeypatch):
    """Three straight connection failures on one host put the whole
    host on cooldown, so the hundreds of remaining URLs on a dead
    provider panel short-circuit instantly instead of each burning a
    worker for a connect timeout."""
    from dopeiptv.core.workers import LogoLoader

    monkeypatch.setattr(
        "dopeiptv.core.workers.requests.get",
        lambda u, headers=None, timeout=None, stream=False: (_ for _ in ()).throw(
            RuntimeError("Connection reset by peer")))

    pool = _pool()
    loader = LogoLoader(pool, max_size=16, cache_dir=tmp_path)
    for i in range(3):
        loader.get(f"http://deadpanel:2095/images/{i}.jpg", lambda pm: None)
        _drain_pool(pool, qapp)

    # A NEVER-fetched URL on the same host is now considered dead...
    assert loader.is_dead("http://deadpanel:2095/images/other.jpg")
    # ...but other hosts are unaffected.
    assert not loader.is_dead("https://image.tmdb.org/t/p/w500/x.jpg")


def test_logo_loader_host_breaker_resets_on_success(
        qapp, tmp_path, monkeypatch):
    from dopeiptv.core.workers import LogoLoader

    png = _valid_png_bytes()
    fail = {"on": True}

    class OkResp(_Body):
        status_code = 200
        content = png
        def raise_for_status(self): pass

    def fake_get(u, headers=None, timeout=None, stream=False):
        if fail["on"]:
            raise RuntimeError("reset")
        return OkResp()

    monkeypatch.setattr("dopeiptv.core.workers.requests.get", fake_get)
    pool = _pool()
    loader = LogoLoader(pool, max_size=16, cache_dir=tmp_path)
    loader.host_cooldown = 0.0  # let the breaker expire immediately
    for i in range(3):
        loader.get(f"http://flaky:2095/{i}.jpg", lambda pm: None)
        _drain_pool(pool, qapp)
    # Breaker tripped but with zero cooldown it expires on next check.
    fail["on"] = False
    got = []
    loader.get("http://flaky:2095/new.jpg", lambda pm: got.append(pm))
    _drain_pool(pool, qapp)
    assert len(got) == 1 and not got[0].isNull()
    assert not loader.is_dead("http://flaky:2095/9.jpg")


def test_host_breaker_ignores_http_errors(qapp, tmp_path, monkeypatch):
    """404s must NOT trip the host breaker - a server answering 404
    is alive, only those specific files are missing. Tripping the
    breaker on them blocks the covers on that host that DO exist
    (the ptv.is regression from the user's second debug log)."""
    from dopeiptv.core.workers import LogoLoader
    import requests as _requests

    class Resp404(_Body):
        status_code = 404
        content = b""
        def raise_for_status(self):
            raise _requests.exceptions.HTTPError(
                "404 Client Error: Not Found for url: x")

    monkeypatch.setattr(
        "dopeiptv.core.workers.requests.get",
        lambda u, headers=None, timeout=None, stream=False: Resp404())

    pool = _pool()
    loader = LogoLoader(pool, max_size=16, cache_dir=tmp_path)
    for i in range(5):
        loader.get(f"http://alivepanel:2095/missing{i}.jpg",
                   lambda pm: None)
        _drain_pool(pool, qapp)

    # The individual URLs are dead (they really are 404)...
    assert loader.is_dead("http://alivepanel:2095/missing0.jpg")
    # ...but the host stays open for the covers that exist.
    assert "alivepanel:2095" not in loader.dead_hosts
    assert not loader.is_dead("http://alivepanel:2095/exists.jpg")


def test_http_response_resets_host_strikes(qapp, tmp_path, monkeypatch):
    """Two connection failures followed by an HTTP response (even an
    error one) must reset the strike counter - the host answered."""
    from dopeiptv.core.workers import LogoLoader
    import requests as _requests

    mode = {"fail": True}

    class Resp404(_Body):
        status_code = 404
        content = b""
        def raise_for_status(self):
            raise _requests.exceptions.HTTPError(
                "404 Client Error: Not Found for url: x")

    def fake_get(u, headers=None, timeout=None, stream=False):
        if mode["fail"]:
            raise RuntimeError("Connection reset by peer")
        return Resp404()

    monkeypatch.setattr("dopeiptv.core.workers.requests.get", fake_get)
    pool = _pool()
    loader = LogoLoader(pool, max_size=16, cache_dir=tmp_path)
    loader.host_strike_limit = 3  # isolate the reset logic from the default
    # Two connection strikes (under the limit)...
    for i in range(2):
        loader.get(f"http://wobbly:2095/{i}.jpg", lambda pm: None)
        _drain_pool(pool, qapp)
    # ...then the host answers (404): strikes reset.
    mode["fail"] = False
    loader.get("http://wobbly:2095/answers.jpg", lambda pm: None)
    _drain_pool(pool, qapp)
    # A third connection failure is now strike 1, not strike 3.
    mode["fail"] = True
    loader.get("http://wobbly:2095/again.jpg", lambda pm: None)
    _drain_pool(pool, qapp)
    assert "wobbly:2095" not in loader.dead_hosts


def test_queued_job_skips_network_when_host_died(qapp, tmp_path, monkeypatch):
    """A fetch that was queued before its host tripped the breaker must
    NOT hit the network when the worker finally runs it - that's what
    stops hundreds of already-queued jobs each burning a connect
    timeout on a host we already know is down."""
    from dopeiptv.core.workers import LogoLoader
    import time

    calls = {"n": 0}

    def fake_get(u, headers=None, timeout=None, stream=False):
        calls["n"] += 1
        raise RuntimeError("Connection reset by peer")

    monkeypatch.setattr("dopeiptv.core.workers.requests.get", fake_get)
    pool = _pool()
    loader = LogoLoader(pool, max_size=16, cache_dir=tmp_path)
    # Pre-mark the host dead (as if earlier strikes already tripped it).
    loader.dead_hosts["downhost:2095"] = time.monotonic() + 60
    got = []
    loader.get("http://downhost:2095/movies/x.jpg",
               lambda pm: got.append(pm))
    _drain_pool(pool, qapp)
    # No network call was made; the worker short-circuited.
    assert calls["n"] == 0
    # No cover painted (empty result), no crash.
    assert got == []


def test_logo_loader_sends_browser_user_agent(qapp, tmp_path, monkeypatch):
    """Several image hosts (Wikipedia's 403, some Xtream panels'
    TCP resets) reject python-requests' default UA. Every image
    fetch must carry the browser-style header."""
    from dopeiptv.core.workers import LogoLoader

    seen = {}
    png = _valid_png_bytes()

    class OkResp(_Body):
        status_code = 200
        content = png
        def raise_for_status(self): pass

    def fake_get(u, headers=None, timeout=None, stream=False):
        seen["headers"] = headers or {}
        seen["timeout"] = timeout
        return OkResp()

    monkeypatch.setattr("dopeiptv.core.workers.requests.get", fake_get)
    pool = _pool()
    loader = LogoLoader(pool, max_size=16, cache_dir=tmp_path)
    loader.get("https://cdn/ua.jpg", lambda pm: None)
    _drain_pool(pool, qapp)
    assert "Mozilla/5.0" in seen["headers"].get("User-Agent", "")
    # Connect timeout is the short one so dead hosts fail fast.
    assert seen["timeout"][0] < 5


# -- Auto-match result selection (the 'manual finds it, auto doesn't') fix -


def test_pick_result_prefers_poster_over_blind_first():
    """results[0] with no poster loses to a lower-ranked result that
    has one - exactly the case the user hit: auto 'matched' but showed
    no cover while the manual dialog showed the right poster."""
    from dopeiptv.providers.metadata import TmdbClient
    results = [
        {"id": 1, "poster_path": None, "release_date": "1990-01-01"},
        {"id": 2, "poster_path": "/good.jpg", "release_date": "1991-01-01"},
    ]
    assert TmdbClient._pick_result(results, None)["id"] == 2


def test_pick_result_prefers_year_match_with_poster():
    from dopeiptv.providers.metadata import TmdbClient
    results = [
        {"id": 1, "poster_path": "/a.jpg", "release_date": "2005-01-01"},
        {"id": 2, "poster_path": "/b.jpg", "release_date": "2021-06-01"},
    ]
    # Year 2021 should win even though it's ranked second.
    assert TmdbClient._pick_result(results, 2021)["id"] == 2


def test_pick_result_falls_back_to_first_when_no_posters():
    from dopeiptv.providers.metadata import TmdbClient
    results = [{"id": 9, "poster_path": None}, {"id": 8, "poster_path": None}]
    assert TmdbClient._pick_result(results, None)["id"] == 9
    assert TmdbClient._pick_result([], None) is None


def test_auto_fetch_passes_year_to_client(qapp, settings):
    """The auto-matcher must forward the year clean_title extracted -
    without it, a same-title different-year film can rank first and
    steal the cover (why manual, which sends the year, found it)."""
    from dopeiptv.providers.metadata import PosterResolver
    client = MagicMock()
    client.fetch_details.return_value = {
        "tmdb_id": 1, "poster_url": "https://tmdb/x.jpg"}
    r = PosterResolver(_pool(), settings, client)
    r.get_full("Total Recall (1990) 1080p", "vod", lambda d: None)
    _drain_pool(r.pool, qapp)
    args, _ = client.fetch_details.call_args
    assert args[0] == "Total Recall"   # cleaned title
    assert args[1] == "vod"
    assert args[2] == 1990             # year forwarded


def test_cache_prunes_no_poster_entries_on_matcher_upgrade(qapp, tmp_path):
    """After a matcher upgrade, previously-cached no-poster failures are
    dropped so the improved matcher re-runs; entries with a poster and
    manual picks survive."""
    from PyQt6.QtCore import QSettings
    from dopeiptv.providers.metadata import PosterResolver
    import json
    s = QSettings(str(tmp_path / "p.ini"), QSettings.Format.IniFormat)
    s.setValue(PosterResolver.CACHE_KEY, json.dumps({
        "vod:has poster": {"poster_url": "https://tmdb/x.jpg"},
        "vod:no match": {},
        "vod:no poster": {"poster_url": None, "rating": 5},
        "vod:manual pick": {"manual": True, "poster_url": None},
    }))
    # No stored matcher version -> prune runs.
    r = PosterResolver(_pool(), s, MagicMock())
    assert "vod:has poster" in r._cache
    assert "vod:manual pick" in r._cache      # manual survives
    assert "vod:no match" not in r._cache      # re-search
    assert "vod:no poster" not in r._cache     # re-search
    # Version stamped so it doesn't prune again next launch.
    assert int(s.value(PosterResolver.CACHE_MATCHER_VER_KEY)) == \
        PosterResolver.CACHE_MATCHER_VER


def test_cache_prune_runs_once(qapp, tmp_path):
    from PyQt6.QtCore import QSettings
    from dopeiptv.providers.metadata import PosterResolver
    import json
    s = QSettings(str(tmp_path / "q.ini"), QSettings.Format.IniFormat)
    s.setValue(PosterResolver.CACHE_MATCHER_VER_KEY,
               PosterResolver.CACHE_MATCHER_VER)
    s.setValue(PosterResolver.CACHE_KEY, json.dumps({
        "vod:no match": {},  # a fresh no-match from the current matcher
    }))
    r = PosterResolver(_pool(), s, MagicMock())
    # Already on the current version -> no prune, the entry stays.
    assert "vod:no match" in r._cache


# -- Covers WITHOUT a TMDB account (title_tmdb is always None) --------------


def _never_dead(url):
    return False


def test_no_tmdb_uses_embedded_provider_poster():
    """A user with no TMDB key: the title search never runs
    (title_tmdb=None), but a provider URL that embeds a TMDB path is
    still rewritten to image.tmdb.org - which serves images with no
    API key. So these covers work for everyone."""
    from dopeiptv.core.workers import choose_cover_url
    raw = "http://Ptv.is:2095/images/movies/kv2Qk9MKFFQo4WQPaYta599HkJP.jpg"
    assert choose_cover_url(None, raw, "vod", _never_dead) == (
        "https://image.tmdb.org/t/p/w500/kv2Qk9MKFFQo4WQPaYta599HkJP.jpg")


def test_no_tmdb_uses_raw_provider_cover():
    """No TMDB key, provider cover isn't a TMDB proxy - it's used as-is."""
    from dopeiptv.core.workers import choose_cover_url
    raw = "https://cdn.provider.com/posters/movie-42.jpg"
    assert choose_cover_url(None, raw, "vod", _never_dead) == raw


def test_no_tmdb_live_channel_uses_provider_logo():
    from dopeiptv.core.workers import choose_cover_url
    raw = "https://provider/logos/svt1.png"
    assert choose_cover_url(None, raw, "live", _never_dead) == raw


def test_no_tmdb_no_cover_returns_none():
    from dopeiptv.core.workers import choose_cover_url
    assert choose_cover_url(None, None, "vod", _never_dead) is None


def test_cover_url_tmdb_wins_when_present():
    from dopeiptv.core.workers import choose_cover_url
    raw = "https://cdn.provider.com/x.jpg"
    assert choose_cover_url("https://tmdb/poster.jpg", raw, "vod",
                            _never_dead) == "https://tmdb/poster.jpg"


def test_cover_url_dead_tmdb_falls_to_provider():
    from dopeiptv.core.workers import choose_cover_url
    dead = {"https://tmdb/poster.jpg"}
    raw = "https://cdn.provider.com/x.jpg"
    assert choose_cover_url("https://tmdb/poster.jpg", raw, "vod",
                            lambda u: u in dead) == raw


# -- Embedded TMDB path extraction from provider URLs ----------------------


def test_tmdb_url_from_provider_extracts_embedded_path():
    """Provider URLs that proxy a TMDB poster get rewritten to the
    direct image.tmdb.org URL. Exact URLs pulled from the user's
    debug log."""
    from dopeiptv.core.workers import tmdb_url_from_provider
    cases = [
        ("http://Ptv.is:2095/images/movies/kv2Qk9MKFFQo4WQPaYta599HkJP.jpg",
         "https://image.tmdb.org/t/p/w500/kv2Qk9MKFFQo4WQPaYta599HkJP.jpg"),
        # double slash the panels sometimes emit
        ("http://Ptv.is:2095/images/movies//gLhHHZUzeseRXShoDyC4VqLgsNv.jpg",
         "https://image.tmdb.org/t/p/w500/gLhHHZUzeseRXShoDyC4VqLgsNv.jpg"),
        # _small size suffix (nordic1.tv style)
        ("http://nordic1.tv:2095/images/5w5HpAXMRty6YBxx6GjPAk0CuMN_small.jpg",
         "https://image.tmdb.org/t/p/w500/5w5HpAXMRty6YBxx6GjPAk0CuMN.jpg"),
        ("http://31.220.3.239:2095/images/movies/3jcbDmRFiQ83drXNOvRDeKHxS0C.jpg",
         "https://image.tmdb.org/t/p/w500/3jcbDmRFiQ83drXNOvRDeKHxS0C.jpg"),
    ]
    for src, expected in cases:
        assert tmdb_url_from_provider(src) == expected, src


def test_tmdb_url_from_provider_ignores_non_tmdb():
    """Provider-native ids and real CDN URLs must NOT be rewritten -
    rewriting a working cover to a bogus TMDB path would break it."""
    from dopeiptv.core.workers import tmdb_url_from_provider
    non_tmdb = [
        # MD5 upload id (32 lowercase hex, no uppercase)
        "http://Ptv.is:2095/images/220af56e2aa03da34ce44a560b0b333d.jpg",
        "http://31.220.3.239:2095/images/faa1eedd39e5f08a5f22dfdf60c4ad15.jpg",
        # already a TMDB URL - leave it
        "https://image.tmdb.org/t/p/w500/abcDEF123.jpg",
        # real CDNs with their own filename schemes
        "https://cdn.countryflags.com/thumbs/sweden/flag-round-250.png",
        "https://musicart.xboxlive.com/7/48df5000-0000-0000-0000-0/504/image.jpg",
        ("https://m.media-amazon.com/images/M/"
         "MV5BOWFkODE4ZWUtYzg2NC00ZGJkLTljYjYtMmJjY2E2ODc0N2UzXkEyXkFqcGd"
         "eQXVyNTU5ODQ0MA@@._V1_QL75_UY266_CR147,0,180,266_.jpg"),
        "",
        None,
    ]
    for u in non_tmdb:
        assert tmdb_url_from_provider(u) is None, u


def test_delegate_uses_embedded_tmdb_when_title_search_fails(qapp, settings):
    """The real fix for the user's report: a movie whose title TMDB
    can't match, but whose provider stream_icon embeds a TMDB path,
    now shows the poster straight from image.tmdb.org instead of
    404ing on the panel's broken proxy."""
    from dopeiptv.providers.metadata import PosterResolver
    client = MagicMock()
    client.fetch_details.return_value = None  # title search: no match
    tmdb = PosterResolver(_pool(), settings, client)
    win = FakeWindow(tmdb, _StubLogos())
    d = FakeDelegate(win)
    it = {"name": "Weird Provider Title 2019",
          "stream_icon":
          "http://Ptv.is:2095/images/movies/kv2Qk9MKFFQo4WQPaYta599HkJP.jpg"}
    # Even before the title search resolves, the embedded TMDB URL is
    # used - it doesn't depend on the search.
    picked = d.pick_url(it, "vod")
    assert picked == (
        "https://image.tmdb.org/t/p/w500/kv2Qk9MKFFQo4WQPaYta599HkJP.jpg")
    # And it fetches immediately - it's an image.tmdb.org URL.
    assert d.should_fetch(it, "vod") is True


def test_delegate_embedded_dead_skips_redundant_raw_proxy(qapp, settings):
    """When the embedded-TMDB URL is dead (TMDB deleted the poster),
    the raw provider URL is the panel's proxy of the SAME token and
    will fail identically - so we skip it and show the placeholder
    rather than waste a request on a genuinely-missing image."""
    from dopeiptv.providers.metadata import PosterResolver
    import time
    client = MagicMock()
    client.fetch_details.return_value = None
    tmdb = PosterResolver(_pool(), settings, client)
    logos = _StubLogos()
    embed = "https://image.tmdb.org/t/p/w500/kv2Qk9MKFFQo4WQPaYta599HkJP.jpg"
    logos.dead[embed] = time.monotonic() + 3600
    win = FakeWindow(tmdb, logos)
    d = FakeDelegate(win)
    raw = "http://Ptv.is:2095/images/movies/kv2Qk9MKFFQo4WQPaYta599HkJP.jpg"
    it = {"name": "X", "stream_icon": raw}
    assert d.pick_url(it, "vod") is None


def test_delegate_keeps_raw_when_not_a_tmdb_proxy(qapp, settings):
    """A raw provider URL that is NOT a TMDB proxy (e.g. an amazon
    image) is still used as the fallback - it's a genuinely different
    image, not a redundant proxy of a dead token."""
    from dopeiptv.providers.metadata import PosterResolver
    client = MagicMock()
    client.fetch_details.return_value = None
    tmdb = PosterResolver(_pool(), settings, client)
    win = FakeWindow(tmdb, _StubLogos())
    d = FakeDelegate(win)
    raw = "https://cdn.provider.com/covers/movie-1234.jpg"
    it = {"name": "X", "stream_icon": raw}
    assert d.pick_url(it, "vod") == raw


# -- Provider-title cleaning: the [IMDB] / [MULTI] / codec noise -----------


def test_clean_title_strips_bracketed_suffixes():
    from dopeiptv.providers.metadata import PosterResolver
    for raw, expected in [
        ("The Matrix [IMDB]", "The Matrix"),
        ("Barbie [ ]", "Barbie"),
        ("Dune (2021) [MULTI]", "Dune"),
        ("Interstellar [HDR]", "Interstellar"),
        ("Oppenheimer [SUB]", "Oppenheimer"),
        # multiple stacked tags + a dangling unclosed bracket
        ("One Hundred and One Dalmatians [AR-ENG] [",
         "One Hundred and One Dalmatians"),
        ("Dune [AR] [ENG] [", "Dune"),
        ("EN | The Matrix (1999) [MULTI] [1080p]", "The Matrix"),
    ]:
        cleaned, _ = PosterResolver.clean_title(raw)
        assert cleaned == expected, f"{raw!r} -> {cleaned!r}"


def test_clean_title_keeps_legit_punctuation():
    from dopeiptv.providers.metadata import PosterResolver
    # A colon/hyphen in a real title must survive - only bracket junk
    # is noise.
    assert PosterResolver.clean_title(
        "Léon: The Professional")[0] == "Léon: The Professional"
    assert PosterResolver.clean_title("Spider-Man [SUB]")[0] == "Spider-Man"


def test_clean_title_strips_language_prefix_and_codec_tail():
    from dopeiptv.providers.metadata import PosterResolver
    for raw, expected in [
        ("EN | Sicario", "Sicario"),
        ("SV - Snatch (2000)", "Snatch"),
        ("The Matrix 1999 1080p WEB-DL x265", "The Matrix"),
        ("Dune 2021 BluRay x264 AC3", "Dune"),
    ]:
        cleaned, _ = PosterResolver.clean_title(raw)
        assert cleaned == expected, f"{raw!r} -> {cleaned!r}"


def test_clean_title_extracts_year():
    from dopeiptv.providers.metadata import PosterResolver
    assert PosterResolver.clean_title("Dune (2021)")[1] == 2021
    assert PosterResolver.clean_title("Dune 2021")[1] == 2021
    assert PosterResolver.clean_title("Dune")[1] is None


def test_auto_fetch_cleans_title_before_calling_client(qapp, settings):
    """The auto-matcher used to hand the raw provider title straight
    to TmdbClient.fetch_details; TMDB then failed to find a match
    because the title had bracketed noise. Now clean_title runs
    first so the search query is the naked title."""
    from dopeiptv.providers.metadata import PosterResolver
    client = MagicMock()
    client.fetch_details.return_value = {
        "tmdb_id": 1, "poster_url": "https://tmdb/x.jpg"}
    r = PosterResolver(_pool(), settings, client)
    r.get_full("The Matrix (1999) 1080p WEB-DL [IMDB]", "vod",
               lambda d: None)
    _drain_pool(r.pool, qapp)
    # First positional arg passed to fetch_details is the cleaned
    # search query, not the raw provider title.
    call_args, _ = client.fetch_details.call_args
    assert call_args[0] == "The Matrix", call_args
    assert call_args[1] == "vod"


# -- Manual TMDB match with preview seed ------------------------------------


def test_set_manual_match_caches_preview_immediately(qapp, settings):
    """The dialog already knew a poster URL from the search step - the
    manual pick must cache that URL right away so the delegate can
    show it on the very next paint, without having to wait for
    fetch_details_by_id."""
    from dopeiptv.providers.metadata import PosterResolver
    client = MagicMock()
    client.fetch_details_by_id.return_value = {
        "tmdb_id": 42, "poster_url": "https://tmdb/x.jpg",
        "rating": 8.1, "cast": []}
    r = PosterResolver(_pool(), settings, client)

    got = []
    r.set_manual_match(
        "Some Movie [IMDB]", "vod", 42,
        callback=lambda d: got.append(d),
        preview={"poster_url": "https://tmdb/preview.jpg",
                 "title": "Some Movie", "year": 2020})

    # Immediate seed: cache and first callback fired synchronously.
    assert r.is_resolved("Some Movie [IMDB]", "vod") is True
    assert r.tmdb_id_for("Some Movie [IMDB]", "vod") == 42
    assert len(got) >= 1
    assert got[0]["poster_url"] == "https://tmdb/preview.jpg"
    assert got[0]["manual"] is True

    # After the details call resolves, a richer dict overwrites the
    # seed (but poster_url from search wins over any None from details).
    _drain_pool(r.pool, qapp)
    final = r._cache[r._key("Some Movie [IMDB]", "vod")]
    assert final["rating"] == 8.1
    assert final["manual"] is True


def test_set_manual_match_survives_details_error(qapp, settings):
    """If fetch_details_by_id blows up (network flake, TMDB 500) the
    preview poster URL must still be cached so the row picks up the
    user's choice on the next paint. Previously the failure was
    silent and the cover never appeared."""
    from dopeiptv.providers.metadata import PosterResolver
    client = MagicMock()
    client.fetch_details_by_id.side_effect = RuntimeError("upstream 500")
    r = PosterResolver(_pool(), settings, client)

    got = []
    r.set_manual_match(
        "Movie", "vod", 99,
        callback=lambda d: got.append(d),
        preview={"poster_url": "https://tmdb/y.jpg"})
    _drain_pool(r.pool, qapp)

    cached = r._cache[r._key("Movie", "vod")]
    assert cached["poster_url"] == "https://tmdb/y.jpg", (
        "preview URL must survive when details call fails")
    assert cached["manual"] is True


def test_delegate_falls_back_when_tmdb_url_is_dead(qapp, settings):
    """TMDB returned a poster URL but the CDN 404s. Delegate should
    reach for the provider stream_icon."""
    from dopeiptv.providers.metadata import PosterResolver
    client = MagicMock()
    client.fetch_details.return_value = {
        "tmdb_id": 1, "poster_url": "https://dead-tmdb-cdn/x.jpg"}
    tmdb = PosterResolver(_pool(), settings, client)
    tmdb.get_full("Movie", "vod", lambda d: None)
    _drain_pool(tmdb.pool, qapp)

    logos = _StubLogos()
    import time
    logos.dead["https://dead-tmdb-cdn/x.jpg"] = time.monotonic() + 3600
    win = FakeWindow(tmdb, logos)
    d = FakeDelegate(win)
    it = {"name": "Movie", "stream_icon": "https://provider/x.jpg"}
    assert d.pick_url(it, "vod") == "https://provider/x.jpg"


def test_tmdbs_pictures_of_what_plays_privately_come_from_the_disk_alone(qapp, tmp_path,
                                                                        monkeypatch, settings):
    """A title playing privately whose details TMDB gave before: its poster,
    backdrop and cast's photos are shown from the copy on disk, and one not
    there is not fetched - which picture is asked for says which title is
    on (an outside review of 1.7.0). Another title's are fetched as ever,
    and once the playback is over its own too."""
    from dopeiptv.core import privacy
    from dopeiptv.core.workers import LogoLoader
    from dopeiptv.providers.metadata import PosterResolver

    asked: list[str] = []

    class FakeResp(_Body):
        status_code = 200
        content = _valid_png_bytes()

        def raise_for_status(self):
            pass

    def fake_get(url, headers=None, timeout=None, stream=False):
        asked.append(url)
        return FakeResp()

    monkeypatch.setattr("dopeiptv.core.workers.requests.get", fake_get)
    poster, backdrop, face = ("https://image.tmdb.org/t/p/w342/p.jpg",
                              "https://image.tmdb.org/t/p/w780/b.jpg",
                              "https://image.tmdb.org/t/p/w185/c.jpg")
    other = "https://image.tmdb.org/t/p/w342/other.jpg"
    r = PosterResolver(_pool(), settings, MagicMock())
    r._cache[r._key("Secret Film", "vod")] = {
        "tmdb_id": 3, "poster_url": poster, "backdrop_url": backdrop,
        "cast": [{"name": "A", "profile_url": face}, {"name": "B", "profile_url": None}]}
    r._cache[r._key("Open Film", "vod")] = {"tmdb_id": 4, "poster_url": other}
    pool = _pool()
    loader = LogoLoader(pool, max_size=16, cache_dir=tmp_path)
    kept = loader._disk_path(poster)
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_bytes(_valid_png_bytes())
    try:
        privacy.set_private(True)
        privacy.playback_started("movie", 7)
        privacy.playback_titles("Secret Film")
        privacy.set_private(False)
        assert r.get_full("Secret Film", "vod", lambda d: None)["tmdb_id"] == 3
        assert r.get_full("Open Film", "vod", lambda d: None)["tmdb_id"] == 4
        assert all(privacy.picture_held(u) for u in (poster, backdrop, face))
        assert not privacy.picture_held(other)
        got: dict[str, list] = {poster: [], backdrop: [], face: [], other: []}
        for url in got:
            loader.get(url, got[url].append)
        _drain_pool(pool, qapp)
        assert len(got[poster]) == 1 and not got[poster][0].isNull()   # its copy on disk
        assert got[backdrop] == [] and got[face] == []
        assert loader.fetch_file(backdrop) is None
        assert asked == [other]
        privacy.playback_stopped()
        assert not privacy.picture_held(backdrop)
        loader.dead.clear()
        loader.get(backdrop, got[backdrop].append)
        _drain_pool(pool, qapp)
        assert asked == [other, backdrop] and len(got[backdrop]) == 1
    finally:
        privacy.set_private(False)
        privacy.playback_stopped()


def test_an_answer_that_comes_once_the_title_plays_privately_holds_its_pictures(qapp,
                                                                                settings):
    """Asked before the title began to play privately, answered after: the
    pictures it names are held back too."""
    from dopeiptv.core import privacy
    from dopeiptv.providers.metadata import PosterResolver
    def answer(*_a, **_k):
        privacy.set_private(True)               # began to play as the answer came
        privacy.playback_started("movie", 9)
        privacy.playback_titles("Late Film")
        return {"tmdb_id": 9, "backdrop_url": "https://image.tmdb.org/b9.jpg"}

    client = MagicMock()
    client.fetch_details.side_effect = answer
    r = PosterResolver(_pool(), settings, client)
    try:
        assert r.get_full("Late Film", "vod", lambda d: None) is None
        _drain_pool(r.pool, qapp)
        assert client.fetch_details.call_count == 1
        assert privacy.picture_held("https://image.tmdb.org/b9.jpg")
    finally:
        privacy.set_private(False)
        privacy.playback_stopped()
