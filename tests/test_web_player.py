"""The web player (services/web_player.py, web_play.py, web_lists.py; the
page in core/web_page*.py): off until it is turned on; only this computer's
own networks and WireGuard's door, never the internet, a foreign Host or a
web page of another site; a browser paired by the code alone - its tries
limited -, every request signed and none taken twice; a browser removed
stops at once; a kids device sees its kids profile's alone; no key in a
logged address; the page's CSP holds its own hashes and nothing from
elsewhere; ffmpeg reads the stream on its input, never the provider's
address."""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import time
import types
import urllib.error
import urllib.request

import pytest

from dopeiptv import i18n
from dopeiptv.core import home_gate, phone_remote, web_page
from dopeiptv.core import server_devices as sd
from dopeiptv.core import server_pair as sp
from dopeiptv.services import home_server as hs
from dopeiptv.core import own_convert
from dopeiptv.services import server_transcode as st
from dopeiptv.services import web_play, web_player
from tests import test_server_api as base
from tests import test_server_library as lib
from tests.own_player import needs_player
from tests.test_server_api import KIDS_ID, OPENER, FakeSettings

served = base.served
shared = lib.shared
needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="no ffmpeg here")


@pytest.fixture
def web(served):
    served[0].config.web = True
    return served


def _call(home, method, path, body=None, headers=None):
    data = body if body is None or isinstance(body, bytes) else json.dumps(body).encode()
    h = {"Content-Type": "application/json"} if data is not None else {}
    h.update(headers or {})
    req = urllib.request.Request(f"http://127.0.0.1:{home.port}{path}", data=data, headers=h,
                                 method=method)
    try:
        with OPENER.open(req, timeout=30) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def _hello(home):
    status, _h, raw = _call(home, "GET", "/web/api/hello")
    assert status == 200, raw
    return json.loads(raw)


def _pair_body(home, code, name="Firefox on Linux"):
    hello = _hello(home)
    sid = base64.b64decode(hello["sid"])
    body, k_server, n_d = sp.device_request(code, sid, sp.F_WEB, {"name": name, "kind": "browser"},
                                            rounds=hello["rounds"])
    return body, k_server, n_d, sid


def _pair(home, api, kids=False, name="Firefox on Linux"):
    """A browser paired as the page pairs: (its device id, its key)."""
    offer = api.new_pairing(("record",), kids, by="a test", profile=KIDS_ID if kids else "")
    body, k_server, n_d, sid = _pair_body(home, offer.code, name)
    status, _h, raw = _call(home, "POST", "/web/api/pair", body)
    assert status == 201, raw
    answer = json.loads(raw)
    assert sp.answer_ok(k_server, sp.F_WEB, sid, n_d, answer), "the server proved the code"
    key = sp.web_key(k_server, sid, n_d, base64.b64decode(answer["nonce"])).hex()
    return answer["device_id"], key


def _signed(home, did, key, method, path, body=None, *, stamp=None, nonce=None, headers=None,
            sent=None):
    data = b"" if body is None else json.dumps(body).encode()
    stamp = stamp or str(int(time.time() * 1000))
    nonce = nonce or secrets.token_hex(12)
    h = {"X-Remote-Device": did, "X-Remote-Time": stamp, "X-Remote-Nonce": nonce,
         "X-Remote-Sign": phone_remote.signature(key, method, path, stamp, nonce, data)}
    h.update(headers or {})
    status, hh, raw = _call(home, method, path, sent if sent is not None else
                            (data if body is not None else None), h)
    if hh.get("Content-Type", "").startswith("application/json"):
        return status, hh, json.loads(raw)
    return status, hh, raw


# -- off until turned on ------------------------------------------------------------------------

def test_off_by_default_and_a_404_while_off(served):
    home, _api, _host, _s = served
    assert hs.Config().web is False
    assert hs.read_config(FakeSettings()).web is False
    for path in ("/web/", "/web/api/hello", "/web/api/info", "/web/media/p_0/k/file"):
        assert _call(home, "GET", path)[0] == 404, path
    home.config.web = True
    assert _call(home, "GET", "/web/")[0] == 200
    home.api = None
    status, h, _b = _call(home, "GET", "/web/")
    assert status == 503 and h["Retry-After"], "no API, no devices to let in"


# -- who may reach it -------------------------------------------------------------------------

class _Handler:
    """A request as the web door reads it, from wherever the test says."""

    def __init__(self, path, headers=None, tunnel=False):
        self.path, self.headers = path, {"Host": "192.168.1.20:3675", **(headers or {})}
        self.server = types.SimpleNamespace(tunnel=tunnel)
        self.said = []

    def _text(self, status, words, extra=None):
        self.said.append(status)

    def _send(self, status, body, ctype, extra=None):
        self.said.append(status)
        self.sent = (body, ctype, extra or {})

    def _json(self, status, obj):
        self.said.append(status)


def test_the_internet_and_other_networks_are_refused_wireguard_let_in(web, monkeypatch):
    home, _api, _host, _s = web
    for who in ("8.8.8.8", "2001:db8::1", "100.64.0.9", "203.0.113.5"):
        h = _Handler("/web/")
        web_player.serve(h, home, "GET", who)
        assert h.said == [403], who
    monkeypatch.setattr(home.local, "allows", lambda _who, _own: False)
    h = _Handler("/web/")
    web_player.serve(h, home, "GET", "192.168.7.31")
    assert h.said == [403], "a part of the home that is none of this computer's networks"
    h = _Handler("/web/", tunnel=True)
    web_player.serve(h, home, "GET", "10.77.0.2")
    assert h.said == [200], "a device through WireGuard's door"
    # The home server's own gate is before it: the internet never reaches it.
    monkeypatch.setattr(hs.home_gate, "at_home", lambda _w, _o="": False)
    assert _call(home, "GET", "/web/")[0] == 403


def test_a_browser_on_another_part_of_the_home_is_told_where_it_is_let_in(web, monkeypatch):
    """A home network split in VLANs: the page says which network the browser
    is on and where it is let in, as words - no script, nothing of the player."""
    home, _api, _host, _s = web
    monkeypatch.setattr(home.local, "allows", lambda _who, _own: False)
    h = _Handler("/web/", headers={"Accept-Language": "en"})
    web_player.serve(h, home, "GET", "192.168.20.31")
    assert h.said == [403]
    body, ctype, extra = h.sent
    page = body.decode("utf-8")
    assert ctype.startswith("text/html")
    assert "192.168.20.0/24" in page
    assert "Settings › Home server › Other networks (VLANs)" in page
    assert "<script" not in page and "script-src" not in extra["Content-Security-Policy"]
    assert "default-src 'none'" in extra["Content-Security-Policy"]
    # An address the list would not take: the way in without a network named.
    h = _Handler("/web/")
    web_player.serve(h, home, "GET", "fd00::7")
    assert h.said == [403] and "/24" not in h.sent[0].decode("utf-8")
    # Anything but the page: the plain refusal.
    h = _Handler("/web/api/hello")
    web_player.serve(h, home, "GET", "192.168.20.31")
    assert h.said == [403] and not hasattr(h, "sent")
    # The internet is never told how to get in.
    h = _Handler("/web/")
    web_player.serve(h, home, "GET", "8.8.8.8")
    assert h.said == [403] and not hasattr(h, "sent")


def test_the_refusal_page_s_words_are_never_markup():
    html, policy = web_page.away_page({"bg": "#000000"}, {"bg": "#ffffff"}, "<b>x</b>",
                                      "a & <script>alert(1)</script>", "en")
    page = html.decode("utf-8")
    assert "<script>" not in page and "&lt;script&gt;" in page and "&lt;b&gt;" in page
    assert policy.startswith("default-src 'none'; style-src 'sha256-")


def test_a_foreign_host_and_a_page_of_another_site_are_refused(web):
    home, _api, _host, _s = web
    for host in ("evil.example.com", "dopeiptv.example.org:3675"):
        assert _call(home, "GET", "/web/", headers={"Host": host})[0] == 403, host
    for host in ("nas.local", f"192.168.1.20:{home.port}", "[::1]"):
        assert _call(home, "GET", "/web/", headers={"Host": host})[0] == 200, host
    for h in ({"Origin": "http://evil.example"}, {"Sec-Fetch-Site": "cross-site"},
              {"Origin": "null"}):
        assert _call(home, "GET", "/web/api/hello", headers=h)[0] == 403, h
    own = {"Origin": f"http://127.0.0.1:{home.port}", "Sec-Fetch-Site": "same-origin"}
    assert _call(home, "GET", "/web/api/hello", headers=own)[0] == 200, "its own page passes"


# -- pairing -------------------------------------------------------------------------------------

def test_a_browser_pairs_by_the_code_alone_and_watches_alone(web):
    home, api, _host, settings = web
    assert _hello(home)["code"] is False
    did, key = _pair(home, api)
    dev = api.store.get(did)
    assert dev.kind == sd.BROWSER and dev.scopes == ("watch", "recordings"), \
        "watch alone, whatever was offered - and the recordings, which the code let it see"
    assert dev.token_sha256 == key and api.pairing.live() is None, "the code is spent"
    assert api.store.by_token(key) is None, "its key opens nothing of the API"
    stored = settings.values["nerd_server_devices"]
    from dopeiptv.core import backup, sync
    assert key in stored and "nerd_server_devices" in backup._LEFT_OUT
    assert "nerd_server_devices" in sync.SETTINGS_DENY, "never in a backup or a synced copy"
    status, _h, info = _signed(home, did, key, "GET", "/web/api/info")
    assert status == 200 and info["device"] == {"id": did, "name": "Firefox on Linux",
                                                "kids": False}
    assert "live" in info["sections"] and "recordings" in info["sections"]
    assert "music" not in json.dumps(info["sections"]), "music is left out"


def test_pairing_tries_are_limited(web):
    home, api, _host, _s = web
    body, *_rest = _pair_body(home, "22222-22222")
    assert _call(home, "POST", "/web/api/pair", body)[0] == 410, "no code, nothing to pair with"
    offer = api.new_pairing(("watch",), False, by="a test")
    wrong = "33333-33333" if offer.code != "33333-33333" else "44444-44444"
    for _ in range(sp.WRONG_MAX):
        body, *_rest = _pair_body(home, wrong)
        assert _call(home, "POST", "/web/api/pair", body)[0] == 401
    body, *_rest = _pair_body(home, offer.code)
    assert _call(home, "POST", "/web/api/pair", body)[0] == 410, "three wrong proofs ended it"
    # A proof over the API's own key is no proof for a browser, nor the
    # other way round.
    offer = api.new_pairing(("watch",), False, by="a test")
    hello = _hello(home)
    sid = base64.b64decode(hello["sid"])
    body, _k, _n = sp.device_request(offer.code, sid, api.identity.pin, {"name": "x"},
                                     rounds=hello["rounds"])
    assert _call(home, "POST", "/web/api/pair", body)[0] == 401
    # Pairing has a budget of its own, this computer's too.
    web_player.web_of(home).pairing = home_gate.RateLimiter(rate=0.001, burst=3)
    said = [_call(home, "POST", "/web/api/pair", {})[0] for _ in range(5)]
    assert said[:3] == [400, 400, 400] and said[3:] == [429, 429]


def test_a_proof_made_for_a_browser_opens_no_device_at_the_api(web):
    home, api, _host, _s = web
    offer = api.new_pairing(("admin",), False, by="a test")
    c = base.Client(api)
    c.call("GET", "/api/v1/info")
    body, _k, _n = sp.device_request(offer.code, bytes.fromhex(api.sid), sp.F_WEB, {"name": "x"},
                                     rounds=1000)
    assert c.call("POST", "/api/v1/pair", body)[0] == 401
    assert not any(d.kind == sd.BROWSER for d in api.store.devices())


# -- signed requests ----------------------------------------------------------------------------

def test_unsigned_wrongly_signed_stale_and_replayed_requests_are_refused(web):
    home, api, _host, _s = web
    did, key = _pair(home, api)
    other, other_key = _pair(home, api, name="Laptop")
    status, h, _b = _call(home, "GET", "/web/api/info")
    assert status == 401 and h["X-Remote-Now"].isdigit()
    assert _signed(home, did, "0" * 64, "GET", "/web/api/info")[0] == 401
    assert _signed(home, did, other_key, "GET", "/web/api/info")[0] == 401, "another's key"
    assert _signed(home, "d_" + "0" * 16, key, "GET", "/web/api/info")[0] == 401
    stale = str(int(time.time() * 1000) - 2 * phone_remote.SIGN_WINDOW_MS)
    assert _signed(home, did, key, "GET", "/web/api/info", stamp=stale)[0] == 401
    nonce = secrets.token_hex(12)
    assert _signed(home, did, key, "GET", "/web/api/info", nonce=nonce)[0] == 200
    assert _signed(home, did, key, "GET", "/web/api/info", nonce=nonce)[0] == 401, "replayed"
    # The address and the body are signed: another of either is refused.
    assert _signed(home, did, key, "GET", "/web/api/info?x=1",
                   headers={"X-Remote-Sign": phone_remote.signature(
                       key, "GET", "/web/api/info", "1", "n" * 16)})[0] == 401
    assert _signed(home, did, key, "POST", "/web/api/viewer", {"profile": "me"},
                   sent=b'{"profile":"k1d5a0b1"}')[0] == 401
    assert _signed(home, other, other_key, "GET", "/web/api/info")[0] == 200


def test_wrong_signatures_shut_an_address_out_but_never_this_computer(web, monkeypatch):
    home, api, _host, _s = web
    did, key = _pair(home, api)
    monkeypatch.setattr(web_player.time, "sleep", lambda _s: None)
    for _ in range(12):
        assert _signed(home, did, "1" * 64, "GET", "/web/api/info")[0] == 401
    assert _signed(home, did, key, "GET", "/web/api/info")[0] == 200, "this computer: never"
    monkeypatch.setattr(home_gate, "this_computer", lambda _w: False)
    home.limiter = home_gate.RateLimiter(total_rate=60, total_burst=360)
    for _ in range(12):
        _signed(home, did, "1" * 64, "GET", "/web/api/info")
    assert home.limiter.blocked("127.0.0.1")
    assert _signed(home, did, key, "GET", "/web/api/info")[0] == 429, "shut out"


def test_a_removed_browser_opens_nothing_at_once(web):
    home, api, _host, _s = web
    did, key = _pair(home, api)
    other, other_key = _pair(home, api, name="Phone browser")
    assert _signed(home, did, key, "GET", "/web/api/info")[0] == 200
    api.revoke(did, api.store.get(did))
    assert _signed(home, did, key, "GET", "/web/api/info")[0] == 401
    status, _h, out = _signed(home, other, other_key, "POST", "/web/api/forget", {})
    assert status == 200 and out == {"forgotten": True}
    assert api.store.get(other) is None
    assert _signed(home, other, other_key, "GET", "/web/api/info")[0] == 401


def test_a_picture_s_address_is_signed_and_runs_out(web):
    home, api, _host, _s = web
    did, key = _pair(home, api)
    _st, _h, page = _signed(home, did, key, "GET", "/web/api/channels")
    logo = next(ch["logo"] for ch in page["items"] if ch["name"] == "One")
    assert re.fullmatch(rf"/web/pic/{did}/logos/[0-9a-f]{{20}}", logo)
    assert _call(home, "GET", logo)[0] == 401, "unsigned"
    until = str(int(time.time() * 1000) + 60_000)
    sign = phone_remote.signature(key, "GET", logo, until, "picture")
    status = _call(home, "GET", f"{logo}?x={until}&s={sign}")[0]
    assert status in (200, 404, 502, 503), "signed: the logo's own answer"
    past = str(int(time.time() * 1000) - 1000)
    sign = phone_remote.signature(key, "GET", logo, past, "picture")
    assert _call(home, "GET", f"{logo}?x={past}&s={sign}")[0] == 401


# -- what a kids device sees ---------------------------------------------------------------------

def test_a_kids_browser_sees_its_kids_profile_s_lineup_alone(web):
    home, api, _host, _s = web
    home.config.adult = True
    home.refresh()
    kid, kid_key = _pair(home, api, kids=True)
    assert api.store.get(kid).kids and api.store.get(kid).profile == KIDS_ID
    _st, _h, page = _signed(home, kid, kid_key, "GET", "/web/api/channels")
    assert {ch["name"] for ch in page["items"]} == {"One", "Two", "Three"}
    _st, _h, info = _signed(home, kid, kid_key, "GET", "/web/api/info")
    assert "recordings" not in info["sections"]
    assert _signed(home, kid, kid_key, "GET", "/web/api/recordings")[0] == 403
    status, _h, _b = _signed(home, kid, kid_key, "POST", "/web/api/play",
                             {"what": "rec", "id": "r_0"})
    assert status == 403


def test_a_kids_browser_sees_the_folders_for_kids_alone(shared, served):
    home = served[0]
    home.config.web = True
    api = shared[0]
    kid, kid_key = _pair(home, api, kids=True)
    _st, _h, films = _signed(home, kid, kid_key, "GET", "/web/api/files?kind=films")
    assert films["items"] == []
    _st, _h, series = _signed(home, kid, kid_key, "GET", "/web/api/files?kind=series")
    assert [s["name"] for s in series["items"]] == ["Bluey"]
    grown, grown_key = _pair(home, api, name="Laptop")
    _st, _h, theirs = _signed(home, grown, grown_key, "GET", "/web/api/files?kind=films")
    heat = theirs["items"][0]
    assert _signed(home, kid, kid_key, "GET", f"/web/api/files/item/{heat['id']}")[0] == 404
    status, _h, _b = _signed(home, kid, kid_key, "POST", "/web/api/play",
                             {"what": "file", "id": heat["id"]})
    assert status == 404


# -- media and the logs ---------------------------------------------------------------------------

def test_a_browser_s_read_of_a_shared_file_ends_as_it_is_hidden_or_no_longer_shared(shared):
    from types import SimpleNamespace

    from dopeiptv.core.recording import RecordingManager
    api, settings, _media, _kids = shared
    grown, kid = (api.store.get(base._pair(api, "watch", kids=k)[1]) for k in (False, True))
    it = next(f for f in api.library.snapshot().films if f.title == "Heat")
    api.library_plays = SimpleNamespace(touch=lambda _play: None)

    def alive(dev):
        play = SimpleNamespace(ended=False, device_id=dev.id, iid=it.iid, path=it.path)
        return web_play._alive(api, play, it)()
    assert alive(grown) and not alive(kid), "the folder is not one for kids"
    keep = RecordingManager.__new__(RecordingManager)
    assert keep.set_hidden(it.path, True) and not alive(grown)
    assert keep.set_hidden(it.path, False) and alive(grown)
    lib._share(settings, on=False)
    api.library.look()
    end = time.monotonic() + 10
    while api.library.on and time.monotonic() < end:
        time.sleep(0.01)
    assert not alive(grown)


def _clip(path, vcodec="libx264", acodec="aac", seconds=6, fmt=None):
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25",
           "-f", "lavfi", "-i", "sine=frequency=440", "-t", str(seconds),
           "-pix_fmt", "yuv420p", "-c:v", vcodec, "-c:a", acodec]
    subprocess.run(cmd + (["-f", fmt] if fmt else []) + [str(path)], check=True, timeout=120)


@pytest.fixture
def films(served, tmp_path):
    home, api, _host, settings = served
    home.config.web = True
    folder = tmp_path / "films"
    folder.mkdir()
    _clip(folder / "Web.2021.mp4")
    _clip(folder / "Old.1999.mkv", vcodec="libx264", acodec="ac3")
    _clip(folder / "Odd.1989.mkv", vcodec="mpeg2video", acodec="mp2")
    lib._share(settings, (folder, False))
    lib._walked(api, lambda snap: len(snap.films) == 3)
    work = tmp_path / "cache"
    api.library_plays = st.Plays(api, base=str(work))
    return home, api, work


def _film_id(home, did, key, name):
    _st, _h, page = _signed(home, did, key, "GET", "/web/api/files?kind=films")
    return next(f["id"] for f in page["items"] if f["name"] == name)


@needs_ffmpeg
@needs_player
def test_a_file_plays_by_its_play_s_key_and_no_key_is_logged(films, caplog):
    home, api, _work = films
    caplog.set_level(logging.DEBUG)
    did, key = _pair(home, api)
    fid = _film_id(home, did, key, "Web")
    status, _h, play = _signed(home, did, key, "POST", "/web/api/play", {"what": "file", "id": fid})
    assert status == 200 and play["how"] == "file", play
    url = play["url"]
    m = re.fullmatch(r"/web/media/(p_[0-9a-f]{20})/([A-Za-z0-9_-]{22})/file", url)
    assert m, url
    play_key = m.group(2)
    status, h, data = _call(home, "GET", url, headers={"Range": "bytes=0-11"})
    assert status == 206 and data[4:8] == b"ftyp", "a <video> sends no header: its key opens it"
    wrong = url.replace(play_key, "A" * 22)
    assert _call(home, "GET", wrong)[0] == 401
    status, _h, kept = _signed(home, did, key, "POST", "/web/api/keep",
                               {"play": play["play"], "position": 3, "length": 6})
    assert status == 200 and kept == {"kept": False}, "no profile watched as: nothing kept"
    assert _signed(home, did, key, "POST", "/web/api/stop", {"play": play["play"]})[0] == 200
    assert _call(home, "GET", url)[0] == 404, "ended"
    text = caplog.text
    for secret in (key, play_key):
        assert secret not in text


@needs_ffmpeg
@needs_player
def test_a_file_a_browser_cannot_play_becomes_hls_and_a_removed_browser_ends_it(films):
    home, api, _work = films
    did, key = _pair(home, api)
    fid = _film_id(home, did, key, "Old")
    status, _h, play = _signed(home, did, key, "POST", "/web/api/play", {"what": "file", "id": fid})
    assert status == 200 and play["how"] == "hls" and play["url"].endswith("/index.m3u8"), play
    status, h, text = _call(home, "GET", play["url"])
    assert status == 200 and h["Content-Type"] == "application/vnd.apple.mpegurl"
    assert b"#EXT-X-MAP:URI=\"init.mp4\"" in text
    status, _h, master = _call(home, "GET", play["master"])
    assert status == 200 and re.search(rb'CODECS="avc1\.[0-9a-f]{6},mp4a\.40\.2"', master), master
    odd = _film_id(home, did, key, "Odd")
    status, _h, said = _signed(home, did, key, "POST", "/web/api/play", {"what": "file", "id": odd})
    if own_convert.makes_pictures():
        assert status == 200 and said["work"] == "convert", said
        assert st.wait_for(api.library_plays.get(said["play"]), "master.m3u8", wait=60)
        _s, _h, master = _call(home, "GET", said["master"])
        assert re.search(rb'CODECS="avc1\.[0-9a-fA-F]{6},mp4a\.40\.2"', master), "MPEG-2 made H.264"
        play = said
    else:
        assert status == 501, "a player from before the encoder: refused, in words"
    api.revoke(did, api.store.get(did))
    assert _call(home, "GET", play["url"])[0] == 404, "its play ended with it"


@needs_ffmpeg
@needs_player
@pytest.mark.skipif(not own_convert.makes_pictures(), reason="a player from before the encoder")
def test_the_quality_picked_is_what_comes(films, tmp_path):
    home, api, _work = films
    did, key = _pair(home, api)
    fid = _film_id(home, did, key, "Web")
    ask = {"what": "file", "id": fid, "max_height": 144, "max_bitrate": 400_000}
    status, _h, play = _signed(home, did, key, "POST", "/web/api/play", ask)
    assert status == 200 and (play["work"], play["max_height"], play["fixed"]) == ("convert", 144, False), play
    seg = st.wait_for(api.library_plays.get(play["play"]), "index.m3u8", wait=60)
    assert seg
    whole = tmp_path / "made.mp4"
    whole.write_bytes(_call(home, "GET", play["url"].replace("index.m3u8", "init.mp4"))[2]
                      + _call(home, "GET", play["url"].replace("index.m3u8", "seg00000.m4s"))[2])
    said = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries",
                           "stream=codec_name,height", "-of", "csv=p=0", str(whole)],
                          capture_output=True, text=True, check=True, timeout=60).stdout
    assert said.split()[0].strip(",") == "h264,144"
    status, _h, said = _signed(home, did, key, "POST", "/web/api/play", {**ask, "max_height": "144"})
    assert status == 422


@needs_ffmpeg
@needs_player
def test_what_the_browser_says_it_plays_is_copied_to_it(films):
    home, api, _work = films
    did, key = _pair(home, api)
    fid = _film_id(home, did, key, "Old")
    status, _h, play = _signed(home, did, key, "POST", "/web/api/play",
                               {"what": "file", "id": fid, "can": ["ac3", "dts", 7]})
    assert status == 200 and st.wait_for(api.library_plays.get(play["play"]), "master.m3u8", wait=30)
    _s, _h, master = _call(home, "GET", play["master"])
    assert b"ac-3" in master, "its AC-3 as it is"
    assert web_play.can_of({"can": ["ac3", "hevc", "mkv", "dts"]}) == web_play.CAN | {"ac3", "hevc"}
    assert web_play.can_of({"can": "ac3"}) == web_play.can_of({}) == web_play.CAN


# -- a stream handed over in pieces ------------------------------------------------------------

def test_a_live_hls_slides_and_a_films_keeps_all_of_it():
    p = st.Plan(st.REMUX, "copy", "aac")
    live, film = st.options_of(p, live=True), st.options_of(p)
    assert (live["record-window"], live["record-segment"]) == (st.LIVE_LIST, st.LIVE_SEGMENT_S)
    assert (film["record-window"], film["record-segment"]) == (0, st.SEGMENT_S)


@needs_ffmpeg
@needs_player
def test_a_channel_s_plan_is_its_pmt_s_word_not_the_packets_that_came_first(tmp_path):
    """A channel's first bytes may hold its picture's packets alone: the
    sound the PMT names is planned for all the same."""
    src = tmp_path / "busy.ts"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=25",
                    "-f", "lavfi", "-i", "sine=frequency=440", "-t", "2",
                    "-c:v", "mpeg2video", "-b:v", "12M", "-c:a", "mp2", "-f", "mpegts", str(src)],
                   check=True, timeout=120)
    data = src.read_bytes()
    look = web_play._ts_plan()
    plan = None
    for i in range(0, 64 * 1024, 4 * 188):
        plan = plan or look(data[i:i + 4 * 188])
    assert plan == st.Plan(st.CONVERT, "h264", "aac")
    assert web_play._ts_plan()(b"\x47" + bytes(187)) is None, "nothing named yet: no plan"


@needs_ffmpeg
def test_a_channel_in_half_pictures_or_larger_than_picked_is_made_over(tmp_path):
    """The channel's own word (core/h264_head.py), not its codec's name."""
    def clip(name, *more):
        src = tmp_path / name
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=25", "-t", "1",
                        "-c:v", "libx264", "-preset", "ultrafast", *more, "-f", "mpegts", str(src)],
                       check=True, timeout=120)
        return src.read_bytes()

    def planned(data, *how):
        look, plan = web_play._ts_plan(*how), None
        for i in range(0, len(data), 65536):
            plan = plan or look(data[i:i + 65536])
        return plan
    whole, half = clip("p.ts"), clip("i.ts", "-flags", "+ildct+ilme", "-x264opts", "tff=1")
    assert planned(whole).video == "copy" and planned(half).video == "h264"
    assert planned(half, web_play.CAN - {"progressive"}).video == "copy"
    assert planned(whole, web_play.CAN, st.Wish(height=1080)).video == "copy"
    small = planned(whole, web_play.CAN, st.Wish(height=720))
    assert (small.how, small.height) == (st.CONVERT, 720)
    assert planned(whole, web_play.CAN, st.Wish(bitrate=3_500_000)).height == 720


def test_a_play_that_could_not_be_made_says_why(web, tmp_path):
    from tests.own_player import Job
    home, api, _host, _s = web
    did, key = _pair(home, api)
    job = Job()
    play = st.Play("p_" + "a" * 20, b"", did, "live:p1:1", "", st.CONVERT, time.monotonic(), job=job,
                   folder=str(tmp_path), live=True)
    api.library_plays = plays = st.Plays(api, base=str(tmp_path))
    plays._by_id[play.id] = play
    assert _signed(home, did, key, "POST", "/web/api/keep", {"play": play.id})[2] == {"kept": False}
    job.code, job.reason = 1, 1
    _s, _h, said = _signed(home, did, key, "POST", "/web/api/keep", {"play": play.id})
    assert said == {"kept": False, "failed": "convert_failed", "why": "own_why_full"}
    assert said["why"] in web_page.WORDS, "the page has the words"


@needs_ffmpeg
@needs_player
def test_a_fed_live_stream_becomes_hls_with_its_codecs_said(tmp_path):
    """The measurement the web player rests on: a generated MPEG-TS channel
    (H.264 copied) handed over in pieces, a live fMP4 playlist and a master that names the codecs a browser's Media
    Source Extensions ask about."""
    for acodec, want in (("mp2", "aac"), ("aac", "copy"), ("ac3", "aac")):
        src = tmp_path / f"in-{acodec}.ts"
        _clip(src, vcodec="libx264", acodec=acodec, seconds=12, fmt="mpegts")
        data = src.read_bytes()
        look = web_play._ts_plan()
        plan = None
        for i in range(0, len(data), 65536):
            plan = plan or look(data[i:i + 65536])
        assert plan is not None and plan.video == "copy" and plan.audio == want, plan
        api = types.SimpleNamespace(store=None)
        plays = st.Plays(api, base=str(tmp_path / f"work-{acodec}"))
        dev = types.SimpleNamespace(id="d_" + "1" * 16)
        tap = web_play._Tap(lambda _b: True, lambda: None)
        tap.write(data)
        tap.finish()
        began = time.monotonic()
        play, _key = plays.begin_fed(dev, "live:p1:1", plan, tap.attach, live=True)
        try:
            index = st.wait_for(play, "index.m3u8", wait=30)
            assert index is not None, "a playlist within its first segments"
            first = time.monotonic() - began
            master = st.wait_for(play, "master.m3u8")
            text = open(master, encoding="utf-8").read()
            assert re.search(r'CODECS="avc1\.[0-9a-fA-F]{6},mp4a\.40\.2"', text), text
            assert first < 30
            assert "#EXT-X-PLAYLIST-TYPE" not in open(index, encoding="utf-8").read()
        finally:
            plays.end(play)
        assert not os.path.exists(os.path.join(str(tmp_path / f"work-{acodec}"), play.id))


# -- the page -------------------------------------------------------------------------------------

def test_the_page_s_csp_holds_its_own_hashes_and_nothing_from_elsewhere(web):
    home, _api, _host, _s = web
    status, h, raw = _call(home, "GET", "/web/", headers={"Accept-Language": "sv-SE,sv;q=0.9"})
    assert status == 200 and h["Content-Type"].startswith("text/html")
    html = raw.decode("utf-8")
    csp = h["Content-Security-Policy"]
    scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
    styles = re.findall(r"<style>(.*?)</style>", html, re.S)
    assert len(scripts) == 1 and len(styles) == 1
    for kind, blocks in (("script-src", scripts), ("style-src", styles)):
        for block in blocks:
            digest = base64.b64encode(hashlib.sha256(block.encode("utf-8")).digest()).decode()
            assert f"{kind} 'sha256-{digest}'" in csp
    for part in ("default-src 'none'", "connect-src 'self'", "frame-ancestors 'none'",
                 "base-uri 'none'", "form-action 'none'", "media-src 'self' blob:"):
        assert part in csp
    assert "unsafe" not in csp and "http" not in csp
    assert not re.search(r"""(src|href)\s*=\s*["']?(https?:)?//""", html), "nothing from elsewhere"
    assert not re.search(r"\son[a-z]+\s*=", html.split("<script>")[0]), "no inline handlers"
    assert '<html lang="sv" dir="ltr">' in html and i18n.tr_in("sv", "webp_pair_go") in html
    assert re.search(r"<video[^>]*\scontrols", html)
    status, h, raw = _call(home, "GET", "/web/", headers={"Accept-Language": "ar"})
    assert 'dir="rtl"' in raw.decode("utf-8")
    assert hashlib.sha256(web_page.F_LABEL.encode()).digest() == sp.F_WEB


def test_the_page_s_colours_are_the_app_s_own_and_plain(monkeypatch):
    html, _csp = web_page.render({"bg": "#101010", "text": "red;}body{x:y"},
                                 {"bg": "#ffffff"}, {"webp_pair_go": "</script><b>"})
    text = html.decode("utf-8")
    assert "red;}" not in text, "a colour is #rrggbb or nothing"
    assert "</script><b>" not in text, "words are data, never markup"


def _node():
    found = shutil.which("node")
    if found is None and os.path.exists("/opt/node22/bin/node"):
        found = "/opt/node22/bin/node"
    if found is None:
        pytest.skip("no node here")
    return found


def _run_page_part(tmp_path, tail):
    """The page's script up to its requests - its crypto, the keys, the
    proofs and the HLS player's readers - run by node with *tail* after it."""
    html, _csp = web_page.render({}, {}, {})
    script = re.search(r"<script>(.*?)</script>", html.decode("utf-8"), re.S).group(1)
    head = script[:script.index("// -- signed requests")]
    harness = tmp_path / "harness.js"
    harness.write_text("const window = {};\n"
                       "const document = {documentElement: {lang: 'en'}, getElementById: () => null};\n"
                       + head + "\n" + tail, encoding="utf-8")
    out = subprocess.run([_node(), str(harness)], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_the_page_s_keys_proofs_and_key_are_the_server_s(tmp_path):
    code, sid = "7JK3M-PQ29X", bytes(range(16))
    n_d, n_s = bytes(range(32, 64)), bytes(range(64, 96))
    device = {"kind": "browser", "name": "Firefox · Linux \u00e5\"\\"}
    rounds = 1000
    k_device, k_server = sp.keys(code, sid, rounds)
    did = "d_0123456789abcdef"
    want = {"raw": "7JK3MPQ29X",
            "proof": sp.b64(sp.device_proof(k_device, sp.F_WEB, sid, n_d, device)),
            "answer": sp.b64(sp.server_proof(k_server, sp.F_WEB, sid, n_d, n_s, did)),
            "key": sp.web_key(k_server, sid, n_d, n_s).hex(),
            "f": sp.b64(sp.F_WEB)}
    tail = (f"(async () => {{\n"
            f"  const raw = rawCode({json.dumps(code)}), sid = unb64({json.dumps(sp.b64(sid))});\n"
            f"  const nd = unb64({json.dumps(sp.b64(n_d))}), ns = unb64({json.dumps(sp.b64(n_s))});\n"
            f"  const k = await pairKeys(raw, sid, {rounds}), device = {json.dumps(device)};\n"
            f"  console.log(JSON.stringify({{raw, proof: b64(pairProof(k, sid, nd, device)),\n"
            f"    answer: b64(serverProof(k, sid, nd, ns, {json.dumps(did)})),\n"
            f"    key: webKey(k, sid, nd, ns), f: b64(F_WEB())}}));\n"
            f"}})();\n")
    assert _run_page_part(tmp_path, tail) == want
    assert _run_page_part(tmp_path, "console.log(JSON.stringify([rawCode('7jk3m pq29x'), "
                          "rawCode('7JK3M-PQ29'), rawCode('7JK3M-PQ29I')]));\n") == [
        "7JK3MPQ29X", "", ""], "the code read as the server reads it"


#: As little of a browser as the page's lists need: elements that keep what
#: is put in them, and requests the test answers when it likes (``answer``).
_BROWSER = """
class El {
  constructor() { this.kids = []; this.dataset = {}; this.style = {}; this.options = this.kids; this.hidden = false; this.value = "";
    this.said = ""; this.on = {}; this.classList = {add() {}, remove() {}, toggle() {}}; }
  get children() { return this.kids; }
  get textContent() { return this.said; }
  set textContent(t) { this.said = t; this.kids.length = 0; }
  setAttribute() {} removeAttribute() {} getAttribute() { return null; }
  appendChild(k) { this.kids.push(k); } append(...k) { this.kids.push(...k); }
  addEventListener(n, f) { this.on[n] = f; }
  contains() { return false; } getClientRects() { return []; } focus() {} pause() {} load() {} canPlayType() { return ""; }
  querySelector() { return this.kids[0]; } querySelectorAll() { return this.kids; }
}
const made = {};
const window = {addEventListener() {}};
const document = {documentElement: {lang: "en"}, hidden: true, addEventListener() {}, createElement: () => new El(),
  getElementById: (id) => made[id] = made[id] || new El()};
const asked = [];
function call(route, body) { return new Promise((ok) => asked.push({route, body, ok})); }
async function answer(route, data) {
  const i = asked.findIndex((a) => a.route.split("?")[0] === route);
  if (i < 0) throw new Error("not asked: " + route + " of " + asked.map((a) => a.route));
  asked.splice(i, 1)[0].ok(data);
  await new Promise((ok) => setTimeout(ok, 0));
}
"""


def _run_page(tmp_path, tail):
    """The whole page's script run by node in _BROWSER, then *tail*."""
    html, _csp = web_page.render({}, {}, {})
    script = re.search(r"<script>(.*?)</script>", html.decode("utf-8"), re.S).group(1)
    was = "async function call(route, body) {"
    assert script.count(was) == 1
    harness = tmp_path / "harness.js"
    harness.write_text(_BROWSER + script.replace(was, "async function asks(route, body) {")
                       + "\n(async () => {\n" + tail + "\nprocess.exit(0);\n})();\n", encoding="utf-8")
    out = subprocess.run([_node(), str(harness)], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_a_tab_left_while_it_is_read_puts_nothing_in_the_next(tmp_path):
    """Movies left for Series and then for Live TV before the sources were
    told: one list of sources, and none of it over the channels; recordings
    left for Movies the same."""
    both = json.dumps({"items": [{"id": "a", "films": True, "series": True},
                                 {"id": "b", "films": True, "series": True}]})
    got = _run_page(tmp_path, f"""
      openTab("films"); openTab("series");
      await answer("sources", {both}); await answer("sources", {both});
      const options = $("source").options.length;
      openTab("films"); openTab("live");
      await answer("sources", {both});
      await answer("channels", {{items: [{{source: "a", stream: "1", name: "One"}}]}});
      const live = [$("source").hidden, rows.map((r) => r.name)];
      openTab("recordings"); openTab("live");
      await answer("recordings", {{items: [{{id: "r", title: "Old"}}]}});
      await answer("channels", {{items: [{{source: "a", stream: "1", name: "One"}}]}});
      const again = rows.map((r) => r.name || r.title);
      openTab("films");
      await answer("sources", {{items: []}});
      console.log(JSON.stringify([options, live, again, $("list").children.length]));""")
    assert got == [2, [True, ["One"]], ["One"], 0]


def test_the_film_picked_last_is_the_one_that_plays(tmp_path):
    got = _run_page(tmp_path, """
      tab = "films";
      picked({source: "a", film: "1", name: "First"});
      picked({source: "a", film: "2", name: "Second"});
      await answer("films/a/2", {}); await answer("films/a/1", {});
      const played = asked.filter((a) => a.route === "play").map((a) => a.body.film);
      picked({source: "a", film: "3", name: "Third"});
      tab = "live";
      await answer("films/a/3", {});
      console.log(JSON.stringify([played, asked.filter((a) => a.route === "play").length]));""")
    assert got == [["2"], 1]


def test_a_list_still_read_as_something_plays_is_there_after_it(tmp_path):
    got = _run_page(tmp_path, """
      openTab("live");
      play({what: "live", source: "a", stream: "1", follow: true}, "One", "", 0);
      await answer("channels", {items: [{source: "a", stream: "1", name: "One"}]});
      back();
      console.log(JSON.stringify([$("list").children.length, $("listSay").textContent]));""")
    assert got == [1, ""]


@needs_ffmpeg
@needs_player
def test_the_page_reads_the_codecs_the_server_writes(tmp_path):
    """What the page's own Media Source player asks the browser about: the
    master's CODECS, else the init segment's sample entries."""
    src = tmp_path / "in.ts"
    _clip(src, vcodec="libx264", acodec="mp2", seconds=8, fmt="mpegts")
    plays = st.Plays(types.SimpleNamespace(store=None), base=str(tmp_path / "work"))
    tap = web_play._Tap(lambda _b: True, lambda: None)
    tap.write(src.read_bytes())
    tap.finish()
    play, _key = plays.begin_fed(types.SimpleNamespace(id="d_" + "2" * 16), "live:p1:2",
                                 st.Plan(st.REMUX, "copy", "aac"), tap.attach, live=True)
    try:
        assert st.wait_for(play, "index.m3u8", wait=30), "the playlist first, then the rest"
        master = st.wait_for(play, "master.m3u8")
        init = st.wait_for(play, "init.mp4")
        assert master and init
        text = open(master, encoding="utf-8").read()
        data = open(init, "rb").read()
    finally:
        plays.end(play)
    want = re.search(r'CODECS="([^"]+)"', text).group(1)
    got = _run_page_part(tmp_path, f"console.log(JSON.stringify([codecsOf({json.dumps(text)}), "
                                   f"initCodecs(unb64({json.dumps(sp.b64(data))}).buffer)]));\n")
    assert got[0] == want
    assert sorted(got[1]) == sorted(want.split(",")), (got, want)


# -- the stream's hand-over to ffmpeg ---------------------------------------------------------

class _SlowInput:
    """ffmpeg's input, whose first write waits until it is let go on."""

    def __init__(self):
        import threading
        self.got, self.closed = [], False
        self.entered, self.go = threading.Event(), threading.Event()

    def write(self, data):
        self.entered.set()
        assert self.go.wait(10)
        self.got.append(bytes(data))

    def close(self):
        self.closed = True


def test_what_comes_while_the_held_bytes_are_handed_on_is_handed_on_too():
    """The stream keeps coming while what was held is written to ffmpeg: it
    follows, in order, and an end meanwhile still closes ffmpeg's input - a
    hole in the stream was a broken picture, and an input left open an HLS
    that never ended."""
    import threading
    tap = web_play._Tap(lambda _b: True, lambda: None)
    tap.write(b"first")
    out = _SlowInput()
    t = threading.Thread(target=tap.attach, args=(out,))
    t.start()
    try:
        assert out.entered.wait(10), "the held bytes are being written"
        tap.write(b"second")
        tap.write(b"third")
        tap.finish()
    finally:
        out.go.set()
        t.join(10)
    assert not t.is_alive()
    assert out.got == [b"first", b"second", b"third"]
    assert out.closed, "the stream ended meanwhile: ffmpeg's input is closed"
    tap2 = web_play._Tap(lambda _b: True, lambda: None)
    tap2.write(b"a")
    straight = _SlowInput()
    straight.go.set()
    tap2.attach(straight)
    tap2.write(b"b")
    assert straight.got == [b"a", b"b"] and not straight.closed


def test_an_ffmpeg_slower_than_the_provider_gets_the_whole_film(monkeypatch):
    """A film converted slower than it arrives: past HOLD_MAX the provider
    waits - the film was cut short there, and ended early in the browser."""
    import threading
    monkeypatch.setattr(web_play, "HOLD_MAX", 4096)
    tap = web_play._Tap(lambda _b: True, lambda: None)
    pieces = [bytes([n % 251]) * 1024 for n in range(200)]
    tap.write(pieces[0])
    out = _SlowInput()
    write, most = out.write, []

    def slow(data):
        time.sleep(0.002)
        most.append(tap._size)
        write(data)
    out.write = slow
    failed = []

    def provider():
        try:
            for p in pieces[1:]:
                tap.write(p)
            tap.finish()
        except OSError as e:
            failed.append(e)
    handing = threading.Thread(target=tap.attach, args=(out,))
    handing.start()
    assert out.entered.wait(10) or out.go.is_set()
    feeding = threading.Thread(target=provider)
    feeding.start()
    time.sleep(0.1)
    out.go.set()
    for t in (handing, feeding):
        t.join(20)
        assert not t.is_alive()
    assert not failed, failed
    assert b"".join(out.got) == b"".join(pieces)
    assert out.closed and max(most) <= 4096 + 1024


def test_a_provider_that_waits_is_let_go_when_the_play_is_closed(monkeypatch):
    import threading
    monkeypatch.setattr(web_play, "HOLD_MAX", 10)
    tap = web_play._Tap(lambda _b: True, lambda: None)
    tap.write(b"x")
    out, said = _SlowInput(), []
    handing = threading.Thread(target=tap.attach, args=(out,))
    handing.start()
    assert out.entered.wait(10)

    def provider():
        try:
            for _ in range(5):
                tap.write(b"y" * 8)
        except OSError:
            said.append("closed")
    feeding = threading.Thread(target=provider)
    feeding.start()
    time.sleep(0.1)
    assert feeding.is_alive()
    tap.close()
    feeding.join(5)
    out.go.set()
    handing.join(5)
    assert said == ["closed"] and not handing.is_alive()


def test_a_film_that_outran_what_is_held_is_refused_not_cut_short(monkeypatch):
    """More than HOLD_MAX came while the film's head was looked into: the
    play is refused - never made of the held bytes alone, a film that ends
    after a minute with no word."""
    import threading

    from dopeiptv.services import server_sessions as ss
    from dopeiptv.services.server_api import ApiError
    probing, over = threading.Event(), threading.Event()
    ended, begun = [], []
    title = types.SimpleNamespace(ext="mkv", kind="film", ident="7")
    s = types.SimpleNamespace(source="p1", file=title)
    sessions = types.SimpleNamespace(end=lambda _s, why: ended.append(why))
    monkeypatch.setattr(web_play, "_session", lambda *a: (sessions, s))

    def serve_file(_sessions, h, _s, _method, _alive):
        h.wfile.write(b"\0" * web_play.SNIFF_BYTES)
        assert probing.wait(10)
        try:
            while True:
                h.wfile.write(b"\0" * (4 << 20))
        finally:
            over.set()

    class Plays:
        def probe_head(self, _head):
            probing.set()
            assert over.wait(10)
            return st.Media(frozenset({"matroska"}), "h264", "aac", 2, 60.0)

        def begin_fed(self, *a, **k):
            begun.append(a)

    monkeypatch.setattr(ss, "serve_file", serve_file)
    monkeypatch.setattr(st, "plays_of", lambda _api: Plays())
    api = types.SimpleNamespace(store=types.SimpleNamespace(get=lambda _d: object()))
    dev = types.SimpleNamespace(id="d_" + "3" * 16)
    with pytest.raises(ApiError) as e:
        web_play._begin_title(types.SimpleNamespace(), api, dev, "192.168.1.9", {})
    assert e.value.status == 503 and not begun
    assert ended, "its session is let go"
