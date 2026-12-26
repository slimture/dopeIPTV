"""What an H.264 picture says of itself before its first frame (ITU-T H.264,
7.3.2.1.1: the sequence parameter set): its size, and whether it is sent as
half pictures. No Qt.

The player says a stream's codec, size and rate, not whether its frames are
whole. A picture in half pictures (an old 1080i channel) is H.264 like any
other, but a browser shows it with combs and an older Chromecast stutters or
refuses it, so who sends one on has to know.

* ``of_mp4`` - from an MP4's opening (``avcC``);
* ``of_ts`` - from a transport stream's first bytes (``Finder``).

Everything here is read as from outside: bounded, and None for what cannot
be read.
"""
from __future__ import annotations

from typing import NamedTuple

#: A parameter set longer than this is nobody's.
_SPS_MAX = 1024
_HIGH = frozenset({100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135})


class Head(NamedTuple):
    width: int
    height: int
    #: Half pictures may come in it (frame_mbs_only_flag is 0).
    interlaced: bool


class _Bits:
    def __init__(self, data: bytes) -> None:
        self._n, self._left = int.from_bytes(data, "big"), len(data) * 8

    def take(self, count: int) -> int:
        self._left -= count
        if self._left < 0:
            raise ValueError("too short")
        return self._n >> self._left & (1 << count) - 1

    def ue(self) -> int:
        zeros = 0
        while not self.take(1):
            zeros += 1
            if zeros > 31:
                raise ValueError("no such number")
        return (1 << zeros) - 1 + (self.take(zeros) if zeros else 0)

    def se(self) -> int:
        n = self.ue()
        return (n + 1) // 2 if n & 1 else -(n // 2)


def _scaling(bits: _Bits, count: int) -> None:
    last = following = 8
    for _ in range(count):
        if following:
            following = (last + bits.se()) % 256
        last = following or last


def of_sps(unit: bytes) -> Head | None:
    """What the parameter set *unit* (its header byte first) says."""
    if len(unit) < 5 or unit[0] & 31 != 7:
        return None
    # The three-byte escapes out (7.4.1).
    raw = unit[1:_SPS_MAX].replace(b"\0\0\3", b"\0\0")
    try:
        bits = _Bits(raw)
        profile = bits.take(8)
        bits.take(16)
        bits.ue()
        chroma = 1
        if profile in _HIGH:
            chroma = bits.ue()
            if chroma == 3:
                bits.take(1)
            bits.ue()
            bits.ue()
            bits.take(1)
            if bits.take(1):
                for i in range(12 if chroma == 3 else 8):
                    if bits.take(1):
                        _scaling(bits, 16 if i < 6 else 64)
        bits.ue()
        order = bits.ue()
        if order == 0:
            bits.ue()
        elif order == 1:
            bits.take(1)
            bits.se()
            bits.se()
            for _ in range(min(bits.ue(), 255)):
                bits.se()
        bits.ue()
        bits.take(1)
        width, units = (bits.ue() + 1) * 16, bits.ue() + 1
        whole = bits.take(1)
        if not whole:
            bits.take(1)
        height = units * 16 * (2 - whole)
        bits.take(1)
        if bits.take(1):
            left, right, top, bottom = bits.ue(), bits.ue(), bits.ue(), bits.ue()
            across = 2 if chroma in (1, 2) else 1
            down = (2 if chroma == 1 else 1) * (2 - whole)
            width, height = width - across * (left + right), height - down * (top + bottom)
    except ValueError:
        return None
    if not (0 < width <= 16384 and 0 < height <= 16384):
        return None
    return Head(width, height, not whole)


def of_mp4(opening: bytes) -> Head | None:
    """The same from an MP4's opening, None for another picture or none."""
    at = opening.find(b"avcC")
    if at < 0 or len(opening) < at + 13 or not opening[at + 9] & 31:
        return None
    size = int.from_bytes(opening[at + 10:at + 12], "big")
    return of_sps(opening[at + 12:at + 12 + size])


class Finder:
    """The first parameter set in a transport stream, *feed* by *feed*: the
    payload of the picture's packets alone, a little of it kept."""

    def __init__(self) -> None:
        self.head: Head | None = None
        self._held: dict[int, bytearray] = {}
        self._rest = b""

    def feed(self, data: bytes) -> Head | None:
        if self.head is not None:
            return self.head
        data = self._rest + data
        at = 0
        while at + 188 <= len(data):
            if data[at] != 0x47:
                at = data.find(b"\x47", at + 1)
                if at < 0:
                    at = len(data)
                    break
                continue
            self._packet(data[at:at + 188])
            if self.head is not None:
                return self.head
            at += 188
        self._rest = data[at:]
        return None

    def _packet(self, p: bytes) -> None:
        if not p[3] & 0x10 or p[3] & 0xC0:
            return                              # nothing in it, or scrambled
        body = p[5 + p[4]:] if p[3] & 0x20 else p[4:]
        pid = (p[1] & 0x1F) << 8 | p[2]
        if p[1] & 0x40:
            if body[:3] != b"\0\0\1" or len(body) < 9 or body[3] & 0xF0 != 0xE0:
                self._held.pop(pid, None)
                return
            self._look(pid)
            self._held[pid] = bytearray(body[9 + body[8]:])
        elif pid in self._held:
            self._held[pid] += body
        else:
            return
        if len(self._held[pid]) > 2 * _SPS_MAX:
            self._look(pid)
            self._held.pop(pid, None)           # it stands first in a frame or not at all

    def _look(self, pid: int) -> None:
        held = bytes(self._held.get(pid, b""))
        at = held.find(b"\0\0\1")
        while at >= 0:
            end = held.find(b"\0\0\1", at + 3)
            unit = held[at + 3:end if end >= 0 else len(held)]
            if unit[:1] and unit[0] & 31 == 7 and end >= 0:
                self.head = self.head or of_sps(unit.rstrip(b"\0"))
            at = end
