"""Reaching the home server from away, the keys and words it rests on
(docs/design/remote-access.md): whether the person turned it on, the
server's find master and each paired device's find secret, and the hidden
name a device asks for in TLS from outside. No Qt.

* **The switch** (``K_REMOTE``): off until the person turns it on; this
  computer's alone - never in a backup, never synced (``nerd_`` keys are
  not synced; core/backup.py names it among the machine's own).
* **The find master** (``K_FIND``): 32 bytes from ``secrets``, made the
  first time it is needed and kept in the settings file (0600 in a 0700
  folder, core/settings_files.py), never in a backup.
* **A device's find secret**: HKDF-SHA256 of the master with the device's
  id and its token's hash - a new token gives a new secret, a revoked
  device's opens nothing (its id is gone). Handed to the device over the
  pinned TLS (``/info``).
* **The hidden name** (``hidden_name``): 64 bits of HKDF of the find
  secret as hex under ``NAME_SUFFIX``; a connection from outside without a
  paired device's name is closed before its certificate is sent
  (core/tls_hello.py, services/server_api.py).

Only what is here, as core/sync.py uses it: HKDF-SHA256 (``sync.hkdf``),
``secrets``, ``hmac.compare_digest`` (rule 9)."""
from __future__ import annotations

import hmac
import ipaddress
import re
import secrets
import socket
from typing import Any, Iterable

from .sync import hkdf

K_REMOTE = "nerd_server_remote"
K_FIND = "nerd_server_find"
#: The router's outside port forwarded to the API, where it is not the
#: API's own (a person's number, or one the router gave - way A).
K_REMOTE_PORT = "nerd_server_remote_port"
#: Whether the person said yes to asking the router to let the API in
#: (UPnP / PCP / NAT-PMP - providers/port_map.py): this computer's alone.
K_ROUTER = "nerd_server_remote_router"
#: What the router opened, kept to renew it - and take it away - after a
#: restart (providers/port_map.Mapping.to_dict for "v4" and "v6").
K_ROUTER_KEPT = "nerd_server_remote_router_kept"
#: The longest K_ROUTER_KEPT read.
KEPT_MAX = 8 * 1024
NAME_SUFFIX = ".dopeiptv.invalid"
_HEX64 = re.compile(r"[0-9a-f]{64}")
_SALT = b"dopeiptv remote v1"


def remote_on(settings: Any) -> bool:
    """Whether the person turned reaching the server from away on."""
    try:
        v = settings.value(K_REMOTE, False)
    except Exception:  # noqa: BLE001 - settings that fail read as off
        return False
    return v is True or str(v).strip().lower() in ("true", "1", "yes", "on")


def router_on(settings: Any) -> bool:
    """Whether the person said yes to asking the router (Reach from away's
    "Open it on my router"); only in force while devices away are let in."""
    try:
        v = settings.value(K_ROUTER, False)
    except Exception:  # noqa: BLE001 - settings that fail read as no
        return False
    return v is True or str(v).strip().lower() in ("true", "1", "yes", "on")


def router_kept(settings: Any) -> dict[str, Any]:
    """What the router opened in a run before, as kept - read as from
    outside ({} for nothing usable); each mapping is checked again by
    providers/port_map.Mapping.from_dict."""
    from .safe_json import loads
    try:
        raw = settings.value(K_ROUTER_KEPT, "")
    except Exception:  # noqa: BLE001
        return {}
    if not isinstance(raw, str) or not raw or len(raw) > KEPT_MAX:
        return {}
    try:
        got = loads(raw)
    except ValueError:
        return {}
    return got if isinstance(got, dict) else {}


def outside_port(settings: Any, api_port: int) -> int:
    """The port a device away asks at: the router's forward, else the API's."""
    try:
        raw = str(settings.value(K_REMOTE_PORT, "") or "").strip()
    except Exception:  # noqa: BLE001
        raw = ""
    if raw.isdigit() and 1 <= int(raw) <= 65535:
        return int(raw)
    return api_port


def master(settings: Any) -> bytes:
    """The server's find master: the one kept, else a new one kept now."""
    raw = str(settings.value(K_FIND, "") or "").strip().lower()
    if _HEX64.fullmatch(raw):
        return bytes.fromhex(raw)
    made = secrets.token_bytes(32)
    settings.setValue(K_FIND, made.hex())
    try:
        settings.sync()
    except Exception:  # noqa: BLE001 - a test's store has none
        pass
    return made


def find_secret(master_key: bytes, device_id: str, token_sha256: str) -> bytes:
    """A paired device's find secret (32 bytes)."""
    info = b"find\0" + device_id.encode("ascii", "replace") + b"\0" + \
        token_sha256.encode("ascii", "replace")
    return hkdf(master_key, _SALT, info, 32)


def hidden_name(find: bytes) -> str:
    """The name a device asks for in TLS from outside."""
    return hkdf(find, _SALT, b"name", 8).hex() + NAME_SUFFIX


def name_known(name: str | None, names: Iterable[str]) -> bool:
    """*name* is one of *names*, compared in constant time with each."""
    if not name:
        return False
    got = name.encode("ascii", "replace")
    ok = False
    for n in names:
        ok |= hmac.compare_digest(got, n.encode("ascii"))
    return ok


def outside_address(who: str) -> bool:
    """Whether *who* is an address on the internet - neither this computer,
    the home's ranges, link-local, carrier NAT's nor anything unusual."""
    try:
        ip = ipaddress.ip_address(who.split("%", 1)[0])
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    return bool((mapped or ip).is_global)


def global_ipv6() -> list[str]:
    """This computer's stable global IPv6 addresses: on Linux from
    /proc/net/if_inet6 without temporary, deprecated or tentative ones
    (a server is reached at its stable address), elsewhere the address the
    system would send from to the internet (nothing is sent). [] for none."""
    out: list[str] = []
    try:
        with open("/proc/net/if_inet6", encoding="ascii") as fh:
            for line in fh.read(1 << 20).splitlines()[:4096]:
                parts = line.split()
                if len(parts) < 6 or len(parts[0]) != 32:
                    continue
                flags = int(parts[4], 16) if re.fullmatch(r"[0-9a-fA-F]{1,8}", parts[4]) else 0xFF
                if parts[3] != "00" or flags & (0x01 | 0x20 | 0x40):
                    continue
                try:
                    ip = ipaddress.IPv6Address(bytes.fromhex(parts[0]))
                except ValueError:
                    continue
                if ip.is_global and str(ip) not in out:
                    out.append(str(ip))
        return out[:8]
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as s:
            s.connect(("2001:4860:4860::8888", 9))
            ip6 = ipaddress.IPv6Address(s.getsockname()[0].split("%", 1)[0])
            return [str(ip6)] if ip6.is_global else []
    except (OSError, ValueError):
        return []
