"""The home server's API: ``https://<server>:3676/api/v1/`` - JSON, TLS only,
for paired devices (docs/design/server-api.md, sections 4 to 8 and 11.1;
the maintainer's decisions in its section 18). Step 1 of its build order:
the server's info, pairing by a code, devices and their revocation, the
status, the sources, their categories and channels.

Beside server mode's plain http on 3675, which stays exactly as it was:
both are one ``HomeServer`` (services/home_server.py), so the API sees the
lineup, the restream and the limits the tuner does. Started by its host
with server mode - ``dopeiptv --server`` (headless.py), or the window while
server mode is on (ui/mw_server.py, decision 5) - and stopped with it.

**The listener** (``ApiServer``, ``_Listener``): bound where server mode
binds, port ``nerd_server_api_port`` (3676), only TLS (core/server_identity:
the server's own key, TLS 1.3 preferred, 1.2 with ECDHE and AEAD alone).
An address that is not this computer nor the home network is closed before
a byte is read (``verify_request``); the handshake runs on the connection's
own thread with a time limit (``finish_request``, HANDSHAKE_S), never on the
accepting one; at most 256 connections at once and 64 per address, an idle
connection let go (core/exclusive_bind.py). HTTP/1.1 with keep-alive; a
request line, its headers, its body and its time limited (PATH_MAX,
HEADERS_MAX, MAX_BODY, ANSWER_S); no chunked body.

**The gate, in this order** (section 8.2, core/home_gate.py): a request that
says it was forwarded - ``Forwarded``, ``Via``, ``X-Forwarded-*``,
``X-Real-IP`` - ``403 proxied`` (decision 13: a reverse proxy in front would
make the internet look like the home network); a Host that is no name of
the home ``421 misdirected``; a web page's request ``403 cross_site`` - both
before anything is counted; shut out or over budget (per address, and every
address together) ``429``; then the token: only ``Authorization: Bearer``,
never a query or a cookie - none or unknown ``401`` with
``WWW-Authenticate: Bearer``, a wrong one counted towards the address's
lock-out (never this computer's); the device's own budget
(DEVICE_RATE a second); a scope it lacks ``403 scope``.

**Devices and tokens** (core/server_devices.py): 256-bit tokens kept as
their SHA-256; ``watch`` within ``record`` within ``admin``. **Pairing**
(core/server_pair.py): by a code made by an ``admin`` device
(``POST /api/v1/pairings``), dopeiptvctl, or the server's page opened on this
computer itself; ``POST /api/v1/pair`` checks the device's proof over the
server's own key and answers with the token and the server's proof.
**Revocation**: ``DELETE /api/v1/devices/<id>`` - the token opens nothing
from the next request on.

**What is served** is what the tuner serves (``HomeServer.lineup``: hidden,
locked and adult categories and channels hidden by hand left out as there);
a kids device gets that and less - never a channel for adults, whatever
``nerd_server_adult`` says, nor one of no category or of a category its
source does not list (``kids_lineup``), and no recordings (decision 3: by
the kids profile's rules). A channel's logo is
``null`` until the server serves logos from its own cache (a later step):
a client never contacts a logo's host. Paired adults see active live
channels and device names. Private playback is named to nobody.

**dopeiptvctl on this computer** (dopeiptv/ctl.py): the API writes a
credential of this run into its folder (``LOCAL_FILE``, 0600 in the 0700
folder beside the settings): a token of its own (``dpl1_``), its hash kept
in memory alone, opening ``admin`` - only from loopback. Whoever can read
the settings file is the server's admin already.

Nothing here opens a connection to a provider: the lineup is the one the
tuner serves, read from the lists it holds; the status counts what the
restream holds. Every answer: ``Cache-Control: no-store``, ``nosniff``,
``no-referrer``, ``X-Frame-Options: DENY``, ``X-dopeIPTV-Server``. Nothing
of a request is logged but a device paired or revoked (by its name) and
refusals once per address and reason.
"""
from __future__ import annotations

import base64
import binascii
import gzip
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import sys
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

from ..core import connections, hdhr, home_gate, num, remote_find, safe_json, server_identity, source_load
from ..core import tls_hello
from ..core import server_devices as sd
from ..core import server_pair as sp
from ..core.exclusive_bind import ACCEPT_QUEUE, ConnectionLimitMixin, ExclusiveBindMixin, IdleTimeoutMixin
from ..core.log import log, register_secrets
from . import server_events, server_sessions

DEFAULT_PORT = 3676
K_API_PORT = "nerd_server_api_port"
PREFIX = "/api/v1/"
#: What a request may be: its path, query, headers together, body.
PATH_MAX = 1024
QUERY_MAX = 2048
QUERY_FIELDS = 16
#: A field's value is cut to VALUE_MAX characters - all but these, kept
#: whole (the query is QUERY_MAX at most all the same): a list of ids cut
#: short would name other channels than those asked for (the guide's
#: ``streams``, services/server_lineup.guide).
VALUE_MAX = 128
WHOLE_FIELDS = frozenset({"streams"})
HEADERS_MAX = 16 * 1024
MAX_BODY = 64 * 1024
#: A body refused unread is read and left up to this, so the answer is not
#: lost to a reset; a larger one ends the connection.
DRAIN_MAX = 1024 * 1024
#: Seconds a handshake may take; a request's wait between two on a kept-alive
#: connection; an answer and a body.
HANDSHAKE_S = 10.0
#: The server's own connections (the hosting window's, a ``--server``
#: recording's: home._others - a call to the window's thread) asked at most
#: this often for the counts the API answers and tells: counts this old count
#: as fresh. One that failed is asked again no sooner than OWN_RETRY_S, the
#: one before standing meanwhile.
OWN_FRESH_S = 2.0
OWN_RETRY_S = 5.0
IDLE_S = 30.0
ANSWER_S = 60.0
#: A device's own budget (8.2, step 7).
DEVICE_RATE = 40.0
DEVICE_BURST = 400.0
#: One address at home, and every one together: an app opening reads the
#: whole lineup, the guide's now and next, the films and the series page by
#: page - hundreds of requests as fast as they are answered.
HOME_RATE = 40.0
HOME_BURST = 400.0
HOME_TOTAL_RATE = 160.0
HOME_TOTAL_BURST = 1600.0
#: What is watched - the sessions, their streams, a play of the library -
#: draws on a budget of its own: no list or guide being read ever costs a
#: device its change of channel.
WATCH = ("sessions", "library/play")
WATCH_RATE = 20.0
WATCH_BURST = 120.0
#: A device away (docs/design/remote-access.md, section 3): every address on
#: the internet together has a budget below the home's, each a lower one,
#: and fewer wrong tokens before a longer lock-out.
OUTSIDE_RATE = 10.0
OUTSIDE_BURST = 60.0
OUTSIDE_TOTAL_RATE = 30.0
OUTSIDE_TOTAL_BURST = 180.0
OUTSIDE_FAILS = 5
OUTSIDE_LOCKOUT = 1800.0
#: How long a connection from outside may take to send its ClientHello whole.
HELLO_S = 5.0
#: Connections from the internet at once, in all and from one address - a
#: share of the listener's own cap (core/exclusive_bind.py), so strangers
#: holding connections open never take the home's room.
OUTSIDE_CONNECTIONS = 64
OUTSIDE_PER_ADDRESS = 16
#: Logos draw on a budget of their own, not on the requests' nor a device's:
#: an app opening a list of a few hundred channels asks for each one's logo
#: at once (kept a day with its ETag, so the next start asks with
#: If-None-Match). Per address, and for every address together - the
#: internet's smaller. A wrong token still counts towards the lock-out.
LOGO_RATE = 50.0
LOGO_BURST = 400.0
LOGO_TOTAL_RATE = 200.0
LOGO_TOTAL_BURST = 1600.0
OUTSIDE_LOGO_TOTAL_RATE = 100.0
OUTSIDE_LOGO_TOTAL_BURST = 800.0
#: A list's page.
PAGE_DEFAULT = 100
PAGE_MAX = 500
#: How often the certificate is looked at, to be made again before its end.
RENEW_LOOK_S = 3600.0
#: dopeiptvctl's credential of this run, beside the key.
LOCAL_FILE = "local.json"
LOCAL_PREFIX = "dpl1_"
LOCAL_ID = "local"
#: What the server can do, for ``info`` with a token (grows with the steps).
#: ``downloads``: a file's ETag and If-Range, its subtitles without a play and
#: a device's ``download``, all three.
#: ``channel_supersede``: a device's newest change of channel wins, so it need
#: not wait for the one before it (server_sessions' ``_supersede``).
CAPABILITIES = ("watch", "sessions", "logos", "guide", "guide_now", "gzip",
                "channel_supersede", "downloads")
SAFE_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
                "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'"}


def _library() -> Any:
    from . import server_library
    return server_library


def watches(route: str) -> bool:
    """Whether *route* (after PREFIX) is of what is being watched: a session,
    its stream, a play of the library."""
    return any(route == w or route.startswith(w + "/") for w in WATCH)


class ApiError(Exception):
    """An answer other than 2xx: its status, ``code`` and English message."""

    def __init__(self, status: int, code: str, message: str, headers: dict[str, str] | None = None,
                 **more: Any) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message
        self.headers = headers or {}
        self.more = more

    def body(self) -> dict[str, Any]:
        return {"error": {"code": self.code, "message": self.message, **self.more}}


def kids_lineup(chans: list[Any]) -> list[Any]:
    """The lineup as a kids device gets it: no channel for adults - whatever
    ``nerd_server_adult`` lets the tuner hand out - nor one of no category
    or of a category its source does not list (``listed``): what a provider
    leaves unlabelled is not taken to be for children, as no such row is a
    kids profile's (ui/mw_profiles.KidsFilter). A source whose categories
    cannot be read gives a kids device nothing."""
    return [c for c in chans if not c.adult and getattr(c, "listed", False)
            and c.category not in ("", source_load.NO_CATEGORY)]


def kids_profiles(store: sd.DeviceStore) -> list[Any]:
    """The household's kids profiles (core/profiles.py), as the settings of
    *store* have them now: what a kids device - or Xtream login - belongs
    to."""
    from ..core.profiles import ProfileStore
    with store.lock:
        try:
            store.settings.sync()
        except Exception:  # noqa: BLE001 - a store of a test's has none
            pass
        profiles = ProfileStore(store.settings)
    return [p for p in profiles.profiles() if p.kids]


def device_lineup(home: Any, store: sd.DeviceStore, dev: sd.Device,
                  chans: list[Any] | None = None) -> list[Any]:
    """What *dev* is served of *home*: the tuner's lineup (*chans*, read
    once by a caller that numbers the same list, else read here); for a
    kids device (or Xtream login) the kids rules and its kids profile's
    "Only what a grown-up allows" on top - nothing at all once that profile
    is gone (or no longer a kid's). The API's and the Xtream output's one
    rule (services/server_xtream.py)."""
    chans = home.lineup() if chans is None else chans
    if not dev.kids:
        return list(chans)
    profile = next((p for p in kids_profiles(store) if p.id == dev.profile), None) \
        if dev.profile else None
    if profile is None:
        return []
    return [c for c in kids_lineup(chans)
            if (allowed := profile.allowed_for(c.source, "live")) is None
            or c.category in allowed]


def device_channel(home: Any, store: sd.DeviceStore, dev: sd.Device, source: str, stream: str) -> Any:
    """A single broadcast, with exactly the same device filters as the lineup."""
    ch = home.broadcast_channel(source, stream)
    if ch is None or not device_lineup(home, store, dev, [ch]):
        return None
    return ch


def server_name(home: Any = None) -> str:
    """What the server is called to its devices, a device without a token
    among them: the name server mode's HDHomeRun discover.json gives every
    device already - the one its admin gave it on the server's page
    (services/home_server.K_NAME, made plain by hdhr.own_name), else
    core/hdhr.FRIENDLY_NAME. Never the computer's own name, which often
    holds a person's (the maintainer's answer to step 1's report)."""
    return hdhr.own_name(getattr(getattr(home, "config", None), "name", None))


def forwarded(headers: Any) -> bool:
    """Whether a request says it was forwarded by a proxy (the gate's)."""
    return home_gate.forwarded(headers)


def bearer(headers: Any) -> str:
    """The token of ``Authorization: Bearer`` - the only place the API takes
    one; "" for none (a query's or a cookie's is never read)."""
    auth = str(headers.get("Authorization") or "")
    return auth[7:].strip() if auth[:7].lower() == "bearer " else ""


# -- what a request asks ---------------------------------------------------------------------

def read_query(query: str) -> dict[str, str]:
    """A query as the API reads it, percent-decoded: at most QUERY_FIELDS
    fields, each name once (the first), each value cut to VALUE_MAX
    characters but those of WHOLE_FIELDS. ApiError 400 for one that does not
    read, 414 for one longer than QUERY_MAX."""
    if len(query) > QUERY_MAX:
        raise ApiError(414, "bad_request", "the address is too long")
    try:
        parsed = parse_qs(query, keep_blank_values=True, max_num_fields=QUERY_FIELDS,
                          errors="strict")
    except (ValueError, UnicodeDecodeError) as e:
        raise ApiError(400, "bad_request", "the query does not read") from e
    out: dict[str, str] = {}
    for k, v in parsed.items():
        if v:
            out[k[:32]] = v[0] if k in WHOLE_FIELDS else v[0][:VALUE_MAX]
    return out


def page_limit(q: dict[str, str]) -> int:
    """``?limit=``: 1 to PAGE_MAX, PAGE_DEFAULT when not given."""
    raw = q.get("limit")
    if raw is None:
        return PAGE_DEFAULT
    n = num.digits(raw, 4)
    if n is None or not 1 <= n <= PAGE_MAX:
        raise ApiError(422, "invalid", f"limit is a number from 1 to {PAGE_MAX}", field="limit")
    return n


def version_of(parts: list[str]) -> str:
    """A list's version: what a cursor holds, so a list that changed says so."""
    return hashlib.sha256("\n".join(parts).encode("utf-8", "replace")).hexdigest()[:16]


def make_cursor(version: str, offset: int) -> str:
    raw = json.dumps({"v": version, "o": offset}, separators=(",", ":")).encode("ascii")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def read_cursor(text: str | None, version: str) -> int:
    """The offset a ``?cursor=`` holds for the list at *version*: 0 for
    none; ApiError 400 for one that does not read, 410 for one of a list
    that changed since."""
    if text is None or text == "":
        return 0
    if len(text) > 96:
        raise ApiError(400, "bad_request", "the cursor does not read")
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
        data = safe_json.loads(raw.decode("ascii"))
    except (binascii.Error, ValueError, UnicodeDecodeError) as e:
        raise ApiError(400, "bad_request", "the cursor does not read") from e
    if not isinstance(data, dict) or not isinstance(data.get("v"), str):
        raise ApiError(400, "bad_request", "the cursor does not read")
    offset = data.get("o")
    if type(offset) is not int or not 0 <= offset <= 10 ** 6:
        raise ApiError(400, "bad_request", "the cursor does not read")
    if not hmac.compare_digest(data["v"].encode("utf-8", "replace"), version.encode("ascii")):
        raise ApiError(410, "cursor_expired", "the list changed - start again")
    return offset


def paged(items: list[Any], keys: list[str], q: dict[str, str]) -> dict[str, Any]:
    """A page of *items* (each with its key in *keys*, for the version) as
    ``{"items", "next", "total"}``."""
    limit = page_limit(q)
    version = version_of(keys)
    start = read_cursor(q.get("cursor"), version)
    part = items[start:start + limit]
    end = start + len(part)
    return {"items": part, "next": make_cursor(version, end) if end < len(items) else None,
            "total": len(items)}


def read_body(data: bytes) -> dict[str, Any]:
    """A request's body as the API takes it: a JSON object, nested no deeper
    than core/safe_json allows. ApiError 400 otherwise."""
    try:
        body = safe_json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise ApiError(400, "bad_request", "the body is no JSON") from e
    if not isinstance(body, dict):
        raise ApiError(400, "bad_request", "the body is a JSON object")
    return body


# -- the server ------------------------------------------------------------------------------

@dataclass
class _Local:
    """dopeiptvctl's credential of this run: its hash alone kept."""
    digest: bytes = b""
    token: str = field(default="", repr=False)


class ApiServer:
    """The API of *home* (a services.home_server.HomeServer): its devices in
    *store*, its identity in *folder* for server id *sid*."""

    def __init__(self, home: Any, store: sd.DeviceStore, sid: str, folder: str,
                 port: int = DEFAULT_PORT, bind: str = "0.0.0.0",
                 clock: Callable[[], float] = time.time,
                 load: Callable[..., server_identity.Identity] = server_identity.load,
                 rounds: int = sp.ROUNDS) -> None:
        self.home, self.store, self.sid, self.folder = home, store, sid, folder
        self.port, self.bind = port, bind
        self.clock = clock
        self._load = load
        self.pairing = sp.Pairing(bytes.fromhex(sid), clock=clock, rounds=rounds)
        self.limiter = home_gate.RateLimiter(rate=HOME_RATE, burst=HOME_BURST,
                                             total_rate=HOME_TOTAL_RATE,
                                             total_burst=HOME_TOTAL_BURST,
                                             spare=home_gate.this_computer)
        self.devices_rate = home_gate.RateLimiter(rate=DEVICE_RATE, burst=DEVICE_BURST)
        self.watch_limiter = home_gate.RateLimiter(
            rate=WATCH_RATE, burst=WATCH_BURST, total_rate=home_gate.SERVER_RATE,
            total_burst=home_gate.SERVER_BURST, spare=home_gate.this_computer)
        self.outside_watch_limiter = home_gate.RateLimiter(
            rate=OUTSIDE_RATE, burst=OUTSIDE_BURST, total_rate=OUTSIDE_TOTAL_RATE,
            total_burst=OUTSIDE_TOTAL_BURST)
        self.logo_limiter = home_gate.RateLimiter(rate=LOGO_RATE, burst=LOGO_BURST,
                                                  total_rate=LOGO_TOTAL_RATE,
                                                  total_burst=LOGO_TOTAL_BURST,
                                                  spare=home_gate.this_computer)
        self.outside_logo_limiter = home_gate.RateLimiter(
            rate=LOGO_RATE, burst=LOGO_BURST, total_rate=OUTSIDE_LOGO_TOTAL_RATE,
            total_burst=OUTSIDE_LOGO_TOTAL_BURST)
        self.outside_limiter = home_gate.RateLimiter(
            rate=OUTSIDE_RATE, burst=OUTSIDE_BURST, fails=OUTSIDE_FAILS, lockout=OUTSIDE_LOCKOUT,
            total_rate=OUTSIDE_TOTAL_RATE, total_burst=OUTSIDE_TOTAL_BURST,
            full_note="the server's API was asked from the internet more often than its budget "
                      "for it; answered 429")
        #: Whether devices away may reach it, and at which outside port
        #: (core/remote_find.py): the host's to set (``set_remote``), read on
        #: no connection's thread.
        self.remote = False
        #: ``dopeiptv --server --test-away``: every device at home but this
        #: computer taken for one away - stricter only, for a test.
        self.test_away = False
        self.outside_port = port
        self._master = b""
        self._names: tuple[str, tuple[str, ...]] = ("", ())
        self._names_lock = threading.Lock()
        self._v6: _Listener | None = None
        self._v6_thread: threading.Thread | None = None
        #: The router asked to let it in while devices away are let in
        #: (providers/port_map.RouterPort), None while it is not; the one
        #: being taken away (``_router_apply``).
        self.router: Any = None
        self._router_leaving: Any = None
        #: The device slots at the meeting point kept (services/meet_keeper.py)
        #: while devices away are let in, None while not; one taking every
        #: slot away (``_meet_apply``).
        self.meet: Any = None
        self._meet_leaving: Any = None
        #: WireGuard (services/wg_keeper.py) while its switch is on, None
        #: while not.
        self.wg: Any = None
        #: This network's outside IPv4 as dopeiptv.org's whoami last saw it
        #: (``note_outside_v4``) - an address on the internet, or None.
        self.outside_v4: str | None = None
        #: Names of the server's own for the reachability check, each taken
        #: in a ClientHello from outside until its time (``check_name``).
        self._check_names: dict[str, float] = {}
        self.identity: server_identity.Identity | None = None
        self._ctx: ssl.SSLContext | None = None
        self._ctx_lock = threading.Lock()
        self._looked = 0.0
        self._httpd: _Listener | None = None
        self._thread: threading.Thread | None = None
        self._local = _Local()
        self._said: set[tuple[str, str]] = set()
        self._said_lock = threading.Lock()
        self.started = 0.0
        #: The event stream's (step 6): what happens, told to the devices
        #: that follow it (services/server_events.py).
        self.events = server_events.EventHub(look=self._look_jobs)
        #: The server's own connections per source as last asked (``_own``).
        self._own_held: tuple[float, dict[str, int]] | None = None
        self._own_lock = threading.Lock()
        self._own_asking = False
        #: The ask of the host on its way (``_own``): set once it is done.
        self._own_flight: threading.Event | None = None
        #: A ``tuners.changed`` to be told once the counts are fresh.
        self._own_due = False
        #: When a count of them last failed (``_own``: not asked again yet).
        self._own_failed = float("-inf")
        #: Its answer to a search on the home network (core/server_find.py);
        #: None while there is none.
        self.finder: Any = None
        #: Its name on the home network by mDNS (services/server_mdns.py);
        #: None while there is none.
        self.announcer: Any = None
        #: The devices' sessions (step 4: services/server_sessions.py), made
        #: as the first is asked for.
        self.sessions: Any = None
        #: The folders the person shares (services/server_library.py): a
        #: Shelf while the API runs; ``library_extra`` the run's own
        #: (``--library``).
        self.library: Any = None
        self.library_extra: list[Any] = []
        #: Its files played on the devices (services/server_transcode.py).
        self.library_plays: Any = None

    @property
    def name(self) -> str:
        """What the server is called (``server_name``): its admin's name for
        it from the settings in force, so the info, a pairing's answer, the
        status and the search's answer follow a rename at once."""
        return server_name(self.home)

    # -- on and off ------------------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._httpd is not None

    def start(self) -> None:
        """Its identity had (made the first time), then listening; IdentityError
        or OSError when it cannot (the caller says so)."""
        ident = self._load(self.sid, self.folder)
        ctx = ident.context()
        httpd = _Listener((self.bind, self.port), _Handler, self)
        self.identity, self._ctx, self._looked = ident, ctx, time.monotonic()
        self.port = httpd.server_address[1]
        self._httpd = httpd
        self.started = time.monotonic()
        self._thread = threading.Thread(target=httpd.serve_forever, name="server-api", daemon=True)
        self._thread.start()
        self.home.restream.on_event = self._from_restream
        self._write_local()
        log.info("server: its API on port %d (https, key %s)", self.port, ident.pin_text)
        self.wg_apply()
        self.library_start()

    def stop(self) -> None:
        httpd, self._httpd = self._httpd, None
        finder, self.finder = self.finder, None
        if finder is not None:
            finder.stop()
        announcer, self.announcer = self.announcer, None
        if announcer is not None:
            announcer.stop()            # its goodbye: every record with a TTL of 0
        self.pairing.end()
        watch = getattr(self, "host_watch", None)
        if watch is not None:
            watch.stop()
        self.events.close()
        # An in-flight first request must see a stopped registry too.
        server_sessions.sessions_of(self).close()
        restream = getattr(self.home, "restream", None)
        if restream is not None and restream.on_event == self._from_restream:
            restream.on_event = None
        self._stop_v6()
        keeper, self.router = self.router, None
        if keeper is not None:
            keeper.stop(wait=3.0)       # what the router opened taken away
        slots, self.meet = self.meet, None
        if slots is not None:
            slots.stop()                # the slots stay: the server comes back
        tunnel, self.wg = self.wg, None
        if tunnel is not None:
            tunnel.stop(wait=3.0)       # its UDP port let go
        shelf, self.library = self.library, None
        if shelf is not None:
            shelf.stop(wait=2.0)
        plays, self.library_plays = self.library_plays, None
        if plays is not None:
            plays.stop()
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()
            self._drop_local()
            log.info("server: its API stopped")

    # -- devices away (docs/design/remote-access.md) ------------------------------------------
    def set_remote(self, on: bool, master: bytes, outside_port: int | None = None,
                   router: bool | None = None) -> None:
        """Devices away let in (*on*) or not, with the server's find master
        and the router's outside port; the API on IPv6 too while it is on
        (a listener of its own, IPv6 alone - the IPv4 one is as before).
        *router*: whether the router is asked to let it in (None: as the
        API's own settings say - ``_router_apply``)."""
        self._master = bytes(master)
        self.outside_port = int(outside_port or self.port)
        with self._names_lock:
            self._names = ("", ())
        was, self.remote = self.remote, bool(on)
        if self.remote and self.running:
            self._start_v6()
        elif not self.remote:
            self._stop_v6()
        if was != self.remote:
            log.info("server: devices away %s", "let in" if self.remote else "not let in")
        self._router_apply(router)
        self._meet_apply()
        self.wg_apply()

    # -- the meeting point (services/meet_keeper.py) ------------------------------------------
    def _meet_apply(self) -> None:
        """The device slots at the meeting point kept while devices away are
        let in - not for ``--test-away``'s run, nor for an API on loopback
        alone -, every slot taken away otherwise (one kept from a run before
        too)."""
        from . import meet_keeper
        want = self.remote and self.running and not self.test_away \
            and not home_gate.this_computer(self.bind)
        keeper = self.meet
        if want:
            if keeper is None or not keeper.alive():
                self.meet = meet_keeper.MeetKeeper(self)
                self.meet.start()
            return
        if keeper is not None:
            self.meet = None
            keeper.stop(clear=True)     # every slot taken away, on its own thread
            self._meet_leaving = keeper
            return
        if not self.running:
            return
        try:
            with self.store.lock:
                kept = meet_keeper.kept_slots(self.store.settings)
        except Exception:  # noqa: BLE001
            kept = {}
        leaving = self._meet_leaving
        if kept and (leaving is None or not leaving.alive()):
            cleaner = meet_keeper.MeetKeeper(self, clear=True)
            self._meet_leaving = cleaner
            cleaner.start()

    # -- the library (services/server_library.py) ---------------------------------------------
    def library_start(self) -> None:
        """The library's Shelf, its thread looking at the folders shared
        every server_library.LOOK_S: nothing walked or listed while none is."""
        from . import server_library
        if self.library is not None:
            return
        try:
            ids = server_library.ids_of(self)
        except Exception as e:  # noqa: BLE001 - no library, the rest goes on
            log.warning("server: the library is off (%s)", type(e).__name__)
            return
        shelf = server_library.Shelf(self, ids, self.library_extra)
        self.library = shelf
        shelf.start()

    # -- WireGuard (services/wg_keeper.py) ------------------------------------------------------
    def wg_apply(self) -> None:
        """WireGuard running while its switch is on and ``dopeiptv-wg`` is
        here - for an API that listens beyond loopback, never
        ``--test-away``'s -, stopped otherwise. It needs nothing of Reach
        from away (8 December 2026): a phone with WireGuard reaches 3675
        inside the tunnel, so the API need not answer the internet nor the
        meeting point hold anything for it; with Reach from away on as well,
        /info names the tunnel's address with the rest."""
        from ..core import wireguard
        from . import wg_keeper
        try:
            with self.store.lock:
                try:
                    self.store.settings.sync()
                except Exception:  # noqa: BLE001 - a test's store has none
                    pass
                on = wireguard.is_on(self.store.settings)
        except Exception:  # noqa: BLE001 - settings that fail start nothing
            on = False
        want = on and self.running and not self.test_away \
            and not home_gate.this_computer(self.bind) and wireguard.program() is not None
        keeper = self.wg
        if want and (keeper is None or not keeper.alive()):
            self.wg = wg_keeper.WgKeeper(self)
            self.wg.start()
        elif not want and keeper is not None:
            self.wg = None
            keeper.stop(wait=0)

    def wg_state(self) -> dict[str, Any]:
        """WireGuard as Settings shows it: whether it runs, its UDP port, the
        endpoint a new device would be told and how it was chosen, and the
        devices - name, address, when added, its last handshake - never a
        key's private half."""
        from ..core import wireguard
        keeper = self.wg
        with self.store.lock:
            settings = self.store.settings
            try:
                settings.sync()             # what the window's Settings wrote
            except Exception:  # noqa: BLE001 - a test's store has none
                pass
            net = wireguard.network_of(settings)
            peers = wireguard.peers_of(settings, net)
            name = wireguard.host_of(settings)
            kept_port = wireguard.port_of(settings) or 0
        host, how = self._wg_endpoint(name)
        stats = keeper.stats if keeper is not None else {}
        now = time.time()
        devices = []
        for p in peers:
            shake = (stats.get(p.public) or {}).get("handshake", 0)
            devices.append({"name": p.name, "address": p.address, "added": p.added,
                            "public": p.public, "handshake": shake,
                            "connected": wireguard.connected(shake, now)})
        return {"available": wireguard.program() is not None,
                "running": bool(keeper is not None and keeper.running()),
                "port": keeper.port if keeper is not None and keeper.port else kept_port,
                "why": keeper.why if keeper is not None else "",
                "endpoint": host, "endpoint_kind": how,
                "server_ip": keeper.server_ip if keeper is not None else "",
                "home_port": keeper.home_port if keeper is not None else 0,
                "router": keeper.router_state() if keeper is not None else None,
                "devices": devices}

    def _wg_endpoint(self, name: str) -> tuple[str, str]:
        from ..core import wireguard
        st = self.router_state()
        v4 = st.get("v4") if st else None
        outside = v4["outside"] if v4 and st and st.get("kind") == "public" else self.outside_v4
        keeper = self.wg
        opened = keeper.router_state() if keeper is not None else None
        return wireguard.pick_endpoint(name, remote_find.global_ipv6(), outside, opened)

    def wg_add(self, name: str) -> tuple[str, str]:
        """A device let into WireGuard: (the configuration its QR holds -
        shown once, never kept -, how its endpoint was chosen). WgError when
        WireGuard is not running or no endpoint is known."""
        from ..core import wireguard
        keeper = self.wg
        if keeper is None:
            raise wireguard.WgError("WireGuard is not running")
        with self.store.lock:
            own = wireguard.host_of(self.store.settings)
        host, how = self._wg_endpoint(own)
        if not host:
            raise wireguard.WgError("no address for the server on the internet")
        _peer, text = keeper.add_device(name, host)
        return text, how

    def away_phone(self, name: str, by: str = "the guide for a phone away") -> dict[str, Any]:
        """A phone let in for "Watch on your phone away from home"
        (ui/away_guide.py, and the server's page - *by* says which): a
        WireGuard device and an Xtream login of the same name - the
        configuration its QR holds and the password handed out once, never
        kept -, with the address its IPTV app types, the server inside the
        tunnel. WgError while WireGuard does not run or no address is known,
        ValueError or server_devices.Full for the login: the WireGuard device
        then taken out again, nothing half made."""
        from ..core import wireguard
        if not isinstance(name, str) or not name.strip():
            raise ValueError("a name is text")
        keeper = self.wg
        if keeper is None or not keeper.server_ip or not keeper.home_port:
            raise wireguard.WgError("WireGuard is not running")
        with self.store.lock:
            own = wireguard.host_of(self.store.settings)
        host, how = self._wg_endpoint(own)
        if not host:
            raise wireguard.WgError("no address for the server on the internet")
        peer, text = keeper.add_device(name, host)
        try:
            made = self.new_credential("xtream", peer.name, by=by)
        except Exception:
            keeper.remove_device(peer.public)
            raise
        return {"config": text, "public": peer.public, "how": how,
                "server": f"http://{keeper.server_ip}:{keeper.home_port}",
                "username": made["username"], "password": made["password"],
                "device": made["device"]["id"]}

    def away_state(self) -> dict[str, Any]:
        """For the server's page: whether a phone away can be let in now -
        WireGuard running with its address inside the tunnel - and which
        devices have come in lately (their public keys, from the last
        handshake: nothing secret)."""
        from ..core import wireguard
        keeper = self.wg
        running = bool(keeper is not None and keeper.running() and keeper.server_ip
                       and keeper.home_port)
        connected: list[str] = []
        if running and keeper is not None:
            now = time.time()
            for public, st in dict(keeper.stats or {}).items():
                if isinstance(st, dict) and wireguard.connected(st.get("handshake", 0), now):
                    connected.append(str(public))
        return {"running": running, "connected": connected}

    def wg_remove(self, public: str) -> bool:
        keeper = self.wg
        if keeper is not None:
            return bool(keeper.remove_device(public))
        from ..core import wireguard
        with self.store.lock:
            settings = self.store.settings
            peers = wireguard.peers_of(settings)
            kept = [p for p in peers if p.public != public]
            if len(kept) == len(peers):
                return False
            settings.setValue(wireguard.K_PEERS, wireguard.stored_peers(kept))
        return True

    def meet_master(self) -> bytes:
        """The find master the slots' write credentials come from."""
        return self._master

    def finding_devices(self) -> list[tuple[sd.Device, bytes]]:
        """Every paired device that finds the server, with its find secret."""
        return [(d, self.find_of(d)) for d in self.store.devices() if self._finds(d)]

    def note_outside_v4(self, seen: str | None) -> None:
        """What dopeiptv.org's whoami said this network comes from: kept as
        its outside IPv4 when it is an IPv4 address on the internet, else
        none (asked from inside the network that hosts the site, or over
        IPv6). Never logged."""
        got = None
        if seen and remote_find.outside_address(seen):
            try:
                if ipaddress.ip_address(seen).version == 4:
                    got = str(ipaddress.ip_address(seen))
            except ValueError:
                got = None
        if got != self.outside_v4:
            self.outside_v4 = got
            log.info("server: this network's outside IPv4 %s", "known" if got else "not known")

    def check_name(self, ttl: float = 60.0) -> str:
        """A name of the server's own for the reachability check (core/meet.
        check_name): a ClientHello from outside with it finishes its
        handshake until *ttl* seconds from now - and nothing more."""
        from ..core import meet
        name = meet.check_name()
        now = time.monotonic()
        with self._names_lock:
            self._check_names = {n: t for n, t in self._check_names.items() if t > now}
            if len(self._check_names) < 8:
                self._check_names[name] = now + ttl
        return name

    def drop_check_name(self, name: str) -> None:
        with self._names_lock:
            self._check_names.pop(name, None)

    def check_names(self) -> tuple[str, ...]:
        """The check's names still in their time."""
        now = time.monotonic()
        with self._names_lock:
            return tuple(n for n, t in self._check_names.items() if t > now)

    def reach_check(self) -> tuple[str, bool, int]:
        """dopeiptv.org asked to connect back to this network at the port
        devices away ask at - the router's forward, else the person's, else
        the API's - with a name of the check's own: (the address it
        connected to, whether it got through, the port). Blocking; the
        caller's worker. SyncError as core/meet.check's."""
        from ..core import meet
        st = self.router_state()
        v4 = st.get("v4") if st else None
        port = int(v4["port"]) if v4 else int(self.outside_port or self.port)
        name = self.check_name()
        try:
            address, reached = meet.check(port, name)
        finally:
            self.drop_check_name(name)
        log.info("server: dopeiptv.org's check %s this network", "reached" if reached
                 else "did not reach")
        return address, reached, port

    # -- the router (providers/port_map.py) ---------------------------------------------------
    def _router_apply(self, want: bool | None = None) -> None:
        """The router asked to forward the outside port to the API, and to
        let it in over IPv6, while devices away are let in and the person
        said yes - taken away otherwise. *want* None: as the API's own
        settings say (the switch and the yes, not ``--test-away``)."""
        if want is None:
            try:
                with self.store.lock:
                    try:
                        self.store.settings.sync()
                    except Exception:  # noqa: BLE001 - a test's store has none
                        pass
                    want = remote_find.router_on(self.store.settings) and \
                        remote_find.remote_on(self.store.settings)
            except Exception:  # noqa: BLE001 - settings that fail ask no router
                want = False
        want = bool(want) and self.remote and self.running and \
            not home_gate.this_computer(self.bind)
        keeper = self.router
        external = int(self.outside_port or self.port)
        if keeper is not None and (not want or keeper.external != external
                                   or keeper.internal != self.port):
            self.router, self._router_leaving = None, keeper
            keeper.stop(wait=0)         # taken away on its own thread
            keeper = None
        if not want or keeper is not None:
            return
        from ..providers import port_map
        try:
            with self.store.lock:
                kept = remote_find.router_kept(self.store.settings)
        except Exception:  # noqa: BLE001
            kept = {}
        keeper = port_map.RouterPort(
            self.port, external, kept, self._router_changed,
            v6=lambda: remote_find.global_ipv6() if self._v6 is not None else [],
            move=port_map.MOVE_TRIES)
        self.router = keeper
        leaving = self._router_leaving
        if leaving is None or not leaving.alive():
            keeper.start()
            return

        def after() -> None:            # what the one before opened gone first
            leaving.stop(wait=15.0)
            if self.router is keeper:
                keeper.start()
        threading.Thread(target=after, name="router-port-wait", daemon=True).start()

    def _router_changed(self, kept: dict[str, Any], _port: int) -> None:
        """What the router opened, kept for the next run (to renew it, or
        take it away after a crash) - from the keeper's thread."""
        text = json.dumps(kept, separators=(",", ":")) if any(kept.values()) else ""
        with self.store.lock:
            self.store.settings.setValue(remote_find.K_ROUTER_KEPT, text)
            try:
                self.store.settings.sync()
            except Exception:  # noqa: BLE001 - a test's store has none
                pass

    def router_state(self) -> dict[str, Any] | None:
        """How the router stands (port_map.RouterPort.state), None while it
        is not asked."""
        keeper = self.router
        return keeper.state() if keeper is not None else None

    def _start_v6(self) -> None:
        if self._v6 is not None or self.bind not in ("0.0.0.0", "", "::") or not socket.has_ipv6:
            return
        try:
            v6 = _Listener6(("::", self.port), _Handler, self)
        except OSError as e:
            log.info("server: its API is not on IPv6 (%s)", e)
            return
        self._v6 = v6
        self._v6_thread = threading.Thread(target=v6.serve_forever, name="server-api-v6",
                                           daemon=True)
        self._v6_thread.start()

    def _stop_v6(self) -> None:
        v6, self._v6 = self._v6, None
        if v6 is not None:
            v6.shutdown()
            v6.server_close()

    def where(self, who: str, own: str) -> str | None:
        """Where a connection from *who* comes from: "home", "outside" - a
        public address while devices away are let in -, or None (closed)."""
        if home_gate.at_home(who, own):
            if self.test_away and self.remote and not home_gate.this_computer(who):
                return "outside"            # --test-away: away without leaving home
            return "home"
        if self.remote and remote_find.outside_address(who):
            return "outside"
        return None

    def hidden_names(self) -> tuple[str, ...]:
        """The names the paired devices ask for from outside, made again
        whenever the devices change."""
        raw = str(getattr(self.store, "_raw", "") or "")
        with self._names_lock:
            if self._names[0] == raw and raw:
                return self._names[1]
        names = tuple(remote_find.hidden_name(self.find_of(d)) for d in self.store.devices()
                      if self._finds(d))
        with self._names_lock:
            self._names = (raw, names)
        return names

    def _finds(self, dev: sd.Device) -> bool:
        return bool(self._master) and not dev.local and dev.kind not in ("xtream", "metrics") \
            and dev.may("watch")

    def find_of(self, dev: sd.Device) -> bytes:
        """*dev*'s find secret (core/remote_find.py)."""
        return remote_find.find_secret(self._master, dev.id, dev.token_sha256)

    def remote_view(self, dev: sd.Device) -> dict[str, Any] | None:
        """What a device is told of reaching the server from away (``/info``):
        whether it is on, its find secret, and the addresses it may ask at -
        the home's, and while it is on the stable global IPv6 ones; None
        for a device that finds nothing (dopeiptvctl's, a login, a metrics
        token)."""
        if not self._finds(dev):
            return None
        addresses = [{"kind": "home", "host": h, "port": p} for h, p in self.pair_addresses()]
        keeper = self.wg
        if keeper is not None and keeper.running() and keeper.server_ip:
            # Inside WireGuard (docs/design/remote-access.md, section 8).
            addresses.append({"kind": "tunnel", "host": keeper.server_ip, "port": self.port})
        if self.remote:
            addresses += [{"kind": "ipv6", "host": h, "port": self.port}
                          for h in remote_find.global_ipv6()]
            st = self.router_state()
            v4 = st.get("v4") if st else None
            if v4 and st and st.get("kind") == "public":
                addresses.append({"kind": "ipv4", "host": v4["outside"], "port": v4["port"]})
            seen = self.outside_v4
            # What the internet sees this network as (dopeiptv.org's whoami)
            # where the router names none or another - never behind carrier
            # NAT, which forwards nothing to it.
            if seen and not (st and st.get("kind") == "cgnat") \
                    and all(a["host"] != seen for a in addresses):
                addresses.append({"kind": "ipv4", "host": seen,
                                  "port": int(v4["port"]) if v4 else self.outside_port})
        return {"on": self.remote, "find": self.find_of(dev).hex(),
                "name": remote_find.hidden_name(self.find_of(dev)),
                "t": int(self.clock()), "addresses": addresses}

    def tls_context(self) -> ssl.SSLContext:
        """The TLS for a new connection - the certificate made again first
        when it is near its end (looked at once an hour)."""
        with self._ctx_lock:
            ctx, ident = self._ctx, self.identity
            if ctx is None or ident is None:
                raise ssl.SSLError("not started")
            if time.monotonic() - self._looked >= RENEW_LOOK_S:
                self._looked = time.monotonic()
                if ident.due():
                    try:
                        ident = self._load(self.sid, self.folder)
                        ctx = ident.context()
                        self.identity, self._ctx = ident, ctx
                    except (OSError, ssl.SSLError) as e:
                        log.warning("server: its API's certificate not made again (%s)", e)
            return ctx

    # -- dopeiptvctl's credential ----------------------------------------------------------
    def _write_local(self) -> None:
        token = LOCAL_PREFIX + secrets.token_urlsafe(32)
        register_secrets(token)
        self._local = _Local(hashlib.sha256(token.encode("ascii")).digest(), token)
        assert self.identity is not None
        doc = {"v": 1, "port": self.port, "server": self.sid, "pin": self.identity.pin_text,
               "token": token}
        try:
            server_identity.write_private(os.path.join(self.folder, LOCAL_FILE),
                                          json.dumps(doc).encode("utf-8"))
        except OSError as e:
            log.info("server: no credential for dopeiptvctl (%s)", e)

    def _drop_local(self) -> None:
        """The credential gone with this run - only while it is still this
        run's (another server may have started meanwhile)."""
        path = os.path.join(self.folder, LOCAL_FILE)
        try:
            data = server_identity.read_private(path, 4096)
            doc = safe_json.loads(data.decode("utf-8")) if data else None
            if isinstance(doc, dict) and isinstance(doc.get("token"), str) and \
                    hmac.compare_digest(doc["token"].encode("utf-8", "replace"),
                                        self._local.token.encode("ascii")):
                os.unlink(path)
        except (OSError, ValueError, UnicodeDecodeError):
            pass
        self._local = _Local()

    def local_device(self, token: str, who: str) -> sd.Device | None:
        """dopeiptvctl, when *token* is this run's and it asks by loopback."""
        if not token.startswith(LOCAL_PREFIX) or not self._local.digest:
            return None
        if not hmac.compare_digest(hashlib.sha256(token.encode("utf-8", "replace")).digest(),
                                   self._local.digest):
            return None
        if not home_gate.this_computer(who):
            return None
        return sd.Device(LOCAL_ID, "dopeiptvctl on this computer", "cli", ("admin",), False,
                         "", 0, local=True)

    # -- what is said once -----------------------------------------------------------------
    def say_once(self, who: str, why: str, text: str) -> None:
        with self._said_lock:
            if (who, why) in self._said or len(self._said) >= 256:
                return
            self._said.add((who, why))
        log.info("server API: %s refused - %s", who[:64], text)

    # -- pairing ---------------------------------------------------------------------------
    def kids_profiles(self) -> list[Any]:
        """The household's kids profiles (core/profiles.py), as its settings
        have them now: what a kids device belongs to."""
        return kids_profiles(self.store)

    def kids_profile(self, pid: str) -> Any:
        """The kids profile *pid*, or None - gone, or no longer for a kid."""
        return next((p for p in self.kids_profiles() if p.id == pid), None) if pid else None

    def page_requests(self) -> dict[str, Any]:
        """dopeiptvctl page's view: the browsers waiting to be allowed on the
        page (home_server.PageKeys: their code, address and time left) and
        the page's addresses - under loopback and, where the page is on the
        network, its address there."""
        from ..core.remote_api import lan_addresses
        home = self.home
        port = int(home.port)
        hosts = ["127.0.0.1"]
        if not home_gate.this_computer(str(getattr(home, "bind", "0.0.0.0"))):
            hosts += lan_addresses()
        return {"items": [{"code": a.code, "from": a.who, "seconds": a.left}
                          for a in home.page_keys.pending()],
                "page": [f"http://{h}:{port}/" for h in hosts]}

    def new_pairing(self, scopes: tuple[str, ...], kids: bool, by: str,
                    profile: str = "", away: bool = False) -> sp.Offer:
        """A new pairing code (the one before ends). Slow: PBKDF2. A kids
        device's names the kids *profile* it belongs to - ValueError for
        none or one that is not the household's kids profile. *away*: reach
        from away turned on once a device pairs with it (``away_on``) -
        never for an API on loopback alone."""
        if kids and self.kids_profile(profile) is None:
            raise ValueError("a kids device belongs to one of the household's kids profiles")
        away = bool(away) and self.away_offered()
        offer = self.pairing.new(("watch",) if kids else scopes, kids, profile, away=away)
        log.info("server: a pairing code made by %s (%s%s%s), %d min", by,
                 ", ".join(offer.scopes), ", kids" if kids else "",
                 ", also from away" if away else "", sp.TTL // 60)
        return offer

    def away_offered(self) -> bool:
        """Whether "Also from away" may be asked where a code is made: not
        for an API on loopback alone (a standby's)."""
        return not home_gate.this_computer(self.bind)

    def away_on(self) -> None:
        """Reach from away turned on by a pairing that asked for it: stored
        as the Settings switch is (core/remote_find.py), then in force."""
        settings, lock = self.store.settings, self.store.lock
        try:
            with lock:
                settings.setValue(remote_find.K_REMOTE, "true")
                try:
                    settings.sync()
                except Exception:  # noqa: BLE001 - a test's store has none
                    pass
                secret = remote_find.master(settings)
                out_port = remote_find.outside_port(settings, self.port)
        except Exception as e:  # noqa: BLE001 - the pairing stands either way
            log.warning("server: reach from away could not be stored (%s)", type(e).__name__)
            return
        self.set_remote(True, secret, out_port)
        log.info("server: reach from away turned on - the device paired with a code that "
                 "asked for it")

    def pair_addresses(self) -> list[tuple[str, int]]:
        """The home addresses this server's API answers on, for a QR (7.3):
        the address of the interface the default route leaves from first
        (core/remote_api.lan_addresses: nothing is sent), then its other
        IPv4 ones, then unique local IPv6 ones - never loopback, a public
        address, carrier NAT's, a link-local IPv6 one (no use without its
        interface), nor one of a container's or virtual machine's bridge or
        a tunnel (docker*, br-*, virbr*, veth*... core/home_net.is_virtual)
        -, at most server_pair.QR_ADDRESSES; only the one it listens on
        when it listens on one alone."""
        from ..core import home_net
        from ..core.remote_api import lan_addresses
        from .server_mdns import own_home
        if home_gate.this_computer(self.bind):
            return []
        own = [a.address.ip for a in own_home(home_net.own_addresses(), self.bind)]
        try:
            routed = {str(a) for a in lan_addresses()}
        except OSError:
            routed = set()
        four = [ip for ip in own if ip.version == 4]
        picked = sorted(four, key=lambda ip: str(ip) not in routed) \
            + [ip for ip in own if ip.version == 6 and not ip.is_link_local]
        return [(str(ip), int(self.port)) for ip in dict.fromkeys(picked)][:sp.QR_ADDRESSES]

    def pair_qr(self, offer: sp.Offer) -> str | None:
        """The QR's text for *offer* (7.3: the server id, its key's pin, the
        code, the addresses it answers on); None with no address at home to
        name - a device types the address and the code then."""
        ident = self.identity
        where = self.pair_addresses()
        if ident is None or not where:
            return None
        try:
            return sp.qr_text(self.sid, ident.pin, offer.code, where)
        except sp.PairError as e:
            log.debug("server: no pairing QR (%s)", e)
            return None

    def pair(self, body: dict[str, Any], who: str, headers: Any) -> tuple[int, dict[str, Any]]:
        """``POST /api/v1/pair``: the device's proof over this server's own
        key, its device made and its token handed out once, with the
        server's proof (7.2)."""
        try:
            n_d, device, proof = sp.read_request(body)
        except sp.PairError as e:
            raise ApiError(400, "bad_request", str(e)) from e
        ident = self.identity
        if ident is None:
            raise ApiError(503, "starting", "the server is starting")
        offer = self._offer_taken(ident.pin, n_d, device, proof, who, headers, self.limiter)
        try:
            dev, token = self.store.add(device.get("name"), device.get("kind"), offer.scopes,
                                        offer.kids, offer.profile)
        except sd.Full as e:
            raise ApiError(409, "devices_full", str(e)) from e
        except ValueError as e:
            raise ApiError(409, "conflict", str(e)) from e
        if offer.away and not self.remote:
            self.away_on()
        register_secrets(token)
        n_s = secrets.token_bytes(sp.NONCE_LEN)
        p_s = sp.server_proof(offer.k_server, ident.pin, self.pairing.sid, n_d, n_s, dev.id)
        log.info("server: a device paired - %s (%s, %s%s)", dev.name, dev.kind,
                 ", ".join(dev.scopes), ", kids" if dev.kids else "")
        self.events.publish("device.paired", {"device": _device_brief(dev)})
        return 201, {"device_id": dev.id, "token": token, "scopes": list(sd.told(dev.scopes)),
                     "kids": dev.kids, "nonce": sp.b64(n_s), "proof": sp.b64(p_s),
                     "server": {"id": self.sid, "name": self.name}}

    def _offer_taken(self, f: bytes, n_d: bytes, device: dict, proof: bytes, who: str,
                     headers: Any, limiter: Any) -> sp.Offer:
        """The live code's offer for a proof over *f* - the API's and the web
        player's alike: 410 for no live code, 401 (counted towards *who*'s
        lock-out, a quarter of a second's wait) for a wrong proof, 409 for a
        right one with no room for a device more - the code still good."""
        said, offer = self.pairing.take(f, n_d, device, proof, self.store.room)
        if said == sp.NO_ROOM:
            raise ApiError(409, "devices_full",
                           f"the server keeps {sd.MAX_DEVICES} devices - take one away first")
        if said == sp.NONE:
            raise ApiError(410, "pairing_expired", "no pairing code is live - make a new one")
        if said == sp.WRONG or offer is None:
            home_gate.wrong_token(limiter, who, headers, here=home_gate.this_computer(who),
                                  said="server API: an address on the network kept trying "
                                       "pairing proofs")
            time.sleep(0.25)
            raise ApiError(401, "pair_refused", "the proof did not check out")
        return offer

    def pair_web(self, body: dict[str, Any], who: str, headers: Any,
                 limiter: Any = None) -> tuple[int, dict[str, Any]]:
        """``POST /web/api/pair`` (services/web_player.py): a web browser's
        proof over F_WEB with the same live code a device would use, its
        device made - kind ``browser``, ``watch`` and, where the code let it
        see the recordings, that, whatever more the code offered -, a kids device of the code's kids profile - with the key both
        sides derive (core/server_pair.web_key): nothing secret in the
        answer, which carries the server's proof. Never turns reach from
        away on: a browser is let in at home and through WireGuard."""
        try:
            n_d, device, proof = sp.read_request(body)
        except sp.PairError as e:
            raise ApiError(400, "bad_request", str(e)) from e
        offer = self._offer_taken(sp.F_WEB, n_d, device, proof, who, headers,
                                  limiter if limiter is not None else self.limiter)
        n_s = secrets.token_bytes(sp.NONCE_LEN)
        key = sp.web_key(offer.k_server, self.pairing.sid, n_d, n_s).hex()
        register_secrets(key)
        try:
            dev = self.store.add_browser(device.get("name"), offer.kids, offer.profile, key,
                                         recordings=sd.allows(offer.scopes, sd.RECORDINGS))
        except sd.Full as e:
            raise ApiError(409, "devices_full", str(e)) from e
        except ValueError as e:
            raise ApiError(409, "conflict", str(e)) from e
        p_s = sp.server_proof(offer.k_server, sp.F_WEB, self.pairing.sid, n_d, n_s, dev.id)
        log.info("server: a web browser paired - %s%s", dev.name, " (kids)" if dev.kids else "")
        self.events.publish("device.paired", {"device": _device_brief(dev)})
        return 201, {"device_id": dev.id, "kids": dev.kids, "nonce": sp.b64(n_s),
                     "proof": sp.b64(p_s), "server": {"id": self.sid, "name": self.name}}

    def admit_web(self, granted: Any) -> tuple[sd.Device, str]:
        """A browser the person allowed to watch (services/web_asks.py), as
        its wait takes it: its device made - kind ``browser``, ``watch``
        alone, a kids device of the kids profile chosen - and its key, 32
        bytes from ``secrets`` as 64 hex digits, which the caller hands that
        browser once. Never turns reach from away on."""
        profile = str(getattr(granted, "profile", "") or "")
        kids = bool(getattr(granted, "kids", False))
        if kids and self.kids_profile(profile) is None:
            raise ApiError(410, "gone", "that kids profile is gone - ask again")
        key = secrets.token_hex(32)
        register_secrets(key)
        try:
            dev = self.store.add_browser(getattr(granted, "browser", "") or None, kids,
                                         profile if kids else "", key)
        except (sd.Full, ValueError) as e:
            raise ApiError(409, "conflict", str(e)) from e
        log.info("server: a web browser was let in to watch - %s%s", dev.name,
                 " (kids)" if dev.kids else "")
        self.events.publish("device.paired", {"device": _device_brief(dev)})
        return dev, key

    def web_requests(self) -> dict[str, Any]:
        """The browsers waiting to watch in the web player (an admin's view:
        ``GET /api/v1/web_requests``) - their code, address, time left and
        what they say they are -, the household's kids profiles one may be
        allowed for, and the web player's addresses. None while it is off."""
        from .web_player import web_addresses, web_of
        home = self.home
        on = bool(getattr(home.config, "web", False))
        asks = web_of(home).asks.pending() if on else []
        return {"items": [{"code": a.code, "from": a.who, "seconds": a.left,
                           "browser": a.browser} for a in asks],
                "profiles": [{"id": p.id, "name": p.name} for p in self.kids_profiles()],
                "web": web_addresses(home) if on else []}

    def decide_web(self, code: Any, allow: Any, profile: Any, by: str) -> bool:
        """An admin's answer for the browser showing *code*: allowed (for
        kids *profile*, one of the household's, when named) or denied.
        False when none waits with that code; ApiError for a profile that
        is no kids profile."""
        from .web_player import web_of
        if not isinstance(code, str) or not isinstance(allow, bool):
            raise ApiError(422, "invalid", "code (a browser's) and allow (true or false)",
                           field="code")
        pid = ""
        if allow and profile not in (None, ""):
            if not isinstance(profile, str) or self.kids_profile(profile) is None:
                raise ApiError(422, "invalid", "profile: one of the household's kids profiles",
                               field="profile")
            pid = profile
        if not getattr(self.home.config, "web", False):
            return False
        if not web_of(self.home).asks.decide(code, allow, pid):
            return False
        log.info("server: a browser %s to watch by %s%s", "allowed" if allow else "denied",
                 by, " (for a kids profile)" if pid else "")
        return True

    # -- what is served --------------------------------------------------------------------
    def lineup_for(self, dev: sd.Device) -> list[Any]:
        """What *dev* is served: the tuner's lineup; for a kids device the
        kids rules and its kids profile's "Only what a grown-up allows" on
        top - nothing at all once that profile is gone (or no longer a
        kid's)."""
        return device_lineup(self.home, self.store, dev)

    def info(self, dev: sd.Device | None) -> dict[str, Any]:
        out: dict[str, Any] = {"server": {"id": self.sid, "name": self.name}, "api": ["v1"],
                               "pairing": {"code": True, "request": False}}
        if dev is not None and dev.may("watch"):
            from .. import __version__
            out["server"].update(version=__version__, kind=self.home.mark)
            from . import server_rec
            from . import server_virtual
            caps = [*self.capabilities()]
            if dev.may("recordings") and not dev.kids:
                caps += server_rec.CAPABILITIES
            if server_virtual.permitted(self, dev):
                caps.append("virtual")
            if "library" in caps and not dev.kids:
                from . import server_music
                if server_music.enabled(self):
                    caps.extend(("music", "music_favorites", "music_downloads"))
            if dev.may("record"):
                caps += server_rec.RECORD_CAPABILITIES
            else:
                # The events carry what records now: a device that records
                # alone hears them.
                caps = [c for c in caps if c != "events"]
            if dev.may("admin"):
                caps += server_rec.ADMIN_CAPABILITIES
                caps += ["settings", "sync_join"]   # step 5: services/server_settings.py
            out["capabilities"] = caps
            out["device"] = _device_view(dev)
            away = self.remote_view(dev)
            if away is not None:
                out["remote"] = away
        return out

    def _in_use(self) -> tuple[dict[str, Any], dict[str, int]]:
        """The restream's status and each served source's connections in
        use: the server's channels and holds, and its own besides - the
        hosting window's player, recordings, casts, a ``--server``
        recording over a connection of its own (home._others) -, as a
        session asked for counts them; a channel the app reads too counted
        once, in the app's (``shared``). The status' ``in_use`` with them."""
        st = self.home.restream.status()
        per: dict[str, int] = {}
        for ch in st.get("channels") or []:
            if ch.get("shared"):
                continue
            pid = str(ch.get("source") or "")
            per[pid] = per.get(pid, 0) + 1
        mine = self._own()
        for pid, n in mine.items():
            per[pid] = per.get(pid, 0) + n
        st = dict(st, in_use=int(st.get("in_use") or 0) + sum(mine.values()))
        return st, per

    def _own(self) -> dict[str, int]:
        """Per served source, the server's own connections (home._others):
        asked of the host at most every OWN_FRESH_S - one call to the
        window's thread per source, one ask at a time: another asker waits
        for it and takes its answer -, else as last asked. A source whose
        count fails keeps the one before (none known: 0) and is asked again
        once OWN_RETRY_S have gone by - a failure is never kept as an
        answer, nor asked again by every request meanwhile."""
        while True:
            with self._own_lock:
                held = self._own_held
                now = time.monotonic()
                if held is not None and 0.0 <= now - held[0] <= OWN_FRESH_S:
                    return dict(held[1])
                if 0.0 <= now - self._own_failed <= OWN_RETRY_S:
                    return dict(held[1]) if held is not None else {}    # failed of late
                flight = self._own_flight
                if flight is None:
                    flight = self._own_flight = threading.Event()
                    break
            flight.wait(ANSWER_S)
            with self._own_lock:
                if self._own_flight is flight and not flight.is_set():
                    # Still on its way past every answer's wait: as last known.
                    return dict(held[1]) if held is not None else {}
                if self._own_held is not None and self._own_held is not held:
                    return dict(self._own_held[1])
        before = dict(held[1]) if held is not None else {}
        per: dict[str, int] = {}
        failed = False
        try:
            # app_use already counts the whole account. Report its own
            # uses once so clients adding up the sources do not count twice.
            for pid in dict.fromkeys(connections.accounts(self.home.served()).values()):
                try:
                    per[pid] = max(0, int(self.home._others(pid)))
                except Exception as e:  # noqa: BLE001 - kept as before, asked again
                    log.debug("server API: the server's own connections not counted: %s", e)
                    per[pid] = before.get(pid, 0)
                    failed = True
        except Exception as e:  # noqa: BLE001 - the sources not read: as before
            log.debug("server API: the served sources not read: %s", e)
            per, failed = before, True
        finally:
            with self._own_lock:
                # Fresh only when every source answered: a failure is asked
                # again by the next asker, its value meanwhile the one before.
                at = time.monotonic() if not failed else (held[0] if held is not None
                                                          else float("-inf"))
                self._own_held = (at, per)
                self._own_failed = time.monotonic() if failed else float("-inf")
                self._own_flight = None
            flight.set()
        return dict(per)

    def _from_restream(self, kind: str, what: dict[str, Any]) -> None:
        """The restream's events handed to the hub - ``tuners.changed``'s
        ``in_use`` with the server's own connections, as status counts it.
        Told under the restream's lock: the host is never asked here. With
        the connections asked within OWN_FRESH_S (counts up to 2 s old count
        as fresh) it goes at once; else it is told once they are asked anew,
        on a thread of its own, one at a time (``_own_again``: those that
        came meanwhile told once) - with the one before where that ask
        failed (``_own``)."""
        if kind == "tuners.changed" and "in_use" in what:
            with self._own_lock:
                held = self._own_held
                fresh = held is not None and 0.0 <= time.monotonic() - held[0] <= OWN_FRESH_S
                ask = False
                if not fresh:
                    self._own_due = True
                    ask = not self._own_asking
                    if ask:
                        self._own_asking = True
            if not fresh:
                if ask:
                    try:
                        threading.Thread(target=self._own_again, name="server-api-own",
                                         daemon=True).start()
                    except Exception as e:  # noqa: BLE001 - asked by the next one
                        with self._own_lock:
                            self._own_asking = False
                        log.debug("server API: the tuners not asked anew (%s)",
                                  type(e).__name__)
                return
            assert held is not None
            what = dict(what, in_use=int(what.get("in_use") or 0) + sum(held[1].values()))
        self.events.from_restream(kind, what)

    def _own_again(self) -> None:
        """The ``tuners.changed`` held back for want of fresh counts told
        once they are asked anew - with the restream's count as it is then;
        again should another have come meanwhile."""
        while True:
            with self._own_lock:
                self._own_due = False
            try:
                total = sum(self._own().values())
                st = self.home.restream.status()
                self.events.from_restream("tuners.changed", {
                    "in_use": int(st.get("in_use") or 0) + total,
                    "total": int(st.get("tuners") or 0)})
            except Exception as e:  # noqa: BLE001 - best effort
                log.debug("server API: the tuners not told (%s)", type(e).__name__)
            with self._own_lock:
                if not self._own_due:
                    self._own_asking = False
                    return

    @staticmethod
    def _idle(st: dict[str, Any]) -> dict[str, int]:
        """Per source, the server's channels nobody watches: each gives way
        at once to whatever asks (a device's count leaves them out)."""
        per: dict[str, int] = {}
        for ch in st.get("channels") or []:
            if ch.get("idle"):
                pid = str(ch.get("source") or "")
                per[pid] = per.get(pid, 0) + 1
        return per

    @staticmethod
    def _accounts(served: list[dict]) -> dict[str, dict[str, str]]:
        """Source id -> ``{"account": id}`` for one that shares its provider
        account with another served source - the first of them stands for it,
        and only what they use together says whether the account is full -,
        {} for one alone on its own."""
        accounts = connections.accounts(served)
        held = list(accounts.values())
        return {pid: {"account": a} if held.count(a) > 1 else {} for pid, a in accounts.items()}

    def sources(self) -> list[dict[str, Any]]:
        from . import server_vod
        _st, per = self._in_use()
        out = []
        served = self.home.served()
        account = self._accounts(served)
        for p in served:
            pid = str(p["id"])
            kind = str(p.get("kind") or "xtream")
            out.append({"id": pid, "name": sd.clean_name(p.get("name"), kind), "kind": kind,
                        "limit": self.home.limit(pid), "in_use": per.get(pid, 0),
                        **account.get(pid, {}),
                        "films": server_vod.offers(p, server_vod.FILM),
                        "series": server_vod.offers(p, server_vod.SERIES)})
        return out

    def categories(self, dev: sd.Device, source: str) -> list[dict[str, str]]:
        if self.home.source(source) is None:
            raise ApiError(404, "not_found", "no such source")
        seen: dict[str, str] = {}
        for c in self.lineup_for(dev):
            if c.source == source and c.category not in seen:
                seen[c.category] = c.group
        return [{"id": cid, "name": name} for cid, name in seen.items()]

    def channels(self, dev: sd.Device, q: dict[str, str]) -> dict[str, Any]:
        source, category = q.get("source"), q.get("category")
        if source is not None and self.home.source(source) is None:
            raise ApiError(404, "not_found", "no such source")
        chans = [c for c in self.lineup_for(dev)
                 if (source is None or c.source == source)
                 and (category is None or c.category == category)]
        from . import server_lineup
        logos = server_lineup.logos_of(self)
        items = [{"source": c.source, "stream": c.stream, "number": c.number, "name": c.name,
                  "category": c.category, "guide_id": c.epg_id or None,
                  "logo": logos.address(c), "archive": c.archive} for c in chans]
        keys = [f"{c.source}\t{c.stream}\t{c.number}\t{c.name}\t{c.category}" for c in chans]
        return paged(items, keys, q)

    def live_channels(self, dev: sd.Device, st: dict) -> list[dict[str, Any]]:
        """The live part of status, without disk, recording or account checks."""
        if dev.may("watch") and not dev.kids:
            chans: list[dict[str, Any]] = []
            for ch in st.get("channels") or []:
                if not dev.may("admin") and (ch.get("idle") or ch.get("state") in ("direct", "file")):
                    continue
                if ch.get("private"):
                    chans.append({"private": True})
                    continue
                devices = sorted({str(v.get("device")) for v in ch.get("viewers") or []
                                  if isinstance(v, dict) and v.get("device")})
                chans.append({"source": ch.get("source"), "stream": ch.get("stream"),
                              "name": ch.get("name"), "viewers": len(ch.get("viewers") or []),
                              "since": ch.get("since"), "private": False,
                              "shared": bool(ch.get("shared")),
                              **({"follow": ch["broadcast"]} if ch.get("broadcast") else {}),
                              **({"devices": devices} if devices else {})})
            return chans
        return []

    def status(self, dev: sd.Device) -> dict[str, Any]:
        st, per = self._in_use()
        idle = self._idle(st)
        served = self.home.served()
        account = self._accounts(served)
        sources = [{"source": str(p["id"]), "limit": self.home.limit(str(p["id"])),
                    "in_use": per.get(str(p["id"]), 0), "idle": idle.get(str(p["id"]), 0),
                    **account.get(str(p["id"]), {})}
                   for p in served]
        out: dict[str, Any] = {
            "server": {"id": self.sid, "name": self.name,
                       "uptime": int(time.monotonic() - self.started) if self.started else 0},
            "tuners": {"total": int(st.get("tuners") or 0), "in_use": int(st.get("in_use") or 0),
                       "sources": sources}}
        if dev.may("watch") and not dev.kids:
            out["channels"] = self.live_channels(dev, st)
        if not dev.may("record"):
            # A watch-only device hears no word of recording: neither what
            # records nor the recordings' disk.
            return out
        if not dev.kids:
            rec = getattr(self.home.host, "recordings", None)
            if callable(rec):
                try:
                    got = rec()
                except Exception as e:  # noqa: BLE001 - never in the way of the rest
                    log.debug("server API: the recordings not said: %s", e)
                    got = None
                if isinstance(got, dict):
                    out["recordings"] = _recordings_view(got)
        disk = self._disk()
        if disk is not None:
            out["disk"] = {"recordings": disk}
        return out

    def _disk(self) -> dict[str, int] | None:
        try:
            from ..core.app_folders import recordings
            from ..core.recording import DISK_FLOOR
            with self.store.lock:
                folder = str(self.store.settings.value("recordings_dir", "") or "")
            if not folder:
                folder = recordings()
            usage = shutil.disk_usage(folder)
        except (OSError, ImportError, ValueError):
            return None
        return {"free": int(usage.free), "total": int(usage.total), "floor": int(DISK_FLOOR)}

    # -- the device's own ------------------------------------------------------------------
    def devices(self, q: dict[str, str]) -> dict[str, Any]:
        devs = self.store.devices()
        return paged([_device_view(d) for d in devs], [d.id for d in devs], q)

    def revoke(self, did: str, by: sd.Device) -> None:
        gone = self.store.revoke(did)
        if gone is None:
            raise ApiError(404, "not_found", "no such device")
        log.info("server: a device revoked - %s (%s)", gone.name,
                 "by itself" if by.id == did else f"by {by.name}")
        self.events.end_device(did, "revoked")
        server_sessions.sessions_of(self).end_device(did, "its device was revoked")
        self.end_plays(did)
        self.events.publish("device.revoked", {"device": _device_brief(gone)})

    def end_plays(self, did: str) -> None:
        """Device *did*'s plays ended at once, their HLS with them (a
        browser's live channel): it was revoked, or its token replaced - a
        play is opened by its own key, which whoever held the old token
        may hold too."""
        plays = getattr(self, "library_plays", None)
        if plays is not None:
            for play in plays.all():
                if play.device_id == did:
                    plays.end(play)

    def set_control(self, did: str, on: bool, by: sd.Device) -> sd.Device:
        """Whether device *did* may change the server's window's channel,
        as the admin *by* chose: its record now. 404 for no such device,
        422 for one that cannot hold it (a kids device, a login)."""
        try:
            got = self.store.set_control(did, on)
        except ValueError as e:
            raise ApiError(422, "invalid", str(e), field="control") from e
        if got is None:
            raise ApiError(404, "not_found", "no such device")
        log.info("server: %s may %schange this computer's channel now (by %s)", got.name,
                 "" if on else "not ", by.name)
        return got

    def set_record(self, did: str, on: bool, by: sd.Device) -> sd.Device:
        """Whether device *did* may schedule recordings on the server, as
        the admin *by* chose: its record now. 404 for no such device, 422
        for one that cannot hold it. Its event streams end - they hear what
        its rights were as they began -, and its app opens them again; what
        it scheduled stays."""
        try:
            got = self.store.set_record(did, on)
        except ValueError as e:
            raise ApiError(422, "invalid", str(e), field="record") from e
        if got is None:
            raise ApiError(404, "not_found", "no such device")
        self.events.end_device(did, "its rights were changed")
        log.info("server: %s may %sschedule recordings here now (by %s)", got.name,
                 "" if on else "not ", by.name)
        return got

    def set_recordings(self, did: str, on: bool, by: sd.Device) -> sd.Device:
        """Whether device *did* may see and play the server's recordings, as
        the admin *by* chose: its record now. 404 for no such device, 422
        for one it is not asked of. What it plays of them ends within a
        second where it was taken away."""
        try:
            got = self.store.set_recordings(did, on)
        except ValueError as e:
            raise ApiError(422, "invalid", str(e), field="recordings") from e
        if got is None:
            raise ApiError(404, "not_found", "no such device")
        log.info("server: %s may %ssee the recordings now (by %s)", got.name,
                 "" if on else "not ", by.name)
        return got

    def set_download(self, did: str, on: bool, by: sd.Device) -> sd.Device:
        """Whether device *did*'s app may keep files, as the admin *by*
        chose: its record now. 404 for no such device, 422 for one it is not
        asked of."""
        try:
            got = self.store.set_download(did, on)
        except ValueError as e:
            raise ApiError(422, "invalid", str(e), field="download") from e
        if got is None:
            raise ApiError(404, "not_found", "no such device")
        log.info("server: %s may %skeep files now (by %s)", got.name,
                 "" if on else "not ", by.name)
        return got

    # -- logins made, not paired (sections 11.3 and 12.1) ------------------------------------
    def new_credential(self, kind: Any, name: Any, kids: Any = False, profile: Any = "",
                       by: str = "") -> dict[str, Any]:
        """A metrics token for Prometheus, an Xtream login for a player or
        a Subsonic API key for a music app (services/server_subsonic.py),
        made by the admin (the server's page, dopeiptvctl, an ``admin``
        device): its device and the secret - handed out once, only its hash
        kept. ValueError for a kind, a name or a kids profile that is not;
        server_devices.Full when the server keeps all it may."""
        if kind not in ("xtream", "metrics", "subsonic"):
            raise ValueError("kind is xtream, metrics or subsonic")
        if not isinstance(kids, bool) or (kids and kind != "xtream"):
            raise ValueError("kids is true or false - an Xtream login's alone")
        if name is not None and not isinstance(name, str):
            raise ValueError("name is text")
        out: dict[str, Any]
        if kind == "metrics":
            dev, token = self.store.add_metrics(name)
            register_secrets(token)
            out = {"token": token}
        elif kind == "subsonic":
            dev, key = self.store.add_key(name)
            register_secrets(key, key.replace("-", ""))
            out = {"key": key}
        else:
            if kids and (not isinstance(profile, str) or self.kids_profile(profile) is None):
                raise ValueError("a kids login names one of the household's kids profiles")
            dev, user, password = self.store.add_login(name, kids, profile if kids else "")
            register_secrets(password, password.replace("-", ""))
            out = {"username": user, "password": password}
        what = {"metrics": "a metrics token", "subsonic": "a music app's key"}
        log.info("server: %s made by %s - %s%s", what.get(kind, "an Xtream login"),
                 by or "the admin", dev.name, ", kids" if dev.kids else "")
        self.events.publish("device.paired", {"device": _device_brief(dev)})
        # Where it is used - server mode's own port, plain http - and whether
        # what it opens is on now (a key: whether songs are shared).
        if kind == "subsonic":
            from .server_subsonic import shared
            on = shared(self)
        else:
            on = bool(getattr(getattr(self.home, "config", None), kind, False))
        return {"device": _device_view(dev), **out, "port": int(self.home.port), "on": on}

    def holds(self, dev: sd.Device, token: str, who: str) -> bool:
        """Whether *token* still opens *dev*: not revoked, not replaced - a
        stream it opened looks again and again."""
        if dev.local:
            return self.local_device(token, who) is not None
        now = self.store.get(dev.id)
        return now is not None and hmac.compare_digest(
            now.token_sha256.encode("ascii"), sd.token_hash(token).encode("ascii"))

    def _look_jobs(self) -> tuple[list[Any], dict[str, int] | None]:
        """(the events' watcher) What the server's own recorder holds - its
        jobs, read as its page reads them - and the recordings' disk."""
        rec = getattr(getattr(self.home.host, "recorder", None), "rec", None)
        jobs = list(getattr(rec, "jobs", None) or [])
        return jobs, self._disk()

    def capabilities(self) -> list[str]:
        """What the server can do now, for ``info`` with a token."""
        out = [*CAPABILITIES, "events"]
        cfg = getattr(self.home, "config", None)
        if getattr(cfg, "metrics", False):
            out.append("metrics")
        if getattr(cfg, "xtream", False):
            out.append("xtream")
        from . import server_library
        if server_library.shelf_of(self) is not None:
            out.append(server_library.CAPABILITY)
            out.append(server_library.CAPABILITY_SUBTITLES)
        if server_library.keeps_points(self):
            out.append(server_library.CAPABILITY_RESUME)
            out.append(server_library.CAPABILITY_POSITION)
        return out


def _device_view(dev: sd.Device) -> dict[str, Any]:
    return dev.public()


def _device_brief(dev: sd.Device) -> dict[str, Any]:
    """A device as an event names it: its id, name and kind."""
    return {"id": dev.id, "name": dev.name, "kind": dev.kind}


def _recordings_view(got: dict[str, Any]) -> dict[str, Any]:
    keep = ("title", "channel", "state", "start", "stop", "private", "by", "source_name")

    def rows(name: str) -> list[dict[str, Any]]:
        out = []
        for r in got.get(name) or []:
            if isinstance(r, dict):
                row = {k: r.get(k) for k in keep if k in r}
                if row.get("private"):
                    row["title"] = row["channel"] = ""
                out.append(row)
        return out
    more = got.get("more")
    return {"now": rows("now"), "next": rows("next"),
            "more": more if type(more) is int and more >= 0 else 0}


# -- the listener ----------------------------------------------------------------------------

class _Listener(ConnectionLimitMixin, ExclusiveBindMixin, ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = ACCEPT_QUEUE
    allow_reuse_address = True

    def __init__(self, address: Any, handler: Any, api: ApiServer) -> None:
        self.api = api
        self._outside_by: dict[str, int] = {}
        super().__init__(address, handler)

    def verify_request(self, request: Any, client_address: Any) -> bool:
        who = str(client_address[0]) if client_address else ""
        try:
            own = str(request.getsockname()[0])
        except (OSError, IndexError):
            own = ""
        where = self.api.where(who, own)
        if where is None:
            return False                    # closed without a word (8.2, 1)
        if where == "outside":
            with self._conn_lock:
                if (sum(self._outside_by.values()) >= OUTSIDE_CONNECTIONS
                        or self._outside_by.get(who, 0) >= OUTSIDE_PER_ADDRESS):
                    self.turned_away += 1
                    return False
        if not super().verify_request(request, client_address):
            return False
        if where == "outside":
            with self._conn_lock:
                self._outside_by[who] = self._outside_by.get(who, 0) + 1
        return True

    def _conn_done(self, client_address: Any) -> None:
        who = self._conn_who(client_address)
        with self._conn_lock:
            left = self._outside_by.get(who, 0) - 1
            if left > 0:
                self._outside_by[who] = left
            else:
                self._outside_by.pop(who, None)
        super()._conn_done(client_address)

    def finish_request(self, request: Any, client_address: Any) -> None:
        """The handshake here, on the connection's own thread, within
        HANDSHAKE_S; then the requests on it."""
        who = str(client_address[0]) if client_address else ""
        try:
            own = str(request.getsockname()[0])
        except (OSError, IndexError):
            own = ""
        outside = self.api.where(who, own) == "outside"
        checked = False
        if outside:
            hello = _hello_name(request)
            if not remote_find.name_known(hello, self.api.hidden_names()):
                checked = remote_find.name_known(hello, self.api.check_names())
                if not checked:
                    return                  # no paired device's name: closed, nothing sent
        try:
            request.settimeout(HANDSHAKE_S)
            tls = self.api.tls_context().wrap_socket(request, server_side=True,
                                                     do_handshake_on_connect=False)
            tls.dpt_outside = outside       # type: ignore[attr-defined]
        except (OSError, ValueError, ssl.SSLError):
            return
        try:
            tls.do_handshake()
        except (OSError, ValueError, ssl.SSLError):
            try:
                tls.close()
            except OSError:
                pass
            return
        if checked:
            # The reachability check's name: its handshake finished, and
            # nothing more - no request is read on it.
            try:
                tls.close()
            except OSError:
                pass
            return
        try:
            self.RequestHandlerClass(tls, client_address, self)  # type: ignore[arg-type]
        finally:
            try:
                tls.close()
            except OSError:
                pass

    def handle_error(self, request: Any, client_address: Any) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (OSError, ssl.SSLError, TimeoutError)):
            return
        log.info("server API: a request failed (%s)", type(exc).__name__)


class _Listener6(_Listener):
    """The API on IPv6 alone, while devices away are let in."""

    address_family = socket.AF_INET6

    def server_bind(self) -> None:
        if hasattr(socket, "IPV6_V6ONLY"):
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        super().server_bind()


def _hello_name(request: Any) -> str | None:
    """The server name a connection's ClientHello asks for, peeked - nothing
    read off the socket - within HELLO_S; None for none, a malformed one or
    one that never came whole."""
    end = time.monotonic() + HELLO_S
    seen = -1
    try:
        while True:
            left = end - time.monotonic()
            if left <= 0:
                return None
            request.settimeout(left)
            data = request.recv(tls_hello.MAX_BYTES, socket.MSG_PEEK)
            if not data:
                return None
            try:
                return tls_hello.server_name(data)
            except tls_hello.Incomplete:
                if len(data) == seen:
                    time.sleep(0.02)        # the rest is on its way
                seen = len(data)
    except (OSError, ValueError):
        return None


def etag_of(body: bytes) -> str:
    """A strong ETag: the first 32 hex digits of SHA-256 of the body exactly
    as sent, quoted."""
    return '"' + hashlib.sha256(body).hexdigest()[:32] + '"'


#: A JSON answer smaller than this is sent as it is, gzip or not.
GZIP_LEAST = 1024
GZIP_LEVEL = 6


def gzip_taken(headers: Any) -> bool:
    """Whether the request's Accept-Encoding takes gzip (``gzip`` or
    ``x-gzip`` as a coding of its own, not refused with ``q=0``)."""
    raw = str(headers.get("Accept-Encoding") or "")[:256]
    for part in raw.split(",")[:16]:
        name, _, params = part.strip().partition(";")
        if name.strip().lower() not in ("gzip", "x-gzip"):
            continue
        weight = 1.0
        for param in params.split(";")[:4]:
            key, _, value = param.strip().partition("=")
            if key.strip().lower() == "q":
                try:
                    weight = float(value.strip()[:8])
                except ValueError:
                    weight = 0.0
        return weight > 0
    return False


def tag_asked(headers: Any, tag: str) -> bool:
    """Whether If-None-Match holds *tag* - among at most 16, comma-separated,
    each compared exactly (no ``W/`` form, no ``*``)."""
    asked = str(headers.get("If-None-Match") or "")
    return tag in [t.strip() for t in asked.split(",")[:16]]


class _Handler(IdleTimeoutMixin, BaseHTTPRequestHandler):
    server_version = "dopeIPTV"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    idle_timeout = IDLE_S
    server: _Listener

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003 - stdlib hook
        pass

    @property
    def api(self) -> ApiServer:
        return self.server.api

    @property
    def media_traffic(self) -> Any:
        return self.api.home.media_traffic

    # -- answers -----------------------------------------------------------------------------
    def _send(self, status: int, obj: Any, headers: dict[str, str] | None = None,
              compress: bool = False) -> str | None:
        """*obj* as JSON, its ETag on a GET's 200 (returned) and a 304 when
        it was asked with that tag. *compress*: gzip when the request takes
        it and the body is GZIP_LEAST or more - only for answers that hold
        nothing secret (a list, the guide), so a body's size never tells
        anything of a secret beside text a request put in it; the tag is the
        uncompressed body's either way."""
        self._idle_limit(ANSWER_S)
        body = b"" if obj is None else json.dumps(obj, ensure_ascii=False).encode("utf-8")
        extra = dict(headers or {})
        tag = None
        if status == 200 and self.command == "GET" and obj is not None:
            tag = etag_of(body)
            extra["ETag"] = tag
            if compress:
                extra["Vary"] = "Accept-Encoding"
            if tag_asked(self.headers, tag):
                status, body = 304, b""
        if compress and status == 200 and len(body) >= GZIP_LEAST and gzip_taken(self.headers):
            body = gzip.compress(body, GZIP_LEVEL, mtime=0)
            extra["Content-Encoding"] = "gzip"
        self.send_response(status)
        if body:
            self.send_header("Content-Type", "application/json; charset=utf-8")
        if status not in (204, 304):
            self.send_header("Content-Length", str(len(body)))
        for k, v in {**SAFE_HEADERS, "X-dopeIPTV-Server": self.api.home.mark, **extra}.items():
            self.send_header(k, v)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)
        return tag

    def _send_unchanged(self, tag: str, headers: dict[str, str] | None = None) -> None:
        """A 304 for *tag* without its body ever made (the guide's, when what
        it is made of has not changed since that tag)."""
        self._idle_limit(ANSWER_S)
        self.send_response(304)
        for k, v in {**SAFE_HEADERS, "X-dopeIPTV-Server": self.api.home.mark,
                     "ETag": tag, "Vary": "Accept-Encoding", **(headers or {})}.items():
            self.send_header(k, v)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()

    def _error(self, e: ApiError) -> None:
        self._send(e.status, e.body(), e.headers)

    # -- a request ---------------------------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802 - stdlib hook
        self._handle("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle("DELETE")

    def do_PATCH(self) -> None:  # noqa: N802
        self._handle("PATCH")

    def do_PUT(self) -> None:  # noqa: N802
        self._handle("PUT")

    def do_HEAD(self) -> None:  # noqa: N802
        self._handle("HEAD")

    def _body_length(self) -> int:
        if self.headers.get("Transfer-Encoding"):
            raise ApiError(400, "bad_request", "a body is sent with its Content-Length")
        raw = self.headers.get("Content-Length")
        if raw is None:
            return 0
        n = num.digits(raw.strip(), 9)
        if n is None:
            raise ApiError(400, "bad_request", "Content-Length does not read")
        return n

    def _read_body(self) -> dict[str, Any] | None:
        n = self._body_length()
        if n == 0:
            return None
        if n > MAX_BODY:
            raise ApiError(413, "too_large", f"a body is at most {MAX_BODY} bytes")
        ctype = str(self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            raise ApiError(415, "media_type", "a body is application/json")
        self._idle_limit(ANSWER_S)
        data = self.rfile.read(n)
        self._body_done = True
        if len(data) != n:
            self.close_connection = True
            raise ApiError(400, "bad_request", "the body ended early")
        self._body_done = True
        return read_body(data)

    def _handle(self, method: str) -> None:
        self._body_done = False
        try:
            self._route(method)
            self._drain()           # a body the answer did not need: not the next request
        except ApiError as e:
            try:
                self._drain()
                self._error(e)
            except OSError:
                pass
        except TimeoutError:
            self.close_connection = True
            try:
                self._error(ApiError(503, "unavailable", "the app is busy - try again",
                                     {"Retry-After": "5"}))
            except OSError:
                pass
        except OSError:                 # the client went away, a TLS error on its way
            self.close_connection = True
        except Exception as e:  # noqa: BLE001 - one request, never the server
            log.warning("server API: a request failed: %s", type(e).__name__)
            self.close_connection = True
            try:
                self._error(ApiError(500, "unavailable", "the server failed to answer"))
            except OSError:
                pass

    def _drain(self) -> None:
        """A body not read, before an error is answered: read and left -
        closing with it unread would reset the connection under the answer -
        when it is at most DRAIN_MAX; else nothing more on this connection."""
        if self._body_done:
            return
        try:
            n = self._body_length()
        except ApiError:
            self.close_connection = True
            return
        if n == 0:
            return
        if n > DRAIN_MAX:
            self.close_connection = True
            return
        self._idle_limit(ANSWER_S)
        left = n
        while left > 0:
            chunk = self.rfile.read(min(left, 65536))
            if not chunk:
                self.close_connection = True
                return
            left -= len(chunk)
        self._body_done = True

    def _route(self, method: str) -> None:
        who = str(self.client_address[0])
        api = self.api
        if not api.running:
            # Stopped: a connection kept alive from before asks nothing more.
            self.close_connection = True
            raise ApiError(503, "unavailable", "the server's API has stopped")
        if len(self.path) > PATH_MAX + QUERY_MAX:
            raise ApiError(414, "bad_request", "the address is too long")
        size = sum(len(k) + len(v) for k, v in self.headers.items())
        if size > HEADERS_MAX:
            raise ApiError(431, "bad_request", "the headers are too large")
        # 8.2 in its order.
        if forwarded(self.headers):
            api.say_once(who, "proxied", "it came through a proxy")
            raise ApiError(403, "proxied", "requests through a proxy are not taken")
        host = self.headers.get("Host")
        foreign = home_gate.cross_site(self.headers, None)
        outside = bool(getattr(self.connection, "dpt_outside", False))
        self._outside = outside
        try:
            asked = urlsplit(self.path).path
        except ValueError:
            asked = ""
        bucket = None
        if asked.startswith((PREFIX + "logos/", PREFIX + "posters/")):
            bucket = api.outside_logo_limiter if outside else api.logo_limiter
        elif watches(asked[len(PREFIX):] if asked.startswith(PREFIX) else ""):
            bucket = api.outside_watch_limiter if outside else api.watch_limiter
        said = home_gate.front(who, home_gate.own_address(self), host, self._limiter(),
                               bucket=bucket,
                               admits=(lambda _w, _o: True) if outside else home_gate.at_home,
                               foreign=foreign)
        if said == home_gate.AWAY:
            raise ApiError(403, "unauthorized", "only the home network")
        if said == home_gate.FOREIGN_HOST:
            api.say_once(who, "host", "asked under a name that is not the home's")
            raise ApiError(421, "misdirected", "ask by this computer's address or a home name")
        if said == home_gate.CROSS_SITE:
            raise ApiError(403, "cross_site", "not for a web page")
        if said == home_gate.TOO_OFTEN:
            raise ApiError(429, "too_many", "asked too often - try again later",
                           {"Retry-After": "60" if self._limiter().blocked(who) else "5"})
        try:
            parts = urlsplit(self.path)
        except ValueError as e:         # "http://[::1/...": no address at all
            raise ApiError(400, "bad_request", "the address does not read") from e
        path = parts.path
        token = bearer(self.headers)
        self._token_now = token
        if path == "/metrics":
            if outside:                     # the home's alone (remote-access.md, 3)
                raise ApiError(404, "not_found", "no such thing")
            # Prometheus with a metrics token (section 11.3), on this port
            # as on 3675's plain http (services/server_metrics.py).
            self._metrics(method, token, who)
            return
        if len(path) > PATH_MAX or not path.startswith(PREFIX):
            raise ApiError(404, "not_found", "no such thing")
        route = path[len(PREFIX):].rstrip("/")
        q = read_query(parts.query)
        dev = self._device(token, who) if token else None
        if route == "info":
            self._only(method, "GET")
            self._send(200, api.info(dev))
            return
        if route == "pair" and outside:
            raise ApiError(403, "home_only", "a device is paired at home")
        if route == "pair":
            self._only(method, "POST")
            body = self._read_body()
            if body is None:
                raise ApiError(400, "bad_request", "the body is a JSON object")
            status, answer = api.pair(body, who, self.headers)
            self._send(status, answer)
            return
        if dev is None and server_sessions.by_key(self, route, method, q):
            return                      # a session's stream by its own key (section 9.1)
        if dev is None and _library().by_key(self, route, method):
            return                      # a library play by its own key (section 19.3)
        if dev is None:
            raise ApiError(401, "unauthorized", "a paired device's token is needed",
                           {"WWW-Authenticate": 'Bearer realm="dopeIPTV"'})
        if (not route.startswith(("logos/", "posters/")) and not watches(route)
                and not api.devices_rate.allow(dev.id)):
            raise ApiError(429, "too_many", "this device asks too often", {"Retry-After": "2"})
        if not dev.local:
            api.store.saw(dev.id)
        if route == "events":
            self._only(method, "GET")
            # ``watch`` hears what the server's window plays alone
            # (``host.changed``); ``record`` everything as before.
            self._need(dev, "watch")
            self._events(dev, token, who)
            return
        self._answer(route, method, dev, q)

    def _events(self, dev: sd.Device, token: str, who: str) -> None:
        """``GET /api/v1/events``: the event stream (services/server_events.py),
        until its device's token no longer opens it."""
        api = self.api
        try:
            sub = api.events.subscribe(dev.id, dev.may("admin"),
                                       server_events.last_id(self.headers.get("Last-Event-ID")),
                                       record=dev.may("record"))
        except server_events.Full as e:
            raise ApiError(429, "too_many", str(e), {"Retry-After": "30"}) from e
        self._body_done = True
        from . import server_host
        try:
            sub.told_host = server_host.told_now(api, dev)
        except Exception:
            api.events.unsubscribe(sub)   # serve() has not taken ownership yet
            raise
        server_events.serve(self, sub, api.events,
                            lambda: api.running and api.holds(dev, token, who),
                            api.home.mark, {k: v for k, v in SAFE_HEADERS.items()
                                            if k != "Content-Security-Policy"},
                            personal=lambda data: server_host.event_view(api, dev, data))

    def _metrics(self, method: str, token: str, who: str) -> None:
        """``GET /metrics``: Prometheus' text, with a metrics token alone -
        off unless server mode's ``nerd_server_metrics`` is on; within the
        scrapes' budget both ports share (server_metrics.rate_of)."""
        from . import server_metrics
        self._only(method, "GET", "HEAD")
        api = self.api
        if not getattr(getattr(api.home, "config", None), "metrics", False):
            raise ApiError(404, "not_found", "the metrics are off (the server's page)")
        if not server_metrics.rate_of(api.home).allow(who):
            raise ApiError(429, "too_many", "asked too often - try again in a moment",
                           {"Retry-After": "5"})
        dev = self._device(token, who) if token else None
        if dev is None:
            raise ApiError(401, "unauthorized", "a metrics token is needed",
                           {"WWW-Authenticate": 'Bearer realm="dopeIPTV"'})
        if not dev.may("metrics"):
            raise ApiError(403, "scope", "this device may not (metrics is needed)")
        if not dev.local:
            api.store.saw(dev.id)
        body = server_metrics.text(api.home, api).encode("utf-8")
        self._idle_limit(ANSWER_S)
        self.send_response(200)
        self.send_header("Content-Type", server_metrics.CONTENT_TYPE)
        self.send_header("Content-Length", str(len(body)))
        for k, v in {**SAFE_HEADERS, "X-dopeIPTV-Server": api.home.mark}.items():
            self.send_header(k, v)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if method != "HEAD":
            self.wfile.write(body)

    def _device(self, token: str, who: str) -> sd.Device | None:
        """The device of *token*: a paired one, or dopeiptvctl's from this
        computer. An unknown one: 401, the wrong try counted."""
        api = self.api
        dev = api.local_device(token, who) or api.store.by_token(token)
        if dev is not None and self._outside and not api._finds(dev):
            dev = None                      # a login or a metrics token: the home's alone
        if dev is None:
            home_gate.wrong_token(self._limiter(), who, self.headers,
                                  here=home_gate.this_computer(who) and not self._outside,
                                  said="server API: an address on the network kept guessing "
                                       "a device's token")
            time.sleep(0.25)
            raise ApiError(401, "unauthorized", "this token opens nothing",
                           {"WWW-Authenticate": 'Bearer realm="dopeIPTV", error="invalid_token"'})
        return dev

    #: Whether this connection came from the internet (``_route`` sets it).
    _outside = False

    def _limiter(self) -> home_gate.RateLimiter:
        """The budget this connection draws on: the internet's for one from
        outside, the home's for the rest."""
        api = self.api
        return api.outside_limiter if self._outside else api.limiter

    @staticmethod
    def _only(method: str, *allowed: str) -> None:
        if method not in allowed:
            raise ApiError(405, "method", f"use {' or '.join(allowed)}",
                           {"Allow": ", ".join(allowed)})

    @staticmethod
    def _need(dev: sd.Device, scope: str) -> None:
        if not dev.may(scope):
            raise ApiError(403, "scope", f"this device may not ({scope} is needed)")

    def _answer(self, route: str, method: str, dev: sd.Device, q: dict[str, str]) -> None:
        api = self.api
        if route == "status":
            self._only(method, "GET")
            self._need(dev, "watch")
            self._send(200, api.status(dev))
        elif route == "sources":
            self._only(method, "GET")
            self._need(dev, "watch")
            self._send(200, {"items": api.sources()})
        elif route == "sources/match":
            # Compare only the active account, over the authenticated link.
            # No account tags in URLs, logs or replies. A match grants no rights.
            from ..core.connections import account_tag
            self._only(method, "POST")
            self._need(dev, "watch")
            tag = (self._read_body() or {}).get("account")
            if not isinstance(tag, str) or not re.fullmatch("[0-9a-f]{64}", tag):
                raise ApiError(422, "invalid", "invalid account check")
            known, matches = [], []
            for pl in api.home.served():
                actual = account_tag(pl, self._token_now)
                if actual:
                    known.append(str(pl["id"]))
                    if hmac.compare_digest(actual, tag):
                        matches.append(str(pl["id"]))
            self._send(200, {"known": known, "matches": matches})
        elif route == "categories":
            self._only(method, "GET")
            self._need(dev, "watch")
            source = q.get("source")
            if not source:
                raise ApiError(422, "invalid", "source is needed", field="source")
            self._send(200, {"items": api.categories(dev, source)}, compress=True)
        elif route == "channels":
            self._only(method, "GET")
            self._need(dev, "watch")
            self._send(200, api.channels(dev, q), compress=True)
        elif route == "pairings":
            self._only(method, "POST", "DELETE")
            self._need(dev, "admin")
            if method == "DELETE":
                api.pairing.end()
                self._send(204, None)
                return
            body = self._read_body() or {}
            scopes = body.get("scopes", ["watch"])
            kids = body.get("kids", False)
            if not isinstance(kids, bool):
                raise ApiError(422, "invalid", "kids is true or false", field="kids")
            ladder = [s for s in scopes if s in sd.LADDER] if isinstance(scopes, list) else []
            if not isinstance(scopes, list) or len(ladder) != 1 \
                    or any(s not in (*sd.LADDER, sd.CONTROL, sd.RECORDINGS) for s in scopes) \
                    or len(scopes) != len(set(scopes)):
                raise ApiError(422, "invalid", "scopes is one of watch, record, admin - and "
                               "control, to change this computer's channel, and recordings, "
                               "to see them", field="scopes")
            profile = body.get("profile", "")
            if kids and (not isinstance(profile, str) or api.kids_profile(profile) is None):
                raise ApiError(422, "invalid", "a kids device names one of the household's kids "
                               "profiles (GET /api/v1/profiles)", field="profile")
            away = body.get("away", False)
            if not isinstance(away, bool):
                raise ApiError(422, "invalid", "away is true or false", field="away")
            if away and not dev.local:
                # Opening the server to the internet is decided on its own
                # computer - dopeiptvctl or its page -, never by a device.
                raise ApiError(422, "invalid", "away is chosen on the server's own computer",
                               field="away")
            offer = api.new_pairing(tuple(sd.clean_scopes(scopes)), kids, by=dev.name,
                                    profile=profile if kids else "", away=away)
            self._send(201, {"code": offer.code, "expires": int(offer.expires),
                             "scopes": list(sd.told(offer.scopes)), "kids": offer.kids,
                             "profile": offer.profile or None, "away": offer.away,
                             "qr": api.pair_qr(offer)})
        elif route == "page_requests":
            # The browsers asking for the server's page, allowed or denied by
            # dopeiptvctl page on the server's own computer alone.
            self._only(method, "GET", "POST")
            if not dev.local:
                raise ApiError(403, "scope", "only dopeiptvctl on the server's own computer")
            if method == "GET":
                self._send(200, api.page_requests())
                return
            body = self._read_body() or {}
            code, allow = body.get("code"), body.get("allow")
            if not isinstance(code, str) or not isinstance(allow, bool):
                raise ApiError(422, "invalid", "code (a browser's) and allow (true or false)",
                               field="code")
            if not api.home.page_keys.decide(code, allow):
                raise ApiError(404, "not_found", "no browser waits with that code")
            log.info("server: a browser %s on its page by dopeiptvctl",
                     "allowed" if allow else "denied")
            self._send(200, {"allowed": allow})
        elif route == "web_requests":
            # The browsers asking to watch in the web player (services/
            # web_asks.py), allowed or denied by an admin - a paired admin
            # computer, dopeiptvctl web.
            self._only(method, "GET", "POST")
            self._need(dev, "admin")
            if method == "GET":
                self._send(200, api.web_requests())
                return
            body = self._read_body() or {}
            if not isinstance(body, dict):
                raise ApiError(422, "invalid", "a JSON object", field="code")
            allow = body.get("allow")
            if not api.decide_web(body.get("code"), allow, body.get("profile"), dev.name):
                raise ApiError(404, "not_found", "no browser waits with that code")
            self._send(200, {"allowed": allow, "kids": bool(allow and body.get("profile"))})
        elif route == "profiles":
            self._only(method, "GET")
            self._need(dev, "admin")
            self._send(200, {"items": [{"id": p.id, "name": p.name}
                                       for p in api.kids_profiles()]})
        elif route == "devices":
            self._only(method, "GET", "POST")
            self._need(dev, "admin")
            if method == "GET":
                self._send(200, api.devices(q))
                return
            # A metrics token, an Xtream login or a music app's key, made rather than paired.
            body = self._read_body() or {}
            try:
                made = api.new_credential(body.get("kind"), body.get("name"),
                                          body.get("kids", False), body.get("profile", ""),
                                          by=dev.name)
            except sd.Full as e:
                raise ApiError(409, "conflict", str(e)) from e
            except ValueError as e:
                raise ApiError(422, "invalid", str(e), field="kind") from e
            self._send(201, made)
        elif route == "devices/self":
            self._only(method, "GET")
            self._send(200, _device_view(dev))
        elif route == "devices/self/token":
            self._only(method, "POST")
            if dev.local:
                raise ApiError(409, "conflict", "this computer's credential is made by each run")
            token = api.store.new_token_for(dev.id)
            if token is None:
                raise ApiError(404, "not_found", "no such device")
            register_secrets(token)
            api.events.end_device(dev.id, "its token was replaced")
            server_sessions.sessions_of(api).end_device(dev.id, "its token was replaced")
            api.end_plays(dev.id)
            self._send(200, {"token": token})
        elif route.startswith("devices/"):
            did = route[len("devices/"):]
            self._only(method, "DELETE", "PATCH")
            if method == "PATCH":
                # "May control what plays on the server computer", "May record on
                # the server", "May see recordings" or "May download", one at
                # a time, changed after pairing by the admin (never a device on its own behalf).
                self._need(dev, "admin")
                body = self._read_body() or {}
                changes = {"record": api.set_record, "recordings": api.set_recordings,
                           "download": api.set_download, "control": api.set_control}
                what = next((k for k in changes if k in body), "control")
                if not isinstance(body.get(what), bool) or set(body) != {what}:
                    raise ApiError(422, "invalid", f"{what} is true or false", field=what)
                self._send(200, _device_view(changes[what](did, body[what], dev)))
                return
            if did != dev.id:
                self._need(dev, "admin")
            api.revoke(did, dev)
            self._send(204, None)
        else:
            # Sessions (step 4), the logos and the guide, films and series,
            # recordings, jobs and series rules (steps 2 and 3), the
            # settings and joining sync (step 5).
            from . import (server_continue, server_host, server_library, server_lineup,
                           server_rec, server_settings, server_virtual, server_vod)
            if not (server_sessions.answer(self, route, method, dev, q)
                    or server_library.answer(self, route, method, dev, q)
                    or server_host.answer(self, route, method, dev, q)
                    or server_lineup.answer(self, route, method, dev, q)
                    or server_vod.answer(self, route, method, dev, q)
                    or server_continue.answer(self, route, method, dev, q)
                    or server_virtual.answer(self, route, method, dev, q)
                    or server_rec.answer(self, route, method, dev, q)
                    or server_settings.answer(self, route, method, dev, q)):
                raise ApiError(404, "not_found", "no such thing")


# -- started by a host -----------------------------------------------------------------------

def api_port(settings: Any) -> int:
    """``nerd_server_api_port``, else DEFAULT_PORT."""
    return num.whole(settings.value(K_API_PORT, DEFAULT_PORT), DEFAULT_PORT, lo=1024,
                     hi=65535)


def start_api(home: Any, settings: Any, lock: Any = None, port: int | None = None,
              folder: str | None = None, discovery: bool | None = None,
              remote: bool | None = None, test_away: bool = False,
              router: bool | None = None,
              library: list[str] | None = None) -> ApiServer | None:
    """The API of *home* started on its host's *settings* (read and written
    under *lock*), bound where *home* binds. None - said in the log, the
    tuner and the rest going on - when it cannot: no cryptography package,
    its folder or key not to be had, its port taken. *discovery*: whether
    it answers a search of the home network (core/server_find.py) and
    mDNS questions for its service (services/server_mdns.py) -
    ``--no-discovery`` says not; None follows server mode's own discovery
    (its HDHomeRun answer: none when its port is 0). *remote*: whether
    devices away are let in (``dopeiptv --server --remote``, for the run
    alone); None follows the settings' switch (core/remote_find.py) - never
    for an API on loopback alone (a standby server's). *router*: whether
    the router is asked to let it in while devices away are (``--router``,
    for the run alone); None follows the person's yes in the settings.
    *test_away*
    (``--test-away``): devices away let in, and every device at home but
    this computer taken for one - the hidden name needed, no pairing.
    *library*: folders shared for the run alone (``--library DIR``,
    services/server_library.py), beside those the settings share."""
    lock = lock if lock is not None else threading.RLock()
    try:
        with lock:
            sid = server_identity.server_id(settings)
            where = folder or server_identity.folder_for(settings)
            at = api_port(settings) if port is None else port
        store = sd.DeviceStore(settings, lock)
        given = store.carry_recordings()
        if given:
            log.info("server: %d device(s) paired before keep seeing the recordings", given)
        api = ApiServer(home, store, sid, where, port=at,
                        bind=getattr(home, "bind", "0.0.0.0"))
        if library:
            from . import server_library
            api.library_extra = server_library.run_folders(library)
        api.start()
        with lock:
            secret = remote_find.master(settings)
            on = remote_find.remote_on(settings) if remote is None else remote
            out_port = remote_find.outside_port(settings, api.port)
            ask = remote_find.router_on(settings) if router is None else router
        api.test_away = bool(test_away)
        api.set_remote((on or api.test_away) and not home_gate.this_computer(api.bind), secret,
                       out_port, router=bool(ask and on))
        if discovery is None:
            discovery = bool(getattr(home, "discovery_port", 0))
        api.finder = start_finder(api) if discovery else None
        api.announcer = start_announcer(api) if discovery else None
        return api
    except server_identity.Unavailable as e:
        log.warning("server: its API is off - %s; the tuner and the page go on", e)
    except server_identity.IdentityError as e:
        log.warning("server: its API is off - its key cannot be had (%s); the tuner and the "
                    "page go on", e)
    except OSError as e:
        log.warning("server: its API cannot listen on its port%s (%s); the tuner and the page go on",
                    f" {port}" if port is not None else "", e)
    return None


def start_finder(api: ApiServer, port: int | None = None) -> Any:
    """Its answer to a search of the home network for it (core/server_find.py,
    section 7.6) on UDP 3676 - none for an API on loopback alone (a standby
    server's), and none when the port is held (said in the log)."""
    from ..core import server_find
    if home_gate.this_computer(api.bind):
        return None
    finder = server_find.Responder(
        lambda: (api.sid, api.name, api.port) if api.running else None,
        port=server_find.PORT if port is None else port,
        host="" if api.bind in ("0.0.0.0", "::") else api.bind)
    return finder if finder.start() else None


def start_announcer(api: ApiServer, port: int | None = None) -> Any:
    """Its name on the home network by mDNS (services/server_mdns.py,
    section 7.6 and decision 12): ``_dopeiptv._tcp`` answered while the API
    runs - none for an API on loopback alone (a standby server's), and none
    when UDP 5353 cannot be shared (said in the log)."""
    from . import server_mdns
    if home_gate.this_computer(api.bind):
        return None
    announcer = server_mdns.Responder(
        lambda: (api.sid, api.port, api.name) if api.running else None, bind=api.bind,
        port=server_mdns.PORT if port is None else port)
    return announcer if announcer.start() else None
