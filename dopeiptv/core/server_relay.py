"""The app's own relay on loopback for a recording of the home server - or
a file of its library (``<key>/<l_ id>.<format>``, core/server_link.
open_library_file), or a song of its music (``<key>/<t_ id>.<format>``,
core/server_songs.open_file) -: the player
plays ``http://127.0.0.1:<port>/<key>/<recording id>.<format>`` and the
relay asks the paired server for it over TLS to its pin alone
(core/server_link.open_file) - the player itself cannot pin a key. A live channel
watched through the server (core/server_watch.py) is read the same way by
the rewind buffer: ``<key>/w_<alias>.ts``, an alias of the relay's own for
the server's session (``watch``, ``point``, ``forget``), its stream opened
with the device's token (core/server_link.open_session_stream). No Qt.

Loopback only, on a port the system picks; every path starts with a key of
this relay's (24 bytes from ``secrets``, compared in constant time), so
nothing else on the computer or the network can ask it for anything; a
request under a Host that is not this computer's, or that a web page sent
(core/home_gate.cross_site), is refused. It hands on GET and HEAD alone,
one ``Range`` of its own form and nothing else of the request - never a
header of the player's to the server, never the device's token to the player; of the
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
is in no program's arguments: the in-app player is in this very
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
from typing import Any, Callable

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
#: A file of the server's library (services/server_library.py): its id and
#: format (core/server_link.LIB_FORMATS).
_LIB = re.compile(r"/([A-Za-z0-9_-]{32})/(l_[0-9a-f]{20})\.([a-z0-9]{2,4})")
_TITLE = re.compile(r"/([A-Za-z0-9_-]{32})/(s_[0-9a-f]{20})\.(mp4|mkv)")
_MOVIE = re.compile(r"/([A-Za-z0-9_-]{32})/(m_[0-9a-f]{24})\.(mp4|mkv)")
# A virtual programme is identified by its channel and server slot time.
_VIRTUAL = re.compile(r"/([A-Za-z0-9_-]{32})/(v_[0-9a-f]{32}_[0-9]{1,14})"
                      r"\.(mp4|ts|m2ts|mts|mkv|webm|avi|mov|m4v)")
#: A song of the server's music (services/server_music.py): its id and
#: format (core/server_songs.FORMATS).
_SONG = re.compile(r"/([A-Za-z0-9_-]{32})/(t_[0-9a-f]{20})\.([a-z0-9]{2,5})")
#: A song's type by its format; another format's is said as plain bytes.
SONG_TYPES = {"mp3": "audio/mpeg", "flac": "audio/flac", "m4a": "audio/mp4", "m4b": "audio/mp4",
              "alac": "audio/mp4", "aac": "audio/aac", "ogg": "audio/ogg", "oga": "audio/ogg",
              "opus": "audio/ogg", "wav": "audio/wav", "aiff": "audio/aiff", "aif": "audio/aiff",
              "mka": "audio/x-matroska", "wma": "audio/x-ms-wma", "mp2": "audio/mpeg",
              "ac3": "audio/ac3"}
#: A live channel watched through the server (core/server_watch.py): an
#: alias of the relay's own for the server's session, so the rewind buffer's
#: address stays the same when the session is asked for again.
_WATCH = re.compile(r"/([A-Za-z0-9_-]{32})/(w_[0-9a-f]{20})\.ts")
#: The most aliases at once (one per channel watched, multiview's cells).
WATCH_MAX = 16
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
        path = self.path.split("?", 1)[0]
        w = _WATCH.fullmatch(path)
        if w is not None:
            if not hmac.compare_digest(w.group(1).encode(), relay.key.encode()):
                self._plain(404)
                return
            self._watch(method, relay, w.group(2))
            return
        m = (_PATH.fullmatch(path) or _LIB.fullmatch(path) or _MOVIE.fullmatch(path)
             or _TITLE.fullmatch(path) or _SONG.fullmatch(path) or _VIRTUAL.fullmatch(path))
        if m is None or not hmac.compare_digest(m.group(1).encode(), relay.key.encode()):
            self._plain(404)
            return
        lib = m.group(2).startswith("l_")
        song = m.group(2).startswith("t_")
        given = str(self.headers.get("Range") or "").replace(" ", "")
        want = given if _RANGE.fullmatch(given) else ""
        if relay.owner is not None:
            self.close_connection = True
            if (m.group(2), m.group(3)) != (relay.owner.ident, relay.owner.fmt):
                self._plain(404)
                return
            relay.owner.play(self, method, want)
            return
        paired = relay.paired
        if paired is None:
            self._plain(404)
            return
        from . import server_songs
        from .server_link import (
            LIB_FORMATS, LinkError, open_file, open_library_file, open_movie,
            open_session_file, open_virtual,
        )
        if (lib and m.group(3) not in LIB_FORMATS) or (song and m.group(3)
                                                       not in server_songs.FORMATS):
            self._plain(404)
            return
        try:
            opener = (open_session_file if m.group(2).startswith("s_") else
                      open_virtual if m.group(2).startswith("v_") else
                      open_movie if m.group(2).startswith("m_") else
                      server_songs.open_file if song else open_library_file if lib else open_file)
            status, head, resp, conn = opener(paired, m.group(2), want, method)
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
                self.send_header("Content-Type",
                                 (SONG_TYPES if song else TYPES).get(
                                     m.group(3), "application/octet-stream"))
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

    def _watch(self, method: str, relay: "Relay", alias: str) -> None:
        """A session's stream for the rewind buffer: the server's own, read
        as it comes, its status alone handed on - nothing of the request's."""
        paired, sid = relay.paired, relay.session_of(alias)
        if paired is None or not sid:
            self._plain(404)
            return
        from .server_link import LinkError, open_session_stream
        try:
            status, _head, resp, conn = open_session_stream(paired, sid, method)
        except LinkError as e:
            relay.say(e.code)
            self._plain(502)
            told = relay.on_gone
            if told is not None and e.gone:
                told(alias)
            return
        try:
            if status != 200:
                self._plain(404 if status in (401, 404) else 503 if status == 503 else 502)
                return
            self.close_connection = True
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            if method == "HEAD":
                return
            while relay.session_of(alias) == sid:
                chunk = resp.read1(CHUNK) if hasattr(resp, "read1") else resp.read(CHUNK)
                if not chunk:
                    break
                self.wfile.write(chunk)
        except (*_GONE, OSError):
            pass
        except Exception as e:  # noqa: BLE001 - one request, never the relay
            relay.say(type(e).__name__)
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

    def __init__(self, paired: Any, idle_s: float = IDLE_S, *, owner: Any = None) -> None:
        self.owner = owner
        self.paired = paired
        self.idle_s = idle_s
        self.key = secrets.token_urlsafe(24)
        register_secrets(self.key)      # an address the player logs never says it
        self._active = 0
        self._held = False
        self._last = time.monotonic()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._said: set[str] = set()
        #: Watch aliases (``watch``): alias -> the server's session id.
        self._watching: dict[str, str] = {}
        #: Told, on the relay's thread, each time a watch alias found no
        #: server program at all (the home address refused the connection).
        self.on_gone: Callable[[str], None] | None = None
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

    def library_url(self, lid: str, fmt: str) -> str:
        """A file of the server's library (core/server_link.LibItem)."""
        from .server_link import LIB_FORMATS
        return f"{self.prefix}{lid}.{fmt if fmt in LIB_FORMATS else 'mkv'}"

    def music_url(self, tid: str, fmt: str) -> str:
        """A song of the server's music (core/server_songs.py), by its id."""
        return f"{self.prefix}{tid}.{fmt}"

    def virtual_url(self, ident: str, fmt: str) -> str:
        """One broadcast slot on a shared channel (server_link.VirtualSlot)."""
        path = f"/{self.key}/{ident}.{fmt}"
        if not _VIRTUAL.fullmatch(path):
            raise ValueError("invalid virtual slot")
        return f"http://127.0.0.1:{self.port}{path}"

    def owns(self, url: object) -> bool:
        """Whether *url* is one of this relay's addresses."""
        return isinstance(url, str) and url.startswith(self.prefix)

    def watch(self, sid: str) -> str:
        """An alias of the relay's for the server's session *sid* - its
        address for the rewind buffer (``watch_url``). The oldest goes past
        WATCH_MAX."""
        alias = "w_" + secrets.token_hex(10)
        with self._lock:
            while len(self._watching) >= WATCH_MAX:
                self._watching.pop(next(iter(self._watching)))
            self._watching[alias] = sid
            self._last = time.monotonic()
        return alias

    def point(self, alias: str, sid: str) -> bool:
        """*alias* now reads session *sid* (the session asked for again):
        what reads it goes on from the new one at its next connection.
        False for an alias that is gone."""
        with self._lock:
            if alias not in self._watching:
                return False
            self._watching[alias] = sid
            return True

    def forget(self, alias: str) -> None:
        with self._lock:
            self._watching.pop(alias, None)

    def session_of(self, alias: str) -> str:
        with self._lock:
            return self._watching.get(alias, "")

    def watching(self) -> bool:
        """Whether any watch alias is live (the relay is not let go)."""
        with self._lock:
            return bool(self._watching)

    def watch_url(self, alias: str) -> str:
        return f"{self.prefix}{alias}.ts"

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
            log.info("home server relay: not read from the server (%s)", why)

    def _serve(self) -> None:
        try:
            while not self._stop.is_set():
                self._srv.handle_request()
                with self._lock:
                    idle = (not self._held and self._active <= 0 and not self._watching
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
        with self._lock:
            self._watching.clear()      # a channel read through it ends with it
        t = self._thread
        if wait and t is not threading.current_thread():
            t.join(2.0)
