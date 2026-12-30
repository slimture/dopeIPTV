"""admin.py - the data behind the admin page (/admin/), served by donate.py.

nginx lets only a signed-in browser through to /admin/ (auth_request) and
donate.py checks the signed session cookie again itself, so a missing nginx
line cannot open the page to everyone - and a header sent straight to the
service's socket (X-Admin-User) proves nothing once the first admin exists.

    GET /admin/            the page (admin/index.html, admin.css, admin.js)
    GET /admin/data?days=N the numbers for the last N days (7, 30, 90, 182, 365;
                           0 for everything kept)
    GET /admin/visits?day=YYYY-MM-DD&span=day|week|month|year
                                       the visits of that day, week, month or year,
                                       and the app's own updates among them
                                       (type "update" - never a visit)
    GET /admin/visitor?id=...          every visit kept of one visitor - of
                                       one calendar month: nothing kept ties
                                       two months of a visitor together
    GET /admin/find?by=country&value=SE&days=30   the kept visits one row of
                                       the overview's lists counted

Visitors come from stats_collect.py's STATS_DIR/stats.json, without what
the visits judged likely robots added (kept apart there; how many different
people and robots in the days' sketches, kept in memory beside the month
keys - stats_collect.sketches_now); the all-time
download counts from the site's downloads.json; tips and monthly support
from Stripe itself - the succeeded payments on dopeIPTV's own account, read
from Stripe's list of payments as it is now (its search lags behind) and
kept for five minutes. Donations taken before the
move to that account (on Solecraft AB's) are not in it.
"""
from __future__ import annotations

import http.client
import json
import math
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
SITE = os.path.dirname(HERE)                  # /usr/local/www/iptv: stats/, downloads.json
STATIC = {
    "/admin/": ("index.html", "text/html; charset=utf-8"),
    "/admin/admin.css": ("admin.css", "text/css; charset=utf-8"),
    "/admin/admin.js": ("admin.js", "application/javascript; charset=utf-8"),
    "/admin/analysis.js": ("analysis.js", "application/javascript; charset=utf-8"),
    "/admin/trends.js": ("trends.js", "application/javascript; charset=utf-8"),
    "/admin/account.js": ("account.js", "application/javascript; charset=utf-8"),
    "/admin/builds.js": ("builds.js", "application/javascript; charset=utf-8"),
    "/admin/feedback.js": ("feedback.js", "application/javascript; charset=utf-8"),
    "/admin/waitlist.js": ("waitlist.js", "application/javascript; charset=utf-8"),
    "/admin/login": ("login.html", "text/html; charset=utf-8"),
    "/admin/login.js": ("login.js", "application/javascript; charset=utf-8"),
    "/admin/passkey.js": ("passkey.js", "application/javascript; charset=utf-8"),
    "/admin/logtools.js": ("logtools.js", "application/javascript; charset=utf-8"),
    "/admin/sw.js": ("sw.js", "application/javascript; charset=utf-8"),
    "/admin/app.webmanifest": ("app.webmanifest", "application/manifest+json"),
}


def static(path: str):
    """(bytes, content type) for one of the page's own files, or None."""
    hit = STATIC.get(path)
    if not hit:
        return None
    with open(os.path.join(HERE, "admin", hit[0]), "rb") as fh:
        return fh.read(), hit[1]


def _load(path: str, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def _sum_into(total: dict, part: dict) -> None:
    for k, v in (part or {}).items():
        if isinstance(v, (int, float)):
            total[k] = total.get(k, 0) + v


def _top(d: dict, n: int | None = None) -> list:
    """Largest first; all of them unless *n* says otherwise - the page shows
    the first dozen and the rest on request, so no country or browser is
    left out without a word."""
    rows = [[k, v] for k, v in sorted(d.items(), key=lambda kv: (-kv[1], kv[0]))]
    return rows if n is None else rows[:n]


# -- tips and monthly support, from Stripe -----------------------------------------------------

_CACHE: dict = {"at": 0.0, "data": None}
_LOCK = threading.Lock()


#: How far back the payments are read: Stripe's list of PaymentIntents, the
#: newest first, a hundred a page. The list is read as it is now - Stripe's
#: search lags behind its writes by up to an hour, and a tip it had not yet
#: found was neither counted nor told.
LIST_PAGES = 200                             # up to 20 000 payment forms
#: The whole list is read this often; in between, its newest pages alone,
#: down to one read before. What is refunded of an older tip shows by then.
WHOLE_EVERY_S = 3600


def _stripe_page(key: str, api_version: str, params: dict) -> dict:
    req = urllib.request.Request(
        "https://api.stripe.com/v1/payment_intents?" + urllib.parse.urlencode(params),
        headers={"Authorization": "Bearer " + key})
    if api_version:
        req.add_header("Stripe-Version", api_version)
    with urllib.request.urlopen(req, timeout=15) as resp:
        body = json.loads(resp.read() or b"{}")
    return body if isinstance(body, dict) else {}


def _stripe_list(key: str, api_version: str, pages: int = LIST_PAGES,
                 known: frozenset = frozenset()) -> tuple[list, bool]:
    """The account's PaymentIntents, the newest first: what Stripe's list
    holds now (every status - the caller keeps the succeeded), each with its
    last charge, which says what was refunded. Stops after the page that
    holds one *known*. The second: whether it came to an end."""
    out: list = []
    after = ""
    charge = True
    for _ in range(pages):
        params = {"limit": "100"}
        if after:
            params["starting_after"] = after
        if charge:
            try:
                body = _stripe_page(key, api_version, {**params, "expand[]": "data.latest_charge"})
            except urllib.error.HTTPError as e:
                if e.code not in (400, 403):
                    raise
                # A key that may not read charges: the payments without what was refunded.
                charge = False
        if not charge:
            body = _stripe_page(key, api_version, params)
        data = body.get("data") or []
        if not isinstance(data, list):
            raise ValueError("no list of payments")
        out += [pi for pi in data if isinstance(pi, dict)]
        if not body.get("has_more") or not data:
            return out, True
        if known and any(str(pi.get("id") or "") in known for pi in data if isinstance(pi, dict)):
            return out, True
        after = str(data[-1].get("id") or "") if isinstance(data[-1], dict) else ""
        if not after:
            raise ValueError("a payment without an id")
    return out, False


def _kept(pi: dict) -> int:
    """What a payment brought, less what was given back of it."""
    amount = int(pi.get("amount_received") or pi.get("amount") or 0)
    charge = pi.get("latest_charge")
    back = charge.get("amount_refunded") if isinstance(charge, dict) else 0
    return max(0, amount - int(back or 0))


def _row(pi: dict) -> dict:
    monthly = bool(pi.get("invoice")) or "subscription" in str(pi.get("description") or "").lower()
    return {
        "id": str(pi.get("id") or ""),
        "t": int(pi.get("created") or 0),
        "amount": _kept(pi),
        "currency": (pi.get("currency") or "").upper(),
        "how": "Monthly support" if monthly else "Tip",
        "who": pi.get("receipt_email") or "",
    }


def donations(key: str, api_version: str = "", max_age: int = 300) -> dict:
    """Succeeded payments on dopeIPTV's own Stripe account - tips (the tip
    dialog) and monthly support (a Payment Link): [{id, t, amount, currency,
    how, who}], newest first, each less what was refunded and none that was
    refunded whole; cached for *max_age* seconds (the page: five
    minutes; the watcher in donate.py: one). {"error"} if Stripe could not be
    asked (the page says so instead of showing zero). The account is
    dopeIPTV's alone, so every succeeded payment on it is support."""
    now = time.time()
    with _LOCK:
        held = _CACHE["data"]
        if held is not None and now - _CACHE["at"] < max_age:
            return held
        rows = dict(_CACHE.get("rows") or {}) if held is not None else {}
        whole_at = _CACHE.get("whole", 0.0)
    if not key:
        return {"error": "not configured", "list": []}
    whole = not rows or not 0 <= now - whole_at < WHOLE_EVERY_S
    try:
        got, ended = _stripe_list(key, api_version, known=frozenset() if whole else frozenset(rows))
        if whole:
            rows = {}
        for pi in got:
            # Every one is remembered, paid or not: the next look stops at it.
            rows[str(pi.get("id") or "")] = _row(pi) if pi.get("status") == "succeeded" else None
    except (OSError, http.client.HTTPException, ValueError, TypeError) as e:
        msg = getattr(e, "reason", None) or str(e)
        return {"error": f"Stripe: {msg}"[:200], "list": []}
    if not ended:
        print(f"[admin] more than {LIST_PAGES * 100} payment forms: the oldest are not counted",
              file=sys.stderr, flush=True)
    data = {"list": sorted((r for r in rows.values() if r and r["amount"] > 0), key=lambda r: -r["t"])}
    with _LOCK:
        _CACHE.update(at=now, data=data, rows=rows)
        if whole:
            _CACHE["whole"] = now
    return data


# -- the page's numbers -----------------------------------------------------------

RANGES = (7, 30, 90, 182, 365, 0)        # days; 0 = everything kept



def _bucket(d: date, step: str) -> date:
    if step == "week":
        return d - timedelta(days=d.weekday())
    if step == "month":
        return d.replace(day=1)
    return d


def _net(row: dict) -> dict:
    """A day's counts without what the visits judged likely robots added
    (stats_collect.py keeps that apart in "robots"; nothing is deleted)."""
    rb = row.get("robots")
    if not rb:
        return row
    out = dict(row)
    for k in ("views", "visitors", "returning"):
        out[k] = max(0, row.get(k, 0) - rb.get(k, 0))
    for k, part in (rb.get("lists") or {}).items():
        left = dict(row.get(k) or {})
        for name, n in part.items():
            if left.get(name, 0) > n:
                left[name] -= n
            else:
                left.pop(name, None)
        out[k] = left
    return out


def _week(day: str) -> str:
    d = date.fromisoformat(day)
    return (d - timedelta(days=d.weekday())).isoformat()


def _part_of_month(whole: int, weeks: dict, have: set, want: set, count) -> int:
    """How many different ones came on some days of a month of which only
    numbers are left: *whole* different in all, *weeks* {monday: different}
    and *count(day)* each day's. A whole week asked for alone is that
    week's own number. Else it is worked out: the more of the month, the
    fewer new faces a day brings, along the curve that gives a single day
    its own number and the month its own (n different after a share x of the
    comings: whole * x ** a) - never fewer than the fullest week or day in
    it, never more than those summed, nor than the month."""
    inside = want & have
    comings = {d: max(0, count(d)) for d in have}
    every, got = sum(comings.values()), sum(comings[d] for d in inside)
    active = sum(1 for n in comings.values() if n)
    if not whole or not got:
        return 0
    if have <= want:
        return whole
    if len({_week(d) for d in inside}) == 1:    # a part of one week: along that week's own curve
        w = _week(next(iter(inside)))
        wdays = {d for d in have if _week(d) == w}
        if wdays < have and weeks.get(w):
            return _part_of_month(int(weeks[w]), {}, wdays, inside, count)
    least, most, covered = 0, 0, set()
    for w, n in weeks.items():
        wdays = {d for d in have if _week(d) == w}
        if wdays and wdays <= inside:
            least, most, covered = max(least, int(n or 0)), most + int(n or 0), covered | wdays
    if covered == inside and most == least:
        return least
    rest = [comings[d] for d in inside - covered]
    least, most = max([least, *rest]), min(whole, most + sum(rest))
    bend = 1.0
    if active > 1 and every > whole:
        bend = min(1.0, max(0.0, math.log(whole * active / every) / math.log(active)))
    return max(least, min(most, round(whole * (got / every) ** bend)))


def _frozen_part(f: dict, days: list, per_day: dict):
    """Different visitors on *days* of a month whose hashes are gone, from
    its counts (stats_collect.freeze_months): the month's when the days hold
    all of it, else worked out (_part_of_month). None as _union says."""
    want = set(days)
    have = set(f.get("days") or [])
    if any((per_day.get(d) or {}).get("visitors") and d not in have for d in want):
        return None
    return _part_of_month(int(f.get("unique") or 0), f.get("weeks") or {}, have, want,
                          lambda d: (per_day.get(d) or {}).get("visitors", 0))


def _sketches() -> dict:
    """The days' sketches as the statistics keep them: beside the month
    keys in memory, never on a disk (stats_collect.sketches_file)."""
    try:
        import stats_collect
    except ImportError:
        return {}
    now = getattr(stats_collect, "sketches_now", None)
    return now() if callable(now) else {}


def _trouble() -> list:
    """What the statistics could not do as the privacy policy says: a file
    that should be gone and is not, swap that keeps what it is given
    (stats_collect.trouble) - the page says it at the top."""
    try:
        import stats_collect
    except ImportError:
        return []
    asked = getattr(stats_collect, "trouble", None)
    try:
        return asked() if callable(asked) else []
    except Exception as e:  # noqa: BLE001 - the page all the same, and the reason said
        return [{"what": "check", "path": "", "why": type(e).__name__}]


class _Fields:
    """The days' sketches (stats_collect.py, sketch.py), each read once."""

    def __init__(self, sketches: dict) -> None:
        self.sketches = sketches if isinstance(sketches, dict) else {}
        self._got: dict = {}

    def __contains__(self, day: str) -> bool:
        return isinstance(self.sketches.get(day), dict)

    def judged(self, day: str) -> bool:
        return day in self and "p" in self.sketches[day]

    def get(self, day: str, kind: str) -> int:
        import sketch
        if (day, kind) not in self._got:
            entry = self.sketches.get(day) or {}
            if kind == "n" and "n" not in entry:
                kind_read = "u"             # a day counted before visits were judged
            else:
                kind_read = kind
            self._got[(day, kind)] = sketch.decode(entry.get(kind_read))
        return self._got[(day, kind)]

    def count(self, days, kind: str) -> int:
        import sketch
        return sketch.count(sketch.union(self.get(d, kind) for d in days if d in self))


def _union(sketches, days: list, per_day: dict, frozen: dict | None = None):
    """Different visitors over these days, the likely robots left out - a
    month at a time, since a visitor's mark is its month's own (a key per
    month) - or None where a day had visitors and no sketch of them is kept:
    the page then shows the visits summed instead. A month whose sketches
    have gone is counted from its numbers (*frozen*)."""
    fields = sketches if isinstance(sketches, _Fields) else _Fields(sketches)
    frozen = frozen or {}
    by_month: dict = {}
    for d in days:
        by_month.setdefault(d[:7], []).append(d)
    total = 0
    for m, ds in by_month.items():
        if m in frozen:
            part = _frozen_part(frozen[m], ds, per_day)
            if part is None:
                return None
            total += part
            continue
        if any((per_day.get(d) or {}).get("visitors") and d not in fields for d in ds):
            return None
        total += fields.count(ds, "n")
    return total


def _judged(sketches, days: list, per_day: dict, frozen: dict | None = None) -> dict:
    """Over these days: the different visitors who showed they were people,
    those judged likely robots (and nothing else), and from which day visits
    were judged - a day counted before that was not. A month whose sketches
    are gone counts with its numbers, or the days' part of them."""
    fields = sketches if isinstance(sketches, _Fields) else _Fields(sketches)
    frozen = frozen or {}
    want = set(days)
    judged = [d for d in days if fields.judged(d)]
    n_people = fields.count(judged, "p")
    n_robots = max(0, fields.count(judged, "u") - fields.count(judged, "n"))
    for f in frozen.values():
        fj = set(f.get("judged") or [])
        if fj and fj & want:
            judged += sorted(fj & want)
            # Part of the month: the same part of them as of its visitors.
            whole = int(f.get("unique") or 0)
            part = 1.0 if fj <= want else (_frozen_part(f, sorted(fj & want), per_day) or 0) / whole if whole else 0.0
            n_people += round(int(f.get("people") or 0) * part)
            n_robots += round(int(f.get("robots") or 0) * part)
    judged_set = set(judged)
    left_out = [(per_day.get(d) or {}).get("robots") or {} for d in days]
    return {"people": n_people, "robots": n_robots,
            "views": sum(rb.get("views", 0) for rb in left_out),
            "downloads": sum(sum(((rb.get("lists") or {}).get("downloads") or {}).values()) for rb in left_out),
            "since": min(judged) if judged else None,
            "all": all(d in judged_set for d in days if (per_day.get(d) or {}).get("visitors"))}


def _apps_union(fields, days: list, per_day: dict, frozen: dict, system: str = "") -> int:
    """Different apps that asked for the newest version on these days (all,
    or one *system*'s) - per month from the days' sketches ("a", "a:<system>"),
    a month whose sketches are gone from its numbers, or what the days'
    part of them comes to (_part_of_month). Months are summed: an app is its
    month's own mark, as a visitor is."""
    kind = "a:" + system if system else "a"
    by_month: dict = {}
    for d in days:
        by_month.setdefault(d[:7], []).append(d)
    total = 0
    for m, ds in by_month.items():
        f = frozen.get(m) or {}
        have = set(f.get("app_days") or [])
        if have:
            def asked(d: str) -> int:
                row = per_day.get(d) or {}
                return int((row.get("app_os") or {}).get(system, 0) if system else row.get("apps", 0))
            whole = int((f.get("app_systems") or {}).get(system, 0) if system else f.get("apps") or 0)
            total += _part_of_month(whole, {} if system else f.get("app_weeks") or {}, have, set(ds), asked)
            continue
        known = [d for d in ds if d in fields and kind in (fields.sketches.get(d) or {})]
        total += fields.count(known, kind) if known else 0
        for d in ds:
            if d not in known:
                row = per_day.get(d) or {}
                total += (row.get("app_os") or {}).get(system, 0) if system else row.get("apps", 0)
    return total


APP_SYSTEMS = ("Windows", "macOS", "Linux", "Other")


def _month_add(month: str, n: int) -> str:
    y, m = int(month[:4]), int(month[5:7]) - 1 + n
    return f"{y + m // 12:04d}-{m % 12 + 1:02d}"


#: Months after a group's own whose copies in use the page shows.
KEPT_AFTER = (1, 2, 3, 6, 12)


def installs(per_day: dict, range_days: list, stats: dict, today: str) -> dict:
    """Copies of the app in use, from the words each check says
    (stats_collect.py _app_count): exact sums, no estimate. A day's "day"
    words are that day's copies in use, a week's "week" words that week's,
    a month's "month" words that month's, a year's "year" words that
    year's; every "first" ever is every copy ever counted. The months,
    weeks and years from the first day counted, the days asked, this
    month's systems, versions and countries, and each month's group - the
    copies first started that month - with how many were in use months
    on (KEPT_AFTER)."""
    since = stats.get("count_since") or ""
    days = sorted(d for d, row in per_day.items() if since and d >= since and isinstance(row, dict))

    def count(d: str) -> dict:
        c = (per_day.get(d) or {}).get("count")
        return c if isinstance(c, dict) else {}

    months: dict = {}
    weeks: dict = {}
    years: dict = {}
    for d in days:
        c = count(d)
        mo = months.setdefault(d[:7], {"active": 0, "first": 0, "new": 0})
        mo["active"] += int(c.get("month", 0))
        mo["first"] += int(c.get("first", 0))
        mo["new"] += int(c.get("new", 0))
        wk = weeks.setdefault(_week(d), 0)
        weeks[_week(d)] = wk + int(c.get("week", 0))
        yr = years.setdefault(d[:4], {"active": 0, "first": 0})
        yr["active"] += int(c.get("year", 0))
        yr["first"] += int(c.get("first", 0))
    ever = 0
    month_rows = []
    for m in sorted(months):
        ever += months[m]["first"]
        month_rows.append({"month": m, **months[m], "ever": ever})
    this_month, this_year, this_week = today[:7], today[:4], _week(today)
    systems: dict = {}
    systems_new: dict = {}
    versions: dict = {}
    countries: dict = {}
    for d in days:
        if d[:7] != this_month:
            continue
        row = per_day.get(d) or {}
        for system, c in (row.get("count_os") or {}).items():
            if isinstance(c, dict):
                systems[system] = systems.get(system, 0) + int(c.get("month", 0))
                systems_new[system] = systems_new.get(system, 0) + int(c.get("new", 0))
        _sum_into(versions, row.get("count_month_versions"))
        _sum_into(countries, row.get("count_month_countries"))
    cohorts = []
    first_month = since[:7]
    for start, g in sorted((stats.get("count_cohorts") or {}).items()):
        if not isinstance(g, dict) or not first_month or start < first_month:
            continue                    # started before counting began: not a whole group
        used = g.get("months") if isinstance(g.get("months"), dict) else {}
        kept = {str(k): int(used.get(_month_add(start, k), 0))
                for k in KEPT_AFTER if _month_add(start, k) <= this_month}
        cohorts.append({"month": start, "started": int(g.get("started", 0)), "kept": kept})
    return {
        "since": since,
        "ever": ever,
        "today": int(count(today).get("day", 0)),
        "week": int(weeks.get(this_week, 0)),
        "month": int((months.get(this_month) or {}).get("active", 0)),
        "year": int((years.get(this_year) or {}).get("active", 0)),
        "new_month": int((months.get(this_month) or {}).get("new", 0)),
        "own_today": int((per_day.get(today) or {}).get("count_own", 0)),
        "capped": sum(int((per_day.get(d) or {}).get("count_capped", 0)) for d in range_days),
        "days": [{"date": d, "active": int(count(d).get("day", 0)), "new": int(count(d).get("new", 0))}
                 for d in range_days],
        "months": month_rows,
        "weeks": [{"week": w, "active": n} for w, n in sorted(weeks.items())][-26:],
        "years": [{"year": y, **v} for y, v in sorted(years.items())],
        "systems": {k: v for k, v in systems.items() if v},
        "systems_new": {k: v for k, v in systems_new.items() if v},
        "versions": _top(versions),
        "countries": _top(countries),
        "cohorts": cohorts[-12:],
    }


def apps(fields, per_day: dict, frozen: dict, range_days: list, bucket_days: dict, stats: dict,
         parts: set | frozenset = frozenset()) -> dict:
    """The apps in use over the days asked (stats_collect.py _app_check): the
    different apps, in all and per system, per day, week or month as the
    series' buckets; the new ones; app-days by version, channel, processor
    and country (each app once a day: shares, not people); and the weeks'
    new apps with how many were still in use 7 and 30 days later."""
    series = {}
    for key_b, ds in bucket_days.items():
        series[key_b] = {"part": key_b in parts, "apps": _apps_union(fields, ds, per_day, frozen),
                         "new": sum((per_day.get(d) or {}).get("apps_new", 0) for d in ds)}
    lists: dict = {k: {} for k in ("app_os", "app_versions", "app_channels", "app_cpu", "app_countries",
                                   "apps_new_os", "apps_new_countries")}
    for d in range_days:
        row = per_day.get(d) or {}
        for k, total in lists.items():
            _sum_into(total, row.get(k))
    systems = {x: _apps_union(fields, range_days, per_day, frozen, x) for x in APP_SYSTEMS}
    cohorts = stats.get("app_cohorts") or {}
    first = _week(range_days[0]) if range_days else ""
    # The way to the app, a week at a time: different visitors, downloads by
    # system, new apps by system and how many of those were still in use 7
    # and 30 days on - the weeks of the days asked, the newest 26 at most.
    by_week: dict = {}
    for d in range_days:
        by_week.setdefault(_week(d), []).append(d)
    weeks = []
    for w in sorted(by_week)[-26:]:
        ds = by_week[w]
        row = cohorts.get(w) if isinstance(cohorts.get(w), dict) else {}
        dl: dict = {}
        for d in ds:
            _sum_into(dl, (per_day.get(d) or {}).get("downloads"))
        u = _union(fields, ds, per_day, frozen)
        weeks.append({"week": w, "days": len(ds),
                      "visitors": u if u is not None else sum((per_day.get(d) or {}).get("visitors", 0) for d in ds),
                      "downloads": dl,
                      **{k: {x: int(n) for x, n in (row.get(k) or {}).items() if isinstance(n, (int, float))}
                         for k in ("new", "back7", "back30")}})
    weeks = [x for x in weeks if x["week"] >= first]
    own: dict = {}
    for d in range_days:
        _sum_into(own, (per_day.get(d) or {}).get("apps_own"))
    today = range_days[-1] if range_days else ""
    return {"since": stats.get("apps_since"),
            "own": own, "own_today": (per_day.get(today) or {}).get("apps_own") or {},
            "total": _apps_union(fields, range_days, per_day, frozen),
            "new": sum((per_day.get(d) or {}).get("apps_new", 0) for d in range_days),
            "systems": {x: n for x, n in systems.items() if n},
            "series": [dict(date=k, **v) for k, v in sorted(series.items())],
            "top": {k: _top(v) for k, v in lists.items()},
            "cohorts": weeks}


#: Where a tip leaves the site: a monthly support's Payment Link, GitHub's
#: sponsors (an "out" a page tells: its host alone).
TIP_HOSTS = ("buy.stripe.com", "checkout.stripe.com", "github.com")


def _kept_visits(stats_dir: str, days: list) -> list:
    """The visits still kept (STATS_VISITS_DAYS) of these days that had a
    page, likely robots left out."""
    kept = set(visit_days(stats_dir))
    return [v for d in days if d in kept for v in _visits_file(stats_dir, d)
            if isinstance(v, dict) and v.get("pages") and v.get("kind") != "robot"]


def tips(per_day: dict, days: list, visits_kept: list) -> dict:
    """The way to a tip over these days: the support page's views, the tip
    dialog opened and tips paid (the days' counts), and - from the visits
    still kept - those that came to the support page, by how they came (our
    own link's tag such as app-heart, else the way in), what they did there,
    and links to a monthly support or sponsors followed."""
    out = {"support_views": 0, "opened": 0, "paid": 0}
    for d in days:
        row = per_day.get(d) or {}
        out["support_views"] += (row.get("pages") or {}).get("/support/", 0)
        out["opened"] += (row.get("events") or {}).get("donate", 0)
        out["paid"] += (row.get("events") or {}).get("donated", 0)
    came: dict = {}
    first_page: dict = {}
    went: dict = {}
    reached = opened = 0
    for v in visits_kept:
        pages = [p[1] for p in v.get("pages") or () if isinstance(p, list) and len(p) > 1]
        dialog = any(isinstance(e, list) and e[1:2] == ["donate"] for e in v.get("events") or ())
        outs = [a[2] for a in v.get("acts") or () if isinstance(a, list) and len(a) > 2 and a[1] == "out"
                and a[2] in TIP_HOSTS]
        if "/support/" not in pages and not dialog and not outs:
            continue
        reached += 1
        opened += dialog
        how = v.get("source") or (v.get("ref") and v.get("channel", "") + " · " + v["ref"]) or v.get("channel") \
            or "Direct or unknown"
        came[how] = came.get(how, 0) + 1
        start = pages[0] if pages else ""
        first_page[start] = first_page.get(start, 0) + 1
        for h in set(outs):
            went[h] = went.get(h, 0) + 1
    out.update(visits=reached, visits_opened=opened, came=_top(came), started_on=_top(first_page), went=_top(went))
    return out


SUMMED = ("views", "visitors", "requests", "visits", "engaged", "bounces", "returning", "timed")


def _timed(row: dict) -> int:
    """Visits whose time is known. Days counted before that was kept took
    every visit as timed, and are read so."""
    return row["timed"] if "timed" in row else row.get("visits", 0)
LISTS = ("pages", "refs", "ref_pages", "channels", "sources", "langs", "os", "os_versions", "devices", "countries",
         "browsers", "browser_versions", "screens", "downloads", "files", "events",
         "updates", "update_files", "update_from", "update_own")


def _updates(row: dict) -> int:
    """The updates the app fetched for itself that day (stats_collect.py
    _app_update) - never among the downloads."""
    return sum((row.get("updates") or {}).values())


def _summed(per_day: dict, days: list) -> dict:
    out = dict.fromkeys((*SUMMED, "downloads", "updates"), 0)
    for d in days:
        row = per_day.get(d) or {}
        for k in SUMMED:
            out[k] += _timed(row) if k == "timed" else row.get(k, 0)
        out["downloads"] += sum((row.get("downloads") or {}).values())
        out["updates"] += _updates(row)
    return out


def counted_since(stats: dict, per_day: dict, stats_dir: str) -> dict:
    """The first day each thing was counted, None where nothing is yet:
    visits, downloads, the app's copies told apart by the server ("apps")
    and by their own words ("copies"), the robots by today's rules, and the
    oldest visit still kept one by one."""
    def first(has) -> str | None:
        return min((d for d, row in per_day.items() if has(row)), default=None)
    return {"visits": first(lambda r: r.get("visitors")), "downloads": first(lambda r: r.get("downloads")),
            "apps": stats.get("apps_since"), "copies": stats.get("count_since"),
            "robots": stats.get("rules_since"), "kept": min(visit_days(stats_dir), default=None)}


def data(days: int, stats_dir: str, downloads_json: str, key: str, api_version: str = "") -> dict:
    """The numbers for the last *days* days (0: all of them): totals and
    the same span before it, a series per day - per week for a year, per
    month for longer - the top lists, the donations, and every calendar
    year side by side. Unique visitors are counted across the days. Likely
    robots are left out of every count, and told apart in "judged"."""
    days = days if days in RANGES else 30
    stats = _load(os.path.join(stats_dir, "stats.json"), {"days": {}})
    fields = _Fields(_sketches())
    frozen = _load(os.path.join(stats_dir, "uniques-months.json"), {})
    per_day = {d: _net(row) for d, row in (stats.get("days") or {}).items()}
    today = datetime.now().astimezone().date()  # the server's day, as the logs' dates
    # A day before counting began is no day of none: the period then begins
    # with the first day counted (and "asked" says what was asked for).
    asked = today - timedelta(days=days - 1) if days else None
    first = date.fromisoformat(min(per_day)) if per_day else asked or today
    first = max(first, asked) if asked else first
    span = (today - first).days + 1
    step = "day" if span <= 120 else "week" if span <= 550 else "month"

    sums: dict = {k: {} for k in LISTS}
    since = counted_since(stats, per_day, stats_dir)
    totals = dict.fromkeys(SUMMED, 0)
    buckets: dict = {}
    bucket_days: dict = {}
    range_days = []
    for i in range(span):
        d = first + timedelta(days=i)
        iso = d.isoformat()
        range_days.append(iso)
        row = per_day.get(iso) or {}
        dl = sum((row.get("downloads") or {}).values())
        key_b = _bucket(d, step).isoformat()
        b = buckets.setdefault(key_b, {"views": 0, "visitors": 0, "downloads": 0})
        bucket_days.setdefault(key_b, []).append(iso)
        b["views"] += row.get("views", 0)
        b["visitors"] += row.get("visitors", 0)
        b["downloads"] += dl
        for k in SUMMED:
            totals[k] += _timed(row) if k == "timed" else row.get(k, 0)
        totals["downloads"] = totals.get("downloads", 0) + dl
        totals["updates"] = totals.get("updates", 0) + _updates(row)
        for k, total in sums.items():
            _sum_into(total, row.get(k))
    if step != "day":                           # a week's or month's different visitors
        for key_b, ds in bucket_days.items():
            u = _union(fields, ds, per_day, frozen)
            if u is not None:
                buckets[key_b]["visitors"] = u
    def part(key_b: str) -> bool:
        """A point that does not hold all of its day, week or month."""
        d = date.fromisoformat(key_b)
        full = 1 if step == "day" else 7 if step == "week" else (_bucket(d + timedelta(days=32), "month") - d).days
        return today.isoformat() in bucket_days[key_b] or len(bucket_days[key_b]) < full
    series = [dict(date=k, part=part(k), **v) for k, v in sorted(buckets.items())]
    totals["unique"] = _union(fields, range_days, per_day, frozen)

    judged = _judged(fields, range_days, per_day, frozen)
    if totals["unique"] is not None:            # two estimates, never one past the other
        judged["people"] = min(judged["people"], totals["unique"])

    # The comparison: this period's whole days (today is not over) against as
    # many just before it - and only where all of those were counted, or the
    # change would be the counting's own beginning.
    whole = before = None
    prev_days = [(asked - timedelta(days=i)).isoformat() for i in range(1, days)] if asked else []
    if prev_days and per_day and min(per_day) <= prev_days[-1]:
        whole, before = (_summed(per_day, ds) for ds in (range_days[:-1], prev_days))
        # Days judged by the rules of before on one side alone: a part of the
        # change can be the robots' (trends.py says it the same way).
        before["rules"] = bool(since["robots"] and prev_days[-1] < since["robots"])

    don = donations(key, api_version)
    # A payment comes from Stripe, which knew of them before anything was counted.
    begin = datetime.combine(asked, datetime.min.time()).astimezone().timestamp() if asked else 0
    in_range = [r for r in don.get("list", []) if r["t"] >= begin]
    by_cur: dict = {}
    for r in in_range:
        by_cur[r["currency"]] = by_cur.get(r["currency"], 0) + r["amount"]
    all_cur: dict = {}
    for r in don.get("list", []):
        all_cur[r["currency"]] = all_cur.get(r["currency"], 0) + r["amount"]

    years: dict = {}

    def year_row(y: str) -> dict:
        return years.setdefault(y, {"views": 0, "visitors": 0, "downloads": 0, "donations": 0,
                                    "sums": {}, "days": []})
    for d, row in per_day.items():
        y = year_row(d[:4])
        y["views"] += row.get("views", 0)
        y["visitors"] += row.get("visitors", 0)
        y["downloads"] += sum((row.get("downloads") or {}).values())
        y["days"].append(d)
    for r in don.get("list", []):
        y = year_row(str(datetime.fromtimestamp(r["t"]).astimezone().year))
        y["donations"] += 1
        y["sums"][r["currency"]] = y["sums"].get(r["currency"], 0) + r["amount"]
    for y in years.values():
        y["unique"] = _union(fields, y.pop("days"), per_day, frozen)

    dl_all = _load(downloads_json, {})
    kept_visits = _kept_visits(stats_dir, range_days)
    # The exact pages that linked here: kept with each visit for its days
    # (stats_collect.at_rest), never in the days' counts - so of the visits
    # still kept alone.
    ref_pages: dict = {}
    for v in kept_visits:
        if v.get("ref_page"):
            ref_pages[v["ref_page"]] = ref_pages.get(v["ref_page"], 0) + 1
    sums["ref_pages"] = ref_pages
    return {
        "apps": apps(fields, per_day, frozen, range_days, bucket_days, stats,
                     {x["date"] for x in series if x["part"]}),
        "installs": installs(per_day, range_days, stats, datetime.now(timezone.utc).date().isoformat()),
        "tips": tips(per_day, range_days, kept_visits),
        "by_channel": by_channel(stats_dir, first.isoformat(), today.isoformat()),
        "days": days,
        "first": first.isoformat(),
        "counted": span,                        # days of the period since counting began
        "since": since,
        "step": step,
        "updated": stats.get("updated"),
        "geo": bool(stats.get("geo")),
        "trouble": _trouble(),
        "today": {k: (per_day.get(today.isoformat()) or {}).get(k, 0) for k in ("views", "visitors")},
        "totals": totals,
        "judged": judged,
        "whole": whole,
        "before": before,
        "series": series,
        "top": {k: _top(v) for k, v in sums.items()},
        "years": [dict(year=k, **v) for k, v in sorted(years.items(), reverse=True)],
        "downloads_all_time": int(sum(v for v in dl_all.values() if isinstance(v, (int, float))))
                              if isinstance(dl_all, dict) else 0,
        "donations": {
            "error": don.get("error"),
            "count": len(in_range),
            "sums": by_cur,
            "count_all": len(don.get("list", [])),
            "sums_all": all_cur,
            "recent": don.get("list", [])[:25],
        },
    }


# -- visits by how they came -------------------------------------------------------

def by_channel(stats_dir: str, first: str, last: str) -> list:
    """Per way in (search, social...): visits, and how many of them read more
    than one page, downloaded, opened the donate dialog - from the visits
    kept in detail (STATS_VISITS_DAYS) and, before them, the days' own
    counts of them."""
    rows: dict = {}

    def add(channel: str, pages: int, secs: int, downloaded: bool, donate: bool, timed: bool) -> None:
        r = rows.setdefault(channel or "Direct or unknown",
                            {"visits": 0, "more": 0, "time": 0, "timed": 0, "downloaded": 0, "donate": 0})
        r["visits"] += 1
        r["more"] += pages > 1
        r["time"] += secs if timed else 0
        r["timed"] += timed
        r["downloaded"] += downloaded
        r["donate"] += donate
    from analysis import whole
    for day in visit_days(stats_dir):
        if first <= day <= last:
            for v in whole(_visits_file(stats_dir, day)):   # a file fetched later is its visit's
                if v.get("pages") and v.get("kind") != "robot":
                    add(v.get("channel", ""), len(v["pages"]), v.get("time", 0), bool(v.get("downloads")),
                        any(e[1] == "donate" for e in v.get("events") or []), v.get("time", 0) > 0)
    # A day whose visits are gone: its counts per way in (stats_collect.funnel_of).
    kept = set(visit_days(stats_dir))
    stats = _load(os.path.join(stats_dir, "stats.json"), {"days": {}})
    for day, row in (stats.get("days") or {}).items():
        if not (first <= day <= last) or day in kept or not isinstance(row, dict):
            continue
        for channel, f in (row.get("funnel") or {}).items():
            if not (isinstance(f, list) and len(f) == 6 and all(isinstance(n, int) for n in f)):
                continue
            r = rows.setdefault(channel or "Direct or unknown",
                                {"visits": 0, "more": 0, "time": 0, "timed": 0, "downloaded": 0, "donate": 0})
            for k, n in zip(("visits", "more", "time", "timed", "downloaded", "donate"), f, strict=True):
                r[k] += max(0, n)
    return sorted(([k, v] for k, v in rows.items()), key=lambda kv: -kv[1]["visits"])


# -- the visitor log ----------------------------------------------------------------

def _visits_file(stats_dir: str, day: str, folder: str = "visits") -> list:
    try:
        with open(os.path.join(stats_dir, folder, day + ".json"), encoding="utf-8") as fh:
            got = json.load(fh)
        return got if isinstance(got, list) else []
    except (OSError, ValueError):
        return []


def visit_days(stats_dir: str, folder: str = "visits") -> list:
    try:
        names = os.listdir(os.path.join(stats_dir, folder))
    except OSError:
        return []
    return sorted((n[:10] for n in names if n.endswith(".json") and len(n) == 15), reverse=True)


def _update_rows(stats_dir: str, day: str) -> list:
    """The app's own updates of a day (stats_collect.py: STATS_DIR/updates),
    as rows of the visitor log: type "update", their time as a start."""
    return [dict(u, day=day, type="update", start=u.get("t") or 0)
            for u in _visits_file(stats_dir, day, "updates") if isinstance(u, dict) and u.get("file")]


SPANS = ("day", "week", "month", "year")


def _span_start(d: date, span: str) -> date:
    if span == "week":
        return d - timedelta(days=d.weekday())
    if span == "month":
        return d.replace(day=1)
    if span == "year":
        return d.replace(month=1, day=1)
    return d


def _span_end(start: date, span: str) -> date:
    if span == "week":
        return start + timedelta(days=6)
    if span == "month":
        return (start.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    if span == "year":
        return start.replace(month=12, day=31)
    return start


def download_counts(stats_dir: str, downloads_json: str) -> dict:
    """Downloads today, yesterday, this week (from Monday), this month and
    this year - likely robots left out, as everywhere else - with the day
    each period starts on; and the site's own counter over all time, which
    began before the statistics and counts robots too."""
    per_day = _load(os.path.join(stats_dir, "stats.json"), {"days": {}}).get("days") or {}
    today = datetime.now().astimezone().date()

    def since(first: date) -> int:
        n, d = 0, first
        while d <= today:
            row = per_day.get(d.isoformat())
            if row:
                n += sum((_net(row).get("downloads") or {}).values())
            d += timedelta(days=1)
        return n
    yday = today - timedelta(days=1)
    out = {"since": min(per_day) if per_day else today.isoformat()}
    out["today"] = {"n": since(today), "day": today.isoformat()}
    row = per_day.get(yday.isoformat())
    out["yesterday"] = {"n": sum((_net(row).get("downloads") or {}).values()) if row else 0, "day": yday.isoformat()}
    for span in ("week", "month", "year"):
        first = _span_start(today, span)
        out[span] = {"n": since(first), "day": first.isoformat()}
    dl_all = _load(downloads_json, {})
    out["all"] = int(sum(v for v in dl_all.values() if isinstance(v, (int, float)))) if isinstance(dl_all, dict) else 0
    return out


LIVE_WINDOW = 300          # seconds: a visitor seen this recently is "on the site now"


def live(stats_dir: str, downloads_json: str) -> dict:
    """What the admin page asks every few seconds: the downloads by period,
    today's visitors and page views, the visitors seen in the last five
    minutes and the newest downloads of today - likely robots left out."""
    now = time.time()
    today = datetime.now().astimezone().date()
    raw = _visits_file(stats_dir, today.isoformat())
    # Changes whenever today's visits do (a new one, a page, a download, the
    # seconds a leave adds, a visit judged anew): the page then fetches the
    # view it shows again, and not otherwise.
    rev = "{}.{}.{}.{}.{}.{}".format(len(raw), sum(len(v.get("pages") or ()) for v in raw),
                                      sum(len(v.get("downloads") or ()) for v in raw),
                                      sum(v.get("time") or 0 for v in raw), max((v.get("end", 0) for v in raw), default=0),
                                      sum(1 for v in raw if v.get("kind") == "robot"))
    vs = [v for d in (today - timedelta(days=1), today) for v in _visits_file(stats_dir, d.isoformat())
          if v.get("kind") != "robot"]
    # Who is here now is in the collector's memory, to the second; the
    # visits kept on disk say when only to the ten minutes.
    try:
        import stats_collect
        here_n = stats_collect.here_now(LIVE_WINDOW, now)
    except Exception:  # noqa: BLE001 - the kept visits instead
        here_n = None
    if here_n is None:
        here_n = len({v.get("id") for v in vs if (v.get("pages") or v.get("downloads"))
                      and now - v.get("end", 0) <= LIVE_WINDOW})
    recent = sorted(([d[0], d[1], v.get("country", "")] for v in vs for d in v.get("downloads") or ()
                     if isinstance(d, list) and len(d) > 1), reverse=True)[:5]
    stats = _load(os.path.join(stats_dir, "stats.json"), {"days": {}})
    row = _net((stats.get("days") or {}).get(today.isoformat()) or {})
    own = sum((row.get("update_own") or {}).values())
    rev += f".{_updates(row)}.{own}"            # an update makes no visit
    st = _load(os.path.join(stats_dir, "state.json"), {})
    upd = sorted((r for r in (st.get("recent_updates") or []) if isinstance(r, list) and len(r) >= 5),
                 key=lambda r: r[0] or 0, reverse=True)[:5]
    return {"at": int(now), "rev": rev, "updated": stats.get("updated"), "window": LIVE_WINDOW, "here": here_n,
            "today": {"visitors": row.get("visitors", 0), "views": row.get("views", 0), "updates": _updates(row),
                      "updates_own": own},
            "recent": recent, "updates_recent": upd, "dl": download_counts(stats_dir, downloads_json)}


def visits(stats_dir: str, day: str, span: str = "day") -> dict:
    """The visits of one day, week, month or year, newest first, one by one
    for the last STATS_VISITS_DAYS days - none is kept as a row before that
    (only the days' counts). "periods" are the starts of the spans that
    have any."""
    span = span if span in SPANS else "day"
    try:
        at = date.fromisoformat(day)
    except ValueError:
        at = datetime.now().astimezone().date()
    detailed = visit_days(stats_dir)
    kept = set(detailed)
    updated = set(visit_days(stats_dir, "updates"))
    periods = sorted({_span_start(date.fromisoformat(d), span).isoformat() for d in kept | updated},
                     reverse=True)
    start = _span_start(at, span)
    end = _span_end(start, span)
    lst: list = []
    d = start
    while d <= end:
        iso = d.isoformat()
        if iso in kept:
            lst += [dict(v, day=iso) for v in _visits_file(stats_dir, iso) if v.get("pages") or v.get("downloads")]
        if iso in updated:
            lst += _update_rows(stats_dir, iso)
        d += timedelta(days=1)
    lst.sort(key=lambda v: (v.get("day", ""), v.get("start", 0)), reverse=True)
    return {"span": span, "day": start.isoformat(), "end": end.isoformat(), "periods": periods,
            "days": detailed, "visits": lst}


def visitor(stats_dir: str, vid: str) -> dict:
    """Every visit kept of one visitor - its name holds for one calendar
    month (stats_collect.month_id) - newest first."""
    vid = "".join(c for c in vid if c in "0123456789abcdef")[:12]
    out = []
    for day in visit_days(stats_dir):
        out += [dict(v, day=day) for v in _visits_file(stats_dir, day) if v.get("id") == vid]
    out.sort(key=lambda v: -v.get("start", 0))
    return {"id": vid, "visits": out}


# -- the visitor log by one row of the overview --------------------------------------

# Each of the overview's lists, and what of a visit it counted. A visitor's
# country, browser and the rest were counted on a page they opened, so only
# visits with a page match those; downloads match by what was downloaded.
FIND_BY = ("country", "channel", "ref", "source", "page", "lang", "os_version", "browser",
           "browser_version", "device", "screen", "download", "file")
_PLAIN = {"ref": "ref", "source": "source", "os_version": "os", "browser": "browser", "device": "device"}


def _counted_under(v: dict, by: str, value: str) -> bool:
    from stats_collect import platform_of, screen_of
    if by == "download":
        return any(platform_of(d[1]) == value for d in v.get("downloads") or ())
    if by == "file":
        return any(d[1] == value for d in v.get("downloads") or ())
    if not v.get("pages"):
        return False
    if by == "page":
        return any(p[1] == value for p in v["pages"])
    if by == "country":
        return (v.get("country") or "unknown") == value
    if by == "channel":
        return (v.get("channel") or "Direct or unknown") == value
    if by == "lang":
        lang = v.get("lang") or ""
        return (lang if re.fullmatch(r"[a-z]{2,3}", lang) else "en") == value
    if by == "browser_version":
        return f"{v.get('browser') or ''} {v.get('bv') or ''}".strip() == value
    if by == "screen":
        size = v.get("screen") or ""
        return (screen_of(*size.split("\u00d7"))[1] if size.count("\u00d7") == 1 else size) == value
    return (v.get(_PLAIN[by]) or "") == value


def find(stats_dir: str, by: str, value: str, days: int) -> dict:
    """The kept visits of the last *days* days (0: all kept), newest first,
    that the overview's list *by* counted under *value* - likely robots
    included and marked, as in the day's log."""
    out: list = []
    if by in FIND_BY and value:
        today = datetime.now().astimezone().date()
        first = (today - timedelta(days=days - 1)).isoformat() if days > 0 else ""
        for day in visit_days(stats_dir):
            if day < first:
                continue
            out += [dict(v, day=day) for v in _visits_file(stats_dir, day)
                    if (v.get("pages") or v.get("downloads")) and _counted_under(v, by, value)]
        out.sort(key=lambda v: -v.get("start", 0))
    return {"by": by, "value": value, "visits": out}


# -- builds: the release and the test builds, for the Builds tab -----------------

GITHUB_RELEASES = "https://api.github.com/repos/slimture/dopeIPTV/releases?per_page=30"
NIGHTLY_TAG = re.compile(r"^nightly-\d+(?:\.\d+){3}$")
_BUILDS: dict = {"at": 0.0, "list": None, "error": ""}
_BUILDS_LOCK = threading.Lock()


def _build_asset(a: dict) -> dict | None:
    name = str(a.get("name") or "").rsplit("/", 1)[-1]
    if not name or name.startswith(".") or (a.get("state") or "uploaded") != "uploaded":
        return None
    if name.startswith("SHA256SUMS"):              # the signed list, for the app
        return None
    sha = str(a.get("sha256") or a.get("digest") or "")
    return {"name": name, "size": int(a.get("size") or 0),
            "sha256": sha.split(":", 1)[1] if sha.startswith("sha256:") else sha,
            # Through /dl.php like the site's own links: a test build's file is
            # sent on to GitHub there, and a tester's download is counted.
            "url": "/dl.php?f=" + urllib.parse.quote(name)}


def _test_builds(keep: int) -> list:
    req = urllib.request.Request(GITHUB_RELEASES, headers={
        "Accept": "application/vnd.github+json", "User-Agent": "dopeiptv.org admin"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        body = json.loads(resp.read() or b"[]")
    rows = [r for r in body if isinstance(r, dict) and r.get("prerelease") and not r.get("draft")
            and NIGHTLY_TAG.match(str(r.get("tag_name") or ""))]
    # The highest version first: created_at is the date of the commit a
    # release was made from, the same for two builds of one commit.
    rows.sort(key=lambda r: tuple(int(x) for x in str(r["tag_name"])[len("nightly-"):].split(".")),
              reverse=True)
    out = []
    for r in rows[:keep]:
        notes = str(r.get("body") or "")
        commit = re.search(r"\bat `?([0-9a-f]{7,40})`?", notes)
        out.append({"version": str(r["tag_name"])[len("nightly-"):],
                    "published_at": r.get("published_at") or r.get("created_at"),
                    "html_url": str(r.get("html_url") or ""),
                    "commit": commit.group(1) if commit else "",
                    "changes": [ln[2:].strip() for ln in notes.splitlines() if ln.startswith("- ")][:40],
                    "assets": [x for x in map(_build_asset, r.get("assets") or []) if x]})
    return out


def builds(site_dir: str, max_age: int = 120, keep: int = 10) -> dict:
    """The release the site offers (public/releases.json) and the newest
    *keep* test builds on GitHub, each file with a link through /dl.php;
    which test build the app's Test builds channel offers (nightly.json).
    GitHub is asked at most every *max_age* seconds; when it cannot be, the
    last list it gave stays, with the error beside it."""
    rel = _load(os.path.join(site_dir, "public", "releases.json"), {})
    release = None
    if isinstance(rel, dict) and rel.get("version"):
        release = {"version": str(rel["version"]), "published_at": rel.get("published_at"),
                   "html_url": str(rel.get("html_url") or ""),
                   "assets": [x for x in map(_build_asset, rel.get("assets") or []) if x]}
    offered = _load(os.path.join(site_dir, "public", "nightly.json"), {})
    with _BUILDS_LOCK:
        fresh = _BUILDS["list"] is not None and time.time() - _BUILDS["at"] < max_age
    if not fresh:
        try:
            got = _test_builds(keep)
            with _BUILDS_LOCK:
                _BUILDS.update(at=time.time(), list=got, error="")
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as e:
            msg = getattr(e, "reason", None) or str(e)
            with _BUILDS_LOCK:
                _BUILDS.update(at=time.time(), error=f"GitHub: {msg}"[:200])
    with _BUILDS_LOCK:
        tests, error, at = _BUILDS["list"] or [], _BUILDS["error"], _BUILDS["at"]
    return {"release": release, "tests": tests, "error": error, "checked": int(at),
            "offered": str(offered.get("version") or "") if isinstance(offered, dict) else ""}
