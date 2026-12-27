"""Nothing that goes to dopeiptv.org carries a login of the person's.

Every request the app makes goes out through core/_lazy_requests.py's
adapter (rule 5 of AGENTS.md: no way around it), and that adapter asks
``refusal`` of each one before a byte is sent. A request to dopeiptv.org -
the update check, a report and its answers, a synced copy, a room's
messages, a release's file - that holds a login of any source the person
has, readable to the site, is not sent: in its address, its headers or its
body, as written or in an encoded form (percent-encoded, JSON-escaped, a
repr, HTTP Basic's base64 of a user name and its password). The caller
gets ``LoginRefused`` - a failed request - and the log says that one was
held back, never the value.

What a login is (``logins_of``): a source's user name, password, token and
box MAC; the login before an address's host and the values of its query's
login words (player_exec.LOGIN_WORDS) in its server, list, guide, proxy and
backup addresses; the value of a header of its own that opens something
(net_bridge.SAFE_HEADERS are those that do not); its whole addresses. They
are learnt as the sources are read and saved (``learn``: core/stores'
PlaylistStore) and read again from the settings before every check, so a
source added or synced since is known too (``_fresh``) - and with them the
person's other logins, every profile's (``account_logins``: Trakt's and
Simkl's tokens, OpenSubtitles', the sync code, Nerd's proxy and headers, a
Kodi's password). The codes that open a synced copy and a room - never
sent at all - are added by their own modules (``never``).

What is sealed is not read: a synced copy and a room's message are
ChaCha20-Poly1305 under a key from a code the site never has
(core/sync.py, core/together.py), and ciphertext holds a short word by
chance. Those modules hand their sealed bytes to ``sealed`` just before the
request; the check leaves exactly those bytes out and reads all the rest.

How a login is matched: one of ``LONG`` characters or more anywhere; a
shorter one only as a word of its own (not between letters or digits), and
only where the person's text can be - a header's value, a query's value,
a JSON document's values (never its keys) or a body that is no JSON - so a
short login does not match the app's own words. The app's own headers
(the user agent, the build's kind, the content type) are its own words.
So is the app's name (``OWN_NAMES``): a user name that is just "dopeiptv"
stands in every address of the site, and says nothing of the person. And so
are the fixed parts of the addresses the app asks (``OWN_PATHS``): what
follows them, and a query, is looked through.

A source of the person's own may be at a name under dopeiptv.org (the demo
provider is). The app's services are at dopeiptv.org itself alone
(build_check.secure), so a request to such a name that a source gives as its
address goes to that source, and may hold that source's own login - any
other login is refused there as everywhere else (``_own``). dopeiptv.org
itself is never a source's.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import weakref
from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import parse_qsl, unquote, unquote_plus, urlsplit, urlunsplit

from .log import basic_forms, encoded_forms, log, register_secrets
from . import safe_json

#: dopeiptv.org and its names. Tests add this computer (``HOSTS``).
SERVICE_HOST = "dopeiptv.org"
HOSTS: set[str] = {SERVICE_HOST}
#: A login this long or longer is looked for anywhere; a shorter one only
#: as a word of its own.
LONG = 6
#: The app's name, in any case: no login, whoever took it as one. What it is
#: a part of - the pair's HTTP Basic, an address with it - still is.
OWN_NAMES = frozenset(("dopeiptv", "dopeiptv.org"))
#: The addresses the app asks of the site, as its modules write them: one that
#: ends in "/" goes on with a slot or a room.
OWN_PATHS = ("/releases.json", "/nightly.json", "/dl.php", "/sync/", "/sync/pair/", "/together/",
             "/meet/", "/meet/whoami", "/meet/check", "/feedback/report", "/feedback/replies",
             "/reviews/send")
#: A whole address shorter than this is no secret worth the name.
ADDRESS_LEAST = 12
#: Headers whose values are the app's own words, never the person's.
OWN_HEADERS = frozenset((
    "user-agent", "content-type", "content-length", "accept", "accept-encoding",
    "connection", "x-dopeiptv-build", "x-dopeiptv-report", "x-dopeiptv-count"))
#: Sealed pieces kept for a request at most this long, this many at once.
SEALED_FOR_S = 120.0
SEALED_MAX = 32

_HEADER_LINE = re.compile(r"^\s*([A-Za-z0-9!#$%&'*+.^_`|~-]+)\s*[:=]\s*(.*?)\s*$")
_FIELDS = ("username", "password", "token", "mac")
_ADDRESSES = ("server", "url", "epg_url")
_ADDRESS_OPTIONS = ("proxy", "backup_servers")

_lock = threading.Lock()
_learnt: frozenset[str] = frozenset()
_never: set[str] = set()
#: A name under dopeiptv.org a source is at, and the logins of the sources there.
_own: dict[str, frozenset[str]] = {}
#: The names of the hosts every source is at (``source_hosts``).
_at: frozenset[str] = frozenset()
_long: frozenset[str] = frozenset()
_short_re: re.Pattern[str] | None = None
_settings: Any = None
_seen_raw: str | None = None
#: The app itself runs: a check with no settings to read sends nothing.
_required = False
_sealed: list[tuple[float, bytes]] = []


class LoginRefused(Exception):
    """A request to dopeiptv.org that held a login: not sent. Raised to the
    caller as requests' RequestException (core/_lazy_requests.py)."""


def _address_logins(text: str) -> set[str]:
    from .player_exec import LOGIN_WORDS
    out: set[str] = set()
    for line in str(text or "").splitlines():
        line = line.strip()
        if "://" not in line:
            continue
        if len(line) >= ADDRESS_LEAST:
            out.add(line)
        try:
            parts = urlsplit(line)
        except ValueError:
            continue
        info = parts.netloc.rpartition("@")[0]
        if info:
            user, _, password = info.partition(":")
            out |= {unquote(user), unquote(password)}
        for key, value in parse_qsl(parts.query, keep_blank_values=True):
            if unquote_plus(key).strip().lower() in LOGIN_WORDS:
                out.add(value)
    return out


def _header_logins(value: Any) -> set[str]:
    from .net_bridge import SAFE_HEADERS
    if isinstance(value, Mapping):
        pairs = [(str(k), str(v)) for k, v in value.items()]
    else:
        pairs = [(m.group(1), m.group(2)) for ln in str(value or "").splitlines()
                 if (m := _HEADER_LINE.match(ln))]
    out: set[str] = set()
    for name, val in pairs:
        if name.strip().lower() in SAFE_HEADERS | {"user-agent"} or not val:
            continue
        out.add(val)
        scheme, _, rest = val.partition(" ")
        if rest and scheme.isalpha():
            out.add(rest.strip())       # "Basic xxx", "Bearer xxx": the value alone too
    return out


def logins_of(playlists: Iterable[Any]) -> set[str]:
    """Every login the sources *playlists* hold (see the module's words)."""
    out: set[str] = set()
    for p in playlists or []:
        if not isinstance(p, Mapping):
            continue
        for key in _FIELDS:
            v = str(p.get(key) or "").strip()
            if v:
                out.add(v)
                if key == "mac":
                    out |= {v.lower(), v.upper(), v.replace(":", ""), v.lower().replace(":", "")}
        user, password = str(p.get("username") or ""), str(p.get("password") or "")
        if user and password:
            out |= basic_forms(user, password)
        for key in _ADDRESSES:
            out |= _address_logins(str(p.get(key) or ""))
        opts = p.get("options")
        if isinstance(opts, Mapping):
            for key in _ADDRESS_OPTIONS:
                out |= _address_logins(str(opts.get(key) or ""))
            if opts.get("headers"):
                out |= _header_logins(opts.get("headers"))
    return {v for v in out if v and v.strip()}


def _hosts_of(row: Mapping[str, Any]) -> set[str]:
    """The names of the hosts the source *row* is at."""
    opts = row.get("options")
    given = [str(row.get(k) or "") for k in _ADDRESSES]
    if isinstance(opts, Mapping):
        given += str(opts.get("backup_servers") or "").splitlines()
    out: set[str] = set()
    for address in given:
        address = address.strip()
        host = _host(address if "://" in address else "//" + address) if address else None
        if host:
            out.add(host)
    return out


def _own_hosts(row: Mapping[str, Any]) -> set[str]:
    """The names under dopeiptv.org the source *row* is at."""
    return {host for host in _hosts_of(row)
            if host not in HOSTS and any(host.endswith("." + h) for h in HOSTS)}


def source_hosts() -> frozenset[str]:
    """The names of the hosts the person's sources are at now, as learnt: a
    login that happens to be a word of one ("demo" at demo.example) says
    nothing where the name stands."""
    return _at


def address_holds_login(address: str) -> bool:
    """Whether a web address - a picture's, a link's - holds a login, so it
    is never fetched for, or handed to, anything else: what the log would
    mask in it (core/log.redact_url), but for the name of a host a source is
    at. A login may be a word of that name - a user "demo" at demo.example
    lost every picture there -, and the rest of the address is what is
    looked at. The one check for all of them: a second one beside it kept
    the logos away when the first had let the posters through."""
    from .log import redact_url
    if redact_url(address) == address:
        return False
    try:
        parts = urlsplit(address)
        if parts.username or parts.password or _host(address) not in _at:
            return True
        rest = urlunsplit((parts.scheme, "-", parts.path, parts.query, parts.fragment))
    except ValueError:
        return True
    return redact_url(rest) != rest


def _matchers(logins: Iterable[str]) -> tuple[frozenset[str], re.Pattern[str] | None]:
    """What finds *logins*, as written or encoded: the long ones, and the
    short ones' pattern."""
    values: set[str] = set()
    for v in logins:
        values.add(v)
        values |= encoded_forms(v)
    values = {v for v in values if v.strip().lower() not in OWN_NAMES}
    long_ = frozenset(v for v in values if len(v) >= LONG)
    short = sorted((v for v in values if len(v) < LONG), key=len, reverse=True)
    return long_, (re.compile(r"(?<![A-Za-z0-9])(?:" + "|".join(map(re.escape, short))
                              + r")(?![A-Za-z0-9])") if short else None)


def _rebuild() -> None:
    global _long, _short_re
    _long, _short_re = _matchers(_learnt | _never)


def learn(playlists: Iterable[Any], settings: Any = None) -> None:
    """The sources' logins known from now on - to this check and to the
    log's mask (core/log.register_secrets) before any client is made.
    *settings*: where the sources are kept, read again before a check."""
    global _learnt, _own, _at, _settings, _seen_raw
    rows = [p for p in playlists or [] if isinstance(p, Mapping)]
    found = logins_of(rows)
    own: dict[str, frozenset[str]] = {}
    for p in rows:
        for host in _own_hosts(p):
            own[host] = own.get(host, frozenset()) | logins_of([p])
    for p in rows:
        # A user name with its password: the log masks the pair's HTTP
        # Basic too. Every other login alone - never a whole address,
        # which the log masks as an address already.
        register_secrets(str(p.get("username") or ""), str(p.get("password") or ""))
    for v in sorted(found):
        if "://" not in v:
            register_secrets(v)
    with _lock:
        if settings is not None:
            try:
                _settings = weakref.ref(settings)
            except TypeError:
                _settings = lambda s=settings: s      # noqa: E731
            _seen_raw = None
        _at = frozenset(host for p in rows for host in _hosts_of(p))
        _own = own                      # the sources there are now, a removed one's no more
        if found - _learnt:
            _learnt = _learnt | found
            _rebuild()


def never(*values: str | None) -> None:
    """Values that never go to dopeiptv.org readable at all: the code that
    opens a synced copy, a room's code."""
    given = {str(v) for v in values if v and str(v).strip()}
    with _lock:
        if given - _never:
            _never.update(given)
            _rebuild()


def account_logins(settings: Any) -> set[str]:
    """The person's other logins the settings hold - every profile's: the
    watch-history, ListenBrainz's and subtitle accounts' tokens and passwords, the sync
    code, Home Assistant's and a webhook's, Nerd's proxy and headers, a
    Kodi's password (core/backup.py's LOGIN_SETTINGS and the settings that
    hold one only sometimes). Settings that cannot be read - their keys, a
    value, a Kodi list that is no JSON - raise: the caller sends nothing."""
    from .backup import _LOGIN_IN, LOGIN_SETTINGS
    plain = set(LOGIN_SETTINGS) - {"simkl_token_expires"}
    raw = settings.raw() if hasattr(settings, "raw") else settings
    keys = [str(k) for k in raw.allKeys()]
    out: set[str] = set()
    for key in keys:
        name = key.rsplit("/", 1)[-1]
        if name not in plain and name not in _LOGIN_IN:
            continue
        value = raw.value(key, "")
        if name == "nerd_proxy":
            out |= _address_logins(str(value or ""))
        elif name == "nerd_headers":
            out |= _header_logins(value)
        elif name == "kodi_devices":
            devices = json.loads(value) if isinstance(value, str) and value.strip() else value
            for d in devices if isinstance(devices, list) else []:
                if isinstance(d, Mapping) and d.get("password"):
                    out.add(str(d.get("password")))
        elif value and str(value).strip():
            out.add(str(value).strip())
    return out


#: What ``refusal`` says when the settings could not be read to check a
#: request: it fails closed - a login added since may be among them.
UNCHECKED = "the settings, which could not be read to check it"


def _fresh() -> bool:
    """The sources and accounts as the settings hold them now: one added,
    signed in or synced since the last ``learn`` is known before anything
    is sent. False when the settings handed to ``learn`` could not be read -
    or hold a list of sources or a setting that is no JSON of ours - the
    request is then not sent (``UNCHECKED``)."""
    global _seen_raw, _learnt
    ref = _settings
    s = ref() if ref is not None else None
    if s is None:
        # None handed to learn yet, or theirs gone: in the app nothing is
        # known to check against, so nothing goes (require_settings).
        return not _required
    try:
        raw = str(s.value("playlists", "") or "")
        accounts = account_logins(s)
    except Exception:
        return False
    stamp = raw + "\0" + "\0".join(sorted(accounts))
    if stamp == _seen_raw:
        return True
    try:
        rows = json.loads(raw) if raw.strip() else []
    except ValueError:
        return False
    if not isinstance(rows, list):
        return False
    learn(rows)
    with _lock:
        if accounts - _learnt:
            _learnt = _learnt | accounts
            _rebuild()
    _seen_raw = stamp
    return True


def sealed(data: bytes | str) -> bytes | str:
    """*data* - bytes sealed under a key dopeiptv.org never has, or their
    base64 - left out of the next request's check that carries them.
    Returns *data*. Only core/sync.py, core/sync_pair.py, core/together.py
    and core/meet.py call it, on what their seal made
    (tests/test_site_out.py)."""
    raw = data.encode("ascii") if isinstance(data, str) else bytes(data)
    now = time.monotonic()
    with _lock:
        _sealed[:] = [(t, b) for t, b in _sealed if now - t < SEALED_FOR_S][-(SEALED_MAX - 1):]
        _sealed.append((now, raw))
    return data


def _without_sealed(body: bytes) -> bytes:
    now = time.monotonic()
    with _lock:
        pieces = [b for t, b in _sealed if now - t < SEALED_FOR_S]
    for piece in sorted(pieces, key=len, reverse=True):
        if piece and piece in body:
            body = body.replace(piece, b"")
    return body


def _json_values(doc: Any, out: list[str], depth: int = 0) -> None:
    if depth > 32:
        out.append(json.dumps(doc))
    elif isinstance(doc, Mapping):
        for v in doc.values():
            _json_values(v, out, depth + 1)
    elif isinstance(doc, list):
        for v in doc:
            _json_values(v, out, depth + 1)
    elif doc is not None:
        out.append(str(doc))


def _host(url: str) -> str | None:
    """*url*'s host; None for an address that does not parse."""
    try:
        return (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return None


def _service(url: str) -> bool:
    host = _host(url)
    if host is None:
        return True             # an address that does not parse: looked at, not let by
    return host in HOSTS or any(host.endswith("." + h) for h in HOSTS)


def _said_in(url: str) -> str:
    """*url* without its fixed parts - the site's own host and one of
    OWN_PATHS: what of it a login could be in."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        return url
    if host not in HOSTS:
        return url
    user, at, where = parts.netloc.rpartition("@")
    path = parts.path
    fixed = max((p for p in OWN_PATHS if path == p or (p.endswith("/") and path.startswith(p))),
                key=len, default="")
    return urlunsplit(("", "", user + at + where[len(host):] + " " + path[len(fixed):],
                       parts.query, parts.fragment))


def _what(url: str) -> str:
    """Which of the site's services *url* is, for the log: its fixed part
    alone - never the slot, the room or the query after it."""
    try:
        path = urlsplit(url).path
    except ValueError:
        path = ""
    return max((p for p in OWN_PATHS if path.startswith(p)), key=len, default="a page")


def refusal(url: str, headers: Mapping[str, Any] | None = None,
            body: bytes | str | None = None) -> str | None:
    """Why the request to *url* may not be sent - the part of it that holds
    a login (never the login) - or None. Anything not for dopeiptv.org: None."""
    if not _service(url):
        return None
    log.debug("dopeiptv.org: asked for %s", _what(url))
    if not _fresh():
        return UNCHECKED
    with _lock:
        long_, short_re = _long, _short_re
        own = _own.get(_host(url) or "")
        others = (_learnt - own) | _never if own else None
    if others is not None:
        long_, short_re = _matchers(others)
    if not long_ and short_re is None:
        return None
    said = _said_in(url)
    anywhere: list[tuple[str, str]] = [("its address", unquote(said)), ("its address", said)]
    worded: list[tuple[str, str]] = []
    try:
        query = urlsplit(url).query
    except ValueError:
        query = ""
    worded += [("its address", v) for _k, v in parse_qsl(query, keep_blank_values=True)]
    for name, value in (headers or {}).items():
        if str(name).strip().lower() in OWN_HEADERS:
            continue
        text = value.decode("latin-1") if isinstance(value, bytes) else str(value)
        anywhere.append(("a header", f"{name}: {text}"))
        worded.append(("a header", text))
    if body is not None and not isinstance(body, (bytes, bytearray, str)):
        return "its body (a stream, not read)"     # none of the app's: not let by unread
    if body:
        raw = body.encode("utf-8") if isinstance(body, str) else bytes(body)
        raw = _without_sealed(raw)
        text = raw.decode("utf-8", "replace")
        anywhere.append(("its body", text))
        try:
            doc = safe_json.loads(text)
        except (ValueError, RecursionError):
            worded.append(("its body", text))
        else:
            values: list[str] = []
            _json_values(doc, values)
            worded += [("its body", v) for v in values]
    for where, text in anywhere:
        if any(v in text for v in long_):
            return where
    if short_re is not None:
        for where, text in worded:
            if short_re.search(text):
                return where
    return None


def holds_login(text: Any) -> bool:
    """Whether *text* holds a login of the person's this check knows - one
    of LONG characters or more anywhere, a shorter one as a word of its own
    - as learnt so far (no settings read: any thread may ask). For words the
    app writes down outside the settings: a download's sidecar
    (core/downloads.clean_meta)."""
    with _lock:
        long_, short_re = _long, _short_re
    t = str(text or "")
    if not t:
        return False
    return any(v in t for v in long_) or (short_re is not None and short_re.search(t) is not None)


_told: set[str] = set()


def check(url: str, headers: Mapping[str, Any] | None = None,
          body: bytes | str | None = None) -> None:
    """``refusal`` as an error: LoginRefused when the request may not go,
    said in the log once per place - never with the value."""
    why = refusal(url, headers, body)
    if why is None:
        return
    key = hashlib.sha256(f"{urlsplit(url).path}|{why}".encode()).hexdigest()
    if why == UNCHECKED:
        if key not in _told:
            _told.add(key)
            log.warning("dopeiptv.org: the settings could not be read to check a request "
                        "for logins - nothing sent")
        raise LoginRefused("the settings could not be read to check it - not sent")
    if key not in _told:
        _told.add(key)
        log.warning("dopeiptv.org: a request held a login of a source in %s - nothing sent", why)
    raise LoginRefused(f"it held a login of a source in {why} - not sent")


def require_settings() -> None:
    """From now on a check with no settings to read sends nothing
    (``UNCHECKED``): before the sources are read at the start - none handed
    to ``learn`` yet - and once the settings handed to it are gone, there is
    nothing a request could be checked against. The window's start and
    ``dopeiptv --server`` ask it first thing (app.py, headless.py), so the
    check fails closed whatever reaches the site early (an outside review of
    1.7.1)."""
    global _required
    _required = True


def forget_for_tests() -> None:
    """Tests: nothing learnt."""
    global _learnt, _never, _own, _at, _settings, _seen_raw, _required
    with _lock:
        _learnt, _settings, _seen_raw, _required = frozenset(), None, None, False
        _never, _own, _at = set(), {}, frozenset()
        _sealed.clear()
        _told.clear()
        _rebuild()
