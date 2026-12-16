"""The web player (issue #28; docs/design/server-api.md, "The web player"):
the home server watched in a web browser at ``/web/`` on server mode's own
port - plain http, on the home network and through WireGuard's door
(services/wg_keeper.py), never the internet. No Qt.

**Off until the person turns it on** (``nerd_server_web``, where the
server's other outputs are switched), and only while server mode runs:
turned off, ``/web/`` is a 404.

**The door** (``serve``), in this order: who asks - this computer's own
networks (home_net.LocalNetworks, as the tuner's) or WireGuard's tunnel,
else 403 -; the Host it came under (a home name or an address: no DNS
rebinding); a web page of another site (Fetch Metadata, an Origin not the
server's own) refused; then the address's budget (core/home_gate.front:
the lock-out of wrong tries shared with the server's other doors, a budget
per address and one for every address together - ``Web``). The paired
API (services/server_api.py) must be on: its devices and pairing are the
web player's.

**A browser asks to watch** (services/web_asks.py), as the server's page
lets a browser in: *Ask to watch* shows a short code, and the person allows
the browser that shows it where the server is run - its window, a paired
admin computer, ``dopeiptvctl web`` - for a grown-up or a child, never by
itself. Allowed, the browser's next look (``GET /web/api/wait``, from the
address that asked) makes its device (``ApiServer.admit_web``) and hands it
its key once, in that answer - over plain http (docs/SECURITY.md).

**Or it is paired as a device is**, the second way: the person makes a
pairing code where devices are added (the app, the server's page,
dopeiptvctl), opens ``/web/`` and types it. The page works out the keys from the code
(core/server_pair: PBKDF2 and HKDF, in plain script - the browser's own
crypto is there only over https), proves it knows it over ``F_WEB``
(``POST /web/api/pair``, ``ApiServer.pair_web``) and checks the server's
proof back; both sides then derive the browser's key (``web_key``), which
never crosses the network and is kept in the browser's localStorage. The
device is a ``browser`` (core/server_devices.py), ``watch`` alone, a kids
device of the code's kids profile as any other; listed and revoked where
the server's devices are - revoked, its next request is refused. A wrong
proof counts towards the address's lock-out as a wrong token does.

**Every other request is signed** as the phone remote's are
(core/phone_remote.check_signed: HMAC-SHA256 of the method, the address,
the time, a nonce and the body under the browser's key, within the signing
window, each nonce once; a 401 says the server's clock in
``X-Remote-Now``), the device named in ``X-Remote-Device``. A picture's
address is signed until a quarter of an hour on (``/web/pic/<device>/…``:
an <img> sends no header). Media - a playlist, its segments, a file - is
reached by its play's own id and key in its path (services/web_play.py,
server_transcode's plays): a <video> sends no header either; never the
browser's key in an address.

**What it shows** is what the device may see, through the paths the
paired devices use: the device's lineup (a kids device its kids profile's)
and what is on, the served sources' films and series, the files the server
shares (a kids device the folders for kids), the recordings (never a kids
device's). Music is left out on purpose: the page is for watching.
"""
from __future__ import annotations

import base64
import json
import re
import threading
import time
from typing import Any
from urllib.parse import unquote, urlsplit

from ..core import home_gate, home_net
from ..core.log import log

#: The web player's own paths.
ROOT = "/web"
API = ROOT + "/api/"
PAIR = API + "pair"
HELLO = API + "hello"
ASK = API + "ask"
WAIT = API + "wait"
CANCEL = API + "cancel"
#: The header an asking browser names its ask by (home_server's own: a
#: header of its own, which a page of another site cannot send).
REQUEST_HEADER = "X-Dopeiptv-Request"
MEDIA = ROOT + "/media/"
PICTURE = ROOT + "/pic/"
#: The header naming the browser's device on a signed request.
DEVICE_HEADER = "X-Remote-Device"
#: A request's body at most.
BODY_MAX = 16 * 1024
#: The budgets (per address, and for every address together): the page's
#: requests, its media and pictures, and pairing.
RATE, BURST, TOTAL_RATE, TOTAL_BURST = 6.0, 60, 60.0, 400
MEDIA_RATE, MEDIA_BURST, MEDIA_TOTAL_RATE, MEDIA_TOTAL_BURST = 30.0, 240, 300.0, 2000
PAIR_RATE, PAIR_BURST = 0.2, 6
#: Seconds an answer may take to be written.
ANSWER_S = 60.0
#: The pages of a list read at once, at most.
PAGES_MAX = 20

_DEVICE_ID = r"d_[0-9a-f]{16}"
#: A time in ms as a picture's address says it: ASCII digits alone ("¹" is
#: a digit to str.isdigit, and no number to int).
_MS = re.compile(r"[0-9]{1,15}")


class Refused(Exception):
    """A request answered with *status* and *words* (plain text)."""

    def __init__(self, status: int, words: str, extra: dict[str, str] | None = None) -> None:
        super().__init__(words)
        self.status, self.words, self.extra = status, words, extra or {}


class Web:
    """The web player of one HomeServer: its budgets, the nonces its
    browsers' requests have used, its pages by language."""

    def __init__(self) -> None:
        spare = home_gate.this_computer
        self.rate = home_gate.RateLimiter(rate=RATE, burst=BURST, total_rate=TOTAL_RATE,
                                          total_burst=TOTAL_BURST, spare=spare)
        self.media = home_gate.RateLimiter(rate=MEDIA_RATE, burst=MEDIA_BURST,
                                           total_rate=MEDIA_TOTAL_RATE,
                                           total_burst=MEDIA_TOTAL_BURST, spare=spare)
        self.pairing = home_gate.RateLimiter(rate=PAIR_RATE, burst=PAIR_BURST)
        from ..core.phone_remote import Nonces
        from .web_asks import WebAsks
        #: The browsers asking to watch (services/web_asks.py).
        self.asks = WebAsks()
        self.nonces = Nonces()
        self._lock = threading.Lock()
        self._pages: dict[tuple, tuple[bytes, str]] = {}

    def page(self, key: tuple, make: Any) -> tuple[bytes, str]:
        with self._lock:
            got = self._pages.get(key)
        if got is None:
            got = make()
            with self._lock:
                if len(self._pages) > 32:
                    self._pages.clear()
                self._pages[key] = got
        return got


_WEBS_LOCK = threading.Lock()


def web_of(server: Any) -> Web:
    with _WEBS_LOCK:
        got = getattr(server, "_web_player", None)
        if not isinstance(got, Web):
            got = server._web_player = Web()
            got.asks.on_ask = lambda who, browser: _heard(server, who, browser)
        return got


def _heard(server: Any, who: str, browser: str) -> None:
    """(the server's thread) A browser asks to watch: the host's window asks
    the person (``on_web_ask``); a server without one says it in the log -
    never its code."""
    tell = getattr(server, "on_web_ask", None)
    if callable(tell):
        tell(who, browser)
        return
    from .home_server import ctl_command
    log.info("web player: a browser at %s asks to watch - allowed in dopeIPTV's window, on a "
             "computer that runs the server, or with: %s", who, ctl_command("web"))


def admits(server: Any, handler: Any) -> Any:
    """Who the web player lets in: this computer's own networks (and Nerd's
    other networks), and a device through WireGuard's door."""
    def judge(who: str, own: str) -> bool:
        return home_gate.from_away(handler) or bool(server.local.allows(who, own))
    return judge


def web_addresses(home: Any) -> list[str]:
    """The web player's addresses: on the home network first (this
    computer's address there), then this computer's own loopback."""
    from ..core.remote_api import lan_addresses
    port = int(home.port)
    hosts = [] if home_gate.this_computer(str(getattr(home, "bind", "0.0.0.0"))) \
        else list(lan_addresses())
    hosts.append("127.0.0.1")
    return [f"http://{f'[{h}]' if ':' in h else h}:{port}{ROOT}/" for h in hosts]


def wanted(path: str) -> bool:
    return path == ROOT or path.startswith(ROOT + "/")


# -- the door ---------------------------------------------------------------------------------

def serve(h: Any, server: Any, method: str, who: str) -> None:
    """One request of the web player, from services/home_server.py's handler
    (home addresses only, a shut-out address refused, before)."""
    from .server_api import ApiError
    try:
        parts = urlsplit(h.path)
        path = parts.path
        if not getattr(server.config, "web", False):
            raise Refused(404, "not found")
        web = web_of(server)
        host = h.headers.get("Host")
        bucket = (web.media if path.startswith((MEDIA, PICTURE))
                  else web.pairing if path in (PAIR, ASK) else web.rate)
        said = home_gate.front(who, home_gate.own_address(h), host, server.limiter, bucket,
                               admits=admits(server, h),
                               foreign=home_gate.cross_site(h.headers, host))
        if said == home_gate.AWAY:
            if (path in (ROOT, ROOT + "/") and method in ("GET", "HEAD")
                    and home_net.is_home_client(who)):
                _away(h, server, who)
                return
            raise Refused(403, "only this computer's own network")
        if said == home_gate.FOREIGN_HOST:
            server.refused_name(host)
            raise Refused(403, "ask the server by this computer's address")
        if said == home_gate.CROSS_SITE:
            raise Refused(403, "not for a web page of another site")
        if said == home_gate.TOO_OFTEN:
            raise Refused(429, "asked too often - try again in a moment", {"Retry-After": "5"})
        api = server.api
        if api is None:
            raise Refused(503, "the server's API is off - turn it on to pair a browser",
                          {"Retry-After": "60"})
        if path in (ROOT, ROOT + "/"):
            if method not in ("GET", "HEAD"):
                raise Refused(405, "use GET", {"Allow": "GET, HEAD"})
            _page(h, server, web)
            return
        from . import web_play
        if path.startswith(MEDIA):
            web_play.media(h, server, api, method, who, path[len(MEDIA):])
            return
        if path.startswith(PICTURE):
            _picture(h, server, api, method, who, path[len(PICTURE):], parts.query)
            return
        if path == HELLO and method == "GET":
            _hello(h, api)
            return
        if path in (ASK, WAIT, CANCEL):
            _asking(h, server, api, web, method, path, who)
            return
        if path == PAIR:
            if method != "POST":
                raise Refused(405, "use POST", {"Allow": "POST"})
            body = _body(h)
            status, out = api.pair_web(_json_of(body), who, h.headers, limiter=server.limiter)
            _answer(h, status, out)
            return
        if path.startswith(API):
            body = _body(h) if method in ("POST", "PUT") else b""
            dev = signed_device(h, server, web, method, who, body)
            api.store.saw(dev.id)
            route = path[len(API):]
            _answer(h, 200, web_play.answer(h, server, api, dev, method, route, parts.query,
                                            _json_of(body) if body else None, who))
            return
        raise Refused(404, "not found")
    except Refused as r:
        h._text(r.status, r.words, r.extra)
    except ApiError as e:
        _answer(h, e.status, e.body(), getattr(e, "headers", None))


def _answer(h: Any, status: int, obj: Any, extra: dict[str, str] | None = None) -> None:
    h._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
            "application/json; charset=utf-8", extra or None)


def _body(h: Any) -> bytes:
    try:
        length = int(h.headers.get("Content-Length") or 0)
    except ValueError:
        length = -1
    if not 0 <= length <= BODY_MAX:
        raise Refused(413, "the body is too large")
    h._idle_limit(ANSWER_S)
    return h.rfile.read(length) if length else b""


def _json_of(body: bytes) -> Any:
    from ..core import safe_json
    try:
        return safe_json.loads(body or b"{}")
    except ValueError as e:
        raise Refused(400, "the body is JSON") from e


def signed_device(h: Any, server: Any, web: Web, method: str, who: str, body: bytes) -> Any:
    """The browser that signed this request (core/phone_remote.check_signed
    under its key), else Refused 401 with the server's clock - a wrong
    signature, or a device that is no paired browser, counted towards the
    address's lock-out as a wrong token is."""
    from ..core import server_devices as sd
    from ..core.phone_remote import check_signed
    did = str(h.headers.get(DEVICE_HEADER) or "")
    dev = server.api.store.get(did) if re.fullmatch(_DEVICE_ID, did) else None
    if dev is None or dev.kind != sd.BROWSER or not dev.may("watch"):
        why = "bad" if did else "missing"
    else:
        why = check_signed(dev.token_sha256, method, h.path, h.headers, body, web.nonces)
    if why:
        if why == "bad":
            home_gate.wrong_token(server.limiter, who, h.headers,
                                  here=home_gate.this_computer(who),
                                  said="web player: an address on the network kept sending "
                                       "requests that were not signed by a paired browser")
            time.sleep(0.25)
        raise Refused(401, "this browser is not paired with the server",
                      {"X-Remote-Now": str(int(time.time() * 1000))})
    return dev


def _asking(h: Any, server: Any, api: Any, web: Web, method: str, path: str,
            who: str) -> None:
    """``POST /web/api/ask``, ``GET /web/api/wait``, ``POST
    /web/api/cancel``: a browser that is not paired asks to watch, looks
    again, takes its ask back (services/web_asks.py)."""
    from . import web_asks as wa
    from .home_server import ASK_S
    if path == ASK:
        if method != "POST":
            raise Refused(405, "use POST", {"Allow": "POST"})
        got = web.asks.ask(who, h.headers.get("User-Agent") or "",
                           here=home_gate.this_computer(who))
        if got is None:
            raise Refused(503, "too many browsers are asking - try again in a minute",
                          {"Retry-After": "60"})
        _answer(h, 200, {"request": got[0], "code": got[1], "seconds": int(ASK_S)})
        return
    request = (h.headers.get(REQUEST_HEADER) or "").strip()
    if path == CANCEL:
        if method != "POST":
            raise Refused(405, "use POST", {"Allow": "POST"})
        _answer(h, 200, {"cancelled": web.asks.cancel(request, who)})
        return
    if method not in ("GET", "HEAD"):
        raise Refused(405, "use GET", {"Allow": "GET"})
    look = web.asks.wait(request, who)
    if look.state == wa.WAITING:
        _answer(h, 200, {"state": wa.WAITING, "seconds": look.left})
    elif look.state == wa.DENIED:
        _answer(h, 200, {"state": wa.DENIED})
    elif look.granted is None:
        _answer(h, 410, {"state": wa.GONE})
    else:
        dev, key = api.admit_web(look.granted)
        # In this answer alone (no-store), once: the page keeps it in the
        # browser's localStorage and signs with it as a paired one does.
        _answer(h, 200, {"state": wa.ALLOWED, "device_id": dev.id, "key": key,
                         "kids": dev.kids, "server": {"id": api.sid, "name": api.name}})


def _hello(h: Any, api: Any) -> None:
    """What a browser needs to pair (nothing secret): the server's name,
    its id for the keys' salt and how many rounds they take."""
    from ..core import server_pair as sp
    pairing = api.pairing
    _answer(h, 200, {"server": {"id": api.sid, "name": api.name},
                     "sid": base64.b64encode(pairing.sid).decode("ascii"),
                     "rounds": int(pairing.rounds), "code": pairing.live() is not None,
                     "ttl": sp.TTL})


# -- the page ----------------------------------------------------------------------------------

def _page(h: Any, server: Any, web: Web) -> None:
    from .. import i18n
    from ..core import web_page
    lang = i18n.language_of(h.headers.get("Accept-Language"))
    palettes = getattr(server.host, "palettes", None)
    dark, light = palettes() if callable(palettes) else ({}, {})
    key = (lang, json.dumps([dark, light], sort_keys=True))

    def make() -> tuple[bytes, str]:
        words = {k: i18n.tr_in(lang, k) for k in web_page.WORDS}
        return web_page.render(dark, light, words, lang, i18n.is_rtl(lang))
    html, csp = web.page(key, make)
    h._send(200, html, "text/html; charset=utf-8", {"Content-Security-Policy": csp})


def _away(h: Any, server: Any, who: str) -> None:
    """A browser on a network the server does not let in (a home network
    split in VLANs): a page in its own language saying so and where it is
    let in - Settings > Home server > Other networks (VLANs) on the server's
    computer - with the network it is on where that is a home one (its own
    address's /24, told to it alone). A 403: nothing of the player."""
    from .. import i18n
    from ..core import web_page
    lang = i18n.language_of(h.headers.get("Accept-Language"))
    palettes = getattr(server.host, "palettes", None)
    dark, light = palettes() if callable(palettes) else ({}, {})
    rtl = i18n.is_rtl(lang)
    sep = " ‹ " if rtl else " › "
    where = sep.join(i18n.tr_in(lang, k) for k in ("settings_title", "hs_title", "nerd_card_lan"))
    network = home_net.network_to_list(who)
    text = i18n.tr_in(lang, "webp_away_text" if network else "webp_away_any")
    text = text.replace("{network}", network).replace("{where}", where)
    html, csp = web_page.away_page(dark, light, i18n.tr_in(lang, "webp_away_title"), text,
                                   lang, rtl)
    h._send(403, html, "text/html; charset=utf-8", {"Content-Security-Policy": csp})


# -- pictures ----------------------------------------------------------------------------------

class _AsApi:
    """Handler *h* as the API's picture senders write to it (``h.api``)."""

    def __init__(self, h: Any, api: Any) -> None:
        object.__setattr__(self, "_h", h)
        object.__setattr__(self, "api", api)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._h, name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._h, name, value)

    @staticmethod
    def _only(method: str, *allowed: str) -> None:
        if method not in allowed:
            raise Refused(405, "not this way", {"Allow": ", ".join(allowed)})

    @staticmethod
    def _need(dev: Any, scope: str) -> None:
        if not dev.may(scope):
            raise Refused(403, "this browser may not")


def picture_path(did: str, api_path: Any) -> str | None:
    """An API picture's address (``/api/v1/…``) as the web player's for
    browser *did* - the page signs it."""
    from .server_api import PREFIX
    if not isinstance(api_path, str) or not api_path.startswith(PREFIX):
        return None
    return f"{PICTURE}{did}/{api_path[len(PREFIX):]}"


def _picture(h: Any, server: Any, api: Any, method: str, who: str, rest: str,
             query: str) -> None:
    """``/web/pic/<device>/<the API's picture route>?x=&s=``: a logo, a
    film's or a series' picture, a shared file's - signed by that browser,
    shown only as that device may see it."""
    from ..core import server_devices as sd
    from ..core.phone_remote import picture_query, picture_signed
    from . import server_library, server_lineup, server_vod
    if method not in ("GET", "HEAD"):
        raise Refused(405, "use GET", {"Allow": "GET, HEAD"})
    did, _, route = rest.partition("/")
    dev = api.store.get(did) if re.fullmatch(_DEVICE_ID, did) else None
    q = picture_query(query)
    signed = (dev is not None and dev.kind == sd.BROWSER and dev.may("watch")
              and picture_signed(dev.token_sha256, urlsplit(h.path).path, q))
    if not signed:
        if _fresh(q):
            # A wrong signature in time - not a page left open past its
            # pictures' quarter of an hour - counts as a wrong token.
            home_gate.wrong_token(server.limiter, who, h.headers,
                                  here=home_gate.this_computer(who),
                                  said="web player: an address on the network kept asking "
                                       "for pictures it was not given")
        raise Refused(401, "this picture's address opens nothing")
    route = unquote(route)
    view = _AsApi(h, api)
    if route.startswith("logos/"):
        server_lineup.answer(view, route, method, dev, {})
    elif route.startswith("posters/"):
        server_vod.poster(view, route, method, dev)
    elif route.startswith(("library/items/", "library/series/")) and route.endswith("/poster"):
        bits = route.split("/")
        if len(bits) != 4:
            raise Refused(404, "no such picture")
        server_library.poster(view, bits[1], bits[2], method, dev)
    else:
        raise Refused(404, "no such picture")


def _fresh(q: dict[str, str]) -> bool:
    from ..core.phone_remote import PICTURE_TTL_MS, SIGN_WINDOW_MS
    until = q.get("x", "")
    if not _MS.fullmatch(until):
        return False
    now = int(time.time() * 1000)
    return now <= int(until) <= now + PICTURE_TTL_MS + SIGN_WINDOW_MS
