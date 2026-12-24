"""Server mode in the window: off by default and nothing on the player then;
on (with Nerd) it listens, hands the player its hook, says how it stands in
Nerd > Diagnostics and on its Settings line, gives way to the app's own use
and stops cleanly - in a child process, offscreen, with settings of its own."""
from __future__ import annotations

import os
import subprocess
import sys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""
import json, os, socket, tempfile, time, urllib.error, urllib.request
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])
tmp = tempfile.mkdtemp()
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tmp)
s = QSettings(os.path.join(tmp, "s.ini"), QSettings.Format.IniFormat)
from dopeiptv.core.stores import PlaylistStore
from dopeiptv.providers.client import DemoClient
from dopeiptv.ui.main_window import MainWindow

w = MainWindow(DemoClient(), s, PlaylistStore(s))
p = w.player
hooked = callable(getattr(p, "dvr_pool_for_server", None))

# Off by default: nothing runs, nothing is on the player.
w._server_apply()
assert w._home is None and getattr(p, "live_hook", None) is None
assert not w._server_state()["running"]

sock = socket.socket()
sock.bind(("127.0.0.1", 0))
port = sock.getsockname()[1]
sock.close()
sock = socket.socket()
sock.bind(("127.0.0.1", 0))
api_port = sock.getsockname()[1]
sock.close()
for k, v in (("nerd_enabled", "true"), ("nerd_server", "true"), ("nerd_server_port", str(port)),
             ("nerd_server_api_port", str(api_port))):
    s.setValue(k, v)
st = w._server_apply()
assert st["running"] and st["port"] == port, st
# Its API beside it (decision 5): the same code, on while server mode is.
api = w._home.api
try:
    import cryptography  # noqa: F401 - a machine without it runs no API
    has_crypto = True
except Exception:
    has_crypto = False
if has_crypto:
    assert api is not None and api.running and api.port == api_port, api
    local = os.path.join(api.folder, "local.json")
    assert os.path.dirname(api.folder) == tmp and os.path.exists(local)
if hooked:
    # The window's one hook (ui/mw_home_watch.py): server mode's, while it is
    # on, and the home server's for a play made ready through it.
    assert p.live_hook == w._live_hook_any
    assert p._dvr_pool is not None and p._dvr_pool is w._home_host.kept_pool
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def fetch(url):
    # A request from another device, while the window's thread runs: the
    # server asks the window for the page on that thread.
    import threading, time
    got = {}

    def run():
        try:
            r = opener.open(url, timeout=10)
            got["r"] = (r.status, dict(r.headers), r.read())
        except Exception as e:
            got["e"] = e
    t = threading.Thread(target=run)
    t.start()
    end = time.monotonic() + 15
    while t.is_alive() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    if "e" in got:
        raise got["e"]
    return got["r"]


status, _h, body = fetch(f"http://127.0.0.1:{port}/discover.json")
assert json.loads(body)["FriendlyName"] == "dopeIPTV"
# Its page opens with no secret in its address: the browser asks, the
# window asks the person - "Allow the browser that shows 7K3F?" - and only
# then that browser has a session. The admin token never on a command line,
# nor in what devices are given.
admin = str(s.value("nerd_server_admin_token"))
opened, asked = [], []
import dopeiptv.core.xdg as xdg
import dopeiptv.ui.message_box as message_box
xdg.open_url = lambda url: opened.append(url) or True
message_box.confirm = lambda parent, title, text, **kw: asked.append((title, kw)) or True
assert w._server_open_page()
assert opened == [f"http://127.0.0.1:{port}/"], opened
assert admin not in json.dumps(st["addresses"]) and "page" not in st["addresses"]
status, headers, page = fetch(opened[0])
assert status == 200 and "script-src" in headers["Content-Security-Policy"]
assert admin.encode() not in page
req = urllib.request.Request(f"http://127.0.0.1:{port}/api/page/ask", data=b"{}",
                             headers={"Content-Type": "application/json"}, method="POST")
status, _h, body = fetch(req)
got = json.loads(body)
end = time.monotonic() + 5
while not asked and time.monotonic() < end:
    app.processEvents()
    time.sleep(0.01)
from dopeiptv.i18n import tr
assert asked and asked[0][0] == tr("srv_allow_title", code=got["code"]), asked
assert asked[0][1]["default_yes"] is False and asked[0][1]["no"] == tr("srv_deny")
req = urllib.request.Request(f"http://127.0.0.1:{port}/api/page/wait",
                             headers={"X-Dopeiptv-Request": got["request"]})
status, headers, body = fetch(req)
got = json.loads(body)
assert got["state"] == "allowed" and len(got["session"]) == 43 and "Set-Cookie" not in headers
status, _h, body = fetch(urllib.request.Request(f"http://127.0.0.1:{port}/api/settings",
                                                headers={"X-Dopeiptv-Session": got["session"]}))
assert json.loads(body)["port"] == port
status, _h, body = fetch(f"http://127.0.0.1:{port}/api/settings?token=" + str(s.value("nerd_server_admin_token")))
assert json.loads(body)["port"] == port
# The playlist's token, which every TV and player holds, opens no settings.
try:
    fetch(f"http://127.0.0.1:{port}/api/settings?token=" + str(s.value("nerd_server_token")))
    raise AssertionError("the playlist's token opened the settings")
except urllib.error.HTTPError as e:
    assert e.code == 401, e.code
assert s.value("nerd_server_admin_token") != s.value("nerd_server_token")
lines = w._in_use_lines(ask=False)
assert any("dopeIPTV" in text for _kind, text in lines), lines
w._server_make_room()                       # nothing to let go: no error
from dopeiptv.services.home_server import check_server
ck = check_server(st["on"], st["running"], st["port"], st["error"], st["status"], st["addresses"])
assert ck.state == "ok", ck
assert s.value("nerd_server_token") and len(str(s.value("nerd_server_device_id"))) == 8

# Nerd off: the server stays - its switch is Settings > Home server's
# since 1.7.4, Nerd's no longer.
s.setValue("nerd_enabled", "false")
w._server_apply()
assert w._home is not None
# Its switch off: the server goes, and the player's hook with it.
s.setValue("nerd_server", "false")
w._server_apply()
assert w._home is None and getattr(p, "live_hook", None) is None
s.setValue("nerd_server", "true")
w._server_apply()                           # once the one turned off has let its port go
until = time.monotonic() + 30
while w._home is None and time.monotonic() < until:
    app.processEvents()
    time.sleep(0.01)
assert w._home is not None
api = w._home.api
w._server_stop(wait=True)
assert getattr(p, "live_hook", None) is None
if has_crypto:
    assert not api.running and not os.path.exists(os.path.join(api.folder, "local.json"))
print("OK")
"""


def test_server_mode_in_the_window():
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", _CHILD], cwd=_REPO_ROOT, env=env,
                         capture_output=True, text=True, timeout=240)
    assert "OK" in out.stdout, out.stdout[-3000:] + out.stderr[-5000:]
