#!/usr/bin/env python3
"""The waiting list for the Apple app's test (waitlist.py, mx.py, donate.py's
/apple/waitlist and /apple/leave, the admin page's Waiting list tab,
render.jq apple_waitlist): what is kept and what never is, the same answer
whether an address was on the list or not, a code made for an address
already there removing nothing, the form again with each error beside its
field, no JavaScript needed, the robots' field, the site's own origin, the
rate limit, the end of the list after the release, and the DNS answer read
as from outside. Every address here is made up (example.org and the like).

Plain Python: ``python3 donate/test_waitlist.py`` runs them all (pytest
finds them too). Everything in a temporary directory.
"""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import os
import random
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import mx  # noqa: E402
import waitlist  # noqa: E402

DAY = 86400.0


def _list() -> waitlist.WaitList:
    return waitlist.WaitList(tempfile.mkdtemp())


def _raw(w: waitlist.WaitList) -> dict:
    with open(w.path, encoding="utf-8") as fh:
        return json.load(fh)


def test_a_write_a_stop_cut_short_leaves_no_copy_of_the_list():
    # The computer stopped in the middle of a write: the new file, with every
    # address on the list, stayed beside it for good.
    w = _list()
    code, _new = w.add("anna@example.org", ["iphone"], "en", "", 1000.0)
    left = w.path + ".new.0123abcd"
    shutil.copy(w.path, left)
    assert w.leave(code, 1001.0) and not os.path.exists(left)
    shutil.copy(w.path, left)
    assert w.closed(1002.0, False) is False            # looked at every hour, whoever asks
    assert os.listdir(w.folder) == [waitlist.FILE]


# -- what is typed -------------------------------------------------------------

def test_an_address_is_checked_by_its_form():
    ok = ["anna@example.org", "Anna.Test+tv@Example.ORG", "o'neil@example.co.uk", "a@b.se",
          "x@xn--bcher-kva.example", "lina@bücher.example"]
    for text in ok:
        assert waitlist.address(text), text
    assert waitlist.address("Anna.Test@Example.ORG") == ("Anna.Test@example.org", "example.org")
    assert waitlist.address("lina@bücher.example")[1] == "xn--bcher-kva.example"
    assert waitlist.address(" anna@example.org\n") == ("anna@example.org", "example.org")   # pasted
    bad = ["", "anna", "anna@", "@example.org", "anna@example", "anna@example.", "anna@@example.org",
           "an na@example.org", "anna@exa mple.org", "anna@[192.0.2.1]", "anna@192.0.2.1", "anna@-x.org",
           "anna@x-.org", ".anna@example.org", "an..na@example.org", "anna.@example.org",
           "anna@exa\nmple.org", "anna\x00@example.org", "ännä@example.org", "a" * 65 + "@example.org",
           "anna@" + "x" * 64 + ".org", "anna@" + ("a." * 130) + "org", None, 5, ["anna@example.org"]]
    for text in bad:
        assert waitlist.address(text) is None, text


def test_the_devices_are_the_forms_own_each_once_in_its_order():
    assert waitlist.devices(["appletv", "iphone", "appletv", "android", 7]) == ["iphone", "appletv"]
    assert waitlist.devices("ipad") == ["ipad"]
    assert waitlist.devices([]) == [] and waitlist.devices(None) == []


# -- the list ------------------------------------------------------------------

def test_a_new_address_keeps_only_what_the_privacy_policy_says():
    w = _list()
    code, new = w.add("Anna@example.org", ["iphone", "ipad"], "sv", "Vi använder din adress...", 1_800_000_000)
    assert new and waitlist.CODE_RE.match(code)
    (e,) = _raw(w)["entries"]
    assert set(e) == {"id", "email", "devices", "lang", "at", "agreed", "code", "invited"}
    assert e["email"] == "Anna@example.org" and e["devices"] == ["iphone", "ipad"] and e["lang"] == "sv"
    assert e["at"] == "2027-01-15T08:00:00Z" and e["agreed"] == "Vi använder din adress..."
    assert e["invited"] is None
    # The code's hash, never the code.
    assert e["code"] == waitlist.code_hash(code) and code not in json.dumps(_raw(w))
    if hasattr(os, "geteuid"):
        assert stat.S_IMODE(os.stat(w.path).st_mode) == 0o600


def test_an_address_already_there_gets_a_code_that_removes_nothing():
    w = _list()
    first, _ = w.add("anna@example.org", ["iphone"], "en", "words", 1000)
    written = []
    real = w._write
    w._write = lambda data: written.append(1) or real(data)
    again, new = w.add("ANNA@Example.org", ["ipad"], "sv", "other", 2000)
    # The file is written either way: neither the page nor its time says which.
    assert not new and written == [1] and again != first
    (e,) = _raw(w)["entries"]
    assert e["devices"] == ["iphone"] and e["lang"] == "en"      # the first sign-up stands
    assert not w.leave(again, 3000) and len(_raw(w)["entries"]) == 1
    assert w.leave(first, 3000) and _raw(w)["entries"] == []
    assert not w.leave(first, 4000)                               # used once


def test_a_code_that_is_no_code_touches_nothing():
    w = _list()
    w.add("anna@example.org", ["iphone"], "en", "", 1000)
    for code in ("", "short", "x" * 25, "a" * 23 + "!", "../../etc/passwd", None):
        assert not w.leave(code, 1000)
    assert len(_raw(w)["entries"]) == 1


def test_the_admin_page_sees_the_list_newest_first_and_never_a_codes_hash():
    w = _list()
    w.add("old@example.org", ["iphone"], "en", "", 1000)
    w.add("new@example.org", ["ipad", "appletv"], "de", "", 5000)
    w.add("mid@example.net", ["iphone", "appletv"], "sv", "", 3000)
    v = w.view(6000)
    assert [r["email"] for r in v["entries"]] == ["new@example.org", "mid@example.net", "old@example.org"]
    assert "code" not in json.dumps(v["entries"]) and v["released"] is None
    assert v["totals"] == {"all": 3, "invited": 0, "iphone": 2, "ipad": 1, "appletv": 2}
    ids = [r["id"] for r in v["entries"]]
    assert w.mark([ids[0], "nonsense", 7], True, 7000) == 1
    assert w.view(8000)["totals"]["invited"] == 1
    assert w.mark([ids[0]], False, 9000) == 1 and w.view(9000)["totals"]["invited"] == 0
    assert w.remove("not a list") == 0 and w.remove([ids[1], ids[2]]) == 2
    assert [r["email"] for r in w.view(9000)["entries"]] == ["new@example.org"]


def test_the_list_closes_with_the_release_and_is_deleted_183_days_after():
    w = _list()
    w.add("anna@example.org", ["iphone"], "en", "", 1000)
    start = 1_800_000_000.0
    assert not w.closed(start, in_store=False)
    assert w.closed(start, in_store=True)
    day = _raw(w)["released"]
    assert day == time.strftime("%Y-%m-%d", time.gmtime(start)) and len(_raw(w)["entries"]) == 1
    assert w.view(start + 182 * DAY)["deleted_on"]
    assert len(_raw(w)["entries"]) == 1
    w.closed(start + 183 * DAY, in_store=True)
    assert _raw(w)["entries"] == [] and _raw(w)["released"] == day
    # Taken off the App Store again: the day stands, the list stays empty.
    w.add("late@example.org", ["iphone"], "en", "", start + 200 * DAY)
    assert w.closed(start + 200 * DAY, in_store=False) and _raw(w)["entries"] == []


def test_a_file_that_cannot_be_read_is_never_written_over():
    w = _list()
    with open(w.path, "w") as fh:
        fh.write("{not json")
    for call in (lambda: w.add("anna@example.org", ["iphone"], "en", "", 1),
                 lambda: w.view(1), lambda: w.leave("a" * 24, 1), lambda: w.remove(["0" * 12])):
        try:
            call()
        except waitlist.Broken:
            pass
        else:
            raise AssertionError("read a broken file")
    with open(w.path) as fh:
        assert fh.read() == "{not json"


def test_a_full_list_takes_no_more():
    w = _list()
    old = waitlist.MOST
    waitlist.MOST = 2
    try:
        w.add("a@example.org", ["iphone"], "en", "", 1)
        w.add("b@example.org", ["iphone"], "en", "", 2)
        try:
            w.add("c@example.org", ["iphone"], "en", "", 3)
        except waitlist.Full:
            pass
        else:
            raise AssertionError("full list grew")
        assert w.add("a@example.org", ["ipad"], "en", "", 4)[1] is False     # one there: the same answer
    finally:
        waitlist.MOST = old


# -- the DNS answer --------------------------------------------------------------

def _name(n: str) -> bytes:
    return b"".join(bytes([len(p)]) + p.encode() for p in n.split(".") if p) + b"\x00"


def _reply(qid, name, qtype, records=(), code=0, flags=0x8180, qd_name=None):
    head = struct.pack("!HHHHHH", qid, flags | code, 1, len(records), 0, 0)
    q = _name(qd_name or name) + struct.pack("!HH", qtype, 1)
    body = b""
    for rtype, data in records:
        body += b"\xc0\x0c" + struct.pack("!HHIH", rtype, 1, 300, len(data)) + data
    return head + q + body


def _mx(pref: int, host: str) -> bytes:
    return struct.pack("!H", pref) + _name(host)


def test_an_mx_answer_is_read_and_a_null_mx_says_no_mail():
    got = mx.answer(_reply(7, "example.org", mx.MX, [(mx.MX, _mx(10, "mail.example.org"))]), 7, "example.org", mx.MX)
    assert got == ("ok", [(mx.MX, "mail.example.org")])
    null = mx.answer(_reply(7, "example.org", mx.MX, [(mx.MX, _mx(0, ""))]), 7, "example.org", mx.MX)
    assert null == ("ok", [(mx.MX, "")])
    assert mx.answer(_reply(7, "example.org", mx.MX, code=3), 7, "example.org", mx.MX) == ("none", [])
    # A compressed exchange name, pointing back into the question.
    ptr = struct.pack("!H", 5) + b"\x04mail\xc0\x0c"
    assert mx.answer(_reply(9, "example.org", mx.MX, [(mx.MX, ptr)]), 9, "example.org", mx.MX)[1] == \
        [(mx.MX, "mail.example.org")]


def test_an_answer_not_to_this_question_or_not_whole_is_none():
    good = _reply(7, "example.org", mx.MX, [(mx.MX, _mx(10, "mail.example.org"))])
    assert mx.answer(good, 8, "example.org", mx.MX) is None                       # another id
    assert mx.answer(good, 7, "example.net", mx.MX) is None                       # another name
    assert mx.answer(good, 7, "example.org", mx.A) is None                        # another type
    assert mx.answer(_reply(7, "example.org", mx.MX, flags=0x0100), 7, "example.org", mx.MX) is None  # a query
    assert mx.answer(_reply(7, "example.org", mx.MX, flags=0x8380), 7, "example.org", mx.MX) is None  # cut short
    assert mx.answer(_reply(7, "example.org", mx.MX, code=2), 7, "example.org", mx.MX) is None       # SERVFAIL
    assert mx.answer(good[:-5], 7, "example.org", mx.MX) is None                  # cut off
    loop = _reply(7, "example.org", mx.MX, [(mx.MX, struct.pack("!H", 1) + b"\xc0\x2d")])
    assert mx.answer(loop, 7, "example.org", mx.MX) is None or True               # never raises, never loops


def test_any_bytes_at_all_are_read_without_an_exception():
    rnd = random.Random(int(os.environ.get("DOPEIPTV_FUZZ_SEED", "5")))
    base = _reply(7, "example.org", mx.MX, [(mx.MX, _mx(10, "mail.example.org")), (mx.MX, _mx(20, "mx2.example.org"))])
    began = time.monotonic()
    for i in range(4000):
        if i % 2:
            msg = bytearray(base)
            for _ in range(rnd.randint(1, 8)):
                msg[rnd.randrange(len(msg))] = rnd.randrange(256)
            msg = bytes(msg[:rnd.randint(0, len(msg))])
        else:
            msg = struct.pack("!H", 7) + bytes(rnd.randrange(256) for _ in range(rnd.randint(0, 300)))
        got = mx.answer(msg, 7, "example.org", mx.MX)
        assert got is None or got[0] in ("ok", "none")
    assert time.monotonic() - began < 30


def test_takes_mail_turns_away_only_on_a_definite_answer():
    real = mx.ask
    try:
        for answers, want in [
            ({mx.MX: ("ok", [(mx.MX, "mail.example.org")])}, True),
            ({mx.MX: ("ok", [(mx.MX, "")])}, False),                       # null MX
            ({mx.MX: ("none", [])}, False),                                # no such name
            ({mx.MX: ("ok", []), mx.A: ("ok", [(mx.A, b"\xc0\x00\x02\x01")])}, True),   # implicit MX
            ({mx.MX: ("ok", []), mx.A: ("ok", []), mx.AAAA: ("ok", [])}, False),
            ({mx.MX: None}, None),                                         # no answer: let through
            ({mx.MX: ("ok", []), mx.A: None, mx.AAAA: ("ok", [])}, None),
        ]:
            mx.ask = lambda name, qtype, until, where=None, a=answers: a.get(qtype)
            assert mx.takes_mail("example.org") is want, (answers, want)
    finally:
        mx.ask = real


def test_a_resolver_that_does_not_answer_lets_the_address_through_in_time():
    # A port nobody answers on, on this machine: no wait past the timeout.
    began = time.monotonic()
    assert mx.takes_mail("example.org", timeout=0.6, where=["127.0.0.1"]) is None
    assert time.monotonic() - began < 3


def test_resolv_conf_gives_addresses_only():
    d = tempfile.mkdtemp()
    p = os.path.join(d, "resolv.conf")
    with open(p, "w") as fh:
        fh.write("# x\nsearch lan\nnameserver 192.0.2.53\nnameserver not-an-address\n"
                 "nameserver fe80::1%em0\nnameserver 198.51.100.53\n")
    assert mx.servers(p) == ["192.0.2.53", "fe80::1"]
    assert mx.servers(os.path.join(d, "none")) == []


# -- the words and the page ------------------------------------------------------

KEYS = ["wl_h", "wl_sub", "wl_legend", "wl_email", "wl_join", "wl_fine", "wl_privacy", "wl_hp",
        "wl_err_email", "wl_err_domain", "wl_err_device", "wl_err_busy", "wl_err_failed",
        "wl_done_h", "wl_done_p", "wl_done_keep", "wl_done_again", "wl_leave_h", "wl_leave_p",
        "wl_leave_btn", "wl_leave_bad_h", "wl_leave_bad_p", "wl_gone_h", "wl_gone_p",
        "wl_closed_h", "wl_closed_p", "wl_back"]


def test_every_language_has_the_waiting_lists_words():
    langs = sorted(f[:-5] for f in os.listdir(os.path.join(ROOT, "site", "lang")) if f.endswith(".json"))
    assert len(langs) == 27
    en = json.load(open(os.path.join(ROOT, "site", "lang", "en.json"), encoding="utf-8"))
    for code in langs:
        words = json.load(open(os.path.join(ROOT, "site", "lang", code + ".json"), encoding="utf-8"))
        for k in [k for k in en if k.startswith(("android_", "wla_"))]:
            assert str(words.get(k) or "").strip(), (code, k)
        for k in KEYS:
            assert str(words.get(k) or "").strip(), (code, k)
            assert ("{email}" in words[k]) == ("{email}" in en[k]), (code, k)
        # A player for the service people have: no channels, no free TV,
        # no date, no price.
        text = " ".join(words[k] for k in KEYS + [k for k in words if k.startswith("wla_")]).lower()
        assert not re.search(r"\b(free tv|channels?|gratis|kanal|202\d)\b", text), code


def test_the_contact_address_is_the_sites_own():
    jq = open(os.path.join(ROOT, "site", "render.jq"), encoding="utf-8").read()
    assert f'"{waitlist.CONTACT}" as $EMAIL' in jq


def test_the_privacy_policy_has_the_waiting_list_where_the_form_links():
    jq = open(os.path.join(ROOT, "site", "render.jq"), encoding="utf-8").read()
    assert 'if $lang == "sv" then "vantelistan" else "waitlist" end' in jq
    for lang, anchor in (("sv", "vantelistan"), ("en", "waitlist")):
        text = open(os.path.join(ROOT, "site", "legal", lang, "privacy.html"), encoding="utf-8").read()
        assert f'<h3 id="{anchor}">' in text
        assert "TestFlight" in text and "183" in text and "info@solecraft.se" in text
        assert ("samtycke" if lang == "sv" else "consent") in text
        assert ("Apple, för inbjudan" if lang == "sv" else "Apple, for the invitation") in text


def test_the_privacy_policy_says_an_address_is_not_checked_to_be_its_typists():
    # No mail confirms an address (the maintainer's choice): the policy says
    # so plainly, how someone put on the list by another has it removed -
    # not by the link they never saw - and that the list is looked over by
    # hand before anyone is invited.
    said = {"en": ("Not checked to be yours", "anyone can put down someone else's address",
                   f'write to <a href="mailto:{waitlist.CONTACT}">{waitlist.CONTACT}</a> from that address',
                   "we look the list over by hand"),
            "sv": ("Inte kontrollerad som din", "vem som helst kan skriva upp någon annans adress",
                   f'skriv till <a href="mailto:{waitlist.CONTACT}">{waitlist.CONTACT}</a> från den adressen',
                   "går vi igenom listan för hand")}
    for lang, anchor in (("sv", "vantelistan"), ("en", "waitlist")):
        text = open(os.path.join(ROOT, "site", "legal", lang, "privacy.html"), encoding="utf-8").read()
        part = text[text.index(f'<h3 id="{anchor}">'):]
        part = part[:part.index("<h3 ", 5) if "<h3 " in part[5:] else len(part)]
        for words in said[lang]:
            assert words in part, (lang, words)


def _have_jq() -> bool:
    return shutil.which("jq") is not None


def _site(langs=("en", "sv", "ar"), apple=None, app="apple") -> str:
    """A site root as the service sees it: site/ (the checkout's, before the
    stores) and the Apple page rendered into public/i18n/<lang>/apple/."""
    import test_apple
    root = tempfile.mkdtemp()
    # The lists as they are while they are open, whatever is out by now.
    os.mkdir(os.path.join(root, "site"))
    for name in os.listdir(os.path.join(ROOT, "site")):
        here, there = os.path.join(ROOT, "site", name), os.path.join(root, "site", name)
        key = {"apple.json": "app_store", "android.json": "play_store"}.get(name)
        if key is None:
            os.symlink(here, there)
            continue
        with open(here, encoding="utf-8") as fh:
            conf = {**json.load(fh), key: "", "app_id": ""}
        with open(there, "w", encoding="utf-8") as fh:
            json.dump(conf, fh)
        if apple is None and name == app + ".json":
            apple = conf
    rel = os.path.join(root, "rel.json")
    with open(rel, "w") as fh:
        json.dump({"version": "1.7.0", "published_at": "2026-11-24T22:34:54Z", "notes": "",
                   "html_url": "https://github.com/slimture/dopeIPTV", "assets": []}, fh)
    for lang in langs:
        d = os.path.join(root, "public", "i18n", lang, app)
        os.makedirs(d)
        with open(os.path.join(d, "index.html"), "w", encoding="utf-8") as fh:
            fh.write(test_apple._render(rel, app, lang, apple, root))
    return root


def test_the_form_works_without_javascript_and_the_service_finds_its_parts():
    if not _have_jq():
        return
    root = _site()
    pub = os.path.join(root, "public")
    for lang in ("en", "sv", "ar"):
        page = open(os.path.join(pub, "i18n", lang, "apple", "index.html"), encoding="utf-8").read()
        block = page.partition(waitlist.START)[2].partition(waitlist.END)[0]
        assert 'method="post" action="/apple/waitlist#waitlist"' in block
        assert f'name="lang" value="{lang}"' in block and 'name="hp"' in block and "<script" not in block
        for d in waitlist.DEVICES:
            assert f'name="device" value="{d}">' in block and " checked" not in block
        w = waitlist.words(root, lang)
        again = waitlist.form(pub, lang, w, "anna@example", ["ipad", "appletv"], {"email": "wl_err_email"})
        assert 'value="anna@example" aria-invalid="true" autofocus>' in again
        assert 'value="ipad" checked>' in again and 'value="appletv" checked>' in again
        assert 'value="iphone">' in again
        assert f'id="wl-err-email">{waitlist._h(w["wl_err_email"])}</p>' in again
        assert '<p class="wl-err" id="wl-err-dev" hidden></p>' in again
        dev = waitlist.form(pub, lang, w, "", [], {"device": "wl_err_device"})
        assert f'id="wl-err-dev">{waitlist._h(w["wl_err_device"])}</p>' in dev
        # What was typed is shown as text, never as markup.
        sly = waitlist.form(pub, lang, w, '"><script>x</script>', [], {"email": "wl_err_email"})
        assert "<script>x" not in sly and "&quot;&gt;&lt;script&gt;" in sly
        out = waitlist.page(pub, lang, waitlist.done(w, "https://dopeiptv.org/apple/leave?c=" + "a" * 24)).decode()
        assert '<meta name="robots" content="noindex,nofollow">' in out
        assert '<meta name="referrer" content="strict-origin">' in out and 'content="index,follow"' not in out
        assert f'dir="{"rtl" if lang == "ar" else "ltr"}"' in out


def test_once_in_the_app_store_the_way_there_shows_and_no_form():
    if not _have_jq():
        return
    root = _site(("en",), {"app_store": "https://apps.apple.com/app/id123"})
    page = open(os.path.join(root, "public", "i18n", "en", "apple", "index.html"), encoding="utf-8").read()
    assert waitlist.START not in page and 'class="ap-end"' in page


# -- the service's routes ----------------------------------------------------------

ORIGIN = "https://dopeiptv.org"


def _service(root: str):
    stats = os.path.join(root, "stats")
    os.makedirs(stats, exist_ok=True)
    conf = os.path.join(root, "donate.conf")
    with open(conf, "w") as fh:
        fh.write(f"STATS_DIR={stats}\nLISTEN=127.0.0.1:0\nSITE_ROOT={root}\nADMIN_USERS=tester\n")
    os.environ["DONATE_CONFIG"] = conf
    os.environ["STATS_DIR"] = stats
    sys.modules.pop("donate", None)
    import donate
    from http.server import ThreadingHTTPServer
    srv = ThreadingHTTPServer(("127.0.0.1", 0), donate.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, stats, donate


def _call(srv, method, path, form=None, headers=None, ip="192.0.2.10"):
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
    h = {"X-Real-IP": ip}
    body = None
    if form is not None:
        body = urllib.parse.urlencode(form, doseq=True).encode()
        h["Content-Type"] = "application/x-www-form-urlencoded"
    h.update(headers or {})
    conn.request(method, path, body=body, headers=h)
    r = conn.getresponse()
    data = r.read().decode("utf-8", "replace")
    conn.close()
    return r.status, dict(r.getheaders()), data


def _join(srv, email, devices=("iphone",), lang="en", extra=None, headers=None, ip="192.0.2.10"):
    form = {"lang": lang, "device": list(devices), "email": email, "hp": ""}
    form.update(extra or {})
    return _call(srv, "POST", "/apple/waitlist", form, {"Origin": ORIGIN, **(headers or {})}, ip)


def _block(page: str) -> str:
    return page.partition(waitlist.START)[2].partition(waitlist.END)[0]


def test_the_service_answers_with_the_page_the_same_for_a_known_address():
    if not _have_jq():
        return
    root = _site()
    srv, stats, donate = _service(root)
    mx.takes_mail = lambda d, *a, **k: False if d.startswith("nomail.") else True
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            s1, h1, p1 = _join(srv, "anna.k@example.org", ("iphone", "appletv"), ip="192.0.2.11")
            s2, h2, p2 = _join(srv, "Anna.K@Example.org", ("ipad",), ip="192.0.2.12")
        assert s1 == s2 == 200
        assert h1["Content-Type"] == "text/html; charset=utf-8" and h1["Cache-Control"] == "no-store"
        assert h1["X-Robots-Tag"] == "noindex, nofollow" and h1["Referrer-Policy"] == "strict-origin"
        assert "Location" not in h1
        code = re.compile(r"c=[A-Za-z0-9_-]{24}")
        assert code.search(p1) and code.sub("c=X", p1) == code.sub("c=X", p2)    # the same page
        data = json.load(open(os.path.join(stats, "waitlist.json")))
        assert [e["email"] for e in data["entries"]] == ["anna.k@example.org"]
        # The address reaches no log, no header.
        assert "anna" not in err.getvalue().lower()
        assert "anna" not in json.dumps(h1).lower()
    finally:
        srv.shutdown()


def test_the_admins_are_told_of_a_new_sign_up_never_its_address():
    if not _have_jq():
        return
    root = _site()
    srv, stats, donate = _service(root)
    mx.takes_mail = lambda d, *a, **k: True
    sent: list = []
    donate.push = lambda *a, **k: sent.append(a) or (1, "")
    try:
        _join(srv, "anna.k@example.org", ("iphone", "appletv"), ip="192.0.2.21")
        _join(srv, "Anna.K@Example.org", ("ipad",), ip="192.0.2.22")    # there already
        deadline = time.time() + 5
        while not sent and time.time() < deadline:
            time.sleep(0.05)
        time.sleep(0.2)
        assert len(sent) == 1, sent                                     # the new one alone
        title, body, url, tag = sent[0][:4]
        assert title == "New on the waiting list"
        assert body == "iPhone, Apple TV · 1 on the list"
        assert url == "/admin/#waitlist" and tag == "waitlist"
        assert "anna" not in json.dumps(sent).lower()                   # never the address
    finally:
        srv.shutdown()


def test_many_sign_ups_come_as_one_notice():
    import importlib
    donate = importlib.import_module("donate")
    sent: list = []
    donate.push = lambda *a, **k: sent.append(a) or (1, "")
    donate.WAITLIST_PUSH_GAP = 0.4
    donate._WL_PUSH.update(last=-1e18, waiting=0)
    assert donate.waitlist_notice(["ipad"], 3) is True
    for _ in range(4):
        assert donate.waitlist_notice(["iphone"], 4) is False
    deadline = time.time() + 5
    while len(sent) < 2 and time.time() < deadline:
        time.sleep(0.05)
    assert [s[0] for s in sent] == ["New on the waiting list", "4 more on the waiting list"]
    assert sent[0][1] == "iPad · 3 on the list"


def test_each_error_is_said_beside_its_field_with_what_was_typed_kept():
    if not _have_jq():
        return
    root = _site()
    srv, stats, donate = _service(root)
    mx.takes_mail = lambda d, *a, **k: False if d.startswith("nomail.") else True
    try:
        sv = waitlist.words(root, "sv")
        s, _, p = _join(srv, "anna@example", ("ipad",), "sv", ip="192.0.2.21")
        assert s == 200 and f'id="wl-err-email">{waitlist._h(sv["wl_err_email"])}' in _block(p)
        assert 'value="anna@example" aria-invalid="true"' in p and 'value="ipad" checked' in p
        s, _, p = _join(srv, "anna@nomail.example", ("ipad",), "sv", ip="192.0.2.22")
        assert f'id="wl-err-email">{waitlist._h(sv["wl_err_domain"])}' in _block(p)
        s, _, p = _join(srv, "anna@example.org", (), "sv", ip="192.0.2.23")
        assert f'id="wl-err-dev">{waitlist._h(sv["wl_err_device"])}' in _block(p)
        assert not os.path.exists(os.path.join(stats, "waitlist.json"))
    finally:
        srv.shutdown()


def test_robots_other_sites_and_too_many_tries_are_kept_out():
    if not _have_jq():
        return
    root = _site()
    srv, stats, donate = _service(root)
    mx.takes_mail = lambda d, *a, **k: True
    path = os.path.join(stats, "waitlist.json")
    try:
        # A robot that fills in the field people never see: thanked, not kept.
        s, _, p = _join(srv, "robot@example.org", extra={"hp": "http://spam.example"}, ip="192.0.2.31")
        assert s == 200 and "wl-link" in p and not os.path.exists(path)
        # Another site's page, or none named at all.
        s, _, _ = _join(srv, "x@example.org", headers={"Origin": "https://evil.example"}, ip="192.0.2.32")
        assert s == 400 and not os.path.exists(path)
        s, _, _ = _call(srv, "POST", "/apple/waitlist", {"lang": "en", "device": "ipad", "email": "x@example.org"},
                        ip="192.0.2.33")
        assert s == 400 and not os.path.exists(path)
        # A browser that names no Origin but says the request is the site's own.
        s, _, _ = _call(srv, "POST", "/apple/waitlist", {"lang": "en", "device": "ipad", "email": "y@example.org"},
                        {"Sec-Fetch-Site": "same-origin"}, ip="192.0.2.34")
        assert s == 200 and len(json.load(open(path))["entries"]) == 1
        # Too big a body.
        s, _, _ = _join(srv, "z@example.org", extra={"pad": "x" * 5000}, ip="192.0.2.35")
        assert s == 400
        # One address: the limit's tries, then the page says to wait.
        got = [_join(srv, f"p{i}@example.org", ip="192.0.2.36")[0] for i in range(donate.WAITLIST_PER_WINDOW + 2)]
        assert got[:donate.WAITLIST_PER_WINDOW] == [200] * donate.WAITLIST_PER_WINDOW and got[-1] == 429
    finally:
        srv.shutdown()


def test_the_removal_link_asks_first_and_answers_the_same_for_any_code():
    if not _have_jq():
        return
    root = _site()
    srv, stats, donate = _service(root)
    mx.takes_mail = lambda d, *a, **k: True
    path = os.path.join(stats, "waitlist.json")
    try:
        _, _, p = _join(srv, "leave.me@example.org", ip="192.0.2.41")
        link = re.search(r'class="wl-link"><a href="([^"]+)"', p).group(1)
        code = urllib.parse.parse_qs(urllib.parse.urlsplit(link).query)["c"][0]
        _, _, dud_page = _join(srv, "LEAVE.ME@example.org", ip="192.0.2.42")
        dud = re.search(r"c=([A-Za-z0-9_-]{24})", dud_page).group(1)
        # Opened: a question, nothing removed (a mail scanner follows links too).
        s, h, ask = _call(srv, "GET", "/apple/leave?c=" + code)
        assert s == 200 and f'name="c" value="{code}"' in ask and 'action="/apple/leave#waitlist"' in ask
        assert h["Referrer-Policy"] == "strict-origin" and len(json.load(open(path))["entries"]) == 1
        # Confirmed with the dud: the same answer, nothing removed.
        s1, _, gone_dud = _call(srv, "POST", "/apple/leave", {"lang": "en", "c": dud}, {"Origin": ORIGIN}, "192.0.2.43")
        assert s1 == 200 and len(json.load(open(path))["entries"]) == 1
        s2, _, gone = _call(srv, "POST", "/apple/leave", {"lang": "en", "c": code}, {"Origin": ORIGIN}, "192.0.2.44")
        assert s2 == 200 and json.load(open(path))["entries"] == []
        assert _block(gone) == _block(gone_dud)
        # A link that is not whole says so, whoever asks.
        # A link a mail program has added its own marks to still opens.
        s, _, marked = _call(srv, "GET", "/apple/leave?c=" + code + "&lang=en&utm_source=a&utm_medium=b&utm_campaign=c")
        assert s == 200 and code in marked
        s, _, bad = _call(srv, "GET", "/apple/leave?c=abc&lang=sv")
        assert waitlist._h(waitlist.words(root, "sv")["wl_leave_bad_h"]) in bad
        # From another site: refused.
        s, _, _ = _call(srv, "POST", "/apple/leave", {"c": code}, {"Origin": "https://evil.example"}, "192.0.2.45")
        assert s == 400
    finally:
        srv.shutdown()


def test_the_admin_page_is_for_a_signed_in_admin_from_the_sites_own_page():
    if not _have_jq():
        return
    root = _site()
    srv, stats, donate = _service(root)
    mx.takes_mail = lambda d, *a, **k: True
    try:
        _join(srv, "one@example.org", ("iphone",), ip="192.0.2.51")
        _join(srv, "two@example.org", ("ipad", "appletv"), ip="192.0.2.52")
        s, _, _ = _call(srv, "GET", "/admin/waitlist")
        assert s == 401
        s, h, body = _call(srv, "GET", "/admin/waitlist", headers={"X-Admin-User": "tester"})
        res = json.loads(body)
        assert s == 200 and h["Cache-Control"] == "no-store"
        assert [e["email"] for e in res["entries"]] == ["two@example.org", "one@example.org"]
        assert res["totals"]["all"] == 2 and "code" not in body
        ids = [e["id"] for e in res["entries"]]
        mark = json.dumps({"ids": ids[:1], "invited": True}).encode()
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
        conn.request("POST", "/admin/waitlist-mark", body=mark,
                     headers={"X-Admin-User": "tester", "Content-Type": "application/json", "Origin": "https://evil.example"})
        assert conn.getresponse().status == 403
        conn.close()
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
        conn.request("POST", "/admin/waitlist-mark", body=mark,
                     headers={"X-Admin-User": "tester", "Content-Type": "application/json", "Origin": ORIGIN})
        r = conn.getresponse()
        assert r.status == 200 and json.loads(r.read())["changed"] == 1
        conn.close()
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
        conn.request("POST", "/admin/waitlist-remove", body=json.dumps({"ids": ids}).encode(),
                     headers={"X-Admin-User": "tester", "Content-Type": "application/json", "Origin": ORIGIN})
        assert json.loads(conn.getresponse().read())["changed"] == 2
        conn.close()
        assert json.load(open(os.path.join(stats, "waitlist.json")))["entries"] == []
        # The tab's own script is served to an admin.
        s, h, js = _call(srv, "GET", "/admin/waitlist.js", headers={"X-Admin-User": "tester"})
        assert s == 200 and "AdminWaitlist" in js
    finally:
        srv.shutdown()


def _summary(srv) -> dict:
    s, _, body = _call(srv, "GET", "/admin/feedback?days=30", headers={"X-Admin-User": "tester"})
    assert s == 200
    return json.loads(body)


def _mark(srv, ids, invited=True) -> None:
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
    conn.request("POST", "/admin/waitlist-mark", body=json.dumps({"ids": ids, "invited": invited}).encode(),
                 headers={"X-Admin-User": "tester", "Content-Type": "application/json", "Origin": ORIGIN})
    assert conn.getresponse().status == 200
    conn.close()


def test_the_admins_count_says_how_many_wait_for_an_invitation():
    # The red count beside Waiting list: those not yet marked invited, in the
    # summary every tab asks for, and a change to the list a new revision so
    # the count is drawn again.
    if not _have_jq():
        return
    root = _site()
    srv, stats, donate = _service(root)
    mx.takes_mail = lambda d, *a, **k: True
    try:
        first = _summary(srv)
        assert first["waitlist_waiting"] == 0
        _join(srv, "one@example.org", ("iphone",), ip="192.0.2.61")
        _join(srv, "two@example.org", ("ipad",), ip="192.0.2.62")
        joined = _summary(srv)
        assert joined["waitlist_waiting"] == 2 and joined["rev"] != first["rev"]
        _, _, body = _call(srv, "GET", "/admin/waitlist", headers={"X-Admin-User": "tester"})
        ids = [e["id"] for e in json.loads(body)["entries"]]
        _mark(srv, ids[:1])
        marked = _summary(srv)
        assert marked["waitlist_waiting"] == 1 and marked["rev"] != joined["rev"]
        _mark(srv, ids[:1], invited=False)
        assert _summary(srv)["waitlist_waiting"] == 2
        assert "one@example.org" not in json.dumps(marked)                  # a count, never an address
    finally:
        srv.shutdown()


def test_what_waits_for_the_admins_is_counted_in_red_on_every_place_it_shows():
    # Inbox, Reviews and Waiting list each have a red count, and a phone's
    # bar - where Waiting list is not - gives it to More.
    admin = os.path.join(ROOT, "donate", "admin")
    page = open(os.path.join(admin, "index.html"), encoding="utf-8").read()
    css = open(os.path.join(admin, "admin.css"), encoding="utf-8").read()
    for cid in ("fb-count", "rv-count", "wl-count", "wl-count-more", "more-count", "tip-count", "tip-count-more"):
        assert re.search(r'<span class="n[^"]*" id="%s" hidden></span>' % cid, page), cid
    assert re.search(r'id="nav-more"[^>]*>.*id="more-count"', page)
    assert re.search(r"--badge:\s*#d93025", css)
    assert re.search(r"\.nav \.n, \.phone-more a \.n \{[^}]*background: var\(--badge\)", css)
    assert re.search(r'<a href="#tips" data-tab="tips" class="side-only">.*id="tip-count"', page)
    for script in ("feedback.js", "waitlist.js"):
        js = open(os.path.join(admin, script), encoding="utf-8").read()
        assert '["wl-count", "wl-count-more"]' in js and 'homeCount("waitlist"' in js, script
    kit = open(os.path.join(admin, "admin.js"), encoding="utf-8").read()
    # More's count on a phone is the waiting list and the new tips together;
    # Tips opened, its count goes and the service is told they were seen.
    assert 'navCount(["more-count"]' in kit and '"/admin/tips-seen"' in kit
    assert 'if (name === "tips") { tipsSeen(); }' in kit
    assert "K.tipsSaid(" in open(os.path.join(admin, "feedback.js"), encoding="utf-8").read()


def test_the_android_apps_list_is_its_own_and_works_as_the_apple_ones():
    if not _have_jq():
        return
    root = _site(("en", "sv"), app="android")
    srv, stats, donate = _service(root)
    mx.takes_mail = lambda d, *a, **k: True
    try:
        def join(email, devs, lang="en"):
            return _call(srv, "POST", "/android/waitlist", {"lang": lang, "device": list(devs), "email": email,
                                                            "hp": ""}, {"Origin": ORIGIN})
        with contextlib.redirect_stderr(io.StringIO()):
            s, _h, page = join("anna.k@example.org", ("tv", "phone", "iphone"), "sv")
            assert s == 200 and "Du står på listan" in page and "dopeIPTV för Android" in page
            link = re.search(r"/android/leave\?c=([A-Za-z0-9_-]{24})&amp;lang=sv", page)
            assert link and "/apple/leave" not in page
            # Its own file, its own devices; the Apple app's list untouched.
            kept = json.load(open(os.path.join(stats, "waitlist-android.json"), encoding="utf-8"))["entries"]
            assert [e["devices"] for e in kept] == [["phone", "tv"]] and "Google" in kept[0]["agreed"]
            assert not os.path.exists(os.path.join(stats, waitlist.FILE))
            # No device: said beside it, the first one in focus.
            s, _h, page = join("b@example.org", ())
            assert 'value="phone" autofocus' in _block(page)
            assert donate._waitlist("android").waiting() == 1 and donate._waitlist().waiting() == 0
            # Opened, the link asks; confirmed, the address is gone.
            s, _h, page = _call(srv, "GET", "/android/leave?c=" + link[1] + "&lang=en")
            assert s == 200 and 'action="/android/leave#waitlist"' in page and "on Android" in _block(page)
            assert donate._waitlist("android").waiting() == 1
            s, _h, page = _call(srv, "POST", "/android/leave", {"lang": "en", "c": link[1]}, {"Origin": ORIGIN})
            assert s == 200 and 'href="/android/#waitlist"' in page
            assert donate._waitlist("android").waiting() == 0
            # Another site's form is refused here too.
            s, _h, _p = _call(srv, "POST", "/android/waitlist", {"email": "c@example.org", "device": "tv"},
                              {"Origin": "https://evil.example"})
            assert s == 400 and donate._waitlist("android").waiting() == 0
    finally:
        srv.shutdown()


def test_each_app_closes_its_own_list():
    root = tempfile.mkdtemp()
    os.makedirs(os.path.join(root, "site"))
    for name, body in (("apple.json", {"app_store": "https://apps.apple.com/app/id1"}),
                       ("android.json", {"play_store": "https://play.google.com.evil.example/store/apps/details?id=x"})):
        with open(os.path.join(root, "site", name), "w", encoding="utf-8") as fh:
            json.dump(body, fh)
    assert waitlist.in_store(root) and not waitlist.in_store(root, "android")
    with open(os.path.join(root, "site", "android.json"), "w", encoding="utf-8") as fh:
        json.dump({"play_store": "https://play.google.com/store/apps/details?id=org.example.app"}, fh)
    assert waitlist.in_store(root, "android")


def test_nothing_of_the_list_is_in_git():
    out = subprocess.run(["git", "-C", ROOT, "ls-files"], capture_output=True, text=True).stdout.split()
    assert not [f for f in out if os.path.basename(f) in {a["file"] for a in waitlist.APPS.values()}]
    ignored = open(os.path.join(ROOT, ".gitignore"), encoding="utf-8").read() if os.path.exists(
        os.path.join(ROOT, ".gitignore")) else ""
    assert "stats" in ignored or not os.path.isdir(os.path.join(ROOT, "stats"))


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok  ", name)
            except Exception as e:  # noqa: BLE001
                failed += 1
                print("FAIL", name, repr(e))
    raise SystemExit(1 if failed else 0)
