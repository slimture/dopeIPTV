"""Reschedule a verified Xtream airing on its own channel after it ends.

Planning reads the cached guide only. The scheduled job holds the padded
broadcast window in url_later and the time reserved to record it in start
and stop. Only the recorder that claims it resolves an archive address.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Callable, Iterable
from urllib.parse import urlsplit

from . import rec_conflicts as conflicts, series_rules as sr
from .num import digits, number, whole
from .rec_target import is_archive

# Give the panel time to publish the recording and the recorder time to
# start. Xtream's /timeshift/ endpoint works in whole minutes.
PUBLISH_S = 300
START_S = 120
MAX_DAYS = 31



@dataclass(frozen=True)
class Candidate:
    channel: dict
    source: str
    start: float
    stop: float
    prog_start: float
    prog_stop: float
    depth: int

    def limited(self, minutes: int) -> Candidate | None:
        """Also respect a shorter archive learned from playback."""
        depth = min(self.depth, whole(minutes, 0, lo=1))
        return replace(self, depth=depth) if depth else None


def _sid(value: Any) -> bool:
    if type(value) is int:
        return 0 < value < 10**18
    return isinstance(value, str) and value.isascii() and bool(digits(value))


def find(job: dict, channels: Iterable[dict], programmes: sr.Programmes, keep: Callable[[dict], bool],
         now: float, shift: float, rule: dict | None = None) -> Candidate | None:
    """The exact channel and guide slot, never a guess from a title alone."""
    source = str(job.get("source") or "")
    sid = job.get("stream_key")
    if (job.get("source_kind") != "xtream" or not _sid(sid) or is_archive(job)
            or not conflicts.movable(job, source, now)):
        return None
    if job.get("rule") and (not rule or job["rule"] != rule.get("id")
                            or sr.action(rule) != sr.RECORD or sr.rule_key(rule) not in ("", sid)):
        return None
    channel = None
    for ch in channels:
        if not isinstance(ch, dict) or sr.stream_key(ch) != sid:
            continue
        if channel is not None and channel != ch:
            return None
        channel = ch
    if (not channel or channel.get("_xs") or channel.get("drm") or not keep(channel)
            or not _sid(channel["stream_id"]) or digits(channel.get("tv_archive")) != 1):
        return None
    days = digits(channel.get("tv_archive_duration"), most=3)
    if not days or days > MAX_DAYS:
        return None
    a, b = float(job["prog_start"]), float(job["prog_stop"])
    posts = [p for p in programmes(channel, a - shift, b - shift, lambda _title: True)
             if p.get("start_timestamp") == a - shift and p.get("stop_timestamp") == b - shift]
    if (len(posts) != 1 or sr.norm(posts[0].get("title")) != sr.norm(job["title"])
            or job.get("episode") and sr.episode_key(posts[0]) != job["episode"]):
        return None
    return Candidate(dict(channel), source, float(job["start"]), float(job["stop"]), a, b, days * 1440)


def later(candidate: Candidate) -> dict:
    """No live stream_id here. Even older versions must never tune to live."""
    return {"source": candidate.source, "archive": {
        "start": math.floor(candidate.start / 60) * 60,
        "stop": math.ceil(candidate.stop / 60) * 60,
        "depth": candidate.depth}}


def slot(jobs: Iterable[dict], job: dict, candidate: Candidate, accounts: dict[str, str],
         now: float) -> tuple[float, float] | None:
    """First unoccupied window on this account, entirely within retention."""
    c = candidate
    if (not conflicts.movable(job, c.source, now) or job.get("source_kind") != "xtream"
            or sr.stream_key(c.channel) != job.get("stream_key")
            or any(number(job.get(k)) != getattr(c, k)
                   for k in ("start", "stop", "prog_start", "prog_stop"))):
        return None
    window = later(c)["archive"]
    start, stop = window["start"], window["stop"]
    if not 0 < stop - start <= 86400:
        return None
    duration = stop - start + START_S
    at, end = stop + PUBLISH_S, start + c.depth * 60
    account = accounts.get(c.source, c.source)
    busy = []
    for other in jobs:
        if other is job or other.get("status") not in ("scheduled", "recording"):
            continue
        pid = str(other.get("source") or "")
        if pid and accounts.get(pid, pid) != account:
            continue
        if (pid == c.source and other.get("stream_key") == job.get("stream_key")
                and number(other.get("prog_start")) == c.prog_start):
            return None   # the same airing is already being recorded
        a, b = number(other.get("start"), 0), number(other.get("stop"), end)
        busy.append((a, b))
    for a, b in sorted(busy):
        if a >= at + duration:
            break
        if b > at:
            at = b + 30   # let the previous recorder and its connection close
    return (at, at + duration) if at + duration <= end else None


def schedule(rec: Any, job: dict, candidate: Candidate, accounts: dict[str, str],
             now: float, *, auto_target: str = "") -> bool:
    """Move the original job, preserving its id, priority, episode and folder."""
    jid = job.get("id")
    if (not auto_target or not jid or not any(j is job for j in rec.jobs)
            or any(j is not job and j.get("id") == jid for j in rec.jobs)):
        return False
    times = slot(rec.jobs, job, candidate, accounts, now)
    if not times:
        return False
    job["url"] = ""
    rec.update_job_times(jid, *times, extra={"url_later": later(candidate), "auto_target": auto_target})
    return True


def ready(job: dict, now: float) -> bool:
    """A complete reserved window for this archive, including after reload."""
    req = job.get("url_later")
    if (not job.get("auto_target") or not isinstance(req, dict) or "stream_id" in req
            or not isinstance(req.get("archive"), dict)
            or not job.get("source") or req.get("source") != job["source"]
            or job.get("source_kind") != "xtream" or not _sid(job.get("stream_key"))):
        return False
    arc = req["archive"]
    depth = whole(arc.get("depth"), 0, lo=1, hi=MAX_DAYS * 1440)
    a, b = (number(arc.get(k), 0, lo=1, hi=1e11) for k in ("start", "stop"))
    start, stop, p, q = (number(job.get(k), 0, lo=1, hi=1e11)
                         for k in ("start", "stop", "prog_start", "prog_stop"))
    return (a > 0 and a % 60 == b % 60 == 0 and a <= p < q <= b <= a + 86400
            and p - a < 1860 and b - q < 14460 and b + PUBLISH_S <= start <= now
            and now + (b - a) <= stop <= a + depth * 60)


def address(job: dict, client: Any, replay_delay: Any) -> str:
    """Use only the standard, archive-specific transport stream endpoint."""
    try:
        if not ready(job, time.time()):
            return ""
        arc = job["url_later"]["archive"]
        delay = whole(replay_delay, lo=-1439, hi=1439)
        if delay is None:
            return ""
        start = datetime.fromtimestamp(float(arc["start"]) + delay * 60)
        minutes = int((float(arc["stop"]) - float(arc["start"])) / 60)
        sid = job["stream_key"]
        suffix = f"/{minutes}/{start:%Y-%m-%d:%H-%M}/{sid}.ts"
        for url in client.timeshift_urls(sid, start, minutes) or ():
            parts = urlsplit(url)
            if (parts.scheme in ("https", "http") and parts.hostname
                    and "/timeshift/" in parts.path and parts.path.endswith(suffix)):
                return str(url)
    except Exception:
        pass    # a client's exception may name the address
    return ""
