"""Series recordings: every upcoming airing of a programme, recorded - or
a reminder set for it.

A rule is a title - the exact title, or a word the title contains - on one
channel or on any channel of the source, and what to do with each airing:
record it (``RECORD``, what every rule did before there was a choice) or
remind (``REMIND``). The window looks through the guide with
``find_airings`` when the guide is (re)loaded and every so often, and
``plan`` turns what was found into recordings to schedule: the next
``DAYS`` days, the padding from Settings > Recording, nothing on a channel
already being recorded then, nothing a rule scheduled before (a recording
the user cancelled stays cancelled), and one recording when the same
programme airs at the same time on two channels. ``remind_plan`` does the
same for reminders - at the programme's own start, never padded: none set
twice, one the user removed not set again, one for a programme on two
channels at once - and ``remind_retimed`` moves a rule's reminder with its
programme when the guide moves it.

A rule may ask for new episodes only (``new_only``, off for a rule from
before there was a choice): ``only_new`` leaves out an airing the guide
marks as shown before (``<previously-shown/>``), one whose season and
episode the rule has already - recorded (``SeriesRuleStore.episodes``, a
recording of it scheduled, running or done), reminded of, or a recording
on the disk of that programme's episode (core/recording.episodes_on_disk) -
and a second airing of an episode the same look found twice. An airing
the guide gives no episode is new unless it says it was shown before.

A box that records by itself (an Enigma2 box's AutoTimer, after a
simulate, and its timers) hands ``plan`` what it will record (*box*): an
airing the box records is left to it - the box records even while the
computer is off - said in ``left_out`` (``BOX``), and ``left_to_box``
finds the recordings a rule scheduled before the box took them on.

Pure logic and the store the rules live in; nothing here starts a recorder.
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any, Callable, Iterable, Protocol

from . import rec_priority
from .num import number, whole
from .stores import stored_now

#: How far ahead the guide is looked through.
DAYS = 7
#: Upcoming recordings one rule keeps scheduled at a time - a keyword on
#: every channel could otherwise fill the list with hundreds.
MAX_PER_RULE = 25
#: An airing that starts sooner than this is left alone: it is on already,
#: or about to be, and a recording that would start at once opens a
#: connection of its own without asking.
LEAD_S = 60
#: How long a scheduled airing is remembered after its programme ended.
TAKEN_KEEP_S = 2 * 86400
#: Recordings a keyword rule on any channel keeps going at one time: a word
#: like "news" airs on many channels at once, each a connection of its own.
MAX_AT_ONCE = 2
#: How far a programme the guide moved may have gone for its recording to
#: follow it, when the new time no longer overlaps the old one.
MOVED_MAX_S = 12 * 3600
#: The episodes a rule remembers having (its "only new episodes"), the
#: newest kept.
EPISODES_KEPT = 500

PAD_BEFORE_KEY = "rec_pad_before_min"
PAD_AFTER_KEY = "rec_pad_after_min"
PAD_BEFORE_MAX = 30
PAD_AFTER_MAX = 120

EXACT = "title"
WORD = "word"
THIS = "channel"
ANY = "any"
RECORD = "record"
REMIND = "remind"

# Channel fields kept in a rule, enough to find the channel's guide and
# stream again without the whole line-up.
_CH_FIELDS = ("stream_id", "name", "epg_channel_id", "stream_icon", "num")
_JOB_LIVE = ("scheduled", "recording")


class Settings(Protocol):
    def value(self, key: str, default: Any = None) -> Any: ...

    def setValue(self, key: str, value: Any) -> None: ...  # noqa: N802 - Qt's name


def norm(text: object) -> str:
    """A title as it is compared: case and spacing do not count."""
    return " ".join(str(text or "").split()).casefold()


def _minutes(settings: Settings, key: str, most: int) -> int:
    n = whole(settings.value(key, 0) or 0, 0)
    return max(0, min(most, n))


def padding(settings: Settings) -> tuple[int, int]:
    """(minutes before, minutes after) a programme recorded from the guide,
    as Settings > Recording has them; 0 and 0 unless the user set them."""
    return (_minutes(settings, PAD_BEFORE_KEY, PAD_BEFORE_MAX),
            _minutes(settings, PAD_AFTER_KEY, PAD_AFTER_MAX))


def padded(start: float, stop: float, before_min: int, after_min: int,
           now: float) -> tuple[float, float]:
    """The recording's window for a programme from *start* to *stop*: the
    padding on either side, and never starting before *now*."""
    return max(now, start - before_min * 60), stop + after_min * 60


def stream_key(channel: dict | None) -> str:
    """A channel's id in its source ("" without one)."""
    sid = (channel or {}).get("stream_id")
    return "" if sid is None or sid == "" else str(sid)


def make_rule(text: str, kind: str = EXACT,
              channel: dict | None = None,
              action: str = RECORD, new_only: bool = False,
              try_another: bool = False) -> dict | None:
    """A new rule: *text* as an exact title or (WORD) a word in the title,
    on *channel* only or, without one, on any channel; each airing recorded
    or (REMIND) reminded of - with *new_only*, only new episodes
    (``only_new``). None for no text."""
    text = " ".join(str(text or "").split())
    if not text or kind not in (EXACT, WORD) or action not in (RECORD, REMIND):
        return None
    rule: dict[str, Any] = {"id": uuid.uuid4().hex[:10], "kind": kind,
                            "text": text, "scope": ANY, "action": action,
                            "created": int(time.time())}
    if type(try_another) is not bool or try_another and (action != RECORD or new_only is not True):
        return None
    if new_only:
        rule["new_only"] = True
    if try_another:
        rule["try_another"] = True
    if channel is not None and stream_key(channel):
        rule["scope"] = THIS
        rule["channel"] = {k: channel[k] for k in _CH_FIELDS
                           if channel.get(k) not in (None, "")}
    return rule


def rule_key(rule: dict) -> str:
    """The channel a rule is for ("" for any channel)."""
    if rule.get("scope") != THIS:
        return ""
    return stream_key(rule.get("channel"))


def action(rule: dict | None) -> str:
    """What a rule does with an airing: REMIND, or RECORD (a rule from
    before there was a choice records)."""
    return REMIND if (rule or {}).get("action") == REMIND else RECORD


def new_only(rule: dict | None) -> bool:
    """Whether a rule asks for new episodes only (a rule from before there
    was a choice: no)."""
    return (rule or {}).get("new_only") is True


def try_another(rule: dict | None) -> bool:
    """Only explicit consent on a recording rule for new episodes."""
    return new_only(rule) and action(rule) == RECORD and (rule or {}).get("try_another") is True


def episode_key(entry: dict) -> str:
    """A guide entry's episode as a key to compare - "2:5", "2:5:1" for its
    first part of more, ":12" without a season (providers/epg_meta.Meta.code)
    - "" for none."""
    def num(key: str) -> int | None:
        v = entry.get(key) if isinstance(entry, dict) else None
        return v if isinstance(v, int) and not isinstance(v, bool) and 0 < v < 100_000 else None
    episode = num("episode")
    if episode is None:
        return ""
    season, part, parts = num("season"), num("part"), num("parts")
    out = f"{'' if season is None else season}:{episode}"
    if part is not None and (parts or 0) > 1:
        out += f":{part}"
    return out


def of_action(rules: Iterable[dict], what: str) -> set[str]:
    """The ids of the rules that do *what*."""
    return {str(r["id"]) for r in rules if r.get("id") and action(r) == what}


def taken_for(taken: Iterable[dict], rule_ids: set[str],
              legacy: bool = False) -> list[dict]:
    """What the rules *rule_ids* scheduled before - and, with *legacy*,
    what was kept without a rule (before reminders, every entry was a
    recording's)."""
    return [t for t in taken if isinstance(t, dict)
            and (str(t.get("rule") or "") in rule_ids
                 or (legacy and not t.get("rule")))]


def matches(rule: dict, title: str) -> bool:
    t, want = norm(title), norm(rule.get("text"))
    if not want:
        return False
    return t == want if rule.get("kind") == EXACT else want in t


def _valid(rule: object) -> bool:
    return (isinstance(rule, dict) and bool(rule.get("id"))
            and rule.get("kind") in (EXACT, WORD) and bool(norm(rule.get("text")))
            and rule.get("action", RECORD) in (RECORD, REMIND)
            and rule.get("new_only", False) in (True, False)
            and (rule.get("try_another", False) is False or try_another(rule))
            and (rule.get("scope") == ANY
                 or (rule.get("scope") == THIS and bool(rule_key(rule)))))


class Matcher:
    """The ids of the rules a title matches, worked out once per title: a
    guide repeats the same titles day after day and channel after channel."""

    def __init__(self, rules: Iterable[dict]) -> None:
        self._rules = [(str(r["id"]), r.get("kind"), norm(r.get("text")))
                       for r in rules]
        self._seen: dict[str, tuple[str, ...]] = {}

    def __call__(self, title: str) -> tuple[str, ...]:
        hit = self._seen.get(title)
        if hit is None:
            t = norm(title)
            hit = tuple(rid for rid, kind, want in self._rules
                        if want and (t == want if kind == EXACT else want in t))
            self._seen[title] = hit
        return hit


@dataclass
class Airing:
    """A programme a rule asks for: on which channel, when."""
    rule: str
    channel: dict
    key: str
    title: str
    start: float
    stop: float
    url: str = ""
    #: The source (playlist id) the channel is in ("" not known): one
    #: stream id names different channels in two sources.
    source: str = ""
    #: Its episode as the guide says it (episode_key; "" none), and whether
    #: the guide says it was shown before.
    episode: str = ""
    repeat: bool = False
    # Extra evidence for substituting one airing of an episode for another.
    # None rules out a substitution even if the episode numbers match.
    detail: tuple | None = ()


def episode_detail(entry: dict) -> tuple | None:
    """A title alone, a bare episode number and a league name are unsafe."""
    from . import genres
    genre = genres.genre_of_entry(entry)
    sub = norm(entry.get("subtitle"))
    pid = entry.get("programme_id")
    if pid is not None and type(pid) not in (str, int):
        return None
    programme = str(pid or "").strip()
    if genre == genres.SPORT and not (sub and programme):
        return None
    if entry.get("part") is not None or entry.get("parts") is not None:
        part, parts = entry.get("part"), entry.get("parts")
        if type(part) is not int or type(parts) is not int or not 1 <= part <= parts < 100_000:
            return None
    return (genre, sub, programme, entry.get("part"), entry.get("parts"))


@dataclass
class Plan:
    """An airing to schedule, and the recording's window (padding in)."""
    airing: Airing
    start: float
    stop: float


#: The guide's entries for a channel overlapping a window; the last
#: argument tells the titles worth an entry (XmltvGuide.programmes_in).
Programmes = Callable[[dict, float, float, Callable[[str], Any]],
                      Iterable[dict]]


def rule_channels(rules: Iterable[dict]) -> list[dict]:
    """The channels the one-channel rules are for, as the rules keep them."""
    out, seen = [], set()
    for r in rules:
        key = rule_key(r)
        if key and key not in seen:
            seen.add(key)
            out.append(dict(r.get("channel") or {}))
    return out


def find_airings(rules: list[dict], channels: Iterable[dict],
                 programmes: Programmes, now: float, days: int = DAYS,
                 per_rule: int = 2 * MAX_PER_RULE,
                 shift: float = 0.0, source: str = "") -> list[Airing]:
    """Every airing in the next *days* days that a rule asks for, soonest
    first, at most *per_rule* for one rule. A channel listed twice in the
    line-up counts once; an airing two rules want goes to the first - of
    each action: a recording rule and a reminder rule both get it.
    *shift*: seconds the guide's times are off the clock (the guide offset
    in Settings) - the airings come back in clock time. *source*: the id
    of the source the channels are in, kept with each airing."""
    rules = [r for r in rules if _valid(r)]
    if not rules:
        return []
    match = Matcher(rules)
    acts = {str(r["id"]): action(r) for r in rules}
    lo, hi = now + LEAD_S, now + days * 86400
    out: list[Airing] = []
    seen: set[tuple[str, float, str]] = set()
    for ch in channels:
        key = stream_key(ch)
        if not key:
            continue
        here = {str(r["id"]) for r in rules
                if r.get("scope") == ANY or rule_key(r) == key}
        if not here:
            continue
        for p in programmes(ch, lo - shift, hi - shift, match):
            try:
                start, stop = number(p["start_timestamp"]), number(p["stop_timestamp"])
            except (KeyError, TypeError):
                continue
            if start is None or stop is None:
                continue
            start, stop = start + shift, stop + shift
            if start < lo or start >= hi or stop <= start:
                continue
            title = str(p.get("title") or "")
            for rid in match(title):
                what = acts.get(rid, RECORD)
                if rid not in here or (key, start, what) in seen:
                    continue
                seen.add((key, start, what))
                out.append(Airing(rid, ch, key, title, start, stop,
                                  source=str(source or ""), episode=episode_key(p),
                                  repeat=p.get("repeat") is True, detail=episode_detail(p)))
    out.sort(key=lambda a: (a.start, a.key))
    kept: list[Airing] = []
    count: dict[str, int] = {}
    for a in out:
        if count.get(a.rule, 0) < per_rule:
            count[a.rule] = count.get(a.rule, 0) + 1
            kept.append(a)
    return kept


def _history_key(rule: dict | None, title: object, episode: str) -> str:
    """A keyword recording can cover several series with the same episode
    numbers. Keep the existing 16-character store limit and leave the
    episode on the job itself readable."""
    if not episode or not rule or rule.get("kind") != WORD or action(rule) != RECORD:
        return episode
    name = norm(title)
    if not name:
        return episode
    return hashlib.sha256(json.dumps((name, episode)).encode()).hexdigest()[:16]


def only_new(airings: Iterable[Airing], rules: Iterable[dict],
             had: dict[str, set[str]] | None = None,
             on_disk: set[tuple[str, str]] | None = None,
             left_out: list[Airing] | None = None) -> list[Airing]:
    """*airings* without what a rule that asks for new episodes only does
    not want (see the module's docstring): one the guide says was shown
    before, one whose episode the rule *had* (rule id -> episode keys), one
    of a programme and episode recorded on the disk (*on_disk*: norm'd
    title, episode key), and a later airing of an episode kept already.
    What another rule found comes through as it is; what was left out is
    said in *left_out*."""
    wanted = {str(r["id"]): r for r in rules if isinstance(r, dict) and r.get("id") and new_only(r)}
    had = had or {}
    on_disk = on_disk or set()
    out: list[Airing] = []
    kept: set[tuple[str, str]] = set()
    for a in sorted(airings, key=lambda a: (a.start, a.key)):
        if a.rule not in wanted:
            out.append(a)
            continue
        ep = a.episode
        key = _history_key(wanted[a.rule], a.title, ep)
        history = had.get(a.rule, ())
        # Older keyword history contains only the number. Honour it until
        # it expires so an upgrade cannot book a recorded episode again.
        if (a.repeat or (ep and (ep in history or key in history or (a.rule, key) in kept
                                 or (norm(a.title), ep) in on_disk))):
            if left_out is not None:
                left_out.append(a)
            continue
        if ep:
            kept.add((a.rule, key))
        out.append(a)
    return out


def episodes_of_jobs(jobs: Iterable[dict],
                     statuses: tuple[str, ...] = ("scheduled", "recording", "done"),
                     *, rules: Iterable[dict] = ()
                     ) -> dict[str, set[str]]:
    """The episodes the rules' recordings in *jobs* are of (rule id ->
    episode keys) - those of *statuses*: one that failed or was cancelled
    is not had."""
    by_id = {str(r["id"]): r for r in rules}
    out: dict[str, set[str]] = {}
    for j in jobs:
        if not isinstance(j, dict) or not j.get("rule"):
            continue
        # A writer still draining counts against duplicate bookings, but
        # cannot enter the rule's permanent memory until it succeeds.
        status = j.get("status")
        if status == "done" and j.get("_validating"):
            status = "recording"
        if status in statuses and isinstance(j.get("episode"), str) and j["episode"]:
            rid = str(j["rule"])
            out.setdefault(rid, set()).add(_history_key(by_id.get(rid), j.get("title"), j["episode"]))
    return out


@dataclass
class _Window:
    """A recording already there - or one a rule made before - as the
    planner sees it: its channel, its programme's times, its title."""
    key: str
    url: str
    start: float
    stop: float
    rec_start: float
    rec_stop: float
    title: str
    fixed: bool = True
    plan: Plan | None = None
    source: str = ""
    rule: str = ""
    #: Its recording's priority (core/rec_priority.py).
    priority: int = 0
    active_job: dict | None = field(default=None, repr=False, compare=False)
    archive: bool = False

    def holds_connection(self, source: str, level: int, check_active: bool, start: float) -> bool:
        if self.priority >= level:
            return True
        if not check_active:
            return False
        if self.active_job is None:
            # Priority decides simultaneous starts. An earlier booking on
            # another source of this account cannot yield once it starts.
            return self.source != source and self.rec_start < start
        # A lower priority alone cannot displace a manual recording, a
        # different recorder's job or another source on the same account.
        due = {"source": source, rec_priority.KEY: level}
        return rec_priority.victim((self.active_job,), due) is None


def _num(v: Any, default: float) -> float:
    return number(v, default)


def _job_window(job: dict) -> _Window:
    rec_start = _num(job.get("start"), 0.0)
    rec_stop = _num(job.get("stop"), float("inf"))
    return _Window(str(job.get("stream_key") or ""), str(job.get("url") or ""),
                   _num(job.get("prog_start"), rec_start),
                   _num(job.get("prog_stop"), rec_stop),
                   rec_start, rec_stop, norm(job.get("title")),
                   source=str(job.get("source") or ""),
                   rule=str(job.get("rule") or ""), priority=rec_priority.of(job),
                   active_job=job if job.get("status") == "recording" else None,
                   archive=isinstance(job.get("url_later"), dict) and "archive" in job["url_later"])


def _taken_window(t: dict) -> _Window:
    start, stop = _num(t.get("start"), 0.0), _num(t.get("stop"), 0.0)
    return _Window(str(t.get("key") or ""), "", start, stop, start, stop,
                   str(t.get("title") or ""))


def _same_source(a: str, b: str) -> bool:
    """Two sources the same, or one not known (a recording from before
    sources were kept with them)."""
    return not a or not b or a == b


def _same_channel(a: Airing, w: _Window) -> bool:
    """The same channel: its stream id in the same source, or the same
    address. A recording's list spans every source, where one stream id
    names a different channel in each."""
    return bool((a.key and w.key and a.key == w.key
                 and _same_source(a.source, w.source))
                or (a.url and w.url and a.url == w.url))


def _row(w: _Window) -> tuple[str, str]:
    """The channel a window is on, as _meet groups them."""
    return (w.source, w.key) if w.key else ("", w.url)


def _mostly_overlap(a: Airing, w: _Window) -> bool:
    """Whether *w* covers at least half of the shorter of the two."""
    shared = min(a.stop, w.stop) - max(a.start, w.start)
    if shared <= 0:
        return a.start == w.start
    return shared * 2 >= min(a.stop - a.start, w.stop - w.start)


def _covered(a: Airing, windows: Iterable[_Window]) -> bool:
    """Recorded already: the same channel at much the same time, or the
    same programme at the same time on another channel."""
    title = norm(a.title)
    for w in windows:
        if not _mostly_overlap(a, w):
            continue
        if _same_channel(a, w) or (title and w.title == title):
            return True
    return False


def _meet(windows: list[_Window]) -> None:
    """Back-to-back recordings on one channel do not overlap for their
    padding (that took a second connection for the minutes they shared):
    two new ones meet halfway between their programmes, a new one next to
    one already there ends where it starts, or starts where it ends."""
    for ch in {_row(w) for w in windows}:
        row = sorted((w for w in windows if _row(w) == ch),
                     key=lambda w: w.start)
        for a, b in pairwise(row):
            if a.stop > b.start or a.rec_stop <= b.rec_start:
                continue                   # not one after the other
            if a.fixed and b.fixed:
                continue
            if not a.fixed and not b.fixed:
                mid = (a.stop + b.start) / 2
                a.rec_stop = max(a.stop, min(a.rec_stop, mid))
                b.rec_start = min(b.start, max(b.rec_start, mid))
            elif b.fixed:
                a.rec_stop = max(a.stop, min(a.rec_stop, b.rec_start))
            else:
                b.rec_start = min(b.start, max(b.rec_start, a.rec_stop))
    for w in windows:
        if w.plan is not None:
            w.plan.start, w.plan.stop = w.rec_start, w.rec_stop


def _at_once(windows: Iterable[_Window], start: float, stop: float,
             padded_for: Airing | None = None) -> int:
    """The most of *windows* (their programmes) on at one moment between
    *start* and *stop*; one ending as another starts is not two at once."""
    edges: list[tuple[float, int]] = []
    for w in windows:
        if w.archive:
            # Its airing still prevents a duplicate, but the connection
            # belongs to the later archive reservation, even without padding.
            s, e = max(w.rec_start, start), min(w.rec_stop, stop)
        elif padded_for is not None:
            # _meet trims new padding but never moves a fixed recording.
            # Its margin may extend into the next (or previous) programme.
            row = ((padded_for.source, padded_for.key) if padded_for.key else ("", padded_for.url))
            if (_row(w) == row and (w.stop <= padded_for.start or w.start >= padded_for.stop)
                    and (not w.fixed or w.rec_stop <= padded_for.start or w.rec_start >= padded_for.stop)):
                continue
            s, e = max(w.rec_start, start), min(w.rec_stop, stop)
        else:
            s, e = max(w.start, start), min(w.stop, stop)
        if e > s:
            edges += [(s, 1), (e, -1)]
    most = n = 0
    for _t, step in sorted(edges):
        n += step
        most = max(most, n)
    return most


#: Why plan() left an airing out (the left_out list).
AT_ONCE = "at once"
CONNECTIONS = "connections"
BOX = "box"


def _box_window(b: dict) -> _Window:
    """What the box records (key, start, stop, title, source), padding in."""
    start, stop = _num(b.get("start"), 0.0), _num(b.get("stop"), 0.0)
    return _Window(str(b.get("key") or ""), "", start, stop, start, stop,
                   norm(b.get("title")), source=str(b.get("source") or ""))


def _box_has(a: Airing, boxed: Iterable[_Window]) -> bool:
    """The box records it: the same title at much the same time (on any
    channel), or on this channel a recording that holds the whole programme
    (a timer the box named otherwise) - never just the padding of the one
    before it."""
    title = norm(a.title)
    for w in boxed:
        if not _mostly_overlap(a, w):
            continue
        if title and w.title == title:
            return True
        if _same_channel(a, w) and w.start <= a.start and w.stop >= a.stop:
            return True
    return False


def left_to_box(jobs: Iterable[dict], box: Iterable[dict],
                now: float) -> list[dict]:
    """The recordings rules scheduled that have not started and that the box
    records itself: the box's take them, not a second copy here."""
    boxed = [_box_window(b) for b in box if isinstance(b, dict)]
    if not boxed:
        return []
    out = []
    for j in jobs:
        if (not isinstance(j, dict) or not j.get("rule") or j.get("status") != "scheduled"
                or _num(j.get("start"), 0.0) <= now):
            continue
        w = _job_window(j)
        a = Airing(w.rule, {}, w.key, str(j.get("title") or ""), w.start, w.stop,
                   source=w.source)
        # Only the box's own source: a rule of another source's records what
        # that one has.
        if _box_has(a, [b for b in boxed if _same_source(b.source, a.source)]):
            out.append(j)
    return out


def plan(airings: Iterable[Airing], jobs: Iterable[dict],
         taken: Iterable[dict], now: float, before_min: int = 0,
         after_min: int = 0, per_rule: int = MAX_PER_RULE,
         wide: Iterable[str] = (), connections: int | None = None,
         left_out: list[tuple[Airing, str]] | None = None,
         box: Iterable[dict] = (),
         priorities: dict[str, int] | None = None,
         alternatives: Iterable[Airing] = (),
         alternative_limit: int | None = None,
         accounts: dict[str, str] | None = None,
         opted_in: Iterable[str] = ()) -> list[Plan]:
    """The airings to schedule now, soonest first, each with its padded
    window. Left out: what is recorded or scheduled already (*jobs*, the
    recorder's list), what a rule scheduled before (*taken*, from the
    store - so a cancelled one is not brought back), a programme airing at
    the same time on two channels after the first, and a rule's airings
    past *per_rule* upcoming recordings. And, each said in *left_out*: a
    keyword rule's on any channel (*wide*, their ids) past MAX_AT_ONCE
    recordings of it at one time, and past *connections* recordings at
    one time from the airing's source (the account's limit, when known),
    and what the box records itself (*box*: key, start, stop, title, source
    of each - its AutoTimer's and its timers). *priorities*: each rule's
    (core/rec_priority.py) - the account's connections are full for an
    airing only of recordings of its priority or higher; a higher one is
    planned beside a lower one and decided as it comes due. When trying
    another showing, a running recording that cannot yield still counts.
    Without priorities, or all equal, as before."""
    jobs = [j for j in jobs if isinstance(j, dict)]
    boxed = [_box_window(b) for b in box if isinstance(b, dict)]
    live = [j for j in jobs if j.get("status") in _JOB_LIVE]
    recs = [_job_window(j) for j in live]
    # What holds a connection of its own: not a recording riding the
    # player's stream.
    busy = [w for j, w in zip(live, recs, strict=True) if not j.get("inplayer")]
    earlier = [_taken_window(t) for t in taken if isinstance(t, dict)]
    wide = set(wide)
    count: dict[str, int] = {}
    for j in jobs:
        if (j.get("rule") and j.get("status") == "scheduled"
                and _num(j.get("start"), 0.0) > now):
            count[str(j["rule"])] = count.get(str(j["rule"]), 0) + 1
    out: list[Plan] = []
    # only_new keeps the earliest airing. A later one may take its place
    # solely if that airing ran out of capacity. Being covered, cancelled,
    # recorded on the box or over the rule limit never opens this path.
    aliases = accounts or {}
    retry = {id(a): a for a in alternatives if not a.repeat}
    # A missing second airing or a marked repeat must never relax the
    # opted-in rule's account limit for its first choice.
    retry_rules = set(opted_in) | {a.rule for a in retry.values()}
    retry_limit = max(1, alternative_limit if alternative_limit is not None else connections or 1)
    if connections and connections > 0:
        retry_limit = min(retry_limit, connections)
    waiting: dict[tuple[str, str, str], Airing] = {}
    recovered: set[int] = set()
    for a in sorted([*airings, *retry.values()], key=lambda a: (a.start, a.key)):
        key = (a.rule, norm(a.title), a.episode)
        if id(a) in retry:
            first = waiting.get(key)
            if (first is None or first.source != a.source
                    or first.detail is None or first.detail != a.detail):
                continue
        if a.start < now + LEAD_S or count.get(a.rule, 0) >= per_rule:
            continue
        if _covered(a, recs) or _covered(a, earlier):
            waiting.pop(key, None)
            continue
        if boxed and _box_has(a, boxed):
            waiting.pop(key, None)
            if left_out is not None:
                left_out.append((a, BOX))
            continue
        level = (priorities or {}).get(a.rule, rec_priority.NORMAL)
        s, e = padded(a.start, a.stop, before_min, after_min, now)
        # Only rules that requested another showing try padded windows
        # and the stricter recording-specific limit before slot selection.
        check = a.rule in retry_rules
        limit = retry_limit if check else connections
        mapping = aliases if check else {}
        why = ""
        if a.rule in wide and _at_once(
                (w for w in busy if w.rule == a.rule and w.rec_stop > now),
                a.start, a.stop) >= MAX_AT_ONCE:
            why = AT_ONCE
        elif limit and limit > 0 and _at_once(
                (w for w in busy if _same_source(mapping.get(w.source, w.source),
                                                 mapping.get(a.source, a.source))
                 and (w.rec_stop if check or w.archive else w.stop) > now
                 and w.holds_connection(a.source, level, check, s)),
                s if check else a.start, e if check else a.stop,
                padded_for=a if check else None) >= limit:
            why = CONNECTIONS
        if why:
            if id(a) not in retry:
                if left_out is not None:
                    left_out.append((a, why))
                if check and a.episode and not a.episode.startswith(":"):
                    waiting[key] = a
            continue
        if id(a) in retry:
            recovered.add(id(waiting.pop(key)))
        p = Plan(a, s, e)
        out.append(p)
        count[a.rule] = count.get(a.rule, 0) + 1
        w = _Window(a.key, a.url, a.start, a.stop, s, e, norm(a.title),
                    fixed=False, plan=p, source=a.source, rule=a.rule, priority=level)
        recs.append(w)
        busy.append(w)
    if recovered and left_out is not None:
        left_out[:] = [(a, why) for a, why in left_out if id(a) not in recovered]
    # Only the recordings themselves: what a rule scheduled before is a
    # job here already, or was cancelled and takes no connection. A job
    # known by its address alone is on the channel that address is.
    by_url = {w.url: (w.key, w.source) for w in recs if w.key and w.url}
    for w in recs:
        if not w.key and w.url in by_url:
            w.key, w.source = by_url[w.url]
    _meet([w for w in recs if w.rec_stop > now and not w.archive])
    return out


def retimed(airings: Iterable[Airing], jobs: Iterable[dict],
            now: float) -> list[tuple[dict, Airing]]:
    """Recordings a rule scheduled whose programme the guide now has at
    another time, each with the airing it should follow; started ones are
    left be. The same rule and channel at mostly the same time - or, when
    the guide moved it further than that (by more than half its length),
    the same rule, channel and title within MOVED_MAX_S of where it was,
    the nearest such airing no other recording has: the recording moves
    with it, rather than a second one being scheduled at the new time and
    the first recording something else at the old one."""
    airings = list(airings)
    jobs = [j for j in jobs if isinstance(j, dict)]
    live = [(j, _job_window(j)) for j in jobs if j.get("status") in _JOB_LIVE]
    out: list[tuple[dict, Airing]] = []
    followed: set[int] = set()
    lost: list[tuple[dict, _Window]] = []
    for j, w in live:
        # A verified slot on a different channel or in the archive must
        # not follow the original live channel back into the conflict.
        if (not j.get("rule") or j.get("status") != "scheduled" or j.get("auto_target")
                or _num(j.get("start"), 0.0) <= now):
            continue
        hit = next((a for a in airings
                    if a.rule == w.rule and _same_channel(a, w)
                    and _mostly_overlap(a, w)), None)
        if hit is None:
            lost.append((j, w))
            continue
        followed.add(id(hit))
        if (hit.start, hit.stop) != (w.start, w.stop):
            out.append((j, hit))
    for j, w in lost:
        if not w.title:
            continue
        near = [a for a in airings
                if id(a) not in followed and a.rule == w.rule
                and _same_channel(a, w) and norm(a.title) == w.title
                and abs(a.start - w.start) <= MOVED_MAX_S
                and not any(o is not j and _same_channel(a, ow) and _mostly_overlap(a, ow)
                            for o, ow in live)]
        if near:
            a = min(near, key=lambda a: (abs(a.start - w.start), a.start))
            followed.add(id(a))
            out.append((j, a))
    return out


def _start(v: Any) -> int | None:
    return whole(v)


def remind_plan(airings: Iterable[Airing], reminders: Iterable[dict],
                taken: Iterable[dict], now: float,
                per_rule: int = MAX_PER_RULE) -> list[Airing]:
    """The airings a reminder rule wants a reminder set for now, soonest
    first; a reminder is for a programme's own start (padding is for
    recordings). Left out: one set already for that channel and start (by
    hand or by a rule), one a rule set before (*taken*, from the store - a
    reminder the user removed is not set again), the same programme at the
    same time on a second channel after the first, and a rule's airings
    past *per_rule* upcoming reminders of its own. *reminders* are the
    ReminderStore's: stream_id, start, title, and the rule that set it."""
    have: set[tuple[str, int]] = set()
    titled: set[tuple[str, int]] = set()
    count: dict[str, int] = {}
    for r in reminders:
        if not isinstance(r, dict):
            continue
        st = _start(r.get("start"))
        if st is None:
            continue
        have.add((stream_key(r), st))
        if norm(r.get("title")):
            titled.add((norm(r.get("title")), st))
        if r.get("rule") and st > now:
            count[str(r["rule"])] = count.get(str(r["rule"]), 0) + 1
    for t in taken:
        st = _start(t.get("start")) if isinstance(t, dict) else None
        if st is None:
            continue
        have.add((str(t.get("key") or ""), st))
        if t.get("title"):
            titled.add((norm(t.get("title")), st))
    out: list[Airing] = []
    for a in sorted(airings, key=lambda a: (a.start, a.key)):
        st = int(a.start)
        if a.start < now + LEAD_S or count.get(a.rule, 0) >= per_rule:
            continue
        if (a.key, st) in have or (norm(a.title) and (norm(a.title), st) in titled):
            continue
        out.append(a)
        have.add((a.key, st))
        if norm(a.title):
            titled.add((norm(a.title), st))
        count[a.rule] = count.get(a.rule, 0) + 1
    return out


def remind_retimed(airings: Iterable[Airing], reminders: Iterable[dict],
                   now: float) -> list[tuple[dict, Airing]]:
    """Reminders a rule set whose programme the guide now has at another
    time, each with the airing it should follow: the same rule, channel
    and title, mostly at the same time - the reminder moves with it rather
    than a second one being set at the new time."""
    airings = list(airings)
    at = {(a.rule, a.key, int(a.start)) for a in airings}
    out: list[tuple[dict, Airing]] = []
    used: set[int] = set()
    for r in reminders:
        if not isinstance(r, dict) or not r.get("rule"):
            continue
        st = _start(r.get("start"))
        stop = _num(r.get("stop"), 0.0)
        if st is None or st <= now or stop <= st:
            continue
        rule, key, title = str(r["rule"]), stream_key(r), norm(r.get("title"))
        if (rule, key, st) in at:
            continue
        w = _Window(key, "", st, stop, st, stop, title)
        hit = next((a for a in airings if id(a) not in used and a.rule == rule
                    and a.key == key and norm(a.title) == title
                    and _mostly_overlap(a, w)), None)
        if hit is not None:
            used.add(id(hit))
            out.append((r, hit))
    return out


class SeriesRuleStore:
    """A source's series rules, and the airings they scheduled (kept a
    while so a cancelled recording is not scheduled again). One JSON value
    in the app's settings, per source like the reminders."""

    def __init__(self, settings: Settings,
                 playlist_id: str | None = None) -> None:
        self._settings = settings
        self._key = (f"series_rules_{playlist_id}" if playlist_id
                     else "series_rules")
        self._read(str(settings.value(self._key, "") or ""))

    def _read(self, text: str) -> None:
        self._text = text
        try:
            data = json.loads(text or "{}")
        except (TypeError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        rules = data.get("rules")
        taken = data.get("taken")
        episodes = data.get("episodes")
        self._rules: list[dict] = [r for r in (rules if isinstance(rules, list) else [])
                                   if _valid(r)]
        self._taken: list[dict] = [t for t in (taken if isinstance(taken, list) else [])
                                   if isinstance(t, dict) and t.get("key")]
        # What each rule that asks for new episodes only has had: episode
        # keys, the newest last, a rule's own ids alone.
        ids = {str(r["id"]) for r in self._rules}
        self._episodes: dict[str, list[str]] = {}
        for rid, eps in (episodes.items() if isinstance(episodes, dict) else ()):
            if rid in ids and isinstance(eps, list):
                got = [e for e in eps if isinstance(e, str) and 0 < len(e) <= 16]
                if got:
                    self._episodes[rid] = got[-EPISODES_KEPT:]

    def _current(self) -> None:
        """What is stored, where another process wrote it since: a rule a
        phone gave `dopeiptv --server` stays when the window saves its own."""
        text = stored_now(self._settings, self._key)
        if text != self._text:
            self._read(text)

    def rules(self) -> list[dict]:
        return [dict(r) for r in self._rules]

    def get(self, rule_id: str) -> dict | None:
        return next((dict(r) for r in self._rules if r["id"] == rule_id), None)

    def add(self, rule: dict, *, preserve_try_another: bool = False) -> dict | None:
        """Keep the original ID. A hidden or unsupported choice must not
        reset an existing opt-in while the rule still asks for new episodes."""
        if not _valid(rule):
            return None
        self._current()
        for r in self._rules:
            if (r.get("kind"), norm(r.get("text")), rule_key(r), action(r)) == (
                    rule.get("kind"), norm(rule.get("text")), rule_key(rule),
                    action(rule)):
                if preserve_try_another and new_only(rule) and try_another(r):
                    return dict(r)
                if new_only(r) != new_only(rule) or try_another(r) != try_another(rule):
                    # The same rule asked again. Preserve its ID and episode history.
                    for field in ("new_only", "try_another"):
                        if rule.get(field) is True:
                            r[field] = True
                        else:
                            r.pop(field, None)
                    self._save()
                return dict(r)
        self._rules.append(dict(rule))
        self._save()
        return dict(rule)

    def set_try_another(self, rule_id: str, on: bool) -> bool:
        """Change future planning only. Never cancel an existing booking."""
        rule = self.get(rule_id)
        if (type(on) is not bool or not rule or not new_only(rule)
                or action(rule) != RECORD or try_another(rule) == on):
            return False
        rule["try_another"] = on
        return self.add(rule) is not None

    def set_priority(self, rule_id: str, level: int) -> bool:
        """Rule *rule_id*'s priority (core/rec_priority.py): what it
        schedules from now on carries it. Whether it changed."""
        self._current()
        rule = next((r for r in self._rules if r["id"] == rule_id), None)
        if rule is None or rec_priority.of(rule) == rec_priority.of({rec_priority.KEY: level}):
            return False
        rule.pop(rec_priority.KEY, None)
        rule.update(rec_priority.stored(level))
        self._save()
        return True

    def set_keep(self, rule_id: str, limit: tuple[str, int] | None) -> bool:
        """How many of its recordings rule *rule_id* keeps
        (core/rec_retention.py; None: every one). Whether it changed."""
        from . import rec_retention
        self._current()
        rule = next((r for r in self._rules if r["id"] == rule_id), None)
        if rule is None:
            return False
        want = rec_retention.stored(limit)
        if rec_retention.limit_of(rule) == rec_retention.limit_of(want):
            return False
        rule.pop(rec_retention.KEY, None)
        rule.update(want)
        self._save()
        return True

    def remove(self, rule_id: str) -> bool:
        """Drop a rule and what it scheduled from the memory: a rule made
        again for the same title schedules its airings anew."""
        self._current()
        before = len(self._rules)
        self._rules = [r for r in self._rules if r["id"] != rule_id]
        if len(self._rules) == before:
            return False
        self._taken = [t for t in self._taken if t.get("rule") != rule_id]
        self._episodes.pop(rule_id, None)
        self._save()
        return True

    def episodes(self, rule_id: str) -> set[str]:
        """The episodes rule *rule_id* has had (recorded, or reminded of)."""
        return set(self._episodes.get(str(rule_id), ()))

    def note_episodes(self, rule_id: str, keys: Iterable[str]) -> bool:
        """Rule *rule_id* has had the episodes *keys*: remembered, the newest
        EPISODES_KEPT kept - only for a rule that asks for new episodes only.
        Whether anything was new."""
        self._current()
        rule = next((r for r in self._rules if r["id"] == rule_id), None)
        if rule is None or not new_only(rule):
            return False
        have = self._episodes.get(rule_id, [])
        new = [k for k in dict.fromkeys(keys) if isinstance(k, str) and k and k not in have]
        if not new:
            return False
        self._episodes[rule_id] = (have + new)[-EPISODES_KEPT:]
        self._save()
        return True

    def had(self, jobs: Iterable[dict] = ()) -> dict[str, set[str]]:
        """What each rule has had: its memory, and the recordings in *jobs*
        it scheduled, records or recorded (episodes_of_jobs)."""
        out = {rid: set(eps) for rid, eps in self._episodes.items()}
        for rid, eps in episodes_of_jobs(jobs, rules=self._rules).items():
            out.setdefault(rid, set()).update(eps)
        return out

    def taken(self) -> list[dict]:
        return [dict(t) for t in self._taken]

    def forget(self, jobs: Iterable[dict]) -> None:
        """What *jobs* (a rule's recordings, by channel and programme start)
        were scheduled for, out of the memory: the box records them now, and
        should it stop, a rule may schedule them again."""
        self._current()
        gone = {(str(j.get("stream_key") or ""), _num(j.get("prog_start"), -1.0))
                for j in jobs if isinstance(j, dict)}
        keep = [t for t in self._taken
                if (str(t.get("key") or ""), _num(t.get("start"), -2.0)) not in gone]
        if len(keep) != len(self._taken):
            self._taken = keep
            self._save()

    def remember(self, plans: Iterable[Plan], now: float | None = None) -> None:
        """What was scheduled, so it is not scheduled again; what ended long
        ago is forgotten."""
        now = time.time() if now is None else now
        self._current()
        keep = [t for t in self._taken
                if _num(t.get("stop"), 0.0) > now - TAKEN_KEEP_S]
        for p in plans:
            a = p.airing
            keep.append({"key": a.key, "start": a.start, "stop": a.stop,
                         "title": norm(a.title), "rule": a.rule})
        if keep != self._taken:
            self._taken = keep
            self._save()

    def _save(self) -> None:
        data: dict[str, Any] = {"rules": self._rules, "taken": self._taken}
        if self._episodes:
            data["episodes"] = self._episodes
        self._text = json.dumps(data)
        self._settings.setValue(self._key, self._text)
