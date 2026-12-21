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


def _shots():
    """The app's pictures the site has, as sync-releases.sh lists them."""
    pub = os.path.join(ROOT, "public", "screenshots")
    return sorted(f"{lang}/{name[:-5]}" for lang in os.listdir(pub)
                  if os.path.isdir(os.path.join(pub, lang))
                  for name in os.listdir(os.path.join(pub, lang)) if name.endswith(".webp"))


def _page(release, lang, shots=()):
    args = ["jq", "-n", "-j", "-f", _f("render.jq"),
            "--arg", "page", "help", "--arg", "lang", lang, "--arg", "year", "2026",
            "--arg", "sums", "", "--arg", "pics_v", "x", "--arg", "tips", "",
            "--arg", "tip_url", "", "--arg", "tip_hint", "",
            "--argjson", "avail", json.dumps(front_server._codes()), "--argjson", "asset_urls", "{}",
            "--argjson", "screenshots", json.dumps(list(shots)), "--argjson", "help_mtime", "0",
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


def test_the_pictures_belong_to_answers_and_exist():
    pictures = _help()["pictures"]
    ids = set(_ids())
    with open(_f("i18n.json"), encoding="utf-8") as fh:
        settings_shots = set(json.load(fh)["help_shots"])
    shots = set(_shots())
    for i, key in pictures.items():
        assert i in ids, i
        # One picture an answer: a settings page's or the app's own.
        assert i not in settings_shots, i
        for code in front_server._codes():
            assert f"{code}/feat-{key}" in shots and f"{code}/feat-{key}-960" in shots, (code, key)


@pytest.mark.parametrize("lang", ["en", "sv", "ar"])
def test_an_answer_shows_its_picture_a_tap_from_full_size(release, lang):
    page = _page(release, lang, _shots())
    for i, key in _help()["pictures"].items():
        item = re.search(r'<details class="help-item" id="%s">(.*?)</details>' % re.escape(i), page, re.S)
        assert item, i
        body = item.group(1)
        full = f"/screenshots/{lang}/feat-{key}.webp?v=x"
        assert f'<a class="help-shot-link" href="{full}"><img src="{full}"' in body, i
        assert f'srcset="/screenshots/{lang}/feat-{key}-960.webp?v=x 960w' in body, i
        assert 'loading="lazy"' in body and 'class="help-shot"' in body, i
        # Under the answer, before its neighbours.
        assert body.find("help-short") < body.index("help-shot-link"), i
        rel = body.find('class="help-rel"')
        assert rel == -1 or rel > body.index("help-shot-link"), i


@pytest.mark.parametrize("lang", ["de", "ar"])
def test_a_quick_answer_is_never_another_languages(release, lang):
    """A language whose answers are not written anew yet shows none: never
    the English quick answer over an answer in its own language."""
    page = _page(release, lang)
    own = [i for i in _ids() if _words(lang).get(_key(i) + "_s")]
    assert page.count('class="help-short"') == len(own)


def test_the_question_clicked_stays_where_it_was():
    # An answer above closing pulled the question clicked up out of sight
    # (1400 px in Chrome): its place before the click is put back at once.
    js = open(os.path.join(ROOT, "public", "help.js"), encoding="utf-8").read()
    toggle = js.split("One answer open at a time")[1].split("var moved = [];")[0]
    assert "sum.getBoundingClientRect().top" in toggle and "was = el.open ? null" in toggle
    assert "window.scrollBy({ top: moved, behavior: 'instant' })" in toggle
    assert toggle.index("o.open = false") < toggle.index("window.scrollBy")
