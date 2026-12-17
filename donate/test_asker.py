#!/usr/bin/env python3
"""Every limit of the service counts its asker one way (asker.py): an IPv6
address by its /64 - a connection is given a whole /64, and counted by each
/128 every address in it had a limit of its own - and the daily budgets an
IPv4 address by its /24.

Plain Python: ``python3 donate/test_asker.py`` runs them all (pytest finds
them too). Everything in a temporary directory, the service on 127.0.0.1.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import asker  # noqa: E402

V6 = "2001:db8:1:2:"


def test_an_ipv6_address_counts_by_its_64_and_an_ipv4_one_as_itself():
    assert asker.one(V6 + ":1") == asker.one(V6 + "aaaa:bbbb:cccc:dddd") == "2001:db8:1:2::/64"
    assert asker.one("2001:db8:1:3::1") != asker.one(V6 + ":1")
    assert asker.one("192.0.2.7") == "192.0.2.7"
    assert asker.one("::ffff:192.0.2.7") == "192.0.2.7"
    assert asker.one("local") == "local" and asker.one("") == ""
    # The daily budgets: an IPv4 address by its /24 too.
    assert asker.network("192.0.2.7") == asker.network("192.0.2.200") == "192.0.2.0/24"
    assert asker.network("192.0.3.7") != asker.network("192.0.2.7")
    assert asker.network(V6 + ":9") == "2001:db8:1:2::/64"
    assert asker.network(V6 + ":9", v6=48) == "2001:db8:1::/48" and asker.network("192.0.2.7", v6=48) == "192.0.2.0/24"
    # as one() gives it: the /64 widened alike, kept as it is at /64
    assert asker.network(asker.one(V6 + ":9"), v6=48) == "2001:db8:1::/48"
    assert asker.network(asker.one(V6 + ":9")) == asker.one(V6 + ":9") and asker.network("local", v6=48) == "local"


def _donate():
    root = tempfile.mkdtemp()
    stats = os.path.join(root, "stats")
    os.makedirs(stats)
    conf = os.path.join(root, "donate.conf")
    with open(conf, "w") as fh:
        fh.write(f"STATS_DIR={stats}\nLISTEN=127.0.0.1:0\n")
    os.environ["DONATE_CONFIG"] = conf
    os.environ["STATS_DIR"] = stats
    for name in ("donate", "admin_auth"):
        sys.modules.pop(name, None)
    import donate
    from http.server import ThreadingHTTPServer
    srv = ThreadingHTTPServer(("127.0.0.1", 0), donate.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return donate, srv


def _call(srv, path: str, ip: str, body: dict, headers: dict | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=30)
    conn.request("POST", path, body=json.dumps(body).encode(),
                 headers={"X-Real-IP": ip, "Content-Type": "application/json", **(headers or {})})
    r = conn.getresponse()
    raw = r.read()
    conn.close()
    return r.status, json.loads(raw or b"{}")


def test_the_services_limits_count_an_ipv6_asker_by_its_64():
    donate, srv = _donate()
    try:
        # Feedback: the per-address window, used up from addresses of one /64.
        report = {"kind": "feedback", "version": "1.7.0", "os": "Linux"}
        for i in range(donate.FEEDBACK_PER_WINDOW):
            status, _ = _call(srv, "/feedback/report", f"{V6}:{i + 1:x}",
                              {**report, "text": f"report number {i}"}, {"X-Dopeiptv-Report": "1"})
            assert status == 200, i
        status, body = _call(srv, "/feedback/report", V6 + "ffff:1:2:3",
                             {**report, "text": "and one more"}, {"X-Dopeiptv-Report": "1"})
        assert (status, body) == (429, {"error": "slow down"})
        # Another /64 is another asker.
        status, _ = _call(srv, "/feedback/report", "2001:db8:1:3::1",
                          {**report, "text": "from next door"}, {"X-Dopeiptv-Report": "1"})
        assert status == 200
    finally:
        srv.shutdown()


def test_failed_sign_ins_count_an_ipv6_asker_by_its_64():
    donate, srv = _donate()
    try:
        auth = donate._auth()
        token, _ = auth.invite("server", "pontus", "Pontus")
        auth.invite_password(token, "a long and good password 42")
        for i in range(auth.FAIL_LIMIT):
            # Each try from an address of its own, all of one /64 - and a
            # name of their own, so only the address's count can hold them.
            try:
                auth.login_password(f"nobody{i}", "wrong password!", f"{V6}:{i + 1:x}")
            except auth.AuthError:
                pass
        try:
            auth.login_password("pontus", "a long and good password 42", V6 + "9:9:9:9")
            raise AssertionError("a /64 that guessed ten times was let in")
        except auth.AuthError as e:
            assert "Too many tries" in str(e)
        assert auth.login_password("pontus", "a long and good password 42", "2001:db8:1:3::1") == {"user": "pontus"}
    finally:
        srv.shutdown()
        # Its admins are this test's alone: the next test's service starts
        # without them.
        sys.modules.pop("admin_auth", None)


def test_no_limit_reads_the_address_but_through_asker():
    with open(os.path.join(HERE, "donate.py"), encoding="utf-8") as fh:
        src = fh.read()
    reads = [m.start() for m in re.finditer(r'"X-Real-IP"', src)]
    method = src.index("    def _asker(self")
    assert len(reads) == 1 and method < reads[0] < src.index("\n    def ", method + 10), reads
    with open(os.path.join(HERE, "admin_auth.py"), encoding="utf-8") as fh:
        auth = fh.read()
    assert '"a:" + addr' not in auth and "return \"a:\" + asker.one(addr)" in auth
    with open(os.path.join(HERE, "together.py"), encoding="utf-8") as fh:
        assert "return asker.one(addr)" in fh.read()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
