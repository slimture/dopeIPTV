"""WireGuard in the home server, the app's side, no Qt
(docs/design/remote-access.md, section 8): ``dopeiptv-wg`` - wireguard-go
and its user-space network stack, a program of the app's own
(packaging/wireguard/) - found, started and spoken to; the server's keys,
port and tunnel network kept; a device's configuration for the official
WireGuard app made.

* **The program** (``program``): the one a packaged build bundles beside
  the app, else the one ``DOPEIPTV_WG`` names (a checkout, a test). Started
  as an argument list of its path alone, no shell, no window; everything
  secret goes in on its input as JSON lines (``Wg.ask``), never in its
  arguments (rule 8). It ends when its input closes (``Wg.close``).
* **Kept** (this computer's alone - never synced, never in a backup:
  core/sync.py, core/backup.py): the switch (``K_ON``, off until turned
  on), the server's private key (``K_KEY``, made by the program), its UDP
  port (``K_PORT``, random at first start), the tunnel's network
  (``K_NET``: a /24 in 10.0.0.0/8, random, none of this computer's own),
  the devices (``K_PEERS``: each one's name, public key, address in the
  tunnel and when it was added - never its private key), the person's own
  name for this network (``K_HOST``) and what the router opened for its
  UDP port (``K_ROUTER_KEPT``: providers/port_map.py's mappings, to renew
  or take away after a restart). Each read as from outside.
* **Inside the tunnel** a device reaches the API and 3675 - the playlist,
  the tuner, the Xtream output - as a device at home does: any player on a
  phone away, with WireGuard on, needs no dopeIPTV (services/wg_keeper.py).
* **The router** is asked to let the UDP port in - over IPv4 a forward,
  over IPv6 a hole for this computer - while WireGuard runs: turning it on
  is the yes (ui/set_wireguard.py says so before).
* **A device** (``new_device``): its key pair made by the program, its
  address the next free one, the configuration text the official app reads
  (``config_text``: its private key, its address, the server's public key,
  only the server's /32 through the tunnel, the endpoint, a keepalive) -
  shown once as a QR, never kept.
"""
from __future__ import annotations

import base64
import binascii
import ipaddress
import json
import os
import queue
import re
import secrets
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any

from .log import log

K_ON = "nerd_server_wg"
K_KEY = "nerd_server_wg_key"
K_PORT = "nerd_server_wg_port"
K_NET = "nerd_server_wg_net"
K_PEERS = "nerd_server_wg_peers"
K_HOST = "nerd_server_wg_host"
K_ROUTER_KEPT = "nerd_server_wg_router_kept"
#: Every key of it - this computer's alone (core/sync.py, core/backup.py).
KEYS = (K_ON, K_KEY, K_PORT, K_NET, K_PEERS, K_HOST, K_ROUTER_KEPT)
#: The longest K_ROUTER_KEPT read.
ROUTER_KEPT_MAX = 8 * 1024
#: A device's last handshake within so many seconds: connected now
#: (WireGuard's own: a handshake every two minutes while it sends).
CONNECTED_S = 180
ENV = "DOPEIPTV_WG"
NAME = "dopeiptv-wg"
#: The port picked at first start, from the dynamic range.
PORT_LO, PORT_HI = 49152, 65535
#: At most so many devices (the program's own limit).
PEERS_MAX = 64
#: The longest K_PEERS read, a device's name at most.
PEERS_TEXT_MAX = 32 * 1024
#: The program's answer to "up" for a UDP port another program holds.
PORT_IN_USE = "port in use"
NAME_MAX = 60
#: A keepalive the device's WireGuard sends, so a router's mapping holds.
KEEPALIVE_S = 25
#: How long the program may take to answer.
ANSWER_S = 10.0
_KEY = re.compile(r"[A-Za-z0-9+/]{42}[AEIMQUYcgkosw048]=")
_HOST = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")


class WgError(Exception):
    """The program could not be had, or said no: *why* in its own words."""


#: Where the Flatpak puts it (packaging/flatpak's dopeiptv-wg module).
FLATPAK_PROGRAM = "/app/bin/" + NAME


def program() -> str | None:
    """``dopeiptv-wg``: a packaged build's own - beside a frozen build's
    files, or the Flatpak's in /app/bin -, else the one ``DOPEIPTV_WG``
    names; None for none (WireGuard is then not offered)."""
    exe = NAME + (".exe" if sys.platform == "win32" else "")
    if getattr(sys, "frozen", False):
        base = getattr(sys, "_MEIPASS", None) or os.path.dirname(sys.executable)
        for cand in (os.path.join(base, exe), os.path.join(os.path.dirname(sys.executable), exe)):
            if os.path.isfile(cand) and os.access(cand, os.X_OK):
                return cand
    if (os.environ.get("FLATPAK_ID") and os.path.isfile(FLATPAK_PROGRAM)
            and os.access(FLATPAK_PROGRAM, os.X_OK)):
        return FLATPAK_PROGRAM
    named = os.environ.get(ENV, "")
    if named and os.path.isabs(named) and os.path.isfile(named) and os.access(named, os.X_OK):
        return named
    return None


def is_key(text: Any) -> bool:
    """A WireGuard key as text: 32 bytes in standard base64."""
    if not isinstance(text, str) or not _KEY.fullmatch(text):
        return False
    try:
        return len(base64.b64decode(text, validate=True)) == 32
    except (binascii.Error, ValueError):
        return False


class Wg:
    """One ``dopeiptv-wg`` run: asked a JSON line at a time, its answers read
    on a thread of its own. Ends with its input."""

    def __init__(self, path: str | None = None) -> None:
        path = path or program()
        if not path:
            raise WgError("no dopeiptv-wg here")
        from .player_exec import NO_WINDOW
        self._lock = threading.Lock()
        self._answers: queue.Queue[dict[str, Any] | None] = queue.Queue()
        #: Questions given up on whose answers are still to come.
        self._owed = 0
        try:
            self.proc = subprocess.Popen(
                [path], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, creationflags=NO_WINDOW,
                start_new_session=sys.platform != "win32", close_fds=True)
        except OSError as e:
            raise WgError(f"dopeiptv-wg did not start ({type(e).__name__})") from e
        threading.Thread(target=self._read, name="wireguard-answers", daemon=True).start()

    def _read(self) -> None:
        out = self.proc.stdout
        try:
            while out is not None:
                line = out.readline(64 * 1024)
                if not line:
                    break
                try:
                    got = json.loads(line.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    continue
                if isinstance(got, dict):
                    self._answers.put(got)
        except (OSError, ValueError):
            pass
        self._answers.put(None)

    def ask(self, request: dict[str, Any], timeout: float = ANSWER_S) -> dict[str, Any]:
        """The program's answer to *request*; WgError for its "error", none in
        *timeout* or a program that ended."""
        with self._lock:
            stdin = self.proc.stdin
            if stdin is None or self.proc.poll() is not None:
                raise WgError("dopeiptv-wg is not running")
            try:
                stdin.write(json.dumps(request).encode("utf-8") + b"\n")
                stdin.flush()
            except (OSError, ValueError) as e:
                raise WgError("dopeiptv-wg is not running") from e
            until = time.monotonic() + timeout
            while True:
                try:
                    got = self._answers.get(timeout=max(0.0, until - time.monotonic()))
                except queue.Empty:
                    self._owed += 1
                    raise WgError("dopeiptv-wg did not answer") from None
                if got is None:
                    raise WgError("dopeiptv-wg ended")
                if not self._owed:
                    break
                # It answers in the order it is asked: this is the answer of
                # a question given up on, never this one's.
                self._owed -= 1
            if got.get("op") == "error":
                raise WgError(str(got.get("why") or "refused")[:200])
            return got

    def alive(self) -> bool:
        return self.proc.poll() is None

    def close(self, wait: float = 3.0) -> None:
        """Its input closed - it lets its port go and ends -, ended for good
        after *wait*."""
        try:
            if self.proc.stdin is not None:
                self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(wait)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            try:
                self.proc.wait(1.0)
            except subprocess.TimeoutExpired:
                pass


def new_key(wg: Wg) -> tuple[str, str]:
    """(private, public): a key pair the program made."""
    got = wg.ask({"op": "genkey"})
    private, public = got.get("private"), got.get("public")
    if not is_key(private) or not is_key(public):
        raise WgError("not a key")
    return str(private), str(public)


def public_of(wg: Wg, private: str) -> str:
    got = wg.ask({"op": "public", "private": private})
    public = got.get("public")
    if not is_key(public):
        raise WgError("not a key")
    return str(public)


# -- what is kept ----------------------------------------------------------------------------

@dataclass(frozen=True)
class Peer:
    """A device let into the tunnel: never its private key."""

    name: str
    public: str
    address: str
    added: int = 0

    def stored(self) -> dict[str, Any]:
        return {"name": self.name, "public": self.public, "address": self.address,
                "added": self.added}


def _setting(settings: Any, key: str, default: Any = "") -> Any:
    try:
        return settings.value(key, default)
    except Exception:  # noqa: BLE001 - settings that fail: as if none
        return default


def is_on(settings: Any) -> bool:
    return str(_setting(settings, K_ON, "false")).lower() == "true"


def router_kept(settings: Any) -> dict[str, Any]:
    """What the router opened for the UDP port in a run before - read as
    from outside ({} for nothing usable); each mapping is checked again by
    providers/port_map.Mapping.from_dict."""
    from .safe_json import loads
    raw = _setting(settings, K_ROUTER_KEPT, "")
    if not isinstance(raw, str) or not raw or len(raw) > ROUTER_KEPT_MAX:
        return {}
    try:
        got = loads(raw)
    except ValueError:
        return {}
    return got if isinstance(got, dict) else {}


def connected(handshake: Any, now: float | None = None) -> bool:
    """Whether a device's last handshake (seconds since 1970) is recent
    enough to call it connected now."""
    if not isinstance(handshake, int) or isinstance(handshake, bool) or handshake <= 0:
        return False
    now = time.time() if now is None else now
    return now - CONNECTED_S <= handshake <= now + 60


def network_of(settings: Any) -> ipaddress.IPv4Network | None:
    """The tunnel's network as kept: a /24 in 10.0.0.0/8, else None."""
    raw = str(_setting(settings, K_NET, "") or "")[:32]
    try:
        net = ipaddress.ip_network(raw, strict=True)
    except ValueError:
        return None
    if not isinstance(net, ipaddress.IPv4Network) or net.prefixlen != 24 \
            or not net.subnet_of(ipaddress.IPv4Network("10.0.0.0/8")):
        return None
    return net


def server_address(net: ipaddress.IPv4Network) -> ipaddress.IPv4Address:
    return net.network_address + 1


def pick_network(own: list[Any] | None = None) -> ipaddress.IPv4Network:
    """A /24 in 10.0.0.0/8 at random, none overlapping this computer's own
    networks (*own*, home_net.own_networks when None)."""
    if own is None:
        from .home_net import own_networks
        own = own_networks()
    for _ in range(200):
        net = ipaddress.IPv4Network((10 << 24 | secrets.randbelow(1 << 16) << 8, 24))
        if net.network_address.packed[1:3] in (b"\0\0", b"\xff\xff"):
            continue
        if not any(isinstance(o, ipaddress.IPv4Network) and o.overlaps(net) for o in own):
            return net
    raise WgError("no free network for the tunnel")


def pick_port() -> int:
    return PORT_LO + secrets.randbelow(PORT_HI - PORT_LO + 1)


def port_of(settings: Any) -> int | None:
    from .num import whole
    got = whole(_setting(settings, K_PORT, ""), lo=PORT_LO, hi=PORT_HI)
    return int(got) if got is not None else None


def host_of(settings: Any) -> str:
    """The person's own name for this network (DuckDNS, a domain of their
    own), or ""."""
    raw = str(_setting(settings, K_HOST, "") or "").strip().lower().rstrip(".")
    return raw if host_ok(raw) else ""


def host_ok(name: str) -> bool:
    """A DNS name a device can be told to reach the server at: letters,
    digits and dashes in labels, a top level of letters, never an address
    nor a home name (.local, .lan...)."""
    from .home_net import home_host
    name = name.strip().lower().rstrip(".")
    return bool(_HOST.fullmatch(name)) and not home_host(name)


def peers_of(settings: Any, net: ipaddress.IPv4Network | None = None) -> list[Peer]:
    """The devices let in, as kept - read as from outside: a key of its form
    once, an address of the tunnel's network once (never the server's), a
    name of one line; at most PEERS_MAX."""
    from .safe_json import loads
    raw = _setting(settings, K_PEERS, "")
    if not isinstance(raw, str) or not raw or len(raw) > PEERS_TEXT_MAX:
        return []
    try:
        rows = loads(raw)
    except ValueError:
        return []
    net = net if net is not None else network_of(settings)
    out: list[Peer] = []
    keys: set[str] = set()
    addrs: set[str] = set()
    for row in rows[:PEERS_MAX * 2] if isinstance(rows, list) else ():
        if len(out) >= PEERS_MAX or not isinstance(row, dict):
            continue
        public, address = row.get("public"), row.get("address")
        name = row.get("name")
        if not is_key(public) or public in keys or not isinstance(address, str):
            continue
        try:
            ip = ipaddress.IPv4Address(address)
        except ValueError:
            continue
        if net is None or ip not in net or ip in (net.network_address, net.broadcast_address,
                                                   server_address(net)) or str(ip) in addrs:
            continue
        added = row.get("added")
        out.append(Peer(clean_name(name if isinstance(name, str) else ""), str(public), str(ip),
                        added if isinstance(added, int) and not isinstance(added, bool)
                        and 0 < added < 1 << 40 else 0))
        keys.add(str(public))
        addrs.add(str(ip))
    return out


def clean_name(name: str) -> str:
    """A device's name as shown: one line, no control characters, at most
    NAME_MAX."""
    text = "".join(ch for ch in name if ch.isprintable()).strip()
    return text[:NAME_MAX] or "Device"


def stored_peers(peers: list[Peer]) -> str:
    return json.dumps([p.stored() for p in peers], separators=(",", ":"), ensure_ascii=False)


def next_address(net: ipaddress.IPv4Network, peers: list[Peer]) -> str:
    """The next free address in the tunnel after the server's."""
    taken = {p.address for p in peers}
    for host in net.hosts():
        if host == server_address(net):
            continue
        if str(host) not in taken:
            return str(host)
    raise WgError("the tunnel is full")


# -- a device's configuration ---------------------------------------------------------------

def endpoint(host: str, port: int) -> str:
    """``host:port`` as WireGuard reads it - an IPv6 address in brackets."""
    try:
        if ipaddress.ip_address(host).version == 6:
            return f"[{host}]:{port}"
    except ValueError:
        pass
    return f"{host}:{port}"


def config_text(private: str, address: str, server_public: str, server_ip: str,
                host: str, port: int) -> str:
    """What the official WireGuard app reads from a QR (wg-quick's form):
    only the server's own address through the tunnel."""
    if not is_key(private) or not is_key(server_public):
        raise WgError("not a key")
    return ("[Interface]\n"
            f"PrivateKey = {private}\n"
            f"Address = {ipaddress.IPv4Address(address)}/32\n"
            "\n[Peer]\n"
            f"PublicKey = {server_public}\n"
            f"AllowedIPs = {ipaddress.IPv4Address(server_ip)}/32\n"
            f"Endpoint = {endpoint(host, port)}\n"
            f"PersistentKeepalive = {KEEPALIVE_S}\n")


def pick_endpoint(name: str, v6: list[str], v4: str | None,
                  router: dict[str, Any] | None = None) -> tuple[str, str]:
    """(the host a device's QR names, how it was chosen): the person's own
    name; else the way the router opened for the UDP port (*router*:
    providers/port_map.RouterPort.state) - its outside IPv4 when that is on
    the internet, then this computer's IPv6 address it let in; else this
    computer's global IPv6 address, else the outside IPv4 address;
    ("", "none") when there is none. IPv4 first where both are open: a
    phone on a mobile network without IPv6 reaches it too."""
    if name:
        return name, "name"
    if router:
        m4, m6 = router.get("v4"), router.get("v6")
        if isinstance(m4, dict) and router.get("kind") == "public" and m4.get("outside"):
            return str(m4["outside"]), "ipv4"
        if isinstance(m6, dict) and m6.get("address"):
            return str(m6["address"]), "ipv6"
    if v6:
        return v6[0], "ipv6"
    if v4:
        return v4, "ipv4"
    return "", "none"


def door_line(secret: str, peer_ip: str) -> bytes:
    """What ``dopeiptv-wg`` sends first on each connection it hands on."""
    return f"DPTWG1 {secret} {peer_ip}\n".encode("ascii")


def read_door_line(line: bytes, secret: str, net: ipaddress.IPv4Network | None) -> str | None:
    """The peer's address in the tunnel that *line* names with the run's
    *secret*, or None - compared in constant time, the address one of the
    tunnel's devices (never the server's)."""
    import hmac
    try:
        word, said, ip = line.decode("ascii").rstrip("\n").split(" ")
    except (UnicodeDecodeError, ValueError):
        return None
    if word != "DPTWG1" or not hmac.compare_digest(said.encode("ascii"), secret.encode("ascii")):
        return None
    try:
        addr = ipaddress.IPv4Address(ip)
    except ValueError:
        return None
    if net is None or addr not in net or addr in (net.network_address, net.broadcast_address,
                                                   server_address(net)):
        return None
    return str(addr)


def new_secret() -> str:
    """The run's door secret: 128 bits, hex."""
    return secrets.token_hex(16)


def log_said(what: str) -> None:
    log.info("server: WireGuard %s", what)


def since(t: int | float | None, now: float | None = None) -> float | None:
    """Seconds since a handshake's time (0: none yet)."""
    if not t:
        return None
    return max(0.0, (time.time() if now is None else now) - float(t))
