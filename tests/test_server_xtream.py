"""The home server's Xtream-compatible output's live channels (services/
server_xtream.py, step 7 of docs/design/server-api.md, section 12): off
until turned on; a login per player - its name and 8 characters, kept as its hash and
looked up as one; wrong ones counted towards the lock-out; server mode's
lineup and nothing else (hidden, locked and adult categories left out, a
kids login the kids rules); every stream through the restream, the account
limit holding; no provider address or login in anything a player gets; the
logins made and revoked from the API, the server's page and dopeiptvctl."""
from __future__ import annotations

import base64
import dataclasses
import io
import json
import os
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import pytest

from dopeiptv import ctl
from dopeiptv.core import hdhr, home_gate
from dopeiptv.core import server_devices as sd
from dopeiptv.core.dvr_ingest import wait_until
from dopeiptv.core.dvr_pool import DvrPool
from dopeiptv.services import home_server as hs
from dopeiptv.services import server_api as sa
from dopeiptv.services import server_xtream as sx
from tests.test_server_api import (ADMIN, KIDS_ID, OPENER, PROFILES, SID, TOKEN, Client, FakeClient,
                                   FakeSettings, Host, _pair)
from tests.test_server_mode import provider  # noqa: F401 - the fixture


class ProviderClient(FakeClient):
    def __init__(self, base):
        self.base = base

    def live_url(self, sid, fmt="ts"):
        return f"{self.base}/live/{sid}.ts"


@pytest.fixture
def xt(tmp_path, provider):  # noqa: F811
    pool = DvrPool(tmp_path / "dvr", 60.0, 10 ** 9, min_free=0)
    host = Host(pool)
    client = ProviderClient(f"http://127.0.0.1:{provider.server_address[1]}")
    cfg = hs.Config(port=0, token=TOKEN, admin=ADMIN, device_id=hdhr.new_device_id(), xtream=True)
    home = hs.HomeServer(host, cfg, bind="127.0.0.1", discovery_port=0,
                         make_client=lambda _pl: client,
                         guide_path=lambda pid: str(tmp_path / f"epg_{pid}.xml"))
    home.start()
    home.restream.grace = 0.3
    home.restream.TICK = 0.1
    settings = FakeSettings()
    settings.values["profiles_list"] = json.dumps(PROFILES)
    api = sa.ApiServer(home, sd.DeviceStore(settings), SID, str(tmp_path / "server-tls"), port=0,
                       bind="127.0.0.1", rounds=1000)
    api.start()
    home.api = api
    yield home, api, settings, provider, tmp_path
    home.stop()
    pool.close_all(wait=2.0)


def _get(home, path, headers=None, method="GET"):
    req = urllib.request.Request(f"http://127.0.0.1:{home.port}{path}", headers=headers or {},
                                 method=method)
    try:
        r = OPENER.open(req, timeout=10)
        return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def _api(home, login, **params):
    q = "&".join([f"username={quote(login[0])}", f"password={quote(login[1])}",
                  *(f"{k}={quote(str(v))}" for k, v in params.items())])
    status, _h, body = _get(home, f"/player_api.php?{q}")
    assert status == 200, body
    return json.loads(body)


def _login(api, kids=False, name="Living room TiviMate"):
    made = api.new_credential("xtream", name, kids, KIDS_ID if kids else "", by="a test")
    # As the server writes it in its own addresses: without the "-" it is shown with.
    return made["username"], made["password"].replace("-", ""), made["device"]["id"]


# -- the login -------------------------------------------------------------------------------

def test_the_output_is_off_until_turned_on(xt):
    home, api, _s, _p, _t = xt
    user, password, _d = _login(api)
    home.config.xtream = False
    for path in (f"/player_api.php?username={user}&password={password}", "/get.php",
                 "/xmltv.php", f"/live/{user}/{password}/1.ts"):
        assert _get(home, path)[0] == 404, path


def test_a_login_is_the_player_s_name_and_a_short_password_kept_as_its_hash(xt):
    """Typed with a TV's remote: the player's name as its user name and 8
    characters with no look-alikes, shown as two groups (about 40 bits -
    the home network and the tunnel alone, wrong tries locked out)."""
    home, api, settings, _p, _t = xt
    made = api.new_credential("xtream", "Living room TiviMate", False, "", by="a test")
    user, password, did = made["username"], made["password"], made["device"]["id"]
    plain = password.replace("-", "")
    assert len(password) == 9 and password[4] == "-" and len(plain) == sd.SHORT_PASS_LEN
    assert set(plain) <= set(sd.LOGIN_ALPHABET)
    stored = json.dumps(settings.values)
    assert password not in stored and plain not in stored
    assert sd.login_hash(user, password) in stored
    dev = api.store.get(did)
    assert dev.kind == "xtream" and dev.scopes == ("xtream",) and not dev.kids
    assert user == sd.user_of(dev.name)
    for typed in (password, plain, plain.lower(), f" {plain[:4]} {plain[4:]} "):
        assert api.store.by_login(user.upper(), typed).id == did, typed
    other = "3" if plain.endswith("2") else "2"
    assert api.store.by_login(user, plain[:-1] + other) is None
    assert api.store.by_login(user + "x", plain) is None
    assert api.store.by_token(password) is None, "a login is no token of the API"
    # As a player sends what was typed, the "-" with it, in a stream's address too.
    assert _api(home, (user, password))["user_info"]["auth"] == 1
    assert sx._LIVE.fullmatch(f"/live/{user}/{password}/12.ts") is not None
    # Two players of one name are told apart; each its own password.
    _d2, user2, _p2 = api.store.add_login(dev.name)
    assert user2 == f"{user}-2"
    # A login made before (8 and 20, about 139 bits) is still taken.
    old_user, old_pass = "ABCD2345", "ABCDEFGHJKMNPQRS2345"
    old = api.store._put("Old TV", "xtream", ("xtream",), False, "",
                         sd.login_hash(old_user, old_pass))
    assert api.store.by_login(old_user.lower(), old_pass.lower()).id == old.id


def test_a_player_s_user_name_from_its_name():
    assert sd.user_of("Bedroom TV") == "bedroom-tv"
    assert sd.user_of("Åsa's iPad") == "asa-s-ipad"
    assert sd.user_of("") == sd.user_of(None) == sd.user_of("!!!") == "player"
    assert sd.user_of("Vardagsrum", {"vardagsrum"}) == "vardagsrum-2"
    assert sd.user_of("x" * 60) == "x" * sd.USER_MAX
    assert sd.user_of("x" * 60, {"x" * sd.USER_MAX}) == "x" * (sd.USER_MAX - 2) + "-2"
    assert sd.user_of("电视") == "player"
    assert sd.shown("ABCD2345") == "ABCD-2345"


class _Answer:
    """What _login answers on, without a connection."""
    headers: dict = {}

    def __init__(self):
        self.said = None

    def _json(self, status, body):
        self.said = (status, body)

    def _text(self, status, words, extra=None):
        self.said = (status, words)


def test_guesses_at_a_user_name_lock_it_for_every_address_but_its_players(xt, monkeypatch):
    """A user name is easy to guess and its password short: guesses at it
    are counted whatever address they come from - loopback, which is never
    shut out, too - and lock it; the player that uses it goes on."""
    home, api, _s, _p, _t = xt
    user, password, _d = _login(api)
    monkeypatch.setattr(sx.time, "sleep", lambda _s: None)
    assert sx._login(_Answer(), home, user, password, "192.168.1.30", True) is not None
    wrong = "22223333" if password != "22223333" else "44445555"
    for n in range(sx.GUESS_FAILS):
        assert sx._login(_Answer(), home, user, wrong, f"192.168.1.{100 + n}", True) is None
    for who in ("192.168.1.200", "127.0.0.1", "fd00::1234"):
        answer = _Answer()
        assert sx._login(answer, home, user, password, who, True) is None, who
        assert answer.said == (200, {"user_info": {"auth": 0}})
    assert sx._login(_Answer(), home, user, password, "192.168.1.30", True) is not None
    other, other_password, _d2 = _login(api, name="Bedroom")
    assert sx._login(_Answer(), home, other, other_password, "192.168.1.200", True) is not None


def _at_once(n, look, ready):
    """*n* threads in *look(i)*, let on by ``ready`` once all have begun."""
    got = [None] * n

    def run(i):
        got[i] = look(i)
    threads = [threading.Thread(target=run, args=(i,), daemon=True) for i in range(n)]
    for t in threads:
        t.start()
    ready(threads)
    for t in threads:
        t.join(20)
    assert not any(t.is_alive() for t in threads)
    return got


def test_a_player_that_asks_for_many_things_at_once_is_no_guesser(xt, monkeypatch):
    """The server just started - no address known yet - and an app opens a
    page of posters while the settings are being written: every one of its
    requests holds the right login and is let in."""
    home, api, _s, _p, _t = xt
    user, password, _d = _login(api)
    who, go, looking = "192.168.1.77", threading.Event(), []
    by_login = api.store.by_login

    def slow(*a):
        looking.append(1)
        assert go.wait(20)
        return by_login(*a)
    monkeypatch.setattr(api.store, "by_login", slow)

    def ready(_threads):
        until = time.monotonic() + 10
        while len(looking) < sx.GUESS_FAILS and time.monotonic() < until:
            time.sleep(0.01)
        assert len(looking) == sx.GUESS_FAILS, "no more than so many looked at at once"
        go.set()
    got = _at_once(24, lambda i: sx._login(_Answer(), home, user, password, who, True), ready)
    assert all(g is not None for g in got)
    assert not home.limiter.blocked(who)
    assert sx.output_of(home).guesses.begin(user.lower(), "192.168.1.78") is not None


def test_guesses_made_at_once_are_no_more_than_one_at_a_time_would_be():
    g = sx.Guesses()
    go, let = threading.Event(), []

    def guess(i):
        t = g.begin("tv", f"10.0.0.{i}")
        if t is None:
            return False
        let.append(i)
        assert go.wait(20)
        g.done("tv", f"10.0.0.{i}", t, False)
        return True

    def ready(_threads):
        until = time.monotonic() + 10
        while len(let) < sx.GUESS_FAILS and time.monotonic() < until:
            time.sleep(0.01)
        go.set()
    assert sum(_at_once(40, guess, ready)) == sx.GUESS_FAILS


def test_guesses_count_by_user_name_and_are_forgotten_in_time():
    now = [1000.0]
    g = sx.Guesses(clock=lambda: now[0])
    for n in range(sx.GUESS_FAILS * 2):
        t = g.begin("tv", f"10.0.0.{n}")
        assert t is not None and t != sx.KNOWN
        g.done("tv", f"10.0.0.{n}", t, True)
    assert g.begin("tv", "10.0.0.0") == sx.KNOWN, "a try that opens it is no guess"
    for n in range(sx.GUESS_FAILS):
        t = g.begin("tv", f"10.1.0.{n}")
        assert t is not None
        g.done("tv", f"10.1.0.{n}", t, False)
    assert g.begin("tv", "10.2.0.1") is None
    assert g.begin("radio", "10.2.0.1") is not None, "another name is not locked"
    t = g.begin("tv", "10.0.0.3")
    assert t == sx.KNOWN, "a player in use goes on"
    g.done("tv", "10.0.0.3", t, False)
    assert g.begin("tv", "10.0.0.3") is None, "a wrong try makes it a stranger"
    now[0] += sx.GUESS_LOCK_S + 1
    assert g.begin("tv", "10.2.0.1") not in (None, sx.KNOWN)
    now[0] += sx.GUESS_KNOWN_S
    assert g.begin("tv", "10.0.0.0") not in (None, sx.KNOWN), "an address unused is forgotten"
    fresh = sx.Guesses(clock=lambda: now[0])
    for _n in range(sx.GUESS_FAILS - 1):
        fresh.done("tv", "w", fresh.begin("tv", "w"), False)
    now[0] += sx.GUESS_WINDOW_S
    assert fresh.begin("tv", "w") not in (None, sx.KNOWN)
    assert fresh.begin("tv", "w") not in (None, sx.KNOWN), "older tries no longer count"
    full = sx.Guesses(clock=lambda: now[0])
    for n in range(sx.GUESS_NAMES):
        assert full.begin(f"n{n}", "w") is not None
    assert full.begin("tv", "w") is None, "names never push a count out"
    now[0] += sx.GUESS_WINDOW_S
    assert full.begin("tv", "w") is not None


def test_player_api_says_the_account_and_wrong_logins_answer_alike(xt):
    home, api, _s, _p, _t = xt
    user, password, _d = _login(api)
    got = _api(home, (user, password))
    info = got["user_info"]
    assert info["auth"] == 1 and info["status"] == "Active" and info["username"] == user
    assert info["allowed_output_formats"] == ["ts"] and info["exp_date"] is None
    assert got["server_info"]["port"] == str(home.port)
    assert got["server_info"]["server_protocol"] == "http"
    wrong_user = _api(home, ("2" * 8, password))
    wrong_pass = _api(home, (user, "2" * 20))
    assert wrong_user == wrong_pass == {"user_info": {"auth": 0}}
    status, _h, body = _get(home, "/player_api.php")
    assert status == 200 and json.loads(body) == {"user_info": {"auth": 0}}


def test_wrong_logins_shut_an_address_out(xt, monkeypatch):
    home, api, _s, _p, _t = xt
    user, password, _d = _login(api)
    monkeypatch.setattr(home_gate, "this_computer", lambda _w: False)
    monkeypatch.setattr(sx.time, "sleep", lambda _s: None)
    for _ in range(10):
        _api(home, (user, "3" * 20))
    status, _h, _b = _get(home, f"/player_api.php?username={user}&password={password}")
    assert status == 429, "shut out - its right login too"


def test_a_revoked_login_opens_nothing(xt):
    home, api, _s, _p, _t = xt
    user, password, did = _login(api)
    admin, _a = _pair(api, "admin", kind="desktop")
    assert Client(api, admin).call("DELETE", f"/api/v1/devices/{did}")[0] == 204
    assert _api(home, (user, password)) == {"user_info": {"auth": 0}}


# -- what it answers -------------------------------------------------------------------------

def test_the_lineup_is_server_mode_s_and_names_no_provider(xt, provider):  # noqa: F811
    home, api, _s, _p, _t = xt
    login = _login(api)[:2]
    cats = _api(home, login, action="get_live_categories")
    names = {c["category_name"] for c in cats}
    assert "News" in names and not names & {"Hidden", "XXX Adult", "Locked"}
    streams = _api(home, login, action="get_live_streams")
    by_name = {s["name"]: s for s in streams}
    assert {"One", "Two", "Three", "Loose"} <= set(by_name)
    assert not set(by_name) & {"Secret", "Night", "Kid lock", "Marked", "By hand"}
    ids = [s["stream_id"] for s in streams]
    assert len(set(ids)) == len(ids) and all(1 <= i <= sx.NUMBER_MAX for i in ids)
    assert by_name["Three"]["num"] == 1, "the app's own numbers first"
    assert by_name["One"]["epg_channel_id"] == str(by_name["One"]["num"])
    assert all(s["stream_icon"] == "" and s["direct_source"] == "" for s in streams)
    assert _api(home, login, action="get_live_streams") == streams, "the same numbers again"
    news = by_name["One"]["category_id"]
    assert {s["name"] for s in _api(home, login, action="get_live_streams", category_id=news)} \
        >= {"One", "Two", "Three"}
    everything = json.dumps([cats, streams, _api(home, login)])
    for leak in (str(provider.server_address[1]), "provider", "x.invalid", "user:pass",
                 "logos.example", TOKEN, ADMIN):
        assert leak not in everything, leak


def test_a_kids_login_gets_the_kids_rules(xt, monkeypatch):
    home, api, settings, _p, _t = xt
    login = _login(api, kids=True, name="Lisa's tablet")[:2]
    assert api.store.by_login(*login).kids
    names = {s["name"] for s in _api(home, login, action="get_live_streams")}
    assert "One" in names and not names & {"Marked", "Loose"}, "nothing for adults or unlabelled"
    home.config.adult = True
    home.refresh()
    assert "Night" not in {s["name"] for s in _api(home, login, action="get_live_streams")}, \
        "whatever nerd_server_adult says"
    settings.values["profiles_list"] = json.dumps([PROFILES[0]])
    assert _api(home, login, action="get_live_streams") == [], "its profile gone: nothing"


def test_unknown_actions_are_empty(xt):
    """Films and series are services/server_xtream_vod.py's
    (tests/test_server_xtream_vod.py); an action not known answers []."""
    home, api, _s, _p, _t = xt
    login = _login(api)[:2]
    for action in ("nothing", "get_live_categories\x00"):
        assert _api(home, login, action=action) == [], action


def test_get_php_is_the_lineup_as_an_m3u_through_this_server(xt, provider):  # noqa: F811
    home, api, _s, _p, _t = xt
    user, password, _d = _login(api)
    status, h, body = _get(home, f"/get.php?username={user}&password={password}&type=m3u_plus")
    text = body.decode()
    assert status == 200 and h["Content-Type"].startswith("audio/x-mpegurl")
    assert text.startswith("#EXTM3U") and f"/xmltv.php?username={user}" in text
    assert f"/live/{user}/{password}/" in text and ".ts" in text
    assert str(provider.server_address[1]) not in text and "Secret" not in text
    assert _get(home, f"/get.php?username={user}&password={password}&type=x")[0] == 400
    assert _get(home, f"/get.php?username={user}&password=bad")[0] == 401


def test_xmltv_php_is_the_guide_under_the_lineup_s_numbers(xt):
    home, api, _s, _p, tmp = xt
    user, password, _d = _login(api)
    (tmp / "epg_p1.xml").write_text(
        '<?xml version="1.0"?><tv><channel id="one.tv"><display-name>One</display-name>'
        '</channel></tv>')
    status, _h, body = _get(home, f"/xmltv.php?username={user}&password={password}")
    assert status == 200 and body.startswith(b"<?xml")
    ones = [s for s in _api(home, (user, password), action="get_live_streams")
            if s["name"] == "One"]
    assert f'<channel id="{ones[0]["num"]}">'.encode() in body
    assert b"Secret" not in body


def test_head_on_xmltv_php_says_what_it_is_and_sends_no_guide(xt):
    home, api, _s, _p, tmp = xt
    user, password, _d = _login(api)
    (tmp / "epg_p1.xml").write_text('<?xml version="1.0"?><tv></tv>')
    status, h, body = _get(home, f"/xmltv.php?username={user}&password={password}",
                           method="HEAD")
    assert status == 200 and h["Content-Type"].startswith("application/xml") and body == b""
    assert _get(home, f"/xmltv.php?username={user}&password=x", method="HEAD")[0] == 401


def test_the_short_guide_comes_from_the_guide_s_texts_on_disk(xt):
    home, api, _s, _p, tmp = xt
    login = _login(api)[:2]
    now = datetime.now(timezone.utc)

    def t(d):
        return (now + d).strftime("%Y%m%d%H%M%S +0000")
    (tmp / "epg_p1.xml").write_text(
        '<?xml version="1.0"?><tv><channel id="one.tv"><display-name>One</display-name></channel>'
        f'<programme channel="one.tv" start="{t(timedelta(minutes=-10))}" '
        f'stop="{t(timedelta(minutes=20))}"><title>News at Nine</title><desc>Today.</desc>'
        f'</programme><programme channel="one.tv" start="{t(timedelta(minutes=20))}" '
        f'stop="{t(timedelta(minutes=50))}"><title>Weather</title></programme></tv>')
    one = next(s for s in _api(home, login, action="get_live_streams") if s["name"] == "One")
    first = _api(home, login, action="get_short_epg", stream_id=one["stream_id"])
    assert first == {"epg_listings": []}, "nothing until its texts are written"
    texts = str(tmp / "epg_p1.xml") + ".texts"
    assert wait_until(lambda: os.path.exists(texts), 20)
    got = _api(home, login, action="get_short_epg", stream_id=one["stream_id"])["epg_listings"]
    assert [base64.b64decode(p["title"]).decode() for p in got] == ["News at Nine", "Weather"]
    assert got[0]["now_playing"] == 1 and base64.b64decode(got[0]["description"]) == b"Today."
    assert len(_api(home, login, action="get_short_epg", stream_id=one["stream_id"],
                    limit=1)["epg_listings"]) == 1
    hidden = sx.output_of(home).numbers()
    secret = next(c for c in home.lineup() if c.name == "One")
    assert hidden.stream_id(secret) == one["stream_id"]
    assert _api(home, login, action="get_short_epg", stream_id=99) == {"epg_listings": []}


def test_the_gate_web_pages_foreign_hosts_and_methods(xt):
    home, api, _s, _p, _t = xt
    user, password, _d = _login(api)
    path = f"/player_api.php?username={user}&password={password}"
    assert _get(home, path, {"Origin": "http://evil.example"})[0] == 403
    assert _get(home, path, {"Sec-Fetch-Site": "cross-site"})[0] == 403
    assert _get(home, path, {"Host": "evil.example.com"})[0] == 403
    assert _get(home, path, method="POST")[0] == 405
    assert _get(home, "/player_api.php?" + "&".join(f"a{i}=1" for i in range(40)))[0] == 400


# -- streams, through the restream -----------------------------------------------------------

def _open(home, path):
    r = OPENER.open(urllib.request.Request(f"http://127.0.0.1:{home.port}{path}"), timeout=10)
    assert r.status == 200 and r.headers["Content-Type"] == "video/mp2t"
    assert r.read(188 * 10)
    return r


def test_a_stream_shares_the_tuner_s_one_connection_within_the_limit(xt, provider):  # noqa: F811
    home, api, _s, _p, _t = xt
    user, password, _d = _login(api)
    streams = {s["name"]: s["stream_id"] for s in
               _api(home, (user, password), action="get_live_streams")}
    a = _open(home, f"/live/{user}/{password}/{streams['One']}.ts")
    b = _open(home, f"/stream/p1/1?token={TOKEN}")
    try:
        assert a.read(188 * 50) and b.read(188 * 50)
        assert provider.connections == {"/live/1.ts": 1}, "one connection for both"
        home.config.tuners = 1
        status, _h, _b = _get(home, f"/live/{user}/{password}/{streams['Two']}.ts")
        assert status == 503, "never one more than the account allows"
        assert "/live/2.ts" not in provider.connections
    finally:
        a.close()
        b.close()
    assert _get(home, f"/live/{user}/{password}/123.ts")[0] == 404
    assert _get(home, f"/live/{user}/{'2' * 20}/{streams['One']}.ts")[0] == 401


def test_a_quick_channel_change_waits_for_the_last_channel_to_go(xt, provider):  # noqa: F811
    home, api, _s, _p, _t = xt
    user, password, _d = _login(api)
    streams = {s["name"]: s["stream_id"] for s in
               _api(home, (user, password), action="get_live_streams")}
    home.config.tuners = 1
    for name in ("One", "Two", "One", "Two"):
        _open(home, f"/live/{user}/{password}/{streams[name]}.ts").close()


def test_a_channel_outside_the_login_s_lineup_is_no_channel(xt):
    home, api, _s, _p, _t = xt
    adult_login = _login(api)[:2]
    kids = _login(api, kids=True)[:2]
    marked = next(sx.output_of(home).numbers().stream_id(c) for c in home.lineup()
                  if c.name == "Loose")
    assert marked in {s["stream_id"] for s in _api(home, adult_login, action="get_live_streams")}
    assert _get(home, f"/live/{kids[0]}/{kids[1]}/{marked}.ts")[0] == 404


def _ends_soon(r):
    """The stream *r* ends within a few seconds, however the client sees it."""
    t0 = time.monotonic()
    with pytest.raises(Exception):  # noqa: B017 - an end, a reset or a short read
        while time.monotonic() - t0 < 10:
            if not r.read(188 * 100):
                raise EOFError
    assert time.monotonic() - t0 < 5
    r.close()


def _watch_one(home, login):
    sid = next(s["stream_id"] for s in _api(home, login, action="get_live_streams")
               if s["name"] == "One")
    return _open(home, f"/live/{login[0]}/{login[1]}/{sid}.ts")


def test_revoking_a_login_ends_its_stream(xt, monkeypatch):
    home, api, _s, _p, _t = xt
    monkeypatch.setattr(hs, "ALIVE_S", 0.1)
    user, password, did = _login(api)
    r = _watch_one(home, (user, password))
    api.store.revoke(did)
    _ends_soon(r)


def test_turning_the_output_off_ends_its_streams(xt, monkeypatch):
    home, api, _s, _p, _t = xt
    monkeypatch.setattr(hs, "ALIVE_S", 0.1)
    r = _watch_one(home, _login(api)[:2])
    home.config.xtream = False
    _ends_soon(r)


def test_a_kids_login_s_stream_ends_with_its_profile(xt, monkeypatch):
    home, api, settings, _p, _t = xt
    monkeypatch.setattr(hs, "ALIVE_S", 0.1)
    r = _watch_one(home, _login(api, kids=True)[:2])
    settings.values["profiles_list"] = json.dumps([PROFILES[0]])
    _ends_soon(r)


def test_a_stream_ends_once_its_channel_leaves_the_lineup(xt, monkeypatch):
    home, api, _s, _p, _t = xt
    monkeypatch.setattr(hs, "ALIVE_S", 0.1)
    r = _watch_one(home, _login(api)[:2])
    hidden = home.host.filters("p1")
    monkeypatch.setattr(home.host, "filters", lambda pid: ({"1", *hidden[0]}, *hidden[1:]))
    home.refresh()                              # News hidden in the app
    _ends_soon(r)


def test_a_kids_stream_ends_when_its_lineup_cannot_be_read(xt, monkeypatch):
    home, api, _s, _p, _t = xt
    monkeypatch.setattr(hs, "ALIVE_S", 0.1)
    kids = _watch_one(home, _login(api, kids=True)[:2])
    grown = _watch_one(home, _login(api)[:2])

    def busy(pid):
        raise TimeoutError("the window is busy")
    monkeypatch.setattr(home.host, "filters", busy)
    home.refresh()
    _ends_soon(kids)
    assert grown.read(188 * 100), "a grown-up's goes on until the lineup says otherwise"
    grown.close()


def test_a_lineup_made_again_mid_request_never_fails_it(xt, monkeypatch):
    """Each request reads the lineup once and numbers that very list: one
    made again between two reads left a channel without its number (500)."""
    home, api, _s, _p, _t = xt
    login = _login(api)[:2]
    base = list(home.lineup())
    extra = dataclasses.replace(base[0], stream="99", name="Extra", category="77", group="New")
    turn = [0]

    def lineup():
        turn[0] += 1
        return list(base) + ([extra] if turn[0] % 2 else [])
    monkeypatch.setattr(home, "lineup", lineup)
    for _ in range(4):
        for action in ("get_live_categories", "get_live_streams", "get_short_epg"):
            _api(home, login, action=action, stream_id=1)
        status, _h, _b = _get(home, f"/get.php?username={login[0]}&password={login[1]}")
        assert status == 200
        assert _get(home, f"/xmltv.php?username={login[0]}&password={login[1]}")[0] == 200
    nums = sx.Numbers(base)
    assert nums.stream_id(extra) is None and nums.category_id(extra) is None


# -- where logins are made -------------------------------------------------------------------

def test_the_api_makes_logins_and_tokens_for_admin_alone(xt):
    _home, api, _s, _p, _t = xt
    admin, _a = _pair(api, "admin", kind="desktop")
    watch, _w = _pair(api, "watch")
    a = Client(api, admin)
    status, _h, made = a.call("POST", "/api/v1/devices", {"kind": "xtream", "name": "TiviMate"})
    assert status == 201 and made["device"]["kind"] == "xtream" and made["on"] is True
    assert sd.login_form(made["username"], made["password"]) and made["port"] == _home.port
    status, _h, made = a.call("POST", "/api/v1/devices", {"kind": "metrics"})
    assert status == 201 and sd.token_form(made["token"]) and made["on"] is False
    assert made["device"]["name"] == "Prometheus"
    for bad in ({"kind": "admin"}, {"kind": "metrics", "kids": True},
                {"kind": "xtream", "kids": True, "profile": "nobody"}, {"kind": "xtream", "name": 5}):
        status, _h, err = a.call("POST", "/api/v1/devices", bad)
        assert status == 422 and err["error"]["code"] == "invalid", bad
    status, _h, made = a.call("POST", "/api/v1/devices", {"kind": "xtream", "kids": True,
                                                          "profile": KIDS_ID})
    assert status == 201 and made["device"]["kids"] is True
    assert Client(api, watch).call("POST", "/api/v1/devices", {"kind": "xtream"})[0] == 403
    devs = a.call("GET", "/api/v1/devices")[2]["items"]
    assert {d["kind"] for d in devs} >= {"xtream", "metrics"}
    assert not any("token_sha256" in d for d in devs)


def test_the_server_s_page_lists_makes_and_revokes_logins(xt, monkeypatch):
    home, api, _s, _p, _t = xt
    import dopeiptv.services.home_server as hs_mod
    monkeypatch.setattr(hs_mod, "lan_addresses", lambda: ["192.168.1.20"])
    head = {"X-Dopeiptv-Token": ADMIN, "Content-Type": "application/json"}

    def page(body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{home.port}/api/logins", data=data,
                                     headers=head, method="POST" if data else "GET")
        return json.loads(OPENER.open(req, timeout=10).read())
    got = page()
    assert got["logins"] == [] and got["xtream"] is True and got["profiles"][0]["id"] == KIDS_ID
    got = page({"kind": "xtream", "name": "Bedroom TV"})
    made = got["made"]
    assert sd.login_form(made["username"], made["password"])
    assert got["logins"][0]["name"] == "Bedroom TV"
    # The page opened on this computer by loopback: the player is told this
    # computer's address on the home network - 127.0.0.1 is the player itself.
    assert got["base"] == f"http://192.168.1.20:{home.port}"
    got = page({"kind": "metrics", "name": "Grafana"})
    assert sd.token_form(got["made"]["token"]) and len(got["logins"]) == 2
    assert "made" not in page(), "a secret only in the answer that made it"
    got = page({"revoke": made["device"]["id"]})
    assert [d["name"] for d in got["logins"]] == ["Grafana"]
    req = urllib.request.Request(
        f"http://127.0.0.1:{home.port}/api/logins", headers=head,
        data=json.dumps({"kind": "xtream", "kids": True, "profile": "nobody"}).encode())
    with pytest.raises(urllib.error.HTTPError) as e:
        OPENER.open(req, timeout=10)
    assert e.value.code == 400 and "kids profiles" in json.loads(e.value.read())["error"], \
        "the page shows what the server refused, in its words"
    # The paired devices apart from the logins - an app and a browser -,
    # either removed from the page as a login is.
    _token, did = _pair(api, "watch", name="Living room TV")
    browser = api.store.add_browser("Laptop browser", False, "", "ab" * 32)
    got = page()
    assert [d["name"] for d in got["logins"]] == ["Grafana"]
    assert [(d["id"], d["kind"]) for d in got["devices"]] == [(did, "apple-tv"),
                                                              (browser.id, "browser")]
    assert not any("token_sha256" in d for d in got["devices"])
    got = page({"revoke": did})
    assert [d["id"] for d in got["devices"]] == [browser.id] and api.store.get(did) is None
    assert [d["name"] for d in got["logins"]] == ["Grafana"]
    req = urllib.request.Request(f"http://127.0.0.1:{home.port}/api/logins",
                                 data=json.dumps({"revoke": did}).encode(), headers=head)
    with pytest.raises(urllib.error.HTTPError) as e:
        OPENER.open(req, timeout=10)
    assert e.value.code == 404, "one the server no longer keeps"
    with pytest.raises(urllib.error.HTTPError) as e:
        OPENER.open(urllib.request.Request(f"http://127.0.0.1:{home.port}/api/logins?token={TOKEN}"),
                    timeout=10)
    assert e.value.code == 401, "the playlist's token never opens the page's api"



class _Tunnel:
    """WireGuard running, as server_api's away_phone and away_state see it."""
    server_ip, home_port = "10.77.5.1", 3675

    def __init__(self):
        self.stats: dict = {}
        self.added: list = []
        self.removed: list = []

    def running(self):
        return True

    def stop(self, wait=0):
        pass

    def router_state(self):
        return None

    def add_device(self, name, host):
        from dopeiptv.core import wireguard as wg
        self.added.append((name, host))
        return (wg.Peer(wg.clean_name(name), "P9", "10.77.5.2", 0),
                "[Interface]\nPrivateKey = " + _AWAY_KEY + "\nAddress = 10.77.5.2/32\n")

    def remove_device(self, public):
        self.removed.append(public)
        return True


_AWAY_KEY = "YJpWJ6hNCSZ7sPrJSXQHkKtx1EIRpsvu+3Ifdq6EyGI="


def test_the_server_s_page_lets_a_phone_away_in_with_its_tunnel_and_login(xt, monkeypatch):
    home, api, _s, _p, _t = xt
    head = {"X-Dopeiptv-Token": ADMIN, "Content-Type": "application/json"}

    def page(body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{home.port}/api/logins", data=data,
                                     headers=head, method="POST" if data else "GET")
        try:
            r = OPENER.open(req, timeout=10)
            return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()
    # WireGuard not running: said so, nothing made - the page points to the app.
    status, raw = page()
    assert status == 200 and json.loads(raw)["away"] == {"running": False, "connected": []}
    status, raw = page({"away": True, "name": "Anna's phone"})
    assert status == 409 and json.loads(raw)["code"] == "wg_off"
    assert json.loads(page()[1])["logins"] == []
    # Running: the tunnel and the login in one answer, the tunnel only as its QR.
    tunnel = _Tunnel()
    api.wg = tunnel
    monkeypatch.setattr(api, "_wg_endpoint", lambda _name: ("198.51.100.7", "ipv4"))
    status, raw = page({"away": True, "name": "Anna's phone"})
    assert status == 200
    got = json.loads(raw)
    made = got["made"]
    assert sd.login_form(made["username"], made["password"]) and made["public"] == "P9"
    assert made["server"] == "http://10.77.5.1:3675", "the server inside the tunnel"
    assert made["qr_image"].startswith("data:image/svg+xml;base64,")
    assert _AWAY_KEY not in raw.decode() and "PrivateKey" not in raw.decode(), \
        "the tunnel's key only inside the QR's picture"
    assert _AWAY_KEY not in base64.b64decode(made["qr_image"].split(",", 1)[1]).decode()
    assert tunnel.added == [("Anna's phone", "198.51.100.7")]
    assert [d["name"] for d in got["logins"]] == ["Anna's phone"]
    assert api.store.by_login(made["username"], made["password"]) is not None
    assert json.loads(page()[1])["away"] == {"running": True, "connected": []}
    tunnel.stats = {"P9": {"handshake": int(time.time())}, "P8": {"handshake": 0}}
    assert json.loads(page()[1])["away"]["connected"] == ["P9"], "come in, from its handshake"
    assert "made" not in json.loads(page()[1]), "the QR and password in the answer that made them"
    status, _raw = page({"away": True, "name": 5})
    assert status == 400 and len(tunnel.added) == 1, "a name is text, nothing made"
    # A login that cannot be made takes its tunnel back: nothing half made.
    monkeypatch.setattr(api, "new_credential", lambda *a, **k: (_ for _ in ()).throw(sd.Full("full")))
    status, _raw = page({"away": True, "name": "Bo's phone"})
    assert status == 409 and tunnel.removed == ["P9"]
    api.wg = None


def _ctl(api, *argv):
    out, err = io.StringIO(), io.StringIO()
    code = ctl.main(list(argv), folder=api.folder, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def test_dopeiptvctl_makes_lists_and_revokes_logins_and_tokens(xt):
    home, api, _s, _p, _t = xt
    code, out, err = _ctl(api, "xtream", "new", "Living\x1b[2J room")
    assert code == 0, err
    user = next(line.split(": ", 1)[1].strip() for line in out.splitlines() if "User name" in line)
    password = next(line.split(": ", 1)[1].strip() for line in out.splitlines()
                    if "Password" in line)
    assert api.store.by_login(user, password) is not None and "\x1b" not in out
    assert f":{home.port}" in out and "Shown this once" in out
    code, out, _e = _ctl(api, "xtream")
    assert code == 0 and "Living" in out and password not in out
    did = api.store.by_login(user, password).id
    code, out, _e = _ctl(api, "--json", "xtream", "list")
    assert [d["id"] for d in json.loads(out)["items"]] == [did]
    code, out, _e = _ctl(api, "xtream", "new", "Lisa", "--kids", "--profile", "lisa")
    assert code == 0 and "kids profile Lisa's" in out
    code, out, _e = _ctl(api, "metrics", "new", "Prometheus")
    assert code == 0 and "dpt1_" in out and "The metrics are off" in out
    tid = next(d.id for d in api.store.devices() if d.kind == "metrics")
    code, _o, err = _ctl(api, "xtream", "revoke", tid)
    assert code == 1 and "No Xtream login" in err, "each kind revokes its own"
    code, out, _e = _ctl(api, "metrics", "revoke", tid)
    assert code == 0 and api.store.get(tid) is None
    code, out, _e = _ctl(api, "xtream", "revoke", did)
    assert code == 0 and api.store.by_login(user, password) is None
    code, _o, err = _ctl(api, "xtream", "revoke", "../x")
    assert code == 2 and "by its ID" in err
