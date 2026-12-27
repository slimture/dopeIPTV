"""The Apple app's pages keep their visitor among them - one the app sent
(render.jq nav, site_footer's apple_foot_cols, page_legal's tabs): the app
opens its privacy policy and FFmpeg's source in Safari, and from there the
logo, the menu, the language picker, the privacy policy's tabs and the
footer lead only to the Apple part - the app, its help, its privacy policy,
FFmpeg's source, its App Store page once there is one - and to who makes
it. Never to the computer app's pages or the site's own rules.

Who came from the rest of the site, a search or another site gets the
whole site's header and footer on them instead: both are in the page, the
Apple part's marked ap-mine and the site's ap-site, and public/apple-way.js
puts ap-full on <html> for them before the page is drawn (style.css shows
one). A visitor no page sent, one from Apple's own sites, or one whose
address says ?app=1 - which the Apple part's links then get - is kept to
the Apple part; without the script, everyone is. The site's other pages are
as before."""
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


def _without(html, mark):
    """*html* without what is marked *mark* (ap-mine, ap-site): what a
    visitor sees when the other part shows."""
    for pat in (r'<a [^>]*class="[^"]*\b%s\b[^"]*"[^>]*>.*?</a>\n?',
                r'<details class="foot-col %s" open>.*?</details>\n?',
                r'<div class="navmenu-foot %s">.*?</div>\n?',
                r'<p class="foot-ver %s">.*?</p>\n?'):
        html = re.sub(pat % mark, "", html, flags=re.S)
    return html


def apple_part(html):
    """An Apple page as a visitor the app sent sees it: the Apple part."""
    return re.sub(r' data-site-href="[^"]*"', "", _without(html, "ap-site"))


def site_part(html):
    """An Apple page as a visitor from the rest of the site sees it: the
    site's part, the logos leading to the front page (apple-way.js)."""
    html = _without(html, "ap-mine")
    return re.sub(r'href="[^"]*" data-site-href="([^"]*)"', r'href="\1"', html)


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
        html = apple_part(_render(release, tmp_path, page, lang, store))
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
        html = apple_part(_render(release, tmp_path, page))
        brand = re.search(r'<a class="brand" href="([^"]*)"', html).group(1)
        assert brand == ("#top" if page == "apple" else "/apple/"), page
        assert '<a class="foot-mark" href="/apple/">' in html
        # The computer app's version is not the Apple app's.
        assert 'class="foot-ver' not in html


@pytest.mark.parametrize("lang", ["en", "sv"])
def test_who_came_from_the_site_gets_the_whole_sites_header_and_footer(release, tmp_path, lang):
    for page in APPLE_PAGES:
        html = site_part(_render(release, tmp_path, page, lang))
        assert re.search(r'<a class="brand" href="/"', html), page
        bar = _part(html, '<nav class="links">', '<details class="langpick"')
        assert _links(bar) == ["/#features", "/apple/", "/android/", "/help/", "/support/", "/support/"], page
        assert re.search(r'class="navlink ap-site" href="/apple/" aria-current="page"', bar)
        menu = _part(html, '<details class="navmenu"', "</details>")
        for there in ("/#features", "/#download", "/help/", "/apple/", "/android/", "/server/", "/support/",
                      "/privacy/", "/transparency/", "/terms/"):
            assert f'href="{there}"' in menu, (page, there)
        assert "/apple/support/" not in menu and "/apple/source/" not in menu
        assert 'class="btn primary ap-site" href="/#download"' in html
        foot = _part(html, "<footer>", "</footer>")
        assert '<a class="foot-mark" href="/">' in foot and 'class="foot-ver ap-site">v2.0.2<' in foot
        for there in ("/#features", "/#download", "/help/", "/server/", "/apple/", "/android/", "/about/",
                      "/privacy/", "/transparency/", "/terms/", "/payments/", "/support/"):
            assert f'href="{there}"' in foot, (page, there)
        assert "/apple/source/" not in foot
        # The language picker stays on the page either way.
        assert f'href="{APPLE_PAGES[page]}?lang=sv"' in html


def test_the_apple_pages_load_the_choice_first_and_the_others_not(release, tmp_path):
    css = open(os.path.join(ROOT, "public", "style.css"), encoding="utf-8").read()
    assert "html:not(.ap-full) .ap-site, html.ap-full .ap-mine { display: none !important; }" in css
    for page in APPLE_PAGES:
        html = _render(release, tmp_path, page)
        head = html[:html.index("</head>")]
        # In <head>, before the style sheet and without defer: nothing
        # changes on screen once it is drawn.
        assert re.search(r'<script src="/apple-way\.js"></script>\n<link rel="stylesheet"', head), page
        # Every link of the site's part is marked, none left over.
        assert "ap-site" in html and "ap-mine" in html
    for page in ("index", "help", "server", "privacy"):
        html = _render(release, tmp_path, page)
        assert "apple-way.js" not in html and "ap-site" not in html and "data-site-href" not in html
    sync = open(os.path.join(ROOT, "sync-releases.sh"), encoding="utf-8").read()
    assert "/apple-way.js; do" in sync


_HARNESS = r"""
const vm = require("vm"), fs = require("fs");
const src = fs.readFileSync(process.argv[1], "utf8");
const cases = JSON.parse(process.argv[2]);
const out = cases.map(([page, referrer, hrefs]) => {
  const loc = new URL("https://dopeiptv.org" + page);
  const root = { className: "" }, on = {};
  const links = hrefs.map(([href, site, target]) => ({
    attrs: Object.assign({ href }, site ? { "data-site-href": site } : {}),
    target: target || "",
    getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; },
    setAttribute(k, v) { this.attrs[k] = v; },
    get href() { return new URL(this.attrs.href, loc).href; },
    get search() { return new URL(this.attrs.href, loc).search; },
  }));
  const document = { documentElement: root, referrer, addEventListener: (t, f) => { on[t] = f; },
                     querySelectorAll: () => links };
  vm.runInNewContext(src, { document, location: { search: loc.search, href: loc.href, origin: loc.origin }, URL });
  if (on.DOMContentLoaded) { on.DOMContentLoaded(); }
  return [root.className, links.map((l) => l.attrs.href)];
});
process.stdout.write(JSON.stringify(out));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="no node")
def test_the_app_keeps_its_visitor_and_the_site_lets_them_go():
    """apple-way.js run as a browser would: kept to the Apple part when no
    page sent them (the app, App Review), Apple's sites did, or the address
    says ?app=1 - and then its links say ?app=1 too, so it stays so from
    page to page; the whole site for one from dopeiptv.org, a search or
    another site, the logos leading to the front page."""
    links = [["#top", "/"], ["/apple/", "/"], ["/apple/support/"], ["/apple/privacy/?lang=sv"],
             ["/privacy/"], ["https://solecraft.se/"], ["/apple/source/9.1/f.tar.xz", None, "_blank"]]
    kept_links = ["#top", "/apple/?app=1", "/apple/support/?app=1", "/apple/privacy/?lang=sv&app=1",
                  "/privacy/", "https://solecraft.se/", "/apple/source/9.1/f.tar.xz"]
    full_links = ["/", "/", "/apple/support/", "/apple/privacy/?lang=sv", "/privacy/",
                  "https://solecraft.se/", "/apple/source/9.1/f.tar.xz"]
    cases = [
        ("/apple/privacy/", "", links),                                  # the app
        ("/apple/support/", "https://appstoreconnect.apple.com/", links),  # Apple's own
        ("/apple/", "https://apps.apple.com/se/app/x/id1", links),
        ("/apple/support/?app=1", "https://dopeiptv.org/apple/privacy/?app=1", links),  # kept on
        ("/apple/", "https://dopeiptv.org/", links),                     # the site
        ("/apple/support/", "https://dopeiptv.org/apple/", links),       # on from there
        ("/apple/", "https://www.google.com/", links),                   # a search
        ("/apple/", "https://notapple.com/", links),
        ("/apple/", "https://evil.example/?x=.apple.com", links),
    ]
    run = subprocess.run(["node", "-e", _HARNESS, os.path.join(ROOT, "public", "apple-way.js"),
                          json.dumps(cases)], capture_output=True, text=True, timeout=30, check=True)
    got = json.loads(run.stdout)
    for (page, ref, _), (cls, hrefs) in zip(cases, got):
        full = cls == "ap-full"
        expect_full = ref.startswith("https://dopeiptv.org/") and "app=1" not in page or \
            ref in ("https://www.google.com/", "https://notapple.com/", "https://evil.example/?x=.apple.com")
        assert full == expect_full, (page, ref, cls)
        assert hrefs == (full_links if full else kept_links), (page, ref, hrefs)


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
