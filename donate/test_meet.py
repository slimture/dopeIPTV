#!/usr/bin/env python3
"""Tests for the meeting point (meet.py, and its routes in donate.py): a
home server's sealed addresses per slot - written only with the slot's
credential, read by anyone who knows the slot -, whoami, and the check that
connects back to the asker alone.

Plain Python: ``python3 donate/test_meet.py`` runs them all (pytest finds
them too). Everything in a temporary directory; the service on 127.0.0.1
for the HTTP part. The check's TLS test makes a throwaway certificate with
the openssl command and is skipped without it.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import meet  # noqa: E402
from test_sync import _call  # noqa: E402

SLOT = "cd" * 32
AUTH = "ef" * 32
NAME = "0123456789abcdef.dopeiptv.invalid"


def _blob(n: int = 200) -> str:
    return base64.b64encode(secrets.token_bytes(n)).decode()


# -- the store --------------------------------------------------------------------------------

def test_a_slot_is_written_with_its_credential_and_read_by_anyone():
    d = tempfile.mkdtemp()
    assert meet.get(d, SLOT) is None
    assert meet.put(d, SLOT, _blob(), "")[0] == 403, "no credential: no write"
    blob = _blob()
    status, body = meet.put(d, SLOT, blob, AUTH)
    assert status == 200 and body["t"] > 0
    assert meet.get(d, SLOT) == {"t": body["t"], "blob": blob}
    assert meet.put(d, SLOT, _blob(), "12" * 32) == (403, {"error": "refused"})
    blob2 = _blob()
    assert meet.put(d, SLOT, blob2, AUTH)[0] == 200 and meet.get(d, SLOT)["blob"] == blob2
    try:
        meet.delete(d, SLOT, "12" * 32)
    except meet.Refused:
        pass
    else:
        raise AssertionError("deleted without its credential")
    try:
        meet.delete(d, SLOT, "")
    except meet.Refused:
        pass
    else:
        raise AssertionError("deleted with none")
    assert meet.delete(d, SLOT, AUTH) and not meet.delete(d, SLOT, AUTH)
    assert meet.get(d, SLOT) is None


def test_only_the_credential_s_hash_and_the_ciphertext_are_kept():
    d = tempfile.mkdtemp()
    blob = _blob()
    meet.put(d, SLOT, blob, AUTH)
    path = os.path.join(meet.folder(d), SLOT + ".json")
    with open(path) as fh:
        kept = json.load(fh)
    assert set(kept) == {"t", "blob", "auth"} and kept["blob"] == blob
    assert AUTH not in json.dumps(kept) and kept["auth"] == meet._seal(AUTH)
    if os.name == "posix":
        assert os.stat(path).st_mode & 0o777 == 0o600
        assert os.stat(meet.folder(d)).st_mode & 0o777 == 0o700


def test_what_is_refused():
    d = tempfile.mkdtemp()
    for bad in ("", "CD" * 32, "cd" * 31, "../" + "a" * 61, "g" * 64):
        try:
            meet.put(d, bad, _blob(), AUTH)
        except ValueError:
            continue
        raise AssertionError(bad)
    assert meet.put(d, SLOT, _blob(), "AB" * 32)[0] == 403
    assert meet.put(d, SLOT, "not base64!", AUTH)[0] == 400
    assert meet.put(d, SLOT, _blob(10), AUTH)[0] == 400, "shorter than any sealed one"
    assert meet.put(d, SLOT, 12345, AUTH)[0] == 400
    assert meet.put(d, SLOT, None, AUTH)[0] == 400
    big = base64.b64encode(b"\0" * (meet.MAX_BLOB + 1)).decode()
    assert meet.put(d, SLOT, big, AUTH)[0] == 413
    huge = "A" * (meet.MAX_BODY + 4)
    assert meet.put(d, SLOT, huge, AUTH)[0] == 413
    exact = base64.b64encode(b"\0" * meet.MAX_BLOB).decode()
    assert meet.put(d, SLOT, exact, AUTH)[0] == 200


def test_a_broken_file_is_no_slot_and_is_written_again():
    d = tempfile.mkdtemp()
    os.makedirs(meet.folder(d), mode=0o700)
    path = os.path.join(meet.folder(d), SLOT + ".json")
    for text in ("", "{", "[]", '{"t": 1, "blob": "x"}', '{"t": "1", "blob": "x", "auth": "y"}'):
        with open(path, "w") as fh:
            fh.write(text)
        assert meet.get(d, SLOT) is None, text
    assert meet.put(d, SLOT, _blob(), AUTH)[0] == 200


def test_a_slot_not_written_for_14_days_goes():
    d = tempfile.mkdtemp()
    meet.put(d, SLOT, _blob(), AUTH)
    other = "01" * 32
    meet.put(d, other, _blob(), AUTH)
    tmp = os.path.join(meet.folder(d), ".left.tmp")
    open(tmp, "w").close()
    os.utime(tmp, (time.time() - 2 * 86400,) * 2)
    now = time.time()
    assert meet.cleanup(d, now + 13 * 86400) == 0
    assert meet.get(d, SLOT) is not None
    meet.put(d, other, _blob(), AUTH)                    # written again: kept longer
    path = os.path.join(meet.folder(d), other + ".json")
    with open(path) as fh:
        kept = json.load(fh)
    kept["t"] = int(now + 10 * 86400)
    with open(path, "w") as fh:
        json.dump(kept, fh)
    assert meet.cleanup(d, now + 15 * 86400) == 1
    assert meet.get(d, SLOT) is None and meet.get(d, other) is not None
    assert not os.path.exists(tmp)
    assert meet.usage(d)["slots"] == 1


def test_past_the_space_for_all_a_new_slot_waits_and_the_rest_are_written():
    d = tempfile.mkdtemp()
    meet.put(d, SLOT, _blob(), AUTH)
    used = meet.usage(d, recount=True)["bytes"]
    keep = meet.MAX_TOTAL
    meet.MAX_TOTAL = used
    try:
        assert meet.put(d, "02" * 32, _blob(), AUTH) == (507, {"error": "full"})
        assert meet.put(d, SLOT, _blob(), AUTH)[0] == 200
        assert meet.usage(d)["full"]
    finally:
        meet.MAX_TOTAL = keep


def test_one_writer_at_a_time():
    d = tempfile.mkdtemp()
    meet.put(d, SLOT, _blob(), AUTH)
    blobs = [_blob() for _ in range(8)]
    threads = [threading.Thread(target=meet.put, args=(d, SLOT, b, AUTH)) for b in blobs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert meet.get(d, SLOT)["blob"] in blobs
    assert [n for n in os.listdir(meet.folder(d)) if n.endswith(".tmp")] == []


# -- whoami and the check ------------------------------------------------------------------

def test_whoami_and_which_addresses_the_check_connects_to():
    assert meet.whoami("198.51.100.7") == "198.51.100.7"
    assert meet.whoami("::ffff:81.2.69.160") == "81.2.69.160"
    assert meet.whoami("2001:DB8::1") == "2001:db8::1"
    assert meet.whoami("local") is None and meet.whoami("") is None and meet.whoami(None) is None
    assert meet.on_the_internet("81.2.69.160") == "81.2.69.160"
    assert meet.on_the_internet("::ffff:81.2.69.160") == "81.2.69.160"
    assert meet.on_the_internet("2a00:1450:4001:80b::200e") == "2a00:1450:4001:80b::200e"
    for never in ("192.168.1.2", "10.0.0.1", "172.16.0.1", "100.64.0.9", "127.0.0.1", "::1",
                  "169.254.1.1", "fe80::1", "fd00::1", "224.0.0.1", "ff02::1", "0.0.0.0",
                  "198.51.100.7", "2001:db8::1", "local", "", "81.2.69.160:3676", None):
        assert meet.on_the_internet(never) is None, never
    assert meet.port_checked(3676) == 3676 and meet.port_checked(443) == 443
    assert meet.port_checked(65535) == 65535 and meet.port_checked(1024) == 1024
    for bad in (0, 22, 25, 80, 1023, 65536, -1, True, "3676", 3676.0, None):
        assert meet.port_checked(bad) is None, bad
    assert meet.name_checked(NAME) == NAME
    for bad in ("nas.local", NAME.upper(), "0123456789abcde.dopeiptv.invalid", NAME + ".", 1):
        assert meet.name_checked(bad) is None, bad


def test_the_check_connects_to_the_asker_alone():
    tried = []

    def connect(where, timeout):
        tried.append(where)
        raise OSError("nothing there")

    assert meet.check("192.168.1.2", 3676, NAME, connect=connect) == (400, {"error": "address"})
    assert meet.check("81.2.69.160", 22, NAME, connect=connect) == (400, {"error": "port"})
    assert meet.check("81.2.69.160", 3676, "evil.example", connect=connect) \
        == (400, {"error": "name"})
    assert tried == [], "nothing refused was connected to"
    assert meet.check("::ffff:81.2.69.160", 3676, NAME, connect=connect) \
        == (200, {"address": "81.2.69.160", "reached": False})
    assert tried == [("81.2.69.160", 3676)]


def test_too_many_checks_at_once_wait_their_turn():
    taken = 0
    while meet._CHECKS.acquire(blocking=False):
        taken += 1
    try:
        assert taken == meet.CHECKS_AT_ONCE
        assert meet.check("81.2.69.160", 3676, NAME) == (503, {"error": "busy"})
    finally:
        for _ in range(taken):
            meet._CHECKS.release()


@contextlib.contextmanager
def _tls_server(known: str):
    """A TLS server on 127.0.0.1 that finishes a handshake only for *known*
    in the ClientHello, as a home server does - and says whether anything
    reached it after the handshake."""
    folder = tempfile.mkdtemp()
    key, cert = os.path.join(folder, "k.pem"), os.path.join(folder, "c.pem")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt",
                    "ec_paramgen_curve:prime256v1", "-nodes", "-keyout", key, "-out", cert,
                    "-days", "1", "-subj", "/CN=test"], check=True, capture_output=True)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)

    def names(sock, name, _ctx):
        if name != known:
            return ssl.ALERT_DESCRIPTION_UNRECOGNIZED_NAME
        return None

    ctx.sni_callback = names
    listener = socket.create_server(("127.0.0.1", 0))
    seen = {"handshakes": 0, "after": b""}

    def serve():
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            try:
                with ctx.wrap_socket(conn, server_side=True) as tls:
                    seen["handshakes"] += 1
                    tls.settimeout(1)
                    try:
                        seen["after"] += tls.recv(100)
                    except (OSError, ssl.SSLError):
                        pass
            except (OSError, ssl.SSLError):
                conn.close()

    threading.Thread(target=serve, daemon=True).start()
    try:
        yield listener.getsockname()[1], seen
    finally:
        listener.close()
        shutil.rmtree(folder, ignore_errors=True)


def test_a_finished_handshake_is_reached_and_nothing_follows_it():
    if shutil.which("openssl") is None:
        print("skipped: no openssl command")
        return
    with _tls_server(NAME) as (port, seen):
        assert meet.reach("127.0.0.1", port, NAME, timeout=3) is True
        assert meet.reach("127.0.0.1", port, "fedcba9876543210.dopeiptv.invalid",
                          timeout=3) is False
        time.sleep(1.2)
        assert seen["handshakes"] == 1 and seen["after"] == b"", "not a byte after it"
    free = socket.create_server(("127.0.0.1", 0))
    port = free.getsockname()[1]
    free.close()
    assert meet.reach("127.0.0.1", port, NAME, timeout=2) is False
    # Something that answers but is no TLS server: not reached.
    plain = socket.create_server(("127.0.0.1", 0))

    def junk():
        conn, _ = plain.accept()
        conn.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")
        conn.close()

    threading.Thread(target=junk, daemon=True).start()
    assert meet.reach("127.0.0.1", plain.getsockname()[1], NAME, timeout=2) is False
    plain.close()


# -- the routes in donate.py ----------------------------------------------------------------

def _service(check_on: bool = False):
    root = tempfile.mkdtemp()
    conf = os.path.join(root, "donate.conf")
    stats = os.path.join(root, "stats")
    os.makedirs(stats)
    with open(conf, "w") as fh:
        fh.write(f"STATS_DIR={stats}\nLISTEN=127.0.0.1:0\n")
        if check_on:
            fh.write("MEET_CHECK=1\n")
    os.environ["DONATE_CONFIG"] = conf
    os.environ["STATS_DIR"] = stats
    sys.modules.pop("donate", None)
    import donate
    from http.server import ThreadingHTTPServer
    srv = ThreadingHTTPServer(("127.0.0.1", 0), donate.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, stats, donate


@contextlib.contextmanager
def _running(check_on: bool = False):
    srv, stats, donate = _service(check_on)
    try:
        yield srv, stats, donate
    finally:
        srv.shutdown()
        srv.server_close()


def test_the_routes_keep_only_ciphertext_and_nothing_of_the_asker():
    with _running() as (srv, stats, _donate):
        path = "/meet/" + SLOT
        assert _call(srv, "GET", path)[0] == 404
        assert _call(srv, "GET", "/meet/xyz")[0] == 404
        blob = _blob()
        assert _call(srv, "PUT", path, None, {"blob": blob})[0] == 403, "no credential"
        assert _call(srv, "PUT", path, None, {"blob": blob},
                     headers={meet.AUTH_HEADER: "nope"})[0] == 400
        status, body = _call(srv, "PUT", path, None, {"blob": blob},
                             headers={meet.AUTH_HEADER: AUTH})
        assert status == 200 and body["t"] > 0
        status, body = _call(srv, "GET", path)
        assert status == 200 and body == {"t": body["t"], "blob": blob}, "read without one"
        assert _call(srv, "PUT", path, None, {"blob": _blob()},
                     headers={meet.AUTH_HEADER: "12" * 32})[0] == 403
        assert _call(srv, "DELETE", path)[0] == 403
        assert _call(srv, "PUT", path, None, None, headers={meet.AUTH_HEADER: AUTH})[0] == 400
        status, _b = _call(srv, "PUT", path, None, None,
                           headers={meet.AUTH_HEADER: AUTH,
                                    "Content-Length": str(meet.MAX_BODY + 1)})
        assert status == 413
        assert _call(srv, "POST", path, None, {"blob": blob})[0] == 404
        for name in os.listdir(stats):
            full = os.path.join(stats, name)
            for f in ([os.path.join(full, x) for x in os.listdir(full)]
                      if os.path.isdir(full) else [full]):
                with open(f, "rb") as fh:
                    text = fh.read()
                assert b"198.51.100.7" not in text and AUTH.encode() not in text, f
        assert _call(srv, "DELETE", path, headers={meet.AUTH_HEADER: AUTH}) \
            == (200, {"deleted": True})
        assert _call(srv, "GET", path)[0] == 404


def test_whoami_says_the_address_back():
    with _running() as (srv, _stats, _donate):
        assert _call(srv, "GET", "/meet/whoami", ip="81.2.69.160") \
            == (200, {"address": "81.2.69.160"})
        assert _call(srv, "GET", "/meet/whoami", ip="2a00:1450:4001:80b::200e") \
            == (200, {"address": "2a00:1450:4001:80b::200e"})
        assert _call(srv, "GET", "/meet/whoami", ip="local")[0] == 503
        assert _call(srv, "POST", "/meet/whoami", None, {})[0] == 405


def test_the_check_is_off_until_it_is_set_up():
    with _running() as (srv, _stats, _donate):
        assert _call(srv, "POST", "/meet/check", None, {"port": 3676, "name": NAME},
                     ip="81.2.69.160") == (503, {"error": "not here"})
        assert _call(srv, "GET", "/meet/check")[0] == 405


def test_the_check_connects_back_to_the_whole_address_it_came_from():
    with _running(check_on=True) as (srv, _stats, donate):
        tried = []

        def check(addr, port, name, *a, **kw):
            tried.append((addr, port, name))
            return 200, {"address": addr, "reached": True}

        import meet as meet_module
        real = meet_module.check
        meet_module.check = check
        try:
            got = _call(srv, "POST", "/meet/check", None, {"port": 3676, "name": NAME},
                        ip="2a00:1450:4001:80b::200e")
        finally:
            meet_module.check = real
        assert got == (200, {"address": "2a00:1450:4001:80b::200e", "reached": True})
        assert tried == [("2a00:1450:4001:80b::200e", 3676, NAME)], "not the limits' /64"
        status, body = _call(srv, "POST", "/meet/check", None, {"port": 3676, "name": NAME},
                             ip="192.168.1.2")
        assert (status, body) == (400, {"error": "address"})
        codes = [_call(srv, "POST", "/meet/check", None, {"port": 22, "name": NAME},
                       ip="81.2.69.161")[0] for _ in range(donate.MEET_CHECKS_PER_WINDOW + 1)]
        assert codes[:-1] == [400] * donate.MEET_CHECKS_PER_WINDOW and codes[-1] == 429


def test_an_address_is_slowed_down_and_writes_have_limits_of_their_own():
    with _running() as (srv, _stats, donate):
        ip = "203.0.113.30"
        donate.MEET_PER_WINDOW = 5
        codes = [_call(srv, "GET", "/meet/" + SLOT, ip=ip)[0] for _ in range(6)]
        assert codes == [404] * 5 + [429]
        assert _call(srv, "GET", "/meet/whoami", ip=ip)[0] == 429
        assert _call(srv, "GET", "/meet/" + SLOT, ip="203.0.113.31")[0] == 404
        donate.MEET_PER_WINDOW = 600
        donate.MEET_NEW_PER_DAY = 2
        ip = "203.0.113.32"
        codes = [_call(srv, "PUT", "/meet/" + f"{n:02x}" * 32, None, {"blob": _blob()}, ip=ip,
                       headers={meet.AUTH_HEADER: AUTH})[0] for n in range(3)]
        assert codes == [200, 200, 429]
        assert _call(srv, "PUT", "/meet/" + "00" * 32, None, {"blob": _blob()}, ip=ip,
                     headers={meet.AUTH_HEADER: AUTH})[0] == 200, "one of its own again"
        donate.MEET_WRITES_PER_WINDOW = 1
        ip = "203.0.113.33"
        assert _call(srv, "PUT", "/meet/" + "aa" * 32, None, {"blob": _blob()}, ip=ip,
                     headers={meet.AUTH_HEADER: AUTH})[0] == 200
        assert _call(srv, "DELETE", "/meet/" + "aa" * 32, ip=ip,
                     headers={meet.AUTH_HEADER: AUTH})[0] == 429, "a delete is a write"
        assert _call(srv, "GET", "/meet/" + "aa" * 32, ip=ip)[0] == 200, "reading goes on"


def test_the_whole_address_is_read_by_the_meeting_point_alone():
    """Every limit counts an asker by asker.one (test_asker.py); the whole
    address goes only to whoami, which says it back, and to the check,
    which connects to it."""
    with open(os.path.join(HERE, "donate.py"), encoding="utf-8") as fh:
        src = fh.read()
    start = src.index("    def _meet(self)")
    end = src.index("\n    def ", start + 10)
    uses = [m.start() for m in re.finditer(r"_asker\(whole=True\)", src)]
    assert len(uses) == 2 and all(start < u < end for u in uses), uses


def test_a_modified_build_is_not_served():
    with _running() as (srv, _stats, _donate):
        status, body = _call(srv, "GET", "/meet/whoami", ip="81.2.69.160",
                             headers={"X-dopeIPTV-Build": "modified"})
        assert status == 403 and "address" not in body


if __name__ == "__main__":
    tests = [(k, v) for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for name, fn in tests:
        fn()
        print("ok", name)
    print(len(tests), "passed")
