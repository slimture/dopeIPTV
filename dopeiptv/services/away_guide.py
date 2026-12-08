"""The guide "Watch on your phone away from home" (ui/away_guide.py), no
Qt: what it turns on, and how each part stands as the running server
says, so a person is told in plain words what works and what to do.

**What it turns on** (``missing``, ``turn_on``): server mode
(home_server.K_ON), WireGuard (core/wireguard.K_ON) and the Xtream output
(home_server.K_XTREAM) - never Reach from away, which a phone with
WireGuard does not need (it would answer the internet with the server's
API and leave its addresses at dopeiptv.org). The guide's one question
names each and what it costs; the person's yes there is the yes each
switch asks for in Settings.

**How it stands** (``checks``): the server, WireGuard, and whether a phone
outside reaches this computer - the router's answer for WireGuard's UDP
port (providers/port_map.RouterPort.state) and the address a phone is told
(services/server_api ``wg_state``'s endpoint) -, each ``OK``, ``WAIT`` or
``BAD`` with the i18n key and values to say it with."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

SERVER, WG, XTREAM, REACH = "server", "wg", "xtream", "reach"
#: What the guide turns on, in the order its question names them.
PARTS = (SERVER, WG, XTREAM)
OK, WAIT, BAD = "ok", "wait", "bad"


@dataclass(frozen=True)
class Check:
    """One line of how it stands: *part*, *state* and what to say."""

    part: str
    state: str
    key: str
    values: dict[str, Any] = field(default_factory=dict)


def missing(settings: Any) -> list[str]:
    """What is still off of PARTS, in their order."""
    from ..core import wireguard
    from . import home_server as hs
    out = []
    if not hs.switch_on(settings):
        out.append(SERVER)
    if not wireguard.is_on(settings):
        out.append(WG)
    if not hs.read_flag(settings.value(hs.K_XTREAM, False)):
        out.append(XTREAM)
    return out


def turn_on(settings: Any, put: Callable[[str, str], Any]) -> set[str]:
    """Everything of PARTS turned on through *put* (key, value) - False from
    it a refusal, which stops the rest -; the keys written. Server mode as
    Settings turns it on: the switch settled first, and the tuner's door
    shut to every device without its token where none is stored."""
    from ..core import wireguard
    from . import home_server as hs
    wrote: set[str] = set()
    todo = missing(settings)
    if SERVER in todo:
        hs.settle_switch(settings)
        if put(hs.K_ON, "true") is False:
            return wrote
        wrote.add(hs.K_ON)
        if settings.value(hs.K_OPEN) is None:
            put(hs.K_OPEN, hs.OPEN_OFF)
            wrote.add(hs.K_OPEN)
    for part, key in ((WG, wireguard.K_ON), (XTREAM, hs.K_XTREAM)):
        if part in todo:
            if put(key, "true") is False:
                return wrote
            wrote.add(key)
    return wrote


def _router(st: dict[str, Any]) -> Check:
    """Whether a phone outside reaches WireGuard's UDP port, from what the
    router said and the address a phone is told."""
    port = int(st.get("port") or 0)
    router = st.get("router")
    endpoint = str(st.get("endpoint") or "")
    if not isinstance(router, dict):
        return Check(REACH, WAIT, "guide_away_router_wait")
    v4, v6 = router.get("v4"), router.get("v6")
    why4 = str(router.get("why4") or "")
    kind = router.get("kind")
    if router.get("busy") and not v4 and not v6 and not why4:
        return Check(REACH, WAIT, "guide_away_router_wait")
    v4_out = isinstance(v4, dict) and kind == "public"
    if (v4_out or isinstance(v6, dict)) and endpoint:
        return Check(REACH, OK, "guide_away_reach_ok")
    if isinstance(v4, dict) and kind == "cgnat":
        return Check(REACH, BAD, "guide_away_cgnat")
    if isinstance(v4, dict) and kind == "private":
        return Check(REACH, BAD, "guide_away_double", {"port": port})
    if not endpoint:
        return Check(REACH, BAD, "srv_wg_need_address")
    return Check(REACH, BAD, "guide_away_router_no", {"port": port})


def checks(server_running: bool, server_error: bool, st: dict[str, Any] | None,
           api_ready: bool = True) -> list[Check]:
    """How it stands, a line per part: the server (*server_running*, or
    *server_error* when it could not start), WireGuard and the way in from
    outside as *st* (``wg_state``) says - None while the server's API is
    not there (*api_ready* False: still starting)."""
    from ..core import wireguard
    out: list[Check] = []
    if server_running and api_ready:
        out.append(Check(SERVER, OK, "guide_away_server_ok"))
    elif server_error:
        out.append(Check(SERVER, BAD, "guide_away_server_bad"))
        return out
    else:
        out.append(Check(SERVER, WAIT, "guide_away_server_wait"))
        return out
    if not st:
        out.append(Check(WG, WAIT, "srv_wg_starting"))
        return out
    port = int(st.get("port") or 0)
    if not st.get("running"):
        why = str(st.get("why") or "")
        if why == wireguard.PORT_IN_USE:
            out.append(Check(WG, BAD, "srv_wg_port_taken", {"port": port}))
        elif why:
            out.append(Check(WG, BAD, "srv_wg_failed"))
        else:
            out.append(Check(WG, WAIT, "srv_wg_starting"))
        return out
    out.append(Check(WG, OK, "guide_away_wg_ok"))
    out.append(_router(st))
    return out


def ready(lines: list[Check]) -> bool:
    """Whether a phone can be added: WireGuard runs (a way in that is not
    sure is said, and the phone may be added anyway)."""
    return any(c.part == WG and c.state == OK for c in lines)


def connected(st: dict[str, Any] | None, public: str, now: float | None = None) -> bool:
    """Whether the device of *public* reached the server through the tunnel
    just now (its last handshake, core/wireguard.connected)."""
    from ..core import wireguard
    for d in (st or {}).get("devices") or []:
        if isinstance(d, dict) and d.get("public") == public:
            shake = d.get("handshake")
            return isinstance(shake, int) and wireguard.connected(shake, now)
    return False
