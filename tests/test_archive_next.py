"""An archive programme played to its end goes on with the next one
(ui/mw_timeshift._ts_next_programme), never by a jump to live."""
from __future__ import annotations

import time
from types import SimpleNamespace as N

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from dopeiptv.core.library import AUDIO_EXTS, MEDIA_EXTS  # noqa: E402
from dopeiptv.media.dope_core import heard  # noqa: E402
from dopeiptv.providers.listenbrainz import MUSIC_EXTS  # noqa: E402
from dopeiptv.ui.mw_timeshift import _TimeshiftMixin  # noqa: E402


class Window(_TimeshiftMixin):
    _ts_from_portal = False
    _ts_catchup_program = True

    def __init__(self, ago_min: float, played_past: float = 120.0, delay: float = 0.0,
                 played: float | None = None):
        now = int(time.time())
        self.stop = now - ago_min * 60
        self._ts_segment_start = self.stop - 3600 + delay * 60
        self._ts_program_stop = self.stop
        at = 3600 + played_past if played is None else played
        self.player = N(playback_position=lambda: at)
        self.guide = [{"title": "Next", "start_timestamp": self.stop,
                       "stop_timestamp": self.stop + 1800}]
        self.xmltv = N(programmes_in=lambda _it, a, b: [
            p for p in self.guide if p["start_timestamp"] < b and p["stop_timestamp"] > a])
        self.asked = []
        self.delay = delay

    def _replay_delay_minutes(self):
        return self.delay

    def _play_timeshift(self, it, **how):
        self.asked.append(how)


@pytest.mark.parametrize("delay", [0.0, 60.0])
def test_the_next_programme_from_where_the_picture_was(delay):
    w = Window(ago_min=300, delay=delay)
    assert w._ts_next_programme({})
    how, = w.asked
    assert how["prog"]["title"] == "Next" and how["prog_origin"] == w.stop and how["go_on"]
    assert how["prog"]["start_timestamp"] == w.stop + 120     # two minutes of it were shown
    assert how["prog"]["stop_timestamp"] == w.stop + 1800


def test_one_on_the_air_or_unknown_is_on_the_live_timeline():
    for guide in (None, []):
        w = Window(ago_min=20)
        if guide is not None:
            w.guide = guide
        assert w._ts_next_programme({})
        how, = w.asked
        assert "prog" not in how and abs(how["back_min"] - 18) < 0.1


@pytest.mark.parametrize("how", [
    {"ago_min": 3},                         # as good as live
    {"ago_min": 300, "played": 5},          # gave next to nothing
    {"ago_min": 300, "played": 1800},       # broke off in the middle: not its end
])
def test_live_as_before(how):
    w = Window(**how)                       # here: its time is counted from now
    assert not w._ts_next_programme({}) and not w.asked


def test_a_volume_sounds_as_it_always_has():
    """The player squares what it is given; the number was always cubed."""
    for level in (0, 10, 30, 50, 100):
        assert heard(level) ** 2 == pytest.approx((level / 100) ** 3)


def test_music_the_player_cannot_play_is_not_listed():
    for ext in (".wv", ".tta", ".spx", ".amr", ".dts", ".ape", ".mpc", ".dsf", ".dff"):
        assert ext not in MEDIA_EXTS and ext not in MUSIC_EXTS
    assert set(MUSIC_EXTS) == set(AUDIO_EXTS) - {".m4b"}
