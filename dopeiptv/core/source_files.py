"""A source's id as part of a file's name (AGENTS.md rule 5).

A source's cached guide, its lists and its stable-id map are named by its
id (``epg_<id>.xml``, ``lists_<id>.json``, ``m3u_ids_<id>.json``). The app
makes ids of eight hex digits, or "default", but an id also comes from
outside - a backup being restored, settings sync, a playlist file - and one
such as "a/../../elsewhere" named a file outside the cache folder: the
provider's answer written there, a guide read from there.

``file_part`` is the id when it is plainly one - letters, digits, "_", "-",
"." (not dots alone), at most 64 of them - so every id the app made names
the very file it always named and nothing is lost or kept twice; else a
hash of it behind a "~", which no plain id has: the same id the same name
every time, and never a separator, a drive or a name of the system's.

What such a file holds is the provider's: a portal's lists and the links
it knows name the box's MAC or a play token, a playlist's map every
channel's address with the login in it (AGENTS.md rule 6). So the cache
folder is this user's alone (``private_cache``: 0700 at every start, only
ever narrowed, only a folder of the app's own that this user owns and that
is no link - as core/log.private_folder keeps the logs), a folder made for
such files the same (``private_dir``), and each of them written 0600,
whole or not at all, never through a link (``write_private``). Nothing
of it on Windows, where a user's own folders are theirs already.
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import stat
import threading
from typing import Any

from .log import log

_PLAIN = re.compile(r"(?!\.+$)[A-Za-z0-9_.-]{1,64}")


def file_part(pid: Any) -> str:
    """*pid* as it may stand in a file's name in the cache folder."""
    text = str(pid)
    if _PLAIN.fullmatch(text):
        return text
    digest = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()
    return "~" + digest[:24]


def _ours(path: str) -> bool:
    """Whether *path* is a folder this user owns and no link to one."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and (not hasattr(os, "getuid") or st.st_uid == os.getuid())


def private_dir(path: str) -> None:
    """*path* made, or narrowed, to this user alone (0700) when it is a
    folder of theirs - a source's folder in the cache. Raises OSError when
    it cannot be made."""
    os.makedirs(path, mode=0o700, exist_ok=True)
    if os.name == "posix" and _ours(path):
        now = os.stat(path).st_mode & 0o777
        if now & ~0o700:
            os.chmod(path, now & 0o700)


def private_cache(folder: str | None = None) -> bool:
    """The app's cache folder (Qt's CacheLocation, or *folder*) narrowed to
    this user alone, at start: only a folder of the app's own (its name
    says dopeiptv, never home or above - core/reset.owned), this user's,
    and no link. Whether it is so now. Never raises."""
    if os.name != "posix":
        return False
    try:
        if folder is None:
            from PyQt6.QtCore import QStandardPaths
            folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.CacheLocation)
        if not folder:
            return False
        from .reset import owned
        if not owned(folder):
            log.info("cache: not the app's own folder, left as it is")
            return False
        if not os.path.lexists(folder):
            os.makedirs(folder, mode=0o700, exist_ok=True)
        if not _ours(folder):
            log.warning("cache: the folder is a link or another account's - left as it is")
            return False
        now = os.stat(folder).st_mode & 0o777
        if now & ~0o700:
            os.chmod(folder, now & 0o700)
            log.info("cache: the folder made this user's alone")
        return True
    except Exception as e:
        log.warning("cache: not kept to this user (%s)", type(e).__name__)
        return False


def write_private(path: str, data: bytes, mtime: float | None = None) -> None:
    """*data* to *path*, this user's alone (0600): written beside it under
    a name of its own - never through a link, never over another writer's -
    and moved over it whole; its time *mtime* when given. Raises OSError
    and leaves nothing behind."""
    folder = os.path.dirname(path) or "."
    private_dir(folder)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(4)}.part"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(tmp, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        if mtime is not None:
            os.utime(tmp, (mtime, mtime))
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
