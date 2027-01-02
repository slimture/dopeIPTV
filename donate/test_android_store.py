"""The day the Android app is on Google Play: its address in
site/android.json (play_store) is all it takes, as app_store is for the Apple
app (test_apple.py). Every place that says it is in beta says so no more and
leads to the store, in every language; only an address on Google Play is
taken; public/llms.txt, written by hand, is checked against the file."""
import json
import os
import re
import shutil
import subprocess

import pytest

import test_apple
from test_apple import ANDROID_BETA_KEYS, ANDROID_TESTED_KEYS, BETA, ROOT, SITE, release  # noqa: F401 - the fixture

STORE = "https://play.google.com/store/apps/details?id=org.example"
BETA_SHOWN = [k for k in ANDROID_BETA_KEYS if k not in ("android_go", "android_srv_p")] + ANDROID_TESTED_KEYS


def _render(release, tmp_path, page, lang="en", store=""):  # noqa: F811
    """A page as sync-releases.sh renders it, android.json with *store*."""
    with open(os.path.join(SITE, "android.json"), encoding="utf-8") as fh:
        conf = dict(json.load(fh), play_store=store)
    path = tmp_path / "android.json"
    path.write_text(json.dumps(conf), encoding="utf-8")
    run = subprocess.run

    def with_android(args, **kw):
        return run([*args, "--slurpfile", "android", str(path)], **kw)

    with pytest.MonkeyPatch.context() as m:
        m.setattr(test_apple.subprocess, "run", with_android)
        return test_apple._render(release, page, lang)


def _words(lang):
    with open(os.path.join(SITE, "lang", f"{lang}.json"), encoding="utf-8") as fh:
        return json.load(fh)


def _h(text):
    return text.replace("&", "&amp;").replace("'", "&#039;")


def _beta_in(text):
    # Hebrew's "on a tablet" holds the letters of its "beta".
    return BETA.search(text.replace("טאבלט", ""))


def _section(front):
    """The Android app's part of the front page: a section of its own, or its
    row in the apps' one, after the Apple app's (which says its own beta on)."""
    own = re.search(r'<section id="android".*?</section>', front, re.S)
    if own:
        return own.group(0)
    apps = re.search(r'<section id="apps".*?</section>', front, re.S).group(0)
    rows = apps.split("<h3")
    assert len(rows) == 3
    return rows[2]


def _main(page):
    return re.sub(r"<!--.*?-->", "", page[page.index("<main"):page.index("</main>")], flags=re.S)


@pytest.mark.skipif(shutil.which("jq") is None, reason="no jq")
@pytest.mark.parametrize("lang", sorted(f[:-5] for f in os.listdir(os.path.join(SITE, "lang"))))
def test_every_page_goes_from_the_beta_to_the_store_by_itself(release, tmp_path, lang):  # noqa: F811
    words = _words(lang)
    sec, page = (_section(_render(release, tmp_path, "index", lang)), _render(release, tmp_path, "android", lang))
    assert 'href="/android/"' in sec and STORE not in sec + page
    assert 'id="waitlist"' in page and 'href="#waitlist"' in page
    now_sec, now = (_section(_render(release, tmp_path, "index", lang, STORE)),
                    _render(release, tmp_path, "android", lang, STORE))
    btn = f'href="{STORE}" rel="noopener">{_h(words["android_play_btn"])}</a>'
    assert now_sec.count(btn) == 1 and now.count(btn) == 2      # under the headline and at the end
    assert "waitlist" not in _main(now)
    assert _h(words["wl_join"]) not in now + now_sec
    for k in BETA_SHOWN:
        said = _h(re.search(r"\[beta\](.*?)\[/beta\]", words[k]).group(1))
        rest = _h(re.sub(r"\[beta\].*?\[/beta\]", "", words[k]))
        if k != "android_sec_p" or said in sec:     # its words where the app has a section of its own
            assert said in page + sec and rest in now + now_sec, k
        assert said not in now + now_sec, k
    for out in (sec, page, now_sec, now):
        assert "[beta]" not in out and "[/beta]" not in out
    # No word of a beta left, but in the menu's and the footer's own rows.
    assert _beta_in(sec) and not _beta_in(now_sec)
    assert not _beta_in(re.sub(r"<[^>]*>", " ", _main(now)))


@pytest.mark.skipif(shutil.which("jq") is None, reason="no jq")
@pytest.mark.parametrize("bad", ["javascript:alert(1)", "http://play.google.com/store/apps/details?id=x",
                                 "https://play.google.com.evil.example/store/apps/details?id=x",
                                 "https://play.google.com/store/apps/dev?id=x",
                                 'https://play.google.com/store/apps/details?id=x"><script>', 42])
def test_only_an_address_on_google_play_is_taken(release, tmp_path, bad):  # noqa: F811
    page = _render(release, tmp_path, "android", store=bad)
    assert 'id="waitlist"' in page
    assert "javascript:" not in page and "<script>" not in page and "evil" not in page


def test_the_site_for_ai_says_what_the_settings_file_says():
    """public/llms.txt is written by hand: with the address on Google Play in
    android.json its two lines about the beta and the waiting list are to go."""
    with open(os.path.join(SITE, "android.json"), encoding="utf-8") as fh:
        store = json.load(fh)["play_store"]
    with open(os.path.join(ROOT, "public", "llms.txt"), encoding="utf-8") as fh:
        lines = [ln for ln in fh if re.match(r"- (\*\*|\[)Android\b", ln)]
    assert len(lines) == 2
    if store:
        assert "beta" not in "".join(lines) and "waiting list" not in "".join(lines) and store in lines[0]
    else:
        assert all("in beta" in ln and "waiting list" in ln for ln in lines)
