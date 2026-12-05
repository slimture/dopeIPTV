#!/usr/bin/env python3
"""Tests for a one-time pair code's package (sync_pair.py, and its routes in
donate.py): kept in memory alone, bound to its credential, given once, gone
after its time - and the limits that come with anyone being able to hand
one over.

Plain Python: ``python3 donate/test_sync_pair.py`` runs them all (pytest
finds them too). The service on 127.0.0.1 for the HTTP part; a statistics
folder of its own, which stays empty.
"""

from __future__ import annotations

import base64
import os
import secrets
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import sync_pair  # noqa: E402
from test_sync import _call, _service  # noqa: E402

SLOT = "cd" * 32
AUTH = "ef" * 32


def _blob(n: int = 61) -> str:
    return base64.b64encode(secrets.token_bytes(n)).decode()


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


# -- the packages ------------------------------------------------------------------------

def test_a_package_is_given_once_and_only_to_its_credential():
    pairs = sync_pair.Pairs(Clock())
    blob = _blob()
    assert pairs.put(SLOT, AUTH, blob) == (201, {"ttl": sync_pair.TTL})
    assert pairs.put(SLOT, AUTH, _blob()) == (409, {"error": "taken"})
    assert pairs.state(SLOT, AUTH) == "waiting"
    # Another credential sees nothing - as if the slot were not kept.
    other = "01" * 32
    assert pairs.take(SLOT, other) is None and pairs.state(SLOT, other) is None
    assert pairs.delete(SLOT, other) is False
    assert pairs.take(SLOT, AUTH) == base64.b64decode(blob)
    assert pairs.take(SLOT, AUTH) is None
    assert pairs.state(SLOT, AUTH) == "taken"
    assert pairs.delete(SLOT, AUTH) is True and pairs.state(SLOT, AUTH) is None


def test_a_package_goes_after_its_time_taken_or_not():
    clock = Clock()
    pairs = sync_pair.Pairs(clock)
    pairs.put(SLOT, AUTH, _blob())
    pairs.put("12" * 32, AUTH, _blob())
    pairs.take("12" * 32, AUTH)
    clock.t += sync_pair.TTL - 1
    assert pairs.count() == 2
    clock.t += 1
    assert pairs.count() == 0
    assert pairs.take(SLOT, AUTH) is None and pairs.state("12" * 32, AUTH) is None
    # The slot is free again: the same code could be handed over anew.
    assert pairs.put(SLOT, AUTH, _blob())[0] == 201


def test_a_package_that_ran_out_is_let_go_with_no_request_at_all():
    clock = Clock()
    pairs = sync_pair.Pairs(clock)
    pairs.put(SLOT, AUTH, _blob())
    clock.t += sync_pair.TTL - 1
    assert pairs.sweep() == 1
    clock.t += 1
    # Nothing asked of it: the minute's sweep alone lets the bytes go.
    assert pairs.sweep() == 0 and pairs._kept == {}


def test_the_services_minute_sweeps_the_pair_codes():
    import donate
    src = open(os.path.join(HERE, "donate.py"), encoding="utf-8").read()
    loop = src[src.index("def _forget_loop"):src.index("def ", src.index("def _forget_loop") + 5)]
    assert "sync_pair.PAIRS.sweep()" in loop
    assert donate.FORGET_EVERY <= 60


def test_what_is_not_a_package_is_refused():
    pairs = sync_pair.Pairs(Clock())
    for bad in (None, 5, "", "not base64!", _blob(sync_pair.MIN_BLOB - 1),
                _blob(sync_pair.MAX_BLOB + 1), base64.b64encode(b"x" * 61).decode() + "\n"):
        assert pairs.put(SLOT, AUTH, bad) == (400, {"error": "blob"}), bad
    assert pairs.count() == 0


def test_no_more_than_so_many_at_once():
    pairs = sync_pair.Pairs(Clock(), most=3)
    for i in range(3):
        assert pairs.put(f"{i:064x}", AUTH, _blob())[0] == 201
    assert pairs.put("ff" * 32, AUTH, _blob()) == (503, {"error": "full"})


# -- the routes in donate.py ----------------------------------------------------------------

def test_the_routes_keep_nothing_on_disk_and_answer_only_the_credential():
    srv, _key, stats, donate = _service()
    try:
        donate_pairs = sync_pair.PAIRS
        path = "/sync/pair/" + SLOT
        auth = {"X-Sync-Auth": AUTH}
        blob = _blob()
        assert _call(srv, "PUT", path, None, {"blob": blob}, headers=auth) == (201, {"ttl": 600})
        assert _call(srv, "PUT", path, None, {"blob": blob}, headers=auth)[0] == 409
        assert _call(srv, "GET", path + "/state", headers=auth) == (200, {"state": "waiting"})
        # No credential, another one, another slot, a path that is not one.
        assert _call(srv, "GET", path)[0] == 400
        assert _call(srv, "GET", path, headers={"X-Sync-Auth": "01" * 32})[0] == 404
        assert _call(srv, "GET", "/sync/pair/xyz", headers=auth)[0] == 404
        assert _call(srv, "GET", path + "/other", headers=auth)[0] == 404
        assert _call(srv, "PUT", path + "/state", None, {"blob": blob}, headers=auth)[0] == 404
        assert _call(srv, "POST", path, None, {"blob": blob}, headers=auth)[0] == 404
        assert _call(srv, "GET", path, headers=auth) == (200, {"blob": blob})
        assert _call(srv, "GET", path, headers=auth)[0] == 404
        assert _call(srv, "GET", path + "/state", headers=auth) == (200, {"state": "taken"})
        assert _call(srv, "DELETE", path, headers=auth) == (200, {"deleted": True})
        assert _call(srv, "GET", path + "/state", headers=auth)[0] == 404
        assert _call(srv, "PUT", path, None, {"blob": "x"}, headers=auth)[0] == 400
        assert _call(srv, "PUT", path, None, None, headers=auth)[0] == 400
        assert _call(srv, "PUT", path, None, None,
                     headers={**auth, "Content-Length": str(sync_pair.MAX_BODY + 1)})[0] == 413
        # The settings sync's own slots are not these.
        assert _call(srv, "GET", "/sync/" + SLOT)[0] == 404
        # Nothing written anywhere in the service's folder.
        written = [os.path.join(d, f) for d, _s, fs in os.walk(stats) for f in fs]
        assert written == [], written
        assert donate_pairs.count() == 0
    finally:
        srv.shutdown()
        srv.server_close()


def test_an_address_is_slowed_down_and_hands_over_only_so_many():
    srv, _key, _stats, donate = _service()
    try:
        auth = {"X-Sync-Auth": AUTH}
        ip = "203.0.113.21"
        codes = [_call(srv, "GET", "/sync/pair/" + SLOT + "/state", headers=auth, ip=ip)[0]
                 for _ in range(donate.PAIR_PER_WINDOW + 1)]
        assert codes[:-1] == [404] * donate.PAIR_PER_WINDOW and codes[-1] == 429
        ip = "203.0.113.22"
        made = [_call(srv, "PUT", f"/sync/pair/{i:064x}", None, {"blob": _blob()},
                      headers=auth, ip=ip)[0] for i in range(donate.PAIR_NEW_PER_DAY + 1)]
        assert made[:-1] == [201] * donate.PAIR_NEW_PER_DAY and made[-1] == 429
        # Another address is not held back by them.
        assert _call(srv, "GET", "/sync/pair/" + SLOT + "/state", headers=auth,
                     ip="203.0.113.23")[0] == 404
    finally:
        sync_pair.PAIRS._kept.clear()
        srv.shutdown()
        srv.server_close()


def test_a_modified_build_is_turned_down():
    srv, _key, _stats, _donate = _service()
    try:
        status, _body = _call(srv, "GET", "/sync/pair/" + SLOT,
                              headers={"X-Sync-Auth": AUTH, "X-dopeIPTV-Build": "modified"})
        assert status == 403
    finally:
        srv.shutdown()
        srv.server_close()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
