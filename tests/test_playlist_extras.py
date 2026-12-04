"""What a playlist says about a channel beyond its name and address
(core/playlist_extras.py) and where the app keeps and uses it
(core/stream_extras.py, the M3U client, the guide's shift, the player's
headers and keys, diagnostics, server mode, a cast)."""
from __future__ import annotations

import base64
import json

import pytest

from dopeiptv.core import playlist_extras as px
from dopeiptv.core import stream_extras as se
from dopeiptv.providers.client import M3UClient

KID1 = "0123456789abcdef0123456789abcdef"
KEY1 = "fedcba9876543210fedcba9876543210"
KID2 = "11112222333344445555666677778888"
KEY2 = "99990000aaaabbbbccccddddeeeeffff"


def b64(hexstr: str) -> str:
    return base64.urlsafe_b64encode(bytes.fromhex(hexstr)).decode().rstrip("=")


@pytest.fixture(autouse=True)
def _clean():
    se.clear()
    se.set_hide_protected(False)
    yield
    se.clear()
    se.set_hide_protected(False)


def built(*lines: str, address: str = "") -> tuple[px.Extras | None, str]:
    p = px.Pending()
    for line in lines:
        assert p.line(line) or line.startswith("#EXTINF")
    got = p.address(address) if address else ""
    return p.build(), got


# -- the playlist's lines --------------------------------------------------------

def test_vlcopt_headers():
    e, _ = built("#EXTVLCOPT:http-user-agent=Mozilla/5.0 X",
                 "#EXTVLCOPT:http-referrer=https://site.example/",
                 "#EXTVLCOPT:http-origin=https://site.example",
                 "#EXTVLCOPT:network-caching=1000")
    assert e is not None
    assert e.user_agent == "Mozilla/5.0 X"
    assert e.referrer == "https://site.example/"
    assert dict(e.headers) == {"Origin": "https://site.example"}
    assert e.http and not e.encrypted


def test_kodi_headers_after_a_pipe_and_in_kodiprop():
    e, address = built(
        "#KODIPROP:inputstream.adaptive.stream_headers=X-Token=a%26b&Referer=https%3A%2F%2Fr.example%2F",
        address="https://s.example/live.mpd|User-Agent=Kodi%2F21&Cookie=c%3D1")
    assert address == "https://s.example/live.mpd"
    assert e is not None
    assert e.user_agent == "Kodi/21"
    assert e.referrer == "https://r.example/"
    assert dict(e.headers) == {"X-Token": "a&b", "Cookie": "c=1"}


def test_an_address_with_a_pipe_that_is_no_header_list_stays_whole():
    p = px.Pending()
    assert p.address("http://s.example/a|b") == "http://s.example/a|b"
    assert p.build() is None


def test_exthttp_json_headers():
    e, _ = built('#EXTHTTP:{"cookie":"sid=1","User-Agent":"UA/2","n":5}')
    assert e is not None and e.user_agent == "UA/2"
    assert dict(e.headers) == {"cookie": "sid=1"}


@pytest.mark.parametrize("name,value", [
    ("Host", "evil.example"), ("Content-Length", "5"), ("Range", "bytes=0-"),
    ("Transfer-Encoding", "chunked"), ("Proxy-Authorization", "x"),
    ("Bad Name", "x"), ("X-A", "a\r\nInjected: 1"), ("X-A", "a\nb"), ("X-A", "日本"),
    ("X-A", "v" * (px.VALUE_MAX + 1)), ("", "x"), ("X-A", ""),
])
def test_headers_a_playlist_may_not_set(name, value):
    assert px.clean_header(name, value) is None


def test_at_most_headers_max():
    pairs = "&".join(f"X-{i}=v" for i in range(px.HEADERS_MAX * 3))
    assert len(px.header_pairs(pairs)) == px.HEADERS_MAX


def test_clearkey_pairs_in_hex_base64url_and_uuid():
    uuid = f"{KID1[:8]}-{KID1[8:12]}-{KID1[12:16]}-{KID1[16:20]}-{KID1[20:]}"
    got = px.key_pairs(f"{KID1}:{KEY1},{b64(KID2)}:{b64(KEY2)}")
    assert got == [(KID1, KEY1), (KID2, KEY2)]
    assert px.key_pairs(f"{uuid}:{KEY1.upper()}") == [(KID1, KEY1)]
    assert px.key_pairs(KEY1) == [("", KEY1)]
    assert px.key_pairs("nothex:alsonot, 1234") == []


def test_clearkey_json_key_set_and_map():
    keyset = json.dumps({"keys": [{"kty": "oct", "kid": b64(KID1), "k": b64(KEY1)}]})
    assert px.key_pairs(keyset) == [(KID1, KEY1)]
    assert px.key_pairs(json.dumps({KID1: KEY1, KID2: KEY2})) == [(KID1, KEY1), (KID2, KEY2)]
    assert px.key_pairs('{"keys": "nope"}') == []
    assert px.key_pairs("[" * 5000) == []


def test_license_type_and_key():
    e, _ = built("#KODIPROP:inputstream.adaptive.license_type=clearkey",
                 f"#KODIPROP:inputstream.adaptive.license_key={KID1}:{KEY1}")
    assert e is not None and e.clearkey and e.keys == ((KID1, KEY1),) and not e.protected
    assert e.encrypted


def test_license_server_with_headers():
    e, _ = built("#KODIPROP:inputstream.adaptive.license_type=org.w3.clearkey",
                 "#KODIPROP:inputstream.adaptive.license_key=https://lic.example/ck|X-Auth=t0k&a=b|R{SSM}|")
    assert e is not None and e.clearkey and not e.keys
    assert e.license_url == "https://lic.example/ck"
    assert dict(e.license_headers) == {"X-Auth": "t0k", "a": "b"}


def test_drm_legacy_and_drm_json():
    e, _ = built(f"#KODIPROP:inputstream.adaptive.drm_legacy=org.w3.clearkey|{KID1}:{KEY1}")
    assert e is not None and e.keys == ((KID1, KEY1),)
    drm = {"com.widevine.alpha": {"license": {"server_url": "https://wv.example"}},
           "org.w3.clearkey": {"license": {"keyids": {KID2: KEY2}}}}
    e, _ = built("#KODIPROP:inputstream.adaptive.drm=" + json.dumps(drm))
    # ClearKey is taken where it is offered beside another DRM.
    assert e is not None and e.clearkey and e.keys == ((KID2, KEY2),) and not e.protected


@pytest.mark.parametrize("system,name", [
    ("com.widevine.alpha", "Widevine"), ("widevine", "Widevine"),
    ("com.microsoft.playready", "PlayReady"), ("com.apple.fps", "FairPlay"),
    ("com.huawei.wiseplay", "WisePlay"), ("org.example.unknown", "DRM"),
])
def test_another_drm_is_protected(system, name):
    e, _ = built(f"#KODIPROP:inputstream.adaptive.license_type={system}",
                 "#KODIPROP:inputstream.adaptive.license_key=https://lic.example/x")
    assert e is not None and e.protected == name
    assert not e.clearkey and not e.keys and not e.license_url


def test_build_starts_the_next_channel_afresh():
    p = px.Pending()
    p.line("#EXTVLCOPT:http-user-agent=A")
    assert p.build() is not None
    assert p.build() is None


def test_secrets_are_the_keys_and_opening_headers():
    e = px.Extras(headers=(("Cookie", "sid=9"), ("X-Plain", "v")), keys=((KID1, KEY1),),
                  license_url="https://lic.example/a?t=1", license_headers=(("Authorization", "B x"),))
    got = e.secrets()
    assert KEY1 in got and "sid=9" in got and "B x" in got and "https://lic.example/a?t=1" in got
    assert "v" not in got


# -- the M3U client ----------------------------------------------------------------

PLAYLIST = f"""#EXTM3U url-tvg="http://g.example/a.xml,http://g.example/b.xml" tvg-shift="+1"
#EXTGRP:Sport
#EXTINF:-1 tvg-id="s1" tvg-chno="101",Sport One
#EXTVLCOPT:http-user-agent=UA-ONE
http://s.example/1.ts
#EXTINF:-1 tvg-id="s2" group-title="News" tvg-shift="-2",News Two
http://s.example/2.ts|Referer=https://ref.example/
#EXTINF:-1 tvg-id="s3",Sport Three
#KODIPROP:inputstream.adaptive.license_type=com.widevine.alpha
#KODIPROP:inputstream.adaptive.license_key=https://wv.example/lic
https://s.example/3.mpd
#EXTINF:-1 tvg-id="s4",Sport Four
#KODIPROP:inputstream.adaptive.license_type=clearkey
#KODIPROP:inputstream.adaptive.license_key={KID1}:{KEY1}
https://s.example/4.mpd
"""


def parsed(text: str = PLAYLIST, stable: bool = False) -> M3UClient:
    c = M3UClient("http://list.example/x.m3u", stable=stable)
    c._parse(text)
    c._loaded = True
    return c


def test_client_numbers_groups_shift_and_guides():
    c = parsed()
    rows = {r["name"]: r for r in c.live_streams()}
    assert rows["Sport One"]["num"] == 101
    assert rows["News Two"]["num"] == 2
    # #EXTGRP holds for the channels after it that name no group.
    assert rows["Sport One"]["category_name"] == "Sport"
    assert rows["News Two"]["category_name"] == "News"
    assert rows["Sport Three"]["category_name"] == "Sport"
    # #EXTM3U's tvg-shift for every channel without its own (seconds).
    assert rows["Sport One"]["tvg_shift"] == 3600
    assert rows["News Two"]["tvg_shift"] == -7200
    assert c.epg_url.split() == ["http://g.example/a.xml", "http://g.example/b.xml"]


def test_client_flags_on_rows_never_secrets():
    c = parsed()
    rows = {r["name"]: r for r in c.live_streams()}
    assert rows["Sport Three"]["drm"] == "Widevine"
    assert rows["Sport Four"]["clearkey"] == 1
    for r in rows.values():
        text = json.dumps(r)
        assert KEY1 not in text and "UA-ONE" not in text and "wv.example" not in text


def test_client_extras_by_address_and_id():
    c = parsed()
    rows = {r["name"]: r for r in c.live_streams()}
    one = se.of(c.live_url(rows["Sport One"]["stream_id"]))
    assert one is not None and one.user_agent == "UA-ONE"
    two_url = c.live_url(rows["News Two"]["stream_id"])
    assert two_url == "http://s.example/2.ts"            # the headers off the address
    assert se.of(two_url).referrer == "https://ref.example/"
    four = c.stream_extras(rows["Sport Four"]["stream_id"])
    assert four is not None and four.keys == ((KID1, KEY1),)


def test_reading_the_list_again_forgets_the_old_extras():
    c = parsed()
    assert se.of("http://s.example/1.ts") is not None
    c._parse("#EXTM3U\n#EXTINF:-1,Plain\nhttp://s.example/1.ts\n")
    assert se.of("http://s.example/1.ts") is None


def test_hiding_protected_channels_needs_no_new_read():
    c = parsed()
    assert any(r.get("drm") for r in c.live_streams())
    se.set_hide_protected(True)
    assert not any(r.get("drm") for r in c.live_streams())
    assert len(c.live_streams()) == 3
    se.set_hide_protected(False)
    assert len(c.live_streams()) == 4


def test_a_group_of_protected_channels_alone_goes_with_them():
    c = parsed("#EXTM3U\n#EXTINF:-1 group-title=\"Locked\",L\n"
               "#KODIPROP:inputstream.adaptive.license_type=widevine\nhttp://s.example/l.mpd\n"
               "#EXTINF:-1 group-title=\"Open\",O\nhttp://s.example/o.ts\n")
    se.set_hide_protected(True)
    assert [g["category_id"] for g in c.live_categories()] == ["Open"]


def test_a_key_server_the_app_may_not_reach_is_dropped():
    c = M3UClient("http://list.example/x.m3u")
    c._parse("#EXTM3U\n#EXTINF:-1,K\n#KODIPROP:inputstream.adaptive.license_type=clearkey\n"
             "#KODIPROP:inputstream.adaptive.license_key=http://127.0.0.1:9/lic\n"
             "https://s.example/k.mpd\n")
    e = se.of("https://s.example/k.mpd")
    assert e is not None and e.clearkey and not e.license_url


def test_place_ids_still_play_with_stable_ids():
    c = parsed(stable=True)
    rows = c.live_streams()
    assert all(r["stream_id"] >= 1000 for r in rows)
    assert c.live_url(1) == "http://s.example/1.ts"      # an id by place, of before


def test_shift_bounds():
    assert M3UClient._shift_of("1.5") == 5400
    assert M3UClient._shift_of("+0.1") is None          # under a quarter hour
    assert M3UClient._shift_of("25") is None
    assert M3UClient._shift_of("nan") is None
    assert M3UClient._shift_of("1e9") is None
    assert M3UClient._shift_of("-24") == -86400


# -- the guide's shift ---------------------------------------------------------------

def test_guide_shift_moves_a_channels_programmes():
    from array import array

    from dopeiptv.providers.epg import shift_of, shifted
    sched = (array("q", [100, 200]), array("q", [200, 300]), ["A", "B"], ["", ""])
    out = shifted(sched, 3600)
    assert list(out[0]) == [3700, 3800] and list(out[1]) == [3800, 3900]
    assert out[2] is sched[2]
    assert list(sched[0]) == [100, 200]                  # the guide's own untouched
    assert shifted(sched, 3600) is out                   # read again, not copied
    assert shifted(sched, 0) is sched
    assert shifted(None, 60) is None
    assert shift_of({"tvg_shift": 900}) == 900
    assert shift_of({"tvg_shift": "x"}) == 0
    assert shift_of({"tvg_shift": 10 ** 9}) == 0
    assert shift_of({}) == 0


# -- the player's side -----------------------------------------------------------------

def test_merged_the_persons_headers_win():
    got = se.merged({"referer": "mine", "X-A": "1"}, {"Referer": "theirs", "X-B": "2"})
    assert {k.lower(): v for k, v in got.items()} == {"referer": "mine", "x-a": "1", "x-b": "2"}


def test_nerd_stream_options_precedence(monkeypatch):
    from dopeiptv.core import nerd
    n = nerd.Nerd.__new__(nerd.Nerd)
    monkeypatch.setattr(n, "headers", lambda source=None: {"Referer": "mine"}, raising=False)
    monkeypatch.setattr(n, "own_user_agent", lambda source=None: "", raising=False)
    monkeypatch.setattr(n, "player_route", lambda *a, **k: ("", False), raising=False)
    e = px.Extras(user_agent="Theirs/1", referrer="https://theirs/", headers=(("X-T", "1"),))
    opts = n.stream_options({}, "http://s/1", extras=e)
    assert opts["user-agent"] == "Theirs/1"
    assert opts["referrer"] == "mine"
    assert "X-T: 1" in opts["http-header-fields"]
    monkeypatch.setattr(n, "own_user_agent", lambda source=None: "Mine/2", raising=False)
    assert n.stream_options({}, "http://s/1", extras=e)["user-agent"] == "Mine/2"
    assert n.stream_options({}, "http://s/1")["user-agent"] == "Mine/2"


@pytest.mark.parametrize("version,many", [
    ("8.1", True), ("n8.1.2", True), ("9.0.3", True), ("N-120000-gabc", True),
    ("git-2026-01-01", True), ("8.0", False), ("7.1.1", False), ("n6.1", False),
    ("", False), (None, False), ("weird", False),
])
def test_takes_many(version, many):
    assert se.takes_many(version) is many


def test_lavf_keys():
    two = ((KID1, KEY1), (KID2, KEY2))
    got = se.lavf_keys(two, True)
    assert got["cenc_decryption_keys"] == f"{KID1}={KEY1}:{KID2}={KEY2}"
    assert got["decryption_keys"] == got["cenc_decryption_keys"]
    assert "cenc_decryption_key" not in got
    # An FFmpeg before 8.1 takes one default key: the first.
    assert se.lavf_keys(two, False) == {"cenc_decryption_key": KEY1, "decryption_key": KEY1}
    assert se.lavf_keys((("", KEY2),), True)["cenc_decryption_key"] == KEY2
    assert se.lavf_keys((), True) == {}


class FakeMpv(dict):
    def __getitem__(self, k):
        return self.get(k, "" if k != "demuxer-lavf-o" else {})


def test_apply_keys_sets_and_takes_the_last_streams_out():
    m = FakeMpv({"ffmpeg-version": "8.1", "demuxer-lavf-o": {"probesize": "1"}})
    assert se.apply_keys(m, ((KID1, KEY1),)) is True
    assert m["demuxer-lavf-o"]["probesize"] == "1"
    assert m["demuxer-lavf-o"]["cenc_decryption_keys"] == f"{KID1}={KEY1}"
    assert se.apply_keys(m, ()) is False
    assert m["demuxer-lavf-o"] == {"probesize": "1"}
    # Nothing written when there were none and are none.
    m2 = FakeMpv({"ffmpeg-version": "8.1"})
    assert se.apply_keys(m2, ()) is False
    assert "demuxer-lavf-o" not in dict.keys(m2)


def test_skips_buffer():
    assert se.skips_buffer("https://s.example/live.mpd?x=1")
    se.note("https://s.example/e.ts", px.Extras(clearkey=True))
    assert se.skips_buffer("https://s.example/e.ts")
    assert not se.skips_buffer("https://s.example/plain.ts")


def test_first_use_registers_the_secrets(monkeypatch):
    seen: list = []
    monkeypatch.setattr(se, "register_secrets", lambda *v: seen.extend(v))
    se.note("http://s/k", px.Extras(keys=((KID1, KEY1),), clearkey=True))
    se.of("http://s/k")
    assert seen == []
    se.of("http://s/k", use=True)
    assert KEY1 in seen
    seen.clear()
    se.of("http://s/k", use=True)
    assert seen == []


def test_note_is_bounded(monkeypatch):
    monkeypatch.setattr(se, "MAX_ADDRESSES", 3)
    for i in range(10):
        se.note(f"http://s/{i}", px.Extras(user_agent="x"))
    assert sum(se.of(f"http://s/{i}") is not None for i in range(10)) == 3


# -- a ClearKey key server ---------------------------------------------------------------

MPD = f"""<?xml version="1.0"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" xmlns:cenc="urn:mpeg:cenc:2013">
 <Period><AdaptationSet>
  <ContentProtection schemeIdUri="urn:mpeg:dash:mp4protection:2011" value="cenc"
    cenc:default_KID="{KID1[:8]}-{KID1[8:12]}-{KID1[12:16]}-{KID1[16:20]}-{KID1[20:]}"/>
 </AdaptationSet></Period></MPD>""".encode()


class Resp:
    def __init__(self, body: bytes, code: int = 200):
        self.body, self.status_code = body, code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)

    def iter_content(self, n):
        for i in range(0, len(self.body), n):
            yield self.body[i:i + n]


class FakeHttp:
    def __init__(self, answer: bytes):
        self.answer = answer
        self.calls: list = []

    def get(self, url, headers=None, **_k):
        self.calls.append(("GET", url, dict(headers or {})))
        return Resp(MPD)

    def post(self, url, json=None, headers=None, **_k):
        self.calls.append(("POST", url, json, dict(headers or {})))
        return Resp(self.answer)


def test_manifest_kids():
    assert se.manifest_kids(MPD) == [KID1]
    assert se.manifest_kids(b"<!DOCTYPE x [<!ENTITY e 'x'>]><MPD/>") == []
    assert se.manifest_kids(b"not xml") == []


def test_fetch_license():
    e = px.Extras(clearkey=True, license_url="https://lic.example/ck",
                  license_headers=(("X-Auth", "t"),), user_agent="UA")
    se.note("https://s.example/4.mpd", e)
    answer = json.dumps({"keys": [{"kty": "oct", "kid": b64(KID1), "k": b64(KEY1)}]}).encode()
    http = FakeHttp(answer)
    assert se.needs_license("https://s.example/4.mpd")
    keys = se.fetch_license("https://s.example/4.mpd", http=http, person={"user-agent": "Mine"})
    assert keys == ((KID1, KEY1),)
    get, post = http.calls
    assert {k.lower(): v for k, v in get[2].items()}["user-agent"] == "Mine"
    assert post[1] == "https://lic.example/ck"
    assert post[2] == {"kids": [b64(KID1)], "type": "temporary"}
    assert post[3]["X-Auth"] == "t"
    # Kept for the next play and the recording.
    assert se.keys_for("https://s.example/4.mpd") == keys
    assert not se.needs_license("https://s.example/4.mpd")


def test_fetch_license_gives_nothing_for_a_bad_answer():
    se.note("https://s.example/5.mpd", px.Extras(clearkey=True, license_url="https://lic.example/ck"))
    for body in (b"{}", b"[[[[", b"x" * (se.ANSWER_MAX + 10)):
        assert se.fetch_license("https://s.example/5.mpd", http=FakeHttp(body)) == ()


def test_missing_kids():
    assert se.missing_kids(((KID1, KEY1),), [KID1, KID2]) == [KID2]
    assert se.missing_kids((("", KEY1),), [KID1, KID2]) == []


# -- diagnostics ------------------------------------------------------------------------------

def test_body_reason_names_the_drm():
    from dopeiptv.i18n import tr
    from dopeiptv.providers import diagnostics as d
    wv = (b'<MPD><ContentProtection schemeIdUri="urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed"/>'
          b'</MPD>')
    assert d.body_reason("https://s/x.mpd", wv) == tr("diag_protected", drm="Widevine")
    hls = b'#EXTM3U\n#EXT-X-KEY:METHOD=SAMPLE-AES,URI="skd://x",KEYFORMAT="com.apple.streamingkeydelivery"\n'
    assert d.body_reason("https://s/x.m3u8", hls) == tr("diag_protected", drm="FairPlay")
    assert d.body_reason("https://s/x.mpd", MPD) == tr("diag_no_key")
    se.note("https://s/k.mpd", px.Extras(clearkey=True, keys=((KID2, KEY2),)))
    assert d.body_reason("https://s/k.mpd", MPD) == tr("diag_key_mismatch")
    se.note("https://s/ok.mpd", px.Extras(clearkey=True, keys=((KID1, KEY1),)))
    assert d.body_reason("https://s/ok.mpd", MPD) is None
    assert d.body_reason("https://s/x", b"<html>hello</html>") is None


def test_body_reason_scrambled_transport_stream():
    from dopeiptv.i18n import tr
    from dopeiptv.providers import diagnostics as d
    pkt = bytes([0x47, 0x01, 0x00, 0x10 | 0xC0]) + b"\x00" * 184   # scrambled payload
    assert d.body_reason("http://s/x.ts", pkt * 50) == tr("diag_scrambled_stream")
    clear = bytes([0x47, 0x01, 0x00, 0x10]) + b"\x00" * 184
    assert d.body_reason("http://s/x.ts", clear * 50) is None


# -- server mode and a cast ---------------------------------------------------------------------

def test_server_mode_leaves_encrypted_channels_out():
    from dopeiptv.services.share import kept_out
    row = {"name": "x", "category_id": "1", "stream_id": 5}
    assert not kept_out(row, {}, set(), set())
    assert kept_out({**row, "drm": "Widevine"}, {}, set(), set())
    assert kept_out({**row, "clearkey": 1}, {}, set(), set(), adult=True)


# -- a recording -----------------------------------------------------------------------------

@pytest.fixture
def recorder(tmp_path, monkeypatch):
    from PyQt6.QtCore import QSettings

    from dopeiptv.core import media_check, net_bridge, recording
    # The recorder's ffmpeg here is the fake below: it reads every format.
    monkeypatch.setattr(media_check, "ffmpeg_reads", lambda _exe, _name: True)
    s = QSettings("dopeIPTV-test", "recextras")
    s.clear()
    s.setValue("recordings_dir", str(tmp_path))
    rm = recording.RecordingManager(s)
    seen: list = []
    lists: dict = {}

    class FakeProc:
        stdin = None

        def __init__(self, cmd, **_kw):
            seen.append(cmd)

        def poll(self):
            return None

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    def private(text, prefix, suffix):
        path = str(tmp_path / f"{prefix}{len(lists)}{suffix}")
        lists[path] = text
        return path

    monkeypatch.setattr(recording.subprocess, "Popen", FakeProc)
    monkeypatch.setattr(recording, "private_file", private)
    monkeypatch.setattr(recording, "ffmpeg_major", lambda _exe: 7)
    monkeypatch.setattr(recording.RecordingManager, "recorder",
                        staticmethod(lambda: ("ffmpeg", "/usr/bin/ffmpeg")))
    monkeypatch.setattr(net_bridge, "_bridges", type(net_bridge._bridges)())
    # The app's ffmpeg as one that decrypts (core/decrypt_here.py) - never run.
    from dopeiptv.core import decrypt_here
    monkeypatch.setattr(decrypt_here, "ffmpeg", lambda: "/usr/bin/ffmpeg")
    monkeypatch.setattr(decrypt_here, "version_of", lambda _exe: "7.1")
    from dopeiptv.core import player_exec
    monkeypatch.setattr(player_exec, "private_file", private)
    yield rm, seen, lists
    for b in list(net_bridge._bridges.values()):
        b.close()


def _job(url: str) -> dict:
    import time
    return {"id": "a", "url": url, "title": "T", "stop": None, "status": "scheduled",
            "start": time.time()}


def test_a_clearkey_hls_recording_keeps_its_keys_out_of_the_command_line(recorder):
    # An HLS channel the recorder reads itself: the app's private list with
    # the alias through the bridge and the keys for each segment's reader.
    from dopeiptv.core.player_exec import BRIDGED_PROTOCOLS
    rm, seen, lists = recorder
    url = "https://h.invalid/live/u/p/4.m3u8"
    se.note(url, px.Extras(clearkey=True, keys=((KID1, KEY1),), headers=(("X-Token", "s3cr3t"),)))
    j = _job(url)
    rm.jobs = [j]
    rm._spawn(j)
    assert seen, j.get("error")
    cmd = seen[-1]
    text = " ".join(cmd)
    assert KEY1 not in text and KID1 not in text and "s3cr3t" not in text
    assert "h.invalid" not in text and "/u/p/" not in text
    listed = cmd[cmd.index("-i") + 1]
    assert cmd[cmd.index("-protocol_whitelist") + 1] == "file," + BRIDGED_PROTOCOLS
    body = lists[listed]
    assert KEY1 in body and "seg_format_options" in body and "decryption_key" in body
    assert "h.invalid" not in body                      # the alias, never the address
    rm._let_go(j)


def _fake_feed(monkeypatch) -> list:
    """The recorder's Feed as a stand-in that starts nothing: the addresses
    it was made for."""
    from dopeiptv.core import recording
    fed: list = []

    class FakeFeed:
        alive = False
        classic = False

        def __init__(self, _proc, address, *_a, **_kw):
            fed.append(address)

        def start(self):
            pass

        def stop(self):
            pass
    monkeypatch.setattr(recording, "Feed", FakeFeed)
    return fed


def test_a_clearkey_dash_recording_takes_the_decrypted_feed(recorder, monkeypatch):
    # A DASH channel the app decrypts: the recorder reads the app's own
    # decrypted MPEG-TS on its input - no key, no address, no network for it.
    rm, seen, _lists = recorder
    fed = _fake_feed(monkeypatch)
    url = "https://h.invalid/live/u/p/4.mpd"
    se.note(url, px.Extras(clearkey=True, keys=((KID1, KEY1),)))
    j = _job(url)
    rm.jobs = [j]
    rm._spawn(j)
    assert seen and fed == [url], j.get("error")
    cmd = seen[-1]
    assert cmd[cmd.index("-i") + 1] == "pipe:0"
    assert cmd[cmd.index("-protocol_whitelist") + 1] == "pipe"
    assert KEY1 not in " ".join(cmd)
    rm._stop_proc(j)
    rm._let_go(j)


@pytest.mark.parametrize("extras,why", [
    (px.Extras(protected="Widevine"), "PROTECTED"),
    (px.Extras(clearkey=True), "NO_KEY"),
])
def test_a_recording_that_cannot_be_decrypted_is_not_started(recorder, extras, why):
    from dopeiptv.core import recording
    rm, seen, _lists = recorder
    url = "https://h.invalid/x.mpd"
    se.note(url, extras)
    j = _job(url)
    rm.jobs = [j]
    rm._spawn(j)
    assert not seen
    assert j["status"] == "failed" and j["error"] == getattr(recording, why)


def test_keys_need_ffmpeg_5(recorder, monkeypatch):
    from dopeiptv.core import decrypt_here, recording
    rm, seen, _lists = recorder
    monkeypatch.setattr(recording, "ffmpeg_major", lambda _exe: 4)
    monkeypatch.setattr(decrypt_here, "version_of", lambda _exe: "4.4.2")
    url = "https://h.invalid/y.mpd"
    se.note(url, px.Extras(clearkey=True, keys=((KID1, KEY1),)))
    j = _job(url)
    rm.jobs = [j]
    rm._spawn(j)
    assert not seen and j["error"] == recording.KEYS_NEED_FFMPEG
    # A git build says no version: new enough.
    monkeypatch.setattr(recording, "ffmpeg_major", lambda _exe: None)
    monkeypatch.setattr(decrypt_here, "version_of", lambda _exe: "N-118000-gabcdef")
    _fake_feed(monkeypatch)                 # decrypted by the app: over its feed
    j = _job(url)
    rm.jobs = [j]
    rm._spawn(j)
    assert seen
    rm._let_go(j)
