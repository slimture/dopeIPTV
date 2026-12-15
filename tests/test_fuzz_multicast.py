"""Fuzzing what server mode's multicast relay reads (core/multicast.py,
tests/fuzz_util.py): a source's address for a channel - only a group of
the right shape is one - and each datagram a group sends, MPEG-TS as it
came or carried by RTP - whole transport stream packets, or nothing."""
from __future__ import annotations

import ipaddress
import random

from dopeiptv.core import multicast as mc
from tests import fuzz_util as fz

ADDRESSES = ["udp://@239.1.2.3:1234", "rtp://@232.0.0.9:5000/", "udp://239.255.0.1:5500",
             "udp://@[ff15::1:2]:1234", "rtp://@[ff3e::8000:1]:5000", "udp://192.168.1.7:1234",
             "udp://@224.0.0.251:5353", "http://239.1.2.3:1234/"]
TOKENS = ["udp://", "rtp://", "@", ":", "[", "]", "ff02::", "ff0e::", "224.0.0.", "239.",
          "65535", "0", "/", "?sources=", "%eth0", "user:pw@", "::ffff:"]


def _ts(n: int = 7) -> bytes:
    return (b"\x47\x01\x00\x10" + bytes(184)) * n


def _rtp(body: bytes, first: int = 0x80, more: bytes = b"") -> bytes:
    return bytes((first, 33)) + bytes(10) + more + body


DATAGRAMS = [_ts(), _rtp(_ts()), _rtp(_ts(), 0x82, bytes(8)),
             _rtp(_ts(), 0x90, b"\xbe\xde\x00\x01" + bytes(4)),
             _rtp(_ts() + bytes(3) + b"\x04", 0xA0), _rtp(_ts(1), 0xBF, bytes(60))]


def test_fuzz_group_address():
    """A source's address of any shape: a Group whose address is a
    multicast one outside the control groups, with a port - else None."""
    def make(rng: random.Random) -> str:
        return fz.mutate_text(rng, rng.choice(ADDRESSES), tokens=TOKENS, others=ADDRESSES)

    def check(url: str, out: object) -> str | None:
        if out is None:
            return None
        if not isinstance(out, mc.Group):
            return f"not a Group: {out!r}"
        ip = ipaddress.ip_address(out.ip)
        if not ip.is_multicast or not 0 < out.port < 65536 or out.six != (ip.version == 6):
            return f"not a group: {out!r}"
        if ip.version == 4 and ip in ipaddress.ip_network("224.0.0.0/24"):
            return f"a control group: {out!r}"
        return None
    fz.fuzz("multicast-group", mc.group_of, make, check=check, seeds=ADDRESSES + [None, ""])
    fz.linear(mc.group_of, lambda n: "udp://@" + "1" * n + ":1", 1000)


def test_fuzz_datagram():
    """A datagram of any bytes: what goes into the buffer is whole TS
    packets out of it, or nothing."""
    def make(rng: random.Random) -> bytes:
        return fz.mutate_bytes(rng, rng.choice(DATAGRAMS), tokens=[b"\x47", b"\x80", b"\xff"],
                               others=DATAGRAMS)

    def check(data: bytes, out: bytes) -> str | None:
        if not isinstance(out, bytes) or len(out) > len(data):
            return "more than it came with"
        if out and (len(out) % 188 or out[::188] != b"\x47" * (len(out) // 188)):
            return "not whole packets"
        if out and out not in data:
            return "bytes it did not carry"
        return None
    fz.fuzz("multicast-datagram", mc.payload, make, check=check, seeds=DATAGRAMS)
    fz.linear(mc.payload, lambda n: _rtp(_ts(n)), 2000)
