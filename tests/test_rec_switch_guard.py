"""Tests for recording edits shared by a window and a headless recorder."""
from __future__ import annotations

import time

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from dopeiptv.core import rec_archive, rec_claims as rc, rec_conflicts, rec_target  # noqa: E402
from dopeiptv.core.recording import RecordingManager  # noqa: E402
from tests.test_recording_due import A7, Store, Window, app  # noqa: E402, F401
from tests.test_server_recorder import _manager, _stored  # noqa: E402

pytestmark = pytest.mark.usefixtures("app")


@pytest.fixture()
def pair(tmp_path):
    path = tmp_path / "r.ini"
    now = time.time()
    job = {"id": "j", "title": "Show", "folder": "Saved", "source": "a",
           "source_kind": "xtream", "stream_key": "7", "status": "scheduled", "url": A7,
           "start": now + 2400, "stop": now + 3300, "prog_start": now + 2400,
           "prog_stop": now + 3300, "priority": 1}
    _stored(path, job)
    spawned = []
    a, b = [_manager(path, who, spawned) for who in (rc.WINDOW, rc.SERVER)]
    for mgr in (a, b):
        mgr.may_open = lambda j: RecordingManager.OPEN
        mgr._ask_address = lambda j: j.update(_asking=time.monotonic(), _ask_target=RecordingManager._address_target(j))
    try:
        yield a, b, spawned
    finally:
        a.shutdown()
        if not b._shut:
            b.shutdown()


def _cross(a):
    j, = a.jobs
    assert a.move_showing(j, source="a", target="c", auto_target=rec_target.stamp(Store().get("c")), stream_id=7,
                          channel="Seven", start=j["start"], stop=j["stop"],
                          prog_start=j["prog_start"], prog_stop=j["prog_stop"])
    return j


def test_identical_stream_numbers_cross_computers_remain_one_booking(pair):
    a, b, spawned = pair
    j = _cross(a)
    b.refresh_shared()
    remote, = b.jobs
    assert remote["id"] == j["id"]
    assert remote["url"] == "" and remote["source"] == "c"
    assert remote[RecordingManager.LATER] == {"source": "c", "stream_id": 7}
    assert remote["source_kind"] == "xtream"
    assert remote["folder"] == "Saved" and remote["priority"] == 1
    assert remote["auto_target"] == j["auto_target"]
    a.cancel("j")
    b.tick()
    assert remote["status"] == "cancelled" and not spawned


def test_archive_cross_computer_stays_a_replay_and_can_be_cancelled(pair):
    a, b, spawned = pair
    j, = a.jobs
    c = rec_archive.Candidate({"stream_id": 7}, "a", j["start"], j["stop"], j["prog_start"],
                              j["prog_stop"], 1440)
    assert rec_archive.schedule(a, j, c, {}, time.time(), auto_target=rec_target.stamp(Store().get("a")))
    b.refresh_shared()
    remote, = b.jobs
    assert rec_archive.is_archive(remote) and not remote["url"]
    assert remote["url_later"] == j["url_later"]
    assert remote["start"] > j["prog_stop"]
    b.cancel("j")
    a.tick()
    assert j["status"] == "cancelled" and not spawned


@pytest.mark.parametrize("flag", ["_held", "_claim_state", "_asking", "_elsewhere", "_opening",
                                  "_carrying", "_go_ahead", "carry"])
def test_claimed_job_is_immovable(pair, flag):
    a, _, _spawned = pair
    j, = a.jobs
    j[flag] = {"own": True} if flag == "_elsewhere" else True
    assert not rec_conflicts.movable(j, "a", time.time())
    assert not a.move_showing(j, source="a", target="c", auto_target=rec_target.stamp(Store().get("c")), stream_id=7,
                              channel="Seven", start=j["start"], stop=j["stop"],
                              prog_start=j["prog_start"], prog_stop=j["prog_stop"])
    j.pop(flag)


def test_remote_stop_while_the_assigned_recorder_waits_for_a_url(pair):
    a, b, spawned = pair
    j = _cross(a)
    a.update_job_times("j", time.time() - 1, j["stop"])
    a.tick()
    assert "_asking" in j
    b.tick()
    assert b.jobs[0]["_elsewhere"]["who"] == rc.WINDOW
    b.cancel("j")
    a._address_came("j", "https://c.example.com/live/u/p/7.ts", "")
    assert not spawned and j["status"] == "cancelled"


def test_player_started_after_first_capacity_check_blocks_an_open(pair):
    a, b, spawned = pair
    b.shutdown()
    j = _cross(a)
    win = Window(a)
    win.playlist_store.items["c"]["password"] = "p"
    win.playlist_store.active_id = "c"
    a.may_open = win._rec_may_open
    a.update_job_times("j", time.time() - 1, j["stop"])
    a.tick()
    assert "_asking" in j
    win.plays("https://c.example.com/live/u/p/8.ts", 8)
    a._address_came("j", "https://c.example.com/live/u/p/7.ts", "")
    assert not spawned


def test_overlap_uses_target_account_and_priorities(pair):
    a, _, _spawned = pair
    j, = a.jobs
    accounts = {"a": "a", "b": "a", "c": "c", "d": "c"}
    lower = dict(j, id="lower", source="b", priority=-1)
    target = dict(j, id="busy", source="d", start=j["stop"] - 1)
    jobs = [j, lower]
    assert rec_conflicts.displaced(jobs, lower, accounts, 1)
    assert not rec_conflicts.displaced(jobs, j, accounts, 1)
    assert rec_conflicts.room(jobs, lower, accounts, 1, lower["start"], lower["stop"], target="c")
    jobs.append(target)
    assert not rec_conflicts.room(jobs, lower, accounts, 1, lower["start"], lower["stop"], target="c")


def test_another_recorder_woke_up_after_the_reassigned_job_started(pair):
    a, b, spawned = pair
    j = _cross(a)
    a.update_job_times("j", time.time() - 1, j["stop"])
    a.tick()
    assert "_asking" in j
    j["_own"] = True  # Simulate the connection the fake spawn would own.
    a._address_came("j", "https://a.example.com/live/w/p/7.ts", "")
    assert spawned == [(rc.WINDOW, "Show")]
    b.refresh_shared()
    remote, = b.jobs
    assert remote["_elsewhere"]["own"]
    assert remote["source"] == "c" and not remote.get("url")
    assert not rec_target.idle({"source": "c"}, rec_target.accounts(Store().playlists()), b.jobs, [])


def test_missed_archive_edit_cannot_reopen_the_original_live_address(pair):
    a, b, spawned = pair
    j, = a.jobs
    end = int(time.time() // 60) * 60 - 600
    j.update(url="", auto_target=rec_target.stamp(Store().get("a")), prog_start=end - 900,
             prog_stop=end, start=time.time() - 1, stop=time.time() + 1019,
             url_later={"source": "a", "archive": {"start": end - 900, "stop": end, "depth": 1440}})
    a._save()
    a.tick()
    assert "_asking" in j
    j["_own"] = True
    a._address_came("j", "https://a.example.com/timeshift/u/p/15/stamp/7.ts", "")
    assert spawned == [(rc.WINDOW, "Show")]
    b.refresh_shared()
    remote, = b.jobs
    assert remote["_elsewhere"]["own"]
    assert remote["source"] == "a" and not remote.get("url")
    assert not b.address_later(remote)
    a.claims.free("j")
    b.tick()
    assert remote["status"] == "failed" and len(spawned) == 1
