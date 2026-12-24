"""A multiview cell whose archive stretch or film ended: the archive goes on
as far behind live as before, and what is opened next plays, not paused."""
from __future__ import annotations

import os
from types import SimpleNamespace as NS

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class Mpv(dict):
    """mpv as a cell sees it: keep-open pauses at a file's end, and pause
    stays for the next file."""

    def __init__(self):
        super().__init__()
        self.loads = []
        self.pause = self.eof_reached = self.core_idle = False
        self.time_pos = self.playback_time = 5.0
        self.duration, self.seekable, self.mute, self.track_list = 1800.0, True, False, []

    def play(self, url):
        self.loads.append(url)
        self.eof_reached, self.time_pos = False, 0.0

    def command(self, *a):
        pass

    def end(self, at):
        self.time_pos, self.eof_reached, self.pause, self.core_idle = at, True, True, True


ITEM = {"stream_id": 7, "name": "Seven", "tv_archive": 1, "tv_archive_duration": 3}
LIVE = "http://192.0.2.1/live/u/p/7.ts"


@pytest.fixture
def cell():
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from dopeiptv.ui.multiview_cell import _MultiviewCell
    c = _MultiviewCell(1)
    c.app = app
    c.video.mpv = c.m = Mpv()
    c.client = NS(timeshift_urls=lambda sid, when, mins: [
        f"http://192.0.2.1/timeshift/u/p/{mins}/{when:%H%M%S}/{sid}.ts"])
    c.play(LIVE, "Seven", ITEM, c.client, live=True)
    yield c
    c._again.close()


def ended(c, at):
    c._again._loaded_at -= 60
    c.m.end(at)
    c.refresh_state()


def test_the_archive_goes_on_after_its_stretch(cell):
    cell._go_timeshift(30)
    first = cell._ts_seg_start
    cell._ts_seg_start -= 31 * 60           # half an hour later
    ended(cell, 31 * 60.0)
    assert len(cell.m.loads) == 3 and "/timeshift/" in cell.m.loads[-1]
    assert abs(cell._ts_seg_start - first) < 5 and cell.m.pause is False    # still 30 min behind
    cell.refresh_state()
    assert len(cell.m.loads) == 3           # once


def test_an_archive_that_gives_nothing_goes_live(cell):
    cell._go_timeshift(30)
    ended(cell, 0.0)
    assert cell.m.loads[-1] == LIVE and cell._ts_seg_start is None


def test_a_new_channel_in_a_cell_that_ended_plays(cell):
    ended(cell, 1800.0)
    cell.m.pause = True
    cell.play("http://192.0.2.1/live/u/p/8.ts", "Eight", {"stream_id": 8}, cell.client, live=True)
    assert cell.m.loads[-1].endswith("/8.ts") and cell.m.pause is False


def test_a_person_who_pauses_and_scrubs_stays_paused(cell):
    cell.m.pause = True
    cell._go_timeshift(20)
    assert cell.m.pause is True
