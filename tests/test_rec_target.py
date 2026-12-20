"""One account for a moved job, from rescheduling until the reader closes."""
from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from dopeiptv.core import backup, connections, profiles, rec_target, restream, sync
from dopeiptv.providers.client import make_client

SOURCE = {"id": "a", "server": "https://p.example.org", "username": "me", "password": "old"}
JOB = {"source": "a", "source_kind": "xtream", "stream_key": "5",
       "auto_target": rec_target.stamp(SOURCE), "url_later": {"source": "a", "stream_id": 5}}


@pytest.mark.parametrize("key", [
    "rec_auto_showing", "rec_auto_archive", "rec_auto_source", "_prepare_second_subtitle",
])
def test_opt_ins_stay_here_for_one_profile(key):
    assert profiles.is_own(key)
    for k in (key, profiles.stored_key(key, "ann")):
        assert not sync.syncable(k)
        assert not backup.covered("main", k)


@pytest.mark.parametrize("change", [
    {"kind": "local"}, {"id": "b"}, {"username": "you"}, {"server": "https://p.example.org/other"},
    {"disabled": True}, {"options": {"load_off": ["live"]}}, {"password": ""},
])
def test_replaced_or_unavailable_source_cannot_receive_an_old_booking(change):
    assert not rec_target.matches(JOB, dict(SOURCE, **change))
    assert rec_target.address_for(JOB, dict(SOURCE, **change), None, make_client) is None


def test_only_the_booked_channel_and_login_are_used():
    assert not rec_target.matches(dict(JOB, stream_key="6"), SOURCE)
    assert not rec_target.matches(dict(JOB, url_later={"source": "b", "stream_id": 5}), SOURCE)
    assert not rec_target.matches(dict(JOB, url_later={"source": "a", "stream_id": "5/../7"}), SOURCE)
    rotated = dict(SOURCE, password="changed")
    resolve = rec_target.address_for(JOB, rotated, SimpleNamespace(value=lambda _, default: default), make_client)
    assert resolve() == "https://p.example.org/live/me/changed/5.ts"
    assert "changed" not in repr(JOB)


def test_an_evicted_reader_blocks_an_open_but_a_known_other_login_can_record():
    accounts = rec_target.accounts([SOURCE, dict(SOURCE, id="b", username="you")])
    finish = threading.Event()
    reader = connections.StreamReader(target=finish.wait, args=(5,), daemon=True)
    reader.start()
    try:
        feed = SimpleNamespace(_thread=reader, ingest=SimpleNamespace(_thread=reader))
        b = {"status": "recording", "source": "b", "_feed": feed}
        assert rec_target.idle(JOB, accounts, [JOB, b], [])
        assert not rec_target.idle(JOB, accounts, [JOB], [])
        assert not rec_target.idle(JOB, accounts, [dict(b, source="a")], [])
    finally:
        finish.set()
        reader.join(2)
    assert rec_target.idle(JOB, accounts, [JOB], [])


def test_a_recording_invalidates_a_stale_admission_even_on_an_alias():
    checks = []

    def other_uses(source):
        checks.append(source)
        if len(checks) == 1:
            # The server checked the player before the recording was due,
            # then the recorder got the last slot during that check.
            assert server.recording_turn({"a", "alias"})
            return 0
        return 1

    server = restream.Restreamer(lambda: None, lambda _: 1, lambda: 1, others=other_uses)
    try:
        with pytest.raises(restream.Busy):
            server.hold_direct("alias", "", "TV", "device", if_room=True)
        assert len(checks) >= 2 and not server.in_use()
        held = server.hold_direct("alias", "", "TV", "device")
        assert not server.recording_turn({"a", "alias"})
        server.let_go_of(held)
        assert server.recording_turn({"a", "alias"})
    finally:
        server.close()
    assert not server.recording_turn({"a"})
