"""Optional review topics are visible to admins only, even after approval."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

import reviews
from test_reviews import KEYS, ORIGIN, _admin, _call, _kept, _load, service  # noqa: F401 - HTTP fixture

TOPICS = ["picture", "stability", "design", "server", "features", "usability"]


def test_missing_and_empty_topics_keep_the_original_record(tmp_path):
    d = str(tmp_path)
    for fields in ({}, {"topics": []}):
        assert reviews.accept(d, {"consent": True, "stars": 3, **fields}) == (200, {"ok": True})
    assert [set(r) for r in _kept(d)] == [KEYS, KEYS]
    assert [set(r) for r in reviews.view(d)["reviews"]] == [KEYS | {"state"}] * 2


@pytest.mark.parametrize("topics", [
    None, False, 0, "design", {}, ["picture", "picture"], TOPICS + ["design"],
    [1], [True], [None], [["server"]], [{}], ["Design"], [" design"], ["picture", "<script>"],
])
def test_invalid_topics_reject_the_review(tmp_path, topics):
    body = {"stars": 2, "consent": True, "topics": topics}
    assert reviews.accept(str(tmp_path), body) == (400, {"error": "bad"})
    assert not (tmp_path / "reviews.jsonl").exists()


def test_topics_require_a_rating_and_consent_and_leave_the_limits_in_place(tmp_path):
    d = str(tmp_path)
    body = {"stars": 4, "consent": True, "topics": ["stability"], "text": "Good"}
    for fields in ({"stars": 0}, {"stars": 6}, {"consent": False}):
        assert reviews.accept(d, {**body, **fields}) == (400, {"error": "bad"})
    assert reviews.accept(d, body, today=reviews.NET_DAY_MOST + 1)[0] == 429
    assert reviews.accept(d, body)[0] == 200
    assert reviews.accept(d, dict(body, topics=["design"]))[0] == 200
    assert [r["topics"] for r in _kept(d)] == [["stability"]]


def test_app_and_site_topics_stay_private_through_moderation(service):  # noqa: F811
    srv, stats, pub, _ = service
    app = {"stars": 1, "consent": True, "topics": TOPICS[::-1]}
    site = {"stars": 5, "consent": True, "from": "site", "text": "Great", "topics": ["server", "design"]}
    assert _call(srv, "POST", "/reviews/send", "official", app) == (200, {"ok": True})
    assert _call(srv, "POST", "/reviews/send", None, site, headers={"Origin": ORIGIN}) == (200, {"ok": True})
    assert [r["topics"] for r in _kept(stats)] == [TOPICS, ["design", "server"]]
    assert _load(pub) == {"reviews": [], "avg": None, "n": 0}
    assert _call(srv, "GET", "/admin/reviews")[0] == 401
    status, data = _admin(srv, "GET", "/admin/reviews")
    assert status == 200
    rows = {r["from"]: r for r in data["reviews"]}
    assert rows["app"]["text"] == "" and rows["app"]["topics"] == TOPICS
    assert rows["site"]["topics"] == ["design", "server"]
    for row in rows.values():
        assert _admin(srv, "POST", "/admin/review-mark", {"id": row["id"], "state": "shown"})[0] == 200
    shown = _load(pub)
    assert shown == reviews.public(stats)
    assert set(shown) == {"reviews", "avg", "n"} and (shown["avg"], shown["n"]) == (3.0, 2)
    assert sorted(r["text"] for r in shown["reviews"]) == ["", "Great"]
    assert all(set(r) == {"stars", "text", "name", "lang", "month"} for r in shown["reviews"])
    assert reviews.mark(stats, rows["app"]["id"], "hidden", pub)
    assert _load(pub)["n"] == 2 and len(_load(pub)["reviews"]) == 1
    assert reviews.delete(stats, rows["app"]["id"], pub)
    assert [r["topics"] for r in reviews.view(stats)["reviews"]] == [["design", "server"]]
    assert _load(pub)["n"] == 1


@pytest.mark.skipif(shutil.which("node") is None, reason="no node")
def test_admin_home_and_reviews_show_only_known_labels_even_without_a_comment():
    script = Path(__file__).parent / "admin" / "feedback.js"
    harness = """
const assert = require("node:assert/strict");
const mk = (tag, cls, text) => ({
  textContent: text || "",
  addEventListener() {}, setAttribute() {},
  append(child) { this.textContent += typeof child === "string" ? child : child.textContent; }
});
const window = {addEventListener() {}, AdminKit: {mk, since: () => "now"}};
const document = {addEventListener() {}, documentElement: {style: {setProperty() {}}}};
require("node:vm").runInNewContext(require("node:fs").readFileSync(process.argv[1], "utf8"),
                                   {window, document, setTimeout() {}});
const topics = JSON.parse(process.argv[2]);
const labels = "Picture quality, Stability, Design, Home server, Features, Ease of use";
for (const short of [true, false]) {
  for (const text of ["", "Excellent"]) {
    const r = {t: 1, text, topics: [...topics, "<script>", "constructor"]};
    const [comment, by] = window.AdminReviews.details(r, short);
    assert.equal(comment.textContent, text || "No comment.");
    assert.ok(by.textContent.includes(labels));
    assert.doesNotMatch(by.textContent, /<script>|constructor/);
  }
  const [comment, by] = window.AdminReviews.details({t: 1}, short);
  assert.equal(comment.textContent, "No words - stars only.");
  assert.doesNotMatch(by.textContent, /Private topics/);
}
"""
    subprocess.run(["node", "-e", harness, str(script), json.dumps(TOPICS)], check=True, timeout=15)
