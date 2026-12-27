"""Connections to the account: how many the app holds itself, and whether
one more would go over the account's limit.

An Xtream account allows so many streams at once (``max_connections``). The
app opens connections of its own - the player, the rewind buffer's
(core/dvr_*.py), a recording made over its own connection, each multiview
cell, a cast (the TV, Kodi or the converter here fetches the stream), a
download let run beside them (core/downloads.py) - and counts them as they
are now (``Use``), against that limit.

What a provider says is in use (``active_cons``) is not used: providers say
it wrong too often - 0 while another device plays, a stream closed long ago
still counted (#56). Where it matters, a channel that cannot start because
the account's connection is busy, the player says so from the provider's own
answer (providers/diagnostics.py).

It only counts and says: nothing here stops a stream. Unknown numbers
(no limit given, a source of another kind) say nothing at all.

The person may set a source's limit themselves (``own_limit``: a number,
or no limit at all), and their word wins over the provider's; left on
Automatic, the provider's is used as before. Where it is known and leaves
room, a scheduled recording takes a connection of its own beside the app's,
unless the source says its recordings may not (``rec_more``,
``rec_held_alone``).

Two sources of one provider account - the same server and user name, added
twice under other names or with other categories, or as Xtream and as its
M3U - share that account's connections: counted and checked as one
(``account_of``, ``accounts``, ``on_accounts``).
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping
from urllib.parse import parse_qs, urlsplit

from .num import digits, whole


class StreamReader(threading.Thread):
    """Mark a provider reader even if its owner has already gone away.

    A cancelled recorder, an evicted rewind buffer and a retired bridge
    can still be waiting for HTTP headers. The thread lives through the
    connection cleanup. No extra registry or changes to its lifecycle.
    """

    @classmethod
    def any_running(cls) -> bool:
        return any(isinstance(thread, cls) for thread in threading.enumerate())


#: The app's kinds of connection, in the order a sentence names them ("server":
#: one server mode holds for a device watching through it; "home": one the
#: paired home server holds - this computer's channels through it and its
#: other devices', as its counts say: core/server_watch.py).
KINDS = ("player", "buffer", "recording", "multiview", "cast", "download", "server", "home")

#: A source's own limit, in its options: left out for Automatic (what the
#: provider says), a whole number, or OWN_NONE for no limit. The person's
#: word wins over the provider's.
OWN_KEY = "conn_limit"
OWN_NONE = "none"
#: The most a source's own limit may say.
OWN_MOST = 50
#: The kinds of source that are a provider's account with a limit of its own
#: (a box's or a server's tuners are counted otherwise: core/tuners.py).
OWN_KINDS = ("xtream", "m3u", "stalker")
#: No limit, as a count: more than any account allows, so one more is never
#: over it. None stays "not known", which asks first.
NO_LIMIT = 1_000_000
#: A source's option: its scheduled recordings may not open a connection of
#: their own while the app already holds one to the account ("false"); left
#: out they may, where the limit is known and leaves room (the maintainer's
#: yes, 2026-12-27) - never where it is full or not known. Offered only
#: where the limit is above 1.
REC_MORE_KEY = "rec_more"


@dataclass(frozen=True)
class Use:
    """One connection the app holds: its kind and the source (id) it is
    to - "" when not known, which counts as the source asked about - and
    the address it plays (what a box's tuners are asked about,
    core/tuners.py)."""

    kind: str
    source: str = ""
    url: str = field(default="", compare=False, repr=False)


@dataclass(frozen=True)
class Verdict:
    """One more connection would go over the limit: *limit* allowed, *own*
    the app's now, and *after* with the new one; *kinds*, what the app's
    own are for."""

    limit: int
    own: int
    after: int
    kinds: tuple[str, ...] = ()


def _int(value: Any) -> int | None:
    n = whole(value)
    return n if n is not None and n >= 0 else None


def limit_of(user_info: dict | None) -> int | None:
    """The limit an Xtream user_info gives. A limit of 0 is none given
    (some panels write 0 for unlimited)."""
    return _int((user_info or {}).get("max_connections")) or None


def count_key(own: int, limit: int | None) -> tuple[str, dict[str, int]]:
    """The one sentence about an account's connections, said the same
    wherever it is shown (Settings > Sources, Nerd > Diagnostics, Test
    connection, the question before one more): its i18n key and values -
    the app's own (*own*) against *limit* (None: not given). "dopeIPTV uses
    1 of 1 connections"."""
    own = max(0, int(own))
    limit = shown_limit(limit)          # the person's No limit: none to say
    if limit:
        return "conn_count_own", {"own": own, "max": limit}
    return "conn_count_own_open", {"own": own}


def own_limit(options: Mapping[str, Any] | None) -> int | None:
    """A source's own limit from its *options*: a whole number from 1 to
    OWN_MOST, NO_LIMIT for OWN_NONE, None for Automatic - left out, or
    anything else (a value from an older or a newer app, a typo)."""
    raw = (options or {}).get(OWN_KEY) if isinstance(options, Mapping) else None
    text = str(raw if raw is not None else "").strip().lower()
    if text == OWN_NONE:
        return NO_LIMIT
    n = digits(text, 3)
    return n if n is not None and 1 <= n <= OWN_MOST else None


def own_option(limit: int | None) -> str | None:
    """What own_limit() reads back as *limit*: None to leave the key out."""
    if limit is None:
        return None
    if limit >= NO_LIMIT:
        return OWN_NONE
    return str(limit) if 1 <= limit <= OWN_MOST else None


def account_own_limit(playlists: Iterable[dict], account: Mapping[str, str],
                      key: str) -> int | None:
    """The own limit of the account *key* stands for (accounts()): the
    smallest number set on any of its sources; NO_LIMIT only when that is
    all any of them says; None when none sets one."""
    found = [own_limit((pl or {}).get("options")) for pl in playlists
             if account.get(str((pl or {}).get("id") or "")) == key]
    numbers = [n for n in found if n is not None]
    return min(numbers) if numbers else None


def shown_limit(limit: int | None) -> int | None:
    """*limit* as a sentence says it: None for no limit (or none known)."""
    return limit if limit and limit < NO_LIMIT else None


def rec_more(options: Mapping[str, Any] | None) -> bool:
    """Whether a source's scheduled recordings may open a connection of
    their own while the app already holds one to its account: unless the
    person turned it off (*options*' REC_MORE_KEY, "false")."""
    raw = (options or {}).get(REC_MORE_KEY) if isinstance(options, Mapping) else None
    return str(raw if raw is not None else "").strip().lower() != "false"


def rec_held_alone(more: bool, own: int, limit: int | None) -> bool:
    """A scheduled recording held for its source's word alone: the account
    allows more than one (*limit* above 1), the app holds *own* of them
    already, and its recordings may not take another (*more* off). With a
    limit of 1 or none known the count holds it, as before."""
    return not more and own > 0 and limit is not None and limit > 1


def counted(kinds: Iterable[str]) -> list[tuple[str, int]]:
    """(kind, how many) in the order of KINDS - what a sentence lists."""
    got = list(kinds)
    return [(k, got.count(k)) for k in KINDS if k in got]


def is_network(url: str | None) -> bool:
    """A stream from the network that a provider counts - not a file of
    this computer's, nor the rewind buffer's own server on the loopback. A
    DVB tuner's channel counts as one: the tuner plays one at a time."""
    u = (url or "").strip().lower()
    if not u or "://" not in u:
        return False
    scheme, rest = u.split("://", 1)
    if scheme == "file":
        return False
    if scheme == "dvbtuner":
        return True
    host = rest.split("/", 1)[0].rsplit("@", 1)[-1]
    host = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
    return host not in ("127.0.0.1", "localhost", "[::1]") and not host.startswith("127.")


_DEFAULT_PORTS = {"http": 80, "https": 443}


def account_of(playlist: dict | None) -> str:
    """The provider account a source is on, normalised: scheme, host, port
    and user name ("http://h.example.com:8080|u") - an M3U's from the
    ``username`` in its address, a portal's its MAC address. "" when it
    tells none (no server, or no user name: a box, a plain M3U)."""
    pl = playlist or {}
    server = str(pl.get("server") or "").strip()
    if not server:
        return ""
    if "://" not in server:
        server = "http://" + server
    try:
        parts = urlsplit(server)
        scheme = parts.scheme.lower()
        host = (parts.hostname or "").rstrip(".")
        port = parts.port or _DEFAULT_PORTS.get(scheme)
    except ValueError:
        return ""
    if not host:
        return ""
    user = str(pl.get("username") or "").strip()
    if not user:
        user = str((parse_qs(parts.query).get("username") or [""])[0]).strip()
    if not user and pl.get("mac"):
        user = "mac=" + str(pl.get("mac")).strip().lower()
    if not user:
        return ""
    where = f"[{host}]" if ":" in host else host
    return f"{scheme}://{where}:{port or ''}|{user}"


def account_tag(playlist: dict | None, token: str) -> str:
    """Compare an account over an existing paired link. Never send the
    address, user, password or an identifier reusable by another device."""
    import hmac
    account = account_of(playlist)
    if not account or not token:
        return ""
    return hmac.digest(token.encode(), b"dopeiptv/live-account/v1\0" + account.encode(), "sha256").hex()


def accounts(playlists: Iterable[dict]) -> dict[str, str]:
    """Source id -> the id that stands for its account: the first source,
    in the list's order, on the same provider account (account_of); itself
    when no other source shares it."""
    first: dict[str, str] = {}
    out: dict[str, str] = {}
    for pl in playlists:
        pid = str((pl or {}).get("id") or "")
        if not pid:
            continue
        key = account_of(pl)
        out[pid] = first.setdefault(key, pid) if key else pid
    return out


def on_accounts(uses: Iterable[Use], account: Mapping[str, str]) -> list[Use]:
    """*uses* with each one's source put as its account (accounts()); an
    unknown source stays unknown."""
    return [Use(u.kind, account.get(u.source, u.source) if u.source else "", u.url)
            for u in uses]


def own_count(uses: Iterable[Use], source: str) -> int:
    """The app's connections to *source* (an unknown source counts)."""
    return sum(1 for u in uses if not u.source or u.source == source)


def kinds_of(uses: Iterable[Use], source: str) -> tuple[str, ...]:
    """The kind of each of *uses* to *source*, in the order of KINDS."""
    found = [u.kind for u in uses if not u.source or u.source == source]
    return tuple(sorted(found, key=lambda k: KINDS.index(k) if k in KINDS else len(KINDS)))


class Ledger:
    """The limit each source's provider last gave, kept for when that source
    is not the one in use. Keyed by the id that stands for the source's
    account (accounts()), so two sources of one account are one entry."""

    def __init__(self) -> None:
        self._limits: dict[str, int] = {}

    def report(self, source: str, limit: int | None) -> None:
        """The provider gave *limit*; an answer that gives none keeps the
        one known."""
        if limit:
            self._limits[source] = int(limit)

    def limit(self, source: str) -> int | None:
        return self._limits.get(source)

    def forget(self, source: str) -> None:
        self._limits.pop(source, None)

    def check(self, source: str, uses: Iterable[Use], adding: int = 1,
              limit: int | None = None) -> Verdict | None:
        """A Verdict when *adding* more connections to *source*, next to
        *uses* (the app's own as they will be - one let go first left out),
        would go over its limit (*limit*, else the one the provider gave);
        None when it would not, or the limit is not known."""
        cap = limit if limit else self.limit(source)
        if not cap or adding <= 0:
            return None
        listed = list(uses)
        own = own_count(listed, source)
        after = own + adding
        if after <= cap:
            return None
        return Verdict(cap, own, after, kinds_of(listed, source))
