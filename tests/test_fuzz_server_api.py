"""Fuzzing what the home server's API reads from outside (tests/fuzz_util.py):
the paired devices' list as stored (core/server_devices.parse_devices - a
settings file restored, edited by hand or planted), a pairing request's
body (core/server_pair.read_request - any device at home sends it), a
certificate's key as a client reads it (core/cert_pin.spki), and the API's
own requests: a query, a page's cursor and a body (services/server_api.py).
Each says "not one" with the error it documents, or gives values of their
type and in range - never another exception, a hang or a RecursionError."""
from __future__ import annotations

import json
import os
import random
from datetime import datetime, timezone

from dopeiptv.core import cert_pin
from dopeiptv.core import server_devices as sd
from dopeiptv.core import server_pair as sp
from tests import fuzz_util as fz

DEVICES = [{"id": "d_7f3a9c2e1b4d5a60", "name": "Living room Apple TV", "kind": "apple-tv",
            "scopes": ["watch"], "kids": False, "token_sha256": "9b" * 32,
            "created": 1767225600, "seen": "2026-12-06"},
           {"id": "d_0123456789abcdef", "name": "MacBook", "kind": "desktop",
            "scopes": ["admin"], "kids": True, "token_sha256": "ab" * 32, "created": 5,
            "seen": ""}]
PAIR = {"nonce": sp.b64(bytes(range(32))), "proof": sp.b64(bytes(range(32, 64))),
        "device": {"name": "Living room Apple TV", "kind": "apple-tv"}}


def test_fuzz_the_stored_devices():
    def target(data: bytes) -> object:
        text = data.decode("utf-8", "replace")
        got = sd.parse_devices(text)
        assert isinstance(got, list) and len(got) <= sd.MAX_DEVICES
        ids = [d.id for d in got]
        assert len(set(ids)) == len(ids)
        for d in got:
            assert d.scopes and set(d.scopes) <= set(sd.SCOPES)
            assert not d.kids or d.scopes == ("watch",)
            assert 0 < len(d.name) <= sd.NAME_MAX and d.kind in sd.KINDS
            assert isinstance(d.created, int) and 0 <= d.created <= 10 ** 11
            json.dumps(d.public())
        return got

    def make(rng: random.Random) -> bytes:
        if rng.random() < 0.85:
            return fz.json_body(rng, DEVICES)
        return fz.mutate_bytes(rng, json.dumps(DEVICES).encode())
    fz.fuzz("server-devices", target, make, seeds=[json.dumps(DEVICES).encode()])


def test_fuzz_a_pairing_request():
    def target(data: bytes) -> object:
        try:
            body = json.loads(data)
        except (ValueError, RecursionError):
            return None
        from dopeiptv.core.safe_json import deeper_than
        if deeper_than(body):
            return None
        n_d, device, proof = sp.read_request(body)
        assert len(n_d) == sp.NONCE_LEN and len(proof) == sp.PROOF_LEN
        assert isinstance(device, dict) and len(sp.canonical(device)) <= sp.DEVICE_JSON_MAX
        p = sp.Pairing(bytes(16), rounds=1)
        p._offer = sp.Offer("22222-22222", ("watch",), False, 1e18, bytes(32), bytes(32))
        said, _o = p.take(bytes(32), n_d, device, proof)
        assert said in (sp.OK, sp.WRONG)
        return said
    fz.fuzz("server-pair-request", target, lambda rng: fz.json_body(rng, PAIR),
            allowed=(sp.PairError,), seeds=[json.dumps(PAIR).encode()])


def test_fuzz_a_certificate_s_key(tmp_path):
    from dopeiptv.core import server_identity as si
    der = si.load("3f9c0b5e8d2a41c7b6e0f1a2d3c4b5a6", str(tmp_path / "tls"),
                  datetime(2026, 12, 6, tzinfo=timezone.utc)).cert_der

    def target(data: bytes) -> object:
        got = cert_pin.spki(data)
        assert isinstance(got, bytes) and len(got) <= len(data) and got[:1] == b"\x30"
        return got
    fz.fuzz("certificate-spki", target, lambda rng: fz.mutate_bytes(rng, der),
            allowed=(ValueError,), seeds=[der, os.urandom(64)])


def test_fuzz_the_api_s_query_cursor_and_body():
    from dopeiptv.services import server_api as sa
    good_cursor = sa.make_cursor("0123456789abcdef", 100)
    query = f"source=a1b2c3d4&category=7&limit=100&cursor={good_cursor}"

    def target(data: bytes) -> object:
        text = data.decode("utf-8", "replace")
        try:
            q = sa.read_query(text)
        except sa.ApiError as e:
            assert e.status in (400, 414)
            q = {}
        assert len(q) <= sa.QUERY_FIELDS and all(len(v) <= 128 for v in q.values())
        try:
            n = sa.page_limit(q)
            assert 1 <= n <= sa.PAGE_MAX
        except sa.ApiError as e:
            assert e.status == 422
        try:
            off = sa.read_cursor(q.get("cursor"), "0123456789abcdef")
            assert type(off) is int and 0 <= off <= 10 ** 6
        except sa.ApiError as e:
            assert e.status in (400, 410)
        try:
            body = sa.read_body(data)
            assert isinstance(body, dict)
        except sa.ApiError as e:
            assert e.status == 400
        return q

    def make(rng: random.Random) -> bytes:
        r = rng.random()
        if r < 0.4:
            return fz.mutate_text(rng, query).encode("utf-8", "surrogatepass")
        if r < 0.6:
            raw = fz.mutate_text(rng, good_cursor)
            return f"cursor={raw}&limit={fz.odd_value(rng)}".encode("utf-8", "surrogatepass")
        return fz.json_body(rng, {"scopes": ["watch"], "kids": False, "end": True})
    fz.fuzz("server-api-request", target, make, seeds=[query.encode(), b"{}", b""])
