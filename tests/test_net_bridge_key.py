"""The net bridge is the app's own player's and recorder's, nobody else's.

It listens on 127.0.0.1, which is every program's on the computer and every
account's: without a key it was an open proxy for all of them - GET
http://anything and CONNECT anywhere, out as this person and through their
route. Each bridge has a key now, handed to mpv and ffmpeg as the proxy's
login; a request without it gets 407 and nothing is looked up or connected.
"""

from __future__ import annotations

import base64
import logging
import shutil
import socket
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from dopeiptv.core import net_bridge
from dopeiptv.core.log import log
from dopeiptv.core.net_route import Route

TS = (Path(__file__).parent / "data" / "tiny.ts").read_bytes()


class Inside:
    """A service on this computer nobody else was to reach through the app."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        me = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *_a):
                pass

            def do_GET(self):
                me.requests.append({"path": self.path,
                                    "headers": {k.lower(): v for k, v in self.headers.items()}})
                self.send_response(200)
                self.send_header("Content-Type", "video/mp2t")
                self.send_header("Content-Length", str(len(TS)))
                self.end_headers()
                self.wfile.write(TS)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def case(monkeypatch):
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(k, raising=False)
    inside = Inside()
    bridge = net_bridge.Bridge(Route(family="ipv4"))
    try:
        yield bridge, inside
    finally:
        bridge.close()
        inside.close()


def _ask(bridge, request: str) -> bytes:
    with socket.create_connection(("127.0.0.1", bridge.port), timeout=10) as s:
        s.sendall(request.encode())
        s.settimeout(10)
        got = b""
        try:
            while True:
                chunk = s.recv(65536)
                if not chunk:
                    break
                got += chunk
                if got.startswith(b"HTTP/1.1 200 Connection established"):
                    break
        except socket.timeout:
            pass
        return got


def _login(bridge, key: str | None = None) -> str:
    word = base64.b64encode(f"{net_bridge.USER}:{key or bridge.secret}".encode()).decode()
    return f"Proxy-Authorization: Basic {word}\r\n"


def test_another_program_gets_nothing_through_the_bridge(case):
    """The attack as it was made: any local process, GET and CONNECT."""
    bridge, inside = case
    target = f"127.0.0.1:{inside.port}"
    for request in (f"GET http://{target}/secret HTTP/1.1\r\nHost: {target}\r\nConnection: close\r\n\r\n",
                    f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n",
                    "GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"):
        got = _ask(bridge, request)
        head = got.split(b"\r\n\r\n", 1)[0].decode()
        assert head.startswith("HTTP/1.1 407 "), head
        assert 'proxy-authenticate: basic realm="dopeiptv"' in head.lower()
        assert TS not in got
    assert inside.requests == [] and bridge.served == 0 and bridge.unkeyed == 3


@pytest.mark.parametrize("login", [
    "Proxy-Authorization: Basic ZG9wZWlwdHY6d3Jvbmc=\r\n",            # dopeiptv:wrong
    "Proxy-Authorization: Basic \r\n", "Proxy-Authorization: Bearer x\r\n",
    "Authorization: Basic ZG9wZWlwdHY6d3Jvbmc=\r\n", "Proxy-Authorization: Basic !!!\r\n"])
def test_a_wrong_key_is_no_key(case, login):
    bridge, inside = case
    target = f"127.0.0.1:{inside.port}"
    got = _ask(bridge, f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n{login}\r\n")
    assert got.startswith(b"HTTP/1.1 407 ") and inside.requests == []
    # ...and another bridge's key is not this one's.
    other = net_bridge.Bridge(Route(family="ipv4"))
    try:
        assert other.secret != bridge.secret and len(bridge.secret) >= 32
        got = _ask(bridge, f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n{_login(other)}\r\n")
        assert got.startswith(b"HTTP/1.1 407 ")
    finally:
        other.close()


def test_with_its_key_the_bridge_works_and_the_key_goes_no_further(case):
    bridge, inside = case
    target = f"127.0.0.1:{inside.port}"
    got = _ask(bridge, f"GET http://{target}/live/1.ts HTTP/1.1\r\nHost: {target}\r\n"
                       f"{_login(bridge)}User-Agent: X/1\r\n\r\n")
    assert got.startswith(b"HTTP/1.0 200") or got.startswith(b"HTTP/1.1 200")
    assert got.endswith(TS)
    sent = inside.requests[0]
    assert sent["path"] == "/live/1.ts" and sent["headers"]["user-agent"] == "X/1"
    # The proxy's login is the proxy's: the server the stream is on never sees it.
    assert "proxy-authorization" not in sent["headers"]
    assert bridge.secret not in repr(sent)
    assert _ask(bridge, f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n{_login(bridge)}\r\n"
                ).startswith(b"HTTP/1.1 200 Connection established")
    # The bridge counts a tunnel on its own thread once it has answered: on a
    # busy machine that can come a moment after the answer is read here.
    import time
    end = time.monotonic() + 10
    while bridge.served < 2 and time.monotonic() < end:
        time.sleep(0.01)
    assert bridge.served == 2 and bridge.unkeyed == 0


def test_the_address_handed_out_carries_the_key_and_the_log_does_not(case, monkeypatch):
    from urllib.parse import urlsplit

    bridge, _inside = case
    u = urlsplit(bridge.address)
    assert (u.scheme, u.hostname, u.port) == ("http", "127.0.0.1", bridge.port)
    assert u.username == net_bridge.USER and u.password == bridge.secret
    assert bridge.secret not in bridge.where
    assert net_bridge.proxy_login(_login(bridge).encode()) \
        == base64.b64encode(f"{net_bridge.USER}:{bridge.secret}".encode())
    assert net_bridge.proxy_login(b"Host: x\r\nproxy-AUTHORIZATION:   basic   abc  ") == b"abc"
    assert net_bridge.proxy_login(b"Host: x") == b""

    lines: list[str] = []

    class Catch(logging.Handler):
        def emit(self, record):
            lines.append(record.getMessage())
    catch = Catch(logging.DEBUG)
    level = log.level
    log.addHandler(catch)
    log.setLevel(logging.DEBUG)
    monkeypatch.setattr(net_bridge, "_bridges", {})
    try:
        made = net_bridge.bridge_for(Route(family="ipv6"))
        _ask(made, "GET http://127.0.0.1:9/ HTTP/1.1\r\nHost: x\r\n\r\n")
        made.close()
    finally:
        log.removeHandler(catch)
        log.setLevel(level)
    assert lines and all(made.secret not in line for line in lines)
    assert any(made.where in line for line in lines)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_the_real_ffmpeg_goes_through_with_the_key_and_not_without(case):
    """ffmpeg itself: it sends a proxy's login once the proxy has asked,
    so its first try is turned away and its second goes through - and
    with the bridge's bare address (no key) it reads nothing."""
    bridge, inside = case
    url = f"http://127.0.0.1:{inside.port}/live/2.ts"
    env = {"PATH": __import__("os").environ.get("PATH", "")}

    def record(proxy: str) -> subprocess.CompletedProcess:
        cmd = ["ffmpeg", "-nostdin", "-loglevel", "error",
               "-i", url, "-c", "copy", "-f", "null", "-"]
        assert not any(bridge.secret in a for a in cmd)     # the key in the environment alone
        return subprocess.run(cmd, capture_output=True, timeout=60,
                              env={**env, **net_bridge.recorder_env(proxy)}, check=False)

    bare = record(f"http://{bridge.where}")
    assert bare.returncode != 0 and inside.requests == []
    keyed = record(bridge.address)
    assert keyed.returncode == 0, keyed.stderr[-400:]
    assert [r["path"] for r in inside.requests] == ["/live/2.ts"]
    assert "proxy-authorization" not in inside.requests[0]["headers"]


def test_the_bridge_serves_a_bounded_number_of_connections_and_drops_a_trickle(case, monkeypatch):
    """Another account on this computer cannot pile up threads: past
    MAX_SERVING a connection is closed before any work, and one that sends
    its request a byte at a time is let go once HEAD_TIMEOUT is over."""
    import time
    bridge, _inside = case
    monkeypatch.setattr(net_bridge, "HEAD_TIMEOUT", 0.6)
    held = []
    try:
        for _ in range(net_bridge.MAX_SERVING):
            held.append(socket.create_connection(("127.0.0.1", bridge.port), timeout=5))
        deadline = time.monotonic() + 5
        extra = None
        while time.monotonic() < deadline:
            extra = socket.create_connection(("127.0.0.1", bridge.port), timeout=5)
            extra.settimeout(2)
            try:
                if extra.recv(1) == b"":
                    break               # closed at once: its share was taken
            except (TimeoutError, OSError):
                pass
            extra.close()
            time.sleep(0.05)
        assert bridge.turned_away >= 1
    finally:
        for s in held:
            s.close()
    trickle = socket.create_connection(("127.0.0.1", bridge.port), timeout=5)
    trickle.settimeout(5)
    start = time.monotonic()
    try:
        while time.monotonic() - start < 4:
            trickle.sendall(b"G")
            time.sleep(0.2)
    except OSError:
        pass                            # closed on it - as it should be
    assert time.monotonic() - start < 3.5, "the trickle was let go"
    trickle.close()


class KeepsAlive:
    """A plain-http server that keeps every connection open, whatever the
    request says - or whoever answers for one on the way. Notes each
    request's head and the connection it came on."""

    def __init__(self) -> None:
        self.heads: list[tuple[int, str]] = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.conns = 0
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            self.conns += 1
            threading.Thread(target=self._one, args=(c, self.conns), daemon=True).start()

    def _one(self, c: socket.socket, n: int) -> None:
        buf = b""
        try:
            while True:
                while b"\r\n\r\n" not in buf:
                    data = c.recv(65536)
                    if not data:
                        return
                    buf += data
                head, buf = buf.split(b"\r\n\r\n", 1)
                self.heads.append((n, head.decode("latin-1")))
                c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\nContent-Length: "
                          + str(len(TS)).encode() + b"\r\nConnection: keep-alive\r\n\r\n" + TS)
        except OSError:
            pass
        finally:
            c.close()

    def close(self) -> None:
        self.sock.close()


def _answer(s: socket.socket) -> bytes:
    """One answer of Content-Length's bytes, as a client keeping its
    connection reads it."""
    buf = b""
    while b"\r\n\r\n" not in buf:
        buf += s.recv(65536)
    head, body = buf.split(b"\r\n\r\n", 1)
    length = int(next(v for k, _s, v in (ln.partition(b":") for ln in head.split(b"\r\n"))
                      if k.strip().lower() == b"content-length").strip())
    while len(body) < length:
        body += s.recv(65536)
    return head + b"\r\n\r\n" + body


@pytest.mark.parametrize("way", ["plain", "alias"])
def test_each_request_on_a_kept_connection_is_read_as_one_of_its_own(monkeypatch, way):
    """A player keeps its connection to the bridge (FFmpeg does, for an HLS
    stream's segments) and asks again on it. The bridge read only the
    first request and piped the rest - the next one went to the server as
    it was, the bridge's key and an alias's token in it (an outside review
    of 1.7.3). Now each is read, its key checked, sent on a connection of
    its own as the first was, and answered."""
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(k, raising=False)
    server = KeepsAlive()
    bridge = net_bridge.Bridge(Route(family="ipv4"))
    try:
        real = f"http://127.0.0.1:{server.port}/live/USER/PASS/"
        if way == "alias":
            base = bridge.alias(real + "list.m3u8").rsplit("/", 1)[0] + "/"
        else:
            base = real
        host = base.split("/")[2]
        with socket.create_connection(("127.0.0.1", bridge.port), timeout=10) as s:
            for name in ("s1.ts", "s2.ts", "s3.ts"):
                s.sendall(f"GET {base}{name} HTTP/1.1\r\nHost: {host}\r\n{_login(bridge)}"
                          "Connection: keep-alive\r\n\r\n".encode())
                got = _answer(s)
                assert got.startswith(b"HTTP/1.1 200") and got.endswith(TS)
            # A request without the key on the same connection is asked for it.
            s.sendall(f"GET {base}s4.ts HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
            assert s.recv(4096).startswith(b"HTTP/1.1 407")
        assert [h.split("\r\n", 1)[0] for _n, h in server.heads] == [
            f"GET /live/USER/PASS/{n} HTTP/1.1" for n in ("s1.ts", "s2.ts", "s3.ts")]
        assert len({n for n, _h in server.heads}) == 3          # a connection each
        for _n, h in server.heads:
            assert bridge.secret not in h and "proxy-authorization" not in h.lower()
            assert ALIAS_WORD not in h and "connection: close" in h.lower()
        assert bridge.served == 3
    finally:
        bridge.close()
        server.close()


ALIAS_WORD = net_bridge.ALIAS_HOST


def test_a_request_body_the_bridge_cannot_tell_the_end_of_is_refused(case):
    bridge, inside = case
    target = f"127.0.0.1:{inside.port}"
    got = _ask(bridge, f"POST http://{target}/x HTTP/1.1\r\nHost: {target}\r\n{_login(bridge)}"
                       "Transfer-Encoding: chunked\r\n\r\n0\r\n\r\n")
    assert got.startswith(b"HTTP/1.1 400") and inside.requests == []
    assert net_bridge.body_length(b"Host: x\r\nContent-Length: 12") == 12
    assert net_bridge.body_length(b"Host: x") == 0
    for bad in (b"Content-Length: 1\r\nContent-Length: 2", b"Content-Length: x"):
        with pytest.raises(net_bridge.Refused):
            net_bridge.body_length(bad)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="no ffmpeg here")
@pytest.mark.parametrize("way", ["plain", "alias"])
def test_ffmpeg_keeping_its_connection_hands_the_server_no_key(monkeypatch, way):
    """The review's own case: the system's ffmpeg reads an HLS stream
    through the bridge from a plain-http server that keeps connections."""
    import os
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(k, raising=False)
    seen: list[str] = []
    playlist = (b"#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:2\n#EXTINF:2,\ns1.ts\n"
                b"#EXTINF:2,\ns2.ts\n#EXTINF:2,\ns3.ts\n#EXT-X-ENDLIST\n")

    def serve(c: socket.socket) -> None:
        buf = b""
        try:
            while True:
                while b"\r\n\r\n" not in buf:
                    data = c.recv(65536)
                    if not data:
                        return
                    buf += data
                head, buf = buf.split(b"\r\n\r\n", 1)
                seen.append(head.decode("latin-1"))
                m3u8 = b"m3u8" in head.split(b" ")[1]
                body = playlist if m3u8 else TS
                kind = b"application/vnd.apple.mpegurl" if m3u8 else b"video/mp2t"
                c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: " + kind + b"\r\nContent-Length: "
                          + str(len(body)).encode() + b"\r\nConnection: keep-alive\r\n\r\n" + body)
        except OSError:
            pass

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(16)

    def loop() -> None:
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=serve, args=(c,), daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()
    bridge = net_bridge.Bridge(Route(family="ipv4"))
    try:
        real = f"http://127.0.0.1:{srv.getsockname()[1]}/live/USER/PASS/list.m3u8"
        address = bridge.alias(real) if way == "alias" else real
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", address, "-t", "3",
                        "-f", "null", "-"], env={**os.environ, **net_bridge.child_env(bridge)},
                       timeout=60, capture_output=True, check=False)
        key = base64.b64encode(f"{net_bridge.USER}:{bridge.secret}".encode()).decode()
        assert len(seen) >= 2, seen
        assert not any(key in h or bridge.secret in h or ALIAS_WORD in h for h in seen), seen
        assert all(h.split(" ")[1].startswith("/live/USER/PASS/") for h in seen), seen
    finally:
        bridge.close()
        srv.close()


def test_a_bridge_for_a_program_that_checks_no_certificate_tunnels_nowhere_checked(monkeypatch):
    """A bridge handed to a program that checks no certificate itself (the
    recorder's ffmpeg, a cast's converter, server mode's copy) refuses a
    tunnel to an https host whose certificate is to be checked: what the
    bridge does not read for it under an alias is never fetched unchecked
    (an outside review of 1.7.3). Where the player would not check either -
    a home server, a source let play unchecked - as before; the player's
    own bridge, whose mpv checks every tunnel, as before."""
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(k, raising=False)
    opened: list = []
    sealed = net_bridge.Bridge(Route(), sealed=True)
    monkeypatch.setattr(sealed, "_open", lambda h, p: opened.append((h, p)) or (_ for _ in ()).throw(
        OSError("not here")))
    loose = net_bridge.Bridge(Route(), sealed=True, loose=True)
    monkeypatch.setattr(loose, "_open", lambda h, p: opened.append((h, p)) or (_ for _ in ()).throw(
        OSError("not here")))
    player = net_bridge.Bridge(Route())
    monkeypatch.setattr(player, "_open", lambda h, p: opened.append((h, p)) or (_ for _ in ()).throw(
        OSError("not here")))
    try:
        got = _ask(sealed, f"CONNECT cdn.example:443 HTTP/1.1\r\nHost: cdn.example:443\r\n{_login(sealed)}\r\n")
        assert got.startswith(b"HTTP/1.1 502") and opened == []
        assert any("no tunnel" in f for f in sealed.failures)
        # A server at home is not checked by the player either: tunnelled.
        _ask(sealed, f"CONNECT 192.168.1.5:443 HTTP/1.1\r\nHost: x\r\n{_login(sealed)}\r\n")
        assert opened == [("192.168.1.5", 443)]
        _ask(loose, f"CONNECT cdn.example:443 HTTP/1.1\r\nHost: x\r\n{_login(loose)}\r\n")
        _ask(player, f"CONNECT cdn.example:443 HTTP/1.1\r\nHost: x\r\n{_login(player)}\r\n")
        assert opened[1:] == [("cdn.example", 443), ("cdn.example", 443)]
    finally:
        for b in (sealed, loose, player):
            b.close()


def test_which_bridges_are_sealed(monkeypatch):
    """Every program the app starts on a stream gets a sealed bridge
    (hand_over, a recording's ffmpeg); the player's are not."""
    from dopeiptv.core import nerd
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(net_bridge, "_bridges", type(net_bridge._bridges)())
    nerd.install(None)
    src = {"_kind": "xtream", "_server": "http://provider.example"}
    url = "http://provider.example/live/u/p/1.m3u8"
    try:
        way = net_bridge.hand_over(src, url)
        assert way is not None and way.bridge.sealed and not way.bridge.loose
        way.close()
        loose = net_bridge.hand_over({**src, nerd.TLS_UNCHECKED: "true"}, url)
        assert loose is not None and loose.bridge.sealed and loose.bridge.loose
        px = net_bridge.player_proxy(src, url)
        mine = next(b for b in net_bridge._bridges.values() if b.address == px)
        assert not mine.sealed
    finally:
        for b in list(net_bridge._bridges.values()):
            b.close()


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="no ffmpeg here")
def test_ffmpeg_reaching_what_the_rewrite_left_is_refused(monkeypatch):
    """The real ffmpeg through a sealed bridge, its playlist naming an
    https host the bridge could not read for it (past HOSTS_MAX here): no
    tunnel, so nothing fetched with its certificate unchecked."""
    import os
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(net_bridge, "HOSTS_MAX", 0)
    body = b"#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\nhttps://cdn.example/seg.ts\n#EXT-X-ENDLIST\n"

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.apple.mpegurl")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_a):
            pass
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    tunnels: list = []
    real_pipe = net_bridge.pipe
    monkeypatch.setattr(net_bridge, "pipe", lambda a, b: tunnels.append(1) or real_pipe(a, b))
    bridge = net_bridge.Bridge(Route(), sealed=True)
    try:
        alias = bridge.alias(f"http://127.0.0.1:{srv.server_port}/live/u/p/1.m3u8")
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", alias, "-t", "1",
                        "-f", "null", "-"], env={**os.environ, **net_bridge.child_env(bridge)},
                       capture_output=True, timeout=60, check=False)
        assert tunnels == []
        assert any("cdn.example" in f and "no tunnel" in f for f in bridge.failures), bridge.failures
    finally:
        bridge.close()
        srv.shutdown()
