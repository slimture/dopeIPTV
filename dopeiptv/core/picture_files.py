"""Pictures from files on this computer, and whose word a file's path is.

A row's picture is an address: a web address for a provider's logo or
poster, a file's path for what the app made or found itself - a frame from
a video or a recording and an album's art in its cache, a cover beside the
person's own music, a picon from Nerd's folder. The loader cannot tell from
the address who wrote it, and a provider writes its rows' pictures: a logo
called ``/dev/zero`` was read until the memory ran out, and on Windows
``//host/share/logo.png`` logs in at that host with the person's account.

So a file is read as a picture only where the app's own pictures are
(:func:`trust` names those folders: its cache, Nerd's picon folder, Local
files' folders and where the system mounts shares and discs), only when it
is a plain file, and only up to a size no picture has (:func:`read`).
Anything else is no picture: the row shows its placeholder.

No Qt, nothing read before :func:`read`.
"""

from __future__ import annotations

import os
import re
import stat
import threading
from typing import Iterable

#: The most a picture file may be. Covers and frames are a few hundred KB,
#: a scanned sleeve a few tens of MB.
LOCAL_PICTURE_MAX = 64 * 1024 * 1024

_lock = threading.Lock()
_roots: dict[str, tuple[str, ...]] = {}


def _norm(path: str) -> str:
    """*path* absolute and without ``..``, as written; lower case where the
    system does not tell cases apart. Links are followed only when a file
    is read (``read``)."""
    return os.path.normcase(os.path.abspath(path))


def _folders(folders: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(_norm(os.path.expanduser(str(f)))
                               for f in folders if f and str(f).strip()))


def trust(group: str, folders: Iterable[str]) -> None:
    """The folders the app's own pictures of *group* are in ("cache",
    "picons", "local"...), in place of the group's earlier ones."""
    kept = _folders(folders)
    with _lock:
        if kept:
            _roots[group] = kept
        else:
            _roots.pop(group, None)


def trust_also(group: str, folder: str) -> None:
    """One more folder of *group* (an image loader's own cache)."""
    more = _folders([folder])
    with _lock:
        _roots[group] = tuple(dict.fromkeys(_roots.get(group, ()) + more))


def trusted_folders(group: str | None = None) -> list[str]:
    with _lock:
        if group is not None:
            return list(_roots.get(group, ()))
        return [f for kept in _roots.values() for f in kept]


#: A Windows path that starts at a drive (``M:\\...``, ``M:/...``).
_DRIVE = re.compile(r"[A-Za-z]:[\\/]")


def local_path(address: object, windows: bool | None = None) -> str | None:
    """The file a picture's address names - ``/...`` or ``file://...`` (as
    the loader always read them), and on Windows a path from a drive
    (``M:\\Films\\poster.jpg``, ``M:/...``) or a share (``\\\\host\\share\\...``),
    which is what Local files' folders give there - or None for a web
    address. Only the trusted folders are read all the same (``read``).
    *windows*: the system's own unless a test says."""
    text = str(address or "")
    win = os.name == "nt" if windows is None else windows
    if text.startswith("file://"):
        path = text[len("file://"):]
        # file:///C:/... is C:/... on Windows.
        if win and path.startswith("/") and _DRIVE.match(path[1:]):
            path = path[1:]
        return path
    if text.startswith("/"):
        return text
    if win and (_DRIVE.match(text) or text.startswith("\\\\")):
        return text
    return None


def _inside(path: str, folders: list[str]) -> bool:
    if not path or "\x00" in path:
        return False
    try:
        full = _norm(path)
    except (OSError, ValueError):
        return False
    return any(full != root and full.startswith(root.rstrip(os.sep) + os.sep)
               for root in folders)


def trusted(path: str) -> bool:
    """Whether *path* is in one of the folders the app's own pictures are
    in. By its name alone - nothing is asked of the disk, so no share is
    touched for a path that is not."""
    return _inside(path, trusted_folders())


def in_group(group: str, path: str) -> bool:
    """Whether *path* is in one of *group*'s folders."""
    return _inside(path, trusted_folders(group))


def read_file(path: str, limit: int = LOCAL_PICTURE_MAX, follow: bool = True) -> bytes | None:
    """The bytes of *path* when it is a plain file (not a device, a pipe or
    a folder) of at most *limit* bytes; None otherwise. *follow* False: a
    link in its place now (swapped in since it was looked at) is not read."""
    try:
        # Looked at before it is opened: opening a pipe would wait for a
        # writer, a device would answer for ever.
        st = os.stat(path) if follow else os.lstat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            return None
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
        if not follow:
            flags |= getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags)
        with os.fdopen(fd, "rb") as fh:
            st = os.fstat(fh.fileno())          # what was opened, swapped in or not
            if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
                return None
            data = fh.read(limit + 1)
    except (OSError, ValueError):
        return None
    return data if len(data) <= limit else None


def _resolved_inside(path: str) -> str | None:
    """*path* with every symbolic link followed, when that is still inside
    a trusted folder (each one's own links followed too); None when it
    leads elsewhere - a link someone else left in a shared picon folder or
    a share - or cannot be read."""
    try:
        real = os.path.realpath(path)
        # The folder it lies in by its name first, alone: each of the others
        # may be a share, and one that did not answer took every picture with
        # it on Windows, the app's own thumbnails too (#93).
        folders = trusted_folders()
        folders.sort(key=lambda r: not _inside(path, [r]))
        for folder in folders:
            try:
                if _inside(real, [os.path.realpath(folder)]):
                    return real
            except (OSError, ValueError):
                continue
        # A link the person made in their own folder, to a file of their
        # own elsewhere (a music folder's cover kept with the album): theirs.
        getuid = getattr(os, "getuid", None)
        if getuid is not None and os.lstat(path).st_uid == getuid() \
                and os.stat(real).st_uid == getuid():
            return real
    except (OSError, ValueError):
        return None
    return None


def read(path: str, limit: int = LOCAL_PICTURE_MAX) -> bytes | None:
    """The bytes of the picture file *path*, or None when it is not one the
    app reads: outside the trusted folders - by its name, and again once
    every link in it is followed - not a plain file, larger than *limit*,
    or unreadable."""
    if not trusted(path):
        return None
    real = _resolved_inside(path)
    if real is None:
        return None
    return read_file(real, limit, False)


def why_not(path: str) -> str:
    """Why ``read`` gave nothing for *path*, for the log: a cover that does
    not show is told apart by it (#93)."""
    if not trusted(path):
        return "in none of the app's picture folders"
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return "not there"
    except (OSError, ValueError) as e:
        return f"cannot be read ({type(e).__name__})"
    if not stat.S_ISREG(st.st_mode):
        return "no plain file"
    if st.st_size > LOCAL_PICTURE_MAX:
        return "too large"
    return "leads out of its folder" if _resolved_inside(path) is None else "cannot be opened"


def stamp(path: str) -> tuple[int, int] | None:
    """(modified time in ns, size) of the picture file *path*, when it is one
    in the trusted folders and a plain file - what a small copy of it is kept
    by (core/workers.py ``LogoLoader``), so a picture changed since makes a
    new copy. One look at the file, nothing read; None otherwise."""
    if not trusted(path):
        return None
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    return st.st_mtime_ns, st.st_size


def mount_parents() -> list[str]:
    """Where the system puts the shares and discs Local files lists
    (ui/mw_local.py ``_mounted_roots``): gvfs and /media/<user> on Linux,
    /Volumes on a Mac."""
    import sys
    if sys.platform == "darwin":
        return ["/Volumes"]
    if sys.platform.startswith("linux"):
        out = []
        getuid = getattr(os, "getuid", None)
        if getuid is not None:
            out.append(f"/run/user/{getuid()}/gvfs")
        user = os.environ.get("USER", "")
        if user:
            out.append(os.path.join("/media", user))
        return out
    return []


def picture_size(data: bytes) -> tuple[int, int] | None:
    """(width, height) a PNG, JPEG, GIF, WebP or BMP says it has, read from
    its first bytes; None for any other format or a header that is not
    there. Read here and not asked of Qt (core/workers.py says why)."""
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
            return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
        if data[:6] in (b"GIF87a", b"GIF89a"):
            return int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little")
        if data[:2] == b"BM" and len(data) >= 26:
            if int.from_bytes(data[14:18], "little") == 12:
                return int.from_bytes(data[18:20], "little"), int.from_bytes(data[20:22], "little")
            return (abs(int.from_bytes(data[18:22], "little", signed=True)),
                    abs(int.from_bytes(data[22:26], "little", signed=True)))
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP" and len(data) >= 30:
            kind = data[12:16]
            if kind == b"VP8X":
                return (1 + int.from_bytes(data[24:27], "little"),
                        1 + int.from_bytes(data[27:30], "little"))
            if kind == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
                return (int.from_bytes(data[26:28], "little") & 0x3FFF,
                        int.from_bytes(data[28:30], "little") & 0x3FFF)
            if kind == b"VP8L" and data[20] == 0x2F:
                bits = int.from_bytes(data[21:25], "little")
                return 1 + (bits & 0x3FFF), 1 + ((bits >> 14) & 0x3FFF)
            return None
        if data[:2] == b"\xff\xd8":
            return _jpeg_size(data)
    except (IndexError, ValueError):
        return None
    return None


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    """A JPEG's size from its frame header, found segment by segment."""
    pos, end = 2, len(data)
    for _ in range(4096):                   # more segments than any JPEG has
        while pos < end and data[pos] != 0xFF:
            pos += 1
        while pos < end and data[pos] == 0xFF:
            pos += 1
        if pos >= end:
            return None
        marker = data[pos]
        pos += 1
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            continue                        # no length
        if marker in (0xD9, 0xDA) or pos + 2 > end:
            return None                     # the picture's data began: no frame
        length = int.from_bytes(data[pos:pos + 2], "big")
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            if pos + 7 > end:
                return None
            return (int.from_bytes(data[pos + 5:pos + 7], "big"),
                    int.from_bytes(data[pos + 3:pos + 5], "big"))
        pos += max(2, length)
    return None
