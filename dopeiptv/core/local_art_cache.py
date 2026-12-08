"""Local files' pictures found on the disk, kept between runs: which picture
each folder and video has (#67's poster.jpg, folder.jpg, a season's in its
show's folder...), so a folder of thousands of films shows its covers at
once - not after every one of its folders was read again on a share.

An entry by what was asked (``key``: a folder, a video, an episode) holds
what the look found (``Found``: the picture's path or none, whether the
folder is a show's, whether a video is in it). What is known is shown at
once; it is looked at again in the background the first time it is asked
for after it was read from the file, then every ``FRESH_S`` while the app
runs (``due``), and at once after Rescan (``recheck_under``).

The file is the app's own cache, read as from outside all the same
(``parse``): at most ``FILE_MAX`` bytes, JSON no deeper than safe_json
allows, every entry's fields checked, a picture kept by its place in or
beside the folder it is of - never another path (``_relative``,
``_joined``) -, at most ``MAX_ENTRIES``: those used last. No Qt.
"""

from __future__ import annotations

import json
import os
import re
from collections import OrderedDict
from dataclasses import dataclass

from . import safe_json

#: A lone surrogate: a file name that is not UTF-8, which UTF-8 cannot write.
_SURROGATE = re.compile("[\ud800-\udfff]")

#: The file's form; another is not read.
VERSION = 1
#: The entries kept, those used last.
MAX_ENTRIES = 30_000
#: The most of the file that is read.
FILE_MAX = 16 * 1024 * 1024
#: How long what was looked at this run is taken as it is.
FRESH_S = 600.0
#: The longest path an entry may name.
PATH_MAX = 4096

_KINDS = ("d", "v", "e")         # a folder, a video, an episode


@dataclass(frozen=True)
class Found:
    """What the look found for a folder or a video: its picture's path ("" for
    none), whether the folder is a show's (asked of TMDB as a show), and
    whether a video is in it (never searched as a music album)."""
    picture: str = ""
    show: bool = False
    video: bool = False


def key(kind: str, path: str, episode: bool = False) -> str:
    """What a look is kept by: a folder ("localdir") by its path, a video by
    its path and whether it is an episode (its picture is looked for
    otherwise)."""
    tag = "d" if kind == "localdir" else ("e" if episode else "v")
    return f"{tag}\t{path}"


def _split(k: str) -> tuple[str, str] | None:
    tag, sep, path = k.partition("\t")
    if not sep or tag not in _KINDS or not path or len(path) > PATH_MAX \
            or "\x00" in path:
        return None
    return tag, path


_SEPS = os.sep + (os.altsep or "")


def _base(tag: str, path: str) -> str:
    """The folder an entry's picture is kept relative to: a folder's own
    parent (a season's picture is in its show's folder), a video's folder -
    as the look itself names them (ui/mw_local_library.py ``_art_one``)."""
    return os.path.dirname(path.rstrip(_SEPS)) if tag == "d" \
        else os.path.dirname(path)


def _fits(tag: str, path: str, parts: list[str]) -> bool:
    """Whether a picture by *parts* below ``_base`` is one the look gives for
    the entry: a video's beside it; a folder's in it (or a folder of it), or
    beside it - a season's in its show's folder."""
    if tag != "d":
        return len(parts) == 1
    return len(parts) == 1 or parts[0] == os.path.basename(path.rstrip(_SEPS))


def _relative(tag: str, path: str, picture: str) -> str | None:
    """*picture* as kept for the entry: relative to ``_base``, where the look
    puts it (``_fits``) - None for one elsewhere (it is kept for this run
    alone)."""
    base = _base(tag, path)
    if not base or not picture:
        return None
    try:
        rel = os.path.relpath(picture, base)
    except ValueError:
        return None                  # another drive
    parts = rel.replace("\\", "/").split("/")
    if os.path.isabs(rel) or any(p in ("", os.curdir, os.pardir) for p in parts) \
            or not _fits(tag, path, parts):
        return None
    return "/".join(parts)


def _joined(tag: str, path: str, rel: str) -> str | None:
    """A kept picture back as its path, when it is one ``_relative`` gives."""
    if not rel or len(rel) > PATH_MAX or "\x00" in rel or os.path.isabs(rel) \
            or (len(rel) > 1 and rel[1] == ":"):
        return None
    parts = rel.replace("\\", "/").split("/")
    if any(p in ("", os.curdir, os.pardir) for p in parts) or not _fits(tag, path, parts):
        return None
    if tag == "d" and len(parts) > 1:
        return os.path.join(path, *parts[1:])      # in the folder, as the look joins it
    base = _base(tag, path)
    return os.path.join(base, parts[0]) if base else None


class Cache:
    """The pictures found, in memory as used and kept to be written."""

    def __init__(self) -> None:
        self._found: OrderedDict[str, Found] = OrderedDict()
        self._checked: dict[str, float] = {}
        self.dirty = False

    def __len__(self) -> int:
        return len(self._found)

    def get(self, k: str) -> Found | None:
        """What is known of *k*, or None."""
        got = self._found.get(k)
        if got is not None:
            self._found.move_to_end(k)
        return got

    def due(self, k: str, now: float) -> bool:
        """Whether *k* is to be looked at on the disk (again): never this run,
        or ``FRESH_S`` ago."""
        at = self._checked.get(k)
        return at is None or now - at >= FRESH_S

    def put(self, k: str, found: Found, now: float) -> bool:
        """*found* for *k*, looked at *now*; True when it is not what was
        known."""
        if _split(k) is None:
            return False
        self._checked[k] = now
        old = self._found.get(k)
        self._found[k] = found
        self._found.move_to_end(k)
        changed = old != found
        if changed:
            self.dirty = True
        while len(self._found) > MAX_ENTRIES:
            gone, _f = self._found.popitem(last=False)
            self._checked.pop(gone, None)
            self.dirty = True
        return changed

    def recheck_under(self, folder: str) -> None:
        """What is in *folder* (or is it) due to be looked at again: Rescan."""
        root = folder.rstrip(_SEPS)
        head = tuple(root + c for c in _SEPS)
        for k in list(self._checked):
            parts = _split(k)
            if parts and (parts[1] == root or parts[1].startswith(head)):
                del self._checked[k]

    def clear(self) -> None:
        self._found.clear()
        self._checked.clear()
        self.dirty = True

    def snapshot(self) -> list[tuple[str, Found]]:
        """What is kept, to be written elsewhere (``dumps``)."""
        return list(self._found.items())

    def load(self, text: str | bytes) -> None:
        """What a file holds taken in under what is known already."""
        for k, found in parse(text).items():
            if k not in self._found:
                self._found[k] = found
                self._found.move_to_end(k, last=False)
        while len(self._found) > MAX_ENTRIES:
            self._found.popitem(last=False)


def dumps(entries: list[tuple[str, Found]]) -> str:
    """*entries* as the file keeps them: a picture elsewhere than in or
    beside its folder left out; a path that is not UTF-8 (an old share's
    "Am\\udce9lie") written as its escape, so it reads back as it was."""
    rows = []
    for k, found in entries[-MAX_ENTRIES:]:
        parts = _split(k)
        if parts is None:
            continue
        rel = ""
        if found.picture:
            rel = _relative(parts[0], parts[1], found.picture) or ""
            if not rel:
                continue             # kept for this run alone
        rows.append([k, rel, int(found.show) | int(found.video) << 1])
    text = json.dumps({"v": VERSION, "found": rows}, ensure_ascii=False,
                      separators=(",", ":"))
    return _SURROGATE.sub(lambda m: "\\u%04x" % ord(m.group()), text)


def parse(text: str | bytes) -> dict[str, Found]:
    """A file's entries, each checked; nothing for a file of another form,
    too large, or not JSON."""
    if isinstance(text, bytes):
        if len(text) > FILE_MAX:
            return {}
        try:
            text = text.decode("utf-8")
        except UnicodeDecodeError:
            return {}
    if len(text) > FILE_MAX:
        return {}
    try:
        data = safe_json.loads(text)
    except ValueError:
        return {}
    if not isinstance(data, dict) or data.get("v") != VERSION:
        return {}
    rows = data.get("found")
    if not isinstance(rows, list):
        return {}
    out: dict[str, Found] = {}
    for row in rows[-MAX_ENTRIES:]:
        if not isinstance(row, list) or len(row) != 3:
            continue
        k, rel, flags = row
        if not isinstance(k, str) or not isinstance(rel, str) \
                or not isinstance(flags, int) or isinstance(flags, bool) \
                or not 0 <= flags <= 3:
            continue
        parts = _split(k)
        if parts is None:
            continue
        picture = ""
        if rel:
            picture = _joined(parts[0], parts[1], rel) or ""
            if not picture:
                continue
        out[k] = Found(picture, bool(flags & 1), bool(flags & 2))
    return out
