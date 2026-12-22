"""The environment's no_proxy is kept from the in-app player
(core/net_bridge.keep_no_proxy_from_player): FFmpeg in libmpv reads it for
every connection even with the player's http-proxy set, so every host it
named - localhost, 127.0.0.1, a home name - was connected to past the
bridge, and an internet source's HLS segment there was never judged (an
outside review of 1.7.3). Only the C environment changes: the app's own
requests and system_proxy read exactly what they did. Each case runs in a
process of its own - the change is to a process's environment."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX alone: names have a case there")

_CHILD = r"""
import ctypes, json, os, subprocess
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from dopeiptv.core import net_bridge
import requests.utils
before = {
    "bypass": bool(requests.utils.should_bypass_proxies("http://127.0.0.1:5/x", None)),
    "bypass_name": bool(requests.utils.should_bypass_proxies("http://nas.lan/x", None)),
    "other": bool(requests.utils.should_bypass_proxies("http://provider.example/x", None)),
    "system": net_bridge.system_proxy("http://nas.lan/x"),
    "system_other": net_bridge.system_proxy("http://provider.example/x"),
}
import dopeiptv.media.players  # noqa: F401  - what loads libmpv
libc = ctypes.CDLL(None)
libc.getenv.restype = ctypes.c_char_p
after = {
    "bypass": bool(requests.utils.should_bypass_proxies("http://127.0.0.1:5/x", None)),
    "bypass_name": bool(requests.utils.should_bypass_proxies("http://nas.lan/x", None)),
    "other": bool(requests.utils.should_bypass_proxies("http://provider.example/x", None)),
    "system": net_bridge.system_proxy("http://nas.lan/x"),
    "system_other": net_bridge.system_proxy("http://provider.example/x"),
}
child = subprocess.run(["sh", "-c", 'echo "${no_proxy-unset}|${NO_PROXY-unset}"'],
                       capture_output=True, text=True).stdout.strip()
made = subprocess.run(["sh", "-c", 'echo "${no_proxy-unset}"'], env=dict(os.environ),
                      capture_output=True, text=True).stdout.strip()
print("RESULT" + json.dumps({
    "before": before, "after": after,
    "c_lower": (libc.getenv(b"no_proxy") or b"").decode(),
    "c_upper": (libc.getenv(b"NO_PROXY") or b"").decode(),
    "py_lower": os.environ.get("no_proxy"), "py_upper": os.environ.get("NO_PROXY"),
    "child": child, "made": made}))
"""


def _run(env_extra: dict[str, str]) -> dict:
    env = {k: v for k, v in os.environ.items()
           if k.lower() not in ("no_proxy", "http_proxy", "https_proxy", "all_proxy")}
    env.update(env_extra, http_proxy="http://10.9.9.9:3128", QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=str(ROOT), env=env,
                         capture_output=True, text=True, timeout=120)
    line = next((ln for ln in out.stdout.splitlines() if ln.startswith("RESULT")), None)
    assert line, out.stdout[-2000:] + out.stderr[-3000:]
    return json.loads(line[6:])


def test_libmpv_never_sees_it_and_the_apps_own_requests_read_it_as_before():
    got = _run({"no_proxy": "localhost,127.0.0.1,nas.lan", "NO_PROXY": "something.else"})
    assert got["c_lower"] == ""                               # what FFmpeg reads: gone
    assert got["after"] == got["before"]                      # requests, system_proxy: the same
    assert got["before"]["bypass"] and got["before"]["bypass_name"]
    assert not got["before"]["other"]
    assert got["before"]["system"] == "" and got["before"]["system_other"] == "http://10.9.9.9:3128"
    assert got["py_lower"] == "localhost,127.0.0.1,nas.lan"   # Python's own copy untouched
    assert got["py_upper"] == "something.else"
    # A program started with no environment of the app's gets the value
    # every reader but FFmpeg took, under the other name; one with the app's
    # own environment gets it as it was.
    assert got["c_upper"] == "localhost,127.0.0.1,nas.lan"
    assert got["child"] == "unset|localhost,127.0.0.1,nas.lan"
    assert got["made"] == "localhost,127.0.0.1,nas.lan"


def test_nothing_changes_without_it():
    got = _run({"NO_PROXY": "only.upper"})
    assert got["c_lower"] == "" and got["c_upper"] == "only.upper"
    assert got["after"] == got["before"] and got["child"] == "unset|only.upper"


_PLAYER = r"""
import http.server, os, socket, sys, threading, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
got, asked = [], []
victim = socket.socket(); victim.bind(("127.0.0.1", 0)); victim.listen(4)
def accept():
    while True:
        c, _ = victim.accept(); c.settimeout(3)
        try: got.append(c.recv(100).decode("latin-1"))
        except OSError: pass
        c.close()
threading.Thread(target=accept, daemon=True).start()
entry = f"http://127.0.0.1:{victim.getsockname()[1]}/admin?do=1"
class Proxy(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        asked.append(self.path)
        if "provider.example" not in self.path:
            self.send_error(502); return
        body = ("#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2,\n" + entry + "\n#EXT-X-ENDLIST\n").encode()
        self.send_response(200); self.send_header("Content-Type", "application/vnd.apple.mpegurl")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def log_message(self, *a): pass
srv = http.server.HTTPServer(("127.0.0.1", 0), Proxy)
threading.Thread(target=srv.serve_forever, daemon=True).start()
import locale
from dopeiptv.media import video_surface
if video_surface._libmpv is None:
    print("SKIP"); sys.exit(0)
locale.setlocale(locale.LC_NUMERIC, "C")
core = video_surface._create_core()
core["ao"] = "null"
core["http-proxy"] = f"http://127.0.0.1:{srv.server_port}/"
core.loadfile("http://provider.example/live/u/p/1.m3u8")
time.sleep(4)
print("RESULT", len(got), any("127.0.0.1" in a for a in asked))
core.terminate()
"""


@pytest.mark.parametrize("name", ["no_proxy", "NO_PROXY"])
def test_an_hls_segment_it_names_goes_through_the_players_proxy(name):
    """The review's own case: a list's segment on 127.0.0.1, no_proxy
    naming it - asked of the player's proxy (the bridge, which refuses it),
    never connected to directly. Under either name: libmpv 0.42's curl
    reader takes the upper-case one, which FFmpeg never did."""
    pytest.importorskip("PyQt6.QtWidgets")
    env = {k: v for k, v in os.environ.items()
           if k.lower() not in ("no_proxy", "http_proxy", "https_proxy", "all_proxy")}
    env.update({name: "localhost,127.0.0.1"}, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", _PLAYER], cwd=str(ROOT), env=env,
                         capture_output=True, text=True, timeout=120)
    if "SKIP" in out.stdout:
        pytest.skip("libmpv not available")
    line = next((ln for ln in out.stdout.splitlines() if ln.startswith("RESULT")), None)
    assert line, out.stdout[-2000:] + out.stderr[-3000:]
    _r, direct, proxied = line.split()
    assert direct == "0" and proxied == "True", line
