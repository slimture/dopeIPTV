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



def _plain(t):
    return (t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&#039;"))


@pytest.fixture(scope="module")
def release(tmp_path_factory):
    path = tmp_path_factory.mktemp("rel") / "releases.json"
    path.write_text(json.dumps({"version": "2.0.0", "published_at": "2026-12-05T20:00:00Z",
                                "notes": "", "html_url": "https://github.com/slimture/dopeIPTV",
                                "assets": []}), encoding="utf-8")
    return str(path)


def _front(release, lang):
    shots = [f"en/hero-{n}" for n in range(1, 6)] + [f"en/feat-{k}" for k in FEATS] + ["en/srv"]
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
    for img in imgs:
        m = re.search(r'\balt="([^"]*)"', img)
        assert m and m.group(1).strip(), img
    w = _words(lang)

    def alt(img):
        return re.search(r'\balt="([^"]*)"', img).group(1)

    # The first picture's views, one at a time: each its own words; only
    # the first fetched with the page, the others once a tab is near.
    views = [i for i in imgs if 'class="hv ' in i]
    assert [alt(v) for v in views] == [_plain(w[k]) for k in (
        "hv_live_alt", "hv_guide_alt", "hv_mv_alt", "hv_films_alt", "hv_music_alt")]
    assert 'fetchpriority="high"' in views[0] and "loading" not in views[0]
    assert all('loading="lazy"' in v for v in views[1:])
    # The home server's two pictures and the music's.
    assert any('class="srv-pc"' in i and alt(i) == _plain(w["srv_pc_alt"]) for i in imgs)
    assert any("iphone-home" in i and alt(i) == _plain(w["srv_phone_alt"]) for i in imgs)
    assert any("feat-music.webp" in i and alt(i) == _plain(w["hv_music_alt"])
               and 'class="hv ' not in i for i in imgs)
    # TV mode's own section, by its title.
    assert any("feat-tv.webp" in i and alt(i) == w["feat_tv_h"] for i in imgs)
    # Three of the features, each by its title, on to its row in the list.
    for k in ("c1", "mv", "c4"):
        title = w[f"feat_{k}_h"]
        assert any(f"feat-{k}.webp" in img and f'alt="{title}"' in img for img in imgs), k
    # The Apple app's three, each a device's own words.
    for shot, key in (("appletv-guide", "apple_alt_guide"), ("ipad-home", "apple_alt_home"),
                      ("iphone-channels", "apple_alt_channels")):
        assert any(f"/apple/shots/{shot}-" in i and "%DEVICE%" not in alt(i)
                   and alt(i).startswith(_plain(w[key]).split("%DEVICE%")[0]) for i in imgs), shot
    assert len(imgs) == 5 + 1 + 3 + 2 + 3 + 1, len(imgs)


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


def test_the_themes_are_counted_alike_everywhere():
    # 2.0.3 has 27 (THEMES in the app's ui/theme.py); the help said so, the
    # features page and llms.txt still said 25.
    for code in _codes():
        assert re.findall(r"\d+", _words(code)["fl_themes_h"]) in (["27"], ["۲۷"]), code
    with open(os.path.join(ROOT, "public", "llms.txt"), encoding="utf-8") as f:
        assert "27 themes" in f.read()


def test_clearkey_channels_promise_what_the_app_does():
    # They are cast to a Chromecast alone, and the keys reach ffmpeg in a
    # private file: "kept in memory only" was more than the app does.
    for code in _codes():
        text = _words(code)["fl_encrypted_p"]
        assert "Chromecast" in text and "–" not in text and "—" not in text, code


def test_a_device_let_in_by_its_address_is_not_given_a_key_in_the_words():
    # Paired devices have a key each; one let in to the tuner has none.
    assert "key" not in _words("en")["sp_safe_p"]
    assert "nyckel" not in _words("sv")["sp_safe_p"]
    assert "Schlüssel" not in _words("de")["sp_safe_p"]


def test_an_mp4_copy_is_not_promised_to_play_anywhere():
    # Nothing is re-encoded, so the player must know the recording's formats.
    assert "anywhere" not in _words("en")["fl_mp4_p"]
    assert "överallt" not in _words("sv")["fl_mp4_p"]
    assert "überall" not in _words("de")["fl_mp4_p"]
