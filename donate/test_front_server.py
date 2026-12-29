"""The home server on the front page (templates/index.html #server,
style.css #server, the srv_* words): after TV mode and the player's own
features, which are what most people come for; "Home server" not in the header's bar but the menu's last row, right
after Features, on every page; its two pictures - the app on the
computer and the Apple app beside it - each with words of its own, the
icons decoration; its way on to the home server's own page (/server/)
and to the Apple app's (/apple/). Every language says it, the Apple app
by the name its own page gives it, and the short words that break badly
at their hyphen (TV-, QR-) never break there."""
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

KEYS = ["chip_server", "srv_h2", "srv_p", "srv_a_h", "srv_b_h", "srv_c_h",
        "srv_d_h", "srv_more"]


# The pictures the page is made with, in English alone: every language
# shows the English one where it has none of its own.
SHOTS = [f"en/hero-{n}" for n in range(1, 6)] + [
    f"en/feat-{k}" for k in ("c1", "c3", "c4", "mv", "lf", "music", "tv")] + ["en/srv"]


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
            "--argjson", "screenshots", json.dumps(SHOTS), "--argjson", "help_mtime", "0",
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
    s = re.sub(r"\[/?beta\]|\[store\]", "", s)     # as it stands while the Apple app is in beta
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&#039;"))


def test_every_language_has_the_words():
    codes = _codes()
    assert len(codes) == 27
    for code in codes:
        w = _words(code)
        missing = [k for k in KEYS if not str(w.get(k) or "").strip()]
        assert not missing, (code, missing)
        # The same name as the help's group and the app's page.
        assert w["chip_server"] == w["help_server_title"], code
        # Each heading stands alone: no text under it any more.
        assert not [k for k in w if re.fullmatch("srv_[abcd]_p", k)], code
        assert "Plex" in w["srv_b_h"] and "Jellyfin" in w["srv_b_h"], code
        for k in KEYS:
            assert "<" not in w[k] and "&" not in w[k], (code, k)
            # TV-, tv-, ТВ- and QR- with a hyphen that does not break.
            assert not re.search(r"(?<!\w)(TV|tv|ТВ|QR)-\w", w[k]), (code, k)
        assert not re.search(r"(?<!\w)(TV|tv|ТВ|QR)-\w", w["hero_lede"]), code


def test_the_section_comes_after_the_player_itself(release):
    page = _front(release, "en")
    sections = re.findall(r'<section(?: id="([^"]+)")?(?: class="([^"]+)")?', page)
    order = [i or c for i, c in sections]
    assert order[:5] == ["hero", "tvmode", "features", "own", "server"], order
    # Not in the header's bar - dopeIPTV is a player first - but the
    # menu's last row, the menu every page has.
    bar = re.search(r'<nav class="links"[^>]*>(.*?)</nav>', page, re.S).group(1)
    links = re.findall(r'<a [^>]*href="([^"]+)"[^>]*>(.*?)</a>', bar, re.S)
    navlinks = re.findall(r'<a class="navlink[^"]*" href="([^"]+)"', bar)
    assert "/server/" not in navlinks and "#features" in navlinks, navlinks
    rows = re.findall(r'<a role="menuitem" class="navmenu-item[^"]*" href="([^"]+)"', page)
    assert rows[-1] == "/server/" or rows[-2:] == ["/server/", "/support/"], rows
    en = _words("en")
    words = next(t for h, t in links if h == "/server/")
    assert re.sub(r"<[^>]+>", "", words).strip() == _plain(en["chip_server"])


def test_its_link_goes_to_the_home_server_page(release):
    page = _front(release, "en")
    sec = re.search(r'<section id="server"[^>]*>(.*?)</section>', page, re.S).group(1)
    links = re.findall(r'<a [^>]*href="([^"]+)"', sec)
    # The Apple app has its own section right after, with its own button.
    assert links == ["/help/#server-apple", "/help/#server-media", "/help/#more-away",
                     "/help/#server-files", "/server/"]
    with open(_f("help.json"), encoding="utf-8") as fh:
        answers = fh.read()
    assert all(f'"{h.split("#")[1]}"' in answers for h in links[:4])
    # Its page leads on to the help's own group on the home server.
    with open(_f("templates", "server.html"), encoding="utf-8") as fh:
        assert 'href="/help/#server"' in fh.read()
    with open(_f("help.json"), encoding="utf-8") as fh:
        groups = [g["k"] for g in json.load(fh)["groups"]]
    assert "server" in groups


def test_the_pictures_have_words_and_the_icons_none(release):
    page = _front(release, "en")
    sec = re.search(r'<section id="server"[^>]*>(.*?)</section>', page, re.S).group(1)
    stage = re.search(r'<div class="srv-stage"[^>]*>(.*?)</div>', sec, re.S).group(1)
    en = _words("en")
    imgs = re.findall(r"<img\b[^>]*>", stage)
    assert len(imgs) == 2, imgs
    assert 'class="srv-pc"' in imgs[0] and f'alt="{_plain(en["srv_pc_alt"])}"' in imgs[0]
    # The home server's own picture: another computer watching along with it.
    assert '/screenshots/en/srv.webp' in imgs[0]
    # The Apple app's own picture, from its page, in the reader's theme.
    assert 'src="/apple/shots/iphone-home-light.webp' in imgs[1]
    assert f'alt="{_plain(en["srv_phone_alt"])}"' in imgs[1]
    assert 'srcset="/apple/shots/iphone-home-dark.webp' in stage
    # Its icons are decoration: the words beside them say it all.
    for svg in re.findall(r"<svg[^>]*>", sec):
        assert 'aria-hidden="true"' in svg or "focusable" in svg


@pytest.mark.parametrize("lang", ["sv", "ar", "ja"])
def test_every_word_is_on_the_page_as_plain_text(release, lang):
    page = _front(release, lang)
    sec = re.search(r'<section id="server"[^>]*>(.*?)</section>', page, re.S).group(1)
    w = _words(lang)
    for k in KEYS[1:]:
        assert _plain(w[k]) in sec, (lang, k)
    # no "New in 2.0" over the heading: the section says what it is itself
    assert "srv-tag" not in sec and "srv_tag" not in w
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
