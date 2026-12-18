"""The Apple app's pages keep their visitor among them (render.jq nav,
site_footer's apple_foot_cols, page_legal's tabs): the app opens its privacy
policy and its support, and from there the logo, the menu, the language
picker, the privacy policy's tabs and the footer lead only to the Apple
part - the app, its help, its privacy policy, FFmpeg's source, its App
Store page once there is one - and to who makes it. Never to the computer
app's pages or the site's own rules. The site's other pages are as before."""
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

STORE = "https://apps.apple.com/app/dopeiptv/id1234567890"
APPLE_PAGES = {"apple": "/apple/", "apple-support": "/apple/support/",
               "apple-privacy": "/apple/privacy/", "apple-source": "/apple/source/"}
#: Where an Apple page's header and footer may lead outside /apple/: who
#: makes the app, and how to write to them.
COMPANY = ("https://solecraft.se/", "mailto:info@solecraft.se")


def _f(*p):
    return os.path.join(SITE, *p)


@pytest.fixture(scope="module")
def release(tmp_path_factory):
    path = tmp_path_factory.mktemp("rel") / "releases.json"
    path.write_text(json.dumps({"version": "2.0.2", "published_at": "2026-12-17T10:00:00Z",
                                "notes": "", "html_url": "https://github.com/slimture/dopeIPTV",
                                "assets": []}), encoding="utf-8")
    return str(path)


def _render(release, tmp_path, page, lang="en", store="", tips="on"):
    apple = json.load(open(_f("apple.json"), encoding="utf-8"))
    apple["app_store"] = store
    conf = tmp_path / f"apple-{bool(store)}.json"
    conf.write_text(json.dumps(apple), encoding="utf-8")
    tpl = {"apple": "apple.html", "apple-support": "apple-support.html",
           "apple-source": "apple-source.html", "index": "index.html", "help": "help.html",
           "server": "server.html"}.get(page, "legal.html")
    body = os.devnull
    if tpl == "legal.html":
        written = lang if lang in ("en", "sv") else "en"
        body = _f("legal", written, f"{page}.html")
    args = ["jq", "-n", "-j", "-f", _f("render.jq"),
            "--arg", "page", page, "--arg", "lang", lang, "--arg", "year", "2026",
            "--arg", "sums", "", "--arg", "pics_v", "x", "--arg", "tips", tips,
            "--arg", "tip_url", "", "--arg", "tip_hint", "",
            "--argjson", "avail", '["en","sv","ar"]', "--argjson", "asset_urls", "{}",
            "--argjson", "screenshots", "[]", "--argjson", "help_mtime", "0",
            "--slurpfile", "site", _f("i18n.json"), "--slurpfile", "helpfile", _f("help.json"),
            "--slurpfile", "featfile", _f("features.json"), "--slurpfile", "fmt", _f("formats.json"),
            "--slurpfile", "legal", _f("legal.json"), "--slurpfile", "en", _f("lang", "en.json"),
            "--slurpfile", "tr", _f("lang", f"{lang}.json"), "--slurpfile", "rel", release,
            "--slurpfile", "dl", os.devnull, "--slurpfile", "spots", _f("spots.json"),
            "--slurpfile", "apple", str(conf),
            "--rawfile", "tpl", _f("templates", tpl), "--rawfile", "navtpl", _f("templates", "nav.html"),
            "--rawfile", "body", body]
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def _part(page, start, end):
    i = page.index(start)
    return page[i:page.index(end, i)]


def _links(html):
    return re.findall(r'href="([^"]*)"', html)


def _around(page):
    """The header with its menu and language picker, the privacy policy's
    tabs, and the footer: what leads elsewhere around a page's own text."""
    parts = [_part(page, '<header class="bar">', "</header>"), _part(page, "<footer>", "</footer>")]
    if 'class="legal-tabs"' in page:
        parts.append(_part(page, '<nav class="legal-tabs"', "</nav>"))
    return "\n".join(parts)


@pytest.mark.parametrize("lang", ["en", "sv", "ar"])
@pytest.mark.parametrize("store", ["", STORE])
def test_an_apple_page_leads_only_to_the_apple_part(release, tmp_path, lang, store):
    for page, path in APPLE_PAGES.items():
        html = _render(release, tmp_path, page, lang, store)
        for href in _links(_around(html)):
            inside = href.startswith("/apple/") or href == "#top"
            assert inside or href in COMPANY or (store and href == store), (page, lang, href)
        foot = _part(html, "<footer>", "</footer>")
        for there in APPLE_PAGES.values():
            assert f'href="{there}"' in foot, (page, there)
        assert (f'href="{store}" rel="noopener">App Store</a>' in foot) == bool(store)
        # The language picker stays on the page.
        assert f'href="{path}?lang=sv"' in html
        # The menu, a phone's way round: the app, its help, its privacy
        # policy, and FFmpeg's source under them.
        menu = _part(html, '<details class="navmenu"', "</details>")
        assert [h for h in _links(menu)] == ["/apple/", "/apple/support/", "/apple/privacy/", "/apple/source/"]


def test_the_logo_leads_to_the_apple_page(release, tmp_path):
    for page in APPLE_PAGES:
        html = _render(release, tmp_path, page)
        brand = re.search(r'<a class="brand" href="([^"]*)"', html).group(1)
        assert brand == ("#top" if page == "apple" else "/apple/"), page
        assert '<a class="foot-mark" href="/apple/">' in html
        # The computer app's version is not the Apple app's.
        assert 'class="foot-ver"' not in html


def test_the_apple_privacy_policys_tabs_are_its_own(release, tmp_path):
    for lang, words in (("en", "FFmpeg source code"), ("sv", "Källkod för FFmpeg")):
        html = _render(release, tmp_path, "apple-privacy", lang)
        tabs = _part(html, '<nav class="legal-tabs"', "</nav>")
        assert _links(tabs) == ["/apple/privacy/", "/apple/source/"]
        assert re.search(r'href="/apple/privacy/" aria-current="page">', tabs)
        assert f">{words}</a>" in tabs


def test_every_language_names_ffmpegs_source():
    codes = sorted(f[:-5] for f in os.listdir(_f("lang")) if f.endswith(".json"))
    assert len(codes) == 27
    words = set()
    for code in codes:
        word = json.load(open(_f("lang", f"{code}.json"), encoding="utf-8")).get("apple_ffmpeg_link", "")
        assert "FFmpeg" in word, code
        words.add(word)
    assert len(words) == 27


@pytest.mark.parametrize("page", ["index", "help", "server", "privacy", "terms"])
def test_the_sites_other_pages_keep_their_links(release, tmp_path, page):
    html = _render(release, tmp_path, page, "sv")
    brand = re.search(r'<a class="brand" href="([^"]*)"', html).group(1)
    assert brand == ("#top" if page == "index" else "/")
    menu = _part(html, '<details class="navmenu"', "</details>")
    for there in ("/help/", "/server/", "/apple/", "/privacy/", "/transparency/", "/terms/", "/support/"):
        assert f'href="{there}"' in menu, there
    foot = _part(html, "<footer>", "</footer>")
    assert '<a class="foot-mark" href="/">' in foot and 'class="foot-ver">v2.0.2<' in foot
    for there in ("/#features", "/#download", "/help/", "/server/", "/apple/", "/about/",
                  "/privacy/", "/transparency/", "/terms/", "/payments/", "/support/"):
        assert f'href="{there}"' in foot, there
    assert "/apple/source/" not in foot
    if page in ("privacy", "terms"):
        tabs = _part(html, '<nav class="legal-tabs"', "</nav>")
        assert _links(tabs) == ["/privacy/", "/transparency/", "/terms/", "/payments/", "/about/"]


def test_on_a_phone_the_contents_button_says_what_it_is():
    """In the tabs' bar on a phone the contents are a button with its word,
    "Contents" and a caret, at the page's edge - never an icon of lines under
    the site's menu button, which read as a second menu."""
    css = open(os.path.join(ROOT, "public", "style.css"), encoding="utf-8").read()
    phone = css[css.index("@media (max-width: 760px) {\n  .legal-tabbar, .legal-main"):]
    phone = phone[:phone.index("\n}\n")]
    sel = ".legal-tabbar .wrap > .legal-tocbox > summary"
    assert f"{sel}::before {{ display: none; }}" in phone
    assert "--i-list" not in phone
    hidden = re.search(re.escape(sel) + r" > ([^{]+)\{ position: absolute; width: 1px", phone).group(1)
    assert ".legal-now" in hidden and ".legal-toc-label" not in hidden
    assert 'content: "\\25BE"' in phone
    # Its edge the page's: 24px, 18px from 720px down, as .wrap's.
    assert "margin-inline: 6px 24px" in phone
    assert ".legal-tabbar .wrap > .legal-tocbox { margin-inline-end: 18px; }" in css
