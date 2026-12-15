"""A browser asks to watch in the web player (services/web_asks.py, the
door's ``/web/api/ask``, ``wait`` and ``cancel``): a short code it shows,
allowed where the server is run - the server's own window, a paired admin
computer (``/api/v1/web_requests``), ``dopeiptvctl web`` - never by
itself. Allowed, the wait hands the device's key once and signed requests
work with it; denied, run out or cancelled, nothing opens; one ask per
address; a wait never hands over another ask's key; a kids allow gives a
kids browser; only an admin device sees or answers the asks. The page
itself, run by node over a document of its own, asks first, keeps the key
it is handed and signs with it, and says denied, run out and cancelled;
its script names each thing once."""
from __future__ import annotations

import io
import json
import logging
import re
import subprocess
import types

import pytest

from dopeiptv import ctl, i18n
from dopeiptv.core import home_gate, phone_remote, web_page
from dopeiptv.core import server_devices as sd
from dopeiptv.core import server_link as sl
from dopeiptv.services import home_server as hs
from dopeiptv.services import server_api
from dopeiptv.services import web_asks as wa
from dopeiptv.services import web_player
from tests import test_server_api as base
from tests.test_server_api import KIDS_ID, _pair
from tests.test_web_player import _call, _node, _signed

served = base.served

FIREFOX = "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0"


@pytest.fixture
def web(served):  # noqa: F811
    served[0].config.web = True
    return served


def _ask(home, agent=FIREFOX):
    status, _h, raw = _call(home, "POST", "/web/api/ask", {}, {"User-Agent": agent})
    assert status == 200, raw
    got = json.loads(raw)
    assert set(got) == {"request", "code", "seconds"} and got["seconds"] == hs.ASK_S
    return got["request"], got["code"]


def _wait(home, request):
    status, h, raw = _call(home, "GET", "/web/api/wait", headers={"X-Dopeiptv-Request": request})
    return status, h, json.loads(raw)


def _clock(home, t):
    web_player.web_of(home).asks.clock = lambda: t[0]


# -- what a browser says it is ------------------------------------------------------------------

@pytest.mark.parametrize("agent, label", [
    (FIREFOX, "Firefox · Linux"),
    ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
     "Chrome/126.0 Safari/537.36 Edg/126.0", "Edge · Windows"),
    ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, "
     "like Gecko) Version/17.5 Mobile/15E148 Safari/604.1", "Safari · iPhone"),
    ("Mozilla/5.0 (SMART-TV; LINUX; Tizen 7.0) AppleWebKit/537.36 (KHTML, like Gecko) "
     "SamsungBrowser/5.0 Chrome/94.0 TV Safari/537.36", "Samsung Internet · Samsung TV"),
    ("curl/8.5", ""), ("", ""), (None, ""), (12, ""),
    ("<script>alert(1)</script> Firefox/1", "Firefox"),
])
def test_what_a_browser_says_it_is_is_a_name_of_the_server_s_own_list(agent, label):
    assert wa.browser_label(agent) == label
    assert wa.browser_label("x" * wa.AGENT_MAX + "Firefox/1") == "", "read no further"


# -- the asks on their own ------------------------------------------------------------------------

def test_one_ask_per_address_a_few_at_most_this_computer_never_kept_out():
    t = [100.0]
    asks = wa.WebAsks(clock=lambda: t[0])
    heard = []
    asks.on_ask = lambda who, label: heard.append((who, label))
    first, code1 = asks.ask("192.168.1.20", FIREFOX)
    second, code2 = asks.ask("192.168.1.20", FIREFOX)
    assert asks.wait(first, "192.168.1.20").state == wa.GONE, "a new ask puts the last away"
    assert asks.wait(second, "192.168.1.20").state == wa.WAITING
    assert [a.code for a in asks.pending()] == [code2] and len(code2) == hs.CODE_LEN
    assert set(code2) <= set(hs.CODE_ALPHABET)
    assert heard == [("192.168.1.20", "Firefox · Linux")] * 2, "never the code nor the request"
    for i in range(hs.ASKS_MAX - 1):
        assert asks.ask(f"192.168.1.{30 + i}") is not None
    assert asks.ask("192.168.1.99") is None, "a few waiting at most"
    assert asks.ask("127.0.0.1", here=True) is not None, "this computer's own browser"
    t[0] += hs.ASK_S + 1
    assert asks.pending() == [] and asks.wait(second, "192.168.1.20").state == wa.GONE
    assert asks.ask("192.168.1.99") is not None, "run out: room again"


def test_allowed_and_denied_are_told_once_to_the_asking_address_alone():
    asks = wa.WebAsks()
    request, code = asks.ask("192.168.1.20", FIREFOX)
    other, other_code = asks.ask("192.168.1.21")
    assert asks.decide(code, True, KIDS_ID)
    look = asks.wait(request, "192.168.1.21")
    assert look.state == wa.GONE and look.granted is None, "another address: nothing"
    assert asks.wait(other, "192.168.1.21").state == wa.WAITING, "its own ask: still waiting"
    look = asks.wait(request, "192.168.1.20")
    assert look.state == wa.ALLOWED
    assert look.granted == wa.Granted("192.168.1.20", "Firefox · Linux", True, KIDS_ID)
    assert asks.wait(request, "192.168.1.20").state == wa.GONE, "told once"
    assert asks.decide(other_code, False) and not asks.decide(other_code, True), "decided once"
    assert asks.wait(other, "192.168.1.21").state == wa.DENIED
    assert asks.wait(other, "192.168.1.21").state == wa.GONE
    for bad in (None, 7, "", "x" * 32 + "!", "A" * 33):
        assert asks.wait(bad, "192.168.1.20").state == wa.GONE
        assert asks.cancel(bad, "192.168.1.20") is False
    assert not asks.decide("ZZZZZ", True) and not asks.decide(None, True)
    request, code = asks.ask("192.168.1.20")
    assert not asks.decide(code, True, "../me"), "a profile id of its own form alone"
    assert asks.cancel(request, "192.168.1.21") is False and asks.cancel(request, "192.168.1.20")
    assert not asks.decide(code, True), "cancelled: nothing to allow"


# -- through the door ---------------------------------------------------------------------------

def test_ask_allow_the_key_once_and_signed_requests_work(web, caplog):
    home, api, _host, _s = web
    caplog.set_level(logging.DEBUG)
    before = len(api.store.devices())
    request, code = _ask(home)
    status, h, got = _wait(home, request)
    assert status == 200 and got["state"] == "waiting" and 0 < got["seconds"] <= hs.ASK_S
    assert h["Cache-Control"] == "no-store"
    assert len(api.store.devices()) == before, "nothing made while it waits"
    assert api.decide_web(code, True, None, "a test")
    status, h, got = _wait(home, request)
    assert status == 200 and got["state"] == "allowed" and got["kids"] is False
    assert h["Cache-Control"] == "no-store"
    assert got["server"] == {"id": api.sid, "name": api.name}
    did, key = got["device_id"], got["key"]
    dev = api.store.get(did)
    assert dev.kind == sd.BROWSER and dev.scopes == ("watch",) and dev.name == "Firefox · Linux"
    assert dev.token_sha256 == key and len(key) == 64 and api.store.by_token(key) is None
    status, _h, info = _signed(home, did, key, "GET", "/web/api/info")
    assert status == 200 and info["device"] == {"id": did, "name": "Firefox · Linux",
                                                "kids": False}
    assert _wait(home, request)[0] == 410, "handed over once: the ask is gone"
    assert len(api.store.devices()) == before + 1
    assert key not in caplog.text and request not in caplog.text and code not in caplog.text
    assert "asks to watch" in caplog.text and "let in to watch" in caplog.text


def test_denied_run_out_and_cancelled_open_nothing(web):
    home, api, _host, _s = web
    before = len(api.store.devices())
    request, code = _ask(home)
    assert api.decide_web(code, False, None, "a test")
    assert _wait(home, request)[2] == {"state": "denied"}
    status, _h, got = _wait(home, request)
    assert status == 410 and got == {"state": "gone"}, "told once"
    assert not api.decide_web(code, True, None, "a test"), "denied: never allowed after"
    t = [1000.0]
    _clock(home, t)
    request, code = _ask(home)
    t[0] += hs.ASK_S + 1
    assert _wait(home, request)[0] == 410 and not api.decide_web(code, True, None, "a test")
    request, code = _ask(home)
    status, _h, raw = _call(home, "POST", "/web/api/cancel", b"",
                            {"X-Dopeiptv-Request": request})
    assert status == 200 and json.loads(raw) == {"cancelled": True}
    assert not api.decide_web(code, True, None, "a test") and _wait(home, request)[0] == 410
    assert _wait(home, "")[0] == 410 and _wait(home, "A" * 32)[0] == 410
    assert len(api.store.devices()) == before
    assert _call(home, "GET", "/web/api/ask")[0] == 405
    assert _call(home, "GET", "/web/api/cancel")[0] == 405
    assert _call(home, "POST", "/web/api/wait", {})[0] == 405


def test_one_ask_per_address_through_the_door(web):
    home, _api, _host, _s = web
    first, _c1 = _ask(home)
    second, code = _ask(home)
    assert _wait(home, first)[0] == 410 and _wait(home, second)[2]["state"] == "waiting"
    assert [a.code for a in web_player.web_of(home).asks.pending()] == [code]


def test_a_wait_never_hands_over_another_ask_s_key(web):
    home, api, _host, _s = web
    asks = web_player.web_of(home).asks
    theirs, their_code = asks.ask("192.168.1.30", FIREFOX)
    mine, _my_code = _ask(home)
    assert api.decide_web(their_code, True, None, "a test")
    assert _wait(home, mine)[2]["state"] == "waiting", "mine still waits: not theirs"
    status, _h, got = _wait(home, theirs)
    assert status == 410 and "key" not in got, "their request from another address: nothing"
    look = asks.wait(theirs, "192.168.1.30")
    assert look.state == wa.ALLOWED, "theirs is still theirs to take"


def test_allowed_for_a_child_is_a_kids_browser_and_never_a_profile_that_is_not_one(web):
    home, api, _host, _s = web
    request, code = _ask(home)
    with pytest.raises(server_api.ApiError) as e:
        api.decide_web(code, True, "me", "a test")
    assert e.value.status == 422, "a grown-up's profile is no kids profile"
    assert api.decide_web(code, True, KIDS_ID, "a test")
    got = _wait(home, request)[2]
    assert got["state"] == "allowed" and got["kids"] is True
    dev = api.store.get(got["device_id"])
    assert dev.kids and dev.profile == KIDS_ID and dev.scopes == ("watch",)
    status, _h, info = _signed(home, dev.id, got["key"], "GET", "/web/api/info")
    assert status == 200 and info["device"]["kids"] is True


def test_off_the_ask_is_a_404_and_asking_has_a_budget_of_its_own(web):
    home, _api, _host, _s = web
    web_player.web_of(home).pairing = home_gate.RateLimiter(rate=0.001, burst=2)
    said = [_call(home, "POST", "/web/api/ask", {})[0] for _ in range(4)]
    assert said == [200, 200, 429, 429]
    home.config.web = False
    assert _call(home, "POST", "/web/api/ask", {})[0] == 404


# -- who decides ----------------------------------------------------------------------------------

def test_the_api_answers_only_an_admin_device(web):
    home, api, _host, _s = web
    request, code = _ask(home)
    watch, _d = _pair(api, "watch")
    record, _d = _pair(api, "record", name="Tablet")
    for token in (watch, record):
        c = base.Client(api, token)
        assert c.call("GET", "/api/v1/web_requests")[0] == 403
        assert c.call("POST", "/api/v1/web_requests", {"code": code, "allow": True})[0] == 403
    assert base.Client(api).call("GET", "/api/v1/web_requests")[0] == 401
    admin, _d = _pair(api, "admin", name="Desk", kind="desktop")
    c = base.Client(api, admin)
    status, _h, got = c.call("GET", "/api/v1/web_requests")
    assert status == 200 and got["items"] == [{"code": code, "from": "127.0.0.1",
                                               "seconds": got["items"][0]["seconds"],
                                               "browser": "Firefox · Linux"}]
    assert got["profiles"] == [{"id": KIDS_ID, "name": "Lisa"}]
    assert got["web"][-1] == f"http://127.0.0.1:{home.port}/web/"
    assert request not in json.dumps(got)
    assert c.call("POST", "/api/v1/web_requests", {"code": code})[0] == 422
    assert c.call("POST", "/api/v1/web_requests",
                  {"code": code, "allow": True, "profile": "me"})[0] == 422
    assert c.call("POST", "/api/v1/web_requests", {"code": "ZZZZ", "allow": True})[0] == 404
    status, _h, got = c.call("POST", "/api/v1/web_requests",
                             {"code": code, "allow": True, "profile": KIDS_ID})
    assert status == 200 and got == {"allowed": True, "kids": True}
    assert _wait(home, request)[2]["kids"] is True
    home.config.web = False
    assert c.call("GET", "/api/v1/web_requests")[2] == {
        "items": [], "profiles": [{"id": KIDS_ID, "name": "Lisa"}], "web": []}
    assert c.call("POST", "/api/v1/web_requests", {"code": code, "allow": True})[0] == 404


def test_the_admin_computer_reads_and_answers_the_asks(web):
    import ssl

    from dopeiptv.core import server_admin as sadm
    from dopeiptv.core import server_identity
    home, api, _host, _s = web
    token, did = _pair(api, "admin", name="Desk", kind="desktop")
    pin = server_identity.pin_of(ssl.PEM_cert_to_DER_cert(api.identity.cert_pem))
    paired = sl.Paired(api.sid, api.name, "127.0.0.1", api.port, pin, did, ("admin",), False,
                       token=token)
    request, code = _ask(home)
    got = sadm.web_asks(paired)
    assert [(a.code, a.who, a.browser) for a in got.items] == [
        (code, "127.0.0.1", "Firefox · Linux")]
    assert got.profiles == ((KIDS_ID, "Lisa"),)
    assert sadm.decide_web(paired, code, False) is True
    assert _wait(home, request)[2] == {"state": "denied"}
    assert sadm.decide_web(paired, code, True) is False, "none waits with it any more"


def test_an_answer_of_another_shape_reads_as_no_ask():
    from dopeiptv.core import server_admin as sadm
    got = sadm.read_web_asks({"items": [
        {"code": "7K3F", "from": "192.168.1.20", "seconds": 90, "browser": "Firefox · Linux"},
        {"code": "7k3f", "from": "192.168.1.20"}, {"code": "7K3F", "from": "evil.example"},
        {"code": "7K3F", "from": "192.168.1.21", "seconds": 10 ** 9, "browser": "<b>x</b>"},
        "x", None], "profiles": [{"id": "../x", "name": "a"}, {"id": KIDS_ID, "name": "Lisa"},
                                 {"id": "k2", "name": ""}]})
    assert got.items == (sadm.WebAsk("7K3F", "192.168.1.20", 90, "Firefox · Linux"),
                         sadm.WebAsk("7K3F", "192.168.1.21", 0, ""))
    assert got.profiles == ((KIDS_ID, "Lisa"),)
    assert sadm.read_web_asks(None) == sadm.WebAsks() == sadm.read_web_asks({"items": {}})
    assert ctl.web_requests({"items": [{"code": "x\x1b[2J", "from": "a"}, {"code": True}]}) == []
    assert ctl.web_requests({"items": [{"code": "7K3F", "from": "a\x1b[2J",
                                        "browser": "\x1b[31m"}]}) == [("7K3F", "a\\x1b[2J", "")]


# -- dopeiptvctl web ----------------------------------------------------------------------------

def test_dopeiptvctl_web_allows_on_y_alone(web, monkeypatch):
    home, api, _host, _s = web
    request, code = _ask(home)
    out, err = io.StringIO(), io.StringIO()
    assert ctl.main(["web"], folder=api.folder, out=out, err=err, inp=io.StringIO("y\n")) == 0
    assert (f"Allow the browser at localhost (127.0.0.1) that shows {code} to watch - it says "
            "it is Firefox · Linux, which any browser can say? [y/N]") in out.getvalue()
    assert "Allowed: that browser watches now." in out.getvalue()
    assert _wait(home, request)[2]["state"] == "allowed"
    for answer in ("\n", "no\n", "", "Y es\n"):
        request, code = _ask(home)
        out = io.StringIO()
        assert ctl.main(["web"], folder=api.folder, out=out, err=err,
                        inp=io.StringIO(answer)) == 0
        assert "Denied: that browser opens nothing." in out.getvalue()
        assert _wait(home, request)[2] == {"state": "denied"}, answer
    request, code = _ask(home)
    out = io.StringIO()
    assert ctl.main(["web", "--profile", "lisa"], folder=api.folder, out=out, err=err,
                    inp=io.StringIO("yes\n")) == 0
    assert f"shows {code} to watch for Lisa" in out.getvalue()
    assert "Allowed: that browser watches now, as Lisa." in out.getvalue()
    assert _wait(home, request)[2]["kids"] is True
    err = io.StringIO()
    assert ctl.main(["web", "--profile", "Me"], folder=api.folder, out=io.StringIO(),
                    err=err, inp=io.StringIO("y\n")) != 0
    assert "No kids profile is called Me" in err.getvalue()
    # None waiting: where the web player is, then a wait for one - cut short.
    monkeypatch.setattr(ctl, "PAGE_WAIT_S", 0.2)
    monkeypatch.setattr(ctl, "PAGE_LOOK_S", 0.05)
    out, err = io.StringIO(), io.StringIO()
    assert ctl.main(["web"], folder=api.folder, out=out, err=err, inp=io.StringIO("y\n")) == 1
    assert f"http://127.0.0.1:{home.port}/web/" in out.getvalue()
    assert "choose Ask to watch" in out.getvalue()
    assert "No browser asked within 2 minutes" in err.getvalue()
    out = io.StringIO()
    assert ctl.main(["--json", "web"], folder=api.folder, out=out, err=err) == 0
    assert json.loads(out.getvalue())["items"] == []
    home.config.web = False
    err = io.StringIO()
    assert ctl.main(["web"], folder=api.folder, out=io.StringIO(), err=err,
                    inp=io.StringIO("y\n")) == 1
    assert "The web player is off" in err.getvalue()


def test_the_docker_command_for_web_keeps_a_terminal(monkeypatch):
    monkeypatch.setattr(hs, "in_container", lambda: True)
    assert hs.ctl_command("web") == "docker exec -it dopeiptv dopeiptvctl web"
    assert hs.ctl_command("web --profile Lisa").startswith("docker exec -it ")


# -- the server's own window --------------------------------------------------------------------

def test_the_window_asks_deny_the_default_allow_for_a_child_never_in_a_kids_profile(
        web, monkeypatch):
    from dopeiptv.i18n import tr
    from dopeiptv.ui import message_box, web_asks_ui
    i18n.set_language("en")
    home, _api, _host, _s = web
    asks = web_player.web_of(home).asks
    asked, cards, said = [], [], []
    answers: list = []

    def choose(parent, title, text, options, default=None, escape=None):
        asked.append((title, text, options, default, escape))
        return answers.pop(0)
    monkeypatch.setattr(message_box, "choose", choose)
    picked = [("Lisa", True)]
    monkeypatch.setattr(message_box, "get_item", lambda *_a, **_k: picked.pop(0))
    kids_here = [False]
    win = types.SimpleNamespace(_home=home, _web_asking=False,
                                _profile_kids=lambda: kids_here[0],
                                _show_action_toast=lambda *a, **k: cards.append((a, k)),
                                _flash_status=said.append)
    request, code = asks.ask("192.168.1.20", FIREFOX)
    web_asks_ui.asked(win)
    assert asked == [] and len(cards) == 1, "a card, nothing modal by itself"
    (text, _ms, _fn), kw = cards[0]
    assert "192.168.1.20" in text and code not in text and kw["decide"] is True
    assert kw["label"] == tr("srv_allow_review") and kw["key"] == web_asks_ui.CARD_KEY
    # Review: the question, Deny last, the default and Escape's.
    answers.append(2)
    web_asks_ui.review(win)
    title, text, options, default, escape = asked[0]
    assert title == tr("webp_ask_q_title", code=code)
    assert "192.168.1.20" in text and tr("webp_ask_says", browser="Firefox · Linux") in text
    assert [w for w, _r in options] == [tr("srv_allow"), tr("webp_ask_allow_kid"), tr("srv_deny")]
    assert options[-1][1] == message_box.PRIMARY and default == escape == 2
    assert asks.wait(request, "192.168.1.20").state == wa.DENIED
    # Allow for a child: the kids profile picked, a kids browser.
    request, code = asks.ask("192.168.1.20", FIREFOX)
    answers.append(1)
    web_asks_ui.review(win)
    look = asks.wait(request, "192.168.1.20")
    assert look.state == wa.ALLOWED and look.granted.kids and look.granted.profile == KIDS_ID
    # Allow: a grown-up's browser.
    request, code = asks.ask("192.168.1.20")
    answers.append(0)
    web_asks_ui.review(win)
    look = asks.wait(request, "192.168.1.20")
    assert look.state == wa.ALLOWED and not look.granted.kids
    # Closed without an answer: denied.
    request, code = asks.ask("192.168.1.20")
    answers.append(None)
    web_asks_ui.review(win)
    assert asks.wait(request, "192.168.1.20").state == wa.DENIED
    # Never in a kids profile: neither a card nor a question.
    kids_here[0] = True
    request, code = asks.ask("192.168.1.20")
    before = (len(asked), len(cards))
    web_asks_ui.asked(win)
    web_asks_ui.review(win)
    assert (len(asked), len(cards)) == before
    assert asks.wait(request, "192.168.1.20").state == wa.WAITING, "never answered by itself"


def test_the_admin_card_answers_with_the_code_and_picks_the_child(monkeypatch):
    from PyQt6.QtWidgets import QPushButton

    from dopeiptv.core import server_admin as sadm
    from dopeiptv.i18n import tr
    from dopeiptv.ui import message_box
    from dopeiptv.ui import mw_home_admin as ha
    from tests.test_home_admin_ui import _cards
    cards, _pending, _asked, _a = _cards(monkeypatch)
    sent = []
    monkeypatch.setattr(sadm, "decide_web",
                        lambda p, code, allow, profile="": sent.append((code, allow, profile))
                        or True)
    monkeypatch.setattr(ha, "run_async", lambda _pool, fn, done, _err=None: done(fn()))
    monkeypatch.setattr(message_box, "get_item", lambda *_a, **_k: ("Lisa", True))
    cards.web_asks_in(sadm.WebAsks((sadm.WebAsk("7K3F", "192.168.1.30", 90, "Firefox · Linux"),),
                                   ((KIDS_ID, "Lisa"),)))
    buttons = {b.accessibleName(): b for b in cards.ask_box.findChildren(QPushButton)}
    assert set(buttons) == {f"{tr('srv_allow')} 7K3F", f"{tr('webp_ask_allow_kid')} 7K3F",
                            f"{tr('srv_deny')} 7K3F"}
    words = " ".join(w.text() for w in cards.ask_box.findChildren(ha.QLabel))
    assert "192.168.1.30" in words and tr("webp_ask_says", browser="Firefox · Linux") in words
    buttons[f"{tr('webp_ask_allow_kid')} 7K3F"].click()
    buttons[f"{tr('srv_deny')} 7K3F"].click()
    assert sent == [("7K3F", True, KIDS_ID), ("7K3F", False, "")]
    monkeypatch.setattr(sadm, "decide_web", lambda *_a, **_k: False)
    buttons[f"{tr('srv_allow')} 7K3F"].click()
    assert cards.ask_says.text() == tr("webp_ask_ran_out")
    cards.web_asks_in(sadm.WebAsks())
    assert cards.ask_lay.count() == 3 and cards._asks == (), "none waits: its lines gone"


# -- the page ---------------------------------------------------------------------------------

def _script(words=None):
    html, _csp = web_page.render({}, {}, words or {})
    return re.search(r"<script>(.*?)</script>", html.decode("utf-8"), re.S).group(1)


def _top_names(script):
    """The names the page's script declares at its top: a function, a class,
    or each name a const or let gives a value to."""
    names = []
    for line in script.splitlines():
        m = re.match(r"(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)|class\s+([A-Za-z_$][\w$]*)", line)
        if m:
            names.append(m.group(1) or m.group(2))
            continue
        m = re.match(r"(?:const|let)\s+(.*)", line)
        if not m:
            continue
        depth, quote, part, parts = 0, "", "", []
        for c in m.group(1):
            if quote:
                quote = "" if c == quote else quote
            elif c in "\"'`":
                quote = c
            elif c in "([{":
                depth += 1
            elif c in ")]}":
                depth -= 1
            elif c == "," and depth == 0:
                parts.append(part)
                part = ""
                continue
            part += c if depth == 0 and not quote else ""
        parts.append(part)
        names += [n.group(1) for n in (re.match(r"\s*([A-Za-z_$][\w$]*)\s*(?:=|;|$)", x) for x in parts) if n]
    return names


def test_the_page_s_script_names_each_thing_once():
    """Two functions of one name: the second silently takes the first's
    place (an ask's key kept by the play's keeper); a function and a let of
    one name stop the whole script."""
    names = _top_names(_script())
    assert {"askToWatch", "askLook", "askCancel", "keepDevice", "unpaired", "pair", "ask", "kept"} <= set(names)
    assert sorted(n for n in set(names) if names.count(n) > 1) == []


# The page's script run by node over a document of its own: its elements by
# id, localStorage, its timers run when the test says, and fetch answered
# by the test's *answer*.
_PAGE = r"""
"use strict";
const __hEls = new Map(), __hTimers = [], __hSent = [], __hStore = new Map();
let __hId = 0, __hNow = 1700000000000, __hAnswer = () => [404, {}];
const __hMake = (id) => {
  const on = {}, attrs = {}, classes = new Set();
  const e = {
    id, hidden: false, textContent: "", value: "", disabled: false, children: [], dataset: {}, style: {},
    classList: {toggle(c, f) { if (f === undefined ? !classes.has(c) : f) classes.add(c); else classes.delete(c); },
      add(c) { classes.add(c); }, remove(c) { classes.delete(c); }, contains(c) { return classes.has(c); }},
    setAttribute(k, v) { attrs[k] = String(v); }, getAttribute(k) { return k in attrs ? attrs[k] : null; },
    removeAttribute(k) { delete attrs[k]; },
    addEventListener(t, f) { (on[t] = on[t] || []).push(f); }, removeEventListener() {},
    async fire(t, ev) { for (const f of on[t] || []) await f(Object.assign({preventDefault() {}, target: e}, ev || {})); },
    focus() { document.activeElement = e; }, blur() {},
    appendChild(c) { e.children.push(c); return c; }, append(...c) { e.children.push(...c); },
    replaceChildren(...c) { e.children = c; }, replaceWith() {}, remove() {},
    contains(x) { return x === e; }, querySelector() { return null; }, querySelectorAll() { return []; },
    play() { return Promise.resolve(); }, pause() {}, load() {}, canPlayType() { return ""; },
    scrollIntoView() {}, closest() { return null; },
    get bad() { return classes.has("bad"); },
  };
  return e;
};
const __hEl = (id) => { if (!__hEls.has(id)) __hEls.set(id, __hMake(id)); return __hEls.get(id); };
const document = {documentElement: {lang: "en"}, activeElement: null, on: {},
  getElementById: __hEl, createElement: () => __hMake(""),
  addEventListener(t, f) { (this.on[t] = this.on[t] || []).push(f); }};
const window = {addEventListener() {}};
const location = {href: "http://192.168.1.20:8080/web/"};
const localStorage = {getItem: (k) => (__hStore.has(k) ? __hStore.get(k) : null),
  setItem: (k, v) => { __hStore.set(k, String(v)); }, removeItem: (k) => { __hStore.delete(k); }};
const setTimeout = (f, ms) => { __hTimers.push({id: ++__hId, f, ms, every: 0}); return __hId; };
const setInterval = (f, ms) => { __hTimers.push({id: ++__hId, f, ms, every: ms}); return __hId; };
const clearTimeout = (id) => { const i = __hTimers.findIndex((t) => t.id === id); if (i >= 0) __hTimers.splice(i, 1); };
const clearInterval = clearTimeout;
Date.now = () => __hNow;
const fetch = async (url, opt) => {
  const sent = {url: String(url), method: (opt && opt.method) || "GET", headers: (opt && opt.headers) || {},
                body: (opt && opt.body) || null};
  __hSent.push(sent);
  const [status, body] = __hAnswer(sent);
  if (status === 0) throw new TypeError("offline");
  return {status, ok: status >= 200 && status < 300, headers: {get: () => null}, json: async () => body};
};
const __hSettle = async () => { for (let i = 0; i < 8; i++) await new Promise((r) => setImmediate(r)); };
async function __hLook() {
  const due = __hTimers.filter((t) => !t.every);
  for (const t of due) { clearTimeout(t.id); await t.f(); }
  await __hSettle();
}
async function __hTick(seconds) {
  __hNow += seconds * 1000;
  for (const t of __hTimers.filter((x) => x.every)) await t.f();
  await __hSettle();
}
const __hSee = (id) => ({hidden: __hEl(id).hidden, text: __hEl(id).textContent, bad: __hEl(id).bad});
const __hKey = (key) => { for (const f of document.on.keydown || []) f({key, preventDefault() {}}); };
"""

REQUEST = "Rq" + "x" * 28 + "_-"
DEVICE = "d_0123456789abcdef"
KEY = "ab" * 32


def _page(tmp_path, steps):
    """The page's script in English with *steps* after it (an async body
    that may ``return`` what it saw) - what it returned, read back."""
    words = {k: i18n.tr_in("en", k) for k in web_page.WORDS}
    script = _script(words).replace('"use strict";', "", 1)
    harness = tmp_path / "page.js"
    harness.write_text(_PAGE + script + "\n(async () => {\n  await __hSettle();\n" + steps
                       + "\n})().then((out) => console.log(JSON.stringify(out)),"
                         " (e) => { console.error(e); process.exit(3); });\n", encoding="utf-8")
    out = subprocess.run([_node(), str(harness)], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


def _en(key):
    return i18n.tr_in("en", key)


_ASKED = (f"__hAnswer = (s) => s.url === '/web/api/ask' ? [200, {{request: {json.dumps(REQUEST)}, code: 'K7QP', "
          "seconds: 120}] : [200, {state: 'waiting'}];\n"
          "  await __hEl('askGo').fire('click');\n  await __hSettle();\n")


def test_the_page_asks_to_watch_and_keeps_the_key_it_is_handed_once(tmp_path):
    got = _page(tmp_path, (
        "const out = {start: ['pair', 'askWay', 'codeWay', 'askStart', 'askWait', 'haveCode', 'askGo']"
        ".map(__hSee)};\n  " + _ASKED +
        "  out.asked = ['askStart', 'askWait', 'haveCode', 'askCode', 'askLeft'].map(__hSee);\n"
        "  out.label = __hEl('askCode').getAttribute('aria-label');\n"
        "  out.focus = document.activeElement.id;\n"
        "  await __hTick(30);\n  out.later = __hSee('askLeft').text;\n"
        "  await __hLook();\n  out.waiting = [__hSee('askWait'), __hTimers.length];\n"
        f"  __hAnswer = (s) => s.url === '/web/api/wait' ? [200, {{state: 'allowed', device_id: "
        f"{json.dumps(DEVICE)}, key: {json.dumps(KEY)}, kids: false}}] "
        f": [200, {{server: {{name: 'Home'}}, sections: []}}];\n"
        "  await __hLook();\n"
        "  out.after = ['pair', 'browse', 'askSay'].map(__hSee);\n"
        "  out.kept = __hStore.get('web.device');\n  out.timers = __hTimers.length;\n"
        "  out.sent = __hSent;\n  return out;"))
    assert got["start"] == [
        {"hidden": False, "text": "", "bad": False}, {"hidden": False, "text": "", "bad": False},
        {"hidden": True, "text": "", "bad": False}, {"hidden": False, "text": "", "bad": False},
        {"hidden": True, "text": "", "bad": False}, {"hidden": False, "text": _en("webp_have_code"), "bad": False},
        {"hidden": False, "text": _en("webp_ask_go"), "bad": False}], "asking first, the code behind its link"
    start, wait, have, code, left = got["asked"]
    assert (start["hidden"], wait["hidden"], have["hidden"]) == (True, False, True)
    assert code["text"] == "K7QP" and got["label"] == "K 7 Q P", "read out a character at a time"
    assert left["text"] == _en("webp_ask_left").replace("{time}", "2:00")
    assert got["focus"] == "askCancel"
    assert got["later"] == _en("webp_ask_left").replace("{time}", "1:30")
    assert got["waiting"][0]["hidden"] is False and got["waiting"][1] == 2, "waiting: looked at again"
    pair, browse, said = got["after"]
    assert pair["hidden"] is True and browse["hidden"] is False and said["text"] == ""
    assert json.loads(got["kept"]) == {"device": DEVICE, "key": KEY}
    assert got["timers"] == 0, "nothing looks any more"
    sent = got["sent"]
    assert [(s["method"], s["url"]) for s in sent] == [
        ("POST", "/web/api/ask"), ("GET", "/web/api/wait"), ("GET", "/web/api/wait"), ("GET", "/web/api/info")]
    assert sent[0]["body"] == "{}"
    assert all(s["headers"].get("X-Dopeiptv-Request") == REQUEST for s in sent[1:3]), "the ask by its header"
    assert not any(REQUEST in s["url"] or KEY in json.dumps(s) for s in sent), "neither in an address, the key never sent"
    info = sent[3]["headers"]
    assert "X-Dopeiptv-Request" not in info and info["X-Remote-Device"] == DEVICE
    assert info["X-Remote-Sign"] == phone_remote.signature(
        KEY, "GET", "/web/api/info", info["X-Remote-Time"], info["X-Remote-Nonce"]), "signed with the key handed"


@pytest.mark.parametrize("how, said, again", [
    ("denied", "webp_ask_denied", "webp_ask_again"),
    ("gone", "webp_ask_expired", "webp_ask_again"),
    ("ran out", "webp_ask_expired", "webp_ask_again"),
    ("not a key", "webp_failed", "webp_ask_again"),
    ("cancel", "", "webp_ask_go"),
    ("escape", "", "webp_ask_go"),
])
def test_the_page_says_denied_run_out_and_cancelled_and_keeps_nothing(tmp_path, how, said, again):
    act = {
        "denied": "__hAnswer = () => [200, {state: 'denied'}];\n  await __hLook();",
        "gone": "__hAnswer = () => [410, {error: {code: 'gone'}}];\n  await __hLook();",
        "ran out": "await __hTick(121);",
        "not a key": (f"__hAnswer = () => [200, {{state: 'allowed', device_id: {json.dumps(DEVICE)}, "
                      "key: 'not a key'}];\n  await __hLook();"),
        "cancel": "await __hEl('askCancel').fire('click');\n  await __hSettle();",
        "escape": "__hKey('Escape');\n  await __hSettle();",
    }[how]
    got = _page(tmp_path, _ASKED + "  " + act + "\n"
                "  const out = {seen: ['askStart', 'askWait', 'askSay', 'askGo', 'haveCode'].map(__hSee),\n"
                "    focus: document.activeElement.id, kept: __hStore.get('web.device') ?? null, timers: __hTimers.length,\n"
                "    sent: __hSent.map((s) => [s.method, s.url, s.headers['X-Dopeiptv-Request'] || ''])};\n"
                "  await __hLook();\n  out.more = __hSent.length - out.sent.length;\n  return out;")
    start, wait, say, go, have = got["seen"]
    assert (start["hidden"], wait["hidden"], have["hidden"]) == (False, True, False)
    assert say["text"] == (_en(said) if said else "") and say["bad"] is bool(said)
    assert go["text"] == _en(again) and got["focus"] == "askGo"
    assert got["kept"] is None and got["timers"] == 0 and got["more"] == 0, "nothing kept, nothing looks"
    if how in ("cancel", "escape"):
        assert got["sent"][-1] == ["POST", "/web/api/cancel", REQUEST], "the server told, by its header"
    else:
        assert all(url != "/web/api/cancel" for _m, url, _r in got["sent"])


def test_the_page_s_pairing_code_is_the_second_way_and_a_busy_server_is_said(tmp_path):
    got = _page(tmp_path, (
        "const out = {};\n"
        "  await __hEl('haveCode').fire('click');\n"
        "  out.code = [__hSee('askWay'), __hSee('codeWay'), document.activeElement.id];\n"
        "  await __hEl('askInstead').fire('click');\n"
        "  out.ask = [__hSee('askWay'), __hSee('codeWay'), document.activeElement.id];\n"
        "  __hKey('Escape');\n"
        "  __hAnswer = () => [429, {}];\n  await __hEl('askGo').fire('click');\n  await __hSettle();\n"
        "  out.busy = [__hSee('askSay'), __hSee('askWait'), __hTimers.length];\n"
        "  __hAnswer = () => [0, null];\n  await __hEl('askGo').fire('click');\n  await __hSettle();\n"
        "  out.offline = __hSee('askSay');\n"
        "  __hAnswer = () => [200, {request: 'short', code: 'K7QP', seconds: 120}];\n"
        "  await __hEl('askGo').fire('click');\n  await __hSettle();\n"
        "  out.odd = [__hSee('askSay'), __hSee('askWait')];\n  return out;"))
    assert got["code"][0]["hidden"] is True and got["code"][1]["hidden"] is False and got["code"][2] == "code"
    assert got["ask"][0]["hidden"] is False and got["ask"][1]["hidden"] is True and got["ask"][2] == "askGo"
    assert got["busy"][0] == {"hidden": False, "text": _en("webp_busy"), "bad": True}
    assert got["busy"][1]["hidden"] is True and got["busy"][2] == 0
    assert got["offline"]["text"] == _en("webp_offline")
    assert got["odd"][0]["text"] == _en("webp_failed") and got["odd"][1]["hidden"] is True, \
        "an answer of another shape is no ask"
