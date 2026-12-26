"""Continue watching on the home server (services/server_continue.py;
docs/design/server-api.md section 9.6): the profile a paired device watches
as - chosen on the device, a PIN checked as the app checks one, a kids
device its own profile alone -, and where a film or an episode got to for
that profile: the app's own resume points, reported by a file session,
read back in the details, a new session and Continue watching - only what
the source's lists show the device, never for a private session."""
from __future__ import annotations

import json
import re

import pytest
from PyQt6.QtCore import QSettings

from dopeiptv.core import pins
from dopeiptv.core import server_devices as sd
from dopeiptv.core.profiles import PinnedSettings
from dopeiptv.services import server_continue as sc
from dopeiptv.services.resume import ResumeStore
from tests.test_server_api import KIDS_ID, PROFILES, Client, _pair
from tests.test_server_vod import _get, served  # noqa: F401 - the fixture

PIN = "4321"
PARENTAL = "8765"


class Resume:
    """The resume file as a test keeps it: values by key, and what a
    ResumeStore and a profile's view of it ask."""

    def __init__(self) -> None:
        self.values: dict[str, object] = {}

    def value(self, key, default=None):
        return self.values.get(key, default)

    def setValue(self, key, value):  # noqa: N802 - Qt's name
        self.values[key] = value

    def remove(self, key):
        self.values.pop(key, None)

    def contains(self, key):
        return key in self.values

    def allKeys(self):  # noqa: N802 - Qt's name
        return list(self.values)

    def sync(self):
        pass


def _with_pins(api, pin_profile: str = "") -> dict:
    """A third profile with a PIN, and a parental PIN, in the server's
    settings; the profile's record."""
    salt, kept = pins.make(PIN)
    anna = {"id": "anna", "name": "Anna", "pin_hash": kept, "pin_salt": salt}
    psalt, pkept = pins.make(PARENTAL)
    values = api.store.settings.values
    values["profiles_list"] = json.dumps([*PROFILES, anna])
    values["parental_pin_hash"], values["parental_salt"] = pkept, psalt
    return anna


@pytest.fixture
def kept(served):  # noqa: F811 - the fixture
    """The served server with a host that keeps resume points in a file of
    a test's (as the headless host keeps the real one)."""
    home, api, host, client, files, fetched = served
    resume = Resume()

    def resume_call(profile, source, fn):
        return fn(ResumeStore(PinnedSettings(resume, profile), source))
    host.resume_call = resume_call
    return api, resume


def _call(api, token, method, path, body=None):
    return Client(api, token).call(method, path, body)


def _play(api, token, body):
    status, _h, got = _call(api, token, "POST", "/api/v1/sessions", body)
    assert status == 201, got
    return got


def _report(api, token, sid, position, length):
    return _call(api, token, "PUT", f"/api/v1/sessions/{sid}/position",
                 {"position": position, "length": length})


# -- who watches -------------------------------------------------------------------------------

def test_a_device_chooses_who_watches_and_a_pin_opens_only_its_profile(kept):
    api, _resume = kept
    _with_pins(api)
    token, did = _pair(api, "watch")
    got = _get(api, token, "/api/v1/viewers")[2]
    assert [p["id"] for p in got["items"]] == ["me", KIDS_ID, "anna"] and got["chosen"] is None
    anna = got["items"][2]
    assert anna == {"id": "anna", "name": "Anna", "initials": "AN", "colour": "blue",
                    "emoji": None, "kids": False, "pin": True}
    assert "pin_hash" not in json.dumps(got) and "salt" not in json.dumps(got)
    assert _get(api, token, "/api/v1/continue?source=p1")[0] == 409

    status, _h, chose = _call(api, token, "PUT", "/api/v1/viewer", {"profile": "me"})
    assert status == 200 and chose["profile"]["id"] == "me"
    assert _get(api, token, "/api/v1/viewers")[2]["chosen"] == "me"
    assert api.store.get(did).viewer == "me"

    status, _h, err = _call(api, token, "PUT", "/api/v1/viewer", {"profile": "anna"})
    assert status == 403 and err["error"]["code"] == "pin_needed"
    for _ in range(2):              # two slips cost nothing
        status, _h, err = _call(api, token, "PUT", "/api/v1/viewer",
                                {"profile": "anna", "pin": "0000"})
        assert status == 403 and err["error"]["code"] == "pin_wrong"
        assert err["error"]["wait"] == 0
    status, h, err = _call(api, token, "PUT", "/api/v1/viewer",
                           {"profile": "anna", "pin": "1111"})
    assert status == 403 and err["error"]["wait"] == 5 and h.get("Retry-After") == "5"
    status, h, err = _call(api, token, "PUT", "/api/v1/viewer",
                           {"profile": "anna", "pin": PIN})
    assert status == 429 and err["error"]["code"] == "pin_wait", "not even the right one now"
    assert int(h["Retry-After"]) >= 1
    assert _get(api, token, "/api/v1/viewers")[2]["chosen"] == "me", "the choice stands"
    api.store.settings.values.pop("pin_tries")          # the wait is over
    status, _h, chose = _call(api, token, "PUT", "/api/v1/viewer",
                              {"profile": "anna", "pin": PIN})
    assert status == 200 and chose["profile"]["id"] == "anna"
    assert "pin_tries" not in api.store.settings.values, "its wrong tries forgotten"
    assert _call(api, token, "PUT", "/api/v1/viewer", {"profile": "me"})[0] == 200
    status, _h, _ = _call(api, token, "PUT", "/api/v1/viewer",
                          {"profile": "anna", "pin": PARENTAL})
    assert status == 200, "the parental PIN opens it, as in the app"

    # A PIN changed since: the choice is gone, and the PIN never stored.
    record = api.store.get(did)
    assert record.viewer == "anna" and len(record.viewer_pin) == 32
    stored = str(api.store.settings.values.get(sd.K_DEVICES))
    assert record.viewer_pin in stored
    # Without the long random values, where any four digits turn up by chance.
    assert PIN not in re.sub(r"[\w-]{32,}", "", stored)
    _with_pins(api)                 # a new salt: the PIN set again
    assert _get(api, token, "/api/v1/viewers")[2]["chosen"] is None

    for body, code in (({"profile": "nobody"}, 404), ({"profile": "../x"}, 422),
                       ({"profile": "me", "extra": 1}, 422), ({}, 422),
                       ({"profile": "anna", "pin": 4321}, 422), ("me", 400)):
        assert _call(api, token, "PUT", "/api/v1/viewer", body)[0] == code, body
    assert _call(api, token, "PUT", "/api/v1/viewer", {"profile": "me"})[0] == 200
    assert _call(api, token, "DELETE", "/api/v1/viewer")[0] == 204
    assert _get(api, token, "/api/v1/viewers")[2]["chosen"] is None
    assert _call(api, token, "GET", "/api/v1/viewer")[0] == 405


def test_a_kids_device_watches_as_its_own_profile_alone(kept):
    api, _resume = kept
    _with_pins(api)
    token, _ = _pair(api, "watch", kids=True)
    got = _get(api, token, "/api/v1/viewers")[2]
    assert [p["id"] for p in got["items"]] == [KIDS_ID] and got["chosen"] == KIDS_ID
    assert _call(api, token, "PUT", "/api/v1/viewer", {"profile": "me"})[0] == 403
    assert _call(api, token, "PUT", "/api/v1/viewer", {"profile": KIDS_ID})[0] == 200
    assert _call(api, token, "DELETE", "/api/v1/viewer")[0] == 403


def test_joined_buffer_saves_only_the_visible_title_for_the_chosen_profile(kept):
    from types import SimpleNamespace

    api, resume = kept
    host = api.home.host
    key = "m_" + "a" * 24
    path = "/api/v1/host/media/" + key + "/position"
    host.win = SimpleNamespace(_server_movie=SimpleNamespace(ident=key, size=8192, fmt="mp4"))
    state = {"kind": "film", "source": "p1", "stream": "1", "private": False,
             "position": 321, "buffer": key}
    host.host_now = lambda: {"window": True, "playing": state}
    token, _ = _pair(api, "watch")
    kid, _ = _pair(api, "watch", kids=True)
    body = {"position": 145, "length": 1900}
    assert _call(api, kid, "PUT", path, body)[0] == 404
    assert _call(api, token, "PUT", path, body)[0] == 409
    assert _call(api, token, "PUT", "/api/v1/viewer", {"profile": "me"})[0] == 200
    assert _call(api, token, "PUT", path, dict(body, position=-1))[0] == 422
    assert _call(api, token, "PUT", path, body)[2] == {"kept": True}
    assert ResumeStore(PinnedSettings(resume, "me"), "p1").saved_position("1", "movie") == 145
    assert state["position"] == 321
    state.update(kind="episode", stream="100", series="10")
    assert _call(api, token, "PUT", path, body)[2] == {"kept": True}
    assert ResumeStore(PinnedSettings(resume, "me"), "p1").saved_position("100", "episode") == 145
    state["private"] = True
    assert _call(api, token, "PUT", path, body)[0] == 404
    state.update(private=False, buffer="m_" + "b" * 24)
    assert _call(api, token, "PUT", path, body)[0] == 404


def test_a_stored_choice_is_read_as_from_outside():
    base = {"id": "d_" + "a" * 16, "name": "TV", "kind": "apple-tv", "scopes": ["watch"],
            "kids": False, "token_sha256": "b" * 64, "created": 1, "seen": ""}
    got = sd.parse_one({**base, "viewer": "me", "viewer_pin": "c" * 32})
    assert (got.viewer, got.viewer_pin) == ("me", "c" * 32)
    assert sd.parse_one({**base, "viewer": "../me"}).viewer == ""
    assert sd.parse_one({**base, "viewer": "me", "viewer_pin": "zz"}).viewer_pin == ""
    kid = sd.parse_one({**base, "kids": True, "profile": KIDS_ID, "viewer": "me"})
    assert kid.viewer == "" and kid.profile == KIDS_ID, "a kids device chooses nobody"
    metrics = sd.parse_one({**base, "kind": "metrics", "scopes": ["metrics"], "viewer": "me"})
    assert metrics.viewer == ""
    assert "viewer_pin" not in got.public() and got.public()["viewer"] == "me"


# -- where a title got to ----------------------------------------------------------------------

def test_where_a_film_got_to_is_the_profile_s_and_comes_back(kept):
    api, resume = kept
    token, _ = _pair(api, "watch")
    other, _ = _pair(api, "watch", name="Phone")
    _call(api, token, "PUT", "/api/v1/viewer", {"profile": "me"})
    _call(api, other, "PUT", "/api/v1/viewer", {"profile": KIDS_ID})
    s = _play(api, token, {"source": "p1", "film": "1"})
    assert s["resume"] is None
    status, _h, got = _report(api, token, s["session"], 600, 6000)
    assert status == 200 and got == {"kept": True}
    film = _get(api, token, "/api/v1/films/p1/1")[2]
    assert film["resume"]["position"] == 600 and film["resume"]["length"] == 6000
    assert film["resume"]["at"] > 0
    kept_json = json.loads(resume.values["profiles/me/resume_positions_p1"])
    assert kept_json["vod:1"]["item"]["name"] == "Dune (2021)", "what the app's row shows"
    assert kept_json["vod:1"]["item"]["container_extension"] == "mkv"
    listed = _get(api, token, "/api/v1/continue?source=p1")[2]["items"]
    assert [(i["kind"], i["film"]) for i in listed] == [("film", "1")]
    assert listed[0]["resume"]["position"] == 600 and listed[0]["name"] == "Dune (2021)"
    assert _get(api, other, "/api/v1/films/p1/1")[2]["resume"] is None, "another profile's"
    assert _get(api, other, "/api/v1/continue?source=p1")[2]["items"] == []
    _call(api, token, "DELETE", f"/api/v1/sessions/{s['session']}?at_once=1")
    again = _play(api, token, {"source": "p1", "film": "1"})
    assert again["resume"]["position"] == 600, "a new session says where to go on from"

    assert _report(api, token, again["session"], 30, 6000)[2] == {"kept": False}
    assert _get(api, token, "/api/v1/films/p1/1")[2]["resume"] is None, "begun anew"
    _report(api, token, again["session"], 700, 6000)
    assert _report(api, token, again["session"], 5800, 6000)[2] == {"kept": False}, "done"
    _report(api, token, again["session"], 700, 6000)
    assert _call(api, token, "DELETE", "/api/v1/continue/p1/film/1")[0] == 204
    assert _get(api, token, "/api/v1/continue?source=p1")[2]["items"] == []
    for body in ({"position": "1", "length": 10}, {"position": 11, "length": 10},
                 {"position": 1, "length": 0}, {"position": 1, "length": 10 ** 9},
                 {"position": True, "length": 10}, {"position": 1},
                 {"position": 1, "length": 10, "more": 1}):
        assert _call(api, token, "PUT", f"/api/v1/sessions/{again['session']}/position",
                     body)[0] == 422, body
    assert _call(api, token, "PUT", f"/api/v1/sessions/{again['session']}/position",
                 [1, 2])[0] == 400, "no JSON object at all"
    assert _call(api, token, "PUT", "/api/v1/sessions/s_nope/position",
                 {"position": 1, "length": 10})[0] == 404
    assert _call(api, token, "DELETE", "/api/v1/continue/p1/film/a%7Cb")[0] == 404
    assert _call(api, token, "DELETE", "/api/v1/continue/p1/show/1")[0] == 404


def test_a_private_session_keeps_nothing_and_reads_nothing(kept):
    api, resume = kept
    token, _ = _pair(api, "watch")
    _call(api, token, "PUT", "/api/v1/viewer", {"profile": "me"})
    s = _play(api, token, {"source": "p1", "film": "1"})
    _report(api, token, s["session"], 600, 6000)
    _call(api, token, "DELETE", f"/api/v1/sessions/{s['session']}?at_once=1")
    p = _play(api, token, {"source": "p1", "film": "1", "private": True})
    assert p["resume"] is None
    assert _report(api, token, p["session"], 900, 6000)[2] == {"kept": False}
    assert json.loads(resume.values["profiles/me/resume_positions_p1"])["vod:1"]["pos"] == 600


def test_without_a_profile_nothing_is_kept(kept):
    api, resume = kept
    token, _ = _pair(api, "watch")
    s = _play(api, token, {"source": "p1", "film": "1"})
    status, _h, err = _report(api, token, s["session"], 600, 6000)
    assert status == 409 and err["error"]["code"] == "no_profile"
    assert resume.values == {}
    assert _call(api, token, "DELETE", "/api/v1/continue/p1/film/1")[0] == 409


def test_an_episode_s_point_goes_with_its_series(kept):
    api, resume = kept
    token, _ = _pair(api, "watch")
    _call(api, token, "PUT", "/api/v1/viewer", {"profile": "me"})
    s = _play(api, token, {"source": "p1", "series": "10", "episode": "100"})
    assert _report(api, token, s["session"], 1200, 2700)[2] == {"kept": True}
    show = _get(api, token, "/api/v1/series/p1/10")[2]
    eps = {e["episode"]: e for season in show["seasons"] for e in season["episodes"]}
    assert eps["100"]["resume"]["position"] == 1200 and eps["101"]["resume"] is None
    listed = _get(api, token, "/api/v1/continue?source=p1")[2]["items"]
    assert len(listed) == 1
    ep = listed[0]
    assert (ep["kind"], ep["series"], ep["episode"], ep["season"], ep["number"],
            ep["episode_title"], ep["name"]) == ("episode", "10", "100", 1, 1, "Pilot", "Show")
    entry = json.loads(resume.values["profiles/me/resume_positions_p1"])["episode:100"]
    assert entry["ctx"]["series_id"] == 10, "the app plays it again from its series"
    nxt = _play(api, token, {"source": "p1", "series": "10", "episode": "101",
                             "replaces": s["session"]})
    assert nxt["resume"] is None


def test_continue_lists_only_what_the_lists_show_the_device(kept):
    api, resume = kept
    token, _ = _pair(api, "watch")
    _call(api, token, "PUT", "/api/v1/viewer", {"profile": "me"})
    store = ResumeStore(PinnedSettings(resume, "me"), "p1")
    for sid in (1, 3, 4, 5, 99):     # Drama; adult; a hidden category; by hand; gone
        store.record("vod", sid, 600, 6000, item={"stream_id": sid, "name": f"F{sid}"})
    store.record("episode", 100, 600, 2700, item={"id": 100, "title": "Pilot"},
                 series_ctx={"series_id": 10, "name": "Show"})
    store.record("episode", 555, 600, 2700, item={"id": 555},
                 series_ctx={"series_id": 404, "name": "Gone"})
    got = _get(api, token, "/api/v1/continue?source=p1")[2]["items"]
    assert sorted((i["kind"], i.get("film") or i.get("episode")) for i in got) == \
        [("episode", "100"), ("film", "1")]
    kid, _ = _pair(api, "watch", kids=True)
    ResumeStore(PinnedSettings(resume, KIDS_ID), "p1").record(
        "vod", 3, 600, 6000, item={"stream_id": 3})
    assert _get(api, kid, "/api/v1/continue?source=p1")[2]["items"] == []
    assert _get(api, token, "/api/v1/continue")[0] == 422
    assert _get(api, token, "/api/v1/continue?source=nope")[0] == 404


def test_continue_items_read_what_was_kept_as_from_outside():
    films = {"1": {"stream_id": 1, "name": "Dune"}}
    shows = {"10": {"series_id": 10, "name": "Show"}}
    rows = [{"_kind": "vod", "stream_id": 1, "_resume_pos": 600, "_resume_dur": 6000,
             "_ts": 5},
            {"_kind": "vod", "stream_id": True, "_resume_pos": 600, "_resume_dur": 6000},
            {"_kind": "vod", "stream_id": 1, "_resume_pos": "nan", "_resume_dur": 6000},
            {"_kind": "episode", "id": "1/2", "_series_ctx": {"series_id": 10},
             "_resume_pos": 600, "_resume_dur": 6000},
            {"_kind": "episode", "id": 7, "_series_ctx": "x", "_resume_pos": 600,
             "_resume_dur": 6000},
            "not a row", None]
    got = sc.continue_items("p1", rows, films, shows)
    assert [(i["kind"], i["film"]) for i in got] == [("film", "1")]
    assert got[0]["resume"] == {"position": 600, "length": 6000, "at": 5}
    many = [{"_kind": "vod", "stream_id": 1, "_resume_pos": 600, "_resume_dur": 6000}] * 500
    assert len(sc.continue_items("p1", many, films, shows)) == sc.CONTINUE_MAX


# -- one profile's points, two hands -------------------------------------------------------------

def test_the_window_and_the_server_never_write_over_each_other(tmp_path):
    """The window's store and the server's - two settings objects on one
    file, as two processes - each keep what the other wrote."""
    path = str(tmp_path / "resume.ini")
    window, server = (QSettings(path, QSettings.Format.IniFormat) for _ in range(2))
    mine = ResumeStore(window, "p1")
    mine.record("vod", 1, 600, 6000, item={"name": "A"})
    window.sync()
    ResumeStore(server, "p1").record("vod", 2, 700, 6000, item={"name": "B"})
    server.sync()
    mine.record("vod", 3, 800, 6000, item={"name": "C"})
    window.sync()
    kept = json.loads(QSettings(path, QSettings.Format.IniFormat).value("resume_positions_p1"))
    assert set(kept) == {"vod:1", "vod:2", "vod:3"}
    ResumeStore(server, "p1").clear("vod", 2)
    server.sync()
    mine.record("vod", 1, 900, 6000)
    window.sync()
    kept = json.loads(QSettings(path, QSettings.Format.IniFormat).value("resume_positions_p1"))
    assert set(kept) == {"vod:1", "vod:3"}, "one taken off there is never put back here"
    assert kept["vod:1"]["item"] == {"name": "A"}


def test_the_window_writes_through_its_own_store_for_what_it_shows(monkeypatch):
    from dopeiptv.core import profiles
    from dopeiptv.ui.mw_server import _ServerMixin

    class Win(_ServerMixin):
        pass
    w = Win()
    w._resume_settings = profiles.ProfileSettings(QSettings.Format.IniFormat,
                                                  QSettings.Scope.UserScope, "dopeiptv-test",
                                                  "resume-host")
    monkeypatch.setattr(profiles, "_active", "me")
    w.resume = ResumeStore(profiles.pinned(w._resume_settings), "p1")
    assert w._server_resume_store("me", "p1") is w.resume
    other = w._server_resume_store("anna", "p1")
    assert other is not w.resume and other._settings.pid == "anna"
    assert w._server_resume_store("me", "p2")._key == "resume_positions_p2"


def test_the_headless_host_reads_the_file_again_and_writes_it_at_once(tmp_path):
    from dopeiptv.headless import HeadlessHost
    path = str(tmp_path / "resume.ini")
    host = HeadlessHost(None)
    host._resume = QSettings(path, QSettings.Format.IniFormat)
    window = QSettings(path, QSettings.Format.IniFormat)
    window.setValue("profiles/me/resume_positions_p1",
                    json.dumps({"vod:1": {"pos": 600, "dur": 6000, "ts": 1}}))
    window.sync()
    got = host.resume_call("me", "p1", lambda st: st.progress(1, "movie"))
    assert got[:2] == (600.0, 6000.0), "what the window wrote meanwhile"
    host.resume_call("me", "p1", lambda st: st.record("vod", 2, 700, 6000))
    again = QSettings(path, QSettings.Format.IniFormat)
    assert set(json.loads(again.value("profiles/me/resume_positions_p1"))) == {"vod:1", "vod:2"}
