"""The home server's own name (services/home_server.K_NAME): set by its
admin on the server's page in a browser alone - never by the playlist's
token nor by a paired device, an admin one included -, read as from
outside (core/hdhr.own_name: plain text, at most NAME_MAX characters,
nothing left the default "dopeIPTV", never the computer's own name), and
given wherever the server names itself - discover.json, device.xml, the
API's info, a pairing's answer and its status, the search's UDP answer
and its mDNS instance - at once, with no restart; a client paired with it
learns the new name (core/server_link.learn) and shows it."""
from __future__ import annotations

import json
import struct
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from types import SimpleNamespace

import pytest

from dopeiptv.core import hdhr, server_find, server_page
from dopeiptv.core import server_link as sl
from dopeiptv.providers import mdns
from dopeiptv.services import home_server as hs
from dopeiptv.services import server_api as sa
from dopeiptv.services import server_mdns as sm
from tests.test_server_api import SID, Client, FakeSettings, _pair, served  # noqa: F401 - the fixture
from tests.test_server_mdns import INDEX, OWN, FakeSock, ask

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
SERVICE = "_dopeiptv._tcp.local"


@pytest.fixture(autouse=True)
def _fresh_ways():
    sl._forget_ways()
    yield
    sl._forget_ways()


# -- the name, read as from outside --------------------------------------------------------

def test_the_name_is_plain_text_of_its_own_with_a_default():
    own = hdhr.own_name
    for nothing in (None, "", "   ", "\x00\x1b​‮", 5, b"Living room", ["a"],
                    {"name": "x"}, "\n\t\r"):
        assert own(nothing) == hdhr.FRIENDLY_NAME == "dopeIPTV", repr(nothing)
    assert own("  Living   room  ") == "Living room"
    assert own("Living\nroom\tNAS") == "Living room NAS", "a line break is a space"
    assert own("Kids\x00 room\x1b[31m") == "Kids room[31m", "control characters out"
    assert own("‮evil‬ name​") == "evil name", "no direction or zero-width marks"
    assert own("Private\U000f0000 use") == "Private use", "no private-use characters"
    assert own("Line two three") == "Line two three"
    assert own("Café") == "Café", "one form (NFC)"
    assert own("Vardagsrum – tv") == "Vardagsrum – tv"
    assert own("x" * 500) == "x" * hdhr.NAME_MAX == "x" * 40
    assert own("a " * 30 + "b") == ("a " * 20).strip(), "cut, then trimmed"
    assert own("\U0001F600" * 60) == "\U0001F600" * hdhr.NAME_MAX
    assert own("A & <B> \"q\"") == "A & <B> \"q\"", "markup is the reader's to escape"
    for text in ("Living room", "  x\x00y  ", "　a　　b", "z" * 99):
        assert own(own(text)) == own(text), "made plain once is plain"


def test_the_page_s_change_is_checked_and_the_default_stored_as_none():
    take = hs.changes_from_page
    assert take({"name": "  Living   room "}, []) == {hs.K_NAME: "Living room"}
    assert take({"name": ""}, []) == {hs.K_NAME: ""}
    assert take({"name": "dopeIPTV"}, []) == {hs.K_NAME: ""}, "the default kept as none"
    assert take({"name": "\x00​"}, []) == {hs.K_NAME: ""}
    assert take({"name": "n" * 300}, []) == {hs.K_NAME: "n" * hdhr.NAME_MAX}
    assert take({"tuners": 2}, []) == {hs.K_TUNERS: "2"}, "no name asked, none changed"
    for wrong in (None, 5, True, ["a"], {"a": 1}):
        with pytest.raises(ValueError):
            take({"name": wrong}, [])


def test_the_name_is_read_back_as_from_outside():
    s = FakeSettings()
    assert hs.read_config(s).name == "dopeIPTV"
    s.values[hs.K_NAME] = " \x1bLiving​ room " + "x" * 100
    assert hs.read_config(s).name == ("Living room " + "x" * 100)[:40].strip()
    s.values[hs.K_NAME] = 42
    assert hs.read_config(s).name == "dopeIPTV"
    assert not hs.K_NAME.startswith("sync") and hs.K_NAME.startswith("nerd_"), \
        "never synced (core/sync denies nerd_)"


# -- set on the page by its admin alone --------------------------------------------------------

def _keep(home, settings):
    """The host's save as a host does it: the changes stored, the settings
    read back."""
    settings.values[hs.K_PORT] = str(home.port)
    saved: list[dict] = []

    def save(changes):
        saved.append(dict(changes))
        for k, v in changes.items():
            if v == "":
                settings.values.pop(k, None)
            else:
                settings.values[k] = v
        return hs.read_config(settings)
    home.host.save = save
    home.refresh(hs.read_config(settings))
    return saved


def _page(home, path, token, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{home.port}{path}", data=data,
                                 method="POST" if data is not None else "GET",
                                 headers={"X-Dopeiptv-Token": token,
                                          "Content-Type": "application/json"})
    return OPENER.open(req, timeout=10)


def _tuner(home, path):
    return OPENER.open(f"http://127.0.0.1:{home.port}/t/{home.config.token}{path}", timeout=10)


def test_only_the_page_s_admin_renames_the_server_and_it_is_in_force_at_once(served):  # noqa: F811
    home, api, _host, settings = served
    saved = _keep(home, settings)
    token, admin = home.config.token, home.config.admin
    assert token != admin
    p = sl.pair(f"127.0.0.1:{api.port}", api.new_pairing(("watch",), False, by="a test").code,
                "Laptop", rounds=1000)
    assert p.name == "dopeIPTV" == home.name == api.name

    # The playlist's token (in every address the TVs have) opens no page.
    with pytest.raises(urllib.error.HTTPError) as e:
        _page(home, "/api/settings", token, {"name": "Hijacked"})
    assert e.value.code == 401 and not saved and home.name == "dopeIPTV"

    view = json.loads(_page(home, "/api/settings", admin).read())
    assert view["name"] == "dopeIPTV"
    got = json.loads(_page(home, "/api/settings", admin,
                           {"name": "  Living room & <NAS>\x1b "}).read())
    assert got["ok"] and got["name"] == "Living room & <NAS>"
    assert saved == [{hs.K_NAME: "Living room & <NAS>"}]
    assert settings.values[hs.K_NAME] == "Living room & <NAS>"
    assert json.loads(_page(home, "/api/settings", admin).read())["name"] == "Living room & <NAS>"

    # Every way the server names itself, with no restart.
    assert json.loads(_tuner(home, "/discover.json").read())["FriendlyName"] == \
        "Living room & <NAS>"
    xml = _tuner(home, "/device.xml").read().decode()
    assert "<friendlyName>Living room &amp; &lt;NAS&gt;</friendlyName>" in xml, "escaped"
    root = ET.fromstring(xml)
    ns = {"u": "urn:schemas-upnp-org:device-1-0"}
    assert root.find("u:device/u:friendlyName", ns).text == "Living room & <NAS>"
    assert root.find("u:device/u:manufacturer", ns).text == "dopeIPTV", \
        "what tells a copy of dopeIPTV (port_holder) stays"
    status, _h, info = Client(api).call("GET", "/api/v1/info")
    assert status == 200 and info["server"]["name"] == "Living room & <NAS>"
    status, _h, st = Client(api, p.token).call("GET", "/api/v1/status")
    assert status == 200 and st["server"]["name"] == "Living room & <NAS>"
    again = sl.pair(f"127.0.0.1:{api.port}",
                    api.new_pairing(("watch",), False, by="a test").code, "Phone", rounds=1000)
    assert again.name == "Living room & <NAS>", "a pairing's answer names it so"
    found = server_find.read_answer(server_find.answer(api.sid, api.name, api.port), "192.168.1.9")
    assert found is not None and found.name == "Living room & <NAS>"

    # Emptied: the default again, stored as none.
    got = json.loads(_page(home, "/api/settings", admin, {"name": "   "}).read())
    assert got["name"] == "dopeIPTV" and hs.K_NAME not in settings.values
    assert api.name == "dopeIPTV" and sa.server_name() == "dopeIPTV"
    with pytest.raises(urllib.error.HTTPError) as e:
        _page(home, "/api/settings", admin, {"name": ["x"]})
    assert e.value.code == 400 and hs.K_NAME not in settings.values


def test_a_paired_device_never_renames_the_server(served):  # noqa: F811
    home, api, _host, settings = served
    saved = _keep(home, settings)
    token, _did = _pair(api, "admin", name="Anna's iPad", kind="ipad")
    c = Client(api, token)
    status, _h, got = c.call("PATCH", "/api/v1/settings", {"name": "Anna's server"})
    assert status == 422 and got["error"]["field"] == "name", got
    assert not saved and api.name == "dopeIPTV"
    status, _h, got = c.call("GET", "/api/v1/settings")
    row = next(r for r in got["settings"] if r["key"] == "name")
    assert row["read_only"] and row["value"] == "dopeIPTV"
    settings.values[hs.K_NAME] = "Den"
    home.refresh(hs.read_config(settings))
    status, _h, got = c.call("GET", "/api/v1/settings")
    assert next(r for r in got["settings"] if r["key"] == "name")["value"] == "Den"


def test_the_page_has_a_labelled_name_field_it_sends():
    from dopeiptv.i18n import tr
    assert {"srv_name", "srv_name_hint"} <= set(server_page.WORDS)
    assert tr("srv_name") != "srv_name" and "dopeIPTV" in tr("srv_name_hint")
    html, _csp = server_page.render({"bg": "#101010"}, {"bg": "#ffffff"},
                                    {k: tr(k) for k in server_page.WORDS})
    text = html.decode()
    field = text[text.index('id="srvName"') - 30:text.index('id="srvName"') + 200]
    assert 'type="text"' in field and 'maxlength="40"' in field
    assert 'aria-labelledby="lName"' in field and 'aria-describedby="lNameHint"' in field
    assert 'name: $("srvName").value' in text and '$("srvName").value = s.name' in text


def test_the_name_the_server_gives_is_never_the_computer_s(monkeypatch):
    import socket
    monkeypatch.setattr(socket, "gethostname", lambda: "annas-macbook")
    assert sa.server_name() == "dopeIPTV"
    assert sa.server_name(SimpleNamespace(config=hs.Config())) == "dopeIPTV"
    assert sa.server_name(SimpleNamespace(config=hs.Config(name="Den\x00"))) == "Den"
    assert sa.server_name(SimpleNamespace()) == "dopeIPTV", "a host without settings"


# -- the search's answer and Bonjour -----------------------------------------------------------

def test_the_search_answer_carries_the_name_and_still_fits_the_question(monkeypatch):
    for name in ("Living room", "\U0001F600" * 40, "å" * 40, "x" * 40):
        raw = server_find.answer(SID, hdhr.own_name(name), 3676)
        assert len(raw) <= server_find.DATAGRAM_MAX == len(server_find.QUESTION), name
        found = server_find.read_answer(raw, "192.168.1.9")
        assert found is not None and name.startswith(found.name) and found.name, name
    assert server_find.read_answer(server_find.answer(SID, "Den", 3676), "10.0.0.4").name == "Den"

    class Api:
        sid, port, running, bind = SID, 3676, True, "0.0.0.0"
        name = "Den"
    took = []

    class Fake:
        def __init__(self, who, port=0, host=""):
            took.append(who)

        def start(self):
            return True
    monkeypatch.setattr(server_find, "Responder", Fake)
    sa.start_finder(Api())
    assert took[0]() == (SID, "Den", 3676)
    Api.name = "Kitchen"
    assert took[0]() == (SID, "Kitchen", 3676), "asked anew for every answer"


def test_the_mdns_instance_carries_the_name_within_one_label():
    assert sm.Names(SID).instance[0] == "dopeIPTV 3f9c0b5e", "the default as before"
    assert sm.Names(SID, "Living room").instance[0] == "Living room 3f9c0b5e"
    assert sm.Names(SID, "Living room").host == ("dopeiptv-3f9c0b5e", "local"), \
        "the host's name never changes"
    for name in ("\U0001F600" * 40, "å" * 40, "x" * 40, "\x00", "a" * 39 + "中"):
        label = sm.Names(SID, name).instance[0]
        assert len(label.encode("utf-8")) <= sm.LABEL_MAX and label.endswith(" 3f9c0b5e")
        assert mdns.encode_name(sm.Names(SID, name).instance)


def _ttls(pkt):
    """Every record's TTL in a response packet."""
    _ident, _f, qd, an, ns, ar = struct.unpack("!HHHHHH", pkt[:12])
    at, out = 12, []
    for _ in range(an + ns + ar):
        _n, at = sm._read_name(pkt, at)
        out.append(struct.unpack("!I", pkt[at + 4:at + 8])[0])
        at += 10 + struct.unpack("!H", pkt[at + 8:at + 10])[0]
    return out


def test_a_renamed_server_is_announced_again_and_the_old_name_said_goodbye_to(monkeypatch):
    monkeypatch.setattr(sm, "_index", lambda name: INDEX.get(name, 0))
    name = ["dopeIPTV"]
    r = sm.Responder(lambda: (SID, 3676, name[0]), addresses=lambda: list(OWN),
                     others=lambda: [], allowed=lambda ip: True)
    r._read_own(force=True)
    r._s4, r._s6 = FakeSock(), FakeSock()
    sent: list[bytes] = []
    monkeypatch.setattr(r, "_multicast", lambda sock, pkt, six, where: sent.append(pkt))
    assert r.announce() and not r._renamed(), "nothing new to say"
    sent.clear()

    name[0] = "Living\x00 room"
    assert r._renamed()
    gone = [p for p in sent if not any(_ttls(p))]
    told = [p for p in sent if all(_ttls(p))]
    assert gone and told and len(gone) + len(told) == len(sent)
    for pkt in gone:
        kinds = {t for _n, t, _v in mdns.parse(pkt)}
        assert kinds <= {mdns.T_PTR, mdns.T_SRV, mdns.T_TXT}, "the host's addresses stay"
        assert any(v == ("dopeIPTV 3f9c0b5e", "_dopeiptv", "_tcp", "local")
                   for _n, t, v in mdns.parse(pkt) if t == mdns.T_PTR)
    found = mdns.instances([(told[0], "192.168.1.20")], SERVICE)
    assert [i.name for i in found] == ["Living room 3f9c0b5e"]
    sent.clear()
    assert not r._renamed() and not sent, "said once"

    s = FakeSock()
    assert r.one(s, ask(qu=True), ("192.168.1.31", 5353))
    found = mdns.instances([(s.sent[0][0], "192.168.1.20")], SERVICE)
    assert [i.name for i in found] == ["Living room 3f9c0b5e"], "answered by the new name"
    assert r.announcements(ttl=0), "its goodbye as it stops, by the name it has"


# -- a client learns it ------------------------------------------------------------------------

def test_a_paired_computer_learns_the_new_name_and_keeps_it(served):  # noqa: F811
    home, api, _host, settings = served
    _keep(home, settings)
    p = sl.pair(f"127.0.0.1:{api.port}", api.new_pairing(("watch",), False, by="a test").code,
                "Laptop", rounds=1000)
    assert sl.learn(p) is p, "nothing new: the very pairing"
    home.save({hs.K_NAME: "Den"})
    got = sl.learn(p)
    assert got.name == "Den" and got is not p
    assert got == p and sl.same_pairing(got, p), "the same pairing, by another name"
    assert sl.learn(got) is got
    mine = FakeSettings()
    sl.save(mine, got)
    assert sl.load(mine).name == "Den", "kept: the next start shows it"
    assert json.loads(mine.values[sl.K_PAIRED])["name"] == "Den"
    assert sl.read_info({"server": {"id": SID, "name": "\x1bDen‮"}}) == (SID, "Den")
    assert sl.read_info({"server": {"id": SID, "name": ""}}) == (SID, "dopeIPTV")


def test_the_window_shows_the_new_name_where_it_names_the_server(served):  # noqa: F811
    from dopeiptv.ui.mw_home_server import _HomeServerMixin

    home, api, _host, settings = served
    _keep(home, settings)
    p = sl.pair(f"127.0.0.1:{api.port}", api.new_pairing(("watch",), False, by="a test").code,
                "Laptop", rounds=1000)

    class Window:
        _hs_keep_learnt = _HomeServerMixin._hs_keep_learnt
        _hs_rights_changed = _HomeServerMixin._hs_rights_changed

        def __init__(self):
            self.settings = FakeSettings()
            sl.save(self.settings, p)
            self._hs_cache = "cached"
            self._hs_relay = SimpleNamespace(paired=p)
            self._hs_media_context = (p, "film")
            self._hs_movie_follow = ()
            self._hs_wait_host = ()
            self._hs_accounts = None
            self._hs_live_link = None
            self._hs_menu_play = ()
            self.pill: list[str] = []

        def _hs_paired(self):
            return sl.load(self.settings)

        def _update_playlist_btn(self):
            pass

        def _hs_activity_sync(self):
            self.pill.append(self._hs_media_context[0].name)

    w = Window()
    w._hs_keep_learnt(sl.learn(p))
    assert w._hs_cache == "cached" and not w.pill, "nothing changed: nothing kept or drawn"
    home.save({hs.K_NAME: "Den"})
    w._hs_keep_learnt(sl.learn(p))
    assert w._hs_paired().name == "Den" and w._hs_relay.paired.name == "Den"
    assert w._hs_cache is None and w.pill == ["Den"], "the pill over the picture names it so"
