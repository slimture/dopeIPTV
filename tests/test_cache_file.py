"""The app's own cache files - Local files' pictures found beside the
videos, what their NFO files said - read and written without following a
link someone put in their place nor waiting on a pipe (core/cache_file.py);
the window's close never broken by one (ui/mw_local_library.py
``_local_close_caches``)."""
from __future__ import annotations

import os
import sys
import threading

import pytest

from dopeiptv.core import cache_file

posix = pytest.mark.skipif(sys.platform == "win32", reason="links and pipes of POSIX")


def test_written_whole_and_read_back(tmp_path):
    path = str(tmp_path / "meta" / "kept.json")
    cache_file.write(path, '{"v":1}')
    assert cache_file.read(path, 100) == b'{"v":1}'
    assert oct(os.stat(path).st_mode & 0o777) == oct(0o600)
    assert [p.name for p in (tmp_path / "meta").iterdir()] == ["kept.json"]   # no .part left
    assert cache_file.read(path, 3) is None                      # larger than asked: nothing
    assert cache_file.read(str(tmp_path / "none.json"), 100) is None
    for bad in ("", "a\x00b", None, 5):
        assert cache_file.read(bad, 100) is None                 # type: ignore[arg-type]


def test_text_that_is_not_utf8_raises_value_error_and_writes_nothing(tmp_path):
    path = str(tmp_path / "kept.json")
    with pytest.raises(ValueError):
        cache_file.write(path, "Am\udce9lie")
    assert not os.listdir(tmp_path)


@posix
def test_a_link_in_its_place_is_never_read_through(tmp_path):
    secret = tmp_path / "secret.json"
    secret.write_text('{"v":1}')
    link = tmp_path / "kept.json"
    link.symlink_to(secret)
    assert cache_file.read(str(link), 100) is None


@posix
def test_a_link_in_its_place_is_replaced_never_written_through(tmp_path):
    secret = tmp_path / "secret.json"
    secret.write_text("theirs")
    link = tmp_path / "kept.json"
    link.symlink_to(secret)
    cache_file.write(str(link), "ours")
    assert secret.read_text() == "theirs"
    assert not link.is_symlink() and link.read_text() == "ours"


@posix
def test_a_link_where_the_part_goes_is_not_written_through(tmp_path):
    secret = tmp_path / "secret.json"
    secret.write_text("theirs")
    path = str(tmp_path / "kept.json")
    part = f"{path}.{os.getpid()}.{threading.get_ident()}.part"
    os.symlink(secret, part)
    with pytest.raises(OSError):
        cache_file.write(path, "ours")
    assert secret.read_text() == "theirs" and not os.path.exists(path)


@posix
def test_a_pipe_in_its_place_never_holds_the_reader_or_the_writer(tmp_path):
    fifo = str(tmp_path / "kept.json")
    os.mkfifo(fifo)
    got: list = []
    t = threading.Thread(target=lambda: got.append(cache_file.read(fifo, 100)), daemon=True)
    t.start()
    t.join(5)
    assert not t.is_alive() and got == [None]
    path = str(tmp_path / "other.json")
    errors: list = []

    def write():
        os.mkfifo(f"{path}.{os.getpid()}.{threading.get_ident()}.part")   # this thread's
        try:
            cache_file.write(path, "ours")
        except OSError as e:
            errors.append(e)
    t = threading.Thread(target=write, daemon=True)
    t.start()
    t.join(5)
    assert not t.is_alive()                     # O_NONBLOCK: no reader, no wait
    assert errors or os.path.isfile(path)


def test_nothing_a_cache_does_breaks_the_windows_close(caplog):
    from dopeiptv.ui.mw_local_library import _LocalLibraryMixin
    tried = []

    class _W(_LocalLibraryMixin):
        def _art_cache_save(self, now=False):
            tried.append(("art", now))
            raise OSError("disk full")

        def _nfo_cache_save(self, now=False):
            tried.append(("nfo", now))
            raise ValueError("surrogates not allowed")

    _W()._local_close_caches()                 # no exception
    assert tried == [("art", True), ("nfo", True)]


def test_a_cache_timer_whose_pool_is_gone_ends_nothing(tmp_path):
    """Both saves are timers' slots: an exception out of one ends the app
    where no excepthook is set."""
    from types import SimpleNamespace

    from dopeiptv.ui.mw_local_library import _LocalLibraryMixin

    class _W(_LocalLibraryMixin):
        pool = object()                        # no start(): a pool taken down

        def _nfo_cache_path(self):
            return str(tmp_path / "nfo.json")

        def _art_cache_path(self):
            return str(tmp_path / "art.json")

    w = _W()
    w._local_nfo_cache = SimpleNamespace(dirty=True, snapshot=lambda: [])
    w._local_art_cache = SimpleNamespace(dirty=True, snapshot=lambda: [])
    w._nfo_cache_save()                        # no exception
    w._art_cache_save()
    assert not w._local_nfo_cache.dirty and not w._local_art_cache.dirty


def test_the_window_closes_its_caches_through_the_guard():
    import ast
    import inspect
    import textwrap

    from dopeiptv.ui.main_window import MainWindow
    src = textwrap.dedent(inspect.getsource(MainWindow.closeEvent))
    names = {n.value for n in ast.walk(ast.parse(src))
             if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    assert "_local_close_caches" in names
    assert "_nfo_cache_save" not in names and "_art_cache_save" not in names


@posix
def test_the_windows_two_caches_go_through_it(tmp_path, monkeypatch):
    """Local files' pictures and its NFO files' cache: a link in either's
    place neither read through nor written through."""
    import dopeiptv.ui.mw_local_library as mll
    from dopeiptv.core import local_art_cache, nfo
    from tests.test_local_nfo import _ById, _window
    monkeypatch.setattr(mll, "run_async", lambda _p, fn, done, err=None: done(fn()))
    theirs = tmp_path / "theirs.json"
    theirs.write_text(local_art_cache.dumps(
        [(local_art_cache.key("localdir", "/theirs"), local_art_cache.Found(""))]))
    before = theirs.read_text()
    assert len(local_art_cache.parse(before)) == 1
    w, _ = _window(tmp_path, _ById())
    art = tmp_path / "cache" / "art.json"
    art.parent.mkdir()
    art.symlink_to(theirs)
    w._art_cache_path = lambda: str(art)
    w.pool = None                                   # read and written here and now
    cache = w._art_cache()
    assert len(cache) == 0                          # not read through the link
    cache.put(local_art_cache.key("localdir", "/m"), local_art_cache.Found(""), 1.0)
    w._art_cache_save(now=True)
    assert theirs.read_text() == before
    assert not art.is_symlink()
    kept = tmp_path / "cache" / "local_nfo.json"
    theirs.write_text(nfo.dumps([("/m/a.nfo", nfo.Nfo(kind=nfo.MOVIE, title="Theirs"))]))
    kept.symlink_to(theirs)
    assert w._nfo_ready() and not w._nfo_cache().knows("/m/a.nfo")
    w._nfo_cache().put("/m/b.nfo", nfo.Nfo(kind=nfo.MOVIE, title="Ours"), 1.0)
    w._nfo_cache_save(now=True)
    assert "Theirs" in theirs.read_text() and not kept.is_symlink()
