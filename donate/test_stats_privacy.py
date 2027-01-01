#!/usr/bin/env python3
"""What the visitor statistics keep (stats_collect.py, sketch.py,
stats_inbox.py, analysis.py, admin.py):

- no address is ever written: nginx's lines wait in memory, and nothing the
  run writes holds one;
- the month keys are in memory alone - never a file on a disk;
- a visit kept names its visitor for its day alone, its mark sealed, its
  times coarse, a screen by its kind, a site by its registered name;
- how many different visitors came is kept in sketches, never as marks -
  and the sketches only where the month's key is, never on a disk;
- no row of a visit is kept past STATS_VISITS_DAYS: only the day's counts;
- a quiet day's lists keep no name fewer than five once its visits are
  gone, and no days are added up again under a name;
- a tip is counted per day only, never on a visit, and a payment marked on
  a visit kept from before is taken off once.

Plain Python: ``python3 donate/test_stats_privacy.py`` runs them all
(pytest finds them too). Everything in a temporary directory.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

UA = "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0"
IP = "81.2.69.160"                       # a public address


def _module():
    root = tempfile.mkdtemp()
    stats = os.path.join(root, "stats")
    os.makedirs(stats)
    conf = os.path.join(root, "donate.conf")
    with open(conf, "w") as fh:
        fh.write(f"STATS_DIR={stats}\nSTATS_LOG={root}/stats.log\nDL_LOG={root}/dl.log\n"
                 f"GEO_DB={root}/none.mmdb\n")
    for name in ("stats.log", "dl.log"):
        open(os.path.join(root, name), "w").close()
    os.environ["DONATE_CONFIG"] = conf
    os.environ["STATS_DIR"] = stats
    for name in ("donate", "stats_collect", "analysis"):
        sys.modules.pop(name, None)
    import stats_collect
    stats_collect._swap_devices = lambda: []    # plain swap on this computer stops a run
    assert stats_collect.STATS_DIR == stats
    return stats_collect, stats


def _hit(sc, stats, state, visits, ev, t):
    r = {"ip": IP, "t": t, "m": "GET", "u": f"/hit?p=/&ev={ev}&l=en", "s": 204, "a": UA}
    sc._page_line(stats, state, r, None, visits)


def test_a_payment_is_counted_per_day_and_never_on_the_visit():
    sc, _dir = _module()
    stats, state = {"days": {}}, {}
    visits = sc.Visits({}, state)
    _hit(sc, stats, state, visits, "view", "2026-11-19T10:00:00+00:00")
    _hit(sc, stats, state, visits, "support", "2026-11-19T10:00:30+00:00")
    _hit(sc, stats, state, visits, "supported", "2026-11-19T10:02:00+00:00")
    day = stats["days"]["2026-11-19"]
    assert day["events"] == {"donate": 1, "donated": 1}
    # A page cached from before November 2026 sends the stored names itself.
    _hit(sc, stats, state, visits, "donated", "2026-11-19T10:03:00+00:00")
    assert day["events"] == {"donate": 1, "donated": 2}
    (visit,) = visits.day("2026-11-19")
    assert [e[1] for e in visit["events"]] == ["donate"]
    assert "donated" not in json.dumps(visit)
    funnel = sc.funnel_of([visit])
    assert list(funnel.values()) == [[1, 0, 0, 0, 0, 1]] and "donated" not in json.dumps(funnel)

    import analysis
    assert "donated" not in analysis.FIELDS
    assert len(analysis.row(visit, "2026-11-19")) == len(analysis.FIELDS)


def test_a_payment_kept_on_a_visit_from_before_is_taken_off_once():
    sc, stats = _module()
    os.makedirs(sc.VISITS_DIR)
    day = os.path.join(sc.VISITS_DIR, "2026-10-01.json")
    with open(day, "w") as fh:
        json.dump([{"id": "a", "events": [[1, "donate"], [2, "donated"]], "pages": [[1, "/", 0]]},
                   {"id": "b", "events": [], "pages": [[1, "/", 0]]}], fh)
    state: dict = {}
    sc._drop_payments(state)
    with open(day) as fh:
        assert [v["events"] for v in json.load(fh)] == [[[1, "donate"]], []]
    assert state["payments_off_visits"] == 1
    os.unlink(day)
    sc._drop_payments(state)                         # once: not looked for again
    assert not os.path.exists(day)


def _today():
    from datetime import datetime
    return datetime.now().astimezone().replace(microsecond=0)


def _walk_text(folder: str) -> str:
    out = []
    for where, _dirs, files in os.walk(folder):
        for f in files:
            with open(os.path.join(where, f), "rb") as fh:
                out.append(fh.read().decode("utf-8", "replace"))
    return "\n".join(out)


def test_a_visitor_is_a_keyed_hash_with_keys_in_memory_alone():
    import hashlib
    import hmac
    from datetime import date
    sc, stats = _module()
    keys = sc.MonthKeys(date(2026, 11, 19), keys={"2026-11": "1" * 64, "2026-10": "2" * 64,
                                                  "2026-09": "3" * 64, "2026-08": "4" * 64})
    assert sorted(keys.keys) == ["2026-10", "2026-11"]                  # older keys forgotten
    assert not keys.folder, "no folder on a disk is ever used for them"
    state = {"_keys": keys}
    vid = sc._hash(state, "2026-11-19", IP, UA)
    assert vid == hmac.new(bytes.fromhex("1" * 64), f"{IP}|{UA}".encode(), hashlib.sha256).hexdigest()[:12]
    assert sc._hash(state, "2026-11-02", IP, UA) == vid                  # the same within a month
    assert sc._hash(state, "2026-10-30", IP, UA) != vid                  # another month, another mark
    assert sc._hash_before(state, "2026-11-19", IP, UA) == sc._hash(state, "2026-10-01", IP, UA)
    # A line of a month whose key is gone gets one for this run alone.
    old = sc._hash(state, "2026-07-14", IP, UA)
    assert "2026-07" not in keys.keys and sc._hash(state, "2026-07-20", IP, UA) == old
    assert sc._month_before("2026-01") == "2025-12"
    # A folder on a disk is not a place for them; one in memory (tmpfs) is.
    on_disk = os.path.join(stats, "keys")
    os.makedirs(on_disk)
    assert not sc.MonthKeys(date(2026, 11, 19), on_disk).folder
    if os.path.isdir("/dev/shm") and sc.in_memory("/dev/shm"):
        mem = tempfile.mkdtemp(dir="/dev/shm")
        k1 = sc.MonthKeys(date(2026, 11, 19), mem)
        assert k1.folder == mem
        first = k1.key("2026-11")
        assert sc.MonthKeys(date(2026, 11, 19), mem).key("2026-11") == first    # through a restart
        import shutil
        shutil.rmtree(mem)


def test_returning_is_told_from_this_month_and_the_one_before_only():
    from datetime import date
    sc, _dir = _module()
    import sketch
    state = {"_keys": sc.MonthKeys(date(2026, 11, 19))}
    october = sc._hash(state, "2026-10-28", IP, UA)
    november = sc._hash(state, "2026-11-19", IP, UA)
    sketches = {"2026-09-03": {"u": sketch.encode(sketch.of([october]))},
                "2026-10-28": {"u": sketch.encode(sketch.of([october]))},
                "2026-11-02": {"u": sketch.encode(sketch.of([november]))}}
    visits = sc.Visits(sketches, state)
    assert visits.before("2026-11-19", november, sc._hash_before(state, "2026-11-19", IP, UA)) == 2
    assert visits.before("2026-11-19", november) == 1


def test_no_address_and_no_key_is_ever_written():
    """The lines wait in memory (the inbox), the run counts them, and nothing
    on disk holds the address, a key, or a mark of the visitor - only a
    day's name for it and the mark sealed."""
    import stat
    sc, stats = _module()
    with open(os.path.join(stats, "state.json"), "w") as fh:
        json.dump({"logs": {}, "secret": "ab" * 32, "seen_dl": {"2026-11-19": ["abc"]}}, fh)
    now = _today()
    page = json.dumps({"ip": IP, "t": now.isoformat(timespec="seconds"), "m": "GET",
                       "u": "/hit?p=/&ev=view&l=en&bl=sv-SE&w=1728&h=1117&r=https%3A%2F%2Falice.example.net%2Fp",
                       "s": 204, "a": UA, "l": "en"})
    stamp = now.strftime("%d/%b/%Y:%H:%M:%S %z")
    dl = (f'10.0.0.5 - - [{stamp}] "GET /dl.php?f=dopeIPTV-1.6.8-x86_64.AppImage HTTP/1.0" 302 0 '
          f'"https://dopeiptv.org/" "{UA}" "{IP}"')
    sc.INBOX.put("iptv_stats", page)
    sc.INBOX.put("iptv_dl", dl)
    sc.collect()
    assert len(sc.INBOX) == 0
    everything = _walk_text(stats)
    assert IP not in everything and "81.2.69" not in everything
    assert "alice" not in everything, "a name made for one visitor's link"
    for gone in ("visitor-keys.json", "uniques.json", "kinds.json"):
        assert not os.path.exists(os.path.join(stats, gone))
    with open(os.path.join(stats, "state.json")) as fh:
        state = json.load(fh)
    assert not {"secret", "seen_dl"} & set(state) and not [k for k in state if k.startswith("_")]
    (visit,) = sc._load_list(os.path.join(sc.VISITS_DIR, now.date().isoformat() + ".json"))
    keys = sc.keys_now()
    vid = sc._hash({"_keys": keys}, now.date().isoformat(), IP, UA)
    assert vid not in everything, "the visitor's mark is never written as it is"
    assert visit["id"] == sc.month_id({"_keys": keys}, now.date().isoformat(), vid)
    assert sc.unseal(keys, now.date().isoformat(), visit["w"], visit["e"]) == vid
    assert visit["screen"] == "Large screen" and visit["blang"] == "sv"
    assert visit["ref"] == "example.net" and visit["ref_page"] == "example.net/p", "under its registered name"
    assert visit["downloads"][0][1] == "dopeIPTV-1.6.8-x86_64.AppImage"
    # The sketches: where the key is (here, no folder in memory: the
    # service's memory alone), never beside the statistics on the disk.
    assert not os.path.exists(os.path.join(stats, "sketches.json"))
    assert sc.sketches_file() == "" and now.date().isoformat() in sc.sketches_now()
    assert stat.S_IMODE(os.stat(os.path.join(stats, "stats.json")).st_mode) == 0o600
    # A key gone (the service started again without it): the mark cannot be opened.
    from datetime import date
    assert sc.unseal(sc.MonthKeys(date.today()), now.date().isoformat(), visit["w"], visit["e"]) == ""


def test_a_sealed_mark_has_a_long_nonce_and_a_tag_and_an_older_seal_still_opens():
    """An outside review of 1.7.0: a mark was sealed with a 6-byte nonce and
    no tag. Now 12 bytes and a tag - a seal changed on the disk opens to
    nothing -, and a visit sealed the old way is still read until it goes."""
    import hashlib
    import hmac
    import secrets
    from datetime import date
    sc, _dir = _module()
    state = {"_keys": sc.MonthKeys(date(2026, 11, 19))}
    vid = sc._hash(state, "2026-11-19", IP, UA)
    w, e = sc.seal(state, "2026-11-19", vid)
    assert len(w) == 2 * (sc.SEAL_NONCE + 6 + sc.SEAL_TAG)
    assert sc.unseal(state["_keys"], "2026-11-19", w, e) == vid
    for at in (0, 2 * sc.SEAL_NONCE, len(w) - 1):            # the nonce, the mark, the tag
        flipped = w[:at] + ("0" if w[at] != "0" else "1") + w[at + 1:]
        assert sc.unseal(state["_keys"], "2026-11-19", flipped, e) == ""
    key = state["_keys"].key("2026-11")
    nonce = secrets.token_bytes(6)
    pad = hmac.new(key, b"w|" + nonce, hashlib.sha256).digest()[:6]
    old = (nonce + bytes(a ^ b for a, b in zip(bytes.fromhex(vid), pad))).hex()
    assert sc.unseal(state["_keys"], "2026-11-19", old, e) == vid
    assert sc.unseal(state["_keys"], "2026-11-19", old + "00", e) == ""


def test_a_visit_kept_names_its_visitor_for_its_month_alone():
    from datetime import date
    sc, _dir = _module()
    state = {"_keys": sc.MonthKeys(date(2026, 11, 19))}
    vid = sc._hash(state, "2026-11-19", IP, UA)
    one = sc.at_rest({"id": vid, "start": 1763550123, "end": 1763550203, "pages": [[1763550123, "/", 47]],
                      "time": 47, "channel": "Search", "ref": "forum.example.net", "source": "alice-2026",
                      "screen": "390×844", "blang": "sv-SE", "ref_page": "example.net/t/1",
                      "os": "Linux (Arch)"}, "2026-11-19", state)
    two = sc.at_rest({"id": vid, "start": 1763636523, "end": 1763636523, "pages": []}, "2026-11-20", state)
    again = sc.at_rest({"id": vid, "start": 1763550900, "end": 1763550900, "pages": []}, "2026-11-19", state)
    december = sc.at_rest({"id": sc._hash(state, "2026-12-01", IP, UA), "start": 1764543600, "end": 1764543600,
                           "pages": []}, "2026-12-01", state)
    assert one["id"] == again["id"] == two["id"], "the same name through the month"
    assert december["id"] not in (one["id"], vid), "another in the next month, and never the mark itself"
    assert one["w"] != again["w"], "a new nonce each time: two visits' seals look nothing alike"
    # Its start to the minute, what happened in it to the second from there
    # (since 15 December 2026): how long each step took stays exact.
    assert sc.COARSE == 60 and sc.STEP == 1
    assert one["start"] == 1763550120 and one["end"] - one["start"] == 80
    assert one["pages"] == [[1763550120, "/", 47]] and one["time"] == 47
    late = sc.at_rest({"id": vid, "start": 1763550179, "end": 1763550301,
                       "pages": [[1763550179, "/", 30], [1763550241, "/help/", 60]], "time": 90},
                      "2026-11-19", state)
    assert late["start"] == 1763550120 and late["end"] - late["start"] == 122
    assert [p[0] - late["start"] for p in late["pages"]] == [0, 62], "the steps apart as they came"
    assert [p[2] for p in late["pages"]] == [30, 60] and late["time"] == 90
    assert one["source"] == "other" and one["ref"] == "example.net" and one["screen"] == "Phone"
    assert one["blang"] == "sv" and one["os"] == "Linux"
    assert one["ref_page"] == "example.net/t/1", "the page that linked, kept with the visit for its days"
    assert sc.at_rest(one, "2026-11-19", state)["start"] == one["start"], "kept as it was, again"
    assert sc.source_of("app-about") == "app-about" and sc.source_of("github-issues") == "github-issues"
    assert sc.source_of("chatgpt.com") == "chatgpt.com" and sc.source_of("newsletter-bob") == "other"
    assert sc.site_of("old.reddit.com") == "old.reddit.com" and sc.site_of("a.b.example.co.uk") == "example.co.uk"
    assert sc.site_of("203.0.113.9") == "an address"


def test_a_visit_goes_on_after_a_restart_with_its_keys_and_not_without():
    sc, stats = _module()
    now = _today()
    line = lambda ev, t: json.dumps({"ip": IP, "t": t.isoformat(timespec="seconds"), "m": "GET",  # noqa: E731
                                     "u": f"/hit?p=/&ev={ev}&l=en", "s": 204, "a": UA, "l": "en"})
    sc.INBOX.put("iptv_stats", line("view", now))
    sc.collect()
    sc._LIVE.clear()                            # as after a restart that kept the keys
    sc._SEEN.clear()
    sc.INBOX.put("iptv_stats", line("view", now.replace(second=0) if now.second else now))
    sc.collect()
    day = sc._load(os.path.join(stats, "stats.json"), {})["days"][now.date().isoformat()]
    assert day["visitors"] == 1, "the same visitor: its mark unsealed again"
    (visit,) = sc._load_list(os.path.join(sc.VISITS_DIR, now.date().isoformat() + ".json"))
    assert len(visit["pages"]) == 2


def test_a_months_sketches_go_and_its_counts_stay():
    from datetime import date
    sc, _dir = _module()
    import admin
    import sketch

    def entry(u, p=None, r=()):
        e = {"u": sketch.encode(sketch.of(u))}
        if p is not None:
            e["n"] = sketch.encode(sketch.of(m for m in u if m not in r))
            e["p"] = sketch.encode(sketch.of(p))
        return e
    hx = {c: hashlib_hex(c) for c in "abcdrxy"}
    sketches = {"2026-09-01": entry([hx["a"], hx["b"]], [hx["a"]]),
                "2026-09-02": entry([hx["a"], hx["c"], hx["r"]], [hx["c"]], [hx["r"]]),
                "2026-09-08": entry([hx["d"]], []),
                "2026-10-05": entry([hx["x"]], [hx["x"]]), "2026-11-02": entry([hx["y"]])}
    frozen: dict = {}
    assert sc.freeze_months(sketches, frozen, date(2026, 11, 19)) == 1
    assert sorted(sketches) == ["2026-10-05", "2026-11-02"]
    sep = frozen["2026-09"]
    assert sep["unique"] == 4 and sep["people"] == 2 and sep["robots"] == 1
    assert sep["weeks"] == {"2026-08-31": 3, "2026-09-07": 1}
    assert sc.freeze_months(sketches, frozen, date(2026, 11, 20)) == 0
    per_day = {"2026-09-01": {"visitors": 2}, "2026-09-02": {"visitors": 2},
               "2026-09-08": {"visitors": 1}, "2026-10-05": {"visitors": 1}}
    sept = ["2026-09-%02d" % i for i in range(1, 31)]
    assert admin._union(sketches, sept, per_day, frozen) == 4
    assert admin._union(sketches, sept + ["2026-10-05"], per_day, frozen) == 5
    assert admin._union(sketches, ["2026-09-%02d" % i for i in range(1, 7)], per_day, frozen) == 3
    assert admin._union(sketches, ["2026-09-02", "2026-09-08"], per_day, frozen) == 2 + 1
    j = admin._judged(sketches, sept, per_day, frozen)
    assert j["people"] == 2 and j["robots"] == 1 and j["all"]
    # This month's, from the sketches themselves.
    live = {"2026-11-01": entry([hx["a"], hx["b"], hx["r"]], [hx["a"]], [hx["r"]]),
            "2026-11-02": entry([hx["a"], hx["c"]], [hx["a"], hx["c"]])}
    pd = {"2026-11-01": {"visitors": 3}, "2026-11-02": {"visitors": 2}}
    assert admin._union(live, ["2026-11-01", "2026-11-02"], pd) == 3          # a, b, c
    j = admin._judged(live, ["2026-11-01", "2026-11-02"], pd)
    assert j["people"] == 2 and j["robots"] == 1


def hashlib_hex(s: str) -> str:
    import hashlib
    return hashlib.sha256(s.encode()).hexdigest()[:12]


def test_a_sketch_counts_closely_and_reads_nothing_it_should_not():
    import sketch
    marks = [hashlib_hex(str(i)) for i in range(3000)]
    field = sketch.of(marks)
    assert abs(sketch.count(field) - 3000) < 30
    assert all(sketch.has(field, m) for m in marks[:50])
    assert sum(sketch.has(field, hashlib_hex("x" + str(i))) for i in range(2000)) < 10
    assert sketch.decode(sketch.encode(field)) == field
    for bad in ("", "x", None, 5, "A" * 100000, sketch.encode(field)[:-4]):
        assert sketch.decode(bad) == 0
    import base64
    import zlib
    bomb = base64.b64encode(zlib.compress(b"\0" * (sketch.BITS // 8 * 4))).decode()
    assert sketch.decode(bomb) == 0, "never more than a field unpacked"


def test_visits_kept_to_the_second_are_written_again_to_the_minute_once():
    """The visits kept from 30 November to 15 December 2026, to the second,
    are written once more with their start to the minute: what happened in
    each keeps its seconds from there, so no step's length changes."""
    from datetime import datetime, time, timedelta
    sc, stats = _module()
    with open(os.path.join(stats, "state.json"), "w") as fh:
        json.dump({"logs": {}, "kept_since": 2, "rules": 2, "month_ids": 1}, fh)
    day = datetime.now().astimezone().date() - timedelta(days=2)
    noon = int(datetime.combine(day, time(12)).astimezone().timestamp())
    os.makedirs(sc.VISITS_DIR)
    path = os.path.join(sc.VISITS_DIR, day.isoformat() + ".json")
    with open(path, "w") as fh:
        json.dump([{"id": "x", "start": noon + 37, "end": noon + 97, "time": 47,
                    "pages": [[noon + 37, "/", 20], [noon + 70, "/help/", 27]],
                    "downloads": [[noon + 90, "dopeIPTV.AppImage"]], "events": [[noon + 80, "donate"]],
                    "browser": "Firefox", "country": "SE"}], fh)
    sc.collect()
    (v,) = sc._load_list(path)
    assert v["start"] == noon and v["end"] == noon + 60
    assert v["pages"] == [[noon, "/", 20], [noon + 33, "/help/", 27]] and v["time"] == 47
    assert v["downloads"] == [[noon + 53, "dopeIPTV.AppImage"]] and v["events"] == [[noon + 43, "donate"]]
    with open(os.path.join(stats, "state.json")) as fh:
        assert json.load(fh)["minutes"] == 1
    sc.collect()                                                            # once, and kept as it is
    assert sc._load_list(path) == [v]


def test_the_old_keys_and_lists_are_made_sketches_once_and_deleted():
    from datetime import datetime, timezone
    sc, stats = _module()
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")        # a key older than last month is forgotten
    with open(os.path.join(stats, "visitor-keys.json"), "w") as fh:
        json.dump({day[:7]: "1" * 64}, fh)
    a, b, r = hashlib_hex("a"), hashlib_hex("b"), hashlib_hex("r")
    with open(os.path.join(stats, "uniques.json"), "w") as fh:
        json.dump({day: [a, b, r]}, fh)
    with open(os.path.join(stats, "kinds.json"), "w") as fh:
        json.dump({day: {"p": [a], "r": [r]}}, fh)
    os.makedirs(sc.VISITS_DIR)
    with open(os.path.join(sc.VISITS_DIR, day + ".json"), "w") as fh:
        json.dump([{"id": a, "start": 1763460007, "end": 1763460057, "pages": [[1763460007, "/", 50]],
                    "time": 50, "channel": "Direct or unknown", "ref": "", "source": "", "lang": "en",
                    "blang": "en-GB", "screen": "1920×1080", "os": "Linux (Ubuntu)", "browser": "Firefox",
                    "bv": "140", "device": "Computer", "country": "SE", "returning": 0,
                    "downloads": [], "events": []}], fh)
    state: dict = {"_keys": sc.keys_now()}
    sk: dict = {}
    sc._migrate(state, sk)
    for gone in ("visitor-keys.json", "uniques.json", "kinds.json"):
        assert not os.path.exists(os.path.join(stats, gone))
    assert not os.path.exists(os.path.join(stats, "sketches.json")), "made in memory, not on the disk"
    import admin
    assert admin._union(sk, [day], {day: {"visitors": 3}}) == 2
    assert admin._judged(sk, [day], {day: {"visitors": 3}})["robots"] == 1
    (v,) = sc._load_list(os.path.join(sc.VISITS_DIR, day + ".json"))
    assert v["id"] != a and a not in json.dumps(v) and v["screen"] == "Large screen" and v["blang"] == "en"
    assert sc.unseal(state["_keys"], day, v["w"], v["e"]) == a
    assert state["kept_since"] == 2
    sc._migrate(state, sk)                                                 # once
    assert sc._load_list(os.path.join(sc.VISITS_DIR, day + ".json")) == [v]


def test_a_days_lists_keep_no_name_fewer_than_five_brought_in_its_month():
    """Systems, browser versions, linking sites and tags keep, for good, no
    name that fewer than five different visitors brought in the day's month
    (or that day) - the rest is "other"; one person on five days is one.
    Countries and languages are kept by name."""
    from datetime import date
    sc, _dir = _module()
    stats = {"days": {
        "2026-09-01": {"countries": {"SE": 7, "IS": 1}, "langs": {"sv": 6, "is": 1}, "views": 8,
                       "browser_versions": {"Firefox 140": 7, "Lynx 2": 1, "Opera 9": 1},
                       "os_versions": {"Linux (Arch)": 2, "Windows 10/11": 6},
                       "refs": {"forum.example.net": 1},
                       "robots": {"lists": {"browser_versions": {"Firefox 140": 1}, "pages": {"/": 1}}}},
        "2026-09-02": {"browser_versions": {"Lynx 2": 1}}}}
    kept = {"browser_versions": ["Lynx 2"], "os_versions": ["Linux"]}
    sc.fold_day(stats, "2026-09-01", kept)
    sc.fold_day(stats, "2026-09-01", {})        # once
    d1 = stats["days"]["2026-09-01"]
    assert d1["countries"] == {"SE": 7, "IS": 1} and d1["langs"] == {"sv": 6, "is": 1}, "by name"
    assert d1["browser_versions"] == {"Firefox 140": 6, "Lynx 2": 1, "other": 1}
    assert d1["os_versions"] == {"Linux": 2, "Windows 10/11": 6}, "a Linux's name said as Linux"
    assert d1["refs"] == {"other": 1}
    assert "browser_versions" not in d1["robots"]["lists"] and d1["robots"]["lists"]["pages"] == {"/": 1}
    sc.fold_day(stats, "2026-09-02", {})
    assert stats["days"]["2026-09-02"]["browser_versions"] == {"other": 1}

    # The month's names from its visits kept: five visitors - one person on
    # five days is one.
    os.makedirs(sc.VISITS_DIR)

    def visit(who, bv):
        return {"id": who, "start": 0, "pages": [[0, "/", 9]], "channel": "Search", "browser": "Lynx",
                "bv": bv, "os": "Linux", "ref": "", "source": "", "kind": "unknown"}
    for i in range(1, 6):
        with open(os.path.join(sc.VISITS_DIR, "2026-09-%02d.json" % i), "w") as fh:
            json.dump([visit("a%011d" % i, "2"), visit("b" * 12, "3"),
                       dict(visit("r%011d" % i, "4"), kind="robot")], fh)
    names = sc.month_names("2026-09")
    assert "Lynx 2" in names["browser_versions"] and "Linux" in names["os_versions"]
    assert "Lynx 3" not in names["browser_versions"], "one person on five days is one"
    assert "Lynx 4" not in names["browser_versions"], "likely robots never count"
    # Folded once its visits are gone and its month has ended - not before.
    stats = {"days": {"2026-09-01": {"browser_versions": {"Lynx 2": 1, "Lynx 3": 1}}}}
    sc.VISITS_DAYS = 2
    sc._forget_old(stats, today=date(2026, 9, 5))
    assert not os.path.exists(os.path.join(sc.VISITS_DIR, "2026-09-01.json"))
    assert "folded" not in stats["days"]["2026-09-01"], "its month goes on"
    assert stats["month_names"]["2026-09"]["browser_versions"] == ["Lynx 2"]
    sc._forget_old(stats, today=date(2026, 10, 3))
    assert stats["days"]["2026-09-01"]["browser_versions"] == {"Lynx 2": 1, "other": 1}
    assert "2026-09" not in stats["month_names"], "let go once every day of it is folded"
    assert "rest" not in stats, "no list of a month gathers the rarer names"
    import admin
    assert not hasattr(admin, "_add_rest")
    # The month's list of before: dropped (its days count those in "other").
    old = {"days": dict(stats["days"]), "rest": {"2026-09": {"countries": {"IS": 6}, "k": 5}}}
    sc._old_rows_off(old)
    assert "rest" not in old


def test_no_row_of_a_visit_is_kept_past_its_days():
    """After STATS_VISITS_DAYS a day's visits go, every one - neither in
    detail nor as anonymous rows. What stays is counts: its totals and lists,
    and per way in how many read on, looked how long, downloaded, opened
    the support dialog."""
    from datetime import date, timedelta
    sc, stats = _module()
    assert sc.VISITS_DAYS == 365
    old = (date.today() - timedelta(days=sc.VISITS_DAYS + 3)).isoformat()
    recent = (date.today() - timedelta(days=2)).isoformat()
    os.makedirs(sc.VISITS_DIR)
    rows = [{"id": "a", "start": 0, "pages": [[0, "/", 20], [30, "/help/", 40]], "time": 60,
             "channel": "Search", "downloads": [[40, "x.AppImage"]], "events": [[50, "donate"]],
             "country": "IS", "browser": "Lynx"},
            {"id": "b", "start": 0, "pages": [[0, "/", 0]], "time": 0, "channel": "", "events": []},
            {"id": "c", "start": 0, "pages": [[0, "/", 5]], "time": 5, "channel": "Search", "kind": "robot"}]
    for day in (old, recent):
        with open(os.path.join(sc.VISITS_DIR, day + ".json"), "w") as fh:
            json.dump(rows, fh)
    data = {"days": {old: {"views": 3}, recent: {"views": 3}}}
    sc._forget_old(data)
    assert not os.path.exists(os.path.join(sc.VISITS_DIR, old + ".json")), "its visits gone"
    assert os.path.exists(os.path.join(sc.VISITS_DIR, recent + ".json")), "a week in detail"
    assert data["days"][old]["funnel"] == {"Search": [1, 1, 60, 1, 1, 1], "": [1, 0, 0, 0, 0, 0]}
    assert "Lynx" not in json.dumps(data) and "IS" not in json.dumps(data)
    assert not os.path.exists(sc.ANON_DIR)
    import inspect
    src = inspect.getsource(sc)
    for gone in ("def anonymous(", "def k_anonymous(", "_people_at_least", "def _close_months("):
        assert gone not in src, gone
    # The admin page's "by way in" reads the days' counts where the visits are gone.
    import admin
    with open(os.path.join(stats, "stats.json"), "w") as fh:
        json.dump(data, fh)
    rows_by = dict(admin.by_channel(stats, old, recent))
    assert rows_by["Search"]["visits"] == 2 and rows_by["Search"]["donate"] == 2
    assert rows_by["Direct or unknown"]["visits"] == 2


def test_the_anonymous_rows_of_before_become_counts_and_go():
    sc, _dir = _module()
    os.makedirs(sc.ANON_DIR)
    base = {"day": "2026-09-01", "country": "SE", "browser": "Firefox", "channel": "Social", "site": "",
            "pages": 2, "time": 40, "timed": True, "downloaded": True, "donate": False, "kind": "",
            "w": "ab" * 12, "e": "cd" * 4, "f": "ef" * 12}
    with open(os.path.join(sc.ANON_DIR, "2026-09.json"), "w") as fh:
        json.dump({"days": ["2026-09-01"], "k": 5,
                   "visits": [base, dict(base, pages=1, downloaded=False), dict(base, kind="robot")]}, fh)
    stats = {"days": {"2026-09-01": {"views": 3}}}
    sc._old_rows_off(stats)
    assert stats["days"]["2026-09-01"]["funnel"] == {"Social": [2, 1, 80, 2, 1, 0]}
    assert not os.path.exists(sc.ANON_DIR), "the folder of anonymous visits: gone"


def test_the_sketches_are_never_kept_on_a_disk():
    """A visitor sets the same two bits on every day of its month, so the
    days' sketches are kept only where its key is: beside it in a folder in
    memory, or in the service's memory alone. Kept on the disk before: taken
    into memory once, and that file deleted."""
    import sketch
    sc, stats = _module()
    old = os.path.join(stats, "sketches.json")
    with open(old, "w") as fh:
        json.dump({"2026-11-01": {"u": sketch.encode(sketch.of(["a" * 12]))}}, fh)
    held: dict = {}
    sc._sketches_off_disk(held)
    assert not os.path.exists(old) and "2026-11-01" in held
    assert sc.sketches_file() == "", "no folder in memory: the service's memory alone"
    import inspect
    src = inspect.getsource(sc.collect)
    assert 'os.path.join(STATS_DIR, "sketches.json")' not in src and "sketches_file()" in src


def test_the_socket_hands_nginxs_lines_to_memory():
    import socket
    import stats_inbox
    folder = tempfile.mkdtemp()
    path = os.path.join(folder, "stats.sock")
    inbox = stats_inbox.Inbox(most=4096)
    rec = stats_inbox.Receiver(path, inbox)
    rec.start()
    try:
        out = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        out.sendto(b'<190>Nov 20 12:00:00 iptv_stats: {"ip":"81.2.69.160"}', path)
        out.sendto(b'<190>Nov  5 01:02:03 host iptv_dl: 10.0.0.5 - - [x] "GET /dl.php"', path)
        out.sendto(b"nothing nginx sent", path)
        out.sendto(b"<190>Nov 20 12:00:00 other_tag: x", path)
        import time
        for _ in range(100):
            if inbox.passed >= 2 and len(inbox) >= 2:
                break
            time.sleep(0.02)
        lines, dropped = inbox.take()
        assert lines == [("iptv_stats", '{"ip":"81.2.69.160"}'), ("iptv_dl", '10.0.0.5 - - [x] "GET /dl.php"')]
        assert dropped == 0 and len(inbox) == 0 and inbox.passed == 2
        import stat
        assert stat.S_IMODE(os.stat(path).st_mode) & 0o007 == 0, "never every user's"
        assert inbox.put("iptv_stats", "x" * 4000) and not inbox.put("iptv_stats", "x" * 200)
        assert inbox.take()[1] == 1, "a flood past the bound is dropped and counted"
    finally:
        rec.close()
    assert not os.path.exists(path)


def test_an_update_is_kept_at_its_second_and_for_thirty_days():
    sc, _dir = _module()
    row = sc._update_row(1763582671, "dopeIPTV-1.6.8-x86_64.AppImage", "1.6.7", "SE", False,
                         "dopeIPTV/1.6.7 (Linux; x86_64)")
    assert row["t"] == 1763582671 and row["os"] == "Linux" and row["cpu"] == "x86_64"
    assert "ip" not in row and not hasattr(sc, "_updates_to_the_hour")
    assert sc.UPDATES_DAYS == 30


def test_a_folder_in_memory_too_full_keeps_the_sketches_in_the_service_alone():
    sc, stats = _module()
    sc._SKETCHES_HERE["full"] = False
    folder = os.path.join(stats, "not-there")
    sc._keep_sketches(os.path.join(folder, "sketches.json"), {"2026-11-01": {"u": "x"}})
    assert sc._SKETCHES_HERE["full"] and sc._SKETCHES == {"2026-11-01": {"u": "x"}}
    assert sc.sketches_file() == "" and not os.path.exists(os.path.join(stats, "sketches.json")), \
        "never put on the disk instead"
    sc._SKETCHES_HERE["full"] = False


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        fn()
        print("ok", name)
    print(f"{len(tests)} passed")


def test_the_page_that_linked_is_never_kept():
    """Its path can name a person (a profile, a shared link) where its site
    does not: only the site is counted, and days kept before lose theirs."""
    sc, _dir = _module()
    import inspect
    src = inspect.getsource(sc)
    assert '_bump(d.setdefault("ref_pages"' not in src and 'add("ref_pages"' not in src
    assert "ref_pages" not in sc.FOLD
    assert 'd.pop("ref_pages", None)' in src
