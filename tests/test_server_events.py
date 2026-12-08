"""The home server's event stream (services/server_events.py, step 6 of
docs/design/server-api.md): Server-Sent Events on the API for a device with
``record``; who is told what (decision 4: only ``admin`` hears what others
watch, a private playback named to nobody); bounded streams, queues and
writes; ``Last-Event-ID``; a stream ended at once by revocation or a new
token; what the restream tells, and the recorder's jobs and the disk as
they change."""
from __future__ import annotations

import io
import json
import socket
import threading
import time

import pytest

from dopeiptv.core import server_identity
from dopeiptv.core.dvr_ingest import wait_until
from dopeiptv.services import server_events as se
from tests.test_server_api import _Conn, _pair, served  # noqa: F401 - the fixture
from tests.test_server_mode import provider, server  # noqa: F401 - the fixtures


# -- who is told what ------------------------------------------------------------------------

def _ev(kind, **data):
    return se.Event(1, kind, data)


def test_only_admin_hears_what_others_watch_and_a_private_one_is_named_to_nobody():
    started = _ev("channel.started", source="p1", stream="12", name="Channel One", viewers=1,
                  private=False, in_use=1, at=5)
    assert se.view(started, True)["name"] == "Channel One"
    other = se.view(started, False)
    assert other == {"source": "p1", "in_use": 1, "at": 5}, \
        "another device: a connection taken, never what"
    private = _ev("channel.started", source="p1", stream="12", name="Channel One", viewers=1,
                  private=True, in_use=1, at=5)
    seen = se.view(private, True)
    assert seen["private"] is True and "name" not in seen and "stream" not in seen
    assert "Channel One" not in json.dumps(se.view(private, False))
    for kind in ("viewer.joined", "viewer.left", "device.paired", "device.revoked"):
        assert se.view(_ev(kind, source="p1", device={"name": "TV"}), False) is None, kind
    assert se.view(_ev("device.paired", device={"name": "TV"}), True) is not None
    rec = _ev("recording.started", job="a1", title="News", channel="One", private=True)
    got = se.view(rec, False)
    assert got["title"] == "" and got["channel"] == "" and got["job"] == "a1"
    assert se.view(_ev("recording.started", title="News", private=False), False)["title"] == "News"


def test_a_frame_is_one_event_whatever_its_words_hold():
    ev = se.Event(7, "recording.started", {})
    raw = se.frame(ev, {"title": "Line\nbreak\r\nand more"}, "0a1b2c3d")
    head, data, end = raw.decode().split("\n", 2)[0], raw.decode().split("\n")[2], raw[-2:]
    assert head == "id: 0a1b2c3d-7" and data.startswith("data: {") and end == b"\n\n"
    assert raw.count(b"\n\n") == 1


def test_last_event_id_reads_a_run_and_a_number_alone():
    assert se.last_id("0a1b2c3d-1842") == ("0a1b2c3d", 1842)
    assert se.last_id(" 0a1b2c3d-7 ") == ("0a1b2c3d", 7)
    for none in (None, "", "   ", 12):
        assert se.last_id(none) is None, none
    for bad in ("1842", "0A1B2C3D-1", "0a1b2c3d--1", "0a1b2c3d-1e3", "0a1b2c3d-١٢", "x",
                "0a1b2c3d-" + "1" * 19, "0a1b2c3d-1\x00"):
        assert se.last_id(bad) == (se.NO_RUN, 0), bad


# -- the hub: bounded, replayed, ended ---------------------------------------------------------

def test_streams_are_few_per_device_and_in_all():
    hub = se.EventHub()
    subs = [hub.subscribe("d_a", True) for _ in range(se.PER_DEVICE)]
    with pytest.raises(se.Full):
        hub.subscribe("d_a", True)
    others = [hub.subscribe(f"d_{i}", False) for i in range(se.STREAMS_MAX - se.PER_DEVICE)]
    with pytest.raises(se.Full):
        hub.subscribe("d_z", False)
    hub.unsubscribe(subs[0])
    assert hub.subscribe("d_z", False)
    assert hub.streams() == se.STREAMS_MAX
    hub.close()
    assert all(s.ended for s in subs[1:] + others)


def test_a_stream_that_cannot_keep_up_is_ended_never_buffered():
    hub = se.EventHub()
    sub = hub.subscribe("d_a", True)
    for i in range(se.QUEUE_MAX):
        hub.publish("tuners.changed", {"in_use": i})
    assert not sub.ended and len(sub.queue) == se.QUEUE_MAX
    hub.publish("tuners.changed", {"in_use": -1})
    assert sub.ended == "too slow" and not sub.queue
    assert hub.take(sub, 0.01) == []


def test_a_reconnect_gets_what_it_missed_else_a_reset():
    hub = se.EventHub()
    for i in range(5):
        hub.publish("tuners.changed", {"in_use": i})
    ids = [e.id for e in hub._ring]
    sub = hub.subscribe("d_a", True, last=(hub.run, ids[2]))
    assert [e.id for e in hub.take(sub, 0.01)] == ids[3:]
    sub = hub.subscribe("d_b", True, last=(hub.run, ids[-1]))
    assert hub.take(sub, 0.05) == [], "nothing missed"
    for stale in ((hub.run, ids[-1] + 10), (se.NO_RUN, 0)):
        sub = hub.subscribe("d_c", True, last=stale)
        got = hub.take(sub, 0.01)
        assert [e.kind for e in got] == ["reset"], stale
        hub.unsubscribe(sub)
    for i in range(se.RING + 10):
        hub.publish("tuners.changed", {"in_use": i})
    sub = hub.subscribe("d_d", True, last=(hub.run, ids[2]))
    assert [e.kind for e in hub.take(sub, 0.01)] == ["reset"], "the ring no longer holds it"


def test_a_replay_larger_than_a_stream_may_hold_is_a_reset_never_ended():
    """More missed than QUEUE_MAX: handed whole, the next event would end
    the stream as too slow - a reset instead, and the stream goes on."""
    hub = se.EventHub()
    hub.publish("tuners.changed", {"in_use": 0})
    first = hub._ring[-1].id
    for i in range(200):
        hub.publish("tuners.changed", {"in_use": i})
    sub = hub.subscribe("d_a", True, last=(hub.run, first))
    hub.publish("settings.changed", {})
    assert not sub.ended
    assert [e.kind for e in hub.take(sub, 0.01)] == ["reset", "settings.changed"]
    for missed in (se.QUEUE_MAX, se.QUEUE_MAX + 1):
        sub = hub.subscribe("d_b", True, last=(hub.run, hub._next - 1 - missed))
        got = [e.kind for e in hub.take(sub, 0.01)]
        assert got == (["reset"] if missed > se.QUEUE_MAX
                       else ["tuners.changed"] * (missed - 1) + ["settings.changed"]), missed
        hub.unsubscribe(sub)


def test_an_id_of_another_run_is_a_reset_whatever_the_clock_did():
    old = se.EventHub()
    for _ in range(50):
        old.publish("tuners.changed", {})
    kept = (old.run, old._ring[-1].id)
    new = se.EventHub()
    for _ in range(60):
        new.publish("tuners.changed", {})
    assert new.run != old.run and new._ring[0].id <= kept[1] <= new._ring[-1].id, \
        "a number this run gave too - the run tells them apart"
    sub = new.subscribe("d_a", True, last=kept)
    assert [e.kind for e in new.take(sub, 0.01)] == ["reset"]


def test_end_device_ends_its_streams_alone():
    hub = se.EventHub()
    a1, a2, b = hub.subscribe("d_a", True), hub.subscribe("d_a", True), hub.subscribe("d_b", True)
    assert hub.end_device("d_a", "revoked") == 2
    assert a1.ended == a2.ended == "revoked" and not b.ended


# -- the recorder's jobs and the disk ----------------------------------------------------------

def test_jobs_are_told_as_they_change_never_what_was_there_before():
    w = se.JobWatch()
    jobs = [{"id": "j1", "status": "scheduled", "start": 100, "stop": 200, "title": "News",
             "channel": "One", "source": "p1"}]
    assert w.look(jobs, 1) == [], "the first look learns"
    jobs = [dict(jobs[0], status="scheduled", _held=True),
            {"id": "j2", "status": "scheduled", "start": 300, "stop": 400, "title": "Film"}]
    assert [k for k, _d in w.look(jobs, 2)] == ["job.changed", "job.added"]
    jobs[0] = dict(jobs[0], status="recording")
    jobs[1] = dict(jobs[1], start=310)
    assert [k for k, _d in w.look(jobs, 3)] == ["recording.started", "job.changed"]
    jobs[0] = dict(jobs[0], status="done")
    jobs[1] = dict(jobs[1], status="failed", error="http://u:p@x.invalid/1.ts")
    told = w.look(jobs, 4)
    assert [k for k, _d in told] == ["recording.ended", "recording.failed"]
    assert "x.invalid" not in json.dumps(told), "no error text, no address"
    assert w.look([], 5) == [], "an ended one leaves quietly"
    w.look([{"id": "j3", "status": "scheduled", "start": 1}], 6)
    assert [k for k, _d in w.look([], 7)] == ["job.removed"]
    assert [k for k, _d in w.look([{"id": "j4", "status": "cancelled", "start": 1}], 8)] \
        == ["job.added"]


def test_a_private_recording_is_told_without_its_title():
    w = se.JobWatch()
    w.look([], 1)
    told = w.look([{"id": "j1", "status": "recording", "start": 1, "title": "Secret",
                    "channel": "One", "_private": True}], 2)
    assert told[0][1]["private"] is True
    seen = se.view(se.Event(1, told[1][0], told[1][1]), True)
    assert seen["title"] == "" and seen["channel"] == ""


def test_the_disk_running_low_is_told_once_per_fall():
    w = se.DiskWatch()
    floor = 1 << 30
    assert w.look({"free": 10 * floor, "floor": floor}, 1) == []
    assert [k for k, _d in w.look({"free": floor, "floor": floor}, 2)] == ["disk.low"]
    assert w.look({"free": floor // 2, "floor": floor}, 3) == []
    assert w.look({"free": 5 * floor, "floor": floor}, 4) == []
    assert len(w.look({"free": 0, "floor": floor}, 5)) == 1
    assert w.look(None, 6) == []


def test_the_watcher_looks_only_while_a_stream_is_open_and_a_while_after():
    looks = []

    def look():
        looks.append(time.monotonic())
        return [], None
    hub = se.EventHub(look=look, watch_s=0.02, linger_s=0.1)
    time.sleep(0.1)
    assert looks == [], "nothing looked at while nobody follows"
    sub = hub.subscribe("d_a", True)
    assert wait_until(lambda: len(looks) >= 3, 5)
    hub.unsubscribe(sub)
    assert wait_until(lambda: hub._watcher is None, 5), "it goes after its linger"
    n = len(looks)
    time.sleep(0.15)
    assert len(looks) == n
    hub.subscribe("d_b", True)
    assert wait_until(lambda: len(looks) > n, 5), "a new stream starts it again"
    hub.close()


# -- on the API --------------------------------------------------------------------------------

class Stream:
    """A device following the event stream over the API's TLS."""

    def __init__(self, api, token, headers=None):
        ctx = server_identity.client_context(api.identity.cert_pem)
        self.conn = _Conn(api.port, ctx, server_identity.server_name(api.sid))
        self.conn.request("GET", "/api/v1/events",
                          headers={"Authorization": f"Bearer {token}", **(headers or {})})
        self.last_id = ""
        self.sock = self.conn.sock          # the answer takes it over (Connection: close)
        self.sock.settimeout(10)
        self.r = self.conn.getresponse()

    def next(self, timeout=10.0):
        """(kind, data) of the next event; ("", None) at the stream's end;
        a comment line as (":", text)."""
        self.sock.settimeout(timeout)
        kind, data = "", None
        while True:
            try:
                line = self.r.readline()
            except (TimeoutError, socket.timeout):
                raise AssertionError("no event in time") from None
            if not line:
                return "", None
            text = line.decode().rstrip("\r\n")
            if text.startswith(":"):
                if text != ": dopeIPTV events":
                    return ":", text
                continue
            if text.startswith("id: "):
                self.last_id = text[4:]
            elif text.startswith("event: "):
                kind = text[7:]
            elif text.startswith("data: "):
                data = json.loads(text[6:])
            elif text == "" and kind:
                return kind, data

    def close(self):
        self.r.close()
        self.conn.close()
        try:
            self.sock.close()
        except OSError:
            pass


def test_the_stream_says_what_each_may_see_and_watch_hears_the_window_alone(served):  # noqa: F811
    _home, api, _host, _s = served
    watch, _w = _pair(api, "watch")
    record, _r = _pair(api, "record", kind="desktop")
    admin, _a = _pair(api, "admin", kind="desktop")
    w, r, a = Stream(api, watch), Stream(api, record), Stream(api, admin)
    try:
        assert w.r.status == 200, "a device that may watch follows what the window plays"
        assert r.r.status == 200 and r.r.getheader("Content-Type").startswith("text/event-stream")
        assert r.r.getheader("Cache-Control") == "no-store"
        assert wait_until(lambda: api.events.streams() == 3, 5)
        first = api.events._next
        api.events.from_restream("channel.started", {
            "source": "p1", "stream": "1", "name": "One", "viewers": 1, "private": False,
            "in_use": 1})
        api.events.from_restream("viewer.joined", {
            "source": "p1", "stream": "1", "name": "One", "viewers": 2, "private": False,
            "in_use": 1})
        api.events.from_restream("channel.started", {
            "source": "p1", "stream": "2", "name": "Secret", "viewers": 1, "private": True,
            "in_use": 2})
        kind, data = a.next()
        assert kind == "channel.started" and abs(data.pop("at") - time.time()) < 60
        assert data == {"source": "p1", "stream": "1", "name": "One", "viewers": 1,
                        "private": False, "in_use": 1}
        assert a.last_id == f"{api.events.run}-{first}"
        kind, data = a.next()
        assert kind == "viewer.joined" and data["viewers"] == 2
        kind, data = a.next()
        assert kind == "channel.started" and data["private"] is True and "name" not in data
        kind, data = r.next()
        assert kind == "channel.started" and set(data) == {"source", "in_use", "at"}
        kind, data = r.next()
        assert kind == "channel.started" and "Secret" not in json.dumps(data), \
            "no viewer event and nothing named for a record device"
        # A watch device hears none of that: the window's change alone.
        api.events.publish("host.changed", {"version": 9, "window": False, "playing": None})
        kind, data = w.next()
        assert kind == "host.changed" and data == {"version": 9, "window": False,
                                                   "playing": None}
    finally:
        w.close()
        r.close()
        a.close()


def test_revoking_or_a_new_token_ends_the_stream_at_once(served):  # noqa: F811
    _home, api, _host, _s = served
    token, did = _pair(api, "record", kind="desktop")
    admin, _a = _pair(api, "admin", kind="desktop")
    s = Stream(api, token)
    assert wait_until(lambda: api.events.streams() == 1, 5)
    from tests.test_server_api import Client
    t0 = time.monotonic()
    assert Client(api, admin).call("DELETE", f"/api/v1/devices/{did}")[0] == 204
    assert s.next() == ("", None) and time.monotonic() - t0 < se.LOOK_S + 3
    s.close()
    token, _d = _pair(api, "record", kind="desktop")
    s = Stream(api, token)
    assert wait_until(lambda: api.events.streams() == 1, 5)
    assert Client(api, token).call("POST", "/api/v1/devices/self/token")[0] == 200
    assert s.next() == ("", None)
    s.close()
    assert wait_until(lambda: api.events.streams() == 0, 5)


def test_a_revocation_another_way_ends_it_within_its_look(served, monkeypatch):  # noqa: F811
    _home, api, _host, _s = served
    monkeypatch.setattr(se, "LOOK_S", 0.2)
    token, did = _pair(api, "record", kind="desktop")
    s = Stream(api, token)
    assert wait_until(lambda: api.events.streams() == 1, 5)
    api.store.revoke(did)                   # not through the API: the page, a file edited
    assert s.next() == ("", None)
    s.close()


def test_a_device_s_fifth_stream_is_refused_and_a_quiet_one_kept_alive(served, monkeypatch):  # noqa: F811
    _home, api, _host, _s = served
    monkeypatch.setattr(se, "KEEPALIVE_S", 0.3)
    monkeypatch.setattr(se, "LOOK_S", 0.1)
    token, _d = _pair(api, "record", kind="desktop")
    streams = [Stream(api, token) for _ in range(se.PER_DEVICE)]
    try:
        extra = Stream(api, token)
        assert extra.r.status == 429
        assert json.loads(extra.r.read())["error"]["code"] == "too_many"
        extra.close()
        assert streams[0].next(5) == (":", ": keep-alive")
    finally:
        for s in streams:
            s.close()


def test_last_event_id_replays_on_the_api(served, monkeypatch):  # noqa: F811
    _home, api, _host, _s = served
    # A stream whose client went away is let go at its next write.
    monkeypatch.setattr(se, "LOOK_S", 0.05)
    monkeypatch.setattr(se, "KEEPALIVE_S", 0.1)
    token, _d = _pair(api, "admin", kind="desktop")
    api.events.publish("settings.changed", {})
    first = api.events._ring[-1].id
    api.events.publish("tuners.changed", {"in_use": 1, "total": 2})
    s = Stream(api, token, {"Last-Event-ID": f"{api.events.run}-{first}"})
    try:
        kind, data = s.next()
        assert kind == "tuners.changed" and data["in_use"] == 1
        seen = s.last_id
    finally:
        s.close()
    s = Stream(api, token, {"Last-Event-ID": seen})
    try:
        api.events.publish("settings.changed", {})
        assert s.next()[0] == "settings.changed", "what it saw last is not handed again"
    finally:
        s.close()
    for other in (str(first), f"00000000-{first}", "x"):
        assert wait_until(lambda: api.events.streams() == 0, 5)
        s = Stream(api, token, {"Last-Event-ID": other})
        try:
            assert s.next()[0] == "reset", other
        finally:
            s.close()


def test_pairing_and_revoking_are_told_to_admin_alone(served):  # noqa: F811
    _home, api, _host, _s = served
    admin, _a = _pair(api, "admin", kind="desktop")
    record, _r = _pair(api, "record", kind="desktop")
    a, r = Stream(api, admin), Stream(api, record)
    try:
        assert wait_until(lambda: api.events.streams() == 2, 5)
        _t, did = _pair(api, "watch", name="Kitchen TV")
        kind, data = a.next()
        assert kind == "device.paired" and data["device"] == {"id": did, "name": "Kitchen TV",
                                                             "kind": "apple-tv"}
        api.events.publish("settings.changed", {})
        assert r.next()[0] == "settings.changed", "the record device never heard of the pairing"
    finally:
        a.close()
        r.close()


def test_the_page_s_settings_saved_are_told(served):  # noqa: F811
    home, api, _host, _s = served
    sub = api.events.subscribe("d_x", True)
    home.save({"nerd_server_tuners": "2"})
    assert [e.kind for e in api.events.take(sub, 1)] == ["settings.changed"]


def test_the_api_stopping_ends_every_stream(served):  # noqa: F811
    _home, api, _host, _s = served
    token, _d = _pair(api, "record", kind="desktop")
    s = Stream(api, token)
    assert wait_until(lambda: api.events.streams() == 1, 5)
    api.stop()
    assert s.next() == ("", None)
    s.close()


def test_the_server_s_recorder_is_watched_while_a_stream_is_open(served):  # noqa: F811
    _home, api, host, _s = served
    jobs = []

    class Rec:
        pass
    host.recorder = type("R", (), {"rec": Rec()})()
    host.recorder.rec.jobs = jobs
    api.events.watch_s = 0.05
    token, _d = _pair(api, "record", kind="desktop")
    s = Stream(api, token)
    try:
        # Its first look learns what is there - nothing is told of it.
        assert wait_until(lambda: api.events.jobs._seen is not None, 5)
        jobs.append({"id": "j1", "status": "recording", "start": 1, "title": "News",
                     "channel": "One", "source": "p1"})
        kind, data = s.next()
        assert kind == "job.added" and data["job"] == "j1" and data["title"] == "News"
        kind, data = s.next()
        assert kind == "recording.started" and data["state"] == "recording"
        jobs[0] = dict(jobs[0], status="failed")
        assert s.next()[0] == "recording.failed"
    finally:
        s.close()


# -- what the restream tells -------------------------------------------------------------------

def test_the_restream_tells_a_channel_and_its_viewers(server):  # noqa: F811
    srv, _host, _provider, _pool = server
    told = []
    srv.restream.on_event = lambda kind, what: told.append((kind, dict(what)))
    import urllib.request

    from tests.test_server_mode import OPENER, TOKEN
    r = OPENER.open(urllib.request.Request(f"http://127.0.0.1:{srv.port}/stream/p1/1?token={TOKEN}"),
                    timeout=10)
    assert r.read(188 * 10)
    kinds = [k for k, _w in told]
    assert kinds[:3] == ["channel.started", "tuners.changed", "viewer.joined"]
    started = told[0][1]
    assert started["source"] == "p1" and started["stream"] == "1" and started["name"] == "One"
    assert started["in_use"] == 1 and started["private"] is False
    assert "total" not in started and told[1][1]["total"] >= 1, \
        "how many tuners only with tuners.changed: not worked out on every join"
    r.close()
    assert wait_until(lambda: "channel.stopped" in [k for k, _w in told], 10)
    assert "viewer.left" in [k for k, _w in told]
    assert told[-1][0] == "tuners.changed" and told[-1][1]["in_use"] == 0


def test_a_hook_that_fails_never_stops_a_stream(server):  # noqa: F811
    srv, _host, _provider, _pool = server

    def boom(kind, what):
        raise RuntimeError("no")
    srv.restream.on_event = boom
    import urllib.request

    from tests.test_server_mode import OPENER, TOKEN
    r = OPENER.open(urllib.request.Request(f"http://127.0.0.1:{srv.port}/stream/p1/1?token={TOKEN}"),
                    timeout=10)
    assert r.read(188 * 100)
    r.close()


def test_dopeiptvctl_follows_the_events(served):  # noqa: F811
    _home, api, _host, _s = served
    out = io.StringIO()
    from dopeiptv import ctl
    cred = ctl.read_credential(api.folder)
    done = threading.Event()

    def follow():
        try:
            ctl.follow_events(cred, out)
        except ctl.CtlError:
            pass
        done.set()
    threading.Thread(target=follow, daemon=True).start()
    assert wait_until(lambda: api.events.streams() == 1, 5)
    api.events.publish("settings.changed", {})
    api.events.publish("device.paired", {"device": {"id": "d_1", "name": "TV\x1b[2J",
                                                    "kind": "apple-tv"}})
    assert wait_until(lambda: "device.paired" in out.getvalue(), 5)
    api.stop()
    assert done.wait(10)
    text = out.getvalue()
    assert "settings.changed" in text and "device=TV\\x1b[2J (apple-tv)" in text
    assert "\x1b" not in text


def test_publish_is_safe_from_many_threads():
    hub = se.EventHub()
    sub = hub.subscribe("d_a", True)
    got = []

    def reader():
        while not sub.ended:
            got.extend(hub.take(sub, 0.05))
    t = threading.Thread(target=reader)
    t.start()
    threads = [threading.Thread(target=lambda: [hub.publish("tuners.changed", {}) for _ in range(20)])
               for _ in range(5)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert wait_until(lambda: len(got) == 100, 5)
    hub.close()
    t.join(2)
    assert len({e.id for e in got}) == 100
