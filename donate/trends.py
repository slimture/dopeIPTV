#!/usr/bin/env python3
"""How the app's popularity moves over time: /admin/'s Statistics > Trends.

    GET /admin/trends?days=N&by=week|month   (days: 90, 182, 365; 0 = all)

Built from the counts kept for good (stats_collect.py), never from single
visits: downloads, visitors, copies of the app in use, new copies and how
many of those stay, a point a week or a month; and for countries, ways in,
linking sites and the rest, how each name did now and before.

Three rules keep it true:

- nothing is drawn from before it was counted: each measure has the day its
  counting began ("since"), and a week or month not counted whole is marked
  ("part");
- a comparison is of whole days with as many whole days just before them,
  all of them counted. Where the period before was not, it is the last 28
  days with the 28 before, then 7 with 7, then none ("compare" says which);
- a comparison that reaches back past the day the robots were last told
  apart by other rules ("robots") says so ("rules"): the days before it may
  hold a few more.
"""

from __future__ import annotations

import os
from datetime import date, timedelta

import admin

RANGES = (90, 182, 365, 0)
#: {list: (what it is counted since, the day row's key)}
LISTS = {
    "countries": ("visits", "countries"), "dl_countries": ("dl_countries", "dl_countries"),
    "app_countries": ("apps", "app_countries"), "channels": ("visits", "channels"),
    "refs": ("visits", "refs"), "sources": ("visits", "sources"), "entries": ("entries", "entries"),
    "langs": ("visits", "langs"), "os": ("visits", "os"), "downloads": ("downloads", "downloads"),
    "app_versions": ("apps", "app_versions"),
}
#: Counted by who is a robot and who is not.
BY_RULES = ("visitors", "downloads", "countries", "dl_countries", "channels", "refs", "sources", "entries", "langs", "os")
MOST = 60                       # names a list sends


def _days(first: date, n: int) -> list:
    return [(first + timedelta(days=i)).isoformat() for i in range(max(0, n))]


def _windows(today: date, days: int, since: str | None) -> tuple:
    """(the whole days now, as many just before them), both counted all
    through - or two empty lists."""
    if since:
        for n in (*((days - 1,) if days else ()), 28, 7):
            before = today - timedelta(days=2 * n)
            if before.isoformat() >= since:
                return _days(today - timedelta(days=n), n), _days(before, n)
    return [], []


def view(stats_dir: str, days: int, by: str = "") -> dict:
    days = days if days in RANGES else 90
    stats = admin._load(os.path.join(stats_dir, "stats.json"), {"days": {}})
    fields = admin._Fields(admin._sketches())
    frozen = admin._load(os.path.join(stats_dir, "uniques-months.json"), {})
    per_day = {d: admin._net(row) for d, row in (stats.get("days") or {}).items()}
    today = admin.datetime.now().astimezone().date()
    since = admin.counted_since(stats, per_day, stats_dir)
    for k in ("entries", "dl_countries"):
        since[k] = min((d for d, row in per_day.items() if k in row), default=None)
    begun = min((d for k, d in since.items() if d and k in ("visits", "downloads", "apps", "copies")), default=None)
    asked = today - timedelta(days=days - 1) if days else None
    first = date.fromisoformat(begun) if begun else asked or today
    first = max(first, asked) if asked else first
    in_range = _days(first, (today - first).days + 1)
    if by not in ("week", "month"):
        by = "week" if len(in_range) <= 190 else "month"

    buckets: dict = {}
    for d in in_range:
        buckets.setdefault(admin._bucket(date.fromisoformat(d), by).isoformat(), []).append(d)

    def whole_length(key: str) -> int:
        d = date.fromisoformat(key)
        return 7 if by == "week" else (admin._bucket(d + timedelta(days=32), "month") - d).days

    def row(d: str) -> dict:
        return per_day.get(d) or {}

    def points(start: str | None, number) -> list:
        """[value, whole?] a bucket; None before the measure was counted."""
        out = []
        for key, ds in buckets.items():
            had = [d for d in ds if start and d >= start]
            out.append([number(had) if had else None,
                        len(had) == whole_length(key) and today.isoformat() not in had])
        return out

    def compare(name: str, start: str | None, a_day) -> dict | None:
        now, before = _windows(today, days, start)
        if not now:
            return None
        return {"days": len(now), "period": bool(days) and len(now) == days - 1,
                "now": sum(a_day(d) for d in now), "before": sum(a_day(d) for d in before),
                "rules": bool(name in BY_RULES and since["robots"] and before[0] < since["robots"])}

    def visitors(ds: list) -> int:
        u = admin._union(fields, ds, per_day, frozen)
        return u if u is not None else sum(row(d).get("visitors", 0) for d in ds)

    def downloads(d: str) -> int:
        return sum((row(d).get("downloads") or {}).values())

    def fresh(d: str) -> int:
        return int((row(d).get("count") or {}).get("new", 0))

    def measure(name: str, start: str | None, of_days, a_day) -> dict:
        counted = [d for d in in_range if start and d >= start]
        return {"since": start, "total": of_days(counted) if counted else None,
                "points": points(start, of_days), "compare": compare(name, start, a_day)}

    measures = {
        "downloads": measure("downloads", since["downloads"], lambda ds: sum(map(downloads, ds)), downloads),
        "visitors": measure("visitors", since["visits"], visitors, lambda d: row(d).get("visitors", 0)),
        "apps": measure("apps", since["apps"], lambda ds: admin._apps_union(fields, ds, per_day, frozen),
                        lambda d: row(d).get("apps", 0)),
        "new": measure("new", since["copies"], lambda ds: sum(map(fresh, ds)), fresh),
    }

    lists = {}
    for name, (of, key) in LISTS.items():
        start = since[of]
        counted = [d for d in in_range if start and d >= start]
        now, before = _windows(today, days, start)
        total: dict = {}
        was: dict = {}
        has: dict = {}
        for ds, into in ((counted, total), (now, has), (before, was)):
            for d in ds:
                admin._sum_into(into, row(d).get(key))
        shown = sorted(set(total) | set(was), key=lambda k: (-max(total.get(k, 0), was.get(k, 0)), k))
        lists[name] = {
            "since": start, "all": sum(total.values()), "names": len(shown),
            "compare": {"days": len(now), "period": bool(days) and len(now) == days - 1,
                        "rules": bool(name in BY_RULES and since["robots"] and before[0] < since["robots"])}
            if now else None,
            "rows": [[k, total.get(k, 0), has.get(k, 0), was.get(k, 0),
                      [sum(int((row(d).get(key) or {}).get(k, 0)) for d in ds) for ds in buckets.values()]]
                     for k in shown[:MOST]]}

    this_month = today.isoformat()[:7]
    stay = []
    for start, g in sorted((stats.get("count_cohorts") or {}).items()):
        # Started before counting began: only those still there were ever
        # counted. The month after must be over, too.
        if since["copies"] and start >= since["copies"][:7] and admin._month_add(start, 1) < this_month and g.get("started"):
            stay.append([start, int(g["started"]), int((g.get("months") or {}).get(admin._month_add(start, 1), 0))])
    return {"days": days, "by": by, "first": first.isoformat(), "counted": len(in_range), "since": since,
            "buckets": list(buckets), "measures": measures, "lists": lists, "stay": stay}
