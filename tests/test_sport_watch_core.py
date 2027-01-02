"""Sport matching is local, profile specific and never schedules on broken settings."""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from dopeiptv.core import profiles
from dopeiptv.core.recording import RecordingManager
from dopeiptv.core.sport_watch import (
    MAX_WATCHES, Preferences, Watch, hidden_entry, load, matches, matching, save, valid,
)


def test_matching_names_and_accents():
    entry = {"title": "Allsvenskan", "subtitle": "Malmö FF – AIK", "description": "Hammarby"}
    watches = (Watch("AIK"), Watch("MALMO ff"), Watch("Allsvenskan", kind="league"))
    assert matching(entry, (*watches, Watch("Hammarby"))) == watches
    assert not matches({"title": "AIKarna"}, "AIK")
    assert not matches(entry, "Hammarby")
    assert matches(entry, "")
    assert matches(entry, "FF-AIK")
    assert matches({"title": "決勝戦日本対中国"}, "日本")
    assert not matches({"title": 22, "subtitle": ["test"]}, "test")
    assert not matches(entry, "...")
    assert not matches(entry, "Allsvenskan Malmö")


def test_only_clock_in_hidden_entry():
    entry = {"title": "1-0", "subtitle": "Champions", "description": "Results", "icon": "x",
                 "start_timestamp": 123, "stop_timestamp": 456, "episode": "Goals"}
    assert hidden_entry(entry, "Match") == {"title": "Match", "start_timestamp": 123, "stop_timestamp": 456}
    assert entry["title"] == "1-0"


def test_profile_preferences_and_damaged_settings():
    data = {}
    settings = SimpleNamespace(value=data.get, setValue=data.__setitem__)
    assert profiles.is_own("sport_watch") and profiles.is_own("sport_taken")
    assert profiles.stored_key("sport_watch", "bob") != profiles.stored_key("sport_watch", "alice")
    prefs = Preferences((Watch("Malmö FF", record=True, extend=True, extra=30),), True)
    assert save(settings, prefs)
    assert load(settings) == prefs
    assert not save(settings, Preferences((Watch("Malmö FF"), Watch("Malmo-FF"))))
    assert load(settings) == prefs
    for raw in ("{", "", "a" * 70000, [], '{"version": 1, "watches":[null]}',
                json.dumps({"version": 1, "watches": [{"term": "AIK", "record": "false"}]})):
        data["sport_watch"] = raw
        assert load(settings) == Preferences()


@pytest.mark.parametrize("bad", [
    Watch("a"), Watch("." * 3), Watch("x" * 81), Watch("AIK", extra=121),
    Watch("AIK", extra=-1), Watch("AIK", extra=True), Watch("AIK", kind="club"),
    Watch(" match"), Watch("a\nb"), Watch("AIK", remind="yes"),
])
def test_watch_validation(bad):
    assert not valid(Preferences((bad,)))
    assert not valid(Preferences(tuple(Watch("team" + str(i)) for i in range(MAX_WATCHES + 1))))


def test_extend_keeps_padding_and_caps_total_change():
    start = int(time.time()) + 5000
    end = start + 7200
    job = {"id": "1", "status": "scheduled", "sport_extend": True, "sport_id": "match",
               "start": start, "stop": end + 600, "prog_stop": end}
    saved = []
    rec = SimpleNamespace(jobs=[job], _save=lambda: saved.append(1), _put_off=RecordingManager._put_off,
                          jobs_changed=SimpleNamespace(emit=lambda: None))
    rec.update_job_times = lambda *a: RecordingManager.update_job_times(rec, *a)

    def extend(value):
        return RecordingManager.extend_sport(rec, job, value)

    assert not RecordingManager.extend_sport(rec, job.copy(), end + 500)
    for value in (end, end - 1, float("nan"), None, "invalid", end + 7201):
        assert not extend(value)
    assert extend(end + 1800)
    assert job["stop"] == end + 2400
    assert extend(end + 7200)
    assert job["stop"] == end + 7800
    assert not extend(end + 7201)
    assert len(saved) == 2
    for key, value in (("start", start-6000), ("status", "recording"), ("sport_extend", False)):
        job.update(start=start, status="scheduled", sport_extend=True, prog_stop=end)
        job[key] = value
        assert not extend(end + 60)
