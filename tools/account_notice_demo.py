#!/usr/bin/env python3
"""See the "your account seems to be playing on another device" message
(ui/mw_account_use.py) come up by itself in the real window: a pretend
provider on this computer whose account allows one stream, and another
device that wants it. Nothing leaves this computer.

    python tools/account_notice_demo.py film.mp4 [--case cut|refused|free]
        [--lang sv] [--theme light] [--full] [--popout] [--tv] [--shot out.png]

refused: the other device holds it, and the provider says no - the card.
cut: each takes it from the other, over and over - the strip while the
picture runs. free: nobody else, and nothing is said.

--shot saves the screen of a headless weston started with --debug; --report N
prints what was seen for N seconds, as JSON (tests/test_account_real.py).
Settings and caches go to a folder of the demo's own."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("film")
ap.add_argument("--case", choices=("cut", "refused", "free"), default="refused")
ap.add_argument("--lang", default="en")
ap.add_argument("--theme", default="graphite")
ap.add_argument("--full", action="store_true")
ap.add_argument("--popout", action="store_true")
ap.add_argument("--tv", action="store_true")
ap.add_argument("--size", default="1440x880")
ap.add_argument("--shot")
ap.add_argument("--report", type=float)
args = ap.parse_args()
tmp = tempfile.mkdtemp(prefix="account-notice-")
os.environ.update({f"XDG_{k}_HOME": f"{tmp}/{k.lower()}" for k in ("CONFIG", "CACHE", "DATA")})
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

#: The provider has the stream cut this long after it began ("cut").
TURN_S = 9.0


class Panel(ThreadingHTTPServer):
    daemon_threads = True
    lock = threading.Lock()
    now = peak = opened = asked = 0


class Handler(BaseHTTPRequestHandler):
    server: Panel

    def log_message(self, *a) -> None:
        pass

    def say(self, what) -> None:
        body = json.dumps(what).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:                         # noqa: N802 - its name
        s = self.server
        if "player_api" in self.path:
            action = self.path.partition("action=")[2].partition("&")[0]
            if not action:
                with s.lock:
                    s.asked += 1
                    used = max(s.now, 0 if args.case == "free" else 1)
                self.say({"user_info": {"auth": 1, "status": "Active", "exp_date": None,
                                        "active_cons": str(used), "max_connections": "1"},
                          "server_info": {}})
            elif action == "get_live_categories":
                self.say([{"category_id": "1", "category_name": "Nature"}])
            elif action == "get_live_streams":
                self.say([{"num": n, "stream_id": n, "name": f"Nature {word}", "category_id": "1"}
                          for n, word in enumerate(("One", "Two", "Three"), 1)])
            else:
                self.say([])
            return
        if not self.path.startswith("/live/") or args.case == "refused":
            self.send_error(403)
            return
        with s.lock:
            s.now, s.opened = s.now + 1, s.opened + 1
            s.peak = max(s.peak, s.now)
        feed = subprocess.Popen(
            ["ffmpeg", "-v", "error", "-stream_loop", "-1", "-readrate", "1",
             "-readrate_initial_burst", "4", "-i", args.film, "-c", "copy", "-f", "mpegts", "-"],
            stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
        assert feed.stdout is not None
        until = time.monotonic() + (TURN_S if args.case == "cut" else 1e6)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t")
            self.end_headers()
            while time.monotonic() < until:
                data = feed.stdout.read(18800)
                if not data:
                    break
                self.wfile.write(data)
        except OSError:
            pass
        finally:
            feed.kill()
            feed.wait()
            with s.lock:
                s.now -= 1


panel = Panel(("127.0.0.1", 0), Handler)
threading.Thread(target=panel.serve_forever, daemon=True).start()

from PyQt6.QtCore import QSettings  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tmp)
app = QApplication(sys.argv[:1])

from dopeiptv import i18n  # noqa: E402
from dopeiptv.core.log import configure_logging  # noqa: E402
from dopeiptv.core.stores import PlaylistStore  # noqa: E402
from dopeiptv.media.players import numeric_c  # noqa: E402
from dopeiptv.providers.client import make_client  # noqa: E402
from dopeiptv.ui import main_window as mw  # noqa: E402
from dopeiptv.ui.theme import apply_theme, build_style  # noqa: E402


def spin(secs: float, until=None) -> bool:
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if until is not None and until():
            return True
        app.processEvents()
        time.sleep(0.005)
    return False


numeric_c()
configure_logging()
s = QSettings(f"{tmp}/s.ini", QSettings.Format.IniFormat)
for key, value in (("theme", args.theme), ("language", args.lang), ("check_updates", "false"),
                   ("donate_ask", "false")):
    s.setValue(key, value)
i18n.set_language(args.lang)
apply_theme(s)
app.setStyleSheet(build_style())
store = PlaylistStore(s)
source = store.add({"name": "Nature", "server": f"http://127.0.0.1:{panel.server_address[1]}",
                    "username": "me", "password": "secret-word"})
client = make_client(source)
answer = client.authenticate()
win = mw.MainWindow(client, s, store)
win._expiry_check(source, answer)       # as the app's start does (app.py)
win.resize(*(int(n) for n in args.size.split("x")))
win.show()
spin(2)
if args.tv:
    win.enter_tv_mode()
    spin(2)
row = client.live_streams()[0]
asked = panel.asked
if win.player is not None and args.shot:
    win.player.show()
win.play_live_channel(row)
if args.shot:                   # software GL draws mpv's better scalers black
    core = win.player.video.mpv
    for key in ("scale", "dscale", "cscale"):
        core[key] = "bilinear"
    for key in ("dither-depth", "correct-downscaling", "linear-downscaling", "sigmoid-upscaling"):
        core[key] = "no"


def shown():
    return win.player._an


if args.report:
    seen: list[str] = []
    began, first = time.monotonic(), None
    while time.monotonic() - began < args.report:
        spin(0.2)
        form = shown().form if shown() is not None else ""
        if form and first is None:
            first = round(time.monotonic() - began, 1)
        if form and (not seen or seen[-1] != form):
            seen.append(form)
    print("RESULT" + json.dumps({
        "seen": seen, "first": first, "peak": panel.peak, "opened": panel.opened,
        "asked": panel.asked - asked, "sentence": not win.stream_error.isHidden()}), flush=True)
    os._exit(0)
if not args.shot:
    sys.exit(app.exec())
came = spin(60, lambda: shown() is not None)
if args.case == "cut":
    spin(20, lambda: shown() is not None and shown().form == "strip")
if args.popout:
    win._toggle_popout()
    spin(2)
if args.full:
    win._toggle_player_fullscreen()
    spin(2)
    win.player._show_overlay()
spin(2)
note = shown()
print("came", came, note and (note.form, note.geometry()), app.platformName(), flush=True)
shot = subprocess.Popen(["weston-screenshooter"], cwd=tmp)
spin(20, lambda: shot.poll() is not None)
made = sorted(Path(tmp).glob("*.png"))
if made:
    Path(args.shot).write_bytes(made[-1].read_bytes())
os._exit(0 if made else 1)
