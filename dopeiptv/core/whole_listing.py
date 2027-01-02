"""Whether what a walk found in a folder is all there is, no Qt: the one rule
by which a list kept of it - on the screen, in memory, on disk - may be
replaced by a shorter one (ui/mw_local_library.py, services/server_library.py).

A drive unmounted leaves its empty mount point behind, and a share that goes
away in the middle of a walk ends it early: both read as a folder with little
or nothing in it, and the good list was written over. So a walk counts only
where its folder could be listed before and after it, on the same file system
(``place``), and where that is mounted where it was at the last whole listing
(``same``). A folder a person emptied is still on its own file system, and its
list becomes empty at the next look.

The mount point is compared with the last time, not ``st_dev``: a share
mounted again, and a btrfs or NFS after a restart, has another number.

What it cannot tell: another disk mounted at the same place; a mount below the
folder, or a bind mount from the same disk, that went away."""
from __future__ import annotations

import errno
import os
from collections.abc import Collection, Iterable
from typing import NamedTuple

#: A folder that gives one of these cannot be opened by this person, or not by
#: this name: what is around it is whole. Any other error is the file
#: system's own - it went away, and what was found is not all there is.
LEFT_OUT = frozenset({errno.EACCES, errno.EPERM, errno.ENOENT, errno.ENOTDIR,
                      errno.EINVAL, errno.ENAMETOOLONG, errno.ELOOP})


class Place(NamedTuple):
    """Where a folder is: its file system's number and its mount point."""
    dev: int
    mount: str


def mount_of(path: str) -> str:
    """The mount point *path* is under - of the nearest folder that is there,
    where it is not."""
    at = os.path.realpath(path)
    while not os.path.ismount(at):
        up = os.path.dirname(at)
        if up == at:
            break
        at = up
    return at


def place(root: str) -> Place | None:
    """Where *root* is, None where it cannot be listed now."""
    try:
        with os.scandir(root) as entries:
            next(entries, None)
        return Place(os.stat(root).st_dev, mount_of(root))
    except (OSError, ValueError):
        return None


def same(before: Place | None, after: Place | None, last: str,
         known: Iterable[str] = (), found: Collection[str] = ()) -> bool:
    """Whether a walk of a folder at *before* as it began and *after* as it
    ended saw the folder whole. *last* is its mount point at the last whole
    listing ("" for not known), *known* the files listed then: one of them
    among those *found* now says the folder was moved to another disk."""
    if before is None or before != after:
        return False
    if not last or last == before.mount:
        return True
    old = iter(known)
    first = next(old, None)
    return first is None or first in found or any(p in found for p in old)


def moved_away(root: str, last: str) -> bool:
    """Whether *root*, which is not there, was taken away by somebody: the
    file system it was on is still mounted where it was."""
    return not last or mount_of(root) == last
