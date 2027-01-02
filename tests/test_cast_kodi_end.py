"""A title played to its end on a Kodi is not one stopped there: the next
episode follows, as on the other TVs. And a TV that plays a title as it is
says how long it is - the card's timeline and the resume point need it."""
from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from dopeiptv.providers import casting, dlna, kodi
from dopeiptv.ui import mw_cast


@pytest.fixture
def tv():
    k = kodi.KodiManager()
    k.active = kodi.KodiDevice(name="K", host="192.0.2.5", port=8080)
    k.answers = {"Player.GetActivePlayers": [{"playerid": 1, "type": "video"}],
                 "Player.GetProperties": {"speed": 1, "time": {"minutes": 44, "seconds": 50},
                                          "totaltime": {"minutes": 45}}}
    k._call = lambda method, *a, **kw: k.answers.get(method)
    hub = casting.CastHub(kodi=k)
    hub._current = k
    return hub


def _window(hub, kind):
    class W(mw_cast._CastMixin):
        pass
    w = W()
    w.cast, w._cast_device, w.did = hub, "K (Kodi)", []
    w._cast_ctx = {"kind": kind, "group": "x", "key": 1, "title": "T"}
    w._cast_reports_end = lambda: w.did.append("told")
    w._trakt_stop_current = w._simkl_stop_current = lambda: None
    w._ms_leave = lambda ended=False: None
    w._autoplay_next_episode = w._has_next_episode = lambda: True
    w._advance_to_next_episode = lambda: w.did.append("next") or True
    w.resume = NS(record=lambda g, k, p, d, item=None: w.did.append(("kept", round(p), round(d))))
    w.show_cast_strip = lambda device, *a: w.did.append(("card", device))
    return w


def _gone(k):
    k.answers["Player.GetActivePlayers"] = []
    missing = 0
    for n in range(1, kodi.GONE_AFTER + 1):
        missing = k._poll(n, missing)


def _played_to(k, minutes, seconds=0):
    k.answers["Player.GetProperties"]["time"] = {"minutes": minutes, "seconds": seconds}
    k._poll(1, 0)


def test_the_next_episode_follows_one_played_to_its_end(tv):
    _played_to(tv.kodi, 44, 50)
    _gone(tv.kodi)
    assert tv.state == "IDLE/FINISHED" and tv.active is not None and not tv.ended_elsewhere()
    w = _window(tv, "episode")
    assert not w._cast_ended_there() and w._cast_title_ended()
    assert w.did == [("kept", 2700, 2700), "next"]


def test_a_film_at_its_end_ends_the_cast_as_before(tv):
    _played_to(tv.kodi, 44, 50)
    _gone(tv.kodi)
    w = _window(tv, "movie")
    assert w._cast_ended_there() and tv.active is None
    assert w.did[-1] == ("card", None)


@pytest.mark.parametrize("kind", ["episode", "movie"])
def test_one_stopped_with_kodi_s_own_remote_ends_the_cast(tv, kind):
    _played_to(tv.kodi, 20)
    _gone(tv.kodi)
    assert tv.ended_elsewhere() and tv.active is None
    w = _window(tv, kind)
    assert w._cast_ended_there() and "next" not in w.did
    assert w.did[0][0] == "kept" and w.did[0][2] == 2700, "how far it got is kept"


def test_the_length_the_tv_says_is_the_title_s(tv):
    _played_to(tv.kodi, 20)
    w = _window(tv, "movie")
    assert tv.duration == 0.0 and w._cast_length() == 2700.0
    w._cast_ctx.update(kind="live", sid=7)
    assert w._cast_length() == 0.0, "a channel's buffer is no length"


def test_a_dlna_tv_says_its_length_too(monkeypatch):
    d = dlna.DlnaManager()
    d.active = dlna.Renderer(name="L", location="http://192.0.2.6/d.xml", av_url="http://192.0.2.6/av",
                             av_type="av", rc_url="", rc_type="", udn="u")
    monkeypatch.setattr(dlna, "soap", lambda *a, **k: {
        "CurrentTransportState": "PLAYING", "RelTime": "0:20:00", "TrackDuration": "1:30:00"})
    d._poll(1)
    hub = casting.CastHub(dlna=d)
    hub._current = d
    assert _window(hub, "movie")._cast_length() == 5400.0
    assert abs(hub.position() - 1200.0) < 5


@pytest.mark.parametrize("late", ["Player.GetActivePlayers", "Player.GetProperties", "Player.GetItem"])
def test_an_answer_about_the_last_cast_ends_no_new_one(tv, late):
    """The watcher of the cast before, its question still out as the next one
    began, took the old file for the new cast's - and the next look ended it
    as "something else plays on Kodi" while it played on."""
    k = tv.kodi
    k.answers["Player.GetItem"] = {"item": {"file": "http://x/old.ts"}}
    call = k._call

    def slow(method, *a, **kw):
        got = call(method, *a, **kw)
        if method == late:              # the next cast, as cast() begins one
            k._poll_gen += 1
            k.state, k._file, k._played, k._track_length = "", "", False, 0.0
            k._call = call
            k.answers["Player.GetItem"] = {"item": {"file": "http://x/new.ts"}}
        return got
    k._call = slow
    k._poll(0, 0, k._poll_gen)
    assert k._file == "" and k.state == "" and not k._played
    k._poll(0, 0, k._poll_gen)
    k._poll(4, 0, k._poll_gen)
    assert k._file == "http://x/new.ts" and k.active is not None and not k.gone


def test_a_dlna_tv_s_answer_about_the_last_cast_is_left(monkeypatch):
    d = dlna.DlnaManager()
    d.active = dlna.Renderer(name="L", location="http://192.0.2.6/d.xml", av_url="http://192.0.2.6/av",
                             av_type="av", rc_url="", rc_type="", udn="u")

    def soap(*_a, **_k):
        d._poll_gen += 1                # the next cast begins
        return {"CurrentTransportState": "PLAYING", "RelTime": "0:20:00"}
    monkeypatch.setattr(dlna, "soap", soap)
    d._poll(1, d._poll_gen)
    assert d.state == "" and not d._played and d.last_position == 0.0
