"""Nerd settings: parsing what is typed, what reaches the network and the
player - and, where libmpv is installed, a real mpv core playing from fake
servers to show that the user agent, headers, proxy, logins in the address
(basic and digest) and Enigma2's colon-laden stream addresses really work."""
from __future__ import annotations

import base64
import hashlib
import re
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from dopeiptv.core import nerd
from dopeiptv.core.nerd import Nerd, parse_headers, parse_mpv_options

TS = (Path(__file__).parent / "data" / "tiny.ts").read_bytes()


class S(dict):
    def value(self, key, default=None):
        return self.get(key, default)

    def setValue(self, key, value):
        self[key] = value


def on(**kw) -> Nerd:
    return Nerd(S(nerd_enabled="true", **kw))


# -- parsing ---------------------------------------------------------------------

def test_mpv_options_as_mpv_conf_writes_them():
    text = """
# a comment
--volume-max=150
hwdec = auto-safe   # trailing comment
deband
sub-font="DejaVu Sans"
vo=gpu
wid=123
config-dir=/tmp/x
bad key=1
[hq]
scale=ewa_lanczossharp
[default]
cache=yes
"""
    assert parse_mpv_options(text) == [
        ("volume-max", "150"), ("hwdec", "auto-safe"), ("deband", "yes"),
        ("sub-font", "DejaVu Sans"), ("cache", "yes")]


def test_headers_typed_one_a_line():
    assert parse_headers("Referer: http://a/\n# no\nX-Forwarded-For=1.2.3.4\nbroken\nEmpty:\n") == {
        "Referer": "http://a/", "X-Forwarded-For": "1.2.3.4"}


# -- off means off ---------------------------------------------------------------

def test_nothing_happens_while_nerd_is_off():
    n = Nerd(S(nerd_enabled="false", nerd_user_agent="vlc", nerd_proxy="http://p:3128",
               nerd_mpv_options="volume-max=150", nerd_vpn_guard="true"))
    assert n.core_options() == [] and n.scripts() == []
    assert n.stream_options() == {"user-agent": "dopeIPTV/1.0", "http-header-fields": [],
                                  "referrer": "", "http-proxy": ""}
    assert n.vpn_blocks() is False
    import requests
    s = requests.Session()
    before = dict(s.headers)
    n.apply_session(s)
    assert dict(s.headers) == before and not s.proxies
    assert Nerd(None).on is False


# -- the network -----------------------------------------------------------------

def test_user_agent_presets_custom_and_per_source():
    assert on(nerd_user_agent="vlc").user_agent().startswith("VLC/3.0")
    assert on(nerd_user_agent="MyBox/1.0").user_agent() == "MyBox/1.0"
    assert on().user_agent() == "dopeIPTV/1.0"
    assert on(nerd_user_agent="vlc").user_agent({"user_agent": "tivimate"}).startswith("TiviMate/")


def test_headers_referer_and_per_source():
    n = on(nerd_headers="X-A: 1\nX-B: 2", nerd_referer="http://global/")
    assert n.headers() == {"X-A": "1", "X-B": "2", "Referer": "http://global/"}
    assert n.headers({"headers": "X-B: 3", "referer": "http://src/"}) == {
        "X-A": "1", "X-B": "3", "Referer": "http://src/"}
    so = n.stream_options({"headers": "X-C: 4"})
    assert so["referrer"] == "http://global/" and "X-C: 4" in so["http-header-fields"]


def test_proxy_global_per_source_and_direct():
    n = on(nerd_proxy="http://10.0.0.1:3128")
    assert n.proxy() == "http://10.0.0.1:3128"
    assert n.proxy({"proxy": "direct"}) == ""
    assert n.proxy({"proxy": "http://other:8080"}) == "http://other:8080"
    assert on(nerd_proxy="http://p:1", nerd_proxy_player="false").stream_options()["http-proxy"] == ""


def test_session_gets_agent_headers_and_proxy():
    import requests
    s = requests.Session()
    on(nerd_user_agent="kodi", nerd_headers="X-Token: abc", nerd_proxy="http://p:3128").apply_session(s)
    assert s.headers["User-Agent"].startswith("Kodi/") and s.headers["X-Token"] == "abc"
    assert s.proxies == {"http": "http://p:3128", "https": "http://p:3128"}


def test_ip_family_for_the_apps_own_connections():
    from urllib3.util import connection
    original = connection.allowed_gai_family
    try:
        nerd.install(S(nerd_enabled="true", nerd_ip_family="ipv4"))
        assert connection.allowed_gai_family() == socket.AF_INET
        nerd.install(S(nerd_enabled="false", nerd_ip_family="ipv4"))
        assert connection.allowed_gai_family is original
    finally:
        nerd.install(None)
    assert connection.allowed_gai_family is original


# -- the player's options ----------------------------------------------------------

def test_core_options_from_every_part(tmp_path):
    (tmp_path / "mpv.conf").write_text("deband=yes\nvo=gpu\n[x]\nscale=y\n", encoding="utf-8")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "a.lua").write_text("--", encoding="utf-8")
    (tmp_path / "scripts" / "notes.txt").write_text("", encoding="utf-8")
    n = on(nerd_mpv_config_dir=str(tmp_path), nerd_mpv_options="volume-max=130",
           nerd_net_timeout="12", nerd_reconnect_max="9", nerd_spdif="ac3,dts,bogus",
           nerd_shaders="~/s/FSRCNNX.glsl\n/x/y.glsl", nerd_video_sync="display-resample",
           nerd_interpolation="true", nerd_demux_max_mb="300", nerd_probe="thorough")
    opts = dict(n.core_options())
    assert opts["deband"] == "yes" and "vo" not in opts and "scale" not in opts
    assert opts["volume-max"] == "130" and opts["network-timeout"] == "12"
    assert "reconnect_delay_max=9" in opts["demuxer-lavf-o"]
    assert opts["audio-spdif"] == "ac3,dts"
    assert opts["glsl-shaders"].endswith("/x/y.glsl") and "~" not in opts["glsl-shaders"]
    assert opts["video-sync"] == "display-resample" and opts["interpolation"] == "yes"
    assert opts["demuxer-max-bytes"] == "300MiB" and opts["demuxer-lavf-analyzeduration"] == "5"
    assert n.scripts() == [str(tmp_path / "scripts" / "a.lua")]


# -- the VPN guard -----------------------------------------------------------------

def test_vpn_interfaces_by_name(monkeypatch):
    monkeypatch.setattr(nerd, "_is_up", lambda n: n != "tun1")
    assert nerd.vpn_interfaces(["lo", "eth0", "wg0", "tun1", "tailscale0", "wlan0"]) == ["wg0", "tailscale0"]


def test_vpn_guard(monkeypatch):
    tunnels = []
    monkeypatch.setattr(nerd, "active_tunnels", lambda: list(tunnels))
    monkeypatch.setattr(nerd.sys, "platform", "darwin")
    g = on(nerd_vpn_guard="true")
    assert g.vpn_blocks() is True
    assert g.vpn_blocks(local_source=True) is False
    assert on(nerd_vpn_guard="true", nerd_vpn_lan="true").vpn_blocks(local_source=True) is True
    tunnels.append("utun4")
    assert g.vpn_blocks() is False
    named = on(nerd_vpn_guard="true", nerd_vpn_iface="utun7")
    assert named.vpn_blocks() is True
    tunnels.append("utun7")
    assert named.vpn_blocks() is False
    assert on(nerd_vpn_guard="false").vpn_blocks() is False


def test_tunnels_are_asked_once_in_a_while(monkeypatch):
    """ifconfig/ipconfig run at most every few seconds: the stats overlay
    asks once a second, and each run was a process (a console on Windows)."""
    calls = []
    monkeypatch.setattr(nerd.sys, "platform", "darwin")
    monkeypatch.setattr(nerd, "_tunnels_seen", (-1e9, []))
    monkeypatch.setattr(nerd, "_run", lambda cmd: calls.append(cmd) or
                        "utun3: flags=8051<UP,POINTOPOINT,RUNNING> mtu 1380\n\tinet 10.8.0.2 --> 10.8.0.1\n")
    assert nerd.active_tunnels() == ["utun3"]
    assert nerd.active_tunnels() == ["utun3"] and len(calls) == 1
    monkeypatch.setattr(nerd, "_tunnels_seen", (-1e9, []))
    nerd.active_tunnels()
    assert len(calls) == 2


def test_vpn_guard_named_interface_on_linux(monkeypatch):
    monkeypatch.setattr(nerd.sys, "platform", "linux")
    monkeypatch.setattr(nerd, "_is_up", lambda n: n == "wg0")
    assert on(nerd_vpn_guard="true", nerd_vpn_iface="wg0").vpn_blocks() is False
    assert on(nerd_vpn_guard="true", nerd_vpn_iface="tun3").vpn_blocks() is True


IFCONFIG_MAC = """lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384
\tinet 127.0.0.1 netmask 0xff000000
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tinet 192.168.1.23 netmask 0xffffff00 broadcast 192.168.1.255
utun0: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1380
\tinet6 fe80::1c2b:3d4e:5f60:7182%utun0 prefixlen 64 scopeid 0x10
utun1: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 2000
\tinet6 fe80::aa:bb%utun1 prefixlen 64 scopeid 0x11
utun3: flags=8050<POINTOPOINT,RUNNING,MULTICAST> mtu 1280
\tinet 10.9.0.2 --> 10.9.0.2 netmask 0xffffffff
utun4: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1420
\tinet 10.64.12.7 --> 10.64.12.7 netmask 0xffffffff
"""

IPCONFIG_WIN = """
Windows IP Configuration


Ethernet adapter Ethernet:

   Connection-specific DNS Suffix  . : lan
   IPv4 Address. . . . . . . . . . . : 192.168.1.40
   Subnet Mask . . . . . . . . . . . : 255.255.255.0

Unknown adapter WireGuard Tunnel:

   IPv4 Address. . . . . . . . . . . : 10.66.66.2
   Subnet Mask . . . . . . . . . . . : 255.255.255.255

Unknown adapter Tailscale:

   Media State . . . . . . . . . . . : Media disconnected

Ethernet-kort OpenVPN TAP-Windows6:

   IPv4-adress. . . . . . . . . . . : 10.8.0.6
"""


def test_vpn_seen_on_a_mac_only_with_an_ipv4_tunnel():
    # utun0/utun1 are macOS's own (IPv6 link-local only), utun3 is down.
    assert nerd.parse_ifconfig(IFCONFIG_MAC) == ["utun4"]
    assert nerd.parse_ifconfig(IFCONFIG_MAC.split("utun3")[0]) == []


def test_vpn_seen_on_windows_by_adapter_and_ipv4():
    assert nerd.parse_ipconfig(IPCONFIG_WIN) == ["WireGuard Tunnel", "Ethernet-kort OpenVPN TAP-Windows6"]
    assert nerd.parse_ipconfig("Ethernet adapter Ethernet:\n   IPv4 Address. . : 192.168.1.4\n") == []


# -- a real mpv against fake servers -------------------------------------------------

def _libmpv():
    said: list[str] = []
    try:
        import mpv
        # keep_open as the app has it: a clip played to its end stays
        # loaded, so a check on a busy machine cannot miss it. What mpv
        # warns of is kept for a failure's message (_why).
        m = mpv.MPV(vo="null", ao="null", terminal=False, keep_open="yes", loglevel="warn",
                    log_handler=lambda level, prefix, text: said.append(f"{level} {prefix}: {text.strip()}"))
    except Exception as e:     # no libmpv here: CI installs it, a dev box may not
        pytest.skip(f"libmpv not available: {e}")
    from dopeiptv.media.players import without_curl
    without_curl(m)     # as every core of the app's
    m._said = said
    return m


def _why(m, *servers) -> str:
    """What mpv said and what each fake server was asked: a failure's message."""
    asked = [getattr(s, "requests", None) or getattr(s, "paths", None) for s in servers]
    return f"mpv {getattr(m, 'mpv_version', '?')}: {getattr(m, '_said', [])[-12:]}; asked: {asked}"


class Recorder:
    """Serves the test clip; records what each request said. auth: None,
    ("basic"|"digest", user, pw). proxy=True answers absolute-URI requests
    as a proxy does."""

    def __init__(self, auth=None):
        self.requests: list[dict] = []
        self.auth = auth
        # The clip this many times over per request: the rewind buffer
        # counts a connection that brings under 256 KB as a failed try.
        self.repeat = 1
        rec = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                hdrs = {k.lower(): v for k, v in self.headers.items()}
                rec.requests.append({"path": self.path, "headers": hdrs})
                if rec.auth and not rec.authorized(hdrs.get("authorization", "")):
                    self.send_response(401)
                    kind = rec.auth[0]
                    self.send_header("WWW-Authenticate", 'Digest realm="tvheadend", nonce="abc", qop="auth"'
                                     if kind == "digest" else 'Basic realm="enigma2"')
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "video/mp2t")
                body = TS * rec.repeat
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def authorized(self, header: str) -> bool:
        kind, user, pw = self.auth
        if kind == "basic":
            return header == "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()
        if not header.lower().startswith("digest "):
            return False
        f = dict(re.findall(r'(\w+)="?([^",]*)"?', header[7:]))
        ha1 = hashlib.md5(f"{user}:tvheadend:{pw}".encode()).hexdigest()
        ha2 = hashlib.md5(f"GET:{f.get('uri')}".encode()).hexdigest()
        if f.get("qop"):
            want = hashlib.md5(f"{ha1}:abc:{f.get('nc')}:{f.get('cnonce')}:{f.get('qop')}:{ha2}".encode()).hexdigest()
        else:
            want = hashlib.md5(f"{ha1}:abc:{ha2}".encode()).hexdigest()
        return f.get("username") == user and f.get("response") == want

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def _plays(m, url: str, timeout: float = 15.0) -> bool:
    m.command("loadfile", url)
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            # Properties, not options: m["x"] reads options/x. The path
            # first: with keep_open the last file stays loaded, and that
            # one playing said nothing about this one.
            if m.path == url and m.file_format == "mpegts" and m.time_pos is not None:
                return True
        except Exception:
            pass
        time.sleep(0.1)
    return False


@pytest.fixture
def player():
    m = _libmpv()
    yield m
    m.terminate()
    nerd.install(None)


@pytest.fixture
def server():
    made = []

    def make(auth=None):
        r = Recorder(auth)
        made.append(r)
        return r
    yield make
    for r in made:
        r.close()


def test_real_mpv_sends_the_nerd_agent_headers_and_referer(player, server):
    srv = server()
    nerd.install(S(nerd_enabled="true", nerd_user_agent="vlc", nerd_headers="X-Token: s3cret",
                   nerd_referer="http://portal.example/"))
    assert nerd.apply_stream(player, {"headers": "X-Box: vu"}, False) is True
    assert _plays(player, f"http://127.0.0.1:{srv.port}/live.ts")
    h = srv.requests[0]["headers"]
    assert h["user-agent"].startswith("VLC/3.0") and h["x-token"] == "s3cret" and h["x-box"] == "vu"
    assert h["referer"] == "http://portal.example/"


def test_real_mpv_goes_back_to_defaults_when_nerd_is_turned_off(player, server):
    srv = server()
    nerd.install(S(nerd_enabled="true", nerd_user_agent="kodi", nerd_headers="X-Token: 1"))
    nerd.apply_stream(player, None, False)
    nerd.install(S(nerd_enabled="false"))
    assert nerd.apply_stream(player, None, True) is False
    assert _plays(player, f"http://127.0.0.1:{srv.port}/a.ts")
    h = srv.requests[0]["headers"]
    assert h["user-agent"] == "dopeIPTV/1.0" and "x-token" not in h


def test_real_mpv_through_the_http_proxy(player, server):
    proxy = server()
    nerd.install(S(nerd_enabled="true", nerd_proxy=f"http://127.0.0.1:{proxy.port}"))
    nerd.apply_stream(player, None, False)
    # The address is not even reachable: only the proxy can answer it.
    assert _plays(player, "http://provider.invalid:8080/live/1.ts")
    assert proxy.requests[0]["path"] == "http://provider.invalid:8080/live/1.ts"


def test_real_mpv_core_options_take_and_refused_ones_do_not(player):
    nerd.install(S(nerd_enabled="true", nerd_mpv_options="volume-max=150\nvo=gpu\nno-such-option=1",
                   nerd_demux_max_mb="64", nerd_spdif="ac3,eac3", nerd_net_timeout="11"))
    took = nerd.apply_core(player)
    assert "volume-max" in took and "no-such-option" not in took and "vo" not in took
    assert player["volume-max"] == 150 and player["network-timeout"] == 11
    assert player["audio-spdif"] in ("ac3,eac3", ["ac3", "eac3"])
    assert player["demuxer-max-bytes"] == 64 * 1024 * 1024


def test_real_mpv_plays_an_enigma2_address_with_basic_login(player, server):
    """What Enigma2Client hands the player: the service reference as the
    path, colons and all, with the box's login in the address."""
    from dopeiptv.providers.boxes import with_login
    box = server(auth=("basic", "root", "pa:ss w0rd"))
    url = with_login(f"http://127.0.0.1:{box.port}/1:0:19:283D:3FB:1:C00000:0:0:0:", "root", "pa:ss w0rd")
    assert _plays(player, url)
    assert box.requests[-1]["path"] == "/1:0:19:283D:3FB:1:C00000:0:0:0:"


def test_real_mpv_answers_tvheadends_digest_login_from_the_address(player, server):
    from dopeiptv.providers.boxes import with_login
    tvh = server(auth=("digest", "kodi", "s3cret"))
    url = with_login(f"http://127.0.0.1:{tvh.port}/stream/channel/c1?profile=pass", "kodi", "s3cret")
    assert _plays(player, url), _why(player, tvh)
    assert tvh.requests[0]["headers"].get("authorization") is None, _why(player, tvh)   # challenged first
    assert tvh.requests[-1]["headers"]["authorization"].lower().startswith("digest "), _why(player, tvh)


def test_settings_changed_while_playing_reach_the_player_and_go_back(tmp_path):
    """The Nerd page's player options apply to the core that is playing,
    not only to the next one made; one taken away goes back to exactly what
    the core had before Nerd - checked on a real libmpv."""
    m = _libmpv()
    try:
        before = {k: m[k] for k in ("video-sync", "interpolation", "demuxer-max-bytes",
                                     "demuxer-lavf-probesize", "deband", "network-timeout")}
        s = S()
        s.setValue("nerd_enabled", "true")
        nerd.install(s)
        nerd.apply_core(m)                                # made with Nerd on, nothing set
        s.setValue("nerd_video_sync", "display-resample")
        s.setValue("nerd_interpolation", "true")
        s.setValue("nerd_demux_max_mb", "256")
        s.setValue("nerd_probe", "thorough")
        s.setValue("nerd_mpv_options", "deband=yes")
        s.setValue("nerd_net_timeout", "45")
        nerd.install(s)
        done = nerd.reapply_core(m)
        assert m["video-sync"] == "display-resample" and m["interpolation"] is True
        assert m["demuxer-max-bytes"] == 256 * 1024 * 1024 and m["deband"] is True
        assert m["network-timeout"] == 45 and "deband" in done["set"]
        for key in ("nerd_video_sync", "nerd_interpolation", "nerd_demux_max_mb", "nerd_probe",
                    "nerd_mpv_options", "nerd_net_timeout"):
            s.setValue(key, "")
        nerd.install(s)
        done = nerd.reapply_core(m)
        after = {k: m[k] for k in before}
        # probesize's "not set" (0) cannot be set back; FFmpeg's own default
        # is what it meant.
        assert after.pop("demuxer-lavf-probesize") in (before.pop("demuxer-lavf-probesize"), 5000000)
        assert after == before
        assert set(done["restored"]) >= {"video-sync", "interpolation", "deband", "network-timeout"}
        # Nerd turned off altogether: the same.
        s.setValue("nerd_interpolation", "true")
        nerd.install(s)
        nerd.reapply_core(m)
        assert m["interpolation"] is True
        s.setValue("nerd_enabled", "false")
        nerd.install(s)
        nerd.reapply_core(m)
        assert m["interpolation"] is False
    finally:
        nerd.install(None)
        m.terminate()


# -- the strict certificate check (Nerd > Network) --------------------------------

def test_strict_tls_is_off_unless_switched_on_and_nerd_on():
    assert not on().strict_tls()
    assert not Nerd(S(nerd_tls_strict="true")).strict_tls()          # Nerd off: nothing
    n = on(nerd_tls_strict="true")
    assert n.strict_tls()
    opts = dict(n.core_options())
    assert opts["tls-verify"] == "yes"
    ca = nerd.ca_file()
    assert ca == "" or opts["tls-ca-file"] == ca


def test_strict_tls_leaves_the_persons_own_tls_verify():
    n = on(nerd_tls_strict="true", nerd_mpv_options="tls-verify=no")
    assert [v for k, v in n.core_options() if k == "tls-verify"] == ["no"]
    assert n.typed_tls()
    assert not on(nerd_tls_strict="true").typed_tls()


def test_strict_tls_for_the_recorder(monkeypatch):
    monkeypatch.setattr(nerd, "current", lambda: on(nerd_tls_strict="true"))
    ff = nerd.strict_tls_recorder("ffmpeg", "https://p.example/live/1.ts")
    assert ff[:2] == ["-tls_verify", "1"]
    # an option no protocol reads would stop ffmpeg: only for https
    assert nerd.strict_tls_recorder("ffmpeg", "http://p.example/live/1.ts") == []
    assert nerd.strict_tls_recorder("ffmpeg", "rtsp://box/1") == []
    assert nerd.strict_tls_recorder("mpv", "https://192.168.1.5/1")[0] == "--tls-verify=yes"
    # Without the strict check: the internet's checked, a server at home's not.
    monkeypatch.setattr(nerd, "current", lambda: on())
    assert nerd.strict_tls_recorder("ffmpeg", "https://p.example/1")[:2] == ["-tls_verify", "1"]
    assert nerd.strict_tls_recorder("ffmpeg", "https://192.168.1.5/1") == []
    # A source the person let play unchecked: said outright.
    loose = {nerd.TLS_UNCHECKED: "true"}
    assert nerd.strict_tls_recorder("ffmpeg", "https://p.example/1", loose) == ["-tls_verify", "0"]
    assert nerd.strict_tls_recorder("mpv", "https://p.example/1", loose) == ["--tls-verify=no"]
    assert nerd.strict_tls_recorder("mpv", "http://p.example/1", loose) == []


def test_every_internet_streams_certificate_is_checked_nerd_or_not(monkeypatch):
    """The player checks an https stream from the internet whatever Nerd
    says; a server at home as its core does; a source the person let play
    unchecked not; a pinned host is the bridge's - and a tls-verify the
    person typed is theirs."""
    class Core(dict):
        pass

    monkeypatch.setattr(nerd, "current", lambda: Nerd(S(nerd_enabled="false")))
    core = Core({"tls-verify": False, "tls-ca-file": ""})
    nerd.apply_stream(core, {}, False, url="https://p.example/live/u/p/1.ts")
    assert core["tls-verify"] is True
    assert core["tls-ca-file"] == (nerd.ca_file() or "")
    nerd.apply_stream(core, {}, False, url="https://192.168.1.5:8920/s/1.ts")
    assert core["tls-verify"] is False and core["tls-ca-file"] == ""      # the core's own
    nerd.apply_stream(core, {nerd.TLS_UNCHECKED: "true"}, False, url="https://p.example/1.ts")
    assert core["tls-verify"] is False
    nerd.apply_stream(core, {}, False, url="https://p.example/1.ts",
                      opened="http://127.0.0.1:5000/buffer/x")              # the rewind buffer
    assert core["tls-verify"] is False
    newer = Core({"tls-verify": True, "tls-ca-file": ""})                 # a newer mpv
    nerd.apply_stream(newer, {nerd.TLS_UNCHECKED: "true"}, False, url="https://p.example/1.ts")
    assert newer["tls-verify"] is False
    nerd.apply_stream(newer, {}, False, url="https://192.168.1.5/1.ts")
    assert newer["tls-verify"] is True
    assert nerd.checks_certificate({}, "https://p.example/1.ts")
    assert not nerd.checks_certificate({}, "http://p.example/1.ts")
    assert not nerd.checks_certificate({}, "https://nas.local/1.ts")
    monkeypatch.setattr(nerd, "current", lambda: on(nerd_mpv_options="tls-verify=no"))
    typed = Core({"tls-verify": False, "tls-ca-file": ""})
    nerd.apply_stream(typed, {}, False, url="https://p.example/1.ts")
    assert typed["tls-verify"] is False                                    # the person's own
