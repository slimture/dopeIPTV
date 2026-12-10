"""The home server high on the front page (templates/index.html #server,
style.css #server, the srv_* words): right under the first picture's
band, before the features; "Home server" first among the band's words;
a drawing with no words in it, so it is the same in every language; its
way on to the home server's own page (/server/). Every language says
it, the Apple app by the name its own page gives it, and the short words
that break badly at their hyphen (TV-, QR-) never break there."""
import json
import os
import re
import shutil
import subprocess

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SITE = os.path.join(ROOT, "site")

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="no jq")

KEYS = ["chip_server", "srv_tag", "srv_h2", "srv_p", "srv_a_h", "srv_a_p", "srv_b_h", "srv_b_p",
        "srv_c_h", "srv_c_p", "srv_d_h", "srv_d_p", "srv_more"]


def _f(*p):
    return os.path.join(SITE, *p)


def _codes():
    return sorted(f[:-5] for f in os.listdir(_f("lang")) if f.endswith(".json"))


def _words(code):
    with open(_f("lang", f"{code}.json"), encoding="utf-8") as fh:
        return json.load(fh)


@pytest.fixture(scope="module")
def release(tmp_path_factory):
    path = tmp_path_factory.mktemp("rel") / "releases.json"
    path.write_text(json.dumps({"version": "2.0.0", "published_at": "2026-12-05T20:00:00Z",
                                "notes": "", "html_url": "https://github.com/slimture/dopeIPTV",
                                "assets": []}), encoding="utf-8")
    return str(path)


def _front(release, lang):
    args = ["jq", "-n", "-j", "-f", _f("render.jq"),
            "--arg", "page", "index", "--arg", "lang", lang, "--arg", "year", "2026",
            "--arg", "sums", "", "--arg", "pics_v", "x", "--arg", "tips", "",
            "--arg", "tip_url", "", "--arg", "tip_hint", "",
            "--argjson", "avail", json.dumps(_codes()), "--argjson", "asset_urls", "{}",
            "--argjson", "screenshots", "[]", "--argjson", "help_mtime", "0",
            "--slurpfile", "site", _f("i18n.json"), "--slurpfile", "helpfile", _f("help.json"),
            "--slurpfile", "featfile", _f("features.json"), "--slurpfile", "fmt", _f("formats.json"),
            "--slurpfile", "legal", _f("legal.json"), "--slurpfile", "en", _f("lang", "en.json"),
            "--slurpfile", "tr", _f("lang", f"{lang}.json"), "--slurpfile", "rel", release,
            "--slurpfile", "dl", os.devnull, "--slurpfile", "spots", _f("spots.json"),
            "--rawfile", "tpl", _f("templates", "index.html"),
            "--rawfile", "navtpl", _f("templates", "nav.html"),
            "--rawfile", "body", os.devnull]
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def _plain(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def test_every_language_has_the_words():
    codes = _codes()
    assert len(codes) == 27
    for code in codes:
        w = _words(code)
        missing = [k for k in KEYS if not str(w.get(k) or "").strip()]
        assert not missing, (code, missing)
        # The same name as the help's group and the app's page.
        assert w["chip_server"] == w["help_server_title"], code
        # The Apple app by its own page's name, in beta as that page says.
        assert w["apple_h"] in w["srv_a_p"], code
        for k in KEYS:
            assert "<" not in w[k] and "&" not in w[k], (code, k)
            # TV-, tv-, ТВ- and QR- with a hyphen that does not break.
            assert not re.search(r"(?<!\w)(TV|tv|ТВ|QR)-\w", w[k]), (code, k)
        assert not re.search(r"(?<!\w)(TV|tv|ТВ|QR)-\w", w["hero_lede"]), code


def test_the_section_is_right_under_the_first_picture(release):
    page = _front(release, "en")
    sections = re.findall(r'<section(?: id="([^"]+)")?(?: class="([^"]+)")?', page)
    order = [i or c for i, c in sections]
    assert order[:3] == ["hero", "server", "features"], order
    strip = re.search(r'<div class="strip">(.*?)</div>\s*</div>', page, re.S).group(1)
    en = _words("en")
    first = re.search(r'<span class="chip">(.*?)</span>', strip).group(1)
    assert first == _plain(en["chip_server"])


def test_its_link_goes_to_the_home_server_page(release):
    page = _front(release, "en")
    sec = re.search(r'<section id="server"[^>]*>(.*?)</section>', page, re.S).group(1)
    links = re.findall(r'<a href="([^"]+)"', sec)
    assert links == ["/server/"]
    # Its page leads on to the help's own group on the home server.
    with open(_f("templates", "server.html"), encoding="utf-8") as fh:
        assert 'href="/help/#server"' in fh.read()
    with open(_f("help.json"), encoding="utf-8") as fh:
        groups = [g["k"] for g in json.load(fh)["groups"]]
    assert "server" in groups


def test_the_drawing_has_no_words_and_is_hidden_from_screen_readers(release):
    page = _front(release, "en")
    art = re.search(r'<div class="srv-art"([^>]*)>(.*?)</div>', page, re.S)
    assert 'aria-hidden="true"' in art.group(1)
    assert "<text" not in art.group(2) and "<image" not in art.group(2)
    # Its icons are decoration too: the words beside them say it all.
    sec = re.search(r'<section id="server"[^>]*>(.*?)</section>', page, re.S).group(1)
    for svg in re.findall(r"<svg[^>]*>", sec):
        assert 'aria-hidden="true"' in svg or "focusable" in svg


@pytest.mark.parametrize("lang", ["sv", "ar", "ja"])
def test_every_word_is_on_the_page_as_plain_text(release, lang):
    page = _front(release, lang)
    sec = re.search(r'<section id="server"[^>]*>(.*?)</section>', page, re.S).group(1)
    w = _words(lang)
    for k in KEYS[1:]:
        assert _plain(w[k]) in sec, (lang, k)
    assert w["hero_lede"] in page


def test_search_engines_hear_of_the_server():
    """The description search engines and AI search read first names the
    home server in every language, and the structured data lists it."""
    import glob
    import os
    for path in glob.glob(os.path.join(ROOT, "site", "lang", "*.json")):
        with open(path, encoding="utf-8") as f:
            desc = json.load(f)["meta_desc"]
        assert "Stalker" in desc and "macOS" in desc and len(desc) <= 185, path
        assert "<" not in desc and "&amp;" not in desc, path
    with open(os.path.join(ROOT, "site", "lang", "en.json"), encoding="utf-8") as f:
        assert "TV server" in json.load(f)["meta_desc"]
    with open(os.path.join(ROOT, "site", "render.jq"), encoding="utf-8") as f:
        jq = f.read()
    for words in ("HDHomeRun tuner for Plex", "other IPTV apps", "WireGuard", "Raspberry Pi"):
        assert words in jq, words
