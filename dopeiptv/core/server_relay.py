"""The app's own relay on loopback for a recording of the home server: mpv
plays ``http://127.0.0.1:<port>/<key>/<recording id>.<format>`` and the
relay asks the paired server for it over TLS to its pin alone
(core/server_link.open_file) - mpv itself cannot pin a key. No Qt.

Loopback only, on a port the system picks; every path starts with a key of
this relay's (24 bytes from ``secrets``, compared in constant time), so
nothing else on the computer or the network can ask it for anything; a
request under a Host that is not this computer's, or that a web page sent
(core/home_gate.cross_site), is refused. It hands on GET and HEAD alone,
one ``Range`` of its own form and nothing else of the request - never a
header of mpv's to the server, never the device's token to mpv; of the
answer only its status (200, 206, 416), its length and range (checked),
``Accept-Ranges`` and a type of its own by the recording's format. The
recording is read as it comes, ``CHUNK`` at a time.

It starts when a recording of the server first plays and ends by itself
once no connection has been open for ``IDLE_S`` - its thread, which looks
every half second, does not outlive it, so none runs once nothing has played
from the server for that long. While the in-app player has one of its
addresses loaded the window holds it (``hold``): a recording paused for
longer than that - the server's own connection long gone - goes on from the
same address when it is played again; let go as that playback ends, it is
closed (``close``) unless an external player was handed an address. The key
is in no program's arguments: the in-app player is libmpv, in this very
process; an external player is handed the address in a private file
(media/players.py).
"""
from __future__ import annotations

import hmac
import re
import secrets
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from . import home_gate
from .exclusive_bind import ExclusiveBindMixin, IdleTimeoutMixin
from .log import log, register_secrets

#: Seconds without a connection before the relay ends.
IDLE_S = 600.0
CHUNK = 64 * 1024
TYPES = {"mp4": "video/mp4", "ts": "video/mp2t", "m2ts": "video/mp2t",
         "mkv": "video/x-matroska", "webm": "video/webm", "avi": "video/x-msvideo",
         "mov": "video/quicktime"}
_PATH = re.compile(r"/([A-Za-z0-9_-]{32})/(r_[0-9a-f]{20})\.(" + "|".join(TYPES) + r")")
_RANGE = re.compile(r"bytes=\d{0,18}-\d{0,18}")
_CONTENT_RANGE = re.compile(r"bytes (?:\d{1,18}-\d{1,18}|\*)/\d{1,18}")
_LENGTH = re.compile(r"\d{1,18}")
_GONE = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, socket.timeout,
         TimeoutError)


class _Handler(IdleTimeoutMixin, BaseHTTPRequestHandler):
    server: "_Server"
    protocol_version = "HTTP/1.1"
    idle_timeout = 30.0

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - stdlib hook
        return

    def _plain(self, status: int) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
        except (*_GONE, OSError):
            pass

    def do_GET(self) -> None:  # noqa: N802 - the http.server API
        self._relay("GET")

    def do_HEAD(self) -> None:  # noqa: N802
        self._relay("HEAD")

    def _relay(self, method: str) -> None:
        relay = self.server.relay
        relay.touch(+1)
        try:
            self._one(method, relay)
        finally:
            relay.touch(-1)

    def _one(self, method: str, relay: "Relay") -> None:
        host = str(self.headers.get("Host") or "")
        if host not in (f"127.0.0.1:{relay.port}", f"localhost:{relay.port}") \
                or home_gate.cross_site(self.headers, host):
            self._plain(403)
            return
        m = _PATH.fullmatch(self.path.split("?", 1)[0])
        if m is None or not hmac.compare_digest(m.group(1).encode(), relay.key.encode()):
            self._plain(404)
            return
        paired = relay.paired
        if paired is None:
            self._plain(404)
            return
        given = str(self.headers.get("Range") or "").replace(" ", "")
        want = given if _RANGE.fullmatch(given) else ""
        from .server_link import LinkError, open_file
        try:
            status, head, resp, conn = open_file(paired, m.group(2), want, method)
        except LinkError as e:
            relay.say(e.code)
            self._plain(502)
            return
        try:
            if status not in (200, 206, 416):
                self._plain(404 if status == 404 else 502)
                return
            self.send_response(status)
            length = str(head.get("content-length") or "")
            rng = str(head.get("content-range") or "")
            if _LENGTH.fullmatch(length):
                self.send_header("Content-Length", length)
            else:
                self.close_connection = True
            if _CONTENT_RANGE.fullmatch(rng):
                self.send_header("Content-Range", rng)
            if status != 416:
                self.send_header("Content-Type", TYPES[m.group(3)])
                self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if method == "HEAD" or status == 416:
                return
            while True:
                chunk = resp.read(CHUNK)
                if not chunk:
                    break
                self.wfile.write(chunk)
        except (*_GONE, OSError):
            self.close_connection = True
        except Exception as e:  # noqa: BLE001 - one request, never the relay
            relay.say(type(e).__name__)
            self.close_connection = True
        finally:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass


class _Server(ExclusiveBindMixin, ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, relay: "Relay") -> None:
        self.relay = relay
        super().__init__(("127.0.0.1", 0), _Handler)

    def verify_request(self, request: Any, client_address: Any) -> bool:
        return home_gate.this_computer(str(client_address[0]) if client_address else "")

    def handle_error(self, request: Any, client_address: Any) -> None:
        exc = sys.exc_info()[1]
        if not isinstance(exc, (*_GONE, OSError)):
            log.debug("home server relay: a request failed: %s", type(exc).__name__)


class Relay:
    """The relay for the paired server *paired* (core/server_link.Paired;
    the window may hand it another, or None, as it is paired again or
    forgotten)."""

    def __init__(self, paired: Any, idle_s: float = IDLE_S) -> None:
        self.paired = paired
        self.idle_s = idle_s
        self.key = secrets.token_urlsafe(24)
        register_secrets(self.key)      # an address mpv logs never says it
        self._active = 0
        self._held = False
        self._last = time.monotonic()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._said: set[str] = set()
        self._srv = _Server(self)
        self.port = int(self._srv.server_address[1])
        self._srv.timeout = 0.5
        self._thread = threading.Thread(target=self._serve, name="server-relay", daemon=True)
        self._thread.start()

    @property
    def running(self) -> bool:
        return not self._stop.is_set()

    @property
    def prefix(self) -> str:
        return f"http://127.0.0.1:{self.port}/{self.key}/"

    def url(self, rid: str, fmt: str) -> str:
        return f"{self.prefix}{rid}.{fmt if fmt in TYPES else 'ts'}"

    def owns(self, url: object) -> bool:
        """Whether *url* is one of this relay's addresses."""
        return isinstance(url, str) and url.startswith(self.prefix)

    def touch(self, delta: int) -> None:
        with self._lock:
            self._active += delta
            self._last = time.monotonic()

    def hold(self, on: bool) -> None:
        """Held, the relay does not end by itself however long nothing
        reads it (the in-app player has one of its addresses loaded); let go,
        it ends ``idle_s`` after the last connection as before."""
        with self._lock:
            self._held = bool(on)
            self._last = time.monotonic()

    @property
    def held(self) -> bool:
        with self._lock:
            return self._held

    def idle(self) -> bool:
        """No connection open now."""
        with self._lock:
            return self._active <= 0

    def say(self, why: str) -> None:
        if why not in self._said and len(self._said) < 16:
            self._said.add(why)
            log.info("home server relay: a recording not read from the server (%s)", why)

    def _serve(self) -> None:
        try:
            while not self._stop.is_set():
                self._srv.handle_request()
                with self._lock:
                    idle = (not self._held and self._active <= 0
                            and time.monotonic() - self._last > self.idle_s)
                if idle:
                    break
        finally:
            self._stop.set()
            try:
                self._srv.server_close()
            except OSError:
                pass

    def close(self, wait: bool = True) -> None:
        """Ended: no new connection is taken (one open reads on to its end).
        *wait* False for the window's thread: the relay's own thread closes
        its socket within half a second."""
        self._stop.set()
        t = self._thread
        if wait and t is not threading.current_thread():
            t.join(2.0)
