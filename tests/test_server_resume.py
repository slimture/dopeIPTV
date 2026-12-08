"""A session's read going on where it left off (services/server_sessions.py,
core/restream.py's ``resume_at``, core/dvr_store.py's ``hold`` and
``read_from``'s *offset*; docs/design/server-api.md 9.1): every read says
where in the session's stream it begins (``X-Stream-Offset``), ``?from=``
goes on from that very byte of the rewind buffer - mid packet too, nothing
missed and nothing twice - or from live where the buffer no longer has it,
and a newer read ends the one before it only once it has sent for a while."""
from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from dopeiptv.core.dvr_store import SegmentStore
from dopeiptv.services import server_sessions as ss
from tests.test_server_api import Client, _Conn, _pair
from tests.test_server_sessions import _open, _start

PACKET = 188


class Counting(ThreadingHTTPServer):
    """A provider whose packets carry their own number, so a stream read in
    two parts shows whether a byte went missing or came twice."""

    daemon_threads = True

    def __init__(self) -> None:
        self.connections: dict[str, int] = {}
        self.lock = threading.Lock()
        super().__init__(("127.0.0.1", 0), _Handler)


class _Handler(BaseHTTPRequestHandler):
    server: Counting

    def log_message(self, *a) -> None:
        pass

    def do_GET(self) -> None:
        with self.server.lock:
            self.server.connections[self.path] = self.server.connections.get(self.path, 0) + 1
        self.send_response(200)
        self.send_header("Content-Type", "video/mp2t")
        self.end_headers()
        n = 0
        try:
            while True:
                burst = b"".join(b"\x47" + (n + i).to_bytes(4, "big") + b"x" * (PACKET - 5)
                                 for i in range(40))
                n += 40
                self.wfile.write(burst)
                self.wfile.flush()
                time.sleep(0.01)
        except OSError:
            pass


@pytest.fixture
def counting():
    p = Counting()
    threading.Thread(target=p.serve_forever, daemon=True).start()
    yield p
    p.shutdown()
    p.server_close()


@pytest.fixture
def served(tmp_path, counting):
    home, api, host, pool = _start(tmp_path, counting)
    yield home, api, counting
    api.stop()
    home.stop()
    pool.close_all(wait=2.0)


def _get(api, path, token=None, n=PACKET * 20):
    """The first *n* bytes of a read (status, headers, bytes), then gone."""
    c = Client(api)
    conn = _Conn(api.port, c.ctx, c.name)
    try:
        conn.request("GET", path, headers={"Authorization": f"Bearer {token}"} if token else {})
        r = conn.getresponse()
        data = r.read(n) if r.status == 200 else r.read()
        return r.status, dict(r.getheaders()), data
    finally:
        conn.close()


def _numbers(data: bytes) -> list[int]:
    """The packet numbers in *data* read from its first sync byte on; a
    packet out of step is an AssertionError."""
    start = data.index(b"\x47")
    out = []
    for i in range(start, len(data) - PACKET + 1, PACKET):
        assert data[i] == 0x47, f"out of step at byte {i}"
        out.append(int.from_bytes(data[i + 1:i + 5], "big"))
    return out


def _settled(api, sid):
    """Until the read before has let go of the session (its server side)."""
    s = api.sessions._by_id.get(sid)
    end = time.monotonic() + 5
    while s is not None and s.reading and time.monotonic() < end:
        time.sleep(0.05)


def test_a_read_says_where_it_begins_and_goes_on_from_that_very_byte(served):
    _home, api, prov = served
    token, _d = _pair(api, "watch")
    s = _open(api, token, {"source": "p1", "stream": "1"})[2]
    path = f"/api/v1/sessions/{s['session']}/stream.ts"
    first = PACKET * 37 + 61                    # cut mid packet, as a network drop does
    status, h, a = _get(api, path, token, n=first)
    assert status == 200 and h["X-Stream-Offset"] == "0" and "X-Stream-Resumed" not in h
    assert len(a) == first
    _settled(api, s["session"])
    status, h, b = _get(api, f"{path}?from={first}", token, n=PACKET * 50)
    assert status == 200, b
    assert h["X-Stream-Offset"] == str(first) and h["X-Stream-Resumed"] == "exact"
    nums = _numbers(a + b)
    assert nums == list(range(nums[0], nums[0] + len(nums))), "no gap and nothing twice"
    # Its own key goes on the same way, from where the second read got to.
    _settled(api, s["session"])
    upto = first + len(b)
    status, h, c = _get(api, f"{path}?key={s['stream_key']}&from={upto}", n=PACKET * 10)
    assert status == 200 and h["X-Stream-Offset"] == str(upto)
    assert h["X-Stream-Resumed"] == "exact"
    nums = _numbers(a + b + c)
    assert nums == list(range(nums[0], nums[0] + len(nums)))
    assert prov.connections == {"/live/1.ts": 1}, "all of it from the one connection"


def test_a_byte_the_buffer_no_longer_has_goes_on_from_live_and_says_so(served):
    _home, api, _prov = served
    token, _d = _pair(api, "watch")
    s = _open(api, token, {"source": "p1", "stream": "1"})[2]
    path = f"/api/v1/sessions/{s['session']}/stream.ts"
    status, h, a = _get(api, path, token, n=PACKET * 10)
    assert status == 200
    _settled(api, s["session"])
    status, h, b = _get(api, f"{path}?from=999999999999", token, n=PACKET * 10)
    assert status == 200 and h["X-Stream-Resumed"] == "live", "never reached: from live"
    assert int(h["X-Stream-Offset"]) >= len(a), "a new position, past what was sent"
    assert b[:1] == b"\x47", "live begins on a packet"
    for bad in ("-1", "1e3", "abc", "9" * 17, ""):
        status, _h, err = _get(api, f"{path}?from={bad}", token)
        assert status == 422 and b"from" in err, bad


def test_a_newer_read_ends_the_one_before_only_once_it_has_sent_a_while(served, monkeypatch):
    home, api, prov = served
    monkeypatch.setattr(ss, "OVERLAP_S", 1.0)
    token, _d = _pair(api, "watch")
    s = _open(api, token, {"source": "p1", "stream": "1"})[2]
    path = f"/api/v1/sessions/{s['session']}/stream.ts"
    got: dict[str, float] = {}

    def old_read() -> None:
        c = Client(api)
        conn = _Conn(api.port, c.ctx, c.name)
        conn.request("GET", path, headers={"Authorization": f"Bearer {token}"})
        r = conn.getresponse()
        got["started"] = time.monotonic()
        while True:
            try:
                data = r.read(PACKET * 50)
            except OSError:
                break
            if not data:
                break
            got["last"] = time.monotonic()
        got["ended"] = time.monotonic()
        conn.close()
    t = threading.Thread(target=old_read, daemon=True)
    t.start()
    end = time.monotonic() + 30
    while "last" not in got and time.monotonic() < end:
        time.sleep(0.05)
    assert "last" in got, "the first read sends"
    newer = time.monotonic()
    c = Client(api)
    conn = _Conn(api.port, c.ctx, c.name)
    try:
        conn.request("GET", path, headers={"Authorization": f"Bearer {token}"})
        r = conn.getresponse()
        assert r.status == 200
        r.read(PACKET * 20)
        time.sleep(0.4)
        assert "ended" not in got and got["last"] > newer, "both send for a moment"
        until = time.monotonic() + 8
        while "ended" not in got and time.monotonic() < until:
            r.read(PACKET * 50)                 # the newer one keeps sending
        assert "ended" in got, "the read before ends once the newer one has sent a while"
        assert home.restream.in_use() == 1 and prov.connections == {"/live/1.ts": 1}
        assert api.sessions.listing(api.store.by_token(token))[0]["viewers"] == 1
    finally:
        conn.close()
    t.join(5)


def test_the_store_reads_from_a_byte_of_a_segment_it_kept_though_it_has_left(tmp_path):
    clock = [1000.0]
    store = SegmentStore(tmp_path / "buf", keep_seconds=5.0, max_bytes=10 ** 9,
                         clock=lambda: clock[0], min_free=0)
    store.append(b"A" * PACKET + b"B" * PACKET)
    seg = store.newest()
    held = store.hold(seg.seq)
    assert held is seg
    assert store.hold(seg.seq + 99) is None, "a segment it does not have"
    clock[0] += 3.0
    store.append(b"C" * PACKET)                 # a new segment, the first one closed
    clock[0] += 20.0
    store.append(b"D" * PACKET)                 # the first one leaves the store
    assert store.first_from(0).seq != seg.seq and seg.path.exists(), "kept for its reader"
    data = b"".join(store.read_from(seg.seq, offset=PACKET + 112, start=held, wait=0.01,
                                    stop=lambda: True))
    assert data == b"B" * (PACKET - 112), "from that very byte"
    store.let_go(held)
    assert not seg.path.exists(), "let go, it is gone"
    store.close()
