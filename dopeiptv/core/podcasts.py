"""The person's podcasts, kept here and nowhere else, no Qt: the podcasts
subscribed to and each episode's place - how far it got, or played to its
end (providers/podcasts.py reads the feeds; ui/mw_podcasts.py shows them).

Both are a profile's own (core/profiles.OWN_KEYS: ``SUBS_KEY``,
``STATE_KEY``), in the settings files; never synced. The country of Apple's
directory the search asks (``COUNTRY_KEY``: a store's code, "" to follow
the system's country - ``country_for``) is the household's, never synced
either; only a code of ``STORES`` is ever sent (``store_code``). Nothing is kept of an
episode played privately - the window asks privacy.playback_private for
that very playback before it calls ``record`` or ``mark``. Read back as
from outside (a backup, another app's settings): each entry's types checked,
numbers through core/num, text cut, at most ``SUBS_MAX`` podcasts and
``STATE_MAX`` episodes (the oldest let go).
"""

from __future__ import annotations

import time
from typing import Any

from . import num, safe_json

SUBS_KEY = "podcast_subscriptions"
STATE_KEY = "podcast_state"
#: The country picked beside Podcasts' search ("" or none: the system's).
COUNTRY_KEY = "podcast_country"
#: The countries Apple's podcast directory has a store for (ISO 3166-1
#: alpha-2, as its search takes them).
STORES = frozenset("""
AE AF AG AI AL AM AO AR AT AU AZ BA BB BE BF BG BH BJ BM BN BO BR BS BT BW BY BZ CA CD CG CH
CI CL CM CN CO CR CV CY CZ DE DK DM DO DZ EC EE EG ES FI FJ FM FR GA GB GD GE GH GM GR GT
GW GY HK HN HR HU ID IE IL IN IQ IS IT JM JO JP KE KG KH KN KR KW KY KZ LA LB LC LK LR LT
LU LV LY MA MD ME MG MK ML MM MN MO MR MS MT MU MV MW MX MY MZ NA NE NG NI NL NO NP NR NZ
OM PA PE PG PH PK PL PT PW PY QA RO RS RU RW SA SB SC SE SG SI SK SL SN SR ST SV SZ TC TD
TH TJ TM TN TO TR TT TW TZ UA UG US UY UZ VC VE VG VN VU XK YE ZA ZM ZW
""".split())
SUBS_MAX = 300
STATE_MAX = 5000
#: Where a place is kept from, and from how near the end it counts as played.
KEEP_FROM_S = 30
PLAYED_SHARE = 0.95
TEXT_MAX = 300
URL_MAX = 2048


def _text(v: Any, most: int = TEXT_MAX) -> str:
    return " ".join(v[:most * 2].split())[:most] if isinstance(v, str) else ""


def _url(v: Any) -> str:
    s = _text(v, URL_MAX)
    return s if s.lower().startswith(("http://", "https://")) else ""


def store_code(v: Any) -> str:
    """*v* as a country Apple's directory has a store for ("SE"), or ""."""
    code = v.strip().upper() if isinstance(v, str) else ""
    return code if code in STORES else ""


def chosen_country(settings: Any) -> str:
    """The country picked beside the search, or "" (none: the system's)."""
    try:
        return store_code(settings.value(COUNTRY_KEY, ""))
    except Exception:
        return ""


def country_for(chosen: Any, system: Any) -> str:
    """The country the search asks for: the one picked, else the system's
    when Apple has a store there, else "" (nothing sent: Apple's default)."""
    return store_code(chosen) or store_code(system)


def _load(settings: Any, key: str, kind: type) -> Any:
    try:
        raw = settings.value(key, "")
    except Exception:
        return kind()
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 8 * 1024 * 1024:
        return kind()
    try:
        got = safe_json.loads(raw)
    except ValueError:
        return kind()
    return got if isinstance(got, kind) else kind()


class PodcastStore:
    """The subscriptions and the episodes' places, read once and written
    as they change."""

    def __init__(self, settings: Any, clock=time.time) -> None:
        self.settings = settings
        self.clock = clock
        self._subs: list[dict] = []
        for d in _load(settings, SUBS_KEY, list)[:SUBS_MAX]:
            if isinstance(d, dict) and _url(d.get("feed")) and _text(d.get("name")):
                self._subs.append({"feed": _url(d.get("feed")), "name": _text(d.get("name")),
                                   "author": _text(d.get("author")),
                                   "stream_icon": _url(d.get("stream_icon")),
                                   "own": d.get("own") is True})
        self._state: dict[str, list] = {}
        for k, v in list(_load(settings, STATE_KEY, dict).items())[:STATE_MAX]:
            if isinstance(k, str) and k.startswith("podcast:") and len(k) <= 64 \
                    and isinstance(v, list) and len(v) == 4:
                self._state[k] = [num.number(v[0], 0.0, lo=0, hi=1e7),
                                  num.number(v[1], 0.0, lo=0, hi=1e7),
                                  v[2] is True, num.number(v[3], 0.0, lo=0, hi=4e10)]

    # -- subscriptions ---------------------------------------------------------------------

    def subscriptions(self) -> list[dict]:
        return [dict(d) for d in self._subs]

    def is_subscribed(self, feed: str) -> bool:
        return any(d["feed"] == feed for d in self._subs)

    def subscribe(self, row: dict) -> bool:
        """A podcast (its row: feed, name, author, picture, typed or not)
        added, the newest first; False when it is there or is none."""
        feed, name = _url(row.get("feed")), _text(row.get("name"))
        if not feed or not name or self.is_subscribed(feed):
            return False
        self._subs.insert(0, {"feed": feed, "name": name, "author": _text(row.get("author")),
                              "stream_icon": _url(row.get("stream_icon")),
                              "own": row.get("own") is True})
        del self._subs[SUBS_MAX:]
        self._save_subs()
        return True

    def unsubscribe(self, feed: str) -> None:
        before = len(self._subs)
        self._subs = [d for d in self._subs if d["feed"] != feed]
        if len(self._subs) != before:
            self._save_subs()

    def _save_subs(self) -> None:
        self.settings.setValue(SUBS_KEY, json_text(self._subs))

    # -- an episode's place ------------------------------------------------------------------

    def position(self, key: str) -> float:
        """Where to go on from: 0 for none, or once played."""
        got = self._state.get(key)
        return 0.0 if not got or got[2] else float(got[0])

    def progress(self, key: str) -> tuple[float, float, bool]:
        """(position, length, played)."""
        got = self._state.get(key)
        return (float(got[0]), float(got[1]), bool(got[2])) if got else (0.0, 0.0, False)

    def played(self, key: str) -> bool:
        got = self._state.get(key)
        return bool(got and got[2])

    def record(self, key: str, pos: float, length: float) -> None:
        """How far it got: kept past the first KEEP_FROM_S, played from
        PLAYED_SHARE of its length on."""
        if not key.startswith("podcast:") or pos < KEEP_FROM_S:
            return
        if length > 0 and pos >= length * PLAYED_SHARE:
            self.mark(key, True)
            return
        self._put(key, [float(pos), float(max(0.0, length)), False, self.clock()])

    def mark(self, key: str, played: bool) -> None:
        """Played to its end, or not played (its place forgotten)."""
        if not key.startswith("podcast:"):
            return
        if played:
            got = self._state.get(key)
            self._put(key, [0.0, float(got[1]) if got else 0.0, True, self.clock()])
        elif self._state.pop(key, None) is not None:
            self._save_state()

    def forget_places(self, since: float | None) -> int:
        """Forget where the episodes heard since *since* (None: all) got to;
        one played stays marked so, as a film watched does. How many went."""
        gone = [k for k, v in self._state.items()
                if not v[2] and (since is None or v[3] >= since)]
        for k in gone:
            del self._state[k]
        if gone:
            self._save_state()
        return len(gone)

    def _put(self, key: str, value: list) -> None:
        self._state.pop(key, None)
        self._state[key] = value
        while len(self._state) > STATE_MAX:
            self._state.pop(min(self._state, key=lambda k: self._state[k][3]))
        self._save_state()

    def _save_state(self) -> None:
        self.settings.setValue(STATE_KEY, json_text(self._state))


def json_text(obj: Any) -> str:
    import json
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
