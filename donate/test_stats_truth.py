#!/usr/bin/env python3
"""Whether Statistics, Trends and Analysis say what happened.

Two invented worlds, each with its answers worked out from the invented
people themselves - never with the code that is tested:

- ten days of the web server's own lines through the whole chain (collector,
  the day's counts, the kept visits, the admin page's numbers): people who
  move, people who only read, a file fetched later, one who downloads twice,
  and a robot of every kind there is a rule for;
- four hundred days of counts, with months whose marks are gone, days
  nobody was counted and a today not over: every period, every point of every
  chart, every list, every comparison.

A sum must be exact. Different visitors over several days are counted by
sketches (sketch.py), and part of a month long gone is worked out: those are
held to a few per cent, and never past what they can be.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import sys
import tempfile
from collections import Counter
from datetime import date, datetime, timedelta
from urllib.parse import quote

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from test_stats_robust import CHROME, UA, _module, _run, _write  # noqa: E402

OLD = CHROME.replace("Chrome/142", "Chrome/88")
FILE = "dopeIPTV-2.0.4-x86_64.AppImage"
LANDS = ["SE", "DE", "US"]
NOW = datetime.now().astimezone().replace(microsecond=0)
# A visit begun just now must not end in the future or on another day.
NOON = NOW.replace(hour=12, minute=0, second=0)


def _line(u: str, ua: str, ip: str, at: datetime, status: int = 204, method: str = "POST") -> str:
    return json.dumps({"ip": ip, "t": at.isoformat(timespec="seconds"), "m": method, "u": u, "s": status, "a": ua, "l": "en"})


def _view(page: str, ua: str, ip: str, at: datetime, screen: str = "&w=1920&h=1080", more: str = "") -> str:
    return _line(f"/hit?p={quote(page, safe='')}&ev=view&r=&l=en&bl=en-GB{screen}{more}", ua, ip, at)


def _dl(ua: str, ip: str, at: datetime) -> str:
    return (f'10.0.1.3 - - [{at.strftime("%d/%b/%Y:%H:%M:%S %z")}] "GET /dl.php?f={FILE} HTTP/1.0" 302 0 "-" '
            f'"{ua}" "{ip}"')


def _land(ip: str) -> str:
    return LANDS[int(ip.split(".")[3]) % 3]


class _Geo:
    def country(self, ip: str) -> str:
        return _land(ip)


def _ten_days():
    """The lines of ten days, and what each day's right answer is."""
    pages, files, right = [], [], {}
    for ago in range(9, -1, -1):
        at = NOON - timedelta(days=ago)
        r = right[at.date().isoformat()] = {
            "views": 0, "visits": 0, "ids": set(), "sure": set(), "robots": set(), "downloads": 0, "timed": 0,
            "engaged": 0, "bounces": 0, "countries": Counter(), "pages": Counter(), "entries": Counter(),
            "dl_countries": Counter(), "robot_views": 0, "robot_downloads": 0}

        def person(ip: str, sure: bool, seen: list, secs: int, dls: int, r=r) -> None:
            r["views"] += len(seen)
            r["visits"] += 1
            r["ids"].add(ip)
            if sure:
                r["sure"].add(ip)
            r["countries"][_land(ip)] += 1
            r["pages"].update(seen)
            r["entries"][seen[0]] += 1
            if secs:
                r["timed"] += 1
                r["engaged"] += secs
                r["bounces"] += len(seen) == 1 and secs < 10
            if dls:
                r["downloads"] += dls
                r["dl_countries"][_land(ip)] += dls

        def robot(ip: str, views: int, dls: int = 0, r=r) -> None:
            if views:
                r["robots"].add(ip)
            r["robot_views"] += views
            r["robot_downloads"] += dls
        # Three who come every day, read two pages, move, and stay a while;
        # the first downloads - the same file twice in a minute, which is one.
        for p in range(3):
            ip = f"81.2.60.{10 + p}"
            pages += [_line("/", UA, ip, at, 200, "GET"), _view("/", UA, ip, at),
                      _line("/hit?p=%2F&ev=act", UA, ip, at + timedelta(seconds=3)),
                      _view("/help/", UA, ip, at + timedelta(seconds=20)),
                      _line("/hit?p=%2Fhelp%2F&ev=leave&t=40", UA, ip, at + timedelta(seconds=60))]
            if p == 0:
                files += [_dl(UA, ip, at + timedelta(seconds=30)), _dl(UA, ip, at + timedelta(seconds=35))]
            person(ip, True, ["/", "/help/"], 40, int(p == 0))
        # New ones each day: one glance of four seconds, one who says nothing
        # when leaving, one in a new Chrome who fetches a file two hours later.
        ip = f"81.3.{ago}.1"
        pages += [_view("/", UA, ip, at), _line("/hit?p=%2F&ev=leave&t=4", UA, ip, at + timedelta(seconds=4))]
        person(ip, False, ["/"], 4, 0)
        ip = f"81.3.{ago}.2"
        pages.append(_view("/features/", UA, ip, at))
        person(ip, False, ["/features/"], 0, 0)
        ip = f"81.3.{ago}.3"
        pages += [_view("/", CHROME, ip, at - timedelta(hours=3)),
                  _line("/hit?p=%2F&ev=act", CHROME, ip, at - timedelta(hours=3))]
        files.append(_dl(CHROME, ip, at - timedelta(hours=1)))
        person(ip, True, ["/"], 0, 1)
        # And the robots: no screen's browser, a data centre, a made-up
        # screen, a browser years old, a file read off the page's text.
        pages.append(_view("/", CHROME, f"81.4.{ago}.1", at, more="&hl=1"))
        files.append(_dl(CHROME, f"81.4.{ago}.1", at + timedelta(seconds=5)))
        robot(f"81.4.{ago}.1", 1, 1)
        pages += [_view("/", CHROME, f"81.5.{ago}.1", at), _view("/help/", CHROME, f"81.5.{ago}.1", at + timedelta(seconds=9))]
        robot(f"81.5.{ago}.1", 2)
        pages.append(_view("/", CHROME, f"81.6.{ago}.1", at, screen="&w=800&h=600"))
        robot(f"81.6.{ago}.1", 1)
        pages.append(_view("/", OLD, f"81.7.{ago}.1", at))
        robot(f"81.7.{ago}.1", 1)
        files.append(_dl(CHROME, f"81.8.{ago}.1", at))
        robot(f"81.8.{ago}.1", 0, 1)
        # A person in a data centre (a VPN) who moves is a person.
        ip = f"81.5.{ago}.2"
        pages += [_view("/server/", UA, ip, at), _line("/hit?p=%2Fserver%2F&ev=act", UA, ip, at + timedelta(seconds=2))]
        person(ip, True, ["/server/"], 0, 0)
    return pages, files, right


def _together(right: dict, days: int) -> dict:
    first = (NOW.date() - timedelta(days=days - 1)).isoformat()
    rows = {d: r for d, r in right.items() if d >= first}
    out = {k: sum(r[k] for r in rows.values()) for k in
           ("views", "visits", "downloads", "timed", "engaged", "bounces", "robot_views", "robot_downloads")}
    out["visitors"] = sum(len(r["ids"]) for r in rows.values())
    for k in ("countries", "pages", "entries", "dl_countries"):
        out[k] = dict(sum((r[k] for r in rows.values()), Counter()))
    for k in ("ids", "sure", "robots"):                 # a mark is its month's own
        out[k] = sum(len(set().union(*(r[k] for d, r in rows.items() if d[:7] == m))) for m in {d[:7] for d in rows})
    return out


def test_what_happened_is_what_the_admin_page_says():
    sc, root = _module()
    sc._swap_holds = lambda: False
    sc.geo = lambda: _Geo()
    sc.hosting = lambda ip: ip.startswith("81.5.")
    pages, files, right = _ten_days()
    # As they come: a day at a time in the order of the day, several runs.
    pages.sort(key=lambda x: json.loads(x)["t"])
    for i in range(0, len(pages), 40):
        _write(root, "stats.log", pages[i:i + 40])
        _run(sc)
    _write(root, "dl.log", files)
    _run(sc)
    import admin
    import analysis
    import trends
    folder = os.path.join(root, "stats")
    for days in (7, 30):
        want, got = _together(right, days), admin.data(days, folder, os.path.join(root, "none.json"), "")
        for k in ("views", "visitors", "visits", "downloads", "timed", "engaged", "bounces"):
            assert got["totals"][k] == want[k], (days, k, got["totals"][k], want[k])
            if k in ("views", "visitors", "downloads"):
                assert sum(p[k] for p in got["series"]) == want[k], (days, k, "the chart")
        assert got["totals"]["unique"] == want["ids"]
        assert got["judged"]["people"] == want["sure"] and got["judged"]["robots"] == want["robots"]
        assert got["judged"]["views"] == want["robot_views"] and got["judged"]["downloads"] == want["robot_downloads"]
        for k in ("countries", "pages"):
            assert dict(got["top"][k]) == want[k], (days, k)
        assert dict(got["top"]["downloads"]) == {"Linux": want["downloads"]}
        assert sum(r["visits"] for _, r in got["by_channel"]) == want["visits"]
        assert sum(r["downloaded"] for _, r in got["by_channel"]) == want["downloads"]
        assert got["counted"] == min(days, 10) and len(got["series"]) == min(days, 10)
        # Analysis: the same visits, one by one.
        res = analysis.rows(folder, days)
        at = {k: i for i, k in enumerate(res["fields"])}
        rows = [r for r in res["rows"] if r[at["kind"]] != "robot"]
        assert len(rows) == want["visits"]
        assert sum(r[at["pages"]] for r in rows) == want["views"]
        assert sum(r[at["dls"]] for r in rows) == want["downloads"]
        assert sum(r[at["time"]] for r in rows) == want["engaged"]
        assert len({(r[at["day"]][:7], r[at["id"]]) for r in rows}) == want["ids"]
        assert dict(Counter(r[at["country"]] for r in rows)) == want["countries"]
        assert res["since"] == min(d for d in right if d >= res["first"])
    all_of = _together(right, 90)
    got = trends.view(folder, 90, "week")
    M, L = got["measures"], got["lists"]
    assert M["downloads"]["total"] == sum(p[0] for p in M["downloads"]["points"]) == all_of["downloads"]
    assert M["visitors"]["total"] == all_of["ids"]
    for k in ("countries", "entries", "dl_countries"):
        assert {r[0]: r[1] for r in L[k]["rows"]} == all_of[k], k
        assert all(sum(r[4]) == r[1] for r in L[k]["rows"]), k
    # Ten days are not enough to set seven against seven.
    assert M["visitors"]["compare"] is None and L["countries"]["compare"] is None
    assert got["since"]["visits"] == got["since"]["kept"] == min(right)
    why = Counter(v["why"] for d in right for v in admin._visits_file(folder, d) if v["kind"] == "robot")
    assert why == {"headless": 10, "dc": 10, "screen": 10, "old": 10, "no-page": 10}, why


# -- four hundred days -------------------------------------------------------------

DAYS = 400
GONE = (57, 58, 200)                    # days ago the server was down: nothing counted
LONG_FILES = {"Linux": FILE, "Windows": "dopeIPTV-2.0.4-windows-x64.zip", "macOS": "dopeIPTV-2.0.4-macOS-arm64.dmg"}


def _mark(day: str, who: str) -> str:
    return hashlib.sha256(f"{day[:7]}:{who}".encode()).hexdigest()[:12]


def _long(folder: str, today: date) -> dict:
    """The day rows as the collector writes them, and {day: [people]}."""
    import sketch
    import stats_collect as sc
    rnd = random.Random(11)
    world: dict = {}
    stats: dict = {"days": {}}
    sketches: dict = {}
    seen: dict = {}
    for i in range(DAYS):
        ago = DAYS - 1 - i
        d = today - timedelta(days=ago)
        iso = d.isoformat()
        if ago in GONE:
            continue
        n = (25 + i // 8 + rnd.randint(0, 10)) // (3 if ago == 0 else 1)
        people = [{"who": p, "views": rnd.randint(1, 4), "land": LANDS[p % 3],
                   "dl": rnd.choice(list(LONG_FILES)) if rnd.random() < .15 else ""} for p in rnd.sample(range(1200), n)]
        robots = [{"who": 9000 + p, "views": 1, "land": "US", "dl": ""} for p in rnd.sample(range(90), 5)]
        copies = [c for c in range(250) if c <= i * 250 // DAYS and rnd.random() < .4]
        world[iso] = {"people": people, "copies": copies, "new": 0}
        row: dict = {"views": 0, "visitors": 0, "requests": 0, "returning": 0}
        for r in people + robots:
            row["views"] += r["views"]
            row["visitors"] += 1
            for k, name in (("countries", r["land"]), ("channels", "Search"), ("downloads", r["dl"])):
                if name:
                    sc._bump(row.setdefault(k, {}), name)
        row["robots"] = {"visitors": 5, "views": 5, "visits": 5, "returning": 0,
                         "lists": {"countries": {"US": 5}, "channels": {"Search": 5}}}
        row.update(visits=len(people), people=len(people), timed=0, engaged=0, bounces=0, apps=len(copies),
                   app_countries=dict(Counter(LANDS[c % 3] for c in copies)), count={"day": len(copies)})
        for c in copies:
            if c not in seen:
                seen[c] = iso
                world[iso]["new"] += 1
                sc._bump(row["count"], "new")
                sc._bump(stats.setdefault("count_cohorts", {}).setdefault(iso[:7], {}), "started")
            if world.setdefault("months", {}).setdefault((c, iso[:7]), iso) == iso:
                sc._bump(stats["count_cohorts"].setdefault(seen[c][:7], {}).setdefault("months", {}), iso[:7])
        stats["days"][iso] = row
        real = [_mark(iso, str(r["who"])) for r in people]
        sketches[iso] = {"u": sketch.encode(sketch.of(real + [_mark(iso, str(r["who"])) for r in robots])),
                         "n": sketch.encode(sketch.of(real)), "p": sketch.encode(sketch.of(real)),
                         "a": sketch.encode(sketch.of(_mark(iso, f"app{c}") for c in copies))}
    world["seen"] = seen
    first = (today - timedelta(days=DAYS - 1)).isoformat()
    stats.update(apps_since=first, count_since=first, rules_since=(today - timedelta(days=40)).isoformat())
    frozen: dict = {}
    sc.freeze_months(sketches, frozen, today)
    os.makedirs(folder, exist_ok=True)
    for name, what in (("stats.json", stats), ("uniques-months.json", frozen)):
        with open(os.path.join(folder, name), "w", encoding="utf-8") as fh:
            json.dump(what, fh)
    sc._SKETCHES.clear()
    sc._SKETCHES.update(sketches)
    assert frozen, "months whose marks are gone are part of what is tested"
    return world


def _of(world: dict, days: list) -> dict:
    ds = [d for d in days if d in world]
    people = [(d, r) for d in ds for r in world[d]["people"]]
    return {"views": sum(r["views"] for _, r in people), "visitors": len(people),
            "downloads": sum(bool(r["dl"]) for _, r in people),
            "countries": dict(Counter(r["land"] for _, r in people)),
            "ids": len({(d[:7], r["who"]) for d, r in people}),
            "apps": sum(len(world[d]["copies"]) for d in ds),
            "copies": len({(d[:7], c) for d in ds for c in world[d]["copies"]}),
            "new": sum(world[d]["new"] for d in ds)}


def _near(got: int, right: int, what, part: float = .06) -> None:
    assert abs(got - right) <= max(3, part * right), (what, "says", got, "right", right)


def test_a_year_and_more_adds_up_in_every_period():
    sc, root = _module()
    import admin
    import trends
    folder = os.path.join(root, "stats")
    today = datetime.now().astimezone().date()
    world = _long(folder, today)
    span = lambda first, last: [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)]  # noqa: E731
    begun = today - timedelta(days=DAYS - 1)
    for days in (7, 30, 90, 182, 365, 0):
        first = today - timedelta(days=days - 1) if days else begun
        want, got = _of(world, span(first, today)), admin.data(days, folder, os.path.join(root, "none.json"), "")
        for k in ("views", "visitors", "downloads"):
            assert got["totals"][k] == want[k], (days, k)
        for k in ("views", "downloads"):
            assert sum(p[k] for p in got["series"]) == want[k], (days, k, "the chart")
        assert dict(got["top"]["countries"]) == want["countries"], days
        _near(got["totals"]["unique"], want["ids"], (days, "visitors"))
        _near(got["apps"]["total"], want["copies"], (days, "apps"))
        # Each point of the chart against its own days.
        ends = [date.fromisoformat(p["date"]) for p in got["series"][1:]] + [today + timedelta(days=1)]
        for p, end in zip(got["series"], ends, strict=True):
            own = _of(world, span(max(first, date.fromisoformat(p["date"])), end - timedelta(days=1)))
            assert (p["views"], p["downloads"]) == (own["views"], own["downloads"]), (days, p)
            _near(p["visitors"], own["ids"], (days, p["date"]), .18 if p["part"] else .08)
        # Whole days against as many whole days, or no comparison at all.
        before = span(first - timedelta(days=days - 1), first - timedelta(days=1)) if days else []
        if days and before[0] >= begun.isoformat():
            for side, ds in (("whole", span(first, today - timedelta(days=1))), ("before", before)):
                own = _of(world, ds)
                assert {k: got[side][k] for k in ("views", "visitors", "downloads")} == \
                    {k: own[k] for k in ("views", "visitors", "downloads")}, (days, side)
            assert got["before"]["rules"] == (before[0] < (today - timedelta(days=40)).isoformat())
        else:
            assert got["before"] is None, days
    for days in (90, 182, 365, 0):
        first = today - timedelta(days=days - 1) if days else begun
        for by in ("week", "month"):
            got, want = trends.view(folder, days, by), _of(world, span(first, today))
            M = got["measures"]
            assert (M["downloads"]["total"], M["new"]["total"]) == (want["downloads"], want["new"]), (days, by)
            _near(M["visitors"]["total"], want["ids"], (days, by, "visitors"))
            _near(M["apps"]["total"], want["copies"], (days, by, "apps"))
            ends = [date.fromisoformat(b) for b in got["buckets"][1:]] + [today + timedelta(days=1)]
            for i, (key, end) in enumerate(zip(got["buckets"], ends, strict=True)):
                start = date.fromisoformat(key)
                own = _of(world, span(max(first, start), end - timedelta(days=1)))
                assert M["downloads"]["points"][i][0] == own["downloads"], (days, by, key)
                assert M["new"]["points"][i][0] == own["new"], (days, by, key)
                # Part of a week of a month long gone is worked out, not counted.
                part = .08 if M["visitors"]["points"][i][1] else .18
                _near(M["visitors"]["points"][i][0], own["ids"], (days, by, key), part)
                _near(M["apps"]["points"][i][0], own["copies"], (days, by, key), part)
                assert {r[0]: r[4][i] for r in got["lists"]["countries"]["rows"]} == \
                    {k: own["countries"].get(k, 0) for k in LANDS}, (days, by, key)
                assert M["downloads"]["points"][i][1] == (start >= first and end <= today), (days, by, key, "whole")
            assert {r[0]: r[1] for r in got["lists"]["countries"]["rows"]} == want["countries"]
            # What is set against what.
            n = days - 1 if days and today - timedelta(days=2 * (days - 1)) >= begun else 28
            now = _of(world, span(today - timedelta(days=n), today - timedelta(days=1)))
            was = _of(world, span(today - timedelta(days=2 * n), today - timedelta(days=n + 1)))
            for k in ("downloads", "visitors", "apps", "new"):
                c = M[k]["compare"]
                assert (c["days"], c["now"], c["before"]) == (n, now[k], was[k]), (days, k, c)
            assert {r[0]: (r[2], r[3]) for r in got["lists"]["countries"]["rows"]} == \
                {k: (now["countries"][k], was["countries"][k]) for k in LANDS}, days
    # Who keeps the app: by the month started, in use the month after.
    seen, months = world["seen"], {d[:7] for d in world if d[:1] == "2"}
    for start, n, kept in got["stay"]:
        after = min(m for m in months if m > start)
        own = [c for c, d in seen.items() if d[:7] == start]
        assert (n, kept) == (len(own), sum((c, after) in world["months"] for c in own)), start
    assert len(got["stay"]) >= 11


def test_nothing_is_said_of_the_time_before_the_counting():
    sc, root = _module()
    import admin
    import trends
    folder = os.path.join(root, "stats")
    os.makedirs(folder, exist_ok=True)
    today = datetime.now().astimezone().date()
    day = lambda ago: (today - timedelta(days=ago)).isoformat()  # noqa: E731
    stats = {"days": {day(a): {"views": 2, "visitors": 1, "countries": {"SE": 1}, "downloads": {"Linux": 1}, "apps": 1}
                      for a in range(20)}, "apps_since": day(4)}
    with open(os.path.join(folder, "stats.json"), "w", encoding="utf-8") as fh:
        json.dump(stats, fh)
    sc._SKETCHES.clear()
    got = admin.data(90, folder, os.path.join(root, "none.json"), "")
    assert got["first"] == day(19) and got["counted"] == 20 and len(got["series"]) == 20 and got["before"] is None
    assert got["since"]["visits"] == got["since"]["downloads"] == day(19) and got["since"]["copies"] is None
    got = trends.view(folder, 182, "week")
    assert got["first"] == day(19)
    M = got["measures"]
    # Seven with seven is all twenty days can hold; the apps' five hold none.
    assert M["downloads"]["compare"]["days"] == 7 and not M["downloads"]["compare"]["period"]
    assert M["apps"]["compare"] is None and M["new"] == {"since": None, "total": None, "compare": None,
                                                         "points": [[None, False]] * len(got["buckets"])}
    for (v, whole), key in zip(M["apps"]["points"], got["buckets"], strict=True):
        assert (v is None) == ((date.fromisoformat(key) + timedelta(days=6)).isoformat() < day(4))
        assert not (whole and key < day(4))
    assert trends.view(tempfile.mkdtemp(), 0)["measures"]["visitors"]["total"] is None, "nothing at all yet"


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
