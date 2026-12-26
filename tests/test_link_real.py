"""A computer watching through the home server, for real: a provider that
counts its connections, a home server and the window with its picture on a
Wayland desktop (tests/link_rig). Whatever happens to the server, the channel
asked for last plays - and the provider never has two connections at once."""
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
def clips(tmp_path_factory):
    folder = tmp_path_factory.mktemp("clips")
    for n in (1, 2, 3):
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        f"testsrc=size=320x180:rate=25:duration=20,hue=h={n * 90}", "-c:v",
                        "mpeg2video", "-b:v", "400k", "-g", "25", "-f", "mpegts",
                        str(folder / f"ch{n}.ts")], check=True, timeout=60)
    return folder


@pytest.fixture(scope="module")
def scenes(desktop, clips, tmp_path_factory):  # noqa: F811
    """Every run at once: each has its own provider, server and window."""
    runs = {}
    for name in ("zap", "frozen", "dead", "late", "elsewhere"):
        home = tmp_path_factory.mktemp(name)
        runs[name] = subprocess.Popen(
            [sys.executable, str(ROOT / "tests" / "link_rig" / "client.py"), str(clips), name],
            env={**desktop, "HOME": str(home)}, cwd=ROOT, stdout=subprocess.PIPE,
            stderr=open(home / "err", "wb"), text=True)
        runs[name].err = home / "err"
    got = {}
    for name, p in runs.items():
        try:
            out, _ = p.communicate(timeout=150)
        except subprocess.TimeoutExpired:
            p.kill()
            out, _ = p.communicate()
        found = [json.loads(x) for x in out.splitlines() if x.startswith('{"scene"')]
        got[name] = {x["scene"]: x for x in found}
        got[name]["err"] = p.err.read_text(errors="replace")[-3000:]
    return got


@pytest.mark.parametrize("run, scene, key, who", [
    ("zap", "first", 1, "server"), ("zap", "one", 2, "server"),
    ("zap", "quick", 3, "server"), ("zap", "dropped", 3, "server"),
    ("frozen", "frozen", 3, "server"),
    ("dead", "killed", 1, "client"), ("dead", "without", 3, "client"),
    ("late", "late", 1, "client"),
])
def test_the_channel_asked_for_last_plays_on_one_connection(scenes, run, scene, key, who):
    got = scenes[run].get(scene)
    assert got, scenes[run]["err"]
    assert got["plays"] and got["key"] == key, got
    assert got["peak"] <= 1, got["log"]
    assert got["now"] == [[who, key]], got


def test_an_address_that_refuses_is_no_server_gone_and_opens_nothing_beside_it(scenes):
    """The pairing's own address refuses - another device's by now - and the
    server, alive at another address, gives no answer while another channel
    is asked for: it still holds the first, and the window opens no
    connection of its own beside it."""
    got = scenes["elsewhere"].get("elsewhere")
    assert got, scenes["elsewhere"]["err"]
    assert got["peak"] <= 1 and got["now"] == [["server", 1]], got
