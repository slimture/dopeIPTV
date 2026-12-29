"""A stream left for another is closed at the provider before the other is
opened there, also when the thread that serves it has had no turn yet."""
from __future__ import annotations

import base64
import select
import socket
import threading

from dopeiptv.core import net_bridge
from dopeiptv.core.net_route import Route


def _asked(bridge, port):
    c = socket.create_connection(("127.0.0.1", bridge.port), timeout=10)
    key = base64.b64encode(f"{net_bridge.USER}:{bridge.secret}".encode()).decode()
    c.sendall(f"GET http://127.0.0.1:{port}/a.ts HTTP/1.1\r\nHost: x\r\n"
              f"Proxy-Authorization: Basic {key}\r\n\r\n".encode())
    return c


def _request(server):
    conn, _ = server.accept()
    conn.settimeout(10)
    got = b""
    while b"\r\n\r\n" not in got:
        got += conn.recv(4096)
    return conn


def test_the_stream_left_is_closed_before_the_next_is_opened(monkeypatch):
    busy, real = threading.Event(), net_bridge.relay
    first = threading.Event()

    def relay(client, up, *a, **k):
        if not first.is_set():      # its thread gets no turn
            first.set()
            busy.wait(10)
        return real(client, up, *a, **k)

    monkeypatch.setattr(net_bridge, "relay", relay)
    # Two bridges, as two of a provider's hosts have.
    one, two = net_bridge.Bridge(Route()), net_bridge.Bridge(Route())
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(10)
        port = server.getsockname()[1]
        try:
            a = _asked(one, port)
            old = _request(server)
            assert first.wait(10)
            a.close()
            b = _asked(two, port)
            new = _request(server)
            assert select.select([old], [], [], 0)[0], "still open beside the next"
            assert old.recv(1) == b""
            new.sendall(b"HTTP/1.1 200 OK\r\n\r\npicture")
            b.settimeout(10)
            assert b.recv(100).startswith(b"HTTP/1.1 200"), "the next one plays"
            assert not select.select([new], [], [], 0.1)[0], "and is left alone"
            b.close()
            assert new.recv(1) == b""
            new.close()
            old.close()
        finally:
            busy.set()
            one.close()
            two.close()
