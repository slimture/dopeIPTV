"""How long each sound and picture of an MP4 really lasts, no Qt.

An MP4's own length is that of its longest track: a recording whose sound
stopped half way through has the right length all the same. ``tracks`` reads
the index alone (``moov``), never the media, and is limited in what it reads:

- ``Track.seconds`` - what its samples last together;
- ``Track.hole`` - the longest one sample is shown or heard: nothing came
  for that long.

None for a file without such an index (a fragmented one) or that is no MP4.
"""
from __future__ import annotations

import os
import struct
from collections.abc import Iterator
from dataclasses import dataclass
from typing import BinaryIO

#: No index of a recording is near this.
MAX_TABLE = 32 * 1024 * 1024
MAX_BOXES = 4096
MAX_TRACKS = 64


@dataclass(frozen=True)
class Track:
    kind: str           # "sound" or "picture"
    seconds: float
    hole: float


def _boxes(fh: BinaryIO, at: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    """(name, where its content begins, where it ends) of each box."""
    for _ in range(MAX_BOXES):
        if at + 8 > end:
            return
        fh.seek(at)
        head = fh.read(16)
        if len(head) < 8:
            return
        size, name = struct.unpack(">I4s", head[:8])
        begins = at + 8
        if size == 1:
            if len(head) < 16:
                return
            size, begins = struct.unpack(">Q", head[8:16])[0], at + 16
        elif size == 0:
            size = end - at
        if size < begins - at or at + size > end:
            return
        yield name, begins, at + size
        at += size


def _inside(fh: BinaryIO, at: int, end: int, *path: bytes) -> tuple[int, int] | None:
    for name in path:
        found = next(((b, e) for n, b, e in _boxes(fh, at, end) if n == name), None)
        if found is None:
            return None
        at, end = found
    return at, end


def _track(fh: BinaryIO, at: int, end: int) -> Track | None:
    media = _inside(fh, at, end, b"mdia")
    if media is None:
        return None
    parts = [_inside(fh, *media, *path) for path in (
        (b"hdlr",), (b"mdhd",), (b"minf", b"stbl", b"stts"))]
    if any(p is None for p in parts):
        return None
    said, clock, times = (p for p in parts if p is not None)
    fh.seek(said[0] + 8)
    kind = {b"soun": "sound", b"vide": "picture"}.get(fh.read(4))
    fh.seek(clock[0])
    head = fh.read(24)
    if kind is None or len(head) < 24:
        return None
    scale = struct.unpack(">I", head[20:24] if head[0] == 1 else head[12:16])[0]
    fh.seek(times[0])
    table = fh.read(min(times[1] - times[0], MAX_TABLE))
    if scale == 0 or len(table) < 8:
        return None
    runs = min(struct.unpack(">I", table[4:8])[0], (len(table) - 8) // 8)
    total = longest = 0
    for count, each in struct.iter_unpack(">II", table[8:8 + runs * 8]):
        total += count * each
        longest = max(longest, each if count else 0)
    return Track(kind, total / scale, longest / scale)


def tracks(path: str) -> list[Track] | None:
    """The sounds and pictures of the MP4 at *path*, None when it does not say."""
    try:
        with open(path, "rb") as fh:
            index = _inside(fh, 0, os.path.getsize(path), b"moov")
            if index is None:
                return None
            boxes = list(_boxes(fh, *index))
            if any(name == b"mvex" for name, _b, _e in boxes):
                return None
            found = [_track(fh, b, e) for name, b, e in boxes if name == b"trak"][:MAX_TRACKS]
    except (OSError, struct.error):
        return None
    return [t for t in found if t is not None] or None
