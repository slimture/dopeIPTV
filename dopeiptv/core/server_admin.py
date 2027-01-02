"""The desktop running the home server it is paired with as ``admin``
(docs/design/server-api.md, sections 8.5 and 13.1 - step 5 of its build
order): the server's settings read and changed, its devices revoked, the
household's sync code handed over. No Qt; everything here blocks, so the
window calls it off its thread (ui/mw_home_admin.py), over the pinned link
alone (core/server_link.request: TLS to the pin, a home address, the token
in Authorization).

**What the server answers is outside data** (``read_settings``): only the
settings this app knows (``KNOWN``), each of its type, numbers through
core/num within the bounds the server gives and never past the app's own
(``LIMITS``), words through server_link.text, addresses read again as
addresses, a source's id as server_link reads one; a row that does not
read is left out, the rest kept. The window shows all of it as plain text.

**What is sent** (``changes``): only what differs from what the server said
- a source by its id and whether it is served, never its categories, so
the server keeps each one's own -, and ``widens`` says what of it opens
the server to more (the tuner to more devices, channels for adults, the
Xtream output, the web player or /metrics on) so the window asks first.
``revoke`` refuses this computer's own device: Forget is the way to leave.
``web_asks`` and ``decide_web`` are the browsers asking to watch in the web
player (services/web_asks.py), read as from outside and answered by their
code. ``join`` sends the sync code in the request's body -
never in an address - and waits ``JOIN_TIMEOUT``, longer than the server's
own bound on the round (services/server_settings.JOIN_S), connecting within
server_link.CONNECT_TIMEOUT as watching does.
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import Any

from . import num
from . import server_link as sl

GROUPS = ("watching", "recording", "outputs", "system")
#: The settings this app shows, and their types.
KNOWN = {"tuners": "integer", "adult": "boolean", "sources": "sources",
         "padding_before": "integer", "padding_after": "integer", "open": "choice",
         "open_hosts": "addresses", "metrics": "boolean", "xtream": "boolean",
         "web": "boolean", "name": "text", "port": "integer", "api_port": "integer",
         "vpn_networks": "networks"}
#: The app's own bounds on what a server may say a number is.
LIMITS = {"tuners": (0, 64), "padding_before": (0, 30), "padding_after": (0, 120),
          "port": (1, 65535), "api_port": (1, 65535)}
OPEN_MODES = ("off", "devices", "home")
_RANK = {"off": 0, "devices": 1, "home": 2}
#: What the server says no more of, whatever it sends.
ROWS_MAX = 64
HOSTS_MAX = 32
SOURCES_MAX = 200
NETWORKS_MAX = 64
#: Seconds a join may take: the server's own bound (120 s) and some.
JOIN_TIMEOUT = 135.0
#: The API's own error codes of step 5 (services/server_settings.py), kept as
#: they are; any other is server_link's.
CODES = ("window_host", "standby", "demo", "window_runs", "offline", "sync_on", "busy",
         "sync_stale", "sync_failed", "sync_timeout", "pair_code", "port_taken")
#: What the server says back of what it opens (services/server_settings.warnings).
WARNINGS = ("open_home", "open_devices", "adult", "xtream", "metrics", "web")
#: What of a change opens the server to more, in the order the window asks.
WIDER = ("open", "adult", "xtream", "metrics", "web")
#: Why a join failed (core/sync.SyncError's kinds, as the server says them).
SYNC_KINDS = ("net", "busy", "refused", "full", "big", "none", "read", "newer", "modified",
              "stale", "fail")


@dataclass(frozen=True)
class Setting:
    key: str
    group: str
    type: str
    value: Any
    lo: int | None = None
    hi: int | None = None
    read_only: bool = False
    #: tuners: what the accounts allow, as the server counts it.
    auto: int | None = None


@dataclass(frozen=True)
class SourceRow:
    id: str
    name: str
    kind: str
    served: bool


@dataclass(frozen=True)
class Warn:
    code: str
    networks: tuple[str, ...] = ()
    hosts: tuple[str, ...] = ()


@dataclass(frozen=True)
class ServerSettings:
    rows: dict[str, Setting]
    warnings: tuple[Warn, ...] = ()
    can_join: bool = False
    sync_on: bool = False
    why: str = ""

    def value(self, key: str, default: Any = None) -> Any:
        row = self.rows.get(key)
        return default if row is None else row.value


def _address(text: Any, network: bool = False) -> str | None:
    if not isinstance(text, str) or not 0 < len(text) <= 64:
        return None
    try:
        got = ipaddress.ip_network(text, strict=False) if network else ipaddress.ip_address(text)
    except ValueError:
        return None
    return str(got)


def _sources(value: Any) -> tuple[SourceRow, ...] | None:
    if not isinstance(value, list):
        return None
    out: list[SourceRow] = []
    seen: set[str] = set()
    for s in value[:SOURCES_MAX]:
        if not isinstance(s, dict):
            continue
        sid = s.get("id")
        if not (isinstance(sid, str) and sl._ID.fullmatch(sid)) or sid in seen:
            continue
        seen.add(sid)
        out.append(SourceRow(sid, sl.text(s.get("name"), 64) or sid,
                             sl.text(s.get("kind"), 24), s.get("served") is True))
    return tuple(out)


def _value(key: str, kind: str, raw: dict, lo: int | None, hi: int | None) -> Any:
    """A row's value as the app takes it, else None."""
    v = raw.get("value")
    if kind == "integer":
        n = num.whole(v, None, lo=lo if lo is not None else 0,
                      hi=hi if hi is not None else 65535) if type(v) is int else None
        return n
    if kind == "boolean":
        return v if isinstance(v, bool) else None
    if kind == "choice":
        return v if v in OPEN_MODES else None
    if kind == "text":
        return sl.text(v, 64) if isinstance(v, str) else None
    if kind == "addresses":
        if not isinstance(v, list):
            return None
        got = [a for a in (_address(x) for x in v[:HOSTS_MAX]) if a]
        return tuple(dict.fromkeys(got))
    if kind == "networks":
        if not isinstance(v, list):
            return None
        got = [a for a in (_address(x, True) for x in v[:NETWORKS_MAX]) if a]
        return tuple(dict.fromkeys(got))
    if kind == "sources":
        return _sources(v)
    return None


def read_settings(answer: Any) -> ServerSettings:
    """``GET`` / ``PATCH /api/v1/settings``'s answer; LinkError(BAD_ANSWER)
    for no object."""
    if not isinstance(answer, dict):
        raise sl.LinkError(sl.BAD_ANSWER)
    rows: dict[str, Setting] = {}
    items = answer.get("settings")
    for raw in (items[:ROWS_MAX] if isinstance(items, list) else []):
        if not isinstance(raw, dict):
            continue
        key = raw.get("key")
        if not isinstance(key, str) or key not in KNOWN or key in rows:
            continue
        kind = KNOWN[key]
        if raw.get("type") != kind or raw.get("group") not in GROUPS:
            continue
        lo = hi = None
        if kind == "integer":
            least, most = LIMITS[key]
            lo = num.whole(raw.get("min"), least, lo=least, hi=most) \
                if type(raw.get("min")) is int else least
            hi = num.whole(raw.get("max"), most, lo=least, hi=most) \
                if type(raw.get("max")) is int else most
            if lo > hi:
                lo, hi = least, most
        value = _value(key, kind, raw, lo, hi)
        if value is None:
            continue
        auto = raw.get("auto")
        rows[key] = Setting(key, str(raw["group"]), kind, value, lo, hi,
                            raw.get("read_only") is True,
                            num.whole(auto, None, lo=0, hi=10 ** 4) if type(auto) is int else None)
    warns: list[Warn] = []
    w_items = answer.get("warnings")
    for w in (w_items[:8] if isinstance(w_items, list) else []):
        if not isinstance(w, dict) or w.get("code") not in WARNINGS:
            continue
        nets = w.get("networks")
        hosts = w.get("hosts")
        warns.append(Warn(str(w["code"]),
                          tuple(a for a in (_address(x, True) for x in
                                            (nets[:NETWORKS_MAX] if isinstance(nets, list)
                                             else [])) if a),
                          tuple(a for a in (_address(x) for x in
                                            (hosts[:HOSTS_MAX] if isinstance(hosts, list)
                                             else [])) if a)))
    s = answer.get("sync")
    s = s if isinstance(s, dict) else {}
    why = s.get("why")
    return ServerSettings(rows, tuple(warns), s.get("can_join") is True, s.get("on") is True,
                          why if isinstance(why, str) and why in CODES else "")


def changes(now: ServerSettings, wanted: dict[str, Any]) -> dict[str, Any]:
    """What to send: each of *wanted* that the server may change and that
    differs from *now*. ``sources`` in *wanted*: {id: served}."""
    out: dict[str, Any] = {}
    for key, value in wanted.items():
        row = now.rows.get(key)
        if row is None or row.read_only:
            continue
        if key == "sources":
            have = {s.id: s.served for s in row.value}
            moved = [{"id": sid, "served": bool(on)} for sid, on in dict(value).items()
                     if sid in have and have[sid] != bool(on)]
            if moved:
                out["sources"] = moved
        elif key == "open_hosts":
            hosts = list(value)
            if tuple(hosts) != tuple(row.value):
                out[key] = hosts
        elif value != row.value:
            out[key] = value
    return out


def widens(now: ServerSettings, sent: dict[str, Any]) -> list[str]:
    """What of *sent* opens the server to more (``WIDER``): "open" (the
    tuner to more devices without its token), "adult" (channels for adults
    turned on), "xtream" (the Xtream output turned on), "metrics" (/metrics
    turned on), "web" (the web player turned on) - each a door core/backup.py
    keeps apart too."""
    out = []
    mode = sent.get("open", now.value("open", "off"))
    hosts = tuple(sent.get("open_hosts", now.value("open_hosts", ())))
    was, was_hosts = now.value("open", "off"), tuple(now.value("open_hosts", ()))
    if _RANK.get(mode, 0) > _RANK.get(was, 0) or (
            mode == "devices" and was == "devices" and set(hosts) - set(was_hosts)):
        out.append("open")
    for key in ("adult", "xtream", "metrics", "web"):
        if sent.get(key) is True and now.value(key) is not True:
            out.append(key)
    return out


def warning_words(w: Warn) -> tuple[str, dict[str, Any]]:
    """A warning as the app says it: (an i18n key, its values) - server
    mode's own words for the tuner's door (home_server.exposure)."""
    if w.code == "open_home":
        return (("srv_open_now_home", {"nets": ", ".join(w.networks)}) if w.networks
                else ("srv_open_home_warn", {}))
    if w.code == "open_devices":
        return (("srv_open_now_devices", {"hosts": ", ".join(w.hosts)}) if w.hosts
                else ("srv_open_hosts_none", {}))
    if w.code == "xtream":
        return "hs_adm_xtream_on", {}
    if w.code == "metrics":
        return "hs_adm_metrics_on", {}
    if w.code == "web":
        return "hs_adm_web_on", {}
    return "hs_adm_adult_on", {}


def error_code(e: sl.LinkError) -> str:
    """A refusal's code: step 5's own where the server said one, else the
    link's."""
    code = e.error.get("code")
    return code if isinstance(code, str) and code in CODES else e.code


def sync_kind(e: sl.LinkError) -> str:
    """Why a join failed, as the server said it ("" for none known)."""
    kind = e.error.get("kind")
    return kind if isinstance(kind, str) and kind in SYNC_KINDS else ""


def stale_days(e: sl.LinkError) -> int:
    days = e.error.get("days")
    return num.whole(days, 0, lo=0, hi=100_000) if type(days) is int else 0


# -- what the window asks ------------------------------------------------------------------------

def get(paired: sl.Paired) -> ServerSettings:
    return read_settings(sl.request(paired, "GET", "/api/v1/settings"))


def save(paired: sl.Paired, sent: dict[str, Any]) -> ServerSettings:
    """*sent* stored on the server (``changes``' answer): the settings now."""
    return read_settings(sl.request(paired, "PATCH", "/api/v1/settings", sent))


def revoke(paired: sl.Paired, device: str) -> None:
    """Device *device* taken away on the server - never this computer's own
    (LinkError SCOPE: Forget is the way to leave)."""
    if device == paired.device:
        raise sl.LinkError(sl.SCOPE)
    if not sl._DEV.fullmatch(device or ""):
        raise sl.LinkError(sl.NOT_FOUND)
    sl.request(paired, "DELETE", f"/api/v1/devices/{device}", expected=(204,))


def set_control(paired: sl.Paired, device: str, on: bool) -> sl.Device:
    """Whether device *device* may change what plays on the server computer
    (``control``), as this admin chooses after pairing: its record as the
    server keeps it now. Never this computer's own (LinkError SCOPE: an
    admin holds it anyway); the server says INVALID for one that cannot
    hold it - a kids device, an Xtream login, a metrics token."""
    return _set(paired, device, {"control": bool(on)})


def set_record(paired: sl.Paired, device: str, on: bool) -> sl.Device:
    """Whether device *device* may schedule recordings on the server
    (``record``), as ``set_control``. An older server answers INVALID."""
    return _set(paired, device, {"record": bool(on)})


def set_recordings(paired: sl.Paired, device: str, on: bool) -> sl.Device:
    """Whether device *device* may see and play the server's recordings
    (``recordings``), as ``set_control``. An older server answers INVALID."""
    return _set(paired, device, {"recordings": bool(on)})


def set_download(paired: sl.Paired, device: str, on: bool) -> sl.Device:
    """Whether device *device*'s app may keep files to play without the
    server (``download``), as ``set_control``. An older server answers
    INVALID."""
    return _set(paired, device, {"download": bool(on)})


def _set(paired: sl.Paired, device: str, change: dict[str, bool]) -> sl.Device:
    if device == paired.device:
        raise sl.LinkError(sl.SCOPE)
    if not sl._DEV.fullmatch(device or ""):
        raise sl.LinkError(sl.NOT_FOUND)
    got = sl.request(paired, "PATCH", f"/api/v1/devices/{device}", change)
    devs, _next = sl.read_devices({"items": [got]})
    if len(devs) != 1 or devs[0].id != device:
        raise sl.LinkError(sl.BAD_ANSWER)
    return devs[0]


def may_get_control(dev: sl.Device) -> bool:
    """Whether the admin may give device *dev* control or take it away: one
    that watches and is no child's - an admin holds it anyway; a web
    browser, an Xtream login and a metrics token never (the server refuses
    them: server_devices.DeviceStore.set_control)."""
    return not dev.kids and dev.kind != "browser" and "admin" not in dev.scopes and \
        any(s in ("watch", "record") for s in dev.scopes)


def join(paired: sl.Paired, raw: bytes, stale_ok: bool = False) -> int:
    """The household's sync code (*raw*, its 32 bytes) handed to the server,
    in the body alone: how many sources it has once joined."""
    from . import sync
    body: dict[str, Any] = {"code": sync.format_code(raw)}
    if stale_ok:
        body["stale_ok"] = True
    got = sl.request(paired, "POST", "/api/v1/sync/join", body, timeout=JOIN_TIMEOUT,
                     connect_timeout=sl.CONNECT_TIMEOUT)     # a server at home answers at once
    n = got.get("sources") if isinstance(got, dict) else None
    return num.whole(n, 0, lo=0, hi=10 ** 4) if type(n) is int else 0


# -- browsers asking to watch (the web player) ------------------------------------------------

#: At most so many asks and kids profiles are read from an answer.
ASKS_MAX = 8
PROFILES_MAX = 32
_ASK_CODE = re.compile(r"[23456789ABCDEFGHJKMNPQRSTUVWXYZ]{4,6}")
_BROWSER = re.compile(r"[A-Za-z0-9 .·-]{1,40}")
_PROFILE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


@dataclass(frozen=True)
class WebAsk:
    """A browser asking to watch in the server's web player: the *code* it
    shows, its address (*who*), the seconds its code has left, and what it
    says it is (*browser*: the server's own words for it, "" for none -
    unproven)."""
    code: str
    who: str
    seconds: int
    browser: str = ""


@dataclass(frozen=True)
class WebAsks:
    """The browsers waiting, and the household's kids profiles - (id,
    name) - one may be allowed for."""
    items: tuple[WebAsk, ...] = ()
    profiles: tuple[tuple[str, str], ...] = ()


def read_web_asks(answer: Any) -> WebAsks:
    """``GET /api/v1/web_requests``'s answer, read as from outside: a code
    of the page's own form, an address read again as one, a browser's name
    of the server's own words or none, numbers in range; at most ASKS_MAX
    and PROFILES_MAX."""
    d = answer if isinstance(answer, dict) else {}
    items, profiles = d.get("items"), d.get("profiles")
    asks = []
    for r in (items[:ASKS_MAX] if isinstance(items, list) else []):
        if not isinstance(r, dict):
            continue
        code, who, said = r.get("code"), _address(r.get("from")), r.get("browser")
        if not (isinstance(code, str) and _ASK_CODE.fullmatch(code)) or who is None:
            continue
        secs = r.get("seconds")
        asks.append(WebAsk(code, who,
                           num.whole(secs, 0, lo=0, hi=3600) if type(secs) is int else 0,
                           said if isinstance(said, str) and _BROWSER.fullmatch(said) else ""))
    kids = []
    for p in (profiles[:PROFILES_MAX] if isinstance(profiles, list) else []):
        pid = p.get("id") if isinstance(p, dict) else None
        name = sl.text(p.get("name")) if isinstance(p, dict) else ""
        if isinstance(pid, str) and _PROFILE_ID.fullmatch(pid) and name:
            kids.append((pid, name))
    return WebAsks(tuple(asks), tuple(kids))


def web_asks(paired: sl.Paired) -> WebAsks | None:
    """The browsers asking to watch on the server - None for a server from
    before the web player, which has no such list."""
    try:
        return read_web_asks(sl.request(paired, "GET", "/api/v1/web_requests"))
    except sl.LinkError as e:
        if e.code == sl.NOT_FOUND:
            return None
        raise


def decide_web(paired: sl.Paired, code: str, allow: bool, profile: str = "") -> bool:
    """This admin's answer for the browser showing *code*: allowed (for
    kids *profile* when one is named) or denied. False when none waits
    with that code any more (its code ran out)."""
    body: dict[str, Any] = {"code": code, "allow": bool(allow)}
    if allow and profile:
        body["profile"] = profile
    try:
        sl.request(paired, "POST", "/api/v1/web_requests", body)
    except sl.LinkError as e:
        if e.code == sl.NOT_FOUND:
            return False
        raise
    return True
