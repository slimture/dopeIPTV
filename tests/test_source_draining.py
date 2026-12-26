"""A previous channel or recording may still be waiting for HTTP headers."""
from __future__ import annotations

import socket
import threading
from contextlib import contextmanager, suppress
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QSettings, QTimer

from dopeiptv.core import dvr_ingest, dvr_session, net_bridge, net_route
from dopeiptv.core.dvr_pool import DvrPool
from dopeiptv.core.recording import Feed, RecordingManager
from dopeiptv.ui.source_release import capture
from tests.test_source_release import Player


@pytest.fixture
def provider():
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(5)
        yield server, f"http://127.0.0.1:{server.getsockname()[1]}/previous"


@contextmanager
def _unanswered(server):
    # Do not send headers. The reader has connected but has no response
    # object for stop() to close. Leaving the block releases the socket.
    conn, _ = server.accept()
    with conn:
        conn.settimeout(5)
        with conn.makefile("rb") as request:
            assert request.readline().startswith(b"GET /previous.")
            while (line := request.readline()) != b"\r\n":
                assert line
            yield conn


@pytest.fixture
def slow_to_end(monkeypatch):
    """A reader whose request cannot be cut off - a program that opens the
    stream itself: it stays until its provider lets go."""
    monkeypatch.setattr(dvr_ingest.Opening, "cut", lambda self: None)


def _waiting(player):
    guard = capture(player)
    assert guard and guard.begin()
    assert not guard.ready()
    return guard


def test_zap_evicts_empty_buffer_before_its_connection_closes(provider, tmp_path, monkeypatch, slow_to_end):
    monkeypatch.setattr(dvr_session, "LocalServer", lambda *_: SimpleNamespace(close=lambda: None))
    server, base = provider
    player = Player()
    pool = player._dvr_pool = DvrPool(tmp_path, 120, 10**8, min_free=0)
    old = player._dvr = pool.open(base + ".ts", "live:7", source="b")
    try:
        with _unanswered(server):
            player._end_dvr()
            assert not pool.sessions and old.ingest.alive
            guard = _waiting(player)
    finally:
        pool.close_all()
        old.ingest.join(5)
        old.join(5)
        pool._thread.join(5)
    assert not old.ingest.alive and not pool._thread.is_alive()
    assert guard.ready()


@pytest.fixture
def recorder(tmp_path, monkeypatch):
    # No event loop or scheduler is needed to cancel an existing recording.
    monkeypatch.setattr(QTimer, "start", lambda *_: None)
    rec = RecordingManager(QSettings(str(tmp_path / "rec.ini"), QSettings.Format.IniFormat))
    path = tmp_path / "previous.ts"
    path.write_bytes(b"\x47" * 188)     # it recorded something before
    job = {"id": "previous", "title": "", "source": "b", "status": "recording", "path": str(path)}
    rec.jobs.append(job)
    return rec, job


def test_cancelled_transport_stream_recording_still_has_a_reader(provider, recorder, slow_to_end):
    server, base = provider
    rec, job = recorder
    feed = job["_feed"] = Feed(SimpleNamespace(stdin=None), base + ".ts", None)
    feed.start()
    try:
        with _unanswered(server):
            rec.cancel(job["id"])
            assert job["status"] == "done" and "_feed" not in job and feed.ingest.alive
            guard = _waiting(Player())
    finally:
        feed.stop()
        feed._thread.join(5)
    assert not feed.alive and not feed.ingest.alive and guard.ready()


def test_a_request_without_an_answer_is_cut_off_at_once(provider, tmp_path, monkeypatch):
    """The provider sees the connection go though it never answered, and
    nothing is left to wait for."""
    monkeypatch.setattr(dvr_session, "LocalServer", lambda *_: SimpleNamespace(close=lambda: None))
    server, base = provider
    player = Player()
    pool = player._dvr_pool = DvrPool(tmp_path, 120, 10**8, min_free=0)
    old = player._dvr = pool.open(base + ".ts", "live:7", source="b")
    try:
        with _unanswered(server) as conn:
            player._end_dvr()
            assert conn.recv(1) == b"", "closed from here, within the socket's timeout"
            old.ingest.join(5)
            assert not old.ingest.alive
    finally:
        pool.close_all()
        old.join(5)
        pool._thread.join(5)


class _RecorderBridge(net_bridge.Bridge):
    def _accept(self):
        self.listener = threading.current_thread()
        self._sock.settimeout(0.2)  # close alone need not interrupt accept
        super()._accept()

    def _serve_slot(self, client):
        self.worker = threading.current_thread()
        super()._serve_slot(client)


def test_cancelled_hls_recording_still_has_an_upstream_on_another_bridge(provider, recorder):
    server, base = provider
    rec, job = recorder
    bridge = _RecorderBridge(net_route.INACTIVE, sealed=True)
    try:
        alias = bridge.alias(base + ".m3u8")
        with socket.create_connection(("127.0.0.1", bridge.port), timeout=5) as recorder_socket:
            recorder_socket.sendall(f"GET {alias} HTTP/1.1\r\n"
                                    f"Proxy-Authorization: Basic {bridge._login.decode()}\r\n\r\n".encode())
            job["proc"] = SimpleNamespace(poll=lambda: None if recorder_socket.fileno() >= 0 else 0,
                                          terminate=recorder_socket.close, wait=lambda *_: 0)
            with _unanswered(server):
                rec.cancel(job["id"])
                assert job["status"] == "done" and bridge.busy == 1
                guard = _waiting(Player())
    finally:
        with suppress(OSError):
            bridge._sock.shutdown(socket.SHUT_RDWR)
        bridge.close()
        bridge.listener.join(5)
        if hasattr(bridge, "worker"):
            bridge.worker.join(5)
    assert not bridge.listener.is_alive() and not bridge.worker.is_alive()
    assert not bridge.busy and guard.ready()
