"""The help page as people use it today (templates/help.html, help.js,
render.jq page_help): one question in a big heading with the search under
it, the topics on one side and one thing at a time on the other - the
common questions, a topic, or the search's hits -, a topic picker on a
phone, the Apple app's own help a card away. Every answer opens with a
quick answer (help_<id>_s) and goes on in steps and points rather than a
page of prose; its commands are the same in every language that has them
written anew, and so are its links."""
import json
import os
import re
import subprocess

import pytest

import test_front_server as front_server

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SITE = os.path.join(ROOT, "site")

pytestmark = front_server.pytestmark
release = front_server.release

KEYS = ["help_ask", "help_topics", "help_pick", "help_more_q", "help_clear_short",
        "help_apple_h", "help_apple_p", "help_apple_link", "help_short_label", "help_hit"]
TAGS = ["h4", "p", "ul", "ol", "li", "b", "em", "code", "pre", "a"]


def _f(*p):
    return os.path.join(SITE, *p)


def _words(code):
    with open(_f("lang", f"{code}.json"), encoding="utf-8") as fh:
        return json.load(fh)


def _help():
    with open(_f("help.json"), encoding="utf-8") as fh:
        return json.load(fh)


def _ids():
    return [i for g in _help()["groups"] for i in g["items"]]


def _key(i):
    return "help_" + i.replace("-", "_", 1)


def _page(release, lang):
    args = ["jq", "-n", "-j", "-f", _f("render.jq"),
            "--arg", "page", "help", "--arg", "lang", lang, "--arg", "year", "2026",
            "--arg", "sums", "", "--arg", "pics_v", "x", "--arg", "tips", "",
            "--arg", "tip_url", "", "--arg", "tip_hint", "",
            "--argjson", "avail", json.dumps(front_server._codes()), "--argjson", "asset_urls", "{}",
            "--argjson", "screenshots", "[]", "--argjson", "help_mtime", "0",
            "--slurpfile", "site", _f("i18n.json"), "--slurpfile", "helpfile", _f("help.json"),
            "--slurpfile", "featfile", _f("features.json"), "--slurpfile", "fmt", _f("formats.json"),
            "--slurpfile", "legal", _f("legal.json"), "--slurpfile", "en", _f("lang", "en.json"),
            "--slurpfile", "tr", _f("lang", f"{lang}.json"), "--slurpfile", "rel", release,
            "--slurpfile", "dl", os.devnull, "--slurpfile", "spots", _f("spots.json"),
            "--rawfile", "tpl", _f("templates", "help.html"),
            "--rawfile", "navtpl", _f("templates", "nav.html"),
            "--rawfile", "body", os.devnull]
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def _plain(s):
    return re.sub(r"<[^>]+>", "", s)


def test_every_language_has_the_words():
    codes = front_server._codes()
    assert len(codes) == 27
    for code in codes:
        w = _words(code)
        for k in KEYS:
            assert str(w.get(k) or "").strip(), (code, k)
            assert "<" not in w[k], (code, k)
        assert "%n" in w["help_hits"], code


@pytest.mark.parametrize("lang", ["en", "sv", "ar", "ja"])
def test_one_question_the_topics_and_one_thing_at_a_time(release, lang):
    page = _page(release, lang)
    w = _words(lang)
    assert re.search(r"<h1>[^<]*</h1>", page)
    assert front_server._plain(w["help_ask"]) in page
    groups = [g for g in _help()["groups"] if any(_key(i) + "_q" in w or _key(i) + "_q" in _words("en") for i in g["items"])]
    toc = re.search(r'<nav class="help-toc"[^>]*>(.*?)</nav>', page, re.S).group(1)
    pick = re.search(r'<select[^>]*id="helpPick"[^>]*>(.*?)</select>', page, re.S).group(1)
    for g in groups:
        assert f'href="#{g["k"]}"' in toc, g["k"]
        assert f'<option value="{g["k"]}">' in pick, g["k"]
    assert 'id="helpList"' in page and 'id="helpMore"' in page and 'id="helpSearch"' in page
    assert 'href="/apple/support/"' in page
    for i in _ids():
        assert f'<details class="help-item" id="{i}">' in page, i
    assert "help-step" not in page


@pytest.mark.parametrize("lang", ["en", "sv"])
def test_every_answer_opens_with_a_quick_answer(release, lang):
    page = _page(release, lang)
    w = _words(lang)
    for i in _ids():
        assert w.get(_key(i) + "_s"), (lang, i)
        item = re.search(rf'<details class="help-item" id="{re.escape(i)}">(.*?)</details>', page, re.S).group(1)
        a = re.search(r'<div class="help-a">(.*)', item, re.S).group(1)
        assert a.startswith('<div class="help-short">'), (lang, i)


def test_quick_answers_are_short_and_plain():
    for code in front_server._codes():
        w = _words(code)
        for i in _ids():
            s = w.get(_key(i) + "_s")
            if s is None:
                continue
            assert _key(i) + "_a" in w, (code, i)
            assert len(_plain(s)) <= 260, (code, i, len(_plain(s)))
            for tag in ("<a", "<code", "<pre", "<ul", "<ol", "<h4", "<p"):
                assert tag not in s, (code, i, tag)


def test_answers_written_anew_are_well_formed():
    for code in ("en", "sv"):
        w = _words(code)
        for i in _ids():
            a = w[_key(i) + "_a"]
            for t in TAGS:
                opened = len(re.findall(rf"<{t}[\s>]", a))
                closed = a.count(f"</{t}>")
                assert opened == closed, (code, i, t, opened, closed)
            assert not re.search(r"<li>[^<]*(?:<(?!/li)[^>]*>[^<]*)*<h4", a), (code, i)
            assert not re.search(r"<li>(?:(?!</li>).)*<pre>", a, re.S), (code, i)


def test_commands_links_and_placeholders_match_between_english_and_swedish():
    en, sv = _words("en"), _words("sv")
    for i in _ids():
        a, b = en[_key(i) + "_a"], sv[_key(i) + "_a"]
        assert re.findall(r"<pre>.*?</pre>", a, re.S) == re.findall(r"<pre>.*?</pre>", b, re.S), i
        assert sorted(re.findall(r'href="([^"]+)"', a)) == sorted(re.findall(r'href="([^"]+)"', b)), i
        for ph in ("%LANGS%", "%SUPPORT%"):
            assert (ph in a) == (ph in b), (i, ph)


def test_the_home_servers_light_stays_on_the_front_page():
    with open(os.path.join(ROOT, "public", "style.css"), encoding="utf-8") as fh:
        css = fh.read()
    # The help page has a section called #server too; a front page rule
    # names the section's own .srv class or one of its .srv- parts.
    for selector in re.findall(r"(?m)^(#server[^{]*)\{", css):
        assert ".srv" in selector, selector
    assert "#server.srv {" in css


def test_one_hit_is_said_in_the_singular():
    with open(os.path.join(ROOT, "public", "help.js"), encoding="utf-8") as fh:
        js = fh.read()
    assert "dataset.hit" in js
    with open(_f("templates", "help.html"), encoding="utf-8") as fh:
        assert 'data-hit="{{h:help_hit}}"' in fh.read()
