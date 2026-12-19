"""Other airings for a future local recording, using only an already loaded guide.

The planner compares programme times in guide time plus the source offset.
Capacity uses the actual recording times, including both margins. Only the
caller can move the job, after checking the selected airing again.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable

from . import series_rules as sr
from .num import number

MOST = 12
CHANNELS = 5000


@dataclass(frozen=True)
class Showing:
    channel: dict
    start: float
    stop: float
    prog_start: float
    prog_stop: float
    identity: tuple
    repeat: bool


def movable(job: dict, source: str, now: float) -> bool:
    """A complete, future programme, owned here, in this source."""
    if (not source or not job.get("stream_key") or not sr.norm(job.get("title"))
            or job.get("source") != source or job.get("status") != "scheduled"
            or job.get("_elsewhere") or job.get("sport_id") or job.get("_asking") is not None):
        return False
    start, stop, a, b = (number(job.get(k), 0.0, hi=1e11)
                         for k in ("start", "stop", "prog_start", "prog_stop"))
    return now < start <= a < b <= stop and start >= a - 1800 and stop <= b + 14400


def _windows(jobs: Iterable[dict], source: str, accounts: dict[str, str],
             start: float, stop: float, omit: dict | None = None) -> Iterable[tuple[float, int, str]]:
    """Ends sort before starts at a shared boundary. Unknown owners count."""
    account = accounts.get(source, source)
    for job in jobs:
        if job is omit or job.get("status") not in ("scheduled", "recording"):
            continue
        pid = str(job.get("source") or "")
        if pid and accounts.get(pid, pid) != account:
            continue
        a = max(start, number(job.get("start"), start))
        b = min(stop, number(job.get("stop"), stop))
        if a < b:
            key = str(job.get("id") or "") if pid == source and job.get("stop") else ""
            yield a, 1, key
            yield b, -1, key


def room(jobs: Iterable[dict], omit: dict, accounts: dict[str, str], limit: int,
         start: float, stop: float) -> bool:
    """Capacity for *omit* at a new time, without displacing another job."""
    source = str(omit.get("source") or "")
    active = 0
    for _when, delta, _key in sorted(_windows(jobs, source, accounts, start, stop, omit)):
        active += delta
        if active >= max(limit, 1):
            return False
    return True


def clashes(jobs: Iterable[dict], source: str, accounts: dict[str, str], limit: int) -> set[str]:
    """Mark each booking once, even when hundreds overlap in the manager."""
    active = 0
    unmarked: set[str] = set()
    marked: set[str] = set()
    for _when, delta, key in sorted(_windows(jobs, source, accounts, 0, float("inf"))):
        active += delta
        if delta < 0:
            unmarked.discard(key)
        elif key:
            unmarked.add(key)
        if active > max(limit, 1) and unmarked:
            marked.update(unmarked)
            unmarked.clear()
    return marked


def duplicate(jobs: Iterable[dict], omit: dict, showing: Showing) -> bool:
    """A second spare connection is no reason to record an airing twice."""
    key = sr.stream_key(showing.channel)
    for job in jobs:
        if job is omit or job.get("status") not in ("scheduled", "recording"):
            continue
        if job.get("source") and job["source"] != omit.get("source"):
            continue
        if str(job.get("stream_key") or "") != key:
            continue
        start = number(job.get("prog_start"), number(job.get("start"), 0.0))
        stop = number(job.get("prog_stop"), number(job.get("stop"), float("inf")))
        if start < showing.prog_stop and stop > showing.prog_start:
            return True
    return False


def _identity(post: dict) -> tuple | None:
    episode = sr.episode_key(post)
    detail = sr.episode_detail(post)
    if detail is None or not (str(post.get("programme_id") or "").strip()
                              or episode and not episode.startswith(":")):
        return None
    return (sr.norm(post.get("title")), episode, detail)


def find(job: dict, channels: Iterable[dict], programmes: sr.Programmes, keep: Callable[[dict], bool],
         now: float, shift: float, rule: dict | None = None,
         taken: Iterable[dict] = ()) -> list[Showing]:
    """Match the original slot, then look for the very same episode.

    On a worker. No URL lookup. A manually cancelled airing of a rule,
    an ambiguous channel ID and a title without evidence are never offered.
    """
    source = str(job.get("source") or "")
    if not movable(job, source, now):
        return []
    if job.get("rule") and (not rule or job["rule"] != rule.get("id") or sr.action(rule) != sr.RECORD):
        return []
    scope = sr.rule_key(rule) if rule else ""
    by_key: dict[str, dict] = {}
    seen: set[str] = set()
    for ch in channels:
        if not isinstance(ch, dict) or ch.get("_xs") or ch.get("drm"):
            continue
        key = sr.stream_key(ch)
        if (type(ch.get("stream_id")) not in (str, int) or not key.strip()
                or scope and key != scope or not keep(ch)):
            continue
        if key in seen and by_key.get(key) != ch:
            by_key.pop(key, None)
        elif len(by_key) < CHANNELS or key == job["stream_key"]:
            by_key[key] = ch
        seen.add(key)
    original = by_key.get(str(job["stream_key"]))
    if not original:
        return []
    a, b = float(job["prog_start"]), float(job["prog_stop"])
    posts = [p for p in programmes(original, a - shift, b - shift, lambda _title: True)
             if p.get("start_timestamp") == a - shift and p.get("stop_timestamp") == b - shift]
    if len(posts) != 1:
        return []
    identity = _identity(posts[0])
    if (identity is None or identity[0] != sr.norm(job["title"])
            or job.get("episode") and job["episode"] != identity[1]):
        return []
    before, after = a - float(job["start"]), float(job["stop"]) - b
    lo, hi = now + sr.LEAD_S + before, now + sr.DAYS * 86400
    excluded = {(str(t.get("key")), number(t.get("start"))) for t in taken}
    excluded.add((str(job["stream_key"]), a))
    out: list[Showing] = []

    def title_matches(title: str) -> bool:
        return sr.norm(title) == identity[0]

    for key, ch in by_key.items():
        for post in programmes(ch, lo - shift, hi - shift, title_matches):
            start = number(post.get("start_timestamp"))
            stop = number(post.get("stop_timestamp"))
            if start is None or stop is None:
                continue
            start += shift
            stop += shift
            repeat = post.get("repeat") is True
            if (not lo <= start < hi or not start < stop < start + 86400
                    or (key, start) in excluded or repeat and sr.new_only(rule)
                    or _identity(post) != identity):
                continue
            excluded.add((key, start))
            out.append(Showing(dict(ch), start - before, stop + after,
                               start, stop, identity, repeat))
            if len(out) >= 500:
                break
        if len(out) >= 500:
            break
    return sorted(out, key=lambda x: (x.prog_start, sr.stream_key(x.channel) != job["stream_key"]))
