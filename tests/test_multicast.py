"""Server mode's own multicast relay (core/multicast.py; services/home_server.py
and services/server_sessions.py serve it): only a multicast group is read -
never a unicast udp:// address -, RTP's header taken off, the channel served
to a device at home as the restream serves every channel (MPEG-TS over
HTTP, its http address in the playlist and the lineup and never the
group's), refused to a device away - the API's devices from the internet
and WireGuard's door alike - and the group left with the restream's
session once the last viewer went.

The feed: a loopback UDP socket a sender fills stands in for the joined
group (``Feed``, put in place of ``multicast.join``), so these run on any
machine; ``test_a_real_group_is_joined_read_and_left`` joins a real group
on this computer and is skipped where the system has no multicast route."""
from __future__ import annotations

import json
import random
import socket
import sys
import threading
import time
import urllib.error

import pytest

from dopeiptv.core import home_gate
from dopeiptv.core import multicast as mc
from dopeiptv.core import wireguard as wg
from dopeiptv.core.dvr_ingest import wait_until
from dopeiptv.services import home_server as hs
from dopeiptv.services import wg_keeper
from tests.test_server_mode import TOKEN, FakeClient, _get, _serving, provider  # noqa: F401

GROUP = "udp://@239.255.7.7:5500"
RTP_GROUP = "rtp://@239.255.7.8:5502"


def _ts(seq: int, n: int = 7) -> bytes:
    return b"".join(b"\x47\x01\x00" + bytes((0x10 | (seq + i) & 0x0F,)) + bytes(184)
                    for i in range(n))


def _rtp(body: bytes, seq: int, csrc: int = 0, ext: bytes = b"", pad: int = 0) -> bytes:
    first = 0x80 | (0x10 if ext else 0) | (0x20 if pad else 0) | csrc
    head = bytes((first, 33)) + (seq & 0xFFFF).to_bytes(2, "big") + bytes(8) + bytes(4 * csrc)
    if ext:
        head += b"\xbe\xde" + (len(ext) // 4).to_bytes(2, "big") + ext
    tail = bytes(pad - 1) + bytes((pad,)) if pad else b""
    return head + body + tail


# -- what is a group ------------------------------------------------------------------------

@pytest.mark.parametrize("url, want", [
    ("udp://@239.1.2.3:1234", ("239.1.2.3", 1234, False)),
    ("udp://239.1.2.3:1234", ("239.1.2.3", 1234, False)),
    ("RTP://@232.0.0.9:5000/", ("232.0.0.9", 5000, False)),
    ("udp://@224.0.1.40:1", ("224.0.1.40", 1, False)),
    ("udp://@[ff15::1:2]:1234", ("ff15::1:2", 1234, True)),
    ("rtp://@[FF3E::8000:1]:5000", ("ff3e::8000:1", 5000, True)),
])
def test_a_group_with_its_port_is_one(url, want):
    assert mc.group_of(url) == mc.Group(*want)


@pytest.mark.parametrize("url", [
    "udp://192.168.1.7:1234",           # unicast at home
    "udp://@8.8.8.8:53",                # unicast on the internet
    "udp://@127.0.0.1:1234", "udp://@0.0.0.0:1234", "udp://@255.255.255.255:1234",
    "udp://@224.0.0.251:5353",          # mDNS: the local network's control block
    "udp://@224.0.0.1:1234",
    "udp://@[ff02::fb]:5353",           # the link's own scope
    "udp://@[ff01::1]:1234", "udp://@[ff00::1]:1234", "udp://@[ff0f::1]:1234",
    "udp://@[2001:db8::1]:1234", "udp://@[::ffff:239.1.2.3]:1234",
    "udp://@239.1.2.3", "udp://@239.1.2.3:0", "udp://@239.1.2.3:65536", "udp://@239.1.2.3:99999",
    "udp://@239.01.2.3:1234", "udp://@239.1.2.256:1234",
    "udp://user:pw@239.1.2.3:1234", "udp://10.0.0.1@232.1.1.1:1234",
    "udp://@239.1.2.3:1234?sources=10.0.0.1", "udp://@239.1.2.3:1234/x",
    "udp://@239.1.2.3:1234#f", "udp://@[ff15::1%eth0]:1234", "udp://@ff15::1:1234",
    "http://239.1.2.3:1234/", "rtsp://@239.1.2.3:554", "udplite://@239.1.2.3:1234",
    "udp://@239.1.2.3:1234 ", "", None, 5, "udp://@" + "1" * 200,
])
def test_anything_else_is_none(url):
    assert mc.group_of(url) is None


def test_transport_stream_as_it_came_or_without_its_rtp_header():
    ts = _ts(0)
    assert mc.payload(ts) == ts
    assert mc.payload(_rtp(ts, 1)) == ts
    assert mc.payload(_rtp(ts, 2, csrc=3)) == ts
    assert mc.payload(_rtp(ts, 3, ext=b"\x10\x22\x00\x00")) == ts
    assert mc.payload(_rtp(ts, 4, csrc=1, ext=bytes(8), pad=4)) == ts
    for junk in (b"", b"\x47", ts[:-1], ts + b"\x00", b"x" * 188 * 7, _rtp(b"x" * 188, 5),
                 _rtp(ts, 6)[:11], _rtp(ts, 7, pad=200)[:-150], bytes((0x90,)) + bytes(11),
                 b"\x40" + ts[1:]):
        assert mc.payload(junk) == b"", junk[:16]


# -- the reader -----------------------------------------------------------------------------

class Feed:
    """``multicast.join`` as the tests have it: a loopback UDP socket a
    sender fills with *make(seq)*'s datagrams while it is open."""

    def __init__(self, make=_ts) -> None:
        self.make = make
        self.joined: list[tuple[mc.Group, socket.socket]] = []

    def join(self, group: mc.Group) -> socket.socket:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind(("127.0.0.1", 0))
        s.settimeout(mc.POLL_S)
        self.joined.append((group, s))
        threading.Thread(target=self._send, args=(s,), daemon=True).start()
        return s

    def _send(self, s: socket.socket) -> None:
        addr = s.getsockname()
        tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        seq = 0
        try:
            while s.fileno() != -1:
                for _ in range(8):
                    tx.sendto(self.make(seq), addr)
                    seq += 1
                time.sleep(0.004)
        except OSError:
            pass
        finally:
            tx.close()

    def left(self) -> bool:
        return bool(self.joined) and all(s.fileno() == -1 for _g, s in self.joined)


def test_the_reader_gathers_datagrams_and_lets_the_group_go_on_close():
    feed = Feed(lambda seq: _rtp(_ts(seq), seq))
    r = mc.Reader(feed.join(mc.Group("239.255.7.7", 5500, False)), 2.0, 2.0)
    assert r.headers["Content-Type"] == "video/mp2t" and r.raw is None
    r.raise_for_status()
    chunks = r.iter_content(64 * 1024)
    data = next(chunks)
    assert len(data) % 188 == 0 and data[::188] == b"\x47" * (len(data) // 188)
    threading.Timer(0.2, r.close).start()
    began = time.monotonic()
    for _chunk in chunks:
        pass
    assert time.monotonic() - began < 2.0 and feed.left()
    r.close()                                   # again: nothing
    assert r.closed


def test_a_silent_group_is_a_failed_try():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    s.settimeout(0.05)
    r = mc.Reader(s, 0.3, 0.3)
    began = time.monotonic()
    with pytest.raises(TimeoutError):
        next(r.iter_content(1000))
    assert time.monotonic() - began < 2.0
    r.close()
    assert s.fileno() == -1


def test_no_group_is_never_joined(monkeypatch):
    from dopeiptv.core.dvr_ingest import NotAStream
    asked = []
    monkeypatch.setattr(mc, "join", lambda g: asked.append(g))
    for url in ("udp://192.168.1.7:1234", "udp://@224.0.0.251:5353", "http://x/1.ts"):
        with pytest.raises(NotAStream):
            mc.open_group(url, timeout=(1.0, 1.0))
    assert not asked


def _igmp_has(ip: str) -> bool:
    word = "%08X" % int.from_bytes(socket.inet_aton(ip), "little")
    with open("/proc/net/igmp", encoding="ascii") as f:
        return word in f.read()


def test_a_real_group_is_joined_read_and_left():
    ip, port = "239.255.%d.%d" % (random.randrange(1, 250), random.randrange(1, 250)), \
        random.randrange(20000, 60000)
    try:
        r = mc.open_group(f"rtp://@{ip}:{port}", timeout=(3.0, 3.0))
    except OSError as e:
        pytest.skip(f"no multicast here ({e})")
    tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    tx.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
    tx.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
    stop = threading.Event()

    def send() -> None:
        seq = 0
        while not stop.is_set():
            try:
                tx.sendto(_rtp(_ts(seq), seq), (ip, port))
            except OSError:
                return
            seq += 1
            time.sleep(0.005)
    threading.Thread(target=send, daemon=True).start()
    try:
        try:
            data = next(r.iter_content(188 * 70))
        except TimeoutError:
            pytest.skip("no multicast loopback here")
        assert data[::188] == b"\x47" * (len(data) // 188), "RTP's header taken off"
        linux = sys.platform.startswith("linux")
        if linux:
            assert _igmp_has(ip)
        r.close()
        if linux:
            assert wait_until(lambda: not _igmp_has(ip), 3), "the group left"
    finally:
        stop.set()
        r.close()
        tx.close()


# -- served by server mode ----------------------------------------------------------------

class GroupClient(FakeClient):
    """Channel 1 a group, 2 another; 3 a unicast udp address (``urls``);
    the rest over http."""

    def __init__(self, base: str) -> None:
        super().__init__(base)
        self.urls = {"1": GROUP, "2": RTP_GROUP, "3": "udp://192.168.1.7:1234"}

    def live_url(self, sid, fmt="ts"):
        return self.urls.get(str(sid)) or super().live_url(sid, fmt)


@pytest.fixture
def grouped(tmp_path, monkeypatch, provider):  # noqa: F811
    feed = Feed(lambda seq: _rtp(_ts(seq), seq) if seq % 2 else _ts(seq))
    monkeypatch.setattr(mc, "join", feed.join)
    client = GroupClient(f"http://127.0.0.1:{provider.server_address[1]}")
    srv, pool = _serving(tmp_path, client)
    srv.restream.grace = 0.3
    srv.restream.TICK = 0.1
    srv.config.tuners = 4
    srv.client = client
    yield srv, feed, provider
    srv.stop()
    pool.close_all(wait=2.0)


def test_a_group_is_served_to_a_device_at_home_and_left_after_the_last(grouped):
    srv, feed, prov = grouped
    a = _get(srv, f"/stream/p1/1?token={TOKEN}")
    b = _get(srv, "/auto/v5")                   # the same channel, as Plex asks for it
    try:
        assert a.status == 200 and a.headers["Content-Type"] == "video/mp2t"
        for r in (a, b):
            data = r.read(188 * 200)
            assert data[::188] == b"\x47" * 200, "whole packets, RTP's header gone"
        assert len(feed.joined) == 1 and feed.joined[0][0] == mc.group_of(GROUP), \
            "one membership for every device"
        assert srv.restream.in_use() == 1 and not prov.connections, "no provider asked"
    finally:
        a.close()
        b.close()
    assert wait_until(feed.left, 8), "the group left once nobody watches"
    assert wait_until(lambda: srv.restream.in_use() == 0, 5)


def test_an_rtp_group_is_served_without_its_header(grouped):
    srv, feed, _provider = grouped
    feed.make = lambda seq: _rtp(_ts(seq), seq, csrc=2, ext=bytes(4))
    r = _get(srv, f"/stream/p1/2?token={TOKEN}")
    try:
        data = r.read(188 * 100)
        assert data[::188] == b"\x47" * 100
        assert feed.joined[0][0] == mc.Group("239.255.7.8", 5502, False)
    finally:
        r.close()


@pytest.mark.parametrize("url", ["udp://192.168.1.7:1234", "udp://@8.8.8.8:1234",
                                 "udp://@224.0.0.251:5353", "rtp://@[ff02::fb]:5353"])
def test_an_address_that_is_no_group_is_never_read(grouped, url):
    srv, feed, _provider = grouped
    srv.client.urls["3"] = url
    with pytest.raises(urllib.error.HTTPError) as e:
        _get(srv, f"/stream/p1/3?token={TOKEN}")
    assert e.value.code == 503
    body = e.value.read().decode()
    assert url[:3] in body and "multicast group" in body
    assert not feed.joined, "nothing joined, nothing read"


def test_the_playlist_and_the_lineup_name_the_server_never_the_group(grouped):
    srv, _feed, _provider = grouped
    text = _get(srv, f"/playlist.m3u?token={TOKEN}").read().decode()
    lineup = _get(srv, "/lineup.json").read().decode()
    assert f"/stream/p1/1?token={TOKEN}" in text
    assert any(e["GuideName"] == "One" and "/auto/v" in e["URL"] for e in json.loads(lineup))
    for words in (text, lineup):
        assert "udp://" not in words and "rtp://" not in words and "239.255" not in words


def _through_the_door(srv, request: bytes) -> bytes:
    import ipaddress
    door = wg_keeper.door_class(hs._Server)(("127.0.0.1", 0), hs._make_handler(srv))
    door.secret = wg.new_secret()
    door.network = ipaddress.ip_network("10.77.5.0/24")
    threading.Thread(target=door.serve_forever, daemon=True).start()
    try:
        s = socket.create_connection(door.server_address, timeout=5)
        s.sendall(wg.door_line(door.secret, "10.77.5.2") + request)
        answer = b""
        while chunk := s.recv(65536):
            answer += chunk
            if len(answer) > 4096:
                break
        s.close()
        return answer
    finally:
        door.shutdown()
        door.server_close()


def test_a_device_away_is_refused_a_group_through_wireguard(grouped):
    srv, feed, _provider = grouped
    ask = (f"GET /stream/p1/1?token={TOKEN} HTTP/1.1\r\nHost: 10.77.5.1\r\n"
           "Connection: close\r\n\r\n").encode()
    answer = _through_the_door(srv, ask)
    assert answer.split(b"\r\n", 1)[0].endswith(b"403 Forbidden"), answer[:80]
    assert b"multicast" in answer and b"home network" in answer
    assert not feed.joined, "nothing joined for it"
    listed = _through_the_door(srv, f"GET /playlist.m3u?token={TOKEN} HTTP/1.1\r\n"
                                    "Host: 10.77.5.1\r\nConnection: close\r\n\r\n".encode())
    assert b" 200 " in listed.split(b"\r\n", 1)[0], "the rest of the server answers it"


def test_away_is_the_api_s_outside_or_the_tunnel():
    class H:
        pass
    h = H()
    assert not home_gate.from_away(h)
    h._outside = True
    assert home_gate.from_away(h)
    h._outside = "yes"
    assert not home_gate.from_away(h), "only the API's own word"
    h.server = wg_keeper.door_class(hs._Server)
    assert home_gate.from_away(h)
    h.server = hs._Server
    assert not home_gate.from_away(h)


# -- the API's sessions ---------------------------------------------------------------------

def test_a_session_of_a_group_is_for_the_home_alone(tmp_path, monkeypatch, provider):  # noqa: F811
    from dopeiptv.services import server_sessions as ss
    from tests import test_server_sessions as tss
    from tests.test_server_api import _pair
    feed = Feed()
    monkeypatch.setattr(mc, "join", feed.join)
    monkeypatch.setattr(tss, "FakeClient", GroupClient)
    home, api, _host, pool = tss._start(tmp_path, provider)
    try:
        home.config.tuners = 4
        token, _d = _pair(api, "watch")
        away = {"on": True}
        real = home_gate.from_away
        monkeypatch.setattr(home_gate, "from_away", lambda h: away["on"] or real(h))
        status, _h, out = tss._open(api, token, {"source": "p1", "stream": "1"})
        assert status == 403 and "outside" in json.dumps(out), out
        assert not feed.joined, "nothing joined for a device away"
        assert tss._open(api, token, {"source": "p1", "stream": "8"})[0] == 201, \
            "a channel over http plays away as before"
        away["on"] = False
        status, _h, s = tss._open(api, token, {"source": "p1", "stream": "1"})
        assert status == 201, s
        path = f"/api/v1/sessions/{s['session']}/stream.ts"
        status, _h, data = tss._read(api, path, token)
        assert status == 200 and data[::188] == b"\x47" * (len(data) // 188) and data
        away["on"] = True
        assert tss._read(api, path, token)[0] == 403, "its stream read away: refused"
        sess = next(x for x in ss.sessions_of(api).all() if x.id == s["session"])
        assert sess.home_only
    finally:
        api.stop()
        home.stop()
        pool.close_all(wait=2.0)


def test_the_window_plays_a_group_as_it_always_has():
    """The window's player joins a group itself (no account connection to
    share): never handed the server's session of it, nothing let go for it."""
    from dopeiptv.ui.mw_server import _ServerMixin

    class Window(_ServerMixin):
        _home = object()

        def _server_close_movie(self):
            pass

        def _conn_player_source(self):
            raise AssertionError("no room worked out for a group")

    assert Window()._server_live_hook(GROUP, "live:1") is None
    assert Window()._server_live_hook(RTP_GROUP, None) is None
