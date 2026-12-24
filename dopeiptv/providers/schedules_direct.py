"""Schedules Direct (schedulesdirect.org): a paid, legal programme guide
for North America and more, read through its JSON API (version 20141201,
``BASE``) with the person's own account, and handed to the guide as XMLTV.

Opt-in: nothing here runs unless the person signed in on Settings > Guide
and turned it on for a source (its page's Guide tab: ``SOURCE_OPTION``).
Only then is ``json.schedulesdirect.org`` contacted (docs/FEATURES.md).

The login: its user name and the SHA-1 of its password in hex - what the
API itself asks for (``password_hash``) - kept in the settings files alone
(``USER_KEY``, ``HASH_KEY``; AGENTS.md rule 6), never the password, never
logged (core/log.register_secrets), left out of a backup without a password
(core/backup.LOGIN_SETTINGS) and never synced. The API's token is kept in
memory for the run, at most a day (``_TOKENS``).

Careful with their servers, as their rules ask:
- a token once a day, not a login per request;
- the account's lineups read again only when their ``modified`` changed;
- a schedule asked only for a station's day whose md5 changed
  (``/schedules/md5`` first), a programme only when its md5 changed;
- at most ``STATIONS_PER_ASK`` stations and ``PROGRAMS_PER_ASK`` programmes
  an answer (their limit is 5000), ``DAYS`` days, and nothing at all again
  within ``FRESH_S`` of the last time the guide was read (``SdGuide``);
- an answer that says the service is offline stops there, and after any
  read that failed they are not asked again within ``RETRY_S`` - what was
  read before is the guide meanwhile.

Everything it answers is read as from outside (AGENTS.md rule 5): each
answer within ``RESPONSE_MAX`` (core/_lazy_requests), JSON to a bounded
depth (core/safe_json), every field checked for its type, numbers through
core/num, text one line and cut, ids of their own form, counts bounded
(``STATIONS_MAX``, ``AIRINGS_MAX``, ``PROGRAMS_MAX``); its own cache on disk
read back the same way. The XMLTV it writes holds only escaped text
(``to_xmltv``) and no address of theirs - no logos, so nothing else is
fetched because of it.

No Qt: every call is made on a worker thread.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable
from xml.sax.saxutils import escape, quoteattr

from .. import VERSION
from ..core import num, safe_json
from ..core._lazy_requests import requests
from ..core.log import log

HOST = "json.schedulesdirect.org"
BASE = f"https://{HOST}/20141201"
#: The household's login, in the settings files: the user name and the
#: SHA-1 of the password (hex) - never the password itself.
USER_KEY = "sd_username"
HASH_KEY = "sd_password_sha1"
#: A source's option: its guide gets Schedules Direct's beside its own.
SOURCE_OPTION = "sd_guide"
#: The days of programmes read, today first (their days, UTC).
DAYS = 7
STATIONS_PER_ASK = 100
PROGRAMS_PER_ASK = 500
#: The most read from them, whatever an answer holds.
STATIONS_MAX = 2000
AIRINGS_MAX = 400              # one station's day
PROGRAMS_MAX = 200_000
LINEUPS_MAX = 16
TITLE_MAX = 200
DESC_MAX = 1000
GENRES_MAX = 6
#: Their API asked again no sooner than this after a whole read.
FRESH_S = 12 * 3600
#: A token kept this long at most (theirs last a day).
TOKEN_S = 20 * 3600
#: A token kept at least this long whatever end they give it (a clock here
#: that runs ahead would otherwise sign in again for every request); one
#: they let go sooner is asked again once (``_with_token``).
TOKEN_LEAST_S = 3600
#: After a read of theirs failed - the service offline, the account refused,
#: no answer - they are not asked again for this long in this run: the guide
#: is looked at far more often than that, and a refused login asked again
#: each time locks the account on their side.
RETRY_S = 3600
#: A moment of theirs is read within these (seconds since the epoch).
MOMENT_MAX = 4e10
TIMEOUT = (15, 120)
#: The cache on disk read back no larger than this.
CACHE_MAX = 256 * 1024 * 1024

_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}\Z")
_HEX = re.compile(r"[0-9a-fA-F]{40}\Z")
_MD5 = re.compile(r"[A-Za-z0-9+/=_-]{1,64}\Z")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff￾￿]")

_TOKENS: dict[str, tuple[str, float]] = {}
_TOKEN_LOCK = threading.Lock()
#: Per account (``_token_key``): when a read of theirs last failed, and how.
_FAILED: dict[str, tuple[float, "SdError"]] = {}


class SdError(Exception):
    """Schedules Direct said no, or did not answer: *code* is theirs (0
    for none), the words never hold a login."""

    def __init__(self, words: str, code: int = 0) -> None:
        super().__init__(words)
        self.code = code


class SdLoginError(SdError):
    """The account was refused: its name or password, or it has run out."""


#: Their codes that mean the account itself (docs: 4001-4009, 4100).
_LOGIN_CODES = frozenset((4001, 4002, 4003, 4004, 4005, 4006, 4007, 4008, 4009, 4100))
#: Their code for a service that is offline.
OFFLINE_CODE = 3000


def password_hash(password: str) -> str:
    """The password as their API takes it: SHA-1, lower-case hex. Kept in
    place of the password (their protocol's own, not a scheme of ours)."""
    return hashlib.sha1(str(password).encode("utf-8")).hexdigest()


def is_hash(text: Any) -> bool:
    return isinstance(text, str) and bool(_HEX.match(text))


def text(v: Any, most: int = TITLE_MAX) -> str:
    """Words from them as one line of plain text, cut to *most*."""
    if not isinstance(v, str):
        return ""
    return " ".join(_CONTROL.sub(" ", v[:most * 2]).split())[:most]


def ident(v: Any) -> str:
    """One of their ids (a station's, a programme's, a lineup's) - or ""."""
    s = str(v) if isinstance(v, (str, int)) and not isinstance(v, bool) else ""
    return s if _ID.match(s) else ""


def _dict(v: Any) -> dict:
    return v if isinstance(v, dict) else {}


def _md5(v: Any) -> str:
    return v if isinstance(v, str) and _MD5.match(v) else ""


def _moment(v: Any) -> float | None:
    """Their "2026-12-06T18:00:00Z" as seconds since the epoch."""
    if not isinstance(v, str) or len(v) > 32:
        return None
    try:
        dt = datetime.strptime(v.strip(), "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None
    ts = dt.replace(tzinfo=timezone.utc).timestamp()
    # In range for every platform's clock - and for the cache, which reads
    # it back within the same bounds (a year 9999 could not be written out).
    return ts if 0 < ts < MOMENT_MAX else None


def days_from(now: float, days: int = DAYS) -> list[str]:
    """Their dates to read, today (UTC) first."""
    d0 = datetime.fromtimestamp(now, timezone.utc).date()
    return [(d0 + timedelta(days=i)).isoformat() for i in range(days)]


# -- what their answers say ---------------------------------------------------------------

@dataclass(frozen=True)
class Status:
    online: bool
    expires: str
    lineups: tuple[tuple[str, str], ...]       # (id, modified)


@dataclass(frozen=True)
class Station:
    id: str
    name: str
    callsign: str = ""
    affiliate: str = ""
    numbers: tuple[str, ...] = ()


@dataclass(frozen=True)
class Airing:
    program: str
    start: float
    duration: int
    md5: str = ""
    new: bool = False


@dataclass(frozen=True)
class Program:
    md5: str
    title: str
    subtitle: str = ""
    desc: str = ""
    genres: tuple[str, ...] = ()
    season: int | None = None
    episode: int | None = None
    aired: str = ""                              # first aired, "YYYY-MM-DD"


def _code(obj: Any) -> int:
    if isinstance(obj, dict):
        return num.whole(obj.get("code"), 0, lo=0, hi=99999)
    return 0


def _check(obj: Any) -> Any:
    """An answer that says it failed raised as their code says."""
    code = _code(obj)
    if code:
        words = text(obj.get("message") if isinstance(obj, dict) else "", 160) or f"code {code}"
        if code in _LOGIN_CODES:
            raise SdLoginError(words, code)
        raise SdError(words, code)
    return obj


def read_token(obj: Any, now: float | None = None) -> tuple[str, float]:
    """(token, when it runs out) from /token's answer."""
    _check(obj)
    if not isinstance(obj, dict):
        raise SdError("no token")
    tok = obj.get("token")
    if not isinstance(tok, str) or not re.fullmatch(r"[A-Za-z0-9._-]{8,256}", tok):
        raise SdError("no token")
    ends = num.number(obj.get("tokenExpires"), None, lo=0, hi=4e10)
    now = time.time() if now is None else now
    return tok, ends if ends else now + TOKEN_S


def read_status(obj: Any) -> Status:
    _check(obj)
    if not isinstance(obj, dict):
        raise SdError("no status")
    online = True
    sys_status = obj.get("systemStatus")
    for s in sys_status[:8] if isinstance(sys_status, list) else []:
        if isinstance(s, dict) and text(s.get("status"), 32).lower() not in ("", "online"):
            online = False
    account = _dict(obj.get("account"))
    lineups: list[tuple[str, str]] = []
    rows = obj.get("lineups")
    for row in rows[:LINEUPS_MAX] if isinstance(rows, list) else []:
        if isinstance(row, dict):
            lid = ident(row.get("lineup"))
            if lid and not row.get("isDeleted"):
                lineups.append((lid, text(row.get("modified"), 40)))
    return Status(online, text(account.get("expires"), 40), tuple(lineups))


def read_lineup(obj: Any) -> list[Station]:
    """A lineup's stations, each with the channel numbers its map gives."""
    _check(obj)
    if not isinstance(obj, dict):
        return []
    numbers: dict[str, list[str]] = {}
    mapped = obj.get("map")
    for m in mapped[:STATIONS_MAX * 4] if isinstance(mapped, list) else []:
        if isinstance(m, dict):
            sid = ident(m.get("stationID"))
            ch = text(m.get("channel") or m.get("logicalChannelNumber"), 16)
            if sid and ch and len(numbers.setdefault(sid, [])) < 4:
                numbers[sid].append(ch)
    out: list[Station] = []
    seen: set[str] = set()
    rows = obj.get("stations")
    for s in rows[:STATIONS_MAX] if isinstance(rows, list) else []:
        if not isinstance(s, dict):
            continue
        sid = ident(s.get("stationID"))
        if not sid or sid in seen:
            continue
        seen.add(sid)
        name = text(s.get("name")) or text(s.get("callsign")) or sid
        out.append(Station(sid, name, text(s.get("callsign"), 32), text(s.get("affiliate"), 64),
                           tuple(numbers.get(sid, ()))))
    return out


def read_md5s(obj: Any) -> dict[str, dict[str, str]]:
    """/schedules/md5's answer: {station: {date: md5}}, a day it has none
    for (a code of its own) left out."""
    _check(obj)
    out: dict[str, dict[str, str]] = {}
    if not isinstance(obj, dict):
        return out
    for sid, days in list(obj.items())[:STATIONS_MAX]:
        sid = ident(sid)
        if not sid or not isinstance(days, dict):
            continue
        for day, info in list(days.items())[:62]:
            if isinstance(day, str) and _DATE.match(day) and isinstance(info, dict) \
                    and not _code(info):
                md5 = _md5(info.get("md5"))
                if md5:
                    out.setdefault(sid, {})[day] = md5
    return out


def read_schedules(obj: Any) -> dict[tuple[str, str], tuple[str, list[Airing]]]:
    """/schedules' answer: {(station, date): (md5, airings)}."""
    _check(obj)
    out: dict[tuple[str, str], tuple[str, list[Airing]]] = {}
    for row in obj[:STATIONS_MAX * DAYS] if isinstance(obj, list) else []:
        if not isinstance(row, dict) or _code(row):
            continue
        sid = ident(row.get("stationID"))
        meta = _dict(row.get("metadata"))
        day = meta.get("startDate")
        if not sid or not isinstance(day, str) or not _DATE.match(day):
            continue
        airs: list[Airing] = []
        progs = row.get("programs")
        for p in progs[:AIRINGS_MAX] if isinstance(progs, list) else []:
            if not isinstance(p, dict):
                continue
            pid = ident(p.get("programID"))
            start = _moment(p.get("airDateTime"))
            dur = num.whole(p.get("duration"), 0, lo=0, hi=86400)
            if pid and start is not None and dur > 0:
                airs.append(Airing(pid, start, dur, _md5(p.get("md5")), p.get("new") is True))
        out[(sid, day)] = (_md5(meta.get("md5")), airs)
    return out


def _season_episode(meta: Any) -> tuple[int | None, int | None]:
    for m in meta[:8] if isinstance(meta, list) else []:
        if not isinstance(m, dict):
            continue
        for v in m.values():
            if isinstance(v, dict):
                s = num.whole(v.get("season"), None, lo=0, hi=9999)
                e = num.whole(v.get("episode"), None, lo=0, hi=99999)
                if e is not None:
                    return s, e
    return None, None


def _first_text(value: Any, key: str, most: int) -> str:
    for d in value[:8] if isinstance(value, list) else []:
        if isinstance(d, dict):
            t = text(d.get(key), most)
            if t:
                return t
    return ""


def read_programs(obj: Any) -> dict[str, Program]:
    """/programs' answer: {program id: Program}; one still being made on
    their side (a code of its own) left out, asked again next time."""
    _check(obj)
    out: dict[str, Program] = {}
    for p in obj[:PROGRAMS_PER_ASK * 2] if isinstance(obj, list) else []:
        if not isinstance(p, dict) or _code(p):
            continue
        pid = ident(p.get("programID"))
        md5 = _md5(p.get("md5"))
        title = _first_text(p.get("titles"), "title120", TITLE_MAX)
        if not pid or not md5 or not title:
            continue
        descs = _dict(p.get("descriptions"))
        desc = (_first_text(descs.get("description1000"), "description", DESC_MAX)
                or _first_text(descs.get("description100"), "description", DESC_MAX))
        genres: list[str] = []
        raw = p.get("genres")
        for g in [*(raw[:GENRES_MAX] if isinstance(raw, list) else []), p.get("showType")]:
            g = text(g, 40)
            if g and g not in genres:
                genres.append(g)
        season, episode = _season_episode(p.get("metadata"))
        aired = p.get("originalAirDate")
        out[pid] = Program(md5, title, text(p.get("episodeTitle150"), TITLE_MAX), desc,
                           tuple(genres[:GENRES_MAX]), season, episode,
                           aired if isinstance(aired, str) and _DATE.match(aired) else "")
    return out


# -- XMLTV --------------------------------------------------------------------------------

def channel_id(station_id: str) -> str:
    """A station's guide id - the one the common grabbers write
    (tv_grab_zz_sdjson), so a playlist made for them matches by itself."""
    return f"I{station_id}.json.schedulesdirect.org"


def _x(s: str) -> str:
    return escape(_CONTROL.sub(" ", s))


def _stamp(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y%m%d%H%M%S +0000")


def to_xmltv(stations: Iterable[Station], airings: dict[str, list[Airing]],
             programs: dict[str, Program]) -> bytes:
    """The stations and their airings as an XMLTV guide: each channel's
    names (its name, call sign, numbers), each programme's title, episode
    title, description, categories (its genres and kind), episode number
    and New - escaped, nothing else of theirs."""
    out = ['<?xml version="1.0" encoding="UTF-8"?>\n<tv generator-info-name="dopeIPTV">']
    for st in stations:
        cid = quoteattr(channel_id(st.id))
        names = [st.name, st.callsign, *(f"{n} {st.callsign or st.name}" for n in st.numbers),
                 st.affiliate]
        shown: list[str] = []
        for n in names:
            if n and n not in shown:
                shown.append(n)
        out.append(f"<channel id={cid}>" + "".join(
            f"<display-name>{_x(n)}</display-name>" for n in shown) + "</channel>")
    for st in stations:
        cid = quoteattr(channel_id(st.id))
        for a in airings.get(st.id, ()):
            p = programs.get(a.program)
            if p is None:
                continue
            parts = [f'<programme start="{_stamp(a.start)}" stop="{_stamp(a.start + a.duration)}"'
                     f" channel={cid}><title>{_x(p.title)}</title>"]
            if p.subtitle:
                parts.append(f"<sub-title>{_x(p.subtitle)}</sub-title>")
            if p.desc:
                parts.append(f"<desc>{_x(p.desc)}</desc>")
            parts.extend(f"<category>{_x(g)}</category>" for g in p.genres)
            if p.episode is not None and p.episode > 0:
                season = f"{p.season - 1}" if p.season else ""
                parts.append(f'<episode-num system="xmltv_ns">{season}.{p.episode - 1}.</episode-num>')
            if a.new:
                parts.append("<new/>")
            elif p.aired:
                parts.append(f'<previously-shown start="{p.aired.replace("-", "")}"/>')
            parts.append("</programme>")
            out.append("".join(parts))
    out.append("</tv>\n")
    return "\n".join(out).encode("utf-8")


# -- their API ------------------------------------------------------------------------------

def _token_key(username: str, pw_hash: str) -> str:
    return hashlib.sha256(f"{username}\0{pw_hash}".encode()).hexdigest()


class SdClient:
    """One account's requests, made one at a time, on the app's guarded
    request path (core/_lazy_requests: https, its checks, its ceiling)."""

    def __init__(self, username: str, pw_hash: str, base: str = BASE,
                 clock: Callable[[], float] = time.time) -> None:
        self.username = str(username or "").strip()
        self.pw_hash = str(pw_hash or "").strip().lower()
        self.base = base.rstrip("/")
        self.clock = clock
        if not self.username or not is_hash(self.pw_hash):
            raise SdLoginError("no account")
        # Masked in every log line whatever shape they come in.
        from ..core.log import register_secrets
        register_secrets(self.pw_hash)

    def _ask(self, method: str, path: str, body: Any = None, token: str | None = None) -> Any:
        headers = {"User-Agent": f"dopeIPTV/{VERSION}", "Accept": "application/json",
                   "Accept-Encoding": "gzip, deflate"}
        if token:
            headers["token"] = token
        try:
            r = requests.request(method, self.base + path, headers=headers,
                                 data=None if body is None else json.dumps(body),
                                 timeout=TIMEOUT, allow_redirects=False)
        except requests.RequestException as e:
            raise SdError(f"no answer ({type(e).__name__})") from None
        if r.status_code in (301, 302, 303, 307, 308):
            raise SdError(f"HTTP {r.status_code}")
        try:
            data = r.json()
        except ValueError:
            data = None
        if r.status_code >= 400:
            _check(data)            # their own words when they say any
            raise SdError(f"HTTP {r.status_code}")
        if data is None:
            raise SdError("not JSON")
        return _check(data)

    def token(self, fresh: bool = False) -> str:
        key = _token_key(self.username, self.pw_hash)
        now = self.clock()
        with _TOKEN_LOCK:
            got = _TOKENS.get(key)
            if got and not fresh and got[1] - 600 > now:
                return got[0]
        tok, ends = read_token(self._ask("POST", "/token",
                                         {"username": self.username, "password": self.pw_hash}), now)
        from ..core.log import register_secrets
        register_secrets(tok)
        with _TOKEN_LOCK:
            _TOKENS[key] = (tok, min(max(ends, now + TOKEN_LEAST_S), now + TOKEN_S))
        return tok

    def _with_token(self, method: str, path: str, body: Any = None) -> Any:
        tok = self.token()
        try:
            return self._ask(method, path, body, tok)
        except SdLoginError:
            # A token they let go before its time: one more, once.
            return self._ask(method, path, body, self.token(fresh=True))

    def status(self) -> Status:
        got = read_status(self._with_token("GET", "/status"))
        # They answer this account again (Sign in asks this): a read that
        # failed before is tried again at the next look.
        with _TOKEN_LOCK:
            _FAILED.pop(_token_key(self.username, self.pw_hash), None)
        return got

    def lineup(self, lineup_id: str) -> list[Station]:
        lid = ident(lineup_id)
        if not lid:
            return []
        return read_lineup(self._with_token("GET", f"/lineups/{lid}"))

    def md5s(self, stations: list[str], dates: list[str]) -> dict[str, dict[str, str]]:
        return read_md5s(self._with_token("POST", "/schedules/md5",
                                          [{"stationID": s, "date": dates} for s in stations]))

    def schedules(self, wanted: dict[str, list[str]]) -> dict[tuple[str, str], tuple[str, list[Airing]]]:
        return read_schedules(self._with_token("POST", "/schedules",
                                               [{"stationID": s, "date": d} for s, d in wanted.items()]))

    def programs(self, ids: list[str]) -> dict[str, Program]:
        return read_programs(self._with_token("POST", "/programs", ids))


# -- the cache on disk and the guide ----------------------------------------------------------

def cache_dir() -> Path:
    """Beside the guides' copies (providers/epg.py's cache folder)."""
    from .epg import _epg_cache_dir
    return _epg_cache_dir() / "schedules-direct"


@dataclass
class Cache:
    """What was read from them, to ask again only what changed: the
    account it is of (a hash of it), the lineups (modified, stations), each
    station's days (md5, airings) and the programmes (md5 and what they
    say)."""
    account: str = ""
    fetched: float = 0.0
    lineups: dict[str, tuple[str, list[Station]]] = field(default_factory=dict)
    days: dict[str, dict[str, tuple[str, list[Airing]]]] = field(default_factory=dict)
    programs: dict[str, Program] = field(default_factory=dict)

    def to_json(self) -> bytes:
        doc = {
            "v": 1, "account": self.account, "fetched": self.fetched,
            "lineups": {lid: [mod, [[s.id, s.name, s.callsign, s.affiliate, list(s.numbers)]
                                    for s in sts]]
                        for lid, (mod, sts) in self.lineups.items()},
            "days": {sid: {d: [md5, [[a.program, a.start, a.duration, a.md5, a.new] for a in airs]]
                           for d, (md5, airs) in days.items()}
                     for sid, days in self.days.items()},
            "programs": {pid: [p.md5, p.title, p.subtitle, p.desc, list(p.genres), p.season,
                               p.episode, p.aired] for pid, p in self.programs.items()},
        }
        return gzip.compress(json.dumps(doc, separators=(",", ":")).encode("utf-8"), 5)

    @classmethod
    def from_json(cls, data: bytes) -> "Cache":
        """The cache read back as from outside: anything that is not as it
        was written is left out; a file that is no cache an empty one."""
        try:
            if data[:2] == b"\x1f\x8b":
                data = gzip.GzipFile(fileobj=io.BytesIO(data)).read(CACHE_MAX + 1)
            if len(data) > CACHE_MAX:
                return cls()
            doc = safe_json.loads(data)
        except (OSError, EOFError, ValueError):
            return cls()
        if not isinstance(doc, dict) or doc.get("v") != 1:
            return cls()
        c = cls(account=text(doc.get("account"), 64),
                fetched=num.number(doc.get("fetched"), 0.0, lo=0, hi=4e10))
        lineups = _dict(doc.get("lineups"))
        for lid, v in list(lineups.items())[:LINEUPS_MAX]:
            if ident(lid) and isinstance(v, list) and len(v) == 2 and isinstance(v[1], list):
                sts = []
                for s in v[1][:STATIONS_MAX]:
                    if isinstance(s, list) and len(s) == 5 and ident(s[0]):
                        nums = tuple(text(n, 16) for n in (s[4] if isinstance(s[4], list) else [])[:4])
                        sts.append(Station(ident(s[0]), text(s[1]) or ident(s[0]), text(s[2], 32),
                                           text(s[3], 64), tuple(n for n in nums if n)))
                c.lineups[ident(lid)] = (text(v[0], 40), sts)
        days = _dict(doc.get("days"))
        for sid, per in list(days.items())[:STATIONS_MAX]:
            if not ident(sid) or not isinstance(per, dict):
                continue
            for d, v in list(per.items())[:62]:
                if not (isinstance(d, str) and _DATE.match(d) and isinstance(v, list) and len(v) == 2
                        and isinstance(v[1], list)):
                    continue
                airs = []
                for a in v[1][:AIRINGS_MAX]:
                    if isinstance(a, list) and len(a) == 5 and ident(a[0]):
                        start = num.number(a[1], None, lo=0, hi=MOMENT_MAX)
                        dur = num.whole(a[2], 0, lo=0, hi=86400)
                        if start is not None and dur > 0:
                            airs.append(Airing(ident(a[0]), start, dur, _md5(a[3]), a[4] is True))
                c.days.setdefault(ident(sid), {})[d] = (_md5(v[0]), airs)
        progs = _dict(doc.get("programs"))
        for pid, v in list(progs.items())[:PROGRAMS_MAX]:
            if ident(pid) and isinstance(v, list) and len(v) == 8 and text(v[1]):
                genres = tuple(g for g in (text(x, 40) for x in (v[4] if isinstance(v[4], list) else [])
                                           [:GENRES_MAX]) if g)
                aired = v[7] if isinstance(v[7], str) and _DATE.match(v[7]) else ""
                c.programs[ident(pid)] = Program(
                    _md5(v[0]), text(v[1]), text(v[2]), text(v[3], DESC_MAX), genres,
                    num.whole(v[5], None, lo=0, hi=9999), num.whole(v[6], None, lo=0, hi=99999),
                    aired)
        return c

    def stations(self) -> list[Station]:
        out: list[Station] = []
        seen: set[str] = set()
        for _mod, sts in self.lineups.values():
            for s in sts:
                if s.id not in seen and len(out) < STATIONS_MAX:
                    seen.add(s.id)
                    out.append(s)
        return out


def _chunks(items: list, size: int) -> Iterable[list]:
    for i in range(0, len(items), size):
        yield items[i:i + size]


_LOCK = threading.Lock()


class SdGuide:
    """Schedules Direct's guide as XMLTV for one account: read from their
    API only where something changed, kept on disk between runs. One read at
    a time in the whole app (the window's guide and the server's)."""

    def __init__(self, username: str, pw_hash: str, folder: Path | None = None,
                 client: SdClient | None = None, clock: Callable[[], float] = time.time) -> None:
        self.client = client or SdClient(username, pw_hash, clock=clock)
        self.folder = folder or cache_dir()
        self.clock = clock
        self.account = hashlib.sha256(f"sd\0{username}".encode()).hexdigest()[:32]
        self._key = _token_key(str(username or "").strip(), str(pw_hash or "").strip().lower())

    @property
    def path(self) -> Path:
        return self.folder / "cache.json.gz"

    def _load(self) -> Cache:
        try:
            if self.path.stat().st_size > CACHE_MAX:
                return Cache()
            data = self.path.read_bytes()
        except OSError:
            return Cache()
        c = Cache.from_json(data)
        return c if c.account == self.account else Cache()

    def _save(self, cache: Cache) -> None:
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".part")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(cache.to_json())
            os.replace(tmp, self.path)
        except OSError as e:
            log.info("Schedules Direct: the cache was not kept (%s)", type(e).__name__)

    def xmltv(self, progress: Callable[[int], None] | None = None) -> bytes:
        """The guide as XMLTV: from the cache while it is fresh, else read
        again where their md5s say something changed. A read that failed is
        not tried again within RETRY_S; what the cache holds is the guide
        meanwhile, and with nothing in it the failure is raised."""
        with _LOCK:
            cache = self._load()
            now = self.clock()
            # A cache from a clock that ran ahead is not fresh for ever.
            if not cache.fetched or not 0 <= now - cache.fetched < FRESH_S:
                with _TOKEN_LOCK:
                    failed = _FAILED.get(self._key)
                error = failed[1] if failed and 0 <= now - failed[0] < RETRY_S else None
                if error is None:
                    try:
                        cache = self._refresh(cache, now, progress)
                    except SdError as e:
                        with _TOKEN_LOCK:
                            _FAILED[self._key] = (now, e)
                        error = e
                    else:
                        self._save(cache)
                if error is not None:
                    if not cache.stations():
                        raise error
                    log.info("Schedules Direct: not read again (code %d); the guide from before "
                             "shown", error.code)
            airings = {sid: sorted((a for d in sorted(days) for a in days[d][1]),
                                   key=lambda a: a.start)
                       for sid, days in cache.days.items()}
            return to_xmltv(cache.stations(), airings, cache.programs)

    def _refresh(self, cache: Cache, now: float,
                 progress: Callable[[int], None] | None) -> Cache:
        def say(pct: int) -> None:
            if progress is not None:
                progress(pct)
        status = self.client.status()
        if not status.online:
            raise SdError("the service is offline", OFFLINE_CODE)
        say(5)
        new = Cache(account=self.account, fetched=now)
        for lid, mod in status.lineups:
            had = cache.lineups.get(lid)
            if had is not None and mod and had[0] == mod:
                new.lineups[lid] = had
            else:
                new.lineups[lid] = (mod, self.client.lineup(lid))
        stations = [s.id for s in new.stations()]
        dates = days_from(now)
        say(15)
        changed: dict[str, list[str]] = {}
        for part in _chunks(stations, STATIONS_PER_ASK):
            md5s = self.client.md5s(part, dates)
            for sid in part:
                for d in dates:
                    md5 = md5s.get(sid, {}).get(d)
                    had_day = cache.days.get(sid, {}).get(d)
                    if had_day is not None and md5 and had_day[0] == md5:
                        new.days.setdefault(sid, {})[d] = had_day
                    elif md5:
                        changed.setdefault(sid, []).append(d)
        say(30)
        todo = list(changed.items())
        for i, part in enumerate(_chunks(todo, STATIONS_PER_ASK)):
            got = self.client.schedules(dict(part))
            for (sid, d), day in got.items():
                if sid in changed and d in changed[sid]:
                    new.days.setdefault(sid, {})[d] = day
            say(min(70, 30 + 40 * (i + 1) * STATIONS_PER_ASK // max(1, len(todo))))
        # A day they are still making on their side is the one from before
        # until it comes (its md5 the old one, so it is asked again).
        for sid in stations:
            for d in dates:
                had_day = cache.days.get(sid, {}).get(d)
                if had_day is not None and d not in new.days.get(sid, {}):
                    new.days.setdefault(sid, {})[d] = had_day
        wanted: dict[str, str] = {}
        for days in new.days.values():
            for _md5_day, airs in days.values():
                for a in airs:
                    if len(wanted) < PROGRAMS_MAX:
                        wanted.setdefault(a.program, a.md5)
        for pid in wanted:
            had_p = cache.programs.get(pid)
            if had_p is not None and (not wanted[pid] or had_p.md5 == wanted[pid]):
                new.programs[pid] = had_p
        ask = [pid for pid in wanted if pid not in new.programs]
        for i, part in enumerate(_chunks(ask, PROGRAMS_PER_ASK)):
            new.programs.update(self.client.programs(part))
            say(min(99, 70 + 29 * (i + 1) * PROGRAMS_PER_ASK // max(1, len(ask))))
        for pid in ask:                 # a programme likewise
            if pid not in new.programs and pid in cache.programs:
                new.programs[pid] = cache.programs[pid]
        log.info("Schedules Direct: %d stations, %d days asked again, %d programmes asked",
                 len(stations), sum(len(v) for v in changed.values()), len(ask))
        return new


def account_of(settings: Any) -> tuple[str, str] | None:
    """The household's login (user name, the password's hash), or None."""
    try:
        user = str(settings.value(USER_KEY, "") or "").strip()
        pw = str(settings.value(HASH_KEY, "") or "").strip().lower()
    except Exception:
        return None
    return (user, pw) if user and is_hash(pw) else None


def wanted(pl: dict | None) -> bool:
    """Whether a source's guide gets Schedules Direct's beside its own."""
    opts = (pl or {}).get("options") if isinstance(pl, dict) else None
    return isinstance(opts, dict) and str(opts.get(SOURCE_OPTION) or "").lower() == "true"


def guide_part(pl: dict | None, settings: Any) -> Callable[[Callable[[int], None] | None], bytes] | None:
    """What a source's guide adds to its own (providers/epg.XmltvGuide's
    *extra*): Schedules Direct's XMLTV, for a source it is turned on for
    with an account signed in - else None, and nothing is ever asked."""
    if not wanted(pl):
        return None
    acct = account_of(settings)
    if acct is None:
        return None
    user, pw = acct

    def fetch(progress: Callable[[int], None] | None = None) -> bytes:
        return SdGuide(user, pw).xmltv(progress)
    return fetch
