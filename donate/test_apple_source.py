"""FFmpeg's source for the Apple app at /apple/source/, as the LGPL asks
(render.jq page_apple_source, templates/apple-source.html, apple.json's
source, the files in public/apple/source/<version>/). The app's
Acknowledgements screen links here: each release's files are on this site,
not only linked, and what the page says of them - size and SHA-256 - is
what the files are. A release is never taken away for a newer one."""
import hashlib
import json
import os
import re
import shutil
import subprocess

import pytest

from test_apple_nav import apple_part

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SITE = os.path.join(ROOT, "site")
FILES = os.path.join(ROOT, "public", "apple", "source")

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="no jq")

#: What the Apple app's session asked for, word for word.
INTRO = ("dopeIPTV for iPhone, iPad and Apple TV includes FFmpeg (<a href=\"https://ffmpeg.org\" "
         "rel=\"noopener\">https://ffmpeg.org</a>) under the GNU Lesser General Public License, version "
         "2.1 or later. FFmpeg is built unchanged from its official source release, without GPL or "
         "non-free parts, and linked as a separate dynamic library that can be replaced with one built "
         "from the same source. Below are the exact source and the script it was built with. They stay "
         "available for at least three years after the last version of the app that includes them.")
#: FFmpeg 9.1's source release as ffmpeg.org publishes it, and its key.
SHA256 = "1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433"
KEY = "FCF986EA15E6E293A5644F10B4322F04D67658D8"


def _f(*p):
    return os.path.join(SITE, *p)


def _conf():
    return json.load(open(_f("apple.json"), encoding="utf-8"))


@pytest.fixture(scope="module")
def release(tmp_path_factory):
    path = tmp_path_factory.mktemp("rel") / "releases.json"
    path.write_text(json.dumps({"version": "1.7.2", "published_at": "2026-11-24T22:34:54Z",
                                "notes": "", "html_url": "https://github.com/slimture/dopeIPTV",
                                "assets": []}), encoding="utf-8")
    return str(path)


def _render(release, tmp_path, page="apple-source", lang="en", apple=None, tips=""):
    path = _f("apple.json")
    if apple is not None:
        path = str(tmp_path / "apple.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(apple, fh)
    tpl = {"apple-source": _f("templates", "apple-source.html"), "sitemap": os.devnull}[page]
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
            "--slurpfile", "apple", path,
            "--rawfile", "tpl", tpl, "--rawfile", "navtpl", _f("templates", "nav.html"),
            "--rawfile", "body", os.devnull]
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def test_every_listed_file_is_here_as_the_page_says():
    releases = _conf()["source"]
    assert releases and releases[0]["version"] == "9.1"
    for rel in releases:
        folder = os.path.join(FILES, rel["version"])
        names = sorted(f["name"] for f in rel["files"])
        # Nothing in the folder the page does not name.
        assert sorted(os.listdir(folder)) == names
        assert sorted(f["kind"] for f in rel["files"]) == ["licence", "script", "signature", "source"]
        for f in rel["files"]:
            path = os.path.join(folder, f["name"])
            assert os.path.getsize(path) == f["size"], f["name"]
            h = hashlib.sha256()
            with open(path, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            assert h.hexdigest() == f["sha256"], f["name"]


def test_ffmpeg_9_1_as_ffmpeg_org_publishes_it():
    rel = _conf()["source"][-1]
    assert rel["version"] == "9.1" and rel["key"] == KEY
    files = {f["kind"]: f for f in rel["files"]}
    assert files["source"]["name"] == "ffmpeg-9.1.tar.xz" and files["source"]["sha256"] == SHA256
    assert files["signature"]["name"] == "ffmpeg-9.1.tar.xz.asc"
    assert files["script"]["name"] == "ffmpeg-build.sh"
    assert files["licence"]["name"] == "COPYING.LGPLv2.1"
    script = open(os.path.join(FILES, "9.1", "ffmpeg-build.sh"), encoding="utf-8").read()
    assert script.startswith("#!/bin/sh\n") and f'SHA256="{SHA256}"' in script
    assert f'SIGNING_KEY="{KEY}"' in script and 'VERSION="9.1"' in script
    # LGPL alone: the header says so, and nothing the script runs turns more on.
    head, body = script.split("set -eu", 1)
    assert "The build is LGPL 2.1 or later: no --enable-gpl" in head
    for word in ("--enable-gpl", "--enable-nonfree", "--enable-version3"):
        assert word not in body, word
    licence = open(os.path.join(FILES, "9.1", "COPYING.LGPLv2.1"), encoding="utf-8").read()
    assert licence.lstrip().startswith("GNU LESSER GENERAL PUBLIC LICENSE")
    assert "Version 2.1, February 1999" in licence


def test_the_page_says_it_and_shows_each_files_checksum(release, tmp_path):
    page = _render(release, tmp_path)
    assert INTRO in page
    assert "<h1 lang=\"en\" dir=\"ltr\">FFmpeg source</h1>" in page
    assert '<link rel="canonical" href="https://dopeiptv.org/apple/source/">' in page
    for f in _conf()["source"][0]["files"]:
        assert f'href="/apple/source/9.1/{f["name"]}" download>' in page
        assert f'<code dir="ltr">{f["sha256"]}</code>' in page
    assert "12.6 MB" in page and "FCF9 86EA 15E6 E293 A564 4F10 B432 2F04 D676 58D8" in page
    assert 'href="https://www.gnu.org/licenses/old-licenses/lgpl-2.1.html"' in page
    # The menu marks the Apple app's row, the language picker stays here.
    assert 'aria-current="page"' in re.search(r'class="navlink ap-mine" href="/apple/"[^>]*>', page).group(0)
    assert 'href="/apple/source/?lang=sv"' in page
    # Counted as every page of the site is - its view and what is done on
    # it (events.js: a link to another site followed, the language) - and
    # nothing from elsewhere.
    assert "events.js" in page
    assert not re.search(r'<script[^>]+src="https?://', page)


def test_its_words_stay_english_in_every_language_and_say_so(release, tmp_path):
    for code in ("sv", "ar"):
        page = _render(release, tmp_path, lang=code)
        words = json.load(open(_f("lang", f"{code}.json"), encoding="utf-8"))
        assert INTRO in page and words["apsrc_only_en"] in page
        # One page, in English: its canonical is the English address.
        assert '<link rel="canonical" href="https://dopeiptv.org/apple/source/">' in page
        assert f'lang="{code}"' in page and '<div class="wrap aps-wrap apsrc" lang="en" dir="ltr">' in page
    assert 'dir="rtl"' in _render(release, tmp_path, lang="ar")
    assert "apsrc-only" not in _render(release, tmp_path)


def test_every_language_says_the_page_is_in_english():
    codes = sorted(f[:-5] for f in os.listdir(_f("lang")) if f.endswith(".json"))
    assert len(codes) == 27
    seen = set()
    for code in codes:
        words = json.load(open(_f("lang", f"{code}.json"), encoding="utf-8"))
        assert words.get("apsrc_only_en", "").strip(), code
        seen.add(words["apsrc_only_en"])
    assert len(seen) >= 25


def test_a_newer_release_comes_above_and_the_older_stays(release, tmp_path):
    conf = _conf()
    old = conf["source"][0]
    newer = {"version": "9.2", "added": "2027-03-01", "key": KEY,
             "files": [{"name": "ffmpeg-9.2.tar.xz", "kind": "source", "size": 13000000, "sha256": "a" * 64}]}
    conf["source"] = [newer, old]
    page = _render(release, tmp_path, apple=conf)
    assert page.index('id="ffmpeg-9-2"') < page.index('id="ffmpeg-9-1"')
    assert "In earlier versions of the app · added <time datetime=\"2026-12-04\">4 December 2026</time>" in page
    assert 'href="/apple/source/9.1/ffmpeg-9.1.tar.xz"' in page
    assert 'href="/apple/source/9.2/ffmpeg-9.2.tar.xz"' in page


@pytest.mark.parametrize("bad", [
    {"version": "../9.1"}, {"version": "9.1/x"}, {"added": "2026-13-01"}, {"key": "nope"},
    {"files": [{"name": "../../etc/passwd", "kind": "source", "size": 1, "sha256": "a" * 64}]},
    {"files": [{"name": "x.tar.xz", "kind": "source", "size": 1, "sha256": "<script>"}]},
    {"files": [{"name": "x\".tar.xz", "kind": "source", "size": 1, "sha256": "a" * 64}]},
    {"files": [{"name": "x.sh", "kind": "script", "size": 1, "sha256": "a" * 64}]},
    {"files": "nope"},
])
def test_only_a_release_as_it_should_be_reaches_the_page(release, tmp_path, bad):
    conf = _conf()
    conf["source"] = [dict(conf["source"][0], **bad)]
    page = _render(release, tmp_path, apple=conf)
    assert "apsrc-file" not in page and "The source is being prepared." in page
    for word in ("passwd", "<script>", "..", "x&quot;"):
        assert word not in page.split("<main", 1)[1].split("</main>", 1)[0]
    assert "/apple/source/" not in _render(release, tmp_path, page="sitemap", apple=conf)


def test_the_sitemap_lists_it_once_in_english(release, tmp_path):
    sitemap = _render(release, tmp_path, page="sitemap")
    assert sitemap.count("/apple/source/") == 1
    assert ("<loc>https://dopeiptv.org/apple/source/</loc>\n    <lastmod>2026-12-04</lastmod>") in sitemap


def test_the_sync_renders_it():
    sync = open(os.path.join(ROOT, "sync-releases.sh"), encoding="utf-8").read()
    assert ('render apple-source "$c" "$SITE/templates/apple-source.html"'
            ' "$OUT/i18n/$c/apple/source/index.html"') in sync


def test_it_asks_for_nothing(release, tmp_path):
    """An Apple app's page: no heart, no Support us, no payment terms, as the
    other Apple pages (Apple's rules keep an app from leading to a way to pay
    other than its own)."""
    page = apple_part(_render(release, tmp_path, tips="on"))
    assert "<footer>" in page
    for word in ('href="/support/"', 'href="/payments/"', 'class="navheart"', 'id="tip-i18n"'):
        assert word not in page, word
