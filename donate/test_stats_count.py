"""Copies of the app in use, counted without an id (December 2026):

- the app's check says which periods it is its first of - first ever, year,
  month, week, day, in UTC - and the month the copy was first started
  (dopeiptv/core/usage_count.py, the header the content server keeps as
  "c"); a day's sums of those words are copies in use - exact, no sketch,
  nothing of an address kept;
- only the shape the app sends counts, a day's checks from one address at
  most COUNT_PER_ADDRESS times, your own network told apart;
- the admin page's sums: all copies ever, today, this week, this month,
  this year, and each month's group still in use months on.

Plain Python: ``python3 donate/test_stats_count.py`` runs them all (pytest
finds them too). Everything in a temporary directory.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from test_stats_robust import IP, NOW, UA, _json, _module, _run, _write  # noqa: E402

APP = "dopeIPTV/1.7.2 (Linux; x86_64)"
UTC_TODAY = NOW.astimezone(timezone.utc).date().isoformat()


def _check(words: str, ua: str = APP, ip: str = IP, at: datetime | None = None, status: int = 200,
           path: str = "/releases.json") -> str:
    """A check as nginx's iptv_stats format writes it, its words in "c"."""
    return json.dumps({"ip": ip, "t": (at or NOW).isoformat(timespec="seconds"), "m": "GET", "u": path,
                       "s": status, "a": ua, "l": "en", "c": words}, ensure_ascii=False)


def _day(root: str, day: str = UTC_TODAY) -> dict:
    return _json(root, "stats.json")["days"].get(day) or {}


def test_the_words_are_read_in_the_app_s_shape_alone():
    sc, _root = _module()
    assert sc.count_words("first,year,month,week,day;since=2026-06") == (
        frozenset({"first", "year", "month", "week", "day"}), "2026-06")
    assert sc.count_words("day;since=2026-11") == (frozenset({"day"}), "2026-11")
    for junk in ("", None, "first;since=2026-06", "day", "day;since=2026-13", "day,day;since=2026-06",
                 "day;since=2026-06;id=abc", "month,day;since=2026-06 ", "x" * 300, 42):
        assert sc.count_words(junk) is None, junk


def test_a_day_s_words_are_copies_in_use():
    sc, root = _module()
    _write(root, "stats.log", [
        _check("first,year,month,week,day;since=" + UTC_TODAY[:7]),                 # new today
        _check("first,year,month,week,day;since=2026-06", ip="81.2.69.161"),        # first counted, older copy
        _check("month,week,day;since=2026-06", ip="81.2.69.162"),
        _check("day;since=2026-06", ip="81.2.69.163"),
        _check("", ip="81.2.69.164"),                                               # nothing new: no word
        _check("day;since=2026-06", ua=UA, ip="81.2.69.165"),                       # a browser: never
        _check("day;since=2026-06", ip="81.2.69.166", status=503),                  # answered: counted
    ])
    _run(sc)
    d = _day(root)
    assert d["count"] == {"first": 2, "year": 2, "month": 3, "week": 3, "day": 5, "new": 1}
    assert d["count_os"] == {"Linux": {"first": 2, "year": 2, "month": 3, "week": 3, "day": 5, "new": 1}}
    assert d["count_month_versions"] == {"1.7.2": 3}
    stats = _json(root, "stats.json")
    assert stats["count_cohorts"][UTC_TODAY[:7]]["started"] == 1
    assert stats["count_cohorts"]["2026-06"] == {"started": 1, "months": {UTC_TODAY[:7]: 2}}
    assert stats["count_since"] == UTC_TODAY
    text = json.dumps(stats)
    for addr in ("81.2.69.16",):
        assert addr not in text, "nothing of an address kept"


def test_one_address_counts_a_household_never_a_flood():
    sc, root = _module()
    _write(root, "stats.log", [_check("day;since=2026-06") for _ in range(sc.COUNT_PER_ADDRESS + 5)])
    _run(sc)
    d = _day(root)
    assert d["count"]["day"] == sc.COUNT_PER_ADDRESS
    assert d["count_capped"] == 5


def test_your_own_network_is_told_apart_never_counted():
    sc, root = _module()
    _write(root, "stats.log", [_check("first,year,month,week,day;since=2026-06", ip="192.168.1.20")])
    _run(sc)
    d = _day(root)
    assert "count" not in d and d["count_own"] == 1


def test_a_check_is_counted_on_its_day_in_utc():
    sc, root = _module()
    at = datetime(2026, 11, 30, 23, 30, tzinfo=timezone.utc).astimezone(timezone(timedelta(hours=1)))
    _write(root, "stats.log", [_check("day;since=2026-06", at=at)])   # 00:30 on the 1st in Stockholm
    _run(sc)
    days = _json(root, "stats.json")["days"]
    assert days["2026-11-30"]["count"] == {"day": 1}
    assert "count" not in days.get("2026-12-01", {})


def test_a_start_month_after_the_day_is_the_day_s():
    sc, root = _module()
    _write(root, "stats.log", [_check("first,year,month,week,day;since=2099-01")])
    _run(sc)
    assert UTC_TODAY[:7] in _json(root, "stats.json")["count_cohorts"]
    assert _day(root)["count"]["new"] == 1


def test_the_admin_page_s_sums():
    _sc, _root = _module()
    import admin
    days = {
        "2026-11-03": {"count": {"first": 3, "year": 3, "month": 3, "week": 3, "day": 3, "new": 2}},
        "2026-11-04": {"count": {"week": 0, "day": 2}},
        "2026-11-10": {"count": {"first": 1, "month": 0, "week": 2, "day": 2, "new": 1}},
        "2026-12-01": {"count": {"first": 1, "month": 3, "week": 3, "day": 3, "new": 1},
                       "count_os": {"Linux": {"month": 2, "new": 1}, "Windows": {"month": 1}},
                       "count_month_versions": {"1.7.2": 3}, "count_month_countries": {"SE": 2, "NO": 1}},
        "2026-12-02": {"count": {"day": 2}, "count_own": 1},
    }
    stats = {"count_since": "2026-11-03",
             "count_cohorts": {"2026-10": {"started": 2, "months": {"2026-11": 2}},
                               "2026-11": {"started": 3, "months": {"2026-11": 3, "2026-12": 2}},
                               "2026-12": {"started": 1, "months": {"2026-12": 1}}}}
    got = admin.installs(days, ["2026-12-01", "2026-12-02"], stats, "2026-12-02")
    assert got["ever"] == 5
    assert got["today"] == 2 and got["own_today"] == 1
    assert got["month"] == 3 and got["new_month"] == 1 and got["year"] == 3
    assert got["week"] == 3                                     # Monday 30 November's week
    assert [m["month"] for m in got["months"]] == ["2026-11", "2026-12"]
    assert [m["ever"] for m in got["months"]] == [4, 5]
    assert got["systems"] == {"Linux": 2, "Windows": 1} and got["systems_new"] == {"Linux": 1}
    assert got["versions"] == [["1.7.2", 3]] and got["countries"] == [["SE", 2], ["NO", 1]]
    assert [c["month"] for c in got["cohorts"]] == ["2026-11", "2026-12"], "before counting: not whole"
    assert got["cohorts"][0] == {"month": "2026-11", "started": 3, "kept": {"1": 2}}
    assert got["days"] == [{"date": "2026-12-01", "active": 3, "new": 1},
                           {"date": "2026-12-02", "active": 2, "new": 0}]
    nothing = admin.installs({}, [], {}, "2026-12-02")
    assert nothing["ever"] == 0 and nothing["months"] == [] and nothing["cohorts"] == []


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
