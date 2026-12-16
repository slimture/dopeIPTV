"""The home server's settings and its joining sync over its API
(services/server_api.py; docs/design/server-api.md, sections 8.5 and 13.1 -
step 5 of its build order, "Running the server from the app"). No Qt.

**The settings** (``GET`` / ``PATCH /api/v1/settings``, ``admin``): server
mode's own - its port, tuners, the sources and categories served, channels
for adults, who may use the tuner without its token (``open``,
``open_hosts``), ``/metrics`` and the Xtream output - and the padding of a
programme recorded from the guide, each one a row (``view``) with its
``group`` (``GROUPS``: watching, recording, outputs, system - the native
apps lay them out by it), its ``type``, its bounds and ``read_only`` where
it is: the server's ``name`` (set on the server's page in a browser by
its admin alone - home_server.K_NAME: no paired device renames it, an
admin device included), the API's own port (changed only where the
server runs - a device would cut its own way in) and the networks besides
its own it takes as home (the other networks at home, set in the app on
the server's computer: Settings > Home server). ``PATCH`` takes ``{key: value}`` and checks each as the
server's page's ``changes_from_page`` does - a port 1024-65535, tuners
0-64, sources this server has, at most ``OPEN_HOSTS_MAX`` devices let in
and each a home address (``read_changes``: an unknown key, a read-only one
or a value out of range refuses the whole request, ``Invalid``) - and
stores only what changed, through the host (``HomeServer.save``: the
window's thread, or the headless host's lock). A source named without
``categories`` keeps the categories it is served with. Every answer says,
in plain words, what the tuner is open to and that channels for adults go
out (``warnings``: home_server.exposure's words, in English; the app says
them in its own language by their ``code``).

**Opening the tuner from a device.** A ``PATCH`` that widens ``open``
(nobody, then the devices listed, then every device of the server's
networks; or more devices listed) keeps which device did it
(``home_server.K_OPEN_BY``: the device's name, this computer's alone -
never synced or in a backup) and takes back ``K_OPEN_TOLD`` and
``K_OPEN_RETOLD``, so the window that hosts the server says so on its
decision card, naming the device; one that narrows it lets ``K_OPEN_BY``
go, and the window's card closes. A device never sets either mark: that is
the person's answer on the server's own computer.

**Joining sync** (``POST /api/v1/sync/join``, ``admin``): the household's
sync code handed over the pinned connection (13.1; the maintainer's open
question 11) - only the long sync code, never sync's short pair code
(``pair_code``), and never in an address. It is refused, each with a code of
its own, where the server is not the one to sync: the window as its host
(``window_host``: the window syncs as the person set it), a ``--standby``
run (``standby``) or the demo (``demo``), a server on a computer whose
window runs (``window_runs``), offline mode (``offline``), and a server that
syncs already (``sync_on``). One round at a time in this process
(server_sync.ROUND): a second join, or a join while the server's own round
runs, is told ``busy``. The round is the terminal's ``--pair`` round
(server_sync.run_round with *join*), bounded by ``JOIN_S`` - the device's
request waits longer (core/server_admin.JOIN_TIMEOUT). A copy last saved
more than core/sync.STALE_DAYS ago is not taken unless the request says
``stale_ok`` (``sync_stale``, with its age in days: the app asks first). The
code is registered with the log's mask and kept from dopeiptv.org's
requests as it is read (core/sync.keep_secret), and stored only once the
round brought what it came for.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field, replace
from typing import Any

from ..core import num
from ..core.log import log

GROUPS = ("watching", "recording", "outputs", "system")
#: At most this many keys in one PATCH, sources in it, and categories of one.
KEYS_MAX = 32
SOURCES_MAX = 200
CATEGORIES_MAX = 5000
CATEGORY_ID_MAX = 128
#: A device's name kept as K_OPEN_BY.
BY_MAX = 64
#: The longest a join's round may take before its answer says so.
JOIN_S = 120.0
#: A code as sent: anything longer is no code.
CODE_MAX = 256
#: Who may use the tuner without its token, narrowest first.
_RANK = {"off": 0, "devices": 1, "home": 2}


class Invalid(ValueError):
    """A PATCH that does not read: its message and the key at fault."""

    def __init__(self, message: str, key: str = "") -> None:
        super().__init__(message)
        self.key = key


@dataclass(frozen=True)
class Now:
    """The settings as they are, for ``read_changes``."""
    port: int
    tuners: int
    adult: bool
    open: str
    open_hosts: tuple[str, ...]
    metrics: bool
    xtream: bool
    sources: dict[str, list[str]] = field(default_factory=dict)
    #: The ids of the household's sources this server can serve, and the
    #: one served while none is chosen (the first).
    known: tuple[str, ...] = ()
    pad_before: int = 0
    pad_after: int = 0
    told: bool = False
    open_by: str = ""
    #: A backup put back opened the door (home_server.K_OPEN_RESTORED).
    restored: bool = False
    #: Ports the tuner may not move to: the API's own and the app's other
    #: servers' (home_server.avoided_ports).
    avoid: frozenset[int] = frozenset()
    #: Where the tuner listens (``listening``: the port a move goes to once
    #: it is bound); 0 for the setting's.
    listening: int = 0
    #: The web player (services/web_player.py).
    web: bool = False

    def served(self) -> dict[str, list[str]]:
        """The sources served and their categories, as the server serves
        them: those chosen, else the first one, every category."""
        if self.sources:
            return {k: list(v) for k, v in self.sources.items() if k in self.known}
        return {self.known[0]: []} if self.known else {}


@dataclass
class Plan:
    """What a PATCH stores, and what it did to the tuner's door."""
    changes: dict[str, str] = field(default_factory=dict)
    widened: bool = False
    narrowed: bool = False
    #: The port the tuner is to listen on, where it does not yet - a new
    #: one, or the stored one a move could not reach before.
    move_to: int | None = None


def _api_error(*a: Any, **kw: Any) -> Exception:
    from .server_api import ApiError
    return ApiError(*a, **kw)


def _bool(body: dict, key: str) -> bool:
    v = body[key]
    if not isinstance(v, bool):
        raise Invalid(f"{key} is true or false", key)
    return v


def _int(body: dict, key: str, lo: int, hi: int) -> int:
    v = body[key]
    n = num.whole(v, None, lo=lo, hi=hi) if type(v) is int else None
    if n is None:
        raise Invalid(f"{key} is a whole number from {lo} to {hi}", key)
    return n


_SEPARATOR = re.compile(r"[\s,;]")


def _hosts(value: Any) -> tuple[str, ...]:
    from .home_server import OPEN_HOSTS_MAX, parse_open_hosts
    if not isinstance(value, list) or len(value) > OPEN_HOSTS_MAX \
            or not all(isinstance(h, str) and 0 < len(h) <= 64 for h in value):
        raise Invalid(f"open_hosts is a list of at most {OPEN_HOSTS_MAX} addresses", "open_hosts")
    if any(_SEPARATOR.search(h.strip()) for h in value):
        # One address an element: "a,b c" would pass the count and be cut.
        raise Invalid("open_hosts takes one address an element", "open_hosts")
    good, bad = parse_open_hosts(" ".join(value))
    if bad:
        raise Invalid("open_hosts takes home addresses and this computer's alone", "open_hosts")
    return tuple(good)


def _sources(value: Any, now: Now) -> dict[str, list[str]]:
    """The sources served once *value* - a list of {"id", "served"?,
    "categories"? (a list, or null for every one)} - is applied to those
    served now: a source not named stays as it is; one named without
    categories keeps its own."""
    if not isinstance(value, list) or len(value) > SOURCES_MAX:
        raise Invalid(f"sources is a list of at most {SOURCES_MAX}", "sources")
    out = now.served()
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, dict) or set(item) - {"id", "served", "categories"}:
            raise Invalid('each source is {"id", "served", "categories"}', "sources")
        pid = item.get("id")
        if not isinstance(pid, str) or pid not in now.known or pid in seen:
            raise Invalid("a source this server has, once", "sources")
        seen.add(pid)
        served = item.get("served", pid in out)
        if not isinstance(served, bool):
            raise Invalid("served is true or false", "sources")
        cats = item.get("categories", ...)
        if cats is ... or cats is None:
            kept = [] if cats is None else list(now.sources.get(pid, out.get(pid, [])))
        elif isinstance(cats, list) and len(cats) <= CATEGORIES_MAX and all(
                isinstance(c, str) and 0 < len(c) <= CATEGORY_ID_MAX for c in cats):
            kept = list(dict.fromkeys(cats))
        else:
            raise Invalid(f"categories is null or a list of at most {CATEGORIES_MAX} ids",
                          "sources")
        if served:
            out[pid] = kept
        else:
            out.pop(pid, None)
    if not out:
        raise Invalid("one source at least is served", "sources")
    return out


#: What PATCH takes, and the settings key each is stored under.
WRITABLE = ("port", "tuners", "adult", "sources", "open", "open_hosts", "metrics", "xtream",
            "web", "padding_before", "padding_after")
READ_ONLY = ("name", "api_port", "vpn_networks")


def wider(old: str, old_hosts: tuple[str, ...], new: str, new_hosts: tuple[str, ...]) -> int:
    """1 when the tuner is open to more once changed, -1 to fewer, else 0."""
    a, b = _RANK.get(old, 0), _RANK.get(new, 0)
    if a != b:
        return 1 if b > a else -1
    if new == "devices":
        if set(new_hosts) - set(old_hosts):
            return 1
        if set(old_hosts) - set(new_hosts):
            return -1
    return 0


def read_changes(body: Any, now: Now, by: str = "") -> Plan:
    """A PATCH's body (from outside) as the settings it changes - only what
    differs from *now* - for the device named *by*. Invalid for anything
    that does not read; nothing is half taken."""
    from ..core.series_rules import PAD_AFTER_KEY, PAD_AFTER_MAX, PAD_BEFORE_KEY, PAD_BEFORE_MAX
    from . import home_server as hs
    if not isinstance(body, dict) or not body:
        raise Invalid("the body is an object of the settings to change")
    if len(body) > KEYS_MAX:
        raise Invalid(f"at most {KEYS_MAX} settings at once")
    for key in body:
        if key in READ_ONLY:
            raise Invalid(f"{key} is read-only", key)
        if key not in WRITABLE:
            raise Invalid("no such setting", str(key)[:64])
    plan = Plan()
    out = plan.changes
    if "port" in body:
        port = _int(body, "port", 1024, 65535)
        here = now.listening or now.port
        if port in now.avoid:
            # Only a port that changes: the whole object sent back as it
            # was read is never refused for the port it already has.
            if port not in (now.port, here):
                raise Invalid("port is the API's own or another of the app's servers'", "port")
        elif port != here:
            plan.move_to = port
        if port != now.port:
            out[hs.K_PORT] = str(port)
    if "tuners" in body:
        n = _int(body, "tuners", 0, hs.MAX_TUNERS)
        if n != now.tuners:
            out[hs.K_TUNERS] = str(n)
    for name, key, was in (("adult", hs.K_ADULT, now.adult), ("metrics", hs.K_METRICS, now.metrics),
                           ("xtream", hs.K_XTREAM, now.xtream), ("web", hs.K_WEB, now.web)):
        if name in body:
            on = _bool(body, name)
            if on != was:
                out[key] = "true" if on else "false"
    for name, key, most, had in (("padding_before", PAD_BEFORE_KEY, PAD_BEFORE_MAX, now.pad_before),
                                 ("padding_after", PAD_AFTER_KEY, PAD_AFTER_MAX, now.pad_after)):
        if name in body:
            n = _int(body, name, 0, most)
            if n != had:
                out[key] = str(n)
    if "sources" in body:
        served = _sources(body["sources"], now)
        if served != now.served():
            out[hs.K_SOURCES] = json_sources(served)
    mode, hosts = now.open, now.open_hosts
    if "open" in body:
        mode = body["open"]
        if mode not in hs.OPEN_MODES:
            raise Invalid("open is off, devices or home", "open")
        if mode != now.open:
            out[hs.K_OPEN] = mode
    if "open_hosts" in body:
        hosts = _hosts(body["open_hosts"])
        if hosts != now.open_hosts:
            out[hs.K_OPEN_HOSTS] = ", ".join(hosts)
    way = wider(now.open, now.open_hosts, mode, hosts)
    if way and now.restored:
        out[hs.K_OPEN_RESTORED] = ""        # the door chosen again: no backup's to name
    if way > 0:
        plan.widened = True
        if now.told:
            out[hs.K_OPEN_TOLD] = ""        # the window says it again, naming the device
            out[hs.K_OPEN_RETOLD] = ""
        name = " ".join(str(by or "").split())[:BY_MAX] or "a device"
        if name != now.open_by:
            out[hs.K_OPEN_BY] = name
    elif way < 0:
        plan.narrowed = True
        if now.open_by:
            out[hs.K_OPEN_BY] = ""
    return plan


def json_sources(served: dict[str, list[str]]) -> str:
    import json
    return json.dumps(served, sort_keys=True)


# -- what it is now ----------------------------------------------------------------------------

def _settings_of(api: Any) -> tuple[Any, Any]:
    store = api.store
    return store.settings, store.lock


def now_of(api: Any) -> Now:
    """The settings as the server has them now."""
    from ..core.series_rules import padding
    from . import home_server as hs
    home = api.home
    cfg = home.config
    everything = [str(p["id"]) for p in (home.host.sources() or [])
                  if p.get("id") and p.get("kind") != "local"]
    settings, lock = _settings_of(api)
    with lock:
        try:
            settings.sync()
        except Exception:  # noqa: BLE001 - a test's settings have none
            pass
        before, after = padding(settings)
        told = hs.open_told(settings) or hs.open_retold(settings)
        by = str(settings.value(hs.K_OPEN_BY, "") or "")
        restored = hs.read_flag(settings.value(hs.K_OPEN_RESTORED, False))
        avoid = {int(api.port), api_port_of(settings)} | hs.avoided_ports(settings)
    now = Now(port=int(cfg.port), tuners=int(cfg.tuners), adult=bool(cfg.adult),
              open=str(cfg.open), open_hosts=tuple(cfg.open_hosts), metrics=bool(cfg.metrics),
              xtream=bool(cfg.xtream), sources={k: list(v) for k, v in cfg.sources.items()},
              known=tuple(everything), pad_before=before, pad_after=after, told=told,
              open_by=by, restored=restored, avoid=frozenset(avoid), web=bool(cfg.web))
    return replace(now, listening=listening(api, now))


def api_port_of(settings: Any) -> int:
    """The API's port as its settings have it (server_api.api_port)."""
    from .server_api import api_port
    return api_port(settings)


def listening(api: Any, now: Now) -> int:
    """Where the tuner really listens: the port a change moves it to once
    that is bound (``HomeServer.moving_to``), else its server's port while
    it runs - a move that could not bind leaves it where it was -, else the
    setting."""
    home = api.home
    moving = getattr(home, "moving_to", None)
    if isinstance(moving, int) and moving > 0:
        return moving
    port = getattr(home, "port", None) if home.running else None
    return int(port) if isinstance(port, int) and port > 0 else now.port


def _networks(api: Any) -> list[str]:
    """The other networks at home as the server reads them (Settings >
    Home server's, Nerd on or off), or the run's own (``--other-networks``):
    what it takes as home besides its own."""
    from ..core import home_net, nerd
    run = home_net.run_networks()
    if run is not None:
        return [e.text for e in home_net.read(run)[0]][:64]
    settings, lock = _settings_of(api)
    with lock:
        n = nerd.Nerd(settings)
        entries, _bad = home_net.read(n.get(home_net.KEY))
    return [e.text for e in entries][:64]


def warnings(now: Now) -> list[dict[str, Any]]:
    """What the tuner is open to without its token, and channels for adults
    going out, in plain words (English: a device says them in its own
    language by their code)."""
    from . import home_server as hs
    out: list[dict[str, Any]] = []
    key, values = hs.exposure(now.open, now.open_hosts,
                              hs.home_networks() if now.open == hs.OPEN_HOME else ())
    if key == "srv_open_now_home":
        out.append({"code": "open_home", "networks": values["nets"].split(", "),
                    "message": f"Every device on {values['nets']} can use the tuner and watch "
                               "the channels served without a token - a guest's phone or a smart "
                               "TV too."})
    elif key == "srv_open_home_warn":
        out.append({"code": "open_home", "networks": [],
                    "message": "Every device on the server's networks can use the tuner and watch "
                               "the channels served without a token - a guest's phone or a smart "
                               "TV too."})
    elif key == "srv_open_now_devices":
        out.append({"code": "open_devices", "hosts": list(now.open_hosts),
                    "message": f"Only {values['hosts']} can use the tuner without its token; "
                               "every other device needs it."})
    elif key == "srv_open_hosts_none":
        out.append({"code": "open_devices", "hosts": [],
                    "message": "No device is let in without the token yet."})
    if now.adult:
        out.append({"code": "adult",
                    "message": "Channels and categories for adults go out in the lineup and the "
                               "shared playlist, to every device the server serves."})
    if now.xtream:
        out.append({"code": "xtream",
                    "message": "The Xtream output is on: a player with a login made on the server "
                               "lists and watches the channels it serves."})
    if now.web:
        out.append({"code": "web",
                    "message": "The web player is on: a web browser paired with a code made on the "
                               "server watches at /web/ on the home network, over plain http."})
    if now.metrics:
        out.append({"code": "metrics",
                    "message": "/metrics is on: Prometheus with a metrics token made on the server "
                               "reads its counts - never a title, a channel or a device."})
    return out


def view(api: Any, now: Now | None = None) -> dict[str, Any]:
    """``GET /api/v1/settings``: every setting a row of its own."""
    from ..core.series_rules import PAD_AFTER_MAX, PAD_BEFORE_MAX
    from . import home_server as hs
    now = now if now is not None else now_of(api)
    home = api.home
    sources = home.settings_view().get("sources", [])
    rows: list[dict[str, Any]] = [
        {"key": "tuners", "group": "watching", "type": "integer", "value": now.tuners,
         "min": 0, "max": hs.MAX_TUNERS, "auto": int(home.auto_tuners())},
        {"key": "adult", "group": "watching", "type": "boolean", "value": now.adult},
        {"key": "sources", "group": "watching", "type": "sources", "value": sources,
         "max_items": SOURCES_MAX},
        {"key": "padding_before", "group": "recording", "type": "integer",
         "value": now.pad_before, "min": 0, "max": PAD_BEFORE_MAX, "unit": "minutes"},
        {"key": "padding_after", "group": "recording", "type": "integer",
         "value": now.pad_after, "min": 0, "max": PAD_AFTER_MAX, "unit": "minutes"},
        {"key": "open", "group": "outputs", "type": "choice", "value": now.open,
         "choices": list(hs.OPEN_MODES)},
        {"key": "open_hosts", "group": "outputs", "type": "addresses",
         "value": list(now.open_hosts), "max_items": hs.OPEN_HOSTS_MAX},
        {"key": "metrics", "group": "outputs", "type": "boolean", "value": now.metrics},
        {"key": "xtream", "group": "outputs", "type": "boolean", "value": now.xtream},
        {"key": "web", "group": "outputs", "type": "boolean", "value": now.web},
        {"key": "name", "group": "system", "type": "text", "value": api.name,
         "read_only": True},
        {"key": "port", "group": "system", "type": "integer", "value": listening(api, now),
         "min": 1024, "max": 65535},
        {"key": "api_port", "group": "system", "type": "integer", "value": int(api.port),
         "read_only": True},
        {"key": "vpn_networks", "group": "system", "type": "networks",
         "value": _networks(api), "read_only": True},
    ]
    return {"settings": rows, "warnings": warnings(now), "sync": sync_view(api)}


# -- sync ----------------------------------------------------------------------------------------

def _window_runs(api: Any) -> bool:
    """Whether the app's window runs on the server's computer: the
    headless recorder's look, else the recordings' claims (False when that
    cannot be known, as the terminal's ``--pair`` reads it)."""
    rec = getattr(api.home.host, "recorder", None)
    look = getattr(rec, "window_runs", None)
    if callable(look):
        try:
            return bool(look())
        except Exception as e:  # noqa: BLE001 - asked of the claims instead
            log.debug("server: whether a window runs not said by the recorder: %s", e)
    from ..core import rec_claims
    settings, lock = _settings_of(api)
    try:
        with lock:
            claims = rec_claims.for_settings(settings, rec_claims.SERVER)
        return claims is not None and claims.present(rec_claims.WINDOW)
    except (OSError, ValueError):
        return False


def _syncs(settings: Any, lock: Any) -> bool:
    """Whether the server syncs already: a code in its settings."""
    from ..core import sync
    with lock:
        try:
            settings.sync()
        except Exception:  # noqa: BLE001 - a test's settings have none
            pass
        return sync.code_of(settings) is not None


def join_refusal(api: Any) -> str:
    """Why this server may not join sync now ("" when it may)."""
    from ..core import offline
    host = api.home.host
    if getattr(host, "kind", "") == "window":
        return "window_host"
    if getattr(host, "standby", False):
        return "standby"
    if getattr(host, "demo", False):
        return "demo"
    if offline.on():
        return "offline"
    settings, lock = _settings_of(api)
    if _syncs(settings, lock):
        return "sync_on"
    if _window_runs(api):
        return "window_runs"
    return ""


def sync_view(api: Any) -> dict[str, Any]:
    """Whether the server can be handed the sync code - never the code."""
    why = join_refusal(api)
    return {"can_join": not why, "on": why == "sync_on", **({"why": why} if why else {})}


_REFUSED = {
    "window_host": "the app's window runs this server: it syncs as its own Settings say",
    "standby": "a standby server records alone and syncs nothing",
    "demo": "the demo server syncs nothing",
    "window_runs": "the app's window runs on the server's computer: it syncs there",
    "offline": "offline mode is on",
    "sync_on": "the server syncs already",
}


def read_join(body: Any) -> tuple[bytes, bool]:
    """A join's body (from outside): the sync code's 32 bytes and whether a
    copy saved long ago may be taken. Invalid for anything else - sync's
    short pair code said apart (its key "pair_code")."""
    from ..core import sync, sync_pair
    if not isinstance(body, dict) or set(body) - {"code", "stale_ok"}:
        raise Invalid('the body is {"code", "stale_ok"}')
    code = body.get("code")
    if not isinstance(code, str) or not 0 < len(code) <= CODE_MAX:
        raise Invalid("code is the household's sync code", "code")
    stale_ok = body.get("stale_ok", False)
    if not isinstance(stale_ok, bool):
        raise Invalid("stale_ok is true or false", "stale_ok")
    raw = sync.parse_code(code)
    if raw is None:
        if sync_pair.code_kind(code) == "pair":
            raise Invalid("the household's long sync code, not the short pair code", "pair_code")
        raise Invalid("code is the household's sync code", "code")
    return raw, stale_ok


def join(api: Any, body: Any, endpoint: str | None = None, path: Any = None,
         wait: float | None = None) -> dict[str, Any]:
    """``POST /api/v1/sync/join``: the server joins the household's sync
    with the code a paired admin sent. Raises ApiError."""
    from ..core import sync
    from . import server_sync
    why = join_refusal(api)
    if why:
        raise _api_error(409, why, _REFUSED[why])
    try:
        raw, stale_ok = read_join(body)
    except Invalid as e:
        if e.key == "pair_code":
            raise _api_error(422, "pair_code", str(e), field="code") from None
        raise _api_error(422, "invalid", str(e), field=e.key or "code") from None
    sync.keep_secret(raw)
    if not server_sync.ROUND.acquire(blocking=False):
        raise _api_error(409, "busy", "a sync round runs already - try again in a moment",
                         {"Retry-After": "10"})
    got: dict[str, Any] = {}
    started = False
    try:
        settings, lock = _settings_of(api)
        if _syncs(settings, lock):
            # Joined since it was asked (the server's own round, another
            # join): what the lock now holds is the answer.
            raise _api_error(409, "sync_on", _REFUSED["sync_on"])
        state = sync.State(path if path is not None else sync.state_path(), sync.derive(raw)[0])
        state.fresh = state.joining = True

        def run() -> None:
            try:
                server_sync.run_round(settings, lock, state, raw, endpoint, stale_ok=stale_ok,
                                      join=True)
                got["ok"] = True
            except sync.SyncError as e:
                got["error"] = e
            except Exception as e:  # noqa: BLE001 - said by its kind, never a traceback with the code
                log.warning("sync: the server's join failed (%s)", type(e).__name__)
                got["error"] = sync.SyncError("fail")
            finally:
                server_sync.ROUND.release()
        t = threading.Thread(target=run, name="server-sync-join", daemon=True)
        t.start()
        started = True
    finally:
        if not started:
            server_sync.ROUND.release()     # never held for good by a join that did not run
    wait = JOIN_S if wait is None else wait
    t.join(wait)
    if t.is_alive():
        log.warning("sync: the server's join took longer than %d s - it goes on", int(wait))
        raise _api_error(504, "sync_timeout", "the join goes on, longer than it should")
    err = got.get("error")
    if isinstance(err, sync.SyncError):
        if err.kind == "stale":
            days = sync.age_days(err.saved)
            log.info("sync: the server did not join - the copy there was %d days old", days)
            raise _api_error(409, "sync_stale", f"the copy there was last saved {days} days ago",
                             days=days)
        log.info("sync: the server did not join (%s)", err.kind)
        raise _api_error(502, "sync_failed", "the server did not join", kind=err.kind,
                         size=int(err.size))
    from ..core.stores import PlaylistStore
    with lock:
        n = len([p for p in PlaylistStore(settings).playlists() if p.get("kind") != "local"])
    log.info("sync: the server joined the household's sync, sent by a paired admin - "
             "%d source(s) now", n)
    return {"joined": True, "sources": n}


# -- the routes ------------------------------------------------------------------------------

def answer(h: Any, route: str, method: str, dev: Any, q: dict[str, str]) -> bool:
    """The routes of the settings and of joining sync for handler *h*:
    whether *route* was one of them (answered, or an ApiError raised)."""
    from . import home_server as hs
    api = h.api
    if route == "settings":
        h._only(method, "GET", "PATCH")
        h._need(dev, "admin")
        if method == "GET":
            h._send(200, view(api))
            return True
        body = h._read_body()
        now = now_of(api)
        try:
            plan = read_changes(body, now, dev.name)
        except Invalid as e:
            raise _api_error(422, "invalid", str(e), field=e.key or "settings") from None
        home = api.home
        move_to = plan.move_to
        if move_to is not None and not home.prepare_move(move_to):
            # Bound before anything is stored, so the answer says where it
            # listens and nothing takes the port before the move: one in use
            # would leave the tuner where it is now and - at the next start -
            # on a port another program holds.
            raise _api_error(409, "port_taken", "that port is in use on the server's computer",
                             field="port")
        try:
            if plan.changes:
                home.save(plan.changes)
                log.info("server: settings changed by %s - %s", dev.name,
                         ", ".join(sorted(k for k in plan.changes)))
                if plan.widened:
                    cfg = home.config
                    log.warning("server: %s let %s use the tuner without its token", dev.name,
                                "every device of this computer's networks"
                                if cfg.open == hs.OPEN_HOME
                                else ", ".join(cfg.open_hosts) or "no device")
            if move_to is not None and hs.K_PORT not in plan.changes:
                home.move_soon()        # the stored port, which a move could not reach before
        except BaseException:
            if move_to is not None:
                home.cancel_move()
            raise
        h._send(200, view(api))
        return True
    if route == "sync/join":
        h._only(method, "POST")
        h._need(dev, "admin")
        body = h._read_body()
        h._send(200, join(api, body, getattr(api, "sync_endpoint", None),
                          getattr(api, "sync_path", None)))
        return True
    return False
