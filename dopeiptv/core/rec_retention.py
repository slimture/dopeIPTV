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
  counted nor deleted - nor one in use (``Rec.busy``: being recorded,
  saved as MP4, played now), nor the other parts of either;
- never the one just done, nor one still being recorded or saved as MP4
  (the caller leaves those out), nor one written to in the last minutes
  (core/recording.RETAIN_FRESH_S: someone may be recording it);
- a recording in parts - carried on by the other recorder, cut by a crash,
  stopped for one of a higher priority and gone on with - is one: its parts
  name one airing (``Rec.airing``), are counted once and go together, never
  one without the other; the parts of the one just done never;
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
    watched it, whether the person marked it Keep, the airing it is of
    (its programme's start; 0 - not known: a recording by itself), whether
    it is in use now."""
    path: str
    start: float
    watched: bool = False
    kept: bool = False
    airing: float = 0.0
    #: Being recorded, saved as MP4, played or written to now.
    busy: bool = False


def _wholes(recs: list[Rec]) -> list[list[Rec]]:
    """*recs* as whole recordings: the parts of one airing together."""
    out: dict[object, list[Rec]] = {}
    for r in recs:
        out.setdefault(("a", r.airing) if r.airing > 0 else ("p", r.path), []).append(r)
    return list(out.values())


def plan(recs: Iterable[Rec], limit: tuple[str, int] | None, now: float,
         newest: str = "") -> list[str]:
    """The files to delete for *limit* among a rule's recordings *recs*
    (*newest*: the one just done, never deleted). [] to keep everything."""
    if limit is None:
        return []
    kind, n = limit
    # A recording with a part marked Keep or in use: neither counted nor
    # deleted, no part of it.
    counted = [w for w in _wholes(list(recs))
               if not any(r.kept or (r.busy and r.path != newest) for r in w)]
    pool = [w for w in counted if all(r.path != newest for r in w)]

    def began(w: list[Rec]) -> float:
        return min(r.start for r in w)

    def seen(w: list[Rec]) -> bool:
        return all(r.watched for r in w)

    if kind == LATEST:
        excess = len(counted) - n
        if excess <= 0:
            return []
        watched = sorted((w for w in pool if seen(w)), key=began)
        unwatched = sorted((w for w in pool if not seen(w)), key=began)
        return [r.path for w in (watched + unwatched)[:excess] for r in w]
    edge = now - n * _DAY
    # Every part past the edge: the parts of one airing began the same day.
    old = [w for w in pool if max(r.start for r in w) < edge]
    return [r.path for w in sorted(old, key=lambda w: (not seen(w), began(w))) for r in w]
