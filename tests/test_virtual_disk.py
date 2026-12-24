"""A TV channel of one's own videos on a disk that does not answer - a share
that is away (ui/mw_virtual_channels.py): the window goes on, the channel
starts at the clock's place once the disk answers, and Stop or a newer choice
wins over it."""
from __future__ import annotations

import threading
import time

import pytest

from dopeiptv.core import virtual_channels as vc
from tests.test_virtual_channels import channel, window  # noqa: F401 - fixtures


def until(app, done, seconds=10.0):
    end = time.monotonic() + seconds
    while not done() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)
    return done()


@pytest.fixture
def away(window, monkeypatch):      # noqa: F811
    """The window with its disk held: *there* let go of, *asked* the looks."""
    from PyQt6.QtWidgets import QApplication
    window.app = QApplication.instance() or QApplication([])
    window.there = threading.Event()
    window.there.set()
    window.asked = []
    real = vc.available

    def available(*key):
        assert threading.current_thread() is not threading.main_thread()
        window.asked.append(key[0].path)
        window.there.wait(30)
        return real(*key)

    monkeypatch.setattr(vc, "available", available)
    yield window
    window.there.set()


def test_the_window_goes_on_and_the_channel_starts_at_the_clocks_place(away, channel):  # noqa: F811
    w = away
    w.there.clear()
    began = time.monotonic()
    w._virtual_tune(channel.uid)
    assert time.monotonic() - began < 5 and w.plays == [] and w.notices == []
    w.clock += 30
    w.there.set()
    assert until(w.app, lambda: w.plays)
    assert w.plays[0][0] == channel.videos[0].path and w.plays[0][1]["start_at"] == 90
    assert len(w.plays) == 1


@pytest.mark.parametrize("newer", ["stop", "profile", "channel"])
def test_stop_or_a_newer_choice_wins(away, channel, newer):  # noqa: F811
    w = away
    other = vc.create("Other", channel.videos[1:], now=channel.start)
    assert vc.save(w.settings, [channel, other])
    w.there.clear()
    w._virtual_tune(channel.uid)
    if newer == "stop":
        w.stop()
    elif newer == "profile":
        w._profile_gen += 1
    else:
        w._virtual_tune(other.uid)
    w.there.set()
    if newer == "channel":
        assert until(w.app, lambda: w.plays)
    assert until(w.app, lambda: not w._virtual_disk.waiting)
    until(w.app, lambda: False, 0.2)
    assert [p[0] for p in w.plays] == ([other.videos[0].path] if newer == "channel" else [])


def test_the_next_programme_on_a_share_that_went_away(away, channel):  # noqa: F811
    w = away
    w._virtual_tune(channel.uid)
    old = w._last_playback
    w.there.clear()
    w.clock += 1800
    w._virtual_tick(old)
    assert w._playing_key == old["key"] and len(w.plays) == 1       # held, not stopped
    w.there.set()
    assert until(w.app, lambda: len(w.plays) == 2)
    assert w.plays[-1][0] == channel.videos[1].path


def test_a_disk_that_never_answers_is_given_up_and_said(away, channel, monkeypatch):  # noqa: F811
    from dopeiptv.ui import mw_virtual_channels as ui
    monkeypatch.setattr(ui, "DISK_MOST_MS", 50)
    w = away
    w._virtual_tune(channel.uid)
    old = w._last_playback
    w.there.clear()
    w.clock += 1800
    w._virtual_tick(old)
    assert until(w.app, lambda: w.notices) and w._playing_key is None
    w.there.set()
    assert until(w.app, lambda: not w._virtual_disk.waiting)
    until(w.app, lambda: False, 0.2)
    assert len(w.plays) == 1 and len(w.notices) == 1


def test_a_share_gone_while_a_question_was_open_is_not_waited_for(away, channel):  # noqa: F811
    """The playback path asks again right before it opens the file."""
    w = away
    w._virtual_tune(channel.uid)
    path, info = w.plays[0]
    w.there.clear()
    began = time.monotonic()
    assert w._virtual_position(path, info["item"]) is None
    assert time.monotonic() - began < 5
    w.there.set()
    assert until(w.app, lambda: len(w.plays) == 2)      # and goes on once it answers
