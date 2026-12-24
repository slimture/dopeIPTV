"""Taking over the server (services/server_host.py, docs/design/server-api.md
9.4): what the server's own window plays, seen by every device of the
household as its own lineup names it - nothing of a private playback, a
kids device only its own lineup's -, followed live on the event stream, and
changed only by a device that may (``control``: "May change this
computer's channel", never a child's)."""
from __future__ import annotations

import json
import time

import pytest

from dopeiptv.core import server_devices as sd
from dopeiptv.core.dvr_ingest import wait_until
from dopeiptv.services import server_host as sh
from tests.test_server_api import KIDS_ID, Client, _pair, served  # noqa: F401 - the fixture
from tests.test_server_events import Stream


def _live(stream="1", private=False, paused=False, shared=True, source="p1"):
    return {"window": True, "playing": {"kind": "live", "source": source, "stream": stream,
                                        "private": private, "paused": paused,
                                        "shared": shared}}


def _window(host, state):
    """The fake host given a window that plays *state* (a dict, changed in place)."""
    box = {"state": state, "played": [], "stopped": 0, "answer": {"ok": True}}
    host.host_now = lambda: box["state"]

    def play(source, stream, answers, expected=None):
        box["played"].append((source, stream, answers))
        got = box["answer"]
        if got.get("ok"):
            box["state"] = _live(stream)
        return got

    def stop(expected=""):
        if expected and sh.stop_target(box["state"]["playing"]) != expected:
            return False
        box["stopped"] += 1
        box["state"] = {"window": True, "playing": None}
        return True
    host.host_play, host.host_stop = play, stop
    return box


def _device(api, scopes, kids=False):
    dev, token = api.store.add("Phone", "phone", list(scopes), kids,
                               KIDS_ID if kids else "")
    return token, dev


# -- the scope ---------------------------------------------------------------------------------

def test_control_is_its_own_scope_beside_watching_never_a_child_s():
    assert sd.allows(["watch", "control"], "control")
    assert sd.allows(["admin"], "control"), "a device that runs the server may anyway"
    assert not sd.allows(["watch"], "control") and not sd.allows(["record"], "control")
    assert not sd.allows(["control"], "control"), "alone it opens nothing"
    assert not sd.allows(["control"], "watch")
    assert sd.shaped(("control", "metrics")) == ("metrics",)
    one = sd.parse_one({"id": "d_" + "a" * 16, "token_sha256": "b" * 64, "name": "x",
                        "kind": "phone", "scopes": ["watch", "control"], "kids": True,
                        "profile": "kids1", "created": 1})
    assert one is not None and one.scopes == ("watch",), "a kids record never holds it"


def test_control_is_set_after_pairing_for_a_device_that_watches_alone(served):  # noqa: F811
    _home, api, _host, _s = served
    _t, dev = _device(api, ["watch"])
    assert api.store.set_control(dev.id, True).scopes == ("watch", "control")
    assert api.store.set_control(dev.id, False).scopes == ("watch",)
    _k, kid = _device(api, ["watch"], kids=True)
    with pytest.raises(ValueError):
        api.store.set_control(kid.id, True)
    metrics, _m = api.store.add_metrics("Prometheus")
    with pytest.raises(ValueError):
        api.store.set_control(metrics.id, True)
    assert api.store.set_control("d_" + "0" * 16, True) is None


def test_only_the_admin_changes_control_through_the_api(served):  # noqa: F811
    _home, api, _host, _s = served
    admin, _a = _pair(api, "admin", kind="desktop")
    watch, did = _pair(api, "watch")
    kids, kid = _pair(api, "watch", kids=True)
    status, _h, got = Client(api, watch).call("PATCH", f"/api/v1/devices/{did}", {"control": True})
    assert status == 403
    c = Client(api, admin)
    status, _h, got = c.call("PATCH", f"/api/v1/devices/{did}", {"control": True})
    assert status == 200 and got["scopes"] == ["watch", "control"]
    assert c.call("PATCH", f"/api/v1/devices/{did}", {"control": "yes"})[0] == 422
    assert c.call("PATCH", f"/api/v1/devices/{did}", {"control": True, "x": 1})[0] == 422
    assert c.call("PATCH", f"/api/v1/devices/{kid}", {"control": True})[0] == 422
    assert c.call("PATCH", "/api/v1/devices/d_0000000000000000", {"control": True})[0] == 404
    assert c.call("PATCH", f"/api/v1/devices/{did}", {"control": False})[2]["scopes"] == ["watch"]
    assert kids


def test_a_pairing_code_can_give_control_and_a_child_s_never_gets_it(served):  # noqa: F811
    _home, api, _host, _s = served
    admin, _a = _pair(api, "admin", kind="desktop")
    c = Client(api, admin)
    status, _h, got = c.call("POST", "/api/v1/pairings", {"scopes": ["control", "watch"]})
    assert status == 201 and got["scopes"] == ["watch", "control"]
    for bad in (["control"], ["watch", "record"], ["watch", "control", "control"], ["watch", "x"]):
        assert c.call("POST", "/api/v1/pairings", {"scopes": bad})[0] == 422, bad
    got = c.call("POST", "/api/v1/pairings", {"scopes": ["watch", "control"], "kids": True,
                                              "profile": KIDS_ID})[2]
    assert got["scopes"] == ["watch"], "a child's device never may"


# -- what the window plays -----------------------------------------------------------------------

def test_without_a_window_there_is_nothing_to_see_or_change(served):  # noqa: F811
    _home, api, _host, _s = served
    token, _d = _device(api, ["watch", "control"])
    c = Client(api, token)
    status, _h, got = c.call("GET", "/api/v1/host")
    assert status == 200 and got["window"] is False and got["playing"] is None
    status, _h, got = c.call("POST", "/api/v1/host/play", {"source": "p1", "stream": "1"})
    assert status == 409 and got["error"]["code"] == "no_window"
    assert c.call("POST", "/api/v1/host/stop")[2]["error"]["code"] == "no_window"


def test_every_device_sees_the_window_s_channel_as_its_lineup_names_it(served):  # noqa: F811
    home, api, host, _s = served
    box = _window(host, _live("1", paused=True, shared=True))
    token, _d = _device(api, ["watch"])
    status, _h, got = Client(api, token).call("GET", "/api/v1/host")
    assert status == 200 and got["window"] is True and isinstance(got["version"], int)
    p = got["playing"]
    assert (p["source"], p["stream"], p["paused"], p["shared"]) == ("p1", "1", True, True)
    assert p["channel"]["name"] == "One" and p["channel"]["number"]
    assert "now" not in p, "no guide on disk: nothing said of what is on"
    # Private: nothing, as holders have it. A film: nothing. Not in the lineup: nothing.
    for state in (_live("1", private=True), {"window": True, "playing": {"kind": "other"}},
                  _live("4"), _live("1", source="nope"),
                  {"window": True, "playing": {"kind": "live", "source": "p1", "stream": "1"}}):
        box["state"] = state
        assert Client(api, token).call("GET", "/api/v1/host")[2]["playing"] is None, state
    assert home


def test_a_kids_device_hears_only_of_its_own_lineup_s_channel(served):  # noqa: F811
    home, api, host, _s = served
    home.config.adult = True
    home.refresh()
    box = _window(host, _live("5"))             # "Night", of an adult category
    grown, _g = _device(api, ["watch"])
    kids, _k = _device(api, ["watch"], kids=True)
    assert Client(api, grown).call("GET", "/api/v1/host")[2]["playing"]["channel"]["name"] == "Night"
    assert Client(api, kids).call("GET", "/api/v1/host")[2]["playing"] is None
    box["state"] = _live("1")
    assert Client(api, kids).call("GET", "/api/v1/host")[2]["playing"]["channel"]["name"] == "One"


def test_what_the_window_says_is_read_as_from_outside():
    assert sh.clean(None) == {"window": False, "playing": None}
    assert sh.clean({"window": "yes"}) == {"window": False, "playing": None}
    got = sh.clean({"window": True, "playing": {"kind": "live", "source": "p1",
                                                "stream": "1; rm -rf", "private": False}})
    assert got["playing"]["kind"] == "other" and got["playing"]["stream"] == ""
    got = sh.clean({"window": True, "playing": {"kind": "live", "source": "p1", "stream": "1"}})
    assert got["playing"]["private"] is True, "a missing private flag is private"


_UNNAMED = (
    {"kind": "episode", "source": "p1", "stream": "17", "series": ""},      # no series known
    {"kind": "episode", "source": "p1", "stream": "17"},
    {"kind": "episode", "source": "p1", "stream": "17", "series": "7; x"},
    {"kind": "film", "source": "p1", "stream": ""},
    {"kind": "film", "source": "p1", "stream": "9 9"},
    {"kind": "film", "source": "p1", "library": "l_nope"},
)


def test_a_title_the_window_cannot_name_is_other_and_its_account_still_said():
    for raw in _UNNAMED:
        for private in (False, True):
            got = sh.clean({"window": True, "playing": {**raw, "private": private}})["playing"]
            assert got == {"kind": "other", "source": "p1", "stream": "", "private": private,
                           "paused": False, "shared": False}, raw
            assert sh.stop_target(got) == ""
    named = ({"kind": "film", "source": "p1", "stream": "9"},
             {"kind": "episode", "source": "p1", "stream": "17", "series": "7"},
             {"kind": "film", "library": "l_" + "a" * 20})
    for raw in named:
        got = sh.clean({"window": True, "playing": {**raw, "private": False}})["playing"]
        assert got["kind"] == raw["kind"] and got["shared"] is False, \
            "every reader of the window's state finds the fields it asks for"
        assert set(got) >= {"kind", "private", "paused", "shared"}


def test_a_title_the_window_cannot_name_is_nothing_to_a_device_never_a_failure(served):  # noqa: F811
    home, api, host, _s = served
    box = _window(host, {"window": True, "playing": None})
    watch = Client(api, _device(api, ["watch"])[0])
    control = Client(api, _device(api, ["watch", "control"])[0])
    for raw in _UNNAMED:
        box["state"] = {"window": True, "playing": {**raw, "private": False, "paused": False}}
        for c in (watch, control):
            status, _h, got = c.call("GET", "/api/v1/host")
            assert status == 200 and got["window"] is True and got["playing"] is None, raw
            assert "media" not in got
        # The account is taken all the same: a viewer joins, never competes.
        status, _h, got = watch.call("POST", "/api/v1/sessions", {"source": "p1", "stream": "1"})
        assert status == 409 and got["error"]["code"] == "host_playing", raw
        # Nothing to stop by its identity, and not idle.
        v = control.call("GET", "/api/v1/host")[2]["version"]
        assert control.call("POST", f"/api/v1/host/stop?if_version={v}")[0] == 409
        assert control.call("POST", "/api/v1/host/play?if_idle=1",
                            {"source": "p1", "stream": "1"})[0] == 409
    assert not box["played"] and not box["stopped"] and home


def test_joining_the_window_while_it_plays_a_title_is_a_conflict_never_a_failure(served):  # noqa: F811
    _home, api, host, _s = served
    c = Client(api, _device(api, ["watch"])[0])
    join = {"source": "p1", "stream": "1", "follow": "host"}
    for playing in ({"kind": "film", "source": "p1", "stream": "9"},
                    {"kind": "episode", "source": "p1", "stream": "17", "series": "7"},
                    {"kind": "film", "library": "l_" + "a" * 20},
                    {"kind": "episode", "source": "p1", "stream": "17"}):
        _window(host, {"window": True, "playing": {**playing, "private": False}})
        status, _h, got = c.call("POST", "/api/v1/sessions/join", join)
        assert status == 409 and got["error"]["code"] == "conflict", (playing, got)


# -- changing it -----------------------------------------------------------------------------------

def test_stopping_a_movie_rechecks_its_buffer_in_the_window(served, monkeypatch):  # noqa: F811
    from dopeiptv.services import server_movie
    _, api, host, _s = served
    key = "m_" + "a" * 24
    # This fixture only has a live catalogue. The movie's own catalogue
    # visibility checks are exercised in test_server_movie.
    monkeypatch.setattr(server_movie, "visible", lambda api, dev, p: {"id": p["buffer"]})
    state = {"window": True, "playing": {"kind": "film", "source": "p1",
                                         "stream": "7", "buffer": key, "private": False}}
    box = _window(host, state)
    a = Client(api, _device(api, ["watch", "control"])[0])
    v = a.call("GET", "/api/v1/host")[2]["version"]
    path = f"/api/v1/host/stop?if_version={v}"
    assert Client(api, _device(api, ["watch"])[0]).call("POST", path)[0] == 403
    expected = []

    def changed(buffer):
        expected.append(buffer)
        box["state"] = _live("2")
        return False

    host.host_stop = changed
    assert a.call("POST", path)[0] == 409 and expected == [key]
    assert a.call("POST", path)[0] == 409 and expected == [key]
    assert box["state"] == _live("2")


def _stop_button(w):
    """The window's Stop button, its presses counted. A device's Stop is the
    button's - it is what also ends a recording riding the player, the
    scrobble and the wake lock -, never the player's stop alone."""
    pressed = []
    w.player.stop_btn = type("Button", (), {"click": staticmethod(lambda: pressed.append(1))})()
    w.player.stop = lambda: pytest.fail("the Stop button, not the player's stop alone")
    return pressed


def test_window_refuses_a_late_stop_for_the_previous_channel():
    w = _window_mixin()
    stopped = _stop_button(w)
    expected = sh.stop_target(w._server_host_now()["playing"])
    w._last_playback["item"]["stream_id"] = 8
    assert not w._server_do("host_stop", {"expected": expected})
    w._last_playback["item"]["stream_id"] = 7
    assert w._server_do("host_stop", {"expected": expected})
    assert stopped == [1]


def test_window_refuses_a_late_stop_for_the_previous_film():
    w = _window_mixin()
    stopped = _stop_button(w)
    key = "m_" + "a" * 24
    w._server_host_now = lambda: {"playing": {"kind": "film", "buffer": key, "private": False}}
    assert not w._server_do("host_stop", {"expected": "m_" + "b" * 24})
    assert w._server_do("host_stop", {"expected": key})
    assert stopped == [1]


def _film_window(host, monkeypatch, key):
    """The fake host playing a film from buffer *key*, every device shown it."""
    from dopeiptv.services import server_movie
    monkeypatch.setattr(server_movie, "visible",
                        lambda api, dev, p: {"id": p["buffer"], "position": p.get("position", 0)})
    box = _window(host, {"window": True, "playing": {
        "kind": "film", "source": "p1", "stream": "7", "buffer": key, "private": False,
        "position": 100.0}})
    box["sought"] = []

    def seek(ident, seconds):
        box["sought"].append((ident, seconds))
        return ident == box["state"]["playing"].get("buffer")
    host.host_seek = seek
    return box


def test_a_controller_moves_the_window_s_film_only_in_the_buffer_it_is_shown(served, monkeypatch):  # noqa: F811
    """The film a device follows from the window has no place of its own to
    seek to. A device that may control moves the window's player - in the
    buffer it is shown now alone, so a seek meant for one title never lands
    in the next; a device that only watches moves nothing."""
    _, api, host, _s = served
    key = "m_" + "a" * 24
    box = _film_window(host, monkeypatch, key)
    a = Client(api, _device(api, ["watch", "control"])[0])
    path = "/api/v1/host/seek"
    status, _h, got = a.call("POST", path, {"id": key, "position": 1234.5})
    assert status == 200 and got["window"] is True and got["media"]["id"] == key, got
    assert box["sought"] == [(key, 1234.5)]
    # A device that only watches, and a child's: nothing moves.
    for scopes, kids in ((["watch"], False), (["record"], False), (["watch"], True)):
        status, _h, got = Client(api, _device(api, scopes, kids)[0]).call(
            "POST", path, {"id": key, "position": 5})
        assert status == 403 and got["error"]["code"] == "scope", (scopes, kids, got)
    # Another buffer than the one shown - the title changed meanwhile.
    status, _h, got = a.call("POST", path, {"id": "m_" + "b" * 24, "position": 5})
    assert status == 409 and got["error"]["code"] == "conflict", got
    # The window changed between the look and the seek: said, nothing claimed.
    host.host_seek = lambda ident, seconds: False
    status, _h, got = a.call("POST", path, {"id": key, "position": 5})
    assert status == 409 and got["error"]["code"] == "conflict", got
    assert box["sought"] == [(key, 1234.5)]


@pytest.mark.parametrize("body", [
    {"id": "m_" + "a" * 24},                                    # no place
    {"id": "m_" + "a" * 24, "position": "12"},                  # text is no number here
    {"id": "m_" + "a" * 24, "position": True},
    {"id": "m_" + "a" * 24, "position": -1},
    {"id": "m_" + "a" * 24, "position": 604801},
    {"id": "m_" + "a" * 24, "position": 1e999},
    {"id": "m_" + "a" * 24, "position": None},
    {"id": "l_" + "a" * 20, "position": 5},                     # a library file is the device's own to seek
    {"id": "../" + "a" * 24, "position": 5},
    {"id": 7, "position": 5},
    {"position": 5},
    {"id": "m_" + "a" * 24, "position": 5, "source": "p1"},     # nothing but the two
])
def test_a_seek_that_does_not_read_moves_nothing(served, monkeypatch, body):  # noqa: F811
    _, api, host, _s = served
    box = _film_window(host, monkeypatch, "m_" + "a" * 24)
    a = Client(api, _device(api, ["admin"])[0])
    status, _h, got = a.call("POST", "/api/v1/host/seek", body)
    assert status == 422 and got["error"]["code"] == "invalid", (body, got)
    assert box["sought"] == []


def test_a_seek_is_for_a_film_the_window_plays_never_a_channel_or_no_window(served, monkeypatch):  # noqa: F811
    _, api, host, _s = served
    key = "m_" + "a" * 24
    box = _film_window(host, monkeypatch, key)
    a = Client(api, _device(api, ["admin"])[0])
    body = {"id": key, "position": 30}
    box["state"] = _live("1")
    status, _h, got = a.call("POST", "/api/v1/host/seek", body)
    assert status == 409 and got["error"]["code"] == "conflict", got
    box["state"] = {"window": True, "playing": None}
    assert a.call("POST", "/api/v1/host/seek", body)[0] == 409
    # A server without a window (dopeiptv --server): nothing to move.
    host.host_now = lambda: {"window": False}
    status, _h, got = a.call("POST", "/api/v1/host/seek", body)
    assert status == 409 and got["error"]["code"] == "no_window", got
    assert box["sought"] == []
    assert a.call("GET", "/api/v1/host/seek")[0] == 405


def test_the_window_moves_only_the_film_it_still_plays_never_onto_its_end():
    """The window's side of a device's seek: the media keys' own path (the
    seek bar's), for the buffer the device named alone, and never onto the
    title's end itself - that would end it for everyone who follows."""
    from dopeiptv.ui.mw_server import HOST_SEEK_END_S
    w = _window_mixin()
    key = "m_" + "a" * 24
    w._server_host_now = lambda: {"playing": {"kind": "film", "buffer": key, "private": False}}
    w.player.playback_duration = lambda: 3600.0
    sought = []
    w._remote_media = lambda name, arg=None: sought.append((name, arg))
    assert w._server_do("host_seek", {"id": "m_" + "b" * 24, "position": 60.0}) is False
    assert sought == []
    assert w._server_do("host_seek", {"id": key, "position": 60.0}) is True
    assert w._server_do("host_seek", {"id": key, "position": 3599.0}) is True
    assert sought == [("set_position", 60.0), ("set_position", 3600.0 - HOST_SEEK_END_S)]
    # A stream whose length is not known yet: the place as asked.
    w.player.playback_duration = lambda: 0.0
    assert w._server_do("host_seek", {"id": key, "position": 90.0}) is True
    assert sought[-1] == ("set_position", 90.0)
    # Nothing playing any more - the film ended or was stopped.
    w._server_host_now = lambda: {"playing": None}
    assert w._server_do("host_seek", {"id": key, "position": 5.0}) is False
    assert len(sought) == 3


def test_multiple_controllers_cannot_undo_a_newer_play_or_take_over_a_private_one(served):  # noqa: F811
    _, api, host, _s = served
    box = _window(host, _live("1"))
    token, dev = _device(api, ["watch", "control"])
    a = Client(api, token)
    b = Client(api, _device(api, ["admin"])[0])
    root = "/api/v1/host"
    v = a.call("GET", root)[2]["version"]
    play = {"source": "p1", "stream": "2"}
    status, _, got = b.call("POST", f"{root}/play?if_version={v}", play)
    assert status == 200 and got["version"] != v
    assert a.call("POST", f"{root}/stop?if_version={v}")[0] == 409
    assert a.call("POST", f"{root}/play?if_version={v}", play)[0] == 409
    assert len(box["played"]) == 1 and not box["stopped"]
    assert a.call("POST", f"{root}/stop?if_version={got['version']}")[0] == 200
    assert box["stopped"] == 1
    assert a.call("POST", root + "/play?if_idle=1", play)[0] == 200
    box["state"] = _live("1", private=True)
    assert a.call("GET", root)[2]["playing"] is None
    assert a.call("POST", root + "/play?if_idle=1", play)[0] == 409
    api.store.set_control(dev.id, False)
    assert a.call("POST", f"{root}/stop?if_version={v}")[0] == 403
    assert len(box["played"]) == 2 and box["stopped"] == 1


def test_only_a_device_that_may_changes_the_window_s_channel(served):  # noqa: F811
    _home, api, host, _s = served
    box = _window(host, _live("1"))
    watch, _w = _device(api, ["watch"])
    status, _h, got = Client(api, watch).call("POST", "/api/v1/host/play",
                                              {"source": "p1", "stream": "2"})
    assert status == 403 and got["error"]["code"] == "scope" and box["played"] == []
    token, _d = _device(api, ["watch", "control"])
    c = Client(api, token)
    status, _h, got = c.call("POST", "/api/v1/host/play", {"source": "p1", "stream": "2"})
    assert status == 200 and got["playing"]["channel"]["name"] == "Two"
    assert box["played"] == [("p1", "2", None)]
    # A channel not in its lineup, or not one at all: never asked of the window.
    assert c.call("POST", "/api/v1/host/play", {"source": "p1", "stream": "4"})[0] == 404
    assert c.call("POST", "/api/v1/host/play", {"source": "p1", "stream": 2})[0] == 422
    assert c.call("POST", "/api/v1/host/play", {"source": "p1"})[0] == 422
    assert len(box["played"]) == 1
    status, _h, got = c.call("POST", "/api/v1/host/stop")
    assert status == 200 and box["stopped"] == 1 and got["playing"] is None


def test_the_window_s_question_comes_back_to_the_app(served):  # noqa: F811
    _home, api, host, _s = served
    box = _window(host, _live("1"))
    token, _d = _device(api, ["record", "control"])
    c = Client(api, token)
    ask = {"q": "0123456789abcdef", "title": "Stop the recording?", "text": "…",
           "choices": [{"label": "Keep recording", "kind": "primary"},
                       {"label": "Stop", "kind": "danger"}], "dont": False, "answers": []}
    box["answer"] = {"ok": False, "ask": ask}
    status, _h, got = c.call("POST", "/api/v1/host/play", {"source": "p1", "stream": "2"})
    assert status == 409 and got["error"]["code"] == "question" and got["error"]["question"] == ask
    box["answer"] = {"ok": True}
    answers = [{"q": "0123456789abcdef", "i": 1}]
    status, _h, got = c.call("POST", "/api/v1/host/play",
                             {"source": "p1", "stream": "2", "answers": answers})
    assert status == 200 and box["played"][-1] == ("p1", "2", answers)
    box["answer"] = {"other_source": True}
    assert c.call("POST", "/api/v1/host/play",
                  {"source": "p1", "stream": "3"})[2]["error"]["code"] == "other_source"
    box["answer"] = {"ok": False, "note": "The VPN is off."}
    status, _h, got = c.call("POST", "/api/v1/host/play", {"source": "p1", "stream": "3"})
    assert status == 409 and got["error"] == {"code": "refused", "message": "The VPN is off."}


# -- followed live -------------------------------------------------------------------------------

def test_a_change_is_told_on_the_stream_as_each_device_may_see_it(served):  # noqa: F811
    home, api, host, _s = served
    home.config.adult = True
    home.refresh()
    box = _window(host, _live("1", private=True))
    watch_ = sh.watch_of(api)
    watch_.now()
    grown, _g = _device(api, ["watch"])
    kids, _k = _device(api, ["watch"], kids=True)
    g, k = Stream(api, grown), Stream(api, kids)
    try:
        assert wait_until(lambda: api.events.streams() == 2, 5)
        box["state"] = _live("2", private=True)     # a private zap: nothing new for anyone
        watch_.now()
        box["state"] = _live("5")                   # "Night": the grown-up's alone
        watch_.now()
        box["state"] = _live("1", paused=True)
        watch_.now()
        kind, data = g.next()
        assert kind == "host.changed" and data["playing"]["channel"]["name"] == "Night"
        kind, data = g.next()
        assert kind == "host.changed" and data["playing"]["paused"] is True
        kind, data = k.next()
        assert kind == "host.changed" and data["playing"]["channel"]["name"] == "One", \
            "neither the private zap nor the adult channel told to the kids device"
    finally:
        g.close()
        k.close()


def test_busy_desktop_never_reports_no_window_and_the_same_stream_recovers(served):  # noqa: F811
    home, api, host, _s = served
    home.mark = "window"
    token, _ = _device(api, ["watch"])
    client = Client(api, token)
    box = _window(host, _live("1"))
    watch = api.host_watch = sh.HostWatch(api, look_s=0.1)
    watch.start()
    stream = Stream(api, token)
    try:
        _, before = stream.next(timeout=3)
        assert before["playing"]["stream"] == "1"
        def busy():
            raise TimeoutError("host_now")

        host.host_now = busy
        watch.poke()
        for path in ("/api/v1/host", "/api/v1/host?activity=1", "/api/v1/events"):
            status, _, reply = client.call("GET", path)
            assert status == 503 and reply["error"]["code"] == "unavailable"
        assert api.events.streams() == 1
        assert watch.cached()[1] == before["version"]
        # No retry of a stale title, no fake stop event, no lost subscription.
        host.host_now = lambda: box["state"]
        box["state"] = _live("2")
        kind, after = stream.next(timeout=3)
        assert kind == "host.changed" and after["playing"]["stream"] == "2"
        assert after["version"] == before["version"] + 1
    finally:
        stream.close()


@pytest.mark.parametrize("busy", [1, 3])
def test_a_zap_the_busy_window_did_is_never_answered_as_failed(served, busy):  # noqa: F811
    """The window changed channel and its thread then stalled (its frames held
    by the compositor behind another program): the answer waits for it, and
    the command is done once."""
    home, api, host, _s = served
    home.mark = "window"
    token, _ = _device(api, ["watch", "control"])
    client = Client(api, token)
    box = _window(host, _live("1"))
    version = client.call("GET", "/api/v1/host")[2]["version"]
    play, left = host.host_play, []

    def now():
        if left:
            left.pop()
            raise TimeoutError("host_now")
        return box["state"]

    def slow(*a, **k):
        got = play(*a, **k)
        left.extend([1] * busy)
        return got
    host.host_now, host.host_play = now, slow
    left.extend([1] * busy)         # busy before it, too
    status, _h, got = client.call("POST", f"/api/v1/host/play?if_version={version}",
                                  {"source": "p1", "stream": "2"})
    assert status == 200 and got["playing"]["stream"] == "2", got
    assert [p[1] for p in box["played"]] == ["2"]


def test_a_window_that_never_answers_is_still_said_to_be_busy(served, monkeypatch):  # noqa: F811
    home, api, host, _s = served
    home.mark = "window"
    token, _ = _device(api, ["watch", "control"])
    box = _window(host, _live("1"))
    monkeypatch.setattr(sh, "PATIENCE_S", 0.3)

    def busy():
        raise TimeoutError("host_now")
    host.host_now = busy
    status, _h, got = Client(api, token).call("POST", "/api/v1/host/stop")
    assert status == 503 and got["error"]["code"] == "unavailable"
    assert box["stopped"] <= 1


@pytest.mark.parametrize("reconnect", [False, True])
def test_phone_gets_the_current_channel_even_when_the_first_frame_is_hidden(served, reconnect):  # noqa: F811
    _home, api, host, _s = served
    box = _window(host, {"window": True, "playing": None})
    token, _ = _device(api, ["watch"])
    w = api.host_watch = sh.HostWatch(api, look_s=0.2, quiet_s=60)
    w.start()
    assert Client(api, token).call("GET", "/api/v1/host")[2]["playing"] is None
    cursor = f"{api.events.run}-{api.events._next - 1}"
    # A zap in the gap between the phone's initial GET and its subscription.
    box["state"] = _live("1")
    w.now()
    stream = Stream(api, token, {"Last-Event-ID": cursor} if reconnect else {})
    try:
        kind, first = stream.next(timeout=3)
        assert kind == "host.changed" and first["playing"]["stream"] == "1"
        if reconnect:
            assert stream.last_id and stream.last_id != cursor
        # A covered window may never see a first-frame signal. No manual poke.
        box["state"] = _live("2")
        kind, second = stream.next(timeout=3)
        assert kind == "host.changed" and second["playing"]["stream"] == "2"
        assert second["version"] > first["version"]
    finally:
        stream.close()


def test_the_window_s_own_signals_make_the_look_at_once(served):  # noqa: F811
    _home, api, host, _s = served
    box = _window(host, _live("1"))
    w = sh.HostWatch(api, look_s=60, quiet_s=60)
    api.host_watch = w
    w.start()
    try:
        w.now()
        seen = []
        api.events.publish = lambda kind, data=None: seen.append((kind, data))
        box["state"] = _live("2")
        t0 = time.monotonic()
        w.poke()
        assert wait_until(lambda: seen, 5) and time.monotonic() - t0 < 2
        assert seen[0][0] == "host.changed" and seen[0][1]["playing"]["stream"] == "2"
        assert json.dumps(seen)
    finally:
        w.stop()


# -- the window's side ---------------------------------------------------------------------------

def test_home_server_reaches_a_responsive_window_without_bridge_signals(monkeypatch):
    import threading

    qt = pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.ui import mw_remote, mw_server

    app = qt.QApplication.instance() or qt.QApplication([])
    window = _window_mixin()
    calls = []

    def handle(action, params):
        calls.append((action, threading.get_ident()))
        return window._server_do(action, params)

    bridge = mw_server._ServerBridge(handle)
    host = mw_server._WindowHost(window, bridge)
    monkeypatch.setattr(mw_remote, "_WAIT_S", 0.5)
    # Keep processing events normally, but drop the old signal to the window.
    bridge.blockSignals(True)
    replies = []

    def ask():
        try:
            replies.append(host.host_now())
            host.host_stop()
            replies.append(host.host_now())
        except TimeoutError:
            replies.append("timed out")

    worker = threading.Thread(target=ask)
    worker.start()
    while worker.is_alive():
        app.processEvents()
        worker.join(0.005)
    assert replies[0] == window._server_host_now()
    assert replies[1] == replies[0] and window.stopped == 1
    assert calls == [(action, threading.get_ident())
                     for action in ("host_now", "host_stop", "host_now")]

    # An unstarted Stop that already timed out must not take effect when
    # the event queue resumes.
    monkeypatch.setattr(mw_remote, "_WAIT_S", 0.05)
    worker = threading.Thread(target=lambda: pytest.raises(TimeoutError, host.host_stop))
    worker.start()
    worker.join(2)
    assert not worker.is_alive()
    app.processEvents()
    assert window.stopped == 1


def _window_mixin():
    pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.ui.mw_server import _ServerMixin

    class Player:
        current_url = "http://x/1.ts"
        _paused = True

    class W(_ServerMixin):
        def __init__(self):
            self.player = Player()
            self._last_playback = {"kind": "live", "item": {"stream_id": 7}}
            self.sessions = {("p1", "7")}
            self.played, self.stopped = [], 0
            own = self.sessions
            self._home = type("Srv", (), {"host": type("H", (), {
                "own_session": staticmethod(lambda pid, sid: object()
                                            if (pid, sid) in own else None)})()})()

        def _conn_player_source(self):
            return "p1"

        def _conn_source(self):
            return "p1"

        def _phone_do(self, action, params):
            self.played.append((action, params))
            if params["row"].get("stream_id") == 99:
                raise ValueError("no such channel")
            return {"ok": True}

        def _remote_media(self, name):
            assert name == "stop"
            self.stopped += 1
    return W()


def test_an_episode_s_buffer_is_told_once_its_picture_is_up():
    """Its head read, the player still on its way to where it starts: a
    device told of the buffer then asked for what was not there."""
    w = _window_mixin()
    _ended_film(w, ended=False)
    asked = []
    w._server_movie = type("Movie", (), {
        "url": w.player.current_url, "ident": "m_" + "0" * 24,
        "settled": lambda self, playing: asked.append(playing) or playing})()
    w.player._frame_told = False
    assert "buffer" not in w._server_do("host_now", {})["playing"]
    w.player._frame_told = True
    assert w._server_do("host_now", {})["playing"]["buffer"] == "m_" + "0" * 24
    assert asked == [False, True]


def _ended_film(w, ended=True):
    """The window's player holding a film on its last frame (mpv's
    keep-open): its address still loaded, its end seen."""
    w.player.current_url = "http://provider.example/movie/42.mkv"
    w.player._paused = True
    w.player._eof_seen = ended
    w.player.playback_position = lambda: 5400.0
    w._server_movie = None                  # closed as the film ended
    w._last_playback = {"kind": "movie", "url": w.player.current_url, "key": "42",
                        "item": {"stream_id": 42, "name": "The Film"}}


def test_a_film_that_played_to_its_end_is_no_longer_what_the_window_plays():
    """Held on its last frame the film kept the account: every device was
    told it played, a viewer was refused (409 host_playing) with nothing to
    join, and an idle start was refused - until someone pressed Stop at the
    server."""
    w = _window_mixin()
    _ended_film(w, ended=False)
    playing = sh.clean(w._server_do("host_now", {}))["playing"]
    assert playing["kind"] == "film" and playing["source"] == "p1", "while it plays, it is said"
    _ended_film(w)
    assert w._server_do("host_now", {}) == {"window": True, "playing": None}
    for kind in ("episode", "local", "recording"):
        w._last_playback["kind"] = kind
        assert w._server_do("host_now", {})["playing"] is None, kind
    # A live channel's end is the app's reconnect, never an idle window.
    w.player._eof_seen = True
    w._last_playback = {"kind": "live", "item": {"stream_id": 7}}
    assert sh.clean(w._server_do("host_now", {}))["playing"]["kind"] == "live"


def test_an_ended_film_holds_none_of_the_account_s_connections():
    from dopeiptv.core import connections
    w = _window_mixin()
    asked = []

    def uses(free_player=False, free_cell=None):
        asked.append(free_player)
        return [] if free_player else [connections.Use("player", "p1", w.player.current_url)]
    w._conn_uses = uses
    w._conn_by_account = lambda listed, pid: (listed, pid)
    _ended_film(w, ended=False)
    assert w._server_do("app_use", {"pid": "p1"})[0] == 1 and asked == [False]
    _ended_film(w)
    assert w._server_do("app_use", {"pid": "p1"}) == (0, []) and asked == [False, True]
    # A test reading a stream of the account is the app's own use meanwhile.
    w._conn_testing = lambda key: 1 if key == "p1" else 0
    assert w._server_do("app_use", {"pid": "p1"}) == (1, [])
    assert w._server_do("app_use", {"pid": "p2"})[0] == 0


def test_after_a_film_s_end_a_viewer_is_admitted_and_an_idle_start_is_taken(served):  # noqa: F811
    from dopeiptv.services import server_sessions
    _home, api, host, _s = served
    w = _window_mixin()
    _ended_film(w, ended=False)
    box = _window(host, None)
    host.host_now = lambda: w._server_do("host_now", {})
    viewer, dev = _device(api, ["watch"])
    asked = server_sessions.read_ask({"source": "p1", "stream": "1"})
    sessions = server_sessions.sessions_of(api)
    with pytest.raises(Exception) as refused:
        sessions._check_host(dev, asked)
    assert getattr(refused.value, "code", "") == "host_playing", repr(refused.value)
    control = Client(api, _device(api, ["watch", "control"])[0])
    play = {"source": "p1", "stream": "1"}
    assert control.call("POST", "/api/v1/host/play?if_idle=1", play)[2]["error"]["code"] == "conflict"
    _ended_film(w)
    sessions._check_host(dev, asked)            # no longer refused
    got = Client(api, viewer).call("GET", "/api/v1/host")[2]
    assert got["window"] is True and got["playing"] is None and "media" not in got
    assert control.call("POST", "/api/v1/host/play?if_idle=1", play)[0] == 200
    assert box["played"] == [("p1", "1", None)]


def test_the_window_says_what_its_player_plays_and_whether_it_is_private(monkeypatch):
    from dopeiptv.core import privacy
    w = _window_mixin()
    got = sh.clean(w._server_do("host_now", {}))
    assert got["playing"] == {"kind": "live", "source": "p1", "stream": "7", "private": False,
                              "paused": True, "shared": True}
    w.sessions.clear()
    assert w._server_do("host_now", {})["playing"]["shared"] is False
    monkeypatch.setattr(privacy, "playing_private", lambda: True)
    assert w._server_do("host_now", {})["playing"]["private"] is True
    w._last_playback = {"kind": "movie", "item": {"stream_id": 3}}
    assert w._server_do("host_now", {})["playing"]["kind"] == "other"
    w.player.current_url = None
    assert w._server_do("host_now", {}) == {"window": True, "playing": None}


def test_the_window_plays_the_app_s_channel_the_phone_remote_s_way():
    w = _window_mixin()
    row = {"stream_id": 7, "name": "Seven"}
    got = w._server_do("host_play", {"row": row, "answers": [{"q": "a", "i": 0}]})
    assert got == {"ok": True}
    assert w.played == [("_play", {"row": row, "answers": [{"q": "a", "i": 0}],
                                   "in_place": True})], \
        "the lists' filters, the kids door and the questions as the phone remote has them - " \
        "and the window left where it is, behind another or not"
    assert w._server_do("host_play", {"row": {"stream_id": 99}}) == {
        "ok": False, "note": "no such channel"}
    assert w._server_do("host_stop", {}) is True and w.stopped == 1


def test_another_source_s_channel_is_not_played_in_the_window():
    pytest.importorskip("PyQt6.QtWidgets")
    from dopeiptv.ui.mw_server import _WindowHost

    class Bridge:
        def __init__(self):
            self.asked = []

        def call(self, action, params):
            self.asked.append(action)
            return {"host_source": "p1", "host_client": None, "host_kids": None}.get(action)
    b = Bridge()
    host = _WindowHost(object(), b)
    assert host.host_play("p2", "1", None) == {"other_source": True}
    assert b.asked == ["host_source"], "nothing else asked of the window"
    assert host.host_play("p1", "1", None)["ok"] is False, "no client: no such channel"
    assert "host_play" not in b.asked


def test_a_film_opening_at_its_resume_point_is_said_there_never_at_0():
    """Switched to a film it had watched part of, the window's player
    opened it at its resume point while mpv still said 0: a device that
    joined then started at 0 and read the film's beginning, which the
    server never fetched - it spun for ever. Until it plays, the start it
    was asked for is where it is."""
    from dopeiptv.media.embedded import EmbeddedPlayer
    w = _window_mixin()
    _ended_film(w, ended=False)
    p = w.player
    p.position_or_start = lambda: EmbeddedPlayer.position_or_start(p)
    p._frame_told, p._asked_start = False, 2400.0
    p.playback_position = lambda: 0.0
    assert sh.clean(w._server_do("host_now", {}))["playing"]["position"] == 2400.0
    p._frame_told = True
    p.playback_position = lambda: 2403.5
    assert sh.clean(w._server_do("host_now", {}))["playing"]["position"] == 2403.5
    # A film opened from its start is said at 0 while it opens, as before.
    p._frame_told, p._asked_start = False, 0.0
    p.playback_position = lambda: 0.0
    assert sh.clean(w._server_do("host_now", {}))["playing"]["position"] == 0.0


def test_a_local_play_while_the_channel_list_loads_wins(served, monkeypatch):  # noqa: F811
    home, api, host, _s = served
    box = _window(host, {"window": True, "playing": None})
    token, _ = _device(api, ["watch", "control"])
    lookup = home.broadcast_channel

    def change(source, stream):
        box["state"] = _live("2")
        return lookup(source, stream)

    monkeypatch.setattr(home, "broadcast_channel", change)
    status, _, got = Client(api, token).call("POST", "/api/v1/host/play?if_idle=1",
                                            {"source": "p1", "stream": "1"})
    assert status == 409 and got["error"]["code"] == "conflict"
    assert not box["played"]


def test_the_window_rechecks_source_and_playback_as_the_command_arrives():
    w = _window_mixin()
    idle = {"window": True, "playing": None}
    for action in ("host_play", "host_title"):
        assert w._server_do(action, {"expected": idle}) == {"changed": True}
    assert w._server_do("host_play", {"source": "p2"}) == {"other_source": True}
    assert not w.played
