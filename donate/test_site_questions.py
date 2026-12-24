"""Questions from the site, answered on the site - with no new storage:
the feedback dialog's "I'd like an answer" (nav.js, iptvAsks) keeps a
random code in the browser and sends only its SHA-256, as the app does; the
help page's "Your questions" (help.js) asks POST /feedback/replies with the
hashes and sends a reply as a follow-up to the same hash ("thread"); the
service keeps and answers them as it does the app's (feedback.py)."""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SITE = os.path.join(ROOT, "site")
sys.path.insert(0, HERE)

import feedback  # noqa: E402
import test_front_server as front_server  # noqa: E402
from test_feedback_threads import _admin_post  # noqa: E402
from test_help_page import _page  # noqa: E402
from test_official import _call, _service  # noqa: E402

release = front_server.release
jq = pytest.mark.skipif(shutil.which("jq") is None, reason="no jq")
node = pytest.mark.skipif(shutil.which("node") is None, reason="no node")

KEYS = ("fbs_answer", "fbs_answer_note", "fbs_sent_answer", "fbs_to_answers", "help_q_ask", "help_q_note",
        "asks_h", "asks_p", "asks_asked", "asks_forget", "asks_needinfo", "asks_thanks", "asks_known",
        "asks_fixed", "asks_fixed_next", "asks_waiting", "asks_answer", "asks_replied", "asks_reply_hint",
        "asks_reply_ph", "asks_reply_send", "asks_reply_sent", "asks_reply_failed", "asks_reply_closed",
        "asks_failed")
# The section's words as help.js reads them (data-*), by their key.
DATA = {"asked": "asks_asked", "waiting": "asks_waiting", "answer": "asks_answer", "replied": "asks_replied",
        "thanks": "asks_thanks", "known": "asks_known", "fixed": "asks_fixed", "fixednext": "asks_fixed_next",
        "needinfo": "asks_needinfo", "hint": "asks_reply_hint", "ph": "asks_reply_ph", "send": "asks_reply_send",
        "sent": "asks_reply_sent", "sendfailed": "asks_reply_failed", "closed": "asks_reply_closed",
        "wait": "fbs_wait", "failed": "asks_failed", "forget": "asks_forget"}
ORIGIN = "https://dopeiptv.org"
CODE = "5e" * 32                      # a code as the browser makes it: 32 random bytes as hex


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as fh:
        return fh.read()


def _words(code):
    return json.loads(_read("site", "lang", f"{code}.json"))


def _codes():
    return sorted(f[:-5] for f in os.listdir(os.path.join(SITE, "lang")) if f.endswith(".json"))


def _attr(tag, name):
    m = re.search(r'\s' + re.escape(name) + r'="([^"]*)"', tag)
    return None if m is None else html.unescape(m.group(1))


def _iife(js, start):
    """The function expression that begins at *start*, up to its own `})();`."""
    i = js.index(start)
    return js[i:js.index("\n})();\n", i) + len("\n})();")]


# -- the words ------------------------------------------------------------------------

def test_every_language_has_the_words_with_their_places():
    en = _words("en")
    for code in _codes():
        w = _words(code)
        for k in KEYS:
            assert isinstance(w.get(k), str) and w[k].strip(), (code, k)
            assert "<" not in w[k] and ">" not in w[k], (code, k)
            # The app's {date} / {version} made the site's own, none left over.
            assert "{" not in w[k] and "}" not in w[k], (code, k)
        for k in ("asks_asked", "asks_answer", "asks_replied"):
            assert w[k].count("%DATE%") == 1, (code, k)
        assert w["asks_fixed"].count("%V%") == 1, code
        assert "%" not in w["asks_fixed_next"] + w["asks_waiting"], code
        if code != "en":
            # Its own words, not English left in.
            assert sum(w[k] == en[k] for k in KEYS) <= 2, code
    sv = _words("sv")
    assert sv["fbs_answer"] == "Jag vill ha svar" and sv["asks_h"] == "Dina frågor"
    assert sv["help_q_ask"] == "Ställ en fråga" and sv["help_q_note"] == "Svaret visas här, i den här webbläsaren."
    # The dialog no longer says nobody can answer.
    assert "answer" not in en["fbs_intro"].lower()


# -- the help page ----------------------------------------------------------------------

@jq
@pytest.mark.parametrize("lang", ["en", "sv", "ar", "ja"])
def test_the_help_page_has_your_questions_and_ask_a_question(release, lang):
    page = _page(release, lang)
    w = _words(lang)
    m = re.search(r'<section class="help-asks" id="your-questions"[^>]*>', page)
    assert m, "no Your questions"
    tag = m.group(0)
    # Hidden until help.js finds questions in this browser.
    assert " hidden " in tag + " " and 'aria-labelledby="asksH"' in tag
    for name, key in DATA.items():
        assert _attr(tag, "data-" + name) == w[key], (lang, name)
    section = page[m.start():page.index("</section>", m.start())]
    assert f'<h2 id="asksH">{html.escape(w["asks_h"], quote=False)}</h2>' in section
    assert 'id="asksList"' in section and 'id="asksNote"' in section and 'role="status"' in section
    # It sits first, before the topics.
    assert page.index('id="your-questions"') < page.index('class="help-pick"')
    # Still stuck: Ask a question opens the footer's dialog as a question.
    stuck = page[page.index('<aside class="help-stuck">'):]
    stuck = stuck[:stuck.index("</aside>")]
    ask = re.search(r'<a class="btn primary" href="/about/#contact" data-feedback data-ask>([^<]*)</a>', stuck)
    assert ask and html.unescape(ask.group(1)) == w["help_q_ask"]
    assert html.escape(w["help_q_note"], quote=False) in stuck
    assert 'data-feedback>' in stuck.replace("data-feedback data-ask>", "")     # Send feedback still there


@jq
@pytest.mark.parametrize("lang", ["en", "sv"])
def test_the_dialogs_new_words_go_with_every_page(release, lang):
    w = _words(lang)
    for page in (_page(release, lang), front_server._front(release, lang)):
        tag = re.search(r'<div id="feedback-i18n"[^>]*>', page).group(0)
        assert _attr(tag, "data-answer") == w["fbs_answer"]
        assert _attr(tag, "data-answernote") == w["fbs_answer_note"]
        assert _attr(tag, "data-sentanswer") == w["fbs_sent_answer"]
        assert _attr(tag, "data-toanswers") == w["fbs_to_answers"]


def test_your_questions_are_on_the_help_pages_first_view_alone():
    css = _read("public", "style.css")
    assert "body.hv-search .help-asks, body.hv-topic .help-asks { display: none; }" in css
    js = _read("public", "help.js")
    route = js[js.index("function route(first)"):js.index("window.addEventListener('hashchange', function () { route(false); });")]
    assert "if (first || id === 'your-questions') home();" in route


# -- the browser's side ---------------------------------------------------------------------

def test_the_dialog_sends_the_codes_hash_never_the_code():
    js = _read("public", "nav.js")
    dialog = _iife(js, "(function () {\n  \"use strict\";\n  var words = document.getElementById(\"feedback-i18n\")")
    send = dialog[dialog.index("function send()"):]
    send = send[:send.index("\n  }\n")]
    assert 'var code = el.ask && el.ask.checked ? iptvAsks.code() : "";' in send
    assert "iptvAsks.hash(code)" in send and "if (reply) { body.reply = reply; }" in send
    body = send[send.index("var body = {"):send.index("};", send.index("var body = {"))]
    assert "code" not in body
    # Kept only once the service took it - and not when it was the same
    # words again, which no answer comes to.
    assert send.index("if (!r.ok)") < send.index("iptvAsks.add(code, text)")
    assert "var asked = !!code && !got.duplicate;" in send
    # A question ticks it, unless the person chose; Ask a question presets both.
    assert 'el.ask.checked = k === "question";' in dialog and "askTouched" in dialog
    assert 'open(a.hasAttribute("data-ask"))' in dialog
    assert 'toLink.href = "/help/#your-questions";' in dialog


def test_the_help_page_asks_with_the_hashes_and_shows_the_answers_as_text():
    js = _read("public", "help.js")
    part = js[js.index("/* Your questions:"):]
    assert "fetch('/feedback/replies'" in part and "'X-Dopeiptv-Report': '1'" in part
    assert "body: JSON.stringify({ codes: hashes })" in part
    assert "thread: hash" in part and "from: 'site'" in part and "hp: ''" in part
    # Words from the service and the browser shown as words, never markup.
    assert "innerHTML" not in part and "insertAdjacentHTML" not in part and "outerHTML" not in part
    # Every fixed answer the service can give has the site's own words.
    assert feedback.REPLY_CODES == ("thanks", "known", "fixed", "needinfo", "note")
    for code in ("thanks", "known", "needinfo"):
        assert f"{code}: '{code}'" in part
    assert "T.fixed.replace('%V%', v)" in part and "T.fixednext" in part
    # A reply box only for an answer that lets them reply.
    assert "if (e.a.open) open = item;" in part and "else if (open) replyBox(ask, hash, li);" in part
    assert "r.status === 409" in part and "T.closed" in part
    # Back to the tab asks again at most once a minute.
    assert "Date.now() - asked > 60000" in part


@node
def test_the_browser_keeps_its_codes_as_the_policy_says():
    js = _read("public", "nav.js")
    asks = _iife(js, "var iptvAsks = (function () {")
    harness = """
const store = {};
globalThis.localStorage = {
  getItem: (k) => (k in store ? store[k] : null),
  setItem: (k, v) => { store[k] = String(v); },
  removeItem: (k) => { delete store[k]; },
};
globalThis.window = globalThis;
""" + asks + """
(async () => {
  const out = { ok: iptvAsks.ok() };
  const c = iptvAsks.code();
  out.code = c;
  out.hash = await iptvAsks.hash(c);
  out.other = iptvAsks.code();
  const day = 864e5, now = Date.now();
  // 25 questions: the newest 20 kept, newest first, each cut to 80 letters.
  for (let i = 0; i < 25; i++) iptvAsks.add(iptvAsks.code(), "q" + i + " " + "😀".repeat(100));
  out.many = iptvAsks.list().map((a) => [a.q.split(" ")[0], Array.from(a.q).length]);
  out.keys = Object.keys(store);
  // What a browser holds is looked at again: a bad code, an old one, and
  // an old one with a recent reply.
  store["dopeiptv-asks"] = JSON.stringify([
    { code: "nothex", t: now, q: "x", r: [] },
    { code: "a".repeat(64), t: now - 121 * day, q: "old", r: [] },
    { code: "b".repeat(64), t: now - 200 * day, q: "lives on", r: [{ t: now - day, q: "my reply" }] },
    { code: "c".repeat(64), t: now - day, q: "new", r: "nonsense", extra: "dropped" },
  ]);
  out.looked = iptvAsks.list();
  iptvAsks.replied("c".repeat(64), "thanks, it works");
  out.replied = iptvAsks.list().find((a) => a.code === "c".repeat(64)).r.map((r) => r.q);
  iptvAsks.remove("b".repeat(64));
  iptvAsks.remove("c".repeat(64));
  out.gone = "dopeiptv-asks" in store;
  console.log(JSON.stringify(out));
})();
"""
    run = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=30, check=False)
    assert run.returncode == 0, run.stderr
    out = json.loads(run.stdout)
    assert out["ok"] is True
    assert re.fullmatch(r"[0-9a-f]{64}", out["code"]) and out["code"] != out["other"]
    # The same hash the app makes of its own code, and the service takes.
    assert out["hash"] == hashlib.sha256(out["code"].encode("ascii")).hexdigest()
    assert feedback._HASH.match(out["hash"])
    assert [q for q, _n in out["many"]] == [f"q{i}" for i in range(24, 4, -1)]
    assert all(n == 80 for _q, n in out["many"])
    assert out["keys"] == ["dopeiptv-asks"]          # the probe of ok() left nothing behind
    assert [a["q"] for a in out["looked"]] == ["new", "lives on"]
    assert out["looked"][0] == {"code": "c" * 64, "t": out["looked"][0]["t"], "q": "new", "r": []}
    assert out["replied"] == ["thanks, it works"]
    assert out["gone"] is False


# -- the service ----------------------------------------------------------------------------

def _site(text, **more):
    return {"kind": "feedback", "from": "site", "version": "site", "os": "Web", "text": text,
            "topic": "question", "area": "", "hp": "", **more}


def test_a_question_from_the_site_is_answered_and_replied_to_there():
    srv, stats, donate = _service()
    hashed = hashlib.sha256(CODE.encode("ascii")).hexdigest()
    page = {"X-Dopeiptv-Report": "1", "Origin": ORIGIN}
    try:
        question = _site("How do I add my own EPG to an M3U list?", reply=hashed)
        # Only from the site's own pages.
        assert _call(srv, "POST", "/feedback/report", None, question,
                     headers={"X-Dopeiptv-Report": "1", "Origin": "https://example.org"})[0] == 403
        status, got = _call(srv, "POST", "/feedback/report", None, question, headers=page)
        assert status == 200 and got.get("ok") and not got.get("duplicate")
        rid = got["id"]
        # The same words again are kept once: the browser keeps no code for them.
        assert _call(srv, "POST", "/feedback/report", None, question, headers=page)[1].get("duplicate") is True
        with open(os.path.join(stats, "feedback.jsonl"), encoding="utf-8") as fh:
            rows = [json.loads(line) for line in fh]
        assert len(rows) == 1 and rows[0]["reply"] == hashed and rows[0]["from"] == "site"
        assert CODE not in json.dumps(rows)                       # the code itself never came
        # Nothing yet; then an answer that asks for more, which lets them reply.
        status, told = _call(srv, "POST", "/feedback/replies", None, {"codes": [hashed]}, headers=page)
        assert status == 200 and not told["replies"].get(hashed)
        assert _admin_post(srv, donate, "/admin/feedback-reply",
                           {"target": "report", "key": rid, "code": "needinfo",
                            "text": "Which version?"}) == (200, {"ok": True})
        status, told = _call(srv, "POST", "/feedback/replies", None, {"codes": [hashed]}, headers=page)
        last = told["replies"][hashed][-1]
        assert last["code"] == "needinfo" and last["text"] == "Which version?" and last["open"] is True
        # The reply from the help page: the same hash as its thread.
        reply = _site("2.0.1 on Fedora.", thread=hashed)
        assert _call(srv, "POST", "/feedback/report", None, reply,
                     headers={"X-Dopeiptv-Report": "1"})[0] == 403    # no Origin: not the site's page
        assert _call(srv, "POST", "/feedback/report", None, reply, headers=page)[0] == 200
        assert _call(srv, "POST", "/feedback/report", None, _site("Again?", thread=hashed),
                     headers=page) == (409, {"error": "closed"})
        status, told = _call(srv, "POST", "/feedback/replies", None, {"codes": [hashed]}, headers=page)
        assert "open" not in told["replies"][hashed][-1]
        # Without the page's header the answers are not given.
        assert _call(srv, "POST", "/feedback/replies", None, {"codes": [hashed]},
                     headers={"Origin": ORIGIN})[0] == 400
    finally:
        srv.shutdown()
        srv.server_close()


# -- the policy -----------------------------------------------------------------------------

@pytest.mark.parametrize("lang,days,storage,after", [("en", "120 days", "cookies", "support"),
                                                     ("sv", "120 dagar", "kakor", "stod")])
def test_the_policy_says_the_code_stays_in_the_browser_and_only_its_hash_goes(lang, days, storage, after):
    text = _read("site", "legal", lang, "privacy.html")
    form = text[text.index("<h3>The feedback form</h3>" if lang == "en" else "<h3>Feedbackformuläret</h3>"):]
    form = form[:form.index("<h3", 10)]
    assert "<code>dopeiptv-asks</code>" in form and "SHA-256" in form and days in form
    kept = text[text.index(f'<h2 id="{storage}">'):text.index(f'<h2 id="{after}">')]
    assert "<code>dopeiptv-asks</code>" in kept and "80" in kept and "20" in kept
