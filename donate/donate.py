#!/usr/bin/env python3
"""donate.py - the one piece of the site that is not static.

A tip for dopeIPTV is paid on dopeIPTV's own Stripe account (Solecraft AB),
in the tip dialog on the site itself (public/nav.js): Stripe's card form
(the Payment Element) in Stripe's iframes, and Apple Pay / Google Pay in the
wallet's own sheet. Both pay a PaymentIntent, and only a server holding the
secret key can make one - this is that server. It never sees a card. It also
serves the site's
admin page, /admin/ (admin.py), for its admins only - a passkey, or
a password and perhaps an authenticator code, and invites for a new admin
(admin_auth.py); signed in once, a browser stays signed in (a signed
cookie, /admin-session) - and
tells the owner's devices when someone has left a tip: Web Push, turned on per
device on the admin page (needs Python's cryptography package).

    GET  /pay/config      {"publishableKey", "currency", "country", "name", "pmc",
                           "currencies": {"sek": {"presets", "min", "max"}, ...}}
    POST /pay/session     {"amount": 5000, "currency": "sek"}
                          ->  {"clientSecret", "publishableKey"}
    POST /pay/wallet      {"amount", "currency", "paymentMethod", "email", "name"}
                          ->  {"ok": true} | {"action": client_secret} | {"error"}
                          (OLD_PATHS: a page cached from before November 2026
                          asks the same under its old names)
    GET  /support/status  {"stripe", "dialog"}: whether it is set up
                          (--check; nginx does not pass it on)
    GET/PUT/DELETE /sync/<slot>
                          settings sync, for everyone (sync.py): ciphertext
                          kept per slot, nothing about the person; requests,
                          writes and new slots limited per address, the
                          bytes written per network a day
    GET/PUT/DELETE /sync/pair/<slot>[/state]
                          a one-time pair code's package (sync_pair.py): the
                          sealed sync code one computer hands another, in
                          memory alone for ten minutes, given once
    GET/POST/DELETE /together/<room>
                          watch together (together.py): sealed messages passed
                          between the people in a room, in memory only; a
                          room bound to its credential (X-Together-Auth)
                          refuses requests without it
    GET /meet/whoami, GET/PUT/DELETE /meet/<slot>, POST /meet/check
                          the meeting point for a home server reached from
                          away (meet.py): the address a request came from,
                          a server's sealed addresses for one of its devices
                          per slot, and whether the server answers from the
                          internet - the asker's own address alone
    POST /apple/waitlist  the waiting list for the Apple app's test
                          (waitlist.py): the form on /apple/, posted
                          without JavaScript, answered with the page - the
                          link that removes the address, or the form with
                          what to fix beside its field; the same page
                          whether the address was there or not
    GET/POST /apple/leave the removal link: GET asks, POST removes
    /android/waitlist, /android/leave
                          the same for the Android app's test, a list of
                          its own

/together/, /sync/, /meet/ and /feedback/report answer an app that says it is a
modified build (X-dopeIPTV-Build: modified) with 403 and the words it shows
(official.py); no header, as from older official apps, is fine. Only how
many were refused is kept, per day - the admin page shows it.

A tip is for the app, and nothing is given for it. Nothing about the
payer is kept here.

The payer tips in their own currency: the page picks it from where the
device says it is (nav.js), out of CURRENCIES below, and the amounts are
round ones in that currency - 30/50/100 kr, not 3 euro. A currency or
an amount outside that table is refused. The words are a tip's everywhere
(the receipt's "Tip for dopeIPTV", the buttons).

Standard library only (Python 3.9+). It listens on a Unix socket - no
network, so nothing outside the machine can reach it and a jail's loopback
does not matter; on the machine only nginx's workers (its group) and this
service may connect - and nginx passes /pay/ to it
(the content server's nginx file), with a rate limit in front.

    python3 donate.py --check     asks the running service how it is set up

Settings come from the environment, or from KEY=VALUE lines in the file
named by DONATE_CONFIG (default /usr/local/etc/iptv-donate.conf):

    STRIPE_SECRET_KEY_FILE  file holding dopeIPTV's own Stripe key (default
                            /usr/local/etc/iptv-donate.key): a restricted key
                            with PaymentIntents: Write (the tip dialog, which
                            includes reading them: the admin page, the push
                            notes), nothing else.
    STRIPE_PUBLISHABLE_KEY  pk_live_... (public; handed to the page)
    DONATE_CURRENCY         the currency when the page cannot tell (eur)
    DONATE_CURRENCIES       the ones offered, e.g. eur,sek,usd (default: all
                            of CURRENCIES)
    DONATE_COUNTRY          the account's country, for the wallets (SE)
    DONATE_MIN / DONATE_MAX / DONATE_PRESETS
                            override DONATE_CURRENCY's row of CURRENCIES
                            (minor units: 200 / 100000 / 300,500,1000,2500)
    DONATE_NAME             what the receipt says it was for ("Tip for dopeIPTV")
    DONATE_SUFFIX           added to the account's statement descriptor on card
                            statements (empty: the account's own, DOPEIPTV)
    DONATE_PMC              a payment method configuration (pmc_...) for the card
                            form: the set of methods made for dopeIPTV in the
                            Dashboard (Settings -> Payment methods). Empty: the
                            account's default set.
    DONATE_RETURN_URL       where Stripe sends the payer back after a payment
                            method that leaves the page (Klarna and the like)
    DONATE_ORIGIN           the site's origin; other origins are refused
    DONATE_PER_HOUR         PaymentIntents made in an hour, everyone together
                            (60): past it the dialog is busy until the hour
                            has room, and the admins' devices are told once
    STRIPE_API_VERSION      empty: the account's default
    LISTEN                  unix:/var/run/iptv_donate/donate.sock (default),
                            or host:port for TCP
    SOCKET_GROUP            the group nginx's workers run as (www): the socket
                            is 0660 and that group's (the rc file's folder,
                            iptv_donate_socket_group, names the same one).
                            Where it cannot be - no such group here, or one
                            this user may not give - the service does not
                            start, and says why. On a developer's machine
                            name a group of one's own (``id -gn``). The
                            socket is never open to every user.
    ADMIN_USERS             only until the new sign-in has its first admin,
                            and only with nginx's old password prompt still
                            in front: who of it may open /admin/. Empty (the
                            default): nobody - the first admin is then made
                            with admin_users.py invite. After that the
                            admins are <STATS_DIR>/admin-users.json's.
    STATS_IGNORE            addresses, networks or host names whose visits
                            stats_collect.py leaves out (your own)
    STATS_SOCKET            where nginx hands the statistics' lines, in a
                            datagram each: unix:/var/run/iptv_donate/stats.sock
                            (default; 0660, SOCKET_GROUP's like the other).
                            They wait in this service's memory and its own
                            thread counts them every minute - no log with
                            an address is written (stats_inbox.py)
    STATS_KEYS_DIR          a folder on a file system kept in memory (tmpfs)
                            where the statistics' month keys wait through a
                            restart; empty (the default), or a folder on a
                            disk: in this service's memory alone
    MEET_CHECK              1: /meet/check connects back to the asker to
                            see whether its home server answers (meet.py) -
                            only once the jail's firewall lets the service
                            out to ports 1024-65535 (DEPLOY.md); anything
                            else (the default): 503, the app says the check
                            is not there now
    STATS_DIR, DOWNLOADS_JSON  where stats_collect.py and sync-releases.sh keep
                            their counts (<site>/stats, <site>/downloads.json)
    REVIEWS_JSON            the reviews the front page may show (reviews.py
                            public()), written here whenever one comes in
                            or is marked, read by sync-releases.sh
                            (default <site>/reviews.json, its IPTV_REVIEWS)
    ADMIN_SESSION_KEY_FILE  the key that signs the admin's session cookie
                            (default <STATS_DIR>/admin-session.key, made on
                            first use). Deleting it signs every browser out.
    SITE_ROOT               where the site's site/ and public/ folders are
                            (default: this folder's parent) - the waiting
                            list's words and the page it answers with
    PUSH_CONTACT            who runs this, for the push services (a mailto:
                            or https URL; default DONATE_ORIGIN). The push key
                            and the devices live in STATS_DIR (push-vapid.pem,
                            push-subscriptions.json).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import signal
import socket
import socketserver
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# admin.py sits beside this file; -I (as rc.d starts it) leaves this
# directory off the path.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

STRIPE_PI = "https://api.stripe.com/v1/payment_intents"
STRIPE_PM = "https://api.stripe.com/v1/payment_methods/"
#: The wallets the tip dialog offers (nav.js turns Link and the browser's
#: own saved cards off): what /pay/wallet takes, and nothing else.
WALLETS = ("apple_pay", "google_pay")
#: The tip dialog's addresses before November 2026, for a page a browser
#: still holds from then: answered as the new ones. Out once no page that
#: old can be cached any longer (nginx's location for them goes with it).
OLD_PATHS = {"/donate/config": "/pay/config", "/donate/session": "/pay/session",
             "/donate/wallet": "/pay/wallet"}
_PM = re.compile(r"^pm_[A-Za-z0-9]{8,200}$")


CONFIG_FILE = os.environ.get("DONATE_CONFIG", "/usr/local/etc/iptv-donate.conf")


def _load_config() -> dict[str, str]:
    conf: dict[str, str] = {}
    try:
        with open(CONFIG_FILE, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                conf[key.strip()] = value.strip().strip('"').strip("'")
    except OSError:
        pass
    conf.update({k: v for k, v in os.environ.items()
                 if k.startswith(("STRIPE_", "DONATE_", "LISTEN", "SOCKET_", "STATS_", "ADMIN_", "DL_LOG",
                                  "DOWNLOADS_JSON", "SITE_HOST", "GEO_", "PUSH_"))})
    return conf


CONF = _load_config()


def _int(key: str, default: int) -> int:
    try:
        return int(CONF.get(key, default))
    except (TypeError, ValueError):
        return default


ORIGIN = CONF.get("DONATE_ORIGIN", "https://dopeiptv.org").rstrip("/")
API_VERSION = CONF.get("STRIPE_API_VERSION", "")

CURRENCIES: dict[str, dict[str, object]] = {
    k: {"presets": p, "min": lo, "max": hi} for k, (p, lo, hi) in {
        "eur": ([500, 1000, 2000, 5000], 200, 100000),
        "usd": ([500, 1000, 2000, 5000], 200, 100000),
        "gbp": ([400, 800, 1500, 4000], 200, 100000),
        "chf": ([500, 1000, 2000, 5000], 200, 100000),
        "sek": ([5000, 10000, 20000, 50000], 2000, 1000000),
        "nok": ([5000, 10000, 20000, 50000], 2000, 1000000),
        "dkk": ([4000, 7500, 15000, 40000], 1500, 750000),
        "pln": ([2000, 4000, 8000, 20000], 1000, 400000),
        "czk": ([12500, 25000, 50000, 125000], 5000, 2500000),
        "huf": ([200000, 400000, 800000, 2000000], 80000, 40000000),
        "ron": ([2500, 5000, 10000, 25000], 1000, 500000),
        "aud": ([800, 1500, 3000, 7500], 300, 150000),
        "cad": ([800, 1500, 3000, 7000], 300, 150000),
        "nzd": ([900, 1800, 3500, 9000], 300, 150000),
        "jpy": ([800, 1500, 3000, 8000], 300, 150000),
        "krw": ([8000, 15000, 30000, 80000], 3000, 1500000),
        "brl": ([3000, 6000, 12000, 30000], 1000, 600000),
        "mxn": ([10000, 20000, 40000, 100000], 4000, 2000000),
        "ils": ([2000, 4000, 8000, 20000], 800, 400000),
        "cny": ([4000, 8000, 16000, 40000], 1500, 800000),
        "hkd": ([4000, 8000, 16000, 40000], 1500, 800000),
        "twd": ([15000, 30000, 60000, 150000], 7000, 3500000),
        "sgd": ([800, 1500, 3000, 7000], 300, 150000),
        "inr": ([50000, 100000, 200000, 500000], 15000, 10000000),
        "idr": ([10000000, 20000000, 40000000, 100000000], 3000000, 2000000000),
        "thb": ([20000, 40000, 80000, 200000], 7000, 4000000),
        "vnd": ([150000, 300000, 600000, 1500000], 50000, 30000000),
        "php": ([30000, 60000, 120000, 300000], 10000, 6000000),
        "myr": ([2500, 5000, 10000, 25000], 1000, 500000),
        "pkr": ([150000, 300000, 600000, 1500000], 50000, 30000000),
        "aed": ([2000, 4000, 8000, 20000], 800, 400000),
        "sar": ([2000, 4000, 8000, 20000], 800, 400000),
        "egp": ([25000, 50000, 100000, 250000], 10000, 5000000),
        "try": ([25000, 50000, 100000, 250000], 10000, 5000000),
        "uah": ([25000, 50000, 100000, 250000], 10000, 5000000),
        "rsd": ([60000, 120000, 240000, 600000], 25000, 12000000),
        "zar": ([10000, 20000, 40000, 100000], 4000, 2000000),
        "kes": ([70000, 140000, 280000, 700000], 30000, 14000000),
        "tzs": ([1500000, 3000000, 6000000, 15000000], 600000, 300000000),
        "cop": ([2000000, 4000000, 8000000, 20000000], 800000, 400000000),
        "clp": ([5000, 10000, 20000, 50000], 2000, 1000000),
    }.items()}
# Two-decimal for Stripe, but nobody pays a fraction: whole units only.
WHOLE_UNITS = {"huf", "twd", "idr"}

CURRENCY = CONF.get("DONATE_CURRENCY", "eur").lower()
_offered = [c.strip().lower() for c in CONF.get("DONATE_CURRENCIES", "").split(",") if c.strip()]
if _offered:
    CURRENCIES = {k: v for k, v in CURRENCIES.items() if k in _offered or k == CURRENCY}
_row = CURRENCIES.setdefault(CURRENCY, {"presets": [500, 1000, 2000, 5000], "min": 200, "max": 100000})
if "DONATE_MIN" in CONF:
    _row["min"] = _int("DONATE_MIN", 200)
if "DONATE_MAX" in CONF:
    _row["max"] = _int("DONATE_MAX", 100000)
if CONF.get("DONATE_PRESETS"):
    _row["presets"] = [int(x) for x in CONF["DONATE_PRESETS"].split(",") if x.strip().isdigit()]
COUNTRY = CONF.get("DONATE_COUNTRY", "SE").upper()
NAME = CONF.get("DONATE_NAME", "Tip for dopeIPTV")
PMC = [CONF.get("DONATE_PMC", "").strip()]        # emptied if Stripe refuses it
SUFFIX = [CONF.get("DONATE_SUFFIX", "").strip()[:22]]   # likewise
RETURN_URL = CONF.get("DONATE_RETURN_URL", "https://dopeiptv.org/support/?tipped=1")
ORIGIN = CONF.get("DONATE_ORIGIN", "https://dopeiptv.org").rstrip("/")
PUBLISHABLE = CONF.get("STRIPE_PUBLISHABLE_KEY", "")


def _secret() -> str:
    path = CONF.get("STRIPE_SECRET_KEY_FILE", "/usr/local/etc/iptv-donate.key")
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


# A second line of defence behind nginx's limit: sessions per address.
_SEEN: dict[str, list[float]] = {}
_LOCK = threading.Lock()
WINDOW, PER_WINDOW = 600.0, 12
FEEDBACK_PER_WINDOW = 20          # reports from one address in WINDOW (many can share one)
# A mobile network puts many households behind one address, so an address and a
# network have room for many, and each household's slot a limit of its own.
SYNC_PER_WINDOW = 1200            # sync requests from one address in WINDOW
SYNC_SLOT_PER_WINDOW = 120        # requests with a slot's own credential in WINDOW
# Anyone may store, so writes have limits of their own: a computer writes
# half a minute after a change at the most, and a household has one slot.
SYNC_WRITES_PER_WINDOW = 300      # PUTs and DELETEs from one address in WINDOW
SYNC_SLOT_WRITES_PER_WINDOW = 60  # PUTs with a slot's own credential in WINDOW
SYNC_NEW_PER_DAY = 100            # new slots from one address in a day
# A pair code's package (sync_pair.py): the computer that made one looks
# every five seconds whether it was taken, for ten minutes at the most.
PAIR_PER_WINDOW = 1200            # pair requests from one address in WINDOW
PAIR_NEW_PER_DAY = 100            # packages one address hands over in a day
DAY = 86400.0
# Watch together: a member asks every 25 s or so, and again for each message
# the others send - a room of eight on one address stays well under this.
TOGETHER_PER_WINDOW = 1200
TOGETHER_NEW_PER_WINDOW = 30      # rooms one address opens in WINDOW
# The waiting list: a person sends the form once, or a few times for a
# typo; many share an address. Joining and leaving count together.
WAITLIST_PER_WINDOW = 10
# What everyone shares - a day's reports, the rooms, sync's disk, the
# waiting list - has a budget per network as well (asker.network: an IPv4
# address's /24, an IPv6 one's /64), so a handful of neighbouring addresses
# cannot take it between them. Each is held in memory for a day, as the
# daily limits above are.
FEEDBACK_NET_KEEP = 64            # how many of a network's reports today are told apart (feedback.py)
REVIEWS_PER_WINDOW = 6            # reviews from one address in WINDOW (reviews.py: 3 a day a network)
REVIEWS_BODY = 16384              # a review's request: 1000 letters escaped (an emoji twelve bytes), a name
SYNC_BYTES_PER_DAY = 512 << 20    # bytes one network writes to sync in a day (a household's KBs)
# The meeting point (meet.py): a home server writes a slot per device (64 at
# most) every six hours and when its addresses change; a device away reads
# its own now and then; a server asks whoami as often as it writes.
MEET_PER_WINDOW = 600             # meeting point requests from one address in WINDOW
MEET_WRITES_PER_WINDOW = 300      # PUTs and DELETEs from one address in WINDOW
MEET_NEW_PER_DAY = 256            # new slots from one address in a day (a few servers)
MEET_BYTES_PER_DAY = 16 << 20     # bytes one network writes to the meeting point in a day
MEET_CHECKS_PER_WINDOW = 6        # checks one address asks for in WINDOW (each connects back)
WAITLIST_NET_PER_DAY = 20         # addresses one network puts on the waiting list in a day


_SPAN: dict[str, float] = {}       # a limit's own window, where it is not WINDOW
_SPENT: dict[str, list] = {}       # a daily byte budget: key -> [since, bytes]


_SWEPT = [0.0]
_WAITLIST_LOOKED = [0.0]
#: How soon an address whose window has passed is forgotten.
FORGET_EVERY = 60.0


def _forget_quiet(now: float) -> int:
    """The addresses whose last request is older than their limit's window,
    forgotten: an address is held only as long as its limit needs it - ten
    minutes, a day for the daily ones - and a minute more at the most.
    Under _LOCK. How many went."""
    _SWEPT[0] = now
    gone = [k for k, v in _SEEN.items() if not v or now - v[-1] > _SPAN.get(k, WINDOW)]
    for key in gone:
        _SEEN.pop(key, None)
        _SPAN.pop(key, None)
    spent = [k for k, (since, _n) in _SPENT.items() if now - since > DAY]
    for key in spent:
        _SPENT.pop(key, None)
    return len(gone) + len(spent)


def _forget_loop() -> None:
    """Every FORGET_EVERY: the quiet addresses forgotten, requests or none -
    the limits' here, and the failed sign-in tries' (admin_auth) - and the
    pair codes' packages that ran out (sync_pair)."""
    while True:
        time.sleep(FORGET_EVERY)
        with _LOCK:
            _forget_quiet(time.monotonic())
        DOWNLOADS_ONCE.sweep()               # yesterday's download marks, key and all
        try:
            # A pair code's package gone within a minute of its ten, asked
            # for or not (sync_pair.py).
            import sync_pair
            sync_pair.PAIRS.sweep()
        except Exception as e:  # noqa: BLE001 - the loop keeps its minute
            _fault(e, "the pair codes")
        try:
            import admin_auth
            admin_auth.forget()
        except Exception as e:  # noqa: BLE001 - the loop keeps its minute
            _fault(e, "forgetting")
        # The waiting list deleted when its time is up, asked or not - looked
        # at once an hour.
        if time.time() - _WAITLIST_LOOKED[0] >= 3600:
            _WAITLIST_LOOKED[0] = time.time()
            try:
                import waitlist
                for app in waitlist.APPS:
                    _waitlist(app).closed(time.time(), waitlist.in_store(_site_root(), app))
            except Exception as e:  # noqa: BLE001 - the loop keeps its minute
                _fault(e, "the waiting list's end")


def _allowed(addr: str, most: int = PER_WINDOW, window: float = WINDOW) -> bool:
    now = time.monotonic()
    with _LOCK:
        hits = [t for t in _SEEN.get(addr, []) if now - t < window]
        if window != WINDOW:
            _SPAN[addr] = window
        if len(hits) >= most:
            _SEEN[addr] = hits
            return False
        hits.append(now)
        _SEEN[addr] = hits
        if len(_SEEN) > 5000 or now - _SWEPT[0] >= FORGET_EVERY:
            _forget_quiet(now)
        return True


def _full(key: str, most: int, window: float = WINDOW) -> bool:
    """Whether *key* has had its *most* in the last *window* - looked at
    alone, this time not counted (_count does, once a request has shown it
    may count)."""
    now = time.monotonic()
    with _LOCK:
        return sum(1 for t in _SEEN.get(key, []) if now - t < window) >= most


def _count(key: str, most: int, window: float = DAY) -> int:
    """How many times *key* came in the last *window*, this time counted -
    told apart up to *most* (a count past it says *most* + 1): a daily
    budget's count, held as _allowed holds its address."""
    now = time.monotonic()
    with _LOCK:
        hits = [t for t in _SEEN.get(key, []) if now - t < window]
        hits.append(now)
        _SEEN[key] = hits[-(most + 1):]
        _SPAN[key] = window
        if len(_SEEN) > 5000 or now - _SWEPT[0] >= FORGET_EVERY:
            _forget_quiet(now)
        return len(hits)


def _spend(key: str, size: int, most: int) -> bool:
    """Whether *size* bytes more fit in *key*'s budget of *most* a day
    (counted from its first spending): spent if they do."""
    now = time.monotonic()
    with _LOCK:
        since, spent = _SPENT.get(key) or (now, 0)
        if now - since > DAY:
            since, spent = now, 0
        if spent + size > most:
            _SPENT[key] = [since, spent]
            return False
        _SPENT[key] = [since, spent + size]
        return True


def _plain(text: object, most: int = 80) -> str:
    """*text* for the service's log: at most *most* printable ASCII
    characters. Whatever a request says of itself (where it comes from, what
    it asks for) is anyone's to choose - never a way to write lines of
    their own into the log, or to fill it."""
    return re.sub(r"[^\x20-\x7e]", "?", str(text))[:most]


_FAULTS: dict = {}          # (what, where) -> [when last said, how many since]
FAULT_EVERY = 3600.0


def _fault(e: BaseException, what: str) -> None:
    """Something that should not happen, said in the log by its kind and
    place - never with its words, which can hold what a request sent - and
    the same one at most once an hour, with how often it came meanwhile: a
    request that finds a fault cannot fill the log by asking again."""
    tb, where = e.__traceback__, "?"
    while tb is not None:                   # the innermost place in this service's own files
        name = tb.tb_frame.f_code.co_filename
        if os.path.dirname(os.path.abspath(name)) == os.path.dirname(os.path.abspath(__file__)):
            where = f"{os.path.basename(name)}:{tb.tb_lineno}"
        tb = tb.tb_next
    key = (what, type(e).__name__, where)
    now = time.monotonic()
    with _LOCK:
        if len(_FAULTS) > 500:
            _FAULTS.clear()
        seen = _FAULTS.setdefault(key, [None, 0])
        seen[1] += 1
        if seen[0] is not None and now - seen[0] < FAULT_EVERY:
            return
        n, seen[0], seen[1] = seen[1], now, 0
    print(f"[donate] {what}: {type(e).__name__} at {where}" + (f" ({n} times since last said)" if n > 1 else ""),
          file=sys.stderr, flush=True)


def _said_once(line: str) -> None:
    """*line* in the log, the same one at most once an hour."""
    now = time.monotonic()
    with _LOCK:
        if len(_FAULTS) > 500:
            _FAULTS.clear()
        seen = _FAULTS.setdefault(("said", line), [None, 0])
        if seen[0] is not None and now - seen[0] < FAULT_EVERY:
            return
        seen[0] = now
    print(f"[donate] {line}", file=sys.stderr, flush=True)


def _stripe_said(body: object) -> str:
    """Why Stripe refused, in its own fixed words (type, code, decline code,
    the field) - never its sentence, which can repeat what the payer typed
    (an e-mail address it found wrong)."""
    err = (body.get("error") or {}) if isinstance(body, dict) else {}
    if not isinstance(err, dict):
        return ""
    return " ".join(_plain(err[k], 40) for k in ("type", "code", "decline_code", "param") if err.get(k))


#: Tries of one Stripe call whose answer never came, and the wait before each
#: new one: within what the page and nginx wait for (three of 15 s at the most).
STRIPE_TRIES = 3
STRIPE_AGAIN_S = 0.5


def _post(url: str, form: dict | None, key: str) -> tuple[int, dict]:
    """A Stripe call: POST *form*, or GET when *form* is None. One cut off
    before its answer is made again under the same Idempotency-Key: Stripe
    answers it with what it did the first time, so a payment it took already
    is said to be taken, never made twice nor called failed. (0, error) when
    no answer came at all."""
    once = "" if form is None else secrets.token_hex(16)
    for n in range(STRIPE_TRIES):
        if n:
            time.sleep(STRIPE_AGAIN_S * n)
        status, body = _post_once(url, form, key, once)
        # 409: the first try is still being worked on there.
        if status not in (0, 409):
            break
    return status, body


def _post_once(url: str, form: dict | None, key: str, once: str) -> tuple[int, dict]:
    req = urllib.request.Request(
        url, data=None if form is None else urllib.parse.urlencode(form).encode(),
        method="GET" if form is None else "POST",
        headers={"Authorization": "Bearer " + key,
                 "Content-Type": "application/x-www-form-urlencoded"})
    if API_VERSION:
        req.add_header("Stripe-Version", API_VERSION)
    if once:
        req.add_header("Idempotency-Key", once)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except (OSError, http.client.HTTPException, ValueError):
            return e.code, {}
    except (OSError, http.client.HTTPException, ValueError) as e:
        return 0, {"error": {"message": str(e)}}


# -- PaymentIntents ----------------------------------------------------------------

#: PaymentIntents made in an hour, everyone together. Someone testing stolen
#: cards uses a tip form for it - each try a PaymentIntent, from as many
#: addresses as they have, so the per-address limits alone do not hold them;
#: real tips come a few a day. Past it /pay/ answers 503 "busy" until the
#: hour has room again, and the admins' devices are told, once an hour at
#: the most. Nothing about who asked is kept: the times alone.
PAY_PER_HOUR = _int("DONATE_PER_HOUR", 60)
_PAID: list[float] = []
_PAY_TOLD = [-1e18]


def pay_room() -> bool:
    """Whether one more PaymentIntent fits in the last hour's PAY_PER_HOUR:
    counted if it does; the admins told when it does not."""
    now = time.monotonic()
    with _LOCK:
        _PAID[:] = [t for t in _PAID if now - t < 3600]
        if len(_PAID) < PAY_PER_HOUR:
            _PAID.append(now)
            return True
        tell = now - _PAY_TOLD[0] >= 3600
        if tell:
            _PAY_TOLD[0] = now
    if tell:
        print(f"[support] {PAY_PER_HOUR} payment forms in the last hour - /pay/ busy until there is room",
              file=sys.stderr, flush=True)
        if push_ready():
            threading.Thread(target=push, args=(
                "Tips paused for now",
                f"{PAY_PER_HOUR} payment forms in the last hour - more than tips ever bring. "
                "Someone may be testing cards: look at Stripe's payments (Radar).",
                "/admin/#payments", "pay-ceiling"), daemon=True).start()
    return False


def _intent(form: dict, key: str) -> tuple[int, dict]:
    """POST a PaymentIntent with this site's extras - the statement suffix
    and the payment method configuration. One Stripe refuses (by name in its
    error) is left out from then on and the call made again, so neither can
    stop a payment."""
    while True:
        full = dict(form)
        if SUFFIX[0]:
            full["statement_descriptor_suffix"] = SUFFIX[0]
        if PMC[0] and "payment_method" not in form:
            full["payment_method_configuration"] = PMC[0]
        status, body = _post(STRIPE_PI, full, key)
        if status == 200:
            return status, body
        err = (body.get("error") or {}) if isinstance(body, dict) else {}
        said = str(err.get("param") or "") + " " + str(err.get("message") or "")
        for name, box in (("statement_descriptor_suffix", SUFFIX), ("payment_method_configuration", PMC)):
            if status == 400 and box[0] and name in said:
                print(f"[donate] leaving out {name} {box[0]}: {str(err.get('message', ''))[:200]}",
                      file=sys.stderr, flush=True)
                box[0] = ""
                break
        else:
            return status, body




def wallet_pay(amount: int, currency: str, method: str, email: str, name: str) -> tuple[int, dict]:
    """Apple Pay / Google Pay: confirm a PaymentIntent with the payment
    method the wallet handed the page. Without redirects - a wallet card
    needs none - so the answer is final, or 3-D Secure for the page.

    Only a card from one of WALLETS, as Stripe says it is: a card typed in
    on some other page with this site's publishable key is never charged
    here. And a refusal says only that - never Stripe's reason, so this is
    no way to learn which stolen card works."""
    key = _secret()
    if not key:
        return 503, {"error": "not configured"}
    if not _PM.match(method):
        return 400, {"error": "payment method"}
    status, pm = _post(STRIPE_PM + method, None, key)
    wallet = ((pm.get("card") or {}).get("wallet") or {}).get("type") if isinstance(pm, dict) else None
    if status != 200 or pm.get("type") != "card" or wallet not in WALLETS:
        print(f"[support] wallet refused: {status} {str(pm.get('type') if isinstance(pm, dict) else '')[:20]}"
              f" {str(wallet)[:20]}", file=sys.stderr, flush=True)
        return (402, {"error": "declined"}) if status == 200 or status == 404 else (502, {"error": "stripe"})
    form = {
        "amount": str(amount),
        "currency": currency,
        "payment_method": method,
        "confirm": "true",
        "automatic_payment_methods[enabled]": "true",
        "automatic_payment_methods[allow_redirects]": "never",
        "description": NAME,
        "metadata[source]": "dopeiptv.org tip dialog (wallet)",
    }
    if email:
        form["receipt_email"] = email
    if name:
        form["metadata[name]"] = name[:100]
    status, body = _intent(form, key)
    if status == 200:
        state = body.get("status")
        if state == "succeeded" or state == "processing":
            return 200, {"ok": True}
        if state == "requires_action" and body.get("client_secret"):
            return 200, {"action": body["client_secret"]}
    err = (body.get("error") or {}) if isinstance(body, dict) else {}
    print(f"[support] wallet {status}: {_stripe_said(body)}", file=sys.stderr, flush=True)
    # A decline is said as one, never why: the reason stays in the log.
    if err.get("type") == "card_error":
        return 402, {"error": "declined"}
    return 502, {"error": "stripe"}


def create_session(amount: int, currency: str) -> tuple[int, dict]:
    """The PaymentIntent the card form pays: Stripe's Payment Element shows
    the methods of the payment method configuration (DONATE_PMC, else the
    account's default) and confirms it in the browser."""
    key = _secret()
    if not key or not PUBLISHABLE:
        return 503, {"error": "not configured"}
    form = {
        "amount": str(amount),
        "currency": currency,
        "automatic_payment_methods[enabled]": "true",
        "description": NAME,
        "metadata[source]": "dopeiptv.org tip dialog",
    }
    status, body = _intent(form, key)
    if status == 200 and body.get("client_secret"):
        return 200, {"clientSecret": body["client_secret"], "publishableKey": PUBLISHABLE}
    err = (body.get("error") or {}) if isinstance(body, dict) else {}
    print(f"[support] payment intent {status}: {str(err.get('message', ''))[:300]}",
          file=sys.stderr, flush=True)
    return 502, {"error": "stripe"}



# -- the admin's session -------------------------------------------------------
# The admins and how they sign in (passkeys, a password and an authenticator
# code, invites) are admin_auth.py's. Signed in, a browser gets a cookie
# signed with a key of the server's own, and nginx (auth_request to
# /admin-session) lets it in on that alone, for as long as a browser keeps a
# cookie (400 days, renewed by every visit). Deleting the key signs every
# browser out. Until admin_auth has its first admin, nginx's old password
# prompt and its cookie still let the owner in - to make that first invite.
#: __Host-: set only over https by this host itself, for the whole site and
#: no subdomain - nothing else can put a cookie of this name in front of a
#: browser's own. HttpOnly, so the site's pages (and Stripe.js on them)
#: cannot read it. Until December 2026 it was iptv_admin, for /admin/: that
#: one is taken away where it comes, and its browser signs in once more.
SESSION_COOKIE = "__Host-iptv_admin"
OLD_SESSION_COOKIE = "iptv_admin"
SESSION_SECS = 400 * 86400
#: The admin page's own policy, sent with each of its answers beside the
#: site's (both hold): nothing from anywhere but this site - the site's
#: policy lets the tip dialog load Stripe, the admin page has no use for it.
ADMIN_CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
             "connect-src 'self'; frame-src 'none'; font-src 'self'; object-src 'none'; "
             "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
#: The changes to who can sign in that ask for the passkey or password again
#: first (admin_auth: confirm_*), and how the page is told to ask.
CONFIRM_FIRST = ("invite", "passkey-options", "passkey-add", "password-remove", "remove")
CONFIRM_ASK = {"error": "Confirm it is you first.", "confirm": True}
#: Tells the site's own pages that this browser is the owner's, so that only
#: its pages ask /admin/news. No secret; the answer is the session's to give.
#: Readable by the page's scripts - so nav.js takes it away before it loads
#: Stripe.js, which would read it there too (the next visit to /admin/
#: gives it back).
HINT_COOKIE = "iptv_admin_hint"
#: That this browser has signed in as an admin before (admin_auth's
#: known_mark): the failures on that admin's name, from anywhere, never
#: hold its password sign-in back. Sent to the sign-in alone; kept through
#: signing out (it is no session), worth nothing after signing out
#: everywhere.
KNOWN_COOKIE = "__Secure-iptv_admin_known"
#: How far back the owner's note on the site looks.
NEWS_DAYS = 14


def _auth():
    """admin_auth, set up for this service (loaded on first use)."""
    import admin_auth
    if not admin_auth._CFG["path"]:
        admin_auth.configure(_stats_dir(), ORIGIN, _session_key())
    return admin_auth


def _is_admin(user: str) -> bool:
    """Whether *user* is an admin: one of admin_auth's - or, while it has
    none yet, one named in ADMIN_USERS (nginx's old password prompt then
    names them). With no admin and nobody named there, nobody is: an empty
    or lost admin file must never mean that whoever says a name is one."""
    auth = _auth()
    if auth.has_users():
        return auth.is_admin(user)
    allowed = [u.strip() for u in CONF.get("ADMIN_USERS", "").split(",") if u.strip()]
    return bool(user) and user in allowed
_USER_OK = re.compile(r"^[A-Za-z0-9_.@-]{1,64}$")


def _stats_dir() -> str:
    if CONF.get("STATS_DIR"):
        return CONF["STATS_DIR"]
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "stats")


def _reviews_json() -> str:
    """The site's reviews.json (REVIEWS_JSON): what the front page may show,
    beside downloads.json, for sync-releases.sh."""
    import admin
    return CONF.get("REVIEWS_JSON", os.path.join(admin.SITE, "reviews.json"))


def _site_root() -> str:
    """Where the site's files are: site/ (its words, apple.json) and
    public/ (its pages) - the service's own folder's parent, as admin.py
    has it, unless SITE_ROOT names another."""
    if CONF.get("SITE_ROOT"):
        return CONF["SITE_ROOT"]
    import admin
    return admin.SITE


_WAITLISTS: dict = {}


def _waitlist(app: str = "apple"):
    """An app's waiting list (waitlist.py), beside the statistics: one
    object, so one lock, for every request."""
    import waitlist
    folder = _stats_dir()
    if (folder, app) not in _WAITLISTS:
        _WAITLISTS[folder, app] = waitlist.WaitList(folder, app)
    return _WAITLISTS[folder, app]


def _session_key() -> bytes:
    """The key the session cookies are signed with: the file's, made on
    first use. Never a short or empty one - a file left empty (a full disk
    the moment it was made, a hand that emptied it) used to be read as the
    key, and a cookie signed with an empty key is anyone's to make. A file
    without a whole key is made anew: written in full beside itself and put
    in place in one step (which signs every browser out, as deleting the
    file does)."""
    path = CONF.get("ADMIN_SESSION_KEY_FILE") or os.path.join(_stats_dir(), "admin-session.key")

    def read() -> str:
        try:
            with open(path, encoding="ascii") as fh:
                return fh.read().strip()
        except (FileNotFoundError, UnicodeDecodeError):
            return ""
    key = read()
    if len(key) >= 32:
        return key.encode()
    with _LOCK:
        key = read()                        # another request made it just now
        if len(key) >= 32:
            return key.encode()
        os.makedirs(os.path.dirname(path) or ".", mode=0o700, exist_ok=True)
        tmp = f"{path}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="ascii") as fh:
                fh.write(secrets.token_hex(32) + "\n")
            if os.path.exists(path):
                os.replace(tmp, path)       # in place of a file that holds no key
            else:
                try:
                    os.link(tmp, path)      # only if no other process made one meanwhile
                except FileExistsError:
                    pass
                os.unlink(tmp)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        key = read()
    if len(key) < 32:
        raise RuntimeError("the admin session key could not be kept")
    return key.encode()


def _session_sign(user: str, until: int) -> str:
    msg = f"{user}.{until}".encode()
    return hmac.new(_session_key(), msg, hashlib.sha256).hexdigest()


def session_cookie(user: str, carry: str = "") -> str | None:
    """A session cookie for *user*: a new session, or - *carry*, the session
    cookie the browser came with - that same session for another 400 days."""
    auth = _auth()
    if auth.has_users():
        try:
            return auth.session_cookie(user, carry)
        except auth.AuthError:
            return None
    if not _USER_OK.match(user):
        return None
    until = int(time.time()) + SESSION_SECS
    return f"{user}.{until}.{_session_sign(user, until)}"


def session_of(cookie_header: str) -> tuple[str, str]:
    """(the admin a valid session cookie names, that cookie's value), or
    ("", ""). Every cookie of the name is looked at, a few at the most: one
    that names nobody, put before the browser's own by someone else, does
    not hide it."""
    auth = _auth()
    seen = 0
    for part in (cookie_header or "").split(";"):
        name, _, value = part.strip().partition("=")
        if name != SESSION_COOKIE:
            continue
        seen += 1
        if seen > 4:
            break
        if auth.has_users():
            user = auth.session_user(value)
            if user:
                return user, value
            continue
        user, _, rest = value.partition(".")
        until, _, sig = rest.partition(".")
        if not _USER_OK.match(user) or not re.fullmatch(r"[0-9]{1,12}", until) or int(until) < time.time():
            continue
        if hmac.compare_digest(sig, _session_sign(user, int(until))):
            return user, value
    return "", ""


def session_user(cookie_header: str) -> str:
    """The admin a valid session cookie names, or ""."""
    return session_of(cookie_header)[0]


# -- telling the owner support came in: Web Push ----------------------------
# The admin page turns notifications on per device (the browser's own push
# service: Apple's, Google's, Mozilla's, Microsoft's). This service signs each
# push with a key of its own (VAPID, made on first use) and encrypts it for
# that device (RFC 8291) - no third party in between that can read it.
try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except BaseException as e:  # noqa: BLE001 - missing or broken (a Rust panic is no Exception):
    if isinstance(e, (KeyboardInterrupt, SystemExit)):    # support must work on regardless,
        raise                                             # the admin page says what to install
    ec = None

PUSH_CONTACT = CONF.get("PUSH_CONTACT", "").strip() or ORIGIN
PUSH_EVERY = 90             # seconds between looks at Stripe
PUSH_MAX = 20               # devices kept
_PUSH_LOCK = threading.Lock()
_VAPID: list = []
_ZERO_DECIMAL = {"bif", "clp", "djf", "gnf", "jpy", "kmf", "krw", "mga", "pyg", "rwf",
                 "ugx", "vnd", "vuv", "xaf", "xof", "xpf"}


def _amount_text(minor: int, currency: str) -> str:
    cur = currency.lower()
    if cur in _ZERO_DECIMAL:
        return f"{minor:,} {currency.upper()}".replace(",", " ")
    major = minor / 100
    text = f"{major:,.2f}".replace(",", " ").removesuffix(".00")
    return f"{text} {currency.upper()}"


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def push_ready() -> bool:
    return ec is not None


def _vapid():
    """This service's push key: made on first use, kept in STATS_DIR (600)."""
    with _PUSH_LOCK:
        if _VAPID:
            return _VAPID[0]
        path = os.path.join(_stats_dir(), "push-vapid.pem")
        try:
            with open(path, "rb") as fh:
                key = serialization.load_pem_private_key(fh.read(), None)
        except (FileNotFoundError, ValueError) as e:
            if isinstance(e, ValueError):
                print("[donate] the push key could not be read: a new one is made - turn notifications "
                      "on again on each device", file=sys.stderr, flush=True)
            key = ec.generate_private_key(ec.SECP256R1())
            pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption())
            tmp = path + ".tmp"                 # whole, or not there: never half a key
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(pem)
            os.replace(tmp, path)
        _VAPID.append(key)
        return key


def push_key() -> str:
    """The public half: the page's applicationServerKey."""
    return _b64u(_vapid().public_key().public_bytes(serialization.Encoding.X962,
                                                     serialization.PublicFormat.UncompressedPoint))


def _subs_path() -> str:
    return os.path.join(_stats_dir(), "push-subscriptions.json")


def push_subs() -> list:
    try:
        with open(_subs_path(), encoding="utf-8") as fh:
            got = json.load(fh)
        return [s for s in got if isinstance(s, dict) and s.get("endpoint")] if isinstance(got, list) else []
    except (OSError, ValueError):
        return []


def _save_subs(subs: list) -> None:
    path = _subs_path()
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(subs, fh)
    os.replace(tmp, path)


#: The browsers' push services, the only places a push goes: Google's (Chrome,
#: Edge on Android, Samsung, Opera...), Mozilla's, Apple's, Microsoft's.
PUSH_HOSTS = ("fcm.googleapis.com", "android.googleapis.com", "updates.push.services.mozilla.com")
PUSH_SUFFIXES = (".push.apple.com", ".notify.windows.com")


def push_host_ok(endpoint: str) -> bool:
    """Whether *endpoint* is a browser push service's, over https on its
    own port: no other address is ever kept or sent to."""
    try:
        u = urllib.parse.urlsplit(endpoint)
        port = u.port
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    return (u.scheme == "https" and not u.username and not u.password and port in (None, 443)
            and (host in PUSH_HOSTS or host.endswith(PUSH_SUFFIXES)))


def push_add(sub: dict, label: str) -> bool:
    """Keep one device's subscription (the same endpoint again replaces it)."""
    endpoint = str((sub or {}).get("endpoint") or "")
    keys = (sub or {}).get("keys") or {}
    try:
        ok = (push_host_ok(endpoint) and len(endpoint) < 1200
              and len(_unb64u(str(keys.get("p256dh") or ""))) == 65
              and len(_unb64u(str(keys.get("auth") or ""))) == 16)
    except (ValueError, TypeError):
        ok = False
    if not ok:
        return False
    with _PUSH_LOCK:
        subs = [s for s in push_subs() if s["endpoint"] != endpoint]
        subs.append({"endpoint": endpoint, "p256dh": keys["p256dh"], "auth": keys["auth"],
                     "label": re.sub(r"[^\w .,()/+-]", "", str(label or ""))[:60], "added": int(time.time())})
        _save_subs(subs[-PUSH_MAX:])
    return True


def push_remove(endpoints: list) -> None:
    with _PUSH_LOCK:
        subs = push_subs()
        kept = [s for s in subs if s["endpoint"] not in endpoints]
        if len(kept) != len(subs):
            _save_subs(kept)


def _encrypt(p256dh: str, auth: str, payload: bytes) -> bytes:
    """RFC 8291 (aes128gcm): only the device that subscribed can read it."""
    ua_pub, secret = _unb64u(p256dh), _unb64u(auth)
    mine = ec.generate_private_key(ec.SECP256R1())
    as_pub = mine.public_key().public_bytes(serialization.Encoding.X962,
                                            serialization.PublicFormat.UncompressedPoint)
    shared = mine.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub))

    def hkdf(salt: bytes, ikm: bytes, info: bytes, n: int) -> bytes:
        prk = hmac.new(salt, ikm, hashlib.sha256).digest()
        return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()[:n]

    ikm = hkdf(secret, shared, b"WebPush: info\x00" + ua_pub + as_pub, 32)
    salt = secrets.token_bytes(16)
    cek = hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    body = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)
    return salt + (4096).to_bytes(4, "big") + bytes([len(as_pub)]) + as_pub + body


def _vapid_auth(endpoint: str) -> str:
    u = urllib.parse.urlsplit(endpoint)
    enc = lambda d: _b64u(json.dumps(d, separators=(",", ":")).encode())  # noqa: E731
    head = enc({"typ": "JWT", "alg": "ES256"}) + "." + enc(
        {"aud": f"{u.scheme}://{u.netloc}", "exp": int(time.time()) + 12 * 3600, "sub": PUSH_CONTACT})
    r, s = decode_dss_signature(_vapid().sign(head.encode(), ec.ECDSA(hashes.SHA256())))
    return f"vapid t={head}.{_b64u(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}, k={push_key()}"


def push(title: str, body: str, url: str = "/admin/#payments", tag: str = "") -> tuple:
    """To every device that turned notifications on: (how many took it, why
    not, "" when all did). A device its push service no longer knows (404,
    410: notifications turned off, the browser reset) is forgotten."""
    if not push_ready():
        return 0, "the server lacks Python's cryptography package"
    subs = push_subs()
    if not subs:
        return 0, "no device has turned notifications on"
    payload = json.dumps({"title": title, "body": body, "url": url, "tag": tag}).encode("utf-8")
    sent, gone, why = 0, [], ""
    for s in subs:
        host = urllib.parse.urlsplit(s["endpoint"]).netloc
        if not push_host_ok(s["endpoint"]):
            why = f"{_plain(host, 60)} is no browser's push service - not sent"
            continue
        try:
            req = urllib.request.Request(s["endpoint"], data=_encrypt(s["p256dh"], s["auth"], payload),
                                         method="POST", headers={
                                             "Authorization": _vapid_auth(s["endpoint"]),
                                             "Content-Encoding": "aes128gcm",
                                             "Content-Type": "application/octet-stream",
                                             "TTL": "86400", "Urgency": "high"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                resp.read()
            sent += 1
        except urllib.error.HTTPError as e:
            if e.code in (404, 410):
                gone.append(s["endpoint"])
            else:
                why = f"{host} answered {e.code}"
        except (urllib.error.URLError, TimeoutError, ValueError, OSError) as e:
            why = f"{host}: {getattr(e, 'reason', '') or e}"[:200]
    if gone:
        push_remove(gone)
    if why:
        print(f"[donate] push not sent: {why}", file=sys.stderr, flush=True)
    return sent, why


#: Reports reach the admins' devices one notice at a time: the first at
#: once, those after it within this many seconds as one "N more" at its end.
FEEDBACK_PUSH_GAP = 300
_FB_PUSH: dict = {"last": -1e18, "waiting": 0, "lock": threading.Lock()}


def _paced(st: dict, gap: float, title: str, body: str, url: str, tag: str, more) -> bool:
    """A notice to the devices, never a stream of them: told at once when
    none of its kind was told within *gap* seconds, else counted into the one
    notice that comes when the gap is over - ``more(n)`` gives its title and
    words. Whether this one went at once."""
    with st["lock"]:
        now = time.monotonic()
        if not st["waiting"] and now - st["last"] >= gap:
            st["last"] = now
            now_one = True
        else:
            st["waiting"] += 1
            if st["waiting"] == 1:
                later = threading.Timer(max(1.0, st["last"] + gap - now),
                                        _paced_more, args=(st, url, tag, more))
                later.daemon = True
                later.start()
            now_one = False
    if now_one:
        threading.Thread(target=push, args=(title, body, url, tag), daemon=True).start()
    return now_one


def _paced_more(st: dict, url: str, tag: str, more) -> None:
    with st["lock"]:
        n, st["waiting"], st["last"] = st["waiting"], 0, time.monotonic()
    if n:
        title, body = more(n)
        push(title, body, url, tag)


def feedback_notice(title: str, body: str) -> bool:
    """A report to the devices, never a stream of them: told at once when
    none was told within FEEDBACK_PUSH_GAP, else counted into the one notice
    that comes when the gap is over. Whether this one went at once."""
    return _paced(_FB_PUSH, FEEDBACK_PUSH_GAP, title, body, "/admin/#feedback", "feedback",
                  lambda n: (f"{n} more report{'s' if n != 1 else ''}",
                             "Feedback, error reports and replies"))


#: Sign-ups to the waiting list reach the admins' devices as reports do:
#: the first at once, those within this many seconds after it as one notice.
WAITLIST_PUSH_GAP = 600
_WL_PUSH: dict = {"last": -1e18, "waiting": 0, "lock": threading.Lock()}
_DEVICE_NAMES = {"iphone": "iPhone", "ipad": "iPad", "appletv": "Apple TV",
                 "phone": "Android phone", "tablet": "Android tablet", "tv": "Android TV"}


#: A review reaches the admins' devices as reports do: the first at once,
#: those within this many seconds after it as one notice.
REVIEW_PUSH_GAP = 600
_RV_PUSH: dict = {"last": -1e18, "waiting": 0, "lock": threading.Lock()}


def review_notice(stars: int, where: str) -> bool:
    """A review that waits for an admin's word, to the devices: its stars
    and where it came from - never its words or its name (a notice can show
    on a locked screen). Paced as reports are."""
    return _paced(_RV_PUSH, REVIEW_PUSH_GAP, "A new review",
                  "★" * stars + "☆" * (5 - stars) + (" · from the website" if where == "site" else " · from the app"),
                  "/admin/#reviews", "reviews",
                  lambda n: (f"{n} more review{'s' if n != 1 else ''}", "Reviews wait for your word"))


def waitlist_notice(picked: list, total: int | None) -> bool:
    """Someone new on the waiting list, to the devices: the devices ticked
    and how many are on it now - never the address (a notice can show on a
    locked screen). Paced as reports are. Whether this one went at once."""
    names = ", ".join(_DEVICE_NAMES.get(d, d) for d in picked) or "no device"
    body = names + (f" · {total} on the list" if isinstance(total, int) else "")
    return _paced(_WL_PUSH, WAITLIST_PUSH_GAP, "New on the waiting list", body,
                  "/admin/#waitlist", "waitlist",
                  lambda n: (f"{n} more on the waiting list", "Who wants to test the apps"))


def admin_notice(title: str, body: str) -> None:
    """A change to who can sign in - an invite made or taken up, a passkey
    added - to every device that turned notifications on, at once: an
    admin who did not make it learns of it. Never a token or a password,
    and nothing in the service's log."""
    if push_ready():
        threading.Thread(target=push, args=(title, body, "/admin/#account", "account"), daemon=True).start()


#: The payments the watcher has told of are remembered for this long, by
#: their id: a tip is told once, whenever Stripe lists it as paid - one
#: begun earlier than another, paid after it, too.
TOLD_KEEP_S = 7 * 86400


def _told_load(path: str) -> tuple[set | None, float]:
    """(the ids told, the time before which the payments count as told) from
    the watcher's file. (None, 0) when there is no file - a first start, so
    what is there is taken as told. A file from before the ids were kept -
    its time alone - gives no ids and that time; one that cannot be read
    gives no ids and none (whatever is listed is new)."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return None, 0.0
    except (OSError, ValueError):
        return set(), 0.0
    if not isinstance(data, dict):
        return set(), 0.0
    ids = data.get("ids")
    if isinstance(ids, list):
        return {i for i in ids if isinstance(i, str)}, 0.0
    try:
        return set(), float(data.get("t") or 0)
    except (TypeError, ValueError):
        return set(), 0.0


def donations_to_tell(rows: list, told: set | None, now: float, before: float = 0.0) -> tuple[list, set]:
    """The payments not yet told, the oldest first, and the ids to remember
    from now on. *told* None (a first start): what is there is taken as
    told. *before* (a file from before the ids were kept, or a time when
    nobody listened): a payment begun before it counts as told. Only the
    last TOLD_KEEP_S of payments are remembered, and only they are told."""
    recent = [r for r in rows if isinstance(r, dict) and r.get("id") and r.get("t", 0) >= now - TOLD_KEEP_S]
    if told is None:
        return [], {r["id"] for r in recent}
    if before:
        told = told | {r["id"] for r in recent if r.get("t", 0) <= before}
    new = sorted((r for r in recent if r["id"] not in told), key=lambda r: r.get("t", 0))
    return new, {r["id"] for r in recent}


SEEN_KEEP_S = 30 * 86400
_SEEN_LOCK = threading.Lock()


def tips_unseen(rows: list, seen: set, now: float) -> list:
    """The ids of the payments of the last SEEN_KEEP_S an admin has not had
    on screen yet, the newest first: the red count beside Tips."""
    return [r["id"] for r in rows if isinstance(r, dict) and r.get("id")
            and r.get("t", 0) >= now - SEEN_KEEP_S and r["id"] not in seen]


def _tips_seen_path() -> str:
    return os.path.join(_stats_dir(), "tips-seen.json")


def _tips_seen_load() -> set | None:
    """The ids an admin has seen on Tips; None before the first look (then
    what is there counts as seen). Read as from outside."""
    try:
        with open(_tips_seen_path(), encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return set()
    ids = data.get("ids") if isinstance(data, dict) else None
    return {i for i in ids if isinstance(i, str)} if isinstance(ids, list) else set()


def _tips_seen_save(rows: list, now: float) -> None:
    keep = {r["id"] for r in rows if isinstance(r, dict) and r.get("id") and r.get("t", 0) >= now - SEEN_KEEP_S}
    tmp = _tips_seen_path() + ".part"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"ids": sorted(keep)}, fh)
    os.replace(tmp, _tips_seen_path())


def tips_waiting() -> list | None:
    """The tips not yet seen on Tips, from the list as it was read in the
    last five minutes; None when Stripe cannot be asked."""
    import admin
    got = admin.donations(_secret(), API_VERSION, max_age=300)
    if got.get("error"):
        return None
    rows, now = got.get("list") or [], time.time()
    with _SEEN_LOCK:
        seen = _tips_seen_load()
        if seen is None:
            _tips_seen_save(rows, now)
            return []
    return tips_unseen(rows, seen, now)


def tips_seen_now() -> bool:
    """Tips was opened: every payment there now has been seen."""
    import admin
    got = admin.donations(_secret(), API_VERSION, max_age=300)
    if got.get("error"):
        return False
    with _SEEN_LOCK:
        _tips_seen_save(got.get("list") or [], time.time())
    return True


def _told_save(path: str, data: dict) -> None:
    """The watcher's file, whole: half of one reads as nothing told."""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    os.replace(tmp, path)


def _watch_donations() -> None:
    """Every minute and a half: any paid tip or monthly support not yet told
    goes to the devices, once - remembered by its id, so a tip that took a
    while to pay, or that Stripe listed late, is told all the same. The
    first look only notes what is there, so a start never repeats old ones;
    nor does a device turned on later."""
    path = os.path.join(_stats_dir(), "notified.json")
    told, before = _told_load(path)
    while True:
        try:
            now = time.time()
            if not push_subs():
                told = None                 # nobody to tell: not saved up for later
                _told_save(path, {"t": now})    # a restart takes what came meanwhile as told
            else:
                import admin
                got = admin.donations(_secret(), API_VERSION, max_age=60)
                if not got.get("error"):
                    new, told = donations_to_tell(got.get("list") or [], told, now, before)
                    before = 0.0
                    for r in new:
                        who = f" · {r['who']}" if r.get("who") else ""
                        push(f"New {r['how'].lower()}: {_amount_text(r['amount'], r['currency'])}",
                             f"dopeIPTV{who}", tag=f"support-{r.get('id', '')}")
                    _told_save(path, {"t": now, "ids": sorted(told)})
        except Exception as e:  # noqa: BLE001 - the watcher keeps watching
            print(f"[donate] donation watcher: {e!r}", file=sys.stderr, flush=True)
        time.sleep(PUSH_EVERY)


class DownloadsOnce:
    """The public download counter's one count per asker, file and day
    (nginx asks /dl-once before each /dl.php; its counter's log is written
    only for a first). In memory alone: a keyed hash of the asker and the
    file (the key random, this day's alone, never written), forgotten -
    key and all - when the day (UTC) ends. Past MOST in a day nothing more
    is counted that day, rather than remember more."""

    MOST = 100_000
    _NAME = re.compile(r"^[A-Za-z0-9_~-][A-Za-z0-9._~-]{0,119}$")

    def __init__(self, clock=time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._day = ""
        self._key = b""
        self._seen: set[bytes] = set()

    def _today(self) -> None:
        """A new day (UTC): the last one's key and marks gone. Under _lock."""
        day = time.strftime("%Y-%m-%d", time.gmtime(self._clock()))
        if day != self._day:
            self._day, self._key, self._seen = day, secrets.token_bytes(32), set()

    def sweep(self) -> None:
        """The day's marks forgotten once it has ended, downloads or none
        (the service's minute, _forget_loop)."""
        with self._lock:
            self._today()

    def first(self, who: str, name: str, kind: str) -> bool:
        if kind != "browser" or not who or who == "local" or not self._NAME.match(name):
            return False
        with self._lock:
            self._today()
            mark = hmac.new(self._key, f"{who}|{name}".encode("utf-8", "replace"), hashlib.sha256).digest()[:16]
            if mark in self._seen or len(self._seen) >= self.MOST:
                return False
            self._seen.add(mark)
            return True


DOWNLOADS_ONCE = DownloadsOnce()


# What /admin/ answers: the page's own files (admin.py STATIC) and its data.
# One list, so a new path cannot be served by one check and refused by another.
ADMIN_DATA = ("/admin/data", "/admin/visits", "/admin/visitor", "/admin/find", "/admin/rows", "/admin/trends", "/admin/account",
              "/admin/live", "/admin/builds")
ADMIN_FEEDBACK = ("/admin/feedback", "/admin/feedback-item", "/admin/feedback-copy")
ADMIN_REVIEWS = "/admin/reviews"
ADMIN_WAITLIST = "/admin/waitlist"
ADMIN_GET = ("/admin/admin.js", "/admin/analysis.js", "/admin/trends.js", "/admin/logtools.js", "/admin/account.js",
             "/admin/builds.js", "/admin/feedback.js", "/admin/waitlist.js", *ADMIN_DATA, *ADMIN_FEEDBACK,
             ADMIN_WAITLIST, ADMIN_REVIEWS)
ADMIN_POST = ("/admin/notify-test", "/admin/push-subscribe", "/admin/push-unsubscribe", "/admin/pick",
              "/admin/feedback-mark", "/admin/feedback-reply", "/admin/feedback-archive",
              "/admin/feedback-delete", "/admin/feedback-todo", "/admin/feedback-assign", "/admin/feedback-note",
              "/admin/feedback-canned", "/admin/feedback-find", "/admin/feedback-here", "/admin/waitlist-mark", "/admin/waitlist-remove", "/admin/judge",
              "/admin/review-mark", "/admin/review-delete", "/admin/tips-seen")


class Desks:
    """Which admins have which message open right now, so two of them do not
    answer the same person: in memory alone, forgotten after FOR seconds."""
    FOR, MOST = 40, 200

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._at: dict[str, tuple[str, bool, float]] = {}

    def here(self, user: str, key: str, writing: bool, now: float | None = None) -> list[dict]:
        """*user* has *key* open ("" none); the others who have it."""
        now = time.monotonic() if now is None else now
        with self._lock:
            self._at = {u: v for u, v in self._at.items() if now - v[2] < self.FOR and u != user}
            if key and len(self._at) < self.MOST:
                self._at[user] = (key, writing, now)
            return [{"user": u, "writing": w} for u, (k, w, _t) in sorted(self._at.items())
                    if key and k == key and u != user]


DESKS = Desks()


# From the app: an error report or feedback, sent when its user pressed Send.
FEEDBACK_POST = "/feedback/report"
# The app asking whether its reports have answers (with the hashes of its codes).
FEEDBACK_REPLIES = "/feedback/replies"
# A review from the app or the front page (reviews.py): stars and a few words.
REVIEWS_SEND = "/reviews/send"
# The reports for reading elsewhere (a fixing session), with a read-only
# token of their own - FEEDBACK_READ_TOKEN in the config; off without one.
FEEDBACK_EXPORT = "/feedback/export"
# Settings sync, for everyone (sync.py): GET, PUT and DELETE of one slot.
SYNC = "/sync/"
# A one-time pair code's package (sync_pair.py), under SYNC.
SYNC_PAIR = "/sync/pair/"
#: The owner's devices are told about sync's space at most this often.
SYNC_WARN_EVERY = DAY
_SYNC_WARNED = [0.0]
# Watch together (together.py): POST, GET (a long poll) and DELETE of a room.
TOGETHER = "/together/"
# The meeting point (meet.py): whoami, a slot's GET, PUT and DELETE, the check.
MEET = "/meet/"
MEET_WHOAMI = "/meet/whoami"
MEET_CHECK = "/meet/check"
# The waiting lists for the apps' tests (waitlist.py): the forms on
# /apple/ and /android/ post here, without JavaScript, and is answered with the page.
WAITLIST_JOIN = {"/apple/waitlist": "apple", "/android/waitlist": "android"}
# Its removal link: GET asks first, POST removes.
WAITLIST_LEAVE = {"/apple/leave": "apple", "/android/leave": "android"}
ACCOUNT = "/admin/account/"      # + an action: one's own sign-in, the other admins
# Open to anyone (nginx asks nothing here either): the sign-in page and what
# it needs, and the files a Home Screen app or the push worker fetch.
PUBLIC_GET = ("/admin/login", "/admin/login.js", "/admin/passkey.js", "/admin/admin.css",
              "/admin/sw.js", "/admin/app.webmanifest")
SIGN_IN = "/admin/auth/"         # + an action: signing in, an invite, signing out


#: How long a request may take to arrive once its connection is open, and
#: how long its answer may take to be taken. nginx hands over a request it
#: has read in full and takes the answer at once; anything else that opens
#: the socket and then says nothing holds a thread no longer than this.
READ_SECS = 60
WRITE_SECS = 600


class Handler(BaseHTTPRequestHandler):
    server_version = "iptv-donate"
    sys_version = ""
    timeout = READ_SECS
    _started = False
    _session = ""               # the session cookie that named this request's admin (_user)

    def log_message(self, fmt: str, *args) -> None:
        # Nothing of a request is written here - not its address, path or
        # time. (nginx logs only the statistics' page views and downloads.)
        pass

    def send_response(self, code: int, message: str | None = None) -> None:
        self._started = True
        super().send_response(code, message)

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """The base class's own refusals - a request line it cannot read, a
        method nobody answers here - said as this service says everything:
        a word in JSON, not a page that names what runs here and repeats
        what was asked."""
        self.close_connection = True
        if self._started:
            return
        try:
            self._send(code, {"error": {400: "bad request", 414: "too long", 431: "too long",
                                        501: "method"}.get(code, "refused")})
        except OSError:
            pass

    def _write(self, data: bytes) -> None:
        """The answer's body. Taking it may need longer than a request needs
        to arrive (a long answer behind a slow line), never without end."""
        try:
            self.connection.settimeout(WRITE_SECS)
        except OSError:
            pass
        self.wfile.write(data)

    def _answer(self, handle) -> None:
        """One request, answered whatever it holds. What a handler does not
        expect is a fault of this service: said in the log by its kind and
        place (never with its words - they can be the request's), answered
        500, and the connection closed. Whoever asked and went away is
        neither."""
        try:
            handle()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
            self.close_connection = True
        except Exception as e:  # noqa: BLE001 - the one place every handler's fault ends
            self.close_connection = True
            _fault(e, "a request could not be answered")
            if not self._started:
                try:
                    self._send(500, {"error": "internal"})
                except Exception:  # noqa: BLE001 - nobody there to tell
                    pass

    def end_headers(self) -> None:
        # Every answer under /admin/ - the page, its scripts, its data, the
        # sign-in - with the admin page's own policy (ADMIN_CSP).
        if str(getattr(self, "path", "")).split("?", 1)[0].startswith("/admin"):
            self.send_header("Content-Security-Policy", ADMIN_CSP)
        super().end_headers()

    def _send(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self._write(data)

    def _redirect(self, where: str) -> None:
        self.send_response(302)
        self.send_header("Location", where)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _body(self, most: int) -> dict | None:
        """The JSON object posted; {} for none, None for one that is not
        JSON or is bigger than ``most`` (a big one was answered "empty")."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length > most:
                return None
            data = json.loads(self.rfile.read(length)) if length > 0 else {}
        except (ValueError, TypeError, RecursionError):     # the last: brackets nested without end
            return None
        return data if isinstance(data, dict) else {}

    def _asker(self, whole: bool = False) -> str:
        """Who asks, as every limit here counts them: the visitor's address
        (X-Real-IP, which the front proxy sets) by asker.one - an IPv6
        address by its /64. "local" without one (a Unix socket has no peer
        address). With *whole* the address itself, as the front proxy saw
        it - only for the meeting point's whoami, which says it back, and
        its check, which connects to that one address and no other; never a
        limit's key."""
        import asker
        seen = self.headers.get("X-Real-IP") or "local"
        return seen if whole else asker.one(seen)

    def _network(self) -> str:
        """The asker's network, as the budgets everyone shares count it: an
        IPv4 address's /24, an IPv6 one's /64 (asker.network)."""
        import asker
        return asker.network(self._asker())

    def _user(self) -> str:
        """The signed-in admin: the one this request's signed session cookie
        names - or "". nginx's X-Admin-User proves nothing on its own:
        anything that reaches this service's socket can send the header, so
        a process in the jail could have named any admin and been one. Only
        before the first admin exists (admin_auth has none) does it still
        count - nginx's old password prompt names the owner there, the way
        to make that first invite."""
        user, self._session = session_of(self.headers.get("Cookie") or "")
        if _is_admin(user):
            return user
        self._session = ""
        if _auth().has_users():
            return ""
        named = (self.headers.get("X-Admin-User") or "").strip()
        return named if _is_admin(named) else ""

    def _session_headers(self, session: str | None) -> None:
        # This browser is the site's owner: nginx leaves it out of the
        # statistics (the content server's nginx file, $iptv_count). 400
        # days is the longest a browser keeps a cookie; each visit renews it.
        self.send_header("Set-Cookie", "iptv_nostats=1; Max-Age=34560000; Path=/; "
                                       "Secure; HttpOnly; SameSite=Lax")
        if session:
            # Lax, not Strict: a Home Screen app, a notification or a link
            # opening the page is a visit from elsewhere, and a Strict cookie
            # stayed home - signed out, again and again.
            self.send_header("Set-Cookie", f"{SESSION_COOKIE}={session}; Max-Age={SESSION_SECS}; "
                                           "Path=/; Secure; HttpOnly; SameSite=Lax")
            self._drop_old_session()
            # Readable by the site's own pages, so only this browser's pages
            # ask /admin/news; it proves nothing (the session does).
            self.send_header("Set-Cookie", f"{HINT_COOKIE}=1; Max-Age={SESSION_SECS}; Path=/; "
                                           "Secure; SameSite=Lax")

    def _drop_old_session(self) -> None:
        """The session cookie of before December 2026 (OLD_SESSION_COOKIE,
        for /admin/), taken away where a browser still sends it."""
        if any(p.strip().partition("=")[0] == OLD_SESSION_COOKIE
               for p in (self.headers.get("Cookie") or "").split(";")[:40]):
            self.send_header("Set-Cookie", f"{OLD_SESSION_COOKIE}=; Max-Age=0; Path=/admin/; Secure; HttpOnly; "
                                           "SameSite=Lax")

    def _known(self) -> str:
        """This browser's mark of an earlier sign-in (KNOWN_COOKIE), or ""."""
        for part in (self.headers.get("Cookie") or "").split(";")[:40]:
            name, _, value = part.strip().partition("=")
            if name == KNOWN_COOKIE:
                return value
        return ""

    def _signed_in(self, user: str) -> None:
        data = json.dumps({"ok": True, "next": "/admin/"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self._session_headers(session_cookie(user))
        try:
            mark = _auth().known_mark(user)
        except Exception as e:  # noqa: BLE001 - signed in all the same
            _fault(e, "a browser's mark could not be made")
        else:
            self.send_header("Set-Cookie", f"{KNOWN_COOKIE}={mark}; Max-Age={SESSION_SECS}; "
                                           "Path=/admin/auth/; Secure; HttpOnly; SameSite=Strict")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self._write(data)

    def _signed_out(self) -> None:
        # The session ends here, on the server, not only in this browser: a
        # copy of its cookie made before names nobody afterwards. (Signing
        # out everywhere has ended all of them already.)
        try:
            auth = _auth()
            value = session_of(self.headers.get("Cookie") or "")[1]
            if value and auth.has_users():
                auth.sign_out(value)
        except Exception as e:  # noqa: BLE001 - the browser is signed out all the same
            _fault(e, "a session could not be ended on the server")
        data = json.dumps({"ok": True, "next": "/admin/login"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Set-Cookie", f"{SESSION_COOKIE}=; Max-Age=0; Path=/; Secure; HttpOnly; SameSite=Lax")
        self._drop_old_session()
        self.send_header("Set-Cookie", f"{HINT_COOKIE}=; Max-Age=0; Path=/; Secure; SameSite=Lax")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self._write(data)

    def _admin(self, path: str) -> None:
        """The admin page and its numbers, for a signed-in admin only: nginx
        lets nobody else through (auth_request), and this checks again. The
        page itself sends anyone else to the sign-in page; its data answers
        401, which the page's script turns into the same."""
        user = self._user()
        if not user:
            if path == "/admin/":
                return self._redirect("/admin/login")
            return self._send(401, {"error": "signed out"})
        if path == "/admin/account":
            auth = _auth()
            if not auth.has_users():        # still on nginx's password: the first invite is next
                return self._send(200, {"legacy": True, "user": user,
                                        "invites": auth.account_invites()})
            return self._send(200, auth.account(user))
        try:
            import admin  # beside this file; loaded on first use
        except Exception as e:  # noqa: BLE001 - a broken admin.py must not stop support
            print(f"[donate] admin page unavailable: {e}", file=sys.stderr, flush=True)
            return self._send(500, {"error": "admin unavailable"})
        if path == "/admin/builds":         # no statistics in it: nothing to collect first
            return self._send(200, admin.builds(admin.SITE))
        if path == ADMIN_WAITLIST:
            import waitlist
            site = _site_root()
            app = urllib.parse.parse_qs(self.path.partition("?")[2]).get("app", ["apple"])[0]
            if app not in waitlist.APPS:
                return self._send(404, {"error": "no such list"})
            try:
                # waiting: on every list, for the one red count.
                return self._send(200, {**_waitlist(app).view(time.time(), waitlist.in_store(site, app)),
                                        "app": app, "waiting": sum(_waitlist(a).waiting() for a in waitlist.APPS)})
            except waitlist.Broken as e:
                return self._send(500, {"error": f"the list's file cannot be read ({e}) - nothing was changed"})
        if path in ADMIN_FEEDBACK:
            import feedback
            query = {k: v[0] for k, v in urllib.parse.parse_qs(self.path.partition("?")[2]).items()}
            fb_dir = CONF.get("STATS_DIR", os.path.join(admin.SITE, "stats"))
            if path == "/admin/feedback-item":
                row = feedback.item(fb_dir, query.get("id", "")[:40], query.get("group", "")[:40])
                return self._send(200, row) if row else self._send(404, {"error": "no such report"})
            if path == "/admin/feedback-copy":      # "Copy all shown": many reports' plain text at once
                ids = query.get("ids", "")[:feedback.COPY_MOST * 41].split(",")
                return self._send(200, {"items": feedback.copies(fb_dir, ids)})
            try:
                fb_days = int(query.get("days", "30"))
            except ValueError:
                fb_days = 30
            import reviews
            import waitlist
            # The page asks again now and then with the revision it has:
            # nothing changed, nothing read. A review coming in or marked
            # changes it too, and so do the waiting list and a tip not yet seen:
            # the summary says how many wait for an admin's word, how many for
            # an invitation and how many tips are new (the red counts beside
            # Reviews, Waiting list and Tips).
            wl_rev = "".join(_waitlist(a).revision() for a in waitlist.APPS)
            try:
                tips_new = tips_waiting()
            except Exception as e:  # noqa: BLE001 - the count is not worth a broken summary
                print(f"[donate] tips count unavailable: {e!r}", file=sys.stderr, flush=True)
                tips_new = None
            feedback.desk_since(fb_dir)
            rev = hashlib.sha1((feedback.revision(fb_dir) + reviews.revision(fb_dir) + wl_rev
                                + ",".join(tips_new if tips_new is not None else ["-"]))
                               .encode()).hexdigest()[:16]
            if query.get("rev") == rev:
                return self._send(200, {"rev": rev, "same": True})
            body = feedback.summary(fb_dir, fb_days)
            body.update(me=user, team=self._team(user))
            try:
                wl_waiting: int | None = sum(_waitlist(a).waiting() for a in waitlist.APPS)
            except waitlist.Broken:
                wl_waiting = None
            body.update(rev=rev, reviews_waiting=reviews.waiting(fb_dir), waitlist_waiting=wl_waiting,
                        tips_waiting=None if tips_new is None else len(tips_new))
            return self._send(200, body)
        if path == ADMIN_REVIEWS:
            import reviews
            return self._send(200, reviews.view(CONF.get("STATS_DIR", os.path.join(admin.SITE, "stats"))))
        if path in ADMIN_DATA:
            query = {k: v[0] for k, v in urllib.parse.parse_qs(self.path.partition("?")[2]).items()}
            stats_dir = CONF.get("STATS_DIR", os.path.join(admin.SITE, "stats"))
            try:                            # the newest lines first: the page is never behind
                import stats_collect
                stats_collect.collect_if_stale()
            except Exception as e:  # noqa: BLE001 - old numbers rather than no page
                print(f"[donate] statistics not brought up to date: {e!r}", file=sys.stderr, flush=True)
            downloads_json = CONF.get("DOWNLOADS_JSON", os.path.join(admin.SITE, "downloads.json"))
            if path == "/admin/live":
                return self._send(200, admin.live(stats_dir, downloads_json))
            if path == "/admin/visits":
                res = admin.visits(stats_dir, query.get("day", ""), query.get("span", "day"))
                res["dl"] = admin.download_counts(stats_dir, downloads_json)
                return self._send(200, res)
            if path == "/admin/visitor":
                return self._send(200, admin.visitor(stats_dir, query.get("id", "")))
            try:
                days = int(query.get("days", "30"))
            except ValueError:
                days = 30
            if path == "/admin/rows":
                import analysis
                return self._send(200, analysis.rows(stats_dir, days))
            if path == "/admin/trends":
                import trends
                return self._send(200, trends.view(stats_dir, days, query.get("by", "")))
            if path == "/admin/find":
                return self._send(200, admin.find(stats_dir, query.get("by", ""), query.get("value", "")[:200], days))
            body = admin.data(days, stats_dir, downloads_json, _secret(), API_VERSION)
            body["dl"] = admin.download_counts(stats_dir, downloads_json)
            try:
                import stats_collect
                body["visits_days"] = int(getattr(stats_collect, "VISITS_DAYS", 365))
            except ImportError:
                body["visits_days"] = 365
            try:
                import analysis
                body["help"] = analysis.help_questions(admin.SITE)
            except Exception as e:  # noqa: BLE001 - ids rather than no page
                print(f"[donate] help questions unavailable: {e!r}", file=sys.stderr, flush=True)
            try:
                import sync
                body["sync"] = sync.usage(stats_dir)
            except Exception as e:  # noqa: BLE001 - the page without it rather than none
                print(f"[donate] sync space unavailable: {type(e).__name__}", file=sys.stderr, flush=True)
            try:
                import official
                body["refused"] = official.REFUSED.totals(_stats_dir(), days if days in admin.RANGES else 30)
            except Exception as e:  # noqa: BLE001 - the page without it rather than none
                print(f"[donate] refusal counts unavailable: {type(e).__name__}", file=sys.stderr, flush=True)
            body["push"] = {"ready": push_ready(), "key": push_key() if push_ready() else "",
                            "devices": [{"label": d.get("label", ""), "added": d.get("added", 0)}
                                        for d in push_subs()]}
            return self._send(200, body)
        hit = admin.static(path)
        if not hit:
            return self._send(404, {"error": "not found"})
        data, ctype = hit
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        if path == "/admin/":           # signed in for good, renewed by each visit: the same session
            self._session_headers(session_cookie(user, getattr(self, "_session", "")))
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self._write(data)

    def _dl_once(self) -> None:
        """nginx's auth_request for /dl.php: whether this is the first time
        today this asker (asker.one: an IPv6 address by its /64) has fetched
        this file with a browser - X-Count: 1, and the public counter counts
        it; 0, and it does not. Always 204: the download never waits on it."""
        first = DOWNLOADS_ONCE.first(self._asker(), self.headers.get("X-Dl-File") or "",
                                     self.headers.get("X-Dl-Kind") or "")
        self.send_response(204)
        self.send_header("X-Count", "1" if first else "0")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _news(self) -> None:
        """The last two weeks' tips and monthly support, for the owner's note on the site's
        own pages (public/nav.js). nginx asks no password here - every page
        that asked would meet a prompt - so only a valid session cookie gets
        an answer; anyone else an empty 204, and the hint cookie that made
        the page ask is taken away."""
        user = session_user(self.headers.get("Cookie") or "")
        if not _is_admin(user):
            self.send_response(204)
            self.send_header("Set-Cookie", f"{HINT_COOKIE}=; Max-Age=0; Path=/; Secure; SameSite=Lax")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        try:
            import admin
            got = admin.donations(_secret(), API_VERSION, max_age=120)
        except Exception as e:  # noqa: BLE001 - the note is not worth a broken page
            print(f"[donate] news unavailable: {e!r}", file=sys.stderr, flush=True)
            return self._send(200, {"list": [], "error": "unavailable"})
        since = time.time() - NEWS_DAYS * 86400
        rows = [{k: r.get(k) for k in ("t", "amount", "currency", "how", "who")}
                for r in got.get("list") or [] if r.get("t", 0) >= since]
        self._send(200, {"list": rows[:20], "error": got.get("error", "")})

    def _open_file(self, path: str) -> None:
        """The sign-in page and its files, the service worker that shows the
        notifications, and the page's app manifest (an iPhone puts the page
        on its Home Screen from it): no secrets in them, and nginx asks
        nothing for them - a worker or a manifest fetched behind a sign-in
        fails to load."""
        import admin
        hit = admin.static(path)
        if not hit:
            return self._send(404, {"error": "not found"})
        data, ctype = hit
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self._write(data)

    def _sign_in(self, action: str) -> None:
        """Signing in - a passkey, or a password and perhaps a code - taking up
        an invite, and signing out. Open to anyone, from the site's own pages
        only; admin_auth counts the failures and holds back a guesser."""
        if (self.headers.get("Origin") or "").rstrip("/") != ORIGIN:
            # Said so that a wrong DONATE_ORIGIN shows - with what the request
            # called itself cut short and plain, and each such place once an
            # hour: both are the sender's own words.
            _said_once(f"admin sign-in refused ({_plain(action, 20)}): from "
                       f"{_plain(self.headers.get('Origin') or 'no origin', 60)}, not {ORIGIN} (DONATE_ORIGIN)")
            return self._send(403, {"error": f"This page is not {ORIGIN}; sign in there."})
        data = self._body(16384)
        if data is None:
            return self._send(400, {"error": "bad request"})
        auth = _auth()
        addr = self._asker()
        token = str(data.get("token") or "")
        try:
            if action == "signout":
                return self._signed_out()
            if action == "invite":
                inv = auth.invite_info(token)
                return self._send(200, {"user": inv["user"], "name": inv.get("name", ""), "until": inv["until"]})
            if action == "invite-options":
                return self._send(200, auth.invite_passkey_options(token))
            if action == "invite-password":
                joined = auth.invite_password(token, str(data.get("password") or ""))
                admin_notice("A new admin", f"{joined} took up their invite and can open the admin page")
                return self._signed_in(joined)
            if action == "invite-passkey":
                joined = auth.invite_passkey(token, data.get("credential") or {}, str(data.get("label") or ""))
                admin_notice("A new admin", f"{joined} took up their invite and can open the admin page")
                return self._signed_in(joined)
            if not auth.has_users():
                return self._send(409, {"error": "There is no admin in the new sign-in yet, so no name or "
                                                 "password works here. A browser still signed in makes "
                                                 "the first invite on the Account tab; on the server, "
                                                 "admin_users.py invite <name> does (the server's runbook)."})
            if action == "options":
                return self._send(200, auth.login_options(addr))
            if action == "passkey":
                return self._signed_in(auth.login_passkey(data.get("credential") or {}, addr))
            if action == "password":
                got = auth.login_password(str(data.get("user") or ""), str(data.get("password") or ""), addr,
                                          self._known())
                if "ticket" in got:
                    return self._send(200, {"code": True, "ticket": got["ticket"]})
                return self._signed_in(got["user"])
            if action == "code":
                return self._signed_in(auth.login_code(str(data.get("ticket") or ""),
                                                       str(data.get("code") or ""), addr, self._known()))
        except auth.AuthError as e:
            # What went wrong, for whoever reads the service's log: never what
            # was typed (a password in the name field would land there), and
            # never from which address - an address is written down nowhere
            # but in the web server's two logs, which go after two days.
            print(f"[donate] admin sign-in refused ({_plain(action, 20)}): {e.why or e}", file=sys.stderr, flush=True)
            return self._send(400, {"error": str(e)})
        return self._send(404, {"error": "not found"})

    def _account(self, user: str, action: str, data: dict) -> None:
        """One's own sign-in (passkeys, password, authenticator) and the other
        admins (invite, remove) - the Account tab."""
        auth = _auth()
        try:
            if not auth.has_users():
                if action != "invite":
                    return self._send(409, {"error": "Set up the new sign-in first: make your own invite."})
                token, until = auth.invite(user, str(data.get("user") or ""), str(data.get("name") or ""))
                return self._send(200, {"link": f"{ORIGIN}/admin/login?invite={token}", "until": until,
                                        "legacy": True, "user": user, "invites": auth.account_invites()})
            if action == "confirm-options":
                return self._send(200, auth.confirm_options(user))
            if action == "confirm":
                if data.get("credential"):
                    auth.confirm_passkey(user, data.get("credential") or {}, self._asker())
                else:
                    auth.confirm_password(user, str(data.get("password") or ""), str(data.get("code") or ""),
                                          self._asker())
                auth.mark_confirmed(self._session)
                return self._send(200, auth.account(user))
            # A first password is a new way in; a change of one asks for the current one.
            asks = action in CONFIRM_FIRST or (action == "password" and not auth.account(user)["me"]["password"])
            if asks and not auth.confirmed(self._session):
                return self._send(403, CONFIRM_ASK)
            if action == "passkey-options":
                return self._send(200, auth.passkey_options(user))
            if action == "totp-begin":
                return self._send(200, auth.totp_begin(user))
            if action == "signout-all":
                auth.sign_out_everywhere(user)
                return self._signed_out()
            if action == "invite":
                token, until = auth.invite(user, str(data.get("user") or ""), str(data.get("name") or ""))
                admin_notice("An admin invite was made", f"{user} invited {str(data.get('user') or '')[:32]}")
                return self._send(200, {"link": f"{ORIGIN}/admin/login?invite={token}", "until": until,
                                        **auth.account(user)})
            done = {
                "passkey-add": lambda: auth.passkey_add(user, data.get("credential") or {}, str(data.get("label") or "")),
                "passkey-remove": lambda: auth.passkey_remove(user, str(data.get("id") or "")),
                "passkey-rename": lambda: auth.passkey_rename(user, str(data.get("id") or ""), str(data.get("label") or "")),
                "password": lambda: auth.password_set(user, str(data.get("password") or ""),
                                                      str(data.get("current") or ""), self._asker()),
                "password-remove": lambda: auth.password_remove(user),
                "totp-confirm": lambda: auth.totp_confirm(user, str(data.get("code") or "")),
                "totp-remove": lambda: auth.totp_remove(user, str(data.get("code") or ""), self._asker()),
                "invite-cancel": lambda: auth.invite_cancel(str(data.get("user") or "")),
                "remove": lambda: auth.remove_admin(user, str(data.get("user") or "")),
            }.get(action)
            if not done:
                return self._send(404, {"error": "not found"})
            done()
            if action == "passkey-add":
                admin_notice("A passkey was added", f"{user} added a passkey ({str(data.get('label') or 'Passkey')[:40]})")
            return self._send(200, auth.account(user))
        except auth.AuthError as e:
            return self._send(400, {"error": str(e)})
        except KeyError:                    # removed by another admin a moment ago
            return self._send(401, {"error": "signed out"})

    @staticmethod
    def _team(user: str) -> list[dict]:
        """Everyone who may have a message in hand: the admins, by name."""
        auth = _auth()
        try:
            return [{"user": a["user"], "name": a["name"]} for a in auth.account(user)["admins"]]
        except auth.AuthError:              # before the first admin exists: the one signed in alone
            return [{"user": user, "name": user}]

    def _feedback_desk(self, user: str, what: str, data: dict) -> None:
        """What the admins do among themselves with a report or a problem:
        back to do, who has it in hand, a note, the saved answers, a search
        (posted, so its words are in no server log) and who has it open."""
        import admin
        import feedback
        fb_dir = CONF.get("STATS_DIR", os.path.join(admin.SITE, "stats"))
        key = str(data.get("key") or "")
        keys = data.get("keys") if isinstance(data.get("keys"), list) else key
        if what == "find":
            return self._send(200, feedback.find(fb_dir, str(data.get("q") or "")[:200]))
        if what == "here":
            return self._send(200, {"others": DESKS.here(user, key[:40], data.get("writing") is True)})
        if what == "canned":
            if data.get("delete"):
                ok = feedback.canned_delete(fb_dir, str(data["delete"]))
                return self._send(200 if ok else 400, {"ok": ok})
            cid = feedback.canned_save(fb_dir, str(data.get("id") or ""), str(data.get("title") or ""),
                                       str(data.get("text") or ""), user)
            return self._send(200 if cid else 400, {"ok": bool(cid), "id": cid})
        if what == "todo":
            ok = feedback.todo(fb_dir, keys)
        elif what == "assign":
            who = str(data.get("who") or "")
            ok = (not who or who in [a["user"] for a in self._team(user)]) and feedback.assign(fb_dir, keys, who)
        elif data.get("delete"):
            ok = feedback.note_delete(fb_dir, key, str(data["delete"]), user)
        else:
            ok = feedback.note(fb_dir, key, str(data.get("text") or ""), user)
        return self._send(200 if ok else 400, {"ok": ok})

    def _admin_post(self, path: str) -> None:
        """Turning a device's notifications on or off, a test, a group of the
        Analysis tab's visits in full, the Account tab, the Feedback tab's
        marks, answers, archive and delete, and an admin's own word on a
        visit (person or robot) - the signed-in admin only, from the site's
        own page."""
        user = self._user()
        if not user:
            return self._send(401, {"error": "signed out"})
        if (self.headers.get("Origin") or "").rstrip("/") != ORIGIN:
            return self._send(403, {"error": "origin"})
        data = self._body(65536 if path == "/admin/pick" else 16384)     # a thousand visits' keys
        if data is None:
            return self._send(400, {"error": "bad request"})
        if path.startswith(ACCOUNT):
            return self._account(user, path[len(ACCOUNT):], data)
        if path == "/admin/pick":
            import admin
            import analysis
            stats_dir = CONF.get("STATS_DIR", os.path.join(admin.SITE, "stats"))
            return self._send(200, analysis.pick(stats_dir, data.get("keys") or []))
        if path == "/admin/judge":
            import stats_collect
            ok = stats_collect.set_judgement(str(data.get("day") or ""), str(data.get("id") or ""),
                                             data.get("start"), str(data.get("kind") or ""))
            return self._send(200 if ok else 400, {"ok": ok})
        if path == "/admin/feedback-mark":
            import admin
            import feedback
            fb_dir = CONF.get("STATS_DIR", os.path.join(admin.SITE, "stats"))
            # One key, or several (a report's unread replies, read at once).
            keys = data.get("keys") if isinstance(data.get("keys"), list) else str(data.get("key") or "")
            ok = feedback.mark(fb_dir, keys, str(data.get("state") or ""), data.get("threads") is True)
            return self._send(200 if ok else 400, {"ok": ok})
        if path == "/admin/feedback-reply":
            import admin
            import feedback
            let, known = data.get("open"), data.get("known")
            try:
                ok = feedback.add_reply(CONF.get("STATS_DIR", os.path.join(admin.SITE, "stats")),
                                        str(data.get("target") or ""), str(data.get("key") or ""),
                                        str(data.get("code") or ""), str(data.get("text") or ""),
                                        str(data.get("version") or ""), let if isinstance(let, bool) else None,
                                        by=user, known=known if type(known) is int else None)
            except feedback.Changed:
                return self._send(409, {"ok": False, "error": "answered"})
            except feedback.Gone:
                return self._send(410, {"ok": False, "error": "gone"})
            # What the admin chose to follow it: done here, so it happens
            # though the page was left as the answer went.
            then, on = data.get("then"), str(data.get("on") or "")
            if ok and then in ("todo", "done", "fixed", "read"):
                kept = feedback.after_reply(CONF.get("STATS_DIR", os.path.join(admin.SITE, "stats")),
                                            on, data.get("group") is True, then)
                return self._send(200, {"ok": True, "then": kept})
            return self._send(200 if ok else 400, {"ok": ok})
        if path in ("/admin/feedback-todo", "/admin/feedback-assign", "/admin/feedback-note",
                    "/admin/feedback-canned", "/admin/feedback-find", "/admin/feedback-here"):
            return self._feedback_desk(user, path[len("/admin/feedback-"):], data)
        if path == "/admin/feedback-archive":
            import admin
            import feedback
            # One key, or several picked in the list.
            keys = data.get("keys") if isinstance(data.get("keys"), list) else str(data.get("key") or "")
            ok = feedback.archive(CONF.get("STATS_DIR", os.path.join(admin.SITE, "stats")),
                                  keys, data.get("archived") is not False)
            return self._send(200 if ok else 400, {"ok": ok})
        if path == "/admin/feedback-delete":
            import admin
            import feedback
            fb_dir = CONF.get("STATS_DIR", os.path.join(admin.SITE, "stats"))
            many = [data.get(k) for k in ("keys", "groups")]
            if any(isinstance(v, list) for v in many):
                # Several picked in the list, reports and problems, in one pass.
                gone = feedback.delete_many(fb_dir, *[v if isinstance(v, list) else [] for v in many])
            else:
                gone = feedback.delete(fb_dir, str(data.get("key") or ""), data.get("group") is True)
            if gone < 0:
                return self._send(400, {"ok": False})
            return self._send(200, {"ok": True, "gone": gone})
        if path in ("/admin/review-mark", "/admin/review-delete"):
            import admin
            import reviews
            rv_dir = CONF.get("STATS_DIR", os.path.join(admin.SITE, "stats"))
            if path == "/admin/review-mark":
                ok = reviews.mark(rv_dir, data.get("id"), str(data.get("state") or ""), _reviews_json())
            else:
                ok = reviews.delete(rv_dir, data.get("id"), _reviews_json())
            return self._send(200 if ok else 400, {"ok": ok})
        if path == "/admin/tips-seen":
            ok = tips_seen_now()
            return self._send(200 if ok else 502, {"ok": ok})
        if path in ("/admin/waitlist-mark", "/admin/waitlist-remove"):
            import waitlist
            app = data.get("app", "apple")
            if not isinstance(app, str) or app not in waitlist.APPS:
                return self._send(404, {"ok": False, "error": "no such list"})
            try:
                if path == "/admin/waitlist-mark":
                    n = _waitlist(app).mark(data.get("ids"), data.get("invited") is not False, time.time())
                else:
                    n = _waitlist(app).remove(data.get("ids"))
            except waitlist.Broken as e:
                return self._send(500, {"ok": False, "error": f"the list's file cannot be read ({e})"})
            return self._send(200, {"ok": True, "changed": n})
        if path == "/admin/notify-test":
            sent, why = push("Notifications work", "This is how a new tip will look.", tag="test")
            return self._send(200 if sent else 502, {"ok": bool(sent), "sent": sent, "error": why})
        if not push_ready():
            return self._send(503, {"error": "the server lacks Python's cryptography package"})
        if path == "/admin/push-subscribe":
            if not push_add(data.get("subscription") or {}, str(data.get("label") or "")):
                return self._send(400, {"error": "not a push subscription"})
        else:
            push_remove([str(data.get("endpoint") or "")])
        return self._send(200, {"ok": True, "devices": len(push_subs())})

    def _refused(self, service: str) -> bool:
        """A modified build of the app (X-dopeIPTV-Build: modified) is not
        served here: 403 and the words the app shows. Only the count is kept
        (official.py) - nothing about the request."""
        import official
        if not official.refused(self.headers.get(official.HEADER)):
            return False
        try:
            if official.REFUSED.add(_stats_dir(), service):
                print(f"[donate] a modified build refused ({service}) - the first today; "
                      "the admin page counts them", file=sys.stderr, flush=True)
        except Exception as e:  # noqa: BLE001 - refused all the same, counted or not
            print(f"[donate] refusal not counted: {type(e).__name__}", file=sys.stderr, flush=True)
        self._send_quiet(403, official.REFUSAL)
        return True

    def _feedback(self) -> None:
        """A report from the app: kind, version, system, build and the text
        its user read and sent. Nothing about who sent it is kept (the rate
        limit holds the address in memory only)."""
        if self._refused("feedback"):
            return
        if self.headers.get("X-Dopeiptv-Report") != "1":
            return self._send(400, {"error": "not from the app"})
        addr = self._asker()
        # Many people can share one address; a report is one press of Send.
        if not _allowed("fb:" + addr, FEEDBACK_PER_WINDOW):
            return self._send(429, {"error": "slow down"})
        # The app sends at most 56 000 bytes; older ones escaped every
        # letter outside ASCII into six, so take more than that.
        data = self._body(200000)
        if data is None:
            return self._send(400, {"error": "body"})
        if data.get("from") == "site":
            # The footer's form: from the site's own pages only, and a robot
            # that filled the field people never see is thanked, not kept.
            if (self.headers.get("Origin") or "").rstrip("/") != ORIGIN:
                return self._send(403, {"error": "origin"})
            if data.get("hp"):
                return self._send(200, {"ok": True})
        import admin
        import feedback
        import official
        # This network's reports today: past a share of its own the day's
        # texts are left for everyone else (feedback.py).
        today = _count("fb-net:" + self._network(), FEEDBACK_NET_KEEP)
        status, body = feedback.accept(CONF.get("STATS_DIR", os.path.join(admin.SITE, "stats")), data,
                                       official.kind(self.headers.get(official.HEADER)), today)
        if status == 200 and not body.get("duplicate") and push_ready():
            kind = str(data.get("kind") or "feedback")
            feedback_notice(
                ("A reply to your answer" if data.get("thread")
                 else {"error": "An error report", "crash": "A crash report"}.get(kind, "Feedback"))
                + (" from the website" if data.get("from") == "site" else " from the app"),
                # A version and a system's name as the report is kept with
                # them - never a sender's own sentence on the admins' phones.
                "dopeIPTV " + (re.sub(r"[^0-9A-Za-z.+_-]", "", str(data.get("version") or ""))[:20] or "?")
                + " · " + (re.sub(r"[^A-Za-z0-9 ._-]", "", str(data.get("os") or ""))[:20] or "?"))
        return self._send(status, body)

    def _feedback_replies(self) -> None:
        """The app asks with the hashes of its reports' codes; answers to
        those only. Nothing is kept of who asked."""
        if self.headers.get("X-Dopeiptv-Report") != "1":
            return self._send(400, {"error": "not from the app"})
        addr = self._asker()
        if not _allowed("rp:" + addr, 60):
            return self._send(429, {"error": "slow down"})
        data = self._body(4096)
        if data is None or not isinstance(data.get("codes"), list):
            return self._send(400, {"error": "body"})
        import admin
        import feedback
        got = feedback.replies_for(CONF.get("STATS_DIR", os.path.join(admin.SITE, "stats")), data["codes"])
        return self._send(200, {"replies": got})

    def _reviews_send(self) -> None:
        """A review from the app or the front page (reviews.py): its stars,
        words, name and where it came from. Nothing about who sent it is
        kept - the limits hold the address and its network in memory only."""
        if self._refused("feedback"):          # counted with feedback: the admin page's numbers stay as they are
            return
        origin = (self.headers.get("Origin") or "").rstrip("/")
        # The app sends no Origin; a browser always does, and only the
        # site's own pages may post one here.
        if origin and origin != ORIGIN:
            return self._send(403, {"error": "origin"})
        if not _allowed("rv:" + self._asker(), REVIEWS_PER_WINDOW):
            return self._send(429, {"error": "busy"})
        data = self._body(REVIEWS_BODY)
        if data is None:
            return self._send(400, {"error": "bad"})
        if data.get("from") == "site":
            if origin != ORIGIN:
                return self._send(403, {"error": "origin"})
            if data.get("hp"):                 # the field people never see: a robot, thanked
                return self._send(200, {"ok": True})
        import admin
        import official
        import reviews
        # A robot pays for every review it would send (reviews.work_digest),
        # and one taken is never taken again - checked and taken in one step
        # before anything is counted, spent whatever comes of the review.
        work = reviews.work_digest(data)
        if work is None or not reviews.work_claim(work):
            return self._send(400, {"error": "work"})
        import asker
        before = data.get("consent") is True and type(data.get("stars")) is int and 1 <= data["stars"] <= 5
        # An IPv6 sender's network as a /48: one place may hold many /64s.
        today = _count("rv-net:" + asker.network(self._asker(), v6=48), reviews.NET_DAY_MOST) if before else 1
        rv_dir = CONF.get("STATS_DIR", os.path.join(admin.SITE, "stats"))
        kept: list = []
        status, body = reviews.accept(rv_dir, data, official.kind(self.headers.get(official.HEADER)), today,
                                      _reviews_json(), kept)
        if kept and push_ready():
            review_notice(data["stars"], "site" if data.get("from") == "site" else "app")
        return self._send(status, body)

    def _feedback_export(self) -> None:
        token = CONF.get("FEEDBACK_READ_TOKEN", "")
        given = (self.headers.get("Authorization") or "")[7:].strip() \
            if (self.headers.get("Authorization") or "").lower().startswith("bearer ") else ""
        if len(token) < 24:
            return self._send(404, {"error": "not found"})
        if not hmac.compare_digest(given.encode(), token.encode()):
            time.sleep(0.5)
            return self._send(401, {"error": "token"})
        import admin
        import feedback
        query = {k: v[0] for k, v in urllib.parse.parse_qs(self.path.partition("?")[2]).items()}
        try:
            days = int(query.get("days", "30"))
        except ValueError:
            days = 30
        return self._send(200, feedback.export(CONF.get("STATS_DIR", os.path.join(admin.SITE, "stats")), days))

    def _sync(self) -> None:
        """Someone's encrypted copy under a slot (sync.py), for anyone: no
        account. The address is never kept, logged or tied to the slot: the
        limits hold it in memory only, and the slot beside it for its own.
        A slot's limit counts only requests its credential came with, so
        nobody else can use it up."""
        if self._refused("sync"):
            return
        import sync
        slot = self.path.split("?", 1)[0][len(SYNC):]
        if not sync.SLOT.match(slot):
            return self._send(404, {"error": "not found"})
        addr = self._asker()
        if not _allowed("sync:" + addr, SYNC_PER_WINDOW):
            return self._send(429, {"error": "slow down"})
        if self.command != "GET" and not _allowed("sync-w:" + addr, SYNC_WRITES_PER_WINDOW):
            return self._send(429, {"error": "slow down"})
        where = _stats_dir()
        auth = self.headers.get("X-Sync-Auth") or ""
        if auth and not sync.AUTH.match(auth):
            return self._send(400, {"error": "auth"})
        own, own_writes = "sync-slot:" + slot, "sync-slot-w:" + slot
        if self.command != "DELETE" and (_full(own, SYNC_SLOT_PER_WINDOW) or (
                self.command == "PUT" and _full(own_writes, SYNC_SLOT_WRITES_PER_WINDOW))):
            return self._send(429, {"error": "slow down"})
        try:
            if self.command == "GET":
                got = sync.get(where, slot, auth)
                if got:
                    _count(own, SYNC_SLOT_PER_WINDOW, WINDOW)
                return self._send(200, got) if got else self._send(404, {"error": "none"})
            if self.command == "DELETE":
                return self._send(200, {"deleted": sync.delete(where, slot, auth)})
        except sync.Refused:
            return self._send(403, {"error": "refused"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length > sync.MAX_BODY:
            self.close_connection = True
            return self._send(413, {"error": "too big", "most": sync.MAX_BLOB})
        if length <= 0:
            return self._send(400, {"error": "body"})
        try:
            data = json.loads(self.rfile.read(length))
        except (ValueError, TypeError, RecursionError):
            return self._send(400, {"error": "body"})
        if not isinstance(data, dict):
            return self._send(400, {"error": "body"})
        if not sync.exists(where, slot) and not _allowed("sync-new:" + addr, SYNC_NEW_PER_DAY, DAY):
            return self._send(429, {"error": "slow down"})
        # What one network writes in a day, slots old and new together: the
        # disk everyone shares is not a few neighbours' to fill.
        if not _spend("sync-bytes:" + self._network(), max(0, sync.blob_size(data.get("blob"))),
                      SYNC_BYTES_PER_DAY):
            return self._send(429, {"error": "slow down"})
        try:
            status, body = sync.put(where, slot, data.get("version_seen"), data.get("blob"), auth)
        except OSError as e:
            print(f"[donate] sync: not stored ({type(e).__name__})", file=sys.stderr, flush=True)
            return self._send(503, {"error": "not stored"})
        if status != 403:
            _count(own, SYNC_SLOT_PER_WINDOW, WINDOW)
            _count(own_writes, SYNC_SLOT_WRITES_PER_WINDOW, WINDOW)
        if status == 200:
            try:
                sync_watch(where)
            except Exception as e:  # noqa: BLE001 - a warning never stops a write
                print(f"[donate] sync space: {type(e).__name__}", file=sys.stderr, flush=True)
        return self._send(status, body)

    def _meet(self) -> None:
        """The meeting point (meet.py), for anyone: no account. The address
        is never kept, logged or tied to a slot: whoami says it back, the
        check connects to it alone, the limits hold it in memory only."""
        if self._refused("meet"):
            return
        import meet
        path = self.path.split("?", 1)[0]
        addr = self._asker()
        if not _allowed("meet:" + addr, MEET_PER_WINDOW):
            return self._send(429, {"error": "slow down"})
        if path == MEET_WHOAMI:
            if self.command != "GET":
                return self._send(405, {"error": "method"})
            seen = meet.whoami(self._asker(whole=True))
            return self._send(200, {"address": seen}) if seen else \
                self._send(503, {"error": "unknown"})
        if path == MEET_CHECK:
            if self.command != "POST":
                return self._send(405, {"error": "method"})
            if CONF.get("MEET_CHECK", "") != "1":
                return self._send(503, {"error": "not here"})
            if not _allowed("meet-c:" + addr, MEET_CHECKS_PER_WINDOW):
                return self._send(429, {"error": "slow down"})
            data = self._body(meet.MAX_BODY)
            if data is None:
                self.close_connection = True
                return self._send(400, {"error": "body"})
            # The whole address the request came from, not the limits' /64:
            # the check connects to that one alone.
            return self._send(*meet.check(self._asker(whole=True),
                                          data.get("port"), data.get("name")))
        slot = path[len(MEET):]
        if not meet.SLOT.match(slot) or self.command not in ("GET", "PUT", "DELETE"):
            return self._send(404, {"error": "not found"})
        if self.command != "GET" and not _allowed("meet-w:" + addr, MEET_WRITES_PER_WINDOW):
            return self._send(429, {"error": "slow down"})
        where = _stats_dir()
        auth = self.headers.get(meet.AUTH_HEADER) or ""
        if auth and not meet.AUTH.match(auth):
            return self._send(400, {"error": "auth"})
        if self.command == "GET":
            got = meet.get(where, slot)
            return self._send(200, got) if got else self._send(404, {"error": "none"})
        if self.command == "DELETE":
            try:
                return self._send(200, {"deleted": meet.delete(where, slot, auth)})
            except meet.Refused:
                return self._send(403, {"error": "refused"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length > meet.MAX_BODY:
            self.close_connection = True
            return self._send(413, {"error": "too big", "most": meet.MAX_BLOB})
        data = self._body(meet.MAX_BODY)
        if not data:
            return self._send(400, {"error": "body"})
        if not meet.exists(where, slot) and not _allowed("meet-new:" + addr, MEET_NEW_PER_DAY, DAY):
            return self._send(429, {"error": "slow down"})
        if not _spend("meet-bytes:" + self._network(), max(0, meet.blob_size(data.get("blob"))),
                      MEET_BYTES_PER_DAY):
            return self._send(429, {"error": "slow down"})
        try:
            return self._send(*meet.put(where, slot, data.get("blob"), auth))
        except OSError as e:
            print(f"[donate] meet: not stored ({type(e).__name__})", file=sys.stderr, flush=True)
            return self._send(503, {"error": "not stored"})

    def _sync_pair(self) -> None:
        """A one-time pair code's package (sync_pair.py): the sealed sync
        code one computer hands another, in memory alone, given once.
        Neither the slot, its credential nor the address is written or
        logged; the address only in the limits' memory."""
        if self._refused("sync"):
            return
        import sync_pair
        rest = self.path.split("?", 1)[0][len(SYNC_PAIR):]
        slot, _, tail = rest.partition("/")
        if not sync_pair.SLOT.match(slot) or tail not in ("", "state") \
                or (tail and self.command != "GET"):
            return self._send(404, {"error": "not found"})
        addr = self._asker()
        if not _allowed("pair:" + addr, PAIR_PER_WINDOW):
            return self._send(429, {"error": "slow down"})
        auth = self.headers.get("X-Sync-Auth") or ""
        if not sync_pair.AUTH.match(auth):
            return self._send(400, {"error": "auth"})
        pairs = sync_pair.PAIRS
        if self.command == "GET" and tail == "state":
            state = pairs.state(slot, auth)
            return self._send(200, {"state": state}) if state else self._send(404, {"error": "none"})
        if self.command == "GET":
            blob = pairs.take(slot, auth)
            if blob is None:
                return self._send(404, {"error": "none"})
            return self._send(200, {"blob": base64.b64encode(blob).decode("ascii")})
        if self.command == "DELETE":
            return self._send(200, {"deleted": pairs.delete(slot, auth)})
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length > sync_pair.MAX_BODY:
            self.close_connection = True
            return self._send(413, {"error": "too big"})
        if length <= 0:
            return self._send(400, {"error": "body"})
        try:
            data = json.loads(self.rfile.read(length))
        except (ValueError, TypeError, RecursionError):
            return self._send(400, {"error": "body"})
        if not isinstance(data, dict):
            return self._send(400, {"error": "body"})
        if not _allowed("pair-new:" + addr, PAIR_NEW_PER_DAY, DAY):
            return self._send(429, {"error": "slow down"})
        status, body = pairs.put(slot, auth, data.get("blob"))
        return self._send(status, body)

    def _together(self) -> None:
        """Watch together's relay (together.py): a room's sealed messages,
        in memory only. Neither the room, the member, the room's credential
        nor the address is kept beyond memory or logged (the rate limit
        holds the address; the room, its credential's hash). An IPv6
        address counts by its /64, as everywhere here (_asker)."""
        if self._refused("together"):
            return
        import together
        path, _, query = self.path.partition("?")
        room = path[len(TOGETHER):]
        if not together.ROOM.match(room):
            return self._send_quiet(404, {"error": "not found"})
        member = (self.headers.get(together.MEMBER_HEADER) or "").strip().lower()
        if not together.MEMBER.match(member):
            return self._send_quiet(400, {"error": "member"})
        # From 1.6.11; an older app sends none (together.py says what then).
        auth = (self.headers.get(together.AUTH_HEADER) or "").strip().lower()
        if auth and not together.AUTH.match(auth):
            return self._send_quiet(400, {"error": "auth"})
        addr = self._asker()
        if not _allowed("tg:" + addr, TOGETHER_PER_WINDOW):
            return self._send_quiet(429, {"error": "slow down"})
        # Asking for a room that is not there makes it: without a limit of
        # its own one address filled every room there is (leaving is no room).
        if self.command != "DELETE" and not together.RELAY.has(room) \
                and not _allowed("tg-new:" + addr, TOGETHER_NEW_PER_WINDOW):
            return self._send_quiet(429, {"error": "slow down"})
        if self.command == "GET":
            args = {k: v[0] for k, v in urllib.parse.parse_qs(query).items()}
            try:
                after = int(args.get("after", "0"))
                wait = float(args.get("wait", "0"))
            except ValueError:
                return self._send_quiet(400, {"error": "after or wait"})
            if wait != wait:                     # NaN
                return self._send_quiet(400, {"error": "after or wait"})
            return self._send_quiet(*together.RELAY.poll(room, member, after, wait, addr, auth))
        if self.command == "DELETE":
            return self._send_quiet(*together.RELAY.leave(room, member, auth))
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length > together.MAX_MESSAGE:
            self.close_connection = True
            return self._send_quiet(413, {"error": "too big", "most": together.MAX_MESSAGE})
        if length <= 0:
            return self._send_quiet(400, {"error": "body"})
        blob = self.rfile.read(length)
        return self._send_quiet(*together.RELAY.post(room, member, blob, auth, addr))

    # -- the waiting list (waitlist.py) ------------------------------------------

    def _html(self, status: int, data: bytes) -> None:
        """A page of the site, answered by the service: never kept, never
        indexed, and only the site's origin sent on from it as referrer (a
        removal link's code is in its address)."""
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        # Not no-referrer: a browser then names its form's Origin "null".
        self.send_header("Referrer-Policy", "strict-origin")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self._write(data)

    def _form(self, most: int) -> dict | None:
        """The form posted (application/x-www-form-urlencoded) as lists of
        values; None for one bigger than *most* or that is no form."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if length < 0 or length > most:
            return None
        try:
            text = self.rfile.read(length).decode("utf-8") if length else ""
            return urllib.parse.parse_qs(text, keep_blank_values=True, max_num_fields=12)
        except (UnicodeError, ValueError):
            return None

    def _same_site(self) -> bool:
        """Sent by the site's own page: its Origin, or - a browser that
        names none - Sec-Fetch-Site saying so."""
        origin = (self.headers.get("Origin") or "").rstrip("/")
        if origin:
            return origin == ORIGIN
        return self.headers.get("Sec-Fetch-Site") == "same-origin"

    def _waitlist_join(self, app: str) -> None:
        """The form on /apple/ or /android/ (*app*), sent: the address kept (or not, if it is
        there already - the page says the same), and the page answered with
        the link that removes it, or with the form and what to fix beside
        its field. Nothing of the request is kept but the address, the
        devices, the language and the moment; the rate limit holds the IP
        address in memory alone."""
        import mx
        import waitlist
        site = _site_root()
        public = os.path.join(site, "public")
        form = self._form(4096)
        got = (lambda k: (form or {}).get(k) or [""])
        lang = waitlist.pick_lang(site, got("lang")[0], self.headers.get("X-Site-Lang"))
        w = waitlist.words(site, lang, app)
        typed = got("email")[0][:300]
        picked = waitlist.devices((form or {}).get("device") or [], app)

        def page(block: str) -> bytes:
            return waitlist.page(public, lang, block, app)

        def again(where: str, key: str, status: int = 200) -> None:
            block = waitlist.form(public, lang, w, typed, picked, {where: key}, app)
            if not block:
                block = waitlist.said(w, "wl_h", key, app=app)
            return self._html(status, page(block))

        if form is None or not self._same_site():
            return again("email", "wl_err_failed", 400)
        if not _allowed("wl:" + self._asker(), WAITLIST_PER_WINDOW):
            return again("email", "wl_err_busy", 429)
        try:
            if _waitlist(app).closed(time.time(), waitlist.in_store(site, app)):
                return self._html(200, page(waitlist.said(w, "wl_closed_h", "wl_closed_p", app=app)))
        except waitlist.Broken:
            return again("email", "wl_err_failed", 500)
        if got("hp")[0]:
            # A robot filled in the field people never see: thanked, not kept.
            link = waitlist.leave_link(ORIGIN, waitlist.new_code(), lang, app)
            return self._html(200, page(waitlist.done(w, link)))
        if not picked:
            return again("device", "wl_err_device")
        addr = waitlist.address(typed)
        if addr is None:
            return again("email", "wl_err_email")
        email, ascii_domain = addr
        if mx.takes_mail(ascii_domain) is False:
            return again("email", "wl_err_domain")
        # The list everyone shares is not a few neighbours' to fill.
        if not _allowed("wl-net:" + self._network(), WAITLIST_NET_PER_DAY, DAY):
            return again("email", "wl_err_busy", 429)
        try:
            code, new = _waitlist(app).add(email, picked, lang, w.get("wl_fine", ""), time.time(),
                                        waitlist.in_store(site, app))
        except (waitlist.Broken, waitlist.Full, OSError) as e:
            _fault(e, "the waiting list could not keep an address")
            return again("email", "wl_err_failed", 500)
        if new:
            try:
                total = _waitlist(app).view(time.time(), waitlist.in_store(site, app))["totals"]["all"]
            except (waitlist.Broken, OSError, KeyError, TypeError):
                total = None
            waitlist_notice(picked, total)
        link = waitlist.leave_link(ORIGIN, code, lang, app)
        return self._html(200, page(waitlist.done(w, link)))

    def _waitlist_leave(self, app: str, asked: bool) -> None:
        """The link that removes an address: opened (GET), it asks first -
        a mail scanner that follows it removes nothing; confirmed (POST),
        the address it was made for is gone. The page says the same whether
        there was one or not."""
        import waitlist
        site = _site_root()
        public = os.path.join(site, "public")
        if asked:
            try:                                # a mail program may add marks of its own
                query = urllib.parse.parse_qs(self.path.partition("?")[2], max_num_fields=50)
            except ValueError:
                query = {}
            code = (query.get("c") or [""])[0]
            lang = waitlist.pick_lang(site, (query.get("lang") or [""])[0], self.headers.get("X-Site-Lang"))
        else:
            form = self._form(1024) or {}
            code = (form.get("c") or [""])[0]
            lang = waitlist.pick_lang(site, (form.get("lang") or [""])[0], self.headers.get("X-Site-Lang"))
        w = waitlist.words(site, lang, app)

        def page(block: str) -> bytes:
            return waitlist.page(public, lang, block, app)

        if not waitlist.CODE_RE.match(code):
            return self._html(200, page(waitlist.said(w, "wl_leave_bad_h", "wl_leave_bad_p", app=app)))
        if asked:
            return self._html(200, page(waitlist.leave_form(w, lang, code, app)))
        if not self._same_site():
            return self._html(400, page(waitlist.said(w, "wl_leave_h", "wl_err_failed", False)))
        if not _allowed("wl:" + self._asker(), WAITLIST_PER_WINDOW):
            return self._html(429, page(waitlist.said(w, "wl_leave_h", "wl_err_busy", False)))
        try:
            _waitlist(app).leave(code, time.time(), waitlist.in_store(site, app))
        except (waitlist.Broken, OSError) as e:
            _fault(e, "the waiting list could not remove an address")
            return self._html(500, page(waitlist.said(w, "wl_leave_h", "wl_err_failed", False)))
        return self._html(200, page(waitlist.said(w, "wl_gone_h", "wl_gone_p", app=app)))

    def _send_quiet(self, status: int, body: dict) -> None:
        """_send, for an answer whose asker may have gone meanwhile (a long
        poll): a closed connection is no error worth a line in the log."""
        try:
            self._send(status, body)
        except OSError:
            self.close_connection = True

    def do_GET(self) -> None:
        self._answer(self._on_get)

    def do_POST(self) -> None:
        self._answer(self._on_post)

    def do_PUT(self) -> None:
        self._answer(self._on_put)

    def do_DELETE(self) -> None:
        self._answer(self._on_delete)

    def _on_put(self) -> None:
        if self.path.split("?", 1)[0].startswith(MEET):
            return self._meet()
        if self.path.split("?", 1)[0].startswith(SYNC_PAIR):
            return self._sync_pair()
        if self.path.split("?", 1)[0].startswith(SYNC):
            return self._sync()
        return self._send(404, {"error": "not found"})

    def _on_delete(self) -> None:
        path = self.path.split("?", 1)[0]
        if path.startswith(MEET):
            return self._meet()
        if path.startswith(SYNC_PAIR):
            return self._sync_pair()
        if path.startswith(SYNC):
            return self._sync()
        if path.startswith(TOGETHER):
            return self._together()
        return self._send(404, {"error": "not found"})

    def _on_get(self) -> None:
        path = self.path.split("?", 1)[0]
        if path.startswith(MEET):
            return self._meet()
        if path.startswith(SYNC_PAIR):
            return self._sync_pair()
        if path.startswith(SYNC):
            return self._sync()
        if path.startswith(TOGETHER):
            return self._together()
        if path == "/admin-session":
            # nginx's auth_request: a valid session cookie lets the browser
            # in without the password prompt, and names the admin.
            user = session_user(self.headers.get("Cookie") or "")
            self.send_response(204 if user else 401)
            if user:
                self.send_header("X-Admin-User", user)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/dl-once":
            return self._dl_once()
        if path in WAITLIST_LEAVE:
            return self._waitlist_leave(WAITLIST_LEAVE[path], asked=True)
        if path == "/admin/news":
            return self._news()
        if path == FEEDBACK_EXPORT:
            return self._feedback_export()
        if path == "/admin/login" and self._user() and "invite=" not in self.path:
            return self._redirect("/admin/")          # signed in already
        if path in PUBLIC_GET:
            return self._open_file(path)
        if path == "/admin/" or path in ADMIN_GET:
            return self._admin(path)
        if path == "/support/status":       # --check, through the socket; nginx does not pass it on
            return self._send(200, {"stripe": bool(_secret()), "dialog": bool(PUBLISHABLE)})
        if OLD_PATHS.get(path, path) != "/pay/config":
            return self._send(404, {"error": "not found"})
        if not PUBLISHABLE or not _secret():
            return self._send(503, {"error": "not configured"})
        # pmc too: the page's card form must name the same payment method
        # configuration as the PaymentIntent it is made for (not a secret).
        row = CURRENCIES[CURRENCY]
        self._send(200, {"publishableKey": PUBLISHABLE, "currency": CURRENCY,
                         "country": COUNTRY, "name": NAME, "pmc": PMC[0],
                         "currencies": CURRENCIES,
                         # a page cached from before the currencies:
                         "min": row["min"], "max": row["max"], "presets": row["presets"]})

    def _on_post(self) -> None:
        path = self.path.split("?", 1)[0]
        if path.startswith(MEET):
            return self._meet()
        if path.startswith(TOGETHER):
            return self._together()
        if path.startswith(SIGN_IN):
            return self._sign_in(path[len(SIGN_IN):])
        if path in ADMIN_POST or path.startswith(ACCOUNT):
            return self._admin_post(path)
        if path == FEEDBACK_POST:
            return self._feedback()
        if path == FEEDBACK_REPLIES:
            return self._feedback_replies()
        if path == REVIEWS_SEND:
            return self._reviews_send()
        if path in WAITLIST_JOIN:
            return self._waitlist_join(WAITLIST_JOIN[path])
        if path in WAITLIST_LEAVE:
            return self._waitlist_leave(WAITLIST_LEAVE[path], asked=False)
        path = OLD_PATHS.get(path, path)
        if path not in ("/pay/session", "/pay/wallet"):
            return self._send(404, {"error": "not found"})
        origin = (self.headers.get("Origin") or "").rstrip("/")
        if origin != ORIGIN:
            return self._send(403, {"error": "origin"})
        addr = self._asker()
        if not _allowed(addr):
            return self._send(429, {"error": "slow down"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 1024:
            return self._send(400, {"error": "body"})
        try:
            data = json.loads(self.rfile.read(length))
            amount = int(data.get("amount"))
            currency = str(data.get("currency") or CURRENCY).lower()
        except (ValueError, TypeError, AttributeError, OverflowError, RecursionError):
            # The last two: an amount written 1e999, brackets nested without end.
            return self._send(400, {"error": "amount"})
        row = CURRENCIES.get(currency)
        if row is None:
            return self._send(400, {"error": "currency"})
        lo, hi = int(row["min"]), int(row["max"])     # type: ignore[call-overload]
        if not lo <= amount <= hi:
            return self._send(400, {"error": "amount", "min": lo, "max": hi})
        if currency in WHOLE_UNITS and amount % 100:
            return self._send(400, {"error": "amount"})
        if not pay_room():
            return self._send(503, {"error": "busy"})
        if path == "/pay/session":
            status, body = create_session(amount, currency)
            return self._send(status, body)
        method = str(data.get("paymentMethod") or "")
        if not _PM.match(method):
            return self._send(400, {"error": "payment method"})
        email = str(data.get("email") or "").strip()[:254]
        name = str(data.get("name") or "").strip()
        status, body = wallet_pay(amount, currency, method, email if "@" in email else "", name)
        self._send(status, body)



LISTEN = CONF.get("LISTEN", "unix:/var/run/iptv_donate/donate.sock")
#: The group nginx's workers run as (www on FreeBSD): the socket is theirs
#: and this service's alone, 0660 (open_to_nginx). The rc file makes the
#: socket's folder iptv:www 0750 with the same group
#: (iptv_donate_socket_group in rc.conf; the two name one group).
SOCKET_GROUP = CONF.get("SOCKET_GROUP", "www")
#: Nothing opens the socket wider: the service does not start on one it
#: cannot keep to that group (open_to_nginx). A developer's machine names a
#: group of its own user's.


def _gb(n: int) -> str:
    return f"{n / 1024 ** 3:.1f} GB" if n >= 1024 ** 3 else f"{n / 1024 ** 2:.0f} MB"


def sync_watch(stats_dir: str) -> dict:
    """sync.usage(), and past sync.WARN_SHARE a word in the log and on the
    owner's devices - once a day at most, again at once after it was back
    under. Neither says anything about a slot or an address."""
    import sync
    used = sync.usage(stats_dir)
    now = time.time()
    with _LOCK:
        if not used["warn"]:
            _SYNC_WARNED[0] = 0.0
            return used
        if now - _SYNC_WARNED[0] < SYNC_WARN_EVERY:
            return used
        _SYNC_WARNED[0] = now
    what = (f"{used['share']:.0%} of the {_gb(used['most'])} for sync in use, "
            f"{used['slots']} copies")
    print(f"[donate] sync: {what}", file=sys.stderr, flush=True)
    if push_ready():
        threading.Thread(target=push, args=(
            "Settings sync is full" if used["full"] else "Settings sync is filling up",
            what + (" - new copies are refused" if used["full"]
                    else " - past 100 % new copies are refused"),
            "/admin/#sync", "sync-space"), daemon=True).start()
    return used


def _sync_cleanup() -> None:
    """Once a day: the sync slots nobody has used for sync.KEEP_DAYS go (the
    privacy policy's 180 days), the space the rest take is looked at
    (sync_watch), the meeting point's slots not written for meet.KEEP_DAYS
    go (its 14 days), the day's refusals of modified builds are summed in the
    log, and the reports older than feedback.KEEP_DAYS go (the privacy
    policy's 12 months)."""
    import sync
    while True:
        try:
            gone = sync.cleanup(_stats_dir())
            if gone:
                print(f"[donate] sync: {gone} slot(s) unused for {sync.KEEP_DAYS} days removed",
                      file=sys.stderr, flush=True)
            sync_watch(_stats_dir())
        except Exception as e:  # noqa: BLE001 - the cleanup keeps its schedule
            print(f"[donate] sync cleanup: {type(e).__name__}", file=sys.stderr, flush=True)
        try:
            import meet
            gone = meet.cleanup(_stats_dir())
            if gone:
                print(f"[donate] meet: {gone} slot(s) not written for {meet.KEEP_DAYS} days removed",
                      file=sys.stderr, flush=True)
        except Exception as e:  # noqa: BLE001 - the cleanup keeps its schedule
            print(f"[donate] meet cleanup: {type(e).__name__}", file=sys.stderr, flush=True)
        try:
            import together
            seen = together.RELAY.counts()
            if seen["opened"]:
                print(f"[donate] together: {seen['opened']} room(s) in the last day, "
                      f"{seen['rooms']} open now", file=sys.stderr, flush=True)
        except Exception as e:  # noqa: BLE001 - the cleanup keeps its schedule
            print(f"[donate] together counts: {type(e).__name__}", file=sys.stderr, flush=True)
        try:
            import official
            official.REFUSED.flush()
            seen = official.REFUSED.take()
            if seen:
                print(f"[donate] modified builds: {sum(seen.values())} request(s) refused in the last day ("
                      + ", ".join(f"{s} {seen[s]}" for s in official.SERVICES if s in seen) + ")",
                      file=sys.stderr, flush=True)
        except Exception as e:  # noqa: BLE001 - the cleanup keeps its schedule
            print(f"[donate] refusal counts: {type(e).__name__}", file=sys.stderr, flush=True)
        try:
            import feedback
            gone = feedback.prune(_stats_dir())
            if gone:
                print(f"[donate] feedback: {gone} report(s) older than {feedback.KEEP_DAYS} days removed",
                      file=sys.stderr, flush=True)
        except Exception as e:  # noqa: BLE001 - the cleanup keeps its schedule
            print(f"[donate] feedback cleanup: {type(e).__name__}", file=sys.stderr, flush=True)
        time.sleep(86400)


class _Quiet:
    """What both servers share: room for a burst of connections to wait
    their turn (the default is five; nginx was told "try again" past it),
    and a connection that fails said in the log by its kind and place -
    never the default's traceback, whose last line can repeat what a
    request sent."""
    daemon_threads = True
    request_queue_size = 128

    def handle_error(self, request, client_address) -> None:
        e = sys.exc_info()[1]
        if e is None or isinstance(e, (BrokenPipeError, ConnectionError, TimeoutError)):
            return                          # whoever asked went away
        _fault(e, "a connection failed")


class UnixHTTPServer(_Quiet, socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    pass


class TCPHTTPServer(_Quiet, ThreadingHTTPServer):
    pass


def keep_private(stats_dir: str) -> int:
    """Everything kept beside the statistics is this service's alone to
    read - reports, the admins, the sync copies, the counts: the folder and
    what is in it narrowed at each start (files 0600, folders 0700),
    whatever an earlier version, a copy made by hand or a restore left
    wider. What is someone else's (not this user's) is left as it is. How
    many were narrowed."""
    import stat
    narrowed = 0
    try:
        os.makedirs(stats_dir, mode=0o700, exist_ok=True)
    except OSError:
        return 0
    me = os.geteuid() if hasattr(os, "geteuid") else -1
    for where, _dirs, files in os.walk(stats_dir):
        for path, want in [(where, 0o700)] + [(os.path.join(where, f), 0o600) for f in files]:
            try:
                st = os.lstat(path)
                if stat.S_ISLNK(st.st_mode) or st.st_uid != me or not stat.S_IMODE(st.st_mode) & 0o077:
                    continue
                os.chmod(path, stat.S_IMODE(st.st_mode) & want)
                narrowed += 1
            except OSError:
                continue
    return narrowed


class SocketNotPrivate(Exception):
    """The socket cannot be kept to nginx's workers and this service: the
    service does not start (main). Its words say why, for the log."""


def open_to_nginx(path: str, group: str = SOCKET_GROUP) -> str:
    """The socket at *path* for nginx's workers and this service alone:
    its group *group*, mode 0660. In the rc file's folder (iptv:www 0750) a
    new file already has the folder's group, as FreeBSD gives every new
    file; elsewhere it is given it. Where the group does not exist, or this
    user may not give it (it is not one of the group's), it fails closed:
    SocketNotPrivate, the socket as it was made (0660, never wider), and
    the service does not start - there is no way to open it to every user.
    What was done, for the start line."""
    import grp
    try:
        gid = grp.getgrnam(group).gr_gid if group else None
    except KeyError:
        gid = None
    if gid is not None:
        try:
            if os.stat(path).st_gid != gid:
                os.chown(path, -1, gid)
            os.chmod(path, 0o660)
            return f"0660, group {group}"
        except OSError:
            pass
    if gid is not None:
        why = f"the group {group!r} could not be given"
    elif group:
        why = f"no group {group!r} here"
    else:
        why = "SOCKET_GROUP is empty"
    raise SocketNotPrivate(
        f"the socket {path} cannot be nginx's and this service's alone: {why}. SOCKET_GROUP in "
        f"{CONFIG_FILE} names the group nginx's workers run as, the same as the rc file's "
        "iptv_donate_socket_group (on a developer's machine, a group of its own user's)")


#: How often the statistics' own thread counts what nginx handed over.
STATS_EVERY = 60


def _stats_loop() -> None:
    """The statistics counted every STATS_EVERY seconds from the lines in
    memory (stats_collect.collect); the country database looked at once a
    day. A run that fails is said by its kind and the next one comes."""
    import stats_collect
    fetched = 0.0
    while True:
        time.sleep(STATS_EVERY)
        try:
            fetch = time.time() - fetched > 86400
            stats_collect.collect(with_fetch=fetch)
            if fetch:
                fetched = time.time()
        except Exception as e:  # noqa: BLE001 - the next run comes all the same
            print(f"[donate] statistics: a run failed ({type(e).__name__})", file=sys.stderr, flush=True)


def start_statistics() -> str:
    """The socket nginx sends the statistics' lines to (STATS_SOCKET), made
    nginx's workers' and this service's alone as the other one is
    (open_to_nginx), and the thread that counts them. Where the socket cannot
    be kept to them it is not opened: no statistics, the rest of the service
    runs. On SIGTERM the lines still waiting are counted before it stops."""
    import stats_collect
    import stats_inbox
    where = stats_collect.SOCKET
    if not where.startswith("unix:"):
        return "off"
    path = where[5:]
    try:
        receiver = stats_inbox.Receiver(path, stats_collect.INBOX)
    except OSError as e:
        print(f"[donate] statistics: no socket at {path} ({e})", file=sys.stderr, flush=True)
        return "off"
    try:
        how = open_to_nginx(path)
    except SocketNotPrivate as e:
        receiver.close()
        print(f"[donate] statistics off: {e}", file=sys.stderr, flush=True)
        return "off"
    receiver.start()
    stats_collect._SERVING.append(True)
    threading.Thread(target=_stats_loop, name="statistics", daemon=True).start()

    def stop(signum, _frame) -> None:
        try:
            stats_collect.collect()
        except Exception as e:  # noqa: BLE001 - stopping all the same
            print(f"[donate] statistics: the last run failed ({type(e).__name__})", file=sys.stderr, flush=True)
        receiver.close()
        raise SystemExit(0)
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, stop)
    swap = stats_collect.swap_state()
    swap_said = {"none": "no swap", "encrypted": "swap encrypted",
                 "plain": "SWAP NOT ENCRYPTED (" + ", ".join(swap["plain"]) + ") - see the server's runbook",
                 "unknown": "swap could not be asked"}[swap["state"]]
    asked = CONF.get("STATS_VISITS_DAYS", "365")
    cut = f" (STATS_VISITS_DAYS {asked} cut to {stats_collect.VISITS_DAYS_MAX})" \
        if asked.strip().isdigit() and int(asked) > stats_collect.VISITS_DAYS_MAX else ""
    print(f"[donate] statistics: lines from nginx at {path} ({how}), counted every {STATS_EVERY} s, "
          f"keys {'in memory and ' + stats_collect.KEYS_DIR if stats_collect.keys_now().folder else 'in memory alone'}, "
          f"{swap_said}, visits kept {stats_collect.VISITS_DAYS} days{cut}",
          file=sys.stderr, flush=True)
    return how


def _connection():
    import http.client
    if LISTEN.startswith("unix:"):
        path = LISTEN[5:]

        class Conn(http.client.HTTPConnection):
            def connect(self) -> None:
                self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.sock.settimeout(5)
                self.sock.connect(path)
        return Conn("localhost", timeout=5)
    host, _, port = LISTEN.rpartition(":")
    return http.client.HTTPConnection(host or "127.0.0.1", int(port), timeout=5)


def check() -> int:
    """Ask the running service how it is set up: GET /support/status."""
    try:
        conn = _connection()
        conn.request("GET", "/support/status")
        resp = conn.getresponse()
        print(resp.status, resp.read().decode("utf-8", "replace"))
        return 0 if resp.status == 200 else 1
    except OSError as e:
        print(f"no answer on {LISTEN}: {e}")
        return 1


def main() -> None:
    if "--check" in sys.argv[1:]:
        raise SystemExit(check())
    # Whatever this service makes from here on is its own alone to read
    # (the socket below is nginx's workers' too, by its group).
    os.umask(0o077)
    narrowed = keep_private(_stats_dir())
    if narrowed:
        print(f"[donate] {narrowed} file(s) and folder(s) beside the statistics were readable by others "
              "on this machine: now the service's alone", file=sys.stderr, flush=True)
    try:                                    # the front page's reviews: one deleted or never made comes back
        import reviews
        reviews.publish(_stats_dir(), _reviews_json())
    except Exception as e:  # noqa: BLE001 - support starts all the same
        print(f"[donate] the site's reviews not written: {type(e).__name__}", file=sys.stderr, flush=True)
    srv: socketserver.BaseServer
    how = ""
    if LISTEN.startswith("unix:"):
        path = LISTEN[5:]
        try:
            os.unlink(path)                 # a socket left by a stopped run
        except FileNotFoundError:
            pass
        # Made 0660 and the folder's group: never wider, and nginx's at once.
        old = os.umask(0o117)
        try:
            srv = UnixHTTPServer(path, Handler)
        finally:
            os.umask(old)
        try:
            how = f" ({open_to_nginx(path)})"
        except SocketNotPrivate as e:
            # Fails closed: nothing listens, nothing is left to connect to.
            srv.server_close()
            try:
                os.unlink(path)
            except OSError:
                pass
            print(f"[donate] not started: {e}", file=sys.stderr, flush=True)
            raise SystemExit(1) from None
    else:
        host, _, port = LISTEN.rpartition(":")
        srv = TCPHTTPServer((host or "127.0.0.1", int(port)), Handler)
    dialog = (f"on ({len(CURRENCIES)} currencies, {CURRENCY} by default)" if PUBLISHABLE
              else "off (no STRIPE_PUBLISHABLE_KEY)")
    print(f"[donate] listening on {LISTEN}{how}, Stripe {'set up' if _secret() else 'NOT set up'}, "
          f"tip dialog {dialog}, "
          f"push notifications {'ready' if push_ready() else 'off (no cryptography package)'}",
          file=sys.stderr, flush=True)
    if push_ready() and _secret():
        threading.Thread(target=_watch_donations, name="donations", daemon=True).start()
    threading.Thread(target=_sync_cleanup, name="sync-cleanup", daemon=True).start()
    threading.Thread(target=_forget_loop, name="forget-addresses", daemon=True).start()
    start_statistics()
    srv.serve_forever()


if __name__ == "__main__":
    main()
