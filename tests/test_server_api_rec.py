"""The home server's recordings, jobs and series rules over its API
(services/server_rec.py; docs/design/server-api.md 10.1-10.3, steps 2 and 3
of its build order): finished recordings only, by an id that says nothing
of their path and never reaches a file outside the folder, served with
Range; jobs on the host's recorder, rules in the household's store; the
scopes - watch lists and plays, record schedules, admin deletes - and
nothing for a kids device; and the search on the home network
(core/server_find.py)."""
from __future__ import annotations

import json
import os
import shutil
import socket
import time

import pytest

from dopeiptv.core import server_find
from dopeiptv.core.series_rules import SeriesRuleStore
from dopeiptv.services import server_api as sa
from dopeiptv.services import server_rec as sr
from tests import test_server_api as base
from tests.own_player import needs_player
from tests.test_server_api import Client, _pair

#: The API with its tuner and a fake host (tests/test_server_api.py's).
served = base.served


class FakeRec:
    """What the API asks of a RecordingManager, on the host's thread."""

    def __init__(self, root, settings):
        self.root, self.settings = str(root), settings
        self.jobs: list[dict] = []
        self._remuxing: set[str] = set()
        self.deleted: list[str] = []
        self.n = 0

    def directory(self):
        return self.root

    def add_job(self, url, title, start, stop, folder="", icon=None, channel="", extra=None):
        self.n += 1
        j = {"id": f"j{self.n}", "url": url, "title": title, "start": start, "stop": stop,
             "status": "scheduled", "path": "", "stream_icon": icon or "", "channel": channel}
        for k, v in (extra or {}).items():
            j.setdefault(k, v)
        self.jobs.append(j)
        return j

    def update_job_times(self, jid, start, stop, extra=None):
        for j in self.jobs:
            if j["id"] == jid:
                j["start"], j["stop"] = start, stop

    def cancel(self, jid):
        for j in self.jobs:
            if j["id"] == jid:
                j["status"] = "cancelled"

    def remove_job(self, jid):
        self.jobs = [j for j in self.jobs if j["id"] != jid]

    def delete_recording(self, path):
        os.remove(path)
        self.deleted.append(path)

    def set_hidden(self, path, hidden):
        from dopeiptv.core.recording import RecordingManager
        return RecordingManager.__new__(RecordingManager).set_hidden(path, hidden)


#: A device that watches and may see the recordings.
SEES = ("watch", "recordings")


@pytest.fixture
def rec(served, tmp_path):
    home, api, host, settings = served
    root = tmp_path / "recordings"
    root.mkdir()
    fake = FakeRec(root, settings)
    planned = []

    def rec_call(fn):
        return fn(sr.RecCtx(fake, settings, lambda pid: SeriesRuleStore(settings, pid),
                            lambda: planned.append(1), "server"))
    host.rec_call = rec_call
    return home, api, fake, planned


def _old(path, data=b"x" * 5000, info=None):
    path.write_bytes(data)
    if info is not None:
        path.with_name(path.name + ".info.json").write_text(json.dumps(info))
    t = time.time() - 3600
    os.utime(path, (t, t))
    return path


# -- recordings ---------------------------------------------------------------------------------

def test_finished_recordings_are_listed_by_ids_that_say_nothing_of_their_path(rec, tmp_path):
    _home, api, fake, _p = rec
    root = tmp_path / "recordings"
    (root / "News").mkdir()
    _old(root / "News" / "news_2026.mp4", info={"title": "News at Nine", "channel": "One",
                                                "start": 1767297420})
    _old(root / "film.ts")
    growing = root / "now.ts"
    growing.write_bytes(b"x" * 10)                  # written a moment ago
    busy = _old(root / "busy.ts")
    fake.jobs.append({"id": "b", "status": "recording", "path": str(busy)})
    _old(root / "dl.mp4")
    (root / "dl.mp4.dl.json").write_text("{}")      # a download, no recording
    outside = tmp_path / "secret.mp4"
    _old(outside)
    os.symlink(outside, root / "link.mp4")          # a link out of the folder
    (root / ".hidden").mkdir()
    _old(root / ".hidden" / "x.mp4")
    token, _d = _pair(api, SEES)
    status, _h, page = Client(api, token).call("GET", "/api/v1/recordings")
    assert status == 200, page
    titles = sorted(r["title"] for r in page["items"])
    assert titles == ["News at Nine", "film"], titles
    news = next(r for r in page["items"] if r["title"] == "News at Nine")
    assert news["channel"] == "One" and news["start"] == 1767297420
    assert news["folder"] == "News" and news["format"] == "mp4" and news["size"] == 5000
    assert news["id"].startswith("r_") and "news" not in news["id"]
    blob = json.dumps(page)
    assert str(root) not in blob and "news_2026" not in blob
    # The same ids from run to run: the server's own key, not a run's.
    assert sr.RecIds(b"k").of("News/news_2026.mp4") == sr.RecIds(b"k").of("News/news_2026.mp4")
    assert sr.RecIds(b"k").of("a.mp4") != sr.RecIds(b"j").of("a.mp4")
    status, _h, only = Client(api, token).call("GET", "/api/v1/recordings?folder=News")
    assert [r["title"] for r in only["items"]] == ["News at Nine"]


def test_a_recording_is_played_with_range_and_an_id_reaches_nothing_else(rec, tmp_path):
    _home, api, _fake, _p = rec
    root = tmp_path / "recordings"
    data = bytes(range(256)) * 40
    _old(root / "a.mp4", data)
    token, _d = _pair(api, SEES)
    c = Client(api, token)
    rid = c.call("GET", "/api/v1/recordings")[2]["items"][0]["id"]
    import http.client

    from dopeiptv.core import server_identity
    ctx = server_identity.client_context(api.identity.cert_pem)

    def raw(path, headers=None, method="GET"):
        conn = http.client.HTTPSConnection("127.0.0.1", api.port, timeout=10, context=ctx)
        conn.connect = lambda: setattr(conn, "sock", ctx.wrap_socket(
            socket.create_connection(("127.0.0.1", api.port), 10),
            server_hostname=server_identity.server_name(api.sid)))
        try:
            conn.request(method, path, headers={"Authorization": f"Bearer {token}",
                                                **(headers or {})})
            r = conn.getresponse()
            return r.status, dict(r.getheaders()), r.read()
        finally:
            conn.close()
    status, h, body = raw(f"/api/v1/recordings/{rid}/file")
    assert status == 200 and body == data and h["Content-Type"] == "video/mp4"
    assert h["Accept-Ranges"] == "bytes" and h["Cache-Control"] == "no-store"
    status, h, body = raw(f"/api/v1/recordings/{rid}/file", {"Range": "bytes=100-199"})
    assert status == 206 and body == data[100:200]
    assert h["Content-Range"] == f"bytes 100-199/{len(data)}"
    status, h, body = raw(f"/api/v1/recordings/{rid}/file", {"Range": "bytes=-10"})
    assert status == 206 and body == data[-10:]
    status, h, _b = raw(f"/api/v1/recordings/{rid}/file", {"Range": f"bytes={len(data)}-"})
    assert status == 416 and h["Content-Range"] == f"bytes */{len(data)}"
    status, h, body = raw(f"/api/v1/recordings/{rid}/file", method="HEAD")
    assert status == 200 and h["Content-Length"] == str(len(data)) and body == b""
    for bad in ("r_" + "0" * 20, "../a.mp4", "r_zz", "a.mp4"):
        assert raw(f"/api/v1/recordings/{bad}/file")[0] == 404, bad


def test_read_range():
    assert sr.read_range(None, 100) is None
    assert sr.read_range("bytes=0-9", 100) == (0, 9)
    assert sr.read_range("bytes=90-", 100) == (90, 99)
    assert sr.read_range("bytes=90-500", 100) == (90, 99)
    assert sr.read_range("bytes=-5", 100) == (95, 99)
    assert sr.read_range("bytes=-500", 100) == (0, 99)
    assert sr.read_range("bytes=100-", 100) is False
    assert sr.read_range("bytes=-0", 100) is False
    assert sr.read_range("bytes=5-1", 100) is False
    for whole in ("bytes=0-1,5-9", "items=0-1", "bytes=-", "bytes=x-1", "bytes=" + "9" * 30 + "-"):
        assert sr.read_range(whole, 100) is None, whole


def test_deleting_a_recording_needs_admin(rec, tmp_path):
    _home, api, fake, _p = rec
    root = tmp_path / "recordings"
    _old(root / "a.mp4")
    record, _r = _pair(api, "record")
    admin, _a = _pair(api, "admin", kind="desktop")
    rid = Client(api, record).call("GET", "/api/v1/recordings")[2]["items"][0]["id"]
    status, _h, err = Client(api, record).call("DELETE", f"/api/v1/recordings/{rid}")
    assert status == 403 and err["error"]["code"] == "scope"
    assert Client(api, admin).call("DELETE", f"/api/v1/recordings/{rid}")[0] == 204
    assert fake.deleted == [str(root / "a.mp4")]
    assert Client(api, admin).call("GET", "/api/v1/recordings")[2]["items"] == []
    assert Client(api, admin).call("DELETE", f"/api/v1/recordings/{rid}")[0] == 404


def test_the_admin_says_after_pairing_who_may_record(rec):
    _home, api, _rec, _planned = rec
    admin, _a = _pair(api, "admin", kind="desktop")
    watch, did = _pair(api, "watch")
    _k, kid = _pair(api, "watch", kids=True)
    browser = api.store.add_browser("Laptop", False, "", "ab" * 32)
    login = api.store.add_login("Kodi")[0]
    c, w = Client(api, admin), Client(api, watch)
    job = {"source": "p1", "stream": "1", "start": int(time.time()) + 600,
           "stop": int(time.time()) + 1200}
    assert w.call("POST", "/api/v1/jobs", job)[0] == 403
    # Never by the device itself; one right at a time, true or false alone.
    path = f"/api/v1/devices/{did}"
    assert w.call("PATCH", path, {"record": True})[0] == 403
    for bad in ({"record": "yes"}, {"record": 1}, {"record": True, "control": True},
                {"record": True, "scopes": ["admin"]}, {}):
        assert c.call("PATCH", path, bad)[0] == 422, bad
    api.store.set_control(did, True)
    sub = api.events.subscribe(did, False, record=False)
    status, _h, got = c.call("PATCH", path, {"record": True})
    assert status == 200 and got["scopes"] == ["record", "control"]
    assert sub.ended, "it hears the recordings once it follows again"
    info = w.call("GET", "/api/v1/info")[2]
    assert info["device"]["scopes"] == ["record", "control"]
    assert "recordings" in info["capabilities"]
    status, _h, made = w.call("POST", "/api/v1/jobs", job)
    assert status == 201
    # Taken away: at once, and what it scheduled stays.
    assert c.call("PATCH", path, {"record": False})[2]["scopes"] == ["watch", "control"]
    assert w.call("DELETE", f"/api/v1/jobs/{made['id']}")[0] == 403
    assert "recordings" not in w.call("GET", "/api/v1/info")[2]["capabilities"]
    assert [j["id"] for j in c.call("GET", "/api/v1/jobs")[2]["items"]] == [made["id"]]
    # A child's, a browser's, a login and an admin's own: never.
    for other in (kid, browser.id, login.id, _a):
        assert c.call("PATCH", f"/api/v1/devices/{other}", {"record": True})[0] == 422
        assert c.call("PATCH", f"/api/v1/devices/{other}", {"record": False})[0] == 422
    assert c.call("PATCH", "/api/v1/devices/d_0000000000000000", {"record": True})[0] == 404


def test_a_kids_device_gets_no_recordings_jobs_or_rules(rec, tmp_path):
    _home, api, _fake, _p = rec
    _old(tmp_path / "recordings" / "a.mp4")
    kids, _k = _pair(api, "watch", kids=True)
    c = Client(api, kids)
    for path in ("/api/v1/recordings", "/api/v1/jobs", "/api/v1/rules"):
        status, _h, err = c.call("GET", path)
        assert status == 403 and err["error"]["code"] == "kids", path
    status, _h, info = c.call("GET", "/api/v1/info")
    assert not {"recordings", "rules", "events"} & set(info["capabilities"]), \
        "a device without record is told no word of them"


# -- jobs --------------------------------------------------------------------------------------

def test_a_job_is_made_on_the_host_s_recorder_with_its_padding(rec):
    _home, api, fake, _p = rec
    api.store.settings.setValue("rec_pad_before_min", 3)
    api.store.settings.setValue("rec_pad_after_min", 5)
    watch, _w = _pair(api, SEES)
    record, _r = _pair(api, "record")
    start = int(time.time()) + 3600
    body = {"source": "p1", "stream": "1", "title": "News at Nine",
            "programme": {"start": start, "stop": start + 1800}}
    status, _h, err = Client(api, watch).call("POST", "/api/v1/jobs", body)
    assert status == 403 and err["error"]["code"] == "scope"
    status, _h, job = Client(api, record).call("POST", "/api/v1/jobs", body)
    assert status == 201, job
    assert job["start"] == start - 180 and job["stop"] == start + 1800 + 300
    assert job["title"] == "News at Nine" and job["channel"] == "One"
    assert job["state"] == "scheduled" and job["by"] == "server" and job["stream"] == "1"
    j = fake.jobs[0]
    assert j["url"] == "http://provider.invalid/live/1.ts" and j["source"] == "p1"
    assert j["prog_start"] == start and j["stream_key"] == "1"
    assert "url" not in job, "the provider's address never goes to a client"
    status, _h, listed = Client(api, watch).call("GET", "/api/v1/jobs")
    assert status == 200 and [x["id"] for x in listed["items"]] == [job["id"]]


@pytest.mark.parametrize("body,field", [
    ({"source": "p1", "stream": "1", "start": 10, "stop": 20}, "stop"),
    ({"source": "p1", "stream": "1", "start": "a", "stop": 20}, "start"),
    ({"source": "p1", "stream": "1", "start": True, "stop": 20}, "start"),
    ({"source": "p1", "stream": 4, "start": 1, "stop": 2}, None),           # hidden by the tuner
    ({"source": "zz", "stream": "1", "start": 1, "stop": 2}, None),
    ({"source": "p1", "stream": ["1"], "start": 1, "stop": 2}, "stream"),
    ({"source": "p1", "stream": "1", "programme": []}, "programme"),
])
def test_a_job_s_body_is_checked(rec, body, field):
    _home, api, fake, _p = rec
    record, _r = _pair(api, "record")
    status, _h, err = Client(api, record).call("POST", "/api/v1/jobs", body)
    assert status in (404, 422), (status, err)
    if field:
        assert err["error"]["field"] == field
    assert fake.jobs == []


def test_a_job_s_times_change_and_it_is_cancelled(rec):
    _home, api, fake, _p = rec
    record, _r = _pair(api, "record")
    c = Client(api, record)
    start = int(time.time()) + 3600
    job = c.call("POST", "/api/v1/jobs", {"source": "p1", "stream": "2", "start": start,
                                          "stop": start + 600})[2]
    status, _h, moved = c.call("PATCH", f"/api/v1/jobs/{job['id']}",
                               {"start": start + 60, "stop": start + 1200})
    assert status == 200 and moved["start"] == start + 60 and moved["stop"] == start + 1200
    fake.jobs[0]["status"] = "recording"
    assert c.call("PATCH", f"/api/v1/jobs/{job['id']}",
                  {"start": start, "stop": start + 1})[0] == 409
    assert c.call("DELETE", f"/api/v1/jobs/{job['id']}")[0] == 204
    assert fake.jobs[0]["status"] == "cancelled"
    assert c.call("DELETE", "/api/v1/jobs/nope")[0] == 404


def test_what_plays_privately_is_named_to_nobody_in_the_jobs(rec):
    _home, api, fake, _p = rec
    fake.jobs.append({"id": "x", "status": "recording", "title": "Secret", "channel": "Two",
                      "start": 1, "stop": 2, "_private": True, "stream_key": "2"})
    admin, _a = _pair(api, "admin")
    got = Client(api, admin).call("GET", "/api/v1/jobs")[2]["items"][0]
    assert got["private"] and got["title"] == got["channel"] == "" and got["stream"] is None


def test_no_recorder_is_a_503(served):
    _home, api, host, _s = served
    record, _r = _pair(api, "record")
    status, _h, err = Client(api, record).call("GET", "/api/v1/jobs")
    assert status == 503 and err["error"]["code"] == "unavailable"


# -- rules -------------------------------------------------------------------------------------

def test_series_rules_are_made_listed_and_removed(rec):
    _home, api, _fake, planned = rec
    record, _r = _pair(api, "record")
    c = Client(api, record)
    status, _h, rule = c.call("POST", "/api/v1/rules", {"source": "p1", "kind": "title",
                                                        "text": "News\x1b at  Nine",
                                                        "channel": {"stream": "1"},
                                                        "action": "record"})
    assert status == 201, rule
    assert rule["text"] == "News at Nine" and rule["channel"] == {"stream": "1", "name": "One"}
    assert rule["kind"] == "title" and rule["action"] == "record" and planned
    stored = SeriesRuleStore(api.store.settings, "p1").rules()
    assert [r["id"] for r in stored] == [rule["id"]]
    assert c.call("GET", "/api/v1/rules?source=p1")[2]["items"] == [rule]
    for bad in ({"source": "p1", "kind": "x", "text": "a"},
                {"source": "p1", "kind": "word", "text": ""},
                {"source": "p1", "kind": "word", "text": "a", "action": "remind"},
                {"source": "p1", "kind": "word", "text": "a", "channel": {"stream": "4"}}):
        assert c.call("POST", "/api/v1/rules", bad)[0] in (404, 422), bad
    assert c.call("DELETE", f"/api/v1/rules/{rule['id']}")[0] == 204
    assert SeriesRuleStore(api.store.settings, "p1").rules() == []
    assert c.call("DELETE", f"/api/v1/rules/{rule['id']}")[0] == 404


def test_a_device_sees_only_what_is_on_its_own_lineup_and_admin_sees_all(rec, tmp_path):
    from dopeiptv.core import series_rules
    _home, api, fake, _p = rec
    root = tmp_path / "recordings"
    _old(root / "a.ts", info={"title": "On One", "channel": "One"})
    _old(root / "b.ts", info={"title": "On Secret", "channel": "secret"})
    _old(root / "c.ts", info={"title": "No channel"})
    fake.jobs += [
        {"id": "in", "status": "scheduled", "title": "In", "source": "p1", "stream_key": "1",
         "start": 1, "stop": 2},
        {"id": "later", "status": "scheduled", "title": "Later", "start": 1, "stop": 2,
         "url_later": {"source": "p1", "stream_id": "2"}},
        {"id": "out", "status": "scheduled", "title": "Out", "source": "p1",
         "stream_key": "4", "start": 1, "stop": 2},
        {"id": "bare", "status": "scheduled", "title": "Bare", "start": 1, "stop": 2}]
    store = SeriesRuleStore(api.store.settings, "p1")
    on_one = store.add(series_rules.make_rule("News", series_rules.EXACT,
                                              {"stream_id": 1, "name": "One"}))
    on_secret = store.add(series_rules.make_rule("Late", series_rules.EXACT,
                                                 {"stream_id": 4, "name": "Secret"}))
    anywhere = store.add(series_rules.make_rule("Quiz", series_rules.WORD, None))
    record, _r = _pair(api, "record")
    admin, _a = _pair(api, "admin")
    c, a = Client(api, record), Client(api, admin)
    recs = c.call("GET", "/api/v1/recordings")[2]["items"]
    assert sorted(r["title"] for r in recs) == ["No channel", "On One"]
    every = a.call("GET", "/api/v1/recordings")[2]["items"]
    assert sorted(r["title"] for r in every) == ["No channel", "On One", "On Secret"]
    hidden = next(r["id"] for r in every if r["title"] == "On Secret")
    assert c.call("HEAD", f"/api/v1/recordings/{hidden}/file")[0] == 404
    assert a.call("HEAD", f"/api/v1/recordings/{hidden}/file")[0] == 200
    assert [j["id"] for j in c.call("GET", "/api/v1/jobs")[2]["items"]] == ["in", "later"]
    assert {j["id"] for j in a.call("GET", "/api/v1/jobs")[2]["items"]} == \
        {"in", "later", "out", "bare"}
    start = int(time.time()) + 3600
    for jid in ("out", "bare"):
        assert c.call("PATCH", f"/api/v1/jobs/{jid}", {"start": start, "stop": start + 60})[0] \
            == 404
        assert c.call("DELETE", f"/api/v1/jobs/{jid}")[0] == 404
    assert all(j["status"] == "scheduled" for j in fake.jobs)
    assert c.call("DELETE", "/api/v1/jobs/in")[0] == 204
    assert a.call("DELETE", "/api/v1/jobs/out")[0] == 204
    assert [r["id"] for r in c.call("GET", "/api/v1/rules")[2]["items"]] == [on_one["id"]]
    assert {r["id"] for r in a.call("GET", "/api/v1/rules")[2]["items"]} == \
        {on_one["id"], on_secret["id"], anywhere["id"]}
    for rid in (on_secret["id"], anywhere["id"]):
        assert c.call("DELETE", f"/api/v1/rules/{rid}")[0] == 404
    assert len(store.rules()) == 3
    assert a.call("DELETE", f"/api/v1/rules/{anywhere['id']}")[0] == 204


def test_a_channel_known_here_by_another_name_is_refused(rec):
    _home, api, fake, _p = rec
    record, _r = _pair(api, "record")
    c = Client(api, record)
    start = int(time.time()) + 3600
    body = {"source": "p1", "stream": "1", "start": start, "stop": start + 600}
    for name, code in (("One", 201), ("  one ", 201), ("", 201), ("Two", 409)):
        status, _h, got = c.call("POST", "/api/v1/jobs", {**body, "channel_name": name})
        assert status == code, (name, got)
        if code == 409:
            assert got["error"]["code"] == "conflict"
            assert got["error"]["field"] == "channel_name"
    assert c.call("POST", "/api/v1/jobs", {**body, "channel_name": 5})[0] == 422
    assert len(fake.jobs) == 3
    rule = {"source": "p1", "kind": "word", "text": "News"}
    assert c.call("POST", "/api/v1/rules",
                  {**rule, "channel": {"stream": "1", "name": "Two"}})[0] == 409
    assert c.call("POST", "/api/v1/rules",
                  {**rule, "channel": {"stream": "1", "name": "ONE"}})[0] == 201


def test_jobs_and_rules_made_over_the_api_are_capped_with_the_window_s_own(rec, monkeypatch):
    from dopeiptv.core import series_rules
    assert (sr.JOBS_MAX, sr.RULES_MAX) == (500, 200)
    monkeypatch.setattr(sr, "JOBS_MAX", 3)
    monkeypatch.setattr(sr, "RULES_MAX", 2)
    _home, api, fake, _p = rec
    record, _r = _pair(api, "record")
    c = Client(api, record)
    start = int(time.time()) + 3600
    body = {"source": "p1", "stream": "1", "start": start, "stop": start + 600}
    # the window's own jobs, in the same list: two to come, one done
    fake.jobs += [{"id": "w1", "status": "scheduled"}, {"id": "w2", "status": "scheduled"},
                  {"id": "w3", "status": "done"}]
    assert c.call("POST", "/api/v1/jobs", body)[0] == 201
    status, _h, err = c.call("POST", "/api/v1/jobs", body)
    assert status == 409 and err["error"]["code"] == "conflict"
    assert len([j for j in fake.jobs if j["status"] == "scheduled"]) == 3
    # the window's own rule (a reminder) counts too, on any served source
    SeriesRuleStore(api.store.settings, "p1").add(series_rules.make_rule(
        "Quiz", series_rules.EXACT, None, series_rules.REMIND))
    rule = {"source": "p1", "kind": "word", "text": "News"}
    assert c.call("POST", "/api/v1/rules", rule)[0] == 201
    status, _h, err = c.call("POST", "/api/v1/rules", {**rule, "text": "Sport"})
    assert status == 409 and err["error"]["code"] == "conflict"
    assert len(SeriesRuleStore(api.store.settings, "p1").rules()) == 2


# -- the search on the home network --------------------------------------------------------

def test_the_search_finds_the_api_and_says_nothing_secret(served):
    _home, api, _host, _s = served
    api.bind = "0.0.0.0"
    finder = sa.start_finder(api, port=0)
    assert finder is not None
    try:
        found = server_find.search(wait=1.0, port=finder.port, targets=("127.0.0.1",))
        assert len(found) == 1
        f = found[0]
        assert f.sid == api.sid and f.port == api.port and f.host == "127.0.0.1"
        assert f.name == api.name
    finally:
        finder.stop()
    api.bind = "127.0.0.1"
    assert sa.start_finder(api, port=0) is None, "an API on loopback alone is not searched for"


def test_the_finder_answers_the_question_alone_and_home_addresses_alone():
    sent = []

    class Sock:
        def sendto(self, data, where):
            sent.append((data, where))

    r = server_find.Responder(lambda: ("a" * 32, "dopeIPTV", 3676), port=0)
    assert not r.one(Sock(), server_find.QUESTION, "8.8.8.8", 5)
    assert not r.one(Sock(), b'{"dopeiptv":"server","v":1}', "192.168.1.5", 5)
    assert not r.one(Sock(), b"x" * 600, "192.168.1.5", 5)
    assert r.one(Sock(), server_find.QUESTION, "192.168.1.5", 5)
    got = server_find.read_answer(sent[0][0], "192.168.1.20")
    assert got == server_find.Found("a" * 32, "dopeIPTV", "192.168.1.20", 3676)
    for _ in range(10):
        r.one(Sock(), server_find.QUESTION, "192.168.1.5", 5)
    assert len(sent) <= server_find.BURST, "paced per address"


@pytest.mark.parametrize("data,ip", [
    (b'{"dopeiptv":"server","v":1,"id":"' + b"a" * 32 + b'","api":3676}', "8.8.8.8"),
    (b'{"dopeiptv":"server","v":1,"id":"xyz","api":3676}', "10.0.0.2"),
    (b'{"dopeiptv":"server","v":1,"id":"' + b"a" * 32 + b'","api":70000}', "10.0.0.2"),
    (b'{"dopeiptv":"server","v":1,"id":"' + b"a" * 32 + b'","api":"3676"}', "10.0.0.2"),
    (b"[" * 300, "10.0.0.2"),
    (b"\xff", "10.0.0.2"),
])
def test_an_answer_is_read_as_from_outside(data, ip):
    assert server_find.read_answer(data, ip) is None


def test_an_answer_s_name_is_plain():
    data = json.dumps({"dopeiptv": "server", "v": 1, "id": "b" * 32,
                       "name": "<b>x</b>‮\x1b" + "y" * 200, "api": 3676}).encode()
    got = server_find.read_answer(data, "10.0.0.2")
    assert got is not None and "\x1b" not in got.name and "‮" not in got.name
    assert len(got.name) <= server_find.NAME_MAX


def test_an_unpadded_question_gets_no_larger_answer_and_the_port_is_its_own():
    sent = []

    class Sock:
        def sendto(self, data, where):
            sent.append(data)

    r = server_find.Responder(lambda: ("a" * 32, "dopeIPTV", 3676), port=0)
    assert len(server_find.QUESTION) == server_find.DATAGRAM_MAX
    assert server_find.is_question(server_find.QUESTION)
    assert not r.one(Sock(), b'{"dopeiptv":"discover","v":1}', "192.168.1.5", 5)
    assert r.one(Sock(), server_find.QUESTION, "192.168.1.6", 5)
    assert sent and len(sent[0]) <= len(server_find.QUESTION)
    first = server_find.Responder(lambda: None, port=0)
    assert first.start()
    try:
        second = server_find.Responder(lambda: None, port=first.port)
        assert not second.start(), "no second socket on its port"
    finally:
        first.stop()


def test_no_discovery_keeps_the_search_s_port_closed(served, tmp_path, monkeypatch):
    """start_api's *discovery*: --no-discovery (headless.py) passes False;
    None follows server mode's own discovery - its HDHomeRun answer's port."""
    home, api, _host, settings = served
    asked, named = [], []
    monkeypatch.setattr(sa, "start_finder", lambda a, port=None: asked.append(a) or None)
    # Its mDNS answer (services/server_mdns.py) the same way: closed with
    # --no-discovery as the UDP search is.
    monkeypatch.setattr(sa, "start_announcer", lambda a, port=None: named.append(a) or None)
    for discovery, port, want in ((False, 65001, 0), (None, 0, 0), (None, 65001, 1),
                                  (True, 0, 1)):
        home.discovery_port = port
        got = sa.start_api(home, settings, port=0, folder=str(tmp_path / f"tls{len(asked)}"),
                           discovery=discovery)
        assert got is not None
        got.stop()
        assert len(asked) == want and len(named) == want, (discovery, port)
        asked.clear()
        named.clear()
    import inspect

    from dopeiptv import headless
    assert "discovery=not no_udp" in inspect.getsource(headless.main)


def test_try_another_is_optional_and_only_for_new_episodes(rec):
    _home, api, _fake, planned = rec
    record, _r = _pair(api, "record")
    client = Client(api, record)
    path = "/api/v1/rules"
    body = {"source": "p1", "kind": "title", "text": "Test", "new_only": True, "channel": {"stream": "1"}}
    for bad in ({"try_another": 1}, {"try_another": "false"},
                {"try_another": True, "new_only": False}):
        assert client.call("POST", path, {**body, **bad})[0] == 422
    assert not planned
    legacy = client.call("POST", path, body)[2]
    assert "try_another" not in legacy
    for enabled in (True, False):
        status, _h, current = client.call("POST", path, dict(body, try_another=enabled))
        assert status == 201 and current["id"] == legacy["id"]
        assert current.get("try_another", False) is enabled
        assert client.call("GET", path)[2]["items"] == [current]
        stored = SeriesRuleStore(api.store.settings, "p1").get(current["id"])
        assert stored.get("try_another", False) is enabled
        # Older clients omit the checkbox. Saving the same new-episode
        # rule preserves its choice until explicitly changed.
        assert client.call("POST", path, body)[2] == current
    assert client.call("POST", path, dict(body, try_another=True))[2]["try_another"]
    all_episodes = client.call("POST", path, dict(body, new_only=False))[2]
    assert all_episodes["id"] == legacy["id"] and "try_another" not in all_episodes


def test_a_recording_s_read_ends_once_the_device_is_revoked(rec, tmp_path, monkeypatch):
    """A recording of hours is one answer: a device revoked while it reads
    kept reading to the file's end. It ends with the pairing, as a library
    file's read does."""
    import http.client

    from dopeiptv.core import server_identity
    _home, api, _fake, _p = rec
    monkeypatch.setattr(sr, "ALIVE_S", 0.0)          # looked at with every piece
    size = 256 * 1024 * 1024
    big = tmp_path / "recordings" / "big.ts"
    with open(big, "wb") as fh:
        fh.truncate(size)
    t = time.time() - 3600
    os.utime(big, (t, t))
    token, did = _pair(api, SEES)
    rid = Client(api, token).call("GET", "/api/v1/recordings")[2]["items"][0]["id"]
    ctx = server_identity.client_context(api.identity.cert_pem)
    conn = http.client.HTTPSConnection("127.0.0.1", api.port, timeout=10, context=ctx)
    conn.connect = lambda: setattr(conn, "sock", ctx.wrap_socket(
        socket.create_connection(("127.0.0.1", api.port), 10),
        server_hostname=server_identity.server_name(api.sid)))
    got = 0
    try:
        conn.request("GET", f"/api/v1/recordings/{rid}/file",
                     headers={"Authorization": f"Bearer {token}"})
        r = conn.getresponse()
        assert r.status == 200 and int(r.getheader("Content-Length")) == size
        got += len(r.read(64 * 1024))
        api.store.revoke(did)
        while True:
            try:
                chunk = r.read(256 * 1024)
            except (http.client.IncompleteRead, OSError):
                break
            if not chunk:
                break
            got += len(chunk)
    finally:
        conn.close()
    assert got < 64 * 1024 * 1024, "the read ended with the pairing, not at the file's end"


# -- played in what a device plays (19.3's plays), and how long each is ---------------------------

def _raw(api, method, path, headers=None):
    from tests.test_server_api import _Conn
    c = Client(api)
    conn = _Conn(api.port, c.ctx, c.name)
    try:
        conn.request(method, path, headers=headers or {})
        r = conn.getresponse()
        return r.status, dict(r.getheaders()), r.read()
    finally:
        conn.close()


def _lengths(api, look):
    api._rec_lengths = sr.Lengths(look)
    return api._rec_lengths


def test_a_recording_s_play_is_opened_by_its_key_and_ends_with_the_right_to_it(rec, tmp_path):
    from dopeiptv.services import server_transcode as st
    _home, api, _fake, _p = rec
    root = tmp_path / "recordings"
    data = bytes(range(256)) * 40
    _old(root / "a.ts", data)
    (root / "a.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n")
    _lengths(api, lambda path: 61.6)
    api.library_plays = st.Plays(api, base=str(tmp_path / "cache"))
    token, _d = _pair(api, SEES)
    c = Client(api, token)
    rid = c.call("GET", "/api/v1/recordings")[2]["items"][0]["id"]
    status, _h, play = c.call("POST", f"/api/v1/recordings/{rid}/play", {})
    assert status == 201 and play["how"] == "file", play
    assert play["length"] == 62 and play["resume"] is None
    assert play["url"].startswith("/api/v1/library/play/") and str(root) not in json.dumps(play)
    status, headers, got = _raw(api, "GET", play["url"], {"Range": "bytes=5-14"})
    assert status == 206 and got == data[5:15] and headers["Content-Type"] == "video/mp2t"
    assert _raw(api, "GET", play["url"].replace(play["url"].split("/")[-2], "A" * 22))[0] == 401
    status, _h, text = _raw(api, "GET", play["subtitles"][0]["url"])
    assert status == 200 and b"Hello" in text
    here = f"/api/v1/library/play/{play['play']}"
    assert c.call("GET", here)[0] == 200
    assert c.call("PUT", here + "/position", {"position": 600, "length": 3600})[2] == {"kept": False}
    # The recording is gone: the play with it.
    os.remove(root / "a.ts")
    sr.forget_listing(api)
    status, _h, gone = _raw(api, "GET", play["url"])
    assert status == 404 and json.loads(gone)["error"]["code"] == "recording_gone"
    assert c.call("GET", here)[0] == 404


def test_only_who_may_see_a_recording_plays_it(rec, tmp_path, monkeypatch):
    _home, api, _fake, _p = rec
    root = tmp_path / "recordings"
    _old(root / "a.ts", info={"title": "A", "channel": "Not in the lineup"})
    _lengths(api, lambda path: None)
    admin, _d = _pair(api, "admin")
    rid = Client(api, admin).call("GET", "/api/v1/recordings")[2]["items"][0]["id"]
    path = f"/api/v1/recordings/{rid}/play"
    assert Client(api, admin).call("POST", path, {})[0] == 201
    assert Client(api, admin).call("GET", path)[0] == 405
    assert Client(api, admin).call("POST", path, {"can": "mp4"})[0] == 422
    watch, _d = _pair(api, SEES)
    assert Client(api, watch).call("POST", path, {})[0] == 404, "outside its lineup"
    assert Client(api, watch).call("POST", f"/api/v1/recordings/r_{'0' * 20}/play", {})[0] == 404
    assert Client(api).call("POST", path, {})[0] == 401
    caps = Client(api, admin).call("GET", "/api/v1/info")[2]["capabilities"]
    assert "recordings_play" in caps


def test_a_listing_tells_lengths_as_they_are_found_and_looks_once(rec, tmp_path, monkeypatch):
    import threading
    _home, api, _fake, _p = rec
    root = tmp_path / "recordings"
    _old(root / "a.ts")
    _old(root / "b.ts")
    looked, go = [], threading.Event()

    def look(path):
        looked.append(os.path.basename(path))
        go.wait(20)
        return 3600.4 if path.endswith("a.ts") else None
    _lengths(api, look)
    monkeypatch.setattr(sr.Lengths.of, "__defaults__", (0.05,))
    token, _d = _pair(api, SEES)
    c = Client(api, token)
    page = c.call("GET", "/api/v1/recordings")[2]
    assert [r["length"] for r in page["items"]] == [None, None], "never waited for long"
    go.set()
    until = time.monotonic() + 20
    while len(looked) < 2 or api._rec_lengths._running:
        assert time.monotonic() < until
        time.sleep(0.01)
    page = c.call("GET", "/api/v1/recordings")[2]
    assert {r["title"]: r["length"] for r in page["items"]} == {"a": 3600, "b": None}
    assert sorted(looked) == ["a.ts", "b.ts"], "each once, the one that could not be told too"


def test_a_look_that_fails_ends_nothing_and_a_changed_file_is_looked_into_again():
    calls = []

    def look(path):
        calls.append(path)
        if path == "bad":
            raise OSError("no")
        return 10.0 * len(calls)

    def r(path, size):
        return sr.Recording("r_1", path, path, "", "", 0, size, ".ts", 5)
    now = [0.0]
    lengths = sr.Lengths(look, clock=lambda: now[0])
    assert lengths.of([r("bad", 1), r("x", 1)], wait=20) == [None, 20]
    assert lengths.of([r("x", 2)], wait=20) == [30]
    assert lengths.of([r("bad", 1)], wait=20) == [None] and len(calls) == 3
    now[0] = sr.LENGTH_AGAIN_S
    assert lengths.of([r("bad", 1)], wait=20) == [None] and len(calls) == 4


def test_a_job_that_is_over_names_its_recording(rec, tmp_path):
    _home, api, fake, _p = rec
    root = tmp_path / "recordings"
    a, b, c_ = _old(root / "a.ts"), _old(root / "b.ts"), _old(root / "c.ts")
    outside = _old(tmp_path / "o.ts")
    for jid, status, path, more in (("a", "done", a, {}), ("b", "done", b, {"_private": True}),
                                    ("c", "recording", c_, {}), ("d", "done", outside, {}),
                                    ("e", "scheduled", "", {}), ("f", "cancelled", root / "no.ts", {})):
        fake.jobs.append({"id": jid, "status": status, "path": str(path), "title": jid,
                          "start": 1, "stop": 2, **more})
    _lengths(api, lambda path: None)
    token, _d = _pair(api, "admin")
    c = Client(api, token)
    ids = {r["title"]: r["id"] for r in c.call("GET", "/api/v1/recordings")[2]["items"]}
    status, _h, page = c.call("GET", "/api/v1/jobs")
    assert status == 200
    assert {j["id"]: j["recording"] for j in page["items"]} == {
        "a": ids["a"], "b": None, "c": None, "d": None, "e": None, "f": None}
    assert str(root) not in json.dumps(page)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="no ffmpeg here")
@needs_player
def test_a_ts_recording_becomes_hls_for_a_device_that_plays_no_ts(rec, tmp_path):
    from dopeiptv.services import server_transcode as st
    from tests import test_server_transcode as tr
    _home, api, _fake, _p = rec
    clip = tmp_path / "recordings" / "a.ts"
    tr._clip(clip, acodec="aac")
    t = time.time() - 3600
    os.utime(clip, (t, t))
    api.library_plays = st.Plays(api, base=str(tmp_path / "cache"))
    token, _d = _pair(api, SEES)
    c = Client(api, token)
    item = c.call("GET", "/api/v1/recordings")[2]["items"][0]
    status, _h, play = c.call("POST", f"/api/v1/recordings/{item['id']}/play",
                              {"can": ["mp4", "h264", "aac"]})
    assert status == 201 and play["how"] == "hls" and play["work"] == "remux", play
    assert play["length"] == 8 == item["length"]
    status, headers, text = _raw(api, "GET", play["url"])
    assert status == 200 and headers["Content-Type"] == "application/vnd.apple.mpegurl", text
    status, _h, init = _raw(api, "GET", play["url"].rsplit("/", 1)[0] + "/init.mp4")
    assert status == 200 and init[4:8] == b"ftyp"


# -- who may see the recordings, and the ones hidden ----------------------------------------------

def _code(answer) -> tuple:
    return answer[0], answer[2]["error"]["code"]


def test_a_device_that_only_watches_sees_no_recording_until_the_admin_says(rec, tmp_path):
    _home, api, _fake, _p = rec
    _old(tmp_path / "recordings" / "a.ts")
    admin, _a = _pair(api, "admin", kind="desktop")
    token, did = _pair(api, "watch")
    _k, kid = _pair(api, "watch", kids=True)
    browser = api.store.add_browser("Laptop", False, "", "ab" * 32)
    login = api.store.add_login("Kodi")[0]
    c, w = Client(api, admin), Client(api, token)
    rid = c.call("GET", "/api/v1/recordings")[2]["items"][0]["id"]
    asks = (("GET", "recordings"), ("GET", f"recordings/{rid}/file"),
            ("POST", f"recordings/{rid}/play"), ("GET", "jobs"), ("GET", "rules"))

    def refused() -> bool:
        return all(_code(w.call(m, "/api/v1/" + at, {} if m == "POST" else None))
                   == (403, "scope") for m, at in asks)
    info = w.call("GET", "/api/v1/info")[2]
    assert info["device"]["scopes"] == ["watch"] and refused()
    assert not {"recordings", "recordings_play", "rules", "events"} & set(info["capabilities"])
    path = f"/api/v1/devices/{did}"
    assert w.call("PATCH", path, {"recordings": True})[0] == 403, "never by itself"
    for bad in ({"recordings": "yes"}, {"recordings": True, "control": True}):
        assert c.call("PATCH", path, bad)[0] == 422, bad
    got = c.call("PATCH", path, {"recordings": True})
    assert got[0] == 200 and got[2]["scopes"] == ["watch", "recordings"]
    info = w.call("GET", "/api/v1/info")[2]
    assert {"recordings", "recordings_play"} <= set(info["capabilities"])
    assert not {"rules", "events", "recordings_hide"} & set(info["capabilities"])
    for m, at in asks:
        m = "HEAD" if at.endswith("file") else m
        assert w.call(m, "/api/v1/" + at, {} if m == "POST" else None)[0] in (200, 201), at
    job = {"source": "p1", "stream": "1", "start": int(time.time()) + 600,
           "stop": int(time.time()) + 1200}
    assert w.call("POST", "/api/v1/jobs", job)[0] == 403, "seeing is not recording"
    # Recording holds it - a client is not told it twice - and gives it back.
    assert c.call("PATCH", path, {"record": True})[2]["scopes"] == ["record"]
    assert c.call("PATCH", path, {"recordings": False})[0] == 422
    assert c.call("PATCH", path, {"record": False})[2]["scopes"] == ["watch", "recordings"]
    assert c.call("PATCH", path, {"recordings": False})[2]["scopes"] == ["watch"] and refused()
    # A browser may be given it; a child's, a login and the admin's own never.
    assert c.call("PATCH", f"/api/v1/devices/{browser.id}", {"recordings": True})[0] == 200
    for other in (kid, login.id, _a):
        assert c.call("PATCH", f"/api/v1/devices/{other}", {"recordings": True})[0] == 422


def test_a_hidden_recording_is_named_to_nobody_but_an_admin(rec, tmp_path):
    from dopeiptv.core.recording import is_hidden
    _home, api, fake, _p = rec
    root = tmp_path / "recordings"
    _old(root / "a.ts", info={"title": "Secret", "channel": ""})
    _old(root / "b.ts", info={"title": "Open", "channel": ""})
    _lengths(api, lambda path: None)
    c, w, r = (Client(api, _pair(api, s)[0]) for s in ("admin", SEES, "record"))
    rows = {x["title"]: x for x in c.call("GET", "/api/v1/recordings")[2]["items"]}
    rid = rows["Secret"]["id"]
    assert rows["Secret"]["hidden"] is False
    assert all("hidden" not in x for x in w.call("GET", "/api/v1/recordings")[2]["items"])
    job = fake.add_job("http://x/1", "Secret", time.time() - 100, time.time() - 50, icon="",
                       channel="One", extra={"source": "p1", "stream_key": "1"})
    job.update(status="done", path=str(root / "a.ts"))
    assert [j["recording"] for j in w.call("GET", "/api/v1/jobs")[2]["items"]] == [rid]
    play = w.call("POST", f"/api/v1/recordings/{rid}/play", {})[2]
    at = f"/api/v1/recordings/{rid}"
    for other in (w, r):
        assert other.call("PATCH", at, {"hidden": True})[0] == 403
    for bad in ({}, {"hidden": 1}, {"hidden": True, "title": "x"}):
        assert c.call("PATCH", at, bad)[0] == 422, bad
    status, _h, got = c.call("PATCH", at, {"hidden": True})
    assert status == 200 and got["hidden"] is True and got["id"] == rid
    assert is_hidden(str(root / "a.ts"))
    for other in (w, r):                # a device that records sees no more of it
        said = json.dumps([other.call("GET", "/api/v1/recordings")[2],
                           other.call("GET", "/api/v1/jobs")[2]])
        assert "Secret" not in said and rid not in said and "Open" in said
        gone = other.call("GET", at + "/file")
        never = other.call("GET", f"/api/v1/recordings/r_{'0' * 20}/file")
        assert gone[2] == never[2] and _code(gone) == (404, "recording_gone"), \
            "hidden and never there answer alike"
        assert _code(other.call("POST", at + "/play", {})) == (404, "recording_gone")
    status, _h, body = _raw(api, "GET", play["url"])
    assert status == 404 and json.loads(body)["error"]["code"] == "recording_gone"
    # The admin has it still, job and all; and shows it again.
    assert c.call("HEAD", at + "/file")[0] == 200
    assert [j["recording"] for j in c.call("GET", "/api/v1/jobs")[2]["items"]] == [rid]
    assert c.call("PATCH", at, {"hidden": False})[2]["hidden"] is False
    assert w.call("HEAD", at + "/file")[0] == 200
    assert _code(c.call("PATCH", f"/api/v1/recordings/r_{'0' * 20}", {"hidden": True})) \
        == (404, "recording_gone")


def test_hidden_in_the_window_is_so_at_once_whatever_was_listed(rec, tmp_path):
    from dopeiptv.core.recording import RecordingManager
    _home, api, _fake, _p = rec
    path = tmp_path / "recordings" / "a.ts"
    _old(path)
    w = Client(api, _pair(api, SEES)[0])
    rid = w.call("GET", "/api/v1/recordings")[2]["items"][0]["id"]
    m = RecordingManager.__new__(RecordingManager)
    assert m.set_hidden(str(path), True)
    assert _code(w.call("GET", f"/api/v1/recordings/{rid}/file")) == (404, "recording_gone"), \
        "the listing is kept a while; the file itself is asked"


@pytest.mark.parametrize("how", ("hidden", "right"))
def test_a_read_under_way_ends_as_it_is_hidden_or_the_right_taken_away(
        rec, tmp_path, monkeypatch, how):
    from http.client import IncompleteRead
    from dopeiptv.core.recording import RecordingManager
    _home, api, _fake, _p = rec
    path = tmp_path / "recordings" / "a.ts"
    _old(path, b"x" * 4096)
    token, did = _pair(api, SEES)
    w = Client(api, token)
    rid = w.call("GET", "/api/v1/recordings")[2]["items"][0]["id"]
    monkeypatch.setattr(sr, "CHUNK", 1024)
    monkeypatch.setattr(sr, "ALIVE_S", 0.0)
    write, sent = sr.write_media, []

    def one(h, chunk):
        write(h, chunk)
        sent.append(len(chunk))
        if len(sent) == 1:
            if how == "hidden":
                RecordingManager.__new__(RecordingManager).set_hidden(str(path), True)
            else:
                api.store.set_recordings(did, False)
    monkeypatch.setattr(sr, "write_media", one)
    with pytest.raises(IncompleteRead):
        _raw(api, "GET", f"/api/v1/recordings/{rid}/file", {"Authorization": f"Bearer {token}"})
    assert sent == [1024]


def test_a_shared_folder_gives_no_hidden_recording_either(tmp_path):
    from dopeiptv.core.recording import RecordingManager
    from dopeiptv.services import server_library as lib
    path = tmp_path / "a.mp4"
    _old(path)
    it = lib.Item("l_1", str(path), "f_1", lib.VIDEO, "A")
    assert lib._plain([it]) == [it]
    assert RecordingManager.__new__(RecordingManager).set_hidden(str(path), True)
    assert lib._plain([it]) == [] and lib._hidden(str(path))


def test_a_recording_kept_by_a_device_has_its_etag_and_its_subtitles(rec, tmp_path):
    _home, api, _fake, _p = rec
    root = tmp_path / "recordings"
    _old(root / "a.ts")
    _old(root / "a.sv.srt", b"1\n00:00:01,000 --> 00:00:02,000\nHej\n")
    token, _d = _pair(api, SEES)
    only, _o = _pair(api, "watch")
    rid = Client(api, token).call("GET", "/api/v1/recordings")[2]["items"][0]["id"]
    at = f"/api/v1/recordings/{rid}"
    mine = {"Authorization": f"Bearer {token}"}
    status, headers, _b = _raw(api, "HEAD", f"{at}/file", mine)
    tag = headers["ETag"]
    assert status == 200
    part = {**mine, "Range": "bytes=10-"}
    assert _raw(api, "GET", f"{at}/file", {**part, "If-Range": tag})[0] == 206
    os.utime(root / "a.ts", (1_600_000_000, 1_600_000_000))
    assert _raw(api, "GET", f"{at}/file", {**part, "If-Range": tag})[0] == 200
    status, _h, got = Client(api, token).call("GET", f"{at}/subtitles")
    assert status == 200 and [t["lang"] for t in got["items"]] == ["sv"]
    status, _h, body = _raw(api, "GET", got["items"][0]["url"], mine)
    assert status == 200 and b"Hej" in body
    other = Client(api, only)
    assert _code(other.call("GET", f"{at}/subtitles")) == (403, "scope")
    assert other.call("GET", f"{at}/subtitles/s0.vtt")[0] == 403
    for bad in ("subtitles/s1.vtt", "subtitles/a.sv.srt", "subtitlesx", "subtitles/s0.vtt/x"):
        assert _raw(api, "GET", f"{at}/{bad}", mine)[0] == 404, bad


def test_the_admin_says_whose_app_may_keep_files(rec):
    from dopeiptv.core import server_devices as sd
    _home, api, _fake, _p = rec
    admin, aid = _pair(api, "admin", kind="desktop")
    token, did = _pair(api, "watch")
    _k, kid = _pair(api, "watch", kids=True)
    c, w = Client(api, admin), Client(api, token)
    path = f"/api/v1/devices/{did}"
    me = lambda who: who.call("GET", "/api/v1/devices/self")[2]["download"]  # noqa: E731
    assert me(w) is True and me(c) is True and me(Client(api, _k)) is False, "from the start"
    assert w.call("PATCH", path, {"download": True})[0] == 403, "never by itself"
    for bad in ({"download": 1}, {"download": True, "control": True}):
        assert c.call("PATCH", path, bad)[0] == 422, bad
    for on in (True, False):
        assert c.call("PATCH", path, {"download": on})[2]["download"] is on
        assert w.call("GET", "/api/v1/info")[2]["device"]["download"] is on
        assert next(d for d in sd.parse_devices(api.store.settings.value(sd.K_DEVICES))
                    if d.id == did).download is on, "kept"
    assert c.call("PATCH", f"/api/v1/devices/{kid}", {"download": True})[2]["download"] is True
    browser = api.store.add_browser("Laptop", False, "", "ab" * 32)
    login = api.store.add_login("Kodi")[0]
    for other in (aid, browser.id, login.id):
        assert c.call("PATCH", f"/api/v1/devices/{other}", {"download": True})[0] == 422
    assert c.call("PATCH", "/api/v1/devices/d_" + "0" * 16, {"download": True})[0] == 404


def test_a_job_whose_recording_went_elsewhere_is_named_to_nobody_but_an_admin(rec, tmp_path):
    """Hidden and then renamed in the other recorder's window: this one's
    job still had the old name, where nothing says that it is hidden."""
    _home, api, fake, _p = rec
    root = tmp_path / "recordings"
    _old(root / "new.ts", info={"title": "Secret", "hidden": True})
    for jid, status, path in (("moved", "done", str(root / "old.ts")), ("part", "failed", str(root / "older.ts")),
                              ("nothing", "failed", "")):
        job = fake.add_job("http://x/1", jid, time.time() - 100, time.time() - 50, icon="",
                           channel="One", extra={"source": "p1", "stream_key": "1"})
        job.update(status=status, path=path)
    c, w, r = (Client(api, _pair(api, s)[0]) for s in ("admin", SEES, "record"))

    def titles(who):
        return sorted(j["title"] for j in who.call("GET", "/api/v1/jobs")[2]["items"])
    assert titles(w) == titles(r) == ["nothing"]
    assert titles(c) == ["moved", "nothing", "part"]
