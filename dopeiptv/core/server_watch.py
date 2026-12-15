"""Watching through the home server, the desktop's side: no Qt, blocking -
the window calls it off its thread (docs/design/server-api.md 9; step 4 of
its build order; ui/mw_home_watch.py decides when).

A live channel of a source the server serves plays through a session of
the server's (``open_session``): the server's one connection to that
channel, shared with every device on it; the rewind buffer reads the
session's stream through the app's relay on loopback, over TLS to the
server's pin (core/server_relay.Relay.watch). A change of channel names the
session it leaves (``replaces``), and the server keeps that one playing
when the new one is refused. What the desktop opens directly - a film,
catch-up, an external player - is told to the server as a direct hold
(``hold_direct``): one per device, renewed (``renew``) at least every
``RENEW_S`` - the server lets one go after two minutes unrenewed.

The server's counts (``counts``: each source's connections in use, its
limit and the channels nobody watches, which give way) are asked at most
every ``COUNTS_EVERY_S`` while a served source plays and stand for
``COUNTS_FRESH_S``; a server that does not answer is remembered for
``UNREACHABLE_S`` (``Reach``) - only so the next play does not wait on it
again. The account's room (``room``): the server's in use, less the
channels that would give way and this computer's own direct hold, with
this computer's own, against the limit - None when the limit is not known,
which is asked about as one connection.

Everything the server answers is read as from outside: bounded, plain text
(core/server_link.text), numbers in range; who holds a full account
(``read_holders``) only in the words the server may say to this device.
"""
from __future__ import annotations

import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

from . import home_net
from . import server_link as sl
from .log import for_people
from .names import holds_login

#: How often a direct hold is renewed (the server: two minutes).
RENEW_S = 60.0
#: How often the server's counts are asked while a served source plays.
COUNTS_EVERY_S = 60.0
#: How long counts stand; older ones are not used.
COUNTS_FRESH_S = 300.0
#: How long a server that did not answer is remembered as such.
UNREACHABLE_S = 60.0
#: How long an external player's direct hold is renewed at most.
EXTERNAL_MAX_S = 4 * 3600.0
#: A session's answer waits for the channel's first bytes on the server.
OPEN_TIMEOUT = 30.0
#: The quick asks (counts, a renewal, an end).
QUICK_TIMEOUT = 5.0
#: The most holders read of a refusal.
HOLDERS_MAX = 64
#: How the server names its own connections (services/server_sessions.THE_SERVER).
THE_SERVER = "the server"
_SESSION = re.compile(r"s_[0-9a-f]{20}")
_ID = re.compile(r"[0-9A-Za-z._:-]{1,64}")


@dataclass(frozen=True)
class Holder:
    """One connection of a full account, as the server may tell this
    device: the server's own (``server``, with the title of what it
    records only to a device that may record), a device's channel (its
    source and stream to join, with admin its sessions to stop), a
    device's direct hold, a private playback (who, never what), or only
    that it is taken."""
    device: str = ""
    channel: str = ""
    source: str = ""
    stream: str = ""
    sessions: tuple[str, ...] = ()
    private: bool = False
    taken: bool = False
    server: bool = False
    recording: str = ""
    direct: bool = False
    title: str = ""
    session: str = ""


def read_holders(error: Any) -> list[Holder]:
    """The holders of a ``409 connection_limit`` (its error object)."""
    rows = error.get("holders") if isinstance(error, dict) else None
    out: list[Holder] = []
    for h in rows[:HOLDERS_MAX] if isinstance(rows, list) else []:
        if not isinstance(h, dict):
            continue
        source, stream = h.get("source"), h.get("stream")
        src = source if isinstance(source, str) and _ID.fullmatch(source) else ""
        key = str(stream) if type(stream) in (str, int) and _ID.fullmatch(str(stream)) else ""
        if h.get("taken") is True:
            channel = sl.text(h.get("channel"), 120) if src and key and not h.get("private") else ""
            out.append(Holder(taken=True, channel=channel, source=src, stream=key)
                       if channel else Holder(taken=True))
            continue
        device = sl.text(h.get("device"), 120)
        if not device:
            continue
        if device == THE_SERVER and not h.get("channel") and not h.get("direct"):
            out.append(Holder(server=True, private=h.get("private") is True,
                              recording="" if h.get("private") is True
                              else sl.text(h.get("recording"), 120)))
            continue
        if h.get("private") is True:
            out.append(Holder(device=device, private=True))
            continue
        sessions = tuple(s for s in (h.get("sessions") or [])[:8]
                         if isinstance(s, str) and _SESSION.fullmatch(s)) \
            if isinstance(h.get("sessions"), list) else ()
        session = h.get("session")
        out.append(Holder(
            device=device, channel=sl.text(h.get("channel"), 120),
            source=src, stream=key,
            sessions=sessions, direct=h.get("direct") is True,
            title=sl.text(h.get("title"), 120),
            session=session if isinstance(session, str) and _SESSION.fullmatch(session) else ""))
    return out


@dataclass(frozen=True)
class Opened:
    """A session the server opened: its id, whether it shares a channel
    already streamed, and the session it replaced. Its stream's key is not
    kept: the relay reads the stream with the device's token, and the same
    session asked for again (``replaces`` naming the one that plays) is
    answered without one."""
    session: str
    shared: bool = False
    viewers: int = 1
    replaced: str = ""
    direct: bool = False


def read_opened(answer: Any) -> Opened:
    """``POST sessions``' answer; LinkError(BAD_ANSWER) for one that does
    not read."""
    if not isinstance(answer, dict):
        raise sl.LinkError(sl.BAD_ANSWER)
    sid = answer.get("session")
    if not (isinstance(sid, str) and _SESSION.fullmatch(sid)):
        raise sl.LinkError(sl.BAD_ANSWER)
    direct = answer.get("direct") is True
    replaced = answer.get("replaced")
    viewers = answer.get("viewers")
    return Opened(sid, answer.get("shared") is True,
                  viewers if type(viewers) is int and 0 < viewers <= 10 ** 4 else 1,
                  replaced if isinstance(replaced, str) and _SESSION.fullmatch(replaced)
                  else "", direct)


@dataclass(frozen=True)
class SourceCount:
    """A source's connections as the server counts them: in use, its limit
    (None: not known), and those nobody watches - which give way."""
    source: str
    in_use: int = 0
    limit: int | None = None
    idle: int = 0


@dataclass(frozen=True)
class Counts:
    """The server's counts, asked at *at* (time.monotonic). *ends_open*:
    an end of this computer's own was still on its way when they were
    asked - they may count what it ended (the window's mark of it stays)."""
    at: float
    sources: tuple[SourceCount, ...] = ()
    ends_open: bool = False

    def fresh(self, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        return 0.0 <= now - self.at <= COUNTS_FRESH_S

    def of(self, source: str) -> SourceCount | None:
        return next((c for c in self.sources if c.source == source), None)


def read_counts(answer: Any, at: float) -> Counts:
    """``GET status``' tuners as counts; LinkError(BAD_ANSWER) for no
    object."""
    if not isinstance(answer, dict):
        raise sl.LinkError(sl.BAD_ANSWER)
    tuners = answer.get("tuners")
    rows = tuners.get("sources") if isinstance(tuners, dict) else None
    out = []
    for r in rows[:200] if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        src = r.get("source")
        if not (isinstance(src, str) and _ID.fullmatch(src)):
            continue
        n = sl._whole(r.get("in_use"), 0, 10 ** 4)
        lim = sl._whole(r.get("limit"), 1, 10 ** 6)
        idle = sl._whole(r.get("idle"), 0, 10 ** 4)
        out.append(SourceCount(src, n or 0, lim, min(idle or 0, n or 0)))
    return Counts(at, tuple(out))


def room(count: SourceCount | None, cap: int | None, own_direct: int = 0,
         here: int = 0) -> bool | None:
    """Room for one more connection of this computer's own on a source:
    the server's in use less what gives way and this computer's own direct
    hold (counted here already, in *here*: this computer's own connections
    to the account), against the limit - *cap*, this computer's word for
    it, else the server's. None when the limit is not known (asked about
    as one connection)."""
    if count is None:
        return None
    limit = cap if cap is not None else count.limit
    if limit is None:
        return None
    others = max(0, count.in_use - count.idle - max(0, own_direct))
    return others + max(0, here) + 1 <= limit


class Reach:
    """Whether the server answered of late: one that did not is remembered
    for UNREACHABLE_S - only so a play does not wait on it again."""

    def __init__(self, clock: Any = time.monotonic) -> None:
        self._clock = clock
        self._down_at: float | None = None

    def note(self, answered: bool) -> None:
        self._down_at = None if answered else self._clock()

    def down(self) -> bool:
        at = self._down_at
        return at is not None and self._clock() - at <= UNREACHABLE_S


# -- what the window asks -------------------------------------------------------------------

def open_session(paired: sl.Paired, source: str, stream: str, private: bool = False,
                 replaces: str = "", follow: str = "") -> Opened:
    """A session on channel *stream* of *source* (``replaces``: the one it
    takes the place of). LinkError: FULL (``read_holders`` of its
    ``error``), PRIVATE, NO_DATA, CONFLICT (a box's tuner; this device's
    sessions), UNREACHABLE..."""
    body: dict[str, Any] = {"source": source, "stream": str(stream), "private": bool(private)}
    if replaces and _SESSION.fullmatch(replaces):
        body["replaces"] = replaces
    path = "/api/v1/sessions"
    if follow:
        path += "/join"
        body["follow"] = follow
        # A dropped reply does not mean the server failed to join us. The
        # same attempt can retrieve its session even after replacing one.
        body["attempt"] = secrets.token_hex(16)

    def send() -> Opened:
        return read_opened(sl.request(paired, "POST", path, body, expected=(200, 201),
                                      timeout=OPEN_TIMEOUT, connect_timeout=sl.CONNECT_TIMEOUT))

    try:
        return send()
    except sl.LinkError as e:
        if follow == "host" and e.code == sl.NO_DATA and not (e.error or {}).get("ended"):
            # A retune can be announced just before its buffer is ready.
            # Recheck the public broadcast before this one additional join.
            time.sleep(0.35)
            host = sl.host_channel(paired)
            if host and host.joinable and (host.source, host.stream) == (source, str(stream)):
                return send()
            raise
        if not follow or e.code != sl.UNREACHABLE:
            raise
    # Only /join, which can never open a provider stream, off the window thread.
    time.sleep(0.25)
    return send()


#: ``open_cast``'s receiver for a converter on this computer (a Chromecast's,
#: an Apple TV's): the server's word for it.
HERE = "here"
_CAST_URL = re.compile(r"http://([0-9.]{7,15}|\[[0-9a-fA-F:]{2,39}\]):([0-9]{1,5})"
                       r"/cast/([A-Za-z0-9_-]{43})\.([a-z0-9]{1,5})")


@dataclass(frozen=True)
class Cast:
    """A cast through the server: its session (ended as the cast ends) and
    the address its receiver reads it at."""
    session: str
    url: str = field(repr=False)


def open_cast(paired: sl.Paired, source: str, stream: str, receiver: str,
              private: bool = False, replaces: str = "", *, film: str = "",
              series: str = "") -> Cast:
    """A cast of channel *stream* of *source* to *receiver* (an address on
    the home network, or HERE for a converter on this computer): a session
    of the server's read over plain http on its tuner's port - the
    channel's one connection, whoever else watches it. With *film* a film
    (or with *series* too, that series' episode *film*) instead, *stream*
    unused: a file session of the server's, one connection. *replaces*:
    this device's session of the same kind it takes the place of (a change
    of channel on the TV, the film played here). Its address read as from
    outside - http on the home network, a token of its own -, the token
    handed to the log's mask. LinkError as ``open_session``."""
    ids: dict[str, str] = {}
    if film:
        ids = {"series": str(series), "episode": str(film)} if series else {"film": str(film)}
        body: dict[str, Any] = {"source": source, **ids}
    else:
        body = {"source": source, "stream": str(stream)}
    body.update(private=bool(private), cast=receiver)
    if replaces and _SESSION.fullmatch(replaces):
        body["replaces"] = replaces
    answer = sl.request(paired, "POST", "/api/v1/sessions", body, expected=(200, 201),
                        timeout=OPEN_TIMEOUT, connect_timeout=sl.CONNECT_TIMEOUT)
    opened = read_opened(answer)
    if ids and (answer.get("source") != source
                or answer.get("kind") != ("episode" if series else "film")
                or any(answer.get(k) != v for k, v in ids.items())):
        raise sl.LinkError(sl.BAD_ANSWER)
    url = answer.get("cast_url") if isinstance(answer, dict) else None
    m = _CAST_URL.fullmatch(url) if isinstance(url, str) else None
    if opened.direct or m is None or not 0 < int(m.group(2)) < 65536 \
            or not home_net.is_home_client(m.group(1).strip("[]")):
        raise sl.LinkError(sl.BAD_ANSWER)
    from .log import register_secrets
    register_secrets(m.group(3))
    return Cast(opened.session, m.group(0))


def open_title(paired: sl.Paired, source: str, ident: str, series: str = "",
               private: bool = False, replaces: str = "") -> str:
    """Reserve a file before asking for bytes. Never follow a returned URL."""
    ids = {"series": series, "episode": ident} if series else {"film": ident}
    body: dict[str, Any] = {"source": source, **ids, "private": private}
    if replaces:
        body["replaces"] = replaces
    result = sl.request(paired, "POST", "/api/v1/sessions", body, expected=(200, 201),
                        timeout=OPEN_TIMEOUT, connect_timeout=sl.CONNECT_TIMEOUT)
    opened = read_opened(result)
    if (opened.direct or result.get("source") != source
            or result.get("kind") != ("episode" if series else "film")
            or any(result.get(k) != v for k, v in ids.items())):
        raise sl.LinkError(sl.BAD_ANSWER)
    return opened.session


def hold_direct(paired: sl.Paired, source: str, private: bool = False, title: str = "",
                external: bool = False, *, if_room: bool = False) -> str:
    """What this computer plays of *source* without the server, told to it:
    the hold's id (it replaces this device's older one of the same kind -
    the player's, or with *external* an external player's beside it;
    if_room asks for an atomic check before a direct play)."""
    body: dict[str, Any] = {"source": source, "direct": True, "private": bool(private)}
    # As the notices show words from outside: an address its host alone, a
    # login masked (core/log.for_people) - a title can be made of an address;
    # one that still names a login (core/names.holds_login) not sent at all.
    said = for_people(title) if title and not private else ""
    if said and not holds_login(said):
        body["title"] = said[:120]
    if external:
        body["external"] = True
    if if_room:
        body["if_room"] = True
    return read_opened(sl.request(paired, "POST", "/api/v1/sessions", body, expected=(200, 201),
                                  timeout=QUICK_TIMEOUT,
                                  connect_timeout=sl.CONNECT_TIMEOUT)).session


@dataclass(frozen=True)
class Renewed:
    """A session the server still has (``renew``'s answer, always true):
    *shared* - whether another device watches its channel too, as the
    server tells this device (a private viewer of another device is not
    told to one without admin) - None when not said (a direct hold)."""
    shared: bool | None = None

    def __bool__(self) -> bool:
        return True


def renew(paired: sl.Paired, sid: str) -> Renewed | bool:
    """A session looked at (a direct hold renewed): False once the server
    has it no more (404), else what it says of it; LinkError when it does
    not answer."""
    if not _SESSION.fullmatch(sid or ""):
        return False
    try:
        answer = sl.request(paired, "GET", f"/api/v1/sessions/{sid}", timeout=QUICK_TIMEOUT,
                            connect_timeout=sl.CONNECT_TIMEOUT)
    except sl.LinkError as e:
        if e.code == sl.NOT_FOUND:
            return False
        raise
    shared = answer.get("shared") if isinstance(answer, dict) else None
    return Renewed(shared if isinstance(shared, bool) else None)


def own_sessions(paired: sl.Paired) -> list[tuple[str, str]]:
    """This device's own sessions on channels there (never a direct hold,
    never another device's - an admin is listed every device's): (id,
    source) each, read as from outside. LinkError when the server does not
    answer."""
    answer = sl.request(paired, "GET", "/api/v1/sessions", timeout=QUICK_TIMEOUT,
                        connect_timeout=sl.CONNECT_TIMEOUT)
    items = answer.get("items") if isinstance(answer, dict) else None
    out: list[tuple[str, str]] = []
    for it in items[:300] if isinstance(items, list) else []:
        if not isinstance(it, dict) or "device" in it or it.get("direct") is not False:
            continue
        sid, source = it.get("session"), it.get("source")
        if isinstance(sid, str) and _SESSION.fullmatch(sid):
            out.append((sid, source if isinstance(source, str) and _ID.fullmatch(source)
                        else ""))
    return out


def end(paired: sl.Paired, sid: str, at_once: bool = False) -> bool:
    """A session ended, best effort: whether the server said so (a gone
    one counts). *at_once*: its channel's connection let go there now, not
    after the server's grace, when no other device watches it - this
    computer hands the stream to a connection of its own (a server from
    before ignores it and keeps its grace)."""
    if not _SESSION.fullmatch(sid or ""):
        return False
    try:
        path = f"/api/v1/sessions/{sid}" + ("?at_once=1" if at_once else "")
        sl.request(paired, "DELETE", path, expected=(204, 404),
                   timeout=QUICK_TIMEOUT, connect_timeout=sl.CONNECT_TIMEOUT)
        return True
    except sl.LinkError:
        return False


def counts(paired: sl.Paired, clock: Any = time.monotonic) -> Counts:
    """The server's counts now - stamped as they are asked for, never as
    they come: they know nothing that happened while they were on their way."""
    at = clock()
    return read_counts(sl.request(paired, "GET", "/api/v1/status", timeout=QUICK_TIMEOUT,
                                  connect_timeout=sl.CONNECT_TIMEOUT), at)
