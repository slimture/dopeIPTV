"""The statistics' newer parts (December 2026):

- the apps in use, from the app asking which version is newest: once a day
  per app, by system, version, channel and country; different apps over
  several days from sketches; new apps and how many are still in use 7 and
  30 days on - numbers only, never an address;
- an admin's own word on a visit (person or robot), the day's counts
  following at once;
- every page that tells its view counted - the support page's tip dialog
  and the way to it too - and the page that linked, kept with the visit.

Plain Python: ``python3 donate/test_stats_apps.py`` runs them all (pytest
finds them too). Everything in a temporary directory.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import date, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from test_stats_robust import IP, NOW, TODAY, UA, _json, _line, _module, _run, _view, _write  # noqa: E402

APP = "dopeIPTV/1.7.1 (Linux; x86_64)"


def _check(path: str = "/releases.json", ua: str = APP, ip: str = IP, at=None) -> str:
    return _line(path, ua, ip, status=200, at=at, method="GET")


def test_the_app_is_read_from_its_user_agent():
    sc, _root = _module()
    assert sc.app_of("dopeIPTV/1.7.1 (Linux; x86_64)") == ("1.7.1", "Linux", "x86-64")
    assert sc.app_of("dopeIPTV/1.7.0.42 (Windows; AMD64)") == ("1.7.0.42", "Windows", "x86-64")
    assert sc.app_of("dopeIPTV/1.6.12 (Darwin; arm64)") == ("1.6.12", "macOS", "ARM64")
    assert sc.app_of("dopeIPTV/1.7.1 (Plan9; mips)") == ("1.7.1", "Other", "Other")
    assert sc.app_of(UA) is None and sc.app_of("") is None


def test_an_app_counts_once_a_day_and_never_as_a_visit():
    sc, root = _module()
    _write(root, "stats.log", [
        _check(), _check(), _check("/nightly.json"),
        _check(ua="dopeIPTV/1.7.2 (Linux; x86_64)"),             # updated: the same app
        _check(ua="dopeIPTV/1.7.1 (Windows; AMD64)"),             # another computer behind the address
        _check(ip="81.2.69.170", ua="dopeIPTV/1.7.0.9 (Darwin; arm64)", path="/nightly.json"),
        _check(ua=UA),                                            # a browser asking: no app
        _check(ip="192.168.1.20"),                                # your own network: never counted
        _line("/releases.json", APP, status=404, method="GET"),   # not answered: nothing
    ])
    _run(sc)
    day = _json(root, "stats.json")["days"][TODAY]
    assert day["apps"] == 3 and day["apps_new"] == 3
    assert day["apps_own"] == {"release": 1}, "your own network: told apart, never counted"
    assert day["app_os"] == {"Linux": 1, "Windows": 1, "macOS": 1}
    assert day["app_versions"] == {"1.7.1": 2, "1.7.0.9": 1}
    assert day["app_channels"] == {"release": 2, "test": 1}
    assert day["visitors"] == 0 and day["views"] == 0, "never a visit"
    assert not os.path.exists(os.path.join(root, "stats", "visits", TODAY + ".json"))
    everything = json.dumps(_json(root, "stats.json")) + json.dumps(_json(root, "state.json"))
    assert IP not in everything and "81.2.69.170" not in everything
    import sketch
    entry = sc.sketches_now()[TODAY]
    assert sketch.count(sketch.decode(entry["a"])) == 3 and sketch.count(sketch.decode(entry["a:Linux"])) == 1
    # The admin page: different apps over the days, per system.
    import admin
    fields = admin._Fields(sc.sketches_now())
    per_day = _json(root, "stats.json")["days"]
    assert admin._apps_union(fields, [TODAY], per_day, {}) == 3
    assert admin._apps_union(fields, [TODAY], per_day, {}, "Windows") == 1
    # A second run that day: the same apps are not counted again.
    _write(root, "stats.log", [_check()])
    _run(sc)
    assert _json(root, "stats.json")["days"][TODAY]["apps"] == 3


def test_a_new_app_and_one_still_in_use_a_week_and_a_month_on():
    sc, _root = _module()
    keys = sc.MonthKeys(date(2026, 11, 3))
    stats: dict = {"days": {}}
    sk: dict = {}
    sc.app_seen(stats, sk, keys, "2026-11-03", "m1", "", "Linux", "SE")
    assert stats["days"]["2026-11-03"]["apps_new"] == 1
    assert stats["app_cohorts"]["2026-11-02"]["new"] == {"Linux": 1}
    sc.app_seen(stats, sk, keys, "2026-11-05", "m1", "", "Linux", "SE")
    assert "back7" not in stats["app_cohorts"]["2026-11-02"], "two days on is not a week"
    sc.app_seen(stats, sk, keys, "2026-11-11", "m1", "", "Linux", "SE")
    sc.app_seen(stats, sk, keys, "2026-11-12", "m1", "", "Linux", "SE")
    assert stats["app_cohorts"]["2026-11-02"]["back7"] == {"Linux": 1}, "counted once"
    # December: its own key, its own mark - the record carried over by the
    # mark under November's key, so the first day stays.
    keys.roll(date(2026, 12, 4))
    sc.app_seen(stats, sk, keys, "2026-12-04", "d1", "m1", "Linux", "SE")
    assert stats["app_cohorts"]["2026-11-02"]["back30"] == {"Linux": 1}
    assert "2026-12-04" not in stats["days"], "not new again"
    assert sk["~apps"]["2026-12"]["d1"][0] == "2026-11-03"
    # A month whose key is gone: its records go with it.
    keys.roll(date(2027, 2, 1))
    sc.app_seen(stats, sk, keys, "2027-02-01", "f1", "j1", "Windows", "")
    assert set(sk["~apps"]) <= set(keys.kept)
    assert stats["days"]["2027-02-01"]["apps_new"] == 1


def test_an_admin_can_say_a_visit_was_a_person_or_a_robot():
    sc, root = _module()
    _write(root, "stats.log", [_view(), _view(ua=UA.replace("140.0", "141.0"), ip="81.2.69.161")])
    _run(sc)
    day = _json(root, "stats.json")["days"][TODAY]
    assert day["visits"] == 2 and "robots" not in day
    first = _json(root, "visits", TODAY + ".json")[0]
    assert first["kind"] == "unknown"
    assert not sc.set_judgement(TODAY, first["id"], first["start"], "maybe"), "only person, robot or the rules"
    assert not sc.set_judgement(TODAY, "0" * 12, first["start"], "robot"), "a visit not kept"
    assert not sc.set_judgement((NOW.date() - timedelta(days=40)).isoformat(), first["id"], first["start"], "robot")
    assert sc.set_judgement(TODAY, first["id"], first["start"], "robot")
    kept = {v["id"]: v for v in _json(root, "visits", TODAY + ".json")}
    assert kept[first["id"]]["kind"] == "robot" and kept[first["id"]]["why"] == "admin"
    assert kept[first["id"]]["set"] == "robot"
    day = _json(root, "stats.json")["days"][TODAY]
    assert day["visits"] == 1 and day["robots"]["visitors"] == 1
    # The next run keeps the admin's word.
    second = _view(ip="81.2.69.161", ua=UA.replace("140.0", "141.0"))
    _write(root, "stats.log", [second, second.replace("ev=view", "ev=act")])
    _run(sc)
    kept = {v["id"]: v for v in _json(root, "visits", TODAY + ".json")}
    assert kept[first["id"]]["kind"] == "robot"
    # A person, then back to the rules.
    assert sc.set_judgement(TODAY, first["id"], first["start"], "person")
    kept = {v["id"]: v for v in _json(root, "visits", TODAY + ".json")}
    assert kept[first["id"]]["kind"] == "person"
    assert _json(root, "stats.json")["days"][TODAY]["people"] == 2, "it, and the other, who moved"
    assert sc.set_judgement(TODAY, first["id"], first["start"], "")
    kept = {v["id"]: v for v in _json(root, "visits", TODAY + ".json")}
    assert "set" not in kept[first["id"]] and kept[first["id"]]["kind"] == "unknown"


def test_two_pages_or_a_while_are_no_proof_of_a_person():
    sc, _root = _module()
    v = {"browser": "Firefox", "bv": "145", "os": "Linux", "pages": [[0, "/", 9], [9, "/help/", 9]], "time": 18}
    assert sc.judge(dict(v), {}) == ("unknown", "pages")
    assert sc.judge(dict(v, pages=v["pages"][:1]), {}) == ("unknown", "time")
    assert sc.judge(dict(v, pages=v["pages"][:1], time=0, returning=2), {}) == ("unknown", "returning")
    assert sc.judge(dict(v, downloads=[[5, "x.deb"]]), {}) == ("person", "download")
    # The robots' own signs - and a move outweighs each of them.
    for sign, why in (("dc", "dc"), ("auto", "screen"), ("daily", "daily")):
        assert sc.judge(dict(v, **{sign: 1}), {}) == ("robot", why)
        assert sc.judge(dict(v, **{sign: 1}, acted=True), {}) == ("person", "acted")
        assert sc.judge(dict(v, **{sign: 1}, known=1), {}) == ("person", "known")
    # A file fetched from a data centre, after a page or not.
    fetched = {"downloads": [[5, "x.deb"]], "_page_today": True, "browser": "Firefox", "bv": "145", "os": "Linux"}
    assert sc.judge(dict(fetched), {}) == ("person", "download")
    assert sc.judge(dict(fetched, dc=1), {}) == ("robot", "dc")


def test_the_screens_only_a_program_s_browser_has():
    sc, _root = _module()
    odd = sc.automatic_screen
    assert odd(0, 0, "Linux", "Computer") and odd(800, 600, "Windows 10/11", "Computer")
    assert odd(1280, 720, "iOS 13", "Mobile"), "wider than any iPhone"
    assert not odd(390, 844, "iOS 18", "Mobile") and not odd(1920, 1080, "Linux", "Computer")
    assert not odd(800, 600, "Android 14", "Tablet") and not odd(820, 1180, "iPadOS 18", "Tablet")


def test_a_data_centre_is_told_and_only_that_is_kept():
    sc, root = _module()

    class Nets:
        def lookup(self, ip):
            return {"81.2.69.160": {"autonomous_system_number": 24940, "autonomous_system_organization": "Hetzner"},
                    "81.2.69.161": {"autonomous_system_number": 3301, "autonomous_system_organization": "Telia"},
                    "81.2.69.162": {"autonomous_system_number": 13335, "autonomous_system_organization": "Cloudflare, Inc."},
                    "81.2.69.163": {"autonomous_system_number": 7, "autonomous_system_organization": "Small VPS Ltd"},
                    }.get(ip)
    assert sc.hosting("81.2.69.160") is False, "without the list nobody is judged by it"
    sc._database = lambda path, held: Nets() if path == sc.NET_DB else None
    assert [sc.hosting("81.2.69.16" + x) for x in "01239"] == [True, False, False, True, False]
    centre = _view(ip="81.2.69.160")
    _write(root, "stats.log", [centre, _view(ip="81.2.69.161", ua=UA.replace("140.0", "141.0"))])
    _run(sc)
    kept = _json(root, "visits", TODAY + ".json")
    assert sorted((v["kind"], v["why"], v.get("dc")) for v in kept) == [("robot", "dc", 1), ("unknown", "", None)]
    for name in ("Hetzner", "24940", "Telia", "3301", "81.2.69"):
        assert name not in json.dumps(kept) + json.dumps(_json(root, "stats.json")), name
    # Somebody on a VPN moves the pointer: a person.
    _write(root, "stats.log", [centre.replace("ev=view", "ev=act")])
    _run(sc)
    assert [v["why"] for v in _json(root, "visits", TODAY + ".json") if v.get("dc")] == ["acted"]


def test_who_comes_every_day_and_never_moves_is_a_robot():
    sc, _root = _module()
    import sketch
    days = [f"2027-01-{n:02d}" for n in range(1, 8)]
    mark, other = "a" * 12, "b" * 12
    visits = sc.Visits({d: {"p": sketch.encode(sketch.of([other] if d == days[2] else []))} for d in days[:-1]})

    def last(who, **k):
        v = dict({"id": who, "pages": [[0, "/", 0]], "returning": 6}, **k)
        sc._by_the_visitor([v], days[-1], visits)
        return v
    assert last(mark).get("daily") == 1 and "daily" not in last(mark, returning=4)
    assert last(other).get("known") == 1 and "daily" not in last(other), "moved once this month"
    assert "daily" not in last(mark, acted=True)
    two = [{"id": mark, "pages": [[0, "/", 0]], "returning": 6}, {"id": mark, "pages": [[0, "/", 0]], "acted": True}]
    sc._by_the_visitor(two, days[-1], visits)
    assert two[0].get("known") == 1


def test_an_old_browser_says_how_far_behind_it_is():
    sc, _root = _module()
    newest = {"Chromium": 142}
    v = {"browser": "Chrome", "bv": "100", "os": "Windows 10/11", "pages": [[0, "/", 0]]}
    assert sc.judge(v, newest) == ("robot", "old") and v["behind"] == 42
    v = dict(v, acted=True)
    assert sc.judge(v, newest) == ("person", "acted") and "behind" not in v


def test_a_file_fetched_with_no_page_that_day_is_a_robot():
    """The site's download links are on its pages, and every page says when
    it is shown: a file fetched by a visitor with no page that day was read
    off the HTML - a robot, whatever browser it names, and not among the
    downloads."""
    sc, root = _module()
    phone = ("Mozilla/5.0 (iPhone; CPU iPhone OS 13_2_3 like Mac OS X) AppleWebKit/605.1.15 "
             "(KHTML, like Gecko) Version/13.0.3 Mobile/15E148 Safari/604.1")
    # A page, and the file 45 minutes on - within today, whatever the clock says.
    page_at = NOW - timedelta(minutes=45) if NOW.hour >= 1 else NOW
    stamp = NOW.strftime("%d/%b/%Y:%H:%M:%S %z")
    later = (page_at + timedelta(minutes=45)).strftime("%d/%b/%Y:%H:%M:%S %z")

    def dl(ua, ip, name="dopeiptv_1.7.1_arm64.deb", when=stamp):
        return f'10.0.1.3 - - [{when}] "GET /dl.php?f={name} HTTP/1.0" 302 0 "-" "{ua}" "{ip}"'
    _write(root, "stats.log", [_view(ip="81.2.69.170", at=page_at)])
    _write(root, "dl.log", [dl(phone, "81.2.69.161"),
                            dl(UA, "81.2.69.170", "dopeIPTV-1.7.1-x86_64.AppImage", later)])
    _run(sc)
    kept = _json(root, "visits", TODAY + ".json")
    robot = [v for v in kept if v.get("why") == "no-page"]
    person = [v for v in kept if v.get("downloads") and not v.get("pages") and v.get("why") == "download"]
    assert len(robot) == 1 and robot[0]["kind"] == "robot" and robot[0]["os"] == "iOS 13"
    assert len(person) == 1 and person[0]["kind"] == "person", "a page that day, the file 45 minutes on"
    import admin
    day = admin._net(_json(root, "stats.json")["days"][TODAY])
    assert day["downloads"] == {"Linux": 1}, "the robot's file is not a download"


def test_the_support_page_and_its_tip_dialog_are_counted():
    sc, root = _module()
    _write(root, "stats.log", [
        _line("/hit?p=%2Fsupport%2F&ev=view&s=app-heart&l=sv&bl=sv-SE&w=1440&h=900"),
        _line("/hit?p=%2Fsupport%2F&ev=support"),
        _line("/hit?p=%2Fsupport%2F&ev=out&x=buy.stripe.com"),
        _line("/hit?p=%2Fsupport%2F&ev=supported"),
        _view("https://old.reddit.com/r/IPTV/comments/abc/a_thread/", ip="81.2.69.161"),
        _line("/hit?p=%2Fnowhere%2F&ev=view", ip="81.2.69.162"),          # no page of ours: nothing
    ])
    _run(sc)
    day = _json(root, "stats.json")["days"][TODAY]
    assert day["pages"] == {"/support/": 1, "/": 1}
    assert day["sources"] == {"app-heart": 1} and day["events"] == {"donate": 1, "donated": 1}
    visits = {v["pages"][0][1]: v for v in _json(root, "visits", TODAY + ".json")}
    assert visits["/support/"]["source"] == "app-heart"
    assert [e[1] for e in visits["/support/"]["events"]] == ["donate"], "a payment never on a visit"
    assert visits["/"]["ref"] == "old.reddit.com"
    assert visits["/"]["ref_page"] == "old.reddit.com/r/IPTV/comments/abc/a_thread"
    import admin
    per_day = {TODAY: day}
    kept = admin._kept_visits(os.path.join(root, "stats"), [TODAY])
    t = admin.tips(per_day, [TODAY], kept)
    assert t["support_views"] == 1 and t["opened"] == 1 and t["paid"] == 1
    assert t["visits"] == 1 and t["visits_opened"] == 1
    assert t["came"] == [["app-heart", 1]] and t["went"] == [["buy.stripe.com", 1]]


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        fn()
        print("ok", name)
    print(f"{len(tests)} passed")
