"""The local server the player plays an application-kept rewind buffer from.

Loopback only, on a port the system picks, and every path starts with a
token made for this session: nothing else on the machine - or the network -
can ask it for anything, and no provider address or account is in a URL it
serves. The player sees a plain HTTP live TS stream, as from a provider: no length
and no ranges, so it never tries to seek in it itself.
"""
from __future__ import annotations

import re
import secrets
import socket
import sys
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .dvr_store import SegmentStore
from .log import log
from .exclusive_bind import ExclusiveBindMixin, IdleTimeoutMixin

_PATH = re.compile(r"^/([A-Za-z0-9_-]+)/(?:s/(\d+)|(live))\.ts$")
# Join live this far behind the newest byte, so the player has something to start from.
LIVE_LEAD = 4.0
# How long a live request may wait for the provider's first bytes.
FIRST_DATA_WAIT = 25.0
# The player hanging up: a seek, a channel change, or giving up on a slow start.
_GONE = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError,
         socket.timeout)


class _Handler(IdleTimeoutMixin, BaseHTTPRequestHandler):
    # IdleTimeoutMixin: a connection that asks nothing is let go after a
    # while (the port is every program's on this computer); the answer has
    # no limit - a paused player reads nothing for as long as it is paused.
    server: "_Server"
    protocol_version = "HTTP/1.0"

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return      # not onto the app's stderr

    def _not_found(self) -> None:
        # A live request waits up to FIRST_DATA_WAIT for the provider; the player
        # has often hung up by then (the channel was changed), and the 404
        # to a closed socket raised out of the handler.
        try:
            self.send_error(404)
        except (*_GONE, OSError):
            pass

    def do_GET(self) -> None:  # noqa: N802 - the http.server API
        m = _PATH.match(self.path.split("?", 1)[0])
        owner = self.server.owner
        if m is None or not secrets.compare_digest(m.group(1), owner.token):
            self._not_found()
            return
        store = owner.store
        if m.group(3):
            seg = store.live_segment(LIVE_LEAD, current=True) if owner.wait_for_first() else None
            if seg is None:
                self._not_found()
                return
            seq = seg.seq
            owner.opened(seq, seg.t0)
        else:
            seq = int(m.group(2))
            t0 = None
            if seq in owner.finished:
                # Asked for again by itself at the end of its run (our own
                # player opens a dropped address anew): the run after it,
                # never the same seconds over and over.
                seg = store.next_run_after(0.0, seq) or (
                    store.next_run_after(0.0, seq) if owner.wait_for_first() else None)
                if seg is None:
                    self._not_found()
                    return
                seq, t0 = seg.seq, seg.t0
            owner.opened(seq, t0)
        reader = store.read_from(seq)
        try:
            first = next(reader, None)
            if first is None:
                self._not_found()
                return
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(first)
            for chunk in reader:
                if owner.stopping:
                    break
                self.wfile.write(chunk)
            else:
                if m.group(2):
                    owner.finished.update((int(m.group(2)), seq))
        except (*_GONE, OSError):
            pass        # the player went away (a seek, a channel change)
        finally:
            reader.close()


class _Server(ExclusiveBindMixin, ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, owner: "LocalServer") -> None:
        self.owner = owner
        super().__init__(("127.0.0.1", 0), _Handler)

    def handle_error(self, request, client_address) -> None:
        # socketserver's own prints a traceback on the terminal for every
        # request that fails - a whole screen for the player hanging up.
        exc = sys.exc_info()[1]
        if isinstance(exc, _GONE):
            return
        log.debug("dvr server: a request failed: %r", exc)


class LocalServer:
    def __init__(self, store: SegmentStore,
                 gave_up: Callable[[], bool] | None = None) -> None:
        self.store = store
        # The provider connection gave up: nothing more is coming, so a
        # live request is answered at once instead of after FIRST_DATA_WAIT.
        self._gave_up = gave_up or (lambda: False)
        self.token = secrets.token_urlsafe(18)
        self.stopping = False
        self.last_opened: int | None = None
        self.finished: set[int] = set()     # read from there to the end of the run
        self.last_opened_t0: float | None = None
        self._srv = _Server(self)
        self.port = self._srv.server_address[1]
        self._thread = threading.Thread(
            target=self._srv.serve_forever, kwargs={"poll_interval": 0.25},
            name="dvr-server", daemon=True)
        self._thread.start()

    def url(self, seq: int) -> str:
        self.finished.discard(seq)
        return f"http://127.0.0.1:{self.port}/{self.token}/s/{seq}.ts"

    def live_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/{self.token}/live.ts"

    def wait_for_first(self, timeout: float = FIRST_DATA_WAIT) -> bool:
        """Until the provider's first bytes, or until nothing more can come
        (its connection gave up, the store closed)."""
        end = time.monotonic() + timeout
        while not self.store.wait_for_data(max(0.0, min(0.25, end - time.monotonic()))):
            if (self.stopping or self.store.closed or self.store.ended
                    or time.monotonic() >= end or self._gave_up()):
                return False
        return not self.stopping

    def opened(self, seq: int, t0: float | None) -> None:
        self.last_opened = seq
        self.last_opened_t0 = t0

    def close(self) -> None:
        self.stopping = True
        try:
            self._srv.shutdown()
        except Exception:
            pass
        try:
            self._srv.server_close()
        except Exception:
            pass
