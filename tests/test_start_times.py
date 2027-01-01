"""A slow change of channel says in the log whose time it took."""
from __future__ import annotations

import logging
import threading
import time
from types import SimpleNamespace

import pytest

from dopeiptv.core import dvr_ingest
from dopeiptv.core.start_times import StartTimes
from tests import test_server_sessions as base
from tests import test_session_bytes_once as once
from tests.test_server_api import _pair

numbered = once.numbered
_names_forgotten = base._names_forgotten


def _section(pid, body):
    return (b"\x47" + bytes((0x40 | pid >> 8, pid & 255, 0x10)) + b"\0" + body).ljust(188, b"\xff")


PAT = _section(0, b"\0\xb0\x0d\0\1\xc1\0\0" + b"\0\1\xe1\0" + b"crc!")
PMT = _section(256, b"\2\xb0\x12\0\1\xc1\0\0\xe1\1\xf0\0" + b"\x1b\xe1\1\xf0\0" + b"crc!")
PLAIN = b"\x47\x01\x01\x10" + b"\0" * 184
KEY = b"\x47\x41\x01\x30\x07\x40" + b"\0" * 182


def _session(**ingest):
    return SimpleNamespace(store=SimpleNamespace(run_bytes=5_000_000),
                           ingest=SimpleNamespace(**ingest))


def test_the_line_says_each_step():
    now = [100.3]
    t = StartTimes(100.0, _session(asked_at=100.01, answered_at=100.15, first_at=100.2),
                   clock=lambda: now[0])
    assert not t.sent(PAT + PMT + PLAIN * 5000)
    now[0] = 102.0
    assert not t.sent(PLAIN + KEY)
    now[0] = 103.4
    assert t.sent(PLAIN)
    line = t.line()
    assert line.startswith("provider asked 10 ms; answered 150 ms; first bytes 200 ms; "
                           "the device read 300 ms; first sent 300 ms; ")
    assert "a picture to start from 2000 ms, 0.9 MB in" in line
    assert "after 1 s 5.0 MB had come and 0.9 MB was sent" in line and "after 3 s" in line


def test_what_is_not_known_is_not_made_up():
    t = StartTimes(100.0, _session(), clock=lambda: 101.0)
    line = t.line()
    assert "provider asked -" in line and "first sent -" in line
    assert "no picture to start from seen" in line


def test_the_provider_s_steps_are_timed_in_order():
    done = threading.Event()

    class Store:
        def append(self, data):
            pass

    class Resp:
        status_code, headers = 200, {"Content-Type": "video/mp2t"}

        def raise_for_status(self):
            pass

        def iter_content(self, _n):
            for _ in range(3):
                yield PLAIN * 20
            done.wait(5)

        def close(self):
            done.set()
    i = dvr_ingest.Ingest("http://127.0.0.1:1/x", Store(), opener=lambda *a, **k: Resp(),
                          reconnects=False)
    i.start()
    try:
        assert dvr_ingest.wait_until(lambda: i.first_at, 3.0)
        assert i.asked_at <= i.answered_at <= i.first_at
    finally:
        i.stop(wait=2.0)


@pytest.mark.parametrize("private", [False, True])
def test_a_session_tells_its_start_once(numbered, tmp_path, caplog, private):
    home, api, _host, pool = base._start(tmp_path, numbered)
    try:
        token, _d = _pair(api, "watch")
        status, _h, s = base._open(api, token, {"source": "p1", "stream": "1",
                                                "private": private})
        if private and status == 409:
            pytest.skip("no memory out of a disk's reach here")
        assert status == 201, s
        path = f"/api/v1/sessions/{s['session']}/stream.ts?key={s['stream_key']}"
        with caplog.at_level(logging.INFO):
            once._numbers(api, path, 0.5)
            once._numbers(api, path, 0.5)
            time.sleep(0.3)
        lines = [r.getMessage() for r in caplog.records if "a channel's start" in r.getMessage()]
        assert len(lines) == (0 if private else 1), lines
        assert private or "first sent -" not in lines[0]
    finally:
        api.stop()
        home.stop()
        pool.close_all(wait=2.0)
