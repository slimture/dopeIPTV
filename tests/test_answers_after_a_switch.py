"""An answer that was asked for of one source, profile or place and comes once
another is in use is neither drawn nor kept: the same number is another title
there. The real window; each answer is held until the switch is done."""
from __future__ import annotations

import pytest

from tests.test_playing_source import _START, _run

_HELD = r"""
import threading


class Held:
    # What *name* of the client answers, once let go; and how many asked.
    def __init__(self, client, name, answer):
        self.gate, self.asked, self.done = threading.Event(), 0, 0
        self.answer = answer
        setattr(client, name, self)

    def __call__(self, *a, **k):
        self.asked += 1
        assert self.gate.wait(30)
        self.done += 1
        return self.answer

    def go(self):
        # The answer given, and whatever came of it on the window's thread.
        until(lambda: self.asked)
        self.gate.set()
        until(lambda: self.done == self.asked and not w.pool.activeThreadCount())
        for _ in range(20):
            app.processEvents()


def quiet(pid):
    # Nothing of the network in the way: every list empty, at once.
    c = w.client
    for name in ("live_streams", "vod_streams", "series_list", "live_categories", "vod_categories",
                 "series_categories", "short_epg", "epg_table"):
        setattr(c, name, lambda *a, **k: [])
    for name in ("vod_info", "series_info", "account_info"):
        setattr(c, name, lambda *a, **k: {})
    return c


def to_b():
    switch("b")
    w._search_index_cache = {}          # as refresh_playlist does, left out here
    quiet("b")


a = quiet("a")
"""

_CASES = {
    "the_sidebars_search": r"""
w.mode = "live"
held = Held(a, "live_streams", [{"name": "BBC of a", "category_id": "1", "stream_id": 1}])
drawn = []
w._render_cat_search = lambda q, idx: drawn.append((q, dict(idx)))
w.cat_search.setText("bbc")
w._cat_search_timer.stop()
w._run_category_search()
to_b()
held.go()
assert drawn == [] and not w._search_index_cache, (drawn, w._search_index_cache)
""",
    "the_sidebars_search_once_another_place_is_open": r"""
w.mode = "live"
held = Held(a, "live_streams", [{"name": "BBC", "category_id": "1", "stream_id": 1}])
drawn = []
w._render_cat_search = lambda q, idx: drawn.append(q)
w.cat_search.setText("bbc")
w._cat_search_timer.stop()
w._run_category_search()
w.mode = "rec"                          # its column has folders of its own
held.go()
assert drawn == [] and "live" in w._search_index_cache, (drawn, w._search_index_cache)
w.mode = "live"
w._run_category_search()
assert drawn == ["bbc"], drawn
""",
    "a_films_details": r"""
held = Held(a, "vod_info", {"info": {"plot": "a's film"}})
shown = []
w._md_from_info = shown.append
w._current_key, w._detail_mode = 5, "media"
w._request_media_info("vod", 5, 5)
to_b()
w._current_key, w._detail_mode = 5, "media"     # b's film 5 picked
held.go()
assert shown == [] and ("vod", 5) not in w._info_cache, (shown, w._info_cache)
""",
    "a_channels_programmes": r"""
row = {"stream_id": 5, "name": "News"}
held = Held(a, "short_epg", [{"title": "a's programme", "start_timestamp": 1}])
w.EPG_REST_MS = 0
shown = []
w._show_epg = lambda rows, key, *a: shown.append(rows)
w._current_key = w._item_key(row)
w._dc_item = row
w._request_epg(row)
until(lambda: held.asked)               # on its way as the source changes
to_b()
w._current_key = w._item_key(row)
held.go()
assert shown == [], shown
""",
    "a_persons_page": r"""
mw.MainWindow.tmdb = N(resolve_person_id=lambda name, done: None, client=None)
w._open_person_page("Somebody")
assert w._person_page_showing()
to_b()
assert not w._person_page_showing()
w._open_person_page("Somebody")
w._profile_refresh()                    # another profile: what it may see is another
assert not w._person_page_showing()
""",
    "the_catalogue_an_actor_is_looked_for_in": r"""
held = Held(a, "vod_streams", [{"name": "Film of a", "stream_id": 5}])
got = []
w._ensure_full_catalog(got.append)
to_b()
held.go()
assert got == [[]] and w._full_catalog is None, got
""",
    "the_guides_channels": r"""
told = []
held = Held(a, "live_streams", [{"name": "One", "stream_id": 1}])
w._guide_gen += 1
w._fetch_guide_lineup(w._guide_gen, "key", "All", lambda *x: told.append(x))
to_b()
held.go()
assert told == [], told
""",
    "a_reminder": r"""
held = Held(a, "short_epg", [{"title": "", "start_timestamp": int(time.time()) + 600}])
added = []
w._add_reminder = lambda *x: added.append(x)
w._remind_upcoming({"stream_id": 5, "name": "News"})
to_b()
held.go()
assert added == [], added
""",
    "a_channel_by_its_name": r"""
held = Held(a, "live_streams", [{"name": "News", "stream_id": 5, "category_id": "1"}])
w._play_channel_named("News")
to_b()
held.go()
assert played == [], played
""",
    "marks_to_skip_are_asked_of_its_own_source": r"""
asked = []
a.fetch_marks = lambda kind, key: asked.append(("a", key)) or []
episode(0)
to_b()
w.client.fetch_marks = lambda kind, key: asked.append(("b", key)) or []
asked.clear()
w._advance_episode(1)
until(lambda: asked)
assert asked == [("a", "12")], asked
""",
}


@pytest.mark.parametrize("name", sorted(_CASES))
def test_it_is_not_taken_for_the_new_ones(name, tmp_path):
    _run("EXTRA, FIRST = [], 'a'\n" + _START + _HELD + _CASES[name], tmp_path)
