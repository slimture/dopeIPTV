"""The home server's Xtream-compatible output: a third-party
player (TiviMate, IPTV Smarters...) logs in to server mode as to an Xtream
provider (docs/design/server-api.md, section 12; step 7 of its section 17).
Off unless ``nerd_server_xtream`` is on (the server's page, or Nerd >
Remote and automation > Server mode in the window); on server mode's own
port, plain http, as the tuner (these players take no self-made
certificate).

**The login** is a device's of its own (core/server_devices ``add_login``:
kind and scope ``xtream``, the player's name as its user name and a
password of 8 from the pairing code's alphabet, about 40 bits - typed with
a TV's remote; one made before, 8 and 20, still taken), made and revoked
by the admin - the server's page, dopeiptvctl ``xtream``, an ``admin``
device - and kept as the hash of the two together: looked up as one, in
constant time (``DeviceStore.by_login``, core/home_gate.hashed_token), so
a wrong user name and a wrong password answer alike. A wrong one counts
towards the address's lock-out (server mode's, ``RateLimiter``) and waits
a quarter of a second; and since a user name is easy to guess, tries at
one are counted whatever address they come from - this computer's too -
and lock it for every address but the ones it opened before (``Guesses``); a login revoked opens nothing from the next request on, and
a stream it holds ends within ALIVE_S - as it does once the output is
turned off, or its channel left what the login may see (a kids login's
profile gone among the reasons: ``_live``'s *alive*).

**What it answers** (``serve``): ``player_api.php`` - the account and the
server, ``get_live_categories``, ``get_live_streams`` (``category_id``),
``get_short_epg`` and ``get_simple_data_table`` (``stream_id``,
``limit``: from the guide's texts on disk beside its copy, providers/
epg_texts.py - written once per copy on a thread of their own, nothing
answered until then, ``Programmes``), the films and series - their lists,
details, files and pictures - by services/server_xtream_vod.py (``/movie/``,
``/series/``, ``/images/``), and beside them the folders Your files shares
(services/server_xtream_lib.py); ``get.php`` the lineup as an M3U; ``xmltv.php`` the guide
under the lineup's numbers (``/xmltv.xml``'s); ``/live/<user>/<password>/
<stream id>.ts`` the stream, through the restream (core/restream.py: one
provider connection per channel, the app's own use first, never more than
the account allows - 503 when it would be). ``stream_id`` is a number of
the server's own per source and channel (``Numbers``: the same while the
lineup is), a category's likewise - each request reads the lineup once and
numbers that very list (``_seen``), so a lineup made again meanwhile never
leaves a channel without its number.

**What it never gives:** a provider's address or login (every stream is
the restream's; a channel's ``stream_icon`` is empty until the server
serves logos from its own cache - the guide names a channel's icon as
``/xmltv.xml`` does), a hidden, locked or adult category (server mode's
lineup, adult only as ``nerd_server_adult`` lets it), the server's
settings, other devices, anything that changes something. A kids login
gets the kids rules and its kids profile's "Only what a grown-up allows"
(services/server_api.device_lineup) - nothing once that profile is gone.

**The gate** (core/home_gate): server mode's own - home addresses only -,
then no web page (``Origin``, ``Sec-Fetch-Site``) and a Host of the home,
each before anything is counted; a shut-out address 429; a budget per
address and for every address together (XTREAM_RATE, XTREAM_TOTAL_RATE).
What a request may be is bounded and read as from outside (``read_query``,
``read_live``). Nothing of a request is logged but a stream's start, as the
tuner's, and refusals.
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from ..core import home_gate, num
from ..core import server_devices as sd
from ..core.log import log

PLAYER_API = "/player_api.php"
GET_M3U = "/get.php"
XMLTV = "/xmltv.php"
PATHS = (PLAYER_API, GET_M3U, XMLTV)
LIVE_PREFIX = "/live/"
#: ``/live/<user>/<password>/<stream id>.ts`` (or without ``.ts``).
#: A user name of small letters, digits and "-" (one made since 8 December
#: 2026: the player's name) and a password as typed - its "-" with it.
_LIVE = re.compile(r"/live/([A-Za-z0-9-]{1,64})/([A-Za-z0-9-]{1,64})/([0-9]{1,10})(?:\.ts)?")
#: What a query may be.
QUERY_MAX = 2048
QUERY_FIELDS = 16
VALUE_MAX = 128
#: Each address's requests (a second, and at once), and every address's.
XTREAM_RATE = 10.0
XTREAM_BURST = 60.0
XTREAM_TOTAL_RATE = 60.0
XTREAM_TOTAL_BURST = 360.0
#: A stream looks whether its login still opens it this often.
ALIVE_S = 5.0
#: Guesses at one user name, from every address together (``Guesses``):
#: GUESS_FAILS tries within GUESS_WINDOW_S lock it for GUESS_LOCK_S, for
#: every address but those it opened before. At most GUESS_NAMES user names
#: and GUESS_KNOWN (user name, address) pairs, a pair forgotten after
#: GUESS_KNOWN_S unused.
GUESS_FAILS = 10
#: How long a try waits for those before it to be looked at, at most.
GUESS_WAIT_S = 5.0
GUESS_WINDOW_S = 600.0
GUESS_LOCK_S = 3600.0
GUESS_NAMES = 1024
GUESS_KNOWN = 512
GUESS_KNOWN_S = 30 * 86400.0
#: A number of the server's own: 1 to 2**31 - 1 (players read it as a 32-bit int).
NUMBER_MAX = 2 ** 31 - 1
#: The short guide: programmes at most, from now on.
SHORT_DEFAULT = 4
SHORT_MAX = 50
#: The guide's texts kept for players and the API's devices
#: (``texts_window``): from the half day (UTC) before the one now to
#: TEXTS_AHEAD after now - written again half a day later (at most once a
#: half day per copy), and never less than TEXTS_AHEAD_MIN answered from.
HALF_DAY = 43_200
TEXTS_AHEAD = 84 * 3600
#: What a device asks at most: the half day that holds now and 48 h on
#: ends 60 h after now (the Apple apps' half days, 00:00 and 12:00 UTC).
TEXTS_AHEAD_MIN = 60 * 3600
TEXTS_LISTINGS = 60
TEXT_MAX = 2000
#: Sources whose texts are kept in memory (their tables).
TEXTS_HELD = 2
#: The pictures' budget, of their own: a grid of posters comes at once.
PICTURE_RATE = 40.0
PICTURE_BURST = 400.0
PICTURE_TOTAL_RATE = 120.0
PICTURE_TOTAL_BURST = 1200.0
#: Where a film, an episode and a picture are (services/server_xtream_vod.py).
MOVIE_PREFIX, SERIES_PREFIX, IMAGES_PREFIX = "/movie/", "/series/", "/images/"


class Refused(Exception):
    """A request not taken: its status and words."""

    def __init__(self, status: int, words: str, extra: dict[str, str] | None = None) -> None:
        super().__init__(words)
        self.status, self.words, self.extra = status, words, extra or {}


def is_xtream(path: str) -> bool:
    """Whether *path* is one of the Xtream output's."""
    return path in PATHS or path.startswith((LIVE_PREFIX, MOVIE_PREFIX, SERIES_PREFIX,
                                             IMAGES_PREFIX))


def read_query(text: str) -> dict[str, str]:
    """A query as the output reads it: at most QUERY_FIELDS fields, each name
    once (the first), each value at most VALUE_MAX characters. Refused 400
    for one that does not read."""
    if len(text) > QUERY_MAX:
        raise Refused(414, "the address is too long")
    try:
        parsed = parse_qs(text, keep_blank_values=True, max_num_fields=QUERY_FIELDS,
                          errors="strict")
    except (ValueError, UnicodeDecodeError) as e:
        raise Refused(400, "the query does not read") from e
    out: dict[str, str] = {}
    for k, v in parsed.items():
        if v and k[:32] not in out:
            out[k[:32]] = v[0][:VALUE_MAX]
    return out


def read_live(path: str) -> tuple[str, str, int] | None:
    """(user name, password, stream id) of ``/live/<user>/<password>/<id>.ts``;
    None for anything else."""
    m = _LIVE.fullmatch(path) if len(path) <= 160 else None
    if m is None:
        return None
    n = num.digits(m.group(3), 10)
    if n is None or not 1 <= n <= NUMBER_MAX:
        return None
    return m.group(1), m.group(2), n


def number_of(key: str) -> int:
    """A number of the server's own for *key*: 1 to NUMBER_MAX, the same
    every time."""
    n = int.from_bytes(hashlib.sha256(key.encode("utf-8", "replace")).digest()[:4], "big")
    return (n & NUMBER_MAX) or 1


def numbered(keys: list[str]) -> dict[str, int]:
    """Each of *keys* its number (``number_of``), one taken going to the next
    free one, the keys in order - the same while the keys are."""
    out: dict[str, int] = {}
    taken: set[int] = set()
    for key in sorted(set(keys)):
        n = number_of(key)
        while n in taken:
            n = n % NUMBER_MAX + 1
        taken.add(n)
        out[key] = n
    return out


class Numbers:
    """The lineup's channels and categories by the numbers the output gives
    them, made once per lineup (the server's own, kept for its LINEUP_TTL)."""

    def __init__(self, lineup: list[Any]) -> None:
        self.lineup = lineup
        self.streams = numbered([f"{c.source}\x1f{c.stream}" for c in lineup])
        self.categories = numbered([f"{c.source}\x1f{c.category}" for c in lineup])
        self.by_number = {self.streams[f"{c.source}\x1f{c.stream}"]: c for c in lineup}

    def stream_id(self, ch: Any) -> int | None:
        """*ch*'s number - None for a channel not of this lineup."""
        return self.streams.get(f"{ch.source}\x1f{ch.stream}")

    def category_id(self, ch: Any) -> int | None:
        return self.categories.get(f"{ch.source}\x1f{ch.category}")


# -- a channel's programmes, from the guide's texts on disk ----------------------------------

#: What a channel's guide is (Programmes.read).
NONE, PENDING, READY = "none", "pending", "ready"


def texts_window(real: float) -> tuple[int, int]:
    """The moments the guide's texts written at *real* hold: from the start
    of the half day (UTC) before the one *real* is in, to TEXTS_AHEAD on."""
    r = int(real)
    return r - r % HALF_DAY - HALF_DAY, r + TEXTS_AHEAD


class Programmes:
    """A channel's programmes for players (``get_short_epg``) and the API's
    devices (``/guide``, a session's now and next): from a source's guide
    texts beside its copy on disk (providers/epg_texts.py: a seek and a few
    KB for one channel), written on a thread of their own - one at a time,
    the guide read from disk alone, never downloaded - for ``texts_window``
    of the real time, whatever moment is asked; written again as that runs
    short (at most once a half day per copy). Nothing is answered for a
    moment the texts should hold until they do. One per server
    (``shared``): two writing one file at once would spoil it. *guide_path*
    names a source's copy."""

    def __init__(self, guide_path: Any, clock: Any = time.time) -> None:
        self._guide_path = guide_path
        self._clock = clock
        self._lock = threading.Lock()
        self._held: OrderedDict[str, Any] = OrderedDict()
        self._writing: tuple[str, int, int, int] | None = None
        self._tried: set[tuple[str, int, int, int]] = set()

    @classmethod
    def shared(cls, holder: Any, guide_path: Any) -> Programmes:
        """*holder*'s one Programmes (the API, or its home server), made on
        first use."""
        have = getattr(holder, "_programmes", None)
        if isinstance(have, cls):
            return have
        with _SHARED_LOCK:
            have = getattr(holder, "_programmes", None)
            if not isinstance(have, cls):
                have = cls(guide_path)
                holder._programmes = have
            return have

    def _path(self, pid: str) -> str:
        if self._guide_path is None:
            from ..providers.epg import epg_cache_path
            self._guide_path = epg_cache_path
        return str(self._guide_path(pid))

    def listings(self, pid: str, ch: Any, now: float, limit: int,
                 until: float | None = None) -> list[tuple[int, int, str, str]]:
        """(start, stop, title, description) of channel *ch*'s programmes
        from *now* on (beginning before *until*, when given), at most
        *limit*; [] while its guide's texts are not on disk yet (a writer
        started)."""
        return self.read(pid, ch, now, limit, until)[1]

    def held(self, pid: str) -> Any:
        """The texts read for *pid* and kept, None for none - the very object
        until they are written again."""
        with self._lock:
            got = self._held.get(pid)
        return got[1] if got is not None else None

    def stamp(self, pid: str) -> tuple[int, int] | None:
        """The guide's copy on disk as its size and modification time (ns),
        None for none - what its texts, and so a ``/guide`` answer, are of."""
        try:
            st = os.stat(self._path(pid))
        except OSError:
            return None
        return st.st_size, st.st_mtime_ns

    def read(self, pid: str, ch: Any, now: float, limit: int,
             until: float | None = None) -> tuple[str, list[tuple[int, int, str, str]]]:
        """``listings`` with what they are: NONE (no copy of the guide on
        disk, or texts that could not be written from it), PENDING (the
        moments asked, as far as the texts should hold them, are being
        written down - nothing yet) or READY (what there is; a moment the
        texts do not reach answers nothing, never PENDING for ever)."""
        from ..providers import epg_texts
        path = self._path(pid)
        try:
            st = os.stat(path)
        except OSError:
            return NONE, []
        stamp = (st.st_size, st.st_mtime_ns)
        real = float(self._clock())
        since, ahead = texts_window(real)
        key = (pid, stamp[0], stamp[1], int(real) // HALF_DAY)
        with self._lock:
            got = self._held.get(pid)
        if got is None or got[0] != stamp:
            texts = epg_texts.read(epg_texts.path_for(path), stamp)
            got = (stamp, texts)
            if texts is not None:
                with self._lock:
                    self._held[pid] = got
                    self._held.move_to_end(pid)
                    while len(self._held) > TEXTS_HELD:
                        self._held.popitem(last=False)
        texts = got[1]
        # Written again half a day into its window: what is promised
        # (TEXTS_AHEAD_MIN on) is still there while it is.
        started = False
        if texts is None or texts.since > since or texts.until < real + TEXTS_AHEAD - HALF_DAY:
            started = self._write_soon(pid, path, stamp, key)
        # What the texts should hold of the moments asked: they must, before
        # anything is answered for them.
        lo = max(float(now), since)
        hi = min(float("inf") if until is None else float(until), real + TEXTS_AHEAD_MIN)
        holds = texts is not None and texts.since <= lo and (hi <= lo or texts.until >= hi)
        if not holds:
            with self._lock:
                waiting = started or key not in self._tried or self._writing == key
            if lo < hi and waiting:
                return PENDING, []
            if texts is None:
                return (PENDING if waiting else NONE), []
        if texts is None:
            return NONE, []
        try:
            sched = texts.schedule({"epg_channel_id": ch.epg_id, "name": ch.name})
        except (ValueError, OSError):
            with self._lock:
                self._held.pop(pid, None)
            return PENDING, []
        if not sched:
            return READY, []
        starts, stops, titles, descs = sched
        out = []
        for i in range(len(starts)):
            if stops[i] > now and (until is None or starts[i] < until):
                out.append((int(starts[i]), int(stops[i]), str(titles[i]),
                            str(descs[i]) if i < len(descs) else ""))
                if len(out) >= limit:
                    break
        return READY, out

    def _write_soon(self, pid: str, path: str, stamp: tuple[int, int],
                    key: tuple[str, int, int, int]) -> bool:
        """A writer started for *key* (True), or none: one runs, or this
        copy's texts were tried this half day already."""
        with self._lock:
            if self._writing is not None or key in self._tried:
                return False
            self._writing = key
            self._tried.add(key)
            if len(self._tried) > 256:
                self._tried = {key}
        threading.Thread(target=self._write, args=(pid, path, stamp, float(self._clock())),
                         name="server-xtream-guide", daemon=True).start()
        return True

    def _write(self, pid: str, path: str, stamp: tuple[int, int], real: float) -> None:
        from ..providers import epg_texts
        from ..providers.epg import XmltvGuide
        try:
            no_client: Any = None       # read from disk only: no client asked
            guide = XmltvGuide(no_client, None, cache_path=path)
            if guide.load_cached():
                since, ahead = texts_window(real)
                texts = epg_texts.write(guide, epg_texts.path_for(path), stamp, since, ahead,
                                        TEXTS_LISTINGS, TEXT_MAX)
                if texts is not None:
                    with self._lock:
                        self._held.pop(pid, None)   # read again: the new one
            del guide
        except Exception as e:  # noqa: BLE001 - its programmes are left out, nothing else
            log.info("server: a guide's programmes not written down for players and devices "
                     "(%s)", type(e).__name__)
        finally:
            with self._lock:
                self._writing = None


_SHARED_LOCK = threading.Lock()


# -- the output -------------------------------------------------------------------------------

#: ``Guesses.begin``'s answer for a pair that opened its login before.
KNOWN = -1.0


class Guesses:
    """Tries at a login counted by its user name, whatever address they
    come from - this computer's too. A user name is a player's own and
    easy to guess, its password short (core/server_devices), so the
    address's lock-out alone would not do: one device on the network can
    ask from address after address, another account on this computer by
    loopback, which the server never shuts out. GUESS_FAILS tries at a user
    name within GUESS_WINDOW_S lock it for GUESS_LOCK_S: a try at it is
    then not looked at, answered as a wrong one - unless it comes from an
    address that name opened before (``_known``), so a player in use goes
    on while someone guesses at its name; a wrong try from such an address
    makes it a stranger again. A try that opens the login is no guess and
    is taken back: a player that asks for many things at once, before its
    address is known, waits (GUESS_WAIT_S at most) for the tries under way
    to be looked at, and is neither locked out nor counted as guessing. At
    most GUESS_NAMES user names: past that a new one is
    not looked at until one is forgotten, so names never push a count
    out. *clock* is time.monotonic, or a test's."""

    def __init__(self, clock: Any = time.monotonic) -> None:
        self.clock = clock
        self._lock = threading.Condition()
        self._tries: dict[str, list[float]] = {}
        #: Those of ``_tries`` still being looked at.
        self._asked: dict[str, list[float]] = {}
        self._locked: dict[str, float] = {}
        self._known: OrderedDict[tuple[str, str], float] = OrderedDict()
        self._said: set[str] = set()

    def _forget(self, now: float) -> None:
        for name in [n for n, until in self._locked.items() if until <= now]:
            del self._locked[name]
            self._said.discard(name)
        for name in [n for n, ts in self._tries.items()
                     if not ts or now - ts[-1] >= GUESS_WINDOW_S]:
            if name not in self._locked:
                del self._tries[name]
                self._asked.pop(name, None)
        while self._known:
            pair, seen = next(iter(self._known.items()))
            if now - seen < GUESS_KNOWN_S and len(self._known) <= GUESS_KNOWN:
                break
            del self._known[pair]

    def begin(self, user: str, who: str) -> float | None:
        """A try at *user* from *who*: KNOWN for an address that opened it
        before, a ticket for one counted, None when it is not to be looked
        at."""
        until = time.monotonic() + GUESS_WAIT_S
        with self._lock:
            while True:
                now = self.clock()
                self._forget(now)
                if (user, who) in self._known:
                    return KNOWN
                if user in self._locked:
                    return None
                tries = self._tries.get(user)
                if tries is None:
                    if len(self._tries) >= GUESS_NAMES:
                        return None
                    tries = self._tries[user] = []
                for kept in (tries, self._asked.setdefault(user, [])):
                    kept[:] = [t for t in kept if now - t < GUESS_WINDOW_S]
                if len(tries) < GUESS_FAILS:
                    tries.append(now)
                    self._asked[user].append(now)
                    return now
                # As many as may be looked at are: what they were decides.
                left = until - time.monotonic()
                if left <= 0:
                    return None
                self._lock.wait(left)

    def _wrong(self, user: str, now: float) -> None:
        """The name locked once GUESS_FAILS tries at it proved wrong."""
        if len(self._tries.get(user, ())) - len(self._asked.get(user, ())) < GUESS_FAILS:
            return
        self._locked.setdefault(user, now + GUESS_LOCK_S)
        if user not in self._said:
            self._said.add(user)
            log.warning("server: an Xtream login's user name was guessed at too often; "
                        "it opens from its players' own addresses alone for %d minutes",
                        int(GUESS_LOCK_S // 60))

    def done(self, user: str, who: str, ticket: float, right: bool) -> None:
        """How the try *begin* let through went."""
        now = self.clock()
        with self._lock:
            pair = (user, who)
            asked = self._asked.get(user)
            if ticket != KNOWN and asked and ticket in asked:
                asked.remove(ticket)
            self._lock.notify_all()
            if right:
                tries = self._tries.get(user)
                if ticket != KNOWN and tries and ticket in tries:
                    tries.remove(ticket)
                self._known.pop(pair, None)
                self._known[pair] = now
                while len(self._known) > GUESS_KNOWN:
                    self._known.popitem(last=False)
                return
            if self._known.pop(pair, None) is not None:
                if ticket == KNOWN:
                    self._tries.setdefault(user, []).append(now)
            self._wrong(user, now)


class Output:
    """The Xtream output of one HomeServer: its budget and its numbers."""

    def __init__(self, server: Any) -> None:
        self.server = server
        self.rate = home_gate.RateLimiter(rate=XTREAM_RATE, burst=XTREAM_BURST,
                                          total_rate=XTREAM_TOTAL_RATE,
                                          total_burst=XTREAM_TOTAL_BURST,
                                          spare=home_gate.this_computer)
        self.guesses = Guesses()
        self.pictures = home_gate.RateLimiter(rate=PICTURE_RATE, burst=PICTURE_BURST,
                                              total_rate=PICTURE_TOTAL_RATE,
                                              total_burst=PICTURE_TOTAL_BURST,
                                              spare=home_gate.this_computer)
        self.programmes = Programmes.shared(server, getattr(server, "_guide_path", None))
        self._lock = threading.Lock()
        self._numbers: Numbers | None = None

    def numbers(self, lineup: list[Any] | None = None) -> Numbers:
        """The numbers of *lineup* - the server's as it is now when none is
        given -, made once per lineup."""
        lineup = self.server.lineup() if lineup is None else lineup
        with self._lock:
            got = self._numbers
            if got is None or got.lineup is not lineup:
                got = self._numbers = Numbers(lineup)
            return got


_OUTPUTS_LOCK = threading.Lock()


def output_of(server: Any) -> Output:
    """*server*'s Xtream output, made the first time it is asked."""
    with _OUTPUTS_LOCK:
        got = getattr(server, "_xtream", None)
        if not isinstance(got, Output):
            got = Output(server)
            server._xtream = got
        return got


def _when(t: int) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _attr(value: Any) -> str:
    return re.sub(r"[\s\"]+", " ", str(value or "")).strip()


def _num(ch: Any) -> int:
    n = num.digits(str(ch.number), 6)
    return n if n is not None else 0


def where(base: str) -> tuple[str, str]:
    """(host, port) of the server's address as a player reaches it."""
    try:
        parts = urlsplit(base)
        host = parts.hostname or ""
        port = parts.port or 80
    except ValueError:
        return "", "80"
    return (f"[{host}]" if ":" in host else host), str(port)


class _Login:
    """The device a request logs in as, and the login as it sent it."""

    def __init__(self, dev: sd.Device, user: str, password: str) -> None:
        self.dev, self.user, self.password = dev, user, password


def _login(handler: Any, server: Any, user: Any, password: Any, who: str,
           player_api: bool) -> _Login | None:
    """The login of *user* and *password*, or None - a try at one counted
    towards the address's lock-out, and answered: for ``player_api.php``
    as an Xtream provider does (``auth`` 0), else 401."""
    api = server.api
    if api is None:
        raise Refused(503, "the server's API is off - its logins with it", {"Retry-After": "60"})
    form = sd.login_form(user, password)
    dev = None
    if form is not None:
        guesses = output_of(server).guesses
        name = form[0].lower()
        ticket = guesses.begin(name, who)
        if ticket is not None:
            try:
                dev = api.store.by_login(user, password)
            finally:
                guesses.done(name, who, ticket, dev is not None)
    if dev is not None and form is not None:
        api.store.saw(dev.id)
        return _Login(dev, form[0], form[1])
    if user or password:
        home_gate.wrong_token(server.limiter, who, handler.headers,
                              here=home_gate.this_computer(who),
                              said="server: an address on the network kept guessing an Xtream "
                                   "login")
        time.sleep(0.25)
    if player_api:
        handler._json(200, {"user_info": {"auth": 0}})
    else:
        handler._text(401, "a login of this server's is needed (its page, or dopeiptvctl xtream)")
    return None


def serve(handler: Any, server: Any, path: str, method: str, raw_query: str, who: str) -> None:
    """One request of the Xtream output, from services/home_server.py's
    handler (home addresses only, a shut-out address refused, before)."""
    try:
        _serve(handler, server, path, method, raw_query, who)
    except Refused as r:
        handler._text(r.status, r.words, r.extra)


def _serve(handler: Any, server: Any, path: str, method: str, raw_query: str, who: str) -> None:
    if not getattr(server.config, "xtream", False):
        raise Refused(404, "not found")
    if method not in ("GET", "HEAD"):
        raise Refused(405, "use GET", {"Allow": "GET, HEAD"})
    if home_gate.cross_site(handler.headers):
        raise Refused(403, "not for a web page")
    if not home_gate.host_ok(handler.headers.get("Host")):
        server.refused_name(handler.headers.get("Host"))
        raise Refused(403, "ask the server by this computer's address")
    out = output_of(server)
    budget = out.pictures if path.startswith(IMAGES_PREFIX) else out.rate
    if not budget.allow(who):
        raise Refused(429, "asked too often - try again in a moment", {"Retry-After": "5"})
    if path.startswith((MOVIE_PREFIX, SERIES_PREFIX, IMAGES_PREFIX)):
        from . import server_xtream_vod as xv
        if path.startswith(IMAGES_PREFIX):
            image = xv.read_image(path)
            if image is None:
                raise Refused(404, "no such picture")
            login = _login(handler, server, image[0], image[1], who, player_api=False)
            if login is not None:
                xv.picture(handler, server, out, login, image[2], image[3], method)
            return
        title = xv.read_play(path)
        if title is None:
            raise Refused(404, "no such title")
        login = _login(handler, server, title[1], title[2], who, player_api=False)
        if login is not None:
            xv.play(handler, server, out, login, title[0], title[3], method, who)
        return
    if path.startswith(LIVE_PREFIX):
        live = read_live(path)
        if live is None:
            raise Refused(404, "no such channel")
        login = _login(handler, server, live[0], live[1], who, player_api=False)
        if login is None:
            return
        _live(handler, server, out, login, live[2], method)
        return
    q = read_query(raw_query)
    login = _login(handler, server, q.get("username"), q.get("password"), who,
                   player_api=path == PLAYER_API)
    if login is None:
        return
    if path == PLAYER_API:
        _player_api(handler, server, out, login, q)
    elif path == GET_M3U:
        kind = q.get("type", "m3u_plus")
        if kind not in ("m3u", "m3u_plus"):
            raise Refused(400, "type is m3u or m3u_plus")
        handler._send(200, _m3u(handler, out, login).encode("utf-8"),
                      "audio/x-mpegurl; charset=utf-8")
    elif method == "HEAD":
        # What it would answer, without the guide read for it.
        handler._chunks("application/xml; charset=utf-8", iter(()))
    else:
        _guide(handler, server, out, login)


def _seen(server: Any, out: Output, login: _Login) -> tuple[Numbers, list[Any]]:
    """The lineup read once for this request: its numbers, and what *login*
    may see of that very list (services/server_api.device_lineup)."""
    from .server_api import device_lineup
    full = server.lineup()
    return out.numbers(full), device_lineup(server, server.api.store, login.dev, full)


def _player_api(handler: Any, server: Any, out: Output, login: _Login,
                q: dict[str, str]) -> None:
    action = q.get("action", "")
    if not action:
        handler._json(200, _account(handler, server, login))
        return
    if action == "get_live_categories":
        nums, mine = _seen(server, out, login)
        seen: dict[int, dict[str, Any]] = {}
        for ch in mine:
            cid = nums.category_id(ch)
            if cid is not None and cid not in seen:
                seen[cid] = {"category_id": str(cid), "category_name": ch.group or "-",
                             "parent_id": 0}
        handler._json(200, list(seen.values()))
    elif action == "get_live_streams":
        nums, mine = _seen(server, out, login)
        want = q.get("category_id")
        rows = []
        for ch in mine:
            cid, sid = nums.category_id(ch), nums.stream_id(ch)
            if cid is None or sid is None or (want and want != str(cid)):
                continue
            rows.append(_stream_row(ch, sid, cid))
        handler._json(200, rows)
    elif action in ("get_short_epg", "get_simple_data_table"):
        handler._json(200, _short_epg(server, out, login, q, action))
    elif action in _VOD_ACTIONS:
        from . import server_xtream_vod as xv
        handler._json(200, xv.answer(server, out, login, handler._base(), action, q))
    else:
        handler._json(200, [])


_VOD_ACTIONS = ("get_vod_categories", "get_vod_streams", "get_vod_info",
                "get_series_categories", "get_series", "get_series_info")


def _account(handler: Any, server: Any, login: _Login) -> dict[str, Any]:
    host, port = where(handler._base())
    return {"user_info": {"username": login.user, "password": login.password, "auth": 1,
                          "status": "Active", "exp_date": None, "is_trial": "0",
                          "active_cons": str(server.restream.in_use()),
                          "max_connections": str(server.total()),
                          "allowed_output_formats": ["ts"], "message": ""},
            "server_info": {"url": host, "port": port, "server_protocol": "http",
                            "timezone": "UTC", "timestamp_now": int(time.time()),
                            "time_now": _when(int(time.time()))}}


def _stream_row(ch: Any, sid: int, cid: int) -> dict[str, Any]:
    return {"num": _num(ch), "name": ch.name, "stream_type": "live", "stream_id": sid,
            "stream_icon": "", "epg_channel_id": ch.number, "added": "0",
            "category_id": str(cid), "category_ids": [cid], "custom_sid": "",
            "tv_archive": 0, "direct_source": "", "tv_archive_duration": 0}


def _short_epg(server: Any, out: Output, login: _Login, q: dict[str, str],
               action: str) -> dict[str, Any]:
    sid = num.digits(q.get("stream_id", ""), 10)
    nums, mine = _seen(server, out, login)
    ch = nums.by_number.get(sid) if sid is not None else None
    allowed = {(c.source, c.stream) for c in mine}
    if ch is None or (ch.source, ch.stream) not in allowed:
        return {"epg_listings": []}
    most = SHORT_MAX if action == "get_simple_data_table" else SHORT_DEFAULT
    limit = num.whole(q.get("limit"), most, lo=1, hi=SHORT_MAX) if q.get("limit") else most
    now = time.time()
    rows = []
    for i, (start, stop, title, desc) in enumerate(out.programmes.listings(ch.source, ch, now,
                                                                           limit)):
        rows.append({"id": str(i + 1), "epg_id": ch.number, "title": _b64(title), "lang": "",
                     "start": _when(start), "end": _when(stop), "description": _b64(desc),
                     "channel_id": ch.number, "start_timestamp": str(start),
                     "stop_timestamp": str(stop), "now_playing": int(start <= now < stop),
                     "has_archive": 0})
    return {"epg_listings": rows}


def _m3u(handler: Any, out: Output, login: _Login) -> str:
    base = handler._base()
    creds = f"username={quote(login.user)}&password={quote(login.password)}"
    lines = [f'#EXTM3U url-tvg="{base}{XMLTV}?{creds}" x-tvg-url="{base}{XMLTV}?{creds}"']
    nums, mine = _seen(out.server, out, login)
    for ch in mine:
        sid = nums.stream_id(ch)
        if sid is None:
            continue
        name = _attr(ch.name)
        attrs = [f'tvg-id="{_attr(ch.number)}"', f'tvg-name="{name}"',
                 f'tvg-chno="{_attr(ch.number)}"']
        if ch.group:
            attrs.append(f'group-title="{_attr(ch.group)}"')
        lines.append(f"#EXTINF:-1 {' '.join(attrs)},{name}")
        lines.append(f"{base}{LIVE_PREFIX}{login.user}/{login.password}/{sid}.ts")
    return "\n".join(lines) + "\n"


def _guide(handler: Any, server: Any, out: Output, login: _Login) -> None:
    from .share import lineup_guide
    chans = [{"number": c.number, "name": c.name, "source": c.source, "epg_id": c.epg_id,
              "logo": c.logo} for c in _seen(server, out, login)[1]]
    path = server._guide_path
    if path is None:
        from ..providers.epg import epg_cache_path
        path = epg_cache_path
    sources = {c["source"] for c in chans}
    guides = [(str(p["id"]), path(str(p["id"]))) for p in server.served()
              if str(p["id"]) in sources]
    handler._chunks("application/xml; charset=utf-8", lineup_guide(guides, chans))


def _live(handler: Any, server: Any, out: Output, login: _Login, sid: int,
          method: str) -> None:
    from .server_api import device_lineup
    nums, mine = _seen(server, out, login)
    ch = nums.by_number.get(sid)
    if ch is None or (ch.source, ch.stream) not in {(c.source, c.stream) for c in mine}:
        raise Refused(404, "no such channel")
    api, dev = server.api, login.dev

    def alive() -> bool:
        """Whether the stream goes on: the output still on, its API the
        same, the login not revoked nor replaced, and the channel still
        among what the login may see - a kids login's profile gone, a
        category hidden or locked, its own allowed list changed. A lineup
        that cannot be read now ends a kids login's stream, never another's."""
        if server.api is not api or not getattr(server.config, "xtream", False):
            return False
        now = api.store.get(dev.id)
        if now is None or now.token_sha256 != dev.token_sha256:
            return False
        try:
            seen = device_lineup(server, api.store, now)
        except Exception as e:  # noqa: BLE001 - a lineup not read now
            log.debug("server: an Xtream stream's lineup not read (%s)", type(e).__name__)
            return not now.kids
        return any(c.source == ch.source and c.stream == ch.stream for c in seen)

    handler._stream(ch, method, hdhomerun=False, alive=alive)
