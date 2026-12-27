#!/usr/bin/env python3
"""The waiting list for testing dopeIPTV on iPhone, iPad and Apple TV: the
form on /apple/ (render.jq apple_waitlist), what donate.py answers at
/apple/waitlist and /apple/leave, and the admin page's Waiting list tab
(/admin/waitlist, waitlist.js) - and the same for dopeIPTV for Android
(/android/, a list of its own: APPS).

What is kept, per address, in <STATS_DIR>/waitlist.json - this service's
alone to read (0600 in its 0700 folder), never in git:

- the address as it was typed, its domain in lower case;
- the devices ticked (iPhone, iPad, Apple TV);
- the language of the page it was sent from;
- when it was sent, to the second (UTC);
- the words agreed to: the line under the form, in that language;
- a hash (SHA-256) of the code that removes it - never the code itself;
- whether and when it was invited, once an admin marks it so.

Nothing else: no IP address (the rate limit holds it in memory only, for
ten minutes, as for feedback, and its network - an IPv4 address's /24, an
IPv6 one's /64 - for a day: one network puts WAITLIST_NET_PER_DAY
addresses on the list in a day, donate.py), no name, no browser, no
cookie. Nothing is
sent anywhere: this step sends no e-mail, and the list goes to nobody.

An address is gone the moment its code is used or an admin removes it.
All of the list is deleted 183 days after the app is first seen in the App
Store (site/apple.json's app_store set: the day is kept in the file as
"released"), and sign-ups are closed from that day. What is deleted is gone
from the server's backups as they expire (DEPLOY.md: two days).

The page says the same whether an address was on the list or not: a code
is made for both and kept only for a new one, the file is written either
way, and a code is answered the same whether it removed anything or not.
The address never reaches a log, a URL or GitHub: nothing here prints it,
the form is posted, and the tests use made-up ones.
"""

from __future__ import annotations

import calendar
import glob
import hashlib
import html
import json
import os
import re
import secrets
import threading
import time

FILE = "waitlist.json"
DEVICES = ("iphone", "ipad", "appletv")
#: Each app's list, the Android app's (/android/) kept as the Apple one's in
#: every way but in a file of its own: an address may be on both, and each
#: closes with its own app's release. *config* and *key* name where the
#: site says the app is in its store, *store* what such an address begins with.
APPS = {
    "apple": {"file": FILE, "devices": DEVICES, "config": "apple.json", "key": "app_store",
              "store": "https://apps.apple.com/"},
    "android": {"file": "waitlist-android.json", "devices": ("phone", "tablet", "tv"), "config": "android.json",
                "key": "play_store", "store": "https://play.google.com/store/apps/details?id="},
}
#: The site's own contact address (render.jq's $EMAIL): leaving without the link.
CONTACT = "info@solecraft.se"
#: After the app is in the App Store, the list is kept this long - then deleted.
KEEP_AFTER_RELEASE = 183 * 86400
#: The most addresses kept: a robot that slipped past the limits fills no disk.
MOST = 50000
#: The most the file may be read as (MOST addresses fit well within it).
MOST_BYTES = 64 * 1024 * 1024
RTL = frozenset({"ar", "fa", "he", "ur"})

#: A removal code: 144 random bits, as secrets.token_urlsafe makes them.
CODE_RE = re.compile(r"^[A-Za-z0-9_-]{24}$")
_ID_RE = re.compile(r"^[0-9a-f]{12}$")
_LANG_RE = re.compile(r"^[a-z]{2}$")
# An address's two halves: the local part as RFC 5322's dot-atom (ASCII:
# what TestFlight's invitation can be sent to), the domain as host names
# are, in any script (its ASCII form is asked of the DNS). Linear patterns.
_LOCAL = re.compile(r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*$")
_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


class Broken(Exception):
    """The list's file is there but cannot be read: nothing is written over
    it, and the page says something went wrong."""


class Full(Exception):
    """MOST addresses are kept already."""


# -- what is typed -------------------------------------------------------------

def address(text: object) -> tuple[str, str] | None:
    """*text* as an address to keep - its domain in lower case - and the
    domain's ASCII form for the DNS; None for anything that is not one."""
    if not isinstance(text, str):
        return None
    text = text.strip()
    if not text or len(text) > 254 or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in text):
        return None
    local, at, domain = text.rpartition("@")
    if not at or not local or len(local) > 64 or not _LOCAL.match(local):
        return None
    domain = domain.lower()
    if not domain or len(domain) > 253 or domain.endswith("."):
        return None
    try:
        ascii_ = domain.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    labels = ascii_.split(".")
    if len(ascii_) > 253 or len(labels) < 2 or not all(_LABEL.match(x) for x in labels):
        return None
    if not re.search(r"[a-z]", labels[-1]):          # an address's last part is a name, never a number
        return None
    return local + "@" + domain, ascii_


def devices(values: object, app: str = "apple") -> list[str]:
    """The devices ticked, each once, in the form's order."""
    got = values if isinstance(values, (list, tuple)) else [values]
    picked = {v for v in got if isinstance(v, str)}
    return [d for d in APPS[app]["devices"] if d in picked]


def new_code() -> str:
    return secrets.token_urlsafe(18)


def code_hash(code: str) -> str:
    return hashlib.sha256(code.encode("ascii")).hexdigest()


def _iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def _day(t: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(t))


def _day_start(day: str) -> float | None:
    try:
        return float(calendar.timegm(time.strptime(day, "%Y-%m-%d")))
    except (ValueError, TypeError, OverflowError):
        return None


# -- the list ------------------------------------------------------------------

class WaitList:
    """The addresses, in one file; every change under one lock and written
    whole (a new file put in its place), so a crash leaves the one before."""

    def __init__(self, folder: str, app: str = "apple") -> None:
        self.folder = folder
        self.app = app
        self.path = os.path.join(folder, APPS[app]["file"])
        self._lock = threading.Lock()

    def _read(self) -> dict:
        try:
            with open(self.path, "rb") as fh:
                raw = fh.read(MOST_BYTES + 1)
        except FileNotFoundError:
            return {"entries": []}
        except OSError as e:
            raise Broken(type(e).__name__) from None
        if len(raw) > MOST_BYTES:
            raise Broken("too large")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeError, RecursionError):
            raise Broken("not JSON") from None
        if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
            raise Broken("not the list")
        data["entries"] = [e for e in data["entries"] if isinstance(e, dict)
                           and isinstance(e.get("email"), str) and isinstance(e.get("id"), str)]
        return data

    def _sweep(self) -> None:
        """What a write the computer stopped in the middle of left beside
        the list - every address on it - deleted. Under the lock."""
        for left in glob.glob(glob.escape(self.path) + ".new.*"):
            try:
                os.unlink(left)
            except OSError:
                pass

    def _write(self, data: dict) -> None:
        os.makedirs(self.folder, mode=0o700, exist_ok=True)
        self._sweep()
        tmp = self.path + ".new." + secrets.token_hex(4)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _settle(self, data: dict, now: float, in_store: bool) -> bool:
        """The release day noted the first time the app is in the App
        Store, and the whole list deleted KEEP_AFTER_RELEASE after it.
        Whether *data* changed."""
        changed = False
        if in_store and not data.get("released"):
            data["released"] = _day(now)
            changed = True
        start = _day_start(str(data.get("released") or ""))
        if start is not None and now >= start + KEEP_AFTER_RELEASE and data["entries"]:
            data["entries"] = []
            changed = True
        return changed

    def closed(self, now: float, in_store: bool) -> bool:
        """Sign-ups are closed once the app is in the App Store."""
        with self._lock:
            self._sweep()
            data = self._read()
            if self._settle(data, now, in_store):
                self._write(data)
            return bool(data.get("released"))

    def add(self, email: str, picked: list[str], lang: str, agreed: str, now: float,
            in_store: bool = False) -> tuple[str, bool]:
        """A code for the page, and whether the address is new. A code is
        made either way and the file written either way, so neither the page
        nor the time it takes says whether the address was there - but only
        a new address keeps its code (a code made for one already there
        removes nothing)."""
        code = new_code()
        with self._lock:
            data = self._read()
            self._settle(data, now, in_store)
            key = email.lower()
            new = not any(e["email"].lower() == key for e in data["entries"])
            if new:
                if len(data["entries"]) >= MOST:
                    raise Full()
                ids = {e["id"] for e in data["entries"]}
                eid = secrets.token_hex(6)
                while eid in ids:
                    eid = secrets.token_hex(6)
                data["entries"].append({"id": eid, "email": email, "devices": picked, "lang": lang,
                                        "at": _iso(now), "agreed": agreed, "code": code_hash(code),
                                        "invited": None})
            self._write(data)
        return code, new

    def leave(self, code: str, now: float, in_store: bool = False) -> bool:
        """The address *code* was made for, removed - whether there was one
        only the return says; the file is written either way."""
        if not CODE_RE.match(code or ""):
            return False
        want = code_hash(code)
        with self._lock:
            data = self._read()
            self._settle(data, now, in_store)
            before = len(data["entries"])
            data["entries"] = [e for e in data["entries"] if not secrets.compare_digest(str(e.get("code") or ""), want)]
            self._write(data)
            return len(data["entries"]) < before

    # -- the admin page --------------------------------------------------------

    def view(self, now: float, in_store: bool = False) -> dict:
        """Everything the Waiting list tab shows, the newest first - never a
        code's hash."""
        with self._lock:
            data = self._read()
            if self._settle(data, now, in_store):
                self._write(data)
        rows = []
        for e in data["entries"]:
            picked = devices(e.get("devices") or [], self.app)
            invited = e.get("invited") if isinstance(e.get("invited"), str) else None
            rows.append({"id": e["id"], "email": e["email"], "devices": picked,
                         "lang": str(e.get("lang") or ""), "at": str(e.get("at") or ""), "invited": invited})
        # The newest first; of two in one second, the one added later.
        rows.reverse()
        rows.sort(key=lambda r: r["at"], reverse=True)
        totals = {"all": len(rows), "invited": sum(1 for r in rows if r["invited"])}
        for d in APPS[self.app]["devices"]:
            totals[d] = sum(1 for r in rows if d in r["devices"])
        released = data.get("released") if isinstance(data.get("released"), str) else None
        start = _day_start(released or "")
        return {"entries": rows, "totals": totals, "released": released,
                "deleted_on": _day(start + KEEP_AFTER_RELEASE) if start is not None else None}

    def waiting(self) -> int:
        """How many on the list wait for an invitation - not yet marked
        invited: the red count beside the admin page's Waiting list."""
        with self._lock:
            data = self._read()
        return sum(1 for e in data["entries"] if not isinstance(e.get("invited"), str))

    def revision(self) -> str:
        """A word that changes whenever the list does (it is written whole,
        a new file in its place)."""
        try:
            st = os.stat(self.path)
        except OSError:
            return "-"
        return f"{st.st_mtime_ns}:{st.st_size}"

    def mark(self, ids: object, invited: bool, now: float) -> int:
        """The addresses *ids* marked invited (today) or not; how many."""
        wanted = _ids(ids)
        n = 0
        with self._lock:
            data = self._read()
            for e in data["entries"]:
                if e["id"] in wanted:
                    e["invited"] = _iso(now) if invited else None
                    n += 1
            if n:
                self._write(data)
        return n

    def remove(self, ids: object) -> int:
        """The addresses *ids* removed at once; how many."""
        wanted = _ids(ids)
        with self._lock:
            data = self._read()
            before = len(data["entries"])
            data["entries"] = [e for e in data["entries"] if e["id"] not in wanted]
            gone = before - len(data["entries"])
            if gone:
                self._write(data)
        return gone


def _ids(ids: object) -> set[str]:
    if not isinstance(ids, list):
        return set()
    return {i for i in ids[:MOST] if isinstance(i, str) and _ID_RE.match(i)}


def in_store(site: str, app: str = "apple") -> bool:
    """site/apple.json names the app's App Store address, site/android.json
    its Google Play one (render.jq takes only one on the store itself)."""
    where = APPS[app]
    try:
        with open(os.path.join(site, "site", where["config"]), encoding="utf-8") as fh:
            url = json.load(fh).get(where["key"]) or ""
    except (OSError, ValueError, AttributeError):
        return False
    return isinstance(url, str) and url.startswith(where["store"])


# -- the pages -----------------------------------------------------------------

_CACHE: dict[str, tuple[float, object]] = {}
_CACHE_LOCK = threading.Lock()


def _cached(path: str, read):
    try:
        stamp = os.stat(path).st_mtime
    except OSError:
        return None
    with _CACHE_LOCK:
        hit = _CACHE.get(path)
        if hit and hit[0] == stamp:
            return hit[1]
    try:
        value = read(path)
    except (OSError, ValueError, UnicodeError):
        return None
    with _CACHE_LOCK:
        _CACHE[path] = (stamp, value)
    return value


def _json_file(path: str):
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    return data if isinstance(data, dict) else {}


def _text_file(path: str):
    with open(path, encoding="utf-8") as fh:
        return fh.read(2 * 1024 * 1024)


def languages(site: str) -> set[str]:
    try:
        names = os.listdir(os.path.join(site, "site", "lang"))
    except OSError:
        return {"en"}
    return {n[:-5] for n in names if n.endswith(".json") and _LANG_RE.match(n[:-5])} | {"en"}


def pick_lang(site: str, *asked: object) -> str:
    """The first of *asked* that is one of the site's languages, else English."""
    known = languages(site)
    for a in asked:
        if isinstance(a, str) and a in known:
            return a
    return "en"


def words(site: str, lang: str, app: str = "apple") -> dict:
    """The page's words in *lang*, English where it has none. The Android
    app's own (wla_*) stand in the place of the Apple app's (wl_*)."""
    base = _cached(os.path.join(site, "site", "lang", "en.json"), _json_file) or {}
    own = _cached(os.path.join(site, "site", "lang", lang + ".json"), _json_file) or {}
    said = {**base, **{k: v for k, v in own.items() if isinstance(v, str) and v.strip()}}
    if app == "android":
        said.update({"wl_" + k[4:]: v for k, v in said.items() if k.startswith("wla_")})
    return said


def _h(text: object) -> str:
    return html.escape(str(text), quote=True)


def _with_contact(text: str) -> str:
    """*text* escaped, its {email} the contact address as a link."""
    link = f'<a href="mailto:{CONTACT}">{CONTACT}</a>'
    return link.join(_h(part) for part in str(text).split("{email}"))


START, END = "<!--wl-->", "<!--/wl-->"
_EMAIL_TAIL = 'aria-describedby="wl-err-email" value="">'
_ERR = '<p class="wl-err" id="wl-err-{0}" hidden></p>'


def _page_of(public: str, lang: str, app: str) -> str | None:
    return _cached(os.path.join(public, "i18n", lang, app, "index.html"), _text_file)


def page(public: str, lang: str, block: str, app: str = "apple") -> bytes:
    """The app's page in *lang* with *block* where the form was -
    marked not to be indexed and to send on as referrer only the site's
    origin, never the address with a removal link's code in it (and not
    "no-referrer": with it a browser sends Origin: null on the form, and
    the service refuses what it cannot tell came from the site)
    is in its address). Without the page on disk, a plain one."""
    shell = _page_of(public, lang, app)
    if isinstance(shell, str) and START in shell and END in shell:
        head, _, rest = shell.partition(START)
        _, _, tail = rest.partition(END)
        out = head + START + block + END + tail
        out = out.replace('<meta name="robots" content="index,follow">',
                          '<meta name="robots" content="noindex,nofollow">\n<meta name="referrer" content="strict-origin">', 1)
        return out.encode("utf-8")
    side = "rtl" if lang in RTL else "ltr"
    return ("<!DOCTYPE html>\n"
            f'<html lang="{_h(lang)}" dir="{side}">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            '<meta name="robots" content="noindex,nofollow">\n<meta name="referrer" content="strict-origin">\n'
            '<title>dopeIPTV</title>\n<link rel="stylesheet" href="/style.css">\n</head>\n<body>\n'
            f'<main id="top"><section class="ap-more"><div class="wrap">{START}{block}{END}</div></section></main>\n'
            "</body>\n</html>\n").encode("utf-8")


def form(public: str, lang: str, w: dict, email: str = "", picked: list[str] | None = None,
         errors: dict | None = None, app: str = "apple") -> str:
    """The form as the page renders it, again - with what was typed and
    ticked kept, and each error beside its field. "" without the page."""
    shell = _page_of(public, lang, app)
    if not isinstance(shell, str) or START not in shell or END not in shell:
        return ""
    block = shell.partition(START)[2].partition(END)[0]
    errors = errors or {}
    for d in picked or []:
        block = block.replace(f'name="device" value="{d}">', f'name="device" value="{d}" checked>', 1)
    tail = 'aria-describedby="wl-err-email" value="' + _h(email) + '"'
    if "email" in errors:
        tail += ' aria-invalid="true" autofocus'
    block = block.replace(_EMAIL_TAIL, tail + ">", 1)
    if "device" in errors and "email" not in errors:
        first = f'name="device" value="{APPS[app]["devices"][0]}"'
        block = block.replace(first, first + " autofocus", 1)
    for where, key in errors.items():
        slot = "dev" if where == "device" else "email"
        block = block.replace(_ERR.format(slot), f'<p class="wl-err" id="wl-err-{slot}">{_h(w.get(key, key))}</p>', 1)
    return block


_MARK = ('<span class="wl-mark" aria-hidden="true"><svg viewBox="0 0 24 24" focusable="false">'
         '<path d="M5 12.5l4.5 4.5L19 7.5"/></svg></span>')


def done(w: dict, link: str) -> str:
    """On the list: the link that removes the address, shown this once."""
    return ('<div class="wl wl-said" id="waitlist" tabindex="-1">' + _MARK
            + f'<h2 class="wl-h">{_h(w.get("wl_done_h", ""))}</h2>'
            + f'<p class="wl-sub">{_h(w.get("wl_done_p", ""))}</p>'
            + '<div class="wl-keep">'
            + f'<p>{_h(w.get("wl_done_keep", ""))}</p>'
            + f'<p class="wl-link"><a href="{_h(link)}">{_h(link)}</a></p>'
            + "</div>"
            + f'<p class="wl-fine">{_with_contact(w.get("wl_done_again", ""))}</p>'
            + "</div>")


def said(w: dict, head_key: str, text_key: str, back: bool = True, app: str = "apple") -> str:
    """A plain answer: a heading, its words, the way back to the form."""
    out = ('<div class="wl wl-said" id="waitlist" tabindex="-1">'
           + f'<h2 class="wl-h">{_h(w.get(head_key, ""))}</h2>'
           + f'<p class="wl-sub">{_with_contact(w.get(text_key, ""))}</p>')
    if back:
        out += f'<p class="wl-back"><a class="btn ghost" href="/{app}/#waitlist">{_h(w.get("wl_back", ""))}</a></p>'
    return out + "</div>"


def leave_form(w: dict, lang: str, code: str, app: str = "apple") -> str:
    """Asked first: a link opened (or looked at by a mail scanner) removes
    nothing by itself."""
    return ('<div class="wl wl-said" id="waitlist" tabindex="-1">'
            + f'<h2 class="wl-h">{_h(w.get("wl_leave_h", ""))}</h2>'
            + f'<p class="wl-sub">{_h(w.get("wl_leave_p", ""))}</p>'
            + f'<form class="wl-leave" method="post" action="/{app}/leave#waitlist" accept-charset="utf-8">'
            + f'<input type="hidden" name="lang" value="{_h(lang)}">'
            + f'<input type="hidden" name="c" value="{_h(code)}">'
            + f'<button class="btn primary" type="submit">{_h(w.get("wl_leave_btn", ""))}</button>'
            + "</form></div>")


def leave_link(origin: str, code: str, lang: str, app: str = "apple") -> str:
    return f"{origin}/{app}/leave?c={code}" + ("" if lang == "en" else f"&lang={lang}")
