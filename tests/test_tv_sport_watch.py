"""Sport on TV Home: remote choices, protected words and old replies."""
from __future__ import annotations

import os
import time
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication

from dopeiptv.core import privacy, sport, sport_watch
from dopeiptv.core.sport_watch import Preferences, Watch
from dopeiptv.i18n import tr
from dopeiptv.ui import tv_mode, tv_sport
from dopeiptv.ui.tv_widgets import TvShelf

_app = QApplication.instance() or QApplication([])


def _entry(start, stop, **kw):
    return {"title": "Cup 4–2", "subtitle": "United wins", "description": "Final result",
            "icon": "spoiler", "categories": ["Sport"],
            "start_timestamp": start, "stop_timestamp": stop} | kw


def _ch(i):
    return {"name": f"Sport {i}", "stream_id": i, "stream_icon": f"badge-{i}"}


@pytest.fixture
def home(tmp_path, monkeypatch):
    now = int(time.time())
    rows = [_ch(1), _ch(2)]
    w = SimpleNamespace(
        settings=QSettings(str(tmp_path / "tv.ini"), QSettings.Format.IniFormat),
        pool=None, _profile_gen=1, _epg_delay_minutes=lambda: 10,
        client=SimpleNamespace(live_streams=lambda _: rows, held_live=lambda: rows),
        xmltv=SimpleNamespace(is_loaded=lambda: True, airings_where=lambda channels, *_, fallback: [
            (ch, _entry(now - 300, now + 300 * ch["stream_id"])) for ch in channels]),
        _catalog_filter=lambda _: lambda ch: True,
        reminders=SimpleNamespace(has=lambda *_: False),
        played=[], questions=[], answers=[], added=[], recorded=[], images=[], pending=[])
    w._tv_play_channel = lambda ch, _: w.played.append(ch)
    w._tv_tell = lambda *args: w.questions.append(args)
    def add_reminder(*args, sport=False):
        assert sport
        w.added.append(args)

    w._add_reminder = add_reminder
    w._record_programme = lambda *args: w.recorded.append(args)
    w.logos = SimpleNamespace(cache={}, get=lambda url, _: w.images.append(url))

    def ask(title, body, options):
        w.questions.append((title, body, options))
        return w.answers.pop(0)

    w._tv_ask = ask
    page = SimpleNamespace(window=w, current="home", focus_widget=lambda: None)
    screen = tv_mode.HomeScreen(page)
    page.screens = {"home": screen}
    page.run = lambda payload: tv_mode.TvPage.run(page, payload)
    screen._sport = TvShelf("Sport", screen)
    screen._sport.hide()
    screen.shelves.append(screen._sport)
    monkeypatch.setattr(tv_mode, "run_async", lambda _, work, done, failed: w.pending.append((done, work())))
    yield screen, w, now
    screen.deleteLater()


def _load(home):
    screen, w, _ = home
    screen._fetch_sport()
    done, got = w.pending.pop()
    done(got)
    tile, = screen._sport.tiles()
    return tile


def test_followed_subtitle_survives_the_shelf_limit_and_keeps_chronological_order():
    now = time.time()
    airs = [(_ch(1), _entry(now + i, now + i + 200, subtitle=f"Group {i}")) for i in range(25)]
    prefs = Preferences((Watch("Group 22"), Watch("Group 20")))
    events = tv_sport.shelf_events(airs, now, 0, prefs, 18)
    assert len(events) == 18
    assert [ev.entry["subtitle"] for ev in events[:3]] == ["Group 20", "Group 22", "Group 0"]
    assert tv_sport.label(events[0], prefs) == "★ Cup 4–2 · Group 20"
    assert tv_sport.label(events[0], Preferences(prefs.watches, True)) == "★ Group 20"


def test_hidden_future_match_offers_each_channels_own_time_and_a_safe_reminder(home):
    screen, w, now = home
    sport_watch.save(w.settings, Preferences((Watch("United"),), spoilers=True))
    tile = _load(home)
    assert tile.title == tile.accessibleName() == "★ United"
    assert tile.sub == tile.accessibleDescription() and "Sport 1" in tile.sub
    assert not w.images and tile.progress is None and tile._pm is None
    assert screen.focused_item(tile) == _ch(1)
    w.answers[:] = [1, 0]
    tile.click()
    assert not w.played
    assert w.added == [(_ch(2), {"title": "★ United", "start_timestamp": now + 300,
                               "stop_timestamp": now + 1200})]
    assert all(secret not in str(w.questions) for secret in ("Cup 4–2", "wins", "Final result", "spoiler"))
    assert tv_sport.hhmm(now + 900) in w.questions[0][2][0][0]
    assert tv_sport.hhmm(now + 1200) in w.questions[0][2][1][0]
    assert tr("reminder_add") == w.questions[1][2][0][0]
    assert tr("tv_sport_record") == w.questions[1][2][1][0]
    w.answers[:] = [1, 1]
    tile.click()
    assert w.recorded == [(_ch(2), {"title": "★ United"}, now + 300, now + 1200)]
    assert not w.played


def test_hidden_ongoing_match_and_now_next_do_not_leak_details_or_progress(home):
    _, w, now = home
    w._epg_delay_minutes = lambda: 0
    sport_watch.save(w.settings, Preferences(spoilers=True))
    tile = _load(home)
    assert tile.title == tile.accessibleName() == tr("sport_hidden")
    assert tile.progress is None and not w.images
    w.answers[:] = [None, 1]
    tile.click()
    assert not w.played
    tile.click()
    assert w.played == [_ch(2)] and "Cup 4–2" not in str(w.questions)
    w.xmltv.listings_for = lambda *_: [_entry(now - 20, now + 600), _entry(now + 600, now + 1200)]
    on, nxt, progress = tv_mode.now_next(w, _ch(2))
    assert progress is None and "Cup 4–2" not in on + nxt and "wins" not in on + nxt
    sport_watch.save(w.settings, Preferences())
    on, nxt, progress = tv_mode.now_next(w, _ch(2))
    assert progress is not None and "Cup 4–2" in on and "Cup 4–2" in nxt


def test_tv_tile_also_protects_matches_without_categories(home):
    _, w, now = home
    sport_watch.save(w.settings, Preferences(spoilers=True))
    w.xmltv.listings_for = lambda *_: [
        _entry(now - 20, now + 600, title="Allsvenskan", subtitle="Malmö - Kalmar 2–1", categories=[]),
        _entry(now + 600, now + 1200, title="AIK – Malmö FF", categories=["News"])]
    on, nxt, progress = tv_mode.now_next(w, _ch(2))
    assert tr("sport_hidden") in on and "Malmö" not in on and progress is None
    assert "AIK" in nxt


@pytest.mark.parametrize("change", ["source", "profile", "allowed", "prefs", "locked", "offset"])
def test_a_late_shelf_and_a_late_answer_cannot_act_after_a_change(home, change):
    screen, w, _ = home
    tile = _load(home)
    screen.sport_changed()
    done, got = w.pending.pop()
    done(got)
    tile.click()  # a tile of the old shelf
    assert not w.questions
    tile, = screen._sport.tiles()

    def change_state(*args):
        if change == "source":
            w.client = object()
        elif change == "profile":
            w._profile_gen += 1
        elif change == "allowed":
            w._catalog_filter = lambda _: lambda ch: ch["stream_id"] == 1
        elif change == "prefs":
            sport_watch.save(w.settings, Preferences(spoilers=True))
        elif change == "locked":
            w._profile_locked = lambda: True
        else:
            w._epg_delay_minutes = lambda: -10
        return 1

    w._tv_ask = change_state
    tile.click()
    assert not w.added and not w.recorded and not w.played
    screen._sport.clear()
    done(got)
    assert not screen._sport.tiles()


def test_kids_and_private_choices_and_removal_of_a_future_reminder(home, monkeypatch):
    _, w, now = home
    w.client.live_streams = lambda _: [_ch(1)]
    w._profile_kids = lambda: True
    removed = []
    w.reminders.has = lambda *_: True
    w.reminders.remove = lambda *args: removed.append(args)
    tile = _load(home)
    w.answers[:] = [0, None]
    tile.click()
    assert removed == [(1, now + 300)]
    assert tr("tv_sport_record") not in str(w.questions)
    monkeypatch.setattr(privacy, "private", lambda: True)
    tile.click()
    assert w.questions[-1][2] == [(tr("common_cancel"), "normal")]
    assert not w.played and not w.recorded


def test_remote_reaches_the_last_channel_and_skips_an_expired_first_broadcast(home):
    _, w, now = home
    ev, = sport.events([(_ch(i), _entry(now - 100, now + i * 100)) for i in range(1, 13)], now)
    w.answers[:] = [4, 4, 3]
    tv_sport.activate(w, ev, Preferences(), lambda: True)
    assert w.played == [_ch(12)]
    assert all(len(q[2]) <= 6 for q in w.questions)
    ev, = sport.events([(_ch(1), _entry(now - 300, now - 60)), (_ch(2), _entry(now - 300, now + 60))],
                       now - 100)
    tv_sport.activate(w, ev, Preferences(), lambda: True)
    assert w.played[-1] == _ch(2)


@pytest.mark.parametrize("guard", ["withheld", "keeping_nothing"])
@pytest.mark.parametrize("answer", [0, 1])
def test_private_playback_and_demo_prevent_saving_even_after_remote_prompt(home, monkeypatch, guard, answer):
    _, w, now = home
    event, = sport.events([(_ch(1), _entry(now + 600, now + 1200))], now)

    def ask(*args):
        monkeypatch.setattr(privacy, guard, lambda: True)
        return answer

    w._tv_ask = ask
    tv_sport.activate(w, event, Preferences(), lambda: True)
    w._tv_ask = lambda *args: w.questions.append(args)
    tv_sport.activate(w, event, Preferences(), lambda: True)
    assert w.questions[-1][2] == [(tr("common_cancel"), "normal")]
    assert not w.added and not w.recorded and not w.played


def test_preference_edits_use_only_held_channels_and_images_and_skip_hidden_tv(home):
    screen, w, _ = home
    w.client.live_streams = lambda *_: pytest.fail("playlist requested")
    w._tv_on = False
    screen.sport_changed()
    assert not w.pending
    w._tv_on = True
    screen.sport_changed()
    done, got = w.pending.pop()
    done(got)
    assert screen._sport.tiles() and not w.images


def test_hiding_sport_skips_shelf_and_disables_spoiler_mask_until_restored(home):
    from dopeiptv.core import optional_tools
    screen, w, _ = home
    prefs = Preferences((Watch("Cup"),), True)
    assert sport_watch.save(w.settings, prefs)
    optional_tools.set_enabled(w.settings, "sport", False)
    screen._fetch_sport()
    assert not w.pending and tv_sport.preferences(w) == Preferences()
    optional_tools.set_enabled(w.settings, "sport", True)
    assert tv_sport.preferences(w) == prefs
    assert _load(home)
