"""A small HTTP server in the app (Nerd > Remote and sharing): the remote
API - what is playing, play, pause, volume, the next channel, TV mode on
or off and its keys (``/api/tv`` {"mode": "on"}, ``/api/tv_key``
{"action": "up"}) - and, when sharing is on, the user's channels as one
playlist and one guide for other players on the network.

Off unless the user turns it on. It listens on this computer only unless
they choose the home network - then a client at any private address is let
in (core/home_net.py: every part of a network split in VLANs, not only the
one this computer is on), a public one never - and every request carries the token
(``Authorization: Bearer``, ``X-Dopeiptv-Token`` or ``?token=``), so a web
page in a browser cannot drive the player and a stranger on the network
gets nothing. Reading is GET; anything that changes something is POST.

Two tokens: the remote API's (``token``) opens ``/api/`` and the calendar;
the shared lists' (``share_token``) - written into every address of the
playlist a TV, Kodi or VLC keeps - opens the playlist, the guide and the
streams alone. Neither opens the other's (as server mode splits its own:
services/home_server._authorized).

The server knows nothing about the window: *call(action, params)* does the
work (the window hands it to its own thread), and *share* - an object with
``m3u(base, token)``, ``stream_url(source_id, stream_id)`` and
``guide(gz)`` - answers the shared lists.
"""

from __future__ import annotations

import json
import secrets
import socket
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Iterable
from urllib.parse import parse_qs, quote, urlsplit

from . import home_gate, home_net, safe_json
from .log import log
from .nerd_check import FAIL, OK, WARN, Check
from .exclusive_bind import ConnectionLimitMixin, ExclusiveBindMixin

DEFAULT_PORT = 3673            # D-O-P-E on a phone's keypad
PORT_KEY = "nerd_remote_port"
#: The shared lists' own token (``RemoteServer.share_token``): never synced
#: (core/sync.py leaves every token out) nor in a backup (core/backup.py).
SHARE_TOKEN_KEY = "nerd_share_token"
MAX_BODY = 64 * 1024
API_VERSION = 1
# Seconds a connection may sit without a byte coming or going: a client on
# the network that opens one and says nothing no longer holds a thread.
REQUEST_TIMEOUT = 15

# What the remote API answers: (method, path) -> the window's action.
READ = {"/api/status": "status", "/api/channels": "channels", "/api/sources": "sources",
        "/api/profiles": "profiles"}
WRITE = {"/api/play": "play", "/api/pause": "pause", "/api/resume": "resume",
         "/api/toggle": "playpause", "/api/stop": "stop", "/api/next": "next",
         "/api/previous": "previous", "/api/volume": "volume", "/api/seek": "seek",
         "/api/raise": "raise", "/api/tv": "tv", "/api/tv_key": "tv_key",
         "/api/profile": "profile"}
SHARE = ("/playlist.m3u", "/guide.xml", "/guide.xml.gz")
CALENDAR = "/calendar.ics"


def new_token() -> str:
    return secrets.token_urlsafe(24)


def is_shared(path: str) -> bool:
    """Whether *path* is one of the shared lists or a stream of theirs -
    what the share's token opens."""
    return path in SHARE or path.startswith("/stream/")


def lan_addresses() -> list[str]:
    """This machine's IPv4 address on the network it would reach the
    internet through (nothing is sent: a UDP socket is only pointed)."""
    out: list[str] = []
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))
        ip = s.getsockname()[0]
        if ip and not ip.startswith("127."):
            out.append(ip)
    except OSError:
        pass
    finally:
        s.close()
    return out


#: What every answer says: never sniffed for another type, and no address of
#: ours (the token may be in it) handed on as a referrer.
SAFE_HEADERS = {"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}


def header_safe(url: str) -> str:
    """*url* as a header's value: what is no printable ASCII written as
    %XX. A source's address goes out as a redirect's Location, and a line
    break in one would have been the end of that header and the start of
    another of the address's own choosing."""
    if all(33 <= ord(c) < 127 for c in url):
        return url
    return quote(url, safe="%/:=&?~#+!$,;'@()*[]")


class _Server(ConnectionLimitMixin, ExclusiveBindMixin, ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address) -> None:
        import sys
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, BrokenPipeError, TimeoutError,
                            ConnectionAbortedError)):
            return
        log.info("remote: a request failed (%s)", exc)


#: The client whose request a server thread answers (``asker``).
_ASKER = threading.local()


def asker() -> str:
    """The address of the client whose request this thread is answering -
    for *call* to tell this computer from a device at home; "" outside a
    request."""
    return str(getattr(_ASKER, "who", "") or "")


class RemoteServer:
    """The server; *remote* and *share* say which half answers."""

    def __init__(self, host: str, port: int, token: str,
                 call: Callable[[str, dict], Any], share: Any = None,
                 remote: bool = True, calendar: Callable[[], str] | None = None,
                 share_token: str = "") -> None:
        self.host, self.port, self.token = host, int(port), token
        # The shared lists' own token: every address in the playlist holds
        # it, so it opens the playlist, the guide and the streams alone.
        self.share_token = share_token
        self.call, self.share, self.remote = call, share, remote
        # The reminders and recordings as iCalendar (core/ical.py), with
        # remote control on: GET /calendar.ics?token=...
        self.calendar = calendar
        self._httpd: _Server | None = None
        self._thread: threading.Thread | None = None
        # Per client address: a request budget (a device at home cannot keep
        # the window's thread busy), and ten wrong tokens in a minute shut it
        # out for ten minutes - never this computer, whose scripts ask by
        # loopback (home_gate.RateLimiter). Every other address together
        # has a budget too: a device that asks from address after address
        # cannot take the server down (429).
        self.limits = home_gate.RateLimiter(total_rate=home_gate.SERVER_RATE,
                                            total_burst=home_gate.SERVER_BURST,
                                            spare=home_gate.this_computer)

    @property
    def running(self) -> bool:
        return self._httpd is not None

    def start(self) -> None:
        """Listen; OSError when the port is taken (the caller says so)."""
        handler = _make_handler(self)
        httpd = _Server((self.host, self.port), handler)
        self.port = httpd.server_address[1]
        self._httpd = httpd
        self._thread = threading.Thread(target=httpd.serve_forever, name="dopeiptv-remote",
                                        daemon=True)
        self._thread.start()
        log.info("remote: listening on %s:%d (%s%s)", self.host, self.port,
                 "remote control" if self.remote else "",
                 (" + " if self.remote else "") + "sharing" if self.share is not None else "")

    def stop(self) -> None:
        httpd, self._httpd = self._httpd, None
        if httpd is None:
            return
        httpd.shutdown()
        httpd.server_close()
        log.info("remote: stopped")

    def authorized(self, given: str, path: str = "/") -> bool:
        """Whether *given* opens *path*: the shared lists and their streams
        by the share's token alone, everything else (``/api/``, the
        calendar) by the remote API's alone - ``/`` by either (it says only
        what answers)."""
        if is_shared(path):
            return home_gate.token_ok(given, self.share_token)
        if path == "/":
            return home_gate.token_ok(given, self.token, self.share_token)
        return home_gate.token_ok(given, self.token)

    def base(self, host_header: str | None, own: str = "") -> str:
        """This server's address as a playlist writes it: under the Host
        the client asked by when that is a home network's name or an
        address (home_net.host_for_addresses), else at the address the
        client reached this computer at (*own*). Never under whatever Host
        a request carries: every stream address in the playlist holds the
        token, and would send it - and the player - wherever that Host
        points."""
        named = home_net.host_for_addresses(host_header)
        if named:
            return f"http://{named}"
        ip = own if home_net._ip(own) is not None and own not in ("0.0.0.0", "::") else "127.0.0.1"
        return f"http://[{ip}]:{self.port}" if ":" in ip else f"http://{ip}:{self.port}"

    @staticmethod
    def client_ok(address: str, own: str = "") -> bool:
        """This computer or the home network, whichever part of it (*own*:
        the address the client reached us at - the same is this computer)."""
        return home_gate.at_home(address, own)


_own = home_gate.own_address


def _make_handler(server: RemoteServer) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "dopeIPTV"
        sys_version = ""
        timeout = REQUEST_TIMEOUT

        def log_message(self, fmt, *args):     # noqa: A003 - stdlib hook
            pass

        # -- answers -----------------------------------------------------------
        def _send(self, code: int, body: bytes, ctype: str,
                  extra: dict[str, str] | None = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in {**SAFE_HEADERS, **(extra or {})}.items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, code: int, obj: Any) -> None:
            self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")

        def _stream(self, ctype: str, chunks: Iterable[bytes]) -> None:
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            for k, v in SAFE_HEADERS.items():
                self.send_header(k, v)
            self.end_headers()
            if self.command == "HEAD":
                return
            for chunk in chunks:
                if chunk:
                    self.wfile.write(chunk)

        # -- the request ---------------------------------------------------------
        def _params(self, query: dict[str, list[str]]) -> dict[str, Any] | None:
            params: dict[str, Any] = {k: v[0] for k, v in query.items() if k != "token" and v}
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return None
            if length < 0 or length > MAX_BODY:
                return None
            if length:
                raw = self.rfile.read(length)
                ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if ctype == "application/x-www-form-urlencoded":
                    params.update({k: v[0] for k, v in parse_qs(raw.decode("utf-8", "replace")).items() if v})
                elif raw.strip():
                    try:
                        body = safe_json.loads(raw)
                    except ValueError:
                        return None
                    if not isinstance(body, dict):
                        return None
                    params.update(body)
            return params

        def _handle(self, method: str) -> None:
            _ASKER.who = str(self.client_address[0])
            try:
                self._answer(method)
            finally:
                _ASKER.who = ""

        def _answer(self, method: str) -> None:
            who = str(self.client_address[0])
            host = self.headers.get("Host")
            # A web page whose own name a DNS rebinding pointed here asks
            # under that public name: never answered, token or not - nor a
            # web page in a browser here or at home (a fetch, a form; Home
            # Assistant, scripts and players send no Origin) - and both are
            # turned away before their tries use up the budget.
            turned = home_gate.front(who, _own(self), host, server.limits, admits=server.client_ok,
                                     foreign=home_gate.cross_site(self.headers, host))
            if turned == home_gate.AWAY:
                self._json(403, {"error": "only this computer and the home network"})
                return
            if turned == home_gate.FOREIGN_HOST:
                self._json(403, {"error": "ask by this computer's address or a home name"})
                return
            if turned == home_gate.CROSS_SITE:
                self._json(403, {"error": "not for a web page"})
                return
            if turned == home_gate.TOO_OFTEN:
                self._json(429, {"error": "too many requests - try again later"})
                return
            try:
                parts = urlsplit(self.path)
            except ValueError:
                # "http://[x/": no address at all - answered, never raised
                # out of the request (a line in the log for each).
                self._json(400, {"error": "not an address"})
                return
            path = parts.path.rstrip("/") or "/"
            query = parse_qs(parts.query, keep_blank_values=False)
            if not server.authorized(home_gate.given_token(self.headers, query), path):
                # A wrong token is slowed a little; the right one is 32
                # random characters, so this is manners, not the lock.
                home_gate.wrong_token(server.limits, who, self.headers,
                                      here=home_gate.this_computer(who),
                                      said="remote: an address on the network kept guessing "
                                           "the token")
                time.sleep(0.25)
                self._json(401, {"error": "unauthorized", "hint": "the token is in Settings > Nerd"})
                return
            if is_shared(path) and method in ("GET", "HEAD"):
                try:
                    if path in SHARE:
                        self._share(path)
                    else:
                        self._redirect_stream(path)
                except TimeoutError:
                    self._json(503, {"error": "the app is busy - try again"})
                except (BrokenPipeError, ConnectionResetError):
                    pass
                except Exception as e:
                    log.warning("remote: %s failed: %s", path.split("/")[1], e)
                    self._json(502, {"error": type(e).__name__})
                return
            if path == "/" and method in ("GET", "HEAD"):
                self._json(200, {"app": "dopeIPTV", "api": API_VERSION,
                                 "remote": server.remote, "sharing": server.share is not None})
                return
            if path == CALENDAR and method in ("GET", "HEAD") and server.remote \
                    and server.calendar is not None:
                try:
                    text = server.calendar()
                except TimeoutError:
                    self._json(503, {"error": "the app is busy - try again"})
                    return
                except Exception as e:
                    log.warning("remote: the calendar failed: %s", e)
                    self._json(500, {"error": type(e).__name__})
                    return
                self._send(200, text.encode("utf-8"), "text/calendar; charset=utf-8",
                           {"Content-Disposition": 'inline; filename="dopeIPTV.ics"'})
                return
            if not server.remote or not (path in READ or path in WRITE):
                self._json(404, {"error": "not found"})
                return
            if (path in READ) != (method in ("GET", "HEAD")):
                self._json(405, {"error": "use GET to read and POST to change something"})
                return
            params = self._params(query)
            if params is None:
                self._json(400, {"error": "the body is not a JSON object"})
                return
            action = READ.get(path) or WRITE[path]
            try:
                result = server.call(action, params)
            except TimeoutError:
                self._json(503, {"error": "the app is busy - try again"})
                return
            except ValueError as e:
                self._json(400, {"error": str(e)})
                return
            except Exception as e:
                log.warning("remote: %s failed: %s", action, e)
                self._json(500, {"error": type(e).__name__})
                return
            self._json(200, result if isinstance(result, dict) else {"ok": True, "result": result})

        def _share(self, path: str) -> None:
            share = server.share
            if share is None:
                self._json(404, {"error": "sharing is off"})
                return
            if path == "/playlist.m3u":
                text = share.m3u(server.base(self.headers.get("Host"), _own(self)), server.share_token)
                self._send(200, text.encode("utf-8"), "audio/x-mpegurl; charset=utf-8")
                return
            gz = path.endswith(".gz")
            self._stream("application/gzip" if gz else "application/xml; charset=utf-8",
                         share.guide(gz))

        def _redirect_stream(self, path: str) -> None:
            share = server.share
            bits = path.split("/")
            if share is None or len(bits) != 4:
                self._json(404, {"error": "not found"})
                return
            from urllib.parse import unquote
            url = share.stream_url(unquote(bits[2]), unquote(bits[3]))
            if not url:
                self._json(404, {"error": "no such channel"})
                return
            self._send(302, b"", "text/plain", {"Location": header_safe(str(url))})

        def do_GET(self):      # noqa: N802 - stdlib hook
            self._handle("GET")

        def do_HEAD(self):     # noqa: N802
            self._handle("HEAD")

        def do_POST(self):     # noqa: N802
            self._handle("POST")

        def do_PUT(self):      # noqa: N802
            self._json(405, {"error": "use GET or POST"})

        do_DELETE = do_PUT
        do_PATCH = do_PUT

    return Handler


def stream_path(source_id: str, stream_id: Any) -> str:
    return f"/stream/{quote(str(source_id), safe='')}/{quote(str(stream_id), safe='')}"


# -- an address the remote API is asked to play --------------------------------------

#: The most addresses a name's answer is looked through.
_ANSWERS_MAX = 16
#: Schemes whose address names no host when it listens here (udp://@:1234).
_LISTENING = ("udp", "rtp")


def _resolved(host: str) -> list[str]:
    """The addresses *host* resolves to now; [] when it does not."""
    try:
        answers = socket.getaddrinfo(host, None, 0, socket.SOCK_STREAM)
    except (OSError, UnicodeError, ValueError):
        return []
    return [str(a[4][0]) for a in answers[:_ANSWERS_MAX]]


def play_refusal(url: str, resolve: Callable[[str], list[str]] | None = None) -> str:
    """Why the remote API does not play *url*: "this computer" or "a
    link-local host" (a router's own address, a cloud's metadata service)
    when the address names one - loopback in any spelling, localhost, this
    computer's name, 0.0.0.0, an IPv4 one inside IPv6, an empty host - or
    its name resolves to one now (*resolve*: the system's resolver). "" when
    it may be played. The home network stays: whoever asks is on it already.
    AceStream's engine on this computer (127.0.0.1:6878/ace/) is the one
    address of this computer played, as from a playlist. Never on the
    window's thread: a name is looked up."""
    from . import dest_guard, offline, stream_address
    text = str(url or "").strip()
    if stream_address.acestream(text):
        return ""
    gone = offline.stream_refusal(text)
    if gone:
        return gone                     # offline mode: not even looked up
    try:
        parts = urlsplit(text)
        host = (parts.hostname or "").rstrip(".")
    except ValueError:
        return dest_guard.THIS_COMPUTER
    if not host and parts.scheme.lower() in _LISTENING:
        return ""        # udp://@:1234 listens here: nothing is asked of this computer
    why = stream_address.host_refusal(text)
    if why:
        return why
    if not host:
        return dest_guard.THIS_COMPUTER     # http://:8080/ is this computer
    kind = dest_guard.named_kind(host)
    if kind in (dest_guard.THIS_COMPUTER, dest_guard.LINK_LOCAL):
        return kind
    if stream_address._ip(host) is not None:
        return ""
    for address in (resolve or _resolved)(host):
        kind = dest_guard.ip_kind(address)
        if kind in (dest_guard.THIS_COMPUTER, dest_guard.LINK_LOCAL):
            return kind
    return ""


# -- the Nerd page's line -----------------------------------------------------------

def check_server(host: str, port: int, token: str, remote: bool, sharing: bool,
                 running: bool, error: str = "") -> Check:
    """Ask the server as a client would: does it answer, with this token,
    and at which addresses."""
    if not (remote or sharing):
        return Check(WARN, "nerd_ck_remote_off", {})
    if not running:
        return Check(FAIL, "nerd_ck_remote_down", {"port": port}, error)
    local = f"http://127.0.0.1:{port}"
    lines: list[str] = []
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        req = urllib.request.Request(local + "/", headers={"Authorization": f"Bearer {token}"})
        with opener.open(req, timeout=5) as r:
            info = json.loads(r.read() or b"{}")
        lines.append(f"GET {local}/  →  {json.dumps(info)}")
    except Exception as e:
        return Check(FAIL, "nerd_ck_remote_noanswer", {"port": port}, f"GET {local}/  →  {e}")
    try:
        bad = urllib.request.Request(local + "/", headers={"Authorization": "Bearer wrong"})
        opener.open(bad, timeout=5)
        return Check(FAIL, "nerd_ck_remote_open", {}, "\n".join(lines + ["A wrong token was let in."]))
    except urllib.error.HTTPError as e:
        lines.append(f"A wrong token  →  {e.code} (refused, as it should be)")
    except Exception as e:
        lines.append(f"A wrong token  →  {e}")
    addresses = [f"http://127.0.0.1:{port}"]
    if host in ("0.0.0.0", "::"):
        addresses += [f"http://{ip}:{port}" for ip in lan_addresses()]
    lines.append("")
    lines.append("Addresses:")
    lines += [f"  {a}" for a in addresses]
    if remote:
        lines.append("")
        lines.append("Remote control, for example:")
        lines.append(f'  curl -H "Authorization: Bearer <token>" {addresses[-1]}/api/status')
        lines.append(f'  curl -X POST -H "Authorization: Bearer <token>" {addresses[-1]}/api/toggle')
        lines.append(f'  curl -X POST -H "Authorization: Bearer <token>" -d \'{{"channel": "SVT1"}}\' '
                     f"{addresses[-1]}/api/play")
        lines.append(f'  curl -X POST -H "Authorization: Bearer <token>" -d \'{{"number": 12}}\' '
                     f"{addresses[-1]}/api/play")
        lines.append(f'  curl -X POST -H "Authorization: Bearer <token>" -d \'{{"mode": "toggle"}}\' '
                     f"{addresses[-1]}/api/tv")
        lines.append(f'  curl -X POST -H "Authorization: Bearer <token>" -d \'{{"action": "down"}}\' '
                     f"{addresses[-1]}/api/tv_key")
        lines.append("")
        lines.append("Reminders and scheduled recordings, for a calendar to subscribe to:")
        lines.append(f"  {addresses[-1]}{CALENDAR}?token=<token>")
    if sharing:
        lines.append("")
        lines.append("For another player (the playlist's own token - not the remote control's):")
        lines.append(f"  {addresses[-1]}/playlist.m3u?token=<playlist token>")
        lines.append(f"  {addresses[-1]}/guide.xml.gz?token=<playlist token>")
    where = addresses[-1].split("//", 1)[1]
    return Check(OK, "nerd_ck_remote_ok", {"where": where}, "\n".join(lines))
