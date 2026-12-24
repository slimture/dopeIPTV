"""Schedules Direct (providers/schedules_direct.py): signed in with the
password's SHA-1 alone, a token once, only what changed asked again (md5s
first), nothing within FRESH_S, an offline service or a refused account
said; their answers read as from outside; the guide written as XMLTV the
guide machinery reads, beside a source's own (XmltvGuide's extra); the
login kept as a secret is kept (never in a backup without a password,
never synced, never sent to dopeiptv.org)."""
from __future__ import annotations

import gzip
import json
import time

import pytest

from dopeiptv.core import genres
from dopeiptv.providers import epg, epg_meta
from dopeiptv.providers import schedules_direct as sd
from tests import fuzz_util as fz

PW = "secret password"
HASH = sd.password_hash(PW)
NOW = 1_800_000_000.0           # 2027-01-15


class FakeSd:
    """Their API, as their documentation describes it."""

    def __init__(self):
        self.md5 = {"10001": "aaa", "10002": "bbb"}
        self.lineup_modified = "2026-01-01T00:00:00Z"
        self.online = True
        self.refuse = False
        self.asked: list[tuple[str, object]] = []

    def __call__(self, asked):
        path = asked.path.replace("/20141201", "")
        body = json.loads(asked.body) if asked.body else None
        self.asked.append((path, body))
        assert asked.url.startswith("https://json.schedulesdirect.org/20141201/")
        assert PW not in asked.body.decode("utf-8", "replace") if asked.body else True
        if path == "/token":
            if self.refuse or body != {"username": "me", "password": HASH}:
                return 403, json.dumps({"code": 4003, "message": "Invalid user"})
            return json.dumps({"code": 0, "token": "tok123456789"})
        assert asked.headers.get("token") == "tok123456789"
        if path == "/status":
            return json.dumps({"code": 0, "account": {"expires": "2027-06-01T00:00:00Z"},
                               "lineups": [{"lineup": "USA-NY-X", "modified": self.lineup_modified}],
                               "systemStatus": [{"status": "Online" if self.online else "Offline"}]})
        if path == "/lineups/USA-NY-X":
            return json.dumps({"map": [{"stationID": "10001", "channel": "7"}],
                               "stations": [{"stationID": "10001", "name": "WABC", "callsign": "WABC",
                                             "affiliate": "ABC"},
                                            {"stationID": "10002", "name": "ESPN", "callsign": "ESPN"},
                                            {"stationID": "bad id!", "name": "x"}]})
        if path == "/schedules/md5":
            return json.dumps({row["stationID"]: {d: {"code": 0, "md5": self.md5[row["stationID"]]}
                                                  for d in row["date"]} for row in body})
        if path == "/schedules":
            out = []
            for row in body:
                for d in row["date"]:
                    start = d + "T18:00:00Z"
                    pid = "SH0001" if row["stationID"] == "10002" else "EP0002"
                    out.append({"stationID": row["stationID"],
                                "metadata": {"startDate": d, "md5": self.md5[row["stationID"]]},
                                "programs": [{"programID": pid, "airDateTime": start, "duration": 3600,
                                              "md5": "p" + pid, "new": pid == "SH0001"}]})
            return json.dumps(out)
        if path == "/programs":
            progs = {"SH0001": {"programID": "SH0001", "md5": "pSH0001",
                                "titles": [{"title120": "Monday Night Football"}],
                                "genres": ["Football"], "showType": "Sports event",
                                "descriptions": {"description1000": [{"description": "<b>Big</b> & game"}]}},
                     "EP0002": {"programID": "EP0002", "md5": "pEP0002",
                                "titles": [{"title120": "The Show"}], "episodeTitle150": "Pilot",
                                "metadata": [{"Gracenote": {"season": 2, "episode": 5}}],
                                "originalAirDate": "2020-01-01", "showType": "Series"}}
            return json.dumps([progs[p] for p in body if p in progs] + [{"programID": "X", "code": 6001}])
        return 404, "{}"


@pytest.fixture(autouse=True)
def _no_tokens():
    sd._TOKENS.clear()
    sd._FAILED.clear()
    yield
    sd._TOKENS.clear()
    sd._FAILED.clear()


def _guide(tmp_path, fake, clock=lambda: NOW):
    return sd.SdGuide("me", HASH, folder=tmp_path, clock=clock,
                      client=sd.SdClient("me", HASH, clock=clock))


def test_the_hash_is_their_sha1():
    import hashlib
    assert HASH == hashlib.sha1(PW.encode()).hexdigest()
    assert sd.is_hash(HASH) and not sd.is_hash(PW)
    with pytest.raises(sd.SdLoginError):
        sd.SdClient("me", PW)                   # never the password itself


def test_a_whole_read_then_only_what_changed(tmp_path):
    fake = FakeSd()
    with fz.FakeNet(fake):
        data = _guide(tmp_path, fake).xmltv()
    paths = [p for p, _b in fake.asked]
    assert paths.count("/token") == 1
    assert paths[:3] == ["/token", "/status", "/lineups/USA-NY-X"]
    progs_asked = [b for p, b in fake.asked if p == "/programs"]
    assert sorted(sum(progs_asked, [])) == ["EP0002", "SH0001"]
    # The guide as the guide machinery reads it.
    by_id, by_name, meta = epg.parse_xmltv_full(data, 7)
    football = sd.channel_id("10002").lower()
    assert football in by_id and by_name["espn"] == football
    assert by_name["7wabc"] == sd.channel_id("10001").lower()
    titles = by_id[football][2]
    assert "Monday Night Football" in titles and by_id[football][3][0] == "Big & game"
    facts = epg_meta.entry_fields(meta[football][0])
    assert genres.genre_of_entry(facts) == genres.SPORT and facts.get("new")
    show = epg_meta.entry_fields(meta[sd.channel_id("10001").lower()][0])
    assert (show["season"], show["episode"]) == (2, 5) and show.get("repeat")
    assert (tmp_path / "cache.json.gz").exists()

    # Within FRESH_S: nothing asked at all.
    fake.asked.clear()
    with fz.FakeNet(fake):
        assert _guide(tmp_path, fake, lambda: NOW + 3600).xmltv() == data
    assert fake.asked == []

    # A day on: one station changed - only its days and nothing else.
    fake.md5["10002"] = "ccc"
    with fz.FakeNet(fake):
        _guide(tmp_path, fake, lambda: NOW + sd.FRESH_S + 1).xmltv()
    paths = [p for p, _b in fake.asked]
    assert "/lineups/USA-NY-X" not in paths            # its lineup did not change
    asked = [b for p, b in fake.asked if p == "/schedules"]
    assert all(row["stationID"] == "10002" for row in asked[0])
    assert "/programs" not in paths                     # the programmes' md5s did not change


def test_what_they_are_still_making_is_the_one_from_before_until_it_comes(tmp_path):
    """A day or a programme their side answers with a code of its own - queued
    - left a hole in the guide until the next read."""
    fake = FakeSd()
    with fz.FakeNet(fake):
        before = _guide(tmp_path, fake).xmltv()
    fake.md5["10002"] = "ccc"
    queued = {"/schedules": lambda body: [{"stationID": r["stationID"], "code": 7100} for r in body],
              "/schedules/md5": None}

    def busy(asked):
        got = fake(asked)
        path = asked.path.replace("/20141201", "")
        if path == "/schedules/md5":        # one day of a station not ready either
            told = json.loads(got)
            for d in list(told["10001"])[:1]:
                told["10001"][d] = {"code": 7100}
            return json.dumps(told)
        answer = queued.get(path)
        return json.dumps(answer(json.loads(asked.body))) if answer else got
    later = NOW + sd.FRESH_S + 1
    with fz.FakeNet(busy):
        after = _guide(tmp_path, fake, lambda: later).xmltv()
    old, new = (epg.parse_xmltv_full(g, 30000)[0] for g in (before, after))
    first = sd.days_from(later)[0]
    for sid in ("10001", "10002"):
        cid = sd.channel_id(sid).lower()
        assert [t for t in old[cid][0] if sd.days_from(t)[0] >= first] == list(new[cid][0])
    # Asked again at the next read, and taken then.
    fake.asked.clear()
    with fz.FakeNet(fake):
        _guide(tmp_path, fake, lambda: later + sd.FRESH_S + 1).xmltv()
    assert any(row["stationID"] == "10002" for p, b in fake.asked if p == "/schedules" for row in b)


def test_an_offline_service_and_a_refused_account(tmp_path):
    fake = FakeSd()
    fake.online = False
    with fz.FakeNet(fake), pytest.raises(sd.SdError) as e:
        _guide(tmp_path, fake).xmltv()
    assert e.value.code == sd.OFFLINE_CODE
    sd._TOKENS.clear()                  # the token of the read before kept for the run
    fake = FakeSd()
    fake.refuse = True
    with fz.FakeNet(fake), pytest.raises(sd.SdLoginError) as e:
        sd.SdClient("me", HASH).status()
    assert PW not in str(e.value) and HASH not in str(e.value)


def test_nothing_is_asked_unless_it_is_on_and_signed_in():
    class S(dict):
        def value(self, k, d=None):
            return self.get(k, d)
    on = {"options": {"sd_guide": "true"}}
    assert sd.guide_part(on, S()) is None                                  # not signed in
    assert sd.guide_part({"options": {}}, S(sd_username="me", sd_password_sha1=HASH)) is None
    assert callable(sd.guide_part(on, S(sd_username="me", sd_password_sha1=HASH)))
    assert sd.guide_part(on, S(sd_username="me", sd_password_sha1="plain")) is None


def test_the_added_guide_sits_beside_the_sources_own():
    own = (b'<?xml version="1.0"?><tv><channel id="a.se"><display-name>A</display-name></channel>'
           b'<programme channel="a.se" start="20270115180000 +0000" stop="20270115190000 +0000">'
           b"<title>Own</title></programme></tv>")
    added = sd.to_xmltv([sd.Station("1", "B")], {"1": [sd.Airing("P1", NOW, 3600)]},
                        {"P1": sd.Program("m", "Added")})

    class Client:
        epg_url = ""

        def _ensure(self):
            pass
    g = epg.XmltvGuide(Client(), "https://guide.invalid/x.xml", extra=lambda _p: added)
    g._download_own = lambda: gzip.compress(own)
    by_id, _n, _m = epg.parse_xmltv_full(g._download(), 30000)
    assert set(by_id) == {"a.se", sd.channel_id("1").lower()}
    # Its own failing with a copy on disk is a failure, with none the added
    # alone (both below); a source with no guide of its own has the added
    # alone; the added failing: its own.
    g._download_own = lambda: (_ for _ in ()).throw(epg.NoGuideSource("none"))
    assert g._download() == added
    g2 = epg.XmltvGuide(Client(), None, extra=lambda _p: (_ for _ in ()).throw(sd.SdError("x")))
    g2._download_own = lambda: own
    assert g2._download() == own
    assert g2.has_source()


def test_a_source_with_no_guide_of_its_own_gets_the_added_one_every_time(tmp_path):
    """With a copy on disk "no guide" counted as a failure, so a playlist
    without a guide address, or a tuner without a guide, got Schedules
    Direct's once and never again."""
    from dopeiptv.providers.client import M3UClient
    from dopeiptv.providers.hdhomerun import HDHomeRunClient
    from dopeiptv.providers.satip import SatIPClient
    copy = tmp_path / "g.xml"
    copy.write_bytes(b"yesterday's")
    m3u = M3UClient("http://list.invalid/a.m3u")
    m3u._ensure = lambda *a, **k: None
    m3u._loaded = True
    emulator = HDHomeRunClient("http://192.168.1.9")
    emulator._device = {"DeviceID": "1"}
    satip = SatIPClient("192.168.1.8")
    for box in (emulator, satip):
        box.own_guide = lambda progress=None: b""
    for client in (m3u, emulator, satip):
        g = epg.XmltvGuide(client, None, cache_path=str(copy), extra=lambda _p: b"<tv>added</tv>")
        assert g._download() == b"<tv>added</tv>"
    # A playlist not in yet may name one, a tuner with a key has one: a
    # failure, and the copy stays.
    m3u._loaded = False
    tuner = HDHomeRunClient("http://192.168.1.9")
    tuner._device = {"DeviceID": "1", "DeviceAuth": "x"}
    tuner.own_guide = lambda progress=None: b""
    for client in (m3u, tuner):
        g = epg.XmltvGuide(client, None, cache_path=str(copy), extra=lambda _p: b"<tv>added</tv>")
        with pytest.raises(RuntimeError) as e:
            g._download()
        assert not isinstance(e.value, epg.NoGuideSource)


def test_the_login_is_kept_as_a_secret():
    from dopeiptv.core import backup, sync
    assert "sd_password_sha1" in backup.LOGIN_SETTINGS
    assert not sync.syncable("sd_password_sha1") and not sync.syncable("sd_username")
    # A backup anyone can read leaves it out - in every profile's keys too -
    # and keeps the one here when it is put back; one with a password has it.
    main = {"sd_username": "me", "sd_password_sha1": HASH, "theme": "nord"}
    out = backup.without_logins({backup.MAGIC: 1, "stores": {"main": dict(main)}})
    assert HASH not in json.dumps(out) and "sd_password_sha1" in out["keep"]
    assert out["stores"]["main"]["theme"] == "nord"
    # Nothing that goes to dopeiptv.org may hold it (core/site_out.py learns it).
    from dopeiptv.core import site_out

    class S(dict):
        def allKeys(self):
            return list(self)

        def value(self, k, d=None):
            return self.get(k, d)
    assert HASH in site_out.account_logins(S(main))
    # The log masks it from the moment a client is made for the account.
    from dopeiptv.core.log import redact_text
    sd.SdClient("me", HASH)
    assert HASH not in redact_text(f"password={HASH} token x")


def test_xmltv_holds_only_escaped_words():
    nasty = '</title><script>&"\x00\x1b'
    data = sd.to_xmltv([sd.Station("1", nasty, nasty)], {"1": [sd.Airing("P", NOW, 60)]},
                       {"P": sd.Program("m", nasty, nasty, nasty, (nasty,))})
    epg.refuse_entities(data)
    by_id, _n, _m = epg.parse_xmltv_full(data, 30000)
    # Parsed as words (the guide's own pass takes the tags out of them).
    assert by_id[sd.channel_id("1").lower()][2][0] == '&"'
    assert b"<script>" not in data


def test_the_cache_read_back_as_from_outside(tmp_path):
    c = sd.Cache(account="x", fetched=NOW)
    c.lineups["L"] = ("m", [sd.Station("1", "A", "", "", ("7",))])
    c.days["1"] = {"2027-01-15": ("d", [sd.Airing("P", NOW, 60, "pm", True)])}
    c.programs["P"] = sd.Program("pm", "T", "S", "D", ("Sports",), 1, 2, "2020-01-01")
    back = sd.Cache.from_json(c.to_json())
    assert back == c
    assert sd.Cache.from_json(b"not a cache") == sd.Cache()
    assert sd.Cache.from_json(gzip.compress(b'{"v": 1, "days": {"1": {"2027-01-15": [1, 2]}}}')).days == {}


def test_the_settings_card_keeps_the_hash_alone(tmp_path, monkeypatch):
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtCore import QSettings, QThreadPool
    from PyQt6.QtWidgets import QApplication, QLineEdit, QPushButton

    from dopeiptv.i18n import tr
    from dopeiptv.ui import a11y, sd_settings
    from dopeiptv.ui.settings_ui import SettingsPage
    app = QApplication.instance() or QApplication([])
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)

    class Win:
        settings = s
        pool = QThreadPool()
    page = SettingsPage("guide", "Guide", "")
    sd_settings.build_card(page, Win())
    user, pw = page.findChildren(QLineEdit)[:2]
    sign_in = next(b for b in page.findChildren(QPushButton) if b.text() == tr("ms_sign_in"))
    sign_out = next(b for b in page.findChildren(QPushButton) if b.text() == tr("sd_sign_out"))
    # Signed out: the fields and Sign in; signed in: Sign out alone.
    assert sign_out.isHidden() and not user.parentWidget().isHidden() and not a11y.unnamed(page)
    fake = FakeSd()
    user.setText("me")
    pw.setText(PW)
    with fz.FakeNet(fake):
        sign_in.click()
        assert pw.text() == ""                  # the password goes no further
        end = time.monotonic() + 5
        while s.value(sd.HASH_KEY) is None and time.monotonic() < end:
            app.processEvents()
            time.sleep(0.01)
    assert s.value(sd.USER_KEY) == "me" and s.value(sd.HASH_KEY) == HASH
    s.sync()
    assert PW not in (tmp_path / "s.ini").read_text(encoding="utf-8")
    assert not sign_out.isHidden() and user.parentWidget().isHidden()
    assert sign_in.parentWidget() is user.parentWidget()
    sign_out.click()
    assert sign_out.isHidden() and not user.parentWidget().isHidden()
    assert s.value(sd.HASH_KEY) is None and s.value(sd.USER_KEY) is None


def test_a_failed_read_is_not_tried_again_at_once_and_the_guide_from_before_stays(tmp_path):
    """Their limits: the guide is looked at far more often than they may be
    asked. After a read that failed - offline, a refused account - nothing
    is asked again within RETRY_S, and what was read before is the guide."""
    fake = FakeSd()
    with fz.FakeNet(fake):
        data = _guide(tmp_path, fake).xmltv()
    later = NOW + sd.FRESH_S + 1
    fake.online = False
    fake.asked.clear()
    with fz.FakeNet(fake):
        assert _guide(tmp_path, fake, lambda: later).xmltv() == data     # no error: the cache
    assert [p for p, _b in fake.asked] == ["/status"]
    fake.asked.clear()
    with fz.FakeNet(fake):
        assert _guide(tmp_path, fake, lambda: later + 600).xmltv() == data
    assert fake.asked == []                                 # not asked again so soon
    # A refused login, nothing read before: said - and not asked again each look.
    sd._TOKENS.clear()
    sd._FAILED.clear()
    fake = FakeSd()
    fake.refuse = True
    empty = tmp_path / "none"
    for _ in range(3):
        with fz.FakeNet(fake), pytest.raises(sd.SdLoginError):
            sd.SdGuide("me", HASH, folder=empty, clock=lambda: NOW).xmltv()
    assert [p for p, _b in fake.asked] == ["/token"]
    # Once RETRY_S has passed - or Sign in was answered - they are asked again.
    fake.refuse = False
    with fz.FakeNet(fake):
        assert sd.SdGuide("me", HASH, folder=empty, clock=lambda: NOW + sd.RETRY_S + 1).xmltv()


def test_a_token_is_kept_though_their_clock_or_ours_is_off(tmp_path):
    """tokenExpires in the past (a clock here that runs ahead) must not mean
    a login for every request."""
    fake = FakeSd()
    real = fake.__call__

    def net(asked):
        got = real(asked)
        if asked.path.endswith("/token"):
            return json.dumps({"code": 0, "token": "tok123456789", "tokenExpires": NOW - 86400})
        return got
    with fz.FakeNet(net):
        _guide(tmp_path, fake).xmltv()
    assert [p for p, _b in fake.asked].count("/token") == 1


def test_a_moment_out_of_range_is_left_out_not_a_failed_guide():
    got = sd.read_schedules([{"stationID": "1", "metadata": {"startDate": "2027-01-15", "md5": "a"},
                              "programs": [{"programID": "P", "airDateTime": "9999-12-31T23:59:59Z",
                                            "duration": 3600, "md5": "m"},
                                           {"programID": "P", "airDateTime": "0001-01-01T00:00:00Z",
                                            "duration": 3600, "md5": "m"},
                                           {"programID": "P", "airDateTime": "2027-01-15T18:00:00Z",
                                            "duration": 3600, "md5": "m"}]}])
    airs = got[("1", "2027-01-15")][1]
    assert [a.start for a in airs] == [NOW + 18 * 3600 - NOW % 86400]
    xml = sd.to_xmltv([sd.Station("1", "A")], {"1": airs}, {"P": sd.Program("m", "T")})
    assert b"<title>T</title>" in xml


def test_the_sources_own_guide_failing_leaves_the_copy_of_both_on_disk(tmp_path):
    """A provider's guide that does not answer once must not leave the
    source's own channels without a guide: the merged copy from the last
    good read stays until a read of both works again."""
    own = (b'<?xml version="1.0"?><tv><channel id="a.se"><display-name>A</display-name></channel>'
           b'<programme channel="a.se" start="20270115180000 +0000" stop="20270115190000 +0000">'
           b"<title>Own</title></programme></tv>")
    added = sd.to_xmltv([sd.Station("1", "B")], {"1": [sd.Airing("P1", NOW, 3600)]},
                        {"P1": sd.Program("m", "Added")})

    class Client:
        epg_url = ""

        def _ensure(self):
            pass
    path = tmp_path / "guide.xml"
    g = epg.XmltvGuide(Client(), "https://guide.invalid/x.xml", cache_path=str(path),
                       extra=lambda _p: added)
    g._download_own = lambda: own
    assert g.refresh_file() > 0
    kept = path.read_bytes()
    text = gzip.decompress(kept) if kept[:2] == b"\x1f\x8b" else kept
    assert b"Own" in text and b"Added" in text
    asked = []
    g.extra = lambda _p: asked.append(1) or added
    g._download_own = lambda: (_ for _ in ()).throw(RuntimeError("the provider is down"))
    with pytest.raises(RuntimeError, match="the provider is down"):
        g.refresh_file()
    assert path.read_bytes() == kept
    assert asked == []                          # nor are they asked for a guide not kept
    by_id, _n, _m = epg.parse_xmltv_full(text, 30000)
    assert set(by_id) == {"a.se", sd.channel_id("1").lower()}


def test_the_sources_own_guide_failing_with_no_copy_yet_shows_the_added_alone(tmp_path):
    """Nothing on disk to keep: the added guide alone, so that something
    shows - and once that is kept, a failing own guide keeps it too."""
    added = sd.to_xmltv([sd.Station("1", "B")], {"1": [sd.Airing("P1", NOW, 3600)]},
                        {"P1": sd.Program("m", "Added")})

    class Client:
        epg_url = ""

        def _ensure(self):
            pass
    path = tmp_path / "guide.xml"
    asked = []
    g = epg.XmltvGuide(Client(), "https://guide.invalid/x.xml", cache_path=str(path),
                       extra=lambda _p: asked.append(1) or added)
    g._download_own = lambda: (_ for _ in ()).throw(RuntimeError("the provider is down"))
    assert g._download() == added
    assert g.refresh_file() > 0 and len(asked) == 2
    kept = path.read_bytes()
    text = gzip.decompress(kept) if kept[:2] == b"\x1f\x8b" else kept
    by_id, _n, _m = epg.parse_xmltv_full(text, 30000)
    assert set(by_id) == {sd.channel_id("1").lower()}
    with pytest.raises(RuntimeError):
        g.refresh_file()                        # a copy is there now: it stays
    assert path.read_bytes() == kept and len(asked) == 2
    # Without a place on disk at all there is never a copy to keep.
    g2 = epg.XmltvGuide(Client(), "https://guide.invalid/x.xml", extra=lambda _p: added)
    g2._download_own = g._download_own
    assert g2._download() == added
