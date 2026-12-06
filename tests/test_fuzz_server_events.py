"""Fuzzing what the home server's event stream reads from outside
(tests/fuzz_util.py): ``Last-Event-ID`` as a reconnecting client sends it
(services/server_events.py ``last_id``), and the events dopeiptvctl prints
as the stream hands them (dopeiptv/ctl.py ``_show_event``) - each read
within its bounds, printed with no control character, never another
exception, a hang or a RecursionError."""
from __future__ import annotations

import io
import json
import random

from dopeiptv import ctl
from dopeiptv.services import server_events as se
from tests import fuzz_util as fz

EVENT = {"job": "a1", "title": "News", "channel": "One", "at": 1767225600, "in_use": 1,
         "device": {"id": "d_7f3a9c2e1b4d5a60", "name": "TV", "kind": "apple-tv"}}


def test_fuzz_last_event_id():
    def target(text: str) -> object:
        got = se.last_id(text)
        if got is not None:
            run, n = got
            assert (run, n) == (se.NO_RUN, 0) or (len(run) == 8 and 0 <= n < 10 ** 18)
        return got
    fz.fuzz("events-last-id", target, lambda rng: fz.mutate_text(rng, "0a1b2c3d-1842"),
            seeds=["0a1b2c3d-1842", "", "-1", "1" * 30, "0a1b2c3d-" + "9" * 18])


def test_fuzz_what_dopeiptvctl_prints_of_an_event():
    def target(data: bytes) -> object:
        text = data.decode("utf-8", "replace")
        out = io.StringIO()
        for as_json in (False, True):
            ctl._show_event(out, "1", "job.added\x1b[2J", text, as_json)
        shown = out.getvalue()
        assert not any(ord(c) < 32 and c != "\n" for c in shown), shown[:200]
        return shown

    def make(rng: random.Random) -> bytes:
        if rng.random() < 0.85:
            return fz.json_body(rng, EVENT)
        return fz.mutate_bytes(rng, json.dumps(EVENT).encode())
    fz.fuzz("dopeiptvctl-event-print", target, make, seeds=[json.dumps(EVENT).encode(), b"[]"])
