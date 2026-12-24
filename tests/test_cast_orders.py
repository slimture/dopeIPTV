"""Cast, stop, search and another device in every order, on devices that take
their time (providers/cast_turn.py): one stream at a time, never one left on
a TV nothing here can stop - the account allows one connection."""
from __future__ import annotations

import itertools
import threading
import time
from types import SimpleNamespace as NS

import pytest

from dopeiptv.i18n import english
from dopeiptv.providers import casting, dlna, kodi
from dopeiptv.providers import chromecast as cc_mod
from dopeiptv.providers.cast_turn import CastStopped
from tests.cast_world import URL, Chromecast, Media, World

@pytest.fixture
def world():
    return World()


@pytest.fixture
def hub(world, monkeypatch):
    # The waits for a provider to notice, a verdict to come: a fiftieth.
    quick = NS(sleep=lambda s: time.sleep(s / 50), monotonic=time.monotonic, time=time.time)
    for mod in (cc_mod, dlna, kodi):
        monkeypatch.setattr(mod, "time", quick)
    names = ("Kitchen", "Living room")

    def search(timeout=None):
        time.sleep(0.03)
        return [Chromecast(world, n) for n in names], NS(stop_discovery=lambda: None)
    monkeypatch.setattr(cc_mod, "_pc", lambda: NS(get_chromecasts=search))
    monkeypatch.setattr(cc_mod, "_resolve_redirects", lambda url: (url, "video/mp4"))
    monkeypatch.setattr(cc_mod, "_probe_codecs", lambda url: [])
    monkeypatch.setattr(cc_mod.CastBridge, "available", staticmethod(lambda: False))
    monkeypatch.setattr(dlna, "ssdp_search", lambda timeout: [])
    monkeypatch.setattr(kodi.mdns, "browse", lambda *_a, **_k: [])

    d = dlna.DlnaManager()
    for n, tv in enumerate(names):
        d.set_extra(d.extra + [dlna.Renderer(
            name=tv, location=f"http://192.0.2.{20 + n}/d.xml",
            av_url=f"http://192.0.2.{20 + n}/av", av_type="av", rc_url="", rc_type="",
            udn=f"u{n}")])

    asked: dict[str, str] = {}

    def soap(url, _service, action, args, timeout=6.0, session=None):
        time.sleep(0.01)
        tv = "dlna " + url
        if action == "SetAVTransportURI":
            asked[tv] = dict(args)["CurrentURI"]
        elif action == "Play":
            world.play(tv, asked[tv])
        elif action == "Stop":
            world.stop(tv)
        return {"CurrentTransportState": "PLAYING" if tv in world.on else "STOPPED",
                "CurrentTransportStatus": "OK"}
    monkeypatch.setattr(dlna, "soap", soap)

    k = kodi.KodiManager()
    k.set_extra([kodi.KodiDevice(name=tv, host=f"192.0.2.{30 + n}", port=8080)
                 for n, tv in enumerate(names)])

    def call(method, params=None, timeout=6.0):
        time.sleep(0.01)
        dev = k.active
        if dev is None:
            return None
        if method == "Player.Open":
            world.play("kodi " + dev.host, params["item"]["file"])
        elif method == "Player.Stop":
            world.stop("kodi " + dev.host)
        return {"Player.GetActivePlayers":
                    [{"playerid": 1, "type": "video"}] if "kodi " + dev.host in world.on else [],
                "Player.GetProperties": {"speed": 1}}.get(method)
    monkeypatch.setattr(k, "_call", call)

    m = cc_mod.ChromecastManager()
    m.scan()
    h = casting.CastHub(chromecast=m, dlna=d, kodi=k)
    h._hand_out = lambda attach=True: {}        # the devices above stay listed
    h.scan()
    yield h
    h.shutdown()


def _cast(hub, name, url, out):
    try:
        out.append(hub.cast(name, url, "t"))
    except RuntimeError as e:
        out.append(str(e))


def _walk(hub, world, steps, gap: float) -> list:
    """*steps* begun *gap* apart, each on a thread of its own, as the window
    does; their answers, once all are in."""
    out: list = []
    threads = []
    for n, step in enumerate(steps):
        fn = {"stop": hub.stop, "search": hub.scan}.get(step)
        t = threading.Thread(target=fn) if fn else threading.Thread(
            target=_cast, args=(hub, step, URL % n, out))
        t.start()
        threads.append(t)
        time.sleep(gap)
    for t in threads:
        t.join(20)
        assert not t.is_alive()
    return out


CC, CC2 = "Kitchen", "Living room"


@pytest.mark.parametrize("gap", [0.0, 0.02, 0.05, 0.12])
@pytest.mark.parametrize("steps", sorted(set(itertools.permutations(
    (CC, CC2, "stop", "search"))) | {
        (CC, "stop", CC, "stop"), (CC, CC2, CC, "search"),
        (CC, "Kitchen (DLNA)", "stop", "search"), ("Kitchen (DLNA)", "Living room (DLNA)", "stop"),
        ("Kitchen (DLNA)", CC, "search"), ("Kitchen (Kodi)", "Living room (Kodi)", "stop"),
        ("Kitchen (Kodi)", "stop", "Living room (Kodi)"), (CC, "Kitchen (Kodi)", CC2)}))
def test_one_stream_whatever_the_order(hub, world, steps, gap):
    _walk(hub, world, steps, gap)
    if gap == 0.0 and "stop" in steps:
        # Begun at the same moment, which came first is anybody's guess: what
        # is held to is one stream, and a Stop that ends it.
        assert world.most <= 1 and len(world.on) == (hub.active is not None), world.log
    else:
        last = [s for s in steps if s != "search"][-1]
        playing = 0 if last == "stop" else 1
        assert len(world.on) == playing and world.most <= 1, world.log
        assert (hub.active is not None) == bool(playing)
        if playing:
            assert hub.active.name == last.split(" (")[0]
    hub.stop()
    assert not world.on, world.log


@pytest.mark.parametrize("name", [CC, "Kitchen (DLNA)", "Kitchen (Kodi)"])
def test_moving_to_another_device_ends_the_first(hub, world, name):
    other = name.replace("Kitchen", "Living room")
    assert hub.cast(name, URL % 1, "t") == name
    first = set(world.on)
    assert hub.cast(other, URL % 1, "t") == other
    assert len(world.on) == 1 and not first & set(world.on) and world.most == 1
    hub.stop()
    assert not world.on


def test_a_search_leaves_the_running_cast_in_hand(hub, world):
    hub.cast(CC, URL % 1, "t")
    device = hub.active
    for _ in range(3):
        assert CC2 in hub.scan() and CC in hub.chromecast.labels()
        assert hub.active is device and device.connected
        assert len(hub.chromecast._rounds) <= 2        # the browsers do not pile up
    hub.stop()
    assert not world.on


def test_stop_during_a_search_does_not_wait_for_it(hub, world, monkeypatch):
    hub.cast(CC, URL % 1, "t")
    begun, go = threading.Event(), threading.Event()

    def search(timeout=None):
        begun.set()
        go.wait(10)
        return [], NS(stop_discovery=lambda: None)
    monkeypatch.setattr(cc_mod, "_pc", lambda: NS(get_chromecasts=search))
    t = threading.Thread(target=hub.chromecast.scan)
    t.start()
    assert begun.wait(5)
    hub.stop()
    assert not world.on and hub.active is None
    go.set()
    t.join(5)


@pytest.mark.parametrize("name", [CC, "Kitchen (DLNA)", "Kitchen (Kodi)"])
def test_stop_while_it_starts_is_no_refusal(hub, world, name, monkeypatch):
    """The TV's CANCELLED is this app's own Stop: nothing is converted, and
    nothing is tried again."""
    looked: list = []
    monkeypatch.setattr(cc_mod, "_probe_codecs", lambda url: looked.append(url) or [])
    monkeypatch.setattr(Media, "block_until_active",
                        lambda self, timeout=None: (self.loaded.wait(timeout), hub.stop()))
    for mgr in (hub.dlna, hub.kodi):
        monkeypatch.setattr(mgr, "_wait_for_playing",
                            lambda mgr=mgr: (hub.stop(), mgr.turn.check()))
    out: list = []
    _cast(hub, name, URL % 1, out)
    assert out == [english("cast_stopped")]
    assert not world.on and hub.active is None and not looked


def test_the_last_streams_cancelled_is_no_refusal_of_the_new_one(hub, world):
    hub.cast(CC, URL % 1, "t")
    hub.stop()
    assert hub.cast(CC, URL % 2, "t") == CC
    assert world.on == {CC: URL % 2}


def test_what_a_tv_plays_of_its_own_is_never_stopped(hub, world):
    """Stopped before anything was given to it."""
    world.play("dlna http://192.0.2.20/av", "its own")
    real = hub.turn.check
    hub.turn.check = lambda: (hub.turn.cancel(), real())[1]
    out: list = []
    _cast(hub, "Kitchen (DLNA)", URL % 1, out)
    del hub.turn.check
    assert world.on == {"dlna http://192.0.2.20/av": "its own"}, (out, world.log)
    world.on.clear()


def test_a_goodbye_from_the_tv_it_left_is_not_the_new_ones(hub, world):
    hub.cast(CC, URL % 1, "t")
    m = hub.chromecast
    old = m.active._dope_watch
    hub.cast(CC2, URL % 1, "t")
    m.state, m.last_position = "PLAYING/None", 12.0
    old.new_media_status(NS(player_state="IDLE", idle_reason="CANCELLED", current_time=900.0,
                            media_session_id=1))
    assert m.state == "PLAYING/None" and m.last_position == 12.0


@pytest.mark.parametrize("name", [CC, "Kitchen (DLNA)", "Kitchen (Kodi)"])
def test_a_stop_ends_what_was_there_never_the_cast_begun_after_it(hub, world, name):
    """The Stop is held on its way to the TV while a new cast begins: the new
    one waits for it and plays, and what played before is gone."""
    hub.cast(name, URL % 1, "t")
    turn, real = hub.turn, hub.turn.stopping
    at, go = threading.Event(), threading.Event()

    def stopping(*a, **k):
        if threading.current_thread() is stopper:
            at.set()
            assert go.wait(10)
        return real(*a, **k)
    turn.stopping = stopping
    stopper = threading.Thread(target=hub.stop)
    stopper.start()
    assert at.wait(10)
    out: list = []
    other = name.replace("Kitchen", "Living room")
    caster = threading.Thread(target=_cast, args=(hub, other, URL % 2, out))
    caster.start()
    caster.join(0.3)
    # (A Kodi's address carries the user agent after it.)
    begun_early = any(u.startswith(URL % 2) for u in world.on.values())
    go.set()
    for t in (stopper, caster):
        t.join(10)
        assert not t.is_alive()
    assert not begun_early
    assert out == [other] and hub.active is not None
    assert [u.split("|")[0] for u in world.on.values()] == [URL % 2]
    assert world.most == 1, world.log


def test_a_cast_waiting_for_a_stop_is_called_off_by_the_next_stop_and_never_waits_for_good(hub):
    turn = type(hub.turn)()
    turn.ENDING_S = 0.2
    held, go, got = threading.Event(), threading.Event(), []

    def ending():
        with turn.ending():
            held.set()
            go.wait(10)

    def take():
        try:
            with turn.take():
                got.append("began")
        except CastStopped:
            got.append("stopped")
    stopper = threading.Thread(target=ending)
    stopper.start()
    assert held.wait(10)
    take()                              # a Stop that hangs: gone on without
    turn.ENDING_S = 30.0
    caster = threading.Thread(target=take)
    caster.start()
    while not turn.busy():
        time.sleep(0.005)
    turn.cancel()
    caster.join(10)
    assert got == ["began", "stopped"]
    go.set()
    stopper.join(10)
