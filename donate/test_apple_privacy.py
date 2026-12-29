"""The privacy policy of dopeIPTV on iPhone, iPad and Apple TV
(site/legal/<sv|en>/apple-privacy.html): a page of the legal set at an address
of its own, /apple/privacy/ (legal.json's apps and paths) - the address App
Store Connect is given. Swedish, which governs, and English; every other
language shows the English inside its own header. Its own day of change, its
sections in its contents, the site's policy pointing to it and saying what
TestFlight shares, and the waiting list's line saying it in every language."""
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


def _f(*p):
    return os.path.join(SITE, *p)


def _legal():
    with open(_f("legal.json"), encoding="utf-8") as fh:
        return json.load(fh)


def _render(tmp_path, page, lang, body=None):
    rel = tmp_path / "rel.json"
    rel.write_text(json.dumps({"version": "1.7.0", "published_at": "2026-11-24T22:34:54Z", "notes": "",
                               "html_url": "https://github.com/slimture/dopeIPTV", "assets": []}))
    tpl = "legal.html" if page != "sitemap" else None
    args = ["jq", "-n", "-j", "-f", _f("render.jq"),
            "--arg", "page", page, "--arg", "lang", lang, "--arg", "year", "2026",
            "--arg", "sums", "", "--arg", "pics_v", "x", "--arg", "tips", "",
            "--arg", "tip_url", "", "--arg", "tip_hint", "",
            "--argjson", "avail", '["en","sv","ar"]', "--argjson", "asset_urls", "{}",
            "--argjson", "screenshots", "[]", "--argjson", "help_mtime", "0",
            "--slurpfile", "site", _f("i18n.json"), "--slurpfile", "helpfile", _f("help.json"),
            "--slurpfile", "featfile", _f("features.json"), "--slurpfile", "fmt", _f("formats.json"),
            "--slurpfile", "legal", _f("legal.json"), "--slurpfile", "en", _f("lang", "en.json"),
            "--slurpfile", "tr", _f("lang", f"{lang}.json"), "--slurpfile", "rel", str(rel),
            "--slurpfile", "dl", os.devnull, "--slurpfile", "spots", _f("spots.json"),
            "--slurpfile", "apple", _f("apple.json"),
            "--rawfile", "tpl", _f("templates", tpl) if tpl else os.devnull,
            "--rawfile", "navtpl", _f("templates", "nav.html"),
            "--rawfile", "body", body or os.devnull]
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def test_the_page_is_written_in_swedish_and_english_with_its_contents():
    legal = _legal()
    assert legal["apps"] == ["apple-privacy"] and legal["paths"]["apple-privacy"] == "/apple/privacy/"
    assert "apple-privacy" not in legal["pages"]          # nginx's /<page>/ regex is for those
    for lang in legal["text"]:
        text = open(_f("legal", lang, "apple-privacy.html"), encoding="utf-8").read()
        listed = re.findall(r'<li><a href="#([^"]+)">', text.split("</nav>")[0])
        heads = re.findall(r'<h2 id="([^"]+)">(\d+)\. ', text)
        assert listed == [h[0] for h in heads] and [int(h[1]) for h in heads] == list(range(1, len(heads) + 1))
        assert "559601-3176" in text and "info@solecraft.se" in text and 'href="/privacy/"' in text
        assert "[" not in text, "a placeholder left in"
        P = legal["page"]["apple-privacy"][lang]
        assert P["title"] and P["desc"] and P["lede"] and P["updated"]


def test_it_renders_at_its_own_address_with_its_own_day(tmp_path):
    legal = _legal()
    day = legal["page"]["apple-privacy"]["updated"]
    for lang, written in (("en", "en"), ("sv", "sv"), ("ar", "en")):
        html = _render(tmp_path, "apple-privacy", lang, _f("legal", written, "apple-privacy.html"))
        assert 'href="https://dopeiptv.org/apple/privacy/' in html
        assert f'<time datetime="{day}">' in html
        assert legal["page"]["apple-privacy"][written]["title"] in html
        # Its tabs are the Apple app's own: it, marked, and FFmpeg's source
        # (test_apple_nav.py) - none of the site's rules.
        tabs = html.split('class="legal-tabs"')[1].split("</nav>")[0]
        assert re.findall(r'href="([^"]*)"', tabs) == ["/apple/privacy/", "/apple/source/"]
        assert 'href="/apple/privacy/" aria-current="page"' in tabs
        if lang == "ar":
            assert 'class="legal-note"' in html            # its own words: the text is English
    # The legal set's own pages keep the set's day.
    html = _render(tmp_path, "privacy", "en", _f("legal", "en", "privacy.html"))
    assert f'<time datetime="{legal["updated"]}">' in html


def test_the_sitemap_lists_it_in_both_languages(tmp_path):
    xml = _render(tmp_path, "sitemap", "en")
    assert xml.count("<loc>https://dopeiptv.org/apple/privacy/") >= 1
    assert re.search(r'hreflang="sv" href="https://dopeiptv\.org/apple/privacy/', xml)


def test_the_site_policy_points_to_it_and_says_what_testflight_shares():
    for lang, words in (("en", "During the test:"), ("sv", "Under testet:")):
        text = open(_f("legal", lang, "privacy.html"), encoding="utf-8").read()
        assert 'href="/apple/privacy/"' in text
        part = text.split('<h3 id="waitlist">' if lang == "en" else '<h3 id="vantelistan">')[1].split("<h2")[0]
        assert words in part and "TestFlight" in part


def test_the_waiting_lists_line_names_apple_in_every_language():
    codes = sorted(f[:-5] for f in os.listdir(_f("lang")) if f.endswith(".json"))
    assert len(codes) == 27
    for code in codes:
        fine = json.load(open(_f("lang", f"{code}.json"), encoding="utf-8"))["wl_fine"]
        assert "Apple" in fine, code


def test_it_says_how_long_sync_keeps_what_the_service_keeps():
    import sync
    import sync_pair
    assert sync_pair.TTL == 600
    for lang, head, words in (("en", "sync", "at most ten minutes"), ("sv", "synk", "högst tio minuter")):
        text = open(_f("legal", lang, "apple-privacy.html"), encoding="utf-8").read()
        part = text.split(f'<h2 id="{head}">')[1].split("<h2")[0]
        assert words in part
        assert re.findall(r"(\d+) (?:days|dagar)", part) == [str(sync.KEEP_DAYS), str(sync.UNREAD_DAYS)]
