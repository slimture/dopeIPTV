"""The server name (SNI) a TLS ClientHello asks for, read before the
handshake answers (docs/design/remote-access.md, section 3): the home
server's API takes a connection from outside only under a hidden name that
paired devices alone know, and closes one without it before its certificate
is sent - a scan of the internet sees a port that closes.

Read as from outside: the bytes peeked from a socket, the first records of
the handshake only, at most ``MAX_BYTES``; every length checked against
what is there before it is used; no recursion; nothing raises but
``Incomplete`` (more bytes may still come). No Qt."""
from __future__ import annotations

#: What is peeked at most: a ClientHello with a post-quantum key share is
#: about 1.8 KB; a larger one is no client of ours.
MAX_BYTES = 16384
#: A name's longest (DNS's 253) - a longer one is no hidden name.
NAME_MAX = 253

_HANDSHAKE = 0x16
_CLIENT_HELLO = 0x01
_SNI = 0x0000
_HOST_NAME = 0x00


class Incomplete(Exception):
    """The ClientHello is not all there yet - peek again once more came."""


def _handshake_bytes(data: bytes) -> bytes:
    """The handshake messages the TLS records at the head of *data* carry,
    joined; Incomplete while the first message's length is not covered."""
    out = bytearray()
    at = 0
    need: int | None = None
    while True:
        if need is not None and len(out) >= need:
            return bytes(out)
        if len(data) - at < 5:
            raise Incomplete
        kind, major, length = data[at], data[at + 1], int.from_bytes(data[at + 3:at + 5], "big")
        if kind != _HANDSHAKE or major != 3 or length == 0 or length > 16384 + 2048:
            raise ValueError("not a TLS handshake record")
        if len(data) - at - 5 < length:
            raise Incomplete
        out += data[at + 5:at + 5 + length]
        at += 5 + length
        if need is None and len(out) >= 4:
            if out[0] != _CLIENT_HELLO:
                raise ValueError("not a ClientHello")
            need = 4 + int.from_bytes(out[1:4], "big")
            if need > MAX_BYTES:
                raise ValueError("too long a ClientHello")


def server_name(data: bytes) -> str | None:
    """The host name *data* - a ClientHello's first bytes - asks for, in
    lower case; None for no name, a malformed hello or anything that is
    not one. Incomplete while it may still come whole (within MAX_BYTES)."""
    if len(data) > MAX_BYTES:
        data = data[:MAX_BYTES]
    try:
        msg = _handshake_bytes(data)
    except Incomplete:
        if len(data) >= MAX_BYTES:
            return None
        raise
    except ValueError:
        return None
    end = 4 + int.from_bytes(msg[1:4], "big")
    at = 4 + 2 + 32                         # type and length, version, random
    try:
        at = _skip(msg, at, 1, end)         # session id
        at = _skip(msg, at, 2, end)         # cipher suites
        at = _skip(msg, at, 1, end)         # compression methods
        if at == end:
            return None                     # no extensions at all
        ext_end = at + 2 + _length(msg, at, 2, end)
        if ext_end > end:
            return None
        at += 2
        while at + 4 <= ext_end:
            kind = int.from_bytes(msg[at:at + 2], "big")
            size = int.from_bytes(msg[at + 2:at + 4], "big")
            body = at + 4
            if body + size > ext_end:
                return None
            if kind == _SNI:
                return _name_in(msg[body:body + size])
            at = body + size
    except ValueError:
        return None
    return None


def _length(msg: bytes, at: int, width: int, end: int) -> int:
    if at + width > end:
        raise ValueError("cut short")
    return int.from_bytes(msg[at:at + width], "big")


def _skip(msg: bytes, at: int, width: int, end: int) -> int:
    nxt = at + width + _length(msg, at, width, end)
    if nxt > end:
        raise ValueError("cut short")
    return nxt


def _name_in(ext: bytes) -> str | None:
    """The host name in a server_name extension's body: its first
    host_name entry, printable ASCII, at most NAME_MAX; else None."""
    if len(ext) < 2:
        return None
    end = 2 + int.from_bytes(ext[0:2], "big")
    if end > len(ext):
        return None
    at = 2
    while at + 3 <= end:
        kind = ext[at]
        size = int.from_bytes(ext[at + 1:at + 3], "big")
        if at + 3 + size > end:
            return None
        if kind == _HOST_NAME:
            raw = ext[at + 3:at + 3 + size]
            if not 0 < len(raw) <= NAME_MAX or any(b < 0x21 or b > 0x7E for b in raw):
                return None
            return raw.decode("ascii").lower()
        at += 3 + size
    return None
