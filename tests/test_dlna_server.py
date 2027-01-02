"""Server mode's shared folders as a DLNA media server
(services/server_dlna.py): off by default; only the devices let use the
tuner without its token, never a web page, a name not the home's or a
request through WireGuard's door; only the shared folders - never a link
out of one, nor a path outside; Browse paged; a file whole or by range; a
SOAP request with a DTD refused; SSDP answered only to a device let in and
NOTIFY only to those; its settings this computer's alone; a picture beside
what has one - behind the same door, by an id, small, kept within bounds,
never from outside a folder, through a link or the internet."""
from __future__ import annotations

import dataclasses
import os
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from http.client import IncompleteRead
from types import SimpleNamespace

import pytest

from dopeiptv.core import backup, sync
from dopeiptv.core.recording import RecordingManager
from dopeiptv.services import home_server as hs
from dopeiptv.services import server_dlna as sd
from tests.test_server_api import OPENER, FakeSettings
from tests.test_server_xtream_lib import _cut_short, _shared
from tests import test_server_xtream_vod as base

xt = base.xt
UDN = "0f1e2d3c-4b5a-4978-8a6b-5c4d3e2f1a0b"
NS = {"d": "urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/",
      "dc": "http://purl.org/dc/elements/1.1/", "upnp": "urn:schemas-upnp-org:metadata-1-0/upnp/"}


def _door(home, mode=hs.OPEN_DEVICES, hosts=("127.0.0.1",), on=True):
    home.refresh(dataclasses.replace(home.config, dlna=on, dlna_uuid=UDN if on else "",
                                     open=mode, open_hosts=tuple(hosts)))


def _ask(home, path, method="GET", headers=None, data=None):
    req = urllib.request.Request(f"http://127.0.0.1:{home.port}{path}", data=data,
                                 headers=headers or {}, method=method)
    try:
        r = OPENER.open(req, timeout=10)
        return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def _soap(home, action, args, service=sd.CDS, headers=None, body=None):
    inner = "".join(f"<{k}>{v}</{k}>" for k, v in args.items())
    body = body or (f'<?xml version="1.0"?><s:Envelope xmlns:s="{sd._SOAP_NS}"><s:Body>'
                    f'<u:{action} xmlns:u="{service}">{inner}</u:{action}></s:Body>'
                    "</s:Envelope>").encode()
    short = "cds" if service == sd.CDS else "cms"
    return _ask(home, f"/dlna/control/{short}", "POST",
                {"Content-Type": 'text/xml; charset="utf-8"',
                 "SOAPACTION": f'"{service}#{action}"', **(headers or {})}, body)


def _browse(home, oid, flag="BrowseDirectChildren", first=0, count=0):
    status, _h, data = _soap(home, "Browse", {"ObjectID": oid, "BrowseFlag": flag, "Filter": "*",
                                              "StartingIndex": first, "RequestedCount": count,
                                              "SortCriteria": ""})
    assert status == 200, data
    root = ET.fromstring(data)
    out = {_local(e.tag): e.text or "" for e in root.iter()}
    didl = ET.fromstring(out["Result"])
    return didl, int(out["NumberReturned"]), int(out["TotalMatches"])


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _titles(didl):
    return [e.find("dc:title", NS).text for e in didl]


def _child(home, oid, title):
    didl, _n, _t = _browse(home, oid)
    return next(e.get("id") for e in didl if e.find("dc:title", NS).text == title)


def test_off_by_default_and_this_computer_s_alone(xt):
    assert hs.Config().dlna is False and hs.Config().dlna_uuid == ""
    settings = FakeSettings()
    cfg = hs.read_config(settings)
    assert cfg.dlna is False and sd.K_UUID not in settings.values, "no id made while it is off"
    settings.values[sd.K_DLNA] = "true"
    cfg = hs.read_config(settings)
    assert cfg.dlna and sd._UUID.match(cfg.dlna_uuid)
    assert hs.read_config(settings).dlna_uuid == cfg.dlna_uuid, "made once, kept"
    for key in sd.KEYS:
        assert not sync.syncable(key) and backup.left_out(key)
    home, _api, *_rest = xt
    assert home.config.dlna is False
    _door(home, on=False)
    assert _ask(home, "/dlna/description.xml")[0] == 404, "nothing while it is off"


def test_the_description_names_the_server_and_its_services(xt):
    home, *_rest = xt
    _door(home)
    status, headers, data = _ask(home, "/dlna/description.xml")
    assert status == 200 and headers["Content-Type"].startswith("text/xml")
    root = ET.fromstring(data)
    dev = {_local(e.tag): e.text for e in root.iter()}
    assert dev["deviceType"] == sd.DEVICE and dev["friendlyName"] == home.name
    assert dev["UDN"] == f"uuid:{UDN}"
    types = [e.text for e in root.iter() if _local(e.tag) == "serviceType"]
    assert types == [sd.CDS, sd.CMS]
    for path in ("/dlna/cds.xml", "/dlna/cms.xml"):
        status, _h, scpd = _ask(home, path)
        assert status == 200 and ET.fromstring(scpd) is not None
    status, _h, data = _soap(home, "GetProtocolInfo", {}, service=sd.CMS)
    assert status == 200 and b"http-get:*:video/mp4:*" in data


def test_browse_lists_the_shared_folders_and_pages(xt, tmp_path):
    home, api, *_rest = xt
    _shared(api, tmp_path)
    _door(home)
    didl, n, total = _browse(home, "0")
    assert _titles(didl) == ["media", "kids"] and n == total == 2, \
        "every shared folder - a DLNA client has no profile"
    media = didl[0].get("id")
    didl, _n, _t = _browse(home, media)
    assert _titles(didl) == ["Movies", "Series", "Other videos"]
    films, _n, _t = _browse(home, _child(home, media, "Movies"))
    assert _titles(films) == ["Heat"], "never the link out of the folder"
    res = films[0].find("d:res", NS)
    assert res.get("protocolInfo").startswith("http-get:*:video/x-matroska:DLNA.ORG_OP=01")
    assert res.get("size") == "4000" and "/dlna/media/l_" in res.text
    assert str(tmp_path) not in res.text and "Heat.1995" not in res.text, "nothing of a path"
    rock = _child(home, _child(home, media, "Series"), "30 Rock")
    eps, n, total = _browse(home, rock)
    assert _titles(eps) == ["S1 E1 · Pilot", "S1 E2 · The Aftermath"] and total == 2
    page, n, total = _browse(home, rock, first=1, count=1)
    assert _titles(page) == ["S1 E2 · The Aftermath"] and (n, total) == (1, 2)
    page, n, total = _browse(home, rock, first=5, count=1)
    assert len(page) == 0 and (n, total) == (0, 2)
    meta, n, total = _browse(home, "0", flag="BrowseMetadata")
    assert meta[0].get("id") == "0" and meta[0].get("childCount") == "2" and n == total == 1
    status, _h, data = _soap(home, "Browse", {"ObjectID": "nope", "BrowseFlag": "BrowseMetadata",
                                              "StartingIndex": 0, "RequestedCount": 0})
    assert status == 500 and b"<errorCode>701</errorCode>" in data
    status, _h, data = _soap(home, "Browse", {"ObjectID": "0", "BrowseFlag": "BrowseDirectChildren",
                                              "StartingIndex": "-1", "RequestedCount": "1e9"})
    assert status == 500 and b"<errorCode>402</errorCode>" in data, "numbers range-checked"


def test_a_file_whole_or_by_range_and_never_from_outside(xt, tmp_path):
    home, api, *_rest = xt
    media, _kids = _shared(api, tmp_path)
    _door(home)
    heat = _browse(home, _child(home, _child(home, "0", "media"), "Movies"))[0][0]
    path = "/" + heat.find("d:res", NS).text.split("/", 3)[3]
    status, headers, body = _ask(home, path)
    assert status == 200 and body == b"H" * 4000
    assert headers["transferMode.dlna.org"] == "Streaming"
    assert headers["contentFeatures.dlna.org"] == sd.FLAGS
    status, headers, body = _ask(home, path, headers={"Range": "bytes=10-19"})
    assert status == 206 and body == b"H" * 10 and headers["Content-Range"] == "bytes 10-19/4000"
    assert _ask(home, path, headers={"Range": "bytes=9000-"})[0] == 416
    assert _ask(home, path, method="HEAD")[0] == 200
    for wrong in ("/dlna/media/l_" + "0" * 20 + ".mkv", "/dlna/media/..%2f..%2fetc%2fpasswd",
                  "/dlna/media/../../etc/passwd", "/dlna/" + str(tmp_path)):
        assert _ask(home, wrong)[0] == 404, wrong
    # The film made a link out of its folder after the walk: not followed.
    film = media / "Films" / "Heat (1995)" / "Heat.1995.1080p.BluRay.mkv"
    os.replace(film, tmp_path / "moved.mkv")
    os.symlink(tmp_path / "Private.2020.mkv", film)
    assert _ask(home, path)[0] == 404


def test_only_a_device_let_in(xt, tmp_path):
    home, api, *_rest = xt
    _shared(api, tmp_path)
    _door(home, hs.OPEN_OFF, ())
    assert _ask(home, "/dlna/description.xml")[0] == 403, "nobody let in: nobody answered"
    assert _browse_status(home) == 403
    _door(home, hs.OPEN_DEVICES, ("192.168.1.50",))
    assert _ask(home, "/dlna/description.xml")[0] == 403, "another device let in, not this one"
    _door(home, hs.OPEN_DEVICES, ("127.0.0.1",))
    assert _ask(home, "/dlna/description.xml")[0] == 200


def _browse_status(home):
    return _soap(home, "Browse", {"ObjectID": "0", "BrowseFlag": "BrowseMetadata",
                                  "StartingIndex": 0, "RequestedCount": 0})[0]


def test_never_a_web_page_a_name_not_the_home_s_or_a_device_away(xt):
    home, *_rest = xt
    _door(home)
    for headers in ({"Origin": "http://attacker.example"}, {"Sec-Fetch-Site": "cross-site"}):
        assert _ask(home, "/dlna/description.xml", headers=headers)[0] == 403
        assert _soap(home, "Browse", {"ObjectID": "0"}, headers=headers)[0] == 403
    assert _ask(home, "/dlna/description.xml", headers={"Host": "attacker.example"})[0] == 403
    said: list = []
    away = SimpleNamespace(headers={"Host": "127.0.0.1"}, server=SimpleNamespace(tunnel=True),
                           connection=None, _text=lambda *a: said.append(a[0]))
    home.dlna.handle(away, "GET", "/dlna/description.xml", "127.0.0.1")
    assert said == [403], "WireGuard's door is never the home network"


def test_a_soap_request_is_read_safely():
    good = (f'<s:Envelope xmlns:s="{sd._SOAP_NS}"><s:Body><u:Browse xmlns:u="{sd.CDS}">'
            "<ObjectID>0</ObjectID></u:Browse></s:Body></s:Envelope>").encode()
    assert sd.read_soap(good) == (sd.CDS, "Browse", {"ObjectID": "0"})
    dtd = (b'<?xml version="1.0"?><!DOCTYPE s [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;">]>'
           + good.replace(b"<ObjectID>0", b"<ObjectID>&b;"))
    assert sd.read_soap(dtd) is None, "no DTD, no entity"
    assert sd.read_soap(b"x" * (sd.SOAP_MAX + 1)) is None
    assert sd.read_soap(b"<a/>") is None and sd.read_soap(b"") is None


def test_a_soap_request_with_a_dtd_is_refused_by_the_server(xt):
    home, *_rest = xt
    _door(home)
    body = (f'<?xml version="1.0"?><!DOCTYPE s [<!ENTITY a "aaaa">]><s:Envelope '
            f'xmlns:s="{sd._SOAP_NS}"><s:Body><u:Browse xmlns:u="{sd.CDS}"><ObjectID>&a;'
            "</ObjectID></u:Browse></s:Body></s:Envelope>").encode()
    status, _h, data = _soap(home, "Browse", {}, body=body)
    assert status == 500 and b"<errorCode>401</errorCode>" in data
    big = b"<a>" + b"x" * sd.SOAP_MAX + b"</a>"
    assert _soap(home, "Browse", {}, body=big)[0] == 413


class _Sock:
    def __init__(self):
        self.sent: list = []

    def sendto(self, data, where):
        self.sent.append((data, where))

    def setsockopt(self, *_a):
        pass


SEARCH = (b'M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: "ssdp:discover"\r\n'
          b"MX: 2\r\nST: urn:schemas-upnp-org:device:MediaServer:1\r\n\r\n")


def test_ssdp_answers_only_a_device_let_in(xt):
    home, *_rest = xt
    _door(home, hs.OPEN_DEVICES, ("127.0.0.1",))
    s = _Sock()
    home.dlna._datagram(s, SEARCH, "127.0.0.1", 50000)
    assert len(s.sent) == 1 and s.sent[0][1] == ("127.0.0.1", 50000)
    answer = s.sent[0][0].decode()
    assert f"ST: {sd.DEVICE}" in answer and f"USN: uuid:{UDN}::{sd.DEVICE}" in answer
    assert f":{home.port}/dlna/description.xml" in answer
    s = _Sock()
    home.dlna._datagram(s, SEARCH.replace(sd.DEVICE.encode(), b"ssdp:all"), "127.0.0.1", 1900)
    assert len(s.sent) == 5
    for who, port in (("192.168.1.50", 50000), ("127.0.0.1", 19)):
        s = _Sock()
        home.dlna._datagram(s, SEARCH, who, port)
        assert not s.sent, "not let in, or a service's port"
    _door(home, hs.OPEN_OFF, ())
    s = _Sock()
    home.dlna._datagram(s, SEARCH, "127.0.0.1", 50000)
    assert not s.sent, "nobody let in: nobody answered"
    assert home.dlna.targets() == [], "and nobody told"
    _door(home, hs.OPEN_DEVICES, ("192.168.1.50", "fd00::5"))
    assert [t[0] for t in home.dlna.targets()] == ["192.168.1.50"], "the devices listed alone"


def test_notify_goes_only_where_the_door_lets(xt, monkeypatch):
    home, *_rest = xt
    _door(home, hs.OPEN_HOME, ())
    monkeypatch.setattr(sd.Dlna, "_homes", lambda self: ["192.168.1.10"])
    assert home.dlna.targets() == [(sd.GROUP, "192.168.1.10")], "the group on a home interface"
    s = _Sock()
    home.dlna._sock = s
    try:
        home.dlna._notify(alive=True)
        assert len(s.sent) == 5 and all(w == (sd.GROUP, sd.SSDP_PORT) for _d, w in s.sent)
        assert b"NTS: ssdp:alive" in s.sent[0][0] and b"LOCATION: http://192.168.1.10:" in s.sent[0][0]
    finally:
        home.dlna._sock = None


def test_an_m_search_is_read_within_its_bounds():
    assert sd.read_search(SEARCH) == sd.DEVICE
    assert sd.read_search(SEARCH.replace(b'"ssdp:discover"', b"nope")) is None
    assert sd.read_search(b"NOTIFY * HTTP/1.1\r\n\r\n") is None
    assert sd.read_search(SEARCH + b"X: y\r\n" * 40) is None
    assert sd.read_search(b"M" * (sd.DATAGRAM_MAX + 1)) is None


@pytest.fixture(scope="module")
def app():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_its_switch_asks_first_and_says_who_it_answers(app, monkeypatch, tmp_path):
    from dopeiptv.ui import message_box, set_library
    from tests.test_home_run import _card, _ini
    settings = _ini(tmp_path, **{hs.K_ON: "true", hs.K_ON_MOVED: "true", hs.K_OPEN: hs.OPEN_OFF})
    from dopeiptv import i18n
    i18n.set_language("en")
    assert set_library.dlna_text(settings).endswith(i18n.tr("srv_dlna_off"))
    settings.setValue(hs.K_OPEN, hs.OPEN_DEVICES)
    settings.setValue(hs.K_OPEN_HOSTS, "192.168.1.50")
    assert "192.168.1.50" in set_library.dlna_text(settings)
    _page, commit, _l, shell = _card(settings)
    lib = commit.library
    asked: list = []
    monkeypatch.setattr(message_box, "confirm", lambda *a, **k: asked.append(k) or False)
    wrote: dict = {}

    def put(k, v):
        wrote[k] = v
        settings.setValue(k, v)
    lib.dlna.setChecked(True)
    assert asked and asked[0].get("default_yes") is False and not lib.dlna.isChecked()
    lib(put)
    assert sd.K_DLNA not in wrote
    monkeypatch.setattr(message_box, "confirm", lambda *a, **k: True)
    lib.dlna.setChecked(True)
    lib(put)
    assert wrote[sd.K_DLNA] == "true" and sd.is_on(settings)
    shell.close()


# -- pictures beside what has one ------------------------------------------------------------

DLNA_NS = "urn:schemas-dlna-org:metadata-1-0/"


def _png(width, height):
    from PyQt6.QtCore import QBuffer, QIODevice
    from PyQt6.QtGui import QColor, QImage
    img = QImage(width, height, QImage.Format.Format_RGB32)
    img.fill(QColor(200, 30, 30))
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data().data())


def _arts(e):
    return [(a.get(f"{{{DLNA_NS}}}profileID"), a.text) for a in e.findall("upnp:albumArtURI", NS)]


def _art_path(url):
    return "/" + url.split("/", 3)[3]


def _pictured(home, api, tmp_path):
    """The shared folders with a large poster beside the film, the show's
    own picture and one episode's own."""
    from tests.test_server_library import _walked
    media, _kids = _shared(api, tmp_path)
    (media / "Films" / "Heat (1995)" / "poster.png").write_bytes(_png(400, 600))
    show = media / "Shows" / "30 Rock"
    (show / "poster.png").write_bytes(_png(300, 450))
    (show / "Season 1" / "30.Rock.S01E02.The.Aftermath-thumb.jpg").write_bytes(_png(640, 360))
    _walked(api, lambda snap: any(s.picture for s in snap.series.values())
            and any(e.picture for s in snap.series.values() for e in s.episodes))
    _door(home)
    return media


def test_a_picture_is_named_only_beside_what_has_one(xt, tmp_path):
    home, api, *_rest = xt
    _pictured(home, api, tmp_path)
    top, _n, _t = _browse(home, "0")
    assert all(not _arts(e) for e in top), "a shared folder has none"
    media = _child(home, "0", "media")
    parts, _n, _t = _browse(home, media)
    assert all(not _arts(e) for e in parts), "nor Movies, Series, Other videos"
    heat = _browse(home, _child(home, media, "Movies"))[0][0]
    arts = _arts(heat)
    assert [p for p, _u in arts] == ["JPEG_TN", "JPEG_SM"], "the thumbnail first"
    for (_p, url), size in zip(arts, ("tn", "sm"), strict=True):
        assert sd._ART.match(_art_path(url)) and f"/dlna/art/{size}/{heat.get('id')}.jpg" in url
        assert str(tmp_path) not in url and "poster" not in url, "nothing of a path"
    videos, _n, _t = _browse(home, _child(home, media, "Other videos"))
    assert len(videos) and all(not _arts(e) for e in videos), "nothing without a picture"
    series, _n, _t = _browse(home, _child(home, media, "Series"))
    rock = next(e for e in series if e.find("dc:title", NS).text == "30 Rock")
    assert f"/dlna/art/tn/{rock.get('id')}.jpg" in _arts(rock)[0][1]
    eps, _n, _t = _browse(home, rock.get("id"))
    pilot, aftermath = eps
    assert f"/dlna/art/tn/{rock.get('id')}.jpg" in _arts(pilot)[0][1], "the series' own"
    assert f"/dlna/art/tn/{aftermath.get('id')}.jpg" in _arts(aftermath)[0][1], "its own"
    status, _h, data = _soap(home, "GetProtocolInfo", {}, service=sd.CMS)
    assert b"http-get:*:image/jpeg:DLNA.ORG_PN=JPEG_TN" in data


def test_a_picture_is_a_small_jpeg_made_once(xt, tmp_path, monkeypatch):
    from dopeiptv.core import picture_files
    from dopeiptv.services import server_lineup
    home, api, *_rest = xt
    _pictured(home, api, tmp_path)
    heat = _browse(home, _child(home, _child(home, "0", "media"), "Movies"))[0][0]
    (_tn, small), (_sm, large) = _arts(heat)
    made: list = []
    real = server_lineup.to_picture
    monkeypatch.setattr(server_lineup, "to_picture", lambda *a: made.append(a[1]) or real(*a))
    status, headers, body = _ask(home, _art_path(small))
    assert status == 200 and headers["Content-Type"] == "image/jpeg" and body[:3] == b"\xff\xd8\xff"
    assert picture_files.picture_size(body)[1] == 160 and max(picture_files.picture_size(body)) <= 160
    assert headers["contentFeatures.dlna.org"].startswith("DLNA.ORG_PN=JPEG_TN;")
    assert headers["transferMode.dlna.org"] == "Interactive"
    status, headers, body = _ask(home, _art_path(large), headers={"transferMode.dlna.org": "Background"})
    assert status == 200 and picture_files.picture_size(body) == (320, 480), "within 640 x 480"
    assert headers["contentFeatures.dlna.org"].startswith("DLNA.ORG_PN=JPEG_SM;")
    assert headers["transferMode.dlna.org"] == "Background"
    n = len(made)
    status, headers, again = _ask(home, _art_path(large))
    assert again == body and len(made) == n, "kept, not made again"
    assert _ask(home, _art_path(large), headers={"If-None-Match": headers["ETag"]})[0] == 304
    status, headers, empty = _ask(home, _art_path(large), method="HEAD")
    assert status == 200 and not empty and headers["Content-Length"] == str(len(body))
    assert _ask(home, _art_path(large), method="POST", data=b"")[0] == 404


def test_a_picture_only_behind_the_media_s_door(xt, tmp_path):
    home, api, *_rest = xt
    _pictured(home, api, tmp_path)
    heat = _browse(home, _child(home, _child(home, "0", "media"), "Movies"))[0][0]
    path = _art_path(_arts(heat)[0][1])
    media = _art_path(heat.find("d:res", NS).text)
    assert _ask(home, path)[0] == 200
    for headers in ({"Origin": "http://attacker.example"}, {"Sec-Fetch-Site": "cross-site"},
                    {"Host": "attacker.example"}):
        assert _ask(home, path, headers=headers)[0] == _ask(home, media, headers=headers)[0] == 403
    _door(home, hs.OPEN_DEVICES, ("192.168.1.50",))
    assert _ask(home, path)[0] == _ask(home, media)[0] == 403, "another device let in"
    _door(home, hs.OPEN_OFF, ())
    assert _ask(home, path)[0] == _ask(home, media)[0] == 403, "nobody let in"
    _door(home, on=False)
    assert _ask(home, path)[0] == _ask(home, media)[0] == 404, "DLNA off"
    said: list = []
    away = SimpleNamespace(headers={"Host": "127.0.0.1"}, server=SimpleNamespace(tunnel=True),
                           connection=None, _text=lambda *a: said.append(a[0]))
    _door(home)
    home.dlna.handle(away, "GET", path, "127.0.0.1")
    assert said == [403], "never through WireGuard's door"
    home.dlna.rate = sd.RateLimiter(rate=0.001, burst=1.0)
    assert _ask(home, path)[0] == 200 and _ask(home, path)[0] == 429, "paced with the rest"


def test_a_picture_never_from_outside_its_folder_nor_through_a_link(xt, tmp_path):
    home, api, *_rest = xt
    media = _pictured(home, api, tmp_path)
    heat = _browse(home, _child(home, _child(home, "0", "media"), "Movies"))[0][0]
    path = _art_path(_arts(heat)[0][1])
    for wrong in ("/dlna/art/tn/l_" + "0" * 20 + ".jpg", "/dlna/art/tn/../../etc/passwd",
                  "/dlna/art/xl/" + heat.get("id") + ".jpg", "/dlna/art/tn/" + heat.get("id"),
                  "/dlna/art/tn/" + urllib.parse.quote(str(media / "Films" / "Heat (1995)" / "poster.png")),
                  "/dlna/art/tn/%2e%2e%2fposter.png"):
        assert _ask(home, wrong)[0] == 404, wrong
    outside = tmp_path / "Private.png"
    outside.write_bytes(_png(50, 50))
    poster = media / "Films" / "Heat (1995)" / "poster.png"
    poster.unlink()
    os.symlink(outside, poster)
    assert _ask(home, path)[0] == 404, "a picture swapped for a link: not followed"
    snap = api.library.snapshot()
    film = next(it for it in snap.films if it.title == "Heat")
    film.picture = str(outside)
    home.dlna._art.clear()
    assert _ask(home, path)[0] == 404, "a picture outside the shared folder: never read"


def test_the_pictures_kept_are_bounded(xt, monkeypatch):
    home, *_rest = xt
    dlna = home.dlna
    monkeypatch.setattr(sd, "ART_KEPT", 5)
    monkeypatch.setattr(sd, "ART_BYTES", 1000)
    with dlna._art_lock:
        for n in range(20):
            dlna._keep((f"l_{n:020x}", "p", "tn"), b"x" * 100)
    assert len(dlna._art) == 5 and dlna._art_bytes == 500
    assert next(reversed(dlna._art))[0] == f"l_{19:020x}", "the newest kept"
    with dlna._art_lock:
        dlna._keep(("l_big", "p", "sm"), b"y" * 900)
    assert dlna._art_bytes <= 1000 and ("l_big", "p", "sm") in dlna._art
    assert dlna._art_bytes == sum(len(v) for v in dlna._art.values())


def test_a_song_s_cover_from_its_folder_or_inside_it_never_online(xt, tmp_path, monkeypatch):
    from dopeiptv.core import audiotags
    from dopeiptv.core.picture_files import picture_size
    from dopeiptv.services import server_art
    from dopeiptv.services import server_library as sl
    from tests.test_server_library import _share, _walked
    home, api, *_rest = xt
    folder = tmp_path / "Record"
    folder.mkdir()
    for i, name in enumerate(("One", "Two", "Three"), 1):
        (folder / f"0{i} {name}.flac").write_bytes(b"fLaC" + bytes([i]) * 128)
    (folder / "cover.png").write_bytes(_png(500, 500))
    monkeypatch.setattr(audiotags, "probe", lambda path, want_cover=False: audiotags.Probe(
        {"album": "Record", "artist": "A", "title": os.path.basename(path)[3:-5],
         "track": os.path.basename(path)[:2]}))
    online: list = []
    monkeypatch.setattr(server_art.Artwork, "album", lambda *a: online.append(a) or b"\xff\xd8\xff")
    api.store.settings.values[sl.K_MUSIC] = "true"
    _share(api.store.settings, (folder, False))
    _walked(api, lambda s: s.music is not None and len(s.music.files) == 3
            and all(it.picture for it in s.music.files.values()))
    _door(home)
    music = _child(home, _child(home, "0", "Record"), "Music")
    albums, _n, _t = _browse(home, music)
    album = albums[0]
    songs, _n, _t = _browse(home, album.get("id"))
    assert [e.find("dc:title", NS).text for e in songs] == ["One", "Two", "Three"]
    assert all(_arts(e) for e in songs) and _arts(album)[0] == _arts(songs[0])[0], \
        "an album its first song's"
    status, headers, body = _ask(home, _art_path(_arts(songs[0])[0][1]))
    assert status == 200 and max(picture_size(body)) == 160
    # No picture in the folder: the one inside the song, else none - never online.
    (folder / "cover.png").unlink()
    _walked(api, lambda s: s.music is not None and len(s.music.files) == 3
            and not any(it.picture for it in s.music.files.values()))
    inside = {"02 Two.flac"}
    monkeypatch.setattr(audiotags, "read_tags", lambda path, want_cover=False: (
        {}, _png(90, 90) if os.path.basename(path) in inside else None))
    songs, _n, _t = _browse(home, album.get("id"))
    one, two, _three = songs
    assert _ask(home, _art_path(_arts(two)[0][1]))[0] == 200
    assert _ask(home, _art_path(_arts(one)[0][1]))[0] == 404
    assert not online, "nothing looked up online for a TV"
    one = _browse(home, album.get("id"))[0][0]
    assert not _arts(one), "a song found to have none no longer named"
    # A song swapped for a link: its inside never read.
    target = tmp_path / "Hidden.flac"
    target.write_bytes(b"private")
    two_path = folder / "02 Two.flac"
    two_path.unlink()
    os.symlink(target, two_path)
    home.dlna._art.clear()
    read: list = []
    monkeypatch.setattr(audiotags, "read_tags", lambda path, want_cover=False: read.append(path) or ({}, None))
    assert _ask(home, _art_path(_arts(two)[0][1]))[0] == 404 and not read


def test_a_recording_hidden_while_a_tv_plays_it_ends_and_is_not_played_anew(xt, tmp_path, monkeypatch):
    home, api, *_rest = xt
    media, _kids = _shared(api, tmp_path)
    _door(home)
    heat = _browse(home, _child(home, _child(home, "0", "media"), "Movies"))[0][0]
    at = "/" + heat.find("d:res", NS).text.split("/", 3)[3]
    film = str(media / "Films" / "Heat (1995)" / "Heat.1995.1080p.BluRay.mkv")
    keep = RecordingManager.__new__(RecordingManager)
    sent = _cut_short(monkeypatch, lambda: keep.set_hidden(film, True))     # no walk has seen it
    with pytest.raises(IncompleteRead):
        _ask(home, at)
    assert sent == [1024]
    assert _ask(home, at)[0] == 404
    keep.set_hidden(film, False)
    assert _ask(home, at)[0] == 200
