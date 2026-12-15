"""Browsers asking to watch in the web player (services/web_player.py),
let in the way the server's page lets a browser in (services/home_server
``PageKeys``): no code to type on a TV. No Qt.

A browser that is not paired chooses *Ask to watch*; the server makes an
ask - a request of 24 bytes from ``secrets`` that the browser holds, and a
short code it shows large (home_server's ``CODE_LEN`` characters of
``CODE_ALPHABET``: no look-alikes). The code lives ``ASK_S`` seconds; at
most ``ASKS_MAX`` wait, one per address (a new ask from an address puts its
last one away; this computer's own browser is never kept out by the
others). Only the request's SHA-256 is kept, in memory alone; nothing of
it or the code is logged.

The person decides where the server is run: the server's own window (a
decision card, ui/web_asks_ui.py), a paired admin computer
(``GET``/``POST /api/v1/web_requests``) or ``dopeiptvctl web`` - Deny,
Allow, or Allow for a child (one of the household's kids profiles). Never
by itself. The browser looks again with its request (``wait``, from the
address it asked from alone): waiting, denied, gone (run out, cancelled,
never made) - or allowed, once, its device then made by the API
(``ApiServer.admit_web``) and its key handed over in that answer. What a
browser's User-Agent says it is (``browser_label``) is a name from a fixed
list, never its own words, and said as unproven.
"""
from __future__ import annotations

import hashlib
import re
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Callable

from ..core.log import log
from .home_server import ASK_S, ASKS_MAX, CODE_LEN, GRANT_S, new_code

#: What ``wait`` says.
WAITING = "waiting"
DENIED = "denied"
GONE = "gone"
ALLOWED = "allowed"
_REQUEST = re.compile(r"[A-Za-z0-9_-]{32}")
_PROFILE = re.compile(r"[A-Za-z0-9_-]{1,64}")
#: A browser and the system it runs on, as a User-Agent names them: the
#: first match of each, in this order (Edge and Opera name Chrome too,
#: Chrome names Safari, a TV names Linux).
BROWSERS = (("edg/", "Edge"), ("opr/", "Opera"), ("samsungbrowser", "Samsung Internet"),
            ("firefox/", "Firefox"), ("crios/", "Chrome"), ("fxios/", "Firefox"),
            ("chrome/", "Chrome"), ("safari/", "Safari"))
SYSTEMS = (("tizen", "Samsung TV"), ("web0s", "LG TV"), ("webos", "LG TV"),
           ("crkey", "Chromecast"), ("android", "Android"), ("iphone", "iPhone"),
           ("ipad", "iPad"), ("windows", "Windows"), ("cros", "ChromeOS"),
           ("mac os x", "macOS"), ("linux", "Linux"))
#: Of a User-Agent, read no further.
AGENT_MAX = 512


def browser_label(agent: object) -> str:
    """"Firefox · Linux": what a User-Agent says it is, from BROWSERS and
    SYSTEMS alone ("" for nothing known) - never its own words. Unproven:
    any program can send any User-Agent."""
    low = str(agent or "")[:AGENT_MAX].lower()
    b = next((n for k, n in BROWSERS if k in low), "")
    s = next((n for k, n in SYSTEMS if k in low), "")
    return " · ".join(x for x in (b, s) if x)


@dataclass(frozen=True)
class Asking:
    """A browser waiting to be allowed: the *code* it shows, the address it
    asks from (*who*), the seconds its code has left, and what it says it
    is (*browser*, ``browser_label``; "" for nothing known)."""
    code: str
    who: str
    left: int
    browser: str = ""


@dataclass(frozen=True)
class Granted:
    """An ask the person allowed, as its browser takes it: a kids browser
    of *profile* when *kids*."""
    who: str
    browser: str
    kids: bool = False
    profile: str = ""


@dataclass(frozen=True)
class Look:
    """What ``wait`` says: *state* (WAITING, DENIED, GONE, ALLOWED), the
    seconds left while it waits, and the grant once allowed."""
    state: str
    left: int = 0
    granted: Granted | None = None


@dataclass
class _Ask:
    code: str
    who: str
    browser: str
    until: float
    state: str = WAITING
    kids: bool = False
    profile: str = ""


class WebAsks:
    """The browsers asking to watch, in memory alone (a restart forgets
    them). *on_ask(who, browser)* hears of each new ask - the server's
    window asks the person, a server without one says it in the log."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.on_ask: Callable[[str, str], None] | None = None
        self._lock = threading.Lock()
        self._asks: dict[str, _Ask] = {}

    @staticmethod
    def _key(request: str) -> str:
        return hashlib.sha256(request.encode("ascii")).hexdigest()

    def _settle(self, now: float) -> None:
        for k in [k for k, a in self._asks.items() if a.until <= now]:
            del self._asks[k]

    def ask(self, who: str, agent: object = "", here: bool = False) -> tuple[str, str] | None:
        """A browser at *who* asks: (its request, its code) - the one
        before from that address gone -, None while ASKS_MAX others wait.
        Never None for this computer's own browser (*here*)."""
        now = self.clock()
        label = browser_label(agent)
        with self._lock:
            self._settle(now)
            for k in [k for k, a in self._asks.items() if a.who == who]:
                del self._asks[k]
            waiting = sum(1 for a in self._asks.values() if a.state != DENIED)
            if waiting >= ASKS_MAX and not here:
                return None
            taken = {a.code for a in self._asks.values()}
            code = new_code()
            while code in taken:
                code = new_code()
            request = secrets.token_urlsafe(24)
            self._asks[self._key(request)] = _Ask(code, who, label, now + ASK_S)
        hear = self.on_ask
        if hear is not None:
            try:
                hear(who, label)
            except Exception as e:      # noqa: BLE001 - a listener never fails the ask
                log.debug("web player: a browser's ask not heard: %s", e)
        return request, code

    def pending(self) -> list[Asking]:
        """The browsers waiting to be allowed, the oldest first."""
        now = self.clock()
        with self._lock:
            self._settle(now)
            return [Asking(a.code, a.who, max(0, int(a.until - now)), a.browser)
                    for a in self._asks.values() if a.state == WAITING]

    def decide(self, code: object, allow: bool, profile: str = "") -> bool:
        """The person's answer for the browser showing *code*: allowed - a
        kids browser of *profile* when one is named (the caller checked it
        is the household's) - it takes its device at its next look (within
        GRANT_S at least); denied, it hears so once. False when none waits
        with that code."""
        if not isinstance(code, str) or len(code) != CODE_LEN:
            return False
        if profile and not _PROFILE.fullmatch(profile):
            return False
        now = self.clock()
        with self._lock:
            self._settle(now)
            for a in self._asks.values():
                if a.state == WAITING and a.code == code:
                    if allow:
                        a.state, a.until = ALLOWED, max(a.until, now + GRANT_S)
                        a.kids, a.profile = bool(profile), profile
                    else:
                        a.state = DENIED
                    return True
        return False

    def wait(self, request: object, who: str) -> Look:
        """The asking browser looks again with its *request*, from the
        address it asked from (another address's look is GONE, and leaves
        it be): waiting; denied, or allowed - each told once, the ask then
        gone; GONE for one run out, cancelled or never made."""
        if not isinstance(request, str) or not _REQUEST.fullmatch(request):
            return Look(GONE)
        now = self.clock()
        with self._lock:
            self._settle(now)
            k = self._key(request)
            a = self._asks.get(k)
            if a is None or a.who != who:
                return Look(GONE)
            if a.state == WAITING:
                return Look(WAITING, max(0, int(a.until - now)))
            del self._asks[k]
            if a.state == DENIED:
                return Look(DENIED)
            return Look(ALLOWED, 0, Granted(a.who, a.browser, a.kids, a.profile))

    def cancel(self, request: object, who: str) -> bool:
        """The asking browser takes its ask back (Cancel): gone, whatever
        was decided meanwhile. False for none of its own."""
        if not isinstance(request, str) or not _REQUEST.fullmatch(request):
            return False
        with self._lock:
            k = self._key(request)
            a = self._asks.get(k)
            if a is None or a.who != who:
                return False
            del self._asks[k]
            return True
