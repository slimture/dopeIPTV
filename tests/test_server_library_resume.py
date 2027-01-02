"""Where one's own files got to, on the home server (services/server_library.py;
docs/design/server-api.md section 19.5): the profile a device watches as
keeps a resume point for each shared file - the very one the app's Local
files keeps for it, under the file's path in the store of the source the app
uses -, said in a file's details, a series' episodes and a new play, kept by
``PUT library/play/<play>/position``, listed by ``GET library/continue`` and
taken off by ``DELETE``; never a path told, never for another device's play,
a kids device only its own folders."""
from __future__ import annotations

import json

import pytest

from dopeiptv.core import privacy
from dopeiptv.core.profiles import PinnedSettings
from dopeiptv.services import server_library as sl
from dopeiptv.services.resume import ResumeStore
from tests.test_server_api import KIDS_ID, Client, _pair
from tests.test_server_library import served, shared  # noqa: F401 - the fixtures

SOURCE = "p1"


class Resume:
    """The resume file as a test keeps it (what ResumeStore and a profile's
    view of it ask)."""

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


@pytest.fixture
def kept(shared):  # noqa: F811 - the fixture
    """The shared library on a host that keeps resume points, Local files'
    under source p1 (as the app's store is the source it uses)."""
    api, settings, media, kids = shared
    host = api.home.host
    resume = Resume()

    def resume_call(profile, source, fn):
        return fn(ResumeStore(PinnedSettings(resume, profile), source))
    host.resume_call = resume_call
    host.local_source = lambda: SOURCE
    yield api, resume, media, kids
    for name in ("resume_call", "local_source"):
        host.__dict__.pop(name, None)


def _app(resume, profile="me"):
    """The app's own store of the files' points for *profile*: what Local
    files reads."""
    return ResumeStore(PinnedSettings(resume, profile), SOURCE)


def _watching(api, profile="me", **pair):
    token, did = _pair(api, "watch", **pair)
    c = Client(api, token)
    if not pair.get("kids"):
        status, _h, got = c.call("PUT", "/api/v1/viewer", {"profile": profile})
        assert status == 200, got
    return c, did


def _heat(c):
    _st, _h, films = c.call("GET", "/api/v1/library/films")
    return films["items"][0]


def test_a_file_paused_on_a_device_goes_on_from_there_in_the_app(kept, monkeypatch):
    api, resume, media, _kids = kept
    c, _did = _watching(api)
    status, _h, info = c.call("GET", "/api/v1/info")
    assert status == 200 and sl.CAPABILITY_RESUME in info["capabilities"]
    heat = _heat(c)
    _st, _h, more = c.call("GET", f"/api/v1/library/items/{heat['id']}")
    assert more["resume"] is None, "nothing kept yet"
    status, _h, play = c.call("POST", f"/api/v1/library/items/{heat['id']}/play", {})
    assert status == 201 and play["resume"] is None
    status, _h, got = c.call("PUT", f"/api/v1/library/play/{play['play']}/position",
                             {"position": 1800.4, "length": 6400})
    assert status == 200 and got == {"kept": True}
    path = str(media / "Films" / "Heat (1995)" / "Heat.1995.1080p.BluRay.mkv")
    assert _app(resume).saved_position(path, "local") == 1800, \
        "the app's Local files has it under the file's path"
    assert _app(resume, KIDS_ID).saved_position(path, "local") == 0, "the profile's own"
    _st, _h, more = c.call("GET", f"/api/v1/library/items/{heat['id']}")
    assert more["resume"]["position"] == 1800 and more["resume"]["length"] == 6400
    assert more["resume"]["at"] > 0
    _st, _h, again = c.call("POST", f"/api/v1/library/items/{heat['id']}/play", {})
    assert again["resume"]["position"] == 1800, "a new play says where to start"

    # What the app kept itself shows on the device: an episode, newer.
    pilot = str(media / "Shows" / "30 Rock" / "Season 1" / "30.Rock.S01E01.Pilot.mkv")
    import time as clock
    later = clock.time() + 60
    monkeypatch.setattr("dopeiptv.services.resume.time.time", lambda: later)
    _app(resume).record("local", pilot, 600, 1300)
    _st, _h, series = c.call("GET", "/api/v1/library/series?sort=name")
    rock = series["items"][0]
    _st, _h, whole = c.call("GET", f"/api/v1/library/series/{rock['id']}")
    eps = whole["seasons_list"][0]["episodes"]
    assert eps[0]["resume"]["position"] == 600 and eps[1]["resume"] is None
    status, _h, under_way = c.call("GET", "/api/v1/library/continue")
    assert status == 200
    names = [(i["kind"], i["name"]) for i in under_way["items"]]
    assert names == [("episode", "Pilot"), ("film", "Heat")], "newest first"
    first = under_way["items"][0]
    assert first["library"] is True and first["series_name"] == "30 Rock"
    assert first["season"] == 1 and first["episode"] == 1 and first["resume"]["position"] == 600
    assert str(media) not in json.dumps([under_way, more, whole]), "no path told"

    status, _h, _b = c.call("DELETE", f"/api/v1/library/continue/{heat['id']}")
    assert status == 204
    assert _app(resume).saved_position(path, "local") == 0, "off in the app too"
    _st, _h, under_way = c.call("GET", "/api/v1/library/continue")
    assert [i["name"] for i in under_way["items"]] == ["Pilot"]

    # In the first minute nothing stands, as in the app.
    _st, _h, got = c.call("PUT", f"/api/v1/library/play/{again['play']}/position",
                          {"position": 30, "length": 6400})
    assert got == {"kept": False}


def test_a_point_is_kept_only_for_a_profile_and_the_device_s_own_play(kept):
    api, resume, _media, _kids = kept
    token, _did = _pair(api, "watch", name="Nobody")
    nobody = Client(api, token)
    heat = _heat(nobody)
    _st, _h, more = nobody.call("GET", f"/api/v1/library/items/{heat['id']}")
    assert more["resume"] is None
    _st, _h, play = nobody.call("POST", f"/api/v1/library/items/{heat['id']}/play", {})
    status, _h, err = nobody.call("PUT", f"/api/v1/library/play/{play['play']}/position",
                                  {"position": 1800, "length": 6400})
    assert status == 409 and err["error"]["code"] == "no_profile"
    assert nobody.call("GET", "/api/v1/library/continue")[0] == 409
    assert resume.values == {}, "nothing kept for nobody"

    other, _d = _watching(api)
    status, _h, _err = other.call("PUT", f"/api/v1/library/play/{play['play']}/position",
                                  {"position": 1800, "length": 6400})
    assert status == 404, "another device's play"
    _st, _h, mine = other.call("POST", f"/api/v1/library/items/{heat['id']}/play", {})
    route = f"/api/v1/library/play/{mine['play']}/position"
    for body in ({"position": 1800}, {"position": "1800", "length": 6400},
                 {"position": 7000, "length": 6400}, {"position": 1, "length": 10 ** 9}):
        assert other.call("PUT", route, body)[0] == 422, body
    assert other.call("PUT", route, [1800, 6400])[0] == 400, "no JSON object"
    assert other.call("GET", route)[0] == 405
    assert other.call("DELETE", "/api/v1/library/continue/l_00000000000000000000")[0] == 404


def test_a_kids_device_keeps_and_sees_only_its_own_folders(kept):
    api, resume, media, kids = kept
    c, _did = _watching(api, kids=True)
    heat_path = str(media / "Films" / "Heat (1995)" / "Heat.1995.1080p.BluRay.mkv")
    _app(resume, KIDS_ID).record("local", heat_path, 900, 6400)
    bluey = str(kids / "Bluey.S01E01.Magic.Xylophone.mkv")
    _st, _h, series = c.call("GET", "/api/v1/library/series")
    show = series["items"][0]
    _st, _h, whole = c.call("GET", f"/api/v1/library/series/{show['id']}")
    ep = whole["seasons_list"][0]["episodes"][0]
    _st, _h, play = c.call("POST", f"/api/v1/library/items/{ep['id']}/play", {})
    status, _h, got = c.call("PUT", f"/api/v1/library/play/{play['play']}/position",
                             {"position": 400, "length": 700})
    assert status == 200 and got == {"kept": True}
    assert _app(resume, KIDS_ID).saved_position(bluey, "local") == 400, "its kids profile's"
    _st, _h, under_way = c.call("GET", "/api/v1/library/continue")
    assert [i["name"] for i in under_way["items"]] == ["Magic Xylophone"], \
        "a folder not for kids is not there"


def test_nothing_is_kept_while_this_computer_views_privately(kept, monkeypatch):
    api, resume, _media, _kids = kept
    c, _did = _watching(api)
    heat = _heat(c)
    _st, _h, play = c.call("POST", f"/api/v1/library/items/{heat['id']}/play", {})
    monkeypatch.setattr(privacy, "private_key", lambda _key: True)
    _st, _h, got = c.call("PUT", f"/api/v1/library/play/{play['play']}/position",
                          {"position": 1800, "length": 6400})
    assert got == {"kept": False}
    assert not any(k.endswith("resume_positions_p1") and v not in ("", "{}")
                   for k, v in resume.values.items())


def test_a_host_that_keeps_no_points_says_so(shared):  # noqa: F811 - the fixture
    api, _settings, _media, _kids = shared
    c, _did = _watching(api)
    _st, _h, info = c.call("GET", "/api/v1/info")
    assert sl.CAPABILITY in info["capabilities"]
    assert sl.CAPABILITY_RESUME not in info["capabilities"]
    heat = _heat(c)
    _st, _h, more = c.call("GET", f"/api/v1/library/items/{heat['id']}")
    assert more["resume"] is None
    _st, _h, play = c.call("POST", f"/api/v1/library/items/{heat['id']}/play", {})
    status, _h, err = c.call("PUT", f"/api/v1/library/play/{play['play']}/position",
                             {"position": 1800, "length": 6400})
    assert status == 501 and err["error"]["code"] == "unavailable"
    _st, _h, under_way = c.call("GET", "/api/v1/library/continue")
    assert under_way == {"items": []}


def test_the_window_names_the_source_its_local_files_keep_points_in():
    from dopeiptv.ui.mw_server import _ServerMixin

    class Win:
        def __init__(self, key):
            self.resume = type("R", (), {"_key": key})()

        def _conn_source(self):
            return "active"
    assert _ServerMixin._server_local_source(Win("resume_positions_ab12cd34")) == "ab12cd34"
    assert _ServerMixin._server_local_source(Win("resume_positions")) == ""
    assert _ServerMixin._server_local_source(Win("")) == "active"


def test_what_was_watched_without_the_server_is_told_after_and_the_later_stands(
        kept, monkeypatch):
    api, resume, media, _kids = kept
    c, _did = _watching(api)
    now = 1_767_312_000
    monkeypatch.setattr(sl.time, "time", lambda: float(now))
    assert sl.CAPABILITY_POSITION in c.call("GET", "/api/v1/info")[2]["capabilities"]
    at = f"/api/v1/library/items/{_heat(c)['id']}/position"
    path = str(media / "Films" / "Heat (1995)" / "Heat.1995.1080p.BluRay.mkv")

    def put(pos, when, who=c):
        return who.call("PUT", at, {"position": pos, "length": 6400, "at": when})[::2]

    def point(pos, when):
        return 200, {"kept": True, "resume": {"position": pos, "length": 6400, "at": when}}
    assert put(1800, now - 500) == point(1800, now - 500)
    assert _app(resume).progress(path, "local") == (1800, 6400, now - 500), "the app's own"
    assert put(1800, now - 500) == point(1800, now - 500), "again: the same"
    assert put(900, now - 600) == point(1800, now - 500), "an older one is not taken"
    assert put(2400, now + 9999) == point(2400, now), "a clock ahead is now"
    # Near the end: done, as a play's - but not by an older one.
    assert put(6300, now - 10) == point(2400, now)
    assert put(6300, now) == (200, {"kept": False, "resume": None})
    assert _app(resume).saved_position(path, "local") == 0
    # Finished: an older place a device kept does not come back, a later one stands.
    assert put(1800, now - 300) == (200, {"kept": False, "resume": None})
    assert put(1800, now) == (200, {"kept": False, "resume": None}), "left in the same second"
    assert _app(resume).saved_position(path, "local") == 0
    now += 100
    assert put(1200, now - 20) == point(1200, now - 20)
    # Nor one from before it was taken off the list, here in the app.
    _app(resume).clear("local", path)
    monkeypatch.undo()
    assert put(1800, now - 10) == (200, {"kept": False, "resume": None})
    assert path not in str(resume.values), "what was taken off is not named"
    for bad in (None, "1", True, 0, -5, 10 ** 12):
        assert put(1800, bad)[0] == 422, bad
    assert c.call("PUT", at, {"position": 1800, "length": 6400})[0] == 422
    assert put(7000, now)[0] == 422
    assert c.call("GET", at)[0] == 405
    nobody = Client(api, _pair(api, "watch", name="Nobody")[0])
    assert put(1800, now, nobody)[0] == 409
    kid, _k = _watching(api, kids=True)
    assert put(1800, now, kid)[0] == 404, "a file it does not see"
    assert resume.values and _app(resume).saved_position(path, "local") == 0
