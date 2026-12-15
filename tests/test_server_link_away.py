"""The desktop as a device away (core/server_link.py; docs/design/
remote-access.md, way A): what the server's /info says of reaching it from
away kept with the pairing and read as from outside, a request on the way
that answered last, then the pairing's own address, then the server's
addresses on the internet with the hidden name in TLS - each held to the
pin before a byte is sent, a way that does not connect or shows another key
passed over, the token never sent but to the pinned key -, the pairing's
own address tried again now and then, which way answered said, and the
words Settings shows."""
from __future__ import annotations

import dataclasses
import json
import socket

import pytest

from dopeiptv.core import home_gate, offline, remote_find
from dopeiptv.core import server_link as sl
from tests import test_server_api as base
from tests.test_server_sessions import provider, watching  # noqa: F401 - the fixtures

served = base.served
NAME = "0123456789abcdef" + remote_find.NAME_SUFFIX


@pytest.fixture(autouse=True)
def _fresh_ways():
    sl._forget_ways()
    yield
    sl._forget_ways()


def _paired(api, scope="watch"):
    offer = api.new_pairing((scope,), False, by="a test")
    return sl.pair(f"127.0.0.1:{api.port}", offer.code, "Laptop", rounds=1000)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _from_outside(monkeypatch):
    """Loopback taken for an address on the internet, by the server and the
    app alike."""
    monkeypatch.setattr(home_gate, "at_home", lambda who, own="": False)
    monkeypatch.setattr(remote_find, "outside_address", lambda who: True)


# -- what /info says, read as from outside ---------------------------------------------------

def test_what_the_server_says_of_reaching_it_from_away_is_read_as_from_outside():
    assert sl.read_away(None) is None and sl.read_away({"on": False, "name": NAME}) is None
    assert sl.read_away({"on": True, "name": "nas.local"}) is None, "no hidden name"
    assert sl.read_away({"on": "true", "name": NAME}) is None
    rows = [{"kind": "home", "host": "192.168.1.20", "port": 3676},
            {"kind": "home", "host": "81.2.69.160", "port": 3676},      # not at home
            {"kind": "ipv6", "host": "2001:4860:4860::8888", "port": 3676},
            {"kind": "ipv6", "host": "81.2.69.160", "port": 3676},      # not its family
            {"kind": "ipv4", "host": "81.2.69.160", "port": 40000},
            {"kind": "ipv4", "host": "192.168.1.1", "port": 40000},     # not on the internet
            {"kind": "ipv4", "host": "100.64.0.9", "port": 40000},      # carrier NAT
            {"kind": "ipv4", "host": "example.com", "port": 40000},     # a name: never looked up
            {"kind": "ipv4", "host": "81.2.69.160", "port": 70000},
            {"kind": "ipv4", "host": "81.2.69.160", "port": 40000},     # twice
            {"kind": "wireguard", "host": "81.2.69.161", "port": 1},
            "81.2.69.162", None]
    got = sl.read_away({"on": True, "name": NAME, "addresses": rows})
    assert got is not None and got.name == NAME and got.outside
    assert got.addresses == (("home", "192.168.1.20", 3676),
                             ("ipv6", "2001:4860:4860::8888", 3676),
                             ("ipv4", "81.2.69.160", 40000))
    many = [{"kind": "ipv4", "host": f"81.2.69.{i}", "port": 3676} for i in range(1, 40)]
    assert len(sl.read_away({"on": True, "name": NAME, "addresses": many}).addresses) \
        == sl.AWAY_MAX
    home_only = sl.read_away({"on": True, "name": NAME, "addresses": rows[:1]})
    assert home_only is not None and not home_only.outside
    assert NAME not in repr(got), "the hidden name is never in a repr"


def test_it_is_kept_with_the_pairing_and_read_back_as_from_outside(served):
    _home, api, _host, settings = served
    p = _paired(api)
    away = sl.Away(NAME, (("ipv4", "81.2.69.160", 40000),))
    sl.save(settings, dataclasses.replace(p, away=away))
    back = sl.load(settings)
    assert back is not None and back.away == away and back == p
    doc = json.loads(settings.values[sl.K_PAIRED])
    assert doc["away"]["name"] == NAME and p.token not in settings.values[sl.K_PAIRED]
    doc["away"]["addresses"].append({"kind": "ipv4", "host": "10.0.0.1", "port": 1})
    doc["away"]["name"] = "evil.example"
    settings.values[sl.K_PAIRED] = json.dumps(doc)
    again = sl.load(settings)
    assert again is not None and again.away is None, "a kept name not of its form: none"
    doc.pop("away")
    settings.values[sl.K_PAIRED] = json.dumps(doc)
    assert sl.load(settings).away is None


def test_learning_it_from_the_server(served):
    _home, api, _host, settings = served
    p = _paired(api)
    master = remote_find.master(settings)
    api.set_remote(False, master)
    assert sl.learn(p) is p, "off on the server: nothing to keep"
    api.set_remote(True, master)
    got = sl.learn(p)
    assert got is not p and got == p and got.away is not None
    find = api.find_of(api.store.get(p.device))
    assert got.away.name == remote_find.hidden_name(find)
    assert sl.learn(got) is got, "the same again: the very pairing"
    api.set_remote(False, master)
    assert sl.learn(got).away is None, "turned off there: forgotten here"


def test_what_this_computer_may_do_there_is_learnt_again_not_only_at_pairing(served):
    """Rights are changed on the server long after the pairing ("May change
    this computer's channel", a device made a child's): the next ``learn``
    takes them, read as the pairing's answer was."""
    _home, api, _host, settings = served
    p = _paired(api)
    assert p.scopes == ("watch",) and sl.learn(p) is p
    api.store.set_control(p.device, True)
    got = sl.learn(p)
    assert got.scopes == ("watch", "control") and got.may("control") and not got.kids
    assert got != p and sl.same_pairing(got, p), "the same pairing, with other rights"
    assert sl.learn(got) is got, "the same again: the very pairing"
    sl.save(settings, got)
    assert sl.load(settings) == got, "kept: the next start has them"
    api.store.set_control(p.device, False)
    assert sl.learn(got).scopes == ("watch",)
    other = _paired(api, "admin")
    assert not sl.same_pairing(other, p) and sl.learn(other) is other


def test_the_rights_in_an_answer_are_read_as_from_outside():
    p = sl.Paired("0" * 32, "Home", "192.0.2.50", 3676, b"\0" * 32, "d_" + "0" * 16,
                  ("watch", "control"), False, token="dpt1_x")
    mine = {"id": p.device, "scopes": ["admin"], "kids": False}
    assert sl.read_rights(mine, p) == (("admin",), False)
    for unchanged in (None, "admin", [], {}, {"scopes": ["admin"]},
                      dict(mine, id="d_" + "1" * 16),              # another device's record
                      dict(mine, scopes=[]), dict(mine, scopes="admin"),
                      dict(mine, scopes=["root", 7, None])):       # no scope there is
        assert sl.read_rights(unchanged, p) == (p.scopes, p.kids), unchanged
    assert sl.read_rights(dict(mine, scopes=["watch", "control", "root"]), p) \
        == (("watch", "control"), False)
    # A child's device watches and no more, whatever else the answer names.
    assert sl.read_rights(dict(mine, scopes=["admin", "control"], kids=True), p) \
        == (("watch",), True)
    kid = dataclasses.replace(p, scopes=("watch",), kids=True)
    assert sl.read_rights(dict(mine, id=kid.device, kids="no"), kid) == (("watch",), True), \
        "a child's stays a child's unless the answer says otherwise in so many words"
    assert sl.read_rights({"id": kid.device, "scopes": ["admin"]}, kid) == (("watch",), True)
    assert sl.read_rights(dict(mine, id=kid.device), kid) == (("admin",), False)


# -- the ways --------------------------------------------------------------------------------

def _away_paired(api, p, *, port=None, name=None):
    find = api.find_of(api.store.get(p.device))
    away = sl.Away(name or remote_find.hidden_name(find),
                   (("ipv4", "127.0.0.1", port or api.port),))
    return dataclasses.replace(p, port=_free_port(), away=away)


def test_desktop_stream_and_control_over_the_away_route(watching, monkeypatch):  # noqa: F811
    from dopeiptv.core import server_watch as sw
    from tests.test_server_host import _live, _window
    _, api, host, prov = watching
    box = _window(host, _live("1"))
    p = _paired(api, "admin")
    api.set_remote(True, remote_find.master(api.store.settings))
    away = _away_paired(api, p)
    _from_outside(monkeypatch)
    playing = sl.host_channel(away)
    assert playing.stream == "1" and playing.version
    sl.stop_on_host(away, playing.version)
    assert box["stopped"] == 1
    opened = sw.open_session(away, "p1", "2")
    status, headers, response, conn = sl.open_session_stream(away, opened.session)
    try:
        assert status == 200 and headers["content-type"] == "video/mp2t"
        assert response.read(188 * 20)[:1] == b"\x47"
        assert sl.play_on_host(away, "p1", "2", [], idle=True).stream == "2"
        assert sl.where(away) == "away" and prov.connections == {"/live/2.ts": 1}
    finally:
        response.close()
        conn.close()
        sw.end(away, opened.session, at_once=True)


def test_a_device_away_ends_its_own_session_at_once(watching, monkeypatch):  # noqa: F811
    """An app relaunched over mobile data ends the sessions it remembers
    with ``?at_once=1``: from away as at home, its channel let go now -
    without it the grace keeps the connection a while."""
    from dopeiptv.core import server_watch as sw
    home, api, _host, prov = watching
    p = _paired(api, "watch")
    api.set_remote(True, remote_find.master(api.store.settings))
    away = _away_paired(api, p)
    _from_outside(monkeypatch)
    kept = sw.open_session(away, "p1", "1")
    sl.request(away, "DELETE", f"/api/v1/sessions/{kept.session}", expected=(204,))
    assert api.sessions.all() == [] and home.restream.in_use() == 1, "the grace"
    again = sw.open_session(away, "p1", "1")
    assert prov.connections == {"/live/1.ts": 1}, "taken back from its grace"
    sl.request(away, "DELETE", f"/api/v1/sessions/{again.session}?at_once=1", expected=(204,))
    assert api.sessions.all() == [] and home.restream.in_use() == 0
    assert sl.where(away) == "away"


def test_away_the_internet_s_way_answers_with_the_hidden_name(served, monkeypatch):
    _home, api, _host, settings = served
    p = _paired(api)
    api.set_remote(True, remote_find.master(settings))
    away = _away_paired(api, p)
    _from_outside(monkeypatch)
    assert sl.status(away).total >= 1
    assert sl.where(away) == "away"
    assert sl.where(dataclasses.replace(away, sid="0" * 32)) == "", "another server: not yet"
    status, _headers, r, conn = sl.open_file(away, "r_" + "0" * 20)
    r.read()
    conn.close()
    assert status in (404, 503), "the server answered a stream opened on the same way"


def test_without_its_hidden_name_or_with_the_switch_off_nothing_answers(served, monkeypatch):
    _home, api, _host, settings = served
    p = _paired(api)
    master = remote_find.master(settings)
    api.set_remote(True, master)
    _from_outside(monkeypatch)
    with pytest.raises(sl.LinkError) as e:
        sl.status(_away_paired(api, p, name=NAME))
    assert e.value.code == sl.UNREACHABLE
    api.set_remote(False, master)
    with pytest.raises(sl.LinkError) as e:
        sl.status(_away_paired(api, p))
    assert e.value.code == sl.UNREACHABLE and sl.where(p) == ""


def test_another_key_on_the_way_is_passed_over_and_never_sent_the_token(served, monkeypatch):
    _home, api, _host, settings = served
    p = _paired(api)
    api.set_remote(True, remote_find.master(settings))
    wrong = dataclasses.replace(_away_paired(api, p), pin=b"\x01" * 32)
    _from_outside(monkeypatch)
    with pytest.raises(sl.LinkError) as e:
        sl.status(wrong)
    assert e.value.code == sl.WRONG_KEY, "said once no way answered: another key"
    assert not api.outside_limiter._failures, "nothing was sent to it"


def test_an_address_on_the_internet_only_on_the_internet_and_offline_keeps_it_home(served,
                                                                                 monkeypatch):
    _home, api, _host, settings = served
    p = _paired(api)
    api.set_remote(True, remote_find.master(settings))
    away = _away_paired(api, p)
    with pytest.raises(sl.LinkError):
        sl.status(away)         # loopback is not on the internet: refused where it landed
    _from_outside(monkeypatch)
    monkeypatch.setattr(offline, "peer_refusal", lambda peer: "offline")
    with pytest.raises(sl.LinkError) as e:
        sl.status(away)
    assert e.value.code == sl.ADDRESS and sl.where(away) == ""


def test_the_way_that_answered_first_and_the_pairing_s_own_tried_again(served, monkeypatch):
    _home, api, _host, settings = served
    p = _paired(api)
    api.set_remote(True, remote_find.master(settings))
    find = api.find_of(api.store.get(p.device))
    both = dataclasses.replace(p, away=sl.Away(remote_find.hidden_name(find),
                                                (("ipv4", "127.0.0.1", api.port),)))
    sl.status(both)
    assert sl.where(both) == "home", "the pairing's own address first"
    routes = sl._routes(both)
    assert routes[0] == sl._Route("127.0.0.1", api.port)
    sl._went(both, routes[1])
    assert sl.where(both) == "away" and sl._routes(both)[0] == routes[1], "the last way first"
    monkeypatch.setattr(sl, "HOME_AGAIN_S", 0.0)
    assert sl._routes(both)[0] == routes[0], "now and then the pairing's own again"
    sl.status(both)
    assert sl.where(both) == "home", "back home: the way at home"


def test_a_pairing_without_a_way_from_away_asks_as_before(served):
    _home, api, _host, _settings = served
    p = _paired(api)
    assert sl._routes(p) == [sl._Route(p.host, p.port)]
    assert sl._connect_within(sl._routes(p)[0], False, 10.0, None) is None
    gone = dataclasses.replace(p, port=_free_port())
    with pytest.raises(sl.LinkError) as e:
        sl.status(gone)
    assert e.value.code == sl.UNREACHABLE


def test_a_way_that_does_not_answer_gives_way_soon():
    home, away = sl._Route("192.168.1.20", 3676), sl._Route("81.2.69.160", 3676, NAME, True)
    assert sl._connect_within(home, True, 10.0, None) == sl.CONNECT_TIMEOUT
    assert sl._connect_within(away, True, 10.0, sl.CONNECT_TIMEOUT) == sl.AWAY_CONNECT_TIMEOUT
    assert sl._connect_within(away, True, 3.0, None) == 3.0


def test_the_words_settings_shows(monkeypatch):
    from dopeiptv.i18n import tr
    from dopeiptv.ui import mw_home_server as hs
    p = sl.Paired("0" * 32, "nas", "192.168.1.20", 3676, b"\0" * 32, "d_" + "0" * 16,
                  ("watch",), False, "dpt1_" + "A" * 43)
    assert hs.where_words(p) == ""
    sl._went(p, sl._Route(p.host, p.port))
    assert hs.where_words(p) == tr("hs_where_home")
    outside = dataclasses.replace(p, away=sl.Away(NAME, (("ipv4", "81.2.69.160", 3676),)))
    assert hs.where_words(outside) == tr("hs_where_both")
    sl._went(p, sl._Route("81.2.69.160", 3676, NAME, True))
    assert hs.where_words(p) == tr("hs_where_away")
