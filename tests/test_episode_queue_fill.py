"""An episode started where no queue comes with it - Continue watching,
Home, the column under the video - still knows the one before and after:
its series' episodes as its queue, so ◀ ▶ step them and are not dead."""
import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication([])

from dopeiptv.ui.main_window import MainWindow  # noqa: E402

INFO = {"episodes": {
    "1": [{"id": "11", "episode_num": 1, "title": "One"},
          {"id": "12", "episode_num": 2, "title": "Two"}],
    "2": [{"id": "21", "episode_num": 1, "title": "Three"}],
    "0": [{"id": "1", "episode_num": 1, "title": "Special"}],
}}


class Client:
    asked = 0

    def series_info(self, sid):
        Client.asked += 1
        return INFO


class Player:
    def __init__(self):
        self.calls = []

    def set_next_available(self, ok):
        self.calls.append(("next", ok))

    def set_zap_kind(self, kind, prev=False):
        self.calls.append(("zap", kind, prev))


class Host:
    _ep_queue_fill = MainWindow._ep_queue_fill
    _ep_queue_in = MainWindow._ep_queue_in
    _ep_queue_take = MainWindow._ep_queue_take
    _episode_rows = staticmethod(MainWindow._episode_rows)
    _item_key = staticmethod(MainWindow._item_key)
    _episode_step_item = MainWindow._episode_step_item
    _next_episode_item = MainWindow._next_episode_item
    _has_next_episode = MainWindow._has_next_episode
    _has_previous_episode = MainWindow._has_previous_episode

    def __init__(self, key, cached=True):
        self.client = Client()
        self.player = Player()
        self._playing_group = "episode"
        self._sp_cache = ({(id(self.client), "9"): (time.monotonic(), INFO)}
                          if cached else {})
        self._last_playback = {"kind": "episode", "key": key, "ep_queue": [],
                               "ep_index": -1,
                               "series_ctx": {"series_id": 9, "name": "Show"}}


def test_the_series_page_answer_gives_the_queue_at_once():
    h = Host("12")
    h._ep_queue_fill()
    keys = [e["id"] for e in h._last_playback["ep_queue"]]
    assert keys == ["11", "12", "21"]            # the regular seasons, in order
    assert h._last_playback["ep_index"] == 1
    assert h._has_previous_episode() and h._has_next_episode()
    assert INFO["episodes"]["1"][0].get("name") is None    # the page's answer untouched


def test_a_special_steps_through_the_specials_alone():
    h = Host("1")
    h._ep_queue_fill()
    assert [e["id"] for e in h._last_playback["ep_queue"]] == ["1"]
    assert not h._has_previous_episode() and not h._has_next_episode()


def test_an_answer_that_comes_later_tells_the_player():
    h = Host("21", cached=False)
    last = h._last_playback
    h._ep_queue_in(last, h.client, INFO)
    assert last["ep_index"] == 2 and h._sp_cache == {}     # the page's cache left alone
    assert h.player.calls == [("next", False), ("zap", "episode", True)]


def test_an_answer_for_an_episode_no_longer_playing_changes_nothing():
    h = Host("21", cached=False)
    old = h._last_playback
    h._last_playback = {"kind": "live", "key": 5}
    h._ep_queue_in(old, h.client, INFO)
    assert old["ep_index"] == -1 and h.player.calls == []


def test_a_queue_that_came_with_it_is_kept():
    h = Host("12")
    h._last_playback.update(ep_queue=[{"id": "12"}], ep_index=0)
    h._ep_queue_fill()
    assert h._last_playback["ep_queue"] == [{"id": "12"}]
