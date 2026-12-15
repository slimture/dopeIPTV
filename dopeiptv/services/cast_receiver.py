"""Cast to this computer: core/cast_receiver.py's MediaRenderer served on
the home network while Settings > Casting says so (ui/mw_cast_rx.py starts
and stops it, asks the person and plays).

- **Its HTTP server** (the description, the services' SCPDs, their SOAP
  control) listens on a port of its own (``PORTS``, the next free one
  else) with no token - a device's "Play to" has none to give. What
  guards it instead: only a device on one of this computer's own networks
  (core/home_net.LocalNetworks: never a public address, nor a VPN's peer
  or a neighbour's network behind a router) is answered, never through a
  proxy (``home_gate.forwarded``), never a web page (``home_gate.cross_site``
  - and SOAPAction is a header no page sends without a CORS preflight this
  server never answers), never under a Host that is no name of the home
  (a DNS rebinding's, ``home_gate.host_ok``); a request budget per address
  and for every address together; at most ``cr.BODY_MAX`` of a body, read
  within ``BODY_WAIT``; core/exclusive_bind.py's binding, connection caps
  and idle timeout. What it may do then is the core's: nothing plays
  before the person said yes in the window.
- **SSDP** on UDP 1900: the search answered - and the receiver announced
  (NOTIFY, again every ``ALIVE_EVERY``, a goodbye as it stops) - only
  toward this computer's own home networks: the group joined on their
  interfaces alone, a search from anywhere else unanswered, the app's own
  search from this computer too (its cast window would list itself).
  Without the port (another program holds it alone) devices do not find
  it; said in the log.
- No eventing (GENA): SUBSCRIBE is answered 501, and devices ask the state
  again, as they do of a renderer without it.
"""
from __future__ import annotations

import socket
import sys
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from ..core import cast_receiver as cr
from ..core import hdhr, home_gate, home_net
from ..core.exclusive_bind import ConnectionLimitMixin, ExclusiveBindMixin, IdleTimeoutMixin
from ..core.log import log
from ..core.num import digits
from ..providers import dlna
from .server_mdns import _IP_MULTICAST_ALL, _hear_own_groups, own_home

#: The HTTP server's ports, the first free one taken (0: the system's).
PORTS = (49182, 49183, 49184, 0)
SSDP_PORT = 1900
GROUP = "239.255.255.250"
#: The announcement again (its max-age is 1800 s), the own addresses read again.
ALIVE_EVERY = 600.0
ADDRESSES_S = 60.0
#: How long a request's body may take to come.
BODY_WAIT = 10.0
#: Refusals said in the log once per address and reason, at most this many.
REFUSED_MAX = 64


class _Http(ConnectionLimitMixin, ExclusiveBindMixin, ThreadingHTTPServer):
    daemon_threads = True
    max_connections = 64
    max_per_client = 16
    receiver: CastReceiver


class _Handler(IdleTimeoutMixin, BaseHTTPRequestHandler):
    server: _Http
    protocol_version = "HTTP/1.1"
    server_version = dlna.UA
    sys_version = ""

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003 - stdlib hook
        pass

    def version_string(self) -> str:
        return self.server_version

    def _send(self, code: int, body: bytes = b"", ctype: str = 'text/xml; charset="utf-8"',
              soap: bool = False) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        if soap:
            self.send_header("EXT", "")
        if code >= 400 and not soap:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _gate(self) -> bool:
        rx = self.server.receiver
        who = str(self.client_address[0])
        host = self.headers.get("Host")
        if home_gate.forwarded(self.headers):
            turned: str | None = home_gate.AWAY
        else:
            turned = home_gate.front(who, home_gate.own_address(self), host, rx.limiter,
                                     admits=rx.local.allows,
                                     foreign=home_gate.cross_site(self.headers, host))
        if turned is None:
            return True
        rx.refused(who, turned)
        self._send({home_gate.TOO_OFTEN: 429, home_gate.FOREIGN_HOST: 421}.get(turned, 403),
                   b"", "text/plain")
        return False

    def _path(self) -> str:
        return self.path.split("?", 1)[0]

    def do_GET(self) -> None:  # noqa: N802 - stdlib hook
        if not self._gate():
            return
        rx, path = self.server.receiver, self._path()
        if path == "/description.xml":
            self._send(200, cr.description(rx.friendly, rx.udn))
        elif path.startswith("/scpd/") and path.endswith(".xml") and path[6:-4] in cr.SERVICES:
            self._send(200, cr.scpd(path[6:-4]))
        else:
            self._send(404, b"", "text/plain")

    do_HEAD = do_GET

    def do_POST(self) -> None:  # noqa: N802 - stdlib hook
        if not self._gate():
            return
        rx, path = self.server.receiver, self._path()
        service = path[5:] if path.startswith("/ctl/") else ""
        if service not in cr.SERVICES:
            self._send(404, b"", "text/plain")
            return
        length = digits(str(self.headers.get("Content-Length") or "").strip(), 9)
        if length is None or length > cr.BODY_MAX:
            self._send(411 if length is None else 413, b"", "text/plain")
            return
        try:
            self._idle_limit(BODY_WAIT)
            body = self.rfile.read(length)
            self._idle_limit(None)
        except OSError:
            self.close_connection = True
            return
        if len(body) < length:
            self.close_connection = True
            return
        who = str(self.client_address[0])
        try:
            action, args = cr.read_soap(body, str(self.headers.get("SOAPAction") or ""), service)
            out = rx.renderer.control(service, action, args, who, cr.device_name(self.headers))
            self._send(200, cr.answer(service, action, out), soap=True)
        except cr.Fault as f:
            self._send(500, cr.fault(f.code, f.text), soap=True)


class CastReceiver:
    """The renderer on the home network while it runs: *renderer* the
    core's, *udn* its id ("uuid:..."), *friendly* its name - set again from
    the window's thread as the person renames it. *ssdp* False: no search
    answered, no announcement (a test's)."""

    def __init__(self, renderer: cr.Renderer, udn: str, friendly: str,
                 local: home_net.LocalNetworks | None = None, ssdp: bool = True,
                 ports: tuple[int, ...] = PORTS, ssdp_port: int = SSDP_PORT,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.renderer, self.udn, self.friendly = renderer, udn, friendly
        self.local = local or home_net.LocalNetworks()
        self.ports, self.ssdp_port, self._ssdp_on = ports, ssdp_port, ssdp
        self._clock = clock
        self.limiter = home_gate.RateLimiter(
            rate=10.0, burst=60.0, total_rate=40.0, total_burst=200.0, clock=clock,
            full_note="cast receiver: asked more often than its whole budget - answered 429")
        self._search_rate = home_gate.RateLimiter(
            rate=1.0, burst=8.0, total_rate=10.0, total_burst=40.0, clock=clock,
            full_note="cast receiver: searched more often than its whole budget - the rest "
                      "went unanswered")
        self.port = 0
        self._http: _Http | None = None
        self._sock: socket.socket | None = None
        self._threads: list[threading.Thread] = []
        self._stop = threading.Event()
        self._own: list[home_net.OwnAddress] = []
        self._own_at = -1e18
        self._joined: set[str] = set()
        self._said: set[tuple[str, str]] = set()

    # -- on and off ----------------------------------------------------------------
    def start(self) -> bool:
        """Listen; False when no port would take it (said in the log)."""
        error = ""
        for port in self.ports:
            try:
                self._http = _Http(("", port), _Handler)
                break
            except OSError as e:
                error = f"{type(e).__name__}: {e}"
        if self._http is None:
            log.warning("cast receiver: no port to listen on (%s)", error)
            return False
        self._http.receiver = self
        self.port = int(self._http.server_address[1])
        self._spawn(self._http.serve_forever, "cast-rx-http", 0.5)
        if self._ssdp_on:
            self._ssdp_start()
        log.info("cast receiver: on, port %d", self.port)
        return True

    def _spawn(self, target: Callable[..., Any], name: str, *args: Any) -> None:
        t = threading.Thread(target=target, args=args, name=name, daemon=True)
        t.start()
        self._threads.append(t)

    def stop(self) -> None:
        self._stop.set()
        self.renderer.close()
        s, self._sock = self._sock, None
        if s is not None:
            self._announce(s, alive=False)
            try:
                s.close()
            except OSError:
                pass
        http, self._http = self._http, None
        if http is not None:
            http.shutdown()
            http.server_close()
        for t in self._threads:
            t.join(timeout=1.0)
        self._threads.clear()
        log.info("cast receiver: off")

    def refused(self, who: str, why: str) -> None:
        if (who, why) not in self._said and len(self._said) < REFUSED_MAX:
            self._said.add((who, why))
            log.info("cast receiver: %s refused (%s)", who, why)

    # -- SSDP ---------------------------------------------------------------------
    def _ssdp_start(self) -> None:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            # 1900 is every UPnP program's on this computer: shared.
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            reuse_port = getattr(socket, "SO_REUSEPORT", None)
            if reuse_port is not None:
                try:
                    s.setsockopt(socket.SOL_SOCKET, reuse_port, 1)
                except OSError:
                    pass
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
            if sys.platform.startswith("linux"):
                _hear_own_groups(s, socket.IPPROTO_IP, _IP_MULTICAST_ALL)
            s.bind(("", self.ssdp_port))
            s.settimeout(0.5)
        except OSError as e:
            s.close()
            log.info("cast receiver: not found by a search (UDP %d: %s) - a device that "
                     "takes an address finds it at port %d", self.ssdp_port, e, self.port)
            return
        self._sock = s
        self._read_own(force=True)
        self._spawn(self._ssdp_run, "cast-rx-ssdp", s)

    def _read_own(self, force: bool = False) -> None:
        now = self._clock()
        if not force and now - self._own_at < ADDRESSES_S:
            return
        self._own_at = now
        try:
            self._own = [a for a in own_home(home_net.own_addresses())
                         if a.address.version == 4 and home_net.trusted(a.address.network)]
        except Exception as e:  # noqa: BLE001 - the system's lists: never the receiver
            log.debug("cast receiver: own addresses not read (%s)", e)
        s = self._sock
        if s is None:
            return
        for a in self._own:
            ip = str(a.address.ip)
            if ip in self._joined:
                continue
            try:
                s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                             socket.inet_aton(GROUP) + socket.inet_aton(ip))
                self._joined.add(ip)
            except OSError as e:
                log.debug("cast receiver: SSDP group not joined on %s (%s)", ip, e)

    def _announce(self, s: socket.socket, alive: bool = True) -> None:
        for a in self._own:
            ip = str(a.address.ip)
            location = f"http://{ip}:{self.port}/description.xml"
            try:
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(ip))
                for nt, usn in cr.targets("ssdp:all", self.udn):
                    s.sendto(cr.ssdp_notify(nt, usn, location, dlna.UA, alive),
                             (GROUP, self.ssdp_port))
            except OSError as e:
                log.debug("cast receiver: not announced on %s (%s)", ip, e)

    def _ssdp_run(self, s: socket.socket) -> None:
        next_alive, errors = 0.0, 0
        while not self._stop.is_set():
            now = self._clock()
            self._read_own()
            if now >= next_alive:
                next_alive = now + ALIVE_EVERY
                self._announce(s)
            try:
                data, (ip, port) = s.recvfrom(cr.SSDP_MAX + 1)
            except (socket.timeout, TimeoutError):
                continue
            except OSError as e:
                errors += 1
                if self._stop.is_set() or errors >= 20:
                    if not self._stop.is_set():
                        log.info("cast receiver: stopped answering searches (%s)", e)
                    return
                self._stop.wait(0.25)
                continue
            errors = 0
            try:
                self._one(s, data, str(ip), int(port))
            except Exception as e:  # noqa: BLE001 - a packet from outside: never the receiver
                log.debug("cast receiver: a search not answered (%s)", e)

    def _one(self, s: socket.socket, data: bytes, ip: str, port: int) -> None:
        if not port or not self.local.allows(ip):
            return
        got = cr.read_msearch(data)
        if got is None:
            return
        st, agent = got
        found = cr.targets(st, self.udn)
        if not found or not self._search_rate.allow(ip):
            return
        here = hdhr.address_towards(ip)
        if here == ip and agent == dlna.UA:
            return                      # the app's own search, on this computer
        location = f"http://{here}:{self.port}/description.xml"
        for target, usn in found:
            s.sendto(cr.ssdp_answer(target, usn, location, dlna.UA), (ip, port))
