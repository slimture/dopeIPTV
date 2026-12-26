"""Uneven frames are said in the log, even ones are not (media/frame_pace.py)."""
from __future__ import annotations

import logging

import pytest

from dopeiptv.media import frame_pace


@pytest.fixture()
def said(caplog):
    caplog.set_level(logging.INFO, logger="dopeiptv")
    return lambda: [r.getMessage() for r in caplog.records if "uneven" in r.getMessage()]


class Play:
    def __init__(self) -> None:
        self.now = 10.0
        self.pace = frame_pace.FramePace("test", clock=lambda: self.now, busy=lambda: "a.paint:1 < b.tick:2")

    def frame(self, idle: float = 0.012, gate: float = 0.0, new: bool = True, size=(100, 50)) -> None:
        for step, took in ((self.pace.woken, idle), (self.pace.begun, gate), (self.pace.drawn, 0.007)):
            self.now += took
            step()
        self.now += 0.001
        self.pace.shown(new=new, size=size)


def test_an_even_picture_says_nothing(said):
    p = Play()
    for _ in range(500):
        p.frame()
    assert said() == []


def test_a_late_frame_says_where_its_time_went(said):
    p = Play()
    for _ in range(100):
        p.frame()
    p.frame(gate=0.060, size=(120, 50))
    for _ in range(100):
        p.frame()
    lines = said()
    assert len(lines) == 2, lines
    assert lines[1].endswith("1 with the window in a.paint:1 < b.tick:2")
    assert "1 of " in lines[0] and "gap 80 ms (usually 20)" in lines[0]
    assert "window 60, drawing 7, screen 1, not woken 12" in lines[0]


def test_a_pause_and_a_covered_window_are_no_late_frames(said):
    p = Play()
    for _ in range(100):
        p.frame()
    p.frame(idle=5.0)
    p.now += 1.0
    p.pace.rest()
    for _ in range(300):
        p.frame()
    assert said() == []


def test_the_same_frame_again_is_no_new_one(said):
    p = Play()
    for _ in range(300):
        p.frame(idle=0.006)
        p.frame(idle=0.0, new=False)
    assert said() == []


def test_the_threads_that_show_the_picture_go_first():
    from types import SimpleNamespace

    from dopeiptv.core.platform_macos import thread_first
    asked = []

    class Ask:
        def __call__(self, *a):
            asked.append(a)
            return 0
    assert thread_first(SimpleNamespace(pthread_set_qos_class_self_np=Ask()))
    assert asked == [(0x21, 0)]
    assert not thread_first(SimpleNamespace())       # a system without it: as before
