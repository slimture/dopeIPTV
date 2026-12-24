"""``dopeiptv --server --demo`` as it runs on a Mac (core/app_folders,
core/demo_folder): the real server in a process of its own under a fake
macOS - sys.platform "darwin", Qt's folders in a fake ~/Library, Qt's
native settings in ~/Library/Preferences where no folder can be given to
them, as a Mac's are - and the same under Linux. A fresh folder and one
kept with the API: a request served, ``dopeiptvctl status`` for the kept
one, stopped; this computer's own home and the temporary folder empty
after, its log file in the demo's folder. Against the code before
core/app_folders (core/demo_folder.available forced on) the Mac's runs
fail: the main settings, the log file land in ~/Library."""
from __future__ import annotations

import functools
import json
import os
import random
import re
import site
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from dopeiptv.core import demo_folder

ROOT = Path(__file__).resolve().parent.parent
SYSTEMS = ["darwin", "linux"]

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"),
                                reason="the fake macOS is made on Linux")

#: Runs dopeiptv.py as on *system* (AS_SYSTEM_NO_QTNETWORK in its environment:
#: as where Qt's network library cannot load, issue #36): for "darwin" what reads sys.platform as
#: it is imported loaded first as it is here, Qt's native settings and
#: standard folders put in a fake ~/Library as on a Mac (a native setPath
#: then left unheeded, as macOS's NSUserDefaults heed none), then
#: sys.platform made "darwin". What it left: a marker outside the home.
AS_SYSTEM = r'''
import json, os, runpy, sys
system, home, root, marker = sys.argv[1:5]
args = sys.argv[5:]
if os.environ.pop("AS_SYSTEM_NO_QTNETWORK", ""):
    sys.modules["PyQt6.QtNetwork"] = None   # as where Qt's network library cannot load
if system == "darwin":
    import asyncio, concurrent.futures, ctypes, ctypes.util, email.utils, getpass  # noqa
    import hashlib, hmac, http.client, http.server, importlib.metadata, locale  # noqa
    import logging.handlers, mimetypes, multiprocessing, platform, secrets, select  # noqa
    import selectors, shutil, signal, socket, socketserver, ssl, subprocess  # noqa
    import sysconfig, tempfile, threading, urllib.parse, urllib.request, uuid  # noqa
    import webbrowser, zipfile  # noqa
    try:
        import cryptography.hazmat.primitives.asymmetric.ec  # noqa
        import cryptography.hazmat.primitives.serialization  # noqa
        import cryptography.x509  # noqa
    except ImportError:
        pass
    from PyQt6.QtCore import QCoreApplication, QSettings, QStandardPaths
    lib = os.path.join(home, "Library")
    native, user = QSettings.Format.NativeFormat, QSettings.Scope.UserScope
    QSettings.setPath(native, user, os.path.join(lib, "Preferences"))
    real_set_path = QSettings.setPath

    def set_path(fmt, scope, path):
        if fmt != native:
            real_set_path(fmt, scope, path)

    QSettings.setPath = staticmethod(set_path)
    L = QStandardPaths.StandardLocation

    def writable(loc):
        own = [n for n in (QCoreApplication.organizationName(),
                           QCoreApplication.applicationName()) if n]
        table = {"HomeLocation": [home], "DesktopLocation": [home, "Desktop"],
                 "DocumentsLocation": [home, "Documents"], "MusicLocation": [home, "Music"],
                 "MoviesLocation": [home, "Movies"], "PicturesLocation": [home, "Pictures"],
                 "DownloadLocation": [home, "Downloads"],
                 "ApplicationsLocation": [home, "Applications"],
                 "FontsLocation": [lib, "Fonts"],
                 "TempLocation": [os.environ.get("TMPDIR") or "/tmp"],
                 "CacheLocation": [lib, "Caches"] + own,
                 "GenericCacheLocation": [lib, "Caches"],
                 "AppDataLocation": [lib, "Application Support"] + own,
                 "AppLocalDataLocation": [lib, "Application Support"] + own,
                 "GenericDataLocation": [lib, "Application Support"],
                 "RuntimeLocation": [lib, "Application Support"],
                 "ConfigLocation": [lib, "Preferences"],
                 "GenericConfigLocation": [lib, "Preferences"],
                 "AppConfigLocation": [lib, "Preferences"] + own,
                 "GenericStateLocation": [lib, "Preferences"],
                 "AppStateLocation": [lib, "Preferences"] + own}
        name = next((n for n in table if getattr(L, n, None) == loc), "HomeLocation")
        return os.path.join(*table[name])

    QStandardPaths.writableLocation = staticmethod(writable)
    QStandardPaths.standardLocations = staticmethod(lambda loc: [writable(loc)])
    sys.platform = "darwin"


def left():
    with open(marker, "w", encoding="utf-8") as f:
        json.dump({"platform": sys.platform,
                   "qtnetwork": sys.modules.get("PyQt6.QtNetwork") is not None}, f)


import atexit  # noqa: E402
atexit.register(left)
sys.argv = [os.path.join(root, "dopeiptv.py")] + args
runpy.run_path(sys.argv[0], run_name="__main__")
'''


@functools.cache
def _qt_network_loads() -> bool:
    """Whether Qt's network library loads here (issue #36: not without
    Kerberos' GSSAPI library)."""
    try:
        import PyQt6.QtNetwork  # noqa: F401
    except Exception:  # noqa: BLE001 - any failure to load is the same answer
        return False
    return True


def _free_port() -> int:
    """A port free now, below those the system hands out by itself: one of
    those was another test's before the server started here listened on it."""
    while True:
        port = random.randrange(20000, 32000)
        with socket.socket() as s:
            try:
                s.bind(("0.0.0.0", port))
            except OSError:
                continue
            return port


class Run:
    """One system's fake home, temporary folder and the command that runs
    dopeiptv.py there."""

    def __init__(self, tmp_path: Path, system: str, qt_network: bool = True) -> None:
        self.system = system
        self.home = tmp_path / "home"
        self.tmp = tmp_path / "tmp"
        out = tmp_path / "run"
        for d in (self.home, self.tmp, out):
            d.mkdir(exist_ok=True)
        self.marker = out / "left.json"
        script = out / "as_system.py"
        script.write_text(AS_SYSTEM, encoding="utf-8")
        self.head = [sys.executable, str(script), system, str(self.home), str(ROOT),
                     str(self.marker)]
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("XDG_", "DOPEIPTV_", "QT_"))}
        # The packages of this user's own site stay found with another HOME.
        env.update(PYTHONUSERBASE=site.getuserbase(), HOME=str(self.home),
                   TMPDIR=str(self.tmp), QT_QPA_PLATFORM="offscreen", PYTHONPATH=str(ROOT))
        if system == "linux":
            env.update(XDG_CONFIG_HOME=str(self.home / ".config"),
                       XDG_CACHE_HOME=str(self.home / ".cache"),
                       XDG_DATA_HOME=str(self.home / ".local" / "share"),
                       XDG_STATE_HOME=str(self.home / ".local" / "state"))
        if not qt_network:
            env["AS_SYSTEM_NO_QTNETWORK"] = "1"
        self.qt_network = qt_network
        self.env = env

    def start(self, *args: str) -> subprocess.Popen:
        return subprocess.Popen(self.head + ["--server", "--demo", *args], cwd=str(self.tmp.parent),
                                env=self.env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)

    def run(self, *args: str, timeout: float = 120) -> subprocess.CompletedProcess:
        return subprocess.run(self.head + list(args), cwd=str(self.tmp.parent), env=self.env,
                              capture_output=True, text=True, timeout=timeout)

    def untouched(self) -> None:
        home = sorted(str(p) for p in self.home.rglob("*"))
        assert not home, f"this computer's own folders untouched: {home}"
        tmp = sorted(str(p) for p in self.tmp.rglob("*"))
        assert not tmp, f"nothing left in the temporary folder: {tmp}"

    def left(self) -> dict:
        return json.loads(self.marker.read_text(encoding="utf-8"))

    def loaded_qt_network(self) -> bool:
        """What the marker should say of QtNetwork: loaded by a Mac's server
        alone (core/home_net.network_module) - and only where it can load at
        all: a Qt whose network library cannot load without Kerberos' GSSAPI
        library (issue #36) loads none, here as in the test process."""
        return self.system == "darwin" and self.qt_network and _qt_network_loads()


def _stop(proc: subprocess.Popen) -> tuple[int, str]:
    proc.terminate()
    try:
        out, _e = proc.communicate(timeout=60)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, _e = proc.communicate()
    return proc.returncode, out


def _until(test, proc: subprocess.Popen, seconds: float = 90):
    end = time.monotonic() + seconds
    while time.monotonic() < end and proc.poll() is None:
        got = test()
        if got:
            return got
        time.sleep(0.2)
    return test()


def _token(ini: Path) -> str:
    try:
        text = ini.read_text(encoding="utf-8")
    except OSError:
        return ""
    m = re.search(r"^nerd_server_token=([A-Za-z0-9_-]{16,128})\s*$", text, re.M)
    return m.group(1) if m else ""


def _get(port: int, path: str) -> tuple[int, bytes]:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=20) as r:
        return r.status, r.read()


def _serves(port: int, ini: Path, proc: subprocess.Popen) -> None:
    """Its page, and the tuner's lineup of the demo's channels by the token
    its own settings hold."""
    assert _until(lambda: _answers(port), proc), "it never answered"
    status, body = _get(port, "/")
    assert status == 200 and b"<html" in body.lower()
    token = _until(lambda: _token(ini), proc)
    assert token, f"no tuner token in {ini}"
    status, body = _get(port, f"/t/{token}/lineup.json")
    lineup = json.loads(body)
    assert status == 200 and len(lineup) == 6, lineup
    assert {"GuideName", "URL"} <= set(lineup[0])


def _answers(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def _first_lines(out: str, folder: Path, system: str) -> list[str]:
    logged = [ln for ln in out.splitlines() if ln.startswith("[dopeIPTV]")]
    assert logged and "demo: a throwaway demo server" in logged[0], out
    assert str(folder) in logged[0], "the first line names its folder"
    if system == "darwin":
        assert "Local Network" in logged[1] and "same Wi-Fi" in logged[1], logged[:3]
    else:
        assert not any("Local Network" in ln for ln in logged)
    return logged


@pytest.mark.parametrize("system", SYSTEMS)
def test_a_fresh_demo_keeps_away_from_this_computer_s_own_folders(tmp_path, system):
    run = Run(tmp_path, system)
    port = _free_port()
    proc = run.start("--port", str(port), "--no-discovery", "--no-api")
    made: list[Path] = []
    try:
        made = _until(lambda: [p for p in run.tmp.glob(demo_folder.PREFIX + "*")
                               if (p / "config" / "dopeiptv" / "dopeiptv.ini").exists()], proc)
        assert made, "its folder under the temporary folder"
        _serves(port, made[0] / "config" / "dopeiptv" / "dopeiptv.ini", proc)
    finally:
        code, out = _stop(proc)
    assert code == 0, out
    logged = _first_lines(out, made[0], system)
    assert "removed when it stops" in logged[0]
    run.untouched()
    assert run.left() == {"platform": system, "qtnetwork": run.loaded_qt_network()}, \
        "QtNetwork loaded by a Mac's server alone (issue #36)"


@pytest.mark.parametrize("system", SYSTEMS)
def test_a_kept_demo_with_its_api_keeps_away_from_this_computer_s_own_folders(tmp_path, system):
    pytest.importorskip("cryptography")
    run = Run(tmp_path, system)
    d = tmp_path / "kept"
    conf = d / "config" / "dopeiptv"
    conf.mkdir(parents=True, mode=0o700)
    for p in (d, d / "config", conf):
        p.chmod(0o700)
    (d / demo_folder.MARK).write_text("demo")
    port, api = _free_port(), _free_port()
    # Nerd's log file on: it lands in the demo's folder - core/app_folders
    # .logs, as nerd.install sets it up after demo_folder.point.
    (conf / "dopeiptv.ini").write_text(
        f"[General]\nnerd_server_api_port={api}\nnerd_enabled=true\nnerd_log_file=true\n")
    proc = run.start("--demo-folder", str(d), "--port", str(port), "--no-discovery")
    try:
        assert _until(lambda: (conf / "server-tls" / "local.json").exists(), proc), \
            "its API never came up"
        _serves(port, conf / "dopeiptv.ini", proc)
        st = run.run("--ctl", "--demo-folder", str(d), "status")
        assert st.returncode == 0, st.stdout + st.stderr
        assert "Tuners: 0 of 6 in use" in st.stdout, st.stdout
        if system == "linux":
            mod = subprocess.run([sys.executable, "-m", "dopeiptv.ctl", "--demo-folder", str(d),
                                  "status"], cwd=str(tmp_path), env=run.env,
                                 capture_output=True, text=True, timeout=120)
            assert mod.returncode == 0 and "Tuners: 0 of 6" in mod.stdout, \
                mod.stdout + mod.stderr
    finally:
        code, out = _stop(proc)
    assert code == 0, out
    logged = _first_lines(out, d, system)
    assert "kept when it stops" in logged[0]
    log_file = d / "state" / "dopeiptv" / "logs" / "dopeiptv.log"
    assert log_file.is_file(), sorted(str(p) for p in d.rglob("*"))
    assert "server: listening on port" in log_file.read_text(encoding="utf-8")
    run.untouched()
    assert d.is_dir() and (conf / "dopeiptv.ini").is_file(), "a folder pointed at is kept"
    assert run.left() == {"platform": system, "qtnetwork": run.loaded_qt_network()}


def test_a_mac_server_without_qt_s_network_library_still_serves(tmp_path):
    """Where Qt's network library cannot load (issue #36), a Mac's server
    says so once and reads its networks from its routes: it serves all the
    same, and keeps away from this computer's own folders."""
    run = Run(tmp_path, "darwin", qt_network=False)
    port = _free_port()
    proc = run.start("--port", str(port), "--no-discovery", "--no-api")
    made: list[Path] = []
    try:
        made = _until(lambda: [p for p in run.tmp.glob(demo_folder.PREFIX + "*")
                               if (p / "config" / "dopeiptv" / "dopeiptv.ini").exists()], proc)
        assert made, "its folder under the temporary folder"
        _serves(port, made[0] / "config" / "dopeiptv" / "dopeiptv.ini", proc)
    finally:
        code, out = _stop(proc)
    assert code == 0, out
    _first_lines(out, made[0], "darwin")
    assert out.count("network library did not load") == 1, out
    run.untouched()
    assert run.left() == {"platform": "darwin", "qtnetwork": False}
    assert not run.loaded_qt_network()
