"""Cast to this computer (core/cast_receiver.py, services/cast_receiver.py,
ui/mw_cast_rx.py): off by default, the home network alone, never a web
page, never an address of this computer or a file, the question asked
once and remembered for "always", a device's Pause and Stop reaching the
player only for its own cast."""
from __future__ import annotations

import http.client
import ipaddress

import pytest

from dopeiptv.core import backup, sync
from dopeiptv.core import cast_receiver as cr
from dopeiptv.core import home_net
from dopeiptv.services import cast_receiver as svc
from dopeiptv.ui import mw_cast_rx

ADDR = "http://192.168.1.5:8000/film.mp4"
PHONE = "192.168.1.20"
OTHER = "192.168.1.30"
AVT = "urn:schemas-upnp-org:service:AVTransport:1"


def soap(action: str, service: str = AVT, **args: str) -> bytes:
    inner = "".join(f"<{k}>{v}</{k}>" for k, v in args.items())
    return (f'<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">'
            f'<s:Body><u:{action} xmlns:u="{service}">{inner}</u:{action}></s:Body>'
            f"</s:Envelope>").encode()


class Seen:
    """What the renderer handed the window."""

    def __init__(self) -> None:
        self.plays: list[tuple[str, str, str]] = []
        self.commands: list[tuple[str, object]] = []

    def renderer(self, refusal=None) -> cr.Renderer:
        return cr.Renderer(lambda *a: self.plays.append(a),
                           lambda name, value: self.commands.append((name, value)),
                           refusal or (lambda uri: ""))


def playing(r: cr.Renderer, who: str = PHONE, uri: str = ADDR) -> None:
    r.control("AVTransport", "SetAVTransportURI", {"InstanceID": "0", "CurrentURI": uri}, who)
    r.control("AVTransport", "Play", {"InstanceID": "0", "Speed": "1"}, who)
    r.answered(who, uri, True)
    r.update(cr.Snapshot(playing=True, position=12, duration=60))


# -- the renderer --------------------------------------------------------------------

def test_play_asks_the_window_once_and_locks_meanwhile():
    seen = Seen()
    r = seen.renderer()
    r.control("AVTransport", "SetAVTransportURI", {"InstanceID": "0", "CurrentURI": ADDR},
              PHONE, "Phone")
    r.control("AVTransport", "Play", {"InstanceID": "0"}, PHONE)
    assert seen.plays == [(PHONE, "Phone", ADDR)]
    assert r.still_asking(PHONE, ADDR)
    for who, action, args in ((PHONE, "Play", {}), (OTHER, "SetAVTransportURI",
                                                     {"CurrentURI": ADDR})):
        with pytest.raises(cr.Fault) as e:
            r.control("AVTransport", action, {"InstanceID": "0", **args}, who)
        assert e.value.code == 705
    assert len(seen.plays) == 1
    state = r.control("AVTransport", "GetTransportInfo", {"InstanceID": "0"}, PHONE)
    assert state["CurrentTransportState"] == cr.TRANSITIONING
    # The device's Stop closes the question: nothing plays after it.
    r.control("AVTransport", "Stop", {"InstanceID": "0"}, PHONE)
    assert not r.still_asking(PHONE, ADDR)
    assert seen.commands == []


def test_play_needs_the_devices_own_address():
    seen = Seen()
    r = seen.renderer()
    r.control("AVTransport", "SetAVTransportURI", {"InstanceID": "0", "CurrentURI": ADDR}, PHONE)
    with pytest.raises(cr.Fault) as e:
        r.control("AVTransport", "Play", {"InstanceID": "0"}, OTHER)
    assert e.value.code == 701 and seen.plays == []


def test_stop_and_pause_reach_the_player_from_its_own_cast_only():
    seen = Seen()
    r = seen.renderer()
    playing(r)
    with pytest.raises(cr.Fault):
        r.control("AVTransport", "Pause", {"InstanceID": "0"}, OTHER)
    r.control("AVTransport", "Stop", {"InstanceID": "0"}, OTHER)    # nothing of its own
    assert seen.commands == []
    r.control("AVTransport", "Pause", {"InstanceID": "0"}, PHONE)
    r.control("AVTransport", "Seek", {"InstanceID": "0", "Unit": "REL_TIME",
                                      "Target": "0:01:30"}, PHONE)
    r.control("RenderingControl", "SetVolume", {"InstanceID": "0", "Channel": "Master",
                                                "DesiredVolume": "40"}, PHONE)
    r.control("RenderingControl", "SetMute", {"InstanceID": "0", "Channel": "Master",
                                              "DesiredMute": "1"}, PHONE)
    r.control("AVTransport", "Stop", {"InstanceID": "0"}, PHONE)
    assert seen.commands == [("pause", None), ("seek", 90.0), ("volume", 40), ("mute", True),
                             ("stop", None)]
    # Paused, Play resumes it without asking again.
    r.update(cr.Snapshot(playing=True, paused=True))
    r.control("AVTransport", "Play", {"InstanceID": "0"}, PHONE)
    assert seen.commands[-1] == ("play", None) and len(seen.plays) == 1


def test_a_stop_before_the_cast_is_seen_playing_reaches_the_player():
    seen = Seen()
    r = seen.renderer()
    r.control("AVTransport", "SetAVTransportURI", {"InstanceID": "0", "CurrentURI": ADDR}, PHONE)
    r.control("AVTransport", "Play", {"InstanceID": "0"}, PHONE)
    r.answered(PHONE, ADDR, True)       # let in; the window has not looked yet
    r.control("AVTransport", "Stop", {"InstanceID": "0"}, OTHER)
    assert seen.commands == []
    r.control("AVTransport", "Stop", {"InstanceID": "0"}, PHONE)
    assert seen.commands == [("stop", None)]


def test_another_devices_address_leaves_the_playing_ones_pause_and_play():
    seen = Seen()
    r = seen.renderer()
    playing(r)
    r.control("AVTransport", "Pause", {"InstanceID": "0"}, PHONE)
    r.update(cr.Snapshot(playing=True, paused=True))
    r.control("AVTransport", "SetAVTransportURI",
              {"InstanceID": "0", "CurrentURI": ADDR + "?2"}, OTHER)
    r.control("AVTransport", "Play", {"InstanceID": "0"}, PHONE)
    assert seen.commands[-1] == ("play", None) and len(seen.plays) == 1
    # The other's Play is still its own: the window is asked.
    r.control("AVTransport", "Play", {"InstanceID": "0"}, OTHER)
    assert seen.plays[-1] == (OTHER, "", ADDR + "?2")


def test_something_else_played_ends_the_cast():
    seen = Seen()
    r = seen.renderer()
    playing(r)
    r.update(cr.Snapshot(playing=False))
    assert not r.casting()
    with pytest.raises(cr.Fault):
        r.control("AVTransport", "Pause", {"InstanceID": "0"}, PHONE)
    assert seen.commands == []


def test_a_cast_that_never_starts_is_given_up():
    now = [0.0]
    r = cr.Renderer(lambda *a: None, lambda *a: None, lambda uri: "", clock=lambda: now[0])
    r.control("AVTransport", "SetAVTransportURI", {"InstanceID": "0", "CurrentURI": ADDR}, PHONE)
    r.control("AVTransport", "Play", {"InstanceID": "0"}, PHONE)
    r.answered(PHONE, ADDR, True)
    r.update(cr.Snapshot())
    assert r.casting()
    now[0] = cr.START_GRACE_S + 1
    r.update(cr.Snapshot())
    assert not r.casting()


def test_the_address_is_told_only_to_the_device_that_sent_it():
    r = Seen().renderer()
    playing(r)
    mine = r.control("AVTransport", "GetPositionInfo", {"InstanceID": "0"}, PHONE)
    theirs = r.control("AVTransport", "GetMediaInfo", {"InstanceID": "0"}, OTHER)
    assert mine["TrackURI"] == ADDR and mine["RelTime"] == "0:00:12"
    assert theirs["CurrentURI"] == "" and theirs["MediaDuration"] == "0:00:00"


def test_instance_and_unknown_actions_refused():
    r = Seen().renderer()
    for service, action, code in (("AVTransport", "Play", 718),
                                  ("RenderingControl", "GetVolume", 702)):
        with pytest.raises(cr.Fault) as e:
            r.control(service, action, {"InstanceID": "7"}, PHONE)
        assert e.value.code == code
    with pytest.raises(cr.Fault) as e:
        r.control("AVTransport", "X_Delete", {}, PHONE)
    assert e.value.code == 401


# -- what a device sends -------------------------------------------------------------

@pytest.mark.parametrize("uri", [
    "file:///etc/passwd", "http://127.0.0.1/a.mp4", "http://[::1]:8080/a.ts", "http://localhost/x",
    "http://0x7f.1/a", "http://169.254.169.254/latest/meta-data", "ytdl://x", "-i x",
    "lavfi:sine", "edl://a", "smb://nas/film.mkv", "http:///a.mp4", "",
    "https://www.youtube.com/watch?v=abc", "http://192.168.1.5/a\nb",
])
def test_addresses_refused(uri):
    assert cr.uri_refusal(uri, lambda host: ["192.168.1.5"])


def test_a_name_that_leads_here_refused():
    assert cr.uri_refusal("http://rebind.example/a.mp4", lambda host: ["127.0.0.1"])
    assert cr.uri_refusal("http://rebind.example/a.mp4", lambda host: ["169.254.1.1"])


@pytest.mark.parametrize("uri", [ADDR, "https://cdn.example.org/v/a.m3u8",
                                 "rtsp://192.168.1.9:554/live"])
def test_addresses_played(uri):
    assert cr.uri_refusal(uri, lambda host: ["192.168.1.5"]) == ""


def test_a_refused_address_is_never_set():
    seen = Seen()
    r = seen.renderer(refusal=lambda uri: "this computer")
    with pytest.raises(cr.Fault) as e:
        r.control("AVTransport", "SetAVTransportURI",
                  {"InstanceID": "0", "CurrentURI": "http://127.0.0.1/a"}, PHONE)
    assert e.value.code == 716 and r.uri == ""


def test_read_soap():
    action, args = cr.read_soap(soap("SetAVTransportURI", InstanceID="0", CurrentURI=ADDR,
                                     CurrentURIMetaData="&lt;DIDL-Lite/&gt;"),
                                f'"{AVT}#SetAVTransportURI"', "AVTransport")
    assert action == "SetAVTransportURI" and args["CurrentURI"] == ADDR
    assert args["CurrentURIMetaData"] == "<DIDL-Lite/>"
    for body, header, code in ((soap("Play"), f'"{AVT}#Stop"', 401),
                               (soap("Format"), "", 401),
                               (b"<a/>", "", 402),
                               (b'<!DOCTYPE a [<!ENTITY e "x">]><a>&e;</a>', "", 402),
                               (b"x" * (cr.BODY_MAX + 1), "", 402)):
        with pytest.raises(cr.Fault) as e:
            cr.read_soap(body, header, "AVTransport")
        assert e.value.code == code


def test_device_name_and_allowed_list():
    assert cr.device_name({"FriendlyName.DLNA.ORG": "Anna‮'s\x00 phone"}) == "Anna's phone"
    assert cr.device_name({"User-Agent": "Dalvik/2.1.0 (Linux; Android 13) BubbleUPnP/4"}) \
        == "BubbleUPnP"
    assert cr.device_name({}) == ""
    devices = [cr.Device(PHONE, "Phone"), cr.Device(OTHER, "")]
    assert cr.read_allowed(cr.allowed_text(devices)) == devices
    for junk in ("", "[", "{}", '[{"address": "8.8.8.8x"}]', "[1, null]", "9" * 5000):
        assert cr.read_allowed(junk) == []
    many = cr.allowed_text([cr.Device(f"10.0.0.{i}", "") for i in range(100)])
    assert len(cr.read_allowed(many)) == cr.ALLOWED_MAX


def test_descriptions_are_well_formed():
    import xml.etree.ElementTree as ET
    root = ET.fromstring(cr.description("dopeIPTV on <Kitchen>", "uuid:x"))
    ns = "{urn:schemas-upnp-org:device-1-0}"
    assert root.find(f"{ns}device/{ns}friendlyName").text == "dopeIPTV on <Kitchen>"
    for service in cr.SERVICES:
        ET.fromstring(cr.scpd(service))
    ET.fromstring(cr.answer("AVTransport", "GetTransportInfo", {}))
    ET.fromstring(cr.fault(716, "Resource not found"))


# -- the server: the home alone, never a web page -------------------------------------

class Local:
    def __init__(self, ok: bool) -> None:
        self.ok = ok

    def allows(self, address: str, own: str = "") -> bool:
        return self.ok


@pytest.fixture
def server():
    made = []

    def make(ok: bool = True):
        seen = Seen()
        rx = svc.CastReceiver(seen.renderer(), "uuid:test", "dopeIPTV on Test", local=Local(ok),
                              ssdp=False, ports=(0,))
        assert rx.start()
        made.append(rx)
        return rx, seen
    yield make
    for rx in made:
        rx.stop()


def ask(rx, method: str, path: str, body: bytes = b"", **headers: str):
    c = http.client.HTTPConnection("127.0.0.1", rx.port, timeout=5)
    try:
        c.request(method, path, body=body or None, headers=headers)
        r = c.getresponse()
        return r.status, r.read()
    finally:
        c.close()


def test_the_server_answers_the_home(server):
    rx, seen = server()
    status, body = ask(rx, "GET", "/description.xml")
    assert status == 200 and b"dopeIPTV on Test" in body and b"MediaRenderer:1" in body
    status, _ = ask(rx, "POST", "/ctl/AVTransport",
                    soap("SetAVTransportURI", InstanceID="0", CurrentURI=ADDR),
                    SOAPACTION=f'"{AVT}#SetAVTransportURI"', **{"Content-Type": "text/xml"})
    assert status == 200
    status, _ = ask(rx, "POST", "/ctl/AVTransport", soap("Play", InstanceID="0", Speed="1"),
                    SOAPACTION=f'"{AVT}#Play"')
    assert status == 200 and seen.plays == [("127.0.0.1", "", ADDR)]


def test_an_address_of_this_computer_or_a_file_never_set(server):
    rx, seen = server()
    rx.renderer._refusal = cr.uri_refusal
    for uri in ("file:///etc/passwd", "http://127.0.0.1:8080/a.mp4"):
        status, body = ask(rx, "POST", "/ctl/AVTransport",
                           soap("SetAVTransportURI", InstanceID="0", CurrentURI=uri),
                           SOAPACTION=f'"{AVT}#SetAVTransportURI"')
        assert status == 500 and b"<errorCode>716</errorCode>" in body
    assert rx.renderer.uri == "" and seen.plays == []


def test_a_device_outside_the_home_refused(server):
    rx, seen = server(ok=False)
    assert ask(rx, "GET", "/description.xml")[0] == 403
    status, _ = ask(rx, "POST", "/ctl/AVTransport",
                    soap("SetAVTransportURI", InstanceID="0", CurrentURI=ADDR))
    assert status == 403 and rx.renderer.uri == ""


def test_a_public_address_is_no_home():
    local = home_net.LocalNetworks(lambda: [ipaddress.ip_network("192.168.1.0/24")])
    assert local.allows(PHONE)
    assert not local.allows("8.8.8.8") and not local.allows("10.9.9.9")


@pytest.mark.parametrize("headers, code", [
    ({"Origin": "http://evil.example"}, 403),
    ({"Sec-Fetch-Site": "cross-site"}, 403),
    ({"Host": "evil.example"}, 421),
    ({"X-Forwarded-For": "8.8.8.8"}, 403),
])
def test_a_web_page_or_a_rebinding_refused(server, headers, code):
    rx, seen = server()
    status, _ = ask(rx, "POST", "/ctl/AVTransport",
                    soap("SetAVTransportURI", InstanceID="0", CurrentURI=ADDR),
                    SOAPACTION=f'"{AVT}#SetAVTransportURI"', **headers)
    assert status == code and rx.renderer.uri == ""


def test_a_body_too_large_refused(server):
    rx, _seen = server()
    status, _ = ask(rx, "POST", "/ctl/AVTransport", b"x" * (cr.BODY_MAX + 1))
    assert status == 413


# -- SSDP ------------------------------------------------------------------------------

class Sock:
    def __init__(self) -> None:
        self.sent: list[tuple[bytes, tuple]] = []

    def sendto(self, data: bytes, to: tuple) -> None:
        self.sent.append((data, to))


SEARCH = (b'M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: "ssdp:discover"\r\n'
          b"MX: 2\r\nST: urn:schemas-upnp-org:device:MediaRenderer:1\r\n\r\n")


def test_a_search_answered_only_at_home(monkeypatch):
    monkeypatch.setattr(svc.hdhr, "address_towards", lambda ip: "192.168.1.2")
    rx = svc.CastReceiver(Seen().renderer(), "uuid:test", "x", local=Local(True), ssdp=False)
    rx.port = 49182
    s = Sock()
    rx._one(s, SEARCH, PHONE, 50000)
    assert len(s.sent) == 1 and s.sent[0][1] == (PHONE, 50000)
    assert b"LOCATION: http://192.168.1.2:49182/description.xml" in s.sent[0][0]
    away = svc.CastReceiver(Seen().renderer(), "uuid:test", "x", local=Local(False), ssdp=False)
    s = Sock()
    away._one(s, SEARCH, "8.8.8.8", 50000)
    assert s.sent == []


def test_the_apps_own_search_unanswered(monkeypatch):
    from dopeiptv.providers import dlna
    monkeypatch.setattr(svc.hdhr, "address_towards", lambda ip: ip)
    rx = svc.CastReceiver(Seen().renderer(), "uuid:test", "x", local=Local(True), ssdp=False)
    s = Sock()
    rx._one(s, SEARCH.replace(b"\r\n\r\n", f"\r\nUSER-AGENT: {dlna.UA}\r\n\r\n".encode()),
            "192.168.1.2", 50000)
    assert s.sent == []


def test_read_msearch():
    assert cr.read_msearch(SEARCH) == ("urn:schemas-upnp-org:device:MediaRenderer:1", "")
    assert cr.read_msearch(SEARCH.replace(b"ssdp:discover", b"x")) is None
    assert cr.read_msearch(b"NOTIFY * HTTP/1.1\r\n\r\n") is None
    assert cr.targets("ssdp:all", "uuid:x")[0][0] == "upnp:rootdevice"
    assert cr.targets("urn:schemas-upnp-org:device:MediaServer:1", "uuid:x") == []


# -- the window ------------------------------------------------------------------------

class Settings:
    def __init__(self) -> None:
        self.d: dict[str, object] = {}

    def value(self, key, default=None):
        return self.d.get(key, default)

    def setValue(self, key, value):  # noqa: N802 - Qt's
        self.d[key] = value

    def remove(self, key):
        self.d.pop(key, None)


class Window(mw_cast_rx._CastRxMixin):
    def __init__(self, answers=()) -> None:
        self.settings = Settings()
        self.answers = list(answers)
        self.asked: list[str] = []
        self.kids = self.locked = False
        self.media: list[tuple] = []
        self.commands: list[dict] = []
        self._playing_key = None
        self.active = False
        self.player = None

    def _choice_dialog(self, title, message, options, dont_ask_setting=None, until=None,
                       stay=None):
        self.asked.append(message)
        return self.answers.pop(0)

    def _profile_kids(self):
        return self.kids

    def _profile_locked(self):
        return self.locked

    def _come_forward(self):
        pass

    def _media_active(self):
        return self.active

    def _remote_media(self, name, arg=None):
        self.media.append((name, arg))

    def handle_command(self, cmd):
        self.commands.append(dict(cmd, remote=self._remote_asks))


def test_off_by_default():
    w = Window()
    assert not w._cast_rx_on()
    w._cast_rx_apply()
    assert w._cast_rx is None


def test_asked_once_then_remembered_for_always():
    w = Window(answers=[2])
    r = Seen().renderer()
    assert w._cast_rx_let_in(r, PHONE, "Phone", ADDR)
    assert len(w.asked) == 1 and "Phone" in w.asked[0] and PHONE in w.asked[0]
    assert w._cast_rx_let_in(r, PHONE, "Phone", ADDR)
    assert len(w.asked) == 1
    # Another device, or the same name at another address, is asked about.
    w.answers = [0, None, 1]
    assert not w._cast_rx_let_in(r, OTHER, "Phone", ADDR)
    assert not w._cast_rx_let_in(r, OTHER, "Phone", ADDR)
    assert w._cast_rx_let_in(r, OTHER, "Phone", ADDR)
    assert len(w.asked) == 4
    assert cr.read_allowed(w.settings.value(mw_cast_rx.ALLOWED_KEY)) == [cr.Device(PHONE, "Phone")]


def test_a_kids_profile_plays_nothing_sent():
    w = Window(answers=[2])
    w.kids = True
    assert not w._cast_rx_let_in(Seen().renderer(), PHONE, "Phone", ADDR)
    assert w.asked == []


def test_an_answer_plays_as_a_remote_address(monkeypatch):
    w = Window(answers=[1])
    seen = Seen()
    r = seen.renderer()

    class Rx:
        renderer = r
    w._cast_rx = Rx()
    r.control("AVTransport", "SetAVTransportURI", {"InstanceID": "0", "CurrentURI": ADDR}, PHONE)
    r.control("AVTransport", "Play", {"InstanceID": "0"}, PHONE)
    w._cast_rx_decide(PHONE, "Phone", ADDR)
    assert w.commands == [{"play": ADDR, "remote": True}]
    assert r.casting() and not r.still_asking(PHONE, ADDR)
    # A question the device stopped meanwhile plays nothing.
    w2 = Window(answers=[1])
    w2._cast_rx = Rx()
    w2._cast_rx_decide(OTHER, "", ADDR)
    assert w2.commands == []


def test_a_devices_commands_only_while_its_cast_plays():
    w = Window()
    w._cast_rx_command("stop", None)
    assert w.media == []
    w._cast_rx_now, w._playing_key, w.active = ADDR, ADDR, True
    w._cast_rx_command("pause", None)
    w._cast_rx_command("stop", None)
    w._cast_rx_command("volume", 40)
    assert w.media == [("pause", None), ("stop", None), ("volume", 0.4)]
    w._playing_key = "another"
    w._cast_rx_command("stop", None)
    assert len(w.media) == 3


def test_the_name_never_this_computers():
    import socket
    w = Window()
    name = w._cast_rx_friendly()
    assert name.startswith("dopeIPTV on Computer ") and socket.gethostname() not in name[12:]
    w.settings.setValue(mw_cast_rx.NAME_KEY, "Living room\x00" + "x" * 80)
    assert w._cast_rx_friendly() == "dopeIPTV on Living room" + "x" * (cr.NAME_MAX - 11)


def test_never_synced_or_backed_up():
    for key in (mw_cast_rx.ON_KEY, mw_cast_rx.NAME_KEY, mw_cast_rx.ALLOWED_KEY,
                mw_cast_rx.UUID_KEY):
        assert not sync.syncable(key)
        assert key in backup._LEFT_OUT
