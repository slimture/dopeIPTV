"""A picture of the person's own folders kept as a small copy (core/workers.py
``LogoLoader._local_copy``): a cover on a share was read whole and scaled
down every time it was shown again - after each start, and while scrolling,
since the memory holds a hundred or so. The copy is named by the file's
path, modified time and size, so a picture changed since is copied anew; the
app's own pictures and a picon's folder get none; a copy cut short is made
again from the picture."""
from __future__ import annotations

import os
import time

import pytest

from dopeiptv.core import picture_files, workers
from dopeiptv.core.workers import LogoLoader


@pytest.fixture
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _groups():
    yield
    for g in ("local", "picons", "downloads"):
        picture_files.trust(g, [])


def _picture(path, w=400, h=640, colour=0xFF3366):
    from PyQt6.QtGui import QColor, QImage
    img = QImage(w, h, QImage.Format.Format_RGB32)
    img.fill(QColor(colour))
    path.parent.mkdir(parents=True, exist_ok=True)
    assert img.save(str(path), "JPG", 92)
    return path


def _fetch(qapp, loader, url):
    from PyQt6.QtCore import QThreadPool
    got = []
    loader.get(url, got.append)
    pool: QThreadPool = loader.pool
    end = time.monotonic() + 5
    while not got and time.monotonic() < end:
        pool.waitForDone(50)
        qapp.processEvents()
    return got[0] if got else None


def _loader(tmp_path):
    from PyQt6.QtCore import QThreadPool
    pool = QThreadPool()
    pool.setMaxThreadCount(1)
    return LogoLoader(pool, max_size=64, cache_dir=tmp_path / "cache", disk_budget=0)


def test_a_cover_on_a_share_is_read_once_then_from_its_small_copy(qapp, tmp_path, monkeypatch):
    films = tmp_path / "Films"
    poster = _picture(films / "Alien (1979)" / "poster.jpg")
    picture_files.trust("local", [str(films)])
    loader = _loader(tmp_path)
    copy = loader._local_copy(str(poster), 64)
    assert copy is not None and not copy.exists()
    pm = _fetch(qapp, loader, str(poster))
    assert pm is not None and (pm.width(), pm.height()) == (40, 64)
    assert copy.is_file() and copy.stat().st_size < poster.stat().st_size

    # The next start: the copy, the picture itself not read.
    reads = []
    real = picture_files.read
    monkeypatch.setattr(workers.picture_files, "read",
                        lambda p, *a, **k: reads.append(p) or real(p, *a, **k))
    again = _loader(tmp_path)
    pm = _fetch(qapp, again, str(poster))
    assert pm is not None and (pm.width(), pm.height()) == (40, 64)
    assert reads == []


def test_a_picture_changed_since_is_copied_anew(qapp, tmp_path):
    films = tmp_path / "Films"
    poster = _picture(films / "Heat" / "poster.jpg")
    picture_files.trust("local", [str(films)])
    loader = _loader(tmp_path)
    first = loader._local_copy(str(poster), 64)
    _fetch(qapp, loader, str(poster))
    _picture(poster, 600, 300, 0x3366FF)              # Radarr wrote a new one
    os.utime(poster, (time.time() + 5, time.time() + 5))
    second = loader._local_copy(str(poster), 64)
    assert second is not None and second != first
    loader.cache.clear()
    pm = _fetch(qapp, loader, str(poster))
    assert (pm.width(), pm.height()) == (64, 32)
    assert second.is_file()
    # Another size, another copy.
    assert loader._local_copy(str(poster), 128) != second


def test_only_the_persons_own_folders_get_copies(qapp, tmp_path):
    loader = _loader(tmp_path)
    picons = tmp_path / "Picons"
    picon = _picture(picons / "svt1.jpg", 64, 64)
    picture_files.trust("picons", [str(picons)])
    assert loader._local_copy(str(picon), 64) is None
    own = _picture(tmp_path / "cache" / "thumb.jpg", 64, 36)
    assert loader._local_copy(str(own), 64) is None   # the app's own cache
    elsewhere = _picture(tmp_path / "Elsewhere" / "x.jpg")
    assert loader._local_copy(str(elsewhere), 64) is None
    films = tmp_path / "Films"
    picture_files.trust("local", [str(films)])
    assert loader._local_copy(str(films / "none.jpg"), 64) is None   # no file there
    downloads = tmp_path / "Downloads"
    got = _picture(downloads / "Movies" / "a.poster.jpg")
    picture_files.trust("downloads", [str(downloads)])
    assert loader._local_copy(str(got), 64) is not None
    assert _loader_without_disk(tmp_path)._local_copy(str(got), 64) is None


def _loader_without_disk(tmp_path):
    from PyQt6.QtCore import QThreadPool
    return LogoLoader(QThreadPool(), max_size=64, cache_dir=None, disk_budget=0)


def test_a_copy_cut_short_is_made_again(qapp, tmp_path):
    films = tmp_path / "Films"
    poster = _picture(films / "Alien" / "poster.jpg")
    picture_files.trust("local", [str(films)])
    loader = _loader(tmp_path)
    copy = loader._local_copy(str(poster), 64)
    _fetch(qapp, loader, str(poster))
    copy.write_bytes(copy.read_bytes()[:40])          # a crash mid-write
    loader.cache.clear()
    pm = _fetch(qapp, loader, str(poster))
    assert pm is not None and (pm.width(), pm.height()) == (40, 64)
    assert loader._read_copy(copy, 64) is not None    # whole again
