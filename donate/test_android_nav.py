"""The Android app's page and its privacy policy keep their visitor to the
Android part - one the app sent, or Google Play - as the Apple app's do
(donate/test_apple_nav.py): no tips, payments, computer download or other
apps. Who came from the rest of the site gets the whole site's header and
footer. The app and Google Play open /android/privacy/ as it is, so nothing
in it depends on ?app=1."""
import json
import os
import re
import shutil
import subprocess

import pytest

from test_apple_nav import (_HARNESS, COMPANY, ROOT, SITE, _links, _part, _without,
                            release)  # noqa: F401 - the fixture

STORE = "https://play.google.com/store/apps/details?id=org.example"
HERE = ("/android/", "/android/privacy/")


def _render(release, tmp_path, lang="en", store=""):  # noqa: F811
    f = lambda *p: os.path.join(SITE, *p)  # noqa: E731
    with open(f("android.json"), encoding="utf-8") as h:
        android = dict(json.load(h), play_store=store)
    conf = tmp_path / f"android-{bool(store)}.json"
    conf.write_text(json.dumps(android), encoding="utf-8")
    args = ["jq", "-n", "-j", "-f", f("render.jq"),
            "--arg", "page", "android", "--arg", "lang", lang, "--arg", "year", "2026",
            "--arg", "sums", "", "--arg", "pics_v", "x", "--arg", "tips", "on",
            "--arg", "tip_url", "", "--arg", "tip_hint", "",
            "--argjson", "avail", '["en","sv","ar"]', "--argjson", "asset_urls", "{}",
            "--argjson", "screenshots", "[]", "--argjson", "help_mtime", "0",
            "--slurpfile", "site", f("i18n.json"), "--slurpfile", "helpfile", f("help.json"),
            "--slurpfile", "featfile", f("features.json"), "--slurpfile", "fmt", f("formats.json"),
            "--slurpfile", "legal", f("legal.json"), "--slurpfile", "en", f("lang", "en.json"),
            "--slurpfile", "tr", f("lang", f"{lang}.json"), "--slurpfile", "rel", release,
            "--slurpfile", "dl", os.devnull, "--slurpfile", "spots", f("spots.json"),
            "--slurpfile", "apple", f("apple.json"), "--slurpfile", "android", str(conf),
            "--rawfile", "tpl", f("templates", "android.html"),
            "--rawfile", "navtpl", f("templates", "nav.html"), "--rawfile", "body", os.devnull]
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


@pytest.mark.skipif(shutil.which("jq") is None, reason="no jq")
@pytest.mark.parametrize("lang", ["en", "sv", "ar"])
@pytest.mark.parametrize("store", ["", STORE])
def test_the_android_part_leads_nowhere_else(release, tmp_path, lang, store):  # noqa: F811
    whole = _render(release, tmp_path, lang, store)
    html = re.sub(r' data-site-href="[^"]*"', "", _without(whole, "ap-site"))
    html = re.sub(r'<p class="[^"]*\bap-site\b[^"]*">.*?</p>', "", html, flags=re.S)
    body = html[html.index("<body>"):]
    for href in _links(body):
        assert (href.startswith(("#", "/android/", "/privacy/#")) or href in COMPANY
                or (store and href == store)), href
    # /privacy/# is the waiting list's own rule, beside its form alone.
    assert _part(html, "<header", "</header>").count("/privacy/#") == 0
    menu = _part(html, '<details class="navmenu"', "</details>")
    assert _links(menu) == list(HERE)
    foot = _part(html, "<footer>", "</footer>")
    assert all(f'href="{p}"' in foot for p in HERE)
    assert (f'href="{store}" rel="noopener">Google Play</a>' in foot) == bool(store)
    assert "foot-ver" not in foot and "/support/" not in body and "#download" not in body
    assert 'href="/android/?lang=sv"' in html
    head = whole[:whole.index("</head>")]
    assert re.search(r'<script src="/apple-way\.js"></script>\n<link rel="stylesheet"', head)


@pytest.mark.skipif(shutil.which("jq") is None, reason="no jq")
def test_who_came_from_the_site_has_all_of_it(release, tmp_path):  # noqa: F811
    html = _without(_render(release, tmp_path), "ap-mine")
    html = re.sub(r'href="[^"]*" data-site-href="([^"]*)"', r'href="\1"', html)
    assert re.search(r'<a class="brand" href="/"', html)
    menu = _part(html, '<details class="navmenu"', "</details>")
    foot = _part(html, "<footer>", "</footer>")
    for there in ("/#features", "/#download", "/help/", "/apple/", "/android/", "/server/", "/support/",
                  "/privacy/", "/transparency/", "/terms/"):
        assert f'href="{there}"' in menu and f'href="{there}"' in foot, there
    assert re.search(r'is-current ap-site" href="/android/" aria-current="page"', menu)
    assert 'foot-ver ap-site">v2.0.2<' in foot and "/android/privacy/" not in menu + foot


@pytest.mark.skipif(shutil.which("node") is None, reason="no node")
def test_who_is_kept():
    links = [["/android/", "/"], ["/android/?lang=sv"], ["/apple/"], ["/privacy/"]]
    kept = ["/android/?app=1", "/android/?lang=sv&app=1", "/apple/", "/privacy/"]
    full = ["/", "/android/?lang=sv", "/apple/", "/privacy/"]
    cases = [
        ("/android/privacy/", "", True),                        # the app
        ("/android/privacy/", "android-app://org.example.app/", True),
        ("/android/privacy/", "https://play.google.com/", True),
        ("/android/?app=1", "https://dopeiptv.org/android/privacy/", True),
        ("/android/", "https://dopeiptv.org/", False),
        ("/android/", "https://www.google.com/", False),
        ("/android/", "android-app://com.google.android.googlequicksearchbox/", False),
        ("/android/", "https://notplay.google.com.example/", False),
        ("/android/", "https://apps.apple.com/", False),
        ("/apple/", "https://play.google.com/", False),
    ]
    run = subprocess.run(["node", "-e", _HARNESS, os.path.join(ROOT, "public", "apple-way.js"),
                          json.dumps([[p, r, links] for p, r, _ in cases])],
                         capture_output=True, text=True, timeout=30, check=True)
    for (page, ref, keep), (cls, hrefs) in zip(cases, json.loads(run.stdout)):
        assert (cls == "") == keep, (page, ref)
        if page != "/apple/":
            assert hrefs == (kept if keep else full), (page, ref)
