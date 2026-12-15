"""Who this computer is on the paired home server, and what is that
viewer's own there (core/server_viewer.py, core/server_songs.py's ``book``):
the household's profiles read as from outside, one chosen - a PIN wanted,
wrong, waited for -, the rule that picks one without asking, and the
viewer's playlists and starred songs read and changed over the real API."""
from __future__ import annotations

import json
from dataclasses import replace

import pytest

from dopeiptv.core import pins, server_songs as ss, server_viewer as sv
from dopeiptv.core import server_link as link
from tests import test_server_api as base
from tests.test_server_link_library import _paired
from tests.test_server_songs import shared  # noqa: F401 - the fixture

served = base.served
PIN = "4321"


def _household(api, *more: dict) -> None:
    api.store.settings.values["profiles_list"] = json.dumps([*base.PROFILES, *more])


def _anna() -> dict:
    salt, kept = pins.make(PIN)
    return {"id": "anna", "name": "Anna", "colour": "green", "pin_hash": kept, "pin_salt": salt}


def V(pid: str, name: str = "", **more) -> sv.Viewer:  # noqa: N802 - a row of a table
    return sv.Viewer(pid, name or pid.title(), **more)


# -- reading ---------------------------------------------------------------------------------

def test_the_households_profiles_are_read_as_from_outside():
    got = sv.read_viewers({"items": [
        {"id": "me", "name": "Me", "colour": "teal", "emoji": "🦊", "kids": False, "pin": True},
        {"id": "me", "name": "Twice"},                          # an id once
        {"id": "../x", "name": "Path"}, {"id": "a" * 33, "name": "Long"},
        {"id": "nameless", "name": " \x00 "}, "text", None, 7,
        {"id": "kid", "name": "Li‮sa\x07", "colour": "javascript:red", "emoji": "<b>",
         "kids": "yes", "pin": 1},
    ], "chosen": "kid"})
    assert [v.id for v in got.items] == ["me", "kid"]
    me, kid = got.items
    assert me == sv.Viewer("me", "Me", "teal", "🦊", False, True) and me.has_pin
    assert kid.colour == "blue" and kid.emoji == "" and kid.kids is False and kid.pin is False
    assert "\x07" not in kid.name and "‮" not in kid.name
    assert got.chosen == "kid" and got.who is kid and me.initials() == "ME"
    assert sv.read_viewers({"items": [{"id": "me", "name": "Me"}], "chosen": "gone"}).chosen == ""
    assert sv.read_viewers({"items": "many", "chosen": 4}) == sv.Viewers()
    many = sv.read_viewers({"items": [{"id": f"p{n}", "name": f"P{n}"} for n in range(500)]})
    assert len(many.items) == sv.MOST
    for bad in (None, [], "x", 3):
        with pytest.raises(link.LinkError):
            sv.read_viewers(bad)


def test_what_a_profile_keeps_names_its_server():
    sid = "f" * 32
    assert sv.kept(sv.keep(sid, "anna"), sid) == "anna"
    assert sv.kept(sv.keep(sid, "anna"), "e" * 32) == "", "another server's choice"
    assert sv.keep(sid, "") == ""
    for bad in (None, 3, "", "anna", sid + ":", sid + ":../x", sid + ":" + "a" * 40, "x" * 500):
        assert sv.kept(bad, sid) == ""


def test_who_one_is_without_being_asked():
    me, anna, kid = V("me"), V("anna"), V("kid", kids=True)
    locked = V("anna", pin=True)

    def have(*items, chosen=""):
        return sv.Viewers(tuple(items), chosen)

    # What this profile chose before: as it is, chosen again where another
    # profile of this computer's took the device since - never past a PIN.
    assert sv.pick(have(me, anna, chosen="anna"), "anna", "Bo", False) == ("anna", False)
    assert sv.pick(have(me, anna, chosen="me"), "anna", "Bo", False) == ("anna", True)
    assert sv.pick(have(me, locked, chosen="me"), "anna", "Bo", False) == ("", False)
    assert sv.pick(have(me, locked, chosen="anna"), "anna", "Bo", False) == ("anna", False)
    # A profile removed on the server: as if nothing was chosen.
    assert sv.pick(have(me, anna), "gone", "Bo", False) == ("", False)
    # One profile on this computer: who the device already is.
    assert sv.pick(have(me, anna, chosen="anna"), "", "Bo", True) == ("anna", False)
    assert sv.pick(have(me, anna, chosen="anna"), "", "Bo", False) == ("", False)
    # A namesake, whatever its case and spacing - a grown-up's alone, and one only.
    assert sv.pick(have(me, anna), "", " ANNA ", False) == ("anna", True)
    assert sv.pick(have(me, V("kid", "Anna", kids=True), V("x")), "", "Anna", False) == ("", False)
    assert sv.pick(have(V("a", "Anna"), V("b", "anna")), "", "Anna", False) == ("", False)
    assert sv.pick(have(me, locked), "", "Anna", False) == ("", False), "its PIN is asked for"
    # The household's only grown-up profile.
    assert sv.pick(have(me, kid), "", "Bo", False) == ("me", True)
    assert sv.pick(have(me, kid, chosen="me"), "", "Bo", False) == ("me", False)
    assert sv.pick(have(V("me", pin=True), kid), "", "Bo", False) == ("", False)
    assert sv.pick(have(kid), "", "Bo", False) == ("", False)
    assert sv.pick(have(), "", "", True) == ("", False)


# -- the real server -------------------------------------------------------------------------

def test_a_profile_is_chosen_and_a_pin_is_asked_for(served):
    _home, api, _host, _settings = served
    _household(api, _anna())
    p = _paired(api)
    have = sv.viewers(p)
    assert [(v.id, v.name, v.kids, v.pin) for v in have.items] == [
        ("me", "Me", False, False), (base.KIDS_ID, "Lisa", True, False),
        ("anna", "Anna", False, True)]
    assert have.chosen == "" and have.of("anna").colour == "green"

    assert sv.choose(p, "me").id == "me" and sv.viewers(p).chosen == "me"
    with pytest.raises(sv.PinError) as e:
        sv.choose(p, "anna")
    assert e.value.kind == sv.NEEDED
    with pytest.raises(sv.PinError) as e:
        sv.choose(p, "anna", "0000")
    assert e.value.kind == sv.WRONG and e.value.wait == 0
    with pytest.raises(sv.PinError) as e:
        sv.choose(p, "anna", "9" * 200)
    assert e.value.kind == sv.WRONG, "never sent: longer than a PIN is"
    assert sv.viewers(p).chosen == "me", "a wrong PIN changes nothing"
    assert sv.choose(p, "anna", PIN) == sv.Viewer("anna", "Anna", "green", "", False, True)
    assert sv.viewers(p).who.name == "Anna"

    for pid in ("nobody", "../x", "", "a" * 40):
        with pytest.raises(link.LinkError) as gone:
            sv.choose(p, pid)
        assert gone.value.code == link.NOT_FOUND
    sv.leave(p)
    assert sv.viewers(p).chosen == ""


def test_wrong_pins_make_the_next_try_wait(served):
    _home, api, _host, _settings = served
    _household(api, _anna())
    p = _paired(api)
    kinds = []
    for _ in range(4):
        with pytest.raises(sv.PinError) as e:
            sv.choose(p, "anna", "0000")
        kinds.append((e.value.kind, e.value.wait > 0))
    assert kinds[:2] == [(sv.WRONG, False)] * 2, "two slips cost nothing"
    assert kinds[2] == (sv.WRONG, True) and kinds[3] == (sv.WAIT, True)
    with pytest.raises(sv.PinError) as e:
        sv.choose(p, "anna", PIN)
    assert e.value.kind == sv.WAIT, "the right PIN waits too"


def test_a_kids_device_is_its_own_profile_alone(served):
    _home, api, _host, _settings = served
    offer = api.new_pairing(("watch",), True, by="a test", profile=base.KIDS_ID)
    kid = link.pair(f"127.0.0.1:{api.port}", offer.code, "Tablet", rounds=1000)
    have = sv.viewers(kid)
    assert [v.id for v in have.items] == [base.KIDS_ID] and have.chosen == base.KIDS_ID
    with pytest.raises(link.LinkError) as e:
        sv.choose(kid, "me")
    assert e.value.code == link.KIDS
    with pytest.raises(link.LinkError) as e:
        sv.leave(kid)
    assert e.value.code == link.KIDS


def _songs(p) -> dict[str, str]:
    return {t.title: ss.parse(t.path).tid for t in ss.catalogue(p)}


def test_the_viewers_playlists_and_stars_are_read_and_changed(shared):  # noqa: F811
    api, _folder = shared
    p = _paired(api)
    state = ss.look(p)
    assert state is not None and state.stars, "the server keeps starred songs"
    ids = _songs(p)
    with pytest.raises(link.LinkError) as e:
        ss.book(p)
    assert ss.refusal(e.value) == ss.NO_VIEWER and e.value.code == link.CONFLICT
    with pytest.raises(link.LinkError) as e:
        ss.make_list(p, "Mix", [ids["Blue"]])
    assert ss.refusal(e.value) == ss.NO_VIEWER
    sv.choose(p, "me")
    assert ss.book(p) == ss.Book()

    mix = ss.make_list(p, " Road   trip ", [ids["Blue"], ids["Red"], ids["Blue"]])
    assert mix.name == "Road trip" and mix.count == 2, "one line, each song once"
    with pytest.raises(link.LinkError) as e:
        ss.make_list(p, "road TRIP")
    assert ss.refusal(e.value) == ss.EXISTS
    empty = ss.make_list(p, "Later")
    got = ss.book(p)
    assert [(r.name, r.count) for r in got.lists] == [("Later", 0), ("Road trip", 2)]
    assert got.songs[mix.id] == (ids["Blue"], ids["Red"]) and got.songs[empty.id] == ()
    assert got.named("Road trip") == mix and got.named("road trip") is None

    # A change names the revision read: a stale one is refused, nothing lost.
    new = ss.put_list(p, mix, "Road trip", [ids["Red"], ids["Mysterons"], ids["Blue"]])
    assert new.id == mix.id and new.revision != mix.revision and new.count == 3
    with pytest.raises(link.LinkError) as e:
        ss.put_list(p, mix, "Road trip", [])
    assert ss.refusal(e.value) == ss.CHANGED
    with pytest.raises(link.LinkError) as e:
        ss.delete_list(p, mix)
    assert ss.refusal(e.value) == ss.CHANGED
    renamed = ss.put_list(p, new, "Drive", [ids["Red"], ids["Mysterons"], ids["Blue"]])
    assert renamed.id != new.id and renamed.name == "Drive"
    with pytest.raises(link.LinkError) as e:
        ss.put_list(p, renamed, "later", [])
    assert ss.refusal(e.value) == ss.EXISTS
    assert ss.book(p).songs[renamed.id] == (ids["Red"], ids["Mysterons"], ids["Blue"])

    # What cannot be sent is refused here, nothing asked.
    for name, tids in (("", []), ("x" * 101, []), ("Ok", ["t_1"]), ("Ok", ["../x"]),
                       ("Ok", [ids["Red"], 4]), (7, [])):
        with pytest.raises(link.LinkError) as e:
            ss.make_list(p, name, tids)
        assert e.value.code == link.INVALID and e.value.status == 0, (name, tids)
    with pytest.raises(link.LinkError) as e:
        ss.make_list(p, "Ghost", ["t_" + "0" * 20])
    assert e.value.code == link.NOT_FOUND

    ss.set_star(p, ids["Red"], True)
    ss.set_star(p, ids["Blue"], True)
    ss.set_star(p, ids["Blue"], True)
    assert ss.book(p).stars == (ids["Blue"], ids["Red"]), "newest first, each once"
    ss.set_star(p, ids["Red"], False)
    assert ss.book(p).stars == (ids["Blue"],)
    with pytest.raises(link.LinkError):
        ss.set_star(p, "t_" + "0" * 20, True)
    with pytest.raises(link.LinkError):
        ss.set_star(p, "../x", True)

    ss.delete_list(p, renamed)
    assert [r.name for r in ss.book(p).lists] == ["Later"]
    # Another viewer has none of it.
    _household(api, {"id": "bo", "name": "Bo"})
    sv.choose(p, "bo")
    assert ss.book(p) == ss.Book()


def test_a_playlists_songs_are_asked_again_only_when_it_changed(shared, monkeypatch):  # noqa: F811
    api, _folder = shared
    p = _paired(api)
    sv.choose(p, "me")
    ids = _songs(p)
    a = ss.make_list(p, "A", [ids["Blue"]])
    ss.make_list(p, "B", [ids["Red"]])
    first = ss.book(p)
    asked = []
    real = link.request

    def request(paired, method, path, *args, **kw):
        asked.append(path)
        return real(paired, method, path, *args, **kw)

    monkeypatch.setattr(link, "request", request)
    again = ss.book(p, before=first)
    assert again == first and not any("playlist=" in path for path in asked)
    asked.clear()
    ss.put_list(p, a, "A", [ids["Blue"], ids["Red"]])
    third = ss.book(p, before=first)
    assert [path for path in asked if "playlist=" in path] == [
        f"{ss.ROOT}/tracks?playlist={a.id}&limit=500"]
    assert third.songs[a.id] == (ids["Blue"], ids["Red"])


def test_an_older_phones_star_playlist_is_left_out_where_the_server_keeps_stars(shared):  # noqa: F811
    api, _folder = shared
    p = _paired(api)
    sv.choose(p, "me")
    ids = _songs(p)
    ss.make_list(p, ss.STAR_LIST, [ids["Blue"]])
    ss.make_list(p, "Mix", [ids["Red"]])
    got = ss.book(p)
    assert [r.name for r in got.lists] == ["Mix"] and got.stars == (ids["Blue"],)
    old = ss.book(p, stars=False)
    assert [r.name for r in old.lists] == ["Mix", ss.STAR_LIST] and old.stars == ()


def test_the_viewers_own_is_read_as_from_outside():
    lid, rev = "ml_" + "a" * 20, "b" * 16
    rows, cursor = ss.read_lists({"items": [
        {"id": lid, "name": "Mix\x00‮", "revision": rev, "tracks": 3, "cover": "http://x/"},
        {"id": "ml_short", "name": "Bad id", "revision": rev},
        {"id": lid, "name": "Bad revision", "revision": "zz"},
        {"id": lid, "name": "", "revision": rev}, {"id": lid, "name": "x" * 101, "revision": rev},
        {"id": lid, "name": 4, "revision": rev}, "text",
        {"id": "ml_" + "c" * 20, "name": "Many", "revision": rev, "tracks": 10 ** 9},
    ], "next": None})
    assert rows == [ss.ListRow(lid, "Mix", rev, 3), ss.ListRow("ml_" + "c" * 20, "Many", rev, 0)]
    assert cursor is None
    tid = "t_" + "1" * 20
    assert ss.read_ids({"items": [{"id": tid}, {"id": "../x"}, {"id": 4}, "t"]})[0] == [tid]
    assert ss.read_stars({"tracks": [tid, tid, "x", 4, None]}) == (tid,)
    for reader, bad in ((ss.read_lists, None), (ss.read_ids, []), (ss.read_stars, {}),
                        (ss.read_stars, {"tracks": "many"})):
        with pytest.raises(link.LinkError):
            reader(bad)
    assert ss.refusal(link.LinkError(link.CONFLICT, 409, error={"code": ["x"]})) == ""
    assert ss.refusal(link.LinkError(link.CONFLICT, 409, error={"code": "busy_tuner"})) == ""
    assert sv.api_code(link.LinkError(link.SCOPE, 403, error={"code": "x" * 500})) == ""
    assert replace(ss.State(), stars=True).stars
