"""The Android app's hidden test page (public/android/test/): two languages
of one page, found by its address alone, and open.txt as the test app reads
it - one line, the last day."""
import datetime as dt
import os
import re
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HERE = os.path.join(ROOT, "public", "android", "test")


def _read(*names):
    with open(os.path.join(*names), encoding="utf-8") as f:
        return f.read()


def test_open_txt_is_one_day_and_the_pages_say_the_same():
    said = _read(HERE, "open.txt")
    assert re.fullmatch(r"\d{4}-\d\d-\d\d\n", said)
    day = dt.date.fromisoformat(said.strip())
    assert f"{day.day} January {day.year}" in _read(HERE, "index.html")
    assert f"{day.day} januari {day.year}" in _read(HERE, "sv", "index.html")


def test_both_languages_are_the_same_page_and_hold_nothing_a_csp_stops():
    pages = [_read(HERE, "index.html"), _read(HERE, "sv", "index.html")]
    tags = [re.findall(r"<(\w+)(?: class=\"([^\"]*)\")?", p) for p in pages]
    assert tags[0] == tags[1]
    for page in pages:
        assert '<meta name="robots" content="noindex,nofollow">' in page
        assert "<script" not in page and "<style" not in page and "style=" not in page
        for apk in ("dopeiptv-test-tv.apk", "dopeiptv-test-phone.apk"):
            assert f'href="/android/test/{apk}"' in page
        for where in re.findall(r'(?:href|src)="([^"]+)"', page):
            assert where.startswith("/"), where


def test_nothing_on_the_site_points_there():
    out = subprocess.run(["git", "grep", "-l", "android/test", "--", "site", "public", "sync-releases.sh"],
                         cwd=ROOT, capture_output=True, text=True).stdout.split()
    assert all(f.startswith("public/android/test/") for f in out), out
    kept = subprocess.run(["git", "ls-files", "public/android"], cwd=ROOT, capture_output=True, text=True).stdout
    assert ".apk" not in kept


def test_every_picture_the_android_page_names_is_there():
    # site/android.json names files under public/android/shots/: a missing one
    # is a broken picture on the page, one too many is sent for nothing.
    import json
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
    with open(os.path.join(root, "site", "android.json"), encoding="utf-8") as fh:
        conf = json.load(fh)
    named = {shot[side] for shots in [*conf["shots"].values(), conf["front"].values()]
             for shot in shots for side in ("light", "dark") if side in shot}
    folder = os.path.join(root, "public", "android", "shots")
    assert named == {"/android/shots/" + name for name in os.listdir(folder)}
