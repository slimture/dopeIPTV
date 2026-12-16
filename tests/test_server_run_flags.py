"""``dopeiptv --server --other-networks LIST --api-port N``: what a container
sets without a window or a backup - for the run alone, never stored; what
cannot be taken is a line and exit 2, never a traceback."""
from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from dopeiptv.core import home_net

ROOT = Path(__file__).resolve().parent.parent


def _env(tmp_path: Path) -> dict[str, str]:
    env = dict(os.environ, HOME=str(tmp_path), XDG_CONFIG_HOME=str(tmp_path / "config"),
               XDG_CACHE_HOME=str(tmp_path / "cache"), XDG_DATA_HOME=str(tmp_path / "data"),
               DOPEIPTV_LOG="info", QT_QPA_PLATFORM="offscreen")
    env.pop("DOPEIPTV_LOG_FILE", None)
    return env


def _free() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture
def no_run_list(monkeypatch):
    monkeypatch.setattr(home_net, "_RUN", None)


def test_a_run_s_list_stands_for_nerd_s_whether_nerd_is_on_or_off(no_run_list):
    class Off:
        """Settings with Nerd off and a list of Nerd's own."""

        def value(self, key, default=""):
            return {"nerd_enabled": "false", home_net.KEY: "192.168.50.0/30"}.get(key, default)
    assert home_net.run_networks() is None
    assert home_net.configured(Off()) == ["192.168.50.1", "192.168.50.2"], \
        "no run list: the one Settings > Home server keeps, Nerd on or off"
    assert home_net.set_run_networks("10.9.8.0/30, 100.64.1.5") == []
    assert home_net.run_networks() == "10.9.8.0/30, 100.64.1.5"
    got = home_net.configured(Off())
    assert "10.9.8.1" in got and "10.9.8.2" in got and "100.64.1.5" in got
    assert "192.168.50.1" not in got, "in place of Nerd's, not beside it"
    nets = home_net.LocalNetworks(networks=lambda: [], others=home_net.configured)
    assert nets.allows("100.64.1.5") and not nets.allows("100.64.1.6")


def test_a_list_with_anything_it_cannot_take_keeps_nothing(no_run_list):
    for bad in ("8.8.8.8", "10.0.0.0/16", "10.0.0.0/24, 1.1.1.1", "", "fd00::/120", "nas"):
        assert home_net.set_run_networks(bad) or bad.strip() == "", bad
        assert home_net.run_networks() is None, bad


def test_the_settings_api_shows_the_run_s_list(no_run_list):
    from dopeiptv.services import server_settings
    assert home_net.set_run_networks("10.9.8.0/24") == []
    assert server_settings._networks(object()) == ["10.9.8.0/24"]


@pytest.mark.parametrize("args,said", [
    (["--other-networks", "8.8.8.8"], "--other-networks takes networks"),
    (["--other-networks", "10.0.0.0/16"], "--other-networks takes networks"),
    (["--other-networks"], "--other-networks takes networks"),
    (["--api-port", "80"], "--api-port takes a number from 1024 to 65535"),
    (["--api-port", "x"], "--api-port takes a number from 1024 to 65535"),
    (["--api-port", "70000"], "--api-port takes a number from 1024 to 65535"),
])
def test_what_a_run_cannot_take_is_a_line_and_exit_2(tmp_path, args, said):
    r = subprocess.run([sys.executable, str(ROOT / "dopeiptv.py"), "--server", "--port", "0",
                        "--no-discovery", *args], cwd=str(tmp_path), env=_env(tmp_path),
                       capture_output=True, text=True, timeout=90)
    assert r.returncode == 2 and "Traceback" not in r.stderr, r.stderr[-1500:]
    assert said in r.stderr + r.stdout, r.stderr[-1500:]


def test_the_api_port_is_never_the_tuner_s(tmp_path):
    port = str(_free())
    r = subprocess.run([sys.executable, str(ROOT / "dopeiptv.py"), "--server", "--port", port,
                        "--api-port", port, "--no-discovery"], cwd=str(tmp_path),
                       env=_env(tmp_path), capture_output=True, text=True, timeout=90)
    assert r.returncode == 2 and "not the tuner's own port" in r.stderr, r.stderr[-1500:]


def test_a_run_listens_on_its_api_port_counts_its_networks_and_stores_neither(tmp_path):
    pytest.importorskip("cryptography")
    tuner, api = _free(), _free()
    p = subprocess.Popen([sys.executable, str(ROOT / "dopeiptv.py"), "--server", "--port",
                          str(tuner), "--api-port", str(api), "--other-networks", "10.9.8.0/24",
                          "--no-discovery"], cwd=str(tmp_path), env=_env(tmp_path),
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    up = False
    try:
        end = time.monotonic() + 60
        while time.monotonic() < end and p.poll() is None:
            try:
                socket.create_connection(("127.0.0.1", api), timeout=1).close()
                up = True
                break
            except OSError:
                time.sleep(0.2)
    finally:
        p.send_signal(signal.SIGTERM)
        try:
            _out, err = p.communicate(timeout=60)
        except subprocess.TimeoutExpired:
            p.kill()
            _out, err = p.communicate()
    assert up, err[-3000:]
    assert ("counted as home this run besides this computer's own networks: 10.9.8.0/24"
            in err), err[-3000:]
    stored = "".join(f.read_text(errors="replace") for f in (tmp_path / "config").rglob("*.conf"))
    assert "nerd_server_token" in stored, "the run's settings file read"
    assert "nerd_other_networks" not in stored and "10.9.8.0" not in stored
    assert "nerd_server_api_port" not in stored and str(api) not in stored
