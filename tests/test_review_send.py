"""Rate dopeIPTV's send (core/review.py): exactly the fields it names, the
words and the name capped and scrubbed, consent always said, https to
dopeiptv.org alone, nothing from a modified build, the site's answers as
how it went. No network: _post is faked, or refused before it connects."""

from __future__ import annotations

import hashlib
import json

import pytest

from dopeiptv import __version__
from dopeiptv.core import build_check, report, review
from dopeiptv.core.build_check import MODIFIED, OFFICIAL, Verdict


@pytest.fixture(autouse=True)
def _official():
    build_check.set_verdict(Verdict(OFFICIAL))
    yield
    build_check.set_verdict(None)


@pytest.fixture
def posted(monkeypatch):
    """What _post was handed, and what it answers (status, body)."""
    calls: list[dict] = []
    answer = {"status": 200, "data": b'{"ok": true}'}

    def fake(url, body, timeout):
        calls.append({"url": url, "body": json.loads(body.decode("utf-8")), "timeout": timeout})
        return answer["status"], answer["data"]
    monkeypatch.setattr(review, "_post", fake)
    return calls, answer


def test_the_body_is_exactly_its_fields(posted):
    calls, _answer = posted
    got = review.send(4, "  Great app.  ", " Anna ", personal=(), lang="sv")
    assert got == review.SENT
    body = calls[0]["body"]
    assert tuple(body) == review.FIELDS
    assert body == {"stars": 4, "text": "Great app.", "name": "Anna", "lang": "sv",
                    "from": "app", "version": __version__, "os": review.system(),
                    "consent": True, "work": body["work"]}
    assert calls[0]["url"] == review.ENDPOINT == "https://dopeiptv.org/reviews/send"


def test_topics_are_separate_from_any_public_text(posted):
    calls, _ = posted
    assert review.send(3, "", "", personal=(), topics=("server", "design")) == review.SENT
    body = calls[0]["body"]
    assert set(body) == set(review.FIELDS) | {"topics"}
    assert body["topics"] == ["design", "server"]
    assert body["text"] == body["name"] == ""
    assert _works(body)
    assert "topics" not in review.fields(3, "", "", personal=(), lang="sv")
    all_topics = review.fields(4, "Good", "", personal=(), lang="sv", topics=review.TOPICS)
    assert all_topics["topics"] == ["picture", "stability", "design", "server", "features", "usability"]
    assert all_topics["text"] == "Good"


@pytest.mark.parametrize("topics", [("other",), ("server", "server"), ("",), "picture", ("design",) * 7])
def test_unrecognised_topics_never_go_out(posted, topics):
    calls, _ = posted
    with pytest.raises(ValueError):
        review.send(3, "", "", personal=(), topics=topics)
    assert not calls


def _works(body: dict) -> bool:
    # The site's rule (donate/reviews.py work_digest on the website
    # branch), written out again here so a change on one side shows.
    said = f"{body['stars']}\n{body['text']}\n{body['name']}".encode("utf-8")
    n = body["work"]
    assert isinstance(n, int) and not isinstance(n, bool) and 0 <= n < 1 << 32
    digest = hashlib.sha256(b"r1:" + hashlib.sha256(said).hexdigest()[:40].encode() + b":" + str(n).encode()).digest()
    return int.from_bytes(digest[:4], "big") >> (32 - 18) == 0


def test_a_review_carries_its_work_and_a_robot_would_pay_for_each(posted):
    calls, _answer = posted
    assert review.WORK_BITS == 18
    review.send(5, "Works on my TV", "Kim", personal=(), lang="en")
    review.send(5, "Works on my TV", "Kim", personal=(), lang="en")
    first, second = calls[0]["body"], calls[1]["body"]
    assert _works(first) and _works(second)
    # A second try sends another number, so the site never takes it for
    # the first one sent again.
    assert first["work"] != second["work"]
    # The work holds for what the review says and nothing else.
    assert not _works(dict(first, text="Works on my TV!")) or not _works(dict(first, stars=4))


def test_work_found_or_not_sent(monkeypatch, posted):
    calls, _answer = posted
    monkeypatch.setattr(review, "WORK_TRIES", 0)
    assert review.send(5, "x", "", personal=(), lang="en") == review.LATER
    assert calls == []


def test_consent_is_always_said_and_the_system_one_of_three():
    for stars in review.STARS:
        f = review.fields(stars, "", "", personal=(), lang="en")
        assert f["consent"] is True and f["from"] == "app"
        assert f["os"] in ("Linux", "Windows", "macOS")


def test_stars_are_one_to_five_and_nothing_else():
    for bad in (0, 6, -1, True, False, 3.0, "4", None):
        with pytest.raises(ValueError):
            review.fields(bad, "", "", personal=(), lang="en")


def test_words_and_name_are_capped_plain_and_one_line():
    long = "a" * (review.TEXT_MAX + 500)
    f = review.fields(5, long, "x" * 100, personal=(), lang="en")
    assert len(f["text"]) == review.TEXT_MAX and len(f["name"]) == review.NAME_MAX
    f = review.fields(5, "one\r\ntwo\x00\x1b[31m\tthree\u0085", "An\nna\t B", personal=(), lang="en")
    assert f["text"] == "one\ntwo[31m three"
    assert f["name"] == "An na B"
    # A lone surrogate goes as UTF-8 can carry it.
    f = review.fields(5, "ok \ud800", "", personal=(), lang="en")
    f["text"].encode("utf-8")
    assert f["text"].startswith("ok")


def test_no_lang_is_english():
    assert review.fields(3, "", "", personal=(), lang="")["lang"] == "en"


def test_a_login_never_goes(posted):
    calls, _answer = posted
    personal = report.personal_values([{"name": "Pirat", "server": "http://iptv.example.net:8080",
                                        "username": "anna77", "password": "s3cretpass"}])
    review.send(5, "My login is anna77 and s3cretpass on iptv.example.net", "anna77",
                personal=personal, lang="en")
    body = json.dumps(calls[0]["body"])
    for secret in ("anna77", "s3cretpass", "iptv.example.net"):
        assert secret not in body


def test_the_computers_account_name_is_left_alone(monkeypatch):
    import getpass
    monkeypatch.setattr(getpass, "getuser", lambda: "kim")
    assert review.fields(5, "Kim loves it", "Kim", personal=(), lang="en")["name"] == "Kim"


def test_the_site_answers_as_how_it_went(posted):
    _calls, answer = posted
    cases = [(200, b'{"ok": true}', review.SENT), (200, b'{"ok": false}', review.LATER),
             (200, b"not json", review.LATER), (200, b"[]", review.LATER),
             (400, b"{}", review.REFUSED), (403, b"{}", review.MODIFIED),
             (429, b"{}", review.TOMORROW), (500, b"", review.LATER), (302, b"", review.LATER),
             (404, b"", review.LATER)]
    for status, data, want in cases:
        answer["status"], answer["data"] = status, data
        assert review.send(3, "", "", personal=(), lang="en") == want, status


def test_no_network_is_later(monkeypatch):
    def down(url, body, timeout):
        raise OSError("no route")
    monkeypatch.setattr(review, "_post", down)
    assert review.send(3, "", "", personal=(), lang="en") == review.LATER


def test_a_modified_build_sends_nothing(posted):
    calls, _answer = posted
    build_check.set_verdict(Verdict(MODIFIED, reason="files", extra=("dopeiptv/x.py",), count=1))
    assert review.send(5, "hi", "", personal=(), lang="en") == review.MODIFIED
    assert calls == []


def test_only_https_to_dopeiptv_org(monkeypatch):
    sent = []
    import dopeiptv.core._lazy_requests as lazy
    monkeypatch.setattr(lazy.requests, "post", lambda *a, **k: sent.append((a, k)))
    for url in ("http://dopeiptv.org/reviews/send", "https://evil.example/reviews/send",
                "https://dopeiptv.org.evil.example/x", "ftp://dopeiptv.org/x",
                "https://user@evil.example/x"):
        with pytest.raises(ValueError):
            review._post(url, b"{}", 1.0)
        assert review.send(5, "", "", personal=(), lang="en", endpoint=url) == review.LATER
    assert sent == []


def test_no_redirect_and_the_builds_header(monkeypatch):
    seen = {}

    class Answer:
        status_code = 200
        content = b'{"ok": true}'

    def post(url, **kw):
        seen.update(kw, url=url)
        return Answer()
    import dopeiptv.core._lazy_requests as lazy
    monkeypatch.setattr(lazy.requests, "post", post)
    assert review.send(2, "x", "", personal=(), lang="en") == review.SENT
    assert seen["url"] == review.ENDPOINT and seen["allow_redirects"] is False
    headers = seen["headers"]
    assert headers[build_check.HEADER] == "official"
    assert headers["User-Agent"] == f"dopeIPTV/{__version__}"
    assert set(headers) == {"Content-Type", "User-Agent", build_check.HEADER}
    assert json.loads(seen["data"].decode("utf-8"))["text"] == "x"


def test_the_words_are_never_logged(posted, caplog):
    import logging
    with caplog.at_level(logging.DEBUG):
        review.send(5, "Secret words here", "Hidden Name", personal=(), lang="en")
    said = " ".join(r.getMessage() for r in caplog.records)
    assert "Secret words" not in said and "Hidden Name" not in said
