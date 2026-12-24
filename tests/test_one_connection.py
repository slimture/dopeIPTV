"""An account with one connection never has two: what is told to stop is
gone before the next one is opened - the request its provider has not
answered yet too (core/dvr_ingest.py's Opening, Ingest's own wait)."""
from __future__ import annotations

import socket
import threading
import time

import pytest

from dopeiptv.core import dvr_ingest as di


class Store:
    def append(self, _data): pass
    def new_run(self): pass


class Provider:
    """Counts what is connected; */slow* never answers, */ts* streams."""

    def __init__(self):
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.now = self.peak = 0
        self.asked: list[str] = []
        self.open: set[socket.socket] = set()
        self.lock = threading.Lock()
        threading.Thread(target=self._serve, daemon=True).start()

    def url(self, path):
        return f"http://127.0.0.1:{self.sock.getsockname()[1]}{path}"

    def _serve(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(c,), daemon=True).start()

    def _one(self, c):
        head = c.recv(65536)
        if not head:
            return c.close()
        path = head.split()[1].decode()
        with self.lock:
            self.asked.append(path)
            self.open = {o for o in self.open if not self._gone(o)} | {c}
            self.peak = max(self.peak, len(self.open))
            self.now += 1       # last: a test waits for it, then closes one
        c.settimeout(0.005)
        if "ts" in path:
            c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n\r\n")
        try:
            while True:
                if "ts" in path:
                    c.sendall((b"\x47" + bytes(187)) * 20)
                try:
                    if not c.recv(1):
                        break
                except TimeoutError:
                    pass
        except OSError:
            pass
        with self.lock:
            self.now -= 1
            self.open.discard(c)
        c.close()

    @staticmethod
    def _gone(c) -> bool:
        """Whether the other end of *c* is closed as another one comes, asked
        of the system: this server's own thread for *c* may be late to notice
        on a busy computer, and that is not a second connection."""
        try:
            return not c.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT)
        except (BlockingIOError, TimeoutError):     # nothing to read: still open
            return False
        except OSError:
            return True


@pytest.fixture
def provider():
    p = Provider()
    yield p
    p.sock.close()


def ingest(url, **kw):
    return di.Ingest(url, Store(), **kw)


def test_the_provider_here_sees_two_at_once(provider):
    a, b = ingest(provider.url("/ts")), ingest(provider.url("/ts2"))
    a.start()
    assert di.wait_until(lambda: provider.now == 1, 5)
    b.start()                               # nobody told *a* to stop
    assert di.wait_until(lambda: provider.now == 2, 5)
    a.stop(wait=5)
    b.stop(wait=5)
    assert provider.peak == 2


def test_a_request_not_answered_yet_ends_at_once(provider):
    i = ingest(provider.url("/slow"))
    i.start()
    assert di.wait_until(lambda: provider.now == 1, 5)
    began = time.monotonic()
    i.stop(wait=5)
    assert not i.alive and time.monotonic() - began < 1
    assert di.wait_until(lambda: provider.now == 0, 2)
    assert not di._LEAVING


@pytest.mark.parametrize("left", ["/slow", "/ts"])
def test_the_next_channel_opens_once_the_one_before_is_gone(provider, left):
    for _ in range(8):
        a, b = ingest(provider.url(left)), ingest(provider.url("/ts2"))
        a.start()
        assert di.wait_until(lambda: provider.now == 1, 5)
        a.stop()
        b.start()
        assert di.wait_until(lambda b=b: b.state == "streaming", 5)
        b.stop(wait=5)
        assert di.wait_until(lambda: provider.now == 0, 2)
    assert provider.peak == 1
    assert not di._LEAVING


def test_one_slow_to_end_is_waited_for_but_not_for_ever(provider):
    held = threading.Event()

    def opener(url, **_kw):          # a program that is slow to end
        held.wait(10)
        raise OSError("ended")
    a = ingest(provider.url("/ts"), opener=opener)
    b = ingest(provider.url("/ts"))
    b.LEAVE_WAIT = 0.6
    a.start()
    a.stop()
    b.start()
    time.sleep(0.3)
    assert not provider.asked               # waits its turn
    assert di.wait_until(lambda b=b: b.state == "streaming", 5)
    b.stop(wait=5)
    held.set()
    assert di.wait_until(lambda: not a.alive, 5)
    assert not di._LEAVING


def test_one_that_waits_its_turn_can_be_stopped(provider):
    held = threading.Event()

    def opener(url, **_kw):
        held.wait(10)
        raise OSError("ended")
    a, b = ingest(provider.url("/ts"), opener=opener), ingest(provider.url("/ts"))
    a.start()
    a.stop()
    b.start()
    time.sleep(0.1)
    b.stop(wait=2)
    assert not b.alive and not provider.asked
    held.set()
    a.stop(wait=5)


def test_a_stopped_one_that_never_started_holds_nothing_up(provider):
    a = ingest(provider.url("/ts"))
    a.stop()
    assert not di._LEAVING
