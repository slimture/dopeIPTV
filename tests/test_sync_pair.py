"""The one-time pair code that adds a computer to sync (core/sync_pair.py):
the code, what comes of it, the sealed package, and a computer offering it
and another taking it through a stand-in for dopeiptv.org's /sync/pair/ on
127.0.0.1 - no real network. What the stand-in does is what the service
does (donate/sync_pair.py on the website branch): a package per slot, bound
to its credential's hash, given once, gone after its time."""
from __future__ import annotations

import base64
import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from dopeiptv.core import build_check, site_out, sync, sync_pair, together


@pytest.fixture(autouse=True)
def _no_proxy(monkeypatch):
    for var in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(sync_pair, "ENDPOINT", "http://127.0.0.1:9/never/")


class PairSite:
    """dopeiptv.org's /sync/pair/ on 127.0.0.1: what every request carried."""

    def __init__(self):
        #: slot -> [credential's SHA-256, blob (base64) or None once taken]
        self.pairs: dict[str, list] = {}
        self.seen: list[tuple[str, str, dict, bytes]] = []
        self.taken_once = False
        self.always_taken = False
        site = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, status, body=None):
                data = json.dumps(body or {}).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _go(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                site.seen.append((self.command, self.path,
                                  {k.lower(): v for k, v in self.headers.items()}, body))
                rest = self.path.split("/pair/", 1)[1]
                slot, _, tail = rest.partition("/")
                auth = self.headers.get("X-Sync-Auth") or ""
                kept = site.pairs.get(slot)
                good = kept is not None and kept[0] == hashlib.sha256(auth.encode()).hexdigest()
                if self.command == "PUT":
                    if kept is not None or site.always_taken:
                        return self._send(409, {"error": "taken"})
                    blob = json.loads(body)["blob"]
                    site.pairs[slot] = [hashlib.sha256(auth.encode()).hexdigest(), blob]
                    return self._send(201, {"ttl": 600})
                if not good:
                    return self._send(404, {"error": "none"})
                if self.command == "DELETE":
                    site.pairs.pop(slot, None)
                    return self._send(200, {"deleted": True})
                if tail == "state":
                    return self._send(200, {"state": "taken" if kept[1] is None else "waiting"})
                if kept[1] is None:
                    return self._send(404, {"error": "none"})
                blob, kept[1] = kept[1], None
                return self._send(200, {"blob": blob})

            do_GET = do_PUT = do_DELETE = _go

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/sync/pair/"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def site():
    s = PairSite()
    yield s
    s.close()


# -- the code ----------------------------------------------------------------------------

def test_a_pair_code_is_ten_of_watch_togethers_characters_in_two_groups():
    code = sync_pair.new_code()
    assert len(code) == 11 and code[5] == "-"
    assert all(ch in together.ALPHABET for ch in code.replace("-", ""))
    assert sync_pair.parse_code(code.lower().replace("-", " ")) == code
    assert sync_pair.CODE_LEN == 10 and sync_pair.ALPHABET == together.ALPHABET
    # Each guess at one costs what a guess at a room code costs.
    assert sync_pair.STRETCH == together.STRETCH == 600_000
    assert len({sync_pair.new_code() for _ in range(50)}) == 50


def test_a_sync_code_and_a_pair_code_are_told_apart():
    long = sync.new_code()
    short = sync_pair.new_code()
    assert sync_pair.code_kind(long) == "sync" and sync_pair.code_kind(short) == "pair"
    assert sync_pair.parse_code(long) is None and sync.parse_code(short) is None
    for nothing in ("", "hello", "ABCD-EFGH", short[:-1], "0OIL1-0OIL1", None):
        assert sync_pair.code_kind(nothing) == ""


# Fixed values for one code (AGENTS.md, rule 9): another version of the app,
# or another implementation, makes the same slot, key and credential from it -
# a code shown by one release is taken by the next. The three were computed
# again here by hand (RFC 5869's HKDF over hmac); ChaCha20-Poly1305 itself is
# held to RFC 8439's vectors in tests/test_sync.py.
KAT_CODE = "K7PQM-2XDH9"
KAT_SLOT = "f60adb42cb868ee69663b5e1c2e48d5d829812c56f923de3fe7ecd65c3d5d43f"
KAT_KEY = "f3c1bb255b566af745c591ca5602617a804f12404b2eb4eb74c4c3701b900725"
KAT_AUTH = "a80d42e5bcef9685551d5302bd852b6bfaf4bacaed6b17b2d381cfc0c17d015d"
KAT_BLOB = ("01000102030405060708090a0b069a73e6f130ef267166423b4a1c7822639915"
            "279a582e6489d8bcc5990fdcad729d6b799731adc79d2912151e04aca0")


def test_a_code_gives_the_same_slot_key_and_credential_in_every_version(monkeypatch):
    import hmac

    def hkdf(ikm: bytes, salt: bytes, info: bytes) -> bytes:
        prk = hmac.new(salt, ikm, hashlib.sha256).digest()
        return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()

    salt = b"dopeIPTV sync pair v1"
    seed = hashlib.pbkdf2_hmac("sha256", b"K7PQM2XDH9", salt, 600_000, 32)
    assert hkdf(seed, salt, b"slot").hex() == KAT_SLOT
    assert hkdf(seed, salt, b"key").hex() == KAT_KEY
    assert hkdf(seed, salt, b"auth").hex() == KAT_AUTH
    for typed in (KAT_CODE, "k7pqm 2xdh9", "K7PQM2XDH9"):
        slot, key, auth = sync_pair.derive(sync_pair.parse_code(typed))
        assert (slot, key.hex(), auth) == (KAT_SLOT, KAT_KEY, KAT_AUTH)
    # The package, with the nonce held still: format byte, nonce, sealed bytes, tag.
    monkeypatch.setattr(sync_pair.secrets, "token_bytes", lambda n: bytes(range(n)))
    blob = sync_pair.seal(bytes.fromhex(KAT_KEY), KAT_SLOT, bytes(range(32, 64)))
    assert blob.hex() == KAT_BLOB
    assert sync_pair.unseal(bytes.fromhex(KAT_KEY), KAT_SLOT, bytes.fromhex(KAT_BLOB)) == bytes(range(32, 64))


def test_the_slot_key_and_credential_are_its_own_and_none_says_anything_of_another():
    code = sync_pair.new_code()
    slot, key, auth = sync_pair.derive(code)
    assert len(slot) == 64 and len(key) == 32 and len(auth) == 64
    assert len({slot, key.hex(), auth}) == 3
    assert sync_pair.derive(code.lower()) == (slot, key, auth)
    # The same ten characters as a room code open another room: labels of its own.
    room, room_key = together.derive(code)
    assert room != slot and room_key != key and together.auth_of(code) != auth


def test_the_code_and_what_comes_of_it_never_reach_a_log_or_the_site():
    from dopeiptv.core.log import redact_text
    code = sync_pair.new_code()
    slot, key, auth = sync_pair.derive(code)
    for word in (code, code.replace("-", ""), auth):
        assert word not in redact_text(f"said {word} here")
    with pytest.raises(site_out.LoginRefused):
        site_out.check(f"https://dopeiptv.org/sync/x?c={code.replace('-', '')}", {}, None)


# -- the package -------------------------------------------------------------------------

def test_a_package_opens_with_its_key_under_its_slot_and_nothing_else():
    raw = sync.parse_code(sync.new_code())
    code = sync_pair.new_code()
    slot, key, _auth = sync_pair.derive(code)
    blob = sync_pair.seal(key, slot, raw)
    assert len(blob) == sync_pair.BLOB_LEN and blob[0] == sync_pair.FORMAT
    assert sync_pair.unseal(key, slot, blob) == raw
    assert raw not in blob
    # Another slot, another key, a changed byte, a newer format, a cut one.
    other_slot, other_key, _ = sync_pair.derive(sync_pair.new_code())
    changed = bytearray(blob)
    changed[20] ^= 1
    for k, s, b in ((key, other_slot, blob), (other_key, slot, blob), (key, slot, bytes(changed)),
                    (key, slot, bytes([2]) + blob[1:]), (key, slot, blob[:-1]), (key, slot, b"")):
        with pytest.raises(sync.SyncError) as e:
            sync_pair.unseal(k, s, b)
        assert e.value.kind == "read"
    with pytest.raises(ValueError):
        sync_pair.seal(key, slot, b"short")


# -- one computer offers, another takes ---------------------------------------------------

def test_a_computer_offers_its_code_and_another_takes_it_once(site):
    raw = sync.parse_code(sync.new_code())
    made = sync_pair.offer(raw, site.url)
    assert sync_pair.parse_code(made.code) == made.code and 590 <= made.left() <= 600
    assert sync_pair.state(made, site.url) == "waiting"
    assert sync_pair.take(made.code, site.url) == raw
    assert sync_pair.state(made, site.url) == "taken"
    # Once: a second computer with the same code gets nothing.
    with pytest.raises(sync.SyncError) as e:
        sync_pair.take(made.code, site.url)
    assert e.value.kind == "pair"


def test_a_code_taken_back_or_mistyped_brings_nothing(site):
    raw = sync.parse_code(sync.new_code())
    made = sync_pair.offer(raw, site.url)
    sync_pair.cancel(made, site.url)
    assert sync_pair.state(made, site.url) == "gone"
    for code in (made.code, sync_pair.new_code()):
        with pytest.raises(sync.SyncError) as e:
            sync_pair.take(code, site.url)
        assert e.value.kind == "pair"


def test_what_the_site_gets_is_the_slot_the_credential_and_sealed_bytes(site):
    raw = sync.parse_code(sync.new_code())
    long = sync.format_code(raw)
    made = sync_pair.offer(raw, site.url)
    sync_pair.take(made.code, site.url)
    slot, _key, auth = sync_pair.derive(made.code)
    assert site.seen
    for method, path, headers, body in site.seen:
        sent = path + json.dumps(headers) + body.decode("ascii", "replace")
        for secret in (made.code, made.code.replace("-", ""), long, long.replace("-", "")):
            assert secret not in sent, method
        assert path.startswith("/sync/pair/" + slot)
        assert headers["x-sync-auth"] == auth
        assert headers["user-agent"].startswith("dopeIPTV/")
    put = [b for m, _p, _h, b in site.seen if m == "PUT"]
    assert len(put) == 1 and set(json.loads(put[0])) == {"blob"}
    assert raw not in base64.b64decode(json.loads(put[0])["blob"])


def test_a_slot_the_site_says_is_in_use_gets_a_new_code_and_not_forever(site):
    raw = sync.parse_code(sync.new_code())
    first = sync_pair.offer(raw, site.url)
    site.always_taken = True
    with pytest.raises(sync.SyncError) as e:
        sync_pair.offer(raw, site.url)
    assert e.value.kind == "busy"
    assert sum(1 for m, *_ in site.seen if m == "PUT") == 1 + sync_pair._TRIES
    assert sync_pair.take(first.code, site.url) == raw


def test_a_modified_build_offers_and_takes_nothing(site, monkeypatch):
    monkeypatch.setattr(build_check, "allowed", lambda: False)
    raw = sync.parse_code(sync.new_code())
    for call in (lambda: sync_pair.offer(raw, site.url),
                 lambda: sync_pair.take(sync_pair.new_code(), site.url)):
        with pytest.raises(sync.SyncError) as e:
            call()
        assert e.value.kind == "modified"
    assert site.seen == []


def test_no_answer_is_said_as_sync_says_it(monkeypatch):
    raw = sync.parse_code(sync.new_code())
    with pytest.raises(sync.SyncError) as e:
        sync_pair.offer(raw, "http://127.0.0.1:9/sync/pair/")
    assert e.value.kind == "net"
