"""Server mode: one provider connection per channel shared by every device
watching it, never more channels at once than the tuners, the app's own
viewing first, the HDHomeRun API and its UDP discovery as Plex reads them,
the home network and the token, the browser page and its CSP, and the
headless start and stop."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from dopeiptv.core import hdhr, server_page, standby
from dopeiptv.core.dvr_ingest import wait_until
from dopeiptv.core.dvr_pool import DvrPool
from dopeiptv.core.restream import SERVER
from dopeiptv.services import home_server as hs
from tests.port_util import free_port

ROOT = Path(__file__).resolve().parent.parent
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# -- a provider on the loopback, serving TS --------------------------------------------

class Provider(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        self.connections: dict[str, int] = {}
        self.open_now = 0
        self.lock = threading.Lock()
        super().__init__(("127.0.0.1", 0), _ProviderHandler)

    def total(self) -> int:
        with self.lock:
            return sum(self.connections.values())


class _ProviderHandler(BaseHTTPRequestHandler):
    server: Provider

    def log_message(self, *a) -> None:
        pass

    def do_GET(self) -> None:
        srv = self.server
        with srv.lock:
            srv.connections[self.path] = srv.connections.get(self.path, 0) + 1
            srv.open_now += 1
        try:
            if self.path.startswith("/page/"):      # an expired account's answer
                body = b"<html><body>Your subscription has expired</body></html>" * 20
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t")
            self.end_headers()
            pkt = b"\x47" + b"x" * 187
            while True:
                self.wfile.write(pkt * 40)
                self.wfile.flush()
                time.sleep(0.01)
        except OSError:
            pass
        finally:
            with srv.lock:
                srv.open_now -= 1


@pytest.fixture
def provider():
    p = Provider()
    threading.Thread(target=p.serve_forever, daemon=True).start()
    yield p
    p.shutdown()
    p.server_close()


class FakeClient:
    def __init__(self, base: str) -> None:
        self.base = base
        self.max_connections = None

    def live_categories(self):
        return [{"category_id": "1", "category_name": "News"},
                {"category_id": "2", "category_name": "Hidden"},
                {"category_id": "3", "category_name": "XXX Adult"},
                {"category_id": "4", "category_name": "Locked"}]

    def live_streams(self, _cat=None):
        return [{"stream_id": 1, "name": "One", "category_id": "1", "num": 5, "epg_channel_id": "one.tv"},
                {"stream_id": 2, "name": "Two", "category_id": "1", "num": 5},
                {"stream_id": 3, "name": "Three", "category_id": "1"},
                {"stream_id": 4, "name": "Secret", "category_id": "2", "num": 9},
                {"stream_id": 5, "name": "Night", "category_id": "3", "num": 10},
                {"stream_id": 6, "name": "Kid lock", "category_id": "4", "num": 11},
                {"stream_id": 7, "name": "Marked", "category_id": "1", "num": 12, "is_adult": "1"},
                {"stream_id": 8, "name": "By hand", "category_id": "1", "num": 13}]

    def live_url(self, sid, fmt="ts"):
        return f"{self.base}/live/{sid}.ts"


class Host:
    def __init__(self, pool: DvrPool) -> None:
        self._pool = pool
        self.app = 0
        self.app_sess = None
        self.saved: dict[str, str] = {}

    def sources(self):
        return [{"id": "p1", "name": "Home", "kind": "xtream", "server": "http://x.invalid"}]

    def filters(self, pid):
        return {"2", "4"}, {"8"}, {"3": 1}

    def app_use(self, pid):
        return self.app, []

    def app_session(self, pid, sid):
        return self.app_sess

    def pool(self):
        return self._pool

    def save(self, changes):
        self.saved.update(changes)
        return hs.Config(open=hs.OPEN_HOME, port=int(changes.get(hs.K_PORT, 0) or 0), token="tok-" + "x" * 20,
                         device_id="1234567F")

    def page(self):
        return server_page.render({"bg": "#101010", "text": "#eeeeee"}, {"bg": "#ffffff"},
                                  {"srv_page_title": "dopeIPTV server"})


TOKEN = "tok-" + "x" * 20


@pytest.fixture
def server(tmp_path, provider):
    pool = DvrPool(tmp_path, 60.0, 10**9, min_free=0)
    host = Host(pool)
    client = FakeClient(f"http://127.0.0.1:{provider.server_address[1]}")
    cfg = hs.Config(open=hs.OPEN_HOME, port=0, tuners=0, token=TOKEN, device_id=hdhr.new_device_id())
    srv = hs.HomeServer(host, cfg, bind="127.0.0.1", discovery_port=0,
                        make_client=lambda _pl: client, guide_path=lambda pid: str(tmp_path / f"epg_{pid}.xml"))
    srv.start()
    srv.restream.grace = 0.3
    srv.restream.TICK = 0.1
    yield srv, host, provider, pool
    srv.stop()
    pool.close_all(wait=2.0)


def _url(srv, path: str) -> str:
    return f"http://127.0.0.1:{srv.port}{path}"


def _get(srv, path: str, headers: dict | None = None):
    req = urllib.request.Request(_url(srv, path), headers=headers or {})
    return OPENER.open(req, timeout=10)


def _watch(srv, path: str):
    """A device watching: the stream open, its first bytes read."""
    r = _get(srv, path)
    assert r.status == 200 and r.headers["Content-Type"] == "video/mp2t"
    assert r.read(188 * 10)
    return r


# -- one connection per channel, never more than the tuners ------------------------------

def test_two_devices_on_one_channel_share_one_provider_connection(server):
    srv, _host, provider, _pool = server
    a = _watch(srv, f"/stream/p1/1?token={TOKEN}")
    b = _watch(srv, "/auto/v5")                 # the same channel, as Plex asks for it
    try:
        assert a.read(188 * 100) and b.read(188 * 100)
        assert provider.connections == {"/live/1.ts": 1}, "one connection to the account"
        assert provider.open_now == 1
        st = srv.restream.status()
        assert st["in_use"] == 1 and len(st["channels"][0]["viewers"]) == 2
    finally:
        a.close()
        b.close()


def test_a_second_channel_at_one_tuner_is_refused_without_a_connection(server):
    srv, _host, provider, _pool = server
    a = _watch(srv, f"/stream/p1/1?token={TOKEN}")
    try:
        with pytest.raises(urllib.error.HTTPError) as e:
            _get(srv, "/auto/v1")                # channel 3, by its number of the app's own
        assert e.value.code == 503
        assert e.value.headers["X-HDHomeRun-Error"] == "805 All Tuners In Use"
        assert "tuners" in e.value.read().decode()
        assert set(provider.connections) == {"/live/1.ts"}, "never one more than allowed"
    finally:
        a.close()


def test_the_limit_set_on_the_source_is_the_servers_too(server, monkeypatch):
    """The source's own page's connections at once (core/connections.own_limit)
    over what the provider says: the restream's channels and the tuners
    offered; No limit raises no tuners by itself - one, as for an account
    that says nothing, and more only from the server card's Tuners."""
    from dopeiptv.core import connections as cn
    srv, host, _provider, _pool = server
    own = {"p1": {}}
    monkeypatch.setattr(host, "sources", lambda: [
        {"id": "p1", "name": "Home", "kind": "xtream", "server": "http://x.invalid",
         "options": own["p1"]}])
    assert srv.limit("p1") == 1                     # Automatic: nothing said, one
    own["p1"][cn.OWN_KEY] = "3"
    assert srv.limit("p1") == 3 and srv.total() == 3 and srv.auto_tuners() == 3
    own["p1"][cn.OWN_KEY] = cn.OWN_NONE
    assert srv.known_limit("p1") == cn.NO_LIMIT
    assert srv.limit("p1") == 1 and srv.total() == 1 and srv.auto_tuners() == 1
    srv.config.tuners = 4                           # the server card's Tuners
    assert srv.limit("p1") == 4 and srv.total() == 4


def test_a_channel_nobody_watches_gives_its_tuner_to_the_next(server):
    srv, _host, provider, _pool = server
    srv.restream.grace = 30.0                   # it would wait - but a new channel asks
    a = _watch(srv, f"/stream/p1/1?token={TOKEN}")
    a.close()
    assert wait_until(lambda: not srv.restream.status()["channels"][0]["viewers"], 5)
    b = _watch(srv, f"/stream/p1/3?token={TOKEN}")
    try:
        assert wait_until(lambda: provider.open_now == 1, 5)
        assert provider.connections.get("/live/3.ts") == 1
    finally:
        b.close()


def test_the_last_device_leaving_stops_the_connection_after_the_grace(server):
    srv, _host, provider, _pool = server
    a = _watch(srv, f"/stream/p1/1?token={TOKEN}")
    assert provider.open_now == 1
    a.close()
    assert wait_until(lambda: provider.open_now == 0, 8), "let go once nobody watches"
    assert srv.restream.in_use() == 0


def test_the_app_s_own_viewing_counts_first(server):
    srv, host, provider, _pool = server
    host.app = 1                                # the person watches something already
    with pytest.raises(urllib.error.HTTPError) as e:
        _get(srv, f"/stream/p1/1?token={TOKEN}")
    assert e.value.code == 503
    assert provider.total() == 0, "no connection beyond the account's limit"


def test_the_app_takes_the_tuner_back_from_a_device(server):
    srv, _host, provider, _pool = server
    a = _watch(srv, f"/stream/p1/1?token={TOKEN}")
    try:
        assert srv.restream.make_room("p1", own=1) == 1
        assert wait_until(lambda: provider.open_now == 0, 5), "the device's channel let go"
        a.read(1 << 20)                         # what was on its way
        assert a.read(4096) == b"", "the device's stream ends"
    finally:
        a.close()


def test_the_app_and_a_device_share_a_channel_both_watch(server):
    srv, host, provider, pool = server
    url = f"http://127.0.0.1:{provider.server_address[1]}/live/1.ts"
    mine = pool.open(url, "live:1")             # the person's player, with its buffer
    host.app_sess = mine
    host.app = 1
    assert mine.store.wait_for_data(10)
    a = _watch(srv, f"/stream/p1/1?token={TOKEN}")
    try:
        assert provider.connections == {"/live/1.ts": 1}, "the player's connection, shared"
        assert srv.restream.in_use() == 0, "the app's own, not the server's"
        assert mine.held_by(SERVER)
        pool.release(mine)                      # the person zaps away: the device goes on
        assert mine.streaming and srv.restream.in_use() == 1
    finally:
        a.close()


def test_the_player_tuning_to_a_served_channel_takes_no_connection(server):
    srv, _host, provider, pool = server
    a = _watch(srv, f"/stream/p1/1?token={TOKEN}")
    try:
        s = srv.restream.session_of("p1", "1")
        assert s is not None
        pool.adopt(s)                           # the player's live_hook hands it over
        assert pool.active is s and srv.restream.in_use() == 0
        a.close()
        time.sleep(1.0)                         # the grace runs out: the player keeps it
        assert provider.open_now == 1 and s.streaming
        assert provider.connections == {"/live/1.ts": 1}
    finally:
        a.close()


# -- what it serves ---------------------------------------------------------------------------

def test_the_lineup_never_holds_a_hidden_locked_or_adult_channel(server):
    srv = server[0]
    names = {c.name: c.number for c in srv.lineup()}
    assert set(names) == {"One", "Two", "Three"}
    assert names["Three"] == "1", "the app's own number wins"
    assert names["One"] == "5"
    assert names["Two"] not in ("5", "1"), "a number taken twice gets one of its own"


def test_hdhomerun_api_as_plex_reads_it(server):
    srv = server[0]
    base = f"http://127.0.0.1:{srv.port}"
    d = json.loads(_get(srv, "/discover.json").read())
    for key in ("FriendlyName", "ModelNumber", "FirmwareName", "TunerCount", "DeviceID",
                "BaseURL", "LineupURL", "FirmwareVersion"):
        assert key in d, key
    assert d["FriendlyName"] == "dopeIPTV" and d["BaseURL"] == base
    assert d["LineupURL"] == base + "/lineup.json" and d["TunerCount"] == 1
    assert hdhr.valid_device_id(d["DeviceID"])
    line = json.loads(_get(srv, "/lineup.json").read())
    assert isinstance(line, list) and line
    assert all(set(e) >= {"GuideNumber", "GuideName", "URL"} for e in line)
    assert all(isinstance(e["GuideNumber"], str) for e in line)
    assert {e["GuideName"]: e["URL"] for e in line}["One"] == base + "/auto/v5"
    st = json.loads(_get(srv, "/lineup_status.json").read())
    assert st["ScanInProgress"] == 0 and st["ScanPossible"] == 1 and st["SourceList"]
    xml = _get(srv, "/device.xml").read().decode()
    assert "<friendlyName>dopeIPTV</friendlyName>" in xml and d["DeviceID"] in xml
    post = OPENER.open(urllib.request.Request(_url(srv, "/lineup.post?scan=start"), data=b"",
                                              method="POST"), timeout=5)
    assert post.status == 200


def test_the_guide_carries_the_lineup_s_numbers(server, tmp_path):
    srv = server[0]
    (tmp_path / "epg_p1.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?><tv>'
        '<channel id="one.tv"><display-name>One HD</display-name></channel>'
        '<channel id="three"><display-name>Three</display-name></channel>'
        '<channel id="other"><display-name>Elsewhere</display-name></channel>'
        '<programme start="20260101000000 +0000" stop="20260101010000 +0000" channel="one.tv">'
        '<title>News &amp; more</title></programme>'
        '<programme start="20260101000000 +0000" stop="20260101010000 +0000" channel="other">'
        '<title>Not here</title></programme>'
        '<programme start="20260101000000 +0000" stop="20260101010000 +0000" channel="three">'
        '<title>Third</title></programme></tv>', encoding="utf-8")
    import xml.etree.ElementTree as ET
    text = _get(srv, f"/xmltv.xml?token={TOKEN}").read()
    root = ET.fromstring(text)
    ids = {c.get("id") for c in root.findall("channel")}
    lineup = {e["GuideNumber"] for e in json.loads(_get(srv, "/lineup.json").read())}
    assert ids == lineup, "every lineup channel, under its number"
    progs = {p.get("channel"): p.findtext("title") for p in root.findall("programme")}
    assert progs == {"5": "News & more", "1": "Third"}


def test_the_playlist_points_at_the_server(server):
    srv = server[0]
    text = _get(srv, f"/playlist.m3u?token={TOKEN}").read().decode()
    assert text.startswith("#EXTM3U")
    assert f"http://127.0.0.1:{srv.port}/stream/p1/1?token={TOKEN}" in text
    assert "/xmltv.xml?token=" in text and "x.invalid" not in text


# -- who may ask --------------------------------------------------------------------------------

def test_a_token_is_needed_but_for_the_tuner(server):
    srv = server[0]
    for path in ("/playlist.m3u", "/xmltv.xml", "/api/status", "/stream/p1/1",
                 "/playlist.m3u?token=wrong"):
        with pytest.raises(urllib.error.HTTPError) as e:
            _get(srv, path)
        assert e.value.code == 401, path
    # The page itself holds no secret: served to anyone at home, it asks for
    # a session of its own (services/home_server.PageKeys).
    assert _get(srv, "/").status == 200
    assert _get(srv, "/discover.json").status == 200
    assert _get(srv, "/api/status", {"X-Dopeiptv-Token": TOKEN}).status == 200
    assert _get(srv, "/api/status", {"Authorization": f"Bearer {TOKEN}"}).status == 200


def test_an_address_outside_the_home_is_refused(server, monkeypatch):
    srv = server[0]
    monkeypatch.setattr(hs.home_net, "is_home_client", lambda _ip, _own="": False)
    for path in ("/discover.json", "/auto/v5", f"/playlist.m3u?token={TOKEN}"):
        with pytest.raises(urllib.error.HTTPError) as e:
            _get(srv, path)
        assert e.value.code == 403, path


def test_public_addresses_are_not_home():
    from dopeiptv.core import home_net
    assert not home_net.is_home_client("8.8.8.8")
    assert not home_net.is_home_client("2001:4860::8888")
    assert home_net.is_home_client("192.168.1.20") and home_net.is_home_client("10.0.5.1")


# -- the browser page ---------------------------------------------------------------------------

def _sha(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode() + "'"


def test_the_page_renders_and_its_csp_allows_exactly_its_own_code():
    from dopeiptv.i18n import tr
    html, csp = server_page.render({"bg": "#17171c", "accent": "#4c8dff", "text": "bad;}"},
                                   {"bg": "#ffffff"}, {k: tr(k) for k in server_page.WORDS})
    text = html.decode("utf-8")
    script = re.search(r"<script>(.*?)</script>", text, re.S).group(1)
    style = re.search(r"<style>(.*?)</style>", text, re.S).group(1)
    assert f"script-src {_sha(script)};" in csp and f"style-src {_sha(style)};" in csp
    assert "default-src 'none'" in csp and "connect-src 'self'" in csp
    assert "--accent:#4c8dff" in style and "bad;}" not in style, "#rrggbb only"
    assert "http" not in re.sub(r"connect-src 'self'", "", csp)
    assert not re.search(r"""(src|href)=["']https?:""", text), "nothing from elsewhere"
    for key in server_page.WORDS:
        assert tr(key) != key, f"{key} has no English text"


def test_the_page_is_served_with_its_csp(server):
    srv = server[0]
    r = _get(srv, f"/?token={TOKEN}")
    assert r.status == 200 and "script-src 'sha256-" in r.headers["Content-Security-Policy"]
    view = json.loads(_get(srv, "/api/settings", {"X-Dopeiptv-Token": TOKEN}).read())
    assert view["sources"][0]["id"] == "p1" and "--server" in view["command"]
    cats = json.loads(_get(srv, "/api/categories?source=p1", {"X-Dopeiptv-Token": TOKEN}).read())
    assert [c["name"] for c in cats["categories"]] == ["News"], "never hidden, locked or adult"


def test_the_page_says_how_a_source_comes_in_and_takes_nothing_typed(server, monkeypatch):
    """While the server has no source its page shows the terminal's two
    commands (dopeiptv/terminal.py) with a line each - shown, never run, and
    nothing typed there: the page is plain http on the home network."""
    from dopeiptv.i18n import tr
    html, _csp = server_page.render({"bg": "#101010"}, {"bg": "#ffffff"},
                                    {k: tr(k) for k in server_page.WORDS})
    text = html.decode("utf-8")
    section = re.search(r'<section id="sAdd" hidden>(.*?)</section>', text, re.S)
    assert section, "hidden until the settings say there is no source"
    assert not re.search(r"<(input|textarea|form|button)", section.group(1)), "nothing typed here"
    assert 'id="cPair"' in section.group(1) and 'id="cRestore"' in section.group(1)
    assert '$("sAdd").hidden = s.sources.length > 0;' in text
    for key in ("srv_add_title", "srv_add_hint", "srv_add_pair", "srv_add_restore"):
        assert key in server_page.WORDS
    # The commands as this copy runs them: the server's own with the flag.
    monkeypatch.setenv("APPIMAGE", "/opt/My Apps/dopeIPTV.AppImage")
    monkeypatch.setenv("APPDIR", "/tmp/.mount_dopeIPTVtest")
    monkeypatch.setattr(standby, "_this_process",
                        lambda: (True, "/tmp/.mount_dopeIPTVtest/usr/dopeiptv/dopeiptv"))
    assert hs.terminal_command("--pair") == '"/opt/My Apps/dopeIPTV.AppImage" --pair'
    monkeypatch.delenv("APPIMAGE")
    view = json.loads(_get(server[0], "/api/settings", {"X-Dopeiptv-Token": TOKEN}).read())
    assert view["add"] == {"pair": hs.terminal_command("--pair"),
                           "restore": hs.terminal_command("--restore")}
    assert view["add"]["pair"].endswith(" --pair") and "--server" not in view["add"]["pair"]


def test_the_page_says_what_sync_holds_back_and_takes_no_answer(server):
    """A host that syncs by itself (dopeiptv --server) counts the connection
    settings from sync that wait; the page says how many and the command that
    shows them - plain text, nothing to answer there."""
    from dopeiptv.i18n import tr
    srv, host = server[0], server[1]
    status = json.loads(_get(srv, "/api/status", {"X-Dopeiptv-Token": TOKEN}).read())
    assert "sync_held" not in status, "a host without it says nothing"
    host.sync_waiting = lambda: 3
    status = json.loads(_get(srv, "/api/status", {"X-Dopeiptv-Token": TOKEN}).read())
    assert status["sync_held"] == {"n": 3, "command": hs.terminal_command("--sync-review")}
    host.sync_waiting = lambda: 0
    status = json.loads(_get(srv, "/api/status", {"X-Dopeiptv-Token": TOKEN}).read())
    assert "sync_held" not in status
    html, _csp = server_page.render({"bg": "#101010"}, {"bg": "#ffffff"},
                                    {k: tr(k) for k in server_page.WORDS})
    text = html.decode("utf-8")
    section = re.search(r'<section id="sHeld" hidden>(.*?)</section>', text, re.S)
    assert section and not re.search(r"<(input|textarea|form|button)", section.group(1))
    assert "showHeld(st.sync_held);" in text and "{n}" in tr("srv_sync_held")


def test_the_page_changes_only_valid_settings(server):
    srv, host, _p, _pool = server
    body = json.dumps({"tuners": 2, "sources": {"p1": ["1"], "nope": []}}).encode()
    req = urllib.request.Request(_url(srv, "/api/settings"), data=body, method="POST",
                                 headers={"X-Dopeiptv-Token": TOKEN, "Content-Type": "application/json"})
    assert json.loads(OPENER.open(req, timeout=5).read())["ok"]
    assert host.saved[hs.K_TUNERS] == "2"
    assert json.loads(host.saved[hs.K_SOURCES]) == {"p1": ["1"]}
    with pytest.raises(ValueError):
        hs.changes_from_page({"port": 80}, ["p1"])


def test_the_page_refuses_the_api_s_port_and_the_app_s_other_servers_in_its_own_words(server):
    """As the API's PATCH refuses it: a port the API or another of the
    app's servers holds is not stored from the page; the page says so in
    its own words, the port it has refused only when it changes."""
    import dataclasses

    from dopeiptv.i18n import tr
    with pytest.raises(hs.PortRefused) as e:
        hs.changes_from_page({"port": 3676}, ["p1"], {3676}, 3675)
    assert e.value.code == "port_refused"
    assert hs.changes_from_page({"port": 3676}, ["p1"], {3676}, 3676) == {hs.K_PORT: "3676"}
    srv, host, _p, _pool = server
    srv.config = dataclasses.replace(srv.config, avoid=frozenset({41999}))
    host.saved.clear()
    body = json.dumps({"port": 41999, "tuners": 2}).encode()
    req = urllib.request.Request(_url(srv, "/api/settings"), data=body, method="POST",
                                 headers={"X-Dopeiptv-Token": TOKEN, "Content-Type": "application/json"})
    with pytest.raises(urllib.error.HTTPError) as got:
        OPENER.open(req, timeout=5)
    assert got.value.code == 400
    assert json.loads(got.value.read())["code"] == "port_refused"
    assert hs.K_PORT not in host.saved and hs.K_TUNERS not in host.saved, "nothing stored"
    # Where it listens is never a move: refused by no list.
    srv.config = dataclasses.replace(srv.config, avoid=frozenset({srv.port}))
    assert srv.port not in hs.refused_ports(srv)
    # The page says it in its own words, nothing stored: the field as typed.
    html, _csp = server_page.render({"bg": "#101010"}, {"bg": "#ffffff"},
                                    {k: tr(k) for k in server_page.WORDS})
    text = html.decode("utf-8")
    assert "hs_adm_port_refused" in server_page.WORDS
    assert "port_refused: W.hs_adm_port_refused" in text and "said[e.code] || W.srv_offline" in text
    assert 'typeof j.code === "string") e.code = j.code' in text


def test_the_page_never_stores_a_port_in_use_and_says_so(server):
    """A port another program holds on the server's computer: the page's
    save stores nothing (409 port_taken) and says it in its words; the
    server's own state is as it was. A free port is bound before the answer,
    which names it, and served on a moment later."""
    import socket

    from dopeiptv.i18n import tr
    srv, host, _p, _pool = server
    host.saved.clear()
    before = srv.port
    held = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        held.bind(("127.0.0.1", 0))
        held.listen(1)
        taken = held.getsockname()[1]
        body = json.dumps({"port": taken, "tuners": 2}).encode()
        req = urllib.request.Request(_url(srv, "/api/settings"), data=body, method="POST",
                                     headers={"X-Dopeiptv-Token": TOKEN,
                                              "Content-Type": "application/json"})
        with pytest.raises(urllib.error.HTTPError) as got:
            OPENER.open(req, timeout=5)
        assert got.value.code == 409 and json.loads(got.value.read())["code"] == "port_taken"
        assert host.saved == {}, "nothing stored"
        assert srv.port == before and srv.moving_to is None
        assert srv.error == "" and not srv.taken, "the server's own state untouched"
    finally:
        held.close()
    free = free_port()
    body = json.dumps({"port": free}).encode()
    req = urllib.request.Request(_url(srv, "/api/settings"), data=body, method="POST",
                                 headers={"X-Dopeiptv-Token": TOKEN, "Content-Type": "application/json"})
    assert json.loads(OPENER.open(req, timeout=5).read())["port"] == free
    assert wait_until(lambda: srv.port == free and srv.moving_to is None, 3.0)
    html, _csp = server_page.render({"bg": "#101010"}, {"bg": "#ffffff"},
                                    {k: tr(k) for k in server_page.WORDS})
    assert "hs_adm_port_taken" in server_page.WORDS
    assert "port_taken: W.hs_adm_port_taken" in html.decode("utf-8")


# -- the HDHomeRun discovery on UDP ---------------------------------------------------------------

def test_device_ids_pass_libhdhomerun_s_checksum():
    for _ in range(50):
        dev = hdhr.new_device_id()
        assert re.fullmatch(r"[0-9A-F]{8}", dev) and hdhr.valid_device_id(dev)
        wrong = dev[:-1] + format((int(dev[-1], 16) + 1) % 16, "X")
        assert not hdhr.valid_device_id(wrong)


def test_the_discovery_answer_as_a_client_reads_it():
    from dopeiptv.providers.hdhomerun import discover_packet, parse_reply
    dev = hdhr.new_device_id()
    assert hdhr.wants(discover_packet(), dev)
    assert not hdhr.wants(hdhr.frame(hdhr.TYPE_DISCOVER_REQ,
                                     hdhr._tlv(hdhr.TAG_DEVICE_TYPE, (5).to_bytes(4, "big"))), dev)
    assert not hdhr.wants(hdhr.frame(hdhr.TYPE_DISCOVER_REQ,
                                     hdhr._tlv(hdhr.TAG_DEVICE_ID, (0x12345678).to_bytes(4, "big"))), dev)
    data = hdhr.reply(dev, 3, "http://192.168.1.5:3675")
    # The frame: type 3, the payload's length, its tags, CRC32 little-endian.
    assert data[:2] == b"\x00\x03"
    assert int.from_bytes(data[2:4], "big") == len(data) - 8
    import zlib
    assert int.from_bytes(data[-4:], "little") == zlib.crc32(data[:-4])
    got = parse_reply(data, "192.168.1.5")
    assert got == {"server": "http://192.168.1.5:3675", "kind": "hdhomerun",
                   "device_id": dev, "storage": False}
    tags = hdhr.tags(data)[1]
    assert tags[hdhr.TAG_TUNER_COUNT] == [b"\x03"]
    assert tags[hdhr.TAG_LINEUP_URL] == [b"http://192.168.1.5:3675/lineup.json"]
    assert tags[hdhr.TAG_DEVICE_TYPE] == [b"\x00\x00\x00\x01"]
    long = hdhr._tlv(hdhr.TAG_BASE_URL, b"x" * 200)
    assert long[1] == (200 & 0x7F) | 0x80 and long[2] == 200 >> 7


def test_the_responder_answers_a_broadcast_on_the_network():
    from dopeiptv.providers.hdhomerun import discover_packet, parse_reply
    dev = hdhr.new_device_id()
    r = hdhr.Responder(lambda ip: (dev, 2, f"http://{ip}:3675"), port=0, host="127.0.0.1")
    assert r.start()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.settimeout(3)
        s.sendto(discover_packet(), ("127.0.0.1", r.port))
        data, _addr = s.recvfrom(2048)
        assert parse_reply(data, "127.0.0.1")["device_id"] == dev
        s.sendto(b"\x00\x02\x00\x00garbage", ("127.0.0.1", r.port))
        with pytest.raises(socket.timeout):
            s.recvfrom(2048)                     # nothing for a broken packet
    finally:
        s.close()
        r.stop()


def test_a_request_line_that_is_no_address_is_answered_not_raised(server, caplog):
    """urlsplit raises ValueError for "http://[x/": it came out of the
    request's thread, which closed the connection with no answer and wrote
    a line in the log for every such request any device at home sent."""
    import logging
    srv, _host, _provider, _pool = server
    caplog.set_level(logging.INFO, logger="dopeiptv")
    for _ in range(3):
        s = socket.create_connection(("127.0.0.1", srv.port), timeout=5)
        try:
            s.sendall(b"GET http://[bad/ HTTP/1.0\r\n\r\n")
            answer = s.recv(4096)
        finally:
            s.close()
        assert answer.startswith(b"HTTP/1.0 400 ")
    assert "a request failed" not in caplog.text


def test_the_tuner_names_nothing_watched_privately_and_never_the_app(server, caplog):
    # Rule 4: with this computer's own viewing private, a device's stream
    # and its refusal are logged without the channel's name or address, and
    # a device asking for the channel on screen whose picture the player
    # gave up on gets a session of its own - the player's dead one left
    # untouched, one connection - its answers saying nothing of the app.
    import logging

    from dopeiptv.core import privacy
    srv, _host, provider, pool = server
    caplog.set_level(logging.INFO, logger="dopeiptv")
    a = _watch(srv, f"/stream/p1/1?token={TOKEN}")
    s = srv.restream.session_of("p1", "1")
    pool.adopt(s)
    privacy.set_private(True)
    privacy.playback_started("live", 1)
    since = len(caplog.records)
    try:
        s.ingest.stop(wait=10.0)             # its thread ended, so it says nothing after
        s.ingest.state = "failed"            # its connection gave up, the player too
        a.close()
        b = _watch(srv, f"/stream/p1/1?token={TOKEN}")
        try:
            assert pool.active is s and s.state == "failed", "the player's left as it was"
            assert provider.open_now == 1, "one connection: the dead one holds none"
            with pytest.raises(urllib.error.HTTPError) as e:
                _get(srv, "/auto/v1")        # channel 3 at one tuner
            body = e.value.read().decode()
            assert e.value.code == 503 and "app" not in body
        finally:
            b.close()
    finally:
        privacy.set_private(False)
        privacy.playback_stopped()
    said = "\n".join(r.getMessage() for r in caplog.records[since:])
    assert "server: <private> to 127.0.0.1" in said
    assert "server: <private> for 127.0.0.1 refused" in said
    for word in ("One", "Three", "/live/"):
        assert word not in said, said


def test_the_tuner_names_the_channel_as_its_line_is_written(server, caplog):
    # Private viewing of the channel begun while the tuner asked the box
    # and waited for the first bytes: its lines - a stream and a refusal -
    # name neither the channel nor its address, as the restream's do.
    import logging

    from dopeiptv.core import privacy
    from dopeiptv.core import restream as rs
    srv, _host, _provider, _pool = server
    caplog.set_level(logging.INFO, logger="dopeiptv")
    real = srv.restream.watch
    refuse = [False]

    def watch(*a, **k):
        privacy.set_private(True)
        privacy.playback_started("live", 1)     # the person tunes to it privately now
        if refuse[0]:
            raise rs.Busy(rs.TUNERS, "all tuners in use")
        return real(*a, **k)
    srv.restream.watch = watch
    since = len(caplog.records)
    try:
        _watch(srv, f"/stream/p1/1?token={TOKEN}").close()
        privacy.set_private(False)
        privacy.playback_stopped()
        refuse[0] = True
        with pytest.raises(urllib.error.HTTPError):
            _get(srv, f"/stream/p1/1?token={TOKEN}")
    finally:
        srv.restream.watch = real
        privacy.set_private(False)
        privacy.playback_stopped()
    said = "\n".join(r.getMessage() for r in caplog.records[since:])
    assert "server: <private> to 127.0.0.1" in said
    assert "server: <private> for 127.0.0.1 refused" in said
    for word in ("One", "/live/"):
        assert word not in said, said


def test_the_responder_goes_on_after_an_error_on_its_socket():
    """Windows hands a UDP socket the "port unreachable" that came back for
    an answer it sent - the asker closed its port - as an error from its
    next recvfrom (WSAECONNRESET). The loop ended on any OSError: one
    device asking and leaving turned discovery off until the next start."""
    from dopeiptv.providers.hdhomerun import discover_packet, parse_reply
    dev = hdhr.new_device_id()
    r = hdhr.Responder(lambda ip: (dev, 2, f"http://{ip}:3675"), port=0, host="127.0.0.1",
                       allowed=lambda _ip: True)
    sent: list[bytes] = []

    class Sock:
        def __init__(self) -> None:
            self.calls = 0

        def recvfrom(self, _n):
            self.calls += 1
            if self.calls == 1:
                raise ConnectionResetError(10054, "an existing connection was forcibly closed")
            if self.calls == 2:
                return discover_packet(), ("127.0.0.1", 50000)
            r._stop.set()
            raise socket.timeout()

        def sendto(self, data, _addr):
            sent.append(data)

        def close(self):
            pass

    r._sock = Sock()
    t = threading.Thread(target=r._run, daemon=True)
    t.start()
    t.join(5)
    assert not t.is_alive()
    assert sent and parse_reply(sent[0], "127.0.0.1")["device_id"] == dev
    # A socket that only ever fails is given up, not spun on.
    r2 = hdhr.Responder(lambda ip: (dev, 2, "http://x"), port=0, allowed=lambda _ip: True)

    class Dead:
        calls = 0

        def recvfrom(self, _n):
            Dead.calls += 1
            raise OSError(9, "bad file descriptor")

    r2._sock = Dead()
    r2.ERROR_WAIT = 0.0
    t = threading.Thread(target=r2._run, daemon=True)
    t.start()
    t.join(5)
    assert not t.is_alive() and Dead.calls == r2.ERRORS_MOST


# -- without a window ----------------------------------------------------------------------------

def _env(tmp_path: Path) -> dict[str, str]:
    env = dict(os.environ, HOME=str(tmp_path), XDG_CONFIG_HOME=str(tmp_path / "config"),
               XDG_CACHE_HOME=str(tmp_path / "cache"), XDG_DATA_HOME=str(tmp_path / "data"),
               DOPEIPTV_LOG="info", QT_QPA_PLATFORM="offscreen")
    env.pop("DOPEIPTV_LOG_FILE", None)
    return env


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM")
def test_headless_starts_answers_and_stops_on_sigterm(tmp_path):
    proc = subprocess.Popen([sys.executable, str(ROOT / "dopeiptv.py"), "--server", "--port", "0",
                             "--no-discovery"], cwd=str(tmp_path), env=_env(tmp_path),
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    port = None
    lines: list[str] = []
    try:
        end = time.monotonic() + 30
        while time.monotonic() < end and proc.poll() is None:
            line = proc.stderr.readline()
            lines.append(line)
            m = re.search(r"server: listening on port (\d+)", line)
            if m:
                port = int(m.group(1))
                break
        assert port, "".join(lines)
        # A new install's tuner wants its token: nobody is let in without it.
        with pytest.raises(urllib.error.HTTPError) as e:
            OPENER.open(f"http://127.0.0.1:{port}/discover.json", timeout=5)
        assert e.value.code == 401
        proc.send_signal(signal.SIGTERM)
        out = proc.communicate(timeout=20)[1]
        assert proc.returncode == 0, out
        assert "server: done" in out
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM")
def test_standby_listens_on_this_computer_alone(tmp_path):
    proc = subprocess.Popen([sys.executable, str(ROOT / "dopeiptv.py"), "--server", "--standby"],
                            cwd=str(tmp_path), env=_env(tmp_path),
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    lines: list[str] = []
    try:
        end = time.monotonic() + 30
        while time.monotonic() < end and proc.poll() is None:
            line = proc.stderr.readline()
            lines.append(line)
            if "server: in standby" in line:
                break
        said = "".join(lines)
        assert "server: in standby" in said, said
        port = int(re.findall(r"server: listening on port (\d+)", said)[-1])
        assert port != hs.DEFAULT_PORT, "any free port: the window's own server may hold its own"
        with pytest.raises(urllib.error.HTTPError):
            OPENER.open(f"http://127.0.0.1:{port}/discover.json", timeout=5)
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(("192.0.2.1", 9))     # no packet: the address a route would use
            lan = probe.getsockname()[0]
        except OSError:
            lan = ""
        finally:
            probe.close()
        if lan and not lan.startswith("127."):
            with pytest.raises(OSError):
                socket.create_connection((lan, port), timeout=3).close()
        proc.send_signal(signal.SIGTERM)
        assert proc.communicate(timeout=20)[1] is not None and proc.returncode == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_a_standby_server_that_cannot_record_ends_at_once(tmp_path):
    """Its recorder is all it is for: with none - the recordings' claims
    cannot be kept - it stayed, a server on loopback recording nothing, for
    as long as nobody ended it. The window that started it sees it gone and
    stays open, as when standby does not come up."""
    claims = tmp_path / "config" / "dopeiptv" / "recording-claims"
    claims.parent.mkdir(parents=True)
    claims.write_text("not a folder")
    r = subprocess.run([sys.executable, str(ROOT / "dopeiptv.py"), "--server", "--standby"],
                       cwd=str(tmp_path), env=_env(tmp_path), capture_output=True, text=True,
                       timeout=60)
    assert r.returncode == 0, r.stderr
    assert "standby ends" in r.stderr and "server: done" in r.stderr


_NO_WIDGETS = r"""
import os, signal, sys, threading, time
def later():
    time.sleep(2.0)
    bad = [m for m in ("PyQt6.QtWidgets", "PyQt6.QtGui", "PyQt6.QtOpenGLWidgets", "mpv")
           if m in sys.modules]
    sys.stdout.write("LOADED %r\n" % bad)
    sys.stdout.flush()
    os.kill(os.getpid(), signal.SIGTERM)
threading.Thread(target=later, daemon=True).start()
from dopeiptv.launcher import main
sys.argv = ["dopeiptv", "--server", "--port", "0", "--no-discovery"]
sys.exit(main())
"""


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM")
def test_headless_imports_no_widget_and_no_player(tmp_path):
    r = subprocess.run([sys.executable, "-c", _NO_WIDGETS], cwd=str(ROOT), env=_env(tmp_path),
                       capture_output=True, text=True, timeout=60)
    assert "LOADED []" in r.stdout, r.stdout + r.stderr
    assert r.returncode == 0, r.stderr


# -- an adaptive (HLS) channel, through ffmpeg ---------------------------------------------------

@pytest.mark.skipif(not __import__("shutil").which("ffmpeg"), reason="needs ffmpeg")
def test_an_hls_channel_is_restreamed_as_ts_over_one_connection(tmp_path):
    seg = tmp_path / "seg.ts"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=96x64:rate=10",
                    "-t", "2", "-c:v", "mpeg2video", "-f", "mpegts", str(seg)], check=True, timeout=60)
    data = seg.read_bytes()
    asked: list[str] = []
    # Long enough to be a run that streamed (over the ingest's GOOD_BYTES),
    # and sent as a server sends it, a segment at a time: three short
    # segments ended within a second as a failed try, and the playlist was
    # asked for again while the test still counted.
    from dopeiptv.core.dvr_ingest import Ingest
    segments = Ingest.GOOD_BYTES // len(data) * 4 + 4

    class Hls(BaseHTTPRequestHandler):
        def log_message(self, *a) -> None:
            pass

        def do_GET(self) -> None:
            asked.append(self.path)
            if self.path.endswith(".m3u8"):
                body = ("#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:2\n#EXT-X-MEDIA-SEQUENCE:0\n"
                        + "".join(f"#EXTINF:2.0,\nseg{i}.ts\n" for i in range(segments))
                        + "#EXT-X-ENDLIST\n").encode()
                ctype = "application/vnd.apple.mpegurl"
            else:
                time.sleep(0.1)
                body, ctype = data, "video/mp2t"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    web = ThreadingHTTPServer(("127.0.0.1", 0), Hls)
    threading.Thread(target=web.serve_forever, daemon=True).start()

    class HlsClient(FakeClient):
        def live_url(self, sid, fmt="ts"):
            return f"http://127.0.0.1:{web.server_address[1]}/hls/index.m3u8"

    pool = DvrPool(tmp_path / "dvr", 60.0, 10**9, min_free=0)
    cfg = hs.Config(open=hs.OPEN_HOME, port=0, token=TOKEN, device_id=hdhr.new_device_id())
    srv = hs.HomeServer(Host(pool), cfg, bind="127.0.0.1", discovery_port=0,
                        make_client=lambda _pl: HlsClient("http://x.invalid"))
    srv.start()
    try:
        r = _get(srv, f"/stream/p1/1?token={TOKEN}")
        got = r.read(188 * 20)
        r.close()
        assert got[:1] == b"\x47" and got[188:189] == b"\x47", "MPEG-TS, packet by packet"
        assert asked[0] == "/hls/index.m3u8" and asked.count("/hls/index.m3u8") == 1
    finally:
        srv.stop()
        pool.close_all(wait=2.0)
        web.shutdown()
        web.server_close()


# -- the player's side ----------------------------------------------------------------------------

def _player(monkeypatch, tmp_path):
    from dopeiptv.media import dvr_player

    monkeypatch.setattr(dvr_player, "dvr_base", lambda: tmp_path / "dvr")

    class Settings(dict):
        def value(self, key, default=None):
            return self.get(key, default)

    class Player(dvr_player.DvrPlayerMixin):
        def __init__(self) -> None:
            # The player's own way (Nerd > Player): no buffer of the app's.
            self._settings = Settings(nerd_enabled="true", nerd_rewind_player="true")

        def _live_rewind_minutes(self) -> int:
            return 0
    return Player()


def test_without_server_mode_the_player_has_no_hook():
    from dopeiptv.media.dvr_player import DvrPlayerMixin
    assert DvrPlayerMixin.live_hook is None


def test_the_player_keeps_the_pool_the_server_reads_while_its_buffer_is_off(monkeypatch, tmp_path):
    p = _player(monkeypatch, tmp_path)
    pool = p.dvr_pool_for_server(120.0)
    assert pool is p._dvr_pool and pool.keep_seconds == 120.0
    pool.shared = True
    assert p._dvr_start("http://p.invalid/live/1.ts", "live:1") is None
    assert p._dvr_pool is pool, "the server reads from it: not closed"
    pool.shared = False
    p._dvr_start("http://p.invalid/live/1.ts", "live:1")
    assert p._dvr_pool is None, "the buffer off and no server: closed as before"


def test_the_player_adopts_the_server_s_session(monkeypatch, tmp_path, provider):
    p = _player(monkeypatch, tmp_path)
    pool = p.dvr_pool_for_server(120.0)
    url = f"http://127.0.0.1:{provider.server_address[1]}/live/1.ts"
    s = pool.acquire(url, "srv:p1\x1f1", SERVER)
    try:
        local = p._dvr_adopt(s)
        assert local and local.startswith("http://127.0.0.1:") and local.endswith("/live.ts")
        assert pool.active is s and p._dvr is s
        assert wait_until(lambda: provider.connections == {"/live/1.ts": 1}, 5)
        p._end_dvr()                            # the person zaps away: the server keeps it
        assert s.streaming and pool.active is None
        pool.let_go(s, SERVER)
        assert s.frozen, "nobody reads it any more: its connection closes"
        assert provider.connections == {"/live/1.ts": 1}
    finally:
        pool.close_all(wait=2.0)


# -- what devices are never given, and channels the server cannot carry ----------------------------

def _serving(tmp_path, client):
    pool = DvrPool(tmp_path / "dvr", 60.0, 10**9, min_free=0)
    cfg = hs.Config(open=hs.OPEN_HOME, port=0, token=TOKEN, device_id=hdhr.new_device_id())
    srv = hs.HomeServer(Host(pool), cfg, bind="127.0.0.1", discovery_port=0,
                        make_client=lambda _pl: client,
                        guide_path=lambda pid: str(tmp_path / f"epg_{pid}.xml"))
    srv.start()
    return srv, pool


def test_logos_with_a_login_or_a_token_never_reach_a_device(tmp_path):
    from dopeiptv.services.share import public_logo

    class Logos(FakeClient):
        def live_streams(self, _cat=None):
            return [{"stream_id": 1, "name": "Box", "category_id": "1", "num": 1,
                     "epg_channel_id": "box.tv",
                     "stream_icon": "http://root:box-secret@192.168.1.9/picon/1_0_19.png"},
                    {"stream_id": 2, "name": "Plex", "category_id": "1", "num": 2,
                     "stream_icon": "http://192.168.1.8:32400/photo/:/transcode?url=%2Fx"
                                    "&X-Plex-Token=plex-secret"},
                    {"stream_id": 3, "name": "Picon", "category_id": "1", "num": 3,
                     "stream_icon": "/home/someone/picons/3.png"},
                    {"stream_id": 4, "name": "Plain", "category_id": "1", "num": 4,
                     "stream_icon": "https://logos.example/4.png"}]

    (tmp_path / "epg_p1.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?><tv><channel id="box.tv"><display-name>Box</display-name>'
        '<icon src="http://root:box-secret@192.168.1.9/picon/guide.png"/></channel>'
        # A programme's pictures and links as a box's or a media server's
        # guide carries them: the login or the token in the address.
        '<programme start="20261114200000 +0100" stop="20261114213000 +0100" channel="box.tv">'
        '<title>News</title><icon src="http://root:box-secret@192.168.1.9/p.png"/>'
        "<url>http://192.168.1.8:32400/x?X-Plex-Token=plex-secret</url>"
        '<image>http://jf.lan:8096/i?api_key=jf-secret</image>'
        '<icon src="https://logos.example/4.png"/></programme></tv>',
        encoding="utf-8")
    srv, pool = _serving(tmp_path, Logos("http://x.invalid"))
    try:
        m3u = _get(srv, f"/playlist.m3u?token={TOKEN}").read().decode()
        guide = _get(srv, f"/xmltv.xml?token={TOKEN}").read().decode()
        assert "<title>News</title>" in guide and "https://logos.example/4.png\" /></programme>" in guide
        for text in (m3u, guide):
            assert "secret" not in text and "/home/someone" not in text
            assert "https://logos.example/4.png" in text, "a logo without a login stays"
    finally:
        srv.stop()
        pool.close_all(wait=2.0)
    assert public_logo("https://logos.example/4.png") == "https://logos.example/4.png"
    assert public_logo("http://u:p@box/picon.png") == ""
    assert public_logo("file:///tmp/x.png") == "" and public_logo(None) == ""


def test_a_channel_whose_provider_sends_a_page_is_not_asked_again_for_every_try(tmp_path, provider):
    class Expired(FakeClient):
        def live_url(self, sid, fmt="ts"):
            return f"{self.base}/page/{sid}.ts"

    srv, pool = _serving(tmp_path, Expired(f"http://127.0.0.1:{provider.server_address[1]}"))
    srv.restream.TICK = 0.1
    try:
        for _try in range(4):                   # a TV's app trying again by itself
            with pytest.raises(urllib.error.HTTPError) as e:
                _get(srv, "/auto/v5")
            assert e.value.code == 503
            assert e.value.headers["X-HDHomeRun-Error"] == "807 No Video Data"
        assert provider.connections == {"/page/1.ts": 1}, "the page asked for once, not each time"
    finally:
        srv.stop()
        pool.close_all(wait=2.0)


def test_an_address_the_server_cannot_read_is_refused_at_once(tmp_path):
    class SatIp(FakeClient):
        def live_url(self, sid, fmt="ts"):
            return "rtsp://192.168.1.7:554/?src=1&freq=11494&pol=h&msys=dvbs2&sr=22000&pids=0"

    srv, pool = _serving(tmp_path, SatIp("http://x.invalid"))
    try:
        began = time.monotonic()
        with pytest.raises(urllib.error.HTTPError) as e:
            _get(srv, "/auto/v5")
        assert e.value.code == 503 and e.value.headers["X-HDHomeRun-Error"] == "807 No Video Data"
        assert "rtsp" in e.value.read().decode()
        assert time.monotonic() - began < 5, "said at once, not after the buffer's five tries"
        assert srv.restream.in_use() == 0 and not pool.sessions
    finally:
        srv.stop()
        pool.close_all(wait=2.0)


def test_the_command_to_start_it_in_the_flatpak_is_the_host_s(monkeypatch):
    monkeypatch.delenv("APPIMAGE", raising=False)
    monkeypatch.setenv("FLATPAK_ID", "io.github.slimture.dopeIPTV")
    assert hs.launch_command() == "flatpak run io.github.slimture.dopeIPTV --server"
    monkeypatch.delenv("FLATPAK_ID")
    assert hs.launch_command().endswith("--server")


def test_a_port_already_taken_leaves_no_thread_running(tmp_path):
    from PyQt6.QtCore import QSettings

    from dopeiptv.ui import mw_server

    blocker = socket.socket()
    blocker.bind(("0.0.0.0", 0))
    blocker.listen(1)
    port = blocker.getsockname()[1]
    settings = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    settings.setValue("nerd_server_port", str(port))
    pool = DvrPool(tmp_path / "dvr", 60.0, 10**9, min_free=0)

    class Player:
        live_hook = None

        def dvr_pool_for_server(self, _keep):
            return pool

    class Window(mw_server._ServerMixin):
        def __init__(self) -> None:
            self.settings, self.player, self.told = settings, Player(), []

        def _show_toast(self, text, _ms) -> None:
            self.told.append(text)

        def _show_action_toast(self, text, _ms, _act, label=None, decide=False) -> None:
            self.told.append(text)

    def ticking() -> int:
        return sum(1 for t in threading.enumerate() if t.name == "restream" and t.is_alive())

    def told() -> bool:
        # The note comes once it is known whose the port is (off the
        # window's thread, handed to it).
        from PyQt6.QtCore import QCoreApplication
        if QCoreApplication.instance() is not None:
            QCoreApplication.processEvents()
        return bool(w.told)

    before = ticking()
    w = Window()
    try:
        w._server_start()
        assert w._home is None and not pool.shared
        assert wait_until(told, 10), "the note came"
        # At most as many as before: a restream an earlier test let go may
        # still be ending when this one starts, and goes meanwhile.
        assert wait_until(lambda: ticking() <= before, 5), "the failed server's restream stopped"
    finally:
        blocker.close()


def test_a_zap_under_way_never_gives_a_device_the_channel_before():
    """The window sets the item it plays some way before the player leaves
    the session of the channel before it: the restream must not take that
    session for the new channel (a device, then the player, saw the old
    channel under the new one's name)."""
    from dopeiptv.ui import mw_server

    class Session:
        streaming = True

        def __init__(self, key: str) -> None:
            self.key = key

    class Window:
        def __init__(self, item: dict, dvr: Session) -> None:
            self._playing_item, self.player = item, type("P", (), {"_dvr": dvr})()

        _item_key = staticmethod(lambda it: it.get("stream_id"))

        def _conn_player_source(self) -> str:
            return "p1"

    def asked(item: dict, dvr: Session):
        return mw_server._WindowHost(Window(item, dvr), None).app_session("p1", "2")

    one, two = Session("live:1"), Session("live:2")
    assert asked({"stream_id": 2}, one) is None, "channel 1's session, while the zap to 2 is under way"
    assert asked({"stream_id": 2}, two) is two
    adopted = Session("srv:p1\x1f2")
    assert asked({"stream_id": 2}, adopted) is adopted, "the server's own, played by the player"


# -- the tuner's endpoints: this computer's own networks only --------------------------------------

def test_the_tuner_answers_only_this_computer_s_own_networks():
    from ipaddress import ip_network

    from dopeiptv.core import home_net

    reads: list[int] = []
    now = [100.0]

    def networks():
        reads.append(1)
        return [ip_network("192.168.1.0/24"), ip_network("fe80::/64"),
                ip_network("2001:db8:5::/64")]

    local = home_net.LocalNetworks(networks, lambda: ["192.168.20.7"], clock=lambda: now[0])
    for ok in ("127.0.0.1", "::1", "192.168.1.77", "::ffff:192.168.1.9", "fe80::1%eth0",
               "192.168.20.7"):
        assert local.allows(ok), ok
    for refused in ("192.168.2.5", "10.0.0.5", "172.16.3.4", "100.64.1.2", "8.8.8.8",
                    "2001:db8:6::1", "fd00::5", "", "nonsense",
                    "2001:db8:5::42"):          # an own network, but a public one
        assert not local.allows(refused), refused
    assert local.allows("10.1.2.3", own="10.1.2.3"), "this computer, at an address of its own"
    assert len(reads) == 1, "kept, not read for every request"
    now[0] += home_net.LOCAL_RETRY + 1
    assert not local.allows("10.0.0.5") and len(reads) == 2, "an address outside: read again"
    assert not local.allows("10.0.0.6") and len(reads) == 2, "but not for every one"
    now[0] += home_net.LOCAL_TTL + 1
    assert local.allows("192.168.1.5") and len(reads) == 3, "kept only a while"


def test_this_computer_s_own_networks_are_read_without_qt():
    from dopeiptv.core import home_net
    from dopeiptv.core.remote_api import lan_addresses

    import ipaddress
    nets = home_net.own_networks()
    for a in lan_addresses():
        assert any(ipaddress.ip_address(a) in n for n in nets), (a, nets)
    code = ("import sys; from dopeiptv.core import home_net; home_net.own_networks(); "
            "print('PyQt6.QtNetwork' in sys.modules, 'PyQt6.QtGui' in sys.modules)")
    r = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), capture_output=True,
                       text=True, timeout=60)
    assert r.stdout.split() == ["False", "False"], r.stdout + r.stderr
    if sys.platform.startswith("linux"):
        from PyQt6 import QtNetwork
        v4 = {a.address.network for a in home_net._linux_addresses() if a.address.version == 4}
        assert v4 == {a.address.network for a in home_net._qt_addresses(QtNetwork) if a.address.version == 4}


def test_only_own_networks_of_the_home_stand_for_it():
    """A VPN's subnet, a public network (a modem in bridge mode), carrier
    NAT's and a 10/8 netmask are not the home: their other users would get
    the tuner, which needs no token. the other networks at home still let one in."""
    from ipaddress import ip_network

    from dopeiptv.core import home_net

    for ok in ("192.168.1.0/24", "10.0.0.0/16", "172.16.5.0/24", "169.254.0.0/16",
               "192.168.1.5/32", "fe80::/64", "fd12:3456:789a:1::/64"):
        assert home_net.trusted(ip_network(ok)), ok
    for bad in ("10.0.0.0/8", "172.16.0.0/12", "100.64.0.0/10", "100.101.102.0/24",
                "203.0.113.0/24", "198.51.100.0/22", "2001:db8:5::/64", "fc00::/7",
                "127.0.0.0/8"):
        assert not home_net.trusted(ip_network(bad)), bad
    nets = [ip_network("192.168.1.0/24"), ip_network("203.0.113.0/24"),
            ip_network("100.64.0.0/10"), ip_network("10.0.0.0/8")]
    local = home_net.LocalNetworks(lambda: nets, lambda: ["100.101.102.103"])
    assert local.allows("192.168.1.20")
    for refused in ("203.0.113.9", "100.64.7.7", "10.200.1.1"):
        assert not local.allows(refused), refused
    assert local.allows("100.101.102.103"), "listed by the person in the other networks at home"
    assert local.allows("127.0.0.1") and local.allows("::1"), "loopback, always"


def _fake_qt(ifaces):
    from types import SimpleNamespace

    class Flag:
        IsUp, IsPointToPoint = 1, 2

    class Kind:
        Ethernet, Wifi, Ppp, Virtual, Unknown = "eth", "wifi", "ppp", "virtual", "unknown"

    def entry(text):
        ip, prefix = text.split("/")
        return SimpleNamespace(ip=lambda: SimpleNamespace(toString=lambda: ip),
                               prefixLength=lambda: int(prefix))

    def iface(name, kind, flags, addrs):
        return SimpleNamespace(name=lambda: name, type=lambda: getattr(Kind, kind),
                               flags=lambda: flags,
                               addressEntries=lambda: [entry(a) for a in addrs])

    class QNetworkInterface:
        InterfaceFlag, InterfaceType = Flag, Kind

        @staticmethod
        def allInterfaces():
            return [iface(*i) for i in ifaces]

    return SimpleNamespace(QNetworkInterface=QNetworkInterface)


def test_a_tunnel_s_network_is_not_an_own_network_as_qt_reads_them():
    from ipaddress import ip_network

    from dopeiptv.core import home_net

    up, p2p = 1, 2
    qt = _fake_qt([("eth0", "Ethernet", up, ["192.168.1.5/24", "fe80::1/64"]),
                   ("wlan0", "Wifi", up, ["192.168.50.3/24"]),
                   ("eth1", "Ethernet", 0, ["192.168.9.3/24"]),           # down
                   ("tun0", "Unknown", up | p2p, ["10.8.0.6/24"]),        # OpenVPN
                   ("wg0", "Unknown", up | p2p, ["10.6.0.2/24"]),         # WireGuard
                   ("utun4", "Unknown", up, ["fd7a:115c:a1e0::1/64"]),    # macOS
                   ("tap0", "Ethernet", up, ["10.9.0.2/24"]),             # OpenVPN tap
                   ("ztabcdef", "Ethernet", up, ["10.147.17.5/24"]),      # ZeroTier
                   ("tailscale0", "Unknown", up, ["100.101.102.103/32"]),
                   ("gre1", "Virtual", up, ["10.20.0.1/30"]),
                   ("ppp0", "Ppp", up, ["10.64.64.64/32"]),
                   ("tunnel_32512", "Ethernet", up, ["10.7.0.2/24"])])   # Windows' name
    assert {a.address.network for a in home_net._qt_addresses(qt)} == {
        ip_network("192.168.1.0/24"), ip_network("fe80::/64"), ip_network("192.168.50.0/24")}


def test_own_addresses_keep_the_address_and_its_interface_s_name(monkeypatch):
    """What the home server announces of itself (services/server_mdns.py,
    the pairing QR) is this computer's own address, not only its network;
    a tunnel's is left out as from the networks."""
    import sys
    from ipaddress import ip_interface

    from dopeiptv.core import home_net

    up, p2p = 1, 2
    qt = _fake_qt([("eth0", "Ethernet", up, ["192.168.1.5/24", "fe80::1/64"]),
                   ("tun0", "Unknown", up | p2p, ["10.8.0.6/24"])])
    assert home_net._qt_addresses(qt) == [
        home_net.OwnAddress("eth0", ip_interface("192.168.1.5/24")),
        home_net.OwnAddress("eth0", ip_interface("fe80::1/64"))]
    monkeypatch.setitem(sys.modules, "PyQt6.QtNetwork", qt)
    assert [str(a.address.ip) for a in home_net.own_addresses()] == ["192.168.1.5", "fe80::1"]
    assert home_net.own_networks() == [ip_interface("192.168.1.5/24").network,
                                       ip_interface("fe80::1/64").network]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux's own interface lists")
def test_a_tunnel_s_network_is_not_an_own_network_as_linux_reads_them(tmp_path, monkeypatch):
    import fcntl
    import struct
    from ipaddress import ip_network

    from dopeiptv.core import home_net

    up, p2p = 0x1, 0x10
    ifaces = {"lo": (up | 0x8, "127.0.0.1", "255.0.0.0"),
              "eth0": (up, "192.168.1.5", "255.255.255.0"),
              "br0": (up, "10.0.10.2", "255.255.255.0"),        # a bridge holds the LAN
              "tun0": (up | p2p, "10.8.0.6", "255.255.255.0"),
              "wg0": (up | p2p, "10.6.0.2", "255.255.255.0"),
              "tap0": (up, "10.9.0.2", "255.255.255.0"),
              "tailscale0": (up | p2p, "100.101.102.103", "255.255.255.255"),
              "ppp0": (up | p2p, "81.2.3.4", "255.255.255.255")}

    def ioctl(_fd, req, buf):
        flags, addr, mask = ifaces[buf[:16].split(b"\0", 1)[0].decode()]
        if req == home_net._SIOCGIFFLAGS:
            return buf[:16] + struct.pack("H", flags) + buf[18:]
        return buf[:20] + socket.inet_aton(addr if req == home_net._SIOCGIFADDR else mask) \
            + buf[24:]

    inet6 = tmp_path / "if_inet6"
    inet6.write_text("fe800000000000000000000000000001 02 40 20 80 eth0\n"
                     "fd000000000000080000000000000006 05 40 00 80 tun0\n"
                     "fdaa0000000000000000000000000002 06 40 00 80 wg0\n"
                     "fd7a115ca1e0ab120000000000000001 07 80 00 80 tailscale0\n")
    monkeypatch.setattr(socket, "if_nameindex", lambda: list(enumerate(ifaces, 1)))
    monkeypatch.setattr(fcntl, "ioctl", ioctl)
    monkeypatch.setattr(home_net, "_IF_INET6", str(inet6))
    assert {a.address.network for a in home_net._linux_addresses()} == {
        ip_network("127.0.0.0/8"), ip_network("192.168.1.0/24"), ip_network("10.0.10.0/24"),
        ip_network("fe80::/64")}


def test_the_tuner_s_endpoints_are_refused_beyond_its_own_networks(server, monkeypatch):
    srv = server[0]

    class Elsewhere:
        def allows(self, _address, _own=""):
            return False

    monkeypatch.setattr(srv, "local", Elsewhere())
    for path in ("/discover.json", "/lineup.json", "/lineup_status.json", "/device.xml",
                 "/lineup.post", "/auto/v5"):
        with pytest.raises(urllib.error.HTTPError) as e:
            _get(srv, path)
        assert e.value.code == 403, path
    assert _get(srv, f"/playlist.m3u?token={TOKEN}").status == 200, "the token's routes as before"


def test_a_web_page_cannot_drive_the_tuner(server):
    """A page in a browser here asks the tuner by an IP address (an <img>, a
    no-cors fetch: sent without asking) - refused, no connection opened;
    Plex, Jellyfin, VLC and a person typing the address send neither header."""
    srv, _host, provider, _pool = server
    for headers in ({"Origin": "https://evil.example"}, {"Origin": "null"},
                    {"Origin": f"http://127.0.0.1:{srv.port}"},
                    {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}):
        for path in ("/discover.json", "/lineup.json", "/auto/v5"):
            with pytest.raises(urllib.error.HTTPError) as e:
                _get(srv, path, headers)
            assert e.value.code == 403, (path, headers)
    assert provider.total() == 0, "nothing opened for a web page"
    assert _get(srv, "/discover.json").status == 200
    assert _get(srv, "/lineup.json", {"Sec-Fetch-Site": "none"}).status == 200


def test_a_web_page_cannot_shut_the_tuner_or_this_computer_out(server, monkeypatch):
    srv = server[0]
    monkeypatch.setattr(srv, "limiter", hs.RateLimiter(fails=3))
    bad = "/playlist.m3u?token=" + "x" * 32
    for _ in range(5):
        with pytest.raises(urllib.error.HTTPError):
            _get(srv, bad)                      # this computer: never shut out
    assert not srv.limiter.blocked("127.0.0.1")
    monkeypatch.setattr(hs, "_loopback", lambda _who: False)     # as if from the network
    for _ in range(5):
        with pytest.raises(urllib.error.HTTPError):
            _get(srv, bad, {"Sec-Fetch-Site": "cross-site"})
    assert not srv.limiter.blocked("127.0.0.1"), "a web page's guesses never count"
    for _ in range(3):
        with pytest.raises(urllib.error.HTTPError):
            _get(srv, bad)
    assert srv.limiter.blocked("127.0.0.1"), "a device's own guesses as before"
    with pytest.raises(urllib.error.HTTPError) as e:
        _get(srv, f"/playlist.m3u?token={TOKEN}")
    assert e.value.code == 429
    assert _get(srv, "/discover.json").status == 200, "a shut-out address keeps its tuner"


def test_the_tuner_answers_only_under_a_home_name(server):
    """DNS rebinding: a web page at home points its own name at this
    computer and asks the tuner, which needs no token - its Host is that
    public name, so it is refused; the addresses and home names clients use
    still work (Plex, Jellyfin and Channels ask by address)."""
    from dopeiptv.services.home_server import tuner_host_ok
    for ok in (None, "", "192.168.1.5:5004", "127.0.0.1", "[::1]:5004", "[fe80::1]",
               "localhost:5004", "nas", "mypc.local", "box.lan:8000", "tv.home.arpa"):
        assert tuner_host_ok(ok), ok
    for bad in ("evil.example", "evil.example:8000", "attacker.com.", "a.b.c.example.org",
                "[::1", "rebind.it:80"):
        assert not tuner_host_ok(bad), bad
    srv = server[0]
    for path in ("/discover.json", "/lineup.json", "/auto/v5"):
        with pytest.raises(urllib.error.HTTPError) as e:
            _get(srv, path, {"Host": "evil.example:8000"})
        assert e.value.code == 403, path
    assert _get(srv, "/discover.json").status == 200          # by its address, as before


def test_the_tuner_answers_under_the_usual_home_names_and_says_what_it_refuses(server,
                                                                              monkeypatch):
    """A Fritz!Box's .fritz.box and Tailscale's MagicDNS names are a home's
    too; a name that is not is refused, and logged once per name - a media
    server set up with it would otherwise lose its tuner with nothing said."""
    from dopeiptv.services.home_server import tuner_host_ok
    for ok in ("pc.fritz.box", "pc.fritz.box:3675", "mypc.tail1a2b3.ts.net", "nas.home.arpa",
               "box.internal", "pc.localdomain", "PC.FRITZ.BOX."):
        assert tuner_host_ok(ok), ok
    for bad in ("evilfritz.box", "fritz.box.evil.example", "ts.net.evil.example",
                "evil-ts.net", "pc.box"):
        assert not tuner_host_ok(bad), bad
    srv = server[0]
    said: list[str] = []

    class Log:
        def info(self, msg, *args):
            said.append(msg % args)

        def __getattr__(self, _name):
            return lambda *a, **k: None

    monkeypatch.setattr(hs, "log", Log())
    for host in ("pc.example.com:3675", "pc.example.com:3675", "nas.example.org"):
        with pytest.raises(urllib.error.HTTPError) as e:
            _get(srv, "/lineup.json", {"Host": host})
        assert e.value.code == 403
    refused = [s for s in said if "not a home network's name" in s]
    assert len(refused) == 2, said
    assert "'pc.example.com:3675'" in refused[0] and ".fritz.box" in refused[0]
    assert "'nas.example.org'" in refused[1]
    for i in range(hs.REFUSED_NAMES_MAX + 5):
        srv.refused_name(f"n{i}.example")
    assert len(srv._refused_names) == hs.REFUSED_NAMES_MAX, "a flood of names stays small"


def test_the_discovery_is_not_answered_beyond_its_own_networks():
    from dopeiptv.providers.hdhomerun import discover_packet
    dev = hdhr.new_device_id()
    r = hdhr.Responder(lambda ip: (dev, 2, f"http://{ip}:3675"), port=0, host="127.0.0.1",
                       allowed=lambda _ip: False)
    assert r.start()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.settimeout(1.5)
        s.sendto(discover_packet(), ("127.0.0.1", r.port))
        with pytest.raises(socket.timeout):
            s.recvfrom(2048)
    finally:
        s.close()
        r.stop()


# -- the person's own choice first, and private viewing ----------------------------------------------

def _asking(answer: bool):
    from dopeiptv.core import connections
    from dopeiptv.ui.mw_connections import _ConnectionsMixin

    full = connections.Verdict(1, 1, 2)

    class Ledger:
        def check(self, *_a, **_k):
            return full

        def limit(self, _src):
            return 1

    class Window(_ConnectionsMixin):
        settings = type("S", (), {"value": staticmethod(lambda _k, d=None: d)})()
        client = None

        def __init__(self) -> None:
            self.room: list = []

        def _server_make_room(self, uses=None, source=None):
            self.room.append(source)

        def _conn_uses(self, free_player=False, free_cell=None):
            return [connections.Use("player", "p1", "http://p.invalid/live/1.ts")]

        def _conn_verdict(self, _uses, **_k):
            return full

        def _tuner_verdict(self, _url, _uses):
            return None

        def _conn_ask(self, _v, _what, _tuner=None, _late=False):
            return answer

        def _choice_dialog(self, *_a, **_k):
            return 0 if answer else 1

        def _conn_seen(self, *_a, **_k):
            return None

        def _conn_source(self):
            return "p1"

        def _conn_limit(self):
            return 1

        def _conn_ledger(self):
            return Ledger()

        def _conn_warning(self, _v):
            return "full"
    return Window()


@pytest.mark.parametrize("answer", [False, True])
def test_a_device_is_cut_only_once_the_person_said_go_ahead(answer):
    url = "http://p.invalid/live/2.ts"
    for ask in ("_conn_ok_multiview", "_conn_ok_cast", "_conn_ok_cast_buffer", "_conn_ok_test"):
        w = _asking(answer)
        method = getattr(w, ask)
        got = method(None, url) if ask == "_conn_ok_multiview" else (
            method("p1") if ask == "_conn_ok_test" else method(url))
        assert got is answer, ask
        assert bool(w.room) is answer, f"{ask}: a device cut {'only after' if answer else 'on'} the answer"


def test_private_viewing_never_names_the_person_s_channel(server):
    import logging

    from dopeiptv.core import privacy
    from dopeiptv.ui import mw_server

    srv, host, provider, pool = server
    url = f"http://127.0.0.1:{provider.server_address[1]}/live/1.ts"
    lines: list[str] = []

    class Keep(logging.Handler):
        def emit(self, record) -> None:
            lines.append(record.getMessage())

    keep = Keep()
    logger = logging.getLogger("dopeiptv")
    level = logger.level
    logger.addHandler(keep)
    logger.setLevel(logging.INFO)
    privacy.set_private(True)
    try:
        mine = pool.open(url, "live:1")
        host.app_sess, host.app = mine, 1
        assert mine.store.wait_for_data(10)
        a = _watch(srv, f"/stream/p1/1?token={TOKEN}")
        try:
            joined = [m for m in lines if "joins the app's own connection" in m]
            assert joined and not any("One" in m for m in joined), joined
            ch = srv.restream.status()["channels"][0]
            assert ch["shared"] and ch["private"] and "One" not in (ch["name"], ch["stream"])
            w = type("W", (mw_server._ServerMixin,), {})()
            w._home, w._hsw_titles_ok = srv, lambda: True
            told = " ".join(text for _kind, text in w._server_in_use_lines())
            assert "One" not in told and "127.0.0.1" in told, told
        finally:
            a.close()
    finally:
        privacy.set_private(False)
        logger.removeHandler(keep)
        logger.setLevel(level)


def test_in_use_now_names_no_channel_while_the_parental_lock_is_shut(server):
    from dopeiptv.ui import mw_server

    srv, _host, _provider, _pool = server
    a = _watch(srv, f"/stream/p1/1?token={TOKEN}")
    try:
        w = type("W", (mw_server._ServerMixin,), {})()
        w._home, w._hsw_titles_ok = srv, lambda: True
        assert any("One" in text and "127.0.0.1" in text for _kind, text in w._server_in_use_lines())
        w._hsw_titles_ok = lambda: False
        told = [text for _kind, text in w._server_in_use_lines()]
        assert len(told) == 2 and "127.0.0.1" in told[1] and "One" not in told[1], told
    finally:
        a.close()


# -- channels for adults: out unless the person lets them out ---------------------------------

def test_channels_for_adults_go_out_only_when_the_person_lets_them(server):
    """Off by default (a TV in a child's room has no profile or PIN); on,
    the adult category and the channel the provider marks join the lineup
    and the page's categories - a hidden or locked one never does."""
    from dataclasses import replace
    srv = server[0]
    assert srv.config.adult is False
    assert {c.name for c in srv.lineup()} == {"One", "Two", "Three"}
    srv.refresh(replace(srv.config, adult=True))
    assert {c.name for c in srv.lineup()} == {"One", "Two", "Three", "Night", "Marked"}
    cats = json.loads(_get(srv, "/api/categories?source=p1", {"X-Dopeiptv-Token": TOKEN}).read())
    assert [c["name"] for c in cats["categories"]] == ["News", "XXX Adult"]
    view = json.loads(_get(srv, "/api/settings", {"X-Dopeiptv-Token": TOKEN}).read())
    assert view["adult"] is True


def test_the_adult_switch_is_read_stored_and_checked():
    class Settings:
        def __init__(self, values):
            self.values = values

        def value(self, key, default=None):
            return self.values.get(key, default)

        def setValue(self, key, value):
            self.values[key] = value

    assert hs.read_config(Settings({})).adult is False
    assert hs.read_config(Settings({hs.K_ADULT: "true"})).adult is True
    assert hs.read_config(Settings({hs.K_ADULT: True})).adult is True
    assert hs.read_config(Settings({hs.K_ADULT: "false"})).adult is False
    assert hs.changes_from_page({"adult": True}, ["p1"]) == {hs.K_ADULT: "true"}
    assert hs.changes_from_page({"adult": False}, ["p1"]) == {hs.K_ADULT: "false"}
    with pytest.raises(ValueError):
        hs.changes_from_page({"adult": "yes"}, ["p1"])
    page, _csp = server_page.render({"bg": "#101010"}, {"bg": "#ffffff"},
                                    {"srv_adult": "Channels for adults"})
    assert b'id="adult"' in page and b"Channels for adults" in page


def test_the_share_hands_out_adult_channels_only_when_let():
    from dopeiptv.services.share import Share, kept_out
    cats = {"1": "News", "3": "XXX Adult", "4": "Locked"}
    news = {"stream_id": 1, "category_id": "1"}
    night = {"stream_id": 5, "category_id": "3"}
    marked = {"stream_id": 7, "category_id": "1", "is_adult": "1"}
    locked = {"stream_id": 6, "category_id": "4"}
    by_hand = {"stream_id": 8, "category_id": "1"}
    for adult in (False, True):
        assert not kept_out(news, cats, {"4"}, {"8"}, adult)
        assert kept_out(locked, cats, {"4"}, {"8"}, adult), "locked never goes out"
        assert kept_out(by_hand, cats, {"4"}, {"8"}, adult), "hidden by hand never goes out"
        assert kept_out(night, cats, {"4"}, {"8"}, adult) is not adult
        assert kept_out(marked, cats, {"4"}, {"8"}, adult) is not adult

    let_out = [False]
    share = Share(lambda: [{"id": "p1", "kind": "xtream"}], filters=lambda _pid: ({"4"}, {"8"}, {}),
                  adult=lambda: let_out[0])
    share.channels = lambda _pl: ([news, night, marked, locked, by_hand], cats)  # type: ignore[method-assign]
    pl = {"id": "p1"}
    assert [r["stream_id"] for r in share.handed_out(pl)[0]] == [1]
    let_out[0] = True
    assert [r["stream_id"] for r in share.handed_out(pl)[0]] == [1, 5, 7]


def test_an_address_the_tuner_refuses_is_said_once_with_the_way_in(server, monkeypatch):
    """A media server reaching the tuner over a VPN or Tailscale is refused;
    the log says so once per address, with where to let it in."""
    srv = server[0]
    said: list[str] = []

    class Elsewhere:
        def allows(self, _address, _own=""):
            return False

    class Log:
        def info(self, msg, *args):
            said.append(msg % args)

        def __getattr__(self, _name):
            return lambda *a, **k: None

    monkeypatch.setattr(srv, "local", Elsewhere())
    monkeypatch.setattr(hs, "log", Log())
    for path in ("/discover.json", "/lineup.json"):
        with pytest.raises(urllib.error.HTTPError) as e:
            _get(srv, path)
        assert e.value.code == 403
    refused = [s for s in said if "the tuner refused" in s]
    assert len(refused) == 1, said
    assert "127.0.0.1" in refused[0] and "Home server > Other networks (VLANs)" in refused[0]
    for i in range(hs.REFUSED_NAMES_MAX + 5):
        srv.refused_address(f"10.9.0.{i}")
    assert len(srv._refused_addresses) == hs.REFUSED_NAMES_MAX, "a flood of addresses stays small"


# -- who may use the tuner without its token (1.6.9) --------------------------------------

def test_a_new_tuner_needs_its_token_and_answers_under_it(server):
    """Nobody is let in without the token by default: the plain endpoints
    refuse, the tuner's address with the token in it works - its lineup's
    stream addresses carry it too."""
    srv = server[0]
    srv.config.open = hs.OPEN_OFF
    for path in ("/discover.json", "/lineup.json", "/auto/v5"):
        with pytest.raises(urllib.error.HTTPError) as e:
            _get(srv, path)
        assert e.value.code == 401, path
    base = f"/t/{TOKEN}"
    d = json.loads(_get(srv, base + "/discover.json").read())
    assert d["BaseURL"].endswith(base) and d["LineupURL"].endswith(base + "/lineup.json")
    lineup = json.loads(_get(srv, base + "/lineup.json").read())
    assert lineup and all(f"{base}/auto/v" in c["URL"] for c in lineup)
    r = _watch(srv, base + "/auto/v5")
    r.close()
    with pytest.raises(urllib.error.HTTPError) as e:
        _get(srv, "/t/" + "y" * 24 + "/discover.json")
    assert e.value.code == 401, "a wrong token in the address"
    assert srv.tuner_address("http://h:1") == f"http://h:1{base}"


def test_only_the_devices_listed_use_the_tuner_without_its_token(server):
    srv = server[0]
    srv.config.open = hs.OPEN_DEVICES
    srv.config.open_hosts = ("192.168.1.20",)
    with pytest.raises(urllib.error.HTTPError) as e:
        _get(srv, "/discover.json")                 # 127.0.0.1 is not on the list
    assert e.value.code == 401
    assert srv.open_to("192.168.1.20") and srv.open_to("::ffff:192.168.1.20")
    assert not srv.open_to("192.168.1.21")
    assert not srv._may_discover("192.168.1.21"), "the UDP search answers only them"
    srv.config.open_hosts = ("127.0.0.1",)
    assert json.loads(_get(srv, "/discover.json").read())["FriendlyName"] == "dopeIPTV"
    assert srv.tuner_address("http://h:1") == "http://h:1"


def test_the_devices_let_in_are_home_addresses_only():
    good, bad = hs.parse_open_hosts("192.168.1.20, 10.0.0.5\nfd00::1 127.0.0.1 8.8.8.8 kodi.lan "
                                    "192.168.1.20")
    assert good == ["192.168.1.20", "10.0.0.5", "fd00::1", "127.0.0.1"]
    assert bad == ["8.8.8.8", "kodi.lan"]
    assert len(hs.parse_open_hosts(" ".join(f"10.0.0.{i}" for i in range(1, 60)))[0]) \
        == hs.OPEN_HOSTS_MAX


def test_an_ipv4_address_written_as_ipv6_is_itself_on_every_python():
    """Python 3.12.3 and older write ::ffff:192.168.1.7 as ::ffff:c0a8:107
    and call every such address private: read by ipv4_mapped instead."""
    good, bad = hs.parse_open_hosts("::ffff:192.168.1.30 ::ffff:8.8.8.8")
    assert good == ["192.168.1.30"] and bad == ["::ffff:8.8.8.8"]
    assert hs._plain_address("::ffff:c0a8:107") == "192.168.1.7"
    assert hs._plain_address("fe80::1%eth0") == "fe80::1"
    assert hs._plain_address("kodi.lan") is None


def test_server_mode_set_up_before_keeps_its_open_tuner_and_a_new_one_is_shut():
    class S(dict):
        def value(self, k, d=None):
            return self.get(k, d)

        def setValue(self, k, v):
            self[k] = v
    old = S({hs.K_ON: "true"})
    assert hs.open_mode(old) == hs.OPEN_HOME and old[hs.K_OPEN] == hs.OPEN_HOME
    new = S()
    assert hs.open_mode(new) == hs.OPEN_OFF and new[hs.K_OPEN] == hs.OPEN_OFF
    new[hs.K_ON] = "true"
    assert hs.open_mode(new) == hs.OPEN_OFF, "turned on now: stays shut"
    headless = S({hs.K_DEVICE: "1234ABCD"})
    assert hs.open_mode(headless, ran_before=True) == hs.OPEN_HOME, "a --server of before"


# -- the tuner kept open from before 1.6.9 is said, and closed on a click ----------------

class _S(dict):
    def value(self, k, d=None):
        return self.get(k, d)

    def setValue(self, k, v):  # noqa: N802
        self[k] = v


def test_an_open_tuner_kept_unasked_is_told_once_and_one_chosen_is_not():
    kept = _S({hs.K_ON: "true"})
    hs.open_mode(kept)
    assert hs.open_untold(kept), "a server set up before 1.6.9: said once"
    kept[hs.K_OPEN_TOLD] = "true"
    assert hs.open_untold(kept), "told up to 1.7.3 as one from before 1.6.9: said once more"
    kept[hs.K_OPEN_RETOLD] = "true"
    assert not hs.open_untold(kept) and hs.open_told(kept) and hs.open_retold(kept)
    assert not hs.open_untold(_S({hs.K_OPEN: hs.OPEN_OFF}))
    assert not hs.open_untold(_S({hs.K_OPEN: hs.OPEN_DEVICES}))


def test_closing_it_keeps_the_devices_that_used_it_so_else_nobody():
    assert hs.closed_mode(["192.168.1.20", "127.0.0.1"]) == (hs.OPEN_DEVICES,
                                                             "192.168.1.20, 127.0.0.1")
    # Those listed before stay, once each; an address of the internet never.
    assert hs.closed_mode(["192.168.1.20"], "192.168.1.20, 10.0.0.5") == (
        hs.OPEN_DEVICES, "192.168.1.20, 10.0.0.5")
    assert hs.closed_mode(["8.8.8.8"]) == (hs.OPEN_OFF, "")
    assert hs.closed_mode([]) == (hs.OPEN_OFF, "")


def test_the_exposure_is_said_in_plain_words_for_each_mode():
    import ipaddress

    from dopeiptv.i18n import tr
    assert hs.exposure(hs.OPEN_OFF) == ("srv_open_now_off", {})
    assert hs.exposure(hs.OPEN_DEVICES, ["192.168.1.20"]) == (
        "srv_open_now_devices", {"hosts": "192.168.1.20"})
    assert hs.exposure(hs.OPEN_DEVICES, []) == ("srv_open_hosts_none", {})
    key, params = hs.exposure(hs.OPEN_HOME, networks=[ipaddress.ip_network("192.168.1.0/24")])
    assert key == "srv_open_now_home" and "192.168.1.0/24" in tr(key, **params)
    assert hs.exposure(hs.OPEN_HOME)[0] == "srv_open_home_warn"


def test_the_devices_that_use_the_open_tuner_are_noted(server):
    srv = server[0]
    srv.config.open = hs.OPEN_HOME
    assert srv.open_seen() == []
    assert json.loads(_get(srv, "/discover.json").read())["FriendlyName"] == "dopeIPTV"
    assert srv.open_seen() == ["127.0.0.1"]
    srv.note_open_use("::ffff:192.168.1.7")
    srv.note_open_use("not an address")
    assert srv.open_seen() == ["127.0.0.1", "192.168.1.7"]
    for i in range(hs.OPEN_HOSTS_MAX + 5):
        srv.note_open_use(f"10.1.0.{i}")
    assert len(srv.open_seen()) == hs.OPEN_HOSTS_MAX
    # Under its token: no device let in without it, nothing noted.
    srv._open_seen.clear()
    _get(srv, f"/t/{TOKEN}/discover.json").read()
    assert srv.open_seen() == []


def test_headless_logs_the_open_tuner_at_every_start(caplog):
    import inspect

    from dopeiptv import headless
    with caplog.at_level("WARNING"):
        line = headless.open_note(hs.Config(open=hs.OPEN_HOME))
    assert "without its token" in line and "before 1.6.9" in line
    assert "by mistake" in line and "1.7.3" in line and "only if you chose it" in line
    assert "Devices without the token" in line and line in caplog.text
    assert headless.open_note(hs.Config(open=hs.OPEN_OFF)) == ""
    assert headless.open_note(hs.Config(open=hs.OPEN_DEVICES)) == ""
    assert "open_note(cfg)" in inspect.getsource(headless.main)


def _window_with_server(seen):
    pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtWidgets import QApplication, QWidget

    from dopeiptv.ui.mw_server import _ServerMixin
    _window_with_server.app = QApplication.instance() or QApplication([])

    class W(QWidget, _ServerMixin):
        def __init__(self):
            super().__init__()
            from dopeiptv.ui.notices import NoticeHub
            self.notices = NoticeHub()
            self.settings = _S({hs.K_ON: "true", hs.K_OPEN: hs.OPEN_HOME})
            self.applied, self.opened = 0, []
            self._home = type("Srv", (), {"open_seen": lambda _self: list(seen)})()

        def _server_apply(self, wanted=None):
            self.applied += 1
            return {}

        def open_settings(self, at_page=""):
            self.opened.append(at_page)
    return W()


def test_the_card_says_it_once_and_dismissed_keeps_it():
    from dopeiptv.ui.notices import hub_of
    w = _window_with_server([])
    w._server_tell_open()
    hub = hub_of(w)
    cards = [m for m in hub.messages() if m.key == w._OPEN_CARD]
    assert len(cards) == 1 and cards[0].decide
    w._server_tell_open()                       # not twice
    assert len([m for m in hub.messages() if m.key == w._OPEN_CARD]) == 1
    from dopeiptv.i18n import tr
    assert cards[0].body == tr("srv_open_unasked") and "1.7.3" in cards[0].body
    hub.dismiss(cards[0].id)                    # dismissed: kept, not said again
    assert w.settings[hs.K_OPEN] == hs.OPEN_HOME and hs.open_told(w.settings)
    assert hs.open_retold(w.settings)
    w._server_tell_open()
    assert not [m for m in hub.messages() if m.key == w._OPEN_CARD]


def test_close_it_lets_in_only_the_devices_that_used_it():
    from dopeiptv.ui.notices import hub_of
    w = _window_with_server(["192.168.1.20"])
    w._server_close_open()
    assert w.settings[hs.K_OPEN] == hs.OPEN_DEVICES
    assert w.settings[hs.K_OPEN_HOSTS] == "192.168.1.20" and w.applied == 1
    # None known: nobody, and a message says where a device is let in.
    w = _window_with_server([])
    w._server_close_open()
    assert w.settings[hs.K_OPEN] == hs.OPEN_OFF and hs.open_told(w.settings)
    assert hs.open_retold(w.settings)
    msg = next(m for m in hub_of(w).messages() if m.action is not None)
    msg.action()
    assert w.opened == ["nerd_serve"]


def test_a_tuner_told_as_one_from_before_1_6_9_is_told_once_more_honestly():
    """1.6.9 to 1.7.3 opened the tuner to every device when server mode was
    first turned on, and the card called it a setting from before 1.6.9:
    one told so, and kept, is told once more - with words that say it may
    have been opened unasked -, and then never again."""
    from dopeiptv.ui.notices import hub_of
    w = _window_with_server([])
    w.settings[hs.K_OPEN_TOLD] = "true"          # dismissed up to 1.7.3
    w._server_tell_open()
    hub = hub_of(w)
    card = next(m for m in hub.messages() if m.key == w._OPEN_CARD)
    assert "1.7.3" in card.body and "by mistake" in card.body
    hub.dismiss(card.id)
    assert hs.open_retold(w.settings) and w.settings[hs.K_OPEN] == hs.OPEN_HOME
    w._server_tell_open()
    assert not [m for m in hub.messages() if m.key == w._OPEN_CARD]
    # Never in a backup, and let go when server mode is put back: an open
    # tuner put back is told again - unless server mode is kept as it is.
    from dopeiptv.core import backup
    assert hs.K_OPEN_RETOLD in backup._LEFT_OUT

    doc = {backup.MAGIC: 1, "app_version": "1.7.4", "created": "",
           "stores": {"main": {hs.K_ON: "true", hs.K_OPEN: hs.OPEN_HOME, "theme": "dark"}}}
    for taken, told in ((["nerd_server"], None), ([], "true")):
        here = _Store({hs.K_ON: "true", hs.K_OPEN: hs.OPEN_OFF, hs.K_OPEN_RETOLD: "true"})
        backup.restore(backup.without(backup.parse(doc), taken), {"main": here})
        assert here.get(hs.K_OPEN_RETOLD) == told, taken


class _Store(_S):
    def allKeys(self):  # noqa: N802
        return list(self)

    def remove(self, k):
        self.pop(k, None)

    def contains(self, k):
        return k in self

    def sync(self):
        pass


@pytest.mark.parametrize("theirs", [
    {},                                              # no server mode in it
    {hs.K_ON: "false", hs.K_OPEN: hs.OPEN_HOME},     # off, with a door of its own
])
def test_a_backup_that_brings_no_server_mode_never_opens_the_tuner_here(theirs):
    """A server ran here (its device id, never in a backup) with the door
    shut; a backup put back over everything that brings no server mode, or
    brings it off: the door stays as here - without one stored the server
    read the tuner as one from before 1.6.9, open to every device - and a
    door of the backup's own never comes by itself."""
    from dopeiptv.core import backup
    doc = {backup.MAGIC: 1, "app_version": "1.7.4", "created": "",
           "stores": {"main": {"theme": "dark", **theirs}}}
    here = _Store({hs.K_DEVICE: "1234ABCD", hs.K_ON: "true", hs.K_OPEN: hs.OPEN_OFF})
    b = backup.parse(doc)
    for brought in (b, backup.without(b, backup.risky_choices(b))):
        backup.restore(brought, {"main": here})
        assert here.get(hs.K_OPEN) == hs.OPEN_OFF
        assert hs.open_mode_of(here, ran_before=True) == hs.OPEN_OFF
    # Server mode brought on, ticked: its door comes with it.
    doc["stores"]["main"].update({hs.K_ON: "true", hs.K_OPEN: hs.OPEN_DEVICES})
    b = backup.parse(doc)
    backup.restore(backup.without(b, ["nerd_server"]), {"main": here})
    assert here.get(hs.K_OPEN) == hs.OPEN_DEVICES


def test_the_open_tuner_s_card_goes_with_a_door_chosen_since_and_never_widens_it():
    """The card up, the person chooses nobody in Settings: the card goes
    unanswered as the server takes the change, and a "Close it" answered
    late does nothing - before, it let in by address the devices that had
    used the tuner, a door wider than the one chosen."""
    from dopeiptv.ui.notices import hub_of
    w = _window_with_server(["192.168.1.50"])
    w._server_tell_open()
    hub = hub_of(w)
    card = next(m for m in hub.messages() if m.key == w._OPEN_CARD)
    w.settings[hs.K_OPEN] = hs.OPEN_OFF         # chosen in Settings
    w._server_close_open()                      # a late "Close it"
    assert w.settings[hs.K_OPEN] == hs.OPEN_OFF
    assert hs.K_OPEN_HOSTS not in w.settings and w.applied == 0
    assert not [m for m in hub.messages() if m.key == w._OPEN_CARD]
    # And settled as the server takes the change, before any answer.
    w = _window_with_server(["192.168.1.50"])
    w._server_tell_open()
    w.settings[hs.K_OPEN] = hs.OPEN_DEVICES
    w._server_open_card_settle()
    assert not [m for m in hub_of(w).messages() if m.key == w._OPEN_CARD]
    # Gone unanswered: nobody was told, so an open tuner put back is said.
    assert not hs.open_retold(w.settings) and not hs.open_told(w.settings)
    # The server taking a change settles it first.
    import inspect

    from dopeiptv.ui.mw_server import _ServerMixin
    apply = inspect.getsource(_ServerMixin._server_apply)
    assert apply.index("self._server_open_card_settle()") < apply.index("read_config")
    # Still open to every device: the card stays.
    w = _window_with_server([])
    w._server_tell_open()
    w._server_open_card_settle()
    assert [m for m in hub_of(w).messages() if m.key == w._OPEN_CARD]
    assert card.decide


_SLOT_RAISES = """
import sys
from PyQt6.QtCore import QCoreApplication, QTimer
from dopeiptv import headless
from dopeiptv.core.log import configure_logging
configure_logging()
headless.keep_running()
app = QCoreApplication([])
n = [0]
def look():
    n[0] += 1
    if n[0] == 2:
        raise RuntimeError("a look that fails")
    if n[0] == 4:
        app.quit()
t = QTimer(); t.setInterval(20); t.timeout.connect(look); t.start()
app.exec()
print("went on")
"""

_MAIN_HOOKS = """
import sys
from dopeiptv import headless
from dopeiptv.core import settings_files
settings_files.waiting = lambda _v: ["/nowhere/settings.conf"]     # main() stops there
before = sys.excepthook
assert headless.main(["--server", "--port", "0", "--no-discovery"]) == 2
print("hooked" if sys.excepthook is not before else "python's own")
"""


def test_an_exception_in_a_timer_of_the_server_does_not_end_it(tmp_path):
    """PyQt6 ends the process (qFatal, SIGABRT) for an exception out of a
    slot while Python's own excepthook is in place: one failed look of the
    recorder's tick ended `dopeiptv --server`, and every recording with it."""
    env = dict(_env(tmp_path), PYTHONPATH=str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", ""))
    done = subprocess.run([sys.executable, "-c", _SLOT_RAISES], cwd=str(tmp_path), env=env,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert "went on" in done.stdout
    assert "a look that fails" in done.stderr, "and it is in the log"
    # ...and the server's start puts it in place before anything runs.
    done = subprocess.run([sys.executable, "-c", _MAIN_HOOKS], cwd=str(tmp_path), env=env,
                          capture_output=True, text=True, timeout=60)
    assert "hooked" in done.stdout, done.stderr


@pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="SIGHUP")
def test_headless_stops_as_asked_when_its_terminal_closes(tmp_path):
    """SIGHUP - the terminal or the ssh session it was started from closes -
    ended it at once, as the system does by default: no recording ended
    with what it held, no buffer wiped. It stops as SIGTERM stops it."""
    # Started as from a terminal, whoever runs the suite: under nohup the
    # server inherits SIGHUP ignored and rightly leaves it so (stop_signals).
    was = signal.signal(signal.SIGHUP, signal.SIG_DFL)
    try:
        proc = subprocess.Popen([sys.executable, str(ROOT / "dopeiptv.py"), "--server", "--port",
                                 "0", "--no-discovery"], cwd=str(tmp_path), env=_env(tmp_path),
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    finally:
        signal.signal(signal.SIGHUP, was)
    lines: list[str] = []
    try:
        end = time.monotonic() + 30
        up = False
        while time.monotonic() < end and proc.poll() is None and not up:
            line = proc.stderr.readline()
            lines.append(line)
            up = "server: listening on port" in line
        assert up, "".join(lines)
        proc.send_signal(signal.SIGHUP)
        out = proc.communicate(timeout=20)[1]
        assert proc.returncode == 0, out
        assert "server: done" in out
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_headless_leaves_a_hangup_ignored_as_nohup_set_it():
    from dopeiptv import headless
    if not hasattr(signal, "SIGHUP"):
        pytest.skip("SIGHUP")
    sigs = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)
    before = [signal.getsignal(s) for s in sigs]
    try:
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        headless.stop_signals(lambda *_a: None)
        assert signal.getsignal(signal.SIGHUP) is signal.SIG_IGN
    finally:
        for s, was in zip(sigs, before, strict=True):
            signal.signal(s, was)


# -- a device the tuner turned down, let in by address ---------------------------------------

def test_a_home_device_turned_down_is_kept_to_be_let_in_by_address(server):
    srv, host, _p, _pool = server
    told: list = []
    srv.on_tuner_ask = lambda a, n: told.append((a, n))
    srv.config.open = hs.OPEN_OFF
    assert srv.note_asking("::ffff:192.168.1.20", "PlexMediaServer/1.40 (Plex)")
    assert told == [("192.168.1.20", "Plex")], "the name from the list, the address plain"
    assert not srv.note_asking("192.168.1.20", "Plex"), "told once"
    # Another name than the list's is none: never the words a device sent.
    assert srv.note_asking("192.168.1.21", "<b>Evil</b> TV")
    assert srv.asking() == [{"address": "192.168.1.20", "player": "Plex"},
                            {"address": "192.168.1.21", "player": ""}]
    # An address of the internet, or none, is never asked about.
    assert not srv.note_asking("8.8.8.8", "Plex")
    assert not srv.note_asking("not an address", "Plex")
    # Only an address that asked is let in; it joins the devices let in.
    assert not srv.let_in("192.168.1.99")
    assert srv.let_in("192.168.1.20")
    assert host.saved[hs.K_OPEN] == hs.OPEN_DEVICES
    assert host.saved[hs.K_OPEN_HOSTS].splitlines() == ["192.168.1.20"]
    assert srv.asking() == [{"address": "192.168.1.21", "player": ""}]
    # Turned away: not asked about again this run.
    srv.turn_away("192.168.1.21")
    assert srv.asking() == [] and not srv.note_asking("192.168.1.21", "Plex")
    assert not srv.let_in("192.168.1.21")


def test_no_device_is_asked_about_while_every_home_device_is_let_in(server):
    srv = server[0]
    srv.config.open = hs.OPEN_HOME
    assert not srv.note_asking("192.168.1.20", "Plex") and srv.asking() == []


def test_the_devices_asking_stay_few_and_are_forgotten_after_a_while(server, monkeypatch):
    srv = server[0]
    srv.config.open = hs.OPEN_OFF
    for i in range(hs.ASKING_MAX + 3):
        srv.note_asking(f"192.168.1.{i + 1}", "Jellyfin")
    assert len(srv.asking()) == hs.ASKING_MAX
    later = time.monotonic() + hs.ASKING_KEEP_S + 1
    monkeypatch.setattr(hs.time, "monotonic", lambda: later)
    assert srv.asking() == []
    assert srv.note_asking("192.168.1.200", "Emby"), "room again once they are old"


def test_the_page_lets_a_device_in_only_as_asked(server):
    srv, host, _p, _pool = server
    srv.config.open = hs.OPEN_OFF
    srv.note_asking("192.168.1.30", "Plex")

    def post(body: object) -> tuple[int, dict]:
        req = urllib.request.Request(_url(srv, "/api/let_in"), data=json.dumps(body).encode(),
                                     method="POST", headers={"X-Dopeiptv-Token": TOKEN,
                                                             "Content-Type": "application/json"})
        try:
            r = OPENER.open(req, timeout=5)
            return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}") if e.code == 409 else {}

    status = json.loads(_get(srv, "/api/status", {"X-Dopeiptv-Token": TOKEN}).read())
    assert status["asking"] == [{"address": "192.168.1.30", "player": "Plex"}]
    assert post({"address": "192.168.1.31", "allow": True})[0] == 409
    assert post({"address": "192.168.1.30", "allow": "yes"})[0] == 400
    assert hs.K_OPEN_HOSTS not in host.saved
    code, answer = post({"address": "192.168.1.30", "allow": True})
    assert code == 200 and answer == {"ok": True, "asking": []}
    assert host.saved[hs.K_OPEN_HOSTS] == "192.168.1.30"
    # Without the page's token nothing is let in.
    srv.config.open = hs.OPEN_OFF
    srv.note_asking("192.168.1.32", "Plex")
    req = urllib.request.Request(_url(srv, "/api/let_in"), method="POST",
                                 data=json.dumps({"address": "192.168.1.32", "allow": True}).encode())
    with pytest.raises(urllib.error.HTTPError) as e:
        OPENER.open(req, timeout=5)
    assert e.value.code in (401, 403)
    assert srv.asking() == [{"address": "192.168.1.32", "player": "Plex"}]


def test_the_status_gives_another_device_the_home_address_and_plex_s_words(server, monkeypatch):
    srv = server[0]
    monkeypatch.setattr(hs, "lan_addresses", lambda: ["192.168.1.10"])
    st = srv.status(f"http://127.0.0.1:{srv.port}")
    assert st["addresses"]["plex"] == f"192.168.1.10:{srv.port}"
    assert "192.168.1.10" in st["addresses"]["playlist"] and "127.0.0.1" not in str(st["addresses"])
    # Opened at the home address, that address is the one given.
    st = srv.status(f"http://192.168.1.11:{srv.port}")
    assert st["addresses"]["plex"] == f"192.168.1.11:{srv.port}"


def test_the_page_s_cards_name_what_is_on_and_never_a_private_one(server):
    from dopeiptv.services.server_xtream import Programmes
    srv = server[0]
    srv.api = None
    srv._on_now([{"source": "p1", "stream": "1"}])          # no API: nothing, no error
    now = time.time()
    asked: list = []

    class Guide(Programmes):
        def read(self, pid, ch, at, limit, until=None):
            asked.append((pid, ch.stream))
            return "ready", [(int(now) - 600, int(now) + 600, "News", "x"),
                             (int(now) + 600, int(now) + 1200, "Later", "")]

    class Api:
        def stop(self):
            pass
    srv.api = Api()
    srv._programmes = Guide(None)                         # the server's one reader
    lc = srv.lineup()[0]
    chans = [{"source": lc.source, "stream": lc.stream},
             {"source": lc.source, "stream": lc.stream, "private": True},
             {"source": lc.source, "stream": "not in the lineup"}]
    srv._on_now(chans)
    assert chans[0]["number"] == lc.number
    assert chans[0]["now"]["title"] == "News" and chans[0]["now"]["stop"] == int(now) + 600
    assert "number" not in chans[1] and "now" not in chans[1], "a private one names nothing"
    assert "now" not in chans[2]
    assert asked == [(lc.source, lc.stream)], "the guide asked of the one it may name alone"
    srv.api = None


def _window_asked(monkeypatch, kids=False):
    pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtWidgets import QApplication, QWidget

    from dopeiptv.ui import message_box
    from dopeiptv.ui.mw_server import _ServerMixin
    _window_asked.app = QApplication.instance() or QApplication([])

    class Srv:
        def __init__(self):
            self.waiting = [{"address": "192.168.1.20", "player": "Plex"}]
            self.let, self.away = [], []

        def asking(self):
            return list(self.waiting)

        def let_in(self, a):
            self.let.append(a)
            return True

        def turn_away(self, a):
            self.away.append(a)

    class W(QWidget, _ServerMixin):
        def __init__(self):
            super().__init__()
            from dopeiptv.ui.notices import NoticeHub
            self.notices = NoticeHub()
            self._home = Srv()
            self.cards, self.flashed = [], []

        def _profile_kids(self):
            return kids

        def _show_action_toast(self, text, _ms, act, label="", decide=False, key=""):
            self.cards.append((text, label, decide, key, act))

        def _flash_status(self, text, *_a):
            self.flashed.append(text)
    W.answer, W.asked = False, []

    def confirm(*_a, **k):
        W.asked.append(k)
        return W.answer
    monkeypatch.setattr(message_box, "confirm", confirm)
    return W()


def test_the_window_offers_to_let_a_device_in_and_asks_first(monkeypatch):
    from dopeiptv.i18n import tr
    w = _window_asked(monkeypatch)
    w._server_tuner_asked("192.168.1.20", "Plex")
    (text, label, decide, key, act), = w.cards
    assert text == tr("srv_tuner_asks", player="Plex", address="192.168.1.20")
    assert decide and key == "server-tuner-192.168.1.20" and label == tr("srv_let_in_review")
    act()                                   # No, the default: turned away, nothing let in
    assert w.asked[0]["default_yes"] is False
    assert w._home.away == ["192.168.1.20"] and w._home.let == []
    type(w).answer = True
    act()
    assert w._home.let == ["192.168.1.20"]
    assert w.flashed == [tr("srv_let_in_done", address="192.168.1.20")]
    # An address that did not ask gets no card.
    w._server_tuner_asked("192.168.1.99", "Plex")
    assert len(w.cards) == 1


def test_a_kids_profile_is_never_offered_to_let_a_device_in(monkeypatch):
    w = _window_asked(monkeypatch, kids=True)
    w._server_tuner_asked("192.168.1.20", "Plex")
    assert w.cards == []
    w._server_let_in_review("192.168.1.20", "Plex")
    assert w._home.let == [] and w._home.away == []


def test_the_page_leads_with_the_app_and_shows_each_player_its_own_way():
    from dopeiptv.i18n import tr
    html, _csp = server_page.render({"bg": "#17171c"}, {"bg": "#ffffff"},
                                    {k: tr(k) for k in server_page.WORDS})
    text = html.decode("utf-8")
    panels = re.findall(r'data-panel="(\w+)"', text)
    assert panels == ["pApp", "pIptv", "pMedia"], "the app first, then other IPTV apps, then Plex"
    for p in panels:
        assert re.search(rf'id="{p}"[^>]*hidden', text), f"{p} folded until its tile is picked"
    assert re.search(r'id="pApp"[^>]*>.*?id="sPair"', text, re.S), "pairing inside the app's panel"
    # The devices asking: drawn from the status as text, let in by POST alone.
    box = re.search(r'<section id="sAsking" hidden>(.*?)</section>', text, re.S)
    assert box and not re.search(r"<(input|textarea|form)", box.group(1))
    assert 'api("api/let_in", {address: address, allow: allow})' in text
    assert "confirm(fill(W.srv_let_in_ask" in text, "asked before it is let in"
    # The advanced settings folded away; the logins only when they are in use.
    assert '<details class="fold" id="fAdv">' in text
    for key in ("srv_app", "srv_recommended", "srv_plex_steps", "srv_tuner_asks", "srv_let_in",
                "srv_pair_away", "srv_advanced", "option_no", "srv_iptv", "srv_iptv_away",
                "srv_away_off", "guide_away_step_scan"):
        assert key in server_page.WORDS
    assert "srv_addresses" not in server_page.WORDS


def test_unshared_alias_still_caps_the_account_without_becoming_served(server, monkeypatch):
    from dopeiptv.core import connections as cn
    from dopeiptv.core.restream import Busy

    srv, host, _provider, _pool = server
    first = dict(host.sources()[0], username="one", options={cn.OWN_KEY: "1"})
    alias = dict(first, id="copy", options={})
    other = dict(alias, id="other", username="two")
    monkeypatch.setattr(host, "sources", lambda: [first, alias, other])
    srv.config.sources = {"copy": [], "other": []}
    srv.config.tuners = 2
    srv._client_of("copy").max_connections = 2
    srv._authed.add("copy")
    assert srv.source("p1") is None
    assert srv.limit("other") == 2
    assert srv.limit("copy") == srv.known_limit("copy") == 1
    assert srv.auto_tuners() == 2  # one on this account, one unknown
    held = srv.restream.hold_direct("copy", "TV", "TV", "a", if_room=True)
    try:
        with pytest.raises(Busy) as err:
            srv.restream.hold_direct("copy", "phone", "phone", "b", if_room=True)
        assert err.value.account and not err.value.whole
        separate = srv.restream.hold_direct("other", "desktop", "desktop", "c", if_room=True)
        srv.restream.let_go_of(separate)
    finally:
        srv.restream.let_go_of(held)
    first["options"] = {cn.OWN_KEY: cn.OWN_NONE}
    assert srv.limit("copy") == 2 and srv.auto_tuners() == 3
    first["options"] = {cn.OWN_KEY: "3"}
    srv._client_of("copy").max_connections = 1
    assert srv.limit("copy") == 1
    srv._authed.discard("copy")
    srv.config.tuners = 0
    assert srv.known_limit("copy") is None
    assert srv.limit("copy") == 1 and srv.auto_tuners() == 2
    alias["options"] = {cn.OWN_KEY: cn.OWN_NONE}
    assert srv.limit("copy") == 1 and srv.auto_tuners() == 2
    srv.config.tuners = 4
    assert srv.limit("copy") == 3 and srv.auto_tuners() == 2
    alias["options"] = {}
    first["options"] = {cn.OWN_KEY: "1"}
    srv.config.tuners = 2
    assert srv.limit("copy") == 1


def test_manual_tuners_never_raise_a_known_account_limit(server, monkeypatch):
    from dopeiptv.core import connections as cn
    from dopeiptv.core.restream import Busy
    srv, host, _provider, _pool = server
    first = dict(host.sources()[0], username="one")
    alias = dict(first, id="copy")
    other = dict(first, id="other", username="two")
    monkeypatch.setattr(host, "sources", lambda: [first, alias, other])
    srv.config.sources = {"p1": [], "copy": [], "other": []}
    srv.config.tuners = 4
    srv._client_of("p1").max_connections = 1
    srv._authed.add("p1")
    assert srv.total() == 4 and srv.limit("other") == 4
    assert srv.limit("copy") == srv.limit("p1") == 1
    held = srv.restream.hold_direct("p1", "TV", "TV", "a", if_room=True)
    try:
        for pid in ("p1", "copy"):
            with pytest.raises(Busy) as err:
                srv.restream.hold_direct(pid, "phone", "phone", "b", if_room=True)
            assert err.value.account and not err.value.whole
    finally:
        srv.restream.let_go_of(held)
    first["options"] = {cn.OWN_KEY: "2"}
    assert srv.limit("copy") == srv.limit("p1") == 2
    first["options"] = {cn.OWN_KEY: cn.OWN_NONE}
    assert srv.limit("copy") == srv.limit("p1") == 4


def test_a_busy_server_gives_what_it_sends_its_turn_soon(monkeypatch):
    """The window's start sets it too; Python's own 5 ms held a file to a
    tenth of its speed while the guide was read."""
    import sys

    from dopeiptv import headless
    from dopeiptv.core import player_exec

    class Far(Exception):
        pass

    def far():
        raise Far
    monkeypatch.setattr(player_exec, "own_core", player_exec.own_core)
    monkeypatch.setattr(headless, "configure_logging", lambda: None)
    monkeypatch.setattr(headless, "keep_running", far)
    was = sys.getswitchinterval()
    try:
        sys.setswitchinterval(0.005)
        with pytest.raises(Far):
            headless.main([])
        assert sys.getswitchinterval() <= 0.0011
    finally:
        sys.setswitchinterval(was)
