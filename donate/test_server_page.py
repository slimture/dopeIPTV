"""The home server's own page (/server/: templates/server.html, render.jq
page_server, the sp_* words): what it reaches, why a server, three steps,
away from home and on a NAS, the common questions - those also as FAQPage
structured data. Every language has every word; it names no other IPTV
player, only "other IPTV apps" (Plex, Jellyfin and Emby are no player of
that kind); its class names are its own, so the support page's never
change it nor it the support page's; the front page, the footer, the
sitemap and the sync all know it."""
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

#: Other IPTV players, never named on the page or in its words.
OTHERS = ("TiviMate", "Smarters", "Kodi", "VLC", "xTeVe", "Threadfin", "OTT Navigator",
          "Perfect Player", "iPlayTV")
#: Kodi is also somewhere the app casts to: named only where casting is.
CASTING = ("feat_cast_p", "fl_dlna_h", "fl_dlna_p", "help_cast_dlna_a", "help_cast_dlna_q",
           "help_fix_vlan_a", "help_more_appletv_a", "help_more_cast_a", "help_more_castback_a",
           "help_cast_kodi_q", "help_cast_kodi_a", "help_cast_kodi_s", "help_cast_kind_a")
#: A help answer's quick answer may name what its whole answer names.
CASTING += tuple(k[:-2] + "_s" for k in CASTING if k.endswith("_a"))
#: The words in the head alone, where a hyphen's break does not matter.
HEAD = ("sp_meta_title", "sp_desc")


def _f(*p):
    return os.path.join(SITE, *p)


def _codes():
    return sorted(f[:-5] for f in os.listdir(_f("lang")) if f.endswith(".json"))


def _words(code):
    with open(_f("lang", f"{code}.json"), encoding="utf-8") as fh:
        return json.load(fh)


def _keys():
    return [k for k in _words("en") if k.startswith("sp_")]


def _pictures():
    """The app's pictures as sync-releases.sh lists them: "<lang>/<name>"."""
    shots = os.path.join(ROOT, "public", "screenshots")
    return [f"{d}/{f[:-5]}" for d in sorted(os.listdir(shots)) if os.path.isdir(os.path.join(shots, d))
            for f in sorted(os.listdir(os.path.join(shots, d))) if f.endswith(".webp")]


@pytest.fixture(scope="module")
def release(tmp_path_factory):
    path = tmp_path_factory.mktemp("rel") / "releases.json"
    path.write_text(json.dumps({"version": "2.0.0", "published_at": "2026-12-05T20:00:00Z",
                                "notes": "", "html_url": "https://github.com/slimture/dopeIPTV",
                                "assets": []}), encoding="utf-8")
    return str(path)


def _render(release, page, lang="en"):
    tpl = {"server": "server.html", "index": "index.html", "sitemap": None}[page]
    args = ["jq", "-n", "-j", "-f", _f("render.jq"),
            "--arg", "page", page, "--arg", "lang", lang, "--arg", "year", "2026",
            "--arg", "sums", "", "--arg", "pics_v", "x", "--arg", "tips", "",
            "--arg", "tip_url", "", "--arg", "tip_hint", "",
            "--argjson", "avail", json.dumps(_codes()), "--argjson", "asset_urls", "{}",
            "--argjson", "screenshots", json.dumps(_pictures()), "--argjson", "help_mtime", "0",
            "--slurpfile", "site", _f("i18n.json"), "--slurpfile", "helpfile", _f("help.json"),
            "--slurpfile", "featfile", _f("features.json"), "--slurpfile", "fmt", _f("formats.json"),
            "--slurpfile", "legal", _f("legal.json"), "--slurpfile", "en", _f("lang", "en.json"),
            "--slurpfile", "tr", _f("lang", f"{lang}.json"), "--slurpfile", "rel", release,
            "--slurpfile", "dl", os.devnull, "--slurpfile", "spots", _f("spots.json"),
            "--slurpfile", "apple", _f("apple.json"), "--slurpfile", "android", _f("android.json"),
            "--rawfile", "tpl", _f("templates", tpl) if tpl else os.devnull,
            "--rawfile", "navtpl", _f("templates", "nav.html"),
            "--rawfile", "body", os.devnull]
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def _plain(s):
    s = re.sub(r"\[beta\].*?\[/beta\]|\[store\]", "", s)     # the Apple app is in its store
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&#039;"))


def test_every_language_has_every_word():
    keys = _keys()
    assert len(keys) >= 40
    assert len(_codes()) == 27
    for code in _codes():
        w = _words(code)
        missing = [k for k in keys if not str(w.get(k) or "").strip()]
        assert not missing, (code, missing)
        for k in keys:
            assert "<" not in w[k] and "{S}" not in w[k], (code, k)
            if k not in HEAD:
                # TV-, tv-, ТВ- and QR- with a hyphen that does not break.
                assert not re.search(r"(?<!\w)(TV|tv|ТВ|QR)-\w", w[k]), (code, k)
        assert w["sp_nas_p"].count("%CMD%") == 1, code
        assert len(w["sp_desc"]) <= 200, code
        # Its second step names the very place in Settings the help names.
        first = re.search(r"<b>(.*?)</b>", w["help_more_server_a"]).group(1)
        assert first in w["sp_s2_p"], code


def _names(text, names):
    # As a word of its own: Swahili's "rekodi" is no Kodi.
    return [n for n in names if re.search(rf"(?<!\w){re.escape(n)}(?!\w)", text, re.I)]


def test_it_names_no_other_iptv_player():
    for code in _codes():
        w = _words(code)
        words = [w[k] for k in _keys()] + [w["meta_keywords"]]
        for text in words:
            assert not _names(text, OTHERS), (code, text)


def test_no_word_of_the_site_names_one_either():
    """The front page, the features and the help say "other IPTV apps"
    or "other players"; Kodi only as a receiver to cast to, VLC only where
    the player was measured beside it."""
    for code in _codes():
        for key, text in _words(code).items():
            if not isinstance(text, str):
                continue
            allowed = ("Kodi",) if key in CASTING else ("VLC",) if key == "own_f2" else ()
            found = [n for n in _names(text, OTHERS) if n not in allowed]
            assert not found, (code, key, found)
    with open(_f("templates", "server.html"), encoding="utf-8") as fh:
        tpl = fh.read()
    for name in OTHERS:
        assert name not in tpl, name


@pytest.mark.parametrize("lang", ["en", "sv", "ar", "ja"])
def test_the_page_in_each_language(release, lang):
    page = _render(release, "server", lang)
    w = _words(lang)
    assert "{{" not in page and "%CMD%" not in page
    assert '<code dir="ltr">dopeiptv --server</code>' in page
    url = "https://dopeiptv.org/server/" + ("" if lang == "en" else f"?lang={lang}")
    assert f'<link rel="canonical" href="{url}">' in page
    assert f"<title>{_plain(w['sp_meta_title'])}</title>" in page
    for k in _keys():
        if k in HEAD or k == "sp_nas_p":
            continue
        assert _plain(w[k]) in page, (lang, k)
    # One h1, the page's own; the Apple app by its page's name.
    assert page.count("<h1") == 1 and f"<h1>{_plain(w['sp_h1'])}</h1>" in page
    assert _plain(w["apple_h"]) in page
    # The questions as structured data, word for word.
    blob = re.search(r'<script type="application/ld\+json">(.*?)</script>', page, re.S).group(1)
    graph = json.loads(blob)["@graph"]
    faq = next(g for g in graph if g["@type"] == "FAQPage")
    assert [q["name"] for q in faq["mainEntity"]] == [w[f"sp_q{i}"] for i in range(1, 7)]
    assert [q["acceptedAnswer"]["text"] for q in faq["mainEntity"]] == [w[f"sp_a{i}"] for i in range(1, 7)]
    web = next(g for g in graph if g["@type"] == "WebPage")
    assert web["url"] == url and web["inLanguage"] == lang
    # Its art and icons are decoration; the words say it all.
    main = page.split("<main", 1)[1].split("</main>", 1)[0]
    assert "<text" not in main
    for svg in re.findall(r"<svg[^>]*>", main):
        assert 'aria-hidden="true"' in svg, svg


@pytest.mark.parametrize("lang", ["en", "sv", "ar", "zh"])
def test_our_own_apps_come_first(release, lang):
    """Each app's card with its way there - its store, or its page here while
    it is in beta - before the apps and media servers of others; every
    picture named is there."""
    page = _render(release, "server", lang)
    w = _words(lang)
    main = page.split("<main", 1)[1].split("</main>", 1)[0]
    assert main.count('<div class="srvp-app">') == 2
    first = main.index("srvp-apps")
    assert first < main.index(_plain(w["sp_apps_h"])) and first < main.index("Plex · Jellyfin · Emby")
    with open(_f("apple.json"), encoding="utf-8") as fh:
        apple = json.load(fh)["app_store"]
    with open(_f("android.json"), encoding="utf-8") as fh:
        play = json.load(fh)["play_store"]
    assert main.count(f'href="{apple or "/apple/"}"') == 2
    assert main.count(f'href="{play or "/android/"}"') == 2
    # The Android app's beta is said while it is not on Google Play.
    said = re.search(r"\[beta\](.*?)\[/beta\]", w["android_srv_p"]).group(1).strip()
    assert (said in main) == (not play)
    assert "[beta]" not in main and "%DEVICE%" not in main
    # The computer with a phone of each kind, in the reader's language.
    assert f"/screenshots/{lang}/hero-1.webp" in main and main.count("srvp-ph ") == 2
    for src in re.findall(r'(?:src|srcset)="(/(?:apple/shots|android/shots|screenshots)/[^"?]+)', main):
        assert os.path.isfile(os.path.join(ROOT, "public", src.lstrip("/"))), src


def test_its_class_names_are_its_own():
    with open(_f("templates", "server.html"), encoding="utf-8") as fh:
        tpl = fh.read()
    classes = set()
    for attr in re.findall(r'class="([^"]+)"', tpl):
        classes.update(attr.split())
    # The support page's own (.sp-*) never on it.
    assert not [c for c in classes if c.startswith("sp-")], classes
    with open(os.path.join(ROOT, "public", "style.css"), encoding="utf-8") as fh:
        css = fh.read()
    for c in ("srvp-hero", "srvp-sec", "srvp-steps", "srvp-faq", "srvp-more"):
        assert c in classes and f".{c}" in css, c
    # Tiles side by side share their rows: a title that wraps never puts
    # one tile's words lower than its neighbours'.
    assert re.search(r"\.srvp-sec \.feat \{[^}]*grid-template-rows: subgrid", css)
    assert ".srvp-sec .feat > div { display: contents; }" in css


def test_the_front_page_footer_sitemap_and_sync_know_it(release):
    front = _render(release, "index", "sv")
    assert 'href="/server/"' in front
    foot = front[front.index("<footer"):]
    assert 'href="/server/"' in foot
    sitemap = _render(release, "sitemap")
    for code in ("en", "sv", "ar"):
        url = "https://dopeiptv.org/server/" + ("" if code == "en" else f"?lang={code}")
        assert f"<loc>{url}</loc>" in sitemap
    with open(os.path.join(ROOT, "sync-releases.sh"), encoding="utf-8") as fh:
        sync = fh.read()
    assert 'render server "$c" "$SITE/templates/server.html" "$OUT/i18n/$c/server/index.html"' in sync
    with open(os.path.join(ROOT, "public", "llms.txt"), encoding="utf-8") as fh:
        llms = fh.read()
    assert "(https://dopeiptv.org/server/)" in llms


def test_audit_us_names_no_other_player_either():
    """Audit us's words (site/transparency/<lang>.html) say "an external
    player" and "other IPTV apps"; Kodi only for its login when cast to
    and the .strm files it reads as Jellyfin and Emby do."""
    folder = os.path.join(SITE, "transparency")
    pages = [f for f in os.listdir(folder) if f.endswith(".html")]
    assert pages
    for name in pages:
        with open(os.path.join(folder, name), encoding="utf-8") as fh:
            text = fh.read()
        assert not _names(text, [n for n in OTHERS if n != "Kodi"]), name
        for line in text.splitlines():
            if _names(line, ("Kodi",)):
                assert ".strm" in line or "OpenSubtitles" in line, (name, line[:120])
