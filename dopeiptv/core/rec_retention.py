"""How many recordings a series rule keeps, no Qt (core/recording.py applies
it as a recording of the rule is done; the rule editor sets it).

A rule may keep only its latest N recordings (``LATEST``) or those of the
last N days (``DAYS``): ``KEY`` in the rule, ``{"latest": n}`` or
``{"days": n}``. None - every rule from before, and every new one unless
the person chooses - keeps everything.

**Which are the rule's**: the recordings whose sidecar names the rule's id
(core/recording.py writes it as the recording starts) - never a file
without one, one of another rule, or one a recording started by hand made.

**What goes** (``plan``), once a recording of the rule is done:

- never one the person marked Keep (its sidecar's ``keep``) - neither
  counted nor deleted;
- never the one just done, nor one still being recorded or saved as MP4
  (the caller leaves those out), nor one written to in the last minutes
  (core/recording.RETAIN_FRESH_S: someone may be recording it);
- LATEST: as many as the rule holds past its newest N - the watched ones
  first, the oldest of them first; an unwatched one only when the watched
  ones cannot make up the number, the oldest first;
- DAYS: every one begun more than N days ago - the watched ones first.

Watched: by any profile (core/rec_view.watched_anywhere). The deleting
itself - the file, its sidecar, its MP4's leftovers, its watched marks, its
advert marks, nothing outside the recordings folder - is core/recording.py's.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

KEY = "keep"
LATEST, DAYS = "latest", "days"
#: The most a limit may say.
MOST = {LATEST: 999, DAYS: 3650}
#: What the rule editor offers.
LATEST_CHOICES = (1, 2, 3, 5, 10, 20, 50)
DAYS_CHOICES = (3, 7, 14, 30, 60, 90, 365)
_DAY = 86400.0


def limit_of(rule: Any) -> tuple[str, int] | None:
    """(LATEST or DAYS, n) a rule keeps - None to keep everything, and for
    anything that is not a limit (read as from outside: a rule may come
    from a backup or another computer's copy)."""
    keep = rule.get(KEY) if isinstance(rule, dict) else None
    if not isinstance(keep, dict) or len(keep) != 1:
        return None
    (kind, n), = keep.items()
    if kind not in MOST or isinstance(n, bool) or not isinstance(n, int):
        return None
    return (kind, n) if 1 <= n <= MOST[kind] else None


def stored(limit: tuple[str, int] | None) -> dict[str, dict[str, int]]:
    """What a rule keeps for *limit*: nothing to keep everything."""
    rule = {KEY: {limit[0]: limit[1]}} if limit else {}
    return rule if limit_of(rule) else {}


@dataclass(frozen=True)
class Rec:
    """One of a rule's recordings: its file, when it began, whether anyone
    watched it, whether the person marked it Keep."""
    path: str
    start: float
    watched: bool = False
    kept: bool = False


def plan(recs: Iterable[Rec], limit: tuple[str, int] | None, now: float,
         newest: str = "") -> list[str]:
    """The files to delete for *limit* among a rule's recordings *recs*
    (*newest*: the one just done, never deleted). [] to keep everything."""
    if limit is None:
        return []
    kind, n = limit
    counted = [r for r in recs if not r.kept]
    pool = [r for r in counted if r.path != newest]
    if kind == LATEST:
        excess = len(counted) - n
        if excess <= 0:
            return []
        watched = sorted((r for r in pool if r.watched), key=lambda r: r.start)
        unwatched = sorted((r for r in pool if not r.watched), key=lambda r: r.start)
        return [r.path for r in (watched + unwatched)[:excess]]
    edge = now - n * _DAY
    old = [r for r in pool if r.start < edge]
    return [r.path for r in sorted(old, key=lambda r: (not r.watched, r.start))]
