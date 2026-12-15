"""Server mode's own multicast relay, no Qt: a channel a source lists as a
multicast group (``udp://@239.1.2.3:1234``, ``rtp://@239.1.2.3:5000`` - an
operator's IPTV on the home network) read by the server itself and handed
to the devices at home as the restream hands every channel, MPEG-TS over
HTTP (services/home_server.py: its ``_ingest_of``, ``_check`` and
``_stream``) - a udpxy of its own.

* **Only a group** (``group_of``): the address as such a playlist writes
  it - udp or rtp, an IPv4 group in 224.0.0.0/4 or an IPv6 one in ff00::/8,
  its port, nothing else (no login, path, query or source to filter by);
  never 224.0.0.0/24, the local network's own control groups (mDNS, the
  routers'), nor an IPv6 group of the interface's or the link's own scope.
  A unicast ``udp://`` address is no group and is never read here, from a
  source on the internet or anywhere else. The address came through the
  source's client, judged as every stream address is
  (core/stream_address.py) - this is the narrower rule on top.
* **Joined on this computer** (``join``): one socket per channel, bound to
  the group and its port where the system lets it (Windows binds no group
  address: any address there), on Linux hearing only the groups it joined
  itself (IP_MULTICAST_ALL off), the membership asked of the system's
  route to the group - the interface the person's own player would join
  it on. Nothing is sent: the system's IGMP or MLD report is the join, and
  closing the socket leaves the group. No program is started and no
  argument handed over.
* **Read as a provider's answer** (``Reader``, ``open_group``: an Ingest's
  opener, core/dvr_ingest.py): each datagram MPEG-TS as it came or RTP
  carrying it, its header taken off (``payload``: RFC 3550's CSRC list,
  extension and padding) - anything that is not whole transport stream
  packets dropped; datagrams gathered up to the size asked or GATHER_S. A
  group silent past the Ingest's connect timeout at first, its read
  timeout after, is a failed try (TimeoutError) - asked again as a
  dropped connection is. ``close`` from another thread lets the socket -
  the membership - go at once, or as the read under way ends, within
  POLL_S: a read with a timeout is woken by nothing else.

The restream's session is the one membership: every device that watches
the channel reads its buffer, and the group is left with the session -
after the restream's GRACE once the last viewer went.
"""
from __future__ import annotations

import ipaddress
import re
import socket
import struct
import sys
import threading
import time
from typing import Any, Iterator, NamedTuple

#: Seconds a read waits before it looks whether it was closed.
POLL_S = 0.25
#: Datagrams gathered at most this long into one chunk for the buffer.
GATHER_S = 0.05
#: What a datagram can be at most.
DATAGRAM_MAX = 65536
#: The socket's receive buffer asked for: a few hundred milliseconds of an
#: HD channel, so a busy moment loses nothing. The system may give less.
RCVBUF = 4 * 1024 * 1024
#: Waits when the Ingest names none: for the first datagram, then silence.
FIRST_S, SILENCE_S = 10.0, 20.0

TS_PACKET = 188
_SYNC = 0x47

#: Linux's IP_MULTICAST_ALL and IPV6_MULTICAST_ALL (linux/in.h, in6.h).
_IP_MULTICAST_ALL, _IPV6_MULTICAST_ALL = 49, 29

_GROUP = re.compile(
    r"(?i:udp|rtp)://@?(?:(?P<v4>[0-9]{1,3}(?:\.[0-9]{1,3}){3})|\[(?P<v6>[0-9A-Fa-f:]{2,39})\])"
    r":(?P<port>[0-9]{1,5})/?")
_CONTROL4 = ipaddress.ip_network("224.0.0.0/24")


class Group(NamedTuple):
    ip: str
    port: int
    six: bool


def group_of(url: object) -> Group | None:
    """The multicast group *url* names, else None - see the module's
    docstring for what counts."""
    if not isinstance(url, str) or len(url) > 80:
        return None
    m = _GROUP.fullmatch(url)
    if m is None:
        return None
    port = int(m.group("port"))
    if not 0 < port < 65536:
        return None
    try:
        ip = ipaddress.ip_address(m.group("v4") or m.group("v6") or "")
    except ValueError:
        return None
    if not ip.is_multicast:
        return None
    if ip.version == 4:
        if ip in _CONTROL4:
            return None
    elif not 3 <= ip.packed[1] & 0x0F <= 0x0E:
        return None
    return Group(str(ip), port, ip.version == 6)


def _is_ts(data: bytes) -> bool:
    n = len(data)
    return bool(n) and n % TS_PACKET == 0 and data[::TS_PACKET] == bytes((_SYNC,)) * (n // TS_PACKET)


def payload(data: bytes) -> bytes:
    """The transport stream packets *data*, one datagram, carries - as it
    came, or RTP's (RFC 3550) without its header - else b""."""
    data = bytes(data)
    if _is_ts(data):
        return data
    if len(data) < 12 or data[0] >> 6 != 2:
        return b""
    start = 12 + 4 * (data[0] & 0x0F)
    end = len(data)
    if data[0] & 0x20:
        end -= data[-1]
    if data[0] & 0x10:
        if start + 4 > end:
            return b""
        start += 4 + 4 * int.from_bytes(data[start + 2:start + 4], "big")
    if start >= end:
        return b""
    body = data[start:end]
    return body if _is_ts(body) else b""


def _own_groups_only(s: socket.socket, level: int, option: int) -> None:
    """Linux: hear only the groups this socket joined (one bound to any
    address hears every group any socket joined, by default)."""
    try:
        s.setsockopt(level, option, 0)
    except OSError:
        pass


def join(group: Group) -> socket.socket:
    """A socket that has joined *group* - see the module's docstring.
    OSError when the system will not."""
    family = socket.AF_INET6 if group.six else socket.AF_INET
    s = socket.socket(family, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        reuse_port = getattr(socket, "SO_REUSEPORT", None)
        if reuse_port is not None:
            try:
                s.setsockopt(socket.SOL_SOCKET, reuse_port, 1)
            except OSError:
                pass
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, RCVBUF)
        except OSError:
            pass
        linux = sys.platform.startswith("linux")
        if group.six:
            s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            if linux:
                _own_groups_only(s, socket.IPPROTO_IPV6, _IPV6_MULTICAST_ALL)
            level = socket.IPPROTO_IPV6
            option = socket.IPV6_JOIN_GROUP
            mreq = socket.inet_pton(socket.AF_INET6, group.ip) + struct.pack("@I", 0)
            anywhere = "::"
        else:
            if linux:
                _own_groups_only(s, socket.IPPROTO_IP, _IP_MULTICAST_ALL)
            level, option = socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP
            mreq = socket.inet_aton(group.ip) + socket.inet_aton("0.0.0.0")
            anywhere = ""
        try:
            s.bind((group.ip, group.port))
        except OSError:
            s.bind((anywhere, group.port))
        s.setsockopt(level, option, mreq)
        s.settimeout(POLL_S)
    except BaseException:
        s.close()
        raise
    return s


class Reader:
    """A joined group as the Ingest reads a provider's answer
    (``raise_for_status``, ``iter_content``, ``close``; no ``raw``)."""

    raw = None

    def __init__(self, sock: socket.socket, first: float = FIRST_S,
                 silence: float = SILENCE_S) -> None:
        self.headers = {"Content-Type": "video/mp2t"}
        self._sock = sock
        self._first = first
        self._silence = silence
        self._lock = threading.Lock()
        self._closed = False
        self._in_recv = False

    def raise_for_status(self) -> None:
        return None

    def iter_content(self, size: int) -> Iterator[bytes]:
        view = memoryview(bytearray(DATAGRAM_MAX))
        out = bytearray()
        last = time.monotonic()
        wait = self._first
        since = 0.0
        while True:
            n = self._recv(view)
            if n is None:
                break
            now = time.monotonic()
            body = payload(bytes(view[:n])) if n else b""
            if body:
                if not out:
                    since = now
                out += body
                last, wait = now, self._silence
            if out and (len(out) >= size or now - since >= GATHER_S):
                yield bytes(out)
                out.clear()
            elif not out and now - last > wait:
                raise TimeoutError(f"nothing from the multicast group for {wait:.0f} s")
        if out:
            yield bytes(out)

    def _recv(self, view: memoryview) -> int | None:
        """One datagram into *view*: its size, 0 for none within POLL_S,
        None once closed (the socket let go here when it was closed while
        this read waited)."""
        with self._lock:
            if self._closed:
                return None
            self._in_recv = True
        try:
            return self._sock.recv_into(view)
        except TimeoutError:
            return 0
        except OSError:
            with self._lock:
                if self._closed:
                    return None
            raise
        finally:
            with self._lock:
                self._in_recv = False
                closed = self._closed
            if closed:
                self._sock.close()

    def close(self) -> None:
        """Leave the group: at once when nothing reads, else as the read
        under way ends (``_recv``). Any thread, any number of times."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            reading = self._in_recv
        if not reading:
            self._sock.close()

    @property
    def closed(self) -> bool:
        return self._closed


def _waits(timeout: Any) -> tuple[float, float]:
    if isinstance(timeout, tuple) and len(timeout) == 2:
        return float(timeout[0]), float(timeout[1])
    if isinstance(timeout, (int, float)) and timeout > 0:
        return float(timeout), float(timeout)
    return FIRST_S, SILENCE_S


def open_group(url: str, timeout: Any = None, **_kw: Any) -> Reader:
    """An Ingest's opener (core/dvr_ingest.py) for a multicast group: the
    group joined, its datagrams as the answer. NotAStream for an address
    that is no group (``group_of``) - never read."""
    group = group_of(url)
    if group is None:
        from .dvr_ingest import NotAStream
        raise NotAStream("no multicast group")
    first, silence = _waits(timeout)
    return Reader(join(group), first, silence)
