#!/usr/bin/env python3
"""The Windows icon (.ico) out of the app's PNG, by the standard library alone.

    python tools/make_ico.py packaging/icons/windows-256.png packaging/dopeIPTV.ico

The Windows build drew it with Pillow, which then followed python-mpv into
the package although the app never uses it: a library to keep free of known
vulnerabilities for one picture at build time. Each size is the mean of the
source's pixels under it, their colour weighed by how opaque they are, kept
in the .ico as a PNG (Windows Vista and later).
"""
from __future__ import annotations

import struct
import sys
import zlib

SIZES = (16, 24, 32, 48, 64, 128, 256)
_MAGIC = b"\x89PNG\r\n\x1a\n"


def read_png(data: bytes) -> tuple[int, int, bytes]:
    """(width, height, RGBA) of an 8-bit RGB or RGBA PNG, not interlaced."""
    if data[:8] != _MAGIC:
        raise ValueError("not a PNG")
    pos, packed, head = 8, b"", None
    while pos + 8 <= len(data):
        n, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + n]
        if kind == b"IHDR":
            head = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            packed += body
        pos += 12 + n
    if head is None or head[2] != 8 or head[3] not in (2, 6) or head[6]:
        raise ValueError("want an 8-bit RGB or RGBA PNG, not interlaced")
    w, h, bpp = head[0], head[1], 4 if head[3] == 6 else 3
    raw, stride = zlib.decompress(packed), w * bpp
    if len(raw) != h * (stride + 1):
        raise ValueError("a PNG cut short")
    rows, before = [], bytearray(stride)
    for y in range(h):
        at = y * (stride + 1)
        how, row = raw[at], bytearray(raw[at + 1:at + 1 + stride])
        for i in range(stride):
            a = row[i - bpp] if i >= bpp else 0
            b = before[i]
            c = before[i - bpp] if i >= bpp else 0
            if how == 1:
                add = a
            elif how == 2:
                add = b
            elif how == 3:
                add = (a + b) // 2
            elif how == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                add = a if pa <= pb and pa <= pc else b if pb <= pc else c
            else:
                add = 0
            row[i] = (row[i] + add) & 255
        rows.append(row)
        before = row
    if bpp == 4:
        return w, h, b"".join(rows)
    return w, h, b"".join(bytes(r[x:x + 3]) + b"\xff" for r in rows for x in range(0, stride, 3))


def _spans(src: int, dst: int) -> list[list[tuple[int, float]]]:
    """For each of *dst* pixels, the *src* pixels under it and how much of each."""
    out = []
    for i in range(dst):
        lo, hi = i * src / dst, (i + 1) * src / dst
        out.append([(k, min(hi, k + 1) - max(lo, k)) for k in range(int(lo), src)
                    if k < hi and min(hi, k + 1) > max(lo, k)])
    return out


def shrink(w: int, h: int, px: bytes, size: int) -> bytes:
    """*px* (RGBA) at *size* x *size*."""
    if (w, h) == (size, size):
        return px
    out = bytearray()
    across = _spans(w, size)
    for down in _spans(h, size):
        for over in across:
            r = g = b = alpha = area = 0.0
            for y, wy in down:
                for x, wx in over:
                    at, part = 4 * (y * w + x), wy * wx
                    a = px[at + 3] * part
                    r, g, b = r + px[at] * a, g + px[at + 1] * a, b + px[at + 2] * a
                    alpha, area = alpha + a, area + part
            if alpha:
                out += bytes((round(r / alpha), round(g / alpha), round(b / alpha),
                              round(alpha / area)))
            else:
                out += b"\0\0\0\0"
    return bytes(out)


def write_png(size: int, px: bytes) -> bytes:
    def chunk(kind: bytes, body: bytes) -> bytes:
        return (struct.pack(">I", len(body)) + kind + body
                + struct.pack(">I", zlib.crc32(kind + body)))
    rows = b"".join(b"\0" + px[y * size * 4:(y + 1) * size * 4] for y in range(size))
    return (_MAGIC + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))


def make_ico(png: bytes) -> bytes:
    w, h, px = read_png(png)
    if w != h or w < max(SIZES):
        raise ValueError(f"want a square picture of {max(SIZES)} pixels or more")
    pics = [write_png(s, shrink(w, h, px, s)) for s in SIZES]
    head, at = struct.pack("<HHH", 0, 1, len(pics)), 6 + 16 * len(pics)
    for size, pic in zip(SIZES, pics, strict=True):
        head += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(pic), at)
        at += len(pic)
    return head + b"".join(pics)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    with open(argv[0], "rb") as f:
        ico = make_ico(f.read())
    with open(argv[1], "wb") as f:
        f.write(ico)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
