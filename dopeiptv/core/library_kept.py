"""What the home server last found in each shared folder, kept for its next
start, no Qt: the lists are then given at once, and read anew behind them
(services/server_library.py ``Shelf``) - on a network drive a first reading
takes minutes, and a device saw nothing until it was over.

A file a folder beside the songs' tags (``meta`` in the cache), this user's
alone, whole or not at all, never over ``FILE_MAX``. It holds names and
paths and is never in a backup. ``tidy`` takes away those of folders shared
no more, ``forget_all`` every one: a recording hidden from the devices
(core/recording.py) is not to be named from a list made before. Who reads
one checks every path in it, and a file is still opened only after the
server's own checks."""
from __future__ import annotations

import glob
import json
import os
import re
from collections.abc import Collection
from typing import Any

from . import app_folders, safe_json
from .log import log
from .music import read_file, write_file

_PREFIX = "shared_"
_FID = re.compile(r"f_[0-9a-f]{20}")
FORMAT = 1


def _folder() -> str:
    base = app_folders.cache()
    return os.path.join(base, "meta") if base else ""


def _path(fid: str) -> str:
    folder = _folder()
    return os.path.join(folder, f"{_PREFIX}{fid}.json") if folder and _FID.fullmatch(fid) else ""


def load(fid: str) -> dict[str, Any] | None:
    """What was kept of folder *fid*, None for nothing that reads."""
    path = _path(fid)
    raw = read_file(path) if path else None
    if raw is None:
        return None
    try:
        got = safe_json.loads(raw)
    except ValueError:
        return None
    return got if isinstance(got, dict) and got.get("v") == FORMAT else None


def save(fid: str, data: dict[str, Any]) -> bool:
    path = _path(fid)
    return bool(path) and write_file(path, json.dumps(
        {"v": FORMAT, **data}, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8", "surrogatepass"))


def tidy(keep: Collection[str]) -> None:
    """The lists of folders that are not among *keep* (their ids) taken away."""
    folder = _folder()
    if not folder:
        return
    for path in glob.glob(os.path.join(glob.escape(folder), _PREFIX + "*.json")):
        if os.path.basename(path)[len(_PREFIX):-len(".json")] not in keep:
            try:
                os.unlink(path)
            except OSError as e:
                log.debug("server: a shared folder's kept list not removed: %s", e.strerror)


def forget_all() -> None:
    tidy(())
