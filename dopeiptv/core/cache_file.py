"""A cache file of the app's own - Local files' pictures found beside the
videos (core/local_art_cache.py), what their NFO files said (core/nfo.py) -
read and written without following a link or waiting on a pipe, no Qt.

Read (``read``): a plain file of at most the size given, never through a
link put in its place, never a pipe or a device that would hold the reader
(core/picture_files.read_file); it never raises. Written (``write``): the
text into a file of its own beside it, this user's alone (0600), opened
without following a link nor waiting on a pipe, then moved over the old one
whole - a reader never sees half of it, and a link someone put where the
part or the file goes is not written through. ``write`` raises OSError or
ValueError (text that cannot be written as UTF-8) alone, for the caller to
log.
"""

from __future__ import annotations

import os
import threading

from .picture_files import read_file


def read(path: str, most: int) -> bytes | None:
    """The bytes of the cache file *path*: a plain file of at most *most*
    bytes, never through a link; None otherwise."""
    if not isinstance(path, str) or not path or "\x00" in path:
        return None
    return read_file(path, most, follow=False)


def write(path: str, text: str) -> None:
    """*text* as the cache file *path*, whole or not at all (see the
    module). Raises OSError or ValueError."""
    data = text.encode("utf-8")
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    part = f"{path}.{os.getpid()}.{threading.get_ident()}.part"
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0) \
        | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(part, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(part, path)
    except BaseException:
        try:
            os.unlink(part)
        except OSError:
            pass
        raise
