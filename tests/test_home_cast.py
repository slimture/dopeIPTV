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

    def _hs_account_sources(self, local):
        return set(), set()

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

    def refuse(paired, source, stream, receiver, private, replaces):
        asked.append((source, stream, receiver, private, replaces))
        raise sl.LinkError(sl.FULL, 503)

    monkeypatch.setattr(sw, "open_cast", refuse)
    with pytest.raises(LocalizedError) as e:
        w._hs_cast_open("Kitchen TV", ("pirat", "7", False), "s_old")
    assert e.value.key == "hsw_full_status"
    assert asked == [("pirat", "7", "192.168.1.60", False, "s_old")]
    monkeypatch.setattr(sw, "open_cast", lambda *a: (_ for _ in ()).throw(sl.LinkError(sl.INVALID)))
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
        def __init__(self, window, url, title, *a, **kw):
            opened.append((url, title, kw))

        def exec(self):
            return 0

    monkeypatch.setattr("dopeiptv.ui.cast_dialog.CastDialog", _Dialog)
    w = _W(scopes=("watch",), watch=False)
    w._cast_device = None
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


def _dialog(window, ctx):
    """CastDialog's own steps on a stand-in, each worker run at once."""
    from dopeiptv.ui.cast_dialog import CastDialog
    said = []
    d = types.SimpleNamespace(
        window=window, stream_title="News", codecs=[], start=0.0, duration=0.0,
        height=0, fps=0.0, url="", source="", said=said,
        _tracks_for=lambda name: (None, None), _quality_for=lambda name: "original",
        _expected=lambda name: {}, _keep_in=lambda c, a, s: None,
        _set_status=said.append, _banner=lambda device, title: said.append(("banner", device)),
        _cast_done=lambda n: said.append(("done", n)),
        _cast_failed=lambda msg: said.append(("failed", msg)))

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

    def _hs_cast_open(self, name, plan, replaces=""):
        self.steps.append(("open", name, plan, replaces))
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

    def refuse(name, plan, replaces=""):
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

    def open_then_stop(name, plan, replaces=""):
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
