"""Server mode: dopeIPTV as the home's server as well as its player - what
Threadfin, xTeVe and Dispatcharr are for, in the same program.

Other devices on the home network watch the person's sources through it:
VLC, Kodi or a TV's IPTV app from the playlist (``/playlist.m3u``), Plex,
Jellyfin, Emby and Channels DVR as from an HDHomeRun tuner (core/hdhr.py:
``discover.json``, ``lineup.json``, the UDP discovery on port 65001), with
the guide the app downloaded under the lineup's numbers (``/xmltv.xml``).
Each channel is fetched once, here - with the source's user agent,
headers, own DNS, proxy, rewrite rules - and shared by everyone watching
it (core/restream.py); never more channels at once than the account allows
(the tuners), and the app's own viewing and recordings always first.

Started with the window (Nerd > Remote and automation, off by default) or
without one (``dopeiptv --server``, dopeiptv/headless.py); either way the
household's sources and settings, never a profile's own. What it serves:
the sources chosen, and in each the categories chosen - never a hidden,
locked or adult one, nor a channel hidden by hand. Who: an address on the
home network only (core/home_net.py). The HDHomeRun endpoints take the
token in the tuner's own address (``/t/<token>/``) unless the person lets
devices in without it (K_OPEN: only those listed, or - what a server set up
before 1.6.9 keeps - every device of this computer's own networks and, while
Nerd is on, the other networks it lists: home_net.LocalNetworks, never every
private range); the UDP discovery answers only those. A server that kept
the open tuner unasked is said so once (``open_untold``: the window's card,
whose "Close it" lets in only the devices that used it so, ``closed_mode``;
the log at every start of ``--server``). Everything else needs the token -
the settings page in a browser (``/?token=…``, core/server_page.py), the
playlist, the guide and the stream addresses
(``/stream/<source id>/<stream id>?token=…``).

The server knows the app only through its *host* (Host below): the window
(ui/mw_server.py) or the headless runner.

Its port taken (``port_taken``): who holds it is asked once, on loopback
(``look_at_port``: its ``discover.json``, nothing else) - dopeIPTV's own
server says so in every answer (``MARK``: the window's or a ``--server``'s),
one before 1.6.1 by its name - and the next port free is found by binding
(``next_free_port``), the app's other servers' ports left out
(``avoided_ports``). The caller says it; the port changes only when the
person chooses it.
"""
from __future__ import annotations

import errno
import ipaddress
import json
import re
import secrets
import socket
import sys
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Iterable, Iterator, Protocol
from urllib.parse import parse_qs, quote, unquote, urlsplit

from ..core import connections, hdhr, home_gate, home_net, multicast, source_load
from ..core.dvr_pool import DvrPool
from ..core.dvr_session import DvrSession
from ..core.exclusive_bind import ACCEPT_QUEUE, ConnectionLimitMixin, ExclusiveBindMixin, IdleTimeoutMixin
from ..core.log import log, redact_url
from ..core.nerd_check import FAIL, OK, WARN, Check
from ..core.home_gate import RateLimiter, cross_site
from ..core.remote_api import lan_addresses
from ..core.restream import (BOX, NO_DATA, STOPPING, TUNERS, VPN, Busy, MediaTraffic,
                             Restreamer, channel_for_log, is_hls, own_opener, write_media)
from . import server_dlna
from .guide_keeper import GuideKeeper
from .share import Share, kept_out, lineup_guide, public_logo

DEFAULT_PORT = 3675             # the remote API's 3673, the phone remote's 3674, and one
MAX_TUNERS = 64
#: Server mode's switch - Settings > Home server's "This computer as the
#: server" since 1.7.4 (ui/set_home_run.py), the household's. Before, it was
#: under Nerd and the server ran only while Nerd was on too.
K_ON = "nerd_server"
#: The switch read as Settings > Home server's own (``settle_switch``): set
#: once, as the first start after it left Nerd looks at it. Kept with the
#: switch in a backup (core/backup's _WITH); never synced (sync's ``nerd_``).
K_ON_MOVED = "nerd_server_moved"
#: Nerd's own switch, which server mode needed before it moved.
K_NERD = "nerd_enabled"
K_PORT = "nerd_server_port"
K_TUNERS = "nerd_server_tuners"
K_SOURCES = "nerd_server_sources"
K_TOKEN = "nerd_server_token"
#: The page in a browser and its api/ - what it is doing, who watches what,
#: and its settings: a token of their own, so that the playlist's token
#: (handed to every TV and player, in every address of the playlist) never
#: changes the server.
K_ADMIN = "nerd_server_admin_token"
K_DEVICE = "nerd_server_device_id"
#: Channels and categories for adults handed out too (off: left out).
K_ADULT = "nerd_server_adult"
#: Who may use the tuner without its token (OPEN_*): nobody - the tuner's
#: address then carries the token, /t/<token>/ - only the devices at the
#: addresses in K_OPEN_HOSTS, or every device on this computer's own
#: networks (what server mode did before 1.6.9). A media server that cannot
#: take an address with a path (Plex) needs one of the last two.
K_OPEN = "nerd_server_open"
K_OPEN_HOSTS = "nerd_server_open_hosts"
#: The person knows the tuner is open to every device of this computer's
#: networks and keeps it so: the window's card that says so (``open_told``)
#: was dismissed, or the mode was picked in Settings. Unset for a server set
#: up before 1.6.9 that kept it unasked. Since 1.7.4 K_OPEN_RETOLD decides;
#: this is still written, for an older app the file is opened with again.
K_OPEN_TOLD = "nerd_server_open_told"
#: The window said so once more after 1.7.3, with words that say it may
#: have been opened unasked - for a server set up before 1.6.9, and, by a
#: mistake of 1.6.9 to 1.7.3, for server mode turned on for the first time
#: (the server's first start took the switch alone for one from before
#: 1.6.9) -, or the mode was picked in Settings since. This computer's
#: alone: never in a backup, so a restored open tuner is said again.
K_OPEN_RETOLD = "nerd_server_open_retold"
#: The name of the paired admin device that last widened who may use the
#: tuner without its token over the API (services/server_settings.py) - the
#: window's card names it; gone once the person answers it or the tuner is
#: narrowed. This computer's alone: never synced, never in a backup.
K_OPEN_BY = "nerd_server_open_by"
#: Set by a backup put back (core/backup.restore) that opened the tuner to
#: every device of this computer's networks: the window's card says a
#: backup did it, not "what it did before 1.6.9". Gone once the card is
#: answered or the door is chosen again. This computer's alone: never
#: synced, never in a backup.
K_OPEN_RESTORED = "nerd_server_open_restored"
OPEN_OFF = "off"
OPEN_DEVICES = "devices"
OPEN_HOME = "home"
OPEN_MODES = (OPEN_OFF, OPEN_DEVICES, OPEN_HOME)
#: At most this many devices let in by address.
OPEN_HOSTS_MAX = 32
#: ``/metrics`` for Prometheus (services/server_metrics.py) and the Xtream
#: output for third-party players (services/server_xtream.py), each with a
#: credential of its own the admin makes: off unless turned on.
K_METRICS = "nerd_server_metrics"
K_XTREAM = "nerd_server_xtream"
#: The web player at /web/ (services/web_player.py): off until turned on.
K_WEB = "nerd_server_web"
#: The logins the page lists and makes: made, not paired. Every other device
#: - the apps and the web browsers paired with a code - it lists apart.
LOGIN_KINDS = ("xtream", "metrics", "subsonic")
#: The name devices know the server by (hdhr.own_name): set by its admin on
#: the page in a browser alone, "" the default - FRIENDLY_NAME. Never the
#: computer's own name. Kept in a backup, never synced (sync's ``nerd_``).
K_NAME = "nerd_server_name"
MAX_BODY = 64 * 1024
#: A stream whose client reads nothing for this long is let go.
#: How long a channel change waits for the same device's last channel to go.
CHANGE_WAIT_S = 2.0
STREAM_WRITE_TIMEOUT = 30.0
#: Any other answer (a page, the lineup, the guide) and a request's body: a
#: client that takes or sends nothing for this long is let go, with what was
#: made for it.
ANSWER_TIMEOUT = 60.0
#: The tuner's endpoints need no token, so no wrong one ever shuts an address
#: out: each address may ask them this often instead (a second, and at
#: once). A media server asks a few times a minute, and once per stream.
TUNER_RATE = 10.0
TUNER_BURST = 60.0
#: The lineup is built again after this long (a source's list is kept longer).
LINEUP_TTL = 60.0
#: How long an asker waits for the first lineup another is making, before
#: it makes one itself.
LINEUP_WAIT = 30.0
#: A stream whose credential may be revoked (an Xtream login's) looks whether
#: it still opens it this often.
ALIVE_S = 5.0
HDHR_PATHS = ("/discover.json", "/lineup.json", "/lineup_status.json", "/device.xml",
              "/lineup.post")
_AUTO = re.compile(r"^/auto/v([0-9]{1,6}(?:\.[0-9]{1,3})?)$")
#: The tuner under its token: /t/<token>/discover.json, /t/<token>/auto/v5.
_TOKENED = re.compile(r"^/t/([A-Za-z0-9_-]{16,128})(/.*)?$")
#: A cast's address (services/server_sessions.serve_cast): its token, then
#: its container's extension for a TV that goes by it.
_CAST = re.compile(r"^/cast/([A-Za-z0-9_-]{43})\.[a-z0-9]{1,5}$")
SAFE_HEADERS = {"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
                "X-Frame-Options": "DENY"}
#: In every answer: dopeIPTV's own server, and whose - its host's ``kind``
#: (HOLDER_WINDOW, HOLDER_HEADLESS), else "server".
MARK = "X-dopeIPTV-Server"
#: Who holds a port (look_at_port): dopeIPTV's server in the window, one
#: started as ``--server``, one that does not say which (before 1.6.1), or
#: another program.
HOLDER_WINDOW = "window"
HOLDER_HEADLESS = "headless"
HOLDER_OURS = "dopeiptv"
HOLDER_OTHER = "other"
#: One of the app's own other servers - the phone remote's, the remote
#: API's or this server's API's port (``avoided_ports``): a port stored for
#: the tuner before those were refused for it.
HOLDER_APP = "app"
#: Windows' WSAEADDRINUSE, whichever errno a Python there gives with it.
_WSAEADDRINUSE = 10048
#: The server's page holds no secret and opens with none in its address. A
#: browser without a session asks to be allowed (PageKeys.ask) and shows a
#: short code; the person allows the browser that shows it - in the window,
#: or with dopeiptvctl page - and that browser gets a session it keeps in
#: its tab's sessionStorage, its origin's alone (so this port's), and sends
#: in SESSION_HEADER: no cookie, which a browser would hand every port of
#: the computer.
#: ASK_S a code's time, ASKS_MAX waiting at once (one per address; this
#: computer's own browser beside them, never kept out by them),
#: ASK_RATE / ASK_BURST each address's asks and ASK_TOTAL_* every address's.
ASK_S = 120.0
ASKS_MAX = 4
GRANT_S = 30.0
CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"   # no 0/O, 1/I/L
CODE_LEN = 4
SESSION_S = 12 * 3600
SESSIONS_MAX = 16
SESSION_HEADER = "X-Dopeiptv-Session"
REQUEST_HEADER = "X-Dopeiptv-Request"
ASK_RATE, ASK_BURST = 1 / 20, 3.0
ASK_TOTAL_RATE, ASK_TOTAL_BURST = 0.2, 6.0
_REQUEST_FORM = re.compile(r"[A-Za-z0-9_-]{32}")
_SESSION_FORM = re.compile(r"[A-Za-z0-9_-]{43}")


@dataclass(frozen=True)
class Asking:
    """A browser waiting to be allowed: its *code*, the address it asks
    from (*who*), the seconds its code has left."""
    code: str
    who: str
    left: int
    #: The first browser of this computer to ask after the app opened the
    #: page (PageKeys.expect): the one the window's own question is about.
    opened: bool = False


def new_code() -> str:
    """A browser's short code: CODE_LEN characters from CODE_ALPHABET (no
    look-alikes), from ``secrets``."""
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LEN))


class PageKeys:
    """The browsers that ask for the page and the sessions they were given,
    in memory alone (a restart forgets them both). A request is 24 bytes
    from ``secrets``, held by the browser that asked; its code - what the
    person compares - lives ASK_S seconds, at most ASKS_MAX wait, one per
    address. A session is 32 bytes, for SESSION_S. Only their SHA-256 is
    kept; a denied or run-out request is gone; nothing of it is logged.
    *on_ask(who)* hears of each new request (the window asks, a server
    without one says it in the log - never its code)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.on_ask: Callable[[str], None] | None = None
        self._lock = threading.Lock()
        # hash -> [code, who, until, allowed, opened]
        self._asks: dict[str, list[Any]] = {}
        self._expect_until = 0.0
        self._sessions: dict[str, float] = {}

    @staticmethod
    def _key(value: str) -> str:
        import hashlib
        return hashlib.sha256(value.encode("ascii")).hexdigest()

    def _settle(self, now: float) -> None:
        for k in [k for k, a in self._asks.items() if a[2] <= now]:
            del self._asks[k]
        for k in [k for k, until in self._sessions.items() if until <= now]:
            del self._sessions[k]
        while len(self._sessions) > SESSIONS_MAX:
            del self._sessions[min(self._sessions, key=self._sessions.__getitem__)]

    def expect(self, seconds: float = ASK_S) -> None:
        """The app opens the page in a browser of this computer now: the
        first of this computer's browsers to ask within *seconds* is that
        one (``Asking.opened``) - it alone, and a later ask from this
        computer neither takes its place nor its mark. One marked before is
        an ordinary one again."""
        with self._lock:
            self._expect_until = self.clock() + seconds
            for a in self._asks.values():
                a[4] = False

    def ask(self, who: str, here: bool = False) -> tuple[str, str] | None:
        """A browser at *who* asks: (its request, its code) - the one before
        from that address gone -, None while ASKS_MAX others wait. Never
        None for this computer's own browser (*here*): devices at home that
        fill every place do not keep the person at the server out."""
        now = self.clock()
        with self._lock:
            self._settle(now)
            # The one the app opened stays: another program of this
            # computer that asks after it does not push it out.
            for k in [k for k, a in self._asks.items() if a[1] == who and not a[4]]:
                del self._asks[k]
            if len(self._asks) >= ASKS_MAX and not here:
                return None
            opened = here and now < self._expect_until
            if opened:
                self._expect_until = 0.0
            taken = {a[0] for a in self._asks.values()}
            code = new_code()
            while code in taken:
                code = new_code()
            request = secrets.token_urlsafe(24)
            self._asks[self._key(request)] = [code, who, now + ASK_S, False, opened]
        hear = self.on_ask
        if hear is not None:
            try:
                hear(who)
            except Exception as e:      # noqa: BLE001 - a listener never fails the ask
                log.debug("server: a browser's ask not heard: %s", e)
        return request, code

    def pending(self) -> list[Asking]:
        """The browsers waiting to be allowed, the oldest first."""
        now = self.clock()
        with self._lock:
            self._settle(now)
            return [Asking(a[0], a[1], max(0, int(a[2] - now)), bool(a[4]))
                    for a in self._asks.values() if not a[3]]

    def decide(self, code: Any, allow: bool) -> bool:
        """The person's answer for the browser showing *code*: allowed, it
        takes its session at its next look (within GRANT_S at least);
        denied, it is gone. False when none waits with that code."""
        if not isinstance(code, str) or len(code) != CODE_LEN:
            return False
        now = self.clock()
        with self._lock:
            self._settle(now)
            for k, a in self._asks.items():
                if not a[3] and a[0] == code:
                    if allow:
                        a[3], a[2] = True, max(a[2], now + GRANT_S)
                    else:
                        del self._asks[k]
                    return True
        return False

    def wait(self, request: Any) -> str | None:
        """A waiting browser looks again with its *request*: "" while it
        waits; once allowed, a new session (the request then gone); None
        for one denied, run out or never made."""
        if not isinstance(request, str) or not _REQUEST_FORM.fullmatch(request):
            return None
        now = self.clock()
        with self._lock:
            self._settle(now)
            k = self._key(request)
            a = self._asks.get(k)
            if a is None:
                return None
            if not a[3]:
                return ""
            del self._asks[k]
            session = secrets.token_urlsafe(32)
            self._sessions[self._key(session)] = now + SESSION_S
            self._settle(now)
        return session

    def session_ok(self, value: Any) -> bool:
        if not isinstance(value, str) or not _SESSION_FORM.fullmatch(value):
            return False
        now = self.clock()
        with self._lock:
            until = self._sessions.get(self._key(value))
            return until is not None and until > now


# -- the settings ------------------------------------------------------------------------

@dataclass
class Config:
    port: int = DEFAULT_PORT
    #: Channels at once; 0: what each account allows (else one).
    tuners: int = 0
    #: The sources served and in each the categories ([]: every one); empty:
    #: the active source, every category.
    sources: dict[str, list[str]] = field(default_factory=dict)
    token: str = ""
    #: The page's and its api's own (K_ADMIN); the playlist's token does not
    #: open them.
    admin: str = ""
    device_id: str = ""
    #: Channels for adults in the lineup and the share (``kept_out``); off,
    #: as a TV in a child's room has no profile or PIN.
    adult: bool = False
    #: Who may use the tuner without its token (K_OPEN): OPEN_OFF by default.
    open: str = OPEN_OFF
    #: OPEN_DEVICES: the addresses let in, as ip_address strings.
    open_hosts: tuple[str, ...] = ()
    #: /metrics (K_METRICS) and the Xtream output (K_XTREAM): off.
    metrics: bool = False
    xtream: bool = False
    #: The web player (K_WEB): off.
    web: bool = False
    #: What devices call the server (K_NAME, hdhr.own_name).
    name: str = hdhr.FRIENDLY_NAME
    #: The shared folders as a DLNA media server too (server_dlna.K_DLNA:
    #: off), and its device's UDN, made once it is on.
    dlna: bool = False
    dlna_uuid: str = ""
    #: The ports the tuner may not move to (``avoided_ports``), as the
    #: settings were read - what the page refuses.
    avoid: frozenset[int] = frozenset()


def parse_sources(raw: Any) -> dict[str, list[str]]:
    try:
        data = json.loads(raw) if isinstance(raw, str) and raw.strip() else {}
    except ValueError:
        data = {}
    out: dict[str, list[str]] = {}
    if isinstance(data, dict):
        for pid, cats in data.items():
            if isinstance(cats, list):
                out[str(pid)] = [str(c) for c in cats if str(c)]
    return out


def _int(value: Any, default: int, lo: int, hi: int) -> int:
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    return n if lo <= n <= hi else default


def read_flag(value: Any) -> bool:
    """A switch as QSettings hands it back (a bool, or "true"/"false")."""
    return value is True or str(value).strip().lower() in ("1", "true", "yes", "on")


def switch_on(settings: Any) -> bool:
    """Whether server mode's switch is on (K_ON), read without writing:
    once it is Home server's own (K_ON_MOVED), the switch alone; in a
    settings file from before, the switch while Nerd was on too - what ran
    then."""
    on = read_flag(settings.value(K_ON, False))
    if not on or read_flag(settings.value(K_ON_MOVED, False)):
        return on
    return read_flag(settings.value(K_NERD, False))


def settle_switch(settings: Any) -> bool:
    """Once, the first time the switch is read after it left Nerd: one left
    on while Nerd was off - a server that did not run - is turned off, so
    nothing starts that did not run before; one on with Nerd on stays on,
    and one off stays off. Then marked (K_ON_MOVED): from here on the
    switch alone decides, Nerd on or off. True when it turned one off."""
    if read_flag(settings.value(K_ON_MOVED, False)):
        return False
    gone = read_flag(settings.value(K_ON, False)) and not switch_on(settings)
    if gone:
        settings.setValue(K_ON, "false")
        log.info("home server: its switch, left on while Nerd was off, turned off "
                 "as it moved to Settings > Home server")
    settings.setValue(K_ON_MOVED, "true")
    return gone


def switched_on(settings: Any) -> bool:
    """Whether server mode is to run (the window's server_wanted, a standby
    server's network): the switch, settled first (``settle_switch``)."""
    settle_switch(settings)
    return read_flag(settings.value(K_ON, False))


def _plain_address(text: str) -> str | None:
    """*text* as an address is written in K_OPEN_HOSTS: an IPv4 address
    written as IPv6 (::ffff:192.168.1.7) as itself, a zone left out; None
    for no address. By ipv4_mapped, never by its string: Python 3.12.3 and
    older write that one ::ffff:c0a8:107."""
    try:
        ip = ipaddress.ip_address(str(text).split("%")[0])
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return str(ip.ipv4_mapped)
    return str(ip)


def parse_open_hosts(text: Any) -> tuple[list[str], list[str]]:
    """The devices let in by address (K_OPEN_HOSTS): one IPv4 or IPv6
    address per line or separated by commas or spaces - a home address, or
    this computer's own (a media server beside the app), at most
    OPEN_HOSTS_MAX. (the addresses, the parts refused)."""
    good: list[str] = []
    bad: list[str] = []
    for part in re.split(r"[\s,;]+", str(text or "")):
        part = part.strip().strip("[]")
        if not part:
            continue
        try:
            ip = ipaddress.ip_address(part.split("%")[0])
        except ValueError:
            bad.append(part[:64])
            continue
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped             # judged as itself: an older Python calls every one private
        if not (ip.is_private or ip.is_link_local or ip.is_loopback) or ip.is_unspecified \
                or ip.is_multicast:
            bad.append(part[:64])
            continue
        norm = str(ip)
        if norm not in good and len(good) < OPEN_HOSTS_MAX:
            good.append(norm)
    return good, bad


def open_mode(settings: Any, ran_before: bool = False) -> str:
    """Who may use the tuner without its token (K_OPEN). Never set before:
    every device on this computer's networks where server mode was already
    on - or, *ran_before*, had run (``dopeiptv --server`` needs no switch:
    its device id is there) - as it was until 1.6.9, so a media server set
    up then keeps its tuner; else nobody. Written, so it stays what it is."""
    mode = str(settings.value(K_OPEN, "") or "").strip().lower()
    if mode in OPEN_MODES:
        return mode
    mode = open_mode_of(settings, ran_before)
    settings.setValue(K_OPEN, mode)
    return mode


def open_mode_of(settings: Any, ran_before: bool = False) -> str:
    """open_mode without writing it: what the tuner is open to now, as a
    page that only shows it reads it."""
    mode = str(settings.value(K_OPEN, "") or "").strip().lower()
    if mode in OPEN_MODES:
        return mode
    was = read_flag(settings.value(K_ON, False)) or ran_before
    return OPEN_HOME if was else OPEN_OFF


def open_told(settings: Any) -> bool:
    """Whether the person was told the tuner is open to every device of
    this computer's networks and keeps it (K_OPEN_TOLD)."""
    return read_flag(settings.value(K_OPEN_TOLD, False))


def open_retold(settings: Any) -> bool:
    """Whether the person was told with the words after 1.7.3, or picked
    the mode in Settings since (K_OPEN_RETOLD)."""
    return read_flag(settings.value(K_OPEN_RETOLD, False))


def open_untold(settings: Any) -> bool:
    """Whether the tuner is open to every device of this computer's
    networks and the person has not been told so with the words after
    1.7.3 - what a server set up before 1.6.9 kept (``open_mode``), and
    what 1.6.9 to 1.7.3 set unasked when server mode was first turned on,
    told then as one from before 1.6.9: the window says so once, honestly,
    even to one told before (K_OPEN_RETOLD)."""
    return open_mode_of(settings) == OPEN_HOME and not open_retold(settings)


def closed_mode(seen: Iterable[str], kept: Any = "") -> tuple[str, str]:
    """(K_OPEN, K_OPEN_HOSTS) once the open tuner is closed: the devices
    that used it without the token (*seen*, this run) and those listed
    before (*kept*, K_OPEN_HOSTS) let in by their address alone
    (OPEN_DEVICES) - or, when none is known, nobody (OPEN_OFF): a device
    then takes the tuner's address with its token, or is let in by its
    address in Settings."""
    hosts, _bad = parse_open_hosts(" ".join([str(kept or ""), *map(str, seen)]))
    if not hosts:
        return OPEN_OFF, str(kept or "")
    return OPEN_DEVICES, ", ".join(hosts)


def exposure(mode: str, hosts: Iterable[str] = (), networks: Iterable[Any] = ()) -> tuple[str, dict]:
    """What the tuner is open to, in the person's words: (an i18n key, its
    values) - nobody without the token (*mode* OPEN_OFF), the devices
    listed (*hosts*), or every device of this computer's networks
    (*networks*, as they are read now)."""
    if mode == OPEN_HOME:
        nets = ", ".join(str(n) for n in networks)
        return ("srv_open_now_home", {"nets": nets}) if nets else ("srv_open_home_warn", {})
    if mode == OPEN_DEVICES:
        shown = ", ".join(hosts)
        return ("srv_open_now_devices", {"hosts": shown}) if shown else ("srv_open_hosts_none", {})
    return "srv_open_now_off", {}


def home_networks() -> list[Any]:
    """This computer's own home networks the open tuner answers (as
    home_net.LocalNetworks reads them), for the words that say so."""
    try:
        return [n for n in home_net.own_networks() if home_net.trusted(n)]
    except Exception:
        return []


def read_config(settings: Any) -> Config:
    """The server's settings; a token and a device id made the first time."""
    token = str(settings.value(K_TOKEN, "") or "").strip()
    if not token:
        token = secrets.token_urlsafe(24)
        settings.setValue(K_TOKEN, token)
    admin = str(settings.value(K_ADMIN, "") or "").strip()
    if not admin or admin == token:
        admin = secrets.token_urlsafe(24)
        settings.setValue(K_ADMIN, admin)
    device = str(settings.value(K_DEVICE, "") or "").strip().upper()
    if not hdhr.valid_device_id(device):
        device = hdhr.new_device_id()
        settings.setValue(K_DEVICE, device)
    dlna = server_dlna.is_on(settings)
    return Config(port=_int(settings.value(K_PORT, DEFAULT_PORT), DEFAULT_PORT, 1024, 65535),
                  tuners=_int(settings.value(K_TUNERS, 0), 0, 0, MAX_TUNERS),
                  sources=parse_sources(settings.value(K_SOURCES, "")),
                  token=token, admin=admin, device_id=device,
                  adult=read_flag(settings.value(K_ADULT, False)),
                  open=open_mode(settings),
                  open_hosts=tuple(parse_open_hosts(settings.value(K_OPEN_HOSTS, ""))[0]),
                  metrics=read_flag(settings.value(K_METRICS, False)),
                  xtream=read_flag(settings.value(K_XTREAM, False)),
                  web=read_flag(settings.value(K_WEB, False)),
                  name=hdhr.own_name(settings.value(K_NAME, "")),
                  dlna=dlna, dlna_uuid=server_dlna.uuid_of(settings) if dlna else "",
                  avoid=frozenset(avoided_ports(settings)))


class PortRefused(ValueError):
    """A port the server may not move to: its API's own, or another of the
    app's servers' (``refused_ports``). ``code`` for the page's words."""
    code = "port_refused"


def changes_from_page(body: dict, known: list[str], refused: Iterable[int] = (),
                      now: int = 0) -> dict[str, str]:
    """What the browser page asks to change, as settings - only what is
    valid (a port - never one of *refused* unless it is the port it has
    now, *now* -, a number of tuners, sources this app has, the server's
    name made plain by hdhr.own_name: the default stored as "")."""
    out: dict[str, str] = {}
    if "name" in body:
        if not isinstance(body.get("name"), str):
            raise ValueError('"name" is text')
        name = hdhr.own_name(body["name"])
        out[K_NAME] = "" if name == hdhr.FRIENDLY_NAME else name
    if "port" in body:
        port = _int(body.get("port"), -1, 1024, 65535)
        if port < 0:
            raise ValueError("the port is a number from 1024 to 65535")
        if port != now and port in set(refused):
            raise PortRefused("that port is the server's API's own or another of the app's "
                              "servers' - pick another")
        out[K_PORT] = str(port)
    if "tuners" in body:
        n = _int(body.get("tuners"), -1, 0, MAX_TUNERS)
        if n < 0:
            raise ValueError(f"the tuners are a number from 0 to {MAX_TUNERS}")
        out[K_TUNERS] = str(n)
    if "sources" in body:
        src = body.get("sources")
        if not isinstance(src, dict):
            raise ValueError('"sources" is {source id: [category ids]}')
        kept = {str(k): [str(c) for c in v][:5000] for k, v in src.items()
                if str(k) in known and isinstance(v, list)}
        out[K_SOURCES] = json.dumps(kept, sort_keys=True) if kept else ""
    if "adult" in body:
        if not isinstance(body.get("adult"), bool):
            raise ValueError('"adult" is true or false')
        out[K_ADULT] = "true" if body["adult"] else "false"
    for name, key in (("metrics", K_METRICS), ("xtream", K_XTREAM), ("web", K_WEB)):
        if name in body:
            if not isinstance(body.get(name), bool):
                raise ValueError(f'"{name}" is true or false')
            out[key] = "true" if body[name] else "false"
    return out


def launch_command() -> str:
    """The command that starts the server without a window, as this copy
    of the app runs."""
    import os

    from ..core import snap, standby
    appimage = standby.this_appimage()
    if appimage:
        return f'"{appimage}" --server'
    # The Snap's command is snapd's own (/snap/bin/dopeiptv): the file in
    # the snap is of one revision, and outside its sandbox.
    if snap.in_snap():
        return f"{snap.NAME} --server"
    # In the Flatpak, "dopeiptv" is the sandbox's own command, not one the
    # computer's shell or a systemd service has.
    flatpak = os.environ.get("FLATPAK_ID", "")
    if re.fullmatch(r"[A-Za-z0-9_.-]+", flatpak):
        return f"flatpak run {flatpak} --server"
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --server'
    import shutil
    if shutil.which("dopeiptv"):
        return "dopeiptv --server"
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return f'"{sys.executable}" "{os.path.join(root, "dopeiptv.py")}" --server'


def terminal_command(flag: str) -> str:
    """One of the terminal's commands that bring a source to a server
    without a window (dopeiptv/terminal.py: ``--pair``, ``--restore``), as
    this copy of the app runs - shown on the server's page while it has no
    source, never run from it."""
    return launch_command().rsplit(" --server", 1)[0] + " " + flag


#: What a container's runtime leaves at its root: Docker's, Podman's.
CONTAINER_MARKS = ("/.dockerenv", "/run/.containerenv")


def in_container() -> bool:
    """Whether this copy runs in a container (Docker, Podman)."""
    import os
    return any(os.path.exists(p) for p in CONTAINER_MARKS)


def ctl_command(rest: str) -> str:
    """dopeiptvctl with *rest* (``pair new``), as this copy of the app runs
    it - in a container ``docker exec dopeiptv dopeiptvctl`` (the image's
    command, run from the computer it is on; docs/DOCKER.md names the
    container so), else the installed command, else the app's own with
    ``--ctl``: shown on the server's page, never run from it. A demo
    server's (core/demo_folder.py) names its folder: ``--demo-folder``."""
    import os
    import shutil

    from ..core import demo_folder, snap, standby
    page = rest.split(" ", 1)[0] in ("page", "web")
    if demo_folder.ACTIVE is not None:
        rest = f"--demo-folder {demo_folder.shown(demo_folder.ACTIVE)} {rest}"
    if in_container():
        # page and web ask y/N in the terminal: -it gives it one.
        it = "-it " if page else ""
        return f"docker exec {it}dopeiptv dopeiptvctl {rest}"
    # An AppImage's, the Flatpak's or the Snap's own dopeiptvctl is no
    # command of the computer's shell: the app's own with --ctl there.
    if not standby.this_appimage() and not os.environ.get("FLATPAK_ID") \
            and not snap.in_snap() and shutil.which("dopeiptvctl"):
        return f"dopeiptvctl {rest}"
    return launch_command().rsplit(" --server", 1)[0] + " --ctl " + rest


_QUOTED = re.compile(r'"([^"]*)"')


def without_folders(command: str) -> str:
    """*command* (launch_command's, ctl_command's) with each program and
    file by its name alone: what a browser that has not been allowed yet is
    told - the folder the app runs from often holds the person's name
    (/home/<name>/...), and asking needs no token."""
    def name(m: "re.Match[str]") -> str:
        return m.group(1).replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    return _QUOTED.sub(name, command)


# -- what the server asks of the app -------------------------------------------------------

class Host(Protocol):
    def sources(self) -> list[dict]:
        """The household's sources, the active one first."""
    def filters(self, pid: str) -> tuple[set[str], set[str], dict[str, int]]:
        """(excluded category ids - hidden or locked -, channels hidden by
        hand, the channel numbers of the app's own) of source *pid*."""
    # And ``category_names(pid)`` where a host has it: the names given in the
    # app to *pid*'s live categories - a kids device's rule judges by them
    # too (``LineupChannel.adult``).
    def app_use(self, pid: str) -> tuple[int, list[str]]:
        """The app's own connections to *pid* now (player, recordings,
        multiview, casts) and the addresses they play."""
    def app_session(self, pid: str, sid: str) -> DvrSession | None:
        """The app's own buffer session of a channel, while it plays it."""
    def pool(self) -> DvrPool:
        """The rewind buffers' pool the restream reads from."""
    def save(self, changes: dict[str, str]) -> Config:
        """Settings the browser page changed, stored; the settings now."""
    def page(self) -> tuple[bytes, str]:
        """The browser page and its Content-Security-Policy."""
    # And, where a host has them: ``kind`` (HOLDER_WINDOW, HOLDER_HEADLESS:
    # what MARK says), ``guides_kept``, ``app_coming(pid, sid)`` (the
    # window's player is tuning to that channel on a buffer a device may
    # join that is not there yet - a join waits for it: core/restream's
    # APP_WAIT).


#: A stream id the host may name (home_server.app_playing).
_PLAYING_ID = re.compile(r"[0-9A-Za-z_.:-]{1,64}")
#: A media server that asked for the tuner without its token, told apart by
#: its User-Agent: a name from this list alone, never the words it sent
#: (``note_asking``) - one any device can claim, so the address is said too.
ASKER_LABELS = (("plex", "Plex"), ("jellyfin", "Jellyfin"), ("emby", "Emby"),
                ("channels", "Channels DVR"))
#: How many such devices are kept to be let in, and for how long.
ASKING_MAX = 8
ASKING_KEEP_S = 3600.0

@dataclass(frozen=True)
class LineupChannel:
    number: str
    name: str
    source: str
    stream: str
    epg_id: str = ""
    logo: str = ""
    group: str = ""
    #: Its category's id (source_load.NO_CATEGORY for none), whether the
    #: provider keeps an archive of it, and whether it is for adults (marked
    #: so, or in an adult category - in the lineup only with K_ADULT): what
    #: the API tells a device, and keeps from a kids device.
    category: str = ""
    archive: bool = False
    adult: bool = False
    #: Whether its source lists that category at all: one it does not name
    #: is no kids device's, as it is no kids profile's (``kids_lineup``).
    listed: bool = False


class HomeServer:
    def __init__(self, host: Host, config: Config, bind: str = "0.0.0.0",
                 discovery_port: int = hdhr.DISCOVER_PORT,
                 make_client: Callable[[dict], Any] | None = None,
                 guide_path: Callable[[str], str] | None = None) -> None:
        self.host, self.config = host, config
        self.bind = bind
        self.discovery_port = discovery_port
        self.port = config.port
        self._guide_path = guide_path
        self.share = Share(self.served, make_client=make_client, guide_path=guide_path)
        #: More sources whose guides are kept fresh than those served: the
        #: ones the server's recorder plans series recordings from
        #: (services/server_recorder.py); None: none.
        self.also_guides: Callable[[], list[dict]] | None = None
        #: The served sources' guides kept fresh; the window keeps its active
        #: source's itself (a host's ``guides_kept``).
        self.guides = GuideKeeper(self._guide_sources, self.share._client,
                                  kept=getattr(host, "guides_kept", None), guide_path=guide_path,
                                  settings=getattr(host, "settings", None)
                                  or getattr(getattr(host, "win", None), "settings", None))
        self.limiter = RateLimiter()
        #: How often one address may ask what needs no token.
        self.tuner_rate = RateLimiter(rate=TUNER_RATE, burst=TUNER_BURST)
        #: Who may use the endpoints that need no token.
        self.local = home_net.LocalNetworks()
        self._lineup: tuple[float, list[LineupChannel]] | None = None
        self._lineup_lock = threading.Lock()
        #: One lineup is made at a time (``lineup``), and how often it was
        #: thrown away: one begun before a change is not kept after it.
        self._lineup_making = threading.Lock()
        self._lineup_epoch = 0
        self._authed: set[str] = set()
        self._refused_names: set[str] = set()
        self._refused_addresses: set[str] = set()
        self._refused_lock = threading.Lock()
        #: The addresses that used the tuner without its token this run
        #: (``note_open_use``): who "Close it" keeps letting in.
        self._open_seen: dict[str, None] = {}
        #: Home devices the tuner turned down for want of its token, to be
        #: let in by address with a click (``note_asking``, ``let_in``):
        #: address -> (the name it goes by, when); those turned away this run.
        self._asking: dict[str, tuple[str, float]] = {}
        self._asked_no: set[str] = set()
        #: Told (address, name) of each new one - the window's card.
        self.on_tuner_ask: Any = None
        self.media_traffic = MediaTraffic()
        self.restream = Restreamer(host.pool, self.limit, self.total, others=self._others,
                                   app_session=host.app_session,
                                   app_coming=getattr(host, "app_coming", None),
                                   ingest_for=self._ingest_for,
                                   check=self._check, account_sources=self.account_sources,
                                   before_open=self._before_open)
        #: The films and episodes a media server's .strm files ask for
        #: (services/vod_serve.py): what the served sources' lists show.
        from .vod_serve import Catalogue
        self.vod = Catalogue(self._client_of, self._catalogue_filters,
                             lambda: self.config.adult)
        #: What the exports wrote (core/strm_served.Served), made on first use.
        self._strm_served: Any = None
        self._httpd: _Server | None = None
        self._thread: threading.Thread | None = None
        self._udp: hdhr.Responder | None = None
        #: A port change's new listener, bound before its answer went out
        #: and taken over by ``move`` a moment later (``prepare_move``).
        self._next: _Server | None = None
        #: Why prepare_move could not bind its port (said only where a
        #: change was stored all the same: ``save``).
        self._bind_error: OSError | None = None
        self._move_lock = threading.RLock()
        self.error = ""
        #: The last move found its port in use (port_taken).
        self.taken = False
        #: What MARK says in every answer.
        self.mark = str(getattr(host, "kind", "") or "server")
        #: Its API on its own port, TLS only (services/server_api.py): started
        #: by the host beside it, stopped with it; None while there is none.
        self.api: Any = None
        #: The browsers asking for the page and their sessions (PageKeys);
        #: without a window to ask, a new one is said in the log (no code).
        self.page_keys = PageKeys()
        self.page_keys.on_ask = self._asked_note
        #: The window's ear for a browser asking to watch in the web player
        #: (services/web_asks.py): *(who, browser)* on the server's thread;
        #: None - a server without a window - and the ask is said in the log.
        self.on_web_ask: Callable[[str, str], None] | None = None
        # This computer's own browser paced by its own bucket alone: never
        # by what every address at home asks together.
        self.ask_rate = RateLimiter(rate=ASK_RATE, burst=ASK_BURST, total_rate=ASK_TOTAL_RATE,
                                    total_burst=ASK_TOTAL_BURST, spare=home_gate.this_computer)
        #: The shared folders as a DLNA media server (services/server_dlna.py).
        self.dlna = server_dlna.Dlna(self)

    def refused_name(self, host: str | None) -> bool:
        """A tuner endpoint asked under a name that is not the home's
        (``tuner_host_ok``): logged once per name - a media server set up
        with that name otherwise loses its tuner with nothing said. True
        when it was logged."""
        name = (host or "").strip().lower()[:120]
        with self._refused_lock:
            if name in self._refused_names or len(self._refused_names) >= REFUSED_NAMES_MAX:
                return False
            self._refused_names.add(name)
        log.info("server: the tuner was asked as %r, not a home network's name, and refused - "
                 "a device asks it by this computer's address or a name under %s",
                 name, ", ".join(HOME_SUFFIXES))
        return True

    def refused_address(self, address: str) -> bool:
        """A tuner endpoint asked from an address outside this computer's own
        home networks (``home_net.LocalNetworks``): logged once per address,
        with how to let it in - a media server reaching the tuner over a VPN
        or Tailscale otherwise loses it with nothing said. True when logged."""
        who = (address or "").strip()[:64]
        with self._refused_lock:
            if who in self._refused_addresses or len(self._refused_addresses) >= REFUSED_NAMES_MAX:
                return False
            self._refused_addresses.add(who)
        if self.config.open == OPEN_HOME:
            log.info("server: the tuner refused %s - not on one of this computer's own home "
                     "networks (a VPN's, Tailscale's or a provider's shared range are not); to "
                     "let it in, add it under Home server > Other networks (VLANs)", who)
        else:
            log.info("server: the tuner refused %s without its token - give that device the "
                     "tuner's address with the token, or let it in under Nerd > Remote and "
                     "automation > Server mode", who)
        return True

    # -- on and off ---------------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._httpd is not None

    def start(self) -> None:
        """Listen; OSError when the port is taken (the caller says so)."""
        httpd = _Server((self.bind, self.config.port), _make_handler(self))
        self.port = httpd.server_address[1]
        self._httpd = httpd
        self._thread = threading.Thread(target=httpd.serve_forever, name="home-server",
                                        daemon=True)
        self._thread.start()
        if self.discovery_port:
            udp = hdhr.Responder(self._discovery_answer, self.discovery_port,
                                 allowed=self._may_discover)
            if udp.start():
                self._udp = udp
        self.dlna.apply()
        threading.Thread(target=self._learn_limits, name="home-server-limits",
                         daemon=True).start()
        self.guides.start()
        log.info("server: listening on port %d (%d tuner(s))", self.port, self.total())

    @property
    def moving_to(self) -> int | None:
        """The port a change moves the server to - bound already, taken
        over a moment after its answer -, None while none is on its way."""
        nxt = self._next
        return int(nxt.server_address[1]) if nxt is not None else None

    def prepare_move(self, port: int) -> bool:
        """Bind *port* now, so the answer to the change can say where the
        server listens and nothing else takes the port meanwhile; ``move``
        serves on it. False when it cannot be bound - the server stays
        where it is, and as it was (its ``error`` and ``taken`` are of the
        port it listens on: a change refused leaves them). The port it listens on already needs
        nothing, and lets go of a change on its way; a server that does
        not run binds nothing (its next start takes the port stored)."""
        with self._move_lock:
            if self._httpd is None:
                self._drop_next()
                return True
            nxt = self._next
            if nxt is not None and nxt.server_address[1] == port:
                return True
            if port == self.port and self._httpd is not None:
                self._drop_next()
                return True
            try:
                httpd = _Server((self.bind, port), _make_handler(self))
            except OSError as e:
                self._bind_error = e
                log.warning("server: cannot move to port %d (%s) - it stays on %d", port, e,
                            self.port)
                return False
            self._drop_next()
            self._next = httpd
            return True

    def cancel_move(self) -> None:
        """A change that was not stored after all: its new listener closed."""
        with self._move_lock:
            self._drop_next()

    def _drop_next(self) -> None:
        nxt, self._next = self._next, None
        if nxt is not None:
            nxt.server_close()

    def move_soon(self) -> None:
        """The move to the stored port a moment after this answer is out -
        the browser page's own answer goes out on the listener it leaves."""
        timer = threading.Timer(0.5, lambda: self.move(self.config.port))
        timer.daemon = True
        timer.start()

    def move(self, port: int) -> bool:
        """Listen on *port* from now on (the page or a device changed it):
        the listener ``prepare_move`` bound, else one bound now; the streams
        that play go on. A device is told (``settings.changed``) whether it
        moved or stayed - the port it listens on is in the settings."""
        moved = self._move(port)
        self.dlna.apply()
        api = self.api
        if moved is not None and api is not None:
            api.events.publish("settings.changed", {})
        return bool(moved) if moved is not None else True

    def _move(self, port: int) -> bool | None:
        """True moved, False it stays (cannot bind), None nothing to do."""
        with self._move_lock:
            nxt, self._next = self._next, None
            if self._httpd is None:
                # Stopped meanwhile (server mode off, the app closing): it
                # never starts listening again by itself.
                if nxt is not None:
                    nxt.server_close()
                return None
            if nxt is not None and nxt.server_address[1] != port:
                nxt.server_close()          # bound for a change since replaced
                nxt = None
            if port == self.port:
                if nxt is not None:
                    nxt.server_close()
                return None
            if nxt is None:
                try:
                    nxt = _Server((self.bind, port), _make_handler(self))
                except OSError as e:
                    self.error = f"{type(e).__name__}: {e}"
                    self.taken = port_taken(e)
                    log.warning("server: cannot move to port %d (%s) - it stays on %d", port, e,
                                self.port)
                    return False
            self.error, self.taken = "", False
            old, self._httpd = self._httpd, nxt
            self.port = nxt.server_address[1]
            self._thread = threading.Thread(target=nxt.serve_forever, name="home-server",
                                            daemon=True)
            self._thread.start()
        if old is not None:
            old.shutdown()
            old.server_close()
        log.info("server: moved to port %d", self.port)
        return True

    def stop(self) -> None:
        self.dlna.stop()
        api, self.api = self.api, None
        if api is not None:
            api.stop()
        self.guides.stop()
        self.restream.close()
        udp, self._udp = self._udp, None
        if udp is not None:
            udp.stop()
        with self._move_lock:       # a move on its way never swaps a listener in after this
            self._drop_next()
            httpd, self._httpd = self._httpd, None
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()
            log.info("server: stopped")

    # -- what it serves --------------------------------------------------------------------
    def served(self) -> list[dict]:
        """The sources served: those chosen, else the active one."""
        everything = [p for p in (self.host.sources() or []) if p.get("id") and p.get("kind") != "local"]
        chosen = self.config.sources
        if chosen:
            return [p for p in everything if str(p["id"]) in chosen]
        return everything[:1]

    def source(self, pid: str) -> dict | None:
        return next((p for p in self.served() if str(p["id"]) == pid), None)

    def _guide_sources(self) -> list[dict]:
        """The sources whose guides are kept fresh: those served, and those
        the recorder plans from (``also_guides``)."""
        out = list(self.served())
        more = self.also_guides
        if more is not None:
            try:
                seen = {str(p.get("id")) for p in out}
                out += [p for p in more() if str(p.get("id")) not in seen]
            except Exception as e:
                log.debug("server: the recorder's sources not read: %s", e)
        return out

    def allowed_categories(self, pl: dict) -> list[tuple[str, str]]:
        """(id, name) of the categories of *pl* that may be served at all."""
        from ..core.profiles import adult_category
        _rows, cats = self.share.channels(pl)
        excluded = self.host.filters(str(pl["id"]))[0]
        return [(cid, name) for cid, name in cats.items()
                if cid not in excluded and (self.config.adult or not adult_category(name))]

    def lineup(self) -> list[LineupChannel]:
        """Every channel served, numbered: the app's own numbers where it
        has them, else the source's; a number taken or missing gets the
        next one free after the highest. Made by one asker at a time: while
        one that ran out is made again the others have the one before, and
        with none they wait for it - every phone asking at once made one of
        its own, each another list to whatever is kept by it (the logos)."""
        def held(age: float = LINEUP_TTL) -> list[LineupChannel] | None:
            with self._lineup_lock:
                had = self._lineup
            return had[1] if had is not None and time.monotonic() - had[0] < age else None
        now = held()
        if now is not None:
            return now
        made = self._lineup_making.acquire(blocking=False)
        if not made:
            before = held(LINEUP_TTL + LINEUP_WAIT)
            if before is not None:
                return before
            made = self._lineup_making.acquire(timeout=LINEUP_WAIT)
        try:
            now = held()
            return now if now is not None else self._make_lineup()
        finally:
            if made:
                self._lineup_making.release()

    def lineup_held(self) -> list[LineupChannel] | None:
        """The lineup last made, whatever its age: nothing is asked."""
        with self._lineup_lock:
            return self._lineup[1] if self._lineup is not None else None

    def _make_lineup(self) -> list[LineupChannel]:
        with self._lineup_lock:
            epoch = self._lineup_epoch
        picked = [row for pl in self.served() for row in self._selected(pl)]
        taken: set[str] = set()
        top = max([int(n) for n, *_ in picked if n is not None] or [0])
        out: list[LineupChannel] = []
        for given, r, pid, group, given_name, listed in picked:
            num = given if given is not None and given not in taken else ""
            if not num:
                top += 1
                num = str(top)
            taken.add(num)
            out.append(self._channel_row(num, r, pid, group, given_name, listed))
        with self._lineup_lock:
            if self._lineup_epoch == epoch:
                self._lineup = (time.monotonic(), out)
        return out

    def cached_recording_names(self, names: set[str]) -> set[str]:
        """Which recorded channels still pass today's filters, without a provider request."""
        return {str(row["name"]).casefold() for pl in self.served()
                for _, row, *_ in self._selected(pl, recorded=names)}

    def _selected(self, pl: dict, stream: str = "", *,
                  recorded: set[str] | None = None) -> Iterator[tuple[str | None, dict, str, str, str, bool]]:
        """The same visibility rules for the tuner list and a single broadcast."""
        pid = str(pl["id"])
        try:
            rows, cats = (self.share.channels(pl) if recorded is None
                          else self.share.cached_channels(pl))
        except Exception as e:
            log.info("server: %s left out (%s)", pl.get("name"), e)
            return
        excluded, hidden, numbers = self.host.filters(pid)
        shown = self._category_names(pid)
        wanted = set(self.config.sources.get(pid) or [])
        for r in rows:
            if recorded is not None and str(r.get("name") or "").casefold() not in recorded:
                continue
            sid = str(r.get("stream_id"))
            if stream and stream != sid:
                continue
            cid = source_load.category_of(r)
            if kept_out(r, cats, excluded, hidden, adult=self.config.adult) or (wanted and cid not in wanted):
                continue
            own = numbers.get(sid)
            num = str(own if own is not None else (r.get("_num_own", r.get("num")) or "")).strip()
            yield (num if re.fullmatch(r"[0-9]{1,6}", num) else None, r, pid,
                   cats.get(cid, ""), shown.get(cid, ""), cid in cats)

    @staticmethod
    def _channel_row(num: str, r: dict, pid: str, group: str, given_name: str, listed: bool) -> LineupChannel:
        from ..core.profiles import adult_category, adult_item
        return LineupChannel(num, str(r.get("name") or num), pid, str(r.get("stream_id")),
                             str(r.get("epg_channel_id") or ""), public_logo(r.get("stream_icon")),
                             group, source_load.category_of(r),
                             str(r.get("tv_archive") or "").strip() in ("1", "true"),
                             adult_item(r) or adult_category(group, given_name), listed)

    def broadcast_channel(self, source: str, stream: str) -> LineupChannel | None:
        """A single live channel must not wait for unrelated sources. Use
        the tuner's assigned number if built, else the source's own number."""
        pl = self.source(source)
        if pl is None or not stream:
            return None
        with self._lineup_lock:
            held = self._lineup
        if held is not None and time.monotonic() - held[0] < LINEUP_TTL:
            ch = next((c for c in held[1] if c.source == source and c.stream == stream), None)
            if ch is not None:
                return ch
        row = next(self._selected(pl, stream), None)
        if row is None:
            return None
        num, r, pid, group, given_name, listed = row
        return self._channel_row(num or "", r, pid, group, given_name, listed)

    def channel(self, source: str, stream: str) -> LineupChannel | None:
        return next((c for c in self.lineup() if c.source == source and c.stream == stream), None)

    def by_number(self, number: str) -> LineupChannel | None:
        return next((c for c in self.lineup() if c.number == number), None)

    def _category_names(self, pid: str) -> dict[str, str]:
        """The names given in the app to *pid*'s live categories, where the
        host says them (``category_names``); {} for a host without them. Not
        read is not passed over - as ``filters``, it fails the lineup: a
        name that keeps a category from a kids device is never missed."""
        ask = getattr(self.host, "category_names", None)
        if not callable(ask):
            return {}
        got = ask(pid)
        return {str(k): str(v) for k, v in got.items()} if isinstance(got, dict) else {}

    @property
    def name(self) -> str:
        """What devices call the server: its admin's name for it, else
        FRIENDLY_NAME - in force as soon as it is saved."""
        return hdhr.own_name(self.config.name)

    def refresh(self, config: Config | None = None) -> None:
        """The settings or the sources changed: the lineup is made again."""
        if config is not None:
            self.config = config
        with self._lineup_lock:
            self._lineup = None
            self._lineup_epoch += 1
        self.dlna.apply()

    # -- tuners ------------------------------------------------------------------------------
    def _client_of(self, pid: str) -> Any:
        pl = self.source(pid)
        return self.share._client(pl) if pl is not None else None

    def known_limit(self, pid: str, *, fallback: int | None = None) -> int | None:
        """What the person set on the source's own page (a number, or
        connections.NO_LIMIT), else what the account (or the box) says it
        allows, when it says. A smaller explicit limit on an alias still
        caps the account even if that alias is not shared here."""
        pl = self.source(pid)
        own = connections.own_limit((pl or {}).get("options")) if pl is not None else None
        sources = self.host.sources() or []
        accounts = connections.accounts(sources)
        cap = connections.account_own_limit(sources, accounts, accounts.get(pid, pid))
        client = self._client_of(pid) if not own and pid in self._authed else None
        n = getattr(client, "max_connections", None)
        if not n:
            n = (getattr(client, "box_info", None) or {}).get("tuners") if client is not None else None
        try:
            known = int(n) if n else None
        except (TypeError, ValueError):
            known = None
        # A limit on another alias must never raise an unknown allowance.
        # When advertising tuners, apply the same conservative fallback
        # for No limit before capping it with a different source's number.
        limit = own or known or fallback
        if fallback is not None and limit is not None and limit >= connections.NO_LIMIT:
            limit = fallback
        return min(limit, cap) if limit and cap else limit

    def _tuner_limit(self, pid: str, fallback: int = 1) -> int:
        """known_limit() as the tuners offered take it: the person's No limit
        is no number of tuners - devices on the network (Plex, Jellyfin,
        Channels DVR) schedule recordings by themselves, so it offers what
        an account that says nothing does, and more only from the server
        card's Tuners."""
        return self.known_limit(pid, fallback=fallback) or fallback

    def account_sources(self, pid: str) -> set[str]:
        """Include unserved aliases too: a recording may use one."""
        accounts = connections.accounts(self.host.sources() or [])
        key = accounts.get(pid, pid)
        return {p for p, account in accounts.items() if account == key} or {pid}

    def limit(self, pid: str) -> int:
        # A manual tuner count limits the whole server. It can supply
        # a missing account limit, but cannot lift one the source knows.
        manual = self.config.tuners
        group = self.account_sources(pid)
        cap = min((self._tuner_limit(str(p["id"]), manual or 1) for p in self.served()
                   if str(p["id"]) in group), default=manual or 1)
        return min(cap, manual) if manual else cap

    def total(self) -> int:
        if self.config.tuners:
            return self.config.tuners
        accounts = set(connections.accounts(self.served()).values())
        return min(MAX_TUNERS, max(1, sum(self.limit(pid) for pid in accounts)))

    def auto_tuners(self) -> int:
        limits: dict[str, int] = {}
        for pid, account in connections.accounts(self.served()).items():
            # Conflicting limits for the same login: respect the lower one.
            limits[account] = min(limits.get(account, MAX_TUNERS), self._tuner_limit(pid))
        return min(MAX_TUNERS, max(1, sum(limits.values())))

    def _learn_limits(self) -> None:
        """(a thread of its own) What each served account allows: Xtream says
        it when signed in; a box when asked."""
        for pl in self.served():
            pid = str(pl["id"])
            try:
                client = self.share._client(pl)
                if isinstance(getattr(client, "box_info", None), dict):
                    if not client.box_info:
                        client.authenticate()       # a box says its tuners when asked
                elif hasattr(client, "account_info"):
                    info = client.account_info()
                    if getattr(client, "max_connections", None) is None and info:
                        client.max_connections = connections.limit_of(
                            (info or {}).get("user_info"))
            except Exception as e:
                log.debug("server: %s's limit not known (%s)", pl.get("name"), e)
            self._authed.add(pid)
        log.info("server: %d tuner(s) - %s", self.total(),
                 ", ".join(f"{p.get('name')}: "
                           f"{connections.shown_limit(self.limit(str(p['id']))) or 'no limit'}"
                           for p in self.served()) or "-")

    def _catalogue_filters(self, pid: str, mode: str) -> tuple[set[str], set[str]] | None:
        """What source *pid*'s films or series lists leave out (the host's
        ``catalogue_filters``), or None - a host that cannot say serves none."""
        ask = getattr(self.host, "catalogue_filters", None)
        if not callable(ask):
            return None
        try:
            return ask(pid, mode)
        except Exception as e:
            log.debug("server: what %s's lists leave out not known (%s)", pid, e)
            return None

    def strm_keys(self) -> dict[str, str] | None:
        """The .strm files' keys as kept - export id -> its key's hash
        (core/strm_served.py, the host's ``strm_keys``); none from a host
        that cannot say: no file opens anything. None when the host did
        not answer now (the window busy): no key is right or wrong then."""
        ask = getattr(self.host, "strm_keys", None)
        if not callable(ask):
            return {}
        try:
            got = ask()
        except Exception as e:
            log.debug("server: the .strm files' keys not read (%s)", type(e).__name__)
            return None
        return dict(got) if isinstance(got, dict) else {}

    def strm_wrote(self, export: str, pid: str, title: tuple[str, ...]) -> bool:
        """Whether export *export* wrote *title* of source *pid* - what the
        exports wrote read from the host's file (core/strm_served.Served,
        read again only once it changed); nothing from a host that cannot
        say where it is."""
        served = self._strm_served
        if served is None:
            from ..core import strm_served
            where = getattr(self.host, "strm_titles_path", None)
            try:
                path = str(where() or "") if callable(where) else ""
            except Exception:
                log.debug("server: where the exports' titles are not known", exc_info=True)
                return False
            if not path:
                return False
            served = self._strm_served = strm_served.Served(path)
        return served.wrote(export, pid, title)

    def forget_strm(self) -> None:
        """Server mode's page's "Forget the .strm files' key" (the host's)."""
        forget = getattr(self.host, "forget_strm", None)
        if callable(forget):
            forget()

    def _others(self, pid: str) -> int:
        """Connections to *pid* that are not the server's: the app's own.
        What a provider says is in use is not counted (core/connections.py:
        it is too often wrong)."""
        return self.host.app_use(pid)[0]

    def _before_open(self, pid: str) -> None:
        """A connection of the server's own is about to open to *pid*: a
        host that has something that gives way to it (the window's
        download) lets it go first (its ``before_open``)."""
        fn = getattr(self.host, "before_open", None)
        if callable(fn):
            fn(pid)

    def app_playing(self, pid: str) -> list[dict[str, Any]]:
        """The live channels of *pid* the app itself plays now - its window's
        player - as its host says: [{"stream", "private"}], at most a few;
        [] for a host that does not say (``--server``) or one that fails."""
        fn = getattr(self.host, "app_playing", None)
        if not callable(fn):
            return []
        try:
            got = fn(pid)
        except Exception:  # noqa: BLE001 - never in the way of an answer
            return []
        out: list[dict[str, Any]] = []
        for e in got if isinstance(got, list) else []:
            sid = str(e.get("stream") or "") if isinstance(e, dict) else ""
            if _PLAYING_ID.fullmatch(sid):
                out.append({"stream": sid, "private": e.get("private") is not False})
        return out[:4]

    # -- the window, from a paired app (services/server_host.py) ------------------------------
    def host_now(self) -> Any:
        """What the window plays, as its host says (``host_now``): None for
        a host without one (``--server``)."""
        fn = getattr(self.host, "host_now", None)
        return fn() if callable(fn) else None

    def host_title(self, title: Any, answers: Any, expected: dict | None = None) -> Any:
        fn = getattr(self.host, "host_title", None)
        return fn(title, answers, expected) if callable(fn) else None

    def host_play(self, source: str, stream: str, answers: Any, expected: dict | None = None) -> Any:
        """Channel *stream* of *source* played in the window through its own
        path, with the app's *answers* to its questions: what the window
        said ({"ok", "ask"?, "note"?}, {"other_source": True}); None for a
        host without a window."""
        fn = getattr(self.host, "host_play", None)
        return fn(source, stream, answers, expected) if callable(fn) else None

    def host_seek(self, ident: str, seconds: float) -> Any:
        """The film or episode the window plays from buffer *ident* moved to
        *seconds*, as its own seek bar moves it: True, False when it no
        longer plays that buffer, None for a host without a window."""
        fn = getattr(self.host, "host_seek", None)
        return (fn(ident, seconds) is True) if callable(fn) else None

    def host_stop(self, expected: str = "") -> bool:
        """What the window plays stopped, as its Stop does: False for a host
        without a window."""
        fn = getattr(self.host, "host_stop", None)
        if not callable(fn):
            return False
        if expected:
            return fn(expected) is True
        fn()
        return True

    def _ingest_for(self, pid: str) -> Any:
        """Each channel opened with its own source's options (user agent,
        headers, proxy, route) - not the window's active source's."""
        pl = self.source(pid)
        return self._ingest_of(pl) if pl is not None else None

    def _ingest_of(self, pl: dict) -> Any:
        """The buffer's connection for a channel of source *pl* - served or
        not: a recording's (services/server_recorder.py)."""
        from ..core import own_convert
        from ..core.dvr_ingest import Ingest, opener_for
        src = dict(pl.get("options") or {}, _kind=pl.get("kind") or "xtream",
                   _server=str(pl.get("server") or ""))
        opener = opener_for(src)

        def factory(url: str, store: Any) -> Ingest:
            if multicast.group_of(url) is not None:
                return Ingest(url, store, opener=multicast.open_group)
            if is_hls(url):
                return Ingest(url, store, opener=own_opener(src))
            return Ingest(url, store, opener=opener,
                          list_opener=own_opener(src) if own_convert.available() else None)
        return factory

    def _check(self, pid: str, sid: str, url: str, server_urls: list[str]) -> Busy | None:
        """Before a new connection: the VPN guard, and a box's tuners (an
        Enigma2 box: would it cut off a recording or what its TV shows?)."""
        try:
            from ..core import nerd, own_convert, tuners
            pl = self.source(pid) or {}
            if nerd.blocks_stream(url, pl.get("kind")):
                return Busy(VPN, "no VPN up (Nerd's VPN guard)")
            if is_hls(url) and not own_convert.available():
                return Busy(NO_DATA, "an adaptive (HLS) channel needs the app's own player to be "
                            "restreamed")
            from ..core import decrypt_here, stream_extras
            extras = stream_extras.of(url)
            if extras is not None and extras.encrypted and not decrypt_here.ready(url):
                # Its bytes as they come would be noise to every device: the
                # app's own player decrypts it, with its keys at hand.
                return Busy(NO_DATA, "an encrypted channel is restreamed only once the app "
                            "can decrypt it")
            scheme = urlsplit(url).scheme.lower()
            if scheme not in ("http", "https") and multicast.group_of(url) is None:
                # A SAT>IP server's RTSP, a unicast udp:// - which the
                # buffer's connection cannot read: said now, not after five
                # tries and some sixteen seconds.
                return Busy(NO_DATA, f"a {scheme or 'local'} address is not restreamed, "
                            "only HTTP or a multicast group")
            client = self._client_of(pid)
            key = tuners.stream_key(url)
            if client is None or key is None or not hasattr(client, "tuner_state"):
                return None
            state = client.tuner_state()
            app_urls = self.host.app_use(pid)[1]
            own = [tuners.Tune("server", "", tuners.stream_key(u)) for u in server_urls]
            own += [tuners.Tune("player", "", tuners.stream_key(u)) for u in app_urls]
            v = tuners.verdict(state, key, [t for t in own if t.key])
            if v is not None and v.kind == tuners.CUTS:
                return Busy(BOX, "it would cut off a recording or what the box's TV shows")
        except Exception as e:
            log.debug("server: the box not asked (%s)", e)
        return None

    # -- the addresses -----------------------------------------------------------------------
    def base(self, host_header: str | None = None, client: str = "") -> str:
        """The server's address as *client* reaches it: under the name it
        asked by when that is a home network's (home_net.host_for_addresses),
        else by this computer's address on the way to it - never under
        whatever Host a request carries, since the playlist's addresses made
        from it hold the token."""
        named = home_net.host_for_addresses(host_header)
        if named:
            return f"http://{named}"
        ip = hdhr.address_towards(client) if client else (lan_addresses() or ["127.0.0.1"])[0]
        return f"http://{ip}:{self.port}"

    def for_others(self, base: str) -> str:
        """*base* as another device is given it: the page opened on this
        computer by loopback names this computer's address on the home
        network instead - a player told 127.0.0.1 looks on itself."""
        if (urlsplit(base).hostname or "").lower() in ("localhost", "127.0.0.1", "::1"):
            lan = lan_addresses()
            if lan:
                return f"http://{lan[0]}:{self.port}"
        return base

    def _asked_note(self, who: str) -> None:
        log.info("server: a browser at %s asks to open the page - allowed in dopeIPTV's window, "
                 "or with: %s", who, ctl_command("page"))

    def tuner_address(self, base: str) -> str:
        """The tuner's address for a media server: under its token unless
        devices are let in without it (K_OPEN)."""
        if self.config.open == OPEN_OFF:
            return f"{base}/t/{self.config.token}"
        return base

    def addresses(self, base: str) -> dict[str, str]:
        """What devices are given - the tuner, the playlist, the guide; never
        the page's admin token (it asks for a session of its own: PageKeys)."""
        q = f"?token={quote(self.config.token)}"
        return {"tuner": self.tuner_address(base), "tuner_tokened": f"{base}/t/{self.config.token}",
                "playlist": f"{base}/playlist.m3u{q}", "guide": f"{base}/xmltv.xml{q}"}

    def open_to(self, ip: str, own: str = "") -> bool:
        """May *ip* use the tuner without its token (K_OPEN)? Nobody by
        default; the devices listed; or, as before 1.6.9, every device on
        this computer's own networks."""
        mode = self.config.open
        if mode == OPEN_HOME:
            return self.local.allows(ip, own)
        if mode == OPEN_DEVICES:
            norm = _plain_address(ip)
            return norm is not None and norm in self.config.open_hosts
        return False

    def note_open_use(self, ip: str) -> None:
        """*ip* used the tuner without its token (it was let in): kept for
        this run, at most OPEN_HOSTS_MAX, as K_OPEN_HOSTS would hold it."""
        norm = _plain_address(ip)
        if norm is None:
            return
        with self._refused_lock:
            if norm not in self._open_seen and len(self._open_seen) < OPEN_HOSTS_MAX:
                self._open_seen[norm] = None

    def note_asking(self, ip: str, agent: str = "") -> bool:
        """A home device asked for the tuner without its token and was
        turned down: kept to be let in by address, under the name its
        User-Agent gives from ASKER_LABELS (else none) - never while every
        home device is let in anyway, nor an address of the internet or one
        turned away this run. True for a new one (told to ``on_tuner_ask``)."""
        norm = _plain_address(ip)
        if norm is None or self.config.open == OPEN_HOME or not parse_open_hosts(norm)[0]:
            return False
        low = str(agent or "")[:256].lower()
        name = next((n for k, n in ASKER_LABELS if k in low), "")
        now = time.monotonic()
        with self._refused_lock:
            for k in [k for k, (_n, t) in self._asking.items() if now - t > ASKING_KEEP_S]:
                del self._asking[k]
            if norm in self._asked_no or norm in self._asking \
                    or len(self._asking) >= ASKING_MAX:
                return False
            self._asking[norm] = (name, now)
        tell = self.on_tuner_ask
        if callable(tell):
            try:
                tell(norm, name)
            except Exception:  # noqa: BLE001 - never in the way of the answer
                pass
        return True

    def asking(self) -> list[dict[str, str]]:
        """The home devices waiting to be let in: [{"address", "player"}]."""
        now = time.monotonic()
        with self._refused_lock:
            return [{"address": a, "player": n} for a, (n, t) in self._asking.items()
                    if now - t <= ASKING_KEEP_S]

    def let_in(self, address: str) -> bool:
        """The device at *address* - one that asked (``asking``), never any
        other - let in without the tuner's token from now on: added to the
        devices let in (K_OPEN_HOSTS, K_OPEN = OPEN_DEVICES), the rest as
        it was. False for an address that did not ask, or no room."""
        norm = _plain_address(address)
        with self._refused_lock:
            if norm is None or norm not in self._asking:
                return False
            del self._asking[norm]
        if self.config.open == OPEN_HOME:
            return True                     # every home device is let in already
        hosts = [h for h in self.config.open_hosts if h != norm]
        if len(hosts) >= OPEN_HOSTS_MAX:
            return False
        self.save({K_OPEN: OPEN_DEVICES, K_OPEN_HOSTS: "\n".join([*hosts, norm])})
        log.info("server: %s let in to the tuner without its token, as asked", norm)
        return True

    def turn_away(self, address: str) -> None:
        """The device at *address* not let in: not asked about again this run."""
        norm = _plain_address(address)
        if norm is None:
            return
        with self._refused_lock:
            self._asking.pop(norm, None)
            if len(self._asked_no) < REFUSED_NAMES_MAX:
                self._asked_no.add(norm)

    def open_seen(self) -> list[str]:
        """The addresses that used the tuner without its token this run."""
        with self._refused_lock:
            return list(self._open_seen)

    def _may_discover(self, ip: str) -> bool:
        # The UDP search gets the tuner's address without its token: only
        # for a device that may use it so.
        return self.open_to(ip)

    def _discovery_answer(self, ip: str) -> tuple[str, int, str] | None:
        if not self.running:
            return None
        return self.config.device_id, self.total(), f"http://{hdhr.address_towards(ip)}:{self.port}"

    # -- what it says ---------------------------------------------------------------------------
    def _on_now(self, chans: list[dict[str, Any]]) -> None:
        """Each channel watched - never a private one - its number and what
        is on now from the guide's copy on disk (never a download), for the
        page's cards."""
        api = self.api
        if api is None or not chans:
            return
        from .server_xtream import Programmes
        progs = Programmes.shared(self, self._guide_path)
        try:
            by = {(c.source, c.stream): c for c in self.lineup()}
        except Exception:  # noqa: BLE001 - the cards stand without it
            return
        now = time.time()
        for ch in chans:
            lc = None if ch.get("private") else by.get((str(ch.get("source")), str(ch.get("stream"))))
            if lc is None:
                continue
            ch["number"] = lc.number
            try:
                _state, rows = progs.read(lc.source, lc, now, 1)
            except Exception:  # noqa: BLE001
                continue
            on = [r for r in rows if r[0] <= now < r[1]]
            if on:
                a, b, title, _desc = on[0]
                ch["now"] = {"title": title, "start": a, "stop": b}

    def status(self, base: str) -> dict[str, Any]:
        st = self.restream.status()
        st["sent_bytes"] = self.media_traffic.sent()
        st["readers"] = self.media_traffic.readers()
        shelf = getattr(self.api, "library", None)
        if shelf is not None and shelf.on:
            st["library"] = shelf.summary()
        # A channel served from the player uses one tuner, however many
        # clients join it. The pool excludes it from its own connections.
        st["in_use"] += sum(1 for ch in st["channels"] if ch["shared"])
        names = {str(p["id"]): str(p.get("name") or "") for p in self.served()}
        for ch in st["channels"]:
            ch["source_name"] = names.get(ch["source"], "")
        self._on_now(st["channels"])
        base = self.for_others(base)
        st["addresses"] = self.addresses(base)
        # What a media server is given to type by hand (Plex's "enter its
        # network address"): the tuner's host and port, no scheme.
        st["addresses"]["plex"] = urlsplit(base).netloc
        # The home devices the tuner turned down for want of its token,
        # each to be let in by address with a click (``let_in``).
        st["asking"] = self.asking()
        # What the server records (a host with a recorder: dopeiptv --server).
        recordings = getattr(self.host, "recordings", None)
        if callable(recordings):
            try:
                got = recordings()
                if got is not None:
                    st["recordings"] = got
            except Exception as e:
                log.debug("server: the recordings not said: %s", e)
        # Connection settings from sync that wait for a person (a host that
        # syncs by itself: dopeiptv --server), and how to look at them.
        waiting = getattr(self.host, "sync_waiting", None)
        if callable(waiting):
            try:
                n = int(waiting())
            except Exception as e:
                log.debug("server: what sync holds back not said: %s", e)
                n = 0
            if n > 0:
                st["sync_held"] = {"n": n, "command": terminal_command("--sync-review")}
        return st

    def settings_view(self) -> dict[str, Any]:
        chosen = self.config.sources
        everything = [p for p in (self.host.sources() or []) if p.get("id") and p.get("kind") != "local"]
        served = {str(p["id"]) for p in self.served()}
        return {"port": self.port, "tuners": self.config.tuners, "auto_tuners": self.auto_tuners(),
                "name": self.name, "adult": self.config.adult, "command": launch_command(),
                "metrics": self.config.metrics, "xtream": self.config.xtream,
                "web": self.config.web,
                # How a source comes in from a terminal, said while there is none.
                "add": {"pair": terminal_command("--pair"),
                        "restore": terminal_command("--restore")},
                # A source without a name is told by its address - without
                # the login an M3U's address carries in it.
                "sources": [{"id": str(p["id"]),
                             "name": str(p.get("name") or redact_url(p.get("server") or "")),
                             "kind": str(p.get("kind") or "xtream"), "served": str(p["id"]) in served,
                             "categories": (chosen.get(str(p["id"])) or None)} for p in everything]}

    def m3u(self, base: str) -> str:
        q = f"?token={quote(self.config.token)}"
        out = [f'#EXTM3U url-tvg="{base}/xmltv.xml{q}" x-tvg-url="{base}/xmltv.xml{q}"']
        for ch in self.lineup():
            name = _attr(ch.name)
            attrs = [f'tvg-id="{_attr(ch.number)}"', f'tvg-name="{name}"', f'tvg-chno="{_attr(ch.number)}"']
            if ch.logo:
                attrs.append(f'tvg-logo="{_attr(ch.logo)}"')
            if ch.group:
                attrs.append(f'group-title="{_attr(ch.group)}"')
            out.append(f"#EXTINF:-1 {' '.join(attrs)},{name}")
            out.append(f"{base}/stream/{quote(ch.source, safe='')}/{quote(ch.stream, safe='')}{q}")
        return "\n".join(out) + "\n"

    def guide(self) -> Iterator[bytes]:
        if self._guide_path is None:
            from ..providers.epg import epg_cache_path
            self._guide_path = epg_cache_path
        chans = [{"number": c.number, "name": c.name, "source": c.source, "epg_id": c.epg_id,
                  "logo": c.logo} for c in self.lineup()]
        guides = [(str(p["id"]), self._guide_path(str(p["id"]))) for p in self.served()]
        return lineup_guide(guides, chans)

    def stream_url(self, ch: LineupChannel) -> str:
        pl = self.source(ch.source)
        if pl is None:
            return ""
        return str(self.share._client(pl).live_url(ch.stream, "ts") or "")

    def save(self, changes: dict[str, str]) -> None:
        """What the browser page or a device changed: stored by the app, in
        force here - a new port bound now (``prepare_move``, unless the
        caller did) and served on once this answer is out; back to the port
        it listens on, a move on its way let go."""
        cfg = self.host.save(changes)
        self.refresh(cfg)
        if K_PORT in changes:
            if cfg.port == self.port:
                self.cancel_move()
            elif self.prepare_move(cfg.port):
                self.move_soon()
            else:
                # Stored and not bound (a caller that did not bind it
                # first): said where the server stands, as a failed start is.
                e = self._bind_error
                self.error = f"{type(e).__name__}: {e}" if e is not None else "cannot bind"
                self.taken = port_taken(e) if e is not None else False
        api = self.api
        if api is not None and changes:
            api.events.publish("settings.changed", {})


def _attr(value: Any) -> str:
    return re.sub(r"[\s\"]+", " ", str(value or "")).strip()


#: The name endings a home network's own names have (core/home_net.py).
HOME_SUFFIXES = home_net.HOME_SUFFIXES
#: Refused names logged (``refused_name``), so a flood of them stays small.
REFUSED_NAMES_MAX = 64


def tuner_host_ok(host: str | None) -> bool:
    """Whether the ``Host`` a tuner endpoint was asked under is a name of
    the home network: none (an HTTP/1.0 client), an IP address, localhost,
    this computer's own name, a name without a dot, or a home suffix
    (home_net.home_host). The tuner's endpoints need no token, so a web
    page whose own name a DNS rebinding pointed at this computer must not
    reach them: its Host is its own public name. Plex, Jellyfin, Channels
    and the rest ask by address."""
    return home_gate.host_ok(host)


# The gate's (core/home_gate.py), by the names the tests reach them by.
_loopback = home_gate.this_computer
_own = home_gate.own_address


class _Server(ConnectionLimitMixin, ExclusiveBindMixin, ThreadingHTTPServer):
    request_queue_size = ACCEPT_QUEUE
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, BrokenPipeError, TimeoutError,
                            ConnectionAbortedError)):
            return
        log.info("server: a request failed (%s)", exc)


def _make_handler(server: HomeServer) -> type[BaseHTTPRequestHandler]:
    class Handler(IdleTimeoutMixin, BaseHTTPRequestHandler):
        media_traffic = server.media_traffic
        server_version = "dopeIPTV"
        sys_version = ""
        protocol_version = "HTTP/1.0"

        def log_message(self, fmt, *args):     # noqa: A003 - stdlib hook
            pass

        # -- answers -----------------------------------------------------------
        def _send(self, code: int, body: bytes, ctype: str,
                  extra: dict[str, str] | None = None) -> None:
            # The answer has its time too (ANSWER_TIMEOUT): a client that
            # asked and then reads nothing no longer holds it for good.
            self._idle_limit(ANSWER_TIMEOUT)
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in {**SAFE_HEADERS, MARK: server.mark, **(extra or {})}.items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, code: int, obj: Any) -> None:
            self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")

        def _text(self, code: int, text: str, extra: dict[str, str] | None = None) -> None:
            self._send(code, (text + "\n").encode("utf-8"), "text/plain; charset=utf-8", extra)

        # -- the request ---------------------------------------------------------
        def _authorized(self, given: str, admin: bool = False) -> bool:
            """*given* opens what is asked: the page and its api/ only with
            the admin token; the playlist, the guide and the streams with
            either."""
            cfg = server.config
            return home_gate.token_ok(given, *([cfg.admin or cfg.token] if admin
                                              else [cfg.token, cfg.admin]))

        def _base(self) -> str:
            return server.base(self.headers.get("Host"), str(self.client_address[0]))

        def _same_site(self) -> bool:
            """Asked under a name of the home (no DNS rebinding) and not by
            a web page of another site - what the page's own requests are
            taken only with."""
            host = self.headers.get("Host")
            return home_gate.host_ok(host) and not cross_site(self.headers, host)

        def _session(self) -> bool:
            """The page's session, in a header of its own (SESSION_HEADER: a
            web page of another origin cannot send it without a preflight,
            which this server never grants), while it is good - only under
            a home name and not for a web page of another site."""
            value = (self.headers.get(SESSION_HEADER) or "").strip()
            return bool(value) and self._same_site() and server.page_keys.session_ok(value)

        def _page_ask(self) -> None:
            """``POST api/page/ask``: a browser with no session asks to be
            allowed - its request and the code it shows."""
            who = str(self.client_address[0])
            if not self._same_site():
                self._json(403, {"error": "not for a web page"})
                return
            if not server.ask_rate.allow(who):
                self._send(429, b'{"error": "asked too often"}', "application/json",
                           {"Retry-After": "60"})
                return
            got = server.page_keys.ask(who, here=self._here())
            if got is None:
                self._send(503, b'{"error": "too many browsers wait"}', "application/json",
                           {"Retry-After": "60"})
                return
            # The command whole only for this computer's own browser: it
            # names the folder the app runs from, and this needs no token.
            command = ctl_command("page")
            self._json(200, {"request": got[0], "code": got[1], "seconds": int(ASK_S),
                             "command": command if self._here() else without_folders(command)})

        def _page_wait(self) -> None:
            """``GET api/page/wait``: the asking browser, by its request
            (REQUEST_HEADER), looks again - waiting, its session, or gone."""
            if not self._same_site():
                self._json(403, {"error": "not for a web page"})
                return
            got = server.page_keys.wait((self.headers.get(REQUEST_HEADER) or "").strip())
            if got is None:
                self._json(410, {"error": "not allowed, or its code ran out"})
            elif not got:
                self._json(200, {"state": "waiting"})
            else:
                # In the answer alone (no-store): the page keeps it in its
                # tab's sessionStorage - this port's, no other's.
                self._json(200, {"state": "allowed", "session": got})

        def _handle(self, method: str) -> None:
            who = str(self.client_address[0])
            if not home_gate.at_home(who, _own(self)):
                self._text(403, "only the home network")
                return
            lim = server.limiter
            try:
                parts = urlsplit(self.path)
            except ValueError:
                # "http://[x/": no address at all. Answered, not raised out
                # of the request - a line in the log for each one asked.
                self._text(400, "not an address")
                return
            path = parts.path.rstrip("/") or "/"
            query = parse_qs(parts.query, keep_blank_values=False)
            reading = method in ("GET", "HEAD")
            try:
                if path == "/dlna" or path.startswith("/dlna/"):
                    # The shared folders for a TV's own media app: no token
                    # (a DLNA client carries none) - the tuner's door alone.
                    server.dlna.handle(self, method, path, who)
                    return
                cast = _CAST.match(path)
                if cast:
                    self._cast(cast.group(1), method, who)
                    return
                tokened = _TOKENED.match(path)
                if tokened:
                    # The tuner under its token: what a media server is
                    # given unless devices are let in without it.
                    inner = tokened.group(2) or "/discover.json"
                    if not (inner in HDHR_PATHS or _AUTO.match(inner)):
                        self._text(404, "not found")
                        return
                    if lim.blocked(who):
                        self._text(429, "too many wrong tokens - try again later",
                                   {"Retry-After": "60"})
                        return
                    if cross_site(self.headers):
                        self._text(403, "not for a web page")
                        return
                    if not home_gate.token_ok(tokened.group(1), server.config.token):
                        home_gate.wrong_token(lim, who, self.headers, here=_loopback(who),
                                              said="server: an address on the network kept "
                                                   "guessing the tuner's token")
                        time.sleep(0.25)
                        self._text(401, "the tuner's address has the wrong token")
                        return
                    self._hdhomerun(inner, method, f"{self._base()}/t/{server.config.token}")
                    return
                if path in HDHR_PATHS or _AUTO.match(path):
                    # No token here, so no lock-out either: a shut-out
                    # address still has its tuner.
                    if not server.open_to(who, _own(self)):
                        # No token here: only the devices let in without it
                        # (Settings > Nerd > Remote and automation).
                        server.refused_address(who)
                        server.note_asking(who, self.headers.get("User-Agent") or "")
                        if server.config.open == OPEN_HOME:
                            self._text(403, "only this computer's own network")
                        else:
                            self._text(401, "the tuner's address needs its token (dopeIPTV > "
                                            "Settings > Nerd > Remote and automation)")
                        return
                    if cross_site(self.headers):
                        # A web page in a browser here (an <img>, a fetch)
                        # would open the provider's connection; no tuner
                        # client sends an Origin or Sec-Fetch-Site.
                        self._text(403, "not for a web page")
                        return
                    if not tuner_host_ok(self.headers.get("Host")):
                        # Not a home name: a web page's own, rebound here.
                        server.refused_name(self.headers.get("Host"))
                        self._text(403, "ask the tuner by this computer's address")
                        return
                    if not server.tuner_rate.allow(who):
                        # No token to get wrong here: how often it asks
                        # is all there is to hold an address to.
                        self._text(429, "asked too often - try again in a moment",
                                   {"Retry-After": "5"})
                        return
                    server.note_open_use(who)
                    self._hdhomerun(path, method, self._base())
                    return
                if lim.blocked(who):
                    self._text(429, "too many wrong tokens - try again later", {"Retry-After": "60"})
                    return
                if path == "/metrics":
                    # Prometheus with a metrics token (services/server_metrics.py).
                    from .server_metrics import serve as serve_metrics
                    serve_metrics(self, server, method, who)
                    return
                from .server_xtream import is_xtream
                if is_xtream(parts.path):
                    # Third-party players with an Xtream login of their own
                    # (services/server_xtream.py).
                    from .server_xtream import serve as serve_xtream
                    serve_xtream(self, server, parts.path, method, parts.query, who)
                    return
                from .web_player import wanted as wanted_by_web
                if wanted_by_web(parts.path):
                    # The web player: a browser paired with a code
                    # (services/web_player.py).
                    from .web_player import serve as serve_web
                    serve_web(self, server, method, who)
                    return
                if path.startswith("/rest/"):
                    # Music apps with an API key of their own - the Subsonic
                    # API (services/server_subsonic.py).
                    from .server_subsonic import serve as serve_subsonic
                    serve_subsonic(self, server, path, method, parts.query, who)
                    return
                if path == "/" and reading:
                    # The page holds no secret: it asks for its session
                    # itself (PageKeys), or takes the token in its address.
                    html, csp = server.host.page()
                    self._send(200, html, "text/html; charset=utf-8",
                               {"Content-Security-Policy": csp})
                    return
                if path == "/api/page/ask" and method == "POST":
                    self._page_ask()
                    return
                if path == "/api/page/wait" and method == "GET":
                    self._page_wait()
                    return
                given = home_gate.given_token(self.headers, query)
                if path.startswith("/vod/"):
                    self._vod(path, method, given, who)
                    return
                admin = path.startswith("/api/")
                if not self._authorized(given, admin) and not (admin and self._session()):
                    # Only a try at the token counts: a browser asks for
                    # /favicon.ico by itself. Never this computer's nor a
                    # web page's: a page in a browser here would shut out
                    # the person's own browser, or a phone that visits it.
                    if given:
                        home_gate.wrong_token(lim, who, self.headers, here=_loopback(who),
                                              said="server: an address on the network kept "
                                                   "guessing the token")
                    time.sleep(0.25)
                    self._text(401, "the address needs its token (dopeIPTV > Settings > Nerd > "
                                    "Remote and automation)")
                    return
                if path.startswith("/api/"):
                    self._api(path[5:], method, query)
                elif path == "/playlist.m3u" and reading:
                    self._send(200, server.m3u(self._base()).encode("utf-8"),
                               "audio/x-mpegurl; charset=utf-8")
                elif path in ("/xmltv.xml", "/guide.xml") and reading:
                    self._chunks("application/xml; charset=utf-8", server.guide())
                elif path.startswith("/stream/") and reading:
                    bits = path.split("/")
                    ch = server.channel(unquote(bits[2]), unquote(bits[3])) if len(bits) == 4 else None
                    if ch is None:
                        self._text(404, "no such channel")
                    else:
                        self._stream(ch, method, hdhomerun=False)
                else:
                    self._text(404, "not found")
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            except ValueError as e:
                code = getattr(e, "code", "")
                self._json(400, {"error": str(e), **({"code": code} if code else {})})
            except TimeoutError:
                self._json(503, {"error": "the app is busy - try again"})
            except Exception as e:
                log.warning("server: %s failed: %s", path.split("/")[1] or "page", e)
                try:
                    self._json(500, {"error": type(e).__name__})
                except OSError:
                    pass

        def _cast(self, token: str, method: str, who: str) -> None:
            """A TV's, a Kodi's or a Chromecast converter's read of a cast a
            paired device started (services/server_sessions.serve_cast): by
            its own token alone, from the addresses it is for - never a web
            page, nor under a name that is not the home's."""
            if method not in ("GET", "HEAD"):
                self._text(405, "use GET")
                return
            lim = server.limiter
            if lim.blocked(who):
                self._text(429, "too many wrong tokens - try again later", {"Retry-After": "60"})
                return
            if cross_site(self.headers):
                self._text(403, "not for a web page")
                return
            if not tuner_host_ok(self.headers.get("Host")):
                server.refused_name(self.headers.get("Host"))
                self._text(403, "ask the server by this computer's address")
                return
            api = server.api
            if api is None:
                self._text(404, "not found")
                return
            from .server_sessions import serve_cast
            said = serve_cast(api, self, token, who, method, lim)
            if said is not None:
                self._text(*said)

        def _vod(self, path: str, method: str, given: str, who: str) -> None:
            """A film or an episode a .strm file asks for: opened by the
            files' own key alone (core/strm_served.py), never the playlist's
            token - nor does that key open anything else."""
            if method not in ("GET", "HEAD"):
                self._text(405, "use GET")
                return
            if cross_site(self.headers):
                self._text(403, "not for a web page")
                return
            if not tuner_host_ok(self.headers.get("Host")):
                # Not a home name: a web page's own, rebound here.
                server.refused_name(self.headers.get("Host"))
                self._text(403, "ask the server by this computer's address")
                return
            keys = server.strm_keys()
            if keys is None:
                # Not known now: a media server's right key is never
                # counted as a wrong one for it.
                self._text(503, "the app is busy - try again", {"Retry-After": "5"})
                return
            export = home_gate.hashed_token(given, keys)
            if export is None:
                if given:
                    home_gate.wrong_token(server.limiter, who, self.headers, here=_loopback(who),
                                          said="server: an address on the network kept "
                                               "guessing the .strm files' key")
                time.sleep(0.25)
                self._text(401, "the address needs the key of the .strm files (export them "
                                "again: dopeIPTV > Settings > Nerd > Boxes and lists)")
                return
            from .vod_serve import serve
            serve(self, server, path, method, export)

        def _hdhomerun(self, path: str, method: str, base: str) -> None:
            cfg = server.config
            if path == "/lineup.post":
                self._text(200, "")              # a scan: the lineup is always current
            elif method not in ("GET", "HEAD"):
                self._text(405, "use GET")
            elif path == "/discover.json":
                self._json(200, hdhr.discover(cfg.device_id, server.total(), base,
                                             name=server.name))
            elif path == "/lineup.json":
                self._json(200, hdhr.lineup([{"number": c.number, "name": c.name}
                                             for c in server.lineup()], base))
            elif path == "/lineup_status.json":
                self._json(200, hdhr.lineup_status())
            elif path == "/device.xml":
                self._send(200, hdhr.device_xml(cfg.device_id, base, name=server.name).encode("utf-8"),
                           "application/xml; charset=utf-8")
            else:
                m = _AUTO.match(path)
                ch = server.by_number(m.group(1)) if m else None
                if ch is None:
                    self._text(404, "no such channel", {"X-HDHomeRun-Error": "804 Invalid Channel"})
                else:
                    self._stream(ch, method, hdhomerun=True)

        def _api(self, action: str, method: str, query: dict[str, list[str]]) -> None:
            if action == "status" and method in ("GET", "HEAD"):
                self._json(200, server.status(self._base()))
            elif action == "settings" and method in ("GET", "HEAD"):
                self._json(200, server.settings_view())
            elif action == "settings" and method == "POST":
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = -1
                if not 0 < length <= MAX_BODY:
                    raise ValueError("the body is a JSON object")
                self._idle_limit(ANSWER_TIMEOUT)       # a body that never comes
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("the body is a JSON object")
                known = [str(p.get("id")) for p in server.host.sources() or []]
                changes = changes_from_page(body, known, refused_ports(server),
                                            server.config.port)
                new = int(changes[K_PORT]) if K_PORT in changes else None
                if new is not None and new != server.port and not server.prepare_move(new):
                    # In use on this computer: nothing stored, the page says
                    # so in its words (as the API's PATCH answers it).
                    self._json(409, {"error": "that port is in use on the server's computer",
                                     "code": "port_taken"})
                    return
                try:
                    server.save(changes)
                except BaseException:
                    if new is not None:
                        server.cancel_move()
                    raise
                # Where it listens from now on: the new port once it is
                # bound, else the one it stays on.
                self._json(200, {"ok": True, "port": server.moving_to or server.port,
                                 "name": server.name})
            elif action == "pair" and method in ("GET", "HEAD", "POST"):
                self._pair(method)
            elif action == "let_in" and method == "POST":
                # A device the tuner turned down let in by address, or not
                # asked about again: only one that asked (``asking``).
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = -1
                if not 0 < length <= MAX_BODY:
                    raise ValueError("the body is a JSON object")
                self._idle_limit(ANSWER_TIMEOUT)
                from ..core import safe_json
                body = safe_json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict) or not isinstance(body.get("address"), str) \
                        or not isinstance(body.get("allow"), bool):
                    raise ValueError('"address" is text, "allow" true or false')
                if body["allow"]:
                    ok = server.let_in(body["address"])
                else:
                    server.turn_away(body["address"])
                    ok = True
                self._json(200 if ok else 409, {"ok": ok, "asking": server.asking()})
            elif action == "forget_strm" and method == "POST":
                server.forget_strm()
                self._json(200, {"ok": True})
            elif action == "logins" and method in ("GET", "HEAD", "POST"):
                self._logins(method)
            elif action == "categories" and method in ("GET", "HEAD"):
                pl = next((p for p in server.host.sources() or []
                           if str(p.get("id")) == (query.get("source") or [""])[0]), None)
                if pl is None:
                    self._json(404, {"error": "no such source"})
                    return
                cats = server.allowed_categories(pl)
                self._json(200, {"categories": [{"id": c, "name": n} for c, n in cats]})
            else:
                self._json(404, {"error": "not found"})

        def _here(self) -> bool:
            """Whether this request came from this computer itself: loopback
            alone (127.0.0.1, ::1) - never the computer's own address on the
            network, which a rootless container's port forwarder or a NAT
            can make every client look like, and never one a proxy says it
            forwarded: behind a reverse proxy on this computer every device
            on the network asks from loopback, and the code would cross the
            network after all."""
            if home_gate.forwarded(self.headers):
                return False
            return _loopback(str(self.client_address[0]))

        def _pair(self, method: str) -> None:
            """The page's Pair a device: a code for the API's pairing
            (services/server_api.py), made and shown only to the page
            opened on this computer itself by loopback - the page is plain http, and a
            code read on its way would let someone in between pair in the
            device's place (docs/design/server-api.md, 7.5). Elsewhere it
            says how: dopeiptvctl on this computer."""
            api = server.api
            here = self._here()
            if method == "POST":
                if api is None:
                    self._json(503, {"error": "the API is not running"})
                    return
                if not here:
                    self._json(403, {"error": "a code is shown only on this computer"})
                    return
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = -1
                if not 0 < length <= MAX_BODY:
                    raise ValueError("the body is a JSON object")
                self._idle_limit(ANSWER_TIMEOUT)
                from ..core import safe_json
                body = safe_json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("the body is a JSON object")
                if body.get("end") is True:
                    api.pairing.end()
                else:
                    scope = body.get("scope")
                    if scope not in ("watch", "record", "admin") \
                            or not isinstance(body.get("kids", False), bool) \
                            or not isinstance(body.get("away", False), bool) \
                            or not isinstance(body.get("control", False), bool) \
                            or not isinstance(body.get("recordings", False), bool):
                        raise ValueError('"scope" is watch, record or admin; "kids", "away", '
                                         '"control" and "recordings" true or false')
                    profile = body.get("profile", "")
                    # "Also from away": asked here, on the server's own
                    # computer alone; in force once the device has paired.
                    # "May control what plays on the server computer" (services/
                    # server_host.py): never a child's device.
                    scopes = (scope, *(s for s in ("control", "recordings") if body.get(s) is True))
                    api.new_pairing(scopes, bool(body.get("kids")), by="the server's page",
                                    profile=profile if isinstance(profile, str) else "",
                                    away=bool(body.get("away")))
            state: dict[str, Any] = {"running": api is not None, "here": here,
                                     "command": ctl_command("pair new")}
            offer = api.pairing.live() if api is not None and here else None
            if offer is not None:
                state.update(code=offer.code, left=offer.left(time.time()),
                             scope=offer.scopes[0] if offer.scopes else "", kids=offer.kids,
                             away=offer.away, control="control" in offer.scopes,
                             recordings="recordings" in offer.scopes)
                if server.config.web:
                    # The web player's own address: a browser pairs with the code too.
                    state["web"] = server.for_others(self._base()) + "/web/"
                # Its QR beside it (7.3), to the same page alone: it holds the code.
                qr = api.pair_qr(offer)
                if qr:
                    from ..core.server_page import qr_image
                    state.update(qr=qr, qr_image=qr_image(qr))
            if api is not None and here:
                # Which kids profile a kids device belongs to.
                state["profiles"] = [{"id": p.id, "name": p.name} for p in api.kids_profiles()]
                # Reach from away: offered where a code is made, said when on.
                state.update(away_offered=api.away_offered(), away_on=bool(api.remote))
            if api is not None:
                state["port"] = api.port
            self._json(200, state)

        def _logins(self, method: str) -> None:
            """The page's logins for players, music apps and Prometheus (an
            Xtream login, a Subsonic API key, a metrics token:
            services/server_api.new_credential; ``music``: whether songs are
            shared, so a key would open something): listed, one
            made - its secret in this answer alone -, one revoked; the
            paired devices beside them (``devices``: the apps and the web
            browsers), any of them revoked as a login is; a phone
            away made with its WireGuard tunnel (``away``), and whether one
            can be now and which have come in (``away_state``)."""
            api = server.api
            if api is None:
                self._json(503, {"error": "the API is not running"})
                return
            made: dict[str, Any] | None = None
            if method == "POST":
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = -1
                if not 0 < length <= MAX_BODY:
                    raise ValueError("the body is a JSON object")
                self._idle_limit(ANSWER_TIMEOUT)
                from ..core import safe_json
                from ..core import server_devices as sd
                body = safe_json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("the body is a JSON object")
                page = sd.Device("page", "the server's page", "web", ("admin",), False, "", 0,
                                 local=True)
                if isinstance(body.get("revoke"), str):
                    # Any device the server keeps: a login, a paired app or
                    # browser (the page is the admin's).
                    gone = next((d for d in api.store.devices() if d.id == body["revoke"]),
                                None)
                    if gone is None:
                        self._json(404, {"error": "no such device"})
                        return
                    api.revoke(gone.id, page)
                elif body.get("away") is True:
                    # A phone away from home: its WireGuard tunnel and its
                    # login in one (server_api.away_phone) - the tunnel's
                    # configuration only as its QR, in this answer alone.
                    from ..core import wireguard
                    from ..core.server_page import qr_image
                    try:
                        phone = api.away_phone(body.get("name"), by="the server's page")
                    except wireguard.WgError as e:
                        self._json(409, {"error": str(e), "code": "wg_off"})
                        return
                    except sd.Full as e:
                        self._json(409, {"error": str(e)})
                        return
                    made = {"username": phone["username"], "password": phone["password"],
                            "server": phone["server"], "public": phone["public"],
                            "qr_image": qr_image(phone["config"]),
                            "device": {"id": phone["device"]}}
                else:
                    try:
                        made = api.new_credential(body.get("kind"), body.get("name"),
                                                  body.get("kids", False),
                                                  body.get("profile", ""), by="the server's page")
                    except sd.Full as e:
                        self._json(409, {"error": str(e)})
                        return
            devs = api.store.devices()
            from .server_subsonic import shared
            state: dict[str, Any] = {"logins": [d.public() for d in devs if d.kind in LOGIN_KINDS],
                                     "devices": [d.public() for d in devs
                                                 if d.kind not in LOGIN_KINDS],
                                     "music": shared(api),
                                     "profiles": [{"id": p.id, "name": p.name}
                                                  for p in api.kids_profiles()],
                                     "xtream": server.config.xtream,
                                     "metrics": server.config.metrics,
                                     "web": server.config.web,
                                     "base": server.for_others(self._base()),
                                     "away": api.away_state()}
            if made is not None:
                state["made"] = made
            self._json(200, state)

        def _chunks(self, ctype: str, chunks: Iterator[bytes]) -> None:
            self._idle_limit(ANSWER_TIMEOUT)
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            for k, v in {**SAFE_HEADERS, MARK: server.mark}.items():
                self.send_header(k, v)
            self.end_headers()
            if self.command == "HEAD":
                return
            for chunk in chunks:
                if chunk:
                    self.wfile.write(chunk)

        def _watch(self, ch: LineupChannel, url: str, who: str) -> Any:
            """A player that changes channel closes one stream and asks for the
            next at once, and the first is known to be gone when it is next
            written to: its place is waited for a moment."""
            until = time.monotonic() + CHANGE_WAIT_S
            while True:
                try:
                    return server.restream.watch(ch.source, ch.stream, url, who, ch.name)
                except Busy as b:
                    if (not b.account or time.monotonic() >= until
                            or not server.restream.watched_by(who)):
                        raise
                time.sleep(0.2)

        def _stream(self, ch: LineupChannel, method: str, hdhomerun: bool,
                    alive: Callable[[], bool] | None = None) -> None:
            if method == "HEAD":
                self.send_response(200)
                self.send_header("Content-Type", "video/mp2t")
                self.end_headers()
                return
            url = server.stream_url(ch)
            if not url:
                self._text(502, "the source gave no address for this channel")
                return
            who = str(self.client_address[0])
            if multicast.group_of(url) is not None and home_gate.from_away(self):
                # The group is the home network's own: what the server
                # joined there is never carried to a device away.
                log.info("server: %s for %s refused - a multicast channel away from home",
                         channel_for_log(ch.stream, ch.name), who)
                self._text(403, "a multicast channel is watched on the home network only")
                return
            try:
                v = self._watch(ch, url, who)
                v.kind = "hdhr" if hdhomerun else "xtream" if alive is not None else "m3u"
            except Busy as b:
                extra = {"Retry-After": "10"}
                if hdhomerun:
                    extra["X-HDHomeRun-Error"] = ("805 All Tuners In Use"
                                                  if b.reason in (TUNERS, BOX, STOPPING)
                                                  else "807 No Video Data")
                # Named in the log as the restream names it, as the line is
                # written: never what this computer's own viewing is
                # privately (rule 4) - private viewing may have begun while
                # the box was asked or the first bytes awaited.
                log.info("server: %s for %s refused - %s",
                         channel_for_log(ch.stream, ch.name), who, b.detail)
                self._text(503, b.detail, extra)
                return
            gen: Any = server.restream.stream(v)
            try:
                first = next(gen, None)
                if first is None:
                    extra = {"X-HDHomeRun-Error": "807 No Video Data"} if hdhomerun else {}
                    self._text(503, v.why or "no picture from the provider", extra)
                    return
                named = channel_for_log(ch.stream, ch.name)
                log.info("server: %s to %s%s", named, who,
                         "" if named == "<private>" else f" ({redact_url(url)})")
                self.send_response(200)
                self.send_header("Content-Type", "video/mp2t")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    self.connection.settimeout(STREAM_WRITE_TIMEOUT)
                except OSError:
                    pass
                write_media(self, first)
                looked = time.monotonic()
                for chunk in gen:
                    write_media(self, chunk)
                    if alive is not None and time.monotonic() - looked >= ALIVE_S:
                        # A login revoked, or replaced: its stream ends.
                        looked = time.monotonic()
                        if not alive():
                            break
            except (OSError, TimeoutError):
                pass                    # the client went away
            finally:
                gen.close()

        def do_GET(self):      # noqa: N802 - stdlib hook
            self._handle("GET")

        def do_HEAD(self):     # noqa: N802
            self._handle("HEAD")

        def do_POST(self):     # noqa: N802
            self._handle("POST")

        def do_PUT(self):      # noqa: N802
            self._text(405, "use GET or POST")

        do_DELETE = do_PUT
        do_PATCH = do_PUT

    return Handler


# -- a port that is taken --------------------------------------------------------------------

#: Seconds the holder of a port is given for each step of its answer.
HOLDER_TIMEOUT = 1.5


def port_taken(e: BaseException) -> bool:
    """Whether *e* says the port is in use (EADDRINUSE, Windows'
    WSAEADDRINUSE) - not any other reason a port does not open."""
    if not isinstance(e, OSError):
        return False
    return (e.errno in (errno.EADDRINUSE, _WSAEADDRINUSE)
            or getattr(e, "winerror", None) == _WSAEADDRINUSE)


def avoided_ports(settings: Any) -> set[int]:
    """The app's other servers' ports - the remote API's and the phone
    remote's, their defaults and as set - and this server's own API's
    (services/server_api.api_port): never offered for the tuner, never
    taken for it from the page, Nerd's card or a device."""
    from ..core import phone_remote, remote_api
    from .server_api import api_port
    out = {remote_api.DEFAULT_PORT, phone_remote.DEFAULT_PORT, api_port(settings)}
    for key in (remote_api.PORT_KEY, phone_remote.PORT_KEY):
        n = _int(settings.value(key, 0), 0, 1, 65535)
        if n:
            out.add(n)
    return out


def app_ports(settings: Any) -> set[int]:
    """The ports the app's other servers listen on as set - the remote
    API's and the phone remote's (theirs as stored, else their default) and
    this server's own API's: such a port that no dopeIPTV server answers on
    is said as the app's own (``HOLDER_APP``), never another program's."""
    from ..core import phone_remote, remote_api
    from .server_api import api_port
    out = {api_port(settings)}
    for key, default in ((remote_api.PORT_KEY, remote_api.DEFAULT_PORT),
                         (phone_remote.PORT_KEY, phone_remote.DEFAULT_PORT)):
        out.add(_int(settings.value(key, 0), 0, 1, 65535) or default)
    return out


def refused_ports(server: HomeServer) -> set[int]:
    """What the page may not move a running *server* to: avoided_ports as
    its settings were last read (``Config.avoid``) and its API's port as it
    runs - never the port it listens on, which is no move."""
    out = set(server.config.avoid)
    api = server.api
    if api is not None and isinstance(getattr(api, "port", None), int) and api.port:
        out.add(int(api.port))
    if server.running:
        out.discard(int(server.port))
    return out


def bindable(port: int, bind: str = "0.0.0.0") -> bool:
    """Whether the server could listen on *port* now, bound as it binds
    (_Server: exclusively on Windows, SO_REUSEADDR elsewhere)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform == "win32":
            excl = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
            if excl is not None:
                s.setsockopt(socket.SOL_SOCKET, excl, 1)
        else:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((bind, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def next_free_port(port: int, avoid: Iterable[int] = (), bind: str = "0.0.0.0",
                   tries: int = 100) -> int | None:
    """The first port after *port* the server could listen on now, each
    tried by binding it; the app's other servers' (*avoid*) left out. None
    when none of the next *tries* is free."""
    skip = set(avoid)
    for p in range(port + 1, min(65535, port + tries) + 1):
        if p not in skip and bindable(p, bind):
            return p
    return None


def port_holder(port: int, host: str = "127.0.0.1", timeout: float = HOLDER_TIMEOUT) -> str:
    """Who listens on *port* on this computer (HOLDER_*): its
    ``discover.json`` asked on loopback - no token, nothing else sent.
    dopeIPTV's server says so (MARK); one before 1.6.1 by its name, in its
    Server header and as the manufacturer in its discover.json. No answer,
    or any other answer: another program."""
    import http.client
    deadline = time.monotonic() + 2 * timeout
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request("GET", "/discover.json", headers={"Accept": "application/json"})
        resp = conn.getresponse()
        mark = (resp.getheader(MARK) or "").strip().lower()
        if mark:
            return mark if mark in (HOLDER_WINDOW, HOLDER_HEADLESS) else HOLDER_OURS
        name = (resp.getheader("Server") or "").split("/")[0].strip()
        if resp.status != 200 or name != hdhr.MANUFACTURER:
            return HOLDER_OTHER
        body = b""
        while len(body) < MAX_BODY and time.monotonic() < deadline:
            chunk = resp.read(min(4096, MAX_BODY - len(body)))
            if not chunk:
                break
            body += chunk
        data = json.loads(body.decode("utf-8", "replace"))
    except (OSError, http.client.HTTPException, ValueError):
        return HOLDER_OTHER
    finally:
        conn.close()
    ours = isinstance(data, dict) and data.get("Manufacturer") == hdhr.MANUFACTURER
    return HOLDER_OURS if ours else HOLDER_OTHER


@dataclass(frozen=True)
class Taken:
    """A port found in use: who holds it (HOLDER_*) and the next port free
    (None: none near it)."""
    port: int
    holder: str
    free: int | None = None

    @property
    def ours(self) -> bool:
        """dopeIPTV's own server holds it (a window's or a ``--server``)."""
        return self.holder not in (HOLDER_OTHER, HOLDER_APP)

    @property
    def key(self) -> str:
        """What the window says of it."""
        if self.holder == HOLDER_WINDOW:
            return "nerd_ck_server_ours_app"
        if self.holder == HOLDER_APP:
            return "nerd_ck_server_app_port"
        return "nerd_ck_server_ours" if self.ours else "nerd_ck_server_taken"


def look_at_port(port: int, avoid: Iterable[int] = (), bind: str = "0.0.0.0",
                 timeout: float = HOLDER_TIMEOUT, apps: Iterable[int] = ()) -> Taken:
    """(off the window's thread) *port*, found in use: who holds it, and the
    next port free past *avoid*. A port of *apps* (``app_ports``) that no
    dopeIPTV server answers on is the app's other servers'."""
    holder = port_holder(port, timeout=timeout)
    if holder == HOLDER_OTHER and port in set(apps):
        holder = HOLDER_APP
    return Taken(port, holder, next_free_port(port, avoid, bind))


# -- the Nerd page's line ------------------------------------------------------------------

def check_server(on: bool, running: bool, port: int, error: str, status: dict | None,
                 addresses: dict[str, str] | None, taken: Taken | None = None) -> Check:
    """How the server stands, for the line under its switch. *taken*: the
    port it was to listen on is in use (it runs on *port* still when a move
    found it so); the next free one, in the params, is offered there."""
    if not on:
        return Check(WARN, "nerd_ck_server_off", {})
    if taken is not None and (not running or taken.port != port):
        return Check(WARN if running else FAIL, taken.key,
                     {"port": taken.port, "free": taken.free}, error)
    if not running:
        return Check(FAIL, "nerd_ck_server_down", {"port": port}, error)
    st = status or {}
    lines = [f"{k}: {v}" for k, v in (addresses or {}).items() if k != "page"]
    return Check(OK, "nerd_ck_server_ok", {"port": port, "n": st.get("in_use", 0),
                                           "total": st.get("tuners", 1)}, "\n".join(lines))
