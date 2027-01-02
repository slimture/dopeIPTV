"""tools/epg_check.py, started as a person starts it."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from PyQt6.QtCore import QSettings

from dopeiptv.core.stores import PlaylistStore

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.skipif(sys.platform != "linux", reason="the settings are a file of their own on Linux alone")
def test_the_guide_check_says_its_verdict_into_a_pipe(tmp_path):
    now = time.time()
    t = [time.strftime("%Y%m%d%H%M%S +0000", time.gmtime(now + s)) for s in (-3600, 90000)]
    guide = (f'<tv><channel id="a"><display-name>A</display-name></channel><programme channel="a" '
             f'start="{t[0]}" stop="{t[1]}"><title>News</title></programme></tv>').encode()

    class Guide(BaseHTTPRequestHandler):
        def do_GET(self):                             # noqa: N802 - its name
            self.send_response(200)
            self.send_header("Content-Length", str(len(guide)))
            self.end_headers()
            self.wfile.write(guide)

        def log_message(self, *_a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Guide)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        s = QSettings(str(tmp_path / "dopeiptv" / "dopeiptv.conf"), QSettings.Format.IniFormat)
        PlaylistStore(s).add({"name": "Home", "kind": "m3u", "server": base + "/list.m3u",
                              "epg_url": base + "/guide.xml"})
        s.sync()
        env = dict(os.environ, HOME=str(tmp_path), XDG_CONFIG_HOME=str(tmp_path),
                   XDG_CACHE_HOME=str(tmp_path / "cache"), XDG_DATA_HOME=str(tmp_path / "data"))
        env.pop("PYTHONUNBUFFERED", None)             # as in a person's own terminal
        done = subprocess.run([sys.executable, str(ROOT / "tools" / "epg_check.py")], env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60, check=False)
    finally:
        srv.shutdown()
        srv.server_close()
    assert done.returncode == 0, done.stderr
    assert "Verdict: the provider's guide is" in done.stdout, done.stdout + done.stderr
