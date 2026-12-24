"""Podcasts: Apple's podcast search and a podcast's own RSS feed, read as
from outside. No Qt: every call is made on a worker thread.

What leaves, and when (AGENTS.md rule 1):
- the search asks ``itunes.apple.com`` (``SEARCH_URL``, keyless) only when
  the person searches, with the words typed and the country of the store
  to search alone - the one picked beside the search, else the system's
  (core/podcasts.country_for; none at all where neither is a store of
  Apple's, and Apple answers from its default) -, no id, no language;
- a feed is read from the podcast's own address, over https - http only
  where the feed's address itself says http, and a redirect never from
  https down to http (``fetch_feed``, each hop by hand);
- an episode plays from the address its feed names, in the app's player.

Where an address may lead (rule 5): Apple's answer and a feed on the
internet are outsiders - an address they name (a feed, an episode, a
picture) never names this computer, a link-local host or the home network
(``core/stream_address.host_refusal``), and its name may never resolve
there (``core/dest_guard.note_outside``). A feed the person typed is their
own and may be at home (``note_own``); the episodes and pictures it names
follow it: at home only when it is.

Everything read is bounded: Apple's answer within the app's ceiling (core/
_lazy_requests), a feed within ``FEED_MAX``, parsed only after core/
safe_xml's check (no DTD of its own), ``EPISODES_MAX`` episodes, text one
line or made plain (core/tagless) and cut, numbers through core/num, dates
by the standard library's RFC 2822 reader, addresses http(s) alone.
"""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urljoin, urlsplit

from .. import VERSION
from ..core import num, safe_xml, tagless
from ..core.podcasts import store_code
from ..core._lazy_requests import requests
from ..core.log import log

SEARCH_HOST = "itunes.apple.com"
SEARCH_URL = f"https://{SEARCH_HOST}/search"
#: The most typed words sent, the results asked for.
QUERY_MAX = 100
RESULTS = 50
#: A feed read no larger than this; the episodes kept of it.
FEED_MAX = 16 * 1024 * 1024
EPISODES_MAX = 500
REDIRECTS_MAX = 5
TITLE_MAX = 200
TEXT_MAX = 2000
URL_MAX = 2048
TIMEOUT = (10, 60)
#: An episode's date is read up to here (the year 2900): past the year 3000
#: Windows' clock cannot say a date, and the list that shows it could not.
DATE_MAX = 2.9e10

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"


class PodcastError(Exception):
    """The search or a feed did not answer, or answered with no podcast."""


def text(v: Any, most: int = TITLE_MAX) -> str:
    """One line of plain words, cut to *most*."""
    if not isinstance(v, str):
        return ""
    return " ".join(_CONTROL.sub(" ", v[:most * 4]).split())[:most]


def plain(v: Any, most: int = TEXT_MAX) -> str:
    """A description - often HTML - as plain words, cut to *most*."""
    if not isinstance(v, str):
        return ""
    return " ".join(tagless.plain(v[:most * 4]).split())[:most]


def address(v: Any, base: str = "") -> str:
    """An http(s) address, or "" - never another scheme, nor one too long."""
    if not isinstance(v, str):
        return ""
    s = v.strip()
    if base and s and "://" not in s[:12]:
        s = urljoin(base, s)
    if len(s) > URL_MAX or _CONTROL.search(s):
        return ""
    try:
        u = urlsplit(s)
    except ValueError:
        return ""
    if u.scheme.lower() not in ("http", "https") or not u.hostname or " " in u.netloc:
        return ""
    # A file named with spaces, written as it is: many feeds do.
    return s.replace(" ", "%20")


def refusal(url: str, home_ok: bool = False, note: bool = True) -> str:
    """Why an address from outside may not be fetched or played: this
    computer, a link-local host, or (unless *home_ok*) the home network;
    "" when it may. Read as written; with *note* (it is about to be fetched
    or played, or is a picture the lists fetch) its name is noted so it
    never resolves home either - a list's addresses not fetched are not, so
    a search never fills the guard's names (dest_guard.OUTSIDE_MAX)."""
    from ..core import dest_guard, stream_address
    why = stream_address.host_refusal(url, home=not home_ok)
    if not why and not home_ok and note:
        dest_guard.note_outside(url)
    return why


def picture(url: Any, home_ok: bool = False) -> str:
    """A picture's address kept from before - a subscription's, read back
    from the settings (another run, a backup put back) - as it may be
    fetched now: http(s), never this computer, a link-local host or (unless
    *home_ok*) the home network, its name noted again as an outsider's for
    this run; "" when it may not."""
    a = address(url)
    return a if a and not refusal(a, home_ok) else ""


def home_feed(url: str) -> bool:
    """Whether a feed's address, as the person typed it, is at home (a
    device of the home network): then what it names may be at home too."""
    from ..core import stream_address
    return stream_address.host_refusal(url, home=True) == stream_address.HOME


def feed_id(url: str) -> str:
    """A feed's key - a hash of its address, never the address itself."""
    return hashlib.sha256(str(url).strip().encode("utf-8", "replace")).hexdigest()[:24]


def episode_key(feed_url: str, guid: str) -> str:
    """An episode's key: its feed and its own id (else its address), hashed."""
    raw = f"{str(feed_url).strip()}\0{guid}".encode("utf-8", "replace")
    return "podcast:" + hashlib.sha256(raw).hexdigest()[:24]


# -- Apple's search -------------------------------------------------------------------------

@dataclass(frozen=True)
class Podcast:
    feed: str
    title: str
    author: str = ""
    image: str = ""
    genre: str = ""
    count: int = 0
    own: bool = False               # the person typed its address

    def row(self) -> dict:
        """The podcast as the lists keep it."""
        return {"_kind": "podcast", "_key": "podcast:feed:" + feed_id(self.feed),
                "name": self.title, "feed": self.feed, "author": self.author,
                "stream_icon": self.image, "genre": self.genre, "count": self.count,
                "own": self.own}


def read_search(obj: Any) -> list[Podcast]:
    """Apple's answer: the podcasts with a feed to read, each once."""
    out: list[Podcast] = []
    seen: set[str] = set()
    rows = obj.get("results") if isinstance(obj, dict) else None
    for r in rows[:RESULTS * 2] if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        feed = address(r.get("feedUrl"))
        title = text(r.get("collectionName") or r.get("trackName"))
        if not feed or not title or feed in seen or refusal(feed, note=False):
            continue
        seen.add(feed)
        image = address(r.get("artworkUrl600") or r.get("artworkUrl100"))
        if image and refusal(image):
            image = ""
        out.append(Podcast(feed, title, text(r.get("artistName")), image,
                           text(r.get("primaryGenreName"), 60),
                           num.whole(r.get("trackCount"), 0, lo=0, hi=100000)))
    return out[:RESULTS]


def search(words: str, country: str = "") -> list[Podcast]:
    """Podcasts for the words typed in the store of *country* - only those
    words and that country's code go to Apple (a code Apple has no store
    for, none)."""
    term = " ".join(str(words or "").split())[:QUERY_MAX]
    if len(term) < 2:
        return []
    params = {"media": "podcast", "entity": "podcast", "term": term, "limit": str(RESULTS)}
    code = store_code(country)
    if code:
        params["country"] = code
    try:
        r = requests.get(SEARCH_URL, params=params,
                         headers={"User-Agent": f"dopeIPTV/{VERSION}",
                                  "Accept": "application/json"},
                         timeout=TIMEOUT, allow_redirects=False)
    except requests.RequestException as e:
        raise PodcastError(f"no answer ({type(e).__name__})") from None
    if r.status_code != 200:
        raise PodcastError(f"HTTP {r.status_code}")
    try:
        return read_search(r.json())
    except ValueError:
        raise PodcastError("not JSON") from None


# -- a feed ---------------------------------------------------------------------------------

@dataclass(frozen=True)
class Episode:
    key: str
    title: str
    url: str
    published: float = 0.0
    duration: int = 0
    desc: str = ""
    image: str = ""
    size: int = 0
    kind: str = ""                   # audio/mpeg, video/mp4...


@dataclass(frozen=True)
class Feed:
    url: str
    title: str
    author: str = ""
    desc: str = ""
    image: str = ""
    link: str = ""
    episodes: tuple[Episode, ...] = field(default_factory=tuple)


def duration_of(v: Any) -> int:
    """itunes:duration as seconds: "3600", "59:30", "1:02:03"; 0 for none."""
    s = text(v, 16)
    if not s:
        return 0
    parts = s.split(":")
    if len(parts) > 3:
        return 0
    total = 0.0
    for p in parts:
        f = num.number(p, None, lo=0, hi=1e6)
        if f is None:
            return 0
        total = total * 60 + f
    return int(min(total, 7 * 86400))


def _date(v: Any) -> float:
    s = text(v, 64)
    if not s:
        return 0.0
    try:
        dt = parsedate_to_datetime(s)
    except (TypeError, ValueError, IndexError, OverflowError):
        return 0.0
    try:
        ts = dt.timestamp()
    except (ValueError, OverflowError, OSError):
        return 0.0
    return ts if 0 < ts < DATE_MAX else 0.0


def _child_text(el: ET.Element, *tags: str) -> str:
    for t in tags:
        c = el.find(t)
        if c is not None and isinstance(c.text, str) and c.text.strip():
            return c.text
    return ""


def _image_of(el: ET.Element, base: str) -> str:
    img = el.find(_ITUNES + "image")
    if img is not None:
        got = address(img.get("href"), base)
        if got:
            return got
    img = el.find("image")
    if img is not None:
        return address(_child_text(img, "url"), base)
    return ""


def parse_feed(data: bytes, url: str, home_ok: bool = False) -> Feed:
    """A podcast's RSS feed: its title, author, description, picture and
    episodes - the newest first, at most EPISODES_MAX, each an enclosure an
    address may play. A feed with a DTD of its own, no XML or no channel
    raises ValueError."""
    if len(data) > FEED_MAX:
        raise ValueError("the feed is too large")
    root = safe_xml.fromstring(data, "A podcast feed")
    channel = root.find("channel") if root.tag == "rss" else None
    if channel is None:
        raise ValueError("no podcast in the feed")

    def allowed(a: str, note: bool = False) -> str:
        return a if a and not refusal(a, home_ok, note) else ""
    title = text(_child_text(channel, "title")) or text(urlsplit(url).hostname or "")
    image = allowed(_image_of(channel, url), True)
    episodes: list[Episode] = []
    seen: set[str] = set()
    # The newest first before the cut: some feeds are written oldest first.
    dated = sorted(((_date(_child_text(i, "pubDate")), i) for i in channel.iter("item")),
                   key=lambda d: -d[0])
    for published, item in dated:
        if len(episodes) >= EPISODES_MAX:
            break
        enc = item.find("enclosure")
        if enc is None:
            continue
        media = allowed(address(enc.get("url"), url))
        if not media:
            continue
        guid = text(_child_text(item, "guid"), 400) or media
        key = episode_key(url, guid)
        if key in seen:
            continue
        seen.add(key)
        episodes.append(Episode(
            key=key,
            title=text(_child_text(item, "title")) or text(media.rsplit("/", 1)[-1]),
            url=media,
            published=published,
            duration=duration_of(_child_text(item, _ITUNES + "duration")),
            desc=plain(_child_text(item, _ITUNES + "summary", "description")),
            image=allowed(_image_of(item, url), True),
            size=num.whole(enc.get("length"), 0, lo=0, hi=1 << 40),
            kind=text(enc.get("type"), 40)))
    return Feed(url, title, text(_child_text(channel, _ITUNES + "author")),
                plain(_child_text(channel, "description", _ITUNES + "summary")),
                image, address(_child_text(channel, "link"), url), tuple(episodes))


def fetch_feed(url: str, home_ok: bool = False) -> Feed:
    """A feed read from its own address: https, http only where its address
    says so, each redirect followed by hand - never down to http, never
    home unless *home_ok* (a feed the person typed at home) -, at most
    FEED_MAX."""
    current = address(url)
    if not current:
        raise PodcastError("not a feed address")
    secure = current.lower().startswith("https://")
    for _hop in range(REDIRECTS_MAX + 1):
        why = refusal(current, home_ok)
        if why:
            raise PodcastError(f"the feed's address is refused ({why})")
        try:
            r = requests.get(current, headers={"User-Agent": f"dopeIPTV/{VERSION}",
                                               "Accept": "application/rss+xml, application/xml, text/xml"},
                             timeout=TIMEOUT, allow_redirects=False, stream=True)
        except requests.RequestException as e:
            raise PodcastError(f"no answer ({type(e).__name__})") from None
        try:
            if r.status_code in (301, 302, 303, 307, 308):
                nxt = address(r.headers.get("Location") or "", current)
                if not nxt or (secure and not nxt.lower().startswith("https://")):
                    raise PodcastError("a redirect refused")
                current = nxt
                continue
            if r.status_code != 200:
                raise PodcastError(f"HTTP {r.status_code}")
            data = _read(r)
        finally:
            r.close()
        try:
            return parse_feed(data, url, home_ok)
        except (ValueError, ET.ParseError, SyntaxError) as e:
            log.info("podcast: a feed that is no podcast (%s)", type(e).__name__)
            raise PodcastError("no podcast in the feed") from None
    raise PodcastError("too many redirects")


def _read(r: Any) -> bytes:
    out = bytearray()
    try:
        for chunk in r.iter_content(1 << 16):
            out += chunk
            if len(out) > FEED_MAX:
                raise PodcastError("the feed is too large")
    except requests.RequestException as e:
        # Cut off on its way: said as every other miss, without its address.
        raise PodcastError(f"no answer ({type(e).__name__})") from None
    return bytes(out)
