#!/usr/bin/env python3
"""Tests for the admin page's places (admin/index.html, admin.js,
feedback.js, admin.css): the sidebar and the phone's bar, Home's to-do and
its week, the Inbox's views and conversation, Reviews approved by hand, Tips
on a page of their own - and the addresses the pushes open still landing
where they did.

Plain Python: ``python3 donate/test_admin_places.py`` runs them all (pytest
finds them too). They read the page's files; nothing is started.
"""

from __future__ import annotations

import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))


def _read(name: str) -> str:
    with open(os.path.join(HERE, "admin", name), encoding="utf-8") as fh:
        return fh.read()


def test_the_sidebar_has_every_place_and_the_phone_bar_the_rest_behind_more():
    html = _read("index.html")
    nav = html[html.index('<nav class="nav"'):html.index("</nav>", html.index('<nav class="nav"'))]
    places = re.findall(r'<a href="#([a-z]+)" data-(tab|section)="([a-z]+)"( class="side-only")?>', nav)
    assert [(h, t) for h, _, t, _ in places] == [
        ("home", "home"), ("inbox", "feedback"), ("reviews", "reviews"), ("statistics", "statistics"),
        ("tips", "tips"), ("builds", "builds"), ("waitlist", "waitlist"), ("account", "account")]
    # On a phone: Home, Inbox, Reviews and Statistics; the rest behind More, on every page.
    assert [t for _, _, t, side in places if not side] == ["home", "feedback", "reviews", "statistics"]
    assert 'id="nav-more"' in nav
    more = html[html.index('id="phone-more"'):]
    for _, _, t, side in places:
        assert (f'data-tab="{t}"' in more) == bool(side), t
    # The two counts beside their places, and who is signed in at the foot.
    assert 'id="fb-count" hidden' in nav and 'id="rv-count" hidden' in nav and 'id="me"' in html
    for tab in ("home", "overview", "visitors", "analysis", "tips", "feedback", "reviews", "waitlist", "builds",
                "account"):
        assert f'id="tab-{tab}"' in html, tab
    # The page's own policy: no style or script written into it.
    assert " style=" not in html and not re.search(r"<script(?![^>]*\bsrc=)", html)


def test_old_addresses_land_on_the_new_places():
    js = _read("admin.js")
    assert 'name === "feedback" || name === "inbox"' in js and 'name === "payments" || name === "tips"' in js
    assert 'name === "overview" || name === "sync"' in js and 'name === "reviews"' in js
    # The Inbox's address is written as #inbox, and the places are links the keyboard reaches.
    assert 'h = window.AdminFeedback ? window.AdminFeedback.toHash() : "inbox";' in js
    assert 'return "inbox" + (s ? "?" + s : "");' in _read("feedback.js")
    assert 'a[data-tab], a[data-section]' in js


def test_home_reads_what_is_there_and_asks_for_nothing_new():
    js = _read("admin.js")
    for part in ("function homeInbox(", "function homeReviews(", "function homeProblems(", "function homeWeek(",
                 "function homeWhere(", "function homeReleases("):
        assert part in js, part
    # The endpoints the page always had - no summary of its own.
    assert "/admin/summary" not in js and "/admin/home" not in js
    assert "apps_new_countries" in js and "FB.latest()" in js and "RV.latest()" in js


def test_tips_have_their_page_and_statistics_say_nothing_of_what_is_empty():
    js, html = _read("admin.js"), _read("index.html")
    start = html.index('id="tab-tips"')
    tips = html[start:html.index('id="tab-', start + 1)]
    for part in ('id="tips-kpis"', 'id="payments"', 'id="funnel-card"', 'id="years"'):
        assert part in tips, part
    assert "function tipsPage(" in js and "function sayNothingYet(" in js
    assert 'id="nothing-yet"' in html and "function explain(" in js


def test_the_inbox_views_and_a_site_question_shows_only_what_they_wrote():
    js = _read("feedback.js")
    for view in ('["todo", "To do"]', '["waiting", "Waiting for them"]', '["done", "Done"]', '["problems", "Problems"]'):
        assert view in js, view
    assert "function waitsForMe(i, r) {" in js and "const newProblem = (g) =>" in js and "count(toAnswer(r))" in js
    # A question from the website: what they wrote and their language - never a browser or a system.
    assert 'bits.push("From the website", r.lang ? langName(r.lang) : "");' in js
    assert 'if (i.from === "site") { return "site" + (i.lang ? " · " + langName(i.lang) : ""); }' in js
    assert "Asked on the website, with no way to answer it there" in js


def test_back_leads_from_a_message_to_the_list_and_the_address_says_what_is_open():
    js, kit = _read("feedback.js"), _read("admin.js")
    assert "if (!cur && !keep) { K.step(); }" in js and 'p.set("open", rk)' in js and "function fromHash(p)" in js
    assert "window.AdminFeedback.fromHash(p)" in kit and "window.AdminReviews.fromHash(p)" in kit
    assert "from: leaving" in kit and "back: back, from: from" in kit


def test_no_script_calls_what_is_not_there():
    """A function taken away while a row still used it left the whole list
    empty, for the messages from an app run from source alone."""
    import re
    known = set("""if for while switch catch return function typeof super async get set new void delete in of await
        fetch setTimeout clearTimeout setInterval clearInterval parseInt parseFloat isNaN isFinite encodeURIComponent
        decodeURIComponent Array Object String Number Boolean Date Map Set Promise Error RegExp Uint8Array btoa atob
        matchMedia getComputedStyle Blob URL URLSearchParams DOMParser translate rotate ClipboardItem requestAnimationFrame cancelAnimationFrame confirm alert Symbol BigInt JSON Math""".split())
    missing: set = set()
    for name in ("feedback.js", "admin.js", "builds.js", "waitlist.js", "account.js"):
        js = _read(name)
        js = re.sub(r"/\*.*?\*/", " ", js, flags=re.S)
        js = re.sub(r'"(?:[^"\\\n]|\\.)*"', '""', js)
        js = re.sub(r"(?m)(^|\s)//.*$", " ", js)
        called = set(re.findall(r"(?<![.\w$])([A-Za-z_$][\w$]*)\(", js))
        made = set(re.findall(r"function\s+([\w$]+)", js)) | set(re.findall(r"([\w$]+)\s*(?:=(?!=)|=>|:)", js))
        for args in re.findall(r"\(([^()]*)\)\s*(?:=>|\{)", js) + re.findall(r"[{\[]([\w$,\s]+)[}\]]\s*=", js) + \
                re.findall(r"(?:const|let|var)\s+([^;=]*)", js):
            made |= set(re.findall(r"[\w$]+", args))
        missing |= {(name, f) for f in called - made - known}
    assert not missing, missing


def test_what_is_written_is_what_they_read_kept_until_sent_and_can_be_taken_back():
    js = _read("feedback.js")
    # No ready-made answer beside the words: the field alone is sent.
    assert 'code: "note", text: f.text.trim()' in js and "Known problem, being worked on" not in js
    # The one ready sentence stands over the field, whole, before it goes - as the app says it.
    assert "This is fixed in version {v} - update dopeIPTV to get it." in js and "Their app shows this in the language it is set to." in js
    assert "function undoSend(o)" in js and "function keepDraft(" in js and '"pagehide"' in js
    assert "r.status === 409" in js and "known:" in js
    # The search is posted: its words are in no server log.
    assert 'send("/admin/feedback-find"' in js


def test_reviews_are_shown_only_when_approved_and_quiet_when_not_switched_on():
    js = _read("feedback.js")
    assert "/admin/reviews" in js and "/admin/review-mark" in js and "/admin/review-delete" in js
    assert "r.status === 404" in js and "Reviews aren't switched on yet" in js
    assert "reviews_waiting" in js and '"Show on site"' in js and '"Hide"' in js
    # Delete is asked first; nothing marks a review shown by itself.
    assert re.search(r'"Delete\\u2026"|"Delete…"', js) and "window.confirm(" in js[js.index("function rvAct("):]
    assert '"shown"' in js and "Nothing shows on dopeiptv.org until you approve it" in _read("admin.js")
    css = _read("admin.css")
    for rule in (".rv {", ".rv-top {", ".reviews.off {"):
        assert rule in css, rule


def test_a_marks_class_is_never_one_of_the_pages_own():
    # The visitor log's "Release" mark was class "app" - the admin's frame,
    # a grid as tall as the window - and drew a blue column down the row.
    # A class a mark is given styles nothing but marks.
    css = _read("admin.css")
    script = "".join(_read(n) for n in sorted(os.listdir(os.path.join(HERE, "admin"))) if n.endswith(".js"))
    marks = set(re.findall(r'badge\([^()]*,\s*"([a-z-]+)"\)', script)) | set(re.findall(r'"badge ([a-z-]+)', script))
    assert "update" in marks and "app" not in marks
    for cls in marks:
        alone = re.findall(r"(?:^|[\s,>+~}])\.%s(?![\w-])(?!\.)" % re.escape(cls), css, re.M)
        assert not alone, cls


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        fn()
        print("ok", name)
    print(f"{len(tests)} passed")
