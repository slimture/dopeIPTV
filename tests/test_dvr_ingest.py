"""The ingest: one provider connection at a time, reconnects as runs of
their own, gives up when nothing comes, and lets go of the connection at
once when stopped."""
from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from dopeiptv.core.dvr_ingest import Ingest, wait_until
from dopeiptv.core.dvr_store import SegmentStore


class Provider(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, chunks: int, status: int = 200, mode: str = "same",
                 repeat: int = 0) -> None:
        # mode "same": every packet alike; "count": each packet numbered,
        # a connection going on from where the last one stopped - or, with
        # *repeat*, starting that many packets back, as providers do.
        self.chunks, self.status = chunks, status
        self.mode, self.repeat = mode, repeat
        self.sent = 0
        self.connections = 0
        self.open_now = 0
        self.agents: list[str] = []
        super().__init__(("127.0.0.1", 0), Handler)


def packet(n: int) -> bytes:
    return b"\x47" + n.to_bytes(4, "big") + b"x" * 183


class Handler(BaseHTTPRequestHandler):
    server: Provider

    def log_message(self, *a) -> None:
        pass

    def do_GET(self) -> None:
        srv = self.server
        srv.connections += 1
        srv.open_now += 1
        srv.agents.append(self.headers.get("User-Agent", ""))
        try:
            if srv.status != 200:
                self.send_error(srv.status)
                return
            self.send_response(200)
            self.end_headers()
            n = 0
            if srv.mode == "count" and srv.connections > 1:
                srv.sent = max(0, srv.sent - srv.repeat)
            while srv.chunks < 0 or n < srv.chunks:
                if srv.mode == "count":
                    self.wfile.write(packet(srv.sent))
                    srv.sent += 1
                else:
                    self.wfile.write(b"\x47" + b"x" * 187)
                self.wfile.flush()
                n += 1
                time.sleep(0.01)
        except OSError:
            pass
        finally:
            srv.open_now -= 1


@pytest.fixture
def provider():
    servers = []

    def make(chunks, status=200, mode="same", repeat=0):
        p = Provider(chunks, status, mode, repeat)
        threading.Thread(target=p.serve_forever, daemon=True).start()
        servers.append(p)
        return p

    yield make
    for p in servers:
        p.shutdown()
        p.server_close()


class Fast(Ingest):
    BACKOFF = 0.01
    SHORT_RUN = 0.05
    BLOCK_SECONDS = 0.01
    MERGE_SECONDS = 0.5


def stored(store: SegmentStore) -> bytes:
    return b"".join(seg.path.read_bytes() for seg in store._segs)


def test_reads_into_the_store_with_the_players_user_agent(provider, tmp_path):
    p = provider(-1)
    s = SegmentStore(tmp_path / "s", 60, 10**9, min_free=0)
    ing = Fast(f"http://127.0.0.1:{p.server_address[1]}/live.ts", s)
    ing.start()
    # Generous: a machine busy with other work starts the thread late.
    assert wait_until(lambda: s.newest() is not None
                      and s.newest().size > 188 * 5, 20)
    assert ing.state == "streaming"
    assert p.agents == ["dopeIPTV/1.0"]
    ing.stop(wait=5)
    assert wait_until(lambda: p.open_now == 0, 10), "connection left open"
    assert p.connections == 1


def test_a_dropped_connection_not_picked_up_again_is_a_new_run(
        provider, tmp_path):
    # The provider hangs up each time and goes on past what it sent - a gap,
    # nothing of the dropped connection's end comes again.
    p = provider(20, mode="count")
    s = SegmentStore(tmp_path / "s", 60, 10**9, min_free=0)
    ing = Fast(f"http://127.0.0.1:{p.server_address[1]}/live.ts", s)
    ing.start()
    assert wait_until(lambda: len(s.runs()) >= 2, 10)
    ing.stop(wait=5)
    assert p.connections >= 2
    assert ing.merged == 0


def test_a_reconnect_that_repeats_the_end_goes_on_in_the_same_run(
        provider, tmp_path):
    # Providers start a connection with the last seconds they hold: the
    # dropped one's end comes again. Skipped, the run goes on - no gap for
    # playback to stop at, and nothing played twice.
    p = provider(30, mode="count", repeat=15)
    s = SegmentStore(tmp_path / "s", 60, 10**9, min_free=0)
    ing = Fast(f"http://127.0.0.1:{p.server_address[1]}/live.ts", s)
    ing.start()
    assert wait_until(lambda: ing.merged >= 2, 10)
    ing.stop(wait=5)
    assert len(s.runs()) == 1
    data = stored(s)
    numbers = [int.from_bytes(data[i + 1:i + 5], "big")
               for i in range(0, len(data) - 187, 188)]
    assert numbers == list(range(len(numbers))), "a packet twice or missing"
    assert ing.renumbered == 0, "found byte for byte, as before"


def test_small_pieces_go_into_the_store_in_blocks(tmp_path):
    # A provider sending a few packets at a time: one append each took the
    # store's lock, wrote, flushed and woke the readers hundreds of times a
    # second, and the ingest fell behind until the provider hung up.
    s = SegmentStore(tmp_path / "s", 60, 10**9, min_free=0)
    calls = []
    real = s.append
    s.append = lambda data: (calls.append(len(data)), real(data))

    class Resp:
        def raise_for_status(self):
            pass

        def iter_content(self, _n):
            for i in range(2000):
                yield packet(i) * 7          # 1316 bytes, as UDP relays send

        def close(self):
            pass

    class Once(Ingest):
        BLOCK_SECONDS = 60.0

    ing = Once("http://x/live.ts", s, opener=lambda **kw: Resp())
    ing.start()
    assert wait_until(lambda: sum(calls) >= 2000 * 1316, 10)
    ing.stop(wait=5)
    assert len(calls) < 30, f"{len(calls)} appends for 2000 pieces"


def test_gives_up_when_nothing_comes(provider, tmp_path):
    p = provider(0, status=404)
    s = SegmentStore(tmp_path / "s", 60, 10**9, min_free=0)
    ing = Fast(f"http://127.0.0.1:{p.server_address[1]}/live.ts", s)
    ing.start()
    assert wait_until(lambda: ing.state == "failed", 10)
    assert p.connections == Fast.MAX_FAILURES


def test_a_connection_taken_away_again_and_again_is_contested(
        provider, tmp_path):
    # Another device or app on the account: the provider takes the one
    # connection from one to give it to the other, over and over. Seen, the
    # app can say so instead of stuttering on in silence.
    p = provider(20, mode="count")
    s = SegmentStore(tmp_path / "s", 60, 10**9, min_free=0)
    ing = Fast(f"http://127.0.0.1:{p.server_address[1]}/live.ts", s)
    assert not ing.contested
    ing.start()
    assert wait_until(lambda: ing.contested, 10)
    ing.stop(wait=5)


def test_one_drop_is_not_a_tug_of_war(provider, tmp_path):
    p = provider(-1)
    s = SegmentStore(tmp_path / "s", 60, 10**9, min_free=0)
    ing = Fast(f"http://127.0.0.1:{p.server_address[1]}/live.ts", s)
    ing.start()
    assert wait_until(lambda: s.newest() is not None, 20)
    assert not ing.contested
    ing.stop(wait=5)


# -- a panel that renumbers its packets' counters on a reconnect --------------------------

def _ts(n: int, seed: int = 1, nulls_every: int = 0) -> list[bytes]:
    """*n* packets as a channel sends them: picture and sound with payloads
    of their own, PAT repeated alike, each PID's counter running; null
    packets every *nulls_every*."""
    import random as _r
    rng = _r.Random(seed)
    out, cc = [], {}
    for k in range(n):
        pid = 0 if k % 40 == 0 else (0x101 if k % 7 == 0 else 0x100)
        c = cc.get(pid, 0)
        cc[pid] = (c + 1) & 0x0F
        body = (b"\x00\x00\xb0\x0d" + b"\xff" * 180) if pid == 0 else \
            k.to_bytes(4, "big") + bytes(rng.randrange(256) for _ in range(180))
        out.append(bytes([0x47, pid >> 8, pid & 0xFF, 0x10 | c]) + body)
        if nulls_every and k % nulls_every == 0:
            out.append(bytes([0x47, 0x1F, 0xFF, 0x10]) + b"\xff" * 184)
    return out


def _renumbered(pkts: list[bytes], seed: int = 3) -> list[bytes]:
    """The same packets with each PID's counters from a start of their own."""
    import random as _r
    rng = _r.Random(seed)
    shift: dict[int, int] = {}
    out = []
    for p in pkts:
        pid = ((p[1] & 0x1F) << 8) | p[2]
        s = shift.setdefault(pid, rng.randrange(1, 16))
        out.append(p[:3] + bytes([(p[3] & 0xF0) | ((p[3] + s) & 0x0F)]) + p[4:])
    return out


def _payloads(data: bytes) -> list[bytes]:
    """Every packet but the null ones, without its counter."""
    return [data[i:i + 3] + bytes([data[i + 3] & 0xF0]) + data[i + 4:i + 188]
            for i in range(0, len(data) - 187, 188)
            if ((data[i + 1] & 0x1F) << 8 | data[i + 2]) != 0x1FFF]


def test_a_reconnect_with_its_counters_renumbered_is_found_where_the_cut_packet_goes_on():
    from dopeiptv.core.dvr_ingest import Rejoin
    pkts = _ts(3000)
    first = b"".join(pkts[:2000]) + pkts[2000][:124]        # cut 124 bytes into a packet
    again = b"".join(_renumbered(pkts[1300:]))               # from well before, renumbered
    r = Rejoin(first[-Ingest.NEEDLE:])
    assert r.usable and len(r.partial) == 124
    end = r.find(again)
    assert end == 700 * 188 + 124
    joined = first + again[end:]
    assert len(joined) == 3000 * 188
    assert _payloads(joined) == _payloads(b"".join(pkts)), "a packet twice or missing"


def test_null_packets_placed_otherwise_and_a_start_that_comes_in_pieces():
    from dopeiptv.core.dvr_ingest import Rejoin
    pkts = _ts(2000, nulls_every=5)
    first = b"".join(pkts[:1500]) + pkts[1500][:60]
    # The same stream padded with nulls elsewhere: its own packets in order.
    own = [p for p in pkts if p[1:3] != b"\x1f\xff"]
    padded = []
    for k, p in enumerate(own):
        padded.append(p)
        if k % 3 == 0:
            padded.append(bytes([0x47, 0x1F, 0xFF, 0x10]) + b"\xff" * 184)
    again = b"".join(_renumbered(padded[600:]))
    r = Rejoin(first[-Ingest.NEEDLE:])
    head = bytearray()
    found = None
    for i in range(0, len(again), 997):                       # as a socket hands it over
        head += again[i:i + 997]
        found = r.find(head)
        if found is not None:
            break
    assert found is not None
    joined = first + bytes(head[found:]) + again[len(head):]
    assert _payloads(joined) == _payloads(b"".join(own))


def test_another_stream_is_not_taken_for_the_join():
    from dopeiptv.core.dvr_ingest import Rejoin
    first = b"".join(_ts(1000, seed=1)[:900])
    other = b"".join(_renumbered(_ts(1000, seed=2)))         # the same tables, other pictures
    r = Rejoin(first[-Ingest.NEEDLE:])
    assert r.usable and r.find(other) is None
    assert not Rejoin(b"no stream at all " * 200).usable
    assert not Rejoin(first[-3 * 188:]).usable                # too little to tell


def test_a_panel_that_renumbers_goes_on_in_the_same_run(tmp_path):
    """Measured on a provider: a reconnect started ~7 s back with the same
    payloads and the counters started anew, after a connection that ended
    mid-packet. The run went on in a new run each time - a stall of
    MERGE_SECONDS, then those seconds played again."""
    pkts = _ts(6000)
    conns = [b"".join(pkts[:4000]) + pkts[4000][:124],
             b"".join(_renumbered(pkts[2600:]))]

    class Resp:
        def __init__(self, data, cut):
            self.data, self.cut = data, cut

        def raise_for_status(self):
            pass

        def iter_content(self, _n):
            for i in range(0, len(self.data), 4096):
                yield self.data[i:i + 4096]
            if self.cut:
                raise ConnectionResetError("cut mid-packet")

        def close(self):
            pass

    opened = []

    def opener(**_kw):
        opened.append(1)
        if len(opened) <= 2:
            return Resp(conns[len(opened) - 1], cut=len(opened) == 1)
        ing._stop.wait(5)             # held until the test stops it
        raise ConnectionError("no more")

    s = SegmentStore(tmp_path / "s", 600, 10**9, min_free=0)
    ing = Fast("http://x/live.ts", s, opener=opener)
    ing.start()
    assert wait_until(lambda: len(opened) >= 3, 20)
    ing.stop(wait=5)
    assert ing.merged == 1 and ing.renumbered == 1
    assert len(s.runs()) == 1
    data = stored(s)
    assert _payloads(data) == _payloads(b"".join(pkts)), "a packet twice or missing"


def test_a_cut_one_byte_in_waits_for_the_packet_past_a_null_one():
    """A drop one byte into a packet, a null packet in the reconnect right
    where it goes on, and the bytes there coming one at a time: the null one
    is stepped over once it can be told, never taken for the cut packet."""
    from dopeiptv.core.dvr_ingest import Rejoin
    pkts = _ts(1200)
    first = b"".join(pkts[:1000]) + pkts[1000][:1]
    null = bytes([0x47, 0x1F, 0xFF, 0x10]) + b"\xff" * 184
    again = b"".join(_renumbered(pkts[700:1000])) + null + b"".join(_renumbered(pkts[1000:]))
    r = Rejoin(first[-Ingest.NEEDLE:])
    after = 300 * 188
    head = bytearray(again[:after])
    found = r.find(head)
    for b in again[after:after + 200]:
        if found is not None:
            break
        head.append(b)
        found = r.find(head)
    assert found == after + 188 + 1
    joined = first + again[found:]
    assert _payloads(joined) == _payloads(b"".join(pkts))


def test_a_provider_that_answers_late_is_still_joined(tmp_path):
    """The start of a reconnect is looked through for MERGE_SECONDS from its
    first bytes: counted from the connect, a provider that took longer than
    that to answer left no time for its resent seconds, and the run broke
    (1.7.1.375: "reconnected in 3.1 s - not where it left off")."""
    pkts = _ts(5000)
    first = b"".join(pkts[:3000]) + pkts[3000][:50]
    again = b"".join(_renumbered(pkts[2000:]))

    class Resp:
        def __init__(self, data, cut, late):
            self.data, self.cut, self.late = data, cut, late

        def raise_for_status(self):
            pass

        def iter_content(self, _n):
            if self.late:
                time.sleep(Fast.MERGE_SECONDS * 2)        # the answer comes late
            for i in range(0, len(self.data), 4096):
                yield self.data[i:i + 4096]
            if self.cut:
                raise ConnectionResetError("cut")

        def close(self):
            pass

    opened = []

    def opener(**_kw):
        opened.append(1)
        if len(opened) == 1:
            return Resp(first, True, False)
        if len(opened) == 2:
            return Resp(again, False, True)
        ing._stop.wait(5)             # held until the test stops it
        raise ConnectionError("no more")

    s = SegmentStore(tmp_path / "s", 600, 10**9, min_free=0)
    ing = Fast("http://x/live.ts", s, opener=opener)
    ing.start()
    assert wait_until(lambda: len(opened) >= 3, 20)
    ing.stop(wait=5)
    assert ing.merged == 1 and len(s.runs()) == 1
    assert _payloads(stored(s)) == _payloads(b"".join(pkts))


class _Response:
    def __init__(self, chunks):
        self.chunks = chunks
        self.closed = False

    def raise_for_status(self):
        pass

    def iter_content(self, n):
        yield from self.chunks

    def close(self):
        self.closed = True


@pytest.mark.parametrize("packets", [20, 2000])
def test_local_write_failure_ends_ingest_without_retrying(tmp_path, packets):
    s = SegmentStore(tmp_path / "s", 60, 10**9, min_free=0)
    writes = []

    def fail(data):
        writes.append(data)
        raise OSError("the disk is gone")

    s.append = fail
    resp = _Response([packet(2) * packets])
    ing = Ingest("http://x/live.ts", s, opener=lambda **kw: resp)
    ing._run()
    assert ing.state == "failed" and resp.closed and isinstance(ing.last_error, OSError)
    assert len(writes) == ing.connections == 1
    assert s.failed and s.ended and not s.wait_for_data(0)
    s.new_run()
    assert not s.failed and not s.ended


def test_reset_after_data_keeps_partial_recording_and_reports_failure(tmp_path):
    from dopeiptv.core.dvr_record import BufferRecorder

    data = bytes(300 * 1024)

    def broken():
        yield data
        raise ConnectionResetError("interrupted")

    store = SegmentStore(tmp_path / "s", 60, 10**9, min_free=0)
    reply = _Response(broken())
    ingest = Ingest("http://x/live.ts", store, opener=lambda **kw: reply, reconnects=False)
    try:
        ingest._run()
        assert reply.closed and ingest.connections == 1
        assert isinstance(ingest.last_error, ConnectionResetError)
        path = tmp_path / "partial.ts"
        recorder = BufferRecorder(store, path, store.first_from(0)).start()
        try:
            recorder.join(3.0)
            assert not recorder.alive and path.read_bytes() == data
            assert recorder.error and store.failed and ingest.state == "failed"
        finally:
            recorder.stop(2)
    finally:
        store.close()


@pytest.mark.parametrize("reconnects", [True, False])
def test_recording_drains_and_ends_after_the_last_attempt(tmp_path, reconnects):
    from dopeiptv.core.dvr_record import BufferRecorder
    s = SegmentStore(tmp_path / "s", 60, 10**9, min_free=0)
    data = bytes(300 * 1024)
    replies = iter([_Response([data])] + [_Response([]) for _ in range(Ingest.MAX_FAILURES)])
    ing = Ingest("http://x/live.ts", s, opener=lambda **kw: next(replies), reconnects=reconnects)
    ing.BACKOFF = 0
    ing._run()
    assert ing.state == ("failed" if reconnects else "stopped")
    path = tmp_path / "recorded.ts"
    rec = BufferRecorder(s, path, s.first_from(0)).start()
    try:
        rec.join(3.0)
        assert not rec.alive and bool(rec.error) == reconnects
        assert path.read_bytes() == data
    finally:
        rec.stop(2)
        s.close()


def test_a_rapid_return_waits_for_the_old_connection_off_the_window_thread(tmp_path):
    from dopeiptv.core.dvr_session import DvrSession

    allow_close = threading.Event()
    incoming = []

    class Slow:
        def __init__(self, url, store):
            self.connections = 0
            self.alive = False
            self.state = "connecting"
            incoming.append(self)

        def start(self):
            self.alive = True
            self.connections += 1
            self.state = "streaming"

        def stop(self, wait=0):
            if allow_close.wait(wait):
                self.alive = False

        def join(self, wait):
            self.stop(wait)

    s = DvrSession("http://x/live.ts", tmp_path, 120, 10**8, ingest_factory=Slow, min_free=0)
    try:
        s.store.append(packet(7))
        s.freeze()
        returned = threading.Event()

        def resume():
            s.resume()
            returned.set()

        threading.Thread(target=resume, daemon=True).start()
        assert returned.wait(2)
        assert incoming[0].alive and not incoming[1].alive
        s.store.append(packet(8))
        assert not s.store.wait_for_data(0)
        s.freeze()
        s.resume()
        assert not incoming[2].alive
        allow_close.set()
        assert wait_until(lambda: incoming[2].alive, 3)
        assert not incoming[0].alive and not incoming[1].connections
        s.store.append(packet(9))
        assert s.store.wait_for_data(0) and stored(s.store) == packet(7) + packet(9)
    finally:
        allow_close.set()
        s.close()
        s.join(2)


def test_drops_and_failed_tries_can_be_read(provider, tmp_path):
    # What tells of the account in use elsewhere (ui/mw_account_use.py).
    p = provider(20)
    ing = Fast(f"http://127.0.0.1:{p.server_address[1]}/live.ts",
               SegmentStore(tmp_path / "s", 60, 10**9, min_free=0))
    assert (ing.cuts, ing.failed_tries) == (0, 0)
    ing.start()
    assert wait_until(lambda: ing.cuts >= 2, 20)
    assert ing.failed_tries == 0
    p.status = 403
    assert wait_until(lambda: ing.failed_tries >= 1, 20)
    ing.stop(wait=5)
