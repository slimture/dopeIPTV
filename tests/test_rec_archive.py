"""Plan without contacting a source, record only a complete archive window."""
from __future__ import annotations

import json
import time
from datetime import datetime
from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QApplication

from dopeiptv.core import rec_archive as archive, rec_claims, rec_close, rec_target, series_rules as sr
from dopeiptv.core.recording import RecordingManager
from dopeiptv.providers.client import XtreamClient
from dopeiptv.services.server_recorder import ServerRecorder
from dopeiptv.ui.mw_recording import _RecordingMixin
from tests.test_recording_address_later import _rec, _wait

CHANNEL = {"stream_id": 7, "name": "Seven", "tv_archive": "1", "tv_archive_duration": 2}
NOW = 1_800_000_000


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _job(now=NOW):
    return {"id": "j", "status": "scheduled", "stream_key": "7", "title": "The Show",
            "source": "p", "source_kind": "xtream", "channel": "Seven", "episode": "2:4",
            "priority": 1, "folder": "Shows", "url": "https://tv.example/live/user/password/7.ts",
            "prog_start": now + 3600, "prog_stop": now + 5400,
            "start": now + 3480, "stop": now + 5700}


def _find(job, channels=(CHANNEL,), keep=lambda _ch: True, rule=None, *, shifted=300):
    def programmes(ch, start, stop, match):
        return [{"start_timestamp": job["prog_start"] - 300, "stop_timestamp": job["prog_stop"] - 300,
                 "title": "The Show", "season": 2, "episode": 4}]
    return archive.find(job, channels, programmes, keep, job["start"] - 3000, shifted, rule)


@pytest.mark.parametrize("changes", [
    {"tv_archive": False}, {"tv_archive_duration": 0}, {"tv_archive_duration": "999"},
    {"tv_archive_duration": None}, {"tv_archive": "1e999"}, {"_xs": True}, {"drm": "protected"},
    {"stream_id": "../7"}, {"stream_id": "７"}, {"stream_id": 8},
])
def test_unusable_or_ambiguous_channel_not_offered(changes):
    ch = dict(CHANNEL, **changes)
    assert not _find(_job(), [ch])
    assert not _find(_job(), [CHANNEL, dict(CHANNEL, name="Another")])


def test_same_channel_and_exact_slot_needed_even_for_a_rule():
    rule = sr.make_rule("The Show", channel=CHANNEL)
    job = dict(_job(), rule=rule["id"])
    assert _find(job, rule=rule)
    assert not _find(job)
    assert not _find(job, rule=dict(rule, action=sr.REMIND))
    assert not _find(job, rule=rule, keep=lambda ch: False)
    assert not _find(_job(), shifted=0)
    for fields in ({"source_kind": "stalker"}, {"source_kind": "m3u"}, {"episode": "2:5"},
                   {"title": "Another Show"}, {"_elsewhere": {"who": "server"}}, {"_asking": 2}):
        assert not _find(dict(_job(), **fields))


def test_slot_protects_the_whole_account_including_aliases_and_the_learned_depth():
    job = _job()
    candidate = _find(job)
    aliases = {"p": "shared", "alias": "shared"}
    first = archive.slot([job], job, candidate, aliases, NOW)
    assert first[0] > job["stop"] and first[1] - first[0] >= job["stop"] - job["start"]
    other = dict(job, id="o", source="alias", start=first[1] - 1, stop=first[1] + 60)
    assert archive.slot([job, other], job, candidate, aliases, NOW)[0] > other["stop"]
    assert archive.slot([job, other], job, candidate, {}, NOW) == first
    other.update(stop=None, status="recording", source="")
    assert archive.slot([job, other], job, candidate, aliases, NOW) is None
    assert archive.slot([job], job, candidate.limited(60), {}, NOW) is None
    assert not candidate.limited(0)
    duplicate = dict(job, id="duplicate")
    assert not archive.slot([job, duplicate], job, candidate, {}, NOW)
    job["prog_stop"] -= 1
    assert archive.slot([job], job, candidate, aliases, NOW) is None


def _schedule(rec, now):
    job = _job(now)
    rec.jobs.append(job)
    candidate = _find(job)
    assert not archive.schedule(rec, job, candidate, {}, now)
    assert archive.schedule(rec, job, candidate, {}, now, auto_target="target")
    return job


def test_reload_keeps_guide_window_priority_and_folder_and_no_address(app, tmp_path):
    rec = _rec(tmp_path)
    now = int(time.time())
    job = _schedule(rec, now)
    saved = rec.settings.value("recording_jobs")
    assert "password" not in saved and "https://" not in saved
    assert "stream_id" not in job[rec.LATER]
    assert json.loads(saved)[0]["url"] == ""
    newer = _rec(tmp_path).jobs[0]
    for key in ("id", "prog_start", "prog_stop", "priority", "folder", "stream_key", "episode"):
        assert newer[key] == _job(now)[key]
    assert newer["start"] > newer["prog_stop"] and archive.is_archive(newer)
    assert _RecordingMixin._job_item(None, newer)["_archive"]
    assert not rec._claim_info(newer)["stream_key"]
    moved = dict(newer, url_later={"source": "p", "stream_id": 7})
    assert not rec._claim_info(moved)["stream_key"]
    newer.update(status="recording", _claim_state="recording", url="https://secret")
    assert not rec._saved(newer)["url"]
    assert not rec_close.carriable(newer, now, lambda j: True, lambda j: True)


def _due(rec):
    now = int(time.time() // 60) * 60 - 6000
    job = _schedule(rec, now)
    assert archive.ready(job, time.time())
    rec.may_open = lambda j: rec.OPEN
    client = XtreamClient("https://tv.example", "viewer", "password")
    rec.address_for = lambda j: lambda: archive.address(j, client, 30)
    spawned = []

    def spawn(j):
        spawned.append(j["url"])
        j.update(status="recording", _own=True)

    rec._spawn = spawn
    return job, spawned


@pytest.mark.parametrize("change", ["nothing", "busy", "target", "cancel", "live", "expired"])
def test_account_source_and_cancellation_rechecked_after_address(app, tmp_path, change):
    rec = _rec(tmp_path)
    rec.claims = rec_claims.Claims(str(tmp_path / rec_claims.FOLDER), rec_claims.WINDOW)
    job, spawned = _due(rec)
    if change == "live":
        rec.address_for = lambda j: lambda: "https://tv.example/live/user/pass/7.ts"
    rec.tick()
    assert job.get("_asking") is not None
    if change == "busy":
        rec.may_open = lambda j: rec.HOLD
    elif change == "target":
        job["auto_target"] = "changed"
    elif change == "cancel":
        rec.claims.ask_stop(job["id"])
    elif change == "expired":
        job["url_later"]["archive"]["depth"] = 1
    assert _wait(app, lambda: job.get("_asking") is None or job["status"] != "scheduled")
    if change == "nothing":
        stamp = datetime.fromtimestamp(job["url_later"]["archive"]["start"] + 1800)
        assert spawned == [f"https://tv.example/timeshift/viewer/password/37/{stamp:%Y-%m-%d:%H-%M}/7.ts"]
        assert rec.claims.read(job["id"]).info["own"] is True
    else:
        assert not spawned
        if change == "busy":
            assert job["_held"] and not job["url"]
        if change == "cancel":
            assert job["status"] == "cancelled"
        if change in ("expired", "live"):
            assert job["error"] == rec_target.ARCHIVE_UNAVAILABLE
    assert "password" not in rec.settings.value("recording_jobs")
    rec.claims.free(job["id"])


def test_no_live_fallback_and_no_start_without_a_complete_window(app, tmp_path):
    rec = _rec(tmp_path)
    job, spawned = _due(rec)
    client = SimpleNamespace(timeshift_urls=lambda *_: ["https://tv.example/live/user/pass/7.ts"])
    assert not archive.address(job, client, 0)
    job["stop"] -= 240
    rec.tick()
    assert job["error"] == rec_target.ARCHIVE_UNAVAILABLE and not spawned
    assert RecordingManager.address_later(job)


def test_desktop_and_server_build_the_same_archive_without_resolving_live(app, tmp_path, monkeypatch):
    rec = _rec(tmp_path)
    j, _spawned = _due(rec)
    source = {"id": "p", "kind": "xtream", "server": "https://tv.example",
              "username": "viewer", "password": "secret/password"}
    j["auto_target"] = rec_target.stamp(source)
    rec.settings.setValue("replay_delay_min", -15)
    host = SimpleNamespace(playlist_store=SimpleNamespace(get=lambda pid: source), settings=rec.settings,
                           _source=lambda pid: source)

    def never(*args, **kwargs):
        pytest.fail("live channel requested for an archive recording")

    monkeypatch.setattr(XtreamClient, "live_url", never)
    start = datetime.fromtimestamp(j["url_later"]["archive"]["start"] - 900)
    expected = f"https://tv.example/timeshift/viewer/secret%2Fpassword/37/{start:%Y-%m-%d:%H-%M}/7.ts"
    assert _RecordingMixin._rec_address_for(host, j)() == expected
    assert ServerRecorder._address_for(host, j)() == expected
    source["username"] = "different"
    assert _RecordingMixin._rec_address_for(host, j) is None
    assert ServerRecorder._address_for(host, j) is None


def test_handover_takes_the_guard_from_settings_never_a_live_url_from_a_claim(app, tmp_path):
    rec = _rec(tmp_path)
    moved = dict(_job(), auto_target="target", url_later={"source": "p", "stream_id": 7},
                 carry={"at": NOW + 3700})
    remote = rec._from_claim(SimpleNamespace(job="j", info=rec._claim_info(moved)))
    assert not rec.address_later(remote) and not remote["url"]
    assert rec._carried_in(remote, moved)
    assert rec.address_later(remote) and not remote["url"]
    assert rec_target.guarded(remote)
    for key in ("auto_target", "source", "source_kind", "stream_key", "url_later"):
        assert remote[key] == moved[key]
