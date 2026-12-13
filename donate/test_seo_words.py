"""What search engines check besides the text: every picture has words
(Bing counts an empty alt as missing) and no page's description is short.
"""
from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE = os.path.join(ROOT, "site")
DESCS = ("meta_desc", "sp_desc", "help_meta_desc", "fl_meta_desc",
         "apple_desc", "aps_desc", "tp_desc")
WIDE = ("zh", "ja", "ko")   # one character there says what a word does here
FEATS = ("c1", "c2", "c3", "mv", "music", "c4", "mine", "tv", "room", "c5", "lf",
         "cast", "subs", "keys", "c6")


def _f(*p):
    return os.path.join(SITE, *p)


def _words(code):
    with open(_f("lang", f"{code}.json"), encoding="utf-8") as f:
        return json.load(f)


def _codes():
    return sorted(os.path.basename(p)[:-5] for p in glob.glob(_f("lang", "*.json")))


def test_no_description_is_short():
    for code in _codes():
        w = _words(code)
        least = 90 if code in WIDE else 120
        for key in DESCS:
            if key in w:
                assert len(w[key]) >= least, (code, key, len(w[key]))
                assert "<" not in w[key] and '"' not in w[key], (code, key)


def test_the_feature_titles_can_be_alt_text():
    """fx in render.jq puts them in alt as they are: already HTML."""
    for code in _codes():
        w = _words(code)
        for k in FEATS:
            title = w["fl_music_h" if k == "music" else f"feat_{k}_h"]
            assert title.strip(), (code, k)
            assert not re.search(r'[<>"]|&(?!amp;)', title), (code, k, title)


@pytest.fixture(scope="module")
def release(tmp_path_factory):
    path = tmp_path_factory.mktemp("rel") / "releases.json"
    path.write_text(json.dumps({"version": "2.0.0", "published_at": "2026-12-05T20:00:00Z",
                                "notes": "", "html_url": "https://github.com/slimture/dopeIPTV",
                                "assets": []}), encoding="utf-8")
    return str(path)


def _front(release, lang):
    shots = [f"en/hero-{n}" for n in range(1, 6)] + [f"en/feat-{k}" for k in FEATS]
    args = ["jq", "-n", "-j", "-f", _f("render.jq"),
            "--arg", "page", "index", "--arg", "lang", lang, "--arg", "year", "2026",
            "--arg", "sums", "", "--arg", "pics_v", "x", "--arg", "tips", "",
            "--arg", "tip_url", "", "--arg", "tip_hint", "",
            "--argjson", "avail", json.dumps(_codes()), "--argjson", "asset_urls", "{}",
            "--argjson", "screenshots", json.dumps(shots), "--argjson", "help_mtime", "0",
            "--slurpfile", "site", _f("i18n.json"), "--slurpfile", "helpfile", _f("help.json"),
            "--slurpfile", "featfile", _f("features.json"), "--slurpfile", "fmt", _f("formats.json"),
            "--slurpfile", "legal", _f("legal.json"), "--slurpfile", "en", _f("lang", "en.json"),
            "--slurpfile", "tr", _f("lang", f"{lang}.json"), "--slurpfile", "rel", release,
            "--slurpfile", "dl", os.devnull, "--slurpfile", "spots", _f("spots.json"),
            "--rawfile", "tpl", _f("templates", "index.html"),
            "--rawfile", "navtpl", _f("templates", "nav.html"),
            "--rawfile", "body", os.devnull]
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


@pytest.mark.skipif(shutil.which("jq") is None, reason="no jq")
@pytest.mark.parametrize("lang", ["en", "sv", "ja", "ar"])
def test_every_picture_on_the_front_page_has_words(release, lang):
    page = _front(release, lang)
    imgs = re.findall(r"<img\b[^>]*>", page)
    assert len(imgs) >= 1 + 4 + len(FEATS), len(imgs)   # the hero, its slides, the features
    for img in imgs:
        m = re.search(r'\balt="([^"]*)"', img)
        assert m and m.group(1).strip(), img
    slides = [i for i in imgs if 'class="hs' in i]
    assert len(slides) == 5
    assert "aria-hidden" not in slides[0]
    assert all('aria-hidden="true"' in s for s in slides[1:])
    w = _words(lang)
    for k in FEATS:
        title = w["fl_music_h" if k == "music" else f"feat_{k}_h"]
        assert any(f"feat-{k}.webp" in img and f'alt="{title}"' in img for img in imgs), k


def test_the_support_page_icon_has_words():
    with open(_f("templates", "support.html"), encoding="utf-8") as f:
        page = f.read()
    for img in re.findall(r"<img\b[^>]*>", page):
        m = re.search(r'\balt="([^"]*)"', img)
        assert m and m.group(1).strip(), img


def test_the_renderer_writes_no_empty_alt():
    """The support band shows only while tips are on, so it is read here."""
    with open(_f("render.jq"), encoding="utf-8") as f:
        jq = f.read()
    assert 'alt=\\"\\"' not in jq
