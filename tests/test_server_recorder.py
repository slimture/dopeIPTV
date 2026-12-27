"""Scheduled recordings with the window closed (services/server_recorder.py):
``dopeiptv --server`` records what is scheduled, each job by one recorder
alone (core/rec_claims.py) - the window or the server, never both, a
crashed one's taken over -, never one connection over the account's limit
next to the tuner's channels, a channel a device watches recorded from its
buffer and one it records shared with a device that tunes to it; the
window shows what the server records and its stop reaches it; series rules
planned from the guide on disk while no window runs; and the whole of it in
a real ``--server`` without a widget."""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtCore import QCoreApplication, QSettings  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from dopeiptv.core import hdhr, rec_claims as rc, server_page  # noqa: E402
from dopeiptv.core.dvr_pool import DvrPool  # noqa: E402
from dopeiptv.core.recording import RecordingManager  # noqa: E402
from dopeiptv.services import home_server as hs  # noqa: E402
from dopeiptv.services.server_recorder import ServerRecorder  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
TOKEN = "tok-" + "x" * 20
H = 3600.0


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def spin(cond=lambda: False, timeout: float = 10.0) -> bool:
    """The event loop turned (the recorder's timers and queued signals)
    until *cond* holds."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return bool(cond())


# -- a provider on the loopback, serving TS --------------------------------------------------

class Provider(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        self.connections: dict[str, int] = {}
        self.open_now = 0
        self.lock = threading.Lock()
        super().__init__(("127.0.0.1", 0), _ProviderHandler)

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"


def _pkt(head: bytes) -> bytes:
    return head + b"\xff" * (188 - len(head))


#: A stream's start as a recording looks for it (core/dvr_record.KeyframeStart):
#: a PAT naming the PMT on PID 0x100, the PMT naming H.264 on 0x101, and a
#: key frame there.
TS_START = (_pkt(bytes([0x47, 0x40, 0x00, 0x10, 0x00, 0x00, 0xB0, 0x0D, 0x00, 0x01, 0xC1,
                        0x00, 0x00, 0x00, 0x01, 0xE1, 0x00, 0, 0, 0, 0]))
            + _pkt(bytes([0x47, 0x41, 0x00, 0x10, 0x00, 0x02, 0xB0, 0x12, 0x00, 0x01, 0xC1,
                          0x00, 0x00, 0xE1, 0x01, 0xF0, 0x00, 0x1B, 0xE1, 0x01, 0xF0, 0x00,
                          0, 0, 0, 0]))
            + _pkt(bytes([0x47, 0x41, 0x01, 0x30, 0x01, 0x40])))


class _ProviderHandler(BaseHTTPRequestHandler):
    server: Provider

    def log_message(self, *a) -> None:
        pass

    def do_GET(self) -> None:
        srv = self.server
        if self.path.partition("?")[0] == "/player_api.php":
            # The headless server checks its account's limit at startup.
            # Serve that locally too, separately from the TS connections.
            data = b'{"user_info":{"auth":1,"max_connections":"1"}}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        with srv.lock:
            srv.connections[self.path] = srv.connections.get(self.path, 0) + 1
            srv.open_now += 1
        try:
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t")
            self.end_headers()
            pkt = b"\x47" + b"x" * 187
            self.wfile.write(TS_START)
            while True:
                self.wfile.write(pkt * 40)
                self.wfile.flush()
                time.sleep(0.01)
        except OSError:
            pass
        finally:
            with srv.lock:
                srv.open_now -= 1


@pytest.fixture
def provider():
    p = Provider()
    threading.Thread(target=p.serve_forever, daemon=True).start()
    yield p
    p.shutdown()
    p.server_close()


class FakeClient:
    def __init__(self, base: str) -> None:
        self.base = base
        self.max_connections = None

    def live_categories(self):
        return [{"category_id": "1", "category_name": "News"}]

    def live_streams(self, _cat=None):
        return [{"stream_id": 1, "name": "One", "category_id": "1", "epg_channel_id": "one.tv"},
                {"stream_id": 2, "name": "Two", "category_id": "1", "epg_channel_id": "two.tv"}]

    def live_url(self, sid, fmt="ts"):
        return f"{self.base}/live/u/p/{sid}.ts"


PL = {"id": "p1", "name": "Home", "kind": "xtream", "server": "http://x.invalid",
      "username": "u", "password": "p"}


class Host:
    """The headless host's part the recorder plays (headless.HeadlessHost)."""

    def __init__(self, pool: DvrPool) -> None:
        self._pool = pool
        self.recorder: ServerRecorder | None = None

    def sources(self):
        return [PL]

    def filters(self, pid):
        return set(), set(), {}

    def app_use(self, pid):
        return self.recorder.connections(pid) if self.recorder else (0, [])

    def app_session(self, pid, sid):
        return self.recorder.session_for(pid, sid) if self.recorder else None

    def recordings(self):
        return self.recorder.status() if self.recorder else None

    def pool(self):
        return self._pool

    def save(self, changes):
        return hs.Config()

    def page(self):
        return server_page.render({"bg": "#101010"}, {"bg": "#ffffff"}, {})


def _settings(tmp_path: Path) -> QSettings:
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    s.setValue("playlists", json.dumps([PL]))
    s.setValue("active_playlist", "p1")
    s.setValue("recordings_dir", str(tmp_path / "rec"))
    s.sync()
    return s


@pytest.fixture
def served(app, tmp_path, provider, monkeypatch):
    """A server with its recorder, ticked by hand. Its provider is on the
    loopback here: counted as one on the network (core/connections.py
    counts no file and no server of this computer's own)."""
    from dopeiptv.core import connections
    monkeypatch.setattr(connections, "is_network", lambda u: "://" in str(u or ""))
    s = _settings(tmp_path)
    pool = DvrPool(tmp_path / "dvr", 60.0, 10**9, min_free=0)
    host = Host(pool)
    client = FakeClient(provider.base)
    cfg = hs.Config(open=hs.OPEN_HOME, port=0, token=TOKEN, device_id=hdhr.new_device_id())
    srv = hs.HomeServer(host, cfg, bind="127.0.0.1", discovery_port=0,
                        make_client=lambda _pl: client,
                        guide_path=lambda pid: str(tmp_path / f"epg_{pid}.xml"))
    srv.start()
    srv.restream.grace = 0.3
    srv.restream.TICK = 0.1
    claims = rc.Claims(rc.folder_for(s), rc.SERVER)
    rec = ServerRecorder(s, srv, host.pool, claims, plan=False,
                         guide_path=lambda pid: str(tmp_path / f"epg_{pid}.xml"))
    rec.rec._timer.stop()
    host.recorder = rec
    yield SimpleNamespace(srv=srv, rec=rec, mgr=rec.rec, host=host, provider=provider,
                          pool=pool, settings=s, claims=claims, tmp=tmp_path)
    rec.close()
    srv.stop()
    pool.close_all(wait=2.0)


def _job(mgr: RecordingManager, sid: int, title: str, base: str, start: float | None = None,
         stop_in: float = H) -> dict:
    now = time.time()
    start = now - 1 if start is None else start
    return mgr.add_job(f"{base}/live/u/p/{sid}.ts", title, start, now + stop_in,
                       channel=title, icon="",
                       extra={"source": "p1", "source_kind": "xtream", "stream_key": str(sid)})


def _watch(srv, path: str):
    r = OPENER.open(f"http://127.0.0.1:{srv.port}{path}", timeout=10)
    assert r.status == 200 and r.read(188 * 10)
    return r


def _size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


# -- the server records ------------------------------------------------------------------------

def test_the_server_records_a_job_due_with_the_window_closed(served):
    p = served.provider
    job = _job(served.mgr, 1, "News", p.base, stop_in=4.0)
    assert job["status"] == "recording", "taken as it came due"
    assert job["background"] and job["recorder"] is not None and job.get("proc") is None
    assert spin(lambda: _size(job["path"]) > 188 * 100)
    assert p.connections == {"/live/u/p/1.ts": 1}
    path = job["path"]
    assert path.startswith(str(served.tmp / "rec")) and path.endswith(".ts")
    info = json.loads(Path(path + ".info.json").read_text())
    assert info["channel"] == "News" and info["start"]
    # A device tuning to the channel it records shares that one connection.
    r = _watch(served.srv, f"/stream/p1/1?token={TOKEN}")
    try:
        assert r.read(188 * 100)
        assert p.connections == {"/live/u/p/1.ts": 1}, "one connection for both"
        st = served.srv.status("http://127.0.0.1")
        assert [j["title"] for j in st["recordings"]["now"]] == ["News"]
        assert st["recordings"]["now"][0]["state"] == "recording"
    finally:
        r.close()
    claim = served.claims.read(job["id"])
    assert claim.state == rc.RECORDING and claim.who == rc.SERVER and claim.info["own"]
    assert "url" not in claim.info and "/live/" not in json.dumps(claim.info), "no address"
    # Its stop time: done, its claim finished - never recorded again by anyone.
    assert spin(lambda: (served.mgr.tick() or True) and job["status"] != "recording", 10)
    assert spin(lambda: job["status"] == "done" and served.claims.read(job["id"]).final, 5)
    assert served.claims.read(job["id"]).state == rc.DONE
    assert _size(path) > 188 * 100
    served.settings.sync()
    assert job["id"] not in (served.settings.value("recording_jobs") or "")


def test_a_channel_a_device_watches_is_recorded_from_its_buffer(served):
    p = served.provider
    r = _watch(served.srv, f"/stream/p1/2?token={TOKEN}")
    try:
        job = _job(served.mgr, 2, "Two's show", p.base)
        assert job["status"] == "recording" and not job["inplayer"] and job["background"]
        assert spin(lambda: _size(job["path"]) > 188 * 100)
        assert p.connections == {"/live/u/p/2.ts": 1}, "no connection of its own"
        assert served.claims.read(job["id"]).info["own"] is False
    finally:
        r.close()


def test_one_connection_too_many_holds_it_until_there_is_room(served, caplog):
    """The account allows one (it says nothing): a device watches channel 2,
    so a recording of channel 1 waits - said once - and starts by itself
    once the device left; nothing is ever opened beyond the limit."""
    p = served.provider
    r = _watch(served.srv, f"/stream/p1/2?token={TOKEN}")
    with caplog.at_level("INFO", logger="dopeiptv"):
        job = _job(served.mgr, 1, "Film", p.base)
        served.mgr.tick()
        served.mgr.tick()
    assert job["status"] == "scheduled" and job["_held"]
    assert caplog.text.count("waits for a free connection") == 1
    assert p.connections == {"/live/u/p/2.ts": 1}
    assert served.claims.read(job["id"]) is None, "held, not kept from the window"
    st = served.srv.status("http://127.0.0.1")["recordings"]
    assert [j["state"] for j in st["now"]] == ["held"]
    # The device leaves: its channel, nobody's now, gives way.
    r.close()
    assert spin(lambda: (served.mgr.tick() or True) and job["status"] == "recording", 10)
    assert spin(lambda: p.connections.get("/live/u/p/1.ts") == 1)
    assert spin(lambda: p.open_now == 1, 5), "the device's channel let go first"


def test_held_to_its_stop_time_it_fails_saying_why(served):
    p = served.provider
    r = _watch(served.srv, f"/stream/p1/2?token={TOKEN}")
    try:
        job = _job(served.mgr, 1, "Film", p.base, stop_in=1.5)
        assert job["_held"]
        assert spin(lambda: (served.mgr.tick() or True) and job["status"] == "failed", 6)
        assert job["error"] == RecordingManager.NO_ROOM
        assert "/live/u/p/1.ts" not in p.connections
    finally:
        r.close()


def test_the_restream_counts_what_the_server_records(served):
    """With a recording over the one connection, a device asking for
    another channel is refused - never a second connection."""
    p = served.provider
    _job(served.mgr, 1, "News", p.base)
    assert spin(lambda: p.connections.get("/live/u/p/1.ts") == 1)
    with pytest.raises(urllib.error.HTTPError) as e:
        OPENER.open(f"http://127.0.0.1:{served.srv.port}/stream/p1/2?token={TOKEN}", timeout=10)
    assert e.value.code == 503
    assert "/live/u/p/2.ts" not in p.connections


def _priority_job(mgr, sid, title, base, level):
    now = time.time()
    return mgr.add_job(f"{base}/live/u/p/{sid}.ts", title, now - 1, now + H, channel=title,
                       icon="", extra={"source": "p1", "source_kind": "xtream",
                                       "stream_key": str(sid), "priority": level})


def test_a_higher_priority_takes_the_connection_of_a_lower_one_recording(served):
    """One connection: the lower one's part is kept as a recording of its
    own, the higher one records, the lower one's rest waits held."""
    p = served.provider
    low = _priority_job(served.mgr, 1, "Low", p.base, -1)
    assert low["status"] == "recording"
    assert spin(lambda: _size(low["path"]) > 188 * 100)
    part = low["path"]
    high = _priority_job(served.mgr, 2, "High", p.base, 1)
    assert spin(lambda: (served.mgr.tick() or True) and high["status"] == "recording", 10)
    assert low["status"] == "scheduled" and low["_held"] and low["path"] == ""
    assert _size(part) > 188 * 100, "what it recorded is kept"
    assert spin(lambda: p.connections.get("/live/u/p/2.ts") == 1)
    assert spin(lambda: p.open_now == 1, 5), "never two connections"
    assert p.connections.get("/live/u/p/1.ts") == 1, "the lower one took nothing back"
    # The higher one over: the rest of the lower one records, a file of its own.
    served.mgr.cancel(high["id"])
    assert spin(lambda: (served.mgr.tick() or True) and low["status"] == "recording", 10)
    assert low["path"] and low["path"] != part and os.path.exists(part)


def test_a_lower_one_a_device_watches_too_is_not_stopped_for_nothing(served):
    """A device tuned to the channel the lower one records: its one
    connection stays for the device whether the recording stops or not -
    so it is not stopped, and the higher one waits as any held one."""
    p = served.provider
    low = _priority_job(served.mgr, 1, "Low", p.base, -1)
    assert spin(lambda: _size(low["path"]) > 188 * 100)
    recorder, path = low["recorder"], low["path"]
    r = _watch(served.srv, f"/stream/p1/1?token={TOKEN}")
    try:
        high = _priority_job(served.mgr, 2, "High", p.base, 1)
        for _ in range(3):
            served.mgr.tick()
        assert low["status"] == "recording" and low["recorder"] is recorder
        assert recorder.alive and "carry" not in low and low["path"] == path
        assert high["status"] == "scheduled" and high["_held"]
        assert "/live/u/p/2.ts" not in p.connections
    finally:
        r.close()


def test_a_device_asking_a_hold_of_every_source_keeps_no_recording_waiting(served, monkeypatch):
    """M1: a TV - no desktop app - asks the server for a connection of its
    own on each served source in turn: each replaces the one before (one in
    all), so the source it left has room again and the server's recording
    of it starts, never held by a hold nobody uses."""
    from dopeiptv.core import server_devices as sd
    from dopeiptv.services import server_api as sa
    from tests.test_server_api import PROFILES, SID, Client, FakeSettings, _pair
    srv = served.srv
    two = [PL, dict(PL, id="p2", name="Away", server="http://y.invalid")]
    monkeypatch.setattr(served.host, "sources", lambda: two)
    srv.config.sources = {"p1": [], "p2": []}
    settings = FakeSettings()
    settings.values["profiles_list"] = json.dumps(PROFILES)
    api = sa.ApiServer(srv, sd.DeviceStore(settings), SID, str(served.tmp / "server-tls"),
                       port=0, bind="127.0.0.1", rounds=1000)
    api.start()
    srv.api = api
    tv, _ = _pair(api, "watch", name="TV")
    for pid in ("p1", "p2", "p1", "p2"):
        status, _h, s = Client(api, tv).call("POST", "/api/v1/sessions",
                                             {"source": pid, "direct": True})
        assert status == 201, s
    assert srv.restream.in_use("p1") == 0 and srv.restream.in_use("p2") == 1
    job = _job(served.mgr, 1, "News", served.provider.base, stop_in=4.0)
    assert job["status"] == "recording" and not job.get("_held"), "the TV's hold went to p2"
    assert spin(lambda: served.provider.connections.get("/live/u/p/1.ts") == 1)


def test_a_recording_never_cuts_off_a_device_that_watches(served):
    """The server's own recording makes room only of channels nobody
    watches (the restream's make_room, idle_only): a device watching keeps
    its stream, and the recording waits."""
    p = served.provider
    r = _watch(served.srv, f"/stream/p1/2?token={TOKEN}")
    try:
        assert served.srv.restream.make_room("p1", 1, idle_only=True) == 0
        job = _job(served.mgr, 1, "Film", p.base)
        for _ in range(3):
            served.mgr.tick()
        assert job["status"] == "scheduled" and job["_held"]
        assert r.read(188 * 400), "the device's stream goes on"
        assert p.open_now == 1 and "/live/u/p/1.ts" not in p.connections
        assert served.srv.restream.status()["channels"][0]["viewers"]
    finally:
        r.close()


def test_with_room_for_two_a_recording_takes_the_second_unless_its_source_says_no(served,
                                                                                   monkeypatch):
    """The account allows two and a device watches one channel: the server's
    recording of another waits while its source keeps recordings off another
    connection (core/connections.rec_more) - the window's
    rule - and opens once the source lets them."""
    from dopeiptv.core import connections as cn
    p = served.provider
    served.srv._client_of("p1").max_connections = 2
    served.srv._authed.add("p1")
    options: dict = {cn.REC_MORE_KEY: "false"}
    monkeypatch.setattr(served.rec, "_source", lambda pid: dict(PL, options=options))
    r = _watch(served.srv, f"/stream/p1/2?token={TOKEN}")
    try:
        job = _job(served.mgr, 1, "Film", p.base)
        served.mgr.tick()
        assert job["status"] == "scheduled" and job["_held"]
        assert "/live/u/p/1.ts" not in p.connections
        options.clear()
        served.mgr.tick()
        assert spin(lambda: p.connections.get("/live/u/p/1.ts") == 1)
    finally:
        r.close()

# -- carried on from a window that closes (core/rec_close.py) ----------------------------------

def _own_connection(p: Provider, order: list, folder: Path):
    """A window's recorder's spawn whose connection is a real one to the
    provider, closed when it is stopped."""
    def spawn(j: dict) -> None:
        r = OPENER.open(f"{p.base}/live/u/p/1.ts", timeout=10)
        stop = threading.Event()

        def read() -> None:
            try:
                while not stop.is_set() and r.read(188 * 40):
                    pass
            except OSError:
                pass
            finally:
                r.close()
        t = threading.Thread(target=read, daemon=True)
        t.start()

        def terminate() -> None:
            stop.set()
            t.join(5)
            order.append("window let go of its connection")
        j["path"] = str(folder / "News (window).ts")
        Path(j["path"]).write_bytes(b"\x47" * 188 * 10)
        j.update(status="recording", proc=SimpleNamespace(poll=lambda: None, terminate=terminate,
                                                          wait=lambda _t=None: 0))
        order.append("window opened its connection")
    return spawn


def test_a_recording_the_window_makes_goes_on_in_a_server_that_runs(served):
    """The window closes while it records a scheduled job and a server
    runs: its connection ends, then - only once it let go - the server opens
    its own and records the rest into a recording of its own; never two
    connections at once, never a second recording of what the window made,
    each part saying so in its info."""
    p = served.provider
    order: list = []
    path = served.settings.fileName()
    win = RecordingManager(QSettings(path, QSettings.Format.IniFormat),
                           claims=rc.Claims(rc.folder_for(served.settings), rc.WINDOW))
    win._timer.stop()
    win._spawn = _own_connection(p, order, served.tmp)
    most = [0]
    watching = threading.Event()

    def sample() -> None:
        while not watching.is_set():
            most[0] = max(most[0], p.open_now)
            time.sleep(0.002)
    threading.Thread(target=sample, daemon=True).start()
    try:
        assert win.claims.present(rc.SERVER), "the server says it runs"
        job = _job(win, 1, "News", p.base)
        assert job["status"] == "recording" and order == ["window opened its connection"]
        assert spin(lambda: p.open_now == 1)
        served.mgr.tick()
        theirs = next(j for j in served.mgr.jobs if j["id"] == job["id"])
        assert theirs["_elsewhere"]["who"] == rc.WINDOW
        # The window closes, the server carrying it on.
        win.shutdown(carry=[job["id"]])
        assert order[-1] == "window let go of its connection"
        assert spin(lambda: p.open_now == 0)
        first = str(served.tmp / "News (window).ts")
        note = json.loads(Path(first + ".info.json").read_text())["description"]
        assert "dopeiptv --server" in note and "few seconds" in note
        # Until the window let go of the claim, the server takes nothing.
        for _ in range(2):
            served.mgr.tick()
        assert theirs["_elsewhere"] and p.connections == {"/live/u/p/1.ts": 1}
        assert theirs[RecordingManager.CARRY]["part"] == "News (window).ts"
        win.let_go_carried()
        # Known to the server from the window's claim: its address asked for
        # as it starts, as a portal's is.
        assert spin(lambda: (served.mgr.tick() or True) and theirs["status"] == "recording", 10)
        assert not theirs.get("_elsewhere")
        assert spin(lambda: p.connections.get("/live/u/p/1.ts") == 2 and p.open_now == 1)
        assert theirs["path"] != first and _size(first) == 188 * 10, "the window's part kept"
        assert served.mgr.resumes_at(theirs) == theirs[RecordingManager.CARRY]["at"]
        assert spin(lambda: _size(theirs["path"]) > 188 * 100)
        info = json.loads(Path(theirs["path"] + ".info.json").read_text())
        assert "News (window).ts" in info["description"] and info["channel"] == "News"
        assert served.claims.read(job["id"]).who == rc.SERVER
    finally:
        watching.set()
        win.let_go_carried()
    assert most[0] == 1, "never two connections at once for it"


def test_a_server_stopped_while_it_records_leaves_the_rest_to_its_next_run(served):
    """A restart, a new version: what is left goes on, in a second file."""
    p = served.provider
    job = _job(served.mgr, 1, "News", p.base)
    assert spin(lambda: _size(job["path"]) > 188 * 100)
    first = job["path"]
    served.rec.close()
    served.rec.after_close()
    assert spin(lambda: p.open_now == 0)
    note = json.loads(Path(first + ".info.json").read_text()).get("description") or ""
    assert "server was stopped" in note
    served.settings.sync()
    kept = QSettings(served.settings.fileName(), QSettings.Format.IniFormat)
    again = RecordingManager(kept, claims=rc.Claims(rc.folder_for(kept), rc.WINDOW))
    again._timer.stop()
    try:
        left = [j for j in again.jobs if j["status"] in ("scheduled", "recording")]
        assert [j["id"] for j in left] == [job["id"]]
        assert left[0][RecordingManager.CARRY]["part"] == os.path.basename(first)
        assert again.claims.read(job["id"]) is None or not again.claims.read(job["id"]).final
    finally:
        again.shutdown()


def test_without_a_server_the_window_s_recording_stops_as_before(app, tmp_path):
    path = tmp_path / "s.ini"
    _stored(path, _due_job("j1"))
    spawned: list = []
    window = _manager(path, rc.WINDOW, spawned)
    window.tick()
    assert not window.claims.present(rc.SERVER)
    window.shutdown()
    job = next(j for j in window.jobs if j["id"] == "j1")
    assert job["status"] == "done" and RecordingManager.CARRY not in job
    assert window.claims.read("j1").state == rc.DONE, "nobody records the rest"
    window.tick()                       # closed: nothing starts any more
    assert spawned == [(rc.WINDOW, "News")]


def test_a_carry_that_fails_stops_the_recording_as_before(app, tmp_path, caplog):
    path = tmp_path / "s.ini"
    _stored(path, _due_job("j1"))
    spawned: list = []
    window = _manager(path, rc.WINDOW, spawned)
    window.tick()
    window._hand_over = lambda j: 1 / 0
    with caplog.at_level("WARNING", logger="dopeiptv"):
        window.shutdown(carry=["j1"])
    assert "not carried on by the server" in caplog.text
    job = next(j for j in window.jobs if j["id"] == "j1")
    assert job["status"] == "done" and window.claims.read("j1").state == rc.DONE
    window.let_go_carried()


# -- one recorder per job ------------------------------------------------------------------------

def _manager(settings_path: Path, who: str, spawned: list) -> RecordingManager:
    s = QSettings(str(settings_path), QSettings.Format.IniFormat)
    rec = RecordingManager(s, claims=rc.Claims(rc.folder_for(s), who))
    rec._timer.stop()
    rec.recorder = lambda: ("ffmpeg", "/bin/true")

    def spawn(j, rec=rec):
        spawned.append((who, j["title"]))
        j.update(status="recording", path=str(settings_path.parent / f"{j['id']}.ts"),
                 proc=SimpleNamespace(poll=lambda: None, terminate=lambda: None,
                                      wait=lambda _t=None: 0))
        Path(j["path"]).write_bytes(b"\x47" * 188)
    rec._spawn = spawn
    return rec


def _stored(path: Path, *jobs: dict) -> None:
    s = QSettings(str(path), QSettings.Format.IniFormat)
    s.setValue("recording_jobs", json.dumps(list(jobs)))
    s.sync()


def _due_job(jid: str, title: str = "News", stop_in: float = H) -> dict:
    now = time.time()
    return {"id": jid, "url": "http://a.example.com/live/u/p/1.ts", "title": title,
            "start": now - 1, "stop": now + stop_in, "status": "scheduled", "folder": "",
            "source": "p1", "stream_key": "1", "channel": "One"}


def test_two_recorders_record_a_job_once(app, tmp_path):
    path = tmp_path / "s.ini"
    _stored(path, _due_job("j1"))
    spawned: list = []
    a = _manager(path, rc.SERVER, spawned)
    b = _manager(path, rc.SERVER, spawned)
    a.tick()
    b.tick()
    assert spawned == [(rc.SERVER, "News")], "one of the two"
    jb = next(j for j in b.jobs if j["id"] == "j1")
    assert jb["status"] == "recording" and jb["_elsewhere"]["who"] == rc.SERVER
    # Stopped where it records: the other shows it done, records nothing.
    a.cancel("j1")
    b.tick()
    assert jb["status"] == "done" and "_elsewhere" not in jb and len(spawned) == 1
    a.shutdown()
    b.shutdown()


def test_the_jobs_list_is_one_for_both(app, tmp_path):
    """A job one recorder schedules, the other knows at its next look; one
    cancelled in one is cancelled in the other - and its claim says so, so
    the other never takes it."""
    path = tmp_path / "s.ini"
    spawned: list = []
    window = _manager(path, rc.WINDOW, spawned)
    server = _manager(path, rc.SERVER, spawned)
    now = time.time()
    later = window.add_job("http://a.example.com/live/u/p/1.ts", "Later", now + H, now + 2 * H,
                           extra={"source": "p1"})
    server.tick()
    assert [j["title"] for j in server.jobs] == ["Later"]
    window.update_job_times(later["id"], now + 2 * H, now + 3 * H)
    server.tick()
    assert server.jobs[0]["start"] == now + 2 * H, "the newer edit"
    window.cancel(later["id"])
    server.tick()
    assert server.jobs[0]["status"] == "cancelled"
    assert server.claims.read(later["id"]).state == rc.CANCELLED
    soon = server.add_job("http://a.example.com/live/u/p/2.ts", "Soon", now + H, now + 2 * H,
                          extra={"source": "p1"})
    window.tick()
    assert {j["id"] for j in window.jobs if j["status"] == "scheduled"} == {soon["id"]}
    window.shutdown()
    server.shutdown()


def test_a_stuck_other_recorder_never_freezes_the_window(app, tmp_path):
    """The server keeps the jobs' list locked (suspended, a slow network
    disk): the window's save and tick wait a moment at most, the save is
    done at a later tick once the list is free - both recorders' jobs on it,
    each once - and nothing waits on it at close."""
    path = tmp_path / "s.ini"
    spawned: list = []
    window = _manager(path, rc.WINDOW, spawned)
    server = _manager(path, rc.SERVER, spawned)
    now = time.time()
    theirs = server.add_job("http://a.example.com/live/u/p/2.ts", "Theirs", now + H, now + 2 * H,
                            extra={"source": "p1"})

    def stored() -> list:
        raw = QSettings(str(path), QSettings.Format.IniFormat).value("recording_jobs") or "[]"
        return sorted(j["title"] for j in json.loads(raw))

    stuck = rc.Claims(window.claims.folder, rc.SERVER)      # the other process's lock
    with stuck.jobs_lock():
        assert stuck._jobs_fd is not None
        t0 = time.monotonic()
        mine = window.add_job("http://a.example.com/live/u/p/1.ts", "Mine", now + H, now + 2 * H,
                              extra={"source": "p1"})
        window.tick()
        window.tick()
        assert time.monotonic() - t0 < 1.5, "a moment at most, never the other's patience"
        assert window._save_due and stored() == ["Theirs"], "not written past the other's lock"
    window.tick()                       # the list free: saved now, merged with theirs
    assert not window._save_due and stored() == ["Mine", "Theirs"]
    assert {j["id"] for j in window.jobs if j["status"] == "scheduled"} == {mine["id"], theirs["id"]}
    server.tick()
    assert sorted(j["title"] for j in server.jobs) == ["Mine", "Theirs"]
    window.shutdown()
    server.shutdown()


_HOLDER = r"""
import sys, time
sys.path.insert(0, sys.argv[1])
from dopeiptv.core import rec_claims as rc
c = rc.Claims(sys.argv[2], "server")
print(c.take(sys.argv[3], {"title": "News", "start": time.time() - 1})[0], flush=True)
c.write(sys.argv[3], rc.RECORDING, {"title": "News"})
time.sleep(120)
"""


@pytest.mark.skipif(os.name != "posix", reason="SIGKILL")
def test_a_crashed_recorder_s_job_is_taken_over(app, tmp_path):
    path = tmp_path / "s.ini"
    _stored(path, _due_job("j1"))
    folder = rc.folder_for(QSettings(str(path), QSettings.Format.IniFormat))
    proc = subprocess.Popen([sys.executable, "-c", _HOLDER, str(ROOT), folder, "j1"],
                            stdout=subprocess.PIPE, text=True)
    try:
        assert proc.stdout.readline().strip() == rc.TAKEN
        spawned: list = []
        window = _manager(path, rc.WINDOW, spawned)
        window.tick()
        job = next(j for j in window.jobs if j["id"] == "j1")
        assert not spawned and job["status"] == "recording" and job["_elsewhere"]
        proc.send_signal(signal.SIGKILL)
        proc.wait(10)
        window.tick()                   # it no longer runs: free again
        window.tick()                   # due: taken here, the rest recorded
        assert spawned == [(rc.WINDOW, "News")] and window.claims.mine("j1")
        window.shutdown()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


_CUT_OFF = r"""
import sys, time
sys.path.insert(0, sys.argv[1])
from dopeiptv.core import rec_claims as rc
c = rc.Claims(sys.argv[2], sys.argv[4])
now = time.time()
info = {"title": "News", "channel": "One", "source": "p1", "stream_key": "1",
        "start": now - 600, "stop": now + float(sys.argv[5]), "path": "/rec/News 2100.ts",
        "folder": "Series/News", "rule": "r1"}
if len(sys.argv) > 6:
    info.update(title="Secret film", private=True)
print(c.take(sys.argv[3], info)[0], flush=True)
c.write(sys.argv[3], rc.RECORDING, info)
print("recording", flush=True)
time.sleep(120)
"""


def _cut_off(folder: str, jid: str, who: str = rc.SERVER, stop_in: float = H, kill: bool = True,
             private: bool = False):
    """A recorder that was recording job *jid* - off the list by then - and
    ended without a word (killed), or still runs."""
    proc = subprocess.Popen([sys.executable, "-c", _CUT_OFF, str(ROOT), folder, jid, who,
                             str(stop_in)] + (["private"] if private else []),
                            stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == rc.TAKEN
    assert proc.stdout.readline().strip() == "recording"
    if kill:
        proc.send_signal(signal.SIGKILL)
        proc.wait(10)
    return proc


@pytest.mark.skipif(os.name != "posix", reason="SIGKILL")
def test_a_recording_of_what_played_privately_is_not_gone_on_with(app, tmp_path, caplog):
    """Its claim says private: the window that made it named it to nobody.
    A recorder that starts after the crash - private viewing over by then -
    would put it on the list by its title, log it and show it on the
    server's page and to paired devices. As a closing window never hands
    such a recording to the server (core/rec_close.carriable), it is left."""
    path = tmp_path / "s.ini"
    _stored(path)
    folder = rc.folder_for(QSettings(str(path), QSettings.Format.IniFormat))
    _cut_off(folder, "p1", who=rc.WINDOW, private=True)
    spawned: list = []
    with caplog.at_level("DEBUG"):
        server = _manager(path, rc.SERVER, spawned)
    try:
        assert not [j for j in server.jobs if j["id"] == "p1" and not j.get("_elsewhere")]
        assert not [j for j in server.jobs if j.get("status") == "scheduled"]
        assert "Secret film" not in caplog.text
        server.tick()
        assert not spawned and not server.claims.mine("p1")
    finally:
        server.shutdown()


@pytest.mark.skipif(os.name != "posix", reason="SIGKILL")
def test_a_recorder_that_starts_goes_on_with_what_a_crashed_one_was_recording(app, tmp_path):
    """The job is off the list once it records: after a crash and a new
    start of the only recorder nobody knew of it, and the rest of the
    programme was lost."""
    path = tmp_path / "s.ini"
    _stored(path)
    folder = rc.folder_for(QSettings(str(path), QSettings.Format.IniFormat))
    _cut_off(folder, "j1")
    _cut_off(folder, "over", stop_in=-5)                # ended meanwhile: nothing
    _cut_off(folder, "nearly", stop_in=20)
    live = _cut_off(folder, "held", kill=False)         # another recorder's, running
    try:
        spawned: list = []
        server = _manager(path, rc.SERVER, spawned)
        server.address_for = lambda j: (lambda: "http://a.example.com/live/u/p/1.ts")
        mine = [j for j in server.jobs if not j.get("_elsewhere")]
        assert [j["id"] for j in mine] == ["j1"] and mine[0]["status"] == "scheduled"
        job = mine[0]
        assert job["title"] == "News" and job["source"] == "p1" and not job["url"]
        assert job[RecordingManager.CARRY]["part"] == "News 2100.ts"
        # Where the job would have written, and the series rule it is of.
        assert job["folder"] == "Series/News" and job["rule"] == "r1"
        left_off = server.resumes_at(job)
        assert left_off is not None and abs(left_off - time.time()) < 60, "where it left off"
        held = next(j for j in server.jobs if j["id"] == "held")
        assert held["_elsewhere"] and held["status"] == "recording"
        server.tick()                   # due: claimed, its address asked
        assert server.claims.mine("j1")
        end = time.monotonic() + 10
        while not spawned and time.monotonic() < end:
            app.processEvents()
            time.sleep(0.02)
        assert spawned == [(rc.SERVER, "News")]
        # Its description says what happened - not that a window closed.
        server.tick()
        from dopeiptv.i18n import tr
        said = server.read_info(job["path"])["description"]
        assert "News 2100.ts" in said
        assert said.startswith(tr("rec_crash_note", time="X", part="Y").split("X")[0])
        assert said != tr("rec_carry_note", time="X", part="Y") and "unexpectedly" in said
        # Another recorder starting now: it is this one's, never twice.
        window = _manager(path, rc.WINDOW, spawned)
        theirs = next(j for j in window.jobs if j["id"] == "j1")
        assert theirs["_elsewhere"]["who"] == rc.SERVER
        window.tick()
        assert len(spawned) == 1
        window.shutdown()
        server.shutdown()
        # Ended as it should now: the next start finds nothing to go on with.
        again = _manager(path, rc.SERVER, spawned)
        assert not [j for j in again.jobs if j["id"] == "j1" and j["status"] == "scheduled"]
        again.shutdown()
    finally:
        live.kill()
        live.wait()


def test_the_window_shows_what_the_server_records_and_its_stop_reaches_it(app, tmp_path):
    path = tmp_path / "s.ini"
    _stored(path, _due_job("j1"))
    spawned: list = []
    server = _manager(path, rc.SERVER, spawned)
    server.tick()
    assert spawned == [(rc.SERVER, "News")]
    # The window opens later: the job is no longer in the list, its claim is.
    window = _manager(path, rc.WINDOW, spawned)
    job = next(j for j in window.jobs if j["id"] == "j1")
    assert job["status"] == "recording" and job["_elsewhere"]["who"] == rc.SERVER
    assert job["title"] == "News" and job["channel"] == "One"
    window.tick()
    assert len(spawned) == 1 and window.active_count() == 1
    from dopeiptv.ui.mw_recording import rec_where
    from dopeiptv.i18n import tr
    assert rec_where(job) == tr("rec_by_server")
    window.cancel("j1")                 # Stop recording, in the window
    server.tick()
    assert server.jobs[0]["status"] == "done"
    window.tick()
    assert job["status"] == "done" and window.active_count() == 0 and len(spawned) == 1
    window.shutdown()
    server.shutdown()


def test_while_a_window_runs_the_server_leaves_it_what_comes_due(app, tmp_path):
    path = tmp_path / "s.ini"
    spawned: list = []
    window = _manager(path, rc.WINDOW, spawned)
    server = _manager(path, rc.SERVER, spawned)
    server.defer = lambda: server.claims.present(rc.WINDOW)
    _stored(path, _due_job("j1"))
    window.claims.touch_jobs()
    server.tick()
    assert not spawned and server.claims.read("j1") is None, "not even claimed"
    window.tick()
    assert spawned == [(rc.WINDOW, "News")]
    server.tick()
    assert next(j for j in server.jobs if j["id"] == "j1")["_elsewhere"]["who"] == rc.WINDOW
    # The window closes: what it recorded ends there, as before; what comes
    # due after, the server records.
    window.shutdown()
    _stored(path, _due_job("j2", "Later"))
    server.claims.touch_jobs()
    server.tick()
    assert spawned[-1] == (rc.SERVER, "Later")
    server.shutdown()


def test_without_its_claims_the_window_records_as_before_and_the_server_not(app, tmp_path):
    path = tmp_path / "s.ini"
    (tmp_path / rc.FOLDER).write_text("not a folder")
    _stored(path, _due_job("j1"))
    spawned: list = []
    window = _manager(path, rc.WINDOW, spawned)
    window.tick()
    assert spawned == [(rc.WINDOW, "News")], "a recording that works today still does"
    _stored(path, _due_job("j2", "Later"))
    server = _manager(path, rc.SERVER, spawned)
    server.tick()
    assert spawned == [(rc.WINDOW, "News")], "it cannot know what the window records"
    window.shutdown()
    server.shutdown()


def test_the_window_counts_and_says_what_the_server_records(app, tmp_path):
    """A recording the server makes over a connection of its own is one of
    the account's for the window's questions; its row says who records it,
    and offers no Record anyway of the window's."""
    from dopeiptv.i18n import tr
    from dopeiptv.ui.mw_connections import _ConnectionsMixin
    from dopeiptv.ui.mw_recording import _RecordingMixin

    class W(_ConnectionsMixin):
        player = None
        _multiview_win = None
        _failover_source = None
        _playing_src = None
        playlist_store = SimpleNamespace(active_id="p1", playlists=lambda: [PL])
        cast = SimpleNamespace(active=None)

        def __init__(self, jobs):
            self.rec = SimpleNamespace(jobs=jobs)
    own = {"id": "a", "title": "News", "status": "recording", "source": "p1", "url": "",
           "start": time.time(), "stop": None,
           "_elsewhere": {"who": rc.SERVER, "state": rc.RECORDING, "own": True}}
    ride = dict(own, id="b", _elsewhere={"who": rc.SERVER, "state": rc.RECORDING, "own": False})
    held = dict(own, id="c", status="scheduled", _held=True,
                _elsewhere={"who": rc.WINDOW, "state": rc.HELD, "own": False})
    uses = W([own, ride, held])._conn_uses()
    assert [(u.kind, u.source) for u in uses] == [("recording", "p1")]
    item = _RecordingMixin._job_item(None, own)
    assert tr("rec_by_server") in item["name"] and item["_elsewhere"]
    item = _RecordingMixin._job_item(None, held)
    assert not item["_held"] and tr("rec_waiting_room") not in item["name"]
    assert tr("rec_by_other_app") in item["name"]


# -- series rules from the guide on disk -----------------------------------------------------

def _guide(tmp_path: Path, start: float) -> None:
    def t(x: float) -> str:
        return time.strftime("%Y%m%d%H%M%S +0000", time.gmtime(x))
    xml = ('<?xml version="1.0" encoding="UTF-8"?><tv>'
           '<channel id="one.tv"><display-name>One</display-name></channel>'
           f'<programme start="{t(start)}" stop="{t(start + 1800)}" channel="one.tv">'
           '<title>The Show</title></programme>'
           f'<programme start="{t(start + 1800)}" stop="{t(start + 3600)}" channel="one.tv">'
           '<title>Something else</title></programme></tv>')
    (tmp_path / "epg_p1.xml").write_text(xml, encoding="utf-8")


def test_series_rules_are_planned_from_the_guide_on_disk(served, monkeypatch):
    from dopeiptv.core import series_rules
    from dopeiptv.providers.epg import XmltvGuide
    monkeypatch.setattr(XmltvGuide, "PARSE_ELSEWHERE", False)
    start = (time.time() // 60 + 120) * 60
    _guide(served.tmp, start)
    s = served.settings
    s.setValue(series_rules.PAD_BEFORE_KEY, 2)
    s.setValue(series_rules.PAD_AFTER_KEY, 5)
    store = series_rules.SeriesRuleStore(s, "p1")
    store.add(series_rules.make_rule("The Show", channel={
        "stream_id": 1, "name": "One", "epg_channel_id": "one.tv"}))
    store.add(series_rules.make_rule("Something", series_rules.WORD,
                                     action=series_rules.REMIND))
    s.sync()
    served.rec.plan_soon()
    assert spin(lambda: any(j.get("rule") for j in served.mgr.jobs), 20)
    [job] = [j for j in served.mgr.jobs if j.get("rule")]
    assert job["title"] == "The Show" and job["stream_key"] == "1" and job["source"] == "p1"
    assert job["start"] == start - 120 and job["stop"] == start + 1800 + 300
    assert job["url"].endswith("/live/u/p/1.ts") and job["status"] == "scheduled"
    assert job["channel"] == "One"
    # Done again: nothing twice; a reminder rule sets nothing here.
    served.rec.plan_soon()
    spin(lambda: not served.rec._planning, 10)
    spin(timeout=0.5)
    assert len([j for j in served.mgr.jobs if j.get("rule")]) == 1
    page = served.srv.status("http://127.0.0.1")["recordings"]
    assert [j["title"] for j in page["next"]] == ["The Show"]


def test_no_series_planning_while_a_window_runs(served, monkeypatch):
    from dopeiptv.core import series_rules
    from dopeiptv.providers.epg import XmltvGuide
    monkeypatch.setattr(XmltvGuide, "PARSE_ELSEWHERE", False)
    _guide(served.tmp, (time.time() // 60 + 120) * 60)
    series_rules.SeriesRuleStore(served.settings, "p1").add(series_rules.make_rule(
        "The Show", channel={"stream_id": 1, "name": "One", "epg_channel_id": "one.tv"}))
    served.settings.sync()
    window = rc.Claims(served.claims.folder, rc.WINDOW)
    window.hold_presence()
    served.rec.plan_soon()
    spin(timeout=1.0)
    assert not served.rec._planning and not served.mgr.jobs
    window.drop_presence()


# -- a real --server ---------------------------------------------------------------------------

_RUN = r"""
import json, os, signal, sys, threading, time
sys.path.insert(0, sys.argv[1])
claims_dir, job_id = sys.argv[2], sys.argv[3]
# Imported here, before the watcher's thread starts: a first import of
# importlib on two threads at once can leave a half-made copy of the import
# machinery on Python 3.12.3 (NameError: name 'sys' in every later import).
import importlib.util  # noqa: F401
from dopeiptv.core import rec_claims as rc

def watch():
    c = rc.Claims(claims_dir, rc.WINDOW)
    end = time.monotonic() + 40
    state = None
    while time.monotonic() < end:
        got = c.read(job_id)
        state = got.state if got else None
        if state in rc.FINAL:
            break
        time.sleep(0.2)
    if got is not None and state == "failed":
        sys.stdout.write("REASON %s\n" % got.info.get("error"))
    bad = [m for m in ("PyQt6.QtWidgets", "PyQt6.QtGui", "mpv") if m in sys.modules]
    sys.stdout.write("STATE %s LOADED %r\n" % (state, bad))
    sys.stdout.flush()
    os.kill(os.getpid(), signal.SIGTERM)

from dopeiptv.launcher import main
from dopeiptv import headless  # noqa: F401
from PyQt6.QtCore import QSettings
# The recording's time is set here, with the app's modules in: a computer busy
# with the whole suite took longer to start than the recording was to last,
# and there was nothing left to record.
s = QSettings(sys.argv[4], QSettings.Format.IniFormat)
jobs = json.loads(s.value("recording_jobs"))
jobs[0].update(start=time.time() - 1, stop=time.time() + 8)
s.setValue("recording_jobs", json.dumps(jobs))
s.sync()
del s
threading.Thread(target=watch, daemon=True).start()
sys.argv = ["dopeiptv", "--server", "--port", "0", "--no-discovery"]
sys.exit(main())
"""


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM")
def test_dopeiptv_server_records_with_no_window_and_no_widget(tmp_path, provider):
    env = dict(os.environ, HOME=str(tmp_path), XDG_CONFIG_HOME=str(tmp_path / "config"),
               XDG_CACHE_HOME=str(tmp_path / "cache"), XDG_DATA_HOME=str(tmp_path / "data"),
               DOPEIPTV_LOG="info", QT_QPA_PLATFORM="offscreen")
    env.pop("DOPEIPTV_LOG_FILE", None)
    conf = tmp_path / "config" / "dopeiptv" / "dopeiptv.conf"
    conf.parent.mkdir(parents=True)
    s = QSettings(str(conf), QSettings.Format.IniFormat)
    now = time.time()
    job = {"id": "abc123", "url": f"{provider.base}/live/u/p/1.ts", "title": "Night news",
           "start": now - 1, "stop": now + 6, "status": "scheduled", "folder": "",
           "source": "p1", "source_kind": "xtream", "stream_key": "1", "channel": "One",
           "stream_icon": "", "path": "", "error": ""}
    s.setValue("playlists", json.dumps([dict(PL, server=provider.base)]))
    s.setValue("active_playlist", "p1")
    s.setValue("recordings_dir", str(tmp_path / "rec"))
    s.setValue("recording_jobs", json.dumps([job]))
    s.sync()
    claims_dir = str(conf.parent / rc.FOLDER)
    r = subprocess.run([sys.executable, "-c", _RUN, str(ROOT), claims_dir, job["id"],
                        str(conf)],
                       cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=90)
    assert "STATE done LOADED []" in r.stdout, r.stdout + r.stderr
    assert r.returncode == 0, r.stderr
    files = [f for f in (tmp_path / "rec").iterdir() if f.suffix == ".ts"]
    assert len(files) == 1 and files[0].name.startswith("Night news")
    assert files[0].stat().st_size > 188 * 100
    with files[0].open("rb") as stream:
        assert stream.read(len(TS_START)) == TS_START
    assert provider.connections == {"/live/u/p/1.ts": 1}
    assert "server: recording what is scheduled" in r.stderr
    assert re.search(r"record: Night news - read into the server's buffer", r.stderr)
    s.sync()
    assert "abc123" not in (s.value("recording_jobs") or "")


# -- the API's recordings, jobs and rules (services/server_rec.py) --------------------------

def test_the_api_s_work_runs_on_the_recorder_s_thread(served):
    """ServerRecorder.call: a function from the API's threads run on the
    main thread with the recorder, its answer - or what it raised - handed
    back; without a recorder, HeadlessHost.rec_call says so."""
    import threading

    from PyQt6.QtCore import QThread

    from dopeiptv.headless import HeadlessHost
    seen: dict = {}

    def work(ctx):
        seen["main"] = QThread.currentThread() is served.rec.thread()
        seen["who"] = ctx.who
        assert ctx.rules("p1").rules() == []
        now = time.time()
        return ctx.rec.add_job("http://x.invalid/1.ts", "Later", now + 3600, now + 7200,
                               extra={"source": "p1"})

    def bad(_ctx):
        raise ValueError("said back")

    out: dict = {}

    def run():
        out["job"] = served.rec.call(work)
        try:
            served.rec.call(bad)
        except ValueError as e:
            out["error"] = str(e)
    t = threading.Thread(target=run)
    t.start()
    assert spin(lambda: not t.is_alive(), 10)
    assert seen == {"main": True, "who": rc.SERVER}
    assert out["job"]["title"] == "Later" and out["job"] in served.mgr.jobs
    assert out["error"] == "said back"
    host = HeadlessHost(served.settings)
    with pytest.raises(LookupError):
        host.rec_call(work)


def test_a_call_that_timed_out_is_never_run_later(served, monkeypatch):
    """The API answered 503 when the main thread did not take its call in
    time: the call is given up under its lock and never run when the main
    thread comes to it - a job added after all would be a second recording."""
    import threading
    monkeypatch.setattr(served.rec, "CALL_S", 0.2)
    ran: list = []
    out: dict = {}

    def run():
        try:
            served.rec.call(lambda ctx: ran.append(1))
        except TimeoutError:
            out["timeout"] = True
    t = threading.Thread(target=run)
    t.start()
    t.join(5)                           # the main thread turned no event meanwhile
    assert out == {"timeout": True}
    spin(timeout=0.5)                   # now it comes to it
    assert ran == [], "a call given up is never run"


def test_the_window_bridge_never_does_what_was_reported_failed(app, monkeypatch):
    """ui/mw_remote._Bridge (the remote API, the phone remote, the home
    server): what the window's thread did not take in time was answered as
    failed - it is never done after all; one it took is."""
    import threading

    from PyQt6.QtCore import QCoreApplication

    from dopeiptv.ui import mw_remote
    monkeypatch.setattr(mw_remote, "_WAIT_S", 0.2)
    done: list = []
    bridge = mw_remote._Bridge(lambda action, params: done.append(action))
    t = threading.Thread(target=lambda: pytest.raises(TimeoutError, bridge.call, "play", {}))
    t.start()
    t.join(5)
    for _ in range(20):
        QCoreApplication.processEvents()
    assert done == [], done
    t = threading.Thread(target=bridge.call, args=("stop", {}))
    t.start()
    while t.is_alive():
        QCoreApplication.processEvents()
    assert done == ["stop"]


def test_x3_a_recording_whose_connection_gave_up_holds_no_connection(tmp_path):
    """A buffer session a recording keeps whose provider's connection gave
    up is no connection: never counted for the restream, so a device is
    not told every tuner is in use until the job ends (and the reopen a
    device's ask makes, W2, runs)."""
    class Ingest:
        def __init__(self, url, store):
            self.state, self.connections = "streaming", 1

        def start(self):
            pass

        def stop(self, wait=0.0):
            self.state = "stopped"

    pool = DvrPool(tmp_path, 60.0, 10 ** 9, ingest_factory=Ingest, min_free=0)
    try:
        s = pool.acquire("http://p.invalid/live/u/p/1.ts", "srv:p1:1", "rec:7", source="p1")
        me = SimpleNamespace(rec=SimpleNamespace(jobs=[]), _pool=lambda: pool,
                             server=SimpleNamespace(account_sources=lambda pid: {pid}),
                             _ends_with=lambda v, s: False)
        assert ServerRecorder.connections(me, "p1") == (1, [s.url])
        s.ingest.state = "failed"
        assert ServerRecorder.connections(me, "p1") == (0, [])
    finally:
        pool.close_all(wait=2.0)


def test_aliases_count_pending_recordings_and_held_connections(served, monkeypatch):
    rec, srv = served.rec, served.srv
    sources = [PL, dict(PL, id="copy"), dict(PL, id="other", username="two")]
    monkeypatch.setattr(served.host, "sources", lambda: sources)
    srv.config.sources = {p["id"]: [] for p in sources}
    job = {"source": "copy", "status": "scheduled", "url": "http://x.invalid/live"}
    pending = dict(job, source="p1", _opening=True)
    monkeypatch.setattr(rec.rec, "jobs", [pending, job])
    assert rec._may_open(job) == RecordingManager.HOLD and "_opening" not in job
    pending["source"] = "other"
    assert rec._may_open(job) == RecordingManager.OPEN
    job.pop("_opening")
    held = srv.restream.hold_direct("p1", "phone", "tv", "device", if_room=True)
    try:
        assert rec._may_open(job) == RecordingManager.HOLD
    finally:
        srv.restream.let_go_of(held)

    def failed(source):
        raise TimeoutError

    monkeypatch.setattr(rec, "connections", failed)
    assert rec._may_open(job) == RecordingManager.HOLD and "_opening" not in job
    assert rec._may_open(dict(job, url="/files/mine.ts")) == RecordingManager.OPEN


def test_server_releases_an_empty_recording_reservation_when_the_buffer_fails(served, monkeypatch):
    rec = served.rec
    job = {"source": "p1", "id": "test", "url": "http://x.invalid/live/u/p/1.ts",
           "title": "Seven", "stream_key": "1"}
    reserved = served.tmp / "title.ts"

    def reserve(*args):
        reserved.touch(exist_ok=False)
        return str(reserved)

    def fail(*args, **kwargs):
        assert reserved.exists()
        raise OSError("buffer unavailable")

    monkeypatch.setattr(rec.rec, "reserve_path", reserve)
    monkeypatch.setattr(served.pool, "acquire", fail)
    with pytest.raises(OSError):
        rec._open_shared(job)
    assert not reserved.exists()
    buffer = SimpleNamespace(streaming=True, span=lambda: (), record=fail)
    monkeypatch.setattr(served.srv.restream, "session_of", lambda pid, sid: buffer)
    assert not rec._ride(job, "p1", "1")
    assert not reserved.exists()
