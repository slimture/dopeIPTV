"""The "your account seems to be playing on another device" message, for
real: tools/account_notice_demo.py's provider (one stream allowed, and
another device that wants it) and the window with its picture on a Wayland
desktop. It comes by itself, the provider never has two streams of ours, and
the account is asked at most once a minute."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys

import pytest

from tests.test_fullscreen_wayland import ROOT, compositor, desktop  # noqa: F401 - the fixture

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux") or not compositor() or not shutil.which("ffmpeg"),
    reason="weston (or mutter) and ffmpeg are needed")


@pytest.fixture(scope="module")
def film(tmp_path_factory):
    made = tmp_path_factory.mktemp("film") / "film.ts"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc=size=320x180:rate=25:duration=20", "-c:v", "mpeg2video", "-b:v",
                    "400k", "-g", "25", "-f", "mpegts", str(made)], check=True, timeout=60)
    return made


def seen(desktop, film, case, secs):  # noqa: F811
    got = subprocess.run([sys.executable, str(ROOT / "tools" / "account_notice_demo.py"), str(film),
                          "--case", case, "--report", str(secs)],
                         env=desktop, cwd=ROOT, capture_output=True, text=True, timeout=110)
    line = [x for x in got.stdout.splitlines() if x.startswith("RESULT")]
    assert line, got.stdout[-1500:] + got.stderr[-3000:]
    return json.loads(line[0][6:])


def test_a_stream_the_other_device_keeps_taking(desktop, film):  # noqa: F811
    got = seen(desktop, film, "cut", 30)
    assert "strip" in got["seen"], got
    assert got["peak"] == 1 and got["opened"] >= 2, got
    assert got["asked"] == 1, got


def test_a_channel_refused_from_the_start(desktop, film):  # noqa: F811
    got = seen(desktop, film, "refused", 15)
    assert got["seen"] == ["card"] and not got["sentence"], got
    assert got["peak"] == 0 and got["asked"] >= 1, got


def test_nobody_else_and_nothing_said(desktop, film):  # noqa: F811
    got = seen(desktop, film, "free", 15)
    assert got["seen"] == [] and got["peak"] == 1 and got["asked"] == 0, got
