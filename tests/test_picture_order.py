"""What is on screen comes first and stays (core/workers.LogoLoader, the
pages' ImageSource): a picture painted counts as used, the pictures a page
shows are never let go to make room, the newest ask is answered first, one
wanted again moves up, and asks for what was scrolled past long ago are let
go - and asked again by a page that still shows them.

Before, the asks were answered in the order they were made and a picture
painted did not count as used: scrolled to the bottom of a long list, every
poster scrolled past was still fetched first, each arrival pushing out the
pictures on screen, so the posters at the top, and the channels' logos,
went blank and stayed so."""
from __future__ import annotations

import gc
import threading
import time

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtCore import QThreadPool  # noqa: E402
from PyQt6.QtGui import QColor, QImage, QPixmap  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from dopeiptv.core import picture_files, workers  # noqa: E402
from dopeiptv.core.workers import LogoLoader  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _files(folder, n, size=(40, 60)):
    """*n* pictures in *folder* (where the loader reads its own from)."""
    folder.mkdir(parents=True, exist_ok=True)
    out = []
    for i in range(n):
        img = QImage(*size, QImage.Format.Format_RGB32)
        img.fill(QColor.fromHsv((i * 37) % 360, 200, 220))
        path = folder / f"p{i}.png"
        img.save(str(path))
        out.append(str(path))
    return out


def _spin(app, secs):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)


def _until(app, test, secs=5.0):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        app.processEvents()
        if test():
            return True
        time.sleep(0.005)
    return test()


def _loader(tmp_path, threads=1, **kw):
    pool = QThreadPool()
    pool.setMaxThreadCount(threads)
    return LogoLoader(pool, max_size=64, cache_dir=tmp_path / "cache", disk_budget=0, **kw), pool


def _blocked(pool):
    """The pool's one thread held until the event is set."""
    ev = threading.Event()
    workers.run_async(pool, lambda: ev.wait(5), lambda _r: None)
    time.sleep(0.05)
    return ev


def _reads(monkeypatch):
    """The order the loader reads its pictures in."""
    order: list[str] = []
    real = picture_files.read

    def read(path, *a, **k):
        order.append(str(path))
        return real(path, *a, **k)
    monkeypatch.setattr(picture_files, "read", read)
    return order


def test_a_painted_picture_counts_as_used(app, tmp_path):
    loader, _pool = _loader(tmp_path, max_bytes=100_000)
    pm = QPixmap(100, 100)                          # 40 000 bytes each
    loader._store("a", pm)
    loader._store("b", QPixmap(100, 100))
    assert loader.cache.get("a") is pm               # painted: used
    loader._store("c", QPixmap(100, 100))
    assert "a" in loader.cache and "b" not in loader.cache


def test_a_picture_a_page_shows_is_never_let_go(app, tmp_path):
    loader, _pool = _loader(tmp_path, max_bytes=100_000)

    class Page:
        pass
    page = Page()
    loader._store("a", QPixmap(100, 100))
    loader.keep(page, ["a", "", None])
    for name in "bcdef":
        loader._store(name, QPixmap(100, 100))
    assert "a" in loader.cache                       # kept, whatever came after
    assert loader._cache_bytes <= 100_000 + 40_000   # over by what shows, no more
    # Nothing kept any more - or the page gone: room is made as before.
    loader.keep(page, ())
    loader._store("g", QPixmap(100, 100))
    assert "a" not in loader.cache
    loader._store("h", QPixmap(100, 100))
    other = Page()
    loader.keep(other, ["h"])
    del other
    gc.collect()
    for name in "ijk":
        loader._store(name, QPixmap(100, 100))
    assert "h" not in loader.cache


def test_the_newest_ask_goes_first(app, tmp_path, monkeypatch):
    urls = _files(tmp_path / "cache", 4)
    loader, pool = _loader(tmp_path)
    order = _reads(monkeypatch)
    ev = _blocked(pool)
    for u in urls:
        loader.get(u, lambda _pm: None)
    ev.set()
    assert _until(app, lambda: len(order) == 4)
    assert order == list(reversed(urls))


def test_an_ask_wanted_again_goes_next(app, tmp_path, monkeypatch):
    urls = _files(tmp_path / "cache", 4)
    loader, pool = _loader(tmp_path)
    order = _reads(monkeypatch)
    ev = _blocked(pool)
    got: list[int] = []
    for u in urls:
        loader.get(u, lambda _pm: None)
    loader.get(urls[1], lambda _pm: got.append(1))   # on screen again
    ev.set()
    assert _until(app, lambda: len(order) == 4)
    assert order[0] == urls[1]
    assert _until(app, lambda: got == [1])            # its callback answered too


def test_asks_left_behind_long_ago_are_let_go(app, tmp_path, monkeypatch):
    urls = _files(tmp_path / "cache", 5)
    loader, pool = _loader(tmp_path)
    monkeypatch.setattr(LogoLoader, "MAX_QUEUED", 2)
    order = _reads(monkeypatch)
    let_go: list[list] = []
    loader.dropped.connect(let_go.append)
    ev = _blocked(pool)
    for u in urls:
        loader.get(u, lambda _pm: None)
    assert let_go and sum(let_go, []) == urls[:3]     # the oldest three
    assert not any(u in loader.waiting for u in urls[:3])
    ev.set()
    assert _until(app, lambda: len(order) == 2)
    _spin(app, 0.2)
    assert order == [urls[4], urls[3]]
    # Asked for again, one let go is fetched as any other.
    loader.get(urls[0], lambda _pm: None)
    assert _until(app, lambda: urls[0] in loader.cache)


def test_a_page_asks_again_for_what_was_let_go(app, tmp_path, monkeypatch):
    from dopeiptv.ui.series_cards import ImageSource
    urls = _files(tmp_path / "cache", 4)
    loader, pool = _loader(tmp_path)
    monkeypatch.setattr(LogoLoader, "MAX_QUEUED", 1)
    painted: list[int] = []
    src = ImageSource(loader, lambda: painted.append(1))
    ev = _blocked(pool)
    for u in urls:
        assert src.get(u) is None
    assert painted                                    # let go: painted again
    assert urls[0] not in src._asked
    ev.set()
    # As the page paints, what it still shows is asked for anew.
    assert _until(app, lambda: all(src.get(u) is not None for u in urls))


def test_a_page_keeps_what_it_shows_and_lets_go_out_of_sight(app, tmp_path):
    from dopeiptv.ui.media_cards import Card, CardView
    urls = _files(tmp_path / "cache", 60)
    loader, _pool = _loader(tmp_path, threads=4)
    v = CardView(loader)
    v.resize(700, 500)
    v.show()
    v.set_items([Card(key=str(i), title=f"Film {i}", image=u) for i, u in enumerate(urls)])
    _spin(app, 0.3)
    kept = loader._shown()
    assert kept and kept <= set(urls)
    first = v.model_.index(0, 0)
    assert urls[0] in kept and v.visualRect(first).isValid()
    v.hide()
    _spin(app, 0.05)
    assert loader._shown() == set()


def test_scrolled_to_the_bottom_and_back_the_pictures_stay(app, tmp_path, monkeypatch):
    """The whole of it: a long list of posters slow to arrive, scrolled to
    the bottom and back - what shows at the bottom comes first, and back at
    the top every poster shows and keeps showing."""
    from dopeiptv.ui.media_cards import Card, CardView
    urls = _files(tmp_path / "cache", 300)
    real = picture_files.read

    def slow(path, *a, **k):
        time.sleep(0.03)                  # an image server, not instant
        return real(path, *a, **k)
    monkeypatch.setattr(picture_files, "read", slow)
    # A budget a few screens deep, as the window's is for its posters.
    loader, _pool = _loader(tmp_path, threads=4, max_bytes=60 * 64 * 64 * 4)
    v = CardView(loader)
    v.resize(900, 600)
    v.show()
    cards = [Card(key=str(i), title=f"Film {i}", image=u) for i, u in enumerate(urls)]
    v.set_items(cards)

    def on_screen():
        rect = v.viewport().rect()
        rows = [r for r in range(v.model_.rowCount())
                if rect.intersects(v.visualRect(v.model_.index(r, 0)))]
        return rows, sum(1 for r in rows if cards[r].image in loader.cache)

    assert _until(app, lambda: on_screen()[1] == len(on_screen()[0]), 3.0)
    sb = v.verticalScrollBar()
    for step in range(0, sb.maximum() + 1, max(1, sb.maximum() // 20)):
        sb.setValue(step)
        _spin(app, 0.03)
    sb.setValue(sb.maximum())
    # At the bottom, what shows comes first - not after everything passed.
    assert _until(app, lambda: on_screen()[1] == len(on_screen()[0]), 0.8), \
        "the posters at the bottom waited for everything scrolled past"
    sb.setValue(0)
    assert _until(app, lambda: on_screen()[1] == len(on_screen()[0]), 0.8), \
        "back at the top, the posters waited behind the others"
    _spin(app, 3.0)                       # whatever was still on its way
    rows, have = on_screen()
    assert have == len(rows), f"{len(rows) - have} posters at the top let go"
