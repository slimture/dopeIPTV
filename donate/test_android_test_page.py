"""What is left of the Android app's test build (public/android/test/): open.txt,
which the test apps already installed read - one line, the last day. Without it
they close; it goes when the maintainer says so. And the Android page's pictures."""
import datetime as dt
import os
import re
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HERE = os.path.join(ROOT, "public", "android", "test")


def _read(*names):
    with open(os.path.join(*names), encoding="utf-8") as f:
        return f.read()


def test_open_txt_is_one_day_and_alone():
    said = _read(HERE, "open.txt")
    assert re.fullmatch(r"\d{4}-\d\d-\d\d\n", said)
    dt.date.fromisoformat(said.strip())
    kept = subprocess.run(["git", "ls-files", "public/android/test"], cwd=ROOT, capture_output=True, text=True).stdout
    assert kept.split() == ["public/android/test/open.txt"]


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
