"""The resume question can be cancelled (ui/main_window.py _ask_resume,
_play_start_at; ui/mw_cast.py): Continue, Start from the beginning and
Cancel - its button, Escape, the window's close and TV mode's Back alike
start nothing, and what plays or is cast goes on as it was. Before, a
question closed started the title from its beginning."""
from __future__ import annotations

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from dopeiptv.ui import main_window as mw  # noqa: E402
from dopeiptv.ui import mw_cast  # noqa: E402


class _Asked:
    def __init__(self, answer):
        self.answer = answer
        self.options: list = []

    def _choice_dialog(self, title, message, options, *a, **k):
        self.options = list(options)
        return self.answer

    @staticmethod
    def _fmt_hms(pos):
        return f"{int(pos)}s"


@pytest.mark.parametrize("answer, start", [(0, 125.0), (1, 0.0), (2, None), (None, None)])
def test_continue_start_over_or_nothing(answer, start):
    asked = _Asked(answer)
    assert mw.MainWindow._ask_resume(asked, 125.0) == start
    labels = [label for label, _kind in asked.options]
    assert len(labels) == 3 and labels[2] == mw.tr("common_cancel")
    assert [kind for _label, kind in asked.options] == ["primary", "normal", "normal"]


def test_nothing_to_resume_asks_nothing():
    asked = _Asked(2)
    assert mw.MainWindow._ask_resume(asked, 0.0) == 0.0
    assert asked.options == []


class _Window:
    """Every hook the cast's path calls, noted; the resume question
    cancelled."""

    _RESUMABLE = mw.MainWindow._RESUMABLE
    _CAST_RESUME_KIND = getattr(mw_cast._CastMixin, "_CAST_RESUME_KIND", {})

    def __init__(self) -> None:
        self.calls: list[str] = []
        self._cast_ctx = {"key": "1", "kind": "movie"}
        self._cast_device = "Living room"
        self._preview_timer = None

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def call(*a, **k):
            self.calls.append(name)
            return {"_resume_offset": None, "_cast_is_kodi": False, "_cast_source_of": "s1",
                    "_cast_pin_ok": True, "_conn_ok_cast": True}.get(name)
        return call


def test_a_title_picked_while_casting_leaves_the_tv_as_it_is_when_cancelled():
    w = _Window()
    assert mw_cast._CastMixin._cast_title(w, "http://192.0.2.1/movie/u/p/2.mp4", "Film", None,
                                          "2", "movie", {"stream_id": 2}) is True
    assert w.calls[-1] == "_resume_offset"
    for left in ("_cast_route_from", "_save_cast_position", "_failover_leave",
                 "_trakt_stop_current", "_cast_drop_feed", "_cast_release_buffer"):
        assert left not in w.calls
    assert w._cast_ctx == {"key": "1", "kind": "movie"}
