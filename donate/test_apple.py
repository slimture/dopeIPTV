"""dopeIPTV for iPhone, iPad and Apple TV on the site (render.jq apple_*,
site/apple.json, templates/apple.html and apple-support.html, style.css
.apsec / .ap-* / .aps-*): an app of its own beside the computer app.
Until its App Store address is set a line over the front page's headline,
its page /apple/ and the menu's row say it is in beta and invite to its
test; with the address the same places point to the App Store - and only an
address on Apple's own store is taken, the Smart App Banner only with its
id. Its pictures only from /apple/shots/; its support at /apple/support/.
Every language has its words."""
import json
import os
import re
import shutil
import subprocess

import pytest

from test_apple_nav import apple_part, site_part

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SITE = os.path.join(ROOT, "site")

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="no jq")

KEYS = ["apple_h", "apple_short",
        "apple_meta_title", "apple_desc", "apple_slogan", "apple_slogan_p", "apple_intro", "apple_iphone_p", "apple_ipad_p",
        "apple_tv_p", "apple_news_tag", "apple_news_go", "apple_privacy_link",
        "apple_shots_h", "apple_shots_soon", "apple_shot_alt", "apple_shot_prev", "apple_shot_next",
        "apple_does_h", "apple_does_live", "apple_does_guide", "apple_does_library",
        "apple_does_catchup", "apple_does_home", "apple_does_music", "apple_does_icloud", "apple_does_search", "apple_does_providers",
        "apple_does_langs", "apple_does_live_h", "apple_does_guide_h", "apple_does_library_h",
        "apple_does_catchup_h", "apple_does_home_h", "apple_does_music_h", "apple_does_favs_h", "apple_does_search_h",
        "apple_does_providers_h", "apple_does_langs_h", "apple_private_h", "apple_private_p", "apple_need_h", "apple_need_p",
        "apple_support_link", "apple_computer_q", "apple_computer_a", "apple_store_btn",
        "aps_meta_title", "aps_desc", "aps_h", "aps_lede", "aps_start_h", "aps_step1", "aps_step2",
        "aps_step3", "aps_start_more", "aps_faq_h", "aps_q1", "aps_a1", "aps_q2", "aps_a2",
        "aps_q3", "aps_a3", "aps_q4", "aps_a4", "aps_q5", "aps_a5", "aps_report_h", "aps_report_p",
        "aps_contact_h", "aps_contact_p"]
#: What the pages no longer say (the waiting list's "Coming soon" days).
GONE = ["apple_beta", "apple_soon", "apple_until_h", "apple_until_p", "apple_until_btn", "apple_store_note"]


def _f(*p):
    return os.path.join(SITE, *p)


@pytest.fixture(scope="module")
def release(tmp_path_factory):
    path = tmp_path_factory.mktemp("rel") / "releases.json"
    path.write_text(json.dumps({"version": "1.7.0", "published_at": "2026-11-24T22:34:54Z",
                                "notes": "", "html_url": "https://github.com/slimture/dopeIPTV",
                                "assets": []}), encoding="utf-8")
    return str(path)


def _beta(words):
    """A text as the site says it while the app is in beta."""
    return re.sub(r"\[/?beta\]|\[store\]", "", words)


def _render(release, page, lang="en", apple=None, tmp=None, tips=""):
    tpl = {"index": "index.html", "apple": "apple.html", "apple-support": "apple-support.html",
           "android": "android.html",
           "help": "help.html", "server": "server.html", "features": "features.html",
           "sitemap": None}[page]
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
            "--rawfile", "tpl", _f("templates", tpl) if tpl else os.devnull,
            "--rawfile", "navtpl", _f("templates", "nav.html"),
            "--rawfile", "body", os.devnull]
    if apple is not None:
        path = os.path.join(tmp, "apple.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(apple, fh)
        args += ["--slurpfile", "apple", path]
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def test_every_language_has_the_apple_words():
    codes = sorted(f[:-5] for f in os.listdir(_f("lang")) if f.endswith(".json"))
    assert len(codes) == 27
    for code in codes:
        words = json.load(open(_f("lang", f"{code}.json"), encoding="utf-8"))
        missing = [k for k in KEYS if not str(words.get(k) or "").strip()]
        assert not missing, (code, missing)
        assert not [k for k in GONE if k in words], code
        # A word the app shows is marked *so* in the support page's words:
        # the marks in pairs, so none is left as a star.
        for k in KEYS:
            if k.startswith("aps_"):
                assert words[k].count("*") % 2 == 0, (code, k)
        assert "%EMAIL%" in words["aps_contact_p"], code
        assert "%DEVICE%" in words["apple_shot_alt"] and "%N%" in words["apple_shot_alt"], code


def test_the_settings_file_leads_to_the_app_store():
    conf = json.load(open(_f("apple.json"), encoding="utf-8"))
    assert conf["app_store"] == "https://apps.apple.com/app/id6833891587" and conf["app_id"] == "6833891587"
    assert set(conf["shots"]) == {"tv", "ipad", "iphone"}


def test_coming_soon_on_the_front_page_its_page_and_the_menu(release, tmp_path):
    en = json.load(open(_f("lang", "en.json"), encoding="utf-8"))
    for apple in (None, {"app_store": ""}):
        front = _render(release, "index", apple=apple, tmp=str(tmp_path))
        sec = re.search(r'<section id="apps" class="apsec".*?</section>', front, re.S).group(0)
        # The apps' section right after the home server - never a line in the hero, which is the computer app's.
        assert "hero-news" not in front and "hn-tag" not in front
        assert front.index('id="download"') > front.index('id="music"') > front.index('id="apps"') > front.index('id="server"')
        hero = front[front.index('<section class="hero">'):front.index('<section id="tvmode"')]
        # and its one button is there: none in the hero, on an iPhone either
        assert "/apple/" not in hero and "hero-apple" not in front
        assert f'<h2 id="apsec-h">{en["apps_h"]}</h2>' in sec and en["apps_p"] in sec
        # a row each, first Apple's, and each button says whose it is
        rows = re.findall(r'<li id="(\w+)"><h3 id="\1-h">(.*?)</h3><a class="btn primary" id="\1-go" '
                          r'aria-labelledby="\1-go \1-h" href="(.*?)">(.*?)</a></li>', sec)
        assert rows == [("apple", en["apple_short"].replace("&", "&amp;"), "/apple/", _beta(en["apple_news_go"])),
                        ("android", en["apps_android"], "/android/", _beta(en["android_go"]))]
        assert "Coming soon" not in sec and "In beta" not in sec
        # its own pictures, each with words for a screen reader
        for dev in ("appletv-guide-dark", "ipad-home-light", "iphone-channels-light"):
            assert f'/apple/shots/{dev}.webp' in sec
        assert sec.count('alt="dopeIPTV on ') in (3, 4) and "%DEVICE%" not in sec
        assert 'class="navmenu-item" href="/apple/"' in front
        page = _render(release, "apple", apple=apple, tmp=str(tmp_path))
        assert f"<h1>{en['apple_h']}</h1>" in page
        # No small label over the headline: its button says it is a test.
        assert "ap-soon" not in page
        assert "ap-note" not in page and "ap-until" not in page and "ap-art" not in page
        # The waiting list in sight under the headline: a button down to the
        # form, which is further down - after the pictures and what it does.
        cta = re.search(r'<div class="cta-row"><a class="btn primary" href="#waitlist">.*?</a></div>', page, re.S)
        assert cta and en["wl_join"] in cta.group(0)
        order = [page.index("<h1>"), cta.start(), page.index('class="ap-gallery"'),
                 page.index('class="ap-does-list"'), page.index('id="ap-private-h"'),
                 page.index('id="waitlist"'), page.index('class="ap-links"'), page.index("</main>")]
        assert order == sorted(order)
        # Its support and its privacy policy at the end, the computer app in
        # one small line under them - never the main thing.
        links = re.search(r'<nav class="ap-links".*?</nav>', page, re.S).group(0)
        assert 'href="/apple/support/"' in links and 'href="/apple/privacy/"' in links
        assert en["apple_support_link"] in links and en["apple_privacy_link"] in links
        assert f'<a href="/#download">{en["apple_computer_a"]}</a>' in page
        assert '<link rel="canonical" href="https://dopeiptv.org/apple/">' in page
        assert 'aria-current="page"' in re.search(r'href="/apple/"[^>]*>', page).group(0)
        assert 'name="apple-itunes-app"' not in page


def test_with_its_store_address_the_same_places_point_there(release, tmp_path):
    store = "https://apps.apple.com/app/dopeiptv/id1234567890"
    front = _render(release, "index", apple={"app_store": store}, tmp=str(tmp_path))
    sec = re.search(r'<section id="apps" class="apsec".*?</section>', front, re.S).group(0)
    en0 = json.load(open(_f("lang", "en.json"), encoding="utf-8"))
    assert f'href="{store}" rel="noopener">{en0["apple_store_btn"]}</a>' in sec
    assert 'href="/apple/"' not in sec and 'href="/android/"' in sec
    en = json.load(open(_f("lang", "en.json"), encoding="utf-8"))
    page = _render(release, "apple", apple={"app_store": store}, tmp=str(tmp_path))
    assert f'href="{store}" rel="noopener">{en["apple_store_btn"]}</a>' in page
    assert "ap-soon" not in page and 'href="#waitlist"' not in page and 'id="waitlist"' not in page
    assert 'href="/apple/privacy/"' in page and 'href="/apple/support/"' in page
    # No Smart App Banner without its id in the store...
    assert 'name="apple-itunes-app"' not in page
    # ...and with it, on both of its pages.
    both = {"app_store": store, "app_id": "1234567890"}
    for p in ("apple", "apple-support"):
        page = _render(release, p, apple=both, tmp=str(tmp_path))
        assert '<meta name="apple-itunes-app" content="app-id=1234567890">' in page
    # An id alone, before the store's address, shows nothing; nor an id that is no number.
    for conf in ({"app_store": "", "app_id": "1234567890"}, {"app_store": store, "app_id": "12x<b>"}):
        assert "apple-itunes-app" not in _render(release, "apple", apple=conf, tmp=str(tmp_path))


@pytest.mark.parametrize("bad", ["javascript:alert(1)", "http://apps.apple.com/app/x",
                                 "https://apps.apple.com.evil.example/app",
                                 'https://apps.apple.com/app/"><script>', 42])
def test_only_an_address_on_apples_store_is_taken(release, tmp_path, bad):
    page = _render(release, "apple", apple={"app_store": bad}, tmp=str(tmp_path))
    assert 'id="waitlist"' in page
    assert "javascript:" not in page and "<script>" not in page and "evil" not in page


def test_its_page_in_every_language_of_the_site_and_in_the_sitemap(release, tmp_path):
    for code in ("sv", "ar"):
        page = _render(release, "apple", lang=code, tmp=str(tmp_path))
        words = json.load(open(_f("lang", f"{code}.json"), encoding="utf-8"))
        assert words["apple_slogan"] in page and words["apple_slogan_p"] in page
        assert words["apple_lede"] not in page          # the Android page's alone
    assert 'dir="rtl"' in _render(release, "apple", lang="ar", tmp=str(tmp_path))
    sitemap = _render(release, "sitemap", tmp=str(tmp_path))
    for code in ("en", "sv", "ar"):
        for path in ("/apple/", "/apple/support/"):
            url = "https://dopeiptv.org" + path + ("" if code == "en" else f"?lang={code}")
            assert f"<loc>{url}</loc>" in sitemap


def test_the_sync_renders_it_and_hands_it_its_settings():
    sync = open(os.path.join(ROOT, "sync-releases.sh"), encoding="utf-8").read()
    assert 'render apple "$c" "$SITE/templates/apple.html" "$OUT/i18n/$c/apple/index.html"' in sync
    assert ('render apple-support "$c" "$SITE/templates/apple-support.html"'
            ' "$OUT/i18n/$c/apple/support/index.html"') in sync
    assert '--slurpfile apple "$SITE/apple.json"' in sync


def test_with_no_pictures_each_device_shows_frames_of_its_shape(release, tmp_path):
    en = json.load(open(_f("lang", "en.json"), encoding="utf-8"))
    page = _render(release, "apple", apple={"app_store": "", "slots": 2}, tmp=str(tmp_path))
    gallery = re.search(r'<section class="ap-gallery".*?</section>', page, re.S).group(0)
    assert en["apple_shots_soon"] in gallery
    for k in ("tv", "ipad", "iphone"):
        group = re.search(rf'<div class="ap-group ap-group-{k}">.*?</div>\n', gallery, re.S).group(0)
        assert group.count('<li class="ap-slot" aria-hidden="true">') == 2
        assert "<img" not in group
    # The viewer's words, for nav.js.
    assert f'data-prev="{en["apple_shot_prev"]}"' in gallery and f'data-close="{en["tip_close"]}"' in gallery


def test_its_pictures_come_from_its_own_folder_alone(release, tmp_path):
    good = {"light": "/apple/shots/tv-guide-light.png", "dark": "/apple/shots/tv-guide-dark.png"}
    bad = [{"light": "javascript:alert(1)"}, {"light": "https://evil.example/x.png"},
           {"light": "/apple/shots/../../etc/passwd.png"}, {"light": "/apple/shots/x.svg"},
           {"light": '/apple/shots/a"onerror="x.png'}, {"light": 42}, "nope",
           {"light": "/apple/shots/ok.png", "dark": "data:image/png;base64,AAAA"}]
    apple = {"app_store": "", "shots": {"tv": [good] + bad, "ipad": "nope", "iphone": []}}
    page = _render(release, "apple", apple=apple, tmp=str(tmp_path))
    tv = re.search(r'<div class="ap-group ap-group-tv">.*?</ul>', page, re.S).group(0)
    assert tv.count('<a class="ap-shot"') == 2
    # Each address carries the pictures' version (pics_v, "x" here), so a
    # picture replaced under the same name is fetched anew.
    assert ('<a class="ap-shot" href="/apple/shots/tv-guide-light.png?v=x"><span class="ap-frame"><picture>'
            '<source srcset="/apple/shots/tv-guide-dark.png?v=x" media="(prefers-color-scheme: dark)">'
            '<img src="/apple/shots/tv-guide-light.png?v=x" alt="dopeIPTV on Apple TV, picture 1"') in tv
    # The one whose dark picture was not its own keeps its light one alone.
    assert '<img src="/apple/shots/ok.png?v=x" alt="dopeIPTV on Apple TV, picture 2"' in tv
    for word in ("javascript", "evil", "passwd", "/apple/shots/x.svg", "onerror", "data:image"):
        assert word not in page
    assert "apple_shots_soon" not in page
    ipad = re.search(r'<div class="ap-group ap-group-ipad">.*?</ul>', page, re.S).group(0)
    assert 'class="ap-slot"' in ipad


def test_its_pictures_as_delivered(release, tmp_path):
    """apple.json's pictures are files of this site's, each named for a
    screen in a few words of the page's language - the device said in it."""
    conf = json.load(open(_f("apple.json"), encoding="utf-8"))
    langs = {n[:-5]: json.load(open(_f("lang", n), encoding="utf-8"))
             for n in os.listdir(_f("lang")) if n.endswith(".json")}
    for shots in conf["shots"].values():
        for shot in shots:
            for mode in ("light", "dark"):
                if mode in shot:
                    assert os.path.isfile(os.path.join(ROOT, "public", shot[mode].lstrip("/"))), shot[mode]
            for code, words in langs.items():
                assert "%DEVICE%" in words[shot["alt"]], (code, shot["alt"])
    sv = _render(release, "apple", lang="sv", apple=conf, tmp=str(tmp_path))
    gallery = re.search(r'<section class="ap-gallery".*?</section>', sv, re.S).group(0)
    words = langs["sv"]
    assert f'alt="{words["apple_alt_player"].replace("%DEVICE%", "iPhone")}"' in gallery
    assert f'alt="{words["apple_alt_channels"].replace("%DEVICE%", "iPhone")}"' in gallery
    assert f'alt="{words["apple_alt_home"].replace("%DEVICE%", "iPad")}"' in gallery
    assert f'alt="{words["apple_alt_guide"].replace("%DEVICE%", "Apple TV")}"' in gallery
    assert "%DEVICE%" not in gallery
    assert [len(conf["shots"][d]) for d in ("tv", "ipad", "iphone")] == [2, 2, 5]


def test_a_replaced_picture_gets_a_new_address():
    """The pictures' version the sync works out counts the Apple app's too
    (nginx lets browsers keep a .webp a week)."""
    sync = open(os.path.join(ROOT, "sync-releases.sh"), encoding="utf-8").read()
    line = next(x for x in sync.splitlines() if x.startswith("pics_v="))
    assert "apple/shots" in line and "screenshots" in line and "help-shots" in line


def test_a_row_that_does_not_fit_steps_with_a_mouse():
    """nav.js gives a row that does not fit its buttons; the stylesheet shows
    them only where the pointer is a mouse - a finger swipes."""
    js = open(os.path.join(ROOT, "public", "nav.js"), encoding="utf-8").read()
    css = open(os.path.join(ROOT, "public", "style.css"), encoding="utf-8").read()
    assert 'querySelectorAll(".ap-row")' in js and '"ap-step-prev"' in js and '"ap-step-next"' in js
    assert 'setAttribute("aria-controls"' in js and "prefers-reduced-motion" in js
    assert ".ap-step { display: none; }" in css
    block = css[css.index("@media (hover: hover) and (pointer: fine) {\n  .ap-over .ap-step"):]
    assert ".ap-over .ap-step:disabled { opacity: 0; pointer-events: none; }" in block
    # A picture opened full size fits the screen and stands in its middle:
    # a flex box, whose height a tall picture's max-height holds to (a grid's
    # row grew to the picture, and an iPhone's ran off the screen's foot).
    fig = re.search(r"\.ap-view-fig \{[^}]*\}", css).group(0)
    assert "display: flex" in fig and "align-items: center" in fig and "justify-content: center" in fig
    assert "max-height: 100%" in re.search(r"\.ap-view-fig img \{[^}]*\}", css).group(0)


def test_its_support_page(release, tmp_path):
    en = json.load(open(_f("lang", "en.json"), encoding="utf-8"))
    page = apple_part(_render(release, "apple-support", tmp=str(tmp_path)))
    assert f"<h1>{en['aps_h']}</h1>" in page
    assert '<link rel="canonical" href="https://dopeiptv.org/apple/support/">' in page
    # The Apple pages' own menu: the app, its help - this page, marked - and
    # its privacy policy, nothing of the computer app's; the language picker
    # stays on this page.
    assert 'aria-current="page"' in re.search(r'class="navlink navhelp ap-mine" href="/apple/support/"[^>]*>', page).group(0)
    bar = page[page.index('<nav class="links">'):page.index('</nav>')]
    assert 'href="/server/"' not in bar and '#features"' not in bar and '#download"' not in bar
    assert 'href="/apple/support/?lang=sv"' in page
    # Three steps, the app's own words in bold, the questions folded.
    assert page.count('<span class="aps-n" aria-hidden="true">') == 3
    shown = re.sub(r"<!--.*?-->", "", page.split("<main")[1].split("</main>")[0], flags=re.S)
    assert "<b>Get started</b>" in page and "<b>Playlist link</b>" in page and "*" not in shown
    assert page.count('<details class="help-item"') == 5
    assert '<a href="mailto:support@dopeiptv.org">support@dopeiptv.org</a>' in page
    assert 'href="/apple/privacy/"' in page and 'href="/apple/">' in page
    sv = _render(release, "apple-support", lang="sv", tmp=str(tmp_path))
    assert "<b>Kom igång</b>" in sv and 'dir="ltr"' in sv
    assert 'dir="rtl"' in _render(release, "apple-support", lang="ar", tmp=str(tmp_path))


def test_its_privacy_policy_keeps_its_own_address_in_the_language_picker(release, tmp_path):
    page = apple_part(_render_legal(release, tmp_path))
    assert 'href="/apple/privacy/?lang=sv"' in page
    # The Apple pages' own menu, this page marked in it.
    assert 'aria-current="page"' in re.search(r'class="navlink ap-mine" href="/apple/privacy/"[^>]*>', page).group(0)


def _render_legal(release, tmp_path, tips=""):
    args = ["jq", "-n", "-j", "-f", _f("render.jq"),
            "--arg", "page", "apple-privacy", "--arg", "lang", "en", "--arg", "year", "2026",
            "--arg", "sums", "", "--arg", "pics_v", "x", "--arg", "tips", tips,
            "--arg", "tip_url", "", "--arg", "tip_hint", "",
            "--argjson", "avail", '["en","sv","ar"]', "--argjson", "asset_urls", "{}",
            "--argjson", "screenshots", "[]", "--argjson", "help_mtime", "0",
            "--slurpfile", "site", _f("i18n.json"), "--slurpfile", "helpfile", _f("help.json"),
            "--slurpfile", "featfile", _f("features.json"), "--slurpfile", "fmt", _f("formats.json"),
            "--slurpfile", "legal", _f("legal.json"), "--slurpfile", "en", _f("lang", "en.json"),
            "--slurpfile", "tr", _f("lang", "en.json"), "--slurpfile", "rel", release,
            "--slurpfile", "dl", os.devnull, "--slurpfile", "spots", _f("spots.json"),
            "--rawfile", "tpl", _f("templates", "legal.html"),
            "--rawfile", "navtpl", _f("templates", "nav.html"),
            "--rawfile", "body", _f("legal", "en", "apple-privacy.html")]
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def test_the_apple_pages_ask_for_nothing(release, tmp_path):
    """With tips on, every page has the heart, Support us and the payment
    terms - but the Apple app's pages none of them for a visitor the app
    sent, nor the tip dialog's words anywhere on them: the app links to
    them, and Apple's rules keep an app from leading to a way to pay other
    than its own. Who came from the rest of the site sees the site's own
    header and footer there, with them (test_apple_nav.py)."""
    asks = ('href="/support/"', 'href="/payments/"', 'class="navheart"', 'id="tip-i18n"')
    home = _render(release, "index", tips="on")
    for word in asks:
        assert word in home, word
    pages = [_render(release, "apple", tips="on"), _render(release, "apple-support", tips="on"),
             _render_legal(release, tmp_path, tips="on")]
    for whole in pages:
        assert 'id="tip-i18n"' not in whole
        assert 'href="/support/"' in site_part(whole)
        page = apple_part(whole)
        assert "<footer>" in page
        for word in asks:
            assert word not in page, word
        # Its footer the Apple app's own (test_apple_nav.py).
        foot = page[page.index("<footer>"):]
        assert 'href="/apple/privacy/"' in foot and 'href="/apple/source/"' in foot
        assert 'href="/privacy/"' not in foot and 'href="/terms/"' not in foot


#: How each language writes "beta", as its texts about the Apple app do.
BETA = re.compile("beta|bêta|bèta|بيتا|بتا|تجريبي|بیٹا|בטא|बीटा|ベータ|베타|бета|бете|беті|เบต้า|测试版", re.I)
#: The texts that say the app is in beta, and what stands there in the store.
BETA_KEYS = ["apple_news_go", "apple_desc", "help_server_apple_a", "help_more_away_a",
             "help_more_server_a", "help_more_appletv_a"]
#: The Android app's, until that one is on Google Play (android.json).
ANDROID_BETA_KEYS = ["android_desc", "android_intro", "android_sec_p", "android_go", "android_srv_p"]
#: Marked the same way, for a part of the app being tested: no "beta" in it.
ANDROID_TESTED_KEYS = ["android_does_home"]


def test_the_texts_marks_are_whole_in_every_language():
    """[beta]...[/beta] goes when the app is in the store, [store] is the link
    that takes its place (render.jq beta_or_store): once each, only where they
    belong, and no word of the beta left outside them."""
    for f in sorted(os.listdir(_f("lang"))):
        words = json.load(open(_f("lang", f), encoding="utf-8"))
        for k, v in words.items():
            marked = isinstance(v, str) and ("[beta]" in v or "[/beta]" in v or "[store]" in v)
            assert marked == (k in BETA_KEYS + ANDROID_BETA_KEYS + ANDROID_TESTED_KEYS), (f, k)
        for k in BETA_KEYS + ANDROID_BETA_KEYS + ANDROID_TESTED_KEYS:
            v = words[k]
            assert (v.count("[beta]"), v.count("[/beta]")) == (1, 1), (f, k)
            assert v.index("[beta]") < v.index("[/beta]"), (f, k)
            assert v.count("[store]") == (k == "help_server_apple_a"), (f, k)
            assert k in ANDROID_TESTED_KEYS or BETA.search(v[v.index("[beta]"):v.index("[/beta]")][6:]), (f, k)
            rest = re.sub(r"\[beta\].*?\[/beta\]|\[store\]", "", v)
            assert 'href="/apple/"' not in rest, (f, k)
            assert rest.count("<") == rest.count(">") and rest.strip(), (f, k)


@pytest.mark.parametrize("lang", sorted(f[:-5] for f in os.listdir(os.path.join(SITE, "lang"))))
def test_every_page_goes_from_the_beta_to_the_store_by_itself(release, tmp_path, lang):
    store = "https://apps.apple.com/app/id1234567890"
    words = json.load(open(_f("lang", f"{lang}.json"), encoding="utf-8"))
    btn = words["apple_store_btn"].replace("&", "&amp;").replace("'", "&#039;")
    # The words that go, as each page may write them.
    parts = [re.search(r"\[beta\](.*?)\[/beta\]", words[k]).group(1).strip() for k in BETA_KEYS]
    parts += [_beta(words["apple_news_go"]), words["wl_join"]]
    before = after = ""
    for page in ("index", "apple", "apple-support", "help", "server", "features"):
        was = _render(release, page, lang, {"app_store": ""}, str(tmp_path))
        now = _render(release, page, lang, {"app_store": store, "app_id": "1234567890"}, str(tmp_path))
        # The Android app's section says its own beta on.
        was, now = (re.sub(r'<li id="android">.*?</li>', "", out, flags=re.S) for out in (was, now))
        # So do its button and its card on the home server's page.
        was, now = (re.sub(r'<div class="srvp-app"><h3>(?:(?!</h3>).)*Android</h3>.*?</div></div>|<a [^>]*href="/android/">.*?</a>',
                           "", out, flags=re.S) for out in (was, now))
        for out in (was, now):
            assert "[beta]" not in out and "[/beta]" not in out and "[store]" not in out, page
        for part in parts:
            for form in (part, part.replace("&", "&amp;").replace("'", "&#039;")):
                if re.search(r"[(（<]", form) or len(form) > 12:
                    assert form not in now, (page, form)
        before, after = before + was, after + now
        if page in ("index", "apple", "help"):
            assert store in now and store not in was, page
    assert f'<a href="{store}" rel="noopener">{btn}</a>' in after
    assert len(BETA.findall(before)) > len(BETA.findall(after))


def test_the_site_for_ai_says_what_the_settings_file_says():
    """public/llms.txt is written by hand: with the App Store address in
    apple.json its two lines about the beta and the waiting list are to go
    (the Android app's two: test_android_store.py)."""
    conf = json.load(open(_f("apple.json"), encoding="utf-8"))
    with open(os.path.join(ROOT, "public", "llms.txt"), encoding="utf-8") as fh:
        lines = [ln for ln in fh if re.match(r"- (\*\*|\[)iPhone, iPad and Apple TV", ln)]
    assert len(lines) == 2
    if conf["app_store"]:
        assert "beta" not in "".join(lines) and "waiting list" not in "".join(lines) and conf["app_store"] in lines[0]
    else:
        assert all("in beta" in ln and "waiting list" in ln for ln in lines)


def test_the_three_screens_stand_under_the_headline(release, tmp_path):
    """The headline's band shows the app on its three devices, their pictures
    files of this site, and each device's row says where it is used."""
    sv = json.load(open(_f("lang", "sv.json"), encoding="utf-8"))
    conf = json.load(open(_f("apple.json"), encoding="utf-8"))
    page = _render(release, "apple", "sv", conf, str(tmp_path))
    hero = re.search(r'<section class="ap-hero">.*?</section>', page, re.S).group(0)
    assert re.findall(r'class="ap-st (ap-st-\w+)"', hero) == ["ap-st-tv", "ap-st-ipad", "ap-st-phone"]
    pics = re.findall(r'<img src="(/apple/shots/[\w-]+\.webp)\?v=x"[^>]* alt="([^"]+)"', hero)
    assert len(pics) == 3 and all("%DEVICE%" not in alt for _, alt in pics)
    assert all(os.path.isfile(os.path.join(ROOT, "public", src.lstrip("/"))) for src, _ in pics)
    for name, key in (("Apple TV", "apple_tv_p"), ("iPad", "apple_ipad_p"), ("iPhone", "apple_iphone_p")):
        assert f'<h3 class="ap-group-h">{name} <span>{sv[key]}</span></h3>' in page


def test_the_app_syncs_and_says_what_reaches_us():
    # From 1.1: sync through dopeiptv.org (off until turned on) and Stalker portals.
    for f in sorted(os.listdir(os.path.join(SITE, "lang"))):
        with open(os.path.join(SITE, "lang", f), encoding="utf-8") as fh:
            words = json.load(fh)
        assert "Stalker" in words["apple_intro"] and "Stalker" in words["aps_step2"], f
        assert "2.0.4" in words["aps_a5"] and words["aps_a5"].count("*") == 10, f
        assert "dopeIPTV" in words["apple_does_icloud"], f
