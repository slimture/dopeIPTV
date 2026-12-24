"""Reviews (donate/reviews.py, POST /reviews/send and the admin's routes in
donate.py, the front page's "What people say" in render.jq, its dialog in
nav.js, sync-releases.sh reading the site's reviews.json): what a review
keeps - and never keeps -, the limits, an admin's word on each, the file
the front page is made from (the shown ones alone, the average over the
ones an admin has read), and the section itself in every language.

Everything in a temporary directory; the service on 127.0.0.1 for the HTTP
part."""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SITE = os.path.join(ROOT, "site")
sys.path.insert(0, HERE)

import feedback  # noqa: E402
import official  # noqa: E402
import reviews  # noqa: E402
import together  # noqa: E402
from test_sync_script import _run as _sync  # noqa: E402
from test_sync_script import base  # noqa: E402,F401 - the sync's own copy of the site, a fixture

IP = "198.51.100.77"
NEAR = "198.51.100.78"          # the same network
FAR = "203.0.113.9"
ORIGIN = "https://dopeiptv.org"
REFUSAL = {"error": "unofficial_build",
           "message": "This is not an official version of dopeIPTV. This service is only in the official app, "
                      "from dopeiptv.org."}
KEYS = {"id", "t", "stars", "text", "name", "lang", "from", "version", "os", "build"}


def _review(**kw) -> dict:
    body = {"stars": 5, "text": "Plays everything I throw at it.", "name": "Anna", "lang": "sv",
            "from": "app", "version": "2.0.2", "os": "Linux", "consent": True}
    body.update(kw)
    return body


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _load(path: str):
    return json.loads(_read(path))


def _kept(d: str) -> list[dict]:
    with open(os.path.join(d, "reviews.jsonl"), encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


# -- reviews.py ------------------------------------------------------------------------

def test_a_review_keeps_its_stars_words_and_where_it_came_from_and_nothing_about_who(tmp_path):
    d, pub = str(tmp_path / "stats"), str(tmp_path / "reviews.json")
    assert reviews.accept(d, _review(), "official", 1, pub) == (200, {"ok": True})
    [row] = _kept(d)
    assert set(row) == KEYS
    assert re.fullmatch(r"[0-9a-f]{16}", row["id"]) and abs(row["t"] - time.time()) < 5
    assert {k: row[k] for k in KEYS - {"id", "t"}} == {
        "stars": 5, "text": "Plays everything I throw at it.", "name": "Anna", "lang": "sv", "from": "app",
        "version": "2.0.2", "os": "Linux", "build": "official"}
    raw = _read(os.path.join(d, "reviews.jsonl"))
    for word in (IP, "Mozilla", "cookie", "consent"):
        assert word not in raw


def test_consent_and_stars_or_nothing():
    d = tempfile.mkdtemp()
    for bad in (_review(consent=False), _review(consent="true"), _review(consent=1),
                {k: v for k, v in _review().items() if k != "consent"},
                _review(stars=0), _review(stars=6), _review(stars=4.5), _review(stars="5"), _review(stars=True),
                _review(stars=None), _review(text=["x"]), _review(name={"a": 1})):
        assert reviews.accept(d, bad) == (400, {"error": "bad"}), bad
    assert not os.path.exists(os.path.join(d, "reviews.jsonl"))
    # Words and a name are not needed: stars alone are a review.
    assert reviews.accept(d, {"stars": 3, "consent": True})[0] == 200
    [row] = _kept(d)
    assert (row["text"], row["name"], row["lang"], row["from"], row["version"], row["os"], row["build"]) \
        == ("", "", "en", "app", "?", "", "unknown")


def test_what_is_not_one_of_its_kind_falls_back():
    d = tempfile.mkdtemp()
    reviews.accept(d, _review(lang="xx", os="Amiga", version="2.0.2; rm -rf /", text="One",
                              **{"from": "elsewhere"}), "modified-ish")
    reviews.accept(d, _review(lang="ja", os="macOS", version="v" * 33, text="Two", **{"from": "site"}), "source")
    one, two = _kept(d)
    assert (one["lang"], one["os"], one["version"], one["from"], one["build"]) == ("en", "", "?", "app", "unknown")
    assert (two["lang"], two["os"], two["version"], two["from"], two["build"]) == ("ja", "macOS", "?", "site", "source")
    assert set(reviews.LANGS) == {f[:-5] for f in os.listdir(os.path.join(SITE, "lang")) if f.endswith(".json")}


def test_words_are_scrubbed_and_cut_and_a_name_that_is_not_one_is_none():
    d = tempfile.mkdtemp()
    text = ("Great!\r\n\r\n\r\n\r\nMail me at someone@example.com or see http://192.168.1.20:8080/get.php"
            "?username=bob&password=hunter2 \u202eevil\x07")
    reviews.accept(d, _review(text=text, name="  Anna\n  K.\u202e  "))
    reviews.accept(d, _review(text="x" * 5000, name="someone@example.com"))
    reviews.accept(d, _review(text="y", name="N" * 100))
    one, two, three = _kept(d)
    assert "someone@example.com" not in one["text"] and "hunter2" not in one["text"] and "192.168" not in one["text"]
    assert one["text"].startswith("Great!\n\nMail me at") and "\n\n\n" not in one["text"]
    assert "\u202e" not in one["text"] and "\x07" not in one["text"]
    assert one["text"] == feedback.scrub(one["text"])
    assert one["name"] == "Anna K."
    assert len(two["text"]) == reviews.TEXT_MAX and two["name"] == ""
    assert three["name"] == "N" * reviews.NAME_MAX


def test_the_same_words_twice_in_a_day_are_kept_once():
    d = tempfile.mkdtemp()
    assert reviews.accept(d, _review(text="Love it")) == (200, {"ok": True})
    assert reviews.accept(d, _review(text="  love   IT ", stars=4)) == (200, {"ok": True})
    assert len(_kept(d)) == 1
    # Stars alone are never the same review as another.
    reviews.accept(d, _review(text=""))
    reviews.accept(d, _review(text=""))
    assert len(_kept(d)) == 3
    # A day later the same words are a review again.
    rows = _kept(d)
    rows[0]["t"] -= 90000
    with open(os.path.join(d, "reviews.jsonl"), "w", encoding="utf-8") as fh:
        fh.writelines(json.dumps(r) + "\n" for r in rows)
    reviews.accept(d, _review(text="Love it"))
    assert len(_kept(d)) == 4


def test_a_network_everyone_and_the_file_have_their_limits(tmp_path, monkeypatch):
    d = str(tmp_path)
    assert reviews.accept(d, _review(text="a"), today=reviews.NET_DAY_MOST)[0] == 200
    assert reviews.accept(d, _review(text="b"), today=reviews.NET_DAY_MOST + 1) == (429, {"error": "busy"})
    monkeypatch.setattr(reviews, "DAY_MOST", 3)
    for word in ("c", "d"):
        assert reviews.accept(d, _review(text=word))[0] == 200
    assert reviews.accept(d, _review(text="e")) == (429, {"error": "busy"})
    monkeypatch.setattr(reviews, "DAY_MOST", 200)
    monkeypatch.setattr(reviews, "MAX_FILE", os.path.getsize(os.path.join(d, "reviews.jsonl")))
    assert reviews.accept(d, _review(text="f")) == (429, {"error": "busy"})
    assert len(_kept(d)) == 3


def test_the_admins_view_marks_and_delete(tmp_path):
    d, pub = str(tmp_path / "stats"), str(tmp_path / "reviews.json")
    for i, stars in enumerate((5, 4, 1, 5, 2)):
        reviews.accept(d, _review(stars=stars, text=f"Words {i}"), "official", 1, pub)
    rows = _kept(d)
    for i, r in enumerate(rows):
        r["t"] = 1_800_000_000 + i
    with open(os.path.join(d, "reviews.jsonl"), "w", encoding="utf-8") as fh:
        fh.writelines(json.dumps(r) + "\n" for r in rows)
        fh.write("not json\n")
    ids = [r["id"] for r in rows]
    v = reviews.view(d)
    assert [r["id"] for r in v["reviews"]] == ids[::-1]
    assert set(v["reviews"][0]) == KEYS | {"state"} and v["reviews"][0]["state"] == "waiting"
    assert v["counts"] == {"waiting": 5, "shown": 0, "hidden": 0}
    # Nothing waiting counts: a review nobody has read - a robot's - moves no rating.
    assert v["rating"] == {"avg": None, "n": 0, "by_star": {str(s): 0 for s in range(1, 6)}}
    assert reviews.waiting(d) == 5
    before = reviews.revision(d)
    assert reviews.mark(d, ids[0], "shown", pub) and reviews.mark(d, ids[2], "hidden", pub)
    assert reviews.revision(d) != before
    assert reviews.view(d)["counts"] == {"waiting": 3, "shown": 1, "hidden": 1}
    assert reviews.mark(d, ids[0], "waiting", pub)
    assert ids[0] not in _load(os.path.join(d, "reviews-state.json"))
    assert reviews.mark(d, ids[0], "shown", pub)
    for rid, state in ((ids[0], "gone"), ("f" * 16, "shown"), ("../x", "shown"), (None, "shown")):
        assert not reviews.mark(d, rid, state, pub)
    # Read, each counts, shown or hidden: hiding never makes the average
    # look better; deleting takes one out.
    for rid in (ids[1], ids[3], ids[4]):
        assert reviews.mark(d, rid, "shown", pub)
    assert reviews.view(d)["rating"] == {"avg": 3.4, "n": 5, "by_star": {"1": 1, "2": 1, "3": 0, "4": 1, "5": 2}}
    assert reviews.mark(d, ids[3], "hidden", pub)
    assert reviews.view(d)["rating"]["avg"] == 3.4
    assert reviews.delete(d, ids[2], pub)
    assert not reviews.delete(d, ids[2], pub) and not reviews.delete(d, "../x", pub)
    v = reviews.view(d)
    assert v["rating"] == {"avg": 4.0, "n": 4, "by_star": {"1": 0, "2": 1, "3": 0, "4": 1, "5": 2}}
    assert ids[2] not in _load(os.path.join(d, "reviews-state.json"))
    assert "not json" in _read(os.path.join(d, "reviews.jsonl"))
    assert not [f for f in os.listdir(d) if f.endswith(".tmp")]
    assert reviews.view(tempfile.mkdtemp()) == {"reviews": [], "counts": {"waiting": 0, "shown": 0, "hidden": 0},
                                                "rating": {"avg": None, "n": 0,
                                                           "by_star": {str(s): 0 for s in range(1, 6)}}}


def test_the_sites_file_holds_the_shown_alone_and_the_average_over_the_read(tmp_path):
    d, pub = str(tmp_path / "stats"), str(tmp_path / "site" / "reviews.json")
    os.makedirs(os.path.dirname(pub))
    reviews.accept(d, _review(stars=5, text="Shown one", name="Anna", lang="sv"), "official", 1, pub)
    assert _load(pub) == {"reviews": [], "avg": None, "n": 0}          # waiting: not counted yet
    reviews.accept(d, _review(stars=1, text="Hidden one", name="Bo"), "official", 1, pub)
    reviews.accept(d, _review(stars=4, text="Waiting one"), "official", 1, pub)
    a, b, _c = (r["id"] for r in _kept(d))
    reviews.mark(d, a, "shown", pub)
    reviews.mark(d, b, "hidden", pub)
    got = _load(pub)
    month = time.strftime("%Y-%m", time.gmtime())
    assert got == {"reviews": [{"stars": 5, "text": "Shown one", "name": "Anna", "lang": "sv", "month": month}],
                   "avg": 3.0, "n": 2}                                   # the waiting one left out
    assert oct(os.stat(pub).st_mode & 0o777) == "0o644"
    assert sorted(os.listdir(os.path.dirname(pub))) == ["reviews.json"]
    reviews.delete(d, b, pub)
    assert _load(pub)["n"] == 1
    # Never the day, the version, the system or the build.
    for word in ("2.0.2", "Linux", "official", '"t"', '"id"'):
        assert word not in _read(pub)
    # The newest first, at most SHOWN_MOST.
    rows = _kept(d)
    for i in range(70):
        rows.append(dict(rows[0], id=f"{i:016x}", t=1_800_000_000 + i, text=f"n{i}"))
    with open(os.path.join(d, "reviews.jsonl"), "w", encoding="utf-8") as fh:
        fh.writelines(json.dumps(r) + "\n" for r in rows)
    with open(os.path.join(d, "reviews-state.json"), "w", encoding="utf-8") as fh:
        json.dump({r["id"]: "shown" for r in rows[2:]}, fh)
    reviews.publish(d, pub)
    got = _load(pub)
    assert len(got["reviews"]) == reviews.SHOWN_MOST and got["reviews"][0]["text"] == "n69"
    assert got["n"] == 70
    # A file that cannot be written leaves the old one; the review is kept.
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        assert reviews.accept(d, _review(text="kept"), "official", 1, str(tmp_path / "no" / "such.json"))[0] == 200
    assert "not written" in err.getvalue() and _kept(d)[-1]["text"] == "kept"


# -- the routes in donate.py ----------------------------------------------------------

def _service():
    root = tempfile.mkdtemp()
    conf = os.path.join(root, "donate.conf")
    stats = os.path.join(root, "stats")
    pub = os.path.join(root, "reviews.json")
    os.makedirs(stats)
    with open(conf, "w") as fh:
        fh.write(f"STATS_DIR={stats}\nLISTEN=127.0.0.1:0\nADMIN_USERS=tester\nREVIEWS_JSON={pub}\n")
    os.environ["DONATE_CONFIG"] = conf
    os.environ["STATS_DIR"] = stats
    sys.modules.pop("donate", None)
    import donate
    from http.server import ThreadingHTTPServer
    together.RELAY = together.Relay()
    official.REFUSED = official.Refused()
    feedback._seen.clear()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), donate.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, stats, pub, donate


def _with_work(body: dict) -> dict:
    """*body* with the work the app and the page find for it (core/review.py
    work, public/nav.js reviewWork), found here as they find it."""
    said = f"{body['stars']}\n{body.get('text') or ''}\n{body.get('name') or ''}".encode("utf-8")
    prefix = b"r1:" + hashlib.sha256(said).hexdigest()[:40].encode() + b":"
    n = secrets.randbelow(1 << 31)
    while int.from_bytes(hashlib.sha256(prefix + str(n).encode()).digest()[:4], "big") >> (32 - reviews.WORK_BITS):
        n += 1
    return dict(body, work=n)


def _call(srv, method, path, build=None, body=None, headers=None, ip=IP):
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
    h = {"X-Real-IP": ip}
    if build is not None:
        h[official.HEADER] = build
    if path == "/reviews/send" and isinstance(body, dict) and "work" not in body \
            and type(body.get("stars")) is int:
        body = _with_work(body)
    if isinstance(body, dict):
        body = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    conn.request(method, path, body=body, headers=h)
    r = conn.getresponse()
    raw = r.read()
    conn.close()
    try:
        return r.status, json.loads(raw or b"{}")
    except ValueError:
        return r.status, {}


def _admin(srv, method, path, body=None, origin=True, signed_in=True):
    headers = {}
    if signed_in:
        headers["X-Admin-User"] = "tester"
    if origin:
        headers["Origin"] = ORIGIN
    return _call(srv, method, path, body=body, headers=headers)


@pytest.fixture()
def service():
    srv, stats, pub, donate = _service()
    try:
        yield srv, stats, pub, donate
    finally:
        srv.shutdown()
        srv.server_close()



def test_a_review_without_its_work_or_with_it_spent_is_refused(service):
    # A robot pays for every review it would send: no work, too little, or
    # work for other words is refused before anything is counted, and work
    # once taken is never taken again.
    srv, stats, _pub, _donate = service
    body = _with_work(_review(text="Work done here"))
    # (each from an address of its own: an address's requests are counted
    # before anything is read, robots' too)
    for i, bad in enumerate((None, True, 1.5, -1, 1 << 32, "7")):
        assert _call(srv, "POST", "/reviews/send", "official", dict(body, work=bad), ip=f"192.0.2.{60 + i}") \
            == (400, {"error": "work"})
    for extra in range(20):
        other = dict(body, text=f"Other words {extra}")
        if reviews.work_digest(other) is None:
            break
    assert _call(srv, "POST", "/reviews/send", "official", other, ip="192.0.2.70") == (400, {"error": "work"})
    assert not os.path.exists(os.path.join(stats, "reviews.jsonl"))
    assert _call(srv, "POST", "/reviews/send", "official", body) == (200, {"ok": True})
    assert _call(srv, "POST", "/reviews/send", "official", body, ip=FAR) == (400, {"error": "work"})
    assert len(_kept(stats)) == 1
    # A lone surrogate is worked out as a browser's encoder makes it.
    odd = dict(_with_work(_review(text="ok \ufffd")), text="ok \ud800")
    assert _call(srv, "POST", "/reviews/send", "official", odd, ip="192.0.2.44") == (200, {"ok": True})


def test_one_work_is_taken_once_whatever_comes_of_the_review(service):
    srv, stats, _pub, _donate = service
    # Checked and taken in one step: sent many times at once, taken once.
    digest, got = "ab" * 32, []
    gate = threading.Barrier(16)

    def claim() -> None:
        gate.wait()
        got.append(reviews.work_claim(digest))

    threads = [threading.Thread(target=claim) for _ in range(16)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert got.count(True) == 1 and len(got) == 16
    # A review refused after its work was taken spends it all the same: the
    # same work again (it does not cover consent) is refused before anything.
    body = _with_work(_review(text="Refused, then sent again", consent=False))
    assert _call(srv, "POST", "/reviews/send", "official", body, ip="192.0.2.80") == (400, {"error": "bad"})
    assert _call(srv, "POST", "/reviews/send", "official", dict(body, consent=True), ip="192.0.2.81") \
        == (400, {"error": "work"})
    assert not os.path.exists(os.path.join(stats, "reviews.jsonl"))


def test_an_ipv6_senders_reviews_are_counted_by_its_48(service):
    # One place may hold many /64s: a review's network budget counts a /48.
    srv, stats, _pub, _donate = service
    for i in range(reviews.NET_DAY_MOST):
        assert _call(srv, "POST", "/reviews/send", "official", _review(text=f"Six four {i}"),
                     ip=f"2001:db8:5:{i + 1}::9") == (200, {"ok": True})
    assert _call(srv, "POST", "/reviews/send", "official", _review(text="One more"), ip="2001:db8:5:ff::9") \
        == (429, {"error": "busy"})
    assert _call(srv, "POST", "/reviews/send", "official", _review(text="Another place"), ip="2001:db8:6:1::9") \
        == (200, {"ok": True})
    assert len(_kept(stats)) == reviews.NET_DAY_MOST + 1


def test_the_page_finds_the_work_the_service_takes():
    # public/nav.js reviewWork, run as it is, against reviews.work_digest:
    # one rule on both sides (the app's core/review.py work is held to it
    # in the app's tests/test_review_send.py).
    nav = _read(os.path.join(HERE, "..", "public", "nav.js"))
    assert re.search(r"var WORK_BITS = (\d+),", nav).group(1) == str(reviews.WORK_BITS) == "18"
    node = shutil.which("node")
    if not node:
        pytest.skip("no node here to run the page's script")
    harness = (
        "const fs = require('fs');"
        "const src = fs.readFileSync(process.argv[1], 'utf8');"
        "const m = src.match(/var reviewWork = \\(function \\(\\) \\{[\\s\\S]*?\\n\\}\\)\\(\\);\\n/);"
        "const reviewWork = new Function(m[0] + 'return reviewWork;')();"
        "(async () => { const out = []; for (const c of JSON.parse(process.argv[2])) {"
        " out.push(Object.assign({}, c, { work: await reviewWork(c.stars, c.text, c.name) })); }"
        " console.log(JSON.stringify(out)); })();")
    cases = [{"stars": 5, "text": "Great app", "name": "Anna"},
             {"stars": 4, "text": "Funkar bra på TV:n \u00e5\u00e4\u00f6 \U0001f600 \u65e5\u672c", "name": ""},
             {"stars": 1, "text": "x" * reviews.TEXT_MAX, "name": "N" * reviews.NAME_MAX},
             {"stars": 3, "text": "", "name": ""}]
    run = subprocess.run([node, "-e", harness, os.path.join(HERE, "..", "public", "nav.js"), json.dumps(cases)],
                         capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr
    got = json.loads(run.stdout)
    assert len(got) == len(cases)
    for row in got:
        assert reviews.work_digest(row), row["text"][:20]

def test_a_review_from_the_app_and_one_from_the_site(service):
    srv, stats, pub, donate = service
    assert donate.ORIGIN == ORIGIN
    assert _call(srv, "POST", "/reviews/send", "official", _review()) == (200, {"ok": True})
    site = _review(text="From the front page", **{"from": "site", "version": "site", "os": "Web"})
    assert _call(srv, "POST", "/reviews/send", None, site, headers={"Origin": ORIGIN}, ip=FAR) == (200, {"ok": True})
    app, web = _kept(stats)
    assert (app["from"], app["build"], web["from"], web["build"], web["os"]) == \
        ("app", "official", "site", "unknown", "Web")
    assert _load(pub) == {"reviews": [], "avg": None, "n": 0}          # both still waiting
    for kept in (_read(os.path.join(stats, "reviews.jsonl")), _read(pub)):
        assert IP not in kept and FAR not in kept and "198.51.100" not in kept


def test_a_modified_build_is_refused_before_anything_is_read(service):
    srv, stats, _pub, _donate = service
    with contextlib.redirect_stderr(io.StringIO()):
        for word in ("modified", "Modified"):
            assert _call(srv, "POST", "/reviews/send", word, _review()) == (403, REFUSAL)
    assert not os.path.exists(os.path.join(stats, "reviews.jsonl"))
    assert official.REFUSED.totals(stats, 1)["by"]["feedback"] == 2


def test_only_the_sites_own_pages_post_from_a_browser(service):
    srv, stats, _pub, _donate = service
    site = _review(**{"from": "site"})
    assert _call(srv, "POST", "/reviews/send", None, site, headers={"Origin": "https://evil.example"}) \
        == (403, {"error": "origin"})
    assert _call(srv, "POST", "/reviews/send", None, _review(), headers={"Origin": "https://evil.example"}) \
        == (403, {"error": "origin"})
    assert _call(srv, "POST", "/reviews/send", None, site) == (403, {"error": "origin"})
    # The field people never see: a robot is thanked, nothing kept.
    assert _call(srv, "POST", "/reviews/send", None, dict(site, hp="x"), headers={"Origin": ORIGIN}) \
        == (200, {"ok": True})
    assert not os.path.exists(os.path.join(stats, "reviews.jsonl"))


def test_the_limits_answer_busy_and_bad(service):
    srv, stats, _pub, donate = service
    for i in range(3):
        assert _call(srv, "POST", "/reviews/send", "official", _review(text=f"w{i}"),
                     ip=IP if i % 2 else NEAR)[0] == 200
    assert _call(srv, "POST", "/reviews/send", "official", _review(text="w3")) == (429, {"error": "busy"})
    assert _call(srv, "POST", "/reviews/send", "official", _review(text="w4"), ip=FAR)[0] == 200
    # A request that is no review is not counted against the network's day.
    assert _call(srv, "POST", "/reviews/send", "official", _review(stars=9), ip="192.0.2.5") \
        == (400, {"error": "bad"})
    assert _call(srv, "POST", "/reviews/send", "official", b"{not json", ip="192.0.2.5")[0] == 400
    big = json.dumps(_review(text="x" * (donate.REVIEWS_BODY + 10))).encode()
    assert _call(srv, "POST", "/reviews/send", "official", big, headers={"Content-Type": "application/json"},
                 ip="192.0.2.5")[0] in (400, 413)
    for i in range(3):
        assert _call(srv, "POST", "/reviews/send", "official", _review(text=f"v{i}"), ip="192.0.2.5")[0] == 200
    assert len(_kept(stats)) == 7


def test_the_admins_routes_are_the_signed_in_admins_from_the_page_only(service):
    srv, _stats, pub, _donate = service
    _call(srv, "POST", "/reviews/send", "official", _review(stars=4, text="First"))
    _call(srv, "POST", "/reviews/send", "source", _review(stars=2, text="Second"), ip=FAR)
    assert _call(srv, "GET", "/admin/reviews")[0] == 401
    status, got = _admin(srv, "GET", "/admin/reviews", origin=False)
    assert status == 200
    assert [r["text"] for r in got["reviews"]] == ["Second", "First"] or \
        [r["text"] for r in got["reviews"]] == ["First", "Second"]
    assert got["counts"] == {"waiting": 2, "shown": 0, "hidden": 0}
    assert got["rating"] == {"avg": None, "n": 0, "by_star": {str(s): 0 for s in range(1, 6)}}                    # both still waiting
    rid = next(r["id"] for r in got["reviews"] if r["text"] == "First")
    for path, body in (("/admin/review-mark", {"id": rid, "state": "shown"}),
                       ("/admin/review-delete", {"id": rid})):
        assert _admin(srv, "POST", path, body, signed_in=False)[0] == 401
        assert _admin(srv, "POST", path, body, origin=False)[0] == 403
    assert _admin(srv, "POST", "/admin/review-mark", {"id": rid, "state": "shown"}) == (200, {"ok": True})
    assert [r["text"] for r in _load(pub)["reviews"]] == ["First"]
    assert (_load(pub)["avg"], _load(pub)["n"]) == (4.0, 1)              # "Second" still waiting
    assert _admin(srv, "POST", "/admin/review-mark", {"id": rid, "state": "nope"}) == (400, {"ok": False})
    assert _admin(srv, "POST", "/admin/review-mark", {"id": "../x", "state": "shown"}) == (400, {"ok": False})
    assert _admin(srv, "GET", "/admin/reviews")[1]["counts"] == {"waiting": 1, "shown": 1, "hidden": 0}
    assert _admin(srv, "POST", "/admin/review-delete", {"id": rid}) == (200, {"ok": True})
    assert _admin(srv, "POST", "/admin/review-delete", {"id": rid}) == (400, {"ok": False})
    assert _load(pub) == {"reviews": [], "avg": None, "n": 0}


def test_the_feedback_summary_counts_the_reviews_waiting(service):
    srv, _stats, _pub, _donate = service
    status, first = _admin(srv, "GET", "/admin/feedback?days=30")
    assert status == 200 and first["reviews_waiting"] == 0 and "items" in first
    assert _admin(srv, "GET", "/admin/feedback?days=30&rev=" + first["rev"]) == \
        (200, {"rev": first["rev"], "same": True})
    _call(srv, "POST", "/reviews/send", "official", _review())
    status, later = _admin(srv, "GET", "/admin/feedback?days=30&rev=" + first["rev"])
    assert status == 200 and not later.get("same") and later["rev"] != first["rev"]
    assert later["reviews_waiting"] == 1
    assert set(first) - {"reviews_waiting"} == set(later) - {"reviews_waiting"}


def test_the_service_writes_the_sites_file_at_its_start(tmp_path, monkeypatch):
    d, pub = str(tmp_path / "stats"), str(tmp_path / "reviews.json")
    reviews.accept(d, _review(), "official", 1, "")
    reviews.mark(d, _kept(d)[0]["id"], "shown")
    assert not os.path.exists(pub)
    reviews.publish(d, pub)
    assert _load(pub)["n"] == 1
    with open(os.path.join(HERE, "donate.py"), encoding="utf-8") as fh:
        src = fh.read()
    assert "reviews.publish(_stats_dir(), _reviews_json())" in src
    assert '"/reviews/send"' in src and '"/admin/reviews"' in src
    assert '"/admin/review-mark"' in src and '"/admin/review-delete"' in src



def test_the_admins_are_told_a_review_came_never_its_words(service):
    srv, _stats, _pub, donate = service
    sent: list[tuple] = []
    donate.push = lambda *a, **k: sent.append(a) or (1, "")
    donate.push_ready = lambda: True
    donate.REVIEW_PUSH_GAP = 0.4
    assert _call(srv, "POST", "/reviews/send", "official", _review(stars=4, text="Secret words", name="Anna"))[0] == 200
    assert _call(srv, "POST", "/reviews/send", "official", _review(stars=4, text="Secret words"), ip=FAR) \
        == (200, {"ok": True})                          # the same words: kept once, told once
    deadline = time.time() + 5
    while not sent and time.time() < deadline:
        time.sleep(0.05)
    time.sleep(0.6)
    assert len(sent) == 1
    title, body, url = sent[0][:3]
    assert (title, body, url) == ("A new review", "★★★★☆ · from the app", "/admin/#reviews")
    assert "Secret" not in repr(sent) and "Anna" not in repr(sent)

# -- the front page ---------------------------------------------------------------------

def _f(*p):
    return os.path.join(SITE, *p)


def _codes():
    return sorted(f[:-5] for f in os.listdir(_f("lang")) if f.endswith(".json"))


def _words(code):
    with open(_f("lang", f"{code}.json"), encoding="utf-8") as fh:
        return json.load(fh)


SHOTS = [f"en/hero-{n}" for n in range(1, 6)] + [
    f"en/feat-{k}" for k in ("c1", "c3", "c4", "mv", "lf", "music", "tv")] + ["en/srv"]
RV_TOPICS = ("picture", "stability", "design", "server", "features", "usability")
RV_KEYS = ("rv_h", "rv_avg", "rv_avg_sr", "rv_of5", "rv_anon", "rv_none", "rv_write", "rv_note", "rv_intro",
           "rv_words", "rv_q1", "rv_q2", "rv_q3", "rv_q4", "rv_q5",
           "rv_topics", "rv_topics_private", *(f"rv_topic_{k}" for k in RV_TOPICS),
           "rv_stars", "rv_ph", "rv_name", "rv_consent", "rv_send", "rv_sent", "rv_busy")


@pytest.fixture(scope="module")
def release(tmp_path_factory):
    path = tmp_path_factory.mktemp("rel") / "releases.json"
    path.write_text(json.dumps({"version": "2.0.2", "published_at": "2026-12-05T20:00:00Z",
                                "notes": "", "html_url": "https://github.com/slimture/dopeIPTV",
                                "assets": []}), encoding="utf-8")
    return str(path)


def _front(release, lang, data=None, tmp=None):
    args = ["jq", "-n", "-j", "-f", _f("render.jq"),
            "--arg", "page", "index", "--arg", "lang", lang, "--arg", "year", "2026",
            "--arg", "sums", "", "--arg", "pics_v", "x", "--arg", "tips", "",
            "--arg", "tip_url", "", "--arg", "tip_hint", "",
            "--argjson", "avail", json.dumps(_codes()), "--argjson", "asset_urls", "{}",
            "--argjson", "screenshots", json.dumps(SHOTS), "--argjson", "help_mtime", "0",
            "--slurpfile", "site", _f("i18n.json"), "--slurpfile", "helpfile", _f("help.json"),
            "--slurpfile", "featfile", _f("features.json"), "--slurpfile", "fmt", _f("formats.json"),
            "--slurpfile", "legal", _f("legal.json"), "--slurpfile", "en", _f("lang", "en.json"),
            "--slurpfile", "tr", _f("lang", f"{lang}.json"), "--slurpfile", "rel", release,
            "--slurpfile", "dl", os.devnull, "--slurpfile", "spots", _f("spots.json"),
            "--rawfile", "tpl", _f("templates", "index.html"),
            "--rawfile", "navtpl", _f("templates", "nav.html"),
            "--rawfile", "body", os.devnull]
    if data is not None:
        path = os.path.join(tmp or tempfile.mkdtemp(), "reviews.json")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(data if isinstance(data, str) else json.dumps(data))
        args += ["--slurpfile", "reviews", path]
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def _section(page):
    m = re.search(r'<section id="reviews".*?</section>', page, re.DOTALL)
    assert m, "no #reviews"
    return m.group(0)


def _cards(section):
    return re.findall(r'<li class="rv-card">.*?</li>', section, re.DOTALL)


SAMPLE = {"reviews": [{"stars": 5, "text": "Bästa spelaren.", "name": "Anna", "lang": "sv", "month": "2026-12"},
                      {"stars": 4, "text": "Works well with my Jellyfin.", "name": "", "lang": "en",
                       "month": "2026-11"},
                      {"stars": 5, "text": "Snabb och snygg.", "name": "Bo", "lang": "sv", "month": "2026-11"},
                      {"stars": 3, "text": "Sehr gut.", "name": "Jonas", "lang": "de", "month": "2026-10"},
                      {"stars": 5, "text": "", "name": "Kim", "lang": "en", "month": "2026-10"},
                      {"stars": 4, "text": "Nice guide.", "name": "Lee", "lang": "en", "month": "2026-09"},
                      {"stars": 5, "text": "Love TV mode.", "name": "Max", "lang": "en", "month": "2026-09"},
                      {"stars": 2, "text": "Needs more.", "name": "Nils", "lang": "en", "month": "2026-08"}],
          "avg": 4.6, "n": 19}


jq = pytest.mark.skipif(shutil.which("jq") is None, reason="no jq")


@jq
def test_the_section_shows_the_pages_language_first_then_english_at_most_six(release):
    sv = _section(_front(release, "sv", SAMPLE))
    cards = _cards(sv)
    assert len(cards) == 6
    texts = [re.search(r'class="rv-text"[^>]*>(.*?)</p>', c).group(1) if "rv-text" in c else "" for c in cards]
    assert texts == ["Bästa spelaren.", "Snabb och snygg.", "Works well with my Jellyfin.", "Nice guide.",
                     "Love TV mode.", "Needs more."]
    assert "Sehr gut." not in sv and "Kim" not in sv
    assert 'lang="sv" dir="auto">Bästa spelaren.' in cards[0]
    assert all(c.count('<use href="#rv-star"') == 5 for c in cards) and sv.count('id="rv-star"') == 1
    assert cards[0].count('class="off"') == 0 and cards[2].count('class="off"') == 1
    assert 'aria-label="' + _words("sv")["rv_of5"].replace("%N%", "4") + '"' in cards[2]
    w = _words("sv")
    assert f'<span class="rv-name" dir="auto">{w["rv_anon"]}</span>' in cards[2]
    assert '<time datetime="2026-12">' in cards[0]
    en = _section(_front(release, "en", SAMPLE))
    assert len(_cards(en)) == 4 and "Bästa" not in en
    assert '<time datetime="2026-11">Nov 2026</time>' in en
    de = _section(_front(release, "de", SAMPLE))
    assert "Sehr gut." in _cards(de)[0]


@jq
def test_the_average_only_from_five_and_in_the_readers_own_numbers(release):
    en = _section(_front(release, "en", SAMPLE))
    assert '<b class="rv-score">4.6</b> from 19 reviews' in en
    assert '<clipPath id="rv-fill"><rect width="109.88"' in en
    assert '<span class="rv-vh">Rated 4.6 out of 5 in 19 reviews</span>' in en
    sv = _section(_front(release, "sv", SAMPLE))
    assert '<b class="rv-score">4,6<' in sv
    assert '<b class="rv-score">4.6<' in _section(_front(release, "ar", SAMPLE))
    fa = _section(_front(release, "fa", SAMPLE))
    assert '<b class="rv-score">۴٫۶<' in fa and "۱۹" in fa
    few = _section(_front(release, "en", dict(SAMPLE, n=4)))
    assert "rv-avg" not in few and "rv-score" not in few and len(_cards(few)) == 4
    none_avg = _section(_front(release, "en", dict(SAMPLE, avg=None)))
    assert "rv-avg" not in none_avg


@jq
def test_ratings_without_comments_count_but_do_not_create_empty_cards(release):
    data = {"avg": 5, "n": 5, "reviews": [
        {"stars": 5, "text": " \t\n", "name": "Kim", "lang": "sv"},
        {"stars": 5, "text": "", "name": "Lee", "lang": "en"},
        {"stars": 5, "text": "Sehr gut.", "lang": "de"}]}
    sv = _section(_front(release, "sv", data))
    assert '<b class="rv-score">5,0</b> från 5 omdömen' in sv
    assert sv.count('<use href="#rv-star"') == 5 and 'id="rv-star"' in sv
    assert '<clipPath id="rv-fill"><rect width="120"' in sv and sv.count('class="rv-vh"') == 1
    assert "rv-list" not in sv and "rv-none" not in sv and "Kim" not in sv and "Lee" not in sv
    assert 'href="/about/#contact" data-review' in sv
    few = _section(_front(release, "sv", dict(data, n=4)))
    assert "rv-none" in few and "rv-rating" not in few and "rv-list" not in few


@jq
def test_with_none_shown_an_invitation_and_the_button_never_an_empty_grid(release, tmp_path):
    w = _words("en")
    for data in (None, {"reviews": [], "avg": 4.5, "n": 3}, "", "[1, 2]", "not json at all",
                 {"reviews": "x", "avg": "5", "n": -1}):
        try:
            page = _front(release, "en", data, str(tmp_path))
        except subprocess.CalledProcessError:
            # sync-releases.sh hands /dev/null for a file that is not an object.
            assert data == "not json at all"
            continue
        sec = _section(page)
        assert f'<p class="rv-none">{w["rv_none"]}</p>' in sec
        assert "rv-list" not in sec and "rv-card" not in sec and "rv-defs" not in sec
        assert f'href="/about/#contact" data-review>{w["rv_write"]}</a>' in sec
        assert 'id="review-i18n"' in sec
    sv = _section(_front(release, "sv", {"reviews": [SAMPLE["reviews"][3]], "avg": 3, "n": 1}))
    assert "rv-none" in sv and "Sehr gut." not in sv


@jq
def test_what_a_file_holds_is_looked_at_again_and_shown_as_words(release):
    hostile = {"reviews": [
        {"stars": 5, "text": '<script>alert(1)</script> & "quoted"', "name": "<b>Eve</b>\nline\ttab",
         "lang": "en", "month": "2026-12"},
        {"stars": 7, "text": "too many stars", "lang": "en", "month": "2026-12"},
        {"stars": 4.5, "text": "half a star", "lang": "en", "month": "2026-12"},
        {"stars": 3, "text": "odd language and month", "lang": "en\" onload=\"x", "month": "2026-13"},
        {"stars": 2, "text": ["no"], "name": 5, "lang": "en", "month": 202612},
        "not a review"], "avg": 9, "n": 1e12}
    sec = _section(_front(release, "en", hostile))
    assert "<script>" not in sec and "&lt;script&gt;alert(1)&lt;/script&gt; &amp; &quot;quoted&quot;" in sec
    assert "&lt;b&gt;Eve&lt;/b&gt; line tab" in sec
    assert "too many stars" not in sec and "half a star" not in sec
    assert "onload" not in sec and "odd language and month" in sec
    cards = _cards(sec)
    assert len(cards) == 2 and "<time" not in cards[1]
    assert "rv-avg" not in sec


@jq
def test_the_section_sits_before_the_downloads_and_adds_no_picture_or_rating_markup(release):
    plain = _front(release, "en")
    page = _front(release, "en", SAMPLE)
    order = [m.group(1) for m in re.finditer(r'<section id="([a-z-]+)"', page)]
    assert order.index("music") < order.index("reviews") < order.index("download") < order.index("built")
    assert page.count("<img") == plain.count("<img")
    for word in ("aggregateRating", "ratingValue", "reviewCount", '"Review"', "itemprop"):
        assert word not in page
    sec = _section(page)
    assert '<h2 id="rv-h">What people say.</h2>' in sec and 'aria-labelledby="rv-h"' in sec
    # Never app.js's .rv, which keeps what has it out of sight until it rises.
    assert not re.search(r'class="(?:[^"]* )?rv(?: [^"]*)?"', sec)


@jq
def test_the_dialogs_words_go_with_the_page(release):
    w = _words("sv")
    sec = _section(_front(release, "sv", SAMPLE))
    box = re.search(r'<div id="review-i18n" hidden([^>]*)>', sec).group(1)
    data = dict(re.findall(r'data-([a-z0-9-]+)="([^"]*)"', box))
    assert data == {"title": w["rv_write"], "intro": w["rv_intro"], "stars": w["rv_stars"], "of5": w["rv_of5"],
                    "words": w["rv_words"], **{f"q{n}": w[f"rv_q{n}"] for n in range(1, 6)},
                    "topics": w["rv_topics"], "topics-private": w["rv_topics_private"],
                    **{f"topic-{k}": w[f"rv_topic_{k}"] for k in RV_TOPICS},
                    "ph": w["rv_ph"], "name": w["rv_name"], "consent": w["rv_consent"], "send": w["rv_send"],
                    "sent": w["rv_sent"], "busy": w["rv_busy"], "failed": w["fbs_failed"],
                    "close": w["tip_close"]}
    assert data["consent"] == "Dina stjärnor, dina ord och namnet du anger kan visas på dopeiptv.org."


def test_every_language_has_the_words_and_its_own_stop():
    for code in _codes():
        w = _words(code)
        for k in RV_KEYS:
            assert str(w.get(k) or "").strip(), (code, k)
            assert "<" not in w[k] and ">" not in w[k], (code, k)
        assert "%AVG%" in w["rv_avg"] and "%N%" in w["rv_avg"], code
        assert "%AVG%" in w["rv_avg_sr"] and "%N%" in w["rv_avg_sr"], code
        assert "%N%" in w["rv_of5"], code
        assert len({w[f"rv_q{n}"] for n in range(1, 6)}) == 5, code
        assert len({w[f"rv_topic_{k}"] for k in RV_TOPICS}) == len(RV_TOPICS), code
        assert "dopeiptv.org" in w["rv_consent"], code
        # The front page's h2 is a sentence with the language's own stop.
        stop = w["srv_h2"][-1]
        if not unicodedata.category(stop).startswith("P"):          # Thai has none
            assert not unicodedata.category(w["rv_h"][-1]).startswith("P"), code
        else:
            assert w["rv_h"].endswith(stop) and not w["rv_h"].endswith(stop * 2), code
            assert not w["rv_write"].endswith(stop) and not w["rv_stars"].endswith(stop), code
    sv, en = _words("sv"), _words("en")
    assert (sv["rv_h"], sv["rv_write"]) == ("Vad folk säger.", "Skriv ett omdöme")
    assert en["rv_consent"] == "Your stars, your words and the name you give may be shown on dopeiptv.org."


@pytest.mark.skipif(shutil.which("node") is None, reason="no node")
def test_picking_stars_and_optional_topics_preserves_the_review_until_success():
    with open(os.path.join(ROOT, "public", "nav.js"), encoding="utf-8") as fh:
        js = fh.read()
    start = js.index("var T = words.dataset", js.index('document.getElementById("review-i18n")'))
    functions = js[start:js.index('document.addEventListener("click"', start)]
    harness = """
const assert = require("node:assert/strict");
const words = {dataset: JSON.parse(process.argv[1])};
const topics = JSON.parse(process.argv[2]);
let now = 0;
const timers = new Map();
function setTimeout(fn, delay){timers.set(fn, now + delay); return fn;}
function clearTimeout(fn){timers.delete(fn);}
function advance(ms){
  now += ms;
  for (const [fn, at] of timers) {
    if (at <= now) {timers.delete(fn); fn();}
  }
}
function element(){
  return {
    value: "", classList: {toggle(){}}, append(){}, focus(){},
    showModal(){this.open = true;}, close(){this.open = false;},
    setAttribute(k,v){this[k] = v;}, getAttribute(k){return this[k];},
    addEventListener(name,fn){this[name] = fn;}
  };
}
const document = {
  body: {appendChild(){}}, documentElement: {lang:"sv"}, createElement: element, createElementNS: element
};
const window = {getComputedStyle(){return {direction: "ltr"};}};
const posts = [], workArgs = [];
function reviewWork(...args){workArgs.push(args); return Promise.resolve(42);}
function fetch(url,options){
  assert.equal(url, "/reviews/send");
  posts.push(JSON.parse(options.body));
  return Promise.resolve({ok: posts.length > 1, status: posts.length === 1 ? 429 : 200});
}
""" + functions + """
open();
const chosen = () => el.topics.filter(b => b["aria-pressed"] === "true").map(b => b.value);
assert.deepEqual(el.topics.map(b => b.value), topics);
assert.ok(el.topics.every(b => b["aria-pressed"] === "false" && b.type === "button" && b.textContent));
el.text.value = "Min kommentar";
el.name.value = "Moa";
el.topics[5].click();
el.topics[1].click();
el.topics[3].click();
el.topics[1].click();
send();
assert.deepEqual(workArgs, []);
assert.equal(el.send.disabled, true);
assert.equal(el.question.textContent, T.words);
for (let n = 1; n <= 5; n++) {
  pick(n, false);
  paint(6 - n);
  assert.equal(el.question.textContent, T["q" + n]);
  assert.ok(el.text["aria-label"].includes(T.words));
  assert.equal(el.text.placeholder, T.words);
  assert.equal(el.send.disabled, true);
}
keys({key: "ArrowLeft", preventDefault(){}});
assert.equal(el.question.textContent, T.q4);
// Fast taps and the previous opening's timer must never submit or clear a draft.
send();
advance(2000);
close();
open();
advance(2999);
assert.equal(el.send.disabled, true);
send();
assert.equal(el.done.hidden, true);
assert.equal(el.form.hidden, false);
assert.equal(el.text.value, "Min kommentar");
assert.equal(el.name.value, "Moa");
assert.deepEqual(chosen(), ["server", "usability"]);
assert.deepEqual(workArgs, []);
advance(1);
assert.equal(el.send.disabled, false);
const wait = () => new Promise(resolve => setImmediate(resolve));
async function submit(){
  send();
  assert.ok(el.send.disabled && el.text.disabled && el.name.disabled);
  assert.ok(el.stars.concat(el.topics).every(b => b.disabled));
  pick(2, false);
  send();
  await wait();
}
(async function(){
  await submit();
  assert.deepEqual(workArgs, [[4, "Min kommentar", "Moa"]]);
  assert.equal(posts.length, 1);
  assert.deepEqual(posts[0].topics, ["server", "usability"]);
  assert.equal(el.err.textContent, T.busy);
  assert.deepEqual(chosen(), posts[0].topics);
  assert.equal(el.text.value, "Min kommentar");
  assert.equal(el.name.value, "Moa");
  assert.ok(!el.send.disabled && !el.text.disabled && !el.name.disabled);
  assert.ok(el.stars.concat(el.topics).every(b => !b.disabled));
  el.topics.filter(b => b["aria-pressed"] === "false").reverse().forEach(b => b.click());
  await submit();
  assert.deepEqual(posts[1].topics, topics);
  close();
  open();
  advance(3000);
  assert.deepEqual(chosen(), []);
  assert.equal(el.text.value, "");
  assert.equal(el.name.value, "");
  assert.equal(el.send.disabled, true);
  pick(1, false);
  assert.equal(el.send.disabled, false);
  await submit();
  assert.equal(posts.length, 3);
  assert.deepEqual(posts[2], {stars:1, text:"", name:"", lang:"sv", from:"site",
    version:"site", os:"Web", consent:true, hp:"", work:42});
})().catch(err => {console.error(err); process.exitCode = 1;});
"""
    t = {re.sub(r"_(.)", lambda m: m[1].upper(), k[3:]): v
         for k, v in _words("sv").items() if k.startswith("rv_")}
    subprocess.run(["node", "-e", harness, json.dumps(t), json.dumps(RV_TOPICS)], check=True, timeout=15)


def test_the_dialog_sends_what_the_service_takes_and_nothing_more():
    with open(os.path.join(ROOT, "public", "nav.js"), encoding="utf-8") as fh:
        js = fh.read()
    start = js.index('document.getElementById("review-i18n")')
    part = js[start:js.index("})();", start)]
    assert 'fetch("/reviews/send"' in part
    for word in ('from: "site"', 'version: "site"', 'os: "Web"', "consent: true", "maxLength: 1000",
                 "maxLength: 40", 'setAttribute("role", "radiogroup")', 'setAttribute("role", "radio")',
                 'T.of5.replace("%N%"', '"Home"', '"End"', "rtl"):
        assert word in part, word
    assert "localStorage" not in part and "document.cookie" not in part
    # The line that says what may be shown, right above Send.
    assert 'el.err, mk("p", "rvd-consent", T.consent), el.send);' in part


@jq
def test_the_sync_reads_the_sites_file():
    with open(os.path.join(ROOT, "sync-releases.sh"), encoding="utf-8") as fh:
        sh = fh.read()
    assert 'REVIEWS=${IPTV_REVIEWS:-$BASE/reviews.json}' in sh
    assert '--slurpfile reviews "$reviews"' in sh
    with open(os.path.join(ROOT, ".gitignore"), encoding="utf-8") as fh:
        assert "/reviews.json" in fh.read().split()


@jq
def test_a_sync_renders_the_shown_reviews_and_a_broken_file_is_none(base):  # noqa: F811 - the fixture
    b, env = base
    (b / "reviews.json").write_text(json.dumps(SAMPLE), encoding="utf-8")
    run = _sync(b, env)
    assert run.returncode == 0, run.stderr
    page = (b / "public" / "i18n" / "sv" / "index.html").read_text(encoding="utf-8")
    assert "Bästa spelaren." in page and len(_cards(_section(page))) == 6
    (b / "reviews.json").write_text("{broken", encoding="utf-8")
    run = _sync(b, env)
    assert run.returncode == 0, run.stderr
    page = (b / "public" / "i18n" / "sv" / "index.html").read_text(encoding="utf-8")
    assert "Bästa spelaren." not in page and 'class="rv-none"' in page
    (b / "reviews.json").unlink()
    assert _sync(b, env).returncode == 0
