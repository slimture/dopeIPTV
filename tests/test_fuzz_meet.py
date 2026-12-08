"""Fuzzing what comes back from the meeting point on dopeiptv.org
(tests/fuzz_util.py; core/meet.py): a slot's blob - one that does not open
under the device's key, and one that does but holds anything at all (the
site cannot make one, a server with the device's find secret could) -, the
site's answers to whoami, a slot's read and the check, and the slots the
server kept in its settings (services/meet_keeper.kept_slots). Each gives
values of its form or SyncError, and never another exception, a hang or a
RecursionError."""
from __future__ import annotations

import base64
import ipaddress
import json
import random
import secrets
from types import SimpleNamespace

import pytest

from dopeiptv.core import chacha20poly1305 as aead
from dopeiptv.core import meet, server_link, sync
from dopeiptv.services import meet_keeper
from tests import fuzz_util as fz

FIND = bytes(range(32))
ROWS = [{"kind": "ipv6", "host": "2a01:4f8::5", "port": 3676},
        {"kind": "ipv4", "host": "81.2.69.160", "port": 3676},
        {"kind": "home", "host": "192.168.1.20", "port": 3676}]
DOC = {"v": 1, "t": 1_780_000_000, "addresses": ROWS}


def _sealed(plain: bytes) -> bytes:
    """*plain* sealed for FIND's slot as a server would - whatever it is."""
    nonce = secrets.token_bytes(12)
    head = bytes([meet.FORMAT])
    return head + nonce + aead.encrypt(meet.seal_key(FIND), nonce, plain,
                                       meet._AAD + head + meet.slot_of(FIND).encode("ascii"))


def _opened(got: tuple) -> None:
    t, rows = got
    assert isinstance(t, int) and 0 < t < 1 << 40
    assert isinstance(rows, list) and len(rows) <= 32
    for kind, host, port in server_link._addresses_of(rows):
        assert kind in server_link.AWAY_KINDS and 1 <= port <= 65535
        ipaddress.ip_address(host)


def test_fuzz_a_blob_that_does_not_open():
    good = meet.seal(FIND, 1_780_000_000, ROWS)

    def target(data: bytes) -> object:
        try:
            got = meet.unseal(FIND, data)
        except sync.SyncError:
            return None
        assert data == good, "only the blob sealed for this slot opens"
        _opened(got)
        return got

    def make(rng: random.Random) -> bytes:
        if rng.random() < 0.2:
            return bytes(rng.getrandbits(8) for _ in range(rng.randrange(0, 3000)))
        return fz.mutate_bytes(rng, good)
    fz.fuzz("meet-blob", target, make, seeds=[good, b"", good[:28], good + b"\0"])


def test_fuzz_what_a_blob_that_opens_holds():
    plain = json.dumps(DOC).encode()

    def target(data: bytes) -> object:
        try:
            got = meet.unseal(FIND, _sealed(data))
        except sync.SyncError:
            return None
        _opened(got)
        return got

    def make(rng: random.Random) -> bytes:
        r = rng.random()
        if r < 0.7:
            return fz.json_body(rng, DOC)
        if r < 0.85:
            return fz.deep_json(rng).encode()
        return fz.mutate_bytes(rng, plain)
    fz.fuzz("meet-inside", target, make, seeds=[plain, b"{}", b"[]", b"null",
                                                  b'{"v":1,"t":1e999,"addresses":[]}',
                                                  b'{"v":1,"t":true,"addresses":[]}'])


@pytest.fixture
def answered(monkeypatch):
    """The site's answer to every request: (status, body) set by a target."""
    said: list = [(200, b"{}")]
    monkeypatch.setattr(meet._Site, "_call",
                        lambda _self, _method, _body=None: SimpleNamespace(
                            status_code=said[0][0], content=said[0][1]))
    return said


STATUSES = (200, 200, 200, 200, 400, 403, 404, 413, 429, 503, 507, 500)
ANSWERS = [{"address": "81.2.69.160"},
           {"t": 1_780_000_000, "blob": base64.b64encode(meet.seal(FIND, 5, ROWS)).decode()},
           {"address": "81.2.69.160", "reached": True},
           {"error": "address"}, {"error": "not here"}]


def _answer(rng: random.Random) -> tuple[int, bytes]:
    status = rng.choice(STATUSES)
    if rng.random() < 0.8:
        return status, fz.json_body(rng, rng.choice(ANSWERS))
    return status, fz.mutate_bytes(rng, json.dumps(rng.choice(ANSWERS)).encode())


def test_fuzz_the_sites_answers(answered):
    def target(case: tuple[int, bytes]) -> object:
        answered[0] = case
        out: list = []
        for ask in (meet.whoami, lambda: meet.get(FIND),
                    lambda: meet.check(3676, "0123456789abcdef.dopeiptv.invalid")):
            try:
                out.append(("ok", ask()))
            except sync.SyncError as e:
                assert e.kind
                out.append(("error", e.kind))
        (said, address), (read, blob), (asked, checked) = out
        if said == "ok":
            ipaddress.ip_address(address)
        if read == "ok":
            assert blob is None or (isinstance(blob, bytes) and len(blob) <= 2 * meet.MAX_BLOB)
        if asked == "ok":
            ipaddress.ip_address(checked[0])
            assert isinstance(checked[1], bool)
        return out

    def make(rng: random.Random) -> tuple[int, bytes]:
        if rng.random() < 0.05:
            return 200, fz.deep_json(rng).encode()
        return _answer(rng)
    fz.fuzz("meet-site", target, make,
            seeds=[(200, b""), (200, b"\xff"), (200, b"[]"), (503, b"x"),
                   (200, b'{"address": "999.1.1.1"}'), (200, b"{" * 5000),
                   (200, b'{"blob": "' + b"A" * 10000 + b'"}')])


class _Settings:
    def __init__(self, value: object) -> None:
        self.v = value

    def value(self, _key: str, _default: object = None) -> object:
        return self.v


def test_fuzz_the_slots_kept():
    kept = json.dumps({meet.slot_of(FIND): {"w": 1_780_000_000, "d": "0123456789abcdef"},
                       "a" * 64: {"w": 5, "d": ""}})

    def target(value: object) -> object:
        got = meet_keeper.kept_slots(_Settings(value))
        assert len(got) <= meet_keeper.SLOTS_MAX
        for slot, row in got.items():
            assert len(slot) == 64 and set(slot) <= set("0123456789abcdef")
            assert isinstance(row["w"], int) and row["w"] >= 0
            assert row["d"] == "" or len(row["d"]) == 16
        return got

    def make(rng: random.Random) -> object:
        r = rng.random()
        if r < 0.75:
            return fz.json_body(rng, json.loads(kept)).decode("utf-8", "replace")
        if r < 0.85:
            return fz.deep_json(rng)
        if r < 0.95:
            return fz.mutate_text(rng, kept)
        return fz.odd_value(rng)
    fz.fuzz("meet-kept", target, make, seeds=[kept, "", "x" * 20000, None, 5, "[]"])
