"""A folder for one run's working files, and the sweeping of those a crash
left behind - without ever taking one from a copy of the app that still
runs. No Qt.

Two copies may run at once: two windows, a window and ``dopeiptv --server``,
two containers with the same cache. Each run's folder holds a file
(``LOCK``) its process keeps locked with the system's own lock (as
core/rec_claims.py does): it dies with the process, whatever ended it. A
process id says less - in Flatpak and Docker each copy counts its own from 1,
so another copy's looks dead, or like one's own.

* ``make`` - a new folder, locked. ``remove`` - it, gone.
* ``sweep`` - the leftovers of a kind (their name's start): every folder
  whose lock is free, and one without a lock once it is older than
  ``YOUNG_S`` - of a version before the lock, or of a disk that has none.
"""
from __future__ import annotations

import os
import shutil
import tempfile
import threading
import time

from . import rec_claims
from .log import log

LOCK = ".in-use"
#: A folder without a lock file younger than this may be another copy's, made
#: this very moment - and one whose lock is free, younger than ``FRESH_S``.
YOUNG_S = 60.0
FRESH_S = 5.0
#: Where a disk has no locks, a folder untouched for this long is a leftover.
UNLOCKABLE_S = 24 * 3600.0

_held: dict[str, int] = {}
_lock = threading.Lock()


def hold(path: str) -> None:
    """The folder *path* is this process's from now on."""
    try:
        fd = os.open(os.path.join(path, LOCK),
                     os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except OSError as e:
        log.info("a run's folder could not be marked as in use (%s)", type(e).__name__)
        return
    try:
        if rec_claims.lock_soon(fd):
            with _lock:
                _held[os.path.abspath(path)] = fd
            return
    except OSError as e:
        log.info("a run's folder could not be marked as in use (%s)", type(e).__name__)
    os.close(fd)


def make(base: str, prefix: str) -> str:
    """A new folder in *base*, its name starting with *prefix*."""
    path = tempfile.mkdtemp(prefix=prefix, dir=base)
    hold(path)
    return path


def remove(path: str) -> None:
    """This process's folder *path* gone, with all in it."""
    with _lock:
        fd = _held.pop(os.path.abspath(path), None)
    if fd is not None:
        os.close(fd)                        # Windows removes no open file
    shutil.rmtree(path, ignore_errors=True)


def in_use(path: str) -> bool | None:
    """Whether a copy of the app that runs - this one too - holds *path*;
    None when it says nothing of it (no lock file)."""
    with _lock:
        if os.path.abspath(path) in _held:
            return True
    try:
        fd = os.open(os.path.join(path, LOCK), os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return None
    except OSError:
        return True                         # another account's, or no answer: left alone
    try:
        return not rec_claims.lock_soon(fd, wait=0.0)       # free again as it is closed
    except OSError:
        try:
            return time.time() - os.lstat(path).st_mtime < UNLOCKABLE_S
        except OSError:
            return True
    finally:
        os.close(fd)


def leftover(path: str) -> bool:
    """Whether *path* is what a run that could not tidy up left."""
    held = in_use(path)
    if held:
        return False
    try:
        made = os.lstat(path if held is None else os.path.join(path, LOCK)).st_mtime
    except OSError:
        return False
    return time.time() - made > (YOUNG_S if held is None else FRESH_S)


def sweep(base: str, prefix: str) -> int:
    """The leftovers in *base* whose names start with *prefix* gone; how many."""
    gone = 0
    try:
        names = os.listdir(base)
    except OSError:
        return 0
    for name in names:
        path = os.path.join(base, name)
        if name.startswith(prefix) and os.path.isdir(path) and not os.path.islink(path) and leftover(path):
            shutil.rmtree(path, ignore_errors=True)
            gone += 1
    return gone
