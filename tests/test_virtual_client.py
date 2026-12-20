"""Shared TV through the pinned API, guide and in-app relay."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import replace
from types import SimpleNamespace

import pytest

from dopeiptv.core import optional_tools, privacy, profiles, server_link as sl, virtual_channels as vc
from dopeiptv.core.server_relay import Relay
from tests import test_server_link as link
from tests import test_virtual_channels as local

served, server = link.served, link.server
window, channel = local.window, local.channel


def test_only_the_shared_current_slot_plays_through_the_relay(server, channel, tmp_path):
    api, _, _ = server
    paired = link._paired(api, "watch")
    settings = api.store.settings
    settings.setValue("local_dirs", json.dumps([str(tmp_path)]))
    owner = profiles.PinnedSettings(settings, "me")
    channel = replace(channel, start=int(time.time()) - 31)
    assert vc.save(owner, [channel])
    assert sl.virtual_channels(paired) == []
    assert vc.save(owner, [replace(channel, shared=True)])
    shared, = sl.virtual_channels(paired)
    first, following = shared.slots[:2]
    assert (shared.name, first.title, following.title) == ("Sunday", "A", "B")
    assert str(tmp_path) not in repr(shared)
    assert 31 <= time.time() - first.start < 36
    relay = Relay(paired)
    try:
        url = relay.virtual_url(first.ident, first.fmt)
        assert paired.token not in url and "A.mp4" not in url
        req = urllib.request.Request(url, headers={"Range": "bytes=4-7"})
        with link.OPENER.open(req, timeout=5) as reply:
            assert reply.status == 206 and reply.read() == b"ftyp"
        with link.OPENER.open(urllib.request.Request(url, method="HEAD"), timeout=5) as reply:
            assert reply.status == 200 and not reply.read()
        for bad in (url.replace(relay.key, "A" * 32), url.replace(first.ident, following.ident),
                    url.replace(".mp4", ".m3u8")):
            with pytest.raises(urllib.error.HTTPError) as err:
                link.OPENER.open(bad, timeout=5)
            assert err.value.code == 404
        assert vc.save(owner, [channel])
        with pytest.raises(urllib.error.HTTPError) as err:
            link.OPENER.open(url, timeout=5)
        assert err.value.code == 404
    finally:
        relay.close()


def _guide(now=35):
    return {"now": now, "items": [{"id": "a" * 32, "name": "TV\u202e",
            "guide": [{"title": "First", "start": 10, "end": 40, "fmt": "mp4"},
                      {"title": "Next", "start": 40, "end": 80, "fmt": "mkv"}]}]}


def test_read_virtual_validates_clocks_bounds_and_paths():
    guide, = sl.read_virtual(_guide(), "server", 100)
    assert guide.name == "TV" and len(guide.guide(100)) == 2
    assert guide.guide(105)[0].title == "Next" and not guide.guide(145)
    assert guide.slots[0].ident == f"v_{'a' * 32}_10000"
    for fields in ({"start": True}, {"start": 0.1, "end": 0.2}, {"end": 45},
                   {"fmt": "../etc/passwd"}, {"title": []}, {"end": float("inf")}):
        answer = _guide()
        answer["items"][0]["guide"][0].update(fields)
        with pytest.raises(sl.LinkError):
            sl.read_virtual(answer, "server", 100)
    row = _guide()["items"][0]
    for answer in (_guide(40), _guide(float("nan")), {"now": 35, "items": [row, row]},
                   {"now": 35, "items": [dict(row, id="../file.mp4")]}, None):
        with pytest.raises(sl.LinkError):
            sl.read_virtual(answer, "server", 100)


@pytest.fixture
def desktop(window, monkeypatch):
    from dopeiptv.ui import mw_virtual_server as remote
    w = window
    w.paired = sl.Paired("f" * 32, "Home", "127.0.0.1", 11, b"", "d1", ("watch",), False)
    w._hs_paired = lambda: w.paired
    w._hs_relay = SimpleNamespace(paired=w.paired, running=True,
                                 virtual_url=lambda ident, fmt: f"relay/{ident}.{fmt}")
    w._hs_relay_for = lambda _: w._hs_relay
    w._hs_hold_relay = lambda: setattr(w._hs_relay, "held", True)
    w.pool, w.waiting = None, []
    w.remote = sl.read_virtual(_guide(), w.paired.sid, w.clock)[0]
    monkeypatch.setattr(remote, "time", SimpleNamespace(time=lambda: w.clock))
    monkeypatch.setattr(remote, "run_async",
                        lambda _, work, done, fail: w.waiting.append(lambda: done(work())))
    monkeypatch.setattr(sl, "virtual_channels", lambda _: [w.remote])
    return w


def test_remote_schedule_position_rejoin_and_advance_use_only_the_relay(desktop):
    w = desktop
    assert not w._virtual_server_rows()
    w.waiting.pop()()
    assert w._virtual_server_rows() == [w.remote] and not w.waiting
    w._virtual_tune(w.remote.uid)
    w.waiting.pop()()
    url, options = w.plays[-1]
    assert url.startswith("relay/v_") and w._hs_relay.held
    assert not options["record"] and not options["to_cast"] and not options["own_buffer"]
    assert options["start_at"] == w._virtual_position(url, options["item"]) == 25
    assert w._virtual_position("https://example.com", options["item"]) is None
    w.clock += 8
    assert w._virtual_position(url, options["item"]) is None
    w._virtual_tick(w._last_playback)
    w.waiting.pop()()
    assert w.plays[-1][0].endswith(".mkv") and w.plays[-1][1]["start_at"] == 3
    w.clock += 4
    w._virtual_rejoin()
    w.waiting.pop()()
    assert w.plays[-1][1]["start_at"] == 7
    optional_tools.set_enabled(w.settings, "virtual", False)
    w._virtual_tools_changed()
    assert w._playing_group is None and not w._virtual_server_rows() and not w.waiting


@pytest.mark.parametrize("event", ["stop", "profile", "other", "disabled", "kids", "server"])
def test_a_late_guide_cannot_restart_a_channel(desktop, channel, event):
    w = desktop
    w._virtual_tune(w.remote.uid)
    if event == "stop":
        w.stop()
    elif event == "profile":
        w._profile_gen += 1
    elif event == "other":
        w._virtual_tune(channel.uid)
    elif event == "disabled":
        optional_tools.set_enabled(w.settings, "virtual", False)
    elif event == "kids":
        w._kids = True
    else:
        w.paired = replace(w.paired, sid="b" * 32)
    w.waiting.pop()()
    assert len(w.plays) == int(event == "other")


def test_restricted_profile_or_device_cannot_ask_for_a_guide(desktop, monkeypatch):
    w = desktop
    paired = w.paired
    for bad in (replace(paired, kids=True), replace(paired, scopes=())):
        w.paired = bad
        assert not w._virtual_server_rows()
        with pytest.raises(sl.LinkError):
            sl.open_virtual(bad, w.remote.slots[0].ident)
    w.paired = paired
    w._locked = True
    assert not w._virtual_server_rows()
    w._locked = False
    monkeypatch.setattr(privacy, "private", lambda: True)
    assert not w._virtual_server_rows()
    w._virtual_tune(w.remote.uid)
    assert not w.waiting and not w.plays


def test_only_an_explicit_confirmation_shares_one_channel(window, channel):
    w = window
    other = vc.create("Monday", channel.videos)
    assert vc.save(w.settings, [channel, other])
    saves = []
    w.settings.sync = lambda: saves.append(True)
    w._choice_dialog = lambda *a, **k: 0
    w._virtual_share(channel, w._virtual_allowed)
    assert not saves and vc.load(w.settings) == [channel, other]
    w._choice_dialog = lambda *a, **k: 1
    w._virtual_share(channel, w._virtual_allowed)
    shared, untouched = vc.load(w.settings)
    assert saves and shared == replace(channel, shared=True) and untouched == other
    w.settings["parental_pin_hash"] = "lock"
    w._virtual_share(shared, w._virtual_allowed)
    w._virtual_share(channel, w._virtual_allowed)
    assert vc.load(w.settings) == [channel, other] and len(saves) == 2


def test_tv_home_offers_shared_guide_and_hides_it_when_locked(desktop, monkeypatch):
    from PyQt6.QtWidgets import QApplication
    from dopeiptv.ui import tv_mode
    from dopeiptv.ui.tv_widgets import TvShelf

    app = QApplication.instance() or QApplication([])
    w = desktop
    w.settings.clear()
    page = SimpleNamespace(window=w, current="home", focus_into=lambda: None)
    screen = tv_mode.HomeScreen(page)
    screen._virtual = TvShelf("TV", screen)
    monkeypatch.setattr(tv_mode, "time", SimpleNamespace(time=lambda: w.clock))
    screen._virtual_refresh()
    w.waiting.pop()()
    screen._virtual_refresh()
    tile, = screen._virtual.tiles()
    assert tile.sub == "First" and tile.payload == ("virtual", w.remote.uid)
    page.focus_widget = lambda: tile
    questions = []
    w._tv_ask = lambda title, text, *a, **k: questions.append((title, text))
    w._virtual_tv_guide(tile.payload[1])
    assert "Next" in questions[0][1] and "TV" in questions[0][0]
    w._locked = True
    screen._virtual_refresh()
    assert screen._virtual.isHidden() and not screen._virtual.tiles()
    assert not w.waiting and not w.plays
    screen.deleteLater()
    app.processEvents()


def test_server_only_guide_offers_watch_but_no_delete_or_share(desktop, monkeypatch):
    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QApplication, QComboBox, QListWidget, QPushButton, QWidget
    from dopeiptv.i18n import tr
    from dopeiptv.ui import mw_virtual_server

    class Host(QWidget, type(desktop)):
        pass

    app = QApplication.instance() or QApplication([])
    w = Host()
    w.__dict__.update(desktop.__dict__)
    w.settings.clear()
    w._virtual_server_rows()
    w.waiting.pop()()
    seen = []
    monkeypatch.setattr(mw_virtual_server, "run_async", lambda _, work, done, fail: done(work()))

    def choose():
        dialog = app.activeModalWidget()
        if dialog is None:
            return
        names = dialog.findChild(QComboBox)
        listing = dialog.findChild(QListWidget)
        buttons = {b.text(): b for b in dialog.findChildren(QPushButton) if b.isVisible()}
        seen.append((names.currentData(), listing.count(), set(buttons)))
        if tr("virtual_join") in buttons:
            buttons[tr("virtual_join")].click()
        dialog.reject()

    QTimer.singleShot(0, choose)
    w._virtual_manage()
    assert seen == [(w.remote.uid, 2, {tr("virtual_join"), tr("common_close")})]
    assert len(w.plays) == 1 and w.plays[0][0].startswith("relay/v_")
    w.deleteLater()
    app.processEvents()


def test_a_pending_choice_wins_over_the_previous_timer(desktop, channel):
    w = desktop
    waits = []
    w._virtual_timer = SimpleNamespace(start=waits.append)
    w._virtual_tune(channel.uid)
    old = w._last_playback
    w._virtual_tune(w.remote.uid)
    w.clock += 1800
    w._virtual_tick(old)
    assert waits and len(w.plays) == 1
    w.remote = sl.read_virtual(_guide(), w.paired.sid, w.clock)[0]
    w.waiting.pop()()
    assert len(w.plays) == 2 and w.plays[-1][0].startswith("relay/v_")


def test_repairing_even_the_same_device_drops_the_guide_and_play(desktop):
    w = desktop
    w._virtual_server_rows()
    w.waiting.pop()()
    assert w._virtual_server_rows() == [w.remote]
    w._virtual_tune(w.remote.uid)
    w.waiting.pop()()
    url, options = w.plays[-1]
    w._virtual_server_reset()
    w.paired = w._hs_relay.paired = replace(w.paired, token="new")
    assert w._playing_group is None and not w._virtual_server_rows()
    assert w._virtual_server_position(url, options["item"]) is None


def test_stale_server_clock_cannot_replay_an_expired_slot(desktop):
    w = desktop
    w._virtual_tune(w.remote.uid)
    w.waiting.pop()()
    w.clock += 5
    w._virtual_tick(w._last_playback)
    w.remote = sl.read_virtual(_guide(39.999), w.paired.sid, w.clock)[0]
    w.waiting.pop()()
    assert len(w.plays) == 1 and not w.waiting and w._playing_group is None
