"""The rewind buffer on a bad network: a connection that dies without a word
is left soon, a way out that is gone does not end the channel, and a gap does
not have the player read the same seconds over and over."""
from __future__ import annotations

import time
import urllib.request

import requests

from dopeiptv.core.dvr_ingest import Ingest, begins_after, pts_of, wait_until
from dopeiptv.core.dvr_server import LocalServer
from dopeiptv.core.dvr_store import SegmentStore


def packet(pid: int, pts: int | None, fill: int = 0) -> bytes:
    head = bytes([0x47, (0x40 if pts is not None else 0) | pid >> 8, pid & 0xFF, 0x10])
    if pts is not None:
        head += b"\0\0\1\xe0\0\0\x80\x80\x05" + bytes([
            0x21 | (pts >> 29 & 0xE), pts >> 22 & 0xFF, 1 | (pts >> 14 & 0xFE), pts >> 7 & 0xFF, 1 | (pts << 1 & 0xFE)])
    return head + bytes([fill]) * (188 - len(head))


def stream(first: int, count: int) -> bytes:
    return b"".join(packet(256, first + n * 3600) + packet(256, None, n & 0xFF) * 9 for n in range(count))


def test_a_start_that_is_later_than_the_end_is_a_gap():
    ended = pts_of(stream(900_000, 50))
    assert ended == {256: (900_000, 900_000 + 49 * 3600)}
    assert begins_after(stream(1_500_000, 5), ended)
    assert not begins_after(stream(950_000, 5), ended)          # sent again
    assert not begins_after(b"\x47" + b"x" * 5000, ended)       # nothing to go by
    # Past where the 33 bits begin again.
    late = pts_of(stream((1 << 33) - 7200, 3))
    assert begins_after(stream(90_000, 5), late) and not begins_after(stream((1 << 33) - 20_000, 5), late)


class Line:
    """What an opener gives: *pieces*, then silence until the limit."""

    status_code, headers, raw = 200, {}, None

    def __init__(self, pieces: list[bytes], silence: float = 5.0) -> None:
        self.pieces, self.silence = pieces, silence
        self.inner = self

    def set_silence(self, seconds: float) -> None:
        self.silence = seconds

    def raise_for_status(self) -> None:
        pass

    def close(self) -> None:
        pass

    def iter_content(self, _size: int):
        for piece in self.pieces:
            time.sleep(0.01)
            yield piece
        time.sleep(self.silence)
        raise requests.exceptions.ReadTimeout("Read timed out.")


class Fast(Ingest):
    BACKOFF, STEADY, SILENCE, GOOD_BYTES, BLOCK_SECONDS = 0.01, 0.2, 0.1, 1000, 0.01


def test_a_dead_connection_is_left_and_no_network_is_no_failure(tmp_path):
    asked: list[float] = []

    def opener(**_kw):
        asked.append(time.monotonic())
        if 2 <= len(asked) <= 9:        # more than MAX_FAILURES
            raise requests.exceptions.ConnectionError("Temporary failure in name resolution")
        return Line([stream(900_000 + 3600 * 20 * n, 20) for n in range(60)] if len(asked) == 1
                    else [stream(900_000 + 3600 * 20 * n, 20) for n in range(50, 120)])

    store = SegmentStore(tmp_path / "s", 60, 10**9, min_free=0)
    ing = Fast("http://127.0.0.1/live.ts", store, opener=lambda **kw: opener(**kw))
    ing.start()
    assert wait_until(lambda: ing.merged == 1, 10), (asked, ing.state)
    assert len(asked) == 10 and asked[1] - asked[0] < 3.0
    assert len(store.runs()) == 1, "the same run all through"
    assert not ing.contested
    assert ing.cuts == 0 and ing.silences >= 1      # no sign of another device either
    ing.stop(wait=5)


def test_a_segment_read_to_its_end_goes_on_in_the_next_run(tmp_path):
    store = SegmentStore(tmp_path / "s", 60, 10**9, min_free=0)
    server = LocalServer(store)
    try:
        store.append(b"\x47" + b"a" * 187)
        first = store.newest().seq
        store.new_run()
        store.append(b"\x47" + b"b" * 187)
        store.new_run()
        store.append(b"\x47" + b"c" * 187)
        store.end_input(failed=False)
        url = server.url(first)
        got = [urllib.request.urlopen(url, timeout=5).read()[1:2] for _ in range(2)]
        assert got == [b"a", b"b"], "asked again by the player itself"
        assert server.last_opened == first + 1
        # A person who goes back there gets what is there.
        assert urllib.request.urlopen(server.url(first), timeout=5).read()[1:2] == b"a"
    finally:
        store.close()
        server.close()
