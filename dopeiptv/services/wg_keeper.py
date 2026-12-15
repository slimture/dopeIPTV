"""Server mode's WireGuard kept running (docs/design/remote-access.md,
section 8; core/wireguard.py). No Qt; a thread of its own.

While the switch is on and ``dopeiptv-wg`` is here, the API (an API that
listens beyond loopback - never ``--test-away``'s nor one on loopback alone)
runs it: the server's key, port and tunnel network made the first time
(this computer's alone), the devices let in as kept, and the API's port
inside the tunnel handed to a **door** of its own - a listener on loopback
at a port of the run's, where each connection must begin with
``dopeiptv-wg``'s line, the run's 128-bit secret and the device's address in
the tunnel (``_Door``). The connection then counts as that address: a
device at home, never this computer; a line that is wrong closes it with
nothing sent. The home server's port (3675: the playlist, the tuner, the
Xtream output) is handed to a door of the home server's the same way, so
any player on a phone away reaches it with WireGuard on - the program
started again when that port moves (``home_port``). A program that ends is
started again (``RESTART_S``), the devices changed in the settings told to
it (``LOOK_S``), and everything let go as the server stops or the switch
goes off.

The router is asked to let the UDP port in (providers/port_map.RouterPort,
over UDP: a forward over IPv4, a hole over IPv6) while it runs - turning
WireGuard on is the yes; what it opened kept for the next run
(core/wireguard.K_ROUTER_KEPT) and taken away as WireGuard stops.
"""
from __future__ import annotations

import socket
import threading
import time
from typing import Any

from ..core import wireguard as wg
from ..core.log import log

#: How often the program and the devices kept are looked at.
LOOK_S = 5.0
#: After the program ended or could not start, the next try.
RESTART_S = 30.0
#: How long the door waits for a connection's line.
LINE_S = 5.0
LINE_MAX = 128
#: UDP ports tried the first time, when one picked is another program's.
PORT_TRIES = 5


def _read_line(sock: socket.socket, deadline: float) -> bytes | None:
    """The first line on *sock*, read exactly - nothing after it taken off the
    socket (the TLS that follows is the API's) -, None for none in time or
    one longer than LINE_MAX."""
    while time.monotonic() < deadline:
        sock.settimeout(max(0.05, deadline - time.monotonic()))
        try:
            got = sock.recv(LINE_MAX, socket.MSG_PEEK)
        except (OSError, ValueError):
            return None
        if not got:
            return None
        end = got.find(b"\n")
        if end >= 0:
            try:
                return sock.recv(end + 1)
            except OSError:
                return None
        if len(got) >= LINE_MAX:
            return None
        time.sleep(0.02)                # the rest of the line still on its way
    return None


def door_class(base: Any) -> Any:
    """The door: the API's own listener (*base*), bound to loopback, that
    reads ``dopeiptv-wg``'s line before anything and then serves the
    connection as the device it names."""

    class _Door(base):  # type: ignore[misc, valid-type]
        secret = ""
        network: Any = None
        # Its peers' addresses are private ones: home_gate.from_away reads
        # this to tell them from a device at home.
        tunnel = True

        def finish_request(self, request: Any, client_address: Any) -> None:
            line = _read_line(request, time.monotonic() + LINE_S)
            peer = wg.read_door_line(line, self.secret, self.network) if line else None
            if peer is None:
                return                      # not dopeiptv-wg's: closed, nothing sent
            request.settimeout(None)
            super().finish_request(request, (peer, 0))

    return _Door


class WgKeeper:
    """The API's WireGuard (the module's docstring)."""

    def __init__(self, api: Any) -> None:
        self.api = api
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.proc: wg.Wg | None = None
        self.door: Any = None
        self.public = ""
        self.port = 0
        self.network: Any = None
        self.server_ip = ""
        self._peers_raw: Any = None
        self._said: set[str] = set()
        #: What the program last said of each device (public key -> last
        #: handshake, bytes in and out), for Settings.
        self.stats: dict[str, dict[str, int]] = {}
        #: Why the last start failed ("" once it runs): the program's own
        #: words - wg.PORT_IN_USE for a port another program holds.
        self.why = ""
        #: The home server's door and the port handed to it (0: none).
        self.home_door: Any = None
        self.home_port = 0
        #: The router asked for the UDP port (port_map.RouterPort), None
        #: while it is not.
        self.router: Any = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="wireguard", daemon=True)
        self._thread.start()

    def stop(self, wait: float = 3.0) -> None:
        self._stop.set()
        self._let_go()
        self._router_stop()
        t = self._thread
        if t is not None and wait > 0:
            t.join(wait)

    def alive(self) -> bool:
        t = self._thread
        return t is not None and t.is_alive()

    def running(self) -> bool:
        p = self.proc
        return p is not None and p.alive()

    # -- its thread ------------------------------------------------------------------------
    def _say_once(self, key: str, words: str) -> None:
        if key not in self._said:
            self._said.add(key)
            log.info("server: WireGuard %s", words)

    def _settings(self) -> tuple[Any, Any]:
        store = self.api.store
        return store.lock, store.settings

    def _kept(self) -> tuple[str, int | None, Any, list[wg.Peer], Any]:
        lock, settings = self._settings()
        with lock:
            try:
                settings.sync()
            except Exception:  # noqa: BLE001 - a test's store has none
                pass
            key = str(settings.value(wg.K_KEY, "") or "")
            raw = settings.value(wg.K_PEERS, "")
            net = wg.network_of(settings)
            return key, wg.port_of(settings), net, wg.peers_of(settings, net), raw

    def _keep(self, values: dict[str, str]) -> None:
        lock, settings = self._settings()
        with lock:
            for k, v in values.items():
                settings.setValue(k, v)
            try:
                settings.sync()
            except Exception:  # noqa: BLE001
                pass

    def _run(self) -> None:
        wait = 0.0
        while not self._stop.wait(wait):
            try:
                wait = LOOK_S if self._tick() else RESTART_S
            except Exception as e:  # noqa: BLE001 - never takes the server down
                log.warning("server: WireGuard stopped (%s)", type(e).__name__)
                self._let_go()
                wait = RESTART_S
        self._let_go()
        self._router_stop()

    def _tick(self) -> bool:
        """One look: the program started when it is not running, the devices
        told to it when they changed, its numbers read. False to wait
        RESTART_S."""
        if self.proc is not None and not self.proc.alive():
            self._say_once("ended", "ended - started again")
            self._let_go()
        if self.proc is not None and self._home_port() != self.home_port:
            log.info("server: WireGuard started again for the home server's port")
            self._let_go()
        if self.proc is None:
            up = self._up()
            self._router_apply()
            return up
        self._router_apply()
        key, _port, net, peers, raw = self._kept()
        if raw != self._peers_raw and net == self.network:
            self.proc.ask({"op": "peers", "peers": [{"public": p.public, "address": p.address}
                                                    for p in peers]})
            self._peers_raw = raw
            log.info("server: WireGuard's devices now %d", len(peers))
        got = self.proc.ask({"op": "stats"})
        stats: dict[str, dict[str, int]] = {}
        for row in got.get("peers") or []:
            if isinstance(row, dict) and wg.is_key(row.get("public")):
                stats[str(row["public"])] = {k: int(row.get(k) or 0) for k in ("handshake", "rx", "tx")
                                             if isinstance(row.get(k), int)}
        self.stats = stats
        return True

    def _up(self) -> bool:
        if wg.program() is None:
            self._say_once("missing", "is not part of this build: not started")
            return False
        key, port, net, peers, raw = self._kept()
        proc = wg.Wg()
        try:
            made: dict[str, str] = {}
            if not wg.is_key(key):
                key, _public = wg.new_key(proc)
                made[wg.K_KEY] = key
            fresh = port is None
            if port is None:
                port = wg.pick_port()
            if net is None:
                net = wg.pick_network()
                made[wg.K_NET] = str(net)
                peers = []                  # a new network: none of the old addresses fit
                made[wg.K_PEERS] = ""
            public = wg.public_of(proc, key)
            door = self._open_door(net)
            server_ip = str(wg.server_address(net))
            forwards = [{"port": int(self.api.port),
                         "to": f"127.0.0.1:{door.server_address[1]}"}]
            home_port = self._home_port()
            home_door = self._open_home_door(net, door.secret) if home_port else None
            if home_door is not None:
                forwards.append({"port": home_port,
                                 "to": f"127.0.0.1:{home_door.server_address[1]}"})
            for left in range(PORT_TRIES - 1, -1, -1):
                try:
                    proc.ask({"op": "up", "private": key, "port": port,
                              "address": f"{server_ip}/24", "secret": door.secret,
                              "peers": [{"public": p.public, "address": p.address}
                                        for p in peers],
                              "forwards": forwards})
                    break
                except wg.WgError as e:
                    # A port picked just now that another program holds: another.
                    # One kept stays - the devices' configurations name it.
                    if not (fresh and left and str(e) == wg.PORT_IN_USE):
                        raise
                    port = wg.pick_port()
            if fresh:
                made[wg.K_PORT] = str(port)
            if made:
                self._keep(made)
        except wg.WgError as e:
            proc.close()
            self.why = str(e)
            self._say_once(f"refused {e}", f"could not start ({e})")
            self._close_door()
            return False
        with self._lock:
            self.proc, self.public, self.port, self.network = proc, public, int(port), net
            self.server_ip = server_ip
            self._peers_raw = "" if wg.K_PEERS in made else raw
            self.why = ""
            self.home_port = home_port if home_door is not None else 0
        log.info("server: WireGuard on UDP port %d, %d device%s%s", port, len(peers),
                 "" if len(peers) == 1 else "s",
                 ", the home server's port inside" if self.home_port else "")
        return True

    def _home_port(self) -> int:
        """The home server's port while it runs (handed into the tunnel),
        else 0."""
        home = getattr(self.api, "home", None)
        if home is None or not getattr(home, "running", False):
            return 0
        try:
            port = int(getattr(home, "port", 0) or 0)
        except (TypeError, ValueError):
            return 0
        return port if 1 <= port <= 65535 and port != int(self.api.port) else 0

    def _open_home_door(self, net: Any, secret: str) -> Any:
        """The home server's door: its own handler behind dopeiptv-wg's line,
        a connection counted as the device - at home, never this computer.
        None when it cannot be had (the API alone is handed in then)."""
        from . import home_server
        home = getattr(self.api, "home", None)
        if home is None:
            return None
        try:
            cls = door_class(home_server._Server)
            door = cls(("127.0.0.1", 0), home_server._make_handler(home))
        except Exception as e:  # noqa: BLE001 - the API's door is enough to go on
            log.info("server: the home server not handed into WireGuard (%s)", type(e).__name__)
            return None
        door.secret = secret
        door.network = net
        threading.Thread(target=door.serve_forever, name="wireguard-home-door",
                         daemon=True).start()
        self.home_door = door
        return door

    # -- the router ------------------------------------------------------------------------
    def _router_apply(self) -> None:
        """The router asked to let the UDP port in while the program runs on
        it; a keeper for another port taken away first."""
        port = self.port if self.proc is not None else 0
        keeper = self.router
        if keeper is not None and keeper.internal == port:
            return
        self._router_stop()
        if not port:
            return
        from ..core import remote_find
        from ..providers import port_map
        lock, settings = self._settings()
        with lock:
            kept = wg.router_kept(settings)
        keeper = port_map.RouterPort(port, port, kept, self._router_changed,
                                     v6=remote_find.global_ipv6, protocol="udp")
        self.router = keeper
        keeper.start()

    def _router_stop(self) -> None:
        keeper, self.router = self.router, None
        if keeper is not None:
            keeper.stop(wait=0)             # taken away on its own thread

    def _router_changed(self, kept: dict[str, Any], _port: int) -> None:
        """What the router opened, kept for the next run - from the keeper's
        thread."""
        import json
        text = json.dumps(kept, separators=(",", ":")) if any(kept.values()) else ""
        self._keep({wg.K_ROUTER_KEPT: text})

    def router_state(self) -> dict[str, Any] | None:
        """How the router stands for the UDP port (RouterPort.state), None
        while it is not asked."""
        keeper = self.router
        return keeper.state() if keeper is not None else None

    def _open_door(self, net: Any) -> Any:
        from .server_api import _Handler, _Listener
        self._close_door()
        cls = door_class(_Listener)
        door = cls(("127.0.0.1", 0), _Handler, self.api)
        door.secret = wg.new_secret()
        door.network = net
        threading.Thread(target=door.serve_forever, name="wireguard-door", daemon=True).start()
        self.door = door
        return door

    def _close_door(self) -> None:
        for name in ("door", "home_door"):
            door = getattr(self, name)
            setattr(self, name, None)
            if door is not None:
                door.shutdown()
                door.server_close()
        self.home_port = 0

    def _let_go(self) -> None:
        with self._lock:
            proc, self.proc = self.proc, None
            self.stats = {}
        if proc is not None:
            proc.close()
        self._close_door()

    # -- devices ---------------------------------------------------------------------------
    def add_device(self, name: str, host: str) -> tuple[wg.Peer, str]:
        """A device let in: (its peer as kept, the configuration its QR holds -
        shown once, never kept). *host*: the endpoint a device is told.
        WgError while WireGuard is not running."""
        proc = self.proc
        if proc is None or not proc.alive() or self.network is None:
            raise wg.WgError("WireGuard is not running")
        private, public = wg.new_key(proc)
        lock, settings = self._settings()
        with lock:
            peers = wg.peers_of(settings, self.network)
            if len(peers) >= wg.PEERS_MAX:
                raise wg.WgError("too many devices")
            peer = wg.Peer(wg.clean_name(name), public, wg.next_address(self.network, peers),
                           int(time.time()))
            settings.setValue(wg.K_PEERS, wg.stored_peers([*peers, peer]))
            try:
                settings.sync()
            except Exception:  # noqa: BLE001
                pass
        self._tell_peers()
        text = wg.config_text(private, peer.address, self.public, self.server_ip, host, self.port)
        log.info("server: a device let into WireGuard")
        return peer, text

    def remove_device(self, public: str) -> bool:
        """A device's key taken out: it reaches nothing more, at once."""
        lock, settings = self._settings()
        with lock:
            peers = wg.peers_of(settings, self.network)
            kept = [p for p in peers if p.public != public]
            if len(kept) == len(peers):
                return False
            settings.setValue(wg.K_PEERS, wg.stored_peers(kept))
            try:
                settings.sync()
            except Exception:  # noqa: BLE001
                pass
        self._tell_peers()
        log.info("server: a device taken out of WireGuard")
        return True

    def _tell_peers(self) -> None:
        proc = self.proc
        if proc is None:
            return
        _key, _port, _net, peers, raw = self._kept()
        try:
            proc.ask({"op": "peers", "peers": [{"public": p.public, "address": p.address}
                                               for p in peers]})
            self._peers_raw = raw
        except wg.WgError as e:
            log.info("server: WireGuard's devices not told (%s)", e)
