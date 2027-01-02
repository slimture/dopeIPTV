"""A gzip file from outside unpacked a slice at a time, every member of it,
in time that grows with the file: no Qt, no network, no limit of its own -
who reads it counts what comes (providers/epg.py ``gunzip_gently``,
``whole_guide``; services/share.py ``plain_chunks``; core/svg_safe.py).

A gzip file may be many put one after another (``cat a.gz b.gz``, bgzip's
one per 64 KB), and zlib hands back, at each one's end, a copy of what it
was given too much of. Given the whole rest of the file each time, a file of
many small members took time with its square: 2 MB of empty ones held the
guide's lock, or a picture's worker and the window with it, for seconds. So
a member is given a little first (``FIRST``) and more as it goes on, up to
``step``, and the file is read on from where the member ended."""

from __future__ import annotations

import zlib
from collections.abc import Iterator
from typing import BinaryIO

MAGIC = b"\x1f\x8b"
#: What a member is given first: what is copied back at its end is never
#: more than about as much as it was, or this.
FIRST = 512
STEP = 1 << 18
#: The most one unpacking call gives, so a slice of a gzip bomb never turns
#: into hundreds of MB at once.
OUT = 1 << 22
#: Pieces smaller than this are put together: a file of members of a byte
#: each is not a piece a byte.
GATHER = 1 << 16


class CutShort(zlib.error):
    """The file ends inside a member."""


class TooManyMembers(zlib.error):
    """More members than the reader allows."""


def pieces(fh: BinaryIO, step: int = STEP, out: int = OUT,
           members: int | None = None) -> Iterator[bytes]:
    """What the gzip file *fh* (one that can seek, at its first member)
    holds, in pieces; what follows the last member and is no member
    (padding) is passed over. zlib.error when it is damaged, ``CutShort``
    when it ends early, ``TooManyMembers`` past *members* of them - each
    once what was whole before it has been given."""
    held = bytearray()
    count = 0
    try:
        while True:
            count += 1
            if members is not None and count > members:
                raise TooManyMembers(f"more than {members} gzip members")
            d = zlib.decompressobj(31)
            take = min(FIRST, step)
            while not d.eof:
                data = d.unconsumed_tail
                if not data:
                    data = fh.read(take)
                    take = min(take * 2, step)
                    if not data:
                        raise CutShort("compressed data ends early")
                piece = d.decompress(data, out)
                if len(piece) < GATHER:
                    held += piece
                if held and (len(held) >= GATHER or len(piece) >= GATHER):
                    yield bytes(held)
                    held.clear()
                if len(piece) >= GATHER:
                    yield piece
            if d.unused_data:
                fh.seek(-len(d.unused_data), 1)
            head = fh.read(2)
            if head != MAGIC:
                break
            fh.seek(-2, 1)
    except zlib.error:
        if held:
            yield bytes(held)
        raise
    if held:
        yield bytes(held)
