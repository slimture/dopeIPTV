"""A review of dopeIPTV - one to five stars, words and a name if the person
gives them - sent to dopeiptv.org only when they press Send, no Qt.

What goes (``fields``): the stars, the words (at most ``TEXT_MAX``
characters) and the name to show (one line, at most ``NAME_MAX``), each
scrubbed as feedback is (core/report.scrub with the person's own values: a
login, an address, a source's name or server is hidden - never the
computer's account name, ``account=False``: the name is theirs to give),
optional topic IDs for the team only, the app's language, version and system,
that it came from the app and that the person agreed it may be shown.
Nothing else: no id, no account, no sync
code, no answer code - the site cannot tell two reviews from one computer
apart but by the address they came from. dopeiptv.org keeps it until the
people who make the app have read it, and shows only what they approve:
nothing appears on the site by itself.

Like every service of dopeiptv.org: https to dopeiptv.org alone, no
redirect followed (``build_check.secure``), the build's kind in its header
(``build_check.headers``), never from a modified build (``MODIFIED``,
nothing sent), every request asked core/site_out.check on its way (a login
of the person's refused there whatever the scrub left). The words and the
name are never logged; the log says only how it went.

A review carries a little work (``work``): a number that, with what the
review says, makes a SHA-256 begin with ``WORK_BITS`` zero bits - about a
quarter of a million tries, a moment on the worker that sends it, so a
robot pays for every review it would send. The site refuses one without it
(400) and one it has had before. The front page's form does the same
(public/nav.js ``reviewWork``); the rule is donate/reviews.py's
``work_digest`` on the website branch, and both sides change together.

The site's answers (``outcome``): 200 with ``{"ok": true}`` sent (``SENT``),
400 refused as malformed (``REFUSED``), 403 a modified build (``MODIFIED``),
429 enough for today from here (``TOMORROW``), anything else - another
answer, no answer, no network - ``LATER``.
"""

from __future__ import annotations

import hashlib
import json
import platform
import re
import secrets
from typing import Iterable

from . import build_check, report
from .log import log

ENDPOINT = "https://dopeiptv.org/reviews/send"
#: The stars a review gives.
STARS = (1, 2, 3, 4, 5)
TOPICS = ("picture", "stability", "design", "server", "features", "usability")
#: The most the words and the name to show may be, in characters.
TEXT_MAX = 1000
NAME_MAX = 40
#: How it went.
SENT, REFUSED, MODIFIED, TOMORROW, LATER = "sent", "refused", "modified", "tomorrow", "later"
OUTCOMES = (SENT, REFUSED, MODIFIED, TOMORROW, LATER)
#: Every review. Only a review with selected topics also carries "topics".
FIELDS = ("stars", "text", "name", "lang", "from", "version", "os", "consent", "work")
#: The work a review carries: its hash begins with this many zero bits
#: (donate/reviews.py WORK_BITS on the website branch says the same).
WORK_BITS = 18
#: The most numbers tried before giving up (never met: 2**26 tries miss
#: an 18-bit mark about once in e**256).
WORK_TRIES = 1 << 26

_LINES = re.compile(r"\r\n?")


def system() -> str:
    """The system as the site takes it: "Linux", "Windows" or "macOS" (the
    three the app is made for; another Unix said as Linux)."""
    name = platform.system()
    if name == "Darwin":
        return "macOS"
    if name == "Windows":
        return "Windows"
    return "Linux"


def _plain(text: str) -> str:
    """*text* as UTF-8 can carry it (a lone surrogate as "?") without
    control characters but the line break; a tab is a space."""
    text = str(text or "").encode("utf-8", "replace").decode("utf-8")
    text = _LINES.sub("\n", text).replace("\t", " ")
    return "".join(ch for ch in text if ch == "\n" or not (ord(ch) < 32 or 127 <= ord(ch) < 160))


def clean_text(text: str) -> str:
    """The words as they go: plain, trimmed, at most TEXT_MAX characters."""
    return _plain(text).strip()[:TEXT_MAX].strip()


def clean_name(name: str) -> str:
    """The name to show as it goes: one line, plain, at most NAME_MAX
    characters."""
    return " ".join(_plain(name).split())[:NAME_MAX].strip()


def work(stars: int, text: str, name: str, *, start: int | None = None) -> int:
    """The number that, with what the review says (its stars, words and
    name as they are sent), makes SHA-256("r1:" + the first 40 hex digits of
    SHA-256(stars "\\n" text "\\n" name) + ":" + the number) begin with
    WORK_BITS zero bits. From a random start, so a second try sends another;
    on a worker - a quarter of a million tries on average."""
    said = f"{stars}\n{text}\n{name}".encode("utf-8")
    prefix = b"r1:" + hashlib.sha256(said).hexdigest()[:40].encode("ascii") + b":"
    first = secrets.randbelow(1 << 31) if start is None else start
    shift = 32 - WORK_BITS
    for n in range(first, first + WORK_TRIES):
        if int.from_bytes(hashlib.sha256(prefix + str(n).encode("ascii")).digest()[:4], "big") >> shift == 0:
            return n
    raise RuntimeError("no work found")


def scrub(text: str, personal: Iterable[str]) -> str:
    """*text* as feedback is scrubbed (core/report.scrub), the computer's
    account name left alone - the window shows it before it is sent."""
    return report.scrub(text or "", personal, account=False)


def fields(stars: int, text: str, name: str, *, personal: Iterable[str],
           lang: str, topics: tuple[str, ...] = ()) -> dict:
    """The review as it is sent. *stars* one of STARS (anything else a
    ValueError); *personal*: the person's own values (report.personal_values)
    - required, so no way out sends without them."""
    if isinstance(stars, bool) or not isinstance(stars, int) or stars not in STARS:
        raise ValueError("a review gives one to five stars")
    if (not isinstance(topics, tuple) or len(topics) > len(TOPICS)
            or any(t not in TOPICS for t in topics) or len(set(topics)) != len(topics)):
        raise ValueError("invalid review topics")
    from .. import __version__
    personal = list(personal)
    return {"stars": stars,
            "text": clean_text(scrub(clean_text(text), personal)),
            "name": clean_name(scrub(clean_name(name), personal)),
            "lang": str(lang or "en"),
            "from": "app",
            "version": __version__,
            "os": system(),
            "consent": True,
            **({"topics": [t for t in TOPICS if t in topics]} if topics else {})}


def outcome(status: int, data: bytes = b"") -> str:
    """The site's answer as how it went."""
    if status == 200:
        try:
            got = json.loads(bytes(data or b"").decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return LATER
        return SENT if isinstance(got, dict) and got.get("ok") is True else LATER
    return {400: REFUSED, 403: MODIFIED, 429: TOMORROW}.get(status, LATER)


def _post(url: str, body: bytes, timeout: float) -> tuple[int, bytes]:
    """POST the review: https to dopeiptv.org alone (or this computer, the
    tests' own server), no redirect followed - report._post's way."""
    if not build_check.secure(url):
        raise ValueError("a review goes to dopeiptv.org over https only")
    from .. import __version__
    from ._lazy_requests import requests
    r = requests.post(url, data=body, timeout=timeout, allow_redirects=False, headers={
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": f"dopeIPTV/{__version__}", **build_check.headers()})
    return r.status_code, r.content[:4096]


def send(stars: int, text: str, name: str, *, personal: Iterable[str],
         lang: str | None = None, topics: tuple[str, ...] = (), timeout: float = 15.0,
         endpoint: str | None = None) -> str:
    """Send the review (on a worker: it waits for the network) and say how
    it went (OUTCOMES). Nothing is sent from a modified build."""
    if not build_check.allowed():
        log.info("review: not sent - not an official build")
        return MODIFIED
    if lang is None:
        from ..i18n import current_language
        lang = current_language()
    said = fields(stars, text, name, personal=personal, lang=lang, topics=topics)
    try:
        said["work"] = work(said["stars"], said["text"], said["name"])
        status, data = _post(endpoint or ENDPOINT, json.dumps(said, ensure_ascii=False).encode("utf-8"), timeout)
    except Exception as e:  # noqa: BLE001 - said in the window as "later"
        log.info("review: not sent (%s)", type(e).__name__)
        return LATER
    got = outcome(status, data)
    log.info("review: %s (HTTP %s)", got, status)
    return got
