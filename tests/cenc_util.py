"""CENC ('cenc', AES-CTR, whole samples) for the fragmented MP4 a DASH
stream is made of, for tests/test_decrypt_here.py: FFmpeg 6.1's encrypting
writer makes what no FFmpeg reads back, so the test encrypts its own stream.
openssl gives the key stream; standard library otherwise."""
from __future__ import annotations

import os
import struct
import subprocess

_CONTAINERS = {b"moov": 0, b"trak": 0, b"mdia": 0, b"minf": 0, b"stbl": 0, b"stsd": 8,
               b"avc1": 78, b"mp4a": 28, b"moof": 0, b"traf": 0, b"sinf": 0, b"schi": 0}


def _parse(data: bytes) -> list:
    out, i = [], 0
    while i + 8 <= len(data):
        size, typ = struct.unpack(">I4s", data[i:i + 8])
        body = data[i + 8:i + size]
        if typ in _CONTAINERS:
            n = _CONTAINERS[typ]
            out.append([typ, body[:n], _parse(body[n:])])
        else:
            out.append([typ, body, None])
        i += size
    return out


def _build(nodes: list) -> bytes:
    out = b""
    for typ, pre, kids in nodes:
        body = pre + (_build(kids) if kids is not None else b"")
        out += struct.pack(">I", 8 + len(body)) + typ + body
    return out


def _find(nodes: list, typ: bytes) -> list:
    return next(n for n in nodes if n[0] == typ)


def _keystream(key: str, iv: int, length: int) -> bytes:
    return subprocess.run(["openssl", "enc", "-aes-128-ctr", "-K", key, "-iv", f"{iv:032x}",
                           "-nosalt"], input=bytes(length), capture_output=True,
                          check=True, timeout=30).stdout


def protect_init(data: bytes, kid: str) -> bytes:
    """An init segment with every track marked encrypted under *kid*."""
    nodes = _parse(data)
    for trak in (n for n in _find(nodes, b"moov")[2] if n[0] == b"trak"):
        stbl = _find(_find(_find(trak[2], b"mdia")[2], b"minf")[2], b"stbl")
        entry = _find(stbl[2], b"stsd")[2][0]
        fmt = entry[0]
        entry[0] = {b"avc1": b"encv", b"mp4a": b"enca"}[fmt]
        tenc = b"\0\0\0\0" + b"\0\0" + b"\x01\x10" + bytes.fromhex(kid)
        entry[2].append([b"sinf", b"", [[b"frma", fmt, None],
                                        [b"schm", b"\0\0\0\0cenc" + struct.pack(">I", 0x10000), None],
                                        [b"schi", b"", [[b"tenc", tenc, None]]]]])
    return _build(nodes)


def _samples(traf: list) -> tuple[list, int | None, list[int]]:
    """A track fragment's trun, where its data offset is in it, its sizes."""
    tfhd = _find(traf[2], b"tfhd")[1]
    flags = struct.unpack(">I", tfhd[:4])[0] & 0xFFFFFF
    at, default_size = 8, 0
    for bit, width in ((0x1, 8), (0x2, 4), (0x8, 4)):
        at += width if flags & bit else 0
    if flags & 0x10:
        default_size = struct.unpack(">I", tfhd[at:at + 4])[0]
    trun = _find(traf[2], b"trun")
    body = trun[1]
    tflags = struct.unpack(">I", body[:4])[0] & 0xFFFFFF
    count = struct.unpack(">I", body[4:8])[0]
    pos = 8
    offset_at = pos if tflags & 0x1 else None
    pos += (4 if tflags & 0x1 else 0) + (4 if tflags & 0x4 else 0)
    sizes = []
    for _ in range(count):
        pos += 4 if tflags & 0x100 else 0
        if tflags & 0x200:
            sizes.append(struct.unpack(">I", body[pos:pos + 4])[0])
            pos += 4
        else:
            sizes.append(default_size)
        pos += (4 if tflags & 0x400 else 0) + (4 if tflags & 0x800 else 0)
    return trun, offset_at, sizes


def protect_segment(data: bytes, key: str) -> bytes:
    """A media segment with every track's samples encrypted (one IV each,
    in a senc box per track fragment) and its offsets moved for them."""
    nodes = _parse(data)
    moof = _find(nodes, b"moof")
    mdat = _find(nodes, b"mdat")
    payload = bytearray(mdat[1])
    moof_size = len(_build([moof]))
    trafs = [n for n in moof[2] if n[0] == b"traf"]
    grow, fixes = 0, []
    for traf in trafs:
        trun, offset_at, sizes = _samples(traf)
        offset = struct.unpack(">i", trun[1][offset_at:offset_at + 4])[0]
        at = offset - moof_size - 8               # mdat right after moof: its payload
        base = int.from_bytes(os.urandom(8) + bytes(8), "big")
        blocks = [(s + 15) // 16 for s in sizes]
        stream = _keystream(key, base, 16 * sum(blocks))
        ivs, done = [], 0
        for size, n in zip(sizes, blocks, strict=True):
            ivs.append((base + done).to_bytes(16, "big"))
            part = stream[16 * done:16 * done + size]
            plain = int.from_bytes(payload[at:at + size], "big")
            payload[at:at + size] = (plain ^ int.from_bytes(part, "big")).to_bytes(size, "big")
            at += size
            done += n
        senc = b"\0\0\0\0" + struct.pack(">I", len(sizes)) + b"".join(ivs)
        traf[2].append([b"senc", senc, None])
        grow += 8 + len(senc)
        fixes.append((trun, offset_at))
    mdat[1] = bytes(payload)
    for trun, offset_at in fixes:
        body = bytearray(trun[1])
        old = struct.unpack(">i", body[offset_at:offset_at + 4])[0]
        body[offset_at:offset_at + 4] = struct.pack(">i", old + grow)
        trun[1] = bytes(body)
    for node in nodes:
        if node[0] == b"sidx":
            sidx = bytearray(node[1])
            first = 4 + 8 + (8 if sidx[0] == 0 else 16) + 4
            word = struct.unpack(">I", sidx[first:first + 4])[0]
            sidx[first:first + 4] = struct.pack(">I", (word & 0x80000000) | ((word & 0x7FFFFFFF) + grow))
            node[1] = bytes(sidx)
    return _build(nodes)


def protect(folder: str, kid: str, key: str) -> None:
    """Every fragmented MP4 under *folder* encrypted in place: an init
    segment (moov) marked, a media segment (moof) encrypted."""
    for here, _dirs, names in os.walk(folder):
        for name in names:
            path = os.path.join(here, name)
            with open(path, "rb") as fh:
                data = fh.read()
            kinds = {n[0] for n in _parse(data)} if name.endswith((".mp4", ".m4s")) else set()
            if b"moov" in kinds:
                data = protect_init(data, kid)
            elif b"moof" in kinds:
                data = protect_segment(data, key)
            else:
                continue
            with open(path, "wb") as fh:
                fh.write(data)
