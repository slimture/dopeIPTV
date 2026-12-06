#!/usr/bin/env python3
"""What everyone shares is not a few addresses' to take (a review's finding):
each service's budget for everyone together - a day's reports, Watch
together's rooms, sync's disk, the waiting list - has a share per network
too (asker.network: an IPv4 address's /24, an IPv6 one's /64), held in
memory for a day at the most.

- feedback: a network's reports keep their text up to NET_DAY_MOST a day,
  and the day's last quarter is for networks that have sent little; past
  either, an error or crash report is still counted, without its text;
- Watch together: fewer rooms per address, a share per network, and when
  every room is taken a new one takes the place of a room where only one
  member ever spoke;
- sync: a day's bytes per network, and a slot written once and never read
  back goes after UNREAD_DAYS;
- the waiting list: a day's sign-ups per network.

Plain Python: ``python3 donate/test_shared_budgets.py`` runs them all
(pytest finds them too). Everything in a temporary directory, the service
on 127.0.0.1.
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import secrets
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import feedback  # noqa: E402
import sync  # noqa: E402
import together  # noqa: E402

REPORT = {"X-Dopeiptv-Report": "1"}


def _service(extra: str = ""):
    root = tempfile.mkdtemp()
    stats = os.path.join(root, "stats")
    os.makedirs(stats)
    conf = os.path.join(root, "donate.conf")
    with open(conf, "w") as fh:
        fh.write(f"STATS_DIR={stats}\nLISTEN=127.0.0.1:0\n{extra}")
    os.environ["DONATE_CONFIG"] = conf
    os.environ["STATS_DIR"] = stats
    sys.modules.pop("donate", None)
    feedback._seen.clear()
    together.RELAY = together.Relay()
    import donate
    from http.server import ThreadingHTTPServer
    srv = ThreadingHTTPServer(("127.0.0.1", 0), donate.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return donate, srv, stats


def _call(srv, method: str, path: str, ip: str, body=None, headers: dict | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=30)
    h = {"X-Real-IP": ip}
    if isinstance(body, dict):
        body = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    conn.request(method, path, body=body, headers=h)
    r = conn.getresponse()
    raw = r.read()
    conn.close()
    try:
        return r.status, json.loads(raw or b"{}")
    except ValueError:
        return r.status, raw


def _rows(stats: str) -> list:
    with open(os.path.join(stats, "feedback.jsonl"), encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


# -- feedback ---------------------------------------------------------------------

def test_a_flood_from_one_network_leaves_the_day_to_everyone_else():
    # The review's proof: a hundred addresses of one /24, each the twenty
    # reports its window allows - then a real user's report.
    donate, srv, stats = _service()
    try:
        taken = 0
        for a in range(60):
            for i in range(donate.FEEDBACK_PER_WINDOW):
                s, b = _call(srv, "POST", "/feedback/report", f"198.51.100.{a}",
                             {"kind": "feedback", "version": "1.7.0", "os": "Linux",
                              "text": f"junk report {a}-{i} {secrets.token_hex(8)}"}, REPORT)
                taken += s == 200
        assert taken == feedback.NET_DAY_MOST
        s, b = _call(srv, "POST", "/feedback/report", "203.0.113.5",
                     {"kind": "error", "version": "1.7.0", "os": "Windows",
                      "text": "Traceback ...\nRuntimeError: a real user's crash"}, REPORT)
        assert s == 200 and b.get("ok")
        assert _rows(stats)[-1]["text"].endswith("a real user's crash")
        # Past its share the network's crash reports are still counted, without text.
        s, b = _call(srv, "POST", "/feedback/report", "198.51.100.200",
                     {"kind": "crash", "version": "1.7.0", "os": "Linux", "text": "Segfault in libmpv"}, REPORT)
        assert s == 200 and _rows(stats)[-1]["text"] == "" and _rows(stats)[-1]["counted"]
    finally:
        srv.shutdown()


def test_the_days_last_quarter_is_for_networks_that_have_sent_little():
    d = tempfile.mkdtemp()
    feedback._seen.clear()
    mem = feedback._memory(d, time.time())
    mem["kept"] = feedback.DAY_SHARED                 # many networks sent their share already
    body = {"kind": "feedback", "version": "1.7.0", "os": "Linux"}
    assert feedback.accept(d, {**body, "text": "from a busy network"}, today=feedback.NET_FEW + 1)[0] == 429
    assert feedback.accept(d, {**body, "text": "from a quiet one"}, today=1)[0] == 200
    s, _ = feedback.accept(d, {**body, "kind": "error", "text": "Traceback: busy"}, today=feedback.NET_FEW + 1)
    assert s == 200
    with open(os.path.join(d, "feedback.jsonl"), encoding="utf-8") as fh:
        rows = [json.loads(line) for line in fh]
    assert [r["text"] for r in rows] == ["from a quiet one", ""] and rows[-1]["counted"]
    # The whole day's texts taken: counted, never a text, until the next day.
    mem["kept"] = feedback.DAY_MOST
    feedback.accept(d, {**body, "kind": "error", "text": "Traceback: late"}, today=1)
    with open(os.path.join(d, "feedback.jsonl"), encoding="utf-8") as fh:
        assert json.loads(fh.readlines()[-1])["text"] == ""
    # And past ROWS_MOST rows a day nothing more is taken.
    mem["n"] = feedback.ROWS_MOST
    assert feedback.accept(d, {**body, "kind": "error", "text": "Traceback: later"}, today=1)[0] == 429


# -- Watch together ---------------------------------------------------------------

def _room() -> str:
    return secrets.token_hex(32)


def test_a_few_addresses_cannot_take_every_room():
    # The review's proof: twenty-five addresses of one /24, twenty rooms each.
    donate, srv, _stats = _service()
    try:
        made = 0
        for a in range(25):
            for _ in range(20):
                s, _b = _call(srv, "POST", f"/together/{_room()}", f"198.51.100.{a}", secrets.token_bytes(64),
                              {"X-Together-Member": secrets.token_hex(16), "X-Together-Auth": secrets.token_hex(32),
                               "Content-Type": "application/octet-stream"})
                made += s == 200
        assert made == together.ROOMS_PER_NET
        s, b = _call(srv, "GET", f"/together/{_room()}?after=0&wait=0", "203.0.113.5", None,
                     {"X-Together-Member": secrets.token_hex(16), "X-Together-Auth": secrets.token_hex(32)})
        assert s == 200 and "seq" in b
    finally:
        srv.shutdown()


def test_one_address_keeps_fewer_rooms_than_before():
    relay = together.Relay()
    assert together.ROOMS_PER_ADDR < 20 and together.ROOMS_PER_NET > together.ROOMS_PER_ADDR
    got = [relay.post(_room(), "a1" * 8, secrets.token_bytes(64), addr="192.0.2.1")[0]
           for _ in range(together.ROOMS_PER_ADDR + 1)]
    assert got == [200] * together.ROOMS_PER_ADDR + [429]
    assert relay.post(_room(), "a1" * 8, secrets.token_bytes(64), addr="192.0.2.2")[0] == 200


def test_rooms_all_taken_a_room_where_one_spoke_makes_way():
    clock = [1000.0]
    relay = together.Relay(clock=lambda: clock[0])
    real = _room()
    # A room where two have spoken: people watching together.
    assert relay.post(real, "a1" * 8, secrets.token_bytes(64), addr="203.0.113.1")[0] == 200
    assert relay.post(real, "b2" * 8, secrets.token_bytes(64), addr="203.0.113.2")[0] == 200
    lone = []
    for i in range(together.MAX_ROOMS - 1):
        clock[0] += 0.01
        rid = _room()
        lone.append(rid)
        # Each from a network of its own: no share holds them.
        assert relay.post(rid, "c3" * 8, secrets.token_bytes(64), addr=f"10.{i // 250}.{i % 250}.1")[0] == 200
    assert relay.counts()["rooms"] == together.MAX_ROOMS
    clock[0] += 1
    fresh = _room()
    assert relay.post(fresh, "d4" * 8, secrets.token_bytes(64), addr="203.0.113.9")[0] == 200
    assert relay.has(fresh) and relay.has(real) and not relay.has(lone[0])     # the least recently asked made way
    # Every room with two who spoke: a new one is turned away, none dropped.
    full = together.Relay(clock=lambda: clock[0])
    for i in range(together.MAX_ROOMS):
        rid = _room()
        full.post(rid, "a1" * 8, secrets.token_bytes(64), addr=f"10.{i // 250}.{i % 250}.1")
        full.post(rid, "b2" * 8, secrets.token_bytes(64), addr=f"10.{i // 250}.{i % 250}.2")
    assert full.post(_room(), "e5" * 8, secrets.token_bytes(64), addr="203.0.113.10")[0] == 503


# -- sync ------------------------------------------------------------------------

def _blob(n: int) -> str:
    return base64.b64encode(secrets.token_bytes(n)).decode()


def test_a_network_writes_so_much_to_sync_in_a_day():
    donate, srv, _stats = _service()
    try:
        donate.SYNC_BYTES_PER_DAY = 3 * 1024 * 1024 + 100
        codes = [_call(srv, "PUT", f"/sync/{secrets.token_hex(32)}", f"198.51.100.{n}",
                       {"version_seen": 0, "blob": _blob(1024 * 1024)})[0] for n in range(4)]
        assert codes == [200, 200, 200, 429]
        # Another network writes on.
        assert _call(srv, "PUT", f"/sync/{secrets.token_hex(32)}", "203.0.113.4",
                     {"version_seen": 0, "blob": _blob(1024 * 1024)})[0] == 200
    finally:
        srv.shutdown()


def test_a_slot_written_once_and_never_read_goes_after_a_week():
    assert sync.UNREAD_DAYS == 7
    d = tempfile.mkdtemp()
    unread, read, twice, young = "01" * 32, "02" * 32, "03" * 32, "04" * 32
    for slot in (unread, read, twice, young):
        sync.put(d, slot, 0, _blob(64))
    sync.put(d, twice, 1, _blob(64))
    week_ago = time.time() - (sync.UNREAD_DAYS + 1) * 86400

    def age(slot: str, when: float) -> None:
        path = os.path.join(sync.folder(d), slot + ".json")
        with open(path, encoding="ascii") as fh:
            data = json.load(fh)
        data["t"] = int(when)
        with open(path, "w", encoding="ascii") as fh:
            json.dump(data, fh, separators=(",", ":"))
        os.utime(path, (when, when))
    for slot in (unread, read, twice):
        age(slot, week_ago)
    # Read once, more than a moment after it was written: kept.
    assert sync.get(d, read) is not None
    assert sync.cleanup(d) == 1
    assert sync.get(d, unread) is None
    assert sync.get(d, read) and sync.get(d, twice) and sync.get(d, young)


# -- the waiting list --------------------------------------------------------------

def test_one_network_puts_so_many_addresses_on_the_waiting_list_a_day():
    import shutil
    if shutil.which("jq") is None:
        return
    import mx
    import test_waitlist
    root = test_waitlist._site()
    srv, stats, donate = test_waitlist._service(root)
    real = mx.takes_mail
    mx.takes_mail = lambda d, *a, **k: True
    try:
        got = [test_waitlist._join(srv, f"n{i}@example.org", ip=f"198.51.100.{i}")[0]
               for i in range(donate.WAITLIST_NET_PER_DAY + 1)]
        assert got == [200] * donate.WAITLIST_NET_PER_DAY + [429]
        assert test_waitlist._join(srv, "other@example.org", ip="203.0.113.50")[0] == 200
        with open(os.path.join(stats, "waitlist.json"), encoding="utf-8") as fh:
            assert len(json.load(fh)["entries"]) == donate.WAITLIST_NET_PER_DAY + 1
    finally:
        srv.shutdown()
        mx.takes_mail = real


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
