"""An old radio server's answer (SHOUTcast 1's "ICY 200 OK") through the
bridge: FFmpeg 9.1 takes no status line but HTTP's, so the bridge hands it on
as HTTP/1.0 - its first word alone, every byte after it as it came
(net_bridge.icy_start)."""
from __future__ import annotations

import socket
import threading
import time
from urllib.parse import urlsplit

import pytest

from dopeiptv.core import net_bridge
from dopeiptv.core.net_route import Route

HEADERS = b"\r\nicy-name: Test radio\r\nicy-metaint: 8192\r\ncontent-type: audio/mpeg\r\n\r\n"
SOUND = bytes(range(256)) * 40 + b"ICY 200 OK\r\n" + b"\xff\xfb" * 500


def _answer(pieces: list[bytes], aliased: bool) -> bytes:
    """What a client of the bridge gets when the server sends *pieces*."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def serve():
        conn, _ = srv.accept()
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        got = b""
        while b"\r\n\r\n" not in got:
            got += conn.recv(4096)
        for piece in pieces:
            conn.sendall(piece)
            time.sleep(0.02)
        conn.close()
    threading.Thread(target=serve, daemon=True).start()
    url = f"http://127.0.0.1:{srv.getsockname()[1]}/stream"
    bridge = net_bridge.Bridge(Route())
    try:
        target = bridge.alias(url) if aliased else url
        at = urlsplit(bridge.address)
        with socket.create_connection((at.hostname, at.port), timeout=10) as c:
            c.sendall(f"GET {target} HTTP/1.1\r\nHost: {urlsplit(target).netloc}\r\n".encode()
                      + b"Proxy-Authorization: Basic " + bridge._login + b"\r\n\r\n")
            out = b""
            while data := c.recv(65536):
                out += data
        return out
    finally:
        bridge.close()
        srv.close()


@pytest.mark.parametrize("aliased", [False, True], ids=["the player's proxy", "an alias"])
@pytest.mark.parametrize("cut", [0, 1, 3, 4, 7])
def test_a_radio_servers_icy_answer_goes_on_as_http(aliased, cut):
    whole = b"ICY 200 OK" + HEADERS + SOUND
    got = _answer([p for p in (whole[:cut], whole[cut:]) if p], aliased)
    assert got == b"HTTP/1.0 200 OK" + HEADERS + SOUND


@pytest.mark.parametrize("aliased", [False, True], ids=["the player's proxy", "an alias"])
def test_an_http_answer_goes_on_byte_for_byte(aliased):
    whole = b"HTTP/1.1 200 OK" + HEADERS + SOUND
    assert _answer([whole[:2], whole[2:]], aliased) == whole


def test_an_answer_that_ends_within_the_word_is_handed_on():
    assert _answer([b"IC"], False) == b"IC"
