"""A picture of what plays, saved: where it goes and what it is called.

The picture is the video's frame as decoded - no subtitles, no overlays -
saved by the player as a PNG (media/snapshot.py) in a folder of the app's own in
the platform's pictures folder: the desktop's XDG_PICTURES_DIR on Linux
(its environment, else user-dirs.dirs), ~/Pictures on a Mac, the user's
Pictures on Windows (Qt's answer, handed in as *known*). That folder is made
0700 - this user's alone - only when the app makes it new; one that is there
already is left as it is, and one that is a link is not written into.

The file is named by the title and the time ("Dune 2026-12-06 21.03.04.png",
through core/recording.safe_filename: no path, no control character, no
device name, short enough), never written over another (" (2)", ...): the
name is taken by creating the file here, empty and exclusively, before the player
writes into it (``reserve``) - no link followed. A picture of what plays
privately is named without its title ("dopeIPTV 2026-12-06 21.03.04.png").
"""

from __future__ import annotations

import os
import re
import sys
import time

#: The app's folder in the pictures folder.
FOLDER = "dopeIPTV"
#: What a picture of what plays privately is called (and one with no title).
UNNAMED = "dopeIPTV"
#: How many " (n)" are tried before giving up on a name.
TRIES = 200


def _xdg_pictures(home: str, env: dict) -> str:
    """The desktop's pictures folder on Linux: XDG_PICTURES_DIR in the
    environment, else in user-dirs.dirs; "" when neither names one (or
    names the home folder itself)."""
    path = str(env.get("XDG_PICTURES_DIR") or "")
    if not path:
        base = env.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
        try:
            with open(os.path.join(base, "user-dirs.dirs"), encoding="utf-8") as fh:
                text = fh.read(16 * 1024)
        except OSError:
            return ""
        m = re.search(r'^\s*XDG_PICTURES_DIR\s*=\s*"([^"\n]*)"', text, re.M)
        if not m:
            return ""
        path = m.group(1)
    path = path.replace("$HOME", home)
    if not os.path.isabs(path) or os.path.normpath(path) == os.path.normpath(home):
        return ""
    return path


def pictures_base(platform: str = sys.platform, home: str | None = None,
                  known: str = "", env: dict | None = None) -> str:
    """The platform's pictures folder (see the module's words) - in the
    Snap under the person's own home (core/snap.py)."""
    from . import snap
    home = home or snap.real_home()
    if platform.startswith("linux"):
        found = _xdg_pictures(home, dict(os.environ) if env is None else env)
        return found or os.path.join(home, "Pictures")
    if platform.startswith("win") and known and os.path.isabs(known) \
            and os.path.normpath(known) != os.path.normpath(home):
        return known
    return os.path.join(home, "Pictures")


def folder(platform: str = sys.platform, home: str | None = None,
           known: str = "", env: dict | None = None) -> str:
    """Where the pictures go: the app's own folder in the pictures folder."""
    return os.path.join(pictures_base(platform, home, known, env), FOLDER)


def file_name(title: str | None, when: float | None = None, private: bool = False) -> str:
    """The picture's name: the title (none for a private one) and the time."""
    from .recording import safe_filename      # as core/downloads.py: not at import
    stamp = time.strftime("%Y-%m-%d %H.%M.%S", time.localtime(time.time() if when is None
                                                                 else when))
    name = UNNAMED if private or not (title or "").strip() else safe_filename(title)
    return f"{name} {stamp}.png"


def ensure_folder(path: str) -> bool:
    """*path* ready to be written into: made - 0700, the app's own - when it
    is not there (the pictures folder over it as the desktop makes one);
    left as it is when it is a folder already. False for a link, a file, or
    one that cannot be made."""
    try:
        if os.path.lexists(path):
            return os.path.isdir(path) and not os.path.islink(path)
        parent = os.path.dirname(path)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
        os.mkdir(path, 0o700)
        os.chmod(path, 0o700)
        return True
    except OSError:
        return False


def reserve(folder_path: str, name: str) -> str | None:
    """A file of *name* in *folder_path* taken for the picture - made here,
    empty and exclusively, so another is never written over and no link is
    followed - with " (2)", " (3)"... before the extension while the name
    is taken. None when none could be made."""
    stem, ext = os.path.splitext(name)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) \
        | getattr(os, "O_BINARY", 0)
    for n in range(1, TRIES + 1):
        path = os.path.join(folder_path, f"{stem}{ext}" if n == 1 else f"{stem} ({n}){ext}")
        try:
            fd = os.open(path, flags, 0o644)
        except FileExistsError:
            continue
        except OSError:
            return None
        os.close(fd)
        return path
    return None


def drop(path: str) -> None:
    """A reserved file the picture never came into: removed, if it is still
    empty."""
    try:
        if os.path.isfile(path) and not os.path.islink(path) and os.path.getsize(path) == 0:
            os.remove(path)
    except OSError:
        pass
