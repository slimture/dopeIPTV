"""WireGuard in the home server (core/wireguard.py, services/wg_keeper.py,
docs/design/remote-access.md section 8): what is kept read as from outside,
a device's configuration as the official app reads it, the door that counts
a connection from the tunnel as that device - never this computer - and,
with ``dopeiptv-wg`` built (packaging/wireguard; ``DOPEIPTV_WG`` names it,
or ``DOPEIPTV_WG_BUILD=1`` builds it with Go), the server running it: its
keys made once, devices added and taken out, its numbers read. The tunnel
itself - a WireGuard client through it to the door - is the Go program's
own test (packaging/wireguard/main_test.go)."""
from __future__ import annotations

import ipaddress
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from dopeiptv.core import remote_find, server_identity
from dopeiptv.core import wireguard as wg
from dopeiptv.services import wg_keeper
from dopeiptv.services.server_api import _Handler, _Listener
from tests import test_server_api as base
from tests import workflows

served = base.served
KEY = "YJpWJ6hNCSZ7sPrJSXQHkKtx1EIRpsvu+3Ifdq6EyGI="
KEY2 = "8A6Ggp5Ubc5HrYCbJeZNlXr8rcEXK5YJtKO6aRHT5lY="
NET = ipaddress.IPv4Network("10.77.5.0/24")
SOURCE = Path(__file__).resolve().parent.parent / "packaging" / "wireguard"


class _S(dict):
    def value(self, k, d=None):
        return self.get(k, d)

    def setValue(self, k, v):  # noqa: N802 - Qt's name
        self[k] = v


def test_keys_and_what_is_kept_read_as_from_outside():
    assert wg.is_key(KEY) and wg.is_key(KEY2)
    for bad in ("", "x", KEY[:-2] + "B=", KEY + "=", KEY.replace("=", ""), None, 5, " " + KEY):
        assert not wg.is_key(bad), bad
    s = _S({wg.K_NET: str(NET)})
    assert wg.network_of(s) == NET
    for net in ("10.77.5.1/24", "192.168.1.0/24", "10.0.0.0/8", "10.77.5.0/25", "x", "::/64"):
        assert wg.network_of(_S({wg.K_NET: net})) is None, net
    rows = [{"name": "Phone\nX", "public": KEY, "address": "10.77.5.2", "added": 5},
            {"name": "Twice", "public": KEY, "address": "10.77.5.3"},
            {"name": "Server's", "public": KEY2, "address": "10.77.5.1"},
            {"name": "Elsewhere", "public": KEY2, "address": "10.77.6.2"},
            {"name": "Laptop", "public": KEY2, "address": "10.77.5.3", "added": True},
            "nonsense", {"public": 1}]
    s[wg.K_PEERS] = json.dumps(rows)
    got = wg.peers_of(s)
    assert [(p.name, p.address, p.added) for p in got] == [("PhoneX", "10.77.5.2", 5),
                                                            ("Laptop", "10.77.5.3", 0)]
    assert wg.next_address(NET, got) == "10.77.5.4"
    assert wg.peers_of(_S({wg.K_NET: str(NET), wg.K_PEERS: "[" * 10_000})) == []
    assert wg.peers_of(_S({wg.K_NET: str(NET), wg.K_PEERS: "x" * (wg.PEERS_TEXT_MAX + 1)})) == []
    assert wg.port_of(_S({wg.K_PORT: "51820"})) == 51820
    assert wg.port_of(_S({wg.K_PORT: "80"})) is None
    assert wg.host_of(_S({wg.K_HOST: "Home.DuckDNS.org."})) == "home.duckdns.org"
    for bad in ("nas.local", "router.lan", "192.168.1.1", "a b.org", "-x.org", "x"):
        assert not wg.host_ok(bad), bad


def test_a_network_of_its_own_and_a_port_of_the_dynamic_range():
    own = [ipaddress.IPv4Network("10.0.0.0/9")]
    for _ in range(50):
        net = wg.pick_network(own)
        assert net.prefixlen == 24 and net.subnet_of(ipaddress.IPv4Network("10.0.0.0/8"))
        assert not net.overlaps(own[0]), "never one of this computer's own"
        assert wg.PORT_LO <= wg.pick_port() <= wg.PORT_HI
    with pytest.raises(wg.WgError):
        wg.pick_network([ipaddress.IPv4Network("10.0.0.0/8")])


def test_a_devices_configuration_routes_the_server_alone():
    text = wg.config_text(KEY, "10.77.5.2", KEY2, "10.77.5.1", "2001:db8::5", 51820)
    assert text == ("[Interface]\nPrivateKey = " + KEY + "\nAddress = 10.77.5.2/32\n\n[Peer]\n"
                    "PublicKey = " + KEY2 + "\nAllowedIPs = 10.77.5.1/32\n"
                    "Endpoint = [2001:db8::5]:51820\nPersistentKeepalive = 25\n")
    assert "Endpoint = home.duckdns.org:51820" in wg.config_text(
        KEY, "10.77.5.2", KEY2, "10.77.5.1", "home.duckdns.org", 51820)
    with pytest.raises(wg.WgError):
        wg.config_text("x", "10.77.5.2", KEY2, "10.77.5.1", "h.org", 1)
    assert wg.pick_endpoint("h.org", ["2001:db8::5"], "81.2.69.160") == ("h.org", "name")
    assert wg.pick_endpoint("", ["2001:db8::5"], "81.2.69.160") == ("2001:db8::5", "ipv6")
    assert wg.pick_endpoint("", [], "81.2.69.160") == ("81.2.69.160", "ipv4")
    assert wg.pick_endpoint("", [], None) == ("", "none")


def test_the_doors_line_names_a_device_of_the_tunnel_with_the_runs_secret():
    secret = wg.new_secret()
    assert len(secret) == 32
    line = wg.door_line(secret, "10.77.5.2")
    assert wg.read_door_line(line, secret, NET) == "10.77.5.2"
    assert wg.read_door_line(wg.door_line(wg.new_secret(), "10.77.5.2"), secret, NET) is None
    for ip in ("10.77.5.1", "10.77.5.0", "10.77.5.255", "10.77.6.2", "127.0.0.1", "x"):
        assert wg.read_door_line(wg.door_line(secret, ip), secret, NET) is None, ip
    for bad in (b"", b"DPTWG1\n", b"DPTWG2 " + secret.encode() + b" 10.77.5.2\n",
                line + b"x", b"\xff\xfe\n", line.replace(b" ", b"  ")):
        assert wg.read_door_line(bad, secret, NET) is None, bad
    assert wg.read_door_line(line, secret, None) is None


def _tls(api, sock):
    ctx = server_identity.client_context(api.identity.cert_pem)
    return ctx.wrap_socket(sock, server_hostname=server_identity.server_name(api.sid))


def _door(api, net):
    door = wg_keeper.door_class(_Listener)(("127.0.0.1", 0), _Handler, api)
    door.secret = wg.new_secret()
    door.network = net
    threading.Thread(target=door.serve_forever, daemon=True).start()
    return door


def test_a_connection_through_the_door_is_the_device_never_this_computer(served, monkeypatch):
    _home, api, _host, _settings = served
    seen = []
    real = type(api).where
    monkeypatch.setattr(type(api), "where",
                        lambda self, who, own: seen.append(who) or real(self, who, own))
    door = _door(api, NET)
    try:
        token, _ = base._pair(api, "watch")
        s = socket.create_connection(door.server_address, timeout=5)
        s.sendall(wg.door_line(door.secret, "10.77.5.2"))
        t = _tls(api, s)
        t.sendall(f"GET /api/v1/info HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {token}\r\n"
                  "Connection: close\r\n\r\n".encode())
        answer = b""
        while chunk := t.recv(65536):
            answer += chunk
        t.close()
        assert answer.startswith(b"HTTP/1.1 200"), answer[:80]
        assert "10.77.5.2" in seen and "127.0.0.1" not in seen[-1:], \
            "the device's own address, never this computer's"
        for line in (wg.door_line(wg.new_secret(), "10.77.5.2"), b"GET / HTTP/1.1\r\n",
                     wg.door_line(door.secret, "10.77.5.1")):
            s = socket.create_connection(door.server_address, timeout=5)
            s.sendall(line)
            s.settimeout(5)
            assert s.recv(10) == b"", "a wrong line: closed, nothing sent"
            s.close()
    finally:
        door.shutdown()
        door.server_close()


# -- with the program itself ------------------------------------------------------------------

@pytest.fixture(scope="module")
def program(tmp_path_factory):
    named = os.environ.get(wg.ENV)
    if named and os.path.isfile(named):
        return named
    if os.environ.get("DOPEIPTV_WG_BUILD") != "1" or not shutil.which("go"):
        pytest.skip("dopeiptv-wg is not built (DOPEIPTV_WG, or DOPEIPTV_WG_BUILD=1 with Go)")
    out = tmp_path_factory.mktemp("wg") / "dopeiptv-wg"
    subprocess.run(["go", "build", "-trimpath", "-o", str(out), "."], cwd=SOURCE, check=True,
                   timeout=600, env={**os.environ, "CGO_ENABLED": "0"})
    return str(out)


def test_the_program_takes_no_arguments_and_ends_with_its_input(program):
    r = subprocess.run([program, "--help"], capture_output=True, timeout=10)
    assert r.returncode == 2
    p = wg.Wg(program)
    private, public = wg.new_key(p)
    assert wg.public_of(p, private) == public
    with pytest.raises(wg.WgError):
        p.ask({"op": "up", "private": private, "port": 80})
    p.close()
    assert not p.alive()


@pytest.mark.skipif(sys.platform == "win32", reason="a script run by its first line")
def test_an_answer_that_comes_too_late_is_not_taken_for_the_next_ones(tmp_path):
    fake = tmp_path / "dopeiptv-wg"
    fake.write_text(f"#!{sys.executable}\nimport json, os, sys, time\n"
                    "for line in sys.stdin:\n"
                    "    op = json.loads(line)['op']\n"
                    f"    while op == 'slow' and not os.path.exists({str(tmp_path / 'go')!r}):\n"
                    "        time.sleep(0.01)\n"
                    "    print(json.dumps({'op': op}), flush=True)\n")
    fake.chmod(0o755)
    p = wg.Wg(str(fake))
    try:
        assert p.ask({"op": "first"}) == {"op": "first"}
        for _ in range(2):
            with pytest.raises(wg.WgError, match="did not answer"):
                p.ask({"op": "slow"}, timeout=0.05)
        (tmp_path / "go").write_text("")
        assert p.ask({"op": "stats"}) == {"op": "stats"}
        assert p.ask({"op": "peers"}) == {"op": "peers"}
    finally:
        p.close()


def test_the_server_runs_it_and_lets_devices_in_and_out(served, program, monkeypatch):
    _home, api, _host, settings = served
    monkeypatch.setenv(wg.ENV, program)
    settings.values[wg.K_ON] = "true"
    monkeypatch.setattr(wg, "pick_network", lambda own=None: NET)
    monkeypatch.setattr("dopeiptv.providers.port_map.RouterPort", _FakeRouter)
    api.wg_apply()
    assert api.wg is None, "never on loopback alone"
    api.set_remote(True, remote_find.master(settings))
    assert api.wg is None, "an API on loopback alone runs none, devices away let in or not"
    keeper = wg_keeper.WgKeeper(api)
    api.wg = keeper
    keeper.start()
    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not keeper.running():
            time.sleep(0.1)
        assert keeper.running() and keeper.server_ip == "10.77.5.1"
        key = settings.values[wg.K_KEY]
        assert wg.is_key(key) and keeper.public and keeper.public != key
        assert wg.PORT_LO <= int(settings.values[wg.K_PORT]) <= wg.PORT_HI
        api.outside_v4 = "81.2.69.160"
        monkeypatch.setattr("dopeiptv.core.remote_find.global_ipv6", lambda: [])
        text, how = api.wg_add("Åsa's phone\n")
        assert how == "ipv4" and "Endpoint = 81.2.69.160:" in text
        assert "AllowedIPs = 10.77.5.1/32" in text and "Address = 10.77.5.2/32" in text
        private = text.split("PrivateKey = ", 1)[1].split("\n", 1)[0]
        assert private not in json.dumps(settings.values), "a device's private key never kept"
        state = api.wg_state()
        assert state["running"] and state["devices"][0]["name"] == "Åsa's phone"
        assert state["devices"][0]["address"] == "10.77.5.2"
        _token, dev_id = base._pair(api, "watch")
        dev = next(d for d in api.store.devices() if d.id == dev_id)
        assert {"kind": "tunnel", "host": "10.77.5.1", "port": api.port} in \
            api.remote_view(dev)["addresses"], "a device is told the server's address inside"
        assert api.wg_remove(state["devices"][0]["public"])
        assert api.wg_state()["devices"] == []
        old_key = settings.values[wg.K_KEY]
        keeper.proc.proc.kill()                     # the program ends: started again
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not keeper.running():
            time.sleep(0.2)
        assert settings.values[wg.K_KEY] == old_key, "its key kept, never made again"
    finally:
        keeper.stop()
        api.wg = None
    assert keeper.proc is None and keeper.door is None


def test_a_port_picked_just_now_that_is_taken_gives_way_and_a_kept_one_stays(served, program,
                                                                             monkeypatch):
    _home, api, _host, settings = served
    monkeypatch.setenv(wg.ENV, program)
    monkeypatch.setattr(wg, "pick_network", lambda own=None: NET)
    def free_port(after):
        for port in range(after, wg.PORT_HI + 1):
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.bind(("0.0.0.0", port))
            except OSError:
                s.close()
                continue
            return s, port
        raise AssertionError("no free port")
    held, taken = free_port(wg.PORT_LO + 1000)
    probe, other = free_port(taken + 1)
    probe.close()
    picks = iter([taken, other])

    def pick():
        return next(picks)
    monkeypatch.setattr(wg, "pick_port", pick)
    keeper = wg_keeper.WgKeeper(api)
    try:
        assert keeper._up(), "another port, at once"
        assert settings.values[wg.K_PORT] == str(other) and keeper.port == other
    finally:
        keeper.stop()
    settings.values[wg.K_PORT] = str(taken)            # one the devices know: never changed
    keeper = wg_keeper.WgKeeper(api)
    try:
        assert not keeper._up()
        assert settings.values[wg.K_PORT] == str(taken)
    finally:
        keeper.stop()
        held.close()


def test_the_release_builds_the_program_for_every_package():
    """release.yml's wireguard job builds dopeiptv-wg from packaging/
    wireguard for each platform with the Go build-inputs.json pins by SHA-256 -
    never a toolchain fetched by go.mod's line, the modules go.sum names - and
    each package job puts
    its own beside ffmpeg, where program() looks."""
    flow = workflows.read("release.yml")
    job = flow[flow.index("\n  wireguard:\n"):flow.index("\n  python-dist:\n")]
    for want in ("tools/build_inputs.py fetch go-toolchain-linux-amd64",
                 "toolchain@v0.0.1-go1.27.5.linux-amd64", "GOTOOLCHAIN: local", "-mod=readonly",
                 "go mod verify", "go test ./...", "CGO_ENABLED: \"0\"",
                 "govulncheck@v1.", "tools/vuln_gate.py", "name: dopeiptv-wg"):
        assert want in job, want
    # A failed wireguard job never stops a package: it is built without it.
    assert "golang-1.2" not in job and "apt-get" not in job
    assert flow.count("this package offers no WireGuard") == 3
    for t in ("linux/amd64", "linux/arm64", "darwin/amd64", "darwin/arm64",
              "windows/amd64", "windows/arm64"):
        assert t in job, t
    for name in ("linux-bundle", "macos-dmg", "windows-zip"):
        start = flow.index(f"\n  {name}:\n")
        part = flow[start:flow.index("\n  # ---", start + 5)]
        assert "needs: [ytdlp-pin, wireguard, player]" in part, name
        assert "name: dopeiptv-wg" in part and "DOPEIPTV_WG_BIN=" in part, name


def test_every_package_takes_the_program_and_go_is_pinned():
    root = Path(__file__).resolve().parent.parent
    pins = json.loads((root / "packaging/build-inputs.json").read_text(encoding="utf-8"))
    go = pins["inputs"]["go-toolchain-linux-amd64"]
    assert go["sources"][0]["url"].startswith("https://proxy.golang.org/golang.org/toolchain/@v/")
    assert "go1.27.5.linux-amd64.zip" in go["sources"][0]["url"]
    assert len(go["sha256"]) == 64
    for spec, exe in (("dopeiptv.spec", "dopeiptv-wg"), ("dopeiptv-mac.spec", "dopeiptv-wg"),
                      ("dopeiptv-win.spec", "dopeiptv-wg.exe")):
        text = (root / spec).read_text(encoding="utf-8")
        assert "_find_wireguard()" in text.split("binaries =", 1)[1].splitlines()[0], spec
        assert f'"{exe}"' in text and "DOPEIPTV_WG_BIN" in text, spec
    assert wg.NAME == "dopeiptv-wg"


# -- the home server inside, the router outside (without the program) ---------------------------

class _FakeWg:
    """dopeiptv-wg as the keeper speaks to it: what it was asked, kept."""

    def __init__(self, *_a):
        self.asked: list[dict] = []
        self.up = True

    def ask(self, msg):
        self.asked.append(msg)
        op = msg["op"]
        if op == "genkey":
            return {"private": KEY, "public": KEY2}
        if op == "public":
            return {"public": KEY2}
        if op == "stats":
            return {"peers": [{"public": KEY2, "handshake": int(time.time()) - 5}]}
        return {}

    def alive(self):
        return self.up

    def close(self):
        self.up = False


class _FakeRouter:
    made: list["_FakeRouter"] = []

    def __init__(self, internal, external, kept, on_change, *, v6=None, protocol="tcp", **_k):
        self.internal, self.external, self.protocol = internal, external, protocol
        self.kept, self.on_change, self.started, self.stopped = kept, on_change, False, False
        _FakeRouter.made.append(self)

    def start(self):
        self.started = True
        self.on_change({"v4": {"way": "pcp"}, "v6": None}, self.external)

    def stop(self, wait=0):
        self.stopped = True

    def state(self):
        return {"busy": False, "v4": {"way": "pcp", "port": self.external,
                                      "outside": "81.2.69.160"},
                "v6": None, "why4": "", "why6": "", "kind": "public"}


def test_the_home_servers_port_inside_and_the_routers_udp_port_outside(served, monkeypatch):
    """Any player on a phone away reaches 3675 through the tunnel (the
    playlist, the tuner, the Xtream output) as a device at home, and the
    router is asked to let WireGuard's UDP port in - turning it on is the
    yes; the QR then names the outside IPv4 the router opened."""
    from dopeiptv.providers import port_map
    home, api, _host, settings = served
    made: list[_FakeWg] = []
    monkeypatch.setattr(wg, "program", lambda: "/usr/bin/dopeiptv-wg")
    monkeypatch.setattr(wg, "Wg", lambda *a: made.append(_FakeWg()) or made[-1])
    monkeypatch.setattr(wg, "pick_network", lambda own=None: NET)
    monkeypatch.setattr(port_map, "RouterPort", _FakeRouter)
    monkeypatch.setattr("dopeiptv.core.remote_find.global_ipv6", lambda: [])
    _FakeRouter.made.clear()
    keeper = wg_keeper.WgKeeper(api)
    api.wg = keeper
    try:
        assert keeper._tick()
        up = next(m for m in made[-1].asked if m["op"] == "up")
        ports = {f["port"] for f in up["forwards"]}
        assert ports == {api.port, home.port}, "the API and the home server's port inside"
        assert keeper.home_port == home.port and keeper.home_door is not None
        # Through the home server's door: the device, under the tunnel's address.
        door = keeper.home_door
        s = socket.create_connection(door.server_address, timeout=5)
        s.sendall(wg.door_line(up["secret"], "10.77.5.2"))
        s.sendall(f"GET /t/{base.TOKEN}/discover.json HTTP/1.0\r\n"
                  f"Host: 10.77.5.1:{home.port}\r\n\r\n".encode())
        answer = b""
        while chunk := s.recv(65536):
            answer += chunk
        s.close()
        assert answer.startswith(b"HTTP/1.0 200"), answer[:120]
        assert f"http://10.77.5.1:{home.port}".encode() in answer, \
            "addresses made for the tunnel, as the player asked"
        s = socket.create_connection(door.server_address, timeout=5)
        s.sendall(wg.door_line(wg.new_secret(), "10.77.5.2"))
        s.settimeout(5)
        assert s.recv(10) == b"", "a wrong line: closed, nothing sent"
        s.close()
        # The router: WireGuard's UDP port, kept for the next run.
        router = _FakeRouter.made[-1]
        assert router.started and router.protocol == "udp"
        assert router.internal == router.external == keeper.port
        assert json.loads(settings.values[wg.K_ROUTER_KEPT])["v4"] == {"way": "pcp"}
        state = api.wg_state()
        assert state["router"]["v4"]["outside"] == "81.2.69.160"
        assert state["endpoint"] == "81.2.69.160" and state["endpoint_kind"] == "ipv4"
        assert state["home_port"] == home.port and state["server_ip"] == "10.77.5.1"
        # The home server moved: the program started again, the new port inside.
        old = made[-1]
        keeper.home_port = home.port + 1
        assert keeper._tick()
        assert not old.up and made[-1] is not old
        assert keeper.home_port == home.port
    finally:
        keeper.stop()
        api.wg = None
    assert _FakeRouter.made[-1].stopped, "taken away as WireGuard stops"
    assert keeper.home_door is None and keeper.door is None


def test_the_endpoint_follows_what_the_router_opened():
    opened = {"v4": {"outside": "81.2.69.160"}, "v6": {"address": "2001:db8::2"},
              "kind": "public"}
    assert wg.pick_endpoint("", ["2001:db8::9"], "81.2.69.1", opened) == ("81.2.69.160", "ipv4")
    assert wg.pick_endpoint("", ["2001:db8::9"], None, {**opened, "kind": "cgnat"}) == \
        ("2001:db8::2", "ipv6"), "behind a shared address: the hole for IPv6"
    assert wg.pick_endpoint("home.example.org", [], None, opened) == ("home.example.org", "name")
    assert wg.pick_endpoint("", ["2001:db8::9"], "81.2.69.1", None) == ("2001:db8::9", "ipv6")
    assert wg.pick_endpoint("", [], "81.2.69.1", {"v4": None, "v6": None}) == \
        ("81.2.69.1", "ipv4")
    now = 1_800_000_000
    assert wg.connected(now - 30, now) and not wg.connected(now - 600, now)
    assert not wg.connected(0, now) and not wg.connected(True, now)
    assert not wg.connected("5", now)
    s = _S({wg.K_ROUTER_KEPT: '{"v4": {"way": "pcp"}}'})
    assert wg.router_kept(s) == {"v4": {"way": "pcp"}}
    for raw in ("[" * 5000, "x", "[1]", "x" * (wg.ROUTER_KEPT_MAX + 1), 5):
        assert wg.router_kept(_S({wg.K_ROUTER_KEPT: raw})) == {}, raw


def test_a_phone_away_gets_its_tunnel_and_its_login_in_one(served, monkeypatch):
    """The guide's phone (server_api.away_phone): a WireGuard device and an
    Xtream login of one name, the address its IPTV app types the server
    inside the tunnel - and nothing half made when the login fails."""
    from dopeiptv.core import server_devices as sd
    from dopeiptv.providers import port_map
    home, api, _host, settings = served
    made: list[_FakeWg] = []
    monkeypatch.setattr(wg, "program", lambda: "/usr/bin/dopeiptv-wg")
    monkeypatch.setattr(wg, "Wg", lambda *a: made.append(_FakeWg()) or made[-1])
    monkeypatch.setattr(wg, "pick_network", lambda own=None: NET)
    monkeypatch.setattr(port_map, "RouterPort", _FakeRouter)
    monkeypatch.setattr("dopeiptv.core.remote_find.global_ipv6", lambda: [])
    with pytest.raises(wg.WgError):
        api.away_phone("Phone")
    keeper = wg_keeper.WgKeeper(api)
    api.wg = keeper
    try:
        assert keeper._tick()
        got = api.away_phone("Åsa's phone")
        assert got["server"] == f"http://10.77.5.1:{home.port}"
        assert "Endpoint = 81.2.69.160:" in got["config"] and got["public"] == KEY2
        assert got["username"] == "asa-s-phone" and len(got["password"]) == 9
        assert api.store.by_login(got["username"], got["password"]).id == got["device"]
        assert [p.name for p in wg.peers_of(settings, NET)] == ["Åsa's phone"]
        assert got["password"] not in json.dumps(settings.values), "handed out once"

        def full(*_a, **_k):
            raise sd.Full("the server keeps all it may")
        monkeypatch.setattr(api.store, "add_login", full)
        monkeypatch.setattr(wg, "new_key", lambda _proc: (KEY2, KEY))   # a key of its own
        with pytest.raises(sd.Full):
            api.away_phone("Bo's phone")
        assert [p.name for p in wg.peers_of(settings, NET)] == ["Åsa's phone"], \
            "the tunnel taken out again: nothing half made"
    finally:
        keeper.stop()
        api.wg = None
