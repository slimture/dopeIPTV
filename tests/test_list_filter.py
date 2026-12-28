"""The list filter skips per-row lookups when nothing is hidden or renamed
(80,000 films took a third of a second on the GUI thread) - and still hides
and finds by the user's names when something is."""
import time
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QSettings

from dopeiptv.core.stores import ChannelOverrides
from dopeiptv.ui.main_window import MainWindow

ROWS = [{"stream_id": 1, "name": "Alpha"}, {"stream_id": 2, "name": "Beta"},
        {"stream_id": 3, "name": "Gamma"}]


@pytest.fixture()
def win():
    s = QSettings("dopeiptv-test", "list-filter")
    s.clear()
    shown = []
    w = SimpleNamespace(
        mode="vod", series_ctx=None, all_items=list(ROWS),
        channel_ov=ChannelOverrides(s, "co"), _pending_jump_key=None,
        search=SimpleNamespace(text=lambda: w.text), text="",
        list_model=SimpleNamespace(
            set_items=lambda items, kind: shown.append(list(items))),
        _sorted=lambda x: x, _hide_busy=lambda: None,
        _set_status=lambda *a: None, _set_list_status=lambda *a: None,
        _count_text=lambda k, n: "",
        shown=shown)
    for n in ("_apply_filter", "_show_filtered", "_content_kind", "_channel_hidden",
              "channel_display_name", "_display_name_fn", "_search_filter", "_filter_keep", "_titles_now"):
        setattr(w, n, getattr(MainWindow, n).__get__(w))
    w._item_key = MainWindow._item_key
    yield w
    s.clear()


def test_nothing_hidden_or_renamed(win):
    win._apply_filter()
    assert win.shown[-1] == ROWS
    assert win.shown[-1] is not win.all_items     # the model gets its own
    win.text = "et"
    win._apply_filter()
    assert [r["name"] for r in win.shown[-1]] == ["Beta"]


def test_hidden_rows_stay_hidden(win):
    win.channel_ov.update("vod", 2, hidden=True)
    win._apply_filter()
    assert [r["name"] for r in win.shown[-1]] == ["Alpha", "Gamma"]
    win.channel_ov.update("live", 1, hidden=True)  # another kind: no effect
    win._apply_filter()
    assert [r["name"] for r in win.shown[-1]] == ["Alpha", "Gamma"]


def test_a_renamed_row_is_found_by_its_new_name(win):
    win.channel_ov.update("vod", 3, name="Zeta Prime")
    win.text = "zeta"
    win._apply_filter()
    assert [r["stream_id"] for r in win.shown[-1]] == [3]
    assert win._search_filter(ROWS) == [ROWS[2]]
    win.text = "gamma"                 # its provider name no longer matches
    win._apply_filter()
    assert win.shown[-1] == []


class _Guide:
    """What each channel sends now, asked for and counted."""

    def __init__(self, on, loaded=True):
        self.on, self.loaded, self.asked = on, loaded, 0

    def is_loaded(self):
        return self.loaded

    def schedule(self, it):
        self.asked += 1
        now, title = time.time(), self.on.get(it["name"])
        return title and ([now - 600, now + 600], [now + 600, now + 1200], [title, "Later news"], ["", ""])


def test_a_channel_is_found_by_the_programme_it_sends_now(win, monkeypatch):
    from dopeiptv.ui import mw_variants
    monkeypatch.setattr(mw_variants, "display", lambda w, rows, show: show(rows, "live"))
    win.mode, win.xmltv = "live", _Guide({"Alpha": "Evening NEWS", "Gamma": "Alphabet"})
    win._xs_filter_hook = lambda: False

    def names(text):
        win.text = text
        win._apply_filter()
        return [r["name"] for r in win.shown[-1]]
    assert names("news") == ["Alpha"]
    assert names("alpha") == ["Alpha", "Gamma"]
    assert names("later") == []                     # what comes next is not on now
    assert win.xmltv.asked == 3                     # once a channel, however much is typed
    win.xmltv = _Guide({"Alpha": "News"}, loaded=False)
    assert names("news") == [] and not win.xmltv.asked
    # Another source's row is asked of its own guide.
    other = _Guide({"Beta": "Sports news"})
    win._guide_for_row = lambda it: other if it["name"] == "Beta" else None
    win._titles_kept = None                         # as a guide that came in says
    assert names("news") == ["Beta"]


def test_a_film_is_not_looked_up_in_the_guide(win):
    win.xmltv = _Guide({"Alpha": "News"})
    win.text = "news"
    win._apply_filter()
    assert win.shown[-1] == [] and not win.xmltv.asked
