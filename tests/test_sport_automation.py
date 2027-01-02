"""Sport automation uses local channels and XMLTV, without opening any stream."""
from __future__ import annotations

import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from dopeiptv.core import privacy, series_rules, sport_watch
from dopeiptv.core.recording import RecordingManager
from dopeiptv.core.sport_watch import Preferences, Watch
from dopeiptv.core.stores import CategoryOverrides, ChannelOverrides
from dopeiptv.i18n import tr
from dopeiptv.providers.client import M3UClient, XtreamClient
from dopeiptv.providers.epg import XmltvGuide, parse_xmltv_full
from dopeiptv.services.reminders import ReminderStore
from dopeiptv.ui import mw_sport_watch
from dopeiptv.ui.mw_profiles import _ProfilesMixin
from dopeiptv.ui.mw_recording import _RecordingMixin
from dopeiptv.ui.mw_reminders import _RemindersMixin, reminder_title

WATCH = Watch("Malmö", remind=True, record=True, extra=15, extend=True)


class Settings(dict):
    value = dict.get
    setValue = dict.__setitem__


class Recorder:
    add_job = RecordingManager.add_job
    update_job_times = RecordingManager.update_job_times
    _put_off = staticmethod(RecordingManager._put_off)
    extend_sport = RecordingManager.extend_sport
    full = False
    recorder = staticmethod(lambda: ("ffmpeg", "ffmpeg"))
    refresh_shared = tick = _save = staticmethod(lambda: None)
    jobs_changed = SimpleNamespace(emit=lambda: None)

    def __init__(self):
        self.jobs = []

    def total_cap_exceeded(self):
        return self.full


def _guide(start, duration=3600):
    def timestamp(t):
        return datetime.fromtimestamp(t, timezone.utc).strftime("%Y%m%d%H%M%S +0000")

    xml = f"""<tv><channel id="sport"><display-name>Sport</display-name></channel>
    <programme channel="sport" start="{timestamp(start)}" stop="{timestamp(start + duration)}">
    <title>Allsvenskan</title><sub-title>Malmö - Kalmar 2–1</sub-title><category>Sport</category>
    </programme><programme channel="sport" start="{timestamp(start + 8000)}" stop="{timestamp(start + 9600)}">
    <title>Malmö</title><category>News</category></programme></tv>"""
    g = XmltvGuide(None)
    g._by_id, g._by_name, g._meta = parse_xmltv_full(xml.encode(), 7)
    g._loaded = True
    return g


class Window(mw_sport_watch._SportWatchMixin, _RemindersMixin, _ProfilesMixin):
    _rec_extra = _RecordingMixin._rec_extra
    _scheduled_address = _RecordingMixin._scheduled_address
    _rec_source = lambda self: {"source": self.source}
    _conn_accounts = lambda self: {"a": "both", "b": "both"}
    _conn_cap = lambda self, account: self.limit if account == "both" else 1
    _rec_more = lambda self, pid: pid == self.source and self.more
    _tuner_cache = lambda self: SimpleNamespace(state=lambda pid: SimpleNamespace(tuners=self.tuners))
    limit, more, tuners = 1, False, None
    _load_off = lambda self: frozenset()
    _epg_delay_minutes = lambda self: self.delay
    _profile_kids = lambda self: self.kids
    _kids_allowed = lambda self, mode: None
    _own = lambda self, settings: settings
    _catalog_filter = lambda self, mode: lambda ch: ch["stream_id"] not in self.hidden
    channel_display_name = lambda self, ch: ch["name"]
    source, pool, delay, kids = "a", None, 10, False

    def __init__(self):
        self.start = int(time.time()) + 3600
        self.xmltv = _guide(self.start)
        self.settings = Settings()
        self.status = []
        self._flash_status = self.status.append
        self.reminders = ReminderStore(self.settings, self.source)
        self.overrides = CategoryOverrides(self.settings)
        self.channel_ov = ChannelOverrides(self.settings)
        self.rec = Recorder()
        self.hidden = set()
        self.channels = [{"stream_id": i, "name": f"TV {i}", "category_id": str(i), "epg_channel_id": "sport"}
                         for i in (1, 2)]
        self.client = SimpleNamespace(held_live=lambda: self.channels, slow_links=True,
                                      live_url=lambda *_: pytest.fail("portal contacted"),
                                      live_streams=lambda *_: pytest.fail("provider contacted"),
                                      live_categories=lambda: pytest.fail("category request"))
        self.save(WATCH)

    def save(self, *watches, hide=False):
        assert sport_watch.save(self.settings, Preferences(tuple(watches), hide))


@pytest.fixture()
def win(monkeypatch):
    def sync(pool, work, done, failed, *args):
        done(work(*args))
    monkeypatch.setattr(mw_sport_watch, "run_async", sync)
    return Window()


def test_an_inferred_match_never_schedules_a_reminder_or_recording(win):
    from dopeiptv.core import genres, sport
    win.xmltv._meta.clear()
    win.xmltv._by_id["sport"] = ([win.start], [win.start + 3600], ("Malmö FF – AIK",), ("",))
    assert win.xmltv.airings_where(win.channels, win.start, win.start + 3600, genres.SPORT,
                                   fallback=sport.fixture)
    win._check_sport_watch()
    assert not win.reminders.all() and not win.rec.jobs


@pytest.mark.parametrize("delay", [-10, 10])
def test_one_booking_for_two_watches_simulcasts_and_sources_even_after_deletion(win, delay):
    win.delay = delay
    win.save(WATCH, Watch("Allsvenskan", "league", True, True, 5))
    win.settings[series_rules.PAD_BEFORE_KEY] = 2
    win.settings[series_rules.PAD_AFTER_KEY] = 3
    win._sport_watch_changed()
    win._check_sport_watch()
    [r] = win.reminders.all()
    [job] = win.rec.jobs
    start = win.start + delay * 60
    assert (r["start"], r["stop"]) == (start, start + 3600)
    assert job["title"] == r["title"] == "Allsvenskan · Malmö - Kalmar 2–1"
    assert (job["prog_start"], job["prog_stop"]) == (start, start + 3600)
    assert job["start"] == start - 120 and job["stop"] == start + 3600 + (3 + 15) * 60
    assert job[RecordingManager.LATER] == {"source": "a", "stream_id": 1}
    win.reminders.remove(1, start)
    win.rec.jobs.clear()
    for pid in ("a", "b"):
        win.source = pid
        win.reminders = ReminderStore(win.settings, pid)
        win._check_sport_watch()
        assert not win.reminders.all() and not win.rec.jobs


def test_profile_reminders_never_duplicate_a_shared_recording(win):
    win._check_sport_watch()
    win.settings = Settings()
    win.reminders = ReminderStore(win.settings, "a")
    win._profile_gen += 1
    win.save(WATCH, hide=True)
    win._check_sport_watch()
    assert len(win.rec.jobs) == 1
    assert win.reminders.all()[0]["title"] == tr("sport_hidden")


def test_only_explicit_actions_and_no_spoilers_in_saved_data_or_changed_notifications(win):
    win.save(Watch("Malmö"))
    win._check_sport_watch()
    assert not win.reminders.all() and not win.rec.jobs
    win.save(Watch("Malmö", remind=True))
    win._check_sport_watch()
    assert not win.rec.jobs
    [r] = win.reminders.all()
    win.save(WATCH, hide=True)
    win._sport_watch_changed()
    assert reminder_title(win, r) == win.rec.jobs[0]["title"] == tr("sport_hidden")
    assert "Kalmar" not in repr(win.rec.jobs) and "Kalmar" not in win.settings["sport_taken"]
    calls = []
    win._choice_dialog = lambda *args: calls.append(args)
    win._fire_reminder(r)
    win._fire_reminders([r, r])
    assert len(calls) == 2 and "Kalmar" not in repr(calls)


def test_overlapping_extra_minutes_across_one_account_and_full_disk_block_recordings(win):
    stop = win.start + 600 + 3600
    win.rec.jobs.append({"status": "scheduled", "source": "b", "start": stop + 300, "stop": stop + 1800})
    win._check_sport_watch()
    assert len(win.rec.jobs) == 1 and len(win.reminders.all()) == 1
    win.rec.jobs.clear()
    win.rec.full = True
    win._check_sport_watch()
    assert not win.rec.jobs
    win.rec.full = False
    win._check_sport_watch()
    assert len(win.rec.jobs) == 1


def test_extend_only_the_same_booking_before_it_starts_and_with_capacity(win):
    win._check_sport_watch()
    [job] = win.rec.jobs
    stop = job["stop"]
    win.xmltv = _guide(win.start, 3900)
    win.rec.jobs.append({"status": "scheduled", "source": "a", "start": stop, "stop": stop + 1800})
    win._check_sport_watch()
    assert job["stop"] == stop
    win.rec.jobs.pop()
    win._check_sport_watch()
    win._check_sport_watch()
    assert job["stop"] == stop + 300
    job["status"] = "recording"
    win.xmltv = _guide(win.start, 4500)
    win._check_sport_watch()
    assert job["stop"] == stop + 300


def test_cancelled_match_does_not_authorise_extending_another_profiles_booking(win):
    win._check_sport_watch()
    first = win.settings, win.reminders
    cancelled = win.rec.jobs.pop()
    win.settings = Settings()
    win.reminders = ReminderStore(win.settings, win.source)
    win._profile_gen += 1
    win.save(WATCH)
    win._check_sport_watch()
    second = win.settings, win.reminders
    [job] = win.rec.jobs
    assert job["id"] != cancelled["id"] and job["sport_id"] == cancelled["sport_id"]
    stop = job["stop"]
    win.settings, win.reminders = first
    win._profile_gen += 1
    win.xmltv = _guide(win.start, 3900)
    win._check_sport_watch()
    assert job["stop"] == stop
    win.settings, win.reminders = second
    win._profile_gen += 1
    win._check_sport_watch()
    assert job["stop"] == stop + 300


@pytest.mark.parametrize("more,tuners,allowed", [(False, 2, False), (True, 1, False), (True, 2, True)])
@pytest.mark.parametrize("extend", [False, True])
def test_booking_and_extension_need_permission_and_tuner_capacity(win, more, tuners, allowed, extend):
    win.limit, win.more, win.tuners = 2, more, tuners
    if extend:
        win._check_sport_watch()
        [job] = win.rec.jobs
        start = job["stop"]
        win.xmltv = _guide(win.start, 3900)
    else:
        start = win.start + 600
    win.rec.jobs.append({"status": "scheduled", "source": "b", "start": start, "stop": start + 900})
    win._check_sport_watch()
    if extend:
        assert job["stop"] == start + (300 if allowed else 0)
    else:
        assert len(win.rec.jobs) == (2 if allowed else 1)


def test_m3u_guide_fallback_cannot_download_a_playlist(win, monkeypatch):
    win.client = M3UClient("https://tv.invalid/channels")
    win._guide_grid = SimpleNamespace(_all_channels=win.channels)
    monkeypatch.setattr(win.client, "authenticate", lambda: pytest.fail("playlist requested"))
    win._check_sport_watch()
    assert not win.rec.jobs and not win.reminders.all()
    # When a playlist has been loaded, use its own channels and addresses.
    ch = dict(win.channels[1], _url="https://tv.invalid/sport.ts")
    win.client._channels = [ch]
    win.client._by_stream_id = {ch["stream_id"]: ch}
    win.client._loaded = True
    win._check_sport_watch()
    [job] = win.rec.jobs
    assert job["url"] == ch["_url"] and win.reminders.all()[0]["stream_id"] == 2


@pytest.mark.parametrize("change", ["private", "demo", "profile", "locked", "client", "guide", "delay", "edit", "hidden"])
def test_ignore_stale_scans_and_newly_hidden_channels(win, monkeypatch, change):
    pending = []

    def defer(pool, work, done, failed, *args):
        pending.append((done, work(*args)))
    monkeypatch.setattr(mw_sport_watch, "run_async", defer)
    win._check_sport_watch()
    [(done, result)] = pending
    assert result
    if change == "private":
        monkeypatch.setattr(privacy, "withheld", lambda: True)
    elif change == "demo":
        monkeypatch.setattr(privacy, "keeping_nothing", lambda: True)
    elif change == "profile":
        win._profile_gen += 1
    elif change == "locked":
        win._profile_must_pick = True
    elif change == "client":
        win.client = object()
    elif change == "guide":
        win.xmltv = _guide(win.start)
    elif change == "delay":
        win.delay += 5
    elif change == "edit":
        win.save()
    else:
        win.hidden.update((1, 2))
    done(result)
    assert not win.rec.jobs and not win.reminders.all()


def test_kids_need_known_allowed_categories_and_never_schedule_shared_recordings(win):
    win.kids = True
    win._check_sport_watch()
    assert not win.reminders.all()
    win._kids_note_cats("live", [{"category_id": "1", "category_name": "Adult XXX"},
                                 {"category_id": "2", "category_name": "Sports"}])
    win._check_sport_watch()
    [r] = win.reminders.all()
    assert r["stream_id"] == 2 and not win.rec.jobs
    win.channel_ov.update("live", "2", hidden=True)
    assert not win._sport_reminder_allowed(r)


def test_held_channels_never_fetch_a_missing_playlist():
    client = XtreamClient("https://tv.invalid", "sample-user", "sample-password")
    assert not client.held_live()
    client._list_cache[("get_live_streams", None)] = (time.time(), [{"stream_id": 5}])
    assert client.held_live() == [{"stream_id": 5}]
    assert not M3UClient("https://tv.invalid/channels").held_live()


def test_manual_spoiler_free_reminder_still_checks_channel_permissions_when_due(win):
    win.save(WATCH, hide=True)
    win._show_toast = lambda *_: None
    entry = sport_watch.hidden_entry({"start_timestamp": win.start,
                                      "stop_timestamp": win.start + 900}, tr("sport_hidden"))
    win._add_reminder(win.channels[0], entry, sport=True)
    reminder, = win.reminders.all()
    assert reminder["rule"] == "sport:manual" and win._sport_reminder_allowed(reminder)
    win.hidden.add(1)
    assert not win._sport_reminder_allowed(reminder)


def test_sport_hidden_pauses_planning_without_losing_rules_or_existing_jobs(win):
    from dopeiptv.core import optional_tools
    optional_tools.set_enabled(win.settings, "sport", False)
    win._sport_watch_changed()
    assert not win.rec.jobs and not win.reminders.all()
    optional_tools.set_enabled(win.settings, "sport", True)
    win._sport_watch_changed()
    assert len(win.rec.jobs) == len(win.reminders.all()) == 1
    optional_tools.set_enabled(win.settings, "sport", False)
    win._sport_watch_changed()
    assert len(win.rec.jobs) == len(win.reminders.all()) == 1
    assert sport_watch.load(win.settings).watches == (WATCH,)
