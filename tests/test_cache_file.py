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
    os.mkfifo(f"{path}.{os.getpid()}.{threading.get_ident()}.part")
    errors: list = []

    def write():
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
