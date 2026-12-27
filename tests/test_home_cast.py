"""A channel watched through the paired home server goes to a TV on the
server's connection to it (ui/mw_home_cast.py; the server's side is
tests/test_server_cast.py): the cast window takes that way before anything
of the provider's - a device that only watches casts too -, the server's
cast is opened while the player here still holds the channel, then the
player lets go and the TV is given the server's address; a change of
channel on the TV replaces the server's cast there, a cast of the
provider's own ends it first, and the cast's end ends it. None of it is
counted as a connection of this computer's own."""
from __future__ import annotations

import os
import types

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from dopeiptv.core import server_link as sl
from dopeiptv.core import server_watch as sw
from dopeiptv.i18n import LocalizedError, tr
from dopeiptv.ui import mw_home_cast
from dopeiptv.ui.mw_home_cast import _HomeCastMixin

URL = "http://192.168.1.2:5004/cast/" + "A" * 43 + ".ts"


class _Settings:
    def __init__(self, **values):
        self.values = values

    def value(self, key, default=None):
        return self.values.get(key, default)


class _Paired:
    def __init__(self, *scopes):
        self.scopes = set(scopes)

    def may(self, what):
        return what in self.scopes


class _Hub:
    def __init__(self, feed=(), where=None):
        self.feed, self.where_of = set(feed), where or {}

    def takes_feed(self, name):
        return name in self.feed

    def where(self, name):
        return self.where_of.get(name, "")


class _W(_HomeCastMixin):
    """The window as the mixin sees it."""

    def __init__(self, scopes=("watch", "control"), watch=True, served=("pirat",)):
        self.paired = _Paired(*scopes)
        self.settings = _Settings(**({} if watch else {sl.K_WATCH: "false"}))
        self.served = set(served)
        self.cast = _Hub(feed={"Living room"}, where={"Kitchen TV": "192.168.1.60"})
        self.ended: list = []

    def _hs_paired(self):
        return self.paired

    def _cast_source_of(self, source_id=None):
        return str(source_id or "pirat")

    matches: set = set()
    playlist_store = None

    def _hs_account_sources(self, local):
        return set(), set(self.matches)

    def _hs_live_source(self, local):
        return local

    def _hs_served(self):
        return self.served

    def _item_key(self, it):
        return f"live:{it.get('stream_id')}"

    def _hsw_end_soon(self, sids, at_once=False):
        self.ended.append((list(sids), at_once))


CHANNEL = {"stream_id": 7, "name": "News", "_kind": "live"}


@pytest.fixture(autouse=True)
def _online(monkeypatch):
    from dopeiptv.core import offline
    monkeypatch.setattr(offline, "on", lambda: False)


# -- which channels go through the server -----------------------------------------

def test_a_channel_watched_through_the_server_is_cast_through_it():
    assert _W()._hs_cast_plan(CHANNEL) == ("pirat", "7", False)


def test_a_device_that_only_watches_casts_through_it_whatever_the_switch():
    w = _W(scopes=("watch",), watch=False)
    assert w._hs_cast_plan(CHANNEL) == ("pirat", "7", False)


@pytest.mark.parametrize("change", ["unpaired", "no_watch", "switch_off", "not_served",
                                    "no_stream", "offline"])
def test_otherwise_the_provider_s_as_before(change, monkeypatch):
    w = _W(scopes=("control",) if change == "no_watch" else ("watch", "control"),
           watch=change != "switch_off", served=() if change == "not_served" else ("pirat",))
    if change == "unpaired":
        w.paired = None
    if change == "offline":
        from dopeiptv.core import offline
        monkeypatch.setattr(offline, "on", lambda: True)
    it = {"name": "News"} if change == "no_stream" else CHANNEL
    assert w._hs_cast_plan(it) is None


def test_what_plays_privately_is_cast_privately(monkeypatch):
    from dopeiptv.core import privacy
    monkeypatch.setattr(privacy, "playback_private", lambda kind, key: key == "live:7")
    assert _W()._hs_cast_plan(CHANNEL) == ("pirat", "7", True)


# -- who reads it ---------------------------------------------------------------------

def test_a_chromecast_s_converter_here_reads_it_a_tv_at_its_own_address():
    w = _W()
    assert w._hs_cast_receiver("Living room") == sw.HERE
    assert w._hs_cast_receiver("Kitchen TV") == "192.168.1.60"
    with pytest.raises(LocalizedError):
        w._hs_cast_receiver("Nowhere")


def test_the_server_s_refusal_is_said_in_its_own_words(monkeypatch):
    w = _W()
    asked = []

    def refuse(paired, source, stream, receiver, private, replaces, **title):
        asked.append((source, stream, receiver, private, replaces))
        raise sl.LinkError(sl.FULL, 503)

    monkeypatch.setattr(sw, "open_cast", refuse)
    w._hs_cast_sid = "s_old"
    with pytest.raises(LocalizedError) as e:
        w._hs_cast_open("Kitchen TV", ("pirat", "7", False))
    assert e.value.key == "hsw_full_status"
    assert asked == [("pirat", "7", "192.168.1.60", False, "s_old")]
    assert w._hs_cast_sid == "s_old"           # a refusal changes nothing
    monkeypatch.setattr(sw, "open_cast",
                        lambda *a, **k: (_ for _ in ()).throw(sl.LinkError(sl.INVALID)))
    with pytest.raises(LocalizedError) as e:
        w._hs_cast_open("Kitchen TV", ("pirat", "7", False))
    assert e.value.key == "cast_err_server" and tr("cast_err_server")


def test_the_server_s_cast_is_ended_once_with_the_cast(monkeypatch):
    w = _W()
    w._hs_cast_took(sw.Cast("s_1", URL))
    assert w._hs_cast_sid == "s_1"
    w._hs_cast_end()
    w._hs_cast_end()
    assert w.ended == [(["s_1"], True)] and w._hs_cast_sid == ""
    ended = []
    monkeypatch.setattr("dopeiptv.ui.mw_home_watch._end_all",
                        lambda paired, sids, at_once=False: ended.append((sids, at_once)))
    w._hs_cast_took(sw.Cast("s_2", URL))
    w._hs_cast_drop()
    w._hs_cast_drop()
    assert ended == [(["s_2"], True)] and w._hs_cast_sid == ""


# -- the cast window ------------------------------------------------------------------

def test_the_cast_window_goes_through_the_server_before_the_viewer_s_refusal():
    import inspect
    from dopeiptv.ui import mw_cast
    src = inspect.getsource(mw_cast._CastMixin._open_cast_dialog)
    assert src.index("_hs_cast_via") < src.index("_hsw_viewer_direct")
    zap = inspect.getsource(mw_cast._CastMixin._cast_zap)
    assert zap.index("_hs_cast_zap") < zap.index("_hsw_viewer_direct")


def test_the_cast_window_is_opened_on_the_server_s_way(monkeypatch):
    opened = []

    class _Dialog:
        def __init__(self, window, url, title, *a, ctx=None, **kw):
            opened.append((url, title, kw))
            self.window, self.ctx = window, ctx

        def exec(self):
            self.window._cast_ctx = self.ctx        # Cast pressed
            return 0

    monkeypatch.setattr("dopeiptv.ui.cast_dialog.CastDialog", _Dialog)
    w = _W(scopes=("watch",), watch=False)
    w._cast_device, w._cast_ctx = None, {}
    w._cast_window_closed = lambda ctx, old: None
    calls = []
    w._cast_drop_feed = lambda ending=False: calls.append("feed")
    w._cast_release_buffer = lambda ctx=None: calls.append("buffer")
    w._cast_route_from = lambda src, outside=False: calls.append(("route", src, outside))
    w._local_codecs = lambda: []
    w._local_audio_index = lambda: 0
    w._local_tracks = lambda it: {}
    assert w._hs_cast_via(CHANNEL)
    assert opened == [("", "News", {"probe": False, "live": True})]
    assert ("route", "pirat", True) in calls
    ctx = w._cast_ctx
    assert ctx["server"] == ("pirat", "7", False) and ctx["feed"] is None and not ctx["archive"]
    assert _W(served=())._hs_cast_via(CHANNEL) is False


def _dialog(window, ctx, live=True, as_is=False):
    """CastDialog's own steps on a stand-in, each worker run at once."""
    from dopeiptv.ui.cast_dialog import CastDialog
    said = []
    d = types.SimpleNamespace(
        window=window, stream_title="News", codecs=[], start=0.0, duration=0.0,
        height=0, fps=0.0, url="", source="", said=said, live=live,
        _plays_as_is=lambda name: as_is,
        _tracks_for=lambda name: (None, None), _quality_for=lambda name: "original",
        _expected=lambda name: {}, _keep_in=lambda c, a, s: None,
        _set_status=said.append, _banner=lambda device, title: said.append(("banner", device)),
        _cast_done=lambda n: said.append(("done", n)),
        _cast_failed=lambda msg: said.append(("failed", msg)),
        ctx=ctx, _gen=-1, _sent=None, _quick="", _trouble=said.append, _ctx=lambda: ctx, _wanted=lambda gen: None)
    d._take = lambda: CastDialog._take(d)
    d._send = lambda work, back: CastDialog._send(d, work, back)

    def later(fn, done, fail=None):
        try:
            got = fn()
        except Exception as e:  # noqa: BLE001
            (fail or (lambda _m: None))(str(e))
            return
        done(got)
    d._later = later
    CastDialog._cast_through_server(d, "Kitchen TV", "send", ctx)
    return d


class _Win(_W):
    def __init__(self):
        super().__init__()
        self.steps: list = []
        self._cast_device = None
        hub = self.cast
        steps = self.steps

        def cast(name, url, title, codecs, audio, subs, start, duration, settle, source,
                 quality, height, fps, dvr, **more):
            steps.append(("cast", name, url, settle, source, dvr))
            return name                 # CastHub.cast: the device it went to
        hub.cast = cast

    def _hs_cast_open(self, name, plan):
        self.steps.append(("open", name, plan, self._hs_cast_sid))
        return sw.Cast("s_new", URL)

    def stop_local_playback_for_cast(self):
        self.steps.append("stop here")
        return True


def test_the_server_s_cast_first_then_the_player_lets_go_then_the_tv():
    w = _Win()
    w._hs_cast_sid = "s_old"
    ctx = {"server": ("pirat", "7", False)}
    d = _dialog(w, ctx)
    assert w.steps == [("open", "Kitchen TV", ("pirat", "7", False), "s_old"),
                       "stop here",
                       ("cast", "Kitchen TV", URL, False, URL, False)]
    assert w._hs_cast_sid == "s_new" and d.url == d.source == URL
    assert ctx["row_url"] == ctx["row_source"] == URL
    assert ("done", "Kitchen TV") in d.said


def test_a_refusal_changes_nothing_and_keeps_a_running_cast():
    w = _Win()
    w._cast_device = "Kitchen TV"

    def refuse(name, plan):
        raise LocalizedError("hs_err_busy")
    w._hs_cast_open = refuse
    d = _dialog(w, {"server": ("pirat", "7", False)})
    assert w.steps == []                     # the player here plays on
    assert not any(isinstance(s, tuple) and s[0] == "banner" for s in d.said)
    w._cast_device = None
    d = _dialog(w, {"server": ("pirat", "7", False)})
    assert ("banner", None) in d.said


# -- a change of channel on the TV ----------------------------------------------------

def _zapper(w):
    from dopeiptv.ui import mw_cast
    w._cast_zap_gen = 3
    w._cast_on_airplay = lambda: False
    w._cast_plays_as_is = lambda device: True
    w._hs_cast_zap_open = types.MethodType(_HomeCastMixin._hs_cast_zap_open, w)
    w._cast_zap_work = types.MethodType(mw_cast._CastMixin._cast_zap_work, w)
    return w


def test_the_tv_changes_channel_on_the_server_s_connection():
    w = _zapper(_Win())
    w._hs_cast_sid = "s_old"
    ctx = {"server": ("pirat", "8", False), "kind": "live", "title": "Sport"}
    assert w._cast_zap_work("Kitchen TV", ctx, "original", True, 3) == 3
    assert w.steps == [("open", "Kitchen TV", ("pirat", "8", False), "s_old"),
                       ("cast", "Kitchen TV", URL, False, URL, False)]
    assert ctx["url"] == ctx["row_url"] == URL and w._hs_cast_sid == "s_new"


def test_a_cast_stopped_while_the_server_opened_lets_its_cast_go(monkeypatch):
    w = _zapper(_Win())
    dropped = []
    w._hs_cast_drop = lambda sid=None: dropped.append(sid)

    def open_then_stop(name, plan):
        w._cast_zap_gen += 1
        return sw.Cast("s_late", URL)
    w._hs_cast_open = open_then_stop
    with pytest.raises(LocalizedError):
        w._cast_zap_work("Kitchen TV", {"server": ("pirat", "8", False)}, "original", False, 3)
    assert dropped == ["s_late"] and w.steps == []


def test_the_provider_s_stream_in_its_place_ends_the_server_s_cast_first():
    w = _zapper(_Win())
    w._hs_cast_drop = lambda sid=None: w.steps.append("server's cast ended")
    ctx = {"kind": "live", "url": "http://provider.invalid/live/9.m3u8", "title": "Film"}
    w._cast_zap_work("Kitchen TV", ctx, "original", False, 3)
    assert w.steps[0] == "server's cast ended" and w.steps[1][0] == "cast"


def test_the_cast_s_end_ends_the_server_s_cast():
    import inspect
    from dopeiptv.ui import mw_cast
    src = inspect.getsource(mw_cast._CastMixin.show_cast_strip)
    head = src[src.index("if not device:"):src.index("elif ")]
    assert "_hs_cast_end" in head


def test_the_server_s_cast_is_no_connection_of_this_computer_s(monkeypatch):
    from dopeiptv.ui.mw_connections import _ConnectionsMixin
    w = types.SimpleNamespace(cast=types.SimpleNamespace(active=object()),
                              _cast_ctx={"kind": "live", "server": ("pirat", "7", False),
                                         "row_url": URL})
    assert _ConnectionsMixin._conn_casting(w) is False
    w._cast_ctx = {"kind": "live", "row_url": "http://provider.invalid/live/7.ts"}
    assert _ConnectionsMixin._conn_casting(w) is True


def test_a_stall_is_sent_again_without_a_question_about_the_account():
    from dopeiptv.ui.mw_cast_watch import _CastWatchMixin
    w = types.SimpleNamespace(_conn_uses=lambda **k: 1 / 0)
    assert _CastWatchMixin._cast_room_for_retry(w, {"server": ("pirat", "7", False)})


def test_its_words_are_in_every_language():
    import glob
    import json
    for f in glob.glob(os.path.join(os.path.dirname(mw_home_cast.__file__), "..", "locale",
                                    "*.json")):
        assert json.load(open(f, encoding="utf-8")).get("cast_err_server"), f


# -- films and episodes ---------------------------------------------------------------

class _Store:
    def __init__(self, kind="xtream"):
        self.kind = kind

    def get(self, sid):
        return {"id": sid, "kind": self.kind}


FILM = {"stream_id": 42, "name": "A film", "_kind": "movie"}
EPISODE = {"id": 901, "name": "Pilot", "_kind": "episode", "series_id": 9}


def _titled(**kw):
    w = _W(**kw)
    w.matches = {"pirat"}
    w.playlist_store = _Store()
    return w


def test_a_film_or_an_episode_the_server_s_account_has_is_cast_through_it():
    w = _titled()
    assert w._hs_cast_title_plan(FILM, "movie") == mw_home_cast.TitlePlan("pirat", "42", "", False)
    assert w._hs_cast_title_plan(EPISODE, "episode") == mw_home_cast.TitlePlan(
        "pirat", "901", "9", False)
    w.series_ctx = {"series_id": 11}
    assert w._hs_cast_title_plan({"id": 5, "_kind": "episode"}, "episode").series == "11"
    assert _titled(scopes=("watch",), watch=False)._hs_cast_title_plan(FILM, "movie")


@pytest.mark.parametrize("change", ["not_matched", "m3u", "live", "no_id", "switch_off"])
def test_otherwise_a_title_is_the_provider_s(change):
    w = _titled(watch=change != "switch_off")
    if change == "not_matched":
        w.matches = set()
    if change == "m3u":
        w.playlist_store = _Store("m3u")
    kind = "live" if change == "live" else "movie"
    it = {"name": "A film"} if change == "no_id" else FILM
    assert w._hs_cast_title_plan(it, kind) is None


def test_a_title_s_cast_takes_the_place_of_the_film_played_here(monkeypatch):
    w = _titled()
    asked = []

    def opened(paired, source, stream, receiver, private, replaces, **title):
        asked.append((source, receiver, replaces, title))
        return sw.Cast("s_film", URL)
    monkeypatch.setattr(sw, "open_cast", opened)
    w._hsw_direct = types.SimpleNamespace(file=True, sid="s_here")
    plan = mw_home_cast.TitlePlan("pirat", "42", "", False)
    assert w._hs_cast_open("Kitchen TV", plan).session == "s_film"
    assert asked == [("pirat", "192.168.1.60", "s_here", {"film": "42", "series": ""})]


def test_a_cast_of_the_other_kind_is_let_go_first(monkeypatch):
    w = _titled()
    order = []
    monkeypatch.setattr("dopeiptv.ui.mw_home_watch._end_all",
                        lambda paired, sids, at_once=False: order.append(("end", sids)))
    monkeypatch.setattr(sw, "open_cast", lambda *a, **k: order.append(("open", a[5])) or
                        sw.Cast("s_film", URL))
    w._hs_cast_took(sw.Cast("s_live", URL), file=False)
    w._hs_cast_open("Kitchen TV", mw_home_cast.TitlePlan("pirat", "42", "", False))
    assert order == [("end", ["s_live"]), ("open", "")]
    w._hs_cast_took(sw.Cast("s_film", URL), file=True)
    order.clear()
    w._hs_cast_open("Kitchen TV", mw_home_cast.TitlePlan("pirat", "43", "", False))
    assert order == [("open", "s_film")]       # the same kind: replaced there


def test_a_film_cast_through_the_server_is_told_its_length(monkeypatch):
    monkeypatch.setattr("dopeiptv.ui.cast_dialog.probe_tracks",
                        lambda url: {"duration": 5400.0} if url == URL else {})
    w = _Win()
    ctx = {"server": mw_home_cast.TitlePlan("pirat", "42", "", False)}
    d = _dialog(w, ctx, live=False)
    assert d.duration == 5400.0 and ctx["duration"] == 5400.0
    assert w._hs_cast_file is True
    looked = []
    monkeypatch.setattr("dopeiptv.ui.cast_dialog.probe_tracks", lambda url: looked.append(url))
    _dialog(_Win(), {"server": mw_home_cast.TitlePlan("pirat", "42", "", False)},
            live=False, as_is=True)
    assert looked == []                        # a TV or a Kodi plays it as it is


def test_the_server_is_asked_for_the_title_and_its_answer_checked(monkeypatch):
    sent = []

    def answer(paired, method, path, body, **kw):
        sent.append(body)
        return {"session": "s_" + "1" * 20, "kind": "film", "source": "pirat", "film": "42",
                "cast_url": URL}
    monkeypatch.setattr(sl, "request", answer)
    monkeypatch.setattr(sw, "read_opened",
                        lambda a: types.SimpleNamespace(session=a["session"], direct=False))
    got = sw.open_cast(object(), "pirat", "", "192.168.1.60", film="42")
    assert got.url == URL and "stream" not in sent[0] and sent[0]["film"] == "42"
    with pytest.raises(sl.LinkError):
        sw.open_cast(object(), "pirat", "", "192.168.1.60", film="43")


def test_the_cast_window_and_the_title_zap_take_the_server_s_way_first():
    import inspect
    from dopeiptv.ui import mw_cast
    src = inspect.getsource(mw_cast._CastMixin._open_cast_dialog)
    assert src.index("_hs_cast_title_plan") < src.index("_hsw_viewer_direct")
    zap = inspect.getsource(mw_cast._CastMixin._cast_zap)
    assert zap.index("_hs_cast_title_plan") < zap.index("_hsw_viewer_direct")
